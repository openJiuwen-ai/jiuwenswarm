# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Relay 描述符经过 Swarm 配置与原生 SDK 的联合链路回归。"""

import asyncio
import json
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.common import mcp_config
from jiuwenswarm.common.mcp_server_registry import config_fingerprint, redact_mcp_config


def wire_config():
    return {
        "name": "iam", "type": "sse", "url": "https://mcp.myhuaweicloud.com/sse",
        "auth": {
            "kind": "huawei_cloud_iam", "algorithm": "SDK-HMAC-SHA256",
            "access_key": "fixture-ak", "secret_key": "fixture-sk", "security_token": "fixture-token",
            "allowed_domains": ["myhuaweicloud.com"], "require_trusted_domain": True,
        },
        "params": {"timeout_s": 1},
    }


def test_descriptor_survives_relay_mapping_and_worker_rebuild():
    wire = wire_config()
    cfg = mcp_config.create_mcp_tool(json.dumps(wire))
    assert cfg.auth.model_dump(exclude_none=True) == wire["auth"]
    rebuilt = mcp_config._build_remote_mcp_config("iam", cfg.model_dump(), "sse")
    assert rebuilt.auth == cfg.auth
    assert "_jws_auth" not in cfg.params


def test_template_entry_also_preserves_native_auth():
    wire = {**wire_config(), "transport": "sse"}
    cfg = mcp_config.build_mcp_server_config(wire)
    assert cfg.auth.model_dump(exclude_none=True) == wire["auth"]


def test_old_sdk_explicitly_rejects_iam_and_accepts_static(monkeypatch):
    from pydantic import BaseModel, Field
    class OldConfig(BaseModel):
        server_id: str
        server_name: str
        server_path: str
        client_type: str
        params: dict = Field(default_factory=dict)
        auth_headers: dict = Field(default_factory=dict)
        auth_query_params: dict = Field(default_factory=dict)
    monkeypatch.setattr(mcp_config, "McpServerConfig", OldConfig)
    wire = wire_config()
    with pytest.raises(ValueError, match="SDK 不支持"):
        mcp_config.create_mcp_tool(json.dumps(wire))
    del wire["auth"]
    wire["auth_headers"] = {"Authorization": "Bearer placeholder"}
    assert mcp_config.create_mcp_tool(json.dumps(wire)).auth_headers == wire["auth_headers"]
    configs = mcp_config.build_enabled_mcp_server_configs(
        {"mcp": {"servers": [
            {**wire, "transport": "sse"},
            {**wire_config(), "name": "unsupported-iam", "transport": "sse"},
            {**wire, "name": "static-after", "transport": "sse"},
        ]}},
        server_id_scope="old-sdk",
    )
    assert [cfg.server_name for cfg in configs] == ["iam", "static-after"]


@pytest.mark.parametrize("change,reason", [
    ({"kind": "unknown"}, "unsupported auth descriptor"),
    ({"secret_key": ""}, "missing secret_key"),
    ({"algorithm": "unknown"}, "unsupported IAM algorithm"),
])
def test_invalid_auth_returns_explicit_safe_error(change, reason):
    wire = wire_config()
    wire["auth"].update(change)
    with pytest.raises(ValueError) as error:
        mcp_config.create_mcp_tool(json.dumps(wire))
    assert reason in str(error.value)
    assert "fixture-ak" not in str(error.value)
    assert "fixture-sk" not in str(error.value)
    assert "fixture-token" not in str(error.value)


def test_batch_skips_invalid_iam_and_keeps_servers_on_both_sides(caplog):
    first = {**wire_config(), "name": "before", "transport": "sse"}
    invalid = {**wire_config(), "name": "invalid-iam", "transport": "sse"}
    invalid["auth"]["algorithm"] = "unknown"
    last = {**wire_config(), "name": "after", "transport": "sse"}
    configs = mcp_config.build_enabled_mcp_server_configs(
        {"mcp": {"servers": [first, invalid, last]}}, server_id_scope="iam-test",
    )
    assert [cfg.server_name for cfg in configs] == ["before", "after"]
    assert configs[0].auth.model_dump(exclude_none=True) == first["auth"]
    assert "invalid-iam" in caplog.text
    for credential in ("fixture-ak", "fixture-sk", "fixture-token"):
        assert credential not in caplog.text


@pytest.mark.parametrize("entry", [
    {"name": "no-url", "transport": "sse"},
    {"name": "no-command", "transport": "stdio"},
])
def test_basic_config_rejection_precedes_auth_validation(entry):
    assert mcp_config.build_mcp_server_config({**entry, "auth": {"kind": "unknown"}}) is None


def test_enterprise_stdio_rejection_precedes_auth_validation(monkeypatch, caplog):
    monkeypatch.setattr(mcp_config, "is_enterprise", lambda: True)
    assert mcp_config.build_mcp_server_config({
        "name": "local", "transport": "stdio", "command": "node", "auth": {"kind": "unknown"},
    }) is None
    assert "enterprise edition rejects local stdio" in caplog.text


def test_redaction_and_credential_fingerprint():
    wire = wire_config()
    wire["auth"]["v3_credential"] = {
        "access_key": "v3-ak", "secret_key": "v3-sk", "security_token": "v3-token",
    }
    public = json.dumps(redact_mcp_config(wire))
    assert redact_mcp_config(wire)["auth"] == "***"
    for credential in ("fixture-ak", "fixture-sk", "fixture-token", "v3-ak", "v3-sk", "v3-token"):
        assert credential not in public
    before = config_fingerprint(wire)
    wire["auth"]["secret_key"] = "new-key"
    assert config_fingerprint(wire) != before


@pytest.fixture
def sse_http(monkeypatch):
    from openjiuwen.core.runner import Runner
    original = httpx.AsyncClient
    state = {"requests": [], "closed": [], "endpoint": "/messages?sessionId=fixture-session"}

    class EventStream(httpx.AsyncByteStream):
        def __init__(self):
            self.queue = asyncio.Queue()
        async def __aiter__(self):
            while True:
                yield await self.queue.get()
        async def aclose(self):
            state["closed"].append(self)

    def factory(*args, **kwargs):
        stream = EventStream()
        async def serve(request):
            state["requests"].append(request)
            if request.method == "GET":
                if request.url.path == "/redirect":
                    return httpx.Response(307, headers={"location": "/sse"})
                stream.queue.put_nowait(f"event: endpoint\ndata: {state['endpoint']}\n\n".encode())
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)
            body = json.loads(request.content)
            if "id" in body:
                if body["method"] == "initialize":
                    result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                              "serverInfo": {"name": "test", "version": "1"}}
                elif body["method"] == "tools/list":
                    result = {"tools": [{"name": "echo", "description": "test",
                                         "inputSchema": {"type": "object"}}]}
                else:
                    result = {"content": [{"type": "text", "text": "ok"}]}
                message = {"jsonrpc": "2.0", "id": body["id"], "result": result}
                stream.queue.put_nowait(f"event: message\ndata: {json.dumps(message)}\n\n".encode())
            return httpx.Response(202)
        return original(*args, **kwargs, transport=httpx.MockTransport(serve))

    async def authenticate(event, *, auth_config):
        from openjiuwen.core.foundation.tool.auth.auth_callback import AuthStrategyRegistry
        return [await AuthStrategyRegistry.execute_auth(auth_config)]
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(Runner.callback_framework, "trigger", AsyncMock(side_effect=authenticate))
    return state


@pytest.mark.parametrize("algorithm", ["SDK-HMAC-SHA256", "V11-HMAC-SHA256"])
async def test_native_sdk_discovery_call_and_reconnect(sse_http, algorithm):
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
    wire = wire_config()
    wire["auth"].update(algorithm=algorithm, region_id="cn-north-4")
    async with asyncio.timeout(10):
        tools, params = await mcp_config._list_request_mcp_server_tools_inner("iam", wire)
        assert tools[0]["name"] == "echo"
        assert params["auth"] == wire["auth"]
        async with AsyncExitStack() as stack:
            adapter = await mcp_config._enter_remote_mcp_session(stack, params, "sse")
            assert type(adapter._client) is SseClient
            assert (await adapter.call_tool("echo", {})).content[0].text == "ok"
            assert await adapter._client.reconnect(timeout=2)
            assert (await adapter.call_tool("echo", {})).content[0].text == "ok"
    assert sum(r.method == "GET" for r in sse_http["requests"]) == 3
    assert len(sse_http["closed"]) == 3
    for request in sse_http["requests"]:
        assert request.headers["Authorization"].startswith(algorithm)
        assert request.headers["X-Security-Token"] == "fixture-token"


async def test_static_sse_is_unchanged(sse_http):
    wire = wire_config()
    del wire["auth"]
    wire["auth_headers"] = {"Authorization": "Bearer static-token"}
    wire["auth_query_params"] = {"token": "static-query"}
    async with asyncio.timeout(5):
        tools, params = await mcp_config._list_request_mcp_server_tools_inner("iam", wire)
    assert tools[0]["name"] == "echo"
    for request in sse_http["requests"]:
        assert request.headers["Authorization"] == "Bearer static-token"
        assert request.url.params["token"] == "static-query"


async def test_foreign_endpoint_receives_no_post(sse_http, monkeypatch):
    sse_http["endpoint"] = "https://evil.test/messages"
    monkeypatch.setattr(mcp_config, "_MCP_CONNECTOR_DISCOVERY_TIMEOUT_S", 0.2)
    wire = wire_config()
    wire["params"]["timeout_s"] = 0.2
    async with asyncio.timeout(5):
        result = await mcp_config._list_request_mcp_server_tools_inner("iam", wire)
    assert result == ([], {})
    assert [r.method for r in sse_http["requests"]] == ["GET"]


async def test_missing_iam_provider_cannot_send_unsigned_get(sse_http, monkeypatch):
    from openjiuwen.core.runner import Runner
    monkeypatch.setattr(Runner.callback_framework, "trigger", AsyncMock(return_value=[]))
    result = await mcp_config._list_request_mcp_server_tools_inner("iam", wire_config())
    assert result == ([], {})
    assert sse_http["requests"] == []


async def test_credential_rotation_retires_old_worker(sse_http):
    from copy import deepcopy
    from jiuwenswarm.common.mcp_server_registry import GlobalMcpWorkerPool
    pool = GlobalMcpWorkerPool()
    async with asyncio.timeout(8):
        try:
            _, params = await mcp_config._list_request_mcp_server_tools_inner("iam", wire_config())
            first = await pool.acquire("iam", params)
            assert (await first.call_tool("echo", {})).content[0].text == "ok"
            changed = deepcopy(params)
            changed["auth"]["access_key"] = "second-ak"
            changed["auth"]["secret_key"] = "second-sk"
            second = await pool.acquire("iam", changed)
            assert first is not second
            assert first.retiring
            assert (await second.call_tool("echo", {})).content[0].text == "ok"
            posts = [r for r in sse_http["requests"] if r.method == "POST"]
            assert "Access=second-ak," in posts[-1].headers["Authorization"]
        finally:
            await pool.close_all()


async def test_template_toolmgr_uses_native_iam(sse_http):
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr
    cfg = mcp_config.build_mcp_server_config({**wire_config(), "transport": "sse"})
    client = ToolMgr._create_client(cfg)
    async with asyncio.timeout(5):
        try:
            assert await client.connect(timeout=1)
            assert (await client.list_tools())[0].name == "echo"
        finally:
            await client.disconnect(timeout=1)
    for request in sse_http["requests"]:
        assert request.headers["Authorization"].startswith("SDK-HMAC-SHA256")
