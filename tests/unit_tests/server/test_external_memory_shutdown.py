# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""External-memory draining is a server lifecycle operation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.rails.memory import external_memory_rail

from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer


@pytest.fixture
def server():
    instance = AgentWebSocketServer.__new__(AgentWebSocketServer)
    instance._stop_main_services = AsyncMock()
    instance._stop_personal_context_best_effort = AsyncMock()
    return instance


@pytest.mark.asyncio
async def test_stop_awaits_memory_drain_after_stopping_requests(server, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()

    async def drain():
        server._stop_main_services.assert_awaited_once()
        started.set()
        await release.wait()

    hook = AsyncMock(side_effect=drain)
    monkeypatch.setattr(
        external_memory_rail, "drain_external_memory", hook, raising=False
    )
    stop = asyncio.create_task(server.stop())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert not stop.done()
    finally:
        release.set()
        await stop
    hook.assert_awaited_once()


@pytest.mark.asyncio
async def test_drain_failure_preserves_original_stop_error(server, monkeypatch):
    server._stop_main_services.side_effect = RuntimeError("stop failed")
    drain = AsyncMock(side_effect=ValueError("drain failed"))
    monkeypatch.setattr(
        external_memory_rail, "drain_external_memory", drain, raising=False
    )

    with pytest.raises(RuntimeError, match="stop failed"):
        await server.stop()
    drain.assert_awaited_once()
    server._stop_personal_context_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_drain_preserves_other_cleanup_and_propagates(
    server, monkeypatch
):
    worker = SimpleNamespace(aclose=AsyncMock())
    server._rsi_handlers = SimpleNamespace(context=SimpleNamespace(worker=worker))
    drain = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(
        external_memory_rail, "drain_external_memory", drain, raising=False
    )

    with pytest.raises(asyncio.CancelledError):
        await server.stop()
    worker.aclose.assert_awaited_once()
    server._stop_personal_context_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_supports_core_without_drain_hook(server, monkeypatch):
    monkeypatch.delattr(external_memory_rail, "drain_external_memory", raising=False)
    await server.stop()
    server._stop_personal_context_best_effort.assert_awaited_once()
