# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Issue #9035: enterprise team round must keep a persistent busy owner.

The enterprise session-live forwarder owns the stream but has no execution, so
an interactive-waiter probe demotes every chat to NONE and the round loses its
persistent busy owner. Ownership is keyed on the existing persistent execution.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
from jiuwenswarm.runtime import AgentRuntime
from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
from jiuwenswarm.runtime.session.model import (
    SessionExecutionHandle,
    SessionWorkKind,
    TeamExecutionDetails,
    TeamWaiterKind,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("isolated_tenant_plane")]


def _team_chat_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-1", channel_id="web", session_id="team-s",
        req_method=ReqMethod.CHAT_SEND, is_stream=True,
        params={"mode": "team", "query": "hello"},
    )


async def _runtime_with_session() -> tuple[AgentRuntime, RuntimeSessionCoordinator]:
    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("team-s", "web")
    runtime = AgentRuntime(session_coordinator=coordinator, initializer=AsyncMock())
    return runtime, coordinator


def _add_persistent_owner(coordinator: RuntimeSessionCoordinator) -> None:
    handle = SessionExecutionHandle(
        execution_id="owner", session_id="team-s", request_id="first-chat",
        generation=1, work_kind=SessionWorkKind.TEAM_REQUEST,
        team=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
    )
    coordinator._registry.register(handle)
    coordinator._registry.mark_running(handle)


@pytest.mark.asyncio
async def test_enterprise_first_chat_becomes_persistent_owner_despite_session_live(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    # session-live forwarder is counted as an interactive waiter, but owns no execution.
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: SimpleNamespace(has_interactive_waiter=lambda _sid: True),
    )
    runtime, coordinator = await _runtime_with_session()
    kind = runtime._team_waiter_kind(
        _team_chat_request(), work_kind=SessionWorkKind.TEAM_REQUEST, background=False,
    )
    assert kind is TeamWaiterKind.PERSISTENT
    await coordinator.close()


@pytest.mark.asyncio
async def test_enterprise_followup_attaches_once_persistent_owner_exists(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: SimpleNamespace(has_interactive_waiter=lambda _sid: True),
    )
    runtime, coordinator = await _runtime_with_session()
    _add_persistent_owner(coordinator)
    kind = runtime._team_waiter_kind(
        _team_chat_request(), work_kind=SessionWorkKind.TEAM_REQUEST, background=False,
    )
    assert kind is TeamWaiterKind.NONE
    await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("has_waiter, expected", [
    (True, TeamWaiterKind.NONE), (False, TeamWaiterKind.PERSISTENT),
])
async def test_personal_edition_waiter_logic_unchanged(monkeypatch, has_waiter, expected):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager",
        lambda _channel_id: SimpleNamespace(has_interactive_waiter=lambda _sid: has_waiter),
    )
    runtime, coordinator = await _runtime_with_session()
    kind = runtime._team_waiter_kind(
        _team_chat_request(), work_kind=SessionWorkKind.TEAM_REQUEST, background=False,
    )
    assert kind is expected
    await coordinator.close()

@pytest.mark.asyncio
async def test_real_session_live_waiter_counted_interactive_fix_compensates(monkeypatch):
    """Root-cause mechanism with the real waiter: session-live counts as interactive,
    which demotes chats to NONE; the fix keys on the execution so a chat still owns."""
    import asyncio

    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.enterprise.team.session_live import team_session_live_request_id

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    manager = TeamManager()
    # Register the real session-live forwarder waiter exactly as ensure_team_session_live does.
    manager.add_waiter("team-s", team_session_live_request_id("team-s"), asyncio.Queue())
    assert manager.has_interactive_waiter("team-s") is True
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.get_team_manager", lambda _channel_id: manager,
    )
    runtime, coordinator = await _runtime_with_session()
    # No persistent execution yet: despite the interactive session-live waiter, the fix
    # makes this chat the persistent owner (old waiter-based logic would return NONE).
    kind = runtime._team_waiter_kind(
        _team_chat_request(), work_kind=SessionWorkKind.TEAM_REQUEST, background=False,
    )
    assert kind is TeamWaiterKind.PERSISTENT
    await coordinator.close()
