# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""MCP 出站 TLS 决策：per-server ``verify_ssl``、全局开关与传输层印章。

覆盖三条契约：
1. 配置层：``mcp.servers`` 条目上的 ``verify_ssl`` 进 ``params``，不改 ``server_id``；
   请求级连接器（前端下发）永远带不上该字段。
2. 裁决层：条目显式值 > 全局 ``JIUWENSWARM_SSL_VERIFY`` > 默认严格。
3. 传输层：探活与 SDK 工厂包装共用同一裁决，关闭校验时注入 ``verify=False``。
"""

from __future__ import annotations

import json
import ssl
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.tool import McpServerConfig

from jiuwenswarm.common import mcp_call_timeout_patch as patch
from jiuwenswarm.common.mcp_config import (
    build_mcp_server_config,
    create_mcp_tool,
    resolve_mcp_verify_ssl,
)


@pytest.fixture(autouse=True)
def _clean_ssl_env(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_SSL_VERIFY", raising=False)
    monkeypatch.delenv("JIUWENCLAW_SSL_VERIFY", raising=False)


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": "mcp-gateway-demo",
        "transport": "streamable-http",
        "url": "https://gateway.internal/mcp",
    }
    entry.update(overrides)
    return entry


# ---------------------------------------------------------------------------
# 配置层
# ---------------------------------------------------------------------------


def test_verify_ssl_false_is_carried_in_params():
    cfg = build_mcp_server_config(_entry(verify_ssl=False))

    assert cfg is not None
    assert cfg.params["verify_ssl"] is False
    # SDK McpServerConfig 没有该字段：只能走 params，顶层传会被 pydantic 静默丢弃。
    assert "verify_ssl" not in type(cfg).model_fields


def test_verify_ssl_absent_keeps_strict_default():
    cfg = build_mcp_server_config(_entry())

    assert cfg is not None
    assert "verify_ssl" not in cfg.params


def test_verify_ssl_does_not_change_server_id():
    baseline = build_mcp_server_config(_entry(), server_id_scope="chat")
    opted_out = build_mcp_server_config(_entry(verify_ssl=False), server_id_scope="chat")

    assert baseline is not None and opted_out is not None
    # server_id 参与 worker 池与工具标识，多写一个安全开关不得让它漂移。
    assert baseline.server_id == opted_out.server_id


def test_invalid_verify_ssl_value_falls_back_to_strict():
    cfg = build_mcp_server_config(_entry(verify_ssl="false"))

    assert cfg is not None
    # 拼错的开关宁可继续校验，也不能被当成"关闭校验"。
    assert "verify_ssl" not in cfg.params


def test_verify_ssl_is_ignored_for_stdio_entry():
    cfg = build_mcp_server_config(
        {
            "name": "local-demo",
            "transport": "stdio",
            "command": "node",
            "args": ["server.js"],
            "verify_ssl": False,
        }
    )

    assert cfg is not None
    assert "verify_ssl" not in cfg.params


def test_request_scoped_connector_cannot_disable_verification():
    cfg = create_mcp_tool(
        json.dumps(
            {
                "name": "user-connector",
                "type": "streamable-http",
                "url": "https://connector.internal/mcp",
                "verify_ssl": False,
            }
        )
    )

    # 前端可控的连接器描述不得成为 TLS 降级入口。
    assert "verify_ssl" not in cfg.params


# ---------------------------------------------------------------------------
# 裁决层
# ---------------------------------------------------------------------------


def test_explicit_false_wins_over_global_switch(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "1")

    assert resolve_mcp_verify_ssl({"verify_ssl": False}) is False


def test_explicit_true_wins_over_global_off(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "0")

    assert resolve_mcp_verify_ssl({"verify_ssl": True}) is True


def test_global_switch_applies_without_per_server_value(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "0")

    assert resolve_mcp_verify_ssl({}) is False


def test_strict_by_default(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_SSL_VERIFY", raising=False)

    assert resolve_mcp_verify_ssl(None) is True


# ---------------------------------------------------------------------------
# 传输层
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_patch_state(monkeypatch):
    monkeypatch.setattr(patch, "_PATCHED", False)
    monkeypatch.setattr(patch, "_wrapped_methods", set())
    monkeypatch.setattr(patch, "_wrapped_connects", set())
    monkeypatch.setattr(patch, "_wrapped_factories", set())
    monkeypatch.setattr(patch, "_patch_ability_manager_fail_after", lambda: None)


@pytest.fixture
def transport_kwargs(monkeypatch):
    """替换 SDK transport，只记录 openjiuwen 实际传进来的工厂参数。"""
    from mcp.client import streamable_http
    from openjiuwen.core.runner import Runner

    seen: dict[str, Any] = {}

    def fake_transport(url: str, **kwargs: Any):
        seen.update(kwargs)
        raise RuntimeError("stop after factory")

    monkeypatch.setattr(streamable_http, "streamablehttp_client", fake_transport)
    monkeypatch.setattr(Runner.callback_framework, "trigger", AsyncMock(return_value=[]))
    return seen


def _make_client(name: str) -> Any:
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    return StreamableHttpClient(
        McpServerConfig(
            server_id=name,
            server_name=name,
            server_path="https://gateway.internal/mcp",
            client_type="streamable-http",
        )
    )


async def _injected_ssl_context(seen: dict[str, Any], client: Any) -> Any:
    await client.connect(timeout=5)
    factory = seen.get("httpx_client_factory")
    assert factory is not None, "工厂注入口径被破坏：这里必须能看到 httpx_client_factory"
    built = factory()
    try:
        return built._transport._pool._ssl_context
    finally:
        await built.aclose()


def _assert_unverified(ssl_context: Any) -> None:
    # httpx 0.28 把 verify=False 落成"不校验证书链、不校验主机名"的 SSLContext。
    assert isinstance(ssl_context, ssl.SSLContext)
    assert ssl_context.check_hostname is False
    assert ssl_context.verify_mode == ssl.CERT_NONE


def test_stamp_helper_only_accepts_boolean():
    client = SimpleNamespace()
    patch.stamp_mcp_client_verify_ssl(client, {"verify_ssl": False})
    assert client._jws_verify_ssl is False

    other = SimpleNamespace()
    patch.stamp_mcp_client_verify_ssl(other, {"verify_ssl": "false"})
    assert getattr(other, "_jws_verify_ssl", None) is None


@pytest.mark.asyncio
async def test_stamped_client_connects_without_verification(transport_kwargs):
    patch.apply_mcp_call_timeout_patch()
    client = _make_client("insecure")
    patch.stamp_mcp_client_verify_ssl(client, {"verify_ssl": False})

    ssl_context = await _injected_ssl_context(transport_kwargs, client)

    _assert_unverified(ssl_context)


@pytest.mark.asyncio
async def test_unstamped_client_keeps_strict_context(transport_kwargs):
    patch.apply_mcp_call_timeout_patch()
    client = _make_client("strict")

    ssl_context = await _injected_ssl_context(transport_kwargs, client)

    assert isinstance(ssl_context, ssl.SSLContext)
    assert ssl_context.check_hostname is True
    assert ssl_context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
async def test_global_switch_disables_verification_for_unstamped_client(
    transport_kwargs, monkeypatch
):
    monkeypatch.setenv("JIUWENSWARM_SSL_VERIFY", "0")
    patch.apply_mcp_call_timeout_patch()
    client = _make_client("global-off")

    ssl_context = await _injected_ssl_context(transport_kwargs, client)

    _assert_unverified(ssl_context)


def test_toolmgr_created_client_carries_stamp():
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

    patch.apply_mcp_call_timeout_patch()
    cfg = McpServerConfig(
        server_name="gateway",
        server_path="https://gateway.internal/mcp",
        client_type="streamable-http",
        params={"verify_ssl": False},
    )

    client = ToolMgr._create_client(cfg)

    # config.yaml mcp.servers 走 add_mcp_server → ToolMgr._create_client，印章在这里补。
    assert getattr(client, "_jws_verify_ssl") is False
