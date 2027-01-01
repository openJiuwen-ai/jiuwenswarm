# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Probe failure in the shared connect flow must not leave a record connecting."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest


def _services(probe_result: tuple[bool, str]) -> SimpleNamespace:
    manager = SimpleNamespace(
        probe_mcp_live_connection=AsyncMock(return_value=probe_result),
        sync_mcp_credentials=Mock(),
    )
    return SimpleNamespace(agent_manager=manager)


@pytest.mark.anyio
async def test_install_flow_probe_failure_settles_connecting_record() -> None:
    from jiuwenswarm.server.runtime.mcp import connection_ops, registry

    settle = Mock()
    rollback = Mock()
    with (
        patch.object(
            registry,
            "connect_mcp",
            new=AsyncMock(return_value={"name": "hub-mcp"}),
        ),
        patch.object(registry, "was_connect_cancelled", return_value=False),
        patch.object(registry, "settle_connecting_mcp", new=settle),
        patch.object(registry, "rollback_failed_connect", new=rollback),
    ):
        result = await connection_ops.run_mcp_connect_flow(
            _services((False, "unreachable")),
            "hub-mcp",
            rollback_on_probe_failure=False,
        )

    assert result["type"] == "connect_failed"
    assert result["code"] == "MCP_UNREACHABLE"
    settle.assert_called_once_with("hub-mcp", probe_ok=False)
    rollback.assert_not_called()


@pytest.mark.anyio
async def test_connect_flow_probe_failure_rolls_back_by_default() -> None:
    from jiuwenswarm.server.runtime.mcp import connection_ops, registry

    settle = Mock()
    rollback = Mock()
    with (
        patch.object(
            registry,
            "connect_mcp",
            new=AsyncMock(return_value={"name": "hub-mcp"}),
        ),
        patch.object(registry, "was_connect_cancelled", return_value=False),
        patch.object(registry, "settle_connecting_mcp", new=settle),
        patch.object(registry, "rollback_failed_connect", new=rollback),
    ):
        result = await connection_ops.run_mcp_connect_flow(
            _services((False, "unreachable")), "hub-mcp"
        )

    assert result["type"] == "connect_failed"
    rollback.assert_called_once_with("hub-mcp", wipe_credentials=False)
    settle.assert_not_called()
