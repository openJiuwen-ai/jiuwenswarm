from __future__ import annotations

from copy import deepcopy

import pytest
from agent_gateway.common.model_selection import ModelSelection, ResolvedModelGroup

from jiuwenswarm.common.model_config_validation import validate_models_config
from jiuwenswarm.common.model_errors import MODEL_SELECTION_DISABLED, ModelSelectionError
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.config import _merge_model_update
from jiuwenswarm.server.runtime.model_routing_registry import ModelExecutionContext, ModelSelectionResolver


def _config():
    return {"models": {
        "defaults": [{
            "model_id": "mdl_a", "is_default": True,
            "model_client_config": {
                "model_name": "a", "client_provider": "OpenAI", "api_base": "x", "api_key": "secret",
                "endpoint_profile": "deepseek", "custom_headers": {"X-Test": "value"},
            },
            "model_detail": {"fallback_tag": "chat", "model_description": "primary model"},
            "model_config_obj": {"temperature": .7, "context_window": 100},
        }],
        "agentos": [{
            "model_id": "mdl_b",
            "model_client_config": {"model_name": "b", "client_provider": "OpenAI", "api_base": "y", "api_key": "backup"},
        }],
        "groups": [{
            "model_group_id": "mgp_a", "enabled": True, "is_default": True,
            "routes": [
                {"route_id": "primary", "model_id": "mdl_a"},
                {"route_id": "backup", "model_id": "mdl_b", "enabled": False},
            ],
            "request_config": {"temperature": .5},
            "routing": {"strategy": "ordered-failover", "num_retries": 3},
        }],
    }}


def test_catalog_is_desensitized():
    catalog = ModelCatalog(_config())
    assert "api_key" not in catalog.list_public_models()[0]
    assert catalog.get_model("mdl_a")["entry"]["model_client_config"]["api_key"] == "secret"


@pytest.mark.parametrize("has_group", [False, True])
def test_multiple_legacy_defaults_remain_valid_with_or_without_groups(has_group):
    models = _config()["models"]
    second = deepcopy(models["defaults"][0])
    second["model_id"] = "mdl_c"
    second["model_client_config"]["model_name"] = "c"
    models["defaults"].append(second)
    if not has_group:
        models["groups"] = []

    assert validate_models_config(models) == []


@pytest.mark.parametrize("with_empty_groups", [False, True])
def test_legacy_migration_only_adds_stable_ids(monkeypatch, with_empty_groups):
    from jiuwenswarm.common import config as config_module

    state = _config()
    models = state["models"]
    models.pop("groups")
    if with_empty_groups:
        models["groups"] = []
    second = deepcopy(models["defaults"][0])
    second["model_client_config"]["model_name"] = "c"
    models["defaults"].append(second)
    for entry in models["defaults"] + models["agentos"]:
        entry.pop("model_id")
    original = deepcopy(state)
    writes = []

    def update_config(mutator):
        candidate = deepcopy(state)
        result = mutator(candidate)
        if result is not None:
            state.clear()
            state.update(result)
            writes.append(deepcopy(result))

    monkeypatch.setattr(config_module, "update_config", update_config)
    assert config_module.migrate_model_business_ids() is True
    migrated = deepcopy(state)
    entries = state["models"]["defaults"] + state["models"]["agentos"]
    ids = [entry["model_id"] for entry in entries]
    assert len(set(ids)) == len(entries)
    assert all(model_id.startswith("mdl_") for model_id in ids)
    without_ids = deepcopy(state)
    for entry in without_ids["models"]["defaults"] + without_ids["models"]["agentos"]:
        entry.pop("model_id")
    assert without_ids == original
    assert config_module.migrate_model_business_ids() is False
    assert state == migrated
    assert len(writes) == 1


def test_model_detail_is_editable_without_exposing_write_only_values():
    config = _config()
    original = deepcopy(config)
    detail = ModelCatalog(config).get_public_model_detail("mdl_a")

    assert config == original
    assert detail["read_only"] is False
    assert detail["source"] == "defaults"
    assert detail["model_detail"]["fallback_tag"] == "a"
    assert detail["model_client_config"]["api_key"] == "****"
    assert detail["model_client_config"]["api_key_credential_configured"] == "true"
    assert detail["model_client_config"]["api_key_credential_is_reference"] == "false"
    assert "custom_headers" not in detail["model_client_config"]
    assert detail["write_only_fields"] == [
        "model_client_config.custom_headers",
    ]


def test_model_update_preserves_omitted_write_only_values():
    current = _config()["models"]["defaults"][0]
    current["model_client_config"].update({"stream_first_chunk_timeout": 245, "stream_idle_timeout": 95})

    merged = _merge_model_update(current, {
        "model_id": "mdl_a",
        "alias": "renamed",
        "model_client_config": {"model_name": "new-name"},
        "write_only_fields": ["ignored"],
    })

    assert merged["alias"] == "renamed"
    assert merged["model_client_config"]["model_name"] == "new-name"
    assert merged["model_client_config"]["api_key"] == "secret"
    assert merged["model_client_config"]["custom_headers"] == {"X-Test": "value"}
    assert merged["model_client_config"]["stream_first_chunk_timeout"] == 245
    assert merged["model_client_config"]["stream_idle_timeout"] == 95
    assert "write_only_fields" not in merged


def test_catalog_finds_agent_and_team_references(monkeypatch, tmp_path):
    config = _config()
    selection = {"type": "model_group", "id": "mgp_a"}
    config["agents"] = [{"id": "agent-a", "model_selection": selection}]
    config["team"] = {"name": "team-a", "binding": {"model_selection": selection}}
    monkeypatch.setattr("jiuwenswarm.common.paths.get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_cron_jobs_path", lambda: tmp_path / "cron.json")

    refs = ModelCatalog(config).find_references(ModelSelection(**selection))

    assert ("agent", "agent-a") in {(ref.scope, ref.scope_id) for ref in refs}
    assert ("team", "team-a") in {(ref.scope, ref.scope_id) for ref in refs}


def test_default_group_wins_and_keeps_route_order():
    catalog = ModelCatalog(_config())
    resolved = ModelSelectionResolver(catalog).resolve(None)
    assert isinstance(resolved, ResolvedModelGroup)
    assert [route.route_id for route in resolved.routes] == ["primary", "backup"]
    assert resolved.routes[0].enabled is True
    assert resolved.routes[1].enabled is False
    assert resolved.routes[0].model.endpoint_profile == "deepseek"
    assert resolved.routes[0].model.fallback_tag == "a"
    assert resolved.routes[0].model.model_description == "primary model"
    assert resolved.routing == {"strategy": "ordered-failover", "num_retries": 3}
    assert "routing" not in catalog.list_public_groups()[0]


def test_public_group_exposes_only_its_timeout_overrides():
    config = _config()
    config["models"]["groups"][0]["routing"].update({
        "timeout_seconds": 75,
        "stream_first_chunk_timeout": 55,
        "stream_idle_timeout": 20,
    })

    public = ModelCatalog(config).list_public_groups()[0]

    assert public["routing"] == {
        "timeout_seconds": 75,
        "stream_first_chunk_timeout": 55,
        "stream_idle_timeout": 20,
    }


def test_explicit_disabled_group_does_not_fall_back():
    config = _config()
    config["models"]["groups"][0]["enabled"] = False
    resolver = ModelSelectionResolver(ModelCatalog(config))
    with pytest.raises(ModelSelectionError) as caught:
        resolver.resolve(ModelSelection(type="model_group", id="mgp_a"))
    assert caught.value.code == MODEL_SELECTION_DISABLED


def test_explicit_group_route_resolves_only_that_route():
    resolved = ModelSelectionResolver(ModelCatalog(_config())).resolve(
        ModelSelection(type="model_group", id="mgp_a", route_id="primary")
    )

    assert isinstance(resolved, ResolvedModelGroup)
    assert resolved.model_group_id == "mgp_a"
    assert [route.route_id for route in resolved.routes] == ["primary"]
    assert resolved.routing == {"strategy": "ordered-failover", "num_retries": 3}


def test_explicit_group_route_rejects_unknown_or_disabled_route():
    resolver = ModelSelectionResolver(ModelCatalog(_config()))

    with pytest.raises(ModelSelectionError) as unknown:
        resolver.resolve(ModelSelection(type="model_group", id="mgp_a", route_id="missing"))
    assert unknown.value.code == "MODEL_SELECTION_NOT_FOUND"

    with pytest.raises(ModelSelectionError) as disabled:
        resolver.resolve(ModelSelection(type="model_group", id="mgp_a", route_id="backup"))
    assert disabled.value.code == MODEL_SELECTION_DISABLED


def test_single_model_selection_rejects_route_id():
    with pytest.raises(ValueError):
        ModelSelection(type="model", id="mdl_a", route_id="primary")


@pytest.mark.parametrize("first_timeout,idle_timeout", [(245, 95), (None, None)])
def test_single_agent_uses_configured_stream_timeouts(first_timeout, idle_timeout):
    from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection

    config = _config()
    client = config["models"]["defaults"][0]["model_client_config"]
    client.update({"stream_first_chunk_timeout": first_timeout, "stream_idle_timeout": idle_timeout})
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(ModelSelection(type="model", id="mdl_a"))

    model = build_model_from_selection(resolved)

    assert model.model_client_config.stream_first_chunk_timeout == first_timeout
    assert model.model_client_config.stream_idle_timeout == idle_timeout


def test_group_route_selection_round_trips_session_store(monkeypatch, tmp_path):
    from jiuwenswarm.common import model_selection_store
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(model_selection_store, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: tmp_path)
    selection = ModelSelection(type="model_group", id="mgp_a", route_id="primary")

    model_selection_store.set_session_model_selection("session-a", selection)

    assert model_selection_store.get_session_model_selection("session-a") == selection


def test_manual_route_overrides_tag_filter_and_compiles_selected_member():
    from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection

    config = _config()
    group = config["models"]["groups"][0]
    group["routes"][1]["enabled"] = True
    group["routing"] = {
        "strategy": "tag-filtered",
        "strategy_kwargs": {"fallback_tag": "non-matching-tag"},
    }
    resolver = ModelSelectionResolver(ModelCatalog(config))
    for route_id, model_id in [("primary", "mdl_a"), ("backup", "mdl_b")]:
        resolved = resolver.resolve(ModelSelection(type="model_group", id="mgp_a", route_id=route_id))
        assert resolved.routing == {
            "strategy": "tag-filtered",
            "strategy_kwargs": {"fallback_tag": "non-matching-tag"},
        }
        try:
            compiled = compile_model_selection(resolved)
        except ModelSelectionError as exc:
            assert exc.code == "MODEL_RUNTIME_UNAVAILABLE"
            pytest.skip("agent-core compiler unavailable")
        assert resolved.model_group_id == "mgp_a"
        assert resolved.routes[0].model.model_id == model_id
        # 手工指定的路由决定部署集合；tag-filter 策略随编译进入路由器配置，
        # 而不是在解析阶段被丢弃。
        router = compiled.model_client_config.intelli_router
        assert router is not None
        assert router.strategy == "tag-filtered"
        assert [deployment.route_id for deployment in router.deployments] == [route_id]
        assert router.deployments[0].model_id == model_id
        assert router.deployments[0].fallback_tag == resolved.routes[0].model.model_name
    assert group["routing"]["strategy"] == "tag-filtered"


@pytest.mark.parametrize("route_id,expected_name", [(None, "a"), ("primary", "a"), ("backup", "b")])
def test_single_agent_build_keeps_team_routing_unchanged(route_id, expected_name):
    from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection

    config = _config()
    group = config["models"]["groups"][0]
    group["routes"][1]["enabled"] = True
    group["routing"] = {
        "strategy": "tag-filtered",
        "strategy_kwargs": {"fallback_tag": "non-matching-tag"},
    }
    selection = ModelSelection(type="model_group", id="mgp_a", route_id=route_id)
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(selection)

    model = build_model_from_selection(resolved)

    assert model.model_client_config.intelli_router is None
    assert model.model_config.model_name == expected_name
    assert resolved.routing == group["routing"]


def test_validation_rejects_complete_catalog_conflicts_and_forbidden_fields():
    models = _config()["models"]
    models["groups"].append({**models["groups"][0], "model_group_id": "mgp_b"})
    models["groups"][0]["request_config"] = {"api_key": "bad"}
    errors = validate_models_config(models)
    assert any("default model group" in error for error in errors)
    assert any("api_key" in error for error in errors)


def test_permission_is_checked_for_every_route():
    resolver = ModelSelectionResolver(ModelCatalog(_config()))
    with pytest.raises(ModelSelectionError):
        resolver.resolve(ModelSelection(type="model_group", id="mgp_a"), ModelExecutionContext(
            can_access=lambda kind, resource_id: resource_id != "mdl_b"
        ))


def test_validation_rejects_invalid_routing_contract():
    models = _config()["models"]
    group = models["groups"][0]
    group["routes"][0]["enabled"] = "yes"
    group["routing"] = {"strategy": "invalid", "strategy_kwargs": {}}

    errors = validate_models_config(models)

    assert any("enabled must be a boolean" in error for error in errors)
    assert any("strategy is invalid" in error for error in errors)


def test_compiler_adapter_matches_final_core_dto():
    """真实联调 openjiuwen-core 的 compile_model_selection（无 mock）。

    agent-core 可用时，adapter 必须把 jiuwenswarm 的 ResolvedSelection 透传
    给 core 编译，并原样返回 core 的 CompiledModelSelection。当 agent-core
    不可用时（ImportError），应抛出 MODEL_RUNTIME_UNAVAILABLE。
    """
    from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection

    resolved = ModelSelectionResolver(ModelCatalog(_config())).resolve(None)

    try:
        compiled = compile_model_selection(resolved)
    except ModelSelectionError as exc:
        # agent-core 未安装（ImportError 兜底）——只允许这一种失败
        assert exc.code == "MODEL_RUNTIME_UNAVAILABLE"
        pytest.skip("agent-core compiler unavailable; skipping real integration")
        return

    assert compiled.selected_type == "model_group"
    assert compiled.selected_id == "mgp_a"
    client_cfg = compiled.model_client_config
    assert client_cfg.client_provider == "intelli_router"
    router = client_cfg.intelli_router
    assert router is not None
    assert router.strategy == "ordered-failover"
    assert router.num_retries == 3
    assert [deployment.route_id for deployment in router.deployments] == ["primary"]
    assert router.deployments[0].request_defaults == {"temperature": 0.5}
    assert router.deployments[0].fallback_tag == "a"
    assert compiled.model_request_config.context_window == 100


@pytest.mark.parametrize("routing", [{}, {"strategy": None}, {"strategy": "tag-filtered"}])
def test_pool_accepts_absent_null_and_legacy_strategy(routing):
    config = _config()
    config["models"]["groups"][0]["routing"] = routing
    assert validate_models_config(config["models"]) == []
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(None)
    assert resolved.routing == routing


def test_pool_uses_first_enabled_route_and_route_parameter_overrides():
    from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection

    config = _config()
    group = config["models"]["groups"][0]
    group["routes"][0]["enabled"] = False
    group["routes"][1].update(enabled=True, request_overrides={"temperature": .2})
    config["models"]["agentos"][0]["model_config_obj"] = {"context_window": 200}
    resolved = ModelSelectionResolver(ModelCatalog(config)).resolve(None)
    try:
        compiled = compile_model_selection(resolved)
    except ModelSelectionError as exc:
        assert exc.code == "MODEL_RUNTIME_UNAVAILABLE"
        pytest.skip("agent-core compiler unavailable; skipping real integration")
    router = compiled.model_client_config.intelli_router
    assert router is not None
    # 禁用路由被排除，仅剩的启用路由成为唯一部署。
    assert [deployment.route_id for deployment in router.deployments] == ["backup"]
    deployment = router.deployments[0]
    assert deployment.model_name == "b"
    assert deployment.provider == "openai"
    # 路由级 request_overrides 覆盖分组请求参数；context_window 汇总进请求配置。
    assert deployment.request_defaults == {"temperature": 0.2}
    assert compiled.model_request_config.context_window == 200
