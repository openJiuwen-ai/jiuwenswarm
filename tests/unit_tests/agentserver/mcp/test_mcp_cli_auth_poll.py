# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the CLI auth poller (``_await_cli_auth``).

After ``connect_mcp`` returns an ``auth_required`` sentinel (the CLI process
already opened the browser), :meth:`_handle_mcp_connect` calls
``_await_cli_auth`` which holds the RPC open — the frontend shows a
"connecting…" spinner — and loops ``complete_cli_auth`` until the user
finishes OAuth, then returns a single ``connected`` (or ``auth_failed`` on
timeout/error) dict for the handler to send as the RPC response.

These tests pin that contract. ``max_attempts``/``delay`` are injected as
tiny values so the loop resolves in milliseconds (no real sleep, no 10-min
wait); ``complete_cli_auth`` is mocked so no real CLI runs.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest


def _pending_item(name: str = "feishu") -> dict[str, Any]:
    """complete_cli_auth result while the user hasn't finished in browser."""
    return {
        "name": name,
        "integration_type": "cli",
        "auth_required": True,
        "auth_pending": True,
        "step_index": 0,
        "output": "auth process still running",
    }


def _connected_item(name: str = "feishu") -> dict[str, Any]:
    """complete_cli_auth result after OAuth completed."""
    return {
        "name": name,
        "integration_type": "cli",
        "auth_required": False,
        "installed_skills": ["feishu"],
    }


class _Poll:
    """轮询本身不碰服务器。登录完成后的收尾用一个假函数顶上。"""

    def __init__(self) -> None:
        self.finalize = AsyncMock(return_value={
            "type": "connected", "name": "feishu", "applied": True,
            "item": _connected_item(),
        })


async def _await(poll: _Poll, *args, **kwargs):
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.mcp.connection_ops import await_cli_auth

    with patch(
        "jiuwenswarm.server.runtime.mcp.connection_ops.finalize_cli_auth",
        poll.finalize,
    ):
        return await await_cli_auth(SimpleNamespace(), *args, **kwargs)


@pytest.mark.anyio
async def test_await_returns_connected_after_auth_completes() -> None:
    """Pending → pending → connected: returns the connected payload once."""
    poll = _Poll()

    results = [_pending_item(), _pending_item(), _connected_item()]
    with patch(
        "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
        side_effect=results,
    ):
        result = await _await(poll,
            "feishu", 0, max_attempts=10, delay=0,
        )

    assert result["type"] == "connected"
    assert result["name"] == "feishu"
    assert result["applied"] is True


@pytest.mark.anyio
async def test_await_returns_auth_failed_on_timeout() -> None:
    """If every attempt stays pending, returns auth_failed (no crash, no hang)."""
    poll = _Poll()
    poll.finalize = AsyncMock()  # must not run on timeout

    with patch(
        "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
        return_value=_pending_item(),
    ):
        result = await _await(poll,
            "feishu", 0, max_attempts=3, delay=0,
        )

    poll.finalize.assert_not_called()
    assert result["type"] == "auth_failed"
    assert result["name"] == "feishu"
    assert "timed out" in str(result["error"]).lower()


@pytest.mark.anyio
async def test_await_returns_auth_failed_on_exception() -> None:
    """If complete_cli_auth raises, returns auth_failed (not crash)."""
    poll = _Poll()
    poll.finalize = AsyncMock()

    with patch(
        "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
        side_effect=RuntimeError("cli crashed"),
    ):
        result = await _await(poll,
            "feishu", 0, max_attempts=10, delay=0,
        )

    poll.finalize.assert_not_called()
    assert result["type"] == "auth_failed"
    assert "cli crashed" in str(result["error"])


@pytest.mark.anyio
async def test_await_multi_step_advances_step_index_then_connected() -> None:
    """Multi-step CLI: step 0 done → step 1 needs user → step 1 done → connected.

    ``complete_cli_auth`` carries the authoritative ``step_index`` for the
    *next* poll when a step completes and the next needs user action. The
    poller must adopt it as ``cur_step`` so subsequent polls query the new
    step — otherwise it re-queries step 0 forever (a real dead-loop on
    multi-step CLIs).
    """
    poll = _Poll()
    calls: list[int] = []

    def fake_complete_cli_auth(name: str, step_index: int, **kw: Any) -> dict[str, Any]:
        calls.append(step_index)
        if step_index == 0:
            if len(calls) == 1:
                return _pending_item()  # step 0 still pending
            # step 0 done → advanced to step 1, which needs user action.
            return {
                "name": name, "integration_type": "cli",
                "auth_required": True, "step_index": 1, "steps_total": 2,
                "auth_url": "https://accounts.feishu.cn/login?step=2",
                "auth_domain": "accounts.feishu.cn",
            }
        # step_index == 1
        if len(calls) == 3:
            return _pending_item()  # step 1 still pending
        return _connected_item()  # step 1 done → connected

    with patch(
        "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
        side_effect=fake_complete_cli_auth,
    ):
        result = await _await(poll,
            "feishu", 0, max_attempts=10, delay=0,
        )

    # step_index sequence must advance: 0, 0, 1, 1 (NOT 0,0,0,0 — the
    # dead-loop signature). Call 2 returns step_index=1, which the poller
    # must adopt for call 3.
    assert calls == [0, 0, 1, 1], f"step_index did not advance: {calls}"
    assert result["type"] == "connected"

@pytest.mark.anyio
async def test_await_returns_cancelled_when_user_cancels() -> None:
    """If the user cancels (mcp.cancel_connect) while the poller waits, the
    hold-open RPC unwinds with ``cancelled`` instead of polling to timeout."""
    from jiuwenswarm.server.runtime.mcp import registry

    poll = _Poll()
    poll.finalize = AsyncMock()  # must not run on cancel

    with (
        patch("jiuwenswarm.server.runtime.mcp.cli_driver.cancel_pending_auth_proc"),
        patch("jiuwenswarm.server.runtime.mcp.state_store.get_mcp_record", return_value=None),
    ):
        registry.cancel_connect("feishu")
    try:
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
            return_value=_pending_item(),
        ):
            result = await _await(poll,
                "feishu", 0, max_attempts=10, delay=0,
            )
    finally:
        registry.clear_connect_cancel("feishu")

    poll.finalize.assert_not_called()
    assert result["type"] == "cancelled"
    assert result["name"] == "feishu"


@pytest.mark.anyio
async def test_await_returns_cancelled_when_cancel_arrives_mid_poll() -> None:
    """Cancel landing between polls is picked up on the next iteration."""
    from jiuwenswarm.server.runtime.mcp import registry

    poll = _Poll()
    poll.finalize = AsyncMock()

    def _pending_then_cancel(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # First poll returns pending, then the user cancels.
        registry.cancel_connect("feishu")
        return _pending_item()

    try:
        with patch(
            "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
            side_effect=_pending_then_cancel,
        ):
            result = await _await(poll,
                "feishu", 0, max_attempts=10, delay=0,
            )
    finally:
        registry.clear_connect_cancel("feishu")

    poll.finalize.assert_not_called()
    assert result["type"] == "cancelled"


def _cancelled_item(name: str = "feishu") -> dict[str, Any]:
    """Registry result for a request that was cancelled while it ran."""
    return {"type": "cancelled", "name": name, "integration_type": "cli"}


def _management_host(**methods: Any) -> Any:
    from types import SimpleNamespace

    from jiuwenswarm.server.management.mcp import McpManagement

    management = object.__new__(McpManagement)
    management.host = SimpleNamespace(**methods)
    return management


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["connection_ops", "management"])
async def test_await_does_not_finalize_a_cancelled_item(entry: str) -> None:
    """A reconnect clears the cancel marker, so the marker alone would let the
    cancelled request report the connector as connected."""
    from jiuwenswarm.server.runtime.mcp import registry

    poll = _Poll()
    assert not registry.was_connect_cancelled("feishu")
    with patch(
        "jiuwenswarm.server.runtime.mcp.registry.complete_cli_auth",
        return_value=_cancelled_item(),
    ):
        if entry == "management":
            host = _management_host(_finalize_cli_auth=poll.finalize)
            result = await host._await_cli_auth("feishu", 0, max_attempts=2, delay=0)
        else:
            result = await _await(poll, "feishu", 0, max_attempts=2, delay=0)

    poll.finalize.assert_not_called()
    assert result == {"type": "cancelled", "name": "feishu"}


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["connection_ops", "management"])
async def test_connect_does_not_probe_a_cancelled_item(entry: str) -> None:
    """Same for the connect flow: no probe, no flip to connected."""
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.mcp.connection_ops import run_mcp_connect_flow

    manager = SimpleNamespace(probe_mcp_live_connection=AsyncMock(return_value=(True, "")))
    with (
        patch(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            return_value=_cancelled_item(),
        ),
        patch("jiuwenswarm.server.runtime.mcp.state_store.set_mcp_state") as set_state,
    ):
        if entry == "management":
            host = _management_host(_agent_manager=manager, _mask_sensitive_fields=dict)
            result = await host._run_mcp_connect_flow("feishu")
        else:
            result = await run_mcp_connect_flow(SimpleNamespace(agent_manager=manager), "feishu")

    manager.probe_mcp_live_connection.assert_not_called()
    set_state.assert_not_called()
    assert result == {"type": "cancelled", "name": "feishu"}
