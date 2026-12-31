# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""MoA group compilation and verifier boundary contracts."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.moa_runtime import (
    MoARuntime,
    build_moa_runtime,
    moa_status,
    resolve_moa_settings,
)

SELECTION = {"type": "model_group", "id": "mgp_moa"}


@pytest.mark.asyncio
async def test_legacy_switches_and_skill_setting_do_not_gate_routed_jev(moa_config):
    moa_config["experimental"]["multi_model_collaboration_enabled"] = False
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = False
    moa_config["experimental"]["multi_model_collaboration"]["consultation_skill"] = {
        "name": "consult-reference-models", "version": "missing", "content_hash": "0" * 64,
    }
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.config.mode == "jev_routed"
    assert runtime.config.consultation_skill_dir is not None
    await runtime.aclose()


@pytest.mark.asyncio
async def test_ordinary_runtime_does_not_pass_unreleased_observer_field(moa_config, monkeypatch):
    import openjiuwen.harness.moa as core_moa
    real_config = core_moa.MoAConfig
    def old_config(*args, **kwargs):
        assert "observer" not in kwargs
        return real_config(*args, **kwargs)
    monkeypatch.setattr(core_moa, "MoAConfig", old_config)
    runtime = await build_moa_runtime(moa_config, SELECTION)
    await runtime.aclose()


@pytest.mark.asyncio
async def test_published_skill_uses_stable_directory_without_changing_fingerprint(moa_config, tmp_path, monkeypatch):
    from pathlib import Path

    from jiuwenswarm.server.runtime import moa_policy

    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path / "instance")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_crypto_provider", lambda: SimpleNamespace(decrypt=lambda value: value),
    )
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = True
    first, _, fingerprint = resolve_moa_settings(moa_config, SELECTION)
    directory = Path(first["consultation_skill_dir"])
    assert directory == (tmp_path / "instance" / "moa" / moa_policy.SKILL_NAME).resolve()
    assert not directory.exists()

    runtime = await build_moa_runtime(moa_config, SELECTION)
    try:
        store = moa_policy.ConsultationPolicyStore()
        revision, initial = store.snapshot()
        approved = tmp_path / "approved.md"
        legacy = initial.replace("description: Consult", "description: Carefully consult")
        store._state.unlink()
        store.path.write_text(legacy)
        store.initialize()
        assert store.read() == legacy
        assert store.snapshot() == (1, legacy)
        assert (store.root / "versions" / (moa_policy.skill_hash(legacy) + ".md")).is_file()
        assert not store.rollback()
        approved.write_bytes(initial.replace("\n", "\r\n").encode())
        store.import_approved(approved)
        assert store.read() == initial
        assert store.rollback()
        assert store.read() == legacy
        second, _, next_fingerprint = resolve_moa_settings(moa_config, SELECTION)
        assert first == second
        assert next_fingerprint == fingerprint
    finally:
        await runtime.aclose()


@pytest.fixture
def moa_config(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "fixture-jev-key")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    return {
        "models": {
            "defaults": [{
                "model_id": f"mdl_{name}", "alias": f"Alias {name}",
                "is_default": name == "a",
                "model_client_config": {
                    "model_name": f"model-{name}", "client_provider": "OpenAI",
                    "api_base": "https://example.test/v1", "api_key": "private-credential",
                },
                "model_config_obj": {"temperature": 0.1, "max_tokens": 99},
            } for name in ("a", "b", "c")],
            "groups": [{
                "model_group_id": "mgp_moa", "enabled": True,
                "routes": [
                    {"route_id": "rte_a", "model_id": "mdl_a"},
                    {"route_id": "rte_b", "model_id": "mdl_b", "request_overrides": {"temperature": 0.7}},
                    {"route_id": "rte_c", "model_id": "mdl_c"},
                    {"route_id": "rte_missing", "model_id": "missing", "enabled": False},
                ],
                "request_config": {"temperature": 0.5, "max_tokens": 123},
            }],
        },
        "experimental": {"multi_model_collaboration_enabled": True, "multi_model_collaboration": {"jev_enabled": False, "verifier_interval": 3}},
        "moa": {"model_group_id": "old-group", "aggregator_route_id": "old-route", "verifier": {"type": "jev", "route_id": "old-route", "interval": 1}},
    }


@pytest.mark.asyncio
async def test_group_parameters_and_member_overrides_survive_compilation(moa_config):
    saved = deepcopy(moa_config)
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.model_name == "model-a"
    assert runtime.aggregator.model_config.temperature == 0.5
    assert runtime.aggregator.model_config.max_tokens == 123
    assert [model.model_config.model_name for model in runtime.config.reference_models] == ["model-b", "model-c"]
    assert runtime.config.reference_models[0].model_config.temperature == 0.7
    assert runtime.config.reference_models[1].model_config.temperature == 0.5
    assert runtime.config.mode == "jev_routed"
    assert runtime.config.jev.interval == 3
    assert moa_config == saved
    await runtime.aclose()


def test_single_agent_moa_models_use_global_stream_timeouts(moa_config):
    from jiuwenswarm.server.runtime.moa_runtime import resolve_authorized_moa_group

    moa_config["models"].update({"stream_first_chunk_timeout": 237, "stream_idle_timeout": 143})
    moa_config["models"]["defaults"][1]["model_client_config"]["stream_idle_timeout"] = 90
    original = deepcopy(moa_config)

    group = resolve_authorized_moa_group(moa_config, SELECTION)

    assert [route.model.client_options["stream_idle_timeout"] for route in group.routes] == [143, 90, 143]
    assert all(route.model.client_options["stream_first_chunk_timeout"] == 237 for route in group.routes)
    assert moa_config == original


@pytest.mark.parametrize("jev_enabled", [False, True])
@pytest.mark.parametrize("transport", ["auto", "stream", "invoke"])
@pytest.mark.asyncio
async def test_single_enabled_member_uses_its_model_without_moa(moa_config, jev_enabled, monkeypatch, transport):
    from openjiuwen.core.single_agent import AgentCard

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    group = moa_config["models"]["groups"][0]
    group["routes"][0]["enabled"] = False
    group["routes"][2]["enabled"] = False
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = jev_enabled
    moa_config["experimental"]["multi_model_collaboration"]["reference_transport"] = transport
    monkeypatch.delenv("TYPESAFE_API_KEY")

    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.model_name == "model-b"
    assert runtime.aggregator.model_config.temperature == 0.7
    assert runtime.config is None
    assert moa_status(moa_config, SELECTION)["configured"] is True

    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("single-member-group")
    adapter._moa_runtime = runtime
    adapter._session_instance_mode = "agent.work.normal"
    config = adapter._make_deep_agent_config(
        model=runtime.aggregator, config={}, config_base=moa_config,
        agent_card=AgentCard(id="single-member-group", name="main"), tool_cards=[], rails=[],
    )
    assert config.moa is None
    assert adapter._create_model({"models": {}}) is runtime.aggregator
    assert adapter._resolve_model_for_request(AgentRequest(
        request_id="single-member", session_id="single-member-group",
        params={"model_selection": SELECTION},
    )) is runtime.aggregator


@pytest.mark.asyncio
async def test_status_is_safe_and_archival_roles_never_control_verification(moa_config):
    assert moa_status(moa_config, SELECTION) == {
        "configured": True, "aggregator_model_name": "model-a", "aggregator_alias": "Alias a",
    }
    moa_config["moa"]["verifier"]["route_id"] = "rte_b"
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.config.scorer is None
    assert runtime.config.mode == "jev_routed"
    assert runtime.model_name == "model-a"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_jev_stored_credential_is_decrypted_only_in_runtime(moa_config, monkeypatch):
    moa_config["experimental"]["multi_model_collaboration"].update({"jev_enabled": True, "jev": {"api_key": "encrypted-value"}})
    monkeypatch.setenv("TYPESAFE_API_KEY", "shared-encrypted-value")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: SimpleNamespace(decrypt=lambda _: "resolved-secret"))
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.config.jev.client._api_key == "resolved-secret"
    assert moa_config["experimental"]["multi_model_collaboration"]["jev"]["api_key"] == "encrypted-value"
    public = moa_status(moa_config, SELECTION)
    assert public["configured"] is True
    assert "resolved-secret" not in str(public)
    await runtime.aclose()


@pytest.mark.parametrize("change", ["group", "aggregator", "member", "interval"])
@pytest.mark.asyncio
async def test_stale_configuration_fails_before_an_invocation(moa_config, change):
    if change == "group":
        moa_config["models"]["groups"][0]["enabled"] = False
    elif change == "aggregator":
        moa_config["models"]["groups"][0]["routes"][0]["model_id"] = "missing"
    elif change == "member":
        moa_config["models"]["groups"][0]["routes"][1]["model_id"] = "deleted"
        moa_config["models"]["groups"][0]["routes"][2]["enabled"] = False
    else:
        moa_config["experimental"]["multi_model_collaboration"]["verifier_interval"] = 0
    assert moa_status(moa_config, SELECTION) == {"configured": False}
    with pytest.raises(Exception):
        await build_moa_runtime(moa_config, SELECTION)


def test_fingerprint_tracks_member_credentials_and_requests(moa_config):
    _, _, original = resolve_moa_settings(moa_config, SELECTION)
    moa_config["models"]["groups"][0]["request_config"]["temperature"] = 0.8
    _, _, changed = resolve_moa_settings(moa_config, SELECTION)
    assert changed != original
    moa_config["models"]["defaults"][1]["model_client_config"]["api_key"] = "rotated"
    assert resolve_moa_settings(moa_config, SELECTION)[2] != changed


@pytest.mark.parametrize("field,value", [
    ("reference_max_tokens", 48000), ("reference_timeout", 90), ("transient_max_attempts", 2),
    ("reference_first_output_timeout", 240), ("reference_idle_timeout", 30),
    ("reference_transport", "invoke"), ("reference_transport", "stream"),
    ("reference_context_policy", "legacy"), ("reference_context_window_fallback", 128000),
    ("reference_context_budget_ratio", .8),
])
def test_reference_policy_configuration_changes_stable_runtime_fingerprint(moa_config, field, value):
    original = resolve_moa_settings(moa_config, SELECTION)[2]
    assert resolve_moa_settings(deepcopy(moa_config), SELECTION)[2] == original
    moa_config["experimental"]["multi_model_collaboration"][field] = value
    changed = resolve_moa_settings(moa_config, SELECTION)[2]
    assert changed != original
    assert resolve_moa_settings(deepcopy(moa_config), SELECTION)[2] == changed


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["conversation", "legacy"])
async def test_runtime_installs_context_policy_and_one_shared_output_limit(moa_config, policy):
    moa_config["experimental"]["multi_model_collaboration"].update({
        "reference_context_policy": policy, "reference_max_tokens": 48000,
        "reference_context_window_fallback": 200000, "reference_context_budget_ratio": .8,
        "reference_timeout": 90, "transient_max_attempts": 2,
        "reference_first_output_timeout": 12.5, "reference_idle_timeout": 5.0,
    })
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.config.reference_timeout == 95
    builder = runtime.config.reference_context_builder
    if policy == "legacy":
        assert builder is None
    else:
        assert builder.max_output_tokens == 48000
        assert builder.fallback_window == 200000 and builder.budget_ratio == .8
    assert all(model._reference_max_tokens == 48000 for model in runtime.config.reference_models)
    assert all(model._transient_max_attempts == 2 for model in runtime.config.reference_models)
    assert all(model._reference_transport == "auto" for model in runtime.config.reference_models)
    assert all(model._reference_first_output_timeout == 12.5 for model in runtime.config.reference_models)
    assert all(model._reference_idle_timeout == 5.0 for model in runtime.config.reference_models)
    await runtime.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["auto", "stream", "invoke"])
async def test_reference_transport_is_scoped_to_wrappers_and_preserves_primary(moa_config, transport):
    saved = deepcopy(moa_config)
    moa_config["experimental"]["multi_model_collaboration"]["reference_transport"] = transport
    configured = deepcopy(moa_config)
    runtime = await build_moa_runtime(moa_config, SELECTION)
    try:
        assert runtime.config.scorer is None
        assert runtime.aggregator.model_config.max_tokens == 123
        assert all(reference._reference_transport == transport for reference in runtime.config.reference_models)
        assert all(reference._model is not runtime.aggregator for reference in runtime.config.reference_models)
        for model in [runtime.aggregator, *(reference._model for reference in runtime.config.reference_models)]:
            assert "reference_stream_contract" not in model.model_config.model_dump()
            assert "reference_stream_contract" not in model.model_client_config.model_dump()
        assert moa_config == configured
        assert saved["models"] == moa_config["models"]
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("jev_enabled", [False, True])
async def test_reference_contract_never_reaches_primary_verifier_or_image_probe(moa_config, monkeypatch, jev_enabled):
    from openjiuwen.core.foundation.llm import (
        AssistantMessage,
        Model,
        ReferenceStreamContract,
        UserMessage,
    )
    from openjiuwen.harness import image_modality_probe

    for entry in moa_config["models"]["defaults"]:
        entry["model_client_config"]["client_provider"] = "Anthropic"
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = jev_enabled
    if jev_enabled:
        monkeypatch.setenv("TYPESAFE_API_KEY", "synthetic-jev-key")
        monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    saved = deepcopy(moa_config)
    calls = []

    async def invoke(model, messages, *, reference_stream_contract=None, **_kwargs):
        calls.append((model, reference_stream_contract))
        has_image = any(
            isinstance(message, dict) and isinstance(message.get("content"), list)
            for message in messages
        )
        return AssistantMessage(content="red" if has_image else "<c1>D</c1>")

    monkeypatch.setattr(Model, "invoke", invoke)
    monkeypatch.setattr(image_modality_probe, "_probe_results", {})
    runtime = await build_moa_runtime(moa_config, SELECTION)
    models = [runtime.aggregator, *(reference._model for reference in runtime.config.reference_models)]
    original_configs = [(model.model_config.model_dump(), model.model_client_config.model_dump()) for model in models]
    try:
        await runtime.aggregator.invoke([UserMessage(content="ordinary main call")])
        assert runtime.config.scorer is None
        await image_modality_probe.probe_image_support(runtime.aggregator)
        reference = runtime.config.reference_models[0]
        await reference.invoke(messages=[UserMessage(content="reference call")])
        primary_calls = [contract for model, contract in calls if model is runtime.aggregator]
        reference_calls = [contract for model, contract in calls if model is reference._model]
        assert len(primary_calls) == 2
        assert all(contract is None for contract in primary_calls)
        assert len(reference_calls) == 1 and isinstance(reference_calls[0], ReferenceStreamContract)
        assert reference_calls[0].first_output_timeout == 300.0
        assert reference_calls[0].idle_timeout == 60.0
        assert [(model.model_config.model_dump(), model.model_client_config.model_dump()) for model in models] == original_configs
        assert moa_config == saved
    finally:
        await runtime.aclose()


@pytest.mark.parametrize("client_options", [
    {"auth_mode": "none"},
    {"auth_mode": "custom_headers", "custom_headers": {"Authorization": "test-header"}},
    {"auth_mode": "openai_account_oauth"},
    {"api_mode": "responses"},
    {"client_provider": "OpenAIAccount"},
])
def test_group_members_with_alternative_auth_do_not_require_api_key(
    moa_config: dict, client_options: dict,
) -> None:
    member = moa_config["models"]["defaults"][1]["model_client_config"]
    member.update(client_options)
    member["api_key"] = ""

    _, group, _ = resolve_moa_settings(moa_config, SELECTION)

    assert group.routes[1].model.model_id == "mdl_b"
    assert group.routes[1].model.api_key == ""


@pytest.mark.parametrize("api_key", ["", "  "])
def test_group_member_with_api_key_auth_rejects_blank_credential(moa_config: dict, api_key: str) -> None:
    moa_config["models"]["defaults"][1]["model_client_config"]["api_key"] = api_key

    with pytest.raises(ValueError, match="MoA member rte_b has no API credential"):
        resolve_moa_settings(moa_config, SELECTION)


@pytest.mark.asyncio
async def test_unrelated_work_reload_keeps_the_installed_moa_objects(moa_config, monkeypatch):
    from openjiuwen.core.single_agent import AgentCard

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    runtime = await build_moa_runtime(moa_config, SELECTION)
    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("moa-reload")
    adapter._moa_runtime = runtime
    adapter._session_instance_mode = "agent.work.normal"
    monkeypatch.setattr(adapter, "_build_subagents_with_general_purpose", lambda **_: [])
    reloaded = adapter._make_deep_agent_config(
        model=runtime.aggregator, config={}, config_base=moa_config,
        agent_card=AgentCard(id="moa-reload", name="main"), tool_cards=[], rails=[],
    )
    assert reloaded.moa is runtime.config
    assert reloaded.moa.scorer is runtime.config.scorer
    assert adapter._create_model({"models": {}}) is runtime.aggregator


@pytest.mark.parametrize("ordinary", [{"type": "model", "id": "deleted"}, "malformed", None])
@pytest.mark.parametrize("profile", ["work", "code"])
@pytest.mark.asyncio
async def test_moa_validation_and_resolution_ignore_ordinary_selection(moa_config, monkeypatch, ordinary, profile):
    from jiuwenswarm.common.model_errors import ModelSelectionError
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        JiuwenSwarmCodeAdapter,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = (JiuWenSwarmDeepAdapter if profile == "work" else JiuwenSwarmCodeAdapter)()
    runtime = await build_moa_runtime(moa_config, SELECTION)
    adapter._moa_runtime = runtime
    saved_selection = AsyncMock(side_effect=ModelSelectionError("MODEL_SELECTION_NOT_FOUND", "deleted ordinary selection"))
    # Synchronous getter is deliberately unusable. Enhanced requests must not
    # consult it, even at the pre-execution configuration-validation boundary.
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.model_selection_store.get_session_model_selection", saved_selection)
    request = AgentRequest(request_id="moa-stable", session_id="moa-stable", params={"model_selection": ordinary})
    original = deepcopy(request.params)
    assert adapter._model_config_error(request) is None
    assert adapter._resolve_model_for_request(request) is runtime.aggregator
    assert adapter._resolve_model_by_name("model_group:deleted:gone") is runtime.aggregator
    assert request.params == original
    saved_selection.assert_not_called()


@pytest.mark.asyncio
async def test_moa_build_precedes_invalid_ordinary_default_group(moa_config, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    moa_config["models"]["groups"].insert(0, {
        "model_group_id": "invalid-default", "is_default": True,
        "routes": [{"route_id": "gone", "model_id": "deleted"}],
    })
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance_overrides = {"moa_model_selection": SELECTION}
    adapter._session_instance_mode = "agent.work.normal"
    ordinary_build = AsyncMock(side_effect=AssertionError("ordinary model must not be constructed"))
    monkeypatch.setattr(adapter, "_create_model", ordinary_build)
    selected = await adapter._prepare_moa_for_build(moa_config)
    assert selected is adapter._moa_runtime.aggregator
    assert selected.model_config.model_name == "model-a"
    assert adapter._model_client_config is selected.model_client_config
    assert adapter._model_request_config is selected.model_config
    ordinary_build.assert_not_called()


@pytest.mark.asyncio
async def test_work_public_creation_uses_moa_before_ordinary_selection(moa_config, monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    moa_config["models"]["groups"].insert(0, {
        "model_group_id": "invalid-default", "is_default": True,
        "routes": [{"route_id": "gone", "model_id": "deleted"}],
    })
    moa_config["symphony"] = {"orchestration": {"enabled": False}}
    adapter = interface_deep.JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("moa-public-build")
    monkeypatch.setattr(interface_deep, "get_config", lambda: deepcopy(moa_config))
    monkeypatch.setattr(interface_deep, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(interface_deep, "load_dotenv_runtime", MagicMock())
    monkeypatch.setattr(adapter, "set_checkpoint", AsyncMock())
    monkeypatch.setattr(adapter, "_get_tool_cards", AsyncMock(return_value=[]))
    for name in ["_try_init_a2x_client", "_register_mcp_servers_from_config", "_load_active_packages", "_load_rsi_active_harness", "load_user_rails"]:
        monkeypatch.setattr(adapter, name, AsyncMock())
    for name in ["_refresh_multimodal_configs", "_seed_runtime_cwd", "_sync_a2x_runtime_state", "_ensure_cron_tools_registered"]:
        monkeypatch.setattr(adapter, name, MagicMock())
    monkeypatch.setattr(adapter, "_build_agent_rails", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(adapter, "_build_subagents_with_general_purpose", lambda **_kwargs: [])
    monkeypatch.setattr(adapter, "_create_sys_operation", lambda: object())
    ordinary_build = MagicMock(side_effect=AssertionError("invalid ordinary default must not build"))
    monkeypatch.setattr(adapter, "_create_model", ordinary_build)
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            deep_config=SimpleNamespace(model=kwargs["model"], moa=kwargs["moa"]),
            ensure_initialized=AsyncMock(), add_rail=MagicMock(),
        )

    monkeypatch.setattr(interface_deep, "create_deep_agent", factory)
    await adapter.create_instance({"channel_id": "web", "moa_model_selection": SELECTION}, mode="agent.work.normal")
    assert captured["model"] is adapter._moa_runtime.aggregator
    assert captured["moa"] is adapter._moa_runtime.config
    ordinary_build.assert_not_called()


@pytest.mark.asyncio
async def test_model_and_group_crud_update_the_next_moa_snapshot(moa_config, monkeypatch):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common.model_catalog import ModelCatalog

    state = deepcopy(moa_config)
    state["models"]["groups"][0]["routes"].pop()  # API saves require a valid catalog.

    def update(mutator):
        candidate = deepcopy(state)
        result = mutator(candidate)
        if result is not None:
            state.clear()
            state.update(result)
        return deepcopy(state)

    monkeypatch.setattr(config_module, "update_config", update)
    monkeypatch.setattr(config_module, "get_config_raw", lambda: deepcopy(state))
    monkeypatch.setattr(config_module, "get_config", lambda: deepcopy(state))
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: None)
    monkeypatch.setattr(ModelCatalog, "find_references", lambda *_args, **_kwargs: [])
    installed = await build_moa_runtime(state, SELECTION)
    config_module.upsert_model_resource({"model_id": "mdl_b", "model_client_config": {"api_key": "rotated-test-key"}})
    group = deepcopy(state["models"]["groups"][0])
    group["request_config"]["max_tokens"] = 777
    config_module.upsert_model_group_resource(group)
    refreshed = await build_moa_runtime(state, SELECTION)
    assert refreshed.fingerprint != installed.fingerprint
    assert installed.aggregator.model_config.max_tokens == 123
    assert refreshed.aggregator.model_config.max_tokens == 777
    assert refreshed.config.reference_models[0].model_config.temperature == 0.7
    assert installed.config.reference_models[0].model_client_config.api_key != "rotated-test-key"
    assert refreshed.config.reference_models[0].model_client_config.api_key == "rotated-test-key"
    assert config_module.delete_model_resource("model_group", "mgp_moa", cron_references_checked=True)
    assert moa_status(state, SELECTION) == {"configured": False}
    with pytest.raises(Exception, match="unknown model_group_id"):
        await build_moa_runtime(state, SELECTION)
    assert installed.aggregator.model_config.max_tokens == 123


@pytest.mark.asyncio
async def test_config_status_rpc_uses_backend_directory(monkeypatch, moa_config):
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: moa_config)
    result = await ConfigAdapter().handle(AgentRequest(
        request_id="status", channel_id="web", req_method=ReqMethod.CONFIG_MOA_STATUS, params={"model_selection": SELECTION},
    ))
    assert result.ok and result.payload["configured"] is True
    assert "private-credential" not in str(result.payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True])
async def test_web_status_rpc_dispatches_through_e2a(monkeypatch, moa_config, remote):
    from agent_gateway.channel_manager.web.app_web_handlers import (
        WebHandlersBindParams,
        _register_web_handlers,
    )
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
    from jiuwenswarm.server.runtime.gateway_adapter.base import AdapterRegistry
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: deepcopy(moa_config))
    registry = AdapterRegistry()
    registry.register(ConfigAdapter())
    assert registry.contains(ReqMethod.CONFIG_MOA_STATUS.value)
    received = []

    class Client:
        server_ready = True

        async def send_request(self, envelope):
            request = e2a_to_agent_request(envelope)
            assert request.req_method is ReqMethod.CONFIG_MOA_STATUS
            assert request.user_id == "authenticated-user"
            assert request.session_id == "chat"
            assert request.params == {"model_selection": SELECTION}
            received.append(request)
            return await registry.get(request.req_method.value).handle(request)

    client = Client() if remote else WebSocketAgentServerClient()
    if not remote:
        client._server_ready = True
        monkeypatch.setattr(client, "send_request", Client().send_request)
    channel = SimpleNamespace(
        channel_id="web", methods={}, send_response=AsyncMock(),
        on_connect=lambda _: None, on_disconnect=lambda _: None,
    )
    channel.register_method = lambda method, callback, **kwargs: channel.methods.update({method: callback})
    _register_web_handlers(WebHandlersBindParams(channel=channel, agent_client=client))
    assert "config.moa_status" in channel.methods
    await channel.methods["config.moa_status"](object(), "status", {"model_selection": SELECTION}, "chat", "authenticated-user")
    payload = channel.send_response.await_args.kwargs["payload"]
    assert payload == {"configured": True, "aggregator_model_name": "model-a", "aggregator_alias": "Alias a"}
    assert channel.send_response.await_args.kwargs["ok"] is True
    assert len(received) == 1
    assert "private-credential" not in str(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_client", [False, True])
async def test_web_status_rpc_requires_available_agent_server(monkeypatch, missing_client):
    from agent_gateway.channel_manager.web.app_web_handlers import (
        WebHandlersBindParams,
        _register_web_handlers,
    )
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    def unexpected_config_read():
        raise AssertionError("Gateway must not read local MoA configuration")

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", unexpected_config_read)
    client = None if missing_client else WebSocketAgentServerClient()
    send_request = AsyncMock(side_effect=AssertionError("Unavailable client must not receive requests"))
    if client is not None:
        monkeypatch.setattr(client, "send_request", send_request)
    channel = SimpleNamespace(
        channel_id="web", methods={}, send_response=AsyncMock(),
        on_connect=lambda _: None, on_disconnect=lambda _: None,
    )
    channel.register_method = lambda method, callback, **kwargs: channel.methods.update({method: callback})
    _register_web_handlers(WebHandlersBindParams(channel=channel, agent_client=client))
    ws = object()
    await channel.methods["config.moa_status"](
        ws, "status", {"model_selection": SELECTION}, "chat", "authenticated-user",
    )
    channel.send_response.assert_awaited_once_with(
        ws, "status", ok=False, error="AgentServer is unavailable", code="SERVICE_UNAVAILABLE",
    )
    send_request.assert_not_awaited()


@pytest.mark.parametrize("forbidden_kind,forbidden_id", [("model_group", "mgp_moa"), ("model", "mdl_b")])
@pytest.mark.asyncio
async def test_moa_enforces_group_and_member_permissions(moa_config, forbidden_kind, forbidden_id):
    from jiuwenswarm.common.model_errors import ModelSelectionError

    with pytest.raises(ModelSelectionError, match="forbidden"):
        await build_moa_runtime(moa_config, SELECTION, can_access=lambda kind, resource: (kind, resource) != (forbidden_kind, forbidden_id))


@pytest.mark.asyncio
async def test_first_enabled_route_is_aggregator_for_jev(moa_config):
    routes = moa_config["models"]["groups"][0]["routes"]
    routes[0]["enabled"] = False
    runtime = await build_moa_runtime(moa_config, {**SELECTION, "route_id": "rte_c"})
    assert runtime.model_name == "model-b"
    assert runtime.config.mode == "jev_routed"
    assert runtime.config.reference_models[0].model_config.model_name == "model-c"
    await runtime.aclose()


@pytest.mark.parametrize("mode,is_cron", [("team", False), ("agent.work.normal", True)])
def test_team_and_cron_never_derive_moa(moa_config, mode, is_cron):
    from jiuwenswarm.server.runtime.moa_runtime import effective_moa_enabled
    assert effective_moa_enabled(moa_config, SELECTION, mode=mode, is_cron=is_cron) is False


def test_stable_group_selection_drives_moa_independent_of_legacy_flags(moa_config):
    from jiuwenswarm.server.runtime.moa_runtime import effective_moa_enabled
    assert effective_moa_enabled(moa_config, {"type": "model", "id": "mdl_a"}, mode="agent.work.normal") is False
    moa_config["experimental"]["multi_model_collaboration_enabled"] = False
    assert effective_moa_enabled(moa_config, SELECTION, mode="agent.work.normal") is True
    assert effective_moa_enabled(moa_config, SELECTION, mode="agent.code.normal") is True
    assert effective_moa_enabled(moa_config, None, mode="agent.work.normal") is False


@pytest.mark.asyncio
async def test_jev_interval_and_default_change_affect_next_runtime(moa_config, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "shared-jev-secret")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    before = await build_moa_runtime(moa_config, SELECTION)
    moa_config["experimental"]["multi_model_collaboration"].update({"jev_enabled": True, "verifier_interval": 1, "jev": {"api_key": "jev-secret"}})
    routes = moa_config["models"]["groups"][0]["routes"]
    routes[0], routes[1] = routes[1], routes[0]
    after = await build_moa_runtime(moa_config, SELECTION)
    assert before.model_name == "model-a" and before.config.jev.interval == 3
    assert after.model_name == "model-b" and after.config.jev.interval == 1
    assert after.config.scorer is None
    assert after.config.mode == "jev_routed"
    await before.aclose()
    await after.aclose()
    assert before.fingerprint != after.fingerprint


@pytest.mark.parametrize("provider,base,model,key_env,endpoint", [
    ("typesafe", "https://api.typesafe.ai/v1", "jev-1.13.0", "TYPESAFE_API_KEY", "/systemone"),
    ("openrouter", "https://openrouter.ai/api/alpha", "typesafe/jev-1.13", "OPENROUTER_API_KEY", "/decisions"),
    ("custom", "https://jev.example.test/v1", "jev-preview", "JEV_CUSTOM_API_KEY", "/systemone"),
])
@pytest.mark.asyncio
async def test_shared_jev_config_reaches_actual_client_wire_format(
    moa_config, monkeypatch, provider, base, model, key_env, endpoint,
):
    import json

    import httpx
    from openjiuwen.core.foundation.llm.system_one.schema import ChoiceQuestion

    from jiuwenswarm.common.browser_config import browser_decision_state
    from jiuwenswarm.server.runtime.moa_progress import ProgressJevSystemOneClient

    monkeypatch.setenv(key_env, "shared-provider-secret")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    moa_config["browser"] = {"decision": {
        "mode": "llm", "provider": provider, "api_base": base, "model": model,
    }}
    moa_config["experimental"]["multi_model_collaboration"].update({
        "jev_enabled": True, "jev": {"api_key": "obsolete-key", "model_name": "obsolete-model"},
    })
    projected = browser_decision_state(moa_config)
    settings = resolve_moa_settings(moa_config, SELECTION)[0]["jev"]
    assert settings["api_base"] == projected["decision_api_base"]
    assert settings["model_name"] == projected["decision_model"]
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={
            "model": model,
            "answers": {"progress": {
                "type": "choice", "choice": "T", "confidence": 1.0,
                "probabilities": {chr(65 + index): float(index == 19) for index in range(20)},
            }},
            "usage": {"input_tokens": 10, "output_tokens": 1},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.moa_progress.ProgressJevSystemOneClient",
            lambda **kwargs: ProgressJevSystemOneClient(http_client=client, **kwargs),
        )
        runtime = await build_moa_runtime(moa_config, SELECTION)
        try:
            assert runtime.config.mode == "jev_routed"
            assert runtime.config.scorer is None
            response = await runtime.config.jev.client.system_one(
                [{"role": "user", "content": "Read the page"}],
                {"progress": ChoiceQuestion(
                    instructions="Assess progress",
                    criteria={"A": "Incomplete", "T": "Complete"},
                )},
            )
            assert response.answers["progress"].choice == "T"
        finally:
            await runtime.aclose()
    assert len(requests) == 1
    assert str(requests[0].url) == base + endpoint
    assert requests[0].headers["Authorization"] == "Bearer shared-provider-secret"
    assert json.loads(requests[0].content)["model"] == model
    monkeypatch.setenv(key_env, "rotated-shared-key")
    assert resolve_moa_settings(moa_config, SELECTION)[2] != runtime.fingerprint


@pytest.mark.parametrize("requested,expected", [("model-b", "model:mdl_b"), ("Alias b", "model:mdl_b"), ("login-only-model", "login-only-model"), ("zen-free-model", "zen-free-model")])
@pytest.mark.parametrize("restored", [False, True])
def test_ordinary_legacy_model_wins_over_global_default_group(moa_config, monkeypatch, requested, expected, restored):
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    moa_config["models"]["groups"][0]["is_default"] = True
    catalog = ModelCatalog(moa_config)
    monkeypatch.setattr("jiuwenswarm.common.model_catalog.ModelCatalog", lambda: catalog)
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.model_selection_store.get_session_model_selection", lambda _: None)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "agent.work.normal"
    adapter._is_cron_execution_session = lambda _: False
    adapter._session_stored_model_name = lambda _: requested if restored else ""
    request = AgentRequest(request_id="legacy", session_id="legacy", params={} if restored else {"model_name": requested})
    assert adapter._requested_model_name(request) == expected
    primary = object()
    if expected.startswith("model:"):
        monkeypatch.setattr(adapter, "_request_scoped_login_model", lambda *_: None)
        monkeypatch.setattr(adapter, "_resolve_stable_model", lambda selected, *args: primary if selected == expected else None)
    else:
        monkeypatch.setattr(adapter, "_request_scoped_login_model", lambda _, selected: primary if selected == expected else None)
        monkeypatch.setattr(adapter, "_resolve_stable_model", lambda *_: (_ for _ in ()).throw(AssertionError("login/free must not resolve a group")))
    assert adapter._resolve_model_for_request(request) is primary


@pytest.mark.parametrize("kind", ["team", "cron"])
def test_global_default_group_retains_upstream_team_and_cron_priority(moa_config, monkeypatch, kind):
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    moa_config["models"]["groups"][0]["is_default"] = True
    catalog = ModelCatalog(moa_config)
    monkeypatch.setattr("jiuwenswarm.common.model_catalog.ModelCatalog", lambda: catalog)
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.model_selection_store.get_session_model_selection", lambda _: None)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "team" if kind == "team" else "agent.work.normal"
    adapter._is_cron_execution_session = lambda _: kind == "cron"
    request = AgentRequest(request_id="legacy", session_id="legacy", params={"model_name": "model-b"})
    assert adapter._requested_model_name(request) == "model_group:mgp_moa"


def test_initial_model_lookup_uses_the_existing_routing_config(moa_config, monkeypatch):
    from jiuwenswarm.common import model_catalog
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    monkeypatch.setattr(model_catalog, "get_config", lambda: pytest.fail("unexpected config read"))
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.model_selection_store.get_session_model_selection", lambda _: None,
    )
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = "agent.work.normal"
    adapter._is_cron_execution_session = lambda _: False
    request = AgentRequest(request_id="initial", session_id="initial", params={"model_name": "Alias b"})

    assert adapter._requested_model_name(request, catalog_config=moa_config) == "model:mdl_b"


@pytest.mark.asyncio
async def test_status_and_single_member_never_construct_jev_transport(moa_config, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "shared-jev-secret")
    moa_config["experimental"]["multi_model_collaboration"].update({
        "jev_enabled": True, "jev": {"api_key": "test-key"},
    })
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    import builtins

    original_import = builtins.__import__

    def import_without_moa_transport(name, *args, **kwargs):
        if name == "jiuwenswarm.server.runtime.moa_progress":
            pytest.fail("Status and a single member must not import the MoA transport")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_moa_transport)
    assert moa_status(moa_config, SELECTION)["configured"] is True
    for route in moa_config["models"]["groups"][0]["routes"][1:]:
        route["enabled"] = False
    runtime = await build_moa_runtime(moa_config, SELECTION)
    assert runtime.config is None
    await runtime.aclose()


@pytest.mark.asyncio
async def test_jev_factory_closes_client_on_configuration_failure(moa_config, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "shared-jev-secret")
    import openjiuwen.harness.moa as moa
    from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient

    moa_config["experimental"]["multi_model_collaboration"].update({
        "jev_enabled": True, "jev": {"api_key": "test-key"},
    })
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    closed = AsyncMock()
    original_close = JevSystemOneClient.aclose
    async def close(client):
        await closed()
        await original_close(client)
    monkeypatch.setattr(JevSystemOneClient, "aclose", close)
    def invalid_config(**_kwargs):
        raise ValueError("configuration failed")
    monkeypatch.setattr(moa, "MoAConfig", invalid_config)
    with pytest.raises(ValueError, match="configuration failed"):
        await build_moa_runtime(moa_config, SELECTION)
    closed.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_close_is_idempotent_and_settles_before_cancellation():
    entered, release = asyncio.Event(), asyncio.Event()
    async def close():
        entered.set()
        await release.wait()
    client = SimpleNamespace(aclose=AsyncMock(side_effect=close))
    runtime = MoARuntime(None, None, "fingerprint", "model", _jev_client=client)
    task = asyncio.create_task(runtime.aclose())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await runtime.aclose()
    client.aclose.assert_awaited_once()
    assert runtime._close_task.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter_kind", ["work", "code"])
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_adapter_creation_failure_closes_owned_runtime(monkeypatch, adapter_kind, failure):
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        JiuwenSwarmCodeAdapter,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter() if adapter_kind == "work" else JiuwenSwarmCodeAdapter()
    runtime = SimpleNamespace(aclose=AsyncMock())
    async def fail(*_args, **_kwargs):
        adapter._moa_runtime = runtime
        raise failure()
    monkeypatch.setattr(adapter, "_create_instance", fail)
    monkeypatch.setattr(adapter, "_uses_smart_permission_lifecycle", lambda _: False)
    with pytest.raises(failure):
        await adapter.create_instance()
    runtime.aclose.assert_awaited_once()
    assert adapter._moa_runtime is None


@pytest.mark.asyncio
async def test_adapter_cleanup_closes_transport_when_other_cleanup_fails(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    runtime = SimpleNamespace(aclose=AsyncMock())
    adapter._moa_runtime = runtime
    monkeypatch.setattr(adapter, "_cleanup_adapter_resources", AsyncMock(side_effect=RuntimeError("cleanup failed")))
    with pytest.raises(RuntimeError, match="cleanup failed"):
        await adapter.cleanup()
    runtime.aclose.assert_awaited_once()
    assert adapter._moa_runtime is None


@pytest.mark.asyncio
async def test_preparing_runtime_closes_old_transport_before_replacement(moa_config, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    old = SimpleNamespace(aclose=AsyncMock())
    adapter._moa_runtime = old
    adapter._instance_overrides = {"moa_model_selection": SELECTION}
    adapter._session_instance_mode = "agent.work.normal"
    await adapter._prepare_moa_for_build(moa_config)
    old.aclose.assert_awaited_once()
    assert adapter._moa_runtime is not old
    await adapter.close_moa_runtime()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_session_start_failure_closes_uncached_child(moa_config, monkeypatch, failure):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    root = interface_deep.JiuWenSwarmDeepAdapter()
    child = interface_deep.JiuWenSwarmDeepAdapter()
    child.mark_as_session_scoped("failed-start")
    runtime = MoARuntime(None, None, "fingerprint", "model", _jev_client=SimpleNamespace(aclose=AsyncMock()))
    async def create(*_args, **_kwargs):
        child._moa_runtime = runtime
    monkeypatch.setattr(root, "_new_session_scoped_adapter", lambda _: child)
    monkeypatch.setattr(root, "_load_skill_retrieval_session_profile", lambda _: None)
    monkeypatch.setattr(child, "restore_skill_retrieval_session", lambda *_: None)
    monkeypatch.setattr(child, "persist_skill_retrieval_session_profile", lambda: None)
    monkeypatch.setattr(child, "create_instance", create)
    monkeypatch.setattr(child, "start_interaction", AsyncMock(side_effect=failure()))
    monkeypatch.setattr(interface_deep, "load_persisted_external_harness_binding", AsyncMock(return_value=None))
    monkeypatch.setattr(interface_deep, "get_config", lambda: moa_config)
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata", lambda _: {})
    with pytest.raises(failure):
        await root._get_or_create_session_adapter("failed-start", model_selection=SELECTION)
    runtime._jev_client.aclose.assert_awaited_once()
    assert "failed-start" not in root._session_adapters


@pytest.mark.asyncio
async def test_factory_cleanup_error_preserves_original_build_failure(moa_config, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "shared-jev-secret")
    import openjiuwen.harness.moa as moa
    from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient

    moa_config["experimental"]["multi_model_collaboration"].update({
        "jev_enabled": True, "jev": {"api_key": "test-key"},
    })
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    original_close = JevSystemOneClient.aclose
    async def failing_close(client):
        await original_close(client)
        raise RuntimeError("private provider failure")
    monkeypatch.setattr(JevSystemOneClient, "aclose", failing_close)
    def invalid_config(**_kwargs):
        raise ValueError("original configuration failed")
    monkeypatch.setattr(moa, "MoAConfig", invalid_config)
    with pytest.raises(ValueError, match="original configuration failed"):
        await build_moa_runtime(moa_config, SELECTION)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_adapter_cleanup_preserves_primary_failure_when_close_fails(monkeypatch, failure):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter()
    primary = failure("original cleanup failure")
    runtime = MoARuntime(None, None, "fingerprint", "model", _jev_client=SimpleNamespace(
        aclose=AsyncMock(side_effect=ValueError("private transport error")),
    ))
    adapter._moa_runtime = runtime
    monkeypatch.setattr(adapter, "_cleanup_adapter_resources", AsyncMock(side_effect=primary))
    with pytest.raises(failure) as caught:
        await adapter.cleanup()
    assert caught.value is primary
    assert runtime._close_task.done()
    runtime._jev_client.aclose.assert_awaited_once()
    assert adapter._moa_runtime is None


@pytest.mark.asyncio
async def test_runtime_close_preserves_cancellation_when_transport_close_fails():
    entered, release = asyncio.Event(), asyncio.Event()
    async def failing_close():
        entered.set()
        await release.wait()
        raise ValueError("private transport error")
    runtime = MoARuntime(None, None, "fingerprint", "model", _jev_client=SimpleNamespace(
        aclose=AsyncMock(side_effect=failing_close),
    ))
    task = asyncio.create_task(runtime.aclose())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime._close_task.done()
    runtime._jev_client.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_close_propagates_transport_failure_without_primary_failure():
    runtime = MoARuntime(None, None, "fingerprint", "model", _jev_client=SimpleNamespace(
        aclose=AsyncMock(side_effect=ValueError("transport failed")),
    ))
    with pytest.raises(ValueError, match="transport failed"):
        await runtime.aclose()
    assert runtime._close_task.done()


@pytest.mark.parametrize("use_jev,anthropic_count", [(False, 0), (True, 0), (False, 1), (False, 3), (True, 1)])
@pytest.mark.parametrize("configured_interval,checkpoint", [(None, 10), (3, 3)])
@pytest.mark.asyncio
async def test_moa_rail_emits_transient_reference_and_verification_status(
    moa_config, monkeypatch, use_jev, anthropic_count, configured_interval, checkpoint,
):
    from openjiuwen.core.foundation.llm import AssistantMessage, Model, UserMessage
    from openjiuwen.core.foundation.llm.system_one import (
        JevSystemOneClient,
        ScoreAnswer,
        SystemOneResponse,
        SystemOneUsage,
    )
    from openjiuwen.core.session import get_current_session, with_session
    from openjiuwen.core.single_agent.rail.base import (
        AgentCallbackContext,
        InvokeInputs,
        ModelCallInputs,
    )
    from openjiuwen.harness.moa import VerifierConfig
    from openjiuwen.harness.rails.moa_rail import MoARail

    on_demand = not use_jev and hasattr(VerifierConfig, "consultation_on_demand")
    if not use_jev:
        monkeypatch.delenv("TYPESAFE_API_KEY")
    settings = {"persist_reference_proposals": False, "reference_transport": "invoke"}
    if configured_interval is not None:
        settings["verifier_interval"] = configured_interval
    moa_config["experimental"]["multi_model_collaboration"] = settings
    model_calls = []

    async def invoke(model, *args, **kwargs):
        if anthropic_count and model.model_config.model_name == "model-a":
            assert "logprobs" not in kwargs and "top_logprobs" not in kwargs
        model_calls.append(model.model_config.model_name)
        return AssistantMessage(content="<c1>D</c1>")

    monkeypatch.setattr(Model, "invoke", invoke)

    async def score(*, questions, **kwargs):
        return SystemOneResponse(
            model="jev-test", usage=SystemOneUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            answers={key: ScoreAnswer(
                score=0.0 if key == "execution_quality" else 2.0,
                confidence=0.9, probabilities={"0": 1.0, "1": 0.0, "2": 0.0}
                if key == "execution_quality" else {"0": 0.0, "1": 0.0, "2": 1.0},
                legend={"0": "low", "1": "medium", "2": "high"},
            ) for key in questions},
        )
    jev = AsyncMock(side_effect=score)
    monkeypatch.setattr(JevSystemOneClient, "system_one", jev)
    if anthropic_count:
        from openjiuwen.harness.moa import LlmVerifierProgressScorer
        from jiuwenswarm.runtime.events import MoARequestPreparationError
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

        for entry in moa_config["models"]["defaults"][:anthropic_count]:
            entry["model_client_config"]["api_mode"] = "anthropic_messages"
        adapter = JiuWenSwarmDeepAdapter()
        adapter._session_instance_mode = "agent.work.normal" if anthropic_count == 1 else "code"
        adapter._instance_overrides = {"moa_model_selection": SELECTION, "moa_model_enabled": True}
        if not use_jev and not hasattr(LlmVerifierProgressScorer, "for_anthropic_text"):
            with pytest.raises(MoARequestPreparationError, match="OpenAI-compatible Chat"):
                await adapter._prepare_moa_for_build(moa_config)
            return
        await adapter._prepare_moa_for_build(moa_config)
        runtime = adapter._moa_runtime
    else:
        runtime = await build_moa_runtime(moa_config, SELECTION)
    mailbox = runtime.progress.open()
    session = SimpleNamespace(get_session_id=lambda: "moa-progress", write_stream=AsyncMock())
    model = runtime.aggregator
    def replace_model(value):
        nonlocal model
        model = value
    agent = SimpleNamespace(get_llm=lambda: model, set_llm=replace_model, ability_manager=None)
    rail = MoARail(runtime.config)
    # This test isolates phase notifications; native Skill mounting is covered in Core.
    rail._validate_skill_callback = AsyncMock()
    messages = [UserMessage(content="private task"), AssistantMessage(content="private answer")]
    context = AgentCallbackContext(
        agent=agent, session=session, inputs=InvokeInputs(query="private task"),
        context=SimpleNamespace(get_messages=lambda: messages),
    )

    @with_session()
    async def invoke_rail(session):
        await rail.before_invoke(context)
        try:
            last_iteration = checkpoint * 2 if on_demand else checkpoint
            for iteration in range(1, last_iteration + 1):
                context.inputs = ModelCallInputs(messages=messages, react_iteration=iteration)
                await rail.before_model_call(context)
                if not use_jev and not on_demand and iteration == 1:
                    assert sorted(model_calls) == ["model-b", "model-c"]
                await rail.after_react_iteration(context)
                if iteration < checkpoint:
                    assert all(event["phase"] != "verification" for event in mailbox.pending)
                if on_demand and iteration <= checkpoint:
                    assert all(event["phase"] != "reference" for event in mailbox.pending)
                    assert all(name == "model-a" for name in model_calls)
        finally:
            await rail.after_invoke(context)

    previous_session = get_current_session()
    try:
        await invoke_rail(session=session)
        assert get_current_session() is previous_session
        session.write_stream.assert_not_called()
        assert {event["phase"] for event in mailbox.pending} == {"reference", "verification"}
        by_operation = {}
        for event in mailbox.pending:
            assert set(event) == {"operation_id", "phase", "status"}
            by_operation.setdefault(event["operation_id"], []).append(event["status"])
        starts = [event["phase"] for event in mailbox.pending if event["status"] == "started"]
        assert starts.count("reference") == 2
        assert starts.count("verification") == (2 if use_jev or on_demand else 1)
        assert all(statuses == ["started", "completed"] for statuses in by_operation.values())
        assert model_calls.count("model-b") == model_calls.count("model-c") == 1
        assert model_calls.count("model-a") == (0 if use_jev else 3 * (2 if on_demand else 1))
        if not use_jev:
            jev.assert_not_awaited()
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,sub_mode", [("ptc", "work"), ("ptc.code.plan", None), ("agent", "auto_harness")])
async def test_anthropic_text_scoring_excludes_other_profiles(moa_config, monkeypatch, mode, sub_mode):
    from openjiuwen.core.common.exception.errors import BaseError
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.delenv("TYPESAFE_API_KEY")
    moa_config["models"]["defaults"][0]["model_client_config"]["client_provider"] = "Anthropic"
    adapter = JiuWenSwarmDeepAdapter()
    adapter._session_instance_mode = mode
    adapter._session_instance_sub_mode = sub_mode
    adapter._instance_overrides = {"moa_model_selection": SELECTION, "moa_model_enabled": True}
    with pytest.raises(BaseError, match="OpenAI-compatible Chat"):
        await adapter._prepare_moa_for_build(moa_config)


@pytest.mark.asyncio
async def test_single_agent_anthropic_scorer_init_error_survives_reload(moa_config, monkeypatch, tmp_path):
    from openjiuwen.harness.moa import LlmVerifierProgressScorer
    from jiuwenswarm.runtime.events import MoARequestPreparationError
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.session import session_history, session_metadata

    monkeypatch.delenv("TYPESAFE_API_KEY")
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: tmp_path)
    # Simulate an older core whose default verifier still rejects Messages.
    monkeypatch.delattr(LlmVerifierProgressScorer, "for_anthropic_text", raising=False)
    moa_config["models"]["defaults"][0]["model_client_config"]["client_provider"] = "Anthropic"
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance_overrides = {"moa_model_selection": SELECTION, "moa_model_enabled": True}
    request = AgentRequest(
        session_id="moa-init", request_id="failed", channel_id="web", req_method=ReqMethod.CHAT_SEND,
        params={"mode": "agent.work.normal", "query": "hello"},
    )
    adapter.configure_initial_execution(model_name=None, request=request)
    with pytest.raises(MoARequestPreparationError, match="OpenAI-compatible Chat"):
        await adapter._prepare_moa_for_build(moa_config)
    errors = [row for row in session_history.load_history_records(request.session_id)
              if row.get("event_type") == "chat.error"]
    assert len(errors) == 1
    assert errors[0]["request_id"] == request.request_id
    assert errors[0]["role"] == "assistant"
    assert "123020" in errors[0]["content"]


def test_moa_members_carry_the_caller_session_scope(moa_config):
    from jiuwenswarm.common.opencode_go import (
        OPENCODE_GO_SESSION_HEADER,
        derive_session_id,
    )

    for entry in moa_config["models"]["defaults"]:
        entry["model_client_config"]["vendor_key"] = "opencode-go"

    _, group, _ = resolve_moa_settings(moa_config, SELECTION, scope="session:moa-1")

    expected = derive_session_id("session:moa-1")
    assert group.routes
    assert all(
        route.model.client_options["custom_headers"][OPENCODE_GO_SESSION_HEADER]
        == expected
        for route in group.routes
    )


def test_fingerprint_ignores_the_request_scope(moa_config):
    """A scoped build and the unscoped per-turn re-validation must agree.

    ``resolve_moa_settings`` is called with a scope when the adapter builds the
    runtime and without one on every later turn (and by ``moa_status`` /
    ``session_provisioner``). The session header is a per-request value, so if
    it entered the fingerprint the adapter's comparison would differ on every
    turn and rebuild the whole group each time.
    """
    for entry in moa_config["models"]["defaults"]:
        entry["model_client_config"]["vendor_key"] = "opencode-go"

    scoped = resolve_moa_settings(moa_config, SELECTION, scope="session:moa-1")
    unscoped = resolve_moa_settings(moa_config, SELECTION)
    other_scope = resolve_moa_settings(moa_config, SELECTION, scope="session:moa-2")

    assert scoped[2] == unscoped[2] == other_scope[2]
    # The header itself still differs per scope: only the hash is scope-free.
    from jiuwenswarm.common.opencode_go import derive_session_id

    first_headers = [
        group.routes[0].model.client_options["custom_headers"][
            "x-opencode-session"
        ]
        for _, group, _ in (scoped, other_scope)
    ]
    assert first_headers == [
        derive_session_id("session:moa-1"),
        derive_session_id("session:moa-2"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("jev_enabled", [False, True])
async def test_delivery_and_scoring_settings_reach_runtime_snapshot(moa_config, monkeypatch, jev_enabled):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-jev-key")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    settings = moa_config["experimental"]["multi_model_collaboration"]
    settings.update({
        "jev_enabled": jev_enabled, "persist_reference_proposals": False,
        "execution_score_threshold": 0.4, "proposal_score_threshold": 0.8,
        "reference_timeout": 45.0,
    })
    runtime = await build_moa_runtime(moa_config, SELECTION)
    try:
        assert runtime.config.persist_reference_proposals is False
        assert runtime.config.reference_timeout == 50.0
        assert runtime.config.reference_models[0]._reference_timeout == 45.0
        assert runtime.config.jev.execution_score_threshold == 0.4
        assert runtime.config.jev.proposal_score_threshold == 0.8
        fingerprint = runtime.fingerprint
        for field, value in [
            ("execution_score_threshold", 0.5), ("proposal_score_threshold", 0.7),
            ("persist_reference_proposals", True), ("verifier_interval", 10),
            ("reference_timeout", 60.0),
        ]:
            changed = deepcopy(moa_config)
            changed["experimental"]["multi_model_collaboration"][field] = value
            assert resolve_moa_settings(changed, SELECTION)[2] != fingerprint
        settings["persist_reference_proposals"] = True
        assert runtime.config.persist_reference_proposals is False
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_explicit_jev_uses_interval_default(moa_config, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-jev-key")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    moa_config["experimental"]["multi_model_collaboration"] = {"jev_enabled": True}
    runtime = await build_moa_runtime(moa_config, SELECTION)
    try:
        assert runtime.config.mode == "jev_routed"
        assert runtime.config.jev.interval == 10
        assert runtime.config.jev.execution_score_threshold == 0.5
        assert runtime.config.jev.proposal_score_threshold == 0.7
        assert runtime.config.persist_reference_proposals is True
        assert runtime.config.reference_timeout == 605.0
        assert runtime.config.reference_models[0]._reference_timeout == 600.0
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_jev_policy_initialization_wait_does_not_block_event_loop(moa_config, tmp_path, monkeypatch):
    import threading

    from jiuwenswarm.server.runtime import moa_policy

    monkeypatch.setenv("TYPESAFE_API_KEY", "synthetic")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path)
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = True
    started = asyncio.Event()
    released = threading.Event()
    loop = asyncio.get_running_loop()
    original = moa_policy.ConsultationPolicyStore.initialize

    def wait_then_initialize(store):
        loop.call_soon_threadsafe(started.set)
        assert released.wait(10)
        return original(store)

    monkeypatch.setattr(moa_policy.ConsultationPolicyStore, "initialize", wait_then_initialize)
    task = asyncio.create_task(build_moa_runtime(moa_config, SELECTION))
    start_waiter = asyncio.create_task(started.wait())
    try:
        done, _ = await asyncio.wait((task, start_waiter), timeout=10, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task
        assert start_waiter in done, "Policy initialization did not start within the startup budget"
        assert not task.done()
    finally:
        released.set()
        start_waiter.cancel()
        await asyncio.gather(start_waiter, return_exceptions=True)
        runtime = await task
        await runtime.aclose()



@pytest.mark.asyncio
async def test_policy_initialization_rejects_symlinked_skill_leaf(moa_config, tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import moa_policy

    monkeypatch.setenv("TYPESAFE_API_KEY", "test-jev-key")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path / "instance")
    moa_config["experimental"]["multi_model_collaboration"]["jev_enabled"] = True
    store = moa_policy.ConsultationPolicyStore()
    outside = tmp_path / "outside" / moa_policy.SKILL_NAME
    outside.mkdir(parents=True)
    store.root.mkdir(parents=True)
    store.directory.symlink_to(outside, target_is_directory=True)

    candidate, _, _ = resolve_moa_settings(moa_config, SELECTION)
    assert candidate["consultation_skill_dir"] == str(store.directory)
    with pytest.raises(ValueError, match="directory is a symlink"):
        await build_moa_runtime(moa_config, SELECTION)
    assert not list(outside.iterdir())
    assert list(outside.parent.iterdir()) == [outside]



@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read-only", "missing-builtin-skill"])
async def test_verifier_remains_usable_when_policy_initialization_fails(
    moa_config, tmp_path, monkeypatch, caplog, failure,
):
    from openjiuwen.core.foundation.llm import AssistantMessage, Model
    from openjiuwen.core.session.agent import Session
    from openjiuwen.harness import Workspace, create_deep_agent
    from openjiuwen.harness.moa import VerifierConfig, skill_mount

    from jiuwenswarm.server.runtime import moa_policy

    if not hasattr(VerifierConfig, "consultation_on_demand"):
        pytest.skip("Requires Core with on-demand consultation")
    supports_skip_initial = hasattr(VerifierConfig, "skip_initial_consultation")

    monkeypatch.delenv("TYPESAFE_API_KEY")
    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path / "instance")
    moa_config["experimental"]["multi_model_collaboration"]["reference_transport"] = "invoke"
    if failure == "read-only":
        def initialize_read_only(_store):
            raise PermissionError("Read-only policy store")

        monkeypatch.setattr(moa_policy.ConsultationPolicyStore, "initialize", initialize_read_only)
    else:
        missing_skill = tmp_path / "missing" / moa_policy.SKILL_NAME
        monkeypatch.setattr(moa_policy, "get_builtin_skill_dir", lambda _name: missing_skill)
        monkeypatch.setattr(skill_mount, "CONSULT_SKILL_ROOT", missing_skill)

    calls = []

    async def invoke(self, *args, **kwargs):
        model_name = self.model_config.model_name
        calls.append(model_name)
        if supports_skip_initial and model_name != "model-a":
            await asyncio.Event().wait()
        return AssistantMessage(content="Done")

    monkeypatch.setattr(Model, "invoke", invoke)
    settings, _, fingerprint = resolve_moa_settings(moa_config, SELECTION)
    assert settings["verifier"]["consultation_on_demand"]

    runtime = await build_moa_runtime(moa_config, SELECTION)
    try:
        assert runtime.config.mode == "verifier_routed"
        assert runtime.config.consultation_skill_dir is None
        assert runtime.config.verifier.consultation_on_demand is False
        assert getattr(runtime.config.verifier, "skip_initial_consultation", False) is supports_skip_initial
        assert runtime.fingerprint == fingerprint
        assert "Continuing without the consultation Skill" in caplog.text

        agent = create_deep_agent(
            model=runtime.aggregator,
            moa=runtime.config,
            workspace=Workspace(root_path=tmp_path / "workspace"),
            auto_create_workspace=False,
            enable_read_image_multimodal=False,
            enable_model_anomaly_detection_rail=False,
            enable_tool_resilience_rail=False,
        )
        session = Session(session_id=f"moa-policy-unavailable-{failure}", card=agent.card)
        result = await asyncio.wait_for(agent.invoke("Answer the task", session=session), timeout=10)
        assert result["output"] == "Done"
        if supports_skip_initial:
            assert calls == ["model-a"]
        else:
            assert sorted(calls[:-1]) == ["model-b", "model-c"]
            assert calls[-1] == "model-a"
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["missing_key", "invalid_endpoint", "decrypt_error", "empty_decrypted_key"])
async def test_group_uses_primary_verifier_until_jev_is_configured(
    moa_config, monkeypatch, tmp_path, problem,
):
    from openjiuwen.harness.moa import VerifierConfig

    from jiuwenswarm.server.runtime import moa_policy

    supports_on_demand = hasattr(VerifierConfig, "consultation_on_demand")
    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path)
    moa_config.pop("experimental")
    if problem == "invalid_endpoint":
        moa_config["browser"] = {"decision": {"provider": "typesafe", "api_base": "http://not-https.test"}}
    elif problem == "missing_key":
        monkeypatch.delenv("TYPESAFE_API_KEY")
    else:
        def decrypt(value):
            if value != "fixture-jev-key":
                return value
            if problem == "decrypt_error":
                raise ValueError("invalid test ciphertext")
            return " "

        monkeypatch.setattr(
            "jiuwenswarm.common.config.get_crypto_provider", lambda: SimpleNamespace(decrypt=decrypt),
        )
    selection = dict(SELECTION)
    fallback = await build_moa_runtime(moa_config, selection)
    try:
        assert fallback.config.mode == "verifier_routed"
        assert fallback.config.jev is None
        store = moa_policy.ConsultationPolicyStore()
        assert getattr(fallback.config.verifier, "consultation_on_demand", False) is supports_on_demand
        if supports_on_demand:
            assert fallback.config.consultation_skill_dir == str(store.directory.resolve())
            assert store.read()
        else:
            assert fallback.config.consultation_skill_dir is None
            assert not store.root.exists()
        assert fallback.config.verifier.interval == 10
        assert fallback.config.verifier.n_evaluations == 3
        assert fallback.model_group_id == selection["id"]
        assert selection == SELECTION
        assert moa_status(moa_config, selection)["configured"] is True
    finally:
        await fallback.aclose()

    moa_config.pop("browser", None)
    monkeypatch.setenv("TYPESAFE_API_KEY", "fixture-jev-key")
    monkeypatch.setattr("jiuwenswarm.common.config.get_crypto_provider", lambda: None)
    runtime = await build_moa_runtime(moa_config, selection)
    try:
        assert runtime.config.mode == "jev_routed"
        assert runtime.config.consultation_skill_dir == str(store.directory.resolve())
        assert runtime.model_group_id == selection["id"]
        assert runtime.fingerprint != fallback.fingerprint
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_missing_jev_does_not_bypass_group_authorization_or_membership(moa_config, monkeypatch, tmp_path):
    from jiuwenswarm.common.model_errors import (
        MODEL_GROUP_INVALID,
        MODEL_SELECTION_FORBIDDEN,
        ModelSelectionError,
    )
    from jiuwenswarm.server.runtime import moa_policy

    monkeypatch.delenv("TYPESAFE_API_KEY")
    monkeypatch.setattr(moa_policy, "get_user_workspace_dir", lambda: tmp_path)
    store = moa_policy.ConsultationPolicyStore()
    with pytest.raises(ModelSelectionError) as error:
        await build_moa_runtime(
            moa_config, SELECTION, can_access=lambda kind, resource: (kind, resource) != ("model", "mdl_b"),
        )
    assert error.value.code == MODEL_SELECTION_FORBIDDEN
    assert not store.root.exists()

    for route in moa_config["models"]["groups"][0]["routes"]:
        route["enabled"] = False
    with pytest.raises(ModelSelectionError, match="no enabled routes") as error:
        await build_moa_runtime(moa_config, SELECTION)
    assert error.value.code == MODEL_GROUP_INVALID
    assert not store.root.exists()


@pytest.mark.asyncio
async def test_installed_group_rechecks_authorization_without_rereading_jev(moa_config, monkeypatch):
    from jiuwenswarm.common.model_errors import (
        MODEL_SELECTION_FORBIDDEN,
        ModelSelectionError,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    runtime = await build_moa_runtime(moa_config, SELECTION)
    adapter = JiuWenSwarmDeepAdapter()
    adapter._moa_runtime = runtime
    adapter._instance_overrides = {"moa_config_snapshot": moa_config, "moa_model_selection": SELECTION}
    monkeypatch.delenv("TYPESAFE_API_KEY")
    request = AgentRequest(request_id="approve", session_id="existing", params={})
    monkeypatch.setattr(adapter, "moa_access_kwargs", lambda _: {"moa_can_access": lambda *_: True})
    try:
        assert adapter._resolve_base_model_for_request(request) is runtime.aggregator
        monkeypatch.setattr(
            adapter, "moa_access_kwargs",
            lambda _: {"moa_can_access": lambda kind, resource: (kind, resource) != ("model", "mdl_b")},
        )
        with pytest.raises(ModelSelectionError) as error:
            adapter._resolve_base_model_for_request(request)
        assert error.value.code == MODEL_SELECTION_FORBIDDEN
    finally:
        await runtime.aclose()
