# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host model changes update inherited Memory endpoints without replacing user overrides."""

from http.server import BaseHTTPRequestHandler
from threading import Event
from unittest.mock import Mock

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

    def publish(_server, settings, _org, _user):
        published.append(settings["llm.default.params.llm_model"])
        if len(published) == 1:
            entered.set()
            assert release.wait(timeout=5), "Test must release the slow publication"
            raise RuntimeError("synthetic-private-value")
        return True

    monkeypatch.setattr(managed, "_publish_model_defaults", publish)
    service.schedule_default_model(model_config("first"))
    worker = service._model_worker
    try:
        assert entered.wait(timeout=3)
        service.schedule_default_model(model_config("second"))
        service.schedule_default_model(model_config("third"))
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
