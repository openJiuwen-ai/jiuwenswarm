import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import yaml
import pytest

from agent_gateway.common.model_selection import ModelSelection
from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_config_validation import validate_models_config
from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.server.runtime.agent_adapter.model_factory import ModelFactory
from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection
from jiuwenswarm.server.runtime.model_routing_registry import ModelExecutionContext, ModelSelectionResolver


def _runtime_timeouts(config, model_id):
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(
        ModelSelection(type="model", id=model_id), ModelExecutionContext(single_agent_stream_defaults=True),
    )
    client = build_model_from_selection(resolved).model_client_config
    return client.stream_first_chunk_timeout, client.stream_idle_timeout


@pytest.mark.parametrize("field", ["stream_first_chunk_timeout", "stream_idle_timeout"])
@pytest.mark.parametrize("value", ["abc", "180s", 0, -5, True, float("inf")])
def test_invalid_global_timeout_is_rejected_on_model_save(tmp_path, monkeypatch, field, value):
    config_path = tmp_path / "config.yaml"
    original = "models:\n  defaults: []\n"
    config_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    models = {field: value, "defaults": []}

    assert any(f"models.{field}" in error for error in validate_models_config(models))
    with pytest.raises(ModelSelectionError, match=f"models.{field}"):
        config_module.save_models_candidate(models)
    assert config_path.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("value", [None, 180, 2.5, "180", "${MODEL_TIMEOUT:-180}"])
def test_valid_global_timeout_is_accepted(value):
    assert validate_models_config({"defaults": [], "stream_idle_timeout": value}) == []


def test_invalid_global_timeout_reports_its_config_path_at_runtime():
    from jiuwenswarm.common.model_config_validation import apply_global_model_stream_timeouts

    with pytest.raises(ValueError, match="models.stream_idle_timeout"):
        apply_global_model_stream_timeouts({}, {"models": {"stream_idle_timeout": "abc"}})


def test_workspace_init_adds_global_timeouts_and_preserves_model_overrides(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    data_root = tmp_path / "data"
    config_path = data_root / "config" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(yaml.safe_dump({"models": {"defaults": [
        {"model_client_config": {"model_name": "existing"}},
        {"model_client_config": {"model_name": "custom", "stream_idle_timeout": 120}},
    ]}}), encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local-app-data"),
        "JIUWENSWARM_HOME": str(tmp_path / "home"), "JIUWENSWARM_DATA_DIR": str(data_root),
        "JIUWENSWARM_CONFIG_DIR": str(data_root / "config"), "JIUWENSWARM_RUNTIME_PROFILE": "",
        "PYTHONPATH": str(repo_root), "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-m", "jiuwenswarm.init_workspace"], cwd=repo_root, env=env,
        input=b"yes\n1\n", capture_output=True, timeout=60,
    )

    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", errors="replace")
    models = yaml.safe_load(config_path.read_text(encoding="utf-8"))["models"]
    assert (models["stream_first_chunk_timeout"], models["stream_idle_timeout"]) == (300, 180)
    assert "stream_idle_timeout" not in models["defaults"][0]["model_client_config"]
    assert models["defaults"][1]["model_client_config"]["stream_idle_timeout"] == 120


def test_new_models_follow_shared_settings_and_old_overrides_remain(tmp_path, monkeypatch):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump({"models": {
        "stream_first_chunk_timeout": 237, "stream_idle_timeout": 143, "defaults": [],
    }}), encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *args: None)
    for model_id in ("mdl_one", "mdl_two"):
        config_module.upsert_model_resource({"model_id": model_id, "model_client_config": {
            "model_name": model_id, "client_provider": "OpenAI",
            "api_key": "test-key", "api_base": "https://example.com/v1",
        }})
    config_module.upsert_model_resource({"model_id": "mdl_legacy", "model_client_config": {
        "model_name": "legacy", "client_provider": "OpenAI", "api_key": "test-key",
        "api_base": "https://example.com/v1", "stream_idle_timeout": None,
    }})
    config_module.upsert_model_resource({"model_id": "mdl_legacy_120", "model_client_config": {
        "model_name": "legacy-120", "client_provider": "OpenAI", "api_key": "test-key",
        "api_base": "https://example.com/v1", "stream_idle_timeout": 120,
    }})

    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    for entry in saved["models"]["defaults"][:2]:
        assert "stream_first_chunk_timeout" not in entry["model_client_config"]
        assert "stream_idle_timeout" not in entry["model_client_config"]
    assert _runtime_timeouts(saved, "mdl_one") == (237, 143)
    assert _runtime_timeouts(saved, "mdl_two") == (237, 143)
    assert _runtime_timeouts(saved, "mdl_legacy") == (237, None)
    assert _runtime_timeouts(saved, "mdl_legacy_120") == (237, 120)

    saved["models"]["stream_first_chunk_timeout"] = 310
    saved["models"]["stream_idle_timeout"] = 200
    config_path.write_text(yaml.safe_dump(saved), encoding="utf-8")
    reloaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert _runtime_timeouts(reloaded, "mdl_one") == (310, 200)
    assert _runtime_timeouts(reloaded, "mdl_two") == (310, 200)
    assert _runtime_timeouts(reloaded, "mdl_legacy") == (310, None)
    assert _runtime_timeouts(reloaded, "mdl_legacy_120") == (310, 120)
    del reloaded["models"]["defaults"][3]["model_client_config"]["stream_idle_timeout"]
    assert _runtime_timeouts(reloaded, "mdl_legacy_120") == (310, 200)


def test_ordinary_model_cache_applies_shared_timeouts_without_changing_config():
    config = {"models": {"stream_first_chunk_timeout": 260, "stream_idle_timeout": 130, "defaults": [
        {"model_client_config": {"model_name": "first"}},
        {"model_client_config": {"model_name": "second", "stream_idle_timeout": 45}},
    ]}}
    registered = []
    owner = SimpleNamespace(
        _model_name_to_keys={}, _global_index_to_cache_key={}, _model_id_to_key={},
        _model_recipes={}, _model_alias_to_key={},
        _register_model_cache_entry=lambda entry, counter: registered.append(entry),
    )
    ModelFactory.register_catalog(owner, config, available_models=lambda cfg: cfg["models"]["defaults"])
    assert registered[0]["model_client_config"]["stream_idle_timeout"] == 130
    assert registered[1]["model_client_config"]["stream_idle_timeout"] == 45
    assert "stream_idle_timeout" not in config["models"]["defaults"][0]["model_client_config"]

    registered.clear()
    owner._session_instance_mode = "team"
    ModelFactory.register_catalog(owner, config, available_models=lambda cfg: cfg["models"]["defaults"])
    assert "stream_idle_timeout" not in registered[0]["model_client_config"]
    assert registered[1]["model_client_config"]["stream_idle_timeout"] == 45


def test_team_selection_does_not_inherit_single_agent_timeouts():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from openjiuwen.core.foundation.llm import ModelClientConfig

    config = {"models": {"stream_first_chunk_timeout": 237, "stream_idle_timeout": 143,
                         "defaults": [{"model_id": "mdl_team", "model_client_config": {
                             "model_name": "team-model", "client_provider": "OpenAI",
                             "api_key": "test-key", "api_base": "https://example.com/v1",
                         }}]}}
    selection = ModelSelection(type="model", id="mdl_team")
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(selection)
    assert "stream_idle_timeout" not in resolved.client_options
    compiled = TeamManager._resolve_and_compile_team_selection(selection, config)
    assert compiled.model_client_config.stream_idle_timeout == ModelClientConfig.model_fields["stream_idle_timeout"].default
    assert _runtime_timeouts(config, "mdl_team") == (237, 143)


def test_minimal_single_agent_inherits_global_timeouts(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_minimal import MinimalAdapter

    adapter = MinimalAdapter()
    adapter._config_cache = {"models": {"stream_first_chunk_timeout": 237, "stream_idle_timeout": 143,
                                      "defaults": [{"model_id": "mdl_minimal", "is_default": True,
                                                    "model_client_config": {
                                                        "model_name": "test", "client_provider": "OpenAI",
                                                        "api_key": "test-key", "api_base": "https://example.com/v1",
                                                    }}]}}
    request = SimpleNamespace(params={"model_selection": {"type": "model", "id": "mdl_minimal"}}, session_id="")
    resolved, _ = adapter._resolve_model_selection(request)
    assert resolved.client_options["stream_first_chunk_timeout"] == 237
    assert resolved.client_options["stream_idle_timeout"] == 143


def _background_config():
    return {"models": {"stream_first_chunk_timeout": 300, "stream_idle_timeout": 180, "defaults": [
        {"model_id": "mdl_shared", "model_client_config": {
            "model_name": "shared", "client_provider": "OpenAI",
            "api_base": "https://example.com/v1", "api_key": "test-key",
        }},
        {"model_id": "mdl_override", "model_client_config": {
            "model_name": "override", "client_provider": "OpenAI",
            "api_base": "https://example.com/v1", "api_key": "test-key", "stream_idle_timeout": 90,
        }},
    ]}}


def test_shared_scheduler_and_server_cache_use_global_timeouts(monkeypatch):
    from copy import deepcopy
    from jiuwenswarm.agents.harness.common.auto_harness.scheduler import Scheduler
    from jiuwenswarm.server.app_services import AppServices
    from jiuwenswarm.server.management import schedule as management_schedule

    config = _background_config()
    original = deepcopy(config)
    monkeypatch.setattr(config_module, "get_config", lambda: deepcopy(config))
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: None)
    monkeypatch.setattr(management_schedule, "get_config", lambda: deepcopy(config))
    monkeypatch.setattr("jiuwenswarm.server.runtime.opencode_zen.get_zen_free_model_entries", lambda: [])

    scheduler = Scheduler(None, None)
    scheduler._build_model_cache()
    services = AppServices()
    services.build_model_cache()
    host = SimpleNamespace(_model_cache={}, _default_model=None)
    management_schedule.ScheduleManagement(host)._build_model_cache()

    for cache in (scheduler._model_cache, services.model_cache, host._model_cache):
        assert cache["shared"].model_client_config.stream_first_chunk_timeout == 300
        assert cache["shared"].model_client_config.stream_idle_timeout == 180
        assert cache["override"].model_client_config.stream_idle_timeout == 90
    assert config == original


def test_image_warmup_and_rsi_models_use_global_timeouts(monkeypatch, tmp_path):
    from copy import deepcopy
    from jiuwenswarm.agents.harness.common.rsi.model_resolver import RsiModelConfigResolver
    from jiuwenswarm.server.runtime.image_modality_warmup import _build_probe_models

    config = _background_config()
    original = deepcopy(config)
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: None)
    models = {model.model_config.model_name: model for model in _build_probe_models(config)}
    assert models["shared"].model_client_config.stream_idle_timeout == 180
    assert models["override"].model_client_config.stream_idle_timeout == 90

    resolver = RsiModelConfigResolver(config_loader=lambda: config, zen_loader=lambda: [])
    manifest = resolver.resolve_to_file("shared", "worker", tmp_path)
    payload = yaml.safe_load(Path(manifest["path"]).read_text(encoding="utf-8"))
    assert payload["model_client_config"]["stream_idle_timeout"] == 180
    assert config == original
