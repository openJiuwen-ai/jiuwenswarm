"""Persistent group management, separate from WebSocket transport and scheduling."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from openjiuwen.agent_teams.context import set_session_id, reset_session_id
from openjiuwen.agent_teams.group_chat.conversation import GroupConversationLog
from openjiuwen.agent_teams.group_chat.handler import sync_history
from openjiuwen.agent_teams.schema.conversation import ConversationMessage
from openjiuwen.agent_teams.schema.team import ExternalCliMemberSpec
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.team_workspace.frontmatter import atomic_write
from openjiuwen.agent_teams.skill.file_lock import cross_process_file_lock
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

from agent_gateway.common.protocol_ids import validate_session_id
from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.server.runtime.group_metadata import (
    GROUP_METHODS,
    GroupError,
    normalize_group_member,
    read_group as read_group_metadata,
)
from jiuwenswarm.runtime.session_provisioner import SessionCreateInput
from jiuwenswarm.server.runtime import group_files
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session.session_metadata import update_session_metadata

logger = logging.getLogger(__name__)
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_group_creation_revision = 0


def group_creation_revision() -> int:
    """Return the current worker's revision of newly persisted groups."""
    return _group_creation_revision


async def _finish_group_lock_io(task: asyncio.Task) -> asyncio.CancelledError | None:
    """Defer cancellation until an uncancellable lock worker has actually finished."""
    cancellation = None
    while True:
        try:
            await asyncio.shield(task)
            return cancellation
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancellation = exc


@asynccontextmanager
async def group_lock(group_id: str):
    """Keep writer ownership across processes, outside the deletable session directory."""
    validate_session_id(group_id)
    async with _locks.setdefault(group_id, asyncio.Lock()):
        guard = cross_process_file_lock(
            get_agent_sessions_dir().parent / "group-locks" / group_id
        )
        acquisition = asyncio.create_task(asyncio.to_thread(guard.__enter__))
        cancellation = await _finish_group_lock_io(acquisition)
        try:
            if cancellation is not None:
                raise cancellation
            yield
        finally:
            release = asyncio.create_task(
                asyncio.to_thread(guard.__exit__, None, None, None)
            )
            cancellation = await _finish_group_lock_io(release)
            if cancellation is not None:
                raise cancellation


def group_path(group_id: str) -> Path:
    return get_agent_sessions_dir() / validate_session_id(group_id) / "group.json"


def _member_request_identity(member: Any) -> Any:
    if isinstance(member, dict) and member.get("kind") == "colleague":
        # Presentation comes from the colleague config, including for older saved rosters and receipts.
        return {
            key: value
            for key, value in member.items()
            if key not in {"display_name", "description"}
        }
    return member


def _compiled_roster(members: list[dict], compiled: dict) -> list[dict]:
    roster = []
    for member in members:
        if member.get("kind") == "colleague":
            definition = compiled[member["member_name"]]
            identity = definition["member"]
            member = {
                **member,
                "display_name": identity["display_name"],
                "description": definition.get(
                    "description", member.get("description", identity.get("desc", ""))
                ),
            }
        roster.append(member)
    return roster


def read_group(group_id: str) -> dict | None:
    return read_group_metadata(group_id, path=group_path(group_id))


def _organization_teams(state: dict) -> list[dict]:
    """Normalize legacy rows using only their recorded organization identity."""
    legacy_id = str(state.get("organization_id") or "")
    stored = state.get("organization_teams")
    if not isinstance(stored, list):
        return []
    return [
        {
            **copy.deepcopy(item),
            "organization_id": str(item.get("organization_id", legacy_id) or ""),
        }
        for item in stored
        if isinstance(item, dict) and str(item.get("team_id") or "").strip()
    ]


def group_organization_teams(
    group_id: str, organization_id: str | None = None
) -> list[dict]:
    """Read one organization's members, or all registrations for group-wide operations."""
    try:
        state = read_group(group_id)
    except GroupError:
        return []
    teams = _organization_teams(state) if isinstance(state, dict) else []
    if organization_id is not None:
        teams = [item for item in teams if item["organization_id"] == organization_id]
    return teams


def clear_group_organization_binding(group_id: str, organization_id: str) -> None:
    """Remove only this organization's registrations, retaining concurrent rounds."""
    state = read_group(group_id)
    if state is None:
        return
    state["organization_teams"] = [
        item
        for item in _organization_teams(state)
        if item["organization_id"] != organization_id
    ]
    if state.get("organization_id") == organization_id:
        state.pop("organization_id", None)
    state["updated_at"] = time.time()
    _save(state)


def group_organization_owner_team_ids(group_id: str) -> set[str]:
    """Team ids that own the organization created for this group chat."""
    return {
        str(item.get("team_id")).strip()
        for item in group_organization_teams(group_id)
        if item.get("role") == "owner"
    }


def mark_group_organization(
    group_id: str,
    organization_id: str,
    teams: list[dict],
) -> None:
    """Remember the organization created for this group. Extra keys stay readable."""
    state = read_group(group_id)
    if state is None:
        return
    others = [
        item
        for item in _organization_teams(state)
        if item["organization_id"] != organization_id
    ]
    state["organization_id"] = organization_id
    state["organization_teams"] = others + [
        {**copy.deepcopy(item), "organization_id": organization_id} for item in teams
    ]
    state["updated_at"] = time.time()
    _save(state)


def upsert_group_organization_team(
    group_id: str, organization_id: str, entry: dict
) -> None:
    """Upsert by organization and member, never replacing another round's rows."""
    state = read_group(group_id)
    if state is None:
        return
    teams = [
        item
        for item in _organization_teams(state)
        if (item["organization_id"], item.get("member_name"))
        != (organization_id, entry.get("member_name"))
    ]
    teams.append({**copy.deepcopy(entry), "organization_id": organization_id})
    state["organization_id"] = organization_id
    state["organization_teams"] = teams
    state["updated_at"] = time.time()
    _save(state)


def group_organization_plans(group_id: str) -> list[dict]:
    """Queued multi-expert runs for this group, oldest first."""
    try:
        state = read_group(group_id)
    except GroupError:
        return []
    plans = (state or {}).get("organization_plans")
    if not isinstance(plans, list):
        return []
    return [
        item
        for item in plans
        if isinstance(item, dict) and str(item.get("plan_id") or "").strip()
    ]


def add_group_organization_plan(group_id: str, plan: dict) -> bool:
    """Queue a run idempotently by the group message id."""
    state = read_group(group_id)
    if state is None:
        return False
    plans = group_organization_plans(group_id)
    if any(item["plan_id"] == plan.get("plan_id") for item in plans):
        return False
    state["organization_plans"] = [*plans, copy.deepcopy(plan)]
    state["updated_at"] = time.time()
    _save(state)
    return True


def group_direct_routes(group_id: str) -> list[dict]:
    """Messages that must stay off every organization, oldest first."""
    try:
        state = read_group(group_id)
    except GroupError:
        return []
    routes = (state or {}).get("direct_routes")
    if not isinstance(routes, list):
        return []
    return [
        item
        for item in routes
        if isinstance(item, dict) and str(item.get("plan_id") or "").strip()
    ]


def add_group_direct_route(group_id: str, route: dict) -> bool:
    """Remember one direct-reply message. A repeated message id is ignored."""
    state = read_group(group_id)
    if state is None:
        return False
    routes = group_direct_routes(group_id)
    if any(item.get("plan_id") == route.get("plan_id") for item in routes):
        return False
    routes = [*routes, copy.deepcopy(route)]
    if len(routes) > 100:
        routes = routes[-100:]
    state["direct_routes"] = routes
    state["updated_at"] = time.time()
    _save(state)
    return True


def update_group_organization_plan(group_id: str, plan_id: str, **fields) -> None:
    state = read_group(group_id)
    if state is None:
        return
    plans = group_organization_plans(group_id)
    for item in plans:
        if item["plan_id"] == plan_id:
            if (
                item.get("cleanup_status")
                and "status" in fields
                and not fields.get("runtime_interrupted")
            ):
                kept = {}
                for key, value in fields.items():
                    if key not in {"status", "error", "run_id", "run_owner"}:
                        kept[key] = value
                fields = kept
            item.update(copy.deepcopy(fields))
            break
    state["organization_plans"] = plans
    state["updated_at"] = time.time()
    _save(state)


def _save(state: dict) -> None:
    # Share the session deletion fence so a late writer cannot recreate its directory.
    with lifecycle.resource_lock("session", state["group_id"]):
        lifecycle.guard(state["group_id"])
        atomic_write(
            group_path(state["group_id"]), json.dumps(state, ensure_ascii=False)
        )


def _auto_reply_settings(value, current: dict) -> dict:
    """Merge a partial update; the judge model must resolve before it is saved."""
    if not isinstance(value, dict) or set(value) - {"enabled", "model_selection"}:
        raise GroupError(
            "BAD_REQUEST", "auto_reply only accepts enabled and model_selection"
        )
    settings = {
        "enabled": current.get("enabled", True) is not False,
        "model_selection": current.get("model_selection"),
    }
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise GroupError("BAD_REQUEST", "auto_reply.enabled must be a boolean")
        settings["enabled"] = value["enabled"]
    if "model_selection" in value:
        selection = value["model_selection"]
        if selection is not None:
            from agent_gateway.common.model_selection import ModelSelection
            from jiuwenswarm.server.runtime.model_routing_registry import (
                ModelSelectionResolver,
            )

            try:
                parsed = ModelSelection.model_validate(selection)
                ModelSelectionResolver().resolve(parsed)
            except Exception as exc:
                raise GroupError(
                    "BAD_REQUEST", "auto_reply.model_selection cannot be resolved"
                ) from exc
            selection = parsed.model_dump(exclude_none=True)
        settings["model_selection"] = selection
    return settings


def _text(value, name: str, *, empty=False, maximum=2000) -> str:
    if not isinstance(value, str):
        raise GroupError("BAD_REQUEST", f"invalid {name}")
    if len(value) > maximum:
        raise GroupError("BAD_REQUEST", f"invalid {name}")
    value = value.strip()
    if not empty and not value:
        raise GroupError("BAD_REQUEST", f"invalid {name}")
    return value


def _page(params: dict) -> tuple[int, int]:
    limit, offset = params.get("limit", 50), params.get("offset", 0)
    valid_limit = type(limit) is int and 1 <= limit <= 200
    valid_offset = type(offset) is int and offset >= 0
    if not valid_limit or not valid_offset:
        raise GroupError(
            "BAD_REQUEST", "limit must be 1..200 and offset must be nonnegative"
        )
    return limit, offset


def _public(state: dict) -> dict:
    keys = (
        "group_id",
        "session_id",
        "team_name",
        "name",
        "description",
        "members",
        "configs",
        "avatar",
        "created_at",
        "updated_at",
        "status",
    )
    result = {}
    for key in keys:
        result[key] = copy.deepcopy(state[key])
    from jiuwenswarm.server.runtime.group_auto_reply import AUTO_REPLY_FEATURE_ENABLED

    settings = state.get("auto_reply") or {}
    result["auto_reply"] = {
        "enabled": AUTO_REPLY_FEATURE_ENABLED and (settings.get("enabled") is True),
        "model_selection": copy.deepcopy(settings.get("model_selection")),
    }
    for member in result.get("members", []):
        definition = state.get("compiled", {}).get(member["member_name"], {})
        if member["kind"] == "colleague":
            member["avatar_url"] = definition.get("avatar_url", "")
            member["colleague_category"] = definition.get(
                "colleague_category", "custom"
            )
            member["is_default"] = definition.get("is_default", False)
        external = definition.get("member", {}).get("external_cli") or {}
        if external.get("cli_agent") in {"claude", "codex"}:
            member["cli_agent"] = external["cli_agent"]
    former_members = state.get("former_members")
    if isinstance(former_members, dict) and former_members:
        result["former_members"] = [
            copy.deepcopy(item)
            for item in former_members.values()
            if isinstance(item, dict) and item.get("member_name")
        ]
    else:
        result["former_members"] = []
    from jiuwenswarm.agents.swarm.group_route import public_routes

    result["organization_routes"] = public_routes(state["group_id"])
    return result


_FINISHED_EXECUTION_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "timed_out", "stopped"}
)


def _seconds(timestamp) -> float:
    """History timestamps are milliseconds; tolerate second-based values in older records."""
    value = float(timestamp or 0)
    return value / 1000 if value > 1e12 else value


def _cleared(at: float, cleared_at) -> bool:
    return isinstance(cleared_at, (int, float)) and at <= cleared_at


def _execution_cleared(record: dict, state: dict) -> bool:
    return record.get("status") in _FINISHED_EXECUTION_STATUSES and _cleared(
        _seconds(record.get("created_at")), state.get("history_cleared_at")
    )


def _with_file_overrides(execution: dict, state: dict) -> dict:
    overrides = state.get("file_overrides") or {}
    if not execution.get("attachments"):
        return execution
    return {
        **execution,
        "attachments": group_files.apply_file_overrides(
            execution["attachments"],
            overrides,
            group_files.attachment_record_time(execution),
        ),
    }


async def resolve_group_backend(state: dict):
    from openjiuwen.core.runner.runner import GLOBAL_RUNNER
    from jiuwenswarm.agents.harness.team.team_manager import (
        _runner_team_runtime_manager,
    )

    runtime = _runner_team_runtime_manager(GLOBAL_RUNNER)
    entry = await runtime.pool.get(state["team_name"])
    if entry is None or entry.current_session_id != state["session_id"]:
        return None
    return entry.agent.team_backend


class GroupService:
    def __init__(
        self, runtime, *, manager_factory=None, backend_resolver=resolve_group_backend
    ):
        if manager_factory is None:
            from jiuwenswarm.agents.harness.team import get_team_manager

            manager_factory = get_team_manager
        self.runtime = runtime
        self.manager_factory = manager_factory
        self.backend_resolver = backend_resolver

    @staticmethod
    def _authorized(group_id: str, user_id: str, channel_id: str) -> dict:
        state = read_group(group_id)
        if (
            state is None
            or state["user_id"] != user_id
            or state["channel_id"] != channel_id
        ):
            raise GroupError("NOT_FOUND", "group not found")
        return state

    def owned(self, group_id: str, user_id: str, channel_id: str) -> dict:
        state = self._authorized(group_id, user_id, channel_id)
        lifecycle.guard(group_id)
        if state["status"] == "deleting":
            raise GroupError("GROUP_BUSY", "group is being deleted")
        return state

    async def _compile(self, state: dict, members: list[dict]):
        seen_colleagues = set()
        for member in members:
            if not isinstance(member, dict) or set(member) - {
                "kind",
                "id",
                "member_name",
                "display_name",
                "description",
            }:
                raise GroupError("BAD_REQUEST", "invalid group member fields")
            if member.get("kind") == "colleague":
                if member.get("id") in seen_colleagues:
                    raise GroupError(
                        "ALREADY_EXISTS", "colleague is already in this group"
                    )
                seen_colleagues.add(member.get("id"))
        manager = self.manager_factory(state["channel_id"])
        spec = await manager.get_swarm_enriched_team_spec(
            session_id=state["session_id"],
            mode=state["mode"],
            project_dir=state.get("project_dir") or None,
            user_id=state["user_id"],
            channel_id=state["channel_id"],
            request_metadata={"mode": state["mode"], "group_members": members},
        )
        from jiuwenswarm.agents.swarm.group_chat import (
            RUN_TEAM,
            enabled_group_cli_kinds,
        )
        from jiuwenswarm.agents.swarm.group_execution import START_TASK

        enabled_cli = enabled_group_cli_kinds()
        compiled = {}
        for member in spec.predefined_members:
            if member.member_name not in {item["member_name"] for item in members}:
                continue
            external = getattr(member, "external_cli", None)
            if external is not None and member.member_name not in state.get(
                "compiled", {}
            ):
                if external.cli_agent not in enabled_cli:
                    raise GroupError("EXTERNAL_CLI_DISABLED", external.cli_agent)
            if member.role_type.value == "host_managed":
                previous = state.get("compiled", {}).get(member.member_name)
                if previous is not None:
                    # An existing colleague keeps its joined identity even if it is
                    # disabled or deleted later; only new colleagues are validated.
                    compiled[member.member_name] = previous
                    continue
                from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError
                from jiuwenswarm.server.jiuwenmate.service import PersistentAgentService

                source = next(
                    item
                    for item in members
                    if item["member_name"] == member.member_name
                )
                try:
                    colleague = PersistentAgentService.create_default().get_colleague(
                        "local", source["id"]
                    )
                except PersistentAgentError as exc:
                    raise GroupError("BAD_REQUEST", "colleague not found") from exc
                if not colleague.enabled:
                    raise GroupError("BAD_REQUEST", "colleague is disabled")
                identity = member.model_copy(
                    update={
                        "display_name": colleague.name,
                        "desc": colleague.description or "AI colleague",
                    }
                )
                compiled[member.member_name] = {
                    "member": identity.model_dump(mode="json"),
                    "template": None,
                    "description": colleague.description,
                    "joined_at": time.time(),
                    "avatar_url": colleague.avatar_url,
                    "colleague_category": colleague.category,
                    "is_default": colleague.is_default,
                }
                continue
            agent = spec.agents[member.member_name]
            template = copy.deepcopy(agent.agent_template_spec)
            if template is not None:
                template["tools"] = [
                    *template.get("tools", []),
                    *[
                        tool.model_dump(mode="json")
                        for tool in (agent.tools or [])
                        if getattr(tool, "type", None) in {RUN_TEAM, START_TASK}
                    ],
                ]
            compiled[member.member_name] = {
                "member": member.model_dump(mode="json"),
                "template": template,
            }
        return spec, compiled

    async def prepare_create(
        self, params: dict, *, user_id: str, channel_id: str, request_id: str
    ):
        global _group_creation_revision
        name = _text(params.get("name"), "name", maximum=200)
        description = _text(params.get("description", ""), "description", empty=True)
        create_token = _text(
            params.get("create_token") or request_id, "create_token", maximum=256
        )
        avatar = _text(params.get("avatar", ""), "avatar", maximum=4096, empty=True)
        configs = params.get("configs", {})
        if not isinstance(configs, dict):
            raise GroupError("BAD_REQUEST", "configs must be an object")
        configs = copy.deepcopy(configs)
        members = params.get("members", [])
        if not isinstance(members, list):
            raise GroupError("BAD_REQUEST", "members must be an array")
        await self.runtime.start()
        prepared = await self.runtime.prepare_session_create(
            SessionCreateInput(
                channel_id=channel_id,
                create_token=create_token,
                persist_session=True,
                persist_session_supplied=True,
                mode="team",
                team_hint=True,
                is_group_chat=True,
                title=name,
                user_id=user_id,
            )
        )
        group_id = prepared.result.session_id
        try:
            existing = read_group(group_id)
            if existing is not None:
                self.owned(group_id, user_id, channel_id)
                existing_config = (
                    existing["name"],
                    existing["description"],
                    [
                        _member_request_identity(member)
                        for member in existing["members"]
                    ],
                    existing["configs"],
                    existing["avatar"],
                )
                if existing_config != (
                    name,
                    description,
                    [_member_request_identity(member) for member in members],
                    configs,
                    avatar,
                ):
                    raise GroupError(
                        "CONFLICT", "create_token was used for a different group"
                    )
                return _public(existing), prepared, False
            now = time.time()
            state = {
                "group_id": group_id,
                "session_id": group_id,
                "team_name": "",
                "name": name,
                "description": description,
                "members": members,
                "configs": configs,
                "avatar": avatar,
                "user_id": user_id,
                "channel_id": channel_id,
                "mode": prepared.result.canonical_mode,
                "project_dir": prepared.result.project_dir,
                "created_at": now,
                "updated_at": now,
                "status": "ready",
                "receipts": {},
            }
            spec, compiled = await self._compile(state, members)
            state.update(
                team_name=spec.team_name,
                members=_compiled_roster(members, compiled),
                compiled=compiled,
                workspace_path=spec.workspace.root_path if spec.workspace else None,
            )
            update_session_metadata(
                session_id=group_id,
                group_members=state["members"],
                conversation_type="group_chat",
                team_name=spec.team_name,
                touch_last_message_at=False,
                sync_write=True,
            )
            _save(state)
            _group_creation_revision += 1
            return _public(state), prepared, True
        except BaseException:
            await self.runtime.abort_session_provision(prepared)
            raise

    def get(self, group_id, *, user_id, channel_id):
        from jiuwenswarm.server.runtime.group_questions import GroupQuestions

        return {
            **_public(self.owned(group_id, user_id, channel_id)),
            "pending_questions": GroupQuestions(group_id).pending(),
        }

    def list(self, params, *, user_id, channel_id):
        limit, offset = _page(params)
        groups = []
        for path in get_agent_sessions_dir().glob("*/group.json"):
            try:
                state = self.owned(path.parent.name, user_id, channel_id)
            except (GroupError, lifecycle.LifecycleError):
                continue
            groups.append(_public(state))
        groups.sort(
            key=lambda state: (state["updated_at"], state["group_id"]), reverse=True
        )
        page_end = offset + limit
        return {
            "groups": groups[offset:page_end],
            "total": len(groups),
            "limit": limit,
            "offset": offset,
        }

    async def update(self, group_id, params, *, user_id, channel_id):
        if "execution_control" in params:
            extra_fields = set(params) - {"group_id", "session_id", "execution_control"}
            if extra_fields:
                raise GroupError(
                    "BAD_REQUEST",
                    "execution_control cannot be combined with group metadata fields",
                )
            return await self.control_execution_task(
                group_id,
                params["execution_control"],
                user_id=user_id,
                channel_id=channel_id,
            )
        async with group_lock(group_id):
            state = self.owned(group_id, user_id, channel_id)
            if set(params) - {
                "group_id",
                "session_id",
                "name",
                "description",
                "avatar",
                "auto_reply",
            }:
                raise GroupError(
                    "BAD_REQUEST",
                    "group.update only accepts name, description, avatar and auto_reply",
                )
            if "auto_reply" in params:
                state["auto_reply"] = _auto_reply_settings(
                    params["auto_reply"], state.get("auto_reply") or {}
                )
            if "name" in params:
                state["name"] = _text(params["name"], "name", maximum=200)
            if "description" in params:
                state["description"] = _text(
                    params["description"], "description", empty=True
                )
            if "avatar" in params:
                state["avatar"] = _text(
                    params["avatar"], "avatar", maximum=4096, empty=True
                )
            state["updated_at"] = time.time()
            _save(state)
            update_session_metadata(
                session_id=group_id,
                title=state["name"],
                touch_last_message_at=False,
                sync_write=True,
            )
            return _public(state)

    async def control_execution_task(self, group_id, control, *, user_id, channel_id):
        state = self.owned(group_id, user_id, channel_id)
        if not isinstance(control, dict):
            raise GroupError("BAD_REQUEST", "execution_control must be an object")
        allowed = {"execution_id", "action"}
        if set(control) - allowed:
            raise GroupError(
                "BAD_REQUEST", "execution_control only accepts execution_id and action"
            )
        from jiuwenswarm.agents.swarm.group_task_control import control_execution_task

        execution = await control_execution_task(
            state,
            execution_id=control.get("execution_id"),
            action=control.get("action"),
        )
        return {"group_id": group_id, "execution": execution}

    async def add_member(self, group_id, params, *, user_id, channel_id, request_id):
        manager = self.manager_factory(channel_id)
        async with manager.get_startup_lock(group_id):
            async with group_lock(group_id):
                state = self.owned(group_id, user_id, channel_id)
                member = params.get("member")
                receipt_id = _text(
                    params.get("client_request_id", request_id),
                    "client_request_id",
                    maximum=256,
                )
                previous = state["receipts"].get(receipt_id)
                same_member = _member_request_identity(
                    previous
                ) == _member_request_identity(member)
                if previous is not None and not same_member:
                    raise GroupError(
                        "CONFLICT", "client_request_id was used for a different member"
                    )
                names = [item["member_name"] for item in state["members"]]
                if previous is None:
                    if isinstance(member, dict) and member.get("member_name") in names:
                        raise GroupError("ALREADY_EXISTS", "member_name already exists")
                    proposed = [*state["members"], member]
                    _, compiled = await self._compile(state, proposed)
                    backend = await self.backend_resolver(state)
                    if backend is not None and member.get("kind") != "colleague":
                        from jiuwenswarm.agents.swarm.group_chat import (
                            GROUP_MEMBER_TEMPLATE,
                        )

                        role = backend.group_chat_spec.agents.get("teammate")
                        if not any(
                            rail.type == GROUP_MEMBER_TEMPLATE
                            for rail in (role.rails or [])
                        ):
                            raise GroupError(
                                "GROUP_RESTART_REQUIRED",
                                "resume this group with the current runtime before adding members",
                            )
                        external = compiled[member["member_name"]]["member"].get(
                            "external_cli"
                        )
                        if external is not None:
                            requested = ExternalCliMemberSpec.model_validate(
                                compiled[member["member_name"]]["member"]
                            ).external_cli
                            from jiuwenswarm.agents.swarm.group_chat import (
                                cli_launch_config,
                            )

                            current = backend.external_cli_config(requested.cli_agent)
                            if current is None:
                                raise GroupError(
                                    "GROUP_RESTART_REQUIRED",
                                    f"CLI kind '{requested.cli_agent}' is not declared in the running group; "
                                    "the new CLI configuration requires a cold runtime recovery",
                                )
                            # A running kind config launches every later member of that kind.
                            if cli_launch_config(current) != cli_launch_config(
                                requested
                            ):
                                raise GroupError(
                                    "GROUP_RESTART_REQUIRED",
                                    "the new CLI configuration requires a cold runtime recovery; "
                                    "it cannot replace a running CLI configuration",
                                )
                            if requested.skills:
                                logger.warning(
                                    "Live CLI member %s joins group %s without its template skills",
                                    member["member_name"],
                                    group_id,
                                )
                    # Adding a member must not silently upgrade existing experts.
                    compiled = {**compiled, **state["compiled"]}
                    state.update(
                        members=_compiled_roster(proposed, compiled),
                        compiled=compiled,
                        updated_at=time.time(),
                    )
                    state["receipts"][receipt_id] = copy.deepcopy(member)
                    # Persist capabilities before exposing a routable DB identity.
                    _save(state)
                update_session_metadata(
                    session_id=group_id,
                    group_members=state["members"],
                    touch_last_message_at=False,
                    sync_write=True,
                )
                backend = await self.backend_resolver(state)
                if backend is not None:
                    await sync_group_roster(state, backend)
                registered = next(
                    (
                        item
                        for item in state["members"]
                        if item["member_name"] == member["member_name"]
                    ),
                    member,
                )
                return {
                    "group_id": group_id,
                    "member": registered,
                    "status": "registered",
                    "event_type": "group.member.added",
                }

    async def remove_member(
        self,
        group_id,
        params,
        *,
        user_id,
        channel_id,
        request_id,
        colleague_canceller=None,
    ):
        manager = self.manager_factory(channel_id)
        member_name = _text(params.get("member_name"), "member_name", maximum=256)
        receipt_id = _text(
            params.get("client_request_id", request_id),
            "client_request_id",
            maximum=256,
        )
        async with manager.get_startup_lock(group_id):
            affected_org_ids: list[str] = []
            async with group_lock(group_id):
                state = self.owned(group_id, user_id, channel_id)
                previous = state.get("remove_receipts", {}).get(receipt_id)
                if previous is not None:
                    if previous.get("member_name") != member_name:
                        raise GroupError(
                            "CONFLICT",
                            "client_request_id was used for a different member",
                        )
                    return {
                        "group_id": group_id,
                        "member_name": member_name,
                        "member": copy.deepcopy(previous),
                        "status": "removed",
                        "event_type": "group.member.removed",
                    }
                target = next(
                    (
                        item
                        for item in state["members"]
                        if item["member_name"] == member_name
                    ),
                    None,
                )
                if target is None:
                    raise GroupError("NOT_FOUND", "member not found in this group")
                if target.get("kind") == "agent_group":
                    affected_org_ids = list(
                        dict.fromkeys(
                            item["organization_id"]
                            for item in group_organization_teams(group_id)
                            if item.get("member_name") == member_name
                            and item.get("organization_id")
                        )
                    )

            # Dissolve active organizations involving this expert team before removing it from roster.
            if affected_org_ids:
                from jiuwenswarm.agents.swarm.group_org_bootstrap import (
                    _dissolve_group_organization,
                )

                for org_id in affected_org_ids:
                    try:
                        await _dissolve_group_organization(group_id, org_id)
                    except Exception:
                        logger.warning(
                            "Failed to dissolve organization %s while removing member %s from group %s",
                            org_id,
                            member_name,
                            group_id,
                            exc_info=True,
                        )
            if target.get("kind") == "agent_group":
                from jiuwenswarm.agents.swarm import group_route

                for plan_id, route in list(group_route.routes(group_id).items()):
                    if route.get("status") not in {"completed", "failed"} and (
                        route.get("owner_member") == member_name
                        or member_name in (route.get("members") or [])
                    ):
                        try:
                            await group_route.set_status(group_id, plan_id, "failed")
                        except Exception:
                            logger.warning(
                                "Failed to mark organization route %s failed while removing %s",
                                plan_id,
                                member_name,
                                exc_info=True,
                            )

            async with group_lock(group_id):
                state = self.owned(group_id, user_id, channel_id)
                previous = state.get("remove_receipts", {}).get(receipt_id)
                if previous is not None:
                    return {
                        "group_id": group_id,
                        "member_name": member_name,
                        "member": copy.deepcopy(previous),
                        "status": "removed",
                        "event_type": "group.member.removed",
                    }
                target = next(
                    (
                        item
                        for item in state["members"]
                        if item["member_name"] == member_name
                    ),
                    None,
                )
                if target is None:
                    raise GroupError("NOT_FOUND", "member not found in this group")
                definition = state.get("compiled", {}).get(member_name, {})
                removed = copy.deepcopy(target)
                if removed.get("kind") == "colleague":
                    removed["avatar_url"] = definition.get("avatar_url", "")
                    removed["colleague_category"] = definition.get(
                        "colleague_category", "custom"
                    )
                    removed["is_default"] = definition.get("is_default", False)
                external = definition.get("member", {}).get("external_cli") or {}
                if external.get("cli_agent") in {"claude", "codex"}:
                    removed["cli_agent"] = external["cli_agent"]
                state["members"] = [
                    item
                    for item in state["members"]
                    if item["member_name"] != member_name
                ]
                state.get("compiled", {}).pop(member_name, None)
                former = state.setdefault("former_members", {})
                former[member_name] = copy.deepcopy(removed)
                state.setdefault("remove_receipts", {})[receipt_id] = copy.deepcopy(
                    removed
                )
                state["updated_at"] = time.time()
                _save(state)
                update_session_metadata(
                    session_id=group_id,
                    group_members=state["members"],
                    touch_last_message_at=False,
                    sync_write=True,
                )

            # Clean up in-flight executions, private team sessions, and pending questions.
            from jiuwenswarm.agents.swarm.group_chat import cancel_waiting_runs
            from jiuwenswarm.server.runtime.group_execution import GroupExecutions
            from jiuwenswarm.server.runtime.group_questions import GroupQuestions

            executions = GroupExecutions(group_id)
            cancelled_executions = await executions.cancel_for_member(member_name)
            # Failed runs also retain a restart handle until the member leaves.
            await cancel_waiting_runs(
                [
                    eid
                    for eid, record in executions.read().items()
                    if record.get("member_name") == member_name
                ]
            )
            if cancelled_executions:
                for execution in cancelled_executions:
                    child_session = execution.get("team_session_id")
                    if child_session:
                        try:
                            await manager.stop_session_runtime(
                                child_session,
                                reason="group.member.remove.private",
                            )
                        except Exception:
                            logger.warning(
                                "Failed to stop private session %s while removing member %s",
                                child_session,
                                member_name,
                                exc_info=True,
                            )
            await GroupQuestions(group_id).cancel_for_member(member_name)

            # Shut down live core member identity if the group runtime is currently active.
            backend = await self.backend_resolver(state)
            if backend is not None:
                token = set_session_id(state["session_id"])
                try:
                    await backend.db.initialize()
                    existing_member = await backend.db.member.get_member(
                        member_name, backend.team_name
                    )
                    if existing_member is not None:
                        result = await backend.shutdown_member(member_name, force=True)
                        if not result.ok:
                            logger.warning(
                                "Core shutdown_member returned failure group=%s member=%s reason=%s",
                                group_id,
                                member_name,
                                result.reason,
                            )
                        elif removed.get("kind") != "colleague":
                            display_name = removed.get("display_name") or member_name
                            await backend.message_manager.send_message(
                                content=f"Group member left: {display_name} ({member_name}).",
                                to_member_name=backend.leader_member_name,
                                from_member_name="user",
                            )
                except Exception:
                    logger.warning(
                        "Failed to shut down live group member group=%s member=%s",
                        group_id,
                        member_name,
                        exc_info=True,
                    )
                finally:
                    reset_session_id(token)

            if removed.get("kind") == "colleague" and callable(colleague_canceller):
                try:
                    await colleague_canceller(group_id, removed["id"], member_name)
                except Exception:
                    logger.warning(
                        "Failed to cancel SwarmChat colleague requests group=%s member=%s",
                        group_id,
                        member_name,
                        exc_info=True,
                    )

            try:
                from jiuwenswarm.server.gateway_push.transport import (
                    WebSocketGatewayPushTransport,
                )

                await WebSocketGatewayPushTransport().send_push(
                    {
                        "request_id": request_id,
                        "session_id": group_id,
                        "channel_id": channel_id,
                        "is_complete": False,
                        "payload": {
                            "event_type": "group.member.removed",
                            "group_id": group_id,
                            "session_id": group_id,
                            "member_name": member_name,
                            "member": removed,
                        },
                    }
                )
            except Exception:
                logger.warning(
                    "Group member removal push failed group=%s member=%s",
                    group_id,
                    member_name,
                    exc_info=True,
                )

            return {
                "group_id": group_id,
                "member_name": member_name,
                "member": removed,
                "status": "removed",
                "event_type": "group.member.removed",
            }

    async def history(self, group_id, params, *, user_id, channel_id):
        state = self.owned(group_id, user_id, channel_id)
        limit, offset = _page(params)
        cleared_at = state.get("history_cleared_at")
        messages = [
            message
            for message in await self._messages(state)
            if not _cleared(_seconds(message.timestamp), cleared_at)
        ]
        overrides = state.get("file_overrides") or {}
        page = []
        for message in messages[offset : offset + limit]:
            item = message.model_dump(mode="json")
            item["attachments"] = group_files.apply_file_overrides(
                item.get("attachments"),
                overrides,
                group_files.attachment_record_time(item),
            )
            page.append(item)
        page_end = offset + limit
        from jiuwenswarm.server.runtime.group_auto_reply import public_records

        return {
            "group_id": group_id,
            "auto_replies": public_records(state),
            "messages": page,
            "total": len(messages),
            "limit": limit,
            "offset": offset,
            "next_offset": page_end if page_end < len(messages) else None,
        }

    async def public_messages(self, group_id: str, *, user_id: str, channel_id: str):
        """Read visible public messages through the group's ownership boundary."""
        state = self.owned(group_id, user_id, channel_id)
        # Colleague reads are frequent; read the core table without rewriting history.jsonl.
        messages = await self._messages(state, project=False)
        cleared_at = state.get("history_cleared_at")
        return [
            message
            for message in messages
            if not _cleared(_seconds(message.timestamp), cleared_at)
        ]

    async def _messages(self, state, *, project: bool = True):
        group_id = state["group_id"]
        backend = await self.backend_resolver(state)
        if backend is not None:
            database = getattr(backend, "db", None)
            initialize = getattr(database, "initialize", None)
            if callable(initialize):
                await initialize()
            token = set_session_id(state["session_id"])
            try:
                if project:
                    messages = await sync_history(
                        await backend.group_conversation(), backend.message_manager
                    )
                else:
                    from openjiuwen.agent_teams.group_chat.handler import (
                        conversation_message,
                        group_metadata,
                    )

                    rows = await backend.db.message.get_team_messages(
                        backend.team_name, broadcast=True
                    )
                    messages = [
                        conversation_message(row, state["session_id"])
                        for row in rows
                        if group_metadata(row)
                    ]
            finally:
                reset_session_id(token)
        else:
            path = GroupConversationLog(
                state["team_name"], group_id, workspace_path=state.get("workspace_path")
            ).history_path
            lines = (
                path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            )
            messages = [
                ConversationMessage.model_validate_json(line)
                for line in lines
                if line.strip()
            ]
        if any(
            m.team_name != state["team_name"] or m.session_id != group_id
            for m in messages
        ):
            raise GroupError("GROUP_CORRUPT", "history scope does not match group")
        messages.sort(key=lambda message: (message.timestamp, message.message_id))
        return messages

    async def clear_history(self, group_id, *, user_id, channel_id):
        """Hide everything published so far; active task cards stay visible until they finish."""
        async with group_lock(group_id):
            state = self.owned(group_id, user_id, channel_id)
            state["history_cleared_at"] = time.time()
            _save(state)
        return {
            "group_id": group_id,
            "cleared": True,
            "history_cleared_at": state["history_cleared_at"],
        }

    async def _attachment_paths(self, state) -> set[str]:
        from jiuwenswarm.server.runtime.group_execution import GroupExecutions

        messages = [
            message.model_dump(mode="json") for message in await self._messages(state)
        ]
        executions = list(GroupExecutions(state["group_id"]).read().values())
        return group_files.group_attachment_paths(
            messages, executions, state.get("file_overrides")
        )

    async def _owned_file(self, group_id, params, *, user_id, channel_id):
        state = self.owned(group_id, user_id, channel_id)
        path = group_files.validate_file_path(params.get("path"))
        if path not in await self._attachment_paths(state):
            raise GroupError("NOT_FOUND", "file not found in this group")
        return state, path

    async def file_rename(self, group_id, params, *, user_id, channel_id):
        name = group_files.validate_file_name(params.get("name"))
        async with group_lock(group_id):
            state, path = await self._owned_file(
                group_id, params, user_id=user_id, channel_id=channel_id
            )
            try:
                target = group_files.rename_workspace_file(
                    state["team_name"], path, name
                )
            except FileExistsError as exc:
                raise GroupError(
                    "FILE_EXISTS", "A file with that name already exists"
                ) from exc
            except FileNotFoundError as exc:
                raise GroupError("NOT_FOUND", "The file no longer exists") from exc
            except PermissionError as exc:
                raise GroupError(
                    "PERMISSION_DENIED", "Permission denied while renaming the file"
                ) from exc
            except ValueError as exc:
                raise GroupError("FILE_RENAME_FORBIDDEN", str(exc)) from exc
            except OSError as exc:
                raise GroupError(
                    "FILE_RENAME_FAILED",
                    f"Could not rename file: {exc.strerror or exc}",
                ) from exc
            overrides = group_files.record_rename(state, path, name, str(target))
            try:
                _save(state)
            except Exception as exc:
                if str(target) != path:
                    try:
                        group_files.move_file(target, Path(path))
                    except OSError as rollback_error:
                        raise GroupError(
                            "FILE_RENAME_FAILED",
                            f"Could not save the rename or restore it; file is at {target}",
                        ) from rollback_error
                raise GroupError(
                    "FILE_RENAME_FAILED",
                    "Could not save the rename; the original file was restored",
                ) from exc
        return {
            "group_id": group_id,
            "path": str(target),
            "old_path": path,
            "name": name,
            "file_overrides": overrides,
        }

    async def file_delete(self, group_id, params, *, user_id, channel_id):
        async with group_lock(group_id):
            state, path = await self._owned_file(
                group_id, params, user_id=user_id, channel_id=channel_id
            )
            overrides = group_files.record_delete(state, path)
            # Persist the hidden state first so a failed unlink never resurfaces the file.
            _save(state)
            removed = group_files.remove_workspace_file(state["team_name"], path)
        return {
            "group_id": group_id,
            "path": path,
            "deleted": True,
            "file_removed": removed,
            "file_overrides": overrides,
        }

    async def prepare_task(self, group_id, params, *, user_id, channel_id, request_id):
        from jiuwenswarm.agents.swarm.group_execution import TASK_POLICY
        from jiuwenswarm.server.runtime.group_execution import GroupExecutions

        group = self.owned(group_id, user_id, channel_id)
        members = params.get("mentions", [])
        colleague_names = {
            member["member_name"]
            for member in group["members"]
            if member["kind"] == "colleague"
        }
        if isinstance(members, list) and any(
            name in colleague_names for name in members if isinstance(name, str)
        ):
            raise GroupError(
                "BAD_REQUEST",
                "AI colleagues support chat mentions rather than group task cards",
            )
        if not isinstance(members, list):
            raise GroupError("BAD_REQUEST", "task mentions must be an array")
        backend = await self.backend_resolver(group)
        if backend is not None:
            agents = backend.group_chat_spec.agents
            for name in members:
                if not isinstance(name, str):
                    raise GroupError("BAD_REQUEST", "task members must be strings")
                agent = agents.get(name) or agents.get("teammate")
                rails = agent.rails if agent is not None else []
                if not any(
                    getattr(rail, "type", None) == TASK_POLICY for rail in (rails or [])
                ):
                    raise GroupError(
                        "GROUP_RESTART_REQUIRED",
                        "task lifecycle policy requires cold recovery",
                    )
        return await GroupExecutions(group_id).create(
            params.get("mentions", []),
            params.get("query"),
            params.get("client_message_id") or request_id,
            defer_card=True,
        )

    async def execution_list(self, group_id, params, *, user_id, channel_id):
        from jiuwenswarm.server.runtime.group_execution import (
            GroupExecutions,
            public_execution,
        )

        state = self.owned(group_id, user_id, channel_id)
        limit, offset = _page(params)
        store = GroupExecutions(group_id)
        await store.reconcile()
        records = []
        for record in store.read().values():
            if record.get("presentation", "card") == "card" and not _execution_cleared(
                record, state
            ):
                records.append(record)
        records.sort(key=lambda item: (item["created_at"], item["execution_id"]))
        page_end = offset + limit
        return {
            "group_id": group_id,
            "executions": [
                _with_file_overrides(public_execution(item), state)
                for item in records[offset:page_end]
            ],
            "total": len(records),
            "limit": limit,
            "offset": offset,
        }

    async def execution_get(self, group_id, params, *, user_id, channel_id):
        from jiuwenswarm.server.runtime.group_execution import (
            GroupExecutions,
            public_execution,
        )

        state = self.owned(group_id, user_id, channel_id)
        execution_id = _text(params.get("execution_id"), "execution_id", maximum=256)
        store = GroupExecutions(group_id)
        await store.reconcile()
        record = store.get(execution_id)
        if record.get("presentation", "card") != "card" or _execution_cleared(
            record, state
        ):
            raise GroupError("NOT_FOUND", "task card not found")
        return {
            "group_id": group_id,
            **_with_file_overrides(public_execution(record), state),
        }

    async def delete(self, group_id, *, user_id, channel_id):
        validate_session_id(group_id)
        async with group_lock(f"delete-{group_id}"):
            async with group_lock(group_id):
                state = self._authorized(group_id, user_id, channel_id)
                if state["status"] != "deleting":
                    lifecycle.guard(group_id)
                    state["status"] = "deleting"
                    _save(state)
            try:
                from jiuwenswarm.agents.swarm.group_chat import cancel_waiting_runs
                from jiuwenswarm.server.runtime.group_execution import GroupExecutions

                executions = GroupExecutions(group_id).read()
                # A queued run would otherwise start once the running one stops below.
                await cancel_waiting_runs(list(executions))
                for execution in executions.values():
                    child_session = execution.get("team_session_id")
                    if child_session:
                        await self.manager_factory(channel_id).stop_session_runtime(
                            child_session,
                            reason="group.delete.private",
                        )
                if group_organization_teams(group_id):
                    from jiuwenswarm.agents.swarm.group_org_bootstrap import (
                        dissolve_group_organization,
                    )

                    await dissolve_group_organization(group_id)
                await self.manager_factory(channel_id).stop_session_runtime(
                    group_id, reason="group.delete"
                )
                log = GroupConversationLog(
                    state["team_name"],
                    group_id,
                    workspace_path=state.get("workspace_path"),
                )
                from jiuwenswarm.agents.swarm.group_chat import group_runs_dir

                runs_dir = group_runs_dir(state["team_name"])
                run_files = [
                    *(log.history_path.parent / "team-runs").glob("*.json"),
                    *runs_dir.glob("*.json"),
                ]
                removed_teams = set()
                for path in run_files:
                    run = json.loads(path.read_text(encoding="utf-8"))
                    identity = (run.get("team_name"), run.get("session_id"))
                    if identity in removed_teams:
                        continue
                    if run.get("team_name") and run.get("session_id"):
                        await self.manager_factory(channel_id).stop_session_runtime(
                            run["session_id"],
                            reason="group.delete.private",
                        )
                        removed = await Runner.delete_agent_team(
                            team_name=run["team_name"],
                            session_ids=[run["session_id"]],
                            force=True,
                        )
                        if removed:
                            removed_teams.add(identity)
                        if not removed:
                            raise GroupError(
                                "DELETE_FAILED",
                                "private expert team could not be deleted",
                            )
                result = await self.runtime.delete_session(
                    channel_id=channel_id, session_id=group_id
                )
                if not result.ok:
                    raise GroupError(
                        result.error_code or "DELETE_FAILED",
                        result.error_message or "group deletion failed",
                    )
                # Run state lives outside the history directory that the session delete removes.
                shutil.rmtree(runs_dir, ignore_errors=True)
                async with group_lock(group_id):
                    group_path(group_id).unlink(missing_ok=True)
                return {"group_id": group_id, "deleted": True}
            except BaseException:
                async with group_lock(group_id):
                    if group_path(group_id).exists():
                        state["status"] = "ready"
                        try:
                            _save(state)
                        except lifecycle.LifecycleError:
                            # A pending Runtime deletion owns the fence; retain its recovery marker.
                            logger.info(
                                "group deletion remains fenced for recovery: %s",
                                group_id,
                            )
                raise


async def sync_group_roster(state: dict, backend) -> None:
    """Register persisted members without modifying the running immutable spec."""
    if backend.conversation_mode != "group_chat":
        raise GroupError("MODE_MISMATCH", "group requires a group_chat runtime")
    token = set_session_id(state["session_id"])
    try:
        await backend.db.initialize()
        if await backend.db.team.get_team(backend.team_name) is None:
            await backend.build_team(
                display_name=state["name"],
                desc=state["description"],
                leader_display_name=backend.leader_member_name,
                leader_desc="",
            )
        for name, definition in state["compiled"].items():
            if await backend.db.member.get_member(name, backend.team_name) is not None:
                continue
            raw = definition["member"]
            if raw.get("role_type") == "host_managed":
                result = await backend.spawn_host_managed_member(
                    member_name=name,
                    display_name=raw["display_name"],
                    desc=raw.get("desc", ""),
                )
                if not result.ok:
                    raise GroupError("MEMBER_REGISTRATION_FAILED", result.reason)
                continue
            is_model_group = (
                callable(getattr(backend, "is_model_group_pool", None))
                and backend.is_model_group_pool()
            )
            requested_model = (
                "*"
                if is_model_group and "external_cli" not in raw
                else raw.get("model_name")
            )
            common = {
                "member_name": name,
                "display_name": raw["display_name"],
                "desc": raw["desc"],
                "prompt": raw["prompt"],
                "allocation": backend.allocate_model(requested_model),
            }
            if "external_cli" in raw:
                member = ExternalCliMemberSpec.model_validate(raw)
                predefined = any(
                    m.member_name == name and isinstance(m, ExternalCliMemberSpec)
                    for m in backend.group_chat_spec.predefined_members
                )
                if predefined:
                    result = await backend.spawn_member(
                        **common,
                        role=TeamRole.EXTERNAL_CLI,
                        mode=backend.teammate_mode,
                        cli_agent=member.external_cli.cli_agent,
                        agent_card=AgentCard(
                            id=f"{backend.team_name}_{name}",
                            name=raw["display_name"],
                            description=raw["desc"],
                        ),
                    )
                    await backend.restore_external_cli_specs_from_db()
                else:
                    result = await backend.spawn_external_cli_agent(
                        **common, cli_agent=member.external_cli.cli_agent
                    )
            else:
                result = await backend.spawn_member(
                    **common,
                    mode=backend.teammate_mode,
                    agent_card=AgentCard(
                        id=f"{backend.team_name}_{name}",
                        name=raw["display_name"],
                        description=raw["desc"],
                    ),
                )
            if not result.ok:
                raise GroupError("MEMBER_REGISTRATION_FAILED", result.reason)
            await backend.message_manager.send_message(
                content=f"Group member joined: {raw['display_name']} ({name}).",
                to_member_name=backend.leader_member_name,
                from_member_name="user",
            )
    finally:
        reset_session_id(token)
