# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the mcp_registry WS remote provider and the bridge adapter."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gateway.routing import mcp_remote
from agent_gateway.routing.mcp_remote import (
    McpRegistryRemoteProvider,
    bind_agent_client,
    install,
)
from agent_gateway.common import external_providers
from agent_gateway.common.external_providers import provider


class _FakeUnary:
    """Captures fetch_agent_unary kwargs and replays a canned (ok, payload)."""

    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}
        self.result: tuple[bool, dict[str, Any]] = (True, {"completed": True})

    async def __call__(self, **kwargs: Any) -> tuple[bool, dict[str, Any]]:
        self.captured.update(kwargs)
        return self.result


@pytest.fixture(autouse=True)
def _reset_agent_client(monkeypatch: pytest.MonkeyPatch):
    """bind_agent_client 写的是模块级全局，跨用例必须复位防状态泄漏。"""
    monkeypatch.setattr(mcp_remote, "_agent_client", None)


@pytest.fixture(name="fake_unary")
def _fake_unary(monkeypatch: pytest.MonkeyPatch) -> _FakeUnary:
    fake = _FakeUnary()
    monkeypatch.setattr(mcp_remote, "fetch_agent_unary", fake)
    return fake


async def _async_false(query):
    return False


@pytest.fixture(name="reset_registry")
def _reset_registry():
    """Isolate the provider registry around install()."""
    saved = dict(external_providers._providers)
    yield
    external_providers._providers.clear()
    external_providers._providers.update(saved)


@pytest.mark.asyncio
async def test_server_oauth_callback_branch_is_async(monkeypatch) -> None:
    """oauth_callback 经异步孪生执行（to_thread），门控为连接级共享密钥。"""
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

    called: list[dict] = {}

    async def _async_twin(query):
        called["query"] = query
        return True

    monkeypatch.setattr(mcp_registry, "complete_oauth_callback_async", _async_twin)
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "secret-1")
    srv = object.__new__(AgentWebSocketServer)

    def _ws(token: str) -> SimpleNamespace:
        headers = {"X-Jiuwen-Gateway-Internal": token} if token else {}
        return SimpleNamespace(request_headers=headers)

    # 连接级令牌缺失/不匹配：拒绝——载荷 channel_id 可伪造，不作判据
    for bad_ws in (_ws(""), _ws("wrong")):
        denied = await srv._command_mcp_oauth_callback(
            bad_ws,
            SimpleNamespace(request_id="r1", channel_id="gateway", params={"query": {"code": "c"}}),
        )
        assert denied.ok is False and denied.payload["code"] == "PERMISSION"
        assert called == {}

    # 密钥未配置（个人版默认）：放行到协议层校验——state/一次性/TTL/PKCE
    # 由 complete_oauth_callback_async 兜底（下一个用例证明该层会拒绝）
    monkeypatch.delenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN")
    unconfigured = await srv._command_mcp_oauth_callback(
        _ws("whatever"),
        SimpleNamespace(request_id="r3", channel_id="gateway", params={"query": {"code": "c"}}),
    )
    assert unconfigured.ok is True and unconfigured.payload == {"completed": True}

    # 密钥匹配：经异步孪生执行（与载荷 channel_id 无关）
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "secret-1")
    ok_resp = await srv._command_mcp_oauth_callback(
        _ws("secret-1"),
        SimpleNamespace(request_id="r2", channel_id="anything", params={"query": {"code": "c"}}),
    )
    assert ok_resp.ok is True and ok_resp.payload == {"completed": True}
    assert called == {"query": {"code": "c"}}


@pytest.mark.asyncio
async def test_server_oauth_callback_gate_accepts_ipc_ticket(monkeypatch) -> None:
    """Front/Worker 分离：ws 为无 request_headers 的桥，门控读 IPC 信封透传的票据属性。

    票据属性只能由 Worker 侧可信代码（dispatcher 收到 IPC 信封后 setattr）产生；
    载荷 params 里的同名字段是 wire 可达面，不构成授权。
    """
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

    async def _async_twin(query):
        _ = query
        return True

    monkeypatch.setattr(mcp_registry, "complete_oauth_callback_async", _async_twin)
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "secret-1")
    srv = object.__new__(AgentWebSocketServer)

    # WorkerGatewayBridge 形态：无 request_headers 属性
    def _ws(token: str) -> SimpleNamespace:
        headers = {"X-Jiuwen-Gateway-Internal": token} if token else {}
        return SimpleNamespace(request_headers=headers)

    bridge_ws = SimpleNamespace()

    # 载荷伪造（wire 可达字段）不得授权
    forged = SimpleNamespace(
        request_id="r-forged",
        channel_id="gateway",
        params={"query": {"code": "c"}, "_gateway_internal_ticket": "secret-1"},
    )
    denied = await srv._command_mcp_oauth_callback(bridge_ws, forged)
    assert denied.ok is False and denied.payload["code"] == "PERMISSION"

    # 票据正确：放行并执行异步孪生
    ok_request = SimpleNamespace(
        request_id="r-ok", channel_id="gateway", params={"query": {"code": "c"}},
    )
    ok_request._gateway_internal_ticket = "secret-1"
    ok_resp = await srv._command_mcp_oauth_callback(bridge_ws, ok_request)
    assert ok_resp.ok is True and ok_resp.payload == {"completed": True}

    # 票据错误：拒绝
    wrong = SimpleNamespace(request_id="r-wrong", channel_id="gateway", params={"query": {}})
    wrong._gateway_internal_ticket = "wrong"
    denied_wrong = await srv._command_mcp_oauth_callback(bridge_ws, wrong)
    assert denied_wrong.ok is False and denied_wrong.payload["code"] == "PERMISSION"

    # 兼容路径回归：票据缺省时仍读协议连接握手头（直连/测试路径行为不变）
    legacy = SimpleNamespace(
        request_id="r-legacy", channel_id="gateway", params={"query": {"code": "c"}},
    )
    legacy_resp = await srv._command_mcp_oauth_callback(_ws("secret-1"), legacy)
    assert legacy_resp.ok is True and legacy_resp.payload == {"completed": True}


@pytest.mark.asyncio
async def test_server_oauth_callback_unconfigured_falls_back_to_protocol_gate(monkeypatch) -> None:
    """未配共享密钥（个人版默认）：放行到协议层校验，伪造回调在协议层被拒。

    ``complete_oauth_callback_async`` 自身携带 OAuth 回调的授权证据：state
    查 pending flow（256bit 随机）、一次性消费、10 分钟 TTL、PKCE verifier
    仅服务端持有。伪造/重放的 callback 在该层抛 ``McpOAuthError``——错误
    冒泡为 ok=False，凭据不落盘。
    """
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry
    from jiuwenswarm.server.runtime.mcp.oauth_flow import McpOAuthError

    async def _protocol_gate(query):
        _ = query
        raise McpOAuthError("OAuth flow is unknown or expired")

    monkeypatch.setattr(mcp_registry, "complete_oauth_callback_async", _protocol_gate)
    monkeypatch.delenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", raising=False)
    srv = object.__new__(AgentWebSocketServer)

    # 任意 ws 形态（含无 request_headers 的桥）都被放行到协议层，随后被拒
    for ws in (SimpleNamespace(request_headers={}), SimpleNamespace()):
        forged = await srv._command_mcp_oauth_callback(
            ws,
            SimpleNamespace(request_id="r-fake", channel_id="gateway", params={"query": {"code": "c"}}),
        )
        assert forged.ok is False and forged.payload["code"] == "MCP_INTERNAL"
        assert "unknown or expired" in forged.payload["error"]
