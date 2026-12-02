# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-OAuth probe failures: classify the cause and keep the token unless rejected."""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest


def _server(probe_result: tuple[bool, str]):
    class _Manager:
        async def probe_mcp_live_connection(self, name: str):
            return probe_result

        def sync_mcp_credentials(self) -> None:
            pass

    class _Server:
        _agent_manager = _Manager()

        @staticmethod
        def _mask_sensitive_fields(item: dict) -> dict:
            return item

    return _Server()


async def _run(name: str, probe_result: tuple[bool, str]):
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.mcp import oauth_flow, registry

    registry.clear_connect_cancel(name)
    rollback = Mock()
    with (
        patch.object(oauth_flow, "load_oauth_credentials", return_value={"access_token": "t"}),
        patch.object(registry, "complete_host_oauth_auth", return_value={"name": name}),
        patch.object(registry, "rollback_failed_connect", new=rollback),
        patch("jiuwenswarm.server.runtime.mcp.state_store.set_mcp_state") as set_state,
    ):
        result = await AgentWebSocketServer._await_host_oauth_auth(
            _server(probe_result), name, max_attempts=1, delay=0,
        )
    return result, rollback, set_state


@pytest.mark.asyncio
async def test_transient_probe_failure_keeps_oauth_credentials() -> None:
    """A timeout/unreachable probe right after OAuth must not wipe the token."""
    result, rollback, set_state = await _run(
        "canva", (False, "unreachable: ConnectError: connection reset"),
    )
    assert result["type"] == "auth_failed"
    assert result["code"] == "MCP_UNREACHABLE"
    assert result["error"] == "Cannot reach the server; check the address and network"
    rollback.assert_called_once_with("canva", wipe_credentials=False)
    set_state.assert_not_called()


@pytest.mark.asyncio
async def test_rejected_token_wipes_oauth_credentials() -> None:
    result, rollback, set_state = await _run(
        "canva", (False, "auth rejected (HTTP 401)"),
    )
    assert result["type"] == "auth_failed"
    assert result["code"] == "MCP_AUTH_REJECTED"
    assert result["error"] == "Authentication rejected by the server; check the token"
    rollback.assert_called_once_with("canva", wipe_credentials=True)
    set_state.assert_not_called()
