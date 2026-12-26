# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shutdown notification is awaited while handlers and the bus remain live."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_end import register_server_end_event
from jiuwenswarm.server.runtime import managed_memory_http, memory_service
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
    monkeypatch.setattr(memory_service, "bundled_memory_service", memory_service.BundledMemoryService())
    listener = SimpleNamespace(stop=Mock())
    monkeypatch.setattr(managed_memory_http, "managed_memory_http", listener)
    runtime = WorkerRuntime(
        server=SimpleNamespace(stop=AsyncMock()), stop_event=asyncio.Event(),
        profile_prewarmer=SimpleNamespace(close=AsyncMock(side_effect=OSError("failed"))),
    )
    with pytest.raises(OSError, match="failed"):
        await runtime.shutdown()
    stop.assert_awaited_once()
    owner.close.assert_awaited_once()
    listener.stop.assert_called_once()


@pytest.mark.asyncio
async def test_bundled_http_starts_only_on_demand_and_reopens_after_toggle(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as host_config
    from jiuwenswarm.extensions_v2.management import adapter

    config = {"memory": {"plugin": {"enabled": True}, "builtin": {"jiuwen": {
        "mode": "http", "sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64}},
    }}}}
    monkeypatch.setattr(host_config, "get_config", lambda: config)
    monkeypatch.setattr(memory_service, "bundled_memory_enabled", lambda: config["memory"]["plugin"]["enabled"])
    monkeypatch.setattr(memory_service, "save_bundled_memory_enabled",
                        lambda value: config["memory"]["plugin"].update(enabled=value))
    monkeypatch.setattr(managed_memory_http, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWEN_MEMORY_EXTERNAL_ENABLED", raising=False)
    owner = memory_service.BundledMemoryService()
    listener = managed_memory_http.ManagedMemoryHttp()
    monkeypatch.setattr(memory_service, "bundled_memory_service", owner)
    monkeypatch.setattr(managed_memory_http, "managed_memory_http", listener)

    async def toggle(enabled):
        request = adapter._Request(package_id="agent-memory", enable=enabled)
        return await adapter._dispatch(None, adapter.ReqMethod.EXTENSIONS_V2_SET_ENABLED.value, request)

    try:
        assert not listener.status()["running"]
        await asyncio.gather(owner.prepare(config), owner.prepare(config))
        before = listener.connection_options()
        await toggle(False)
        assert not listener.status()["running"]
        with pytest.raises(ValueError, match="disabled"):
            await owner.prepare(config)

        await toggle(True)
        assert listener.status()["running"]
        assert listener.connection_options()["api_key"] != before["api_key"]
    finally:
        await owner.shutdown()
    assert not listener.status()["running"]
    assert config["memory"]["plugin"]["enabled"] is True


@pytest.mark.asyncio
async def test_disable_drains_memory_sessions_before_stopping_transports(monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import system_plugin
    from jiuwenswarm.server.runtime import memory_local_service

    order = []
    entered, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(memory_service, "save_bundled_memory_enabled", lambda _: order.append("disable"))

    async def drain():
        entered.set()
        await release.wait()
        order.append("drained")

    monkeypatch.setattr(system_plugin, "release_system_memory_sessions", drain)
    monkeypatch.setattr(memory_local_service, "local_memory_service", SimpleNamespace(
        stop=AsyncMock(side_effect=lambda: order.append("local_stop")),
    ))
    monkeypatch.setattr(managed_memory_http, "managed_memory_http", SimpleNamespace(
        stop=Mock(side_effect=lambda: order.append("http_stop")),
    ))
    owner = memory_service.BundledMemoryService()
    closing = asyncio.create_task(owner.set_enabled(False))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert order == ["disable"]
        with pytest.raises(ValueError, match="stopping"):
            await owner.prepare({})
    finally:
        release.set()
        await asyncio.wait_for(closing, 2)
    assert order == ["disable", "drained", "local_stop", "http_stop"]


@pytest.mark.asyncio
async def test_external_connection_never_acquires_service_ownership(tmp_path, monkeypatch):
    pytest.importorskip("jiuwen_memory_entry.local.swarm")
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
