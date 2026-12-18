# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The HTTP rollback must not initialize or connect to Local memory."""

import importlib.metadata

import pytest

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
from jiuwenswarm.agents.harness.common.memory import plugin
from jiuwenswarm.server.runtime import managed_memory_http as managed


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code", "team"])
async def test_legacy_local_settings_use_real_managed_http(tmp_path, monkeypatch, scene):
    assert importlib.metadata.version("JiuwenMemory") == "0.2.2"

    def unexpected(*args, **kwargs):
        raise AssertionError("HTTP must not enter Local memory")

    for module in (plugin, builder):
        monkeypatch.setattr(module, "supports_local_memory", unexpected)
    monkeypatch.setattr(builder, "_with_local_memory_turn", unexpected)
    monkeypatch.setattr(builder, "ensure_local_memory_connection", unexpected)
    monkeypatch.setattr(builder, "_initialize_local_memory_service_home", unexpected)
    monkeypatch.setattr(plugin, "ensure_local_memory_connection", unexpected)
    monkeypatch.setattr(plugin, "reconcile_local_memory_config", unexpected)
    monkeypatch.setattr(managed.ManagedMemoryHttp, "_sync_local_model_settings", unexpected)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    monkeypatch.setattr(managed, "_bundled_memory_plugin_settings", lambda _: ({}, {}))
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", "local")
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "local", "connection": "local", "install_id": "old-install",
        "base_url": "http://127.0.0.1:1", "api_key": "stale-key", "agent_id": "main_agent",
        "sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64},
                "extractor": {"default": "keyword"}, "llm": {"default": "echo"}},
    }}}}
    monkeypatch.setattr(managed, "get_config", lambda: config)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    provider = None
    try:
        managed.start_bundled_memory_http()
        assert managed.bundled_memory_available(config)
        assert not managed.bundled_memory_uses_local(config)
        assert managed.public_memory_plugin_settings()["mode"] == "http"
        options = plugin.resolve_memory_plugin_options(config, {}, {})
        assert options["mode"] == "http"
        assert options["base_url"] == manager.status()["base_url"]
        assert options["api_key"] != "stale-key"
        assert not {"sdk", "config_dict", "connection", "install_id"}.intersection(options)
        config["memory"]["builtin"]["jiuwen"] = options
        rail = builder.build_jiuwen_memory_rail(
            config, scene=scene, project="http-regression",
            team_binding={"team": "rollback-team", "member": "main_agent"},
        )
        assert rail is not None
        provider = rail._provider
        await provider.initialize(scope_id="local", session_id="")
        assert provider.is_initialized
        assert provider.get_tool_schemas()
    finally:
        if provider is not None:
            await provider.shutdown()
        manager.stop()
