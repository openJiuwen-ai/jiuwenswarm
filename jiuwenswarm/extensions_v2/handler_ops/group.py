# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read-only ``ops.group`` namespace contributed during ``ops.build``.

Exposes sanitized, session-scoped read access to SwarmChat group state
(group metadata, execution cards and organization routes) so system plugins
never import host path helpers or read persisted JSON files directly.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from openjiuwen.core.events import (
    OPS_BUILD_EVENT_TYPE,
    Event,
    EventHandlerOps,
    EventHandlerOpsBuilder,
    EventNext,
    ExtensionEventBus,
    HandlerLevel,
)

from agent_gateway.common.protocol_ids import validate_session_id


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _team_session_id_for_projection(projected: dict[str, Any], record: dict[str, Any]) -> str | None:
    if projected.get("execution_kind") != "team" or not projected.get("team_id"):
        return None
    team_session_id = record.get("team_session_id")
    if not isinstance(team_session_id, str):
        return None
    stripped = team_session_id.strip()
    return stripped or None


def _require_group_session_id(ops: EventHandlerOps, capability: str) -> str:
    context = ops.session_context
    if context is None or not isinstance(context.session_id, str) or not context.session_id.strip():
        raise RuntimeError(f"{capability} requires SessionContext")
    return validate_session_id(context.session_id)


def _public_organization_teams(state: dict[str, Any]) -> list[dict[str, Any]]:
    from jiuwenswarm.server.runtime.group_service import _organization_teams

    teams: list[dict[str, Any]] = []
    for item in _organization_teams(state):
        member_name = item.get("member_name")
        team_id = item.get("team_id")
        if not isinstance(team_id, str) or not team_id.strip():
            continue
        entry: dict[str, Any] = {
            "member_name": str(member_name or ""),
            "team_id": team_id.strip(),
            "organization_id": str(item.get("organization_id") or ""),
        }
        if isinstance(item.get("role"), str) and item["role"]:
            entry["role"] = item["role"]
        teams.append(entry)
    return teams


def _public_organization_plans(state: dict[str, Any]) -> list[dict[str, Any]]:
    raw_plans = state.get("organization_plans")
    if not isinstance(raw_plans, list):
        return []
    plans: list[dict[str, Any]] = []
    for plan in raw_plans:
        if not isinstance(plan, dict):
            continue
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id.strip():
            continue
        members = [
            member for member in (plan.get("members") if isinstance(plan.get("members"), list) else [])
            if isinstance(member, str) and member
        ]
        baselines_raw = plan.get("private_task_baselines")
        baselines: dict[str, list[str]] = {}
        if isinstance(baselines_raw, dict):
            for team_name, task_ids in baselines_raw.items():
                if isinstance(team_name, str) and isinstance(task_ids, list):
                    baselines[team_name] = [str(task_id) for task_id in task_ids if isinstance(task_id, str)]
        entry: dict[str, Any] = {
            "plan_id": plan_id,
            "owner_member": str(plan.get("owner_member") or ""),
            "members": members,
        }
        if baselines:
            entry["private_task_baselines"] = baselines
        plans.append(entry)
    return plans


def _read_group_or_none(session_id: str) -> dict[str, Any] | None:
    from jiuwenswarm.server.runtime.group_metadata import GroupError
    from jiuwenswarm.server.runtime.group_service import read_group

    try:
        state = read_group(session_id)
    except GroupError as exc:
        if exc.code == "NOT_FOUND":
            return None
        raise
    return state if isinstance(state, dict) else None


def _read_group_info_sync(session_id: str) -> dict[str, Any] | None:
    from jiuwenswarm.server.runtime.group_service import _public

    state = _read_group_or_none(session_id)
    if state is None:
        return None
    normalized = {
        "group_id": session_id,
        "session_id": session_id,
        "team_name": "",
        "name": "",
        "description": "",
        "members": [],
        "configs": {},
        "avatar": "",
        "created_at": 0,
        "updated_at": 0,
        "status": "ready",
        **state,
    }
    result = _public(normalized)
    result["organization_teams"] = _public_organization_teams(state)
    result["organization_plans"] = _public_organization_plans(state)
    return result


def _read_group_executions_sync(
    session_id: str,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    from jiuwenswarm.server.runtime.group_execution import GroupExecutions, public_execution
    from jiuwenswarm.server.runtime.group_metadata import GroupError
    from jiuwenswarm.server.runtime.group_service import _execution_cleared

    state = _read_group_or_none(session_id)
    if state is None:
        return []
    try:
        records = GroupExecutions(session_id).read()
    except GroupError as exc:
        if exc.code == "NOT_FOUND":
            return []
        raise

    visible: list[dict[str, Any]] = []
    for record in records.values():
        if not isinstance(record, dict) or _execution_cleared(record, state):
            continue
        projected = copy.deepcopy(public_execution(record))
        # Expose the task session id for private expert teams so plugins can query
        # ops.team.tasks(team_name=team_id, session_id=team_session_id) without touching disk.
        team_session_id = _team_session_id_for_projection(projected, record)
        if team_session_id is not None:
            projected["team_session_id"] = team_session_id
        visible.append(projected)

    visible.sort(
        key=lambda item: (
            float(item.get("created_at") or 0),
            str(item.get("execution_id") or ""),
        ),
    )
    if limit is None:
        return visible[offset:]
    end = offset + limit
    return visible[offset:end]


def _read_group_routes_sync(session_id: str) -> list[dict[str, Any]]:
    from jiuwenswarm.agents.swarm.group_route import public_routes

    state = _read_group_or_none(session_id)
    if state is None:
        return []
    return copy.deepcopy(public_routes(session_id))


async def group_info(ops: EventHandlerOps) -> dict[str, Any] | None:
    """Return sanitized group metadata for the current session, or None if not a group."""
    session_id = _require_group_session_id(ops, "group.info")
    return await asyncio.to_thread(_read_group_info_sync, session_id)


async def group_executions(
    ops: EventHandlerOps,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Return sanitized execution cards for the current group session."""
    session_id = _require_group_session_id(ops, "group.executions")
    if not _is_non_negative_int(offset):
        raise ValueError("group.executions offset must be a non-negative integer")
    if limit is not None and not _is_non_negative_int(limit):
        raise ValueError("group.executions limit must be a non-negative integer or None")
    return await asyncio.to_thread(_read_group_executions_sync, session_id, limit=limit, offset=offset)


async def group_routes(ops: EventHandlerOps) -> list[dict[str, Any]]:
    """Return sanitized organization routes for the current group session."""
    session_id = _require_group_session_id(ops, "group.routes")
    return await asyncio.to_thread(_read_group_routes_sync, session_id)


def register_group_ops(bus: ExtensionEventBus) -> None:
    """Contribute the read-only ``ops.group`` namespace during ``ops.build``."""

    async def build(
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("group")
        builder.add_method("group", "info", group_info)
        builder.add_method("group", "executions", group_executions)
        builder.add_method("group", "routes", group_routes)
        return builder

    bus.register_event_handler(
        OPS_BUILD_EVENT_TYPE,
        build,
        {},
        HandlerLevel.BUILTIN,
    )
