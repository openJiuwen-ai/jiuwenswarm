# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``session.create`` quota gate must read ``agent_id`` for quota matching.

issue #7427: ``_reject_session_create_if_quota_blocked`` must forward the
user-facing ``agent_id`` to ``check_workspace_write`` so agent-scoped quota
policies can match on the AgentServer side.

The user-facing ``agent_id`` (agent_name) is carried in the display identity
(``metadata.agent_identity.agent_id``, set by gateway from
``X-Agent-Identity-Id`` header); ``metadata.routing.agent_id`` is a fallback
for deployments where the display identity is absent. The top-level
``metadata.agent_id`` carries an MD5-hashed invoke id (gateway
``X-Agent-Id`` header) and must NOT be read (CR-11164-01/02).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.enterprise.capabilities.workspace import quota as quota_mod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers import bootstrap
from jiuwenswarm.server.transports.ws_sink import WSSink


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


def _ctx(metadata: dict[str, Any]) -> RequestContext:
    request = AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.SESSION_CREATE,
        params={},
        metadata=metadata,
    )
    ws = _FakeWS()
    return RequestContext(
        request=request,
        sink=WSSink(ws, asyncio.Lock()),
        connection_id="c",
        services=None,  # type: ignore[arg-type]
    )


@pytest.fixture
def _quota_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(quota_mod, "is_workspace_quota_enabled", lambda: True)
    captured: dict[str, Any] = {}

    def _capture(*, additional_bytes: int = 0, agent_id: str = "", **_: Any) -> None:
        captured["additional_bytes"] = additional_bytes
        captured["agent_id"] = agent_id

    monkeypatch.setattr(quota_mod, "check_workspace_write", _capture)
    yield captured


@pytest.mark.asyncio
async def test_reject_prefers_agent_identity_agent_id(_quota_enabled):
    """Display identity (metadata.agent_identity.agent_id) is preferred (CR-11164-02).

    In real deployments metadata.routing does NOT carry agent_id (frontend
    deliberately omits it; HTTP routes rebuild routing from 4 headers only).
    The display identity is the sole channel carrying the user-facing agent_id.
    """
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": "agent-1"}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1"},
    )
    blocked = await bootstrap._reject_session_create_if_quota_blocked(_ctx(meta))
    assert blocked is False
    assert _quota_enabled["agent_id"] == "agent-1"


@pytest.mark.asyncio
async def test_reject_display_identity_wins_over_routing(_quota_enabled):
    """Display identity takes priority when both are present (CR-11164-02).

    routing.agent_id carries an MD5-hashed invoke id, not the agent_name;
    the display identity carries the user-facing value quota matches against.
    """
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": "agent-display"}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "02966e09hash"},
    )
    blocked = await bootstrap._reject_session_create_if_quota_blocked(_ctx(meta))
    assert blocked is False
    assert _quota_enabled["agent_id"] == "agent-display"


@pytest.mark.asyncio
async def test_reject_passes_agent_id_from_routing(_quota_enabled):
    """agent_id in metadata.routing reaches check_workspace_write as fallback (issue #7427)."""
    meta = apply_routing_metadata(
        {}, {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
    )
    blocked = await bootstrap._reject_session_create_if_quota_blocked(_ctx(meta))
    assert blocked is False
    assert _quota_enabled["agent_id"] == "agent-1"


@pytest.mark.asyncio
async def test_reject_agent_identity_empty_falls_back_to_routing(_quota_enabled):
    """Empty display identity falls back to routing.agent_id (CR-11164-02)."""
    meta = apply_routing_metadata(
        {"agent_identity": {"agent_id": ""}},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
    )
    blocked = await bootstrap._reject_session_create_if_quota_blocked(_ctx(meta))
    assert blocked is False
    assert _quota_enabled["agent_id"] == "agent-1"


@pytest.mark.asyncio
async def test_reject_ignores_top_level_agent_id(_quota_enabled):
    """A top-level metadata.agent_id (MD5-hashed invoke id) must not reach the gate."""
    blocked = await bootstrap._reject_session_create_if_quota_blocked(
        _ctx({"agent_id": "evil-1", "user_id": "u1"})
    )
    assert blocked is False
    assert _quota_enabled["agent_id"] == ""
