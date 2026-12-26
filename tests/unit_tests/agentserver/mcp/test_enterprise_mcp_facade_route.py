# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise marketplace and connection RPCs must use the JiuWenSwarm facade."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.context import reset_runtime_context, set_runtime_context
from jiuwenswarm.runtime.service import is_stateless_method_request
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.mcp.ops_dispatch import MCP_PLAZA_METHODS
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests


def _request(method: ReqMethod) -> AgentRequest:
    return AgentRequest(
        request_id="req-mcp-facade",
        channel_id="web",
        session_id="shared_user_user1",
        req_method=method,
        params={"filter": "plaza"},
    )


@pytest.mark.parametrize("method", sorted(MCP_PLAZA_METHODS, key=lambda item: item.value))
def test_mcp_plaza_methods_skip_chat_turn_setup(method: ReqMethod) -> None:
    assert is_stateless_method_request(_request(method)) is True


def test_chat_send_still_prepares_session_runtime() -> None:
    assert is_stateless_method_request(_request(ReqMethod.CHAT_SEND)) is False


def test_enterprise_mcp_plaza_uses_facade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_LIST)
    )
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_SHOW)
    )
    assert ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_INSTALL)
    )
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.COMMAND_MCP)
    )
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_OAUTH_START)
    )


def test_personal_mcp_plaza_keeps_local_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert not ExecutionRequests._enterprise_mcp_plaza_uses_facade(
        _request(ReqMethod.MCP_LIST)
    )


@pytest.mark.asyncio
async def test_mcp_facade_fans_out_live_agent_ops_through_runtime_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _execute(method, **kwargs):
        captured["method"] = method
        captured["services"] = kwargs["services"]
        captured["manager"] = kwargs["manager"]
        return True, {"type": "disconnected", "name": "demo"}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.ops_dispatch.execute_mcp_method",
        _execute,
    )
    facade = JiuWenSwarm()
    runtime_manager = SimpleNamespace(name="tenant-manager")
    token = set_runtime_context(SimpleNamespace(), runtime_manager)
    try:
        response = await facade._handle_mcp_request(_request(ReqMethod.MCP_DISCONNECT))
    finally:
        reset_runtime_context(token)

    assert response is not None and response.ok is True
    assert captured["services"].agent_manager is runtime_manager
    assert captured["manager"] is facade._connector_source_manager
    assert facade._adapter is None


@pytest.mark.asyncio
async def test_mcp_facade_falls_back_to_self_without_runtime_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _execute(method, **kwargs):
        captured["services"] = kwargs["services"]
        return True, {"type": "list", "items": []}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.ops_dispatch.execute_mcp_method",
        _execute,
    )
    facade = JiuWenSwarm()
    response = await facade._handle_mcp_request(_request(ReqMethod.MCP_LIST))

    assert response is not None and response.ok is True
    assert captured["services"].agent_manager is facade


@pytest.mark.asyncio
async def test_stream_mcp_plaza_uses_facade_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facade = JiuWenSwarm()
    handler = AsyncMock(
        return_value=SimpleNamespace(ok=True, payload={"type": "list", "items": []})
    )
    monkeypatch.setattr(facade, "_handle_mcp_request", handler)
    request = _request(ReqMethod.MCP_LIST)
    request.is_stream = True

    chunks = [chunk async for chunk in facade._process_message_stream(request)]

    handler.assert_awaited_once_with(request)
    assert len(chunks) == 1
    assert chunks[0].is_complete is True
    assert chunks[0].payload == {"type": "list", "items": []}
    assert facade._adapter is None
