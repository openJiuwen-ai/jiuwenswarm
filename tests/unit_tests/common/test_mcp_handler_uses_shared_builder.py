# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""/mcp handler 须走 build_mcp_server_config（鉴权与 http 别名）。"""

from __future__ import annotations

import importlib.util
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def _load_mcp_handler_module():
    """绕过 handlers 包 __init__（会拉 harness rails）。"""
    path = (
        Path(__file__).resolve().parents[3]
        / "jiuwenswarm"
        / "server"
        / "handlers"
        / "mcp.py"
    )
    spec = importlib.util.spec_from_file_location("jws_mcp_handler_isolated", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("auth_key", ["auth", "AUTH"])
def test_mask_sensitive_fields_redacts_whole_auth_without_mutating_input(auth_key):
    mcp_handler = _load_mcp_handler_module()
    payload = {"items": [{auth_key: {
        "access_key": "fixture-ak", "secret_key": "fixture-sk", "security_token": "fixture-token",
        "v3_credential": {"access_key": "v3-ak", "secret_key": "v3-sk"},
    }, "name": "iam", "headers": {"Authorization": "Bearer static-token"}}]}
    original = deepcopy(payload)
    masked = mcp_handler._mask_sensitive_fields(payload)
    assert masked == {"items": [{auth_key: "***", "name": "iam", "headers": {"Authorization": "***"}}]}
    assert payload == original


@pytest.mark.asyncio
async def test_mcp_list_response_redacts_iam_credentials(monkeypatch):
    mcp_handler = _load_mcp_handler_module()
    entry = {"name": "iam-config", "transport": "sse", "auth": {
        "kind": "huawei_cloud_iam", "access_key": "fixture-ak", "secret_key": "fixture-sk",
        "security_token": "fixture-token", "v3_credential": {"access_key": "v3-ak"},
    }}
    original = deepcopy(entry)
    monkeypatch.setattr(mcp_handler, "is_enterprise", lambda: False)
    monkeypatch.setattr(mcp_handler, "get_mcp_servers", lambda: [entry])
    send_wire = AsyncMock()
    ctx = SimpleNamespace(
        request=SimpleNamespace(request_id="iam-list", channel_id="web", params={"action": "list"}),
        sink=SimpleNamespace(send_wire=send_wire),
    )
    await mcp_handler.handle_command_mcp(ctx)
    send_wire.assert_awaited_once()
    public = json.dumps(send_wire.call_args.args[0])
    assert "iam-config" in public and "***" in public
    for credential in ("fixture-ak", "fixture-sk", "fixture-token", "v3-ak"):
        assert credential not in public
    assert entry == original


@pytest.mark.asyncio
async def test_fetch_mcp_tools_maps_headers_and_http_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp_handler = _load_mcp_handler_module()
    captured: dict = {}

    class FakeClient:
        async def connect(self):
            return True

        async def list_tools(self):
            return [
                SimpleNamespace(
                    id="t1",
                    name="qa_echo",
                    description="echo",
                    input_params={"type": "object"},
                )
            ]

        async def disconnect(self):
            return True

    def fake_create_client(cfg):
        captured["cfg"] = cfg
        return FakeClient()

    monkeypatch.setattr(
        "openjiuwen.core.runner.resources_manager.tool_manager.ToolMgr._create_client",
        staticmethod(fake_create_client),
    )

    tools = await mcp_handler._fetch_mcp_tools_from_config(
        {
            "name": "qa-noauth",
            "transport": "http",
            "url": "http://192.168.1.96:18014/mcp",
            "headers": {"Authorization": "Bearer sds-token"},
            "timeout_s": 0.5,
        }
    )
    assert len(tools) == 1
    cfg = captured["cfg"]
    assert cfg.client_type == "streamable-http"
    assert cfg.auth_headers == {"Authorization": "Bearer sds-token"}
    assert cfg.params.get("timeout_s") == 0.5
    assert "headers" not in (cfg.params or {})
