# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host model changes update inherited Memory endpoints without replacing user overrides."""

import asyncio
from http.server import BaseHTTPRequestHandler
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    _build_security_provider,
)
from jiuwenswarm.server.runtime import managed_memory_http as managed


def model_config(name):
    return {"models": {"defaults": [{"model_client_config": {
        "model_name": name, "api_base": f"https://{name}.invalid/v1", "api_key": f"synthetic-{name}-key",
    }}]}}


def test_global_default_selection_and_explicit_memory_options(monkeypatch):
    for name in ("JIUWEN_MEMORY_MODEL", "JIUWEN_MEMORY_BASE_URL", "JIUWEN_MEMORY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    config = model_config("first")
    config["models"]["defaults"].append({
        **model_config("selected")["models"]["defaults"][0], "is_default": True,
    })
    assert managed._default_model_settings(config)["llm.default.params.llm_model"] == "selected"
    config["models"]["defaults"][1]["is_default"] = False
    assert managed._default_model_settings(config)["llm.default.params.llm_model"] == "first"
    assert managed._inherits_default_model({})
    assert not managed._inherits_default_model({"sdk": {"globals": {"llm_model": "explicit"}}})
    monkeypatch.setenv("JIUWEN_MEMORY_MODEL", "explicit-env")
    assert not managed._inherits_default_model({})


@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
def test_local_model_update_uses_current_installation(tmp_path, monkeypatch):
    from jiuwen_memory_entry.local import client, discovery, home
    from jiuwenswarm.agents.harness.common.memory import plugin

    config = model_config("selected")
    install_id = "jiuwenswarm-local"
    config["memory"] = {"builtin": {"jiuwen": {"connection": "local", "install_id": install_id}}}
    local_home = home.MemoryHome(tmp_path)
    token_path = local_home.installs_dir / install_id / "token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text("synthetic-token", encoding="utf-8")
    service = object()
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(tmp_path))
    monkeypatch.setattr(managed, "get_config", lambda: config)
    monkeypatch.setattr(plugin, "memory_plugin_default_enabled", lambda: True)
    monkeypatch.setattr(discovery, "ensure_service", lambda _: service)
    service_client = Mock()
    service_client.return_value.update_model_defaults.return_value = {"applied": True}
    monkeypatch.setattr(client, "ServiceClient", service_client)

    settings = managed._default_model_settings(config)
    managed._sync_bundled_local_model(config, install_id)

    service_client.assert_called_once_with(service, "synthetic-token")
    service_client.return_value.update_model_defaults.assert_called_once_with(settings)


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["agent", "code", "team"])
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_local_capture_does_not_resolve_or_send_session_model(monkeypatch, scene):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder
    from jiuwenswarm.common import model_selection_store

    lookup = Mock(side_effect=AssertionError("Capture must use the service model"))
    monkeypatch.setattr(model_selection_store, "get_session_model_selection", lookup)
    sync = AsyncMock(return_value={"stored": True})
    monkeypatch.setattr(AgentMemoryMemoryProvider, "sync_turn", sync)
    provider = builder._instantiate_memory_provider(
        {}, options={"connection": "local", "install_id": "jiuwenswarm-test"},
        markdown_root=None, scene=scene, agent_id="main_agent",
        provider_options={"scene": scene, "collective_coordinates": {
            "team": "test-team", "project": "default",
        }},
    )
    ctx = SimpleNamespace(extra={}, session=SimpleNamespace(get_session_id=lambda: "chosen"))
    provider.enter_memory_turn(ctx, create=True)
    try:
        result = await provider.sync_turn("question", "answer", session_id="memory-session")
        assert result == {"stored": True}
        sync.assert_awaited_once()
        kwargs = sync.await_args.kwargs
        assert kwargs["host_session_id"] == "chosen"
        assert kwargs["event_id"] == provider._memory_turn(ctx)[1]
        assert kwargs["session_id"] == "memory-session"
        assert "request_model" not in kwargs
        lookup.assert_not_called()
    finally:
        provider.leave_memory_turn(ctx)


@pytest.mark.asyncio
@pytest.mark.skip(reason="Local transport retained but disabled during HTTP 0.2.2 rollback")
async def test_local_defaults_update_on_initialization_and_model_reload(tmp_path, monkeypatch):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider
    from jiuwen_memory_entry.local import client, discovery, home
    from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder as builder, plugin
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.server.runtime.agent_manager import AgentManager

    config = model_config("startup")
    install_id = "jiuwenswarm-local"
    config["memory"] = {"builtin": {"jiuwen": {"connection": "local", "install_id": install_id}}}
    token_path = home.MemoryHome(tmp_path).installs_dir / install_id / "token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text("synthetic-token", encoding="utf-8")
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(tmp_path))
    monkeypatch.setattr(config_module, "get_config", lambda: config)
    monkeypatch.setattr(managed, "get_config", lambda: config)
    monkeypatch.setattr(managed, "bundled_memory_plugin_options", lambda _: {
        "connection": "local", "install_id": install_id,
    })
    monkeypatch.setattr(plugin, "memory_plugin_default_enabled", lambda: True)
    monkeypatch.setattr(builder, "memory_portal_options", lambda _: {"enabled": False})
    local_service = object()
    ensure = Mock(return_value=local_service)
    monkeypatch.setattr(discovery, "ensure_service", ensure)
    service_client = Mock()
    service_client.return_value.update_model_defaults.return_value = {"applied": True}
    monkeypatch.setattr(client, "ServiceClient", service_client)
    service = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "managed_memory_http", service)

    async def initialize(self, **kwargs):
        self._initialized = True

    monkeypatch.setattr(AgentMemoryMemoryProvider, "initialize", initialize)
    provider = builder._instantiate_memory_provider(
        config, options={"connection": "local", "install_id": install_id}, markdown_root=None,
        scene="agent", provider_options={"scene": "agent"}, agent_id="main_agent",
    )

    async def wait_for_update():
        worker = service._model_worker
        if worker is not None:
            await asyncio.to_thread(worker.join, timeout=5)
            assert not worker.is_alive()

    try:
        await provider.initialize()
        await wait_for_update()
        update = service_client.return_value.update_model_defaults
        update.assert_called_once_with(managed._default_model_settings(config))
        await provider.initialize()
        await wait_for_update()
        assert update.call_count == 1, "An initialized provider must not reschedule defaults"

        manager = AgentManager()
        manager.agents = {}
        monkeypatch.setattr(manager.warm_pool, "refresh", AsyncMock())
        config["models"] = model_config("changed")["models"]
        await manager.reload_agents_config(config, {}, reload_scopes={"model"})
        await wait_for_update()
        assert update.call_count == 2
        assert update.call_args == call(managed._default_model_settings(config))
        assert service_client.call_args_list == [call(local_service, "synthetic-token")] * 2
        assert ensure.call_count == 2

        await manager.reload_agents_config(config, {}, reload_scopes={"permissions"})
        await wait_for_update()
        assert update.call_count == 2
    finally:
        await wait_for_update()


def test_live_memory_inheritance_and_explicit_override(tmp_path, monkeypatch):
    pytest.importorskip("jiuwen_memory.api")
    if not managed.supports_managed_memory_portal():
        pytest.skip("Installed Memory does not support managed Portal configuration")
    for name in ("JIUWEN_MEMORY_MODEL", "JIUWEN_MEMORY_BASE_URL", "JIUWEN_MEMORY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path)
    service = managed.ManagedMemoryHttp()
    options = {"sdk": {"globals": {"embedder_dim": 64}, "embedder": {
        "default": {"target": "hashing", "params": {"tokenizer": "default"}},
    }}}
    service.start(model_config("first"), options)
    try:
        configuration = getattr(service._listener.server, "configuration", None)
        if configuration is None or not hasattr(configuration, "update_defaults"):
            pytest.skip("Installed Memory does not support inherited model updates")
        security = _build_security_provider("local", "developer")()

        def settings():
            state = configuration.read(security=security)
            return state, {field["key"]: field for field in state["fields"]}

        _, fields = settings()
        key = "llm.default.params.llm_model"
        assert fields[key]["effective"] == "first"
        assert not fields[key]["has_override"]
        service.sync_default_model(model_config("second"))
        state, fields = settings()
        assert fields[key]["effective"] == "second"
        assert configuration.save(state["version"], {key: "manual"}, security=security)["applied"]
        service.sync_default_model(model_config("third"))
        state, fields = settings()
        assert fields[key]["effective"] == "manual"
        assert fields["llm.default.params.llm_base_url"]["effective"] == "https://second.invalid"
        assert configuration.save(state["version"], {},
                                  restore=list(managed._default_model_settings(model_config("third"))),
                                  security=security)["applied"]
        state, fields = settings()
        assert fields[key]["effective"] == "third"
        service.sync_default_model(model_config("third"))
        assert settings()[0]["version"] == state["version"], "No publication for unchanged host defaults"
    finally:
        service.stop()


def test_sync_preserves_explicit_startup_model(monkeypatch):
    service = managed.ManagedMemoryHttp()
    listener = Mock(inherits_model=False)
    listener.thread.is_alive.return_value = True
    service._listener = listener
    publish = Mock()
    monkeypatch.setattr(managed, "_publish_model_defaults", publish)
    service.sync_default_model(model_config("new"))
    publish.assert_not_called()


@pytest.mark.parametrize("initial_result", [False, RuntimeError("synthetic-private-value")])
def test_startup_publication_failure_keeps_service_and_retries(tmp_path, monkeypatch, caplog, initial_result):
    for name in ("JIUWEN_MEMORY_MODEL", "JIUWEN_MEMORY_BASE_URL", "JIUWEN_MEMORY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    server = Mock()
    server.handler_cls.return_value = BaseHTTPRequestHandler
    server.authenticator.mode.return_value = "test"
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path)
    monkeypatch.setattr(managed, "_build_server", lambda *_args: server)
    publish = Mock(side_effect=[initial_result, True, True])
    monkeypatch.setattr(managed, "_publish_model_defaults", publish)
    service = managed.ManagedMemoryHttp()
    try:
        assert service.start(model_config("first"), {})["running"]
        assert service._listener.model_defaults == {}
        server.close.assert_not_called()
        service.sync_default_model(model_config("first"))
        assert service._listener.model_defaults == managed._default_model_settings(model_config("first"))
        service.sync_default_model(model_config("second"))
        keys = [call.args[1]["llm.default.params.llm_api_key"] for call in publish.call_args_list]
        assert keys == ["synthetic-first-key", "synthetic-first-key", "synthetic-second-key"]
        assert "synthetic-private-value" not in caplog.text
    finally:
        service.stop()
    server.close.assert_called_once()


def test_publication_forwards_rotated_credentials():
    server = Mock()
    server.configuration.update_defaults.return_value = {"version": 1, "applied": True}
    for name in ("first", "second"):
        assert managed._publish_model_defaults(server, managed._default_model_settings(model_config(name)),
                                               "local", "developer")
    updates = server.configuration.update_defaults.call_args_list
    assert updates[0].args[0]["llm.default.params.llm_api_key"] == "synthetic-first-key"
    assert updates[1].args[0]["llm.default.params.llm_api_key"] == "synthetic-second-key"


@pytest.mark.parametrize("replace_listener", [False, True])
def test_background_updates_coalesce_and_stay_with_original_listener(monkeypatch, caplog, replace_listener):
    entered, release = Event(), Event()
    service = managed.ManagedMemoryHttp()
    listener = Mock(inherits_model=True, model_defaults={})
    listener.thread.is_alive.return_value = True
    service._listener = listener
    published = []

    def schedule(name: str) -> None:
        config = model_config(name)
        config["memory"] = {"builtin": {"jiuwen": {"mode": "http"}}}
        service.schedule_default_model(config)

    def publish(_server, settings, _org, _user):
        published.append(settings["llm.default.params.llm_model"])
        if len(published) == 1:
            entered.set()
            assert release.wait(timeout=5), "Test must release the slow publication"
            raise RuntimeError("synthetic-private-value")
        return True

    monkeypatch.setattr(managed, "_publish_model_defaults", publish)
    schedule("first")
    worker = service._model_worker
    try:
        assert entered.wait(timeout=3)
        schedule("second")
        schedule("third")
        assert service._model_worker is worker
        if replace_listener:
            with service._lock:
                service._listener = Mock(inherits_model=True, model_defaults={})
    finally:
        release.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    expected = ["first"] if replace_listener else ["first", "third"]
    assert published == expected
    assert listener.httpd.begin_management_call.call_count == len(expected)
    assert listener.httpd.end_management_call.call_count == len(expected)
    assert "synthetic-private-value" not in caplog.text
    if not replace_listener:
        assert listener.model_defaults == managed._default_model_settings(model_config("third"))


def test_managed_media_defaults_sync_on_start_and_reload(tmp_path, monkeypatch):
    server = Mock()
    server.handler_cls.return_value = BaseHTTPRequestHandler
    server.authenticator.mode.return_value = "test"
    server.configuration.update_defaults.return_value = {"applied": True}
    update = server.video_library.models.update_host_defaults
    monkeypatch.setattr(managed, "_build_server", lambda *_args: server)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path)
    service = managed.ManagedMemoryHttp()
    config = model_config("main")
    for kind in ("audio", "video"):
        config["models"][kind] = {"enabled": True, "model_client_config": {
            "api_base": "https://example.invalid/v1", "api_key": "test-media-key",
            "model_name": kind, "client_provider": "OpenAI",
        }}
    try:
        assert service.start(config, {})["running"]
        assert update.call_count == 1
        initial = update.call_args.args[0]
        assert initial["vision"]["model"] == "video"
        assert initial["asr"]["model"] == "audio"
        assert initial["asr"]["enabled"]
        config["models"]["audio"]["enabled"] = False
        service.sync_default_model(config)
        assert update.call_count == 2
        assert not update.call_args.args[0]["asr"]["enabled"]
    finally:
        service.stop()


def test_legacy_server_without_video_library_accepts_media_sync():
    managed._sync_media_defaults(SimpleNamespace(), {"vision": {"enabled": False}}, "local", "developer")


@pytest.mark.parametrize("field", ["model_name", "api_base", "api_key"])
def test_unresolved_media_settings_disable_only_affected_slot(field):
    connection = {"model_name": "media", "api_base": "https://example.invalid/v1",
                  "api_key": "test-key", "client_provider": "OpenAI"}
    config = {"models": {
        "video": {"enabled": True, "model_client_config": {**connection, field: "${UNSET}"}},
        "audio": {"enabled": True, "model_client_config": connection},
    }}
    defaults = managed.host_media_defaults(config)
    assert defaults["vision"] == {"enabled": False}
    assert defaults["asr"]["enabled"]
