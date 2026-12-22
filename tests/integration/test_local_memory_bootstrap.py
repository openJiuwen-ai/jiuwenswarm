"""Exercise automatic Local setup and model publication with a real service."""

from threading import Thread

import pytest
import yaml

pytest.importorskip("jiuwen_memory_entry.local", reason="Local is retained but inactive with HTTP 0.2.2")

from jiuwen_memory_entry.local import discovery, install
from jiuwen_memory_entry.local.home import resolve_home
from jiuwen_memory_entry.local.service import LocalService
from jiuwen_memory_entry.local.swarm_model import load_service_settings

from jiuwenswarm.common import config as config_module
from jiuwenswarm.server.runtime import managed_memory_http as managed


def test_first_local_startup_repairs_credentials_and_syncs_model(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(tmp_path / "local"))
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    home = resolve_home()
    path = tmp_path / "config.yaml"
    host = {
        "other": "keep",
        "memory": {"builtin": {"jiuwen": {"mode": "local", "allow_capture_all": True}}},
        "models": {"defaults": [{"model_client_config": {
            "model_name": "first-model", "api_base": "http://127.0.0.1:1/v1",
            "api_key": "synthetic-bootstrap-model-key",
        }}]},
    }
    path.write_text(yaml.safe_dump(host), encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", path)
    monkeypatch.setattr(managed, "get_config", lambda: host)
    monkeypatch.setattr(managed, "_bundled_memory_plugin_settings", lambda _: ({}, {}))
    services = []
    threads = []

    def launch(memory_home, **_kwargs):
        service = LocalService(memory_home)
        services.append(service)
        thread = Thread(target=service.serve, daemon=True)
        threads.append(thread)
        thread.start()
        return None, "session"

    ensure = discovery.ensure_service
    monkeypatch.setattr(discovery, "_launch", launch)
    monkeypatch.setattr(discovery, "ensure_service", lambda memory_home: ensure(memory_home, timeout=20))
    model_worker = None
    try:
        managed.start_bundled_memory_http()
        saved = yaml.safe_load(path.read_text(encoding="utf-8"))
        settings = saved["memory"]["builtin"]["jiuwen"]
        install_id = settings["install_id"]
        assert settings["connection"] == "local" and settings["project"] == "default"
        assert saved["other"] == "keep"
        assert install.swarm_installation_credentials_valid(home, install_id)
        assert load_service_settings(home)["memory_api"]["llm"]["default"]["params"]["llm_model"] == "first-model"
        assert "synthetic-bootstrap-model-key" not in home.service_config.read_text(encoding="utf-8")

        marker = home.data_dir / "existing-data"
        marker.write_bytes(b"preserved")
        token = home.installs_dir / install_id / "token"
        token.write_text("invalid-token\n", encoding="utf-8")
        host = saved
        host["memory"]["builtin"]["jiuwen"]["allow_capture_all"] = False
        with pytest.raises(ValueError, match="allow_capture_all"):
            managed.start_bundled_memory_http()
        assert token.read_text(encoding="utf-8").strip() == "invalid-token"
        host["memory"]["builtin"]["jiuwen"]["allow_capture_all"] = True
        managed.start_bundled_memory_http()
        assert install.swarm_installation_credentials_valid(home, install_id)
        assert marker.read_bytes() == b"preserved"
        assert len(services) == 1

        host["models"]["defaults"][0]["model_client_config"]["model_name"] = "second-model"
        queue = managed.ManagedMemoryHttp()
        queue.schedule_default_model(host)
        model_worker = queue._model_worker
        if model_worker is not None:
            model_worker.join(20)
            assert not model_worker.is_alive()
        assert load_service_settings(home)["memory_api"]["llm"]["default"]["params"]["llm_model"] == "second-model"
    finally:
        if model_worker is not None:
            model_worker.join(20)
        for service in services:
            service.request_stop()
        for thread in threads:
            thread.join(20)
            assert not thread.is_alive()
