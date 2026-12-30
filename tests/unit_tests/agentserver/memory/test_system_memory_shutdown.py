# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the bundled memory switch, startup and Worker shutdown."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.server.runtime import managed_memory_http, memory_service
from jiuwenswarm.server.worker.runtime_host import WorkerRuntime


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
async def test_bundled_http_starts_only_on_demand_and_reopens_after_toggle(tmp_path, monkeypatch, memory_manager):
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
        return await adapter._dispatch(memory_manager, adapter.ReqMethod.EXTENSIONS_V2_SET_ENABLED.value, request)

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


@pytest.mark.parametrize("memory,expected", [
    (None, True), ("invalid", True), ({"plugin": None}, True), ({"plugin": []}, True),
    ({"plugin": {}}, True), ({"plugin": {"enabled": False}}, False), ({"plugin": {"enabled": "true"}}, False),
])
def test_memory_switch_handles_missing_or_malformed_sections(monkeypatch, memory, expected):
    from jiuwenswarm.common import config, memory_config

    monkeypatch.setattr(config, "get_config_raw", lambda: {"memory": memory})
    assert memory_config.bundled_memory_enabled() is expected
    assert memory_config.session_memory_default_enabled({"memory": memory}) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("memory", [None, {"plugin": None}, {"plugin": {"default_enabled": False}}])
async def test_disable_repairs_empty_sections_before_stopping(memory, tmp_path, monkeypatch):
    from jiuwenswarm.common import config, memory_config
    from jiuwenswarm.server.runtime import memory_local_service

    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"other": "keep", "memory": memory}), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    stop = AsyncMock()
    monkeypatch.setattr(memory_local_service.local_memory_service, "stop", stop)
    monkeypatch.setattr(managed_memory_http.managed_memory_http, "stop", Mock())
    await memory_service.BundledMemoryService().set_enabled(False)
    stop.assert_awaited_once()
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["other"] == "keep"
    assert saved["memory"]["plugin"] == {**((memory or {}).get("plugin") or {}), "enabled": False}
    assert memory_config.session_memory_default_enabled(saved) is (memory is None or memory["plugin"] is None)
    memory_config.save_bundled_memory_enabled(True)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["memory"]["plugin"]["enabled"] is True


@pytest.mark.parametrize("memory", ["invalid", {"plugin": ["keep"]}])
def test_switch_does_not_overwrite_malformed_sections(memory, tmp_path, monkeypatch):
    from jiuwenswarm.common import config, memory_config

    path = tmp_path / "config.yaml"
    original = yaml.safe_dump({"memory": memory})
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    with pytest.raises(ValueError, match="mapping"):
        memory_config.save_bundled_memory_enabled(False)
    assert path.read_text(encoding="utf-8") == original


@pytest.fixture
def memory_manager(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management import adapter

    root = Path(assembly.__file__).resolve().parents[1] / "resources/builtin_extension_pks/agent-memory"
    record = SimpleNamespace(root=root, package_id="agent-memory")
    manager = SimpleNamespace(
        query=AsyncMock(return_value=adapter.QueryResult()), active_packages=lambda: [record],
        prepared_packages=SimpleNamespace(roots=((root, {"package_id": record.package_id}),)),
    )
    monkeypatch.setattr(adapter, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(adapter, "resolve_examples_dir", lambda: tmp_path / "examples")
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "inactive", "different_root"])
async def test_memory_enable_requires_the_loaded_builtin(memory_manager, tmp_path, monkeypatch, case):
    from jiuwenswarm.extensions_v2.management import adapter

    if case == "missing":
        memory_manager.prepared_packages.roots = ()
    elif case == "inactive":
        memory_manager.active_packages = lambda: []
    else:
        memory_manager.active_packages()[0].root = tmp_path / "other"
    toggle = AsyncMock()
    monkeypatch.setattr(memory_service.bundled_memory_service, "set_enabled", toggle)
    method = adapter.ReqMethod.EXTENSIONS_V2_SET_ENABLED.value
    with pytest.raises(adapter.PackageNotFound):
        await adapter._dispatch(memory_manager, method, adapter._Request(package_id="agent-memory", enable=True))
    result = await adapter._dispatch(memory_manager, method, adapter._Request(package_ids=("agent-memory",), enable=True))
    assert result["results"][0]["code"] == "PACKAGE_NOT_FOUND"
    toggle.assert_not_awaited()
    await adapter._dispatch(memory_manager, method, adapter._Request(package_id="agent-memory", enable=False))
    toggle.assert_awaited_once_with(False)


@pytest.mark.asyncio
async def test_batch_disable_still_stops_memory_after_package_load_failure(memory_manager, monkeypatch):
    from jiuwenswarm.extensions_v2.management import adapter

    memory_manager.active_packages = lambda: []
    monkeypatch.setattr(adapter, "bundled_memory_enabled", lambda: True)
    toggle = AsyncMock()
    monkeypatch.setattr(memory_service.bundled_memory_service, "set_enabled", toggle)
    result = await adapter._dispatch(
        memory_manager, adapter.ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
        adapter._Request(package_ids=("agent-memory",), enable=False),
    )
    assert result["results"][0]["ok"]
    toggle.assert_awaited_once_with(False)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_memory_switch_matches_builtin_list_and_detail(memory_manager, monkeypatch, enabled):
    from jiuwenswarm.extensions_v2.management import adapter

    manager = memory_manager
    record = manager.active_packages()[0]
    monkeypatch.setattr(adapter, "bundled_memory_enabled", lambda: enabled)
    mine = await adapter._dispatch(
        manager, adapter.ReqMethod.EXTENSIONS_V2_CATALOG.value, adapter._Request(scope="mine"),
    )
    detail = await adapter._dispatch(
        manager, adapter.ReqMethod.EXTENSIONS_V2_SHOW.value, adapter._Request(package_id=record.package_id),
    )
    assert len(mine["packages"]) == 1
    for card in (mine["packages"][0], detail["package"]):
        assert card["packageId"] == record.package_id
        assert card["source"] == "builtin"
        assert card["installed"] and card["canToggle"]
        assert card["enabled"] is enabled
        assert card["active"] is enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,target", [(False, True), (True, False), (False, False), (True, True)])
async def test_batch_memory_toggle_uses_global_switch(memory_manager, monkeypatch, enabled, target):
    from jiuwenswarm.extensions_v2.management import adapter

    monkeypatch.setattr(adapter, "bundled_memory_enabled", lambda: enabled)
    toggle = AsyncMock()
    monkeypatch.setattr(memory_service.bundled_memory_service, "set_enabled", toggle)
    result = await adapter._dispatch(
        memory_manager, adapter.ReqMethod.EXTENSIONS_V2_SET_ENABLED.value,
        adapter._Request(package_ids=("agent-memory",), enable=target),
    )
    assert result["results"][0]["ok"]
    if enabled == target:
        assert result["results"][0]["skipped"]
        toggle.assert_not_awaited()
    else:
        toggle.assert_awaited_once_with(target)


@pytest.mark.asyncio
async def test_batch_uninstall_rejects_memory_before_disabling(memory_manager, monkeypatch):
    from jiuwenswarm.extensions_v2.management import adapter

    monkeypatch.setattr(adapter, "bundled_memory_enabled", lambda: True)
    toggle = AsyncMock()
    monkeypatch.setattr(memory_service.bundled_memory_service, "set_enabled", toggle)
    result = await adapter._dispatch(
        memory_manager, adapter.ReqMethod.EXTENSIONS_V2_UNINSTALL.value,
        adapter._Request(package_ids=("agent-memory",)),
    )
    assert result["results"][0]["code"] == "PACKAGE_NOT_FOUND"
    assert not result["reports"]
    toggle.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("active,enabled,expected", [(False, True, 0), (True, False, 0), (True, True, 1)])
async def test_worker_prepares_only_enabled_memory_plugin(monkeypatch, active, enabled, expected):
    from jiuwenswarm.common import config, memory_config
    from jiuwenswarm.server.worker import lifecycle

    host = {"memory": {"plugin": {"default_enabled": True}}}
    records = [SimpleNamespace(package_id="agent-memory")] if active else []
    manager = SimpleNamespace(active_packages=lambda: records)
    monkeypatch.setattr(memory_config, "bundled_memory_enabled", lambda: enabled)
    monkeypatch.setattr(config, "get_config", lambda: host)
    prepare = AsyncMock()
    monkeypatch.setattr(memory_service.bundled_memory_service, "prepare", prepare)
    await lifecycle._prepare_bundled_memory_service(manager)
    assert prepare.await_count == expected
    if expected:
        prepare.assert_awaited_once_with(host)


def test_default_model_refresh_does_not_restart_local(monkeypatch, tmp_path):
    discovery = pytest.importorskip("jiuwen_memory_entry.local.discovery")
    from jiuwenswarm.agents.harness.common.memory import local_connection

    monkeypatch.setattr(managed_memory_http, "_default_model_settings", lambda _: {"model": "changed"})
    ensure = Mock(side_effect=AssertionError("Background refresh must not start Local"))
    monkeypatch.setattr(discovery, "ensure_service", ensure)
    monkeypatch.setattr(discovery, "live_discovery", lambda _: None)
    local_connection.sync_local_memory_default_model({}, "swarm", home=tmp_path, live_only=True)
    ensure.assert_not_called()
