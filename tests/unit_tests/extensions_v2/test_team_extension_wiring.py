# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team extension wiring: bootstrap registrations and the bus injection."""

from __future__ import annotations

from pathlib import Path

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE

from jiuwenswarm.extensions_v2 import assembly, bootstrap


class _NullWebUI:
    """WebUI stand-in: the bootstrap callbacks only pass it through."""

    def register_event_types(self, bus: ExtensionEventBus) -> None:
        del bus

    def register_handlers(self, bus: ExtensionEventBus) -> None:
        del bus


def _ready_bus() -> ExtensionEventBus:
    """Assemble the host bus the way the manager initializes it."""
    bus = ExtensionEventBus()
    webui = _NullWebUI()
    bootstrap.register_event_types(bus, webui)  # type: ignore[arg-type]
    bootstrap.register_handlers(bus, webui, request_invocation_guard=lambda ops: False)  # type: ignore[arg-type]
    return bus


def test_bootstrap_registers_team_event_types() -> None:
    """The team events are on the bus; handlers can be registered for them.

    ``register_event_handler`` raises on an unregistered event type — both
    registrations going through is the assertion.
    """
    from openjiuwen.agent_teams.extensions.events import TEAM_BUILD_POLICY, TEAM_MONITOR_EVENT

    bus = _ready_bus()
    bus.register_event_handler(TEAM_MONITOR_EVENT, _noop_handler, {})
    bus.register_event_handler(TEAM_BUILD_POLICY, _noop_handler, {})


async def _noop_handler(event, ops, next_handler):  # pragma: no cover - registration smoke
    del event, ops, next_handler
    return None


@pytest.mark.asyncio
async def test_bootstrap_contributes_team_ops_namespace(tmp_path: Path, monkeypatch) -> None:
    """One ops.build retains team Ops and event-backed session queries."""

    async def _no_database():
        """Host stand-in without team storage: every team is not found."""
        return None

    # Keep the unit test off the real host config and database: wiring
    # only needs the namespace to exist and unknown teams to error.
    monkeypatch.setattr(bootstrap, "_team_db_factory", _no_database)
    import jiuwenswarm.agents.harness.team.config_loader as team_config_loader

    monkeypatch.setattr(team_config_loader, "resolve_team_hide_dm", lambda: False)

    from openjiuwen.agent_teams.extensions.models import TeamMonitorEventInput
    from openjiuwen.agent_teams.monitor.models import MonitorEvent, MonitorEventType

    bus = _ready_bus()
    query_calls = []

    async def observe_query(event, ops, next_handler):
        query_calls.append(event.event_type)
        return await next_handler(event)

    bus.register_event_handler("session.cwd", observe_query, {})
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    assert builder is not None
    ops = builder.build(None, SessionContext(
        session_id="session-1", cwd=str(tmp_path),
        metadata={"project_root": str(tmp_path)},
    ))
    assert await ops.session.cwd() == str(tmp_path)
    assert await ops.session.root() == str(tmp_path)
    assert query_calls == ["session.cwd"]

    # The namespace exists; without team storage configured the resolver
    # reports the team as not found (an explicit error, never a crash).
    from openjiuwen.core.common.exception.errors import BaseError

    with pytest.raises(BaseError):
        await ops.team.tasks()

    # And the monitor event chain works end to end through the registered CORE.
    from openjiuwen.agent_teams.extensions.events import TEAM_MONITOR_EVENT
    from openjiuwen.agent_teams.extensions.models import TeamMonitorEventOutput

    monitor_input = TeamMonitorEventInput(
        team_name="research-team",
        member_name=None,
        monitor_event=MonitorEvent(
            event_type=MonitorEventType.TASK_CREATED,
            team_name="research-team",
            task_id="t1",
            timestamp=1,
        ),
    )
    output = await bus.trigger(
        Event(TEAM_MONITOR_EVENT, monitor_input),
        SessionContext(session_id="session-1"),
    )
    assert isinstance(output, TeamMonitorEventOutput)


def test_register_team_ops_forwards_the_host_hide_dm(monkeypatch) -> None:
    """The host-level ``team_ops.hide_dm`` value reaches the resolver at assembly."""

    captured: dict = {}

    class _RecordingResolver:
        """Stand-in resolver: only the constructor's visibility flag matters."""

        def __init__(self, db_factory, *, hide_dm: bool = False) -> None:
            del db_factory
            captured["hide_dm"] = hide_dm

    import jiuwenswarm.agents.harness.team.config_loader as team_config_loader
    import openjiuwen.agent_teams.extensions.resolver as core_resolver

    monkeypatch.setattr(core_resolver, "DatabaseResolver", _RecordingResolver)
    monkeypatch.setattr(team_config_loader, "resolve_team_hide_dm", lambda: True)

    _ready_bus()

    assert captured["hide_dm"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [True, False])
async def test_session_history_follows_the_host_hide_dm_and_callers_cannot_change_it(monkeypatch, policy) -> None:
    """The policy resolved at assembly binds ``ops.session.history``; a caller cannot pass it."""

    import jiuwenswarm.agents.harness.team.config_loader as team_config_loader
    from jiuwenswarm.extensions_v2.handler_ops import session_ops

    reads: list = []

    def recording_read(session_id, limit, cursor, *, hide_team_dm=False):
        reads.append((session_id, limit, cursor, hide_team_dm))
        return {"messages": [], "next_cursor": None, "has_more": False, "snapshot_id": None, "revision": 0}

    async def _no_database():
        return None

    monkeypatch.setattr(team_config_loader, "resolve_team_hide_dm", lambda: policy)
    monkeypatch.setattr(session_ops, "read_session_history", recording_read)
    monkeypatch.setattr(bootstrap, "_team_db_factory", _no_database)

    builder = await _ready_bus().trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    ops = builder.build(None, SessionContext(session_id="session-1"))
    await ops.session.history(limit=3)
    assert reads == [("session-1", 3, None, policy)]
    with pytest.raises(TypeError):
        await ops.session.history(limit=3, hide_team_dm=not policy)
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_assembly_injects_the_bus_into_the_team_manager(tmp_path: Path, monkeypatch) -> None:
    """install_extensions hands the assembled bus to the team runtime manager."""
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "store")

    from openjiuwen.core.runner.runner import GLOBAL_RUNNER

    manager = GLOBAL_RUNNER._get_team_runtime_manager()
    previous = manager.extension_bus
    try:
        instance = await assembly.install_extensions()
        assert instance is not None
        assert manager.extension_bus is instance.bus
    finally:
        manager.set_extension_bus(previous)
        await assembly.shutdown_extensions()
