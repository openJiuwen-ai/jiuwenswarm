# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check the TLS policy through both MCP command implementations."""

from unittest.mock import AsyncMock, patch

import pytest

from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr
from jiuwenswarm.server.handlers import mcp as mcp_handlers
from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["", "agentos"])
@pytest.mark.parametrize("commands", [mcp_handlers, AgentWebSocketServer], ids=["handler", "websocket"])
@pytest.mark.parametrize(("update", "expected"), [
    ({}, False),
    ({"server_tls_verify": True}, True),
    ({"server_tls_verify": None}, True),
    ({"server_tls_verify": "false"}, True),
])
async def test_edit_preserves_or_restores_tls_through_sdk_precheck(monkeypatch, profile, commands, update, expected):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", profile)
    current = {"name": "example", "transport": "sse", "url": "https://example.test/sse",
               "server_tls_verify": False}
    entry = commands._normalize_mcp_payload(update, current=current)
    assert entry["server_tls_verify"] is expected

    client = AsyncMock()
    client.connect.return_value = True
    with patch.object(ToolMgr, "_create_client", return_value=client) as create:
        ok, reason = await commands._pre_check_mcp_server(entry)
    assert ok, reason
    create.assert_called_once()
    cfg = create.call_args.args[0]
    assert cfg.server_tls_verify is expected
    assert cfg.use_system_truststore is (profile == "agentos" and expected)
