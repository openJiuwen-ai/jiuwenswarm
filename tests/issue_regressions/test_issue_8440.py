# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the unary MCP install handler without a live Hub or gateway."""

import asyncio
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


class CliConnectError(Exception):
    pass


@pytest.fixture
def request_install(monkeypatch):
    # Isolate optional transport/config imports and the two external operations.
    for module in ("e2a.wire_codec", "jiuwenswarm.server.ws_send", "jiuwenswarm.common.config"):
        monkeypatch.setitem(sys.modules, module, MagicMock())
    monkeypatch.setitem(sys.modules, "jiuwenswarm.common.schema.agent", SimpleNamespace(
        AgentResponse=SimpleNamespace, AgentRequest=SimpleNamespace,
    ))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.server.runtime.mcp.registry",
                        SimpleNamespace(CliConnectError=CliConnectError))
    install = AsyncMock(return_value={"name": "feishu", "installed": True})
    monkeypatch.setitem(sys.modules, "jiuwenswarm.server.runtime.mcp.marketplace",
                        SimpleNamespace(install_hub_mcp=install))
    management = runpy.run_path("jiuwenswarm/server/management/mcp.py")["McpManagement"]
    connect = AsyncMock(return_value={"type": "auth_required"})
    send = AsyncMock()
    host = SimpleNamespace(
        services=SimpleNamespace(send=send, encode_response=lambda resp, **kw: resp),
        _run_mcp_connect_flow=connect,
    )
    request = SimpleNamespace(request_id="b3", channel_id="ws", metadata={},
                              params={"id": "134f94a6f2c94e56894a9230ece42974"})

    async def invoke(stage=None):
        loop = asyncio.get_running_loop()
        clock = loop.time
        entered = asyncio.Event()

        async def stall(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        if stage == "install":
            install.side_effect = stall
        elif stage == "connect":
            async def slow_install(*args, **kwargs):
                loop.time = lambda: clock() + 90
                return install.return_value

            install.side_effect = slow_install
            connect.side_effect = stall
        elif stage == "probe_error":
            connect.side_effect = RuntimeError("probe failed")
        task = asyncio.create_task(management(host)._handle_mcp_install(None, request, asyncio.Lock()))
        if stage in ("install", "connect"):
            await asyncio.wait_for(entered.wait(), 120)
            # Advance the event loop clock, not the handler's configured timeout.
            loop.time = lambda: clock() + 179
        await asyncio.wait({task}, timeout=0.5)
        if task.done():
            await task
        send.assert_awaited_once()
        response = send.await_args.args[1]
        assert response.request_id == request.request_id
        return response

    return invoke


@pytest.mark.parametrize("stage", ["install", "connect"])
def test_install_deadline(request_install, stage):
    response = asyncio.run(request_install(stage))
    assert response.ok is False
    assert response.payload["type"] == "install_failed"
    assert response.payload["code"] == "MCP_INTERNAL"
    assert "timed out" in response.payload["error"]
    assert stage in response.payload["error"]


@pytest.mark.parametrize("stage, expected", [(None, "auth_required"), ("probe_error", "connect_failed")])
def test_install_success(request_install, stage, expected):
    response = asyncio.run(request_install(stage))
    assert response.ok is True
    assert response.payload["type"] == "installed"
    assert response.payload["item"]["installed"] is True
    assert response.payload["connect"]["type"] == expected
