# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check the existing Team's approval mode before admitting new Plan work."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.permission_mode import is_auto_permission_enabled
from jiuwenswarm.common.team_runtime_registry import get_existing_team_manager
from jiuwenswarm.server.runtime.session import lifecycle


class TeamPlanAdmissionError(ValueError):
    """The current Team cannot safely start Plan work."""


class _ApprovalSnapshot(NamedTuple):
    mode: str | None
    mode_revision: int | None
    stored_team_name: str | None
    runtime_owner: Any
    live_team_name: str | None
    binding_status: str | None
    auto_enabled: bool
    scopes: tuple[tuple[Any, ...] | None, ...]
    leader_identity: int | None


def _snapshot(session_id: str) -> _ApprovalSnapshot:
    meta = lifecycle.raw_metadata(session_id) or {}
    manager = get_existing_team_manager()
    binding = (manager.get_runtime_team_snapshot().get(session_id) or {}) if manager is not None else {}
    live = manager.get_smart_permission_session(session_id) if manager is not None else None
    paused = manager.get_paused_smart_permission_session(session_id) if manager is not None else None
    cutover = manager.get_smart_permission_cutover(session_id) if manager is not None else None
    leader = manager.get_team_agent(session_id) if manager is not None else None
    return _ApprovalSnapshot(
        mode=meta.get("mode"),
        mode_revision=meta.get("mode_revision"),
        stored_team_name=meta.get("team_name"),
        runtime_owner=lifecycle.state("session", session_id).get("runtime_owner"),
        live_team_name=binding.get("team_name"),
        binding_status=binding.get("state"),
        auto_enabled=is_auto_permission_enabled(get_config().get("permissions", {})),
        scopes=tuple(
            None if state is None else (
                id(state), state.team_name, state.generation, getattr(state, "revision", None),
            )
            for state in (live, paused, cutover)
        ),
        leader_identity=id(leader) if leader is not None else None,
    )


async def prepare_team_plan_admission(
    session_id: str, current_identity: Callable[[], Any],
) -> Callable[[], None]:
    """Return a synchronous recheck suitable for the existing mode CAS."""
    try:
        snapshot = _snapshot(session_id)
        identity = current_identity()
        await _check_approval_mode(session_id, snapshot)
    except TeamPlanAdmissionError:
        raise
    except Exception as exc:
        raise TeamPlanAdmissionError("Could not verify Team approvals for Plan. Retry the request.") from exc

    def recheck() -> None:
        try:
            unchanged = snapshot == _snapshot(session_id) and identity == current_identity()
        except Exception as exc:
            raise TeamPlanAdmissionError("Could not recheck Team approval ownership. Retry the request.") from exc
        if not unchanged:
            raise TeamPlanAdmissionError("Team approval ownership or mode changed. Retry the request.")

    recheck()
    return recheck


async def _check_approval_mode(session_id: str, snapshot: _ApprovalSnapshot) -> None:
    stored_name, live_name = snapshot.stored_team_name, snapshot.live_team_name
    if stored_name and live_name and stored_name != live_name:
        raise TeamPlanAdmissionError("The Team binding changed. Retry the request.")
    team_name = stored_name or live_name
    for scope in snapshot.scopes:
        if scope is not None:
            if scope[1] and team_name and scope[1] != team_name:
                raise TeamPlanAdmissionError("The Team approval binding changed. Retry the request.")
            raise TeamPlanAdmissionError("Finish Team Smart approvals before entering Plan.")

    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION

    manager = get_existing_team_manager()
    if manager is not None and snapshot.binding_status == "active":
        leader = manager.get_team_agent(session_id)
        spec = getattr(leader, "spec", None)
        if spec is not None and spec.team_name == team_name:
            extras = getattr(spec.build_context, "extras", None) or {}
            if extras.get("swarm.team_smart_permission_session") is not None:
                raise TeamPlanAdmissionError("Finish Team Smart approvals before entering Plan.")
            leader_spec = spec.agents.get("leader")
            if leader_spec is not None and (
                "swarm.team_ordinary_approval_specs" in extras
                or all(
                    rail.type != TEAM_PERMISSION or rail.params.get("team_smart", False) is False
                    for rail in (leader_spec.rails or ())
                )
            ):
                return
    await _check_persisted_approval_mode(session_id, team_name, snapshot.auto_enabled)


async def _read_team_state(session_id: str) -> Mapping[str, Any]:
    from openjiuwen.core.session import Config
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer
    from openjiuwen.core.session.internal.agent_team import AgentTeamSession

    from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer
    from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import _checkpoint_reader

    writer = CheckpointerFactory.get_checkpointer()
    delegate = writer.delegate if isinstance(writer, ContextCheckpointer) else writer
    session = AgentTeamSession(session_id=session_id, team_id="agent_team", config=Config(), checkpointer=delegate)
    if isinstance(delegate, InMemoryCheckpointer):
        storage = delegate._agent_team_stores.get(session_id)  # pylint: disable=protected-access
        if storage is None:
            return {}
        await storage.recover(session)
        values = session.state().get_global(None)
    else:
        reader = _checkpoint_reader()
        storage = reader._agent_team_storage  # pylint: disable=protected-access
        keys = storage._build_state_keys(session_id, session.team_id())  # pylint: disable=protected-access
        dump_type, blob = await reader._kv_store.mget(list(keys))  # pylint: disable=protected-access
        if dump_type is None and blob is None:
            return {}
        values = storage._deserialize_state(dump_type, blob)  # pylint: disable=protected-access
    if not isinstance(values, Mapping):
        raise TeamPlanAdmissionError("Could not verify the Team checkpoint for Plan.")
    return values


async def _check_persisted_approval_mode(session_id: str, team_name: str | None, auto_enabled: bool) -> None:
    from openjiuwen.agent_teams.runtime.metadata import TEAMS_KEY, read_team_namespace
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec

    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION
    from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import (
        CUTOVER_KEY,
        _validate_cutover_capsule,
    )

    values = await _read_team_state(session_id)
    teams = values.get(TEAMS_KEY, {})
    if not isinstance(teams, dict):
        raise TeamPlanAdmissionError("Could not verify the Team checkpoint for Plan.")
    if not team_name:
        if not teams and CUTOVER_KEY not in values:
            return
        if len(teams) != 1:
            raise TeamPlanAdmissionError("Could not verify the Team binding for Plan.")
        team_name = next(iter(teams))
    namespace = read_team_namespace(SimpleNamespace(get_state=values.get), team_name)
    spec = namespace.get("spec") if namespace is not None else None
    if not isinstance(spec, dict) or spec.get("team_name") != team_name:
        raise TeamPlanAdmissionError("Could not verify the Team specification for Plan.")
    leader = spec["agents"]["leader"]
    if "rails" not in leader:
        raise TeamPlanAdmissionError("Could not verify the Team approval rails for Plan.")
    validated_spec = TeamAgentSpec.model_validate(spec)
    rails = [] if leader["rails"] is None else leader["rails"]
    if not isinstance(rails, list) or any(not isinstance(rail.get("type"), str) for rail in rails):
        raise TeamPlanAdmissionError("Could not verify the Team approval rails for Plan.")
    smart_flags = [
        (rail.get("params") or {}).get("team_smart", False) for rail in rails
        if rail["type"] == TEAM_PERMISSION
    ]
    if any(not isinstance(flag, bool) for flag in smart_flags):
        raise TeamPlanAdmissionError("Could not verify the Team approval mode for Plan.")
    capsule = _validate_cutover_capsule(values.get(CUTOVER_KEY), session_id, team_name)
    has_pending_cutover = capsule is not None and capsule["phase"] != "completed"
    has_smart_rails = any(smart_flags)
    if has_pending_cutover or (has_smart_rails and auto_enabled):
        raise TeamPlanAdmissionError("Finish Team Smart approvals before entering Plan.")
    if has_smart_rails:
        await _check_ordinary_recovery(session_id, team_name, namespace, validated_spec, leader)


async def _check_ordinary_recovery(session_id, team_name, namespace, spec, leader) -> None:
    from openjiuwen.agent_teams.context import reset_session_id, set_session_id
    from openjiuwen.agent_teams.spawn.shared_resources import get_shared_db
    from openjiuwen.agent_teams.tools.database.engine import DbSessions
    from openjiuwen.agent_teams.tools.database.member_dao import MemberDao
    from openjiuwen.agent_teams.tools.database.team_dao import TeamDao
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import _assert_ordinary_roster_clear

    config = spec.resolve_db_config()
    db = get_shared_db(config)
    token = set_session_id(session_id)
    try:
        if db.team is not None and db.member is not None:
            await _assert_ordinary_roster_clear(db, session_id, team_name, namespace, leader, readonly=True)
            return
        if config.db_type != "sqlite":
            raise TeamPlanAdmissionError("The Team roster reader is unavailable. Retry the request.")
        path = Path(config.connection_string).expanduser().resolve()
        from openjiuwen.agent_teams.runtime.metadata import TEAM_DB_STATE_KEY, TEAM_DB_STATE_PENDING_CREATE

        if not path.exists() and namespace.get(TEAM_DB_STATE_KEY) == TEAM_DB_STATE_PENDING_CREATE:
            await _assert_ordinary_roster_clear(None, session_id, team_name, namespace, leader, readonly=True)
            return
        engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_uri()}?mode=ro&uri=true")
        try:
            reader = DbSessions(async_sessionmaker(engine))
            await _assert_ordinary_roster_clear(
                SimpleNamespace(team=TeamDao(reader), member=MemberDao(reader)),
                session_id, team_name, namespace, leader, readonly=True,
            )
        finally:
            await engine.dispose()
    finally:
        reset_session_id(token)
