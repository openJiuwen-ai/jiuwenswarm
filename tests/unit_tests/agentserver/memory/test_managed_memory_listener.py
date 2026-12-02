# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the bundled SDK's loopback transport and its persistent document store."""

import io
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from sqlite3 import connect
from threading import Event
from unittest.mock import Mock

import httpx
import pytest

from jiuwenswarm.agents.harness.common.memory import config as memory_config
from jiuwenswarm.server.runtime import managed_memory_http as managed


def _offline_options():
    # The real SDK stores, authentication, HTTP handler and file watcher are used.
    # A keyword extractor and hashing embedder avoid outbound model requests.
    return {"sdk": {
        "globals": {"embedder_dim": 64},
        "embedder": {"default": "hashing"},
        "llm": {"default": "echo"},
        "extractor": {"default": "keyword"},
    }}


@pytest.mark.parametrize("config", [
    {},
    {"memory": {"builtin": {"provider": "jiuwen"}, "plugin": {"default_enabled": False}}},
    {"memory": {"builtin": {"provider": "jiuwen"}, "engine": "external"}},
])
def test_disabled_listener_creates_no_store(config, tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    assert managed.start_bundled_memory_http(config) is None
    assert not (tmp_path / "memory").exists()


def test_private_model_key_stays_with_its_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_config, "get_embed_config", lambda: {
        "base_url": "https://embed.example/v1/embeddings", "api_key": "embed-key", "model": "embed",
    })
    host = {"models": {"default": {"model_client_config": {
        "api_base": "https://private.example/v1", "model_name": "host", "api_key": "host-key",
    }}}}
    sdk = managed._sdk_config(host, {}, tmp_path)
    assert (sdk["globals"]["llm_base_url"], sdk["globals"]["llm_api_key"], sdk["globals"]["llm_model"]) == (
        "https://private.example/v1", "host-key", "host",
    )
    assert sdk["globals"]["embedder_base_url"] == "https://embed.example/v1"
    assert sdk["globals"]["embedder_api_key"] == "embed-key"

    options = {"sdk": {
        "globals": {"llm_base_url": "https://alternate.example/v1"},
        "embedder": {"default": {"target": "openai", "params": {"embedder_base_url": "https://other.example/v1"}}},
    }}
    sdk = managed._sdk_config(host, options, tmp_path)
    assert sdk["globals"]["llm_api_key"] == ""
    assert sdk["embedder"]["default"]["params"]["embedder_api_key"] == ""


@pytest.mark.parametrize("missing", ["llm", "embedder"])
def test_missing_model_endpoint_does_not_use_sdk_cloud_defaults(tmp_path, monkeypatch, missing):
    monkeypatch.delenv("JIUWEN_MEMORY_BASE_URL", raising=False)
    monkeypatch.delenv("EMBED_API_BASE", raising=False)
    monkeypatch.setattr(memory_config, "get_embed_config", dict)
    host = {"models": {"defaults": [{"model_client_config": {}}]}}
    options = _offline_options()
    options["sdk"][missing] = {"default": "openai"}
    with pytest.raises(ValueError, match=missing):
        managed._sdk_config(host, options, tmp_path)


@pytest.mark.usefixtures("sdk_jieba_tokenizer")
def test_restart_reopens_document_and_index_without_losing_pending_revocations(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    options = _offline_options()
    root = tmp_path / "memory" / "managed-http"
    root.mkdir(parents=True)
    # A downgrade from develop can leave an undelivered Team revocation.
    with connect(root / "pending-revocations.sqlite3") as db:
        db.execute("CREATE TABLE pending (id INTEGER, kind, subject, team, project, org, user)")
        db.execute("INSERT INTO pending VALUES (1, 'member', 'p', 't', '', 'local', 'developer')")
    scope = {"org": "local", "user": "developer", "agent": "main_agent", "session": "test"}
    context = {"scope": scope, "extensions": {"coords": {"project": "demo"}}}
    document = {"context": context, "md_filename": "MEMORY.md"}
    with httpx.Client(trust_env=False, timeout=15) as client:
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                starts = list(executor.map(lambda _: manager.start({}, options), range(2)))
            start = starts[0]
            assert start == starts[1]
            url = start["base_url"]
            auth = {"Authorization": f"Bearer {start['api_key']}"}
            assert client.post(f"{url}/v1/list", json={"scope": scope}).status_code == 401
            assert client.post(f"{url}/v1/list", json={"scope": scope},
                               headers={"X-API-Key": start["api_key"]}).status_code == 401
            response = client.post(f"{url}/v1/add", headers=auth, json={
                "scope": scope, "content": "remember the comet", "system_metadata": {"project": "demo"},
            })
            assert response.status_code == 200, response.text
            assert response.json()[0]["id"]
            assert "remember the comet" in (root / "memory" / "demo" / "MEMORY.md").read_text(encoding="utf-8")
            assert (root / "memory" / ".shadow" / "shadow.db").is_file()

            manager.shutdown()
            with pytest.raises(ValueError, match="shutting down"):
                manager.start({}, options)
            manager.resume()
            restarted = manager.start({}, options)
            url = restarted["base_url"]
            assert restarted["api_key"] != start["api_key"]
            assert client.post(f"{url}/v1/read_md_file", json=document, headers=auth).status_code == 401
            auth = {"Authorization": f"Bearer {restarted['api_key']}"}
            response = client.post(f"{url}/v1/read_md_file", json=document, headers=auth)
            assert response.status_code == 200, response.text
            assert response.json()[0]["segments"][0]["content"] == "remember the comet"
            response = client.post(f"{url}/v1/edit_md_file", json={
                **document, "old_text": "remember the comet", "new_text": "remember the eclipse",
            }, headers=auth)
            assert response.status_code == 200, response.text
            assert "remember the eclipse" in (root / "memory" / "demo" / "MEMORY.md").read_text(encoding="utf-8")
            # A hot identity change must rotate the token even without a shutdown.
            rotated = manager.start({}, {**options, "identity_user": "another-owner"})
            assert rotated["identity_user"] == "another-owner"
            denied = client.post(f"{rotated['base_url']}/v1/list", json={"scope": scope}, headers=auth)
            assert denied.status_code == 401
            other_auth = {"Authorization": f"Bearer {rotated['api_key']}"}
            other_document = {"md_filename": "MEMORY.md", "context": {
                **context, "scope": {**scope, "user": "another-owner"},
            }}
            response = client.post(f"{rotated['base_url']}/v1/read_md_file", json=other_document, headers=other_auth)
            assert response.status_code == 200, response.text
            assert response.json() == []
            response = client.post(f"{rotated['base_url']}/v1/edit_md_file", headers=other_auth, json={
                **other_document, "old_text": "remember the eclipse", "new_text": "different owner",
            })
            assert 400 <= response.status_code < 500, response.text
            assert "remember the eclipse" in (root / "memory" / "demo" / "MEMORY.md").read_text(encoding="utf-8")

        finally:
            manager.shutdown()
    with connect(root / "pending-revocations.sqlite3") as db:
        assert db.execute("SELECT id FROM pending").fetchall() == [(1,)]


def test_failed_sdk_close_is_sanitized_and_retried_before_restart(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    options = _offline_options()
    first = manager.start({}, options)
    listener = manager._listener
    close = listener.server.close
    sdk_close = Mock(side_effect=RuntimeError("synthetic-sensitive-model-key"))
    monkeypatch.setattr(listener.server, "close", sdk_close)
    try:
        with pytest.raises(ValueError, match="Could not close") as stop_error:
            manager.stop()
        assert "synthetic-sensitive-model-key" not in str(stop_error.value)
        assert not listener.thread.is_alive()
        assert listener.httpd.fileno() == -1
        # A closed socket alone does not prove the SDK released its store.
        with pytest.raises(ValueError, match="Could not close"):
            manager.start({}, options)
        assert manager.status() == {"running": False}
        assert sdk_close.call_count == 2

        release = Event()
        entered = Event()

        def finish_sdk_close():
            entered.set()
            assert release.wait(timeout=10)
            close()

        sdk_close.side_effect = finish_sdk_close
        monkeypatch.setattr(managed, "_SHUTDOWN_TIMEOUT", 0.05)
        try:
            with pytest.raises(TimeoutError):
                manager.stop()
            assert entered.wait(timeout=2)
            with pytest.raises(ValueError, match="still shutting down"):
                manager.start({}, options)
            assert sdk_close.call_count == 3
        finally:
            release.set()
        monkeypatch.setattr(managed, "_SHUTDOWN_TIMEOUT", 5.0)
        manager.stop()
        assert sdk_close.call_count == 3
        second = manager.start({}, options)
        assert first["api_key"] != second["api_key"]
        assert "synthetic-sensitive-model-key" not in caplog.text
    finally:
        monkeypatch.setattr(listener.server, "close", close)
        manager.shutdown()


def test_sdk_privacy_on_shared_handlers_preserves_host_records(tmp_path, monkeypatch):
    from jiuwen_memory.api import redact_for_log
    from jiuwen_memory.common.log import SensitiveDataFilter, install_privacy_filter
    from jiuwen_memory.common.log import base as sdk_logging

    monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
    manager = managed.ManagedMemoryHttp()
    sdk = logging.getLogger("agent_memory")
    host = logging.getLogger("agent_memory_host.transport")
    previous_propagation = host.propagate
    host.propagate = False
    shared_output, sdk_output = io.StringIO(), io.StringIO()
    shared = logging.StreamHandler(shared_output)
    dedicated = logging.StreamHandler(sdk_output)
    custom_sdk_filter = SensitiveDataFilter()
    dedicated.addFilter(custom_sdk_filter)
    original_filter = logging.Filter()
    shared.addFilter(original_filter)
    sdk.addHandler(dedicated)
    sdk.addHandler(shared)
    try:
        # A plugin may have assembled the SDK before the host shares its sink.
        with monkeypatch.context() as original_sdk:
            original_sdk.setattr(sdk_logging, "install_privacy_filter", install_privacy_filter)
            sdk_logging.setup_logging()
        installed = shared.filters[-1]
        host.addHandler(shared)
        options = _offline_options()
        manager.start({}, options)
        manager.stop()
        sdk_filters = tuple(shared.filters)
        manager.start({}, options)
        assert tuple(shared.filters) == sdk_filters
        assert original_filter in shared.filters
        assert all(item is not installed for item in shared.filters)
        assert dedicated.filters[0] is custom_sdk_filter
        try:
            raise ValueError("host diagnostic")
        except ValueError:
            # Keep the raw LogRecord to verify that a shared sink cannot rewrite
            # its exception or the traceback observed by subsequent host sinks.
            host_info = sys.exc_info()
            record = logging.LogRecord(host.name, logging.ERROR, "", 0, "host failure", (), host_info)
            host.handle(record)
        assert record.exc_info is host_info
        assert "ValueError: host diagnostic" in shared_output.getvalue()
        host.error("expected worker error", exc_info=False)

        try:
            raise ValueError("private SDK exception")
        except ValueError:
            record = logging.LogRecord("agent_memory.kernel", logging.ERROR, "", 0, "SDK value %s",
                                       (redact_for_log("private SDK argument"),), sys.exc_info())
            logging.getLogger(record.name).handle(record)
        for output in (shared_output, sdk_output):
            rendered = output.getvalue()
            assert "SDK value *" in rendered
            assert "ValueError: *" in rendered
            assert "private SDK" not in rendered
        assert "host diagnostic" not in sdk_output.getvalue()
    finally:
        manager.shutdown()
        sdk.removeHandler(shared)
        sdk.removeHandler(dedicated)
        host.removeHandler(shared)
        host.propagate = previous_propagation
