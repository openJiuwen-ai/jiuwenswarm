# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared AgentGroup availability and organization-only uninstall cleanup."""

from __future__ import annotations

from typing import Any
import logging

logger = logging.getLogger(__name__)


def _team_package_name(team_id: str, agent_group_name: str = "") -> str:
    if agent_group_name:
        return agent_group_name
    try:
        from jiuwenswarm.server.runtime.team_organization_identity_store import load_organization_team_identity

        return load_organization_team_identity(team_id).get("agent_group_name", "")
    except Exception as exc:
        logger.warning("Cannot resolve organization package identity for %s: %s", team_id, exc)
        return ""


def team_package_availability(team_id: str, agent_group_name: str = "") -> dict[str, Any]:
    from jiuwenswarm.server.runtime.extension_package_manager import resolve_agent_group_dir
    group = _team_package_name(team_id, agent_group_name)
    if not group:
        # Ordinary teams, Summary Teams, and legacy records without reliable
        # package identity must not be disabled based on a display-name guess.
        return {}
    try:
        resolve_agent_group_dir(group)
    except (ValueError, OSError) as exc:
        return {
            "agent_group_name": group, "available": False,
            "unavailable_reason": getattr(exc, "code", "AGENT_GROUP_UNAVAILABLE"),
        }
    except Exception as exc:
        logger.warning("Cannot probe organization package %s for %s: %s", group, team_id, exc)
        return {
            "agent_group_name": group, "available": False,
            "unavailable_reason": "AGENT_GROUP_UNAVAILABLE",
        }
    return {"agent_group_name": group, "available": True}


async def uninstall_organization_agent_group(params: dict[str, Any]) -> None:
    """Uninstall the definition and stop its organization instances, preserving history."""
    from openjiuwen.core.runner.runner import GLOBAL_RUNNER
    from jiuwenswarm.server.runtime import extension_package_manager as packages
    from jiuwenswarm.server.runtime.organization_execution import stopping_teams

    identifier = params.get("id") if params.get("id") not in (None, "") else params.get("name")
    group = packages.resolve_equipment_runtime_id("agent_groups", identifier)
    # No runtime is stopped if filesystem/catalog removal fails.
    packages.uninstall_agent_group(params)
    from jiuwenswarm.agents.harness.common.memory.team_memory_members import revoke_expert_group_memory

    try:
        await revoke_expert_group_memory(group)
    except Exception:
        logger.exception("Could not revoke memory membership for uninstalled package %s", group)
    runtime = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
    if runtime is None:
        return
    by_session: dict[str, set[str]] = {}
    for info in await runtime.pool.list_all_info():
        entry = await runtime.pool.get(info.team_name)
        if entry is None:
            continue
        metadata = getattr(getattr(entry.agent, "spec", None), "metadata", None) or {}
        team_group = _team_package_name(info.team_name, metadata.get("agent_group_name", ""))
        if team_group != group:
            continue
        # Organization expert Teams and the session's own AgentGroup Team share
        # the same package identity. Both must be stopped; only the teardown
        # path differs (see below).
        by_session.setdefault(entry.current_session_id, set()).add(info.team_name)
    for session_id, team_ids in by_session.items():
        current_team = _current_session_team_name(session_id)
        async with stopping_teams(session_id, team_ids):
            if current_team and current_team in team_ids:
                # The session's own Team owns the persistent stream and the
                # ``_initialized_sessions`` marker. A raw pool stop would leave
                # those behind, so the next message (even after a reinstall)
                # would be treated as a follow-up of a dead runtime.
                if await _stop_current_session_team(
                    session_id, group=group, current_team=current_team
                ):
                    team_ids = set(team_ids)
                    team_ids.discard(current_team)
            for team_id in sorted(team_ids):
                try:
                    await runtime.stop_team(team_name=team_id, session_id=session_id)
                except Exception as exc:
                    logger.warning(
                        "Package %s was uninstalled, but stopping Team %s in session %s failed: %s",
                        group, team_id, session_id, exc,
                    )


def _current_session_team_name(session_id: str) -> str:
    """Resolve the Team that owns ``session_id``'s runtime and stream markers."""
    try:
        from jiuwenswarm.agents.harness.team import get_team_manager

        active = str(get_team_manager().get_active_team_name(session_id) or "").strip()
        if active:
            return active
    except Exception as exc:
        logger.debug("Cannot read active Team name for session %s: %s", session_id, exc)
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        return str((get_session_metadata(session_id) or {}).get("team_name") or "").strip()
    except Exception as exc:
        logger.warning("Cannot read session Team binding for %s: %s", session_id, exc)
        return ""


async def _stop_current_session_team(
    session_id: str, *, group: str, current_team: str
) -> bool:
    """Stop the session's own Team through the full TeamManager teardown."""
    try:
        from jiuwenswarm.agents.harness.team import get_team_manager

        stopped = await get_team_manager().stop_session_runtime(
            session_id, reason="agent_group_uninstalled"
        )
    except Exception as exc:
        logger.warning(
            "Package %s was uninstalled, but stopping the session Team %s "
            "for session %s failed: %s",
            group,
            current_team,
            session_id,
            exc,
        )
        return False
    if stopped:
        logger.info(
            "Package %s was uninstalled, session Team %s stopped for session %s",
            group,
            current_team,
            session_id,
        )
    return bool(stopped)
