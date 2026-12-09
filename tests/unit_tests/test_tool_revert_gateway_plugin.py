# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The Gateway plugin forwards ``revert.*`` through the shared proxy."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.message import ReqMethod as ProtocolReqMethod

from jiuwenswarm.extensions.tool_revert import extension


def _bind(response):
    channel = SimpleNamespace(
        channel_id="web", register_method=Mock(),
        connection_user_id=Mock(return_value="alice"), send_response=AsyncMock(),
    )
    client = SimpleNamespace(send_request=AsyncMock(return_value=response))
    extension.ToolRevertApplicationPlugin().bind_web_channel(
        channel, SimpleNamespace(require_agent_client=lambda: client),
    )
    handlers = {call.args[0]: call.args[1] for call in channel.register_method.call_args_list}
    return channel, client, handlers


@pytest.mark.asyncio
async def test_plan_request_reaches_the_agent_server_with_the_page_session():
    channel, client, handlers = _bind(SimpleNamespace(ok=True, payload={"plan_id": "p1"}))
    assert set(handlers) == {"revert.rounds", "revert.plan", "revert.apply", "revert.decline"}

    await handlers["revert.plan"](object(), "r1", {"session_id": "s1", "round_id": "rd1"}, "other")

    envelope = client.send_request.await_args.args[0]
    assert envelope.method == "revert.plan"
    assert envelope.session_id == "s1"
    assert envelope.user_id == "alice"
    assert envelope.params["round_id"] == "rd1"
    assert channel.send_response.await_args.kwargs == {
        "ok": True, "payload": {"plan_id": "p1"}, "error": None, "code": None,
    }


@pytest.mark.asyncio
async def test_agent_server_errors_keep_their_code():
    refused = SimpleNamespace(ok=False, payload={"error": "plan changed", "code": "REVERT_REFUSED"})
    channel, _, handlers = _bind(refused)
    await handlers["revert.apply"](object(), "r1", {"session_id": "s1"}, None)
    assert channel.send_response.await_args.kwargs["code"] == "REVERT_REFUSED"
    assert channel.send_response.await_args.kwargs["error"] == "plan changed"

    channel, _, handlers = _bind(SimpleNamespace(ok=False, payload={}))
    await handlers["revert.apply"](object(), "r2", {"session_id": "s1"}, None)
    assert channel.send_response.await_args.kwargs["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_apply_waits_ten_minutes(monkeypatch):
    seen = {}

    async def send(agent_client, env, *, label, timeout_seconds):
        seen["timeout"] = timeout_seconds
        return SimpleNamespace(ok=True, payload={})

    monkeypatch.setattr("agent_gateway.routing.e2a_proxy.send_agent_request_with_timeout", send)
    _, _, handlers = _bind(None)
    await handlers["revert.apply"](object(), "r1", {"session_id": "s1"}, None)
    assert seen["timeout"] == 600


def test_binding_leaves_the_protocol_enum_alone():
    if "revert.plan" in {item.value for item in ProtocolReqMethod}:
        pytest.skip("the protocol package lists the revert methods")
    _bind(SimpleNamespace(ok=True, payload={}))
    assert "revert.plan" not in {item.value for item in ProtocolReqMethod}


@pytest.mark.parametrize(("value", "enabled"), [("1", True), (" On ", True), ("0", False), ("", False)])
def test_plugin_reads_the_same_flag_as_the_agent_server(monkeypatch, value, enabled):
    from jiuwenswarm.server.runtime import tool_revert_runtime

    monkeypatch.setenv(tool_revert_runtime.ENV_FLAG, value)
    assert extension.ToolRevertApplicationPlugin().is_enabled() is enabled
    assert tool_revert_runtime.tool_revert_enabled() is enabled
