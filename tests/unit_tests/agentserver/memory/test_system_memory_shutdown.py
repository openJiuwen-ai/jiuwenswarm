# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shutdown notification is awaited while handlers and the bus remain live."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_end import register_server_end_event
from jiuwenswarm.server.runtime.memory_local_service import LocalMemoryServiceOwner
from jiuwenswarm.server.worker.runtime_host import WorkerRuntime


@pytest.mark.asyncio
async def test_server_end_waits_before_withdrawing_bus(monkeypatch):
    bus = ExtensionEventBus()
    register_server_end_event(bus)
    entered, release = asyncio.Event(), asyncio.Event()
    order = []

    async def handle(event, ops, next_handler):
        order.append("entered")
        entered.set()
        await release.wait()
        order.append("finished")
        return await next_handler(event)

    bus.register_event_handler("server.end", handle, {}, HandlerLevel.USER)
    await bus.trigger(Event("ops.build", None))
    manager = SimpleNamespace(shutdown=AsyncMock(side_effect=lambda: order.append("manager")))
    state = SimpleNamespace(
        bus=bus, manager=manager, authorization=SimpleNamespace(close=Mock()),
        measurement=SimpleNamespace(close=AsyncMock()), compact=SimpleNamespace(close=AsyncMock()),
        webui=SimpleNamespace(stop_state_refresh=AsyncMock(), shutdown=AsyncMock()),
    )
    monkeypatch.setattr(assembly, "_ASSEMBLY", state)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", None)
    monkeypatch.setattr(assembly, "_publish_extension_bus", lambda _: order.append("withdraw"))
    task = asyncio.create_task(assembly.shutdown_extensions())
    await asyncio.wait_for(entered.wait(), 2)
    assert order == ["entered"]
    release.set()
    await asyncio.wait_for(task, 2)
    assert order == ["entered", "finished", "withdraw", "manager"]


@pytest.mark.asyncio
async def test_early_worker_cleanup_failure_still_notifies_extensions(monkeypatch):
    from jiuwenswarm.server.runtime import memory_local_service

    stop = AsyncMock()
    monkeypatch.setattr(assembly, "shutdown_extensions", stop)
    owner = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(memory_local_service, "local_memory_service", owner)
    runtime = WorkerRuntime(
        server=SimpleNamespace(stop=AsyncMock()), stop_event=asyncio.Event(),
        profile_prewarmer=SimpleNamespace(close=AsyncMock(side_effect=OSError("failed"))),
    )
    with pytest.raises(OSError, match="failed"):
        await runtime.shutdown()
    stop.assert_awaited_once()
    owner.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_external_connection_never_acquires_service_ownership(tmp_path, monkeypatch):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local is optional in HTTP-only builds")
    from jiuwen_memory_entry.local import swarm
    from jiuwenswarm.agents.harness.common.memory import local_connection

    constructor = Mock()
    monkeypatch.setattr(swarm, "SwarmLocalService", constructor)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", lambda *a, **k: {"install_id": "external"})
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", lambda *a, **k: None)
    owner = LocalMemoryServiceOwner()
    result = await owner.prepare({}, {"home": str(tmp_path), "managed": False})
    await owner.close()
    assert result["install_id"] == "external"
    constructor.assert_not_called()
