# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Explicit HTTP must not initialize or connect to Local memory."""


import pytest

from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
from jiuwenswarm.agents.harness.common.memory import local_connection, plugin
from jiuwenswarm.server.runtime import managed_memory_http as managed


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code", "team"])
async def test_explicit_http_uses_real_managed_http(tmp_path, monkeypatch, scene):


    def unexpected(*args, **kwargs):
        raise AssertionError("HTTP must not enter Local memory")

    for module in (plugin, builder):
        monkeypatch.setattr(module, "supports_local_memory", unexpected)
    monkeypatch.setattr(builder, "_with_local_memory_turn", unexpected)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", unexpected)
    monkeypatch.setattr(local_connection, "_initialize_local_memory_service_home", unexpected)
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", unexpected)
    monkeypatch.setattr(managed, "_sync_bundled_local_model", unexpected)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    monkeypatch.setenv("JIUWEN_MEMORY_MODE", "local")
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {
        "mode": "http", "install_id": "old-install",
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
        options = plugin.resolve_memory_plugin_options(config)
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
