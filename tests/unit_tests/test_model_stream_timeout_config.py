import os
import subprocess
import sys
from copy import deepcopy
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

    config = {"models": {"stream_first_chunk_timeout": 237, "stream_idle_timeout": 143,
                         "defaults": [{"model_id": "mdl_team", "model_client_config": {
                             "model_name": "team-model", "client_provider": "OpenAI",
                             "api_key": "test-key", "api_base": "https://example.com/v1",
                         }}]}}
    selection = ModelSelection(type="model", id="mdl_team")
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(selection)
    assert "stream_idle_timeout" not in resolved.client_options
    compiled = TeamManager._resolve_and_compile_team_selection(selection, config)
    assert compiled.model_client_config.stream_first_chunk_timeout == 180
    assert compiled.model_client_config.stream_idle_timeout == 180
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


def _team_timeouts(client):
    return client.stream_first_chunk_timeout, client.stream_idle_timeout


def _team_group_config():
    config = _background_config()
    config["models"]["groups"] = [{
        "model_group_id": "mgp_team",
        "routes": [{"route_id": "a", "model_id": "mdl_shared"}, {"route_id": "b", "model_id": "mdl_override"}],
    }]
    return config


def test_team_role_and_pool_stream_defaults_preserve_overrides_and_null():
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    config = _background_config()
    shared, override = config["models"]["defaults"]
    override["model_client_config"]["stream_first_chunk_timeout"] = None
    inline = dict(shared["model_client_config"], stream_first_chunk_timeout=245, stream_idle_timeout=None)
    config["modes"] = {"team": {"demo": {"agents": {
        "leader": {}, "teammate": {"model": {"model_client_config": inline}},
    }}}}
    original = deepcopy(config)
    spec = TeamManager._load_team_spec("team-timeouts", config_base=config)

    assert _team_timeouts(spec.agents["leader"].model.model_client_config) == (180, 180)
    assert _team_timeouts(spec.agents["teammate"].model.model_client_config) == (245, None)
    assert [_team_timeouts(entry.to_team_model_config().model_client_config) for entry in spec.model_pool] == [
        (180, 180), (None, 90),
    ]
    assert config == original


@pytest.mark.parametrize("legacy", [False, True])
def test_group_template_preserves_mode_defaults_and_env_overrides(monkeypatch, tmp_path, legacy):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.server.runtime.model_group_failover import resolve_model_group_failover

    template = Path(__file__).resolve().parents[2] / "jiuwenswarm/resources/config.yaml"
    models = yaml.safe_load(template.read_text(encoding="utf-8"))["models"]
    config = _team_group_config()
    for entry in config["models"]["defaults"]:
        entry["model_client_config"]["api_base"] = "https://models.test/v1"
    first_env = "JIUWENSWARM_MODEL_GROUP_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS"
    idle_env = "JIUWENSWARM_MODEL_GROUP_STREAM_IDLE_TIMEOUT_SECONDS"
    monkeypatch.delenv(first_env, raising=False)
    monkeypatch.delenv(idle_env, raising=False)
    for key, name, old in (
        ("group_stream_first_chunk_timeout_seconds", first_env, 300),
        ("group_stream_idle_timeout_seconds", idle_env, 120),
    ):
        config["models"][key] = f"${{{name}:-{old}}}" if legacy else models[key]
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    selection = ModelSelection(type="model_group", id="mgp_team")

    def read_timeouts():
        loaded = config_module._load_config(path)
        team = TeamManager._resolve_and_compile_team_selection(selection, loaded)
        single = resolve_model_group_failover(loaded, selection)
        return _team_timeouts(team.model_client_config), _team_timeouts(single.model.model_client_config)

    assert read_timeouts() == ((180, 180), (300, 120))
    monkeypatch.setenv(first_env, "215")
    monkeypatch.setenv(idle_env, "75")
    assert read_timeouts() == ((215, 75), (215, 75))
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == config


@pytest.mark.parametrize("routing,group_defaults,expected", [
    ({}, {}, (180, 180)),
    ({}, {"group_stream_first_chunk_timeout_seconds": 300, "group_stream_idle_timeout_seconds": 120}, (300, 120)),
    ({}, {"group_stream_first_chunk_timeout_seconds": "210", "group_stream_idle_timeout_seconds": 70}, (210, 70)),
    ({"stream_first_chunk_timeout": 55, "stream_idle_timeout": 20},
     {"group_stream_first_chunk_timeout_seconds": 210}, (55, 20)),
    ({"stream_first_chunk_timeout": None, "stream_idle_timeout": 35}, {}, (None, 35)),
    ({}, {"group_stream_idle_timeout_seconds": None}, (180, None)),
    ({}, {"group_stream_first_chunk_timeout_seconds": "bad", "group_stream_idle_timeout_seconds": -1}, (180, 180)),
])
def test_team_group_stream_timeouts_reach_restored_pool(routing, group_defaults, expected):
    from openjiuwen.agent_teams.models.pool import ModelPoolEntry
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    config = _team_group_config()
    config["models"].update(group_defaults)
    config["models"]["groups"][0]["routing"] = {"timeout_seconds": 420, **routing}
    original = deepcopy(config)
    spec = TeamManager._load_team_spec(
        "team-group-timeouts", config_base=config, model_selection={"type": "model_group", "id": "mgp_team"},
    )
    entry = ModelPoolEntry.model_validate_json(spec.model_pool[0].model_dump_json())
    client = entry.to_team_model_config().model_client_config
    assert _team_timeouts(client) == expected
    assert client.intelli_router.timeout == 420
    assert [route.route_id for route in client.intelli_router.deployments] == ["a", "b"]
    assert config == original


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("route_id,expected", [("a", (180, 180)), ("b", (None, 90))])
def test_team_pinned_route_uses_model_stream_timeouts(route_id, expected, routed):
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    config = _team_group_config()
    config["models"]["defaults"][1]["model_client_config"]["stream_first_chunk_timeout"] = None
    if routed:
        config["models"]["groups"][0]["routing"] = {"strategy": "ordered-failover", "stream_idle_timeout": 25}
    spec = TeamManager._load_team_spec(
        "team-route-timeouts", config_base=config,
        model_selection={"type": "model_group", "id": "mgp_team", "route_id": route_id},
    )
    client = spec.model_pool[0].to_team_model_config().model_client_config
    assert (client.intelli_router is not None) == routed
    assert _team_timeouts(client) == expected


def test_shared_scheduler_and_server_cache_use_global_timeouts(monkeypatch):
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
