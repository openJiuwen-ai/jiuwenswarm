# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Catalogue transitions and migration preserve independently specified intent."""

from copy import deepcopy
from uuid import uuid4

import pytest

from jiuwenswarm.common.multimodal_models import MultimodalError, transition, validate_catalogue, validate_model
from jiuwenswarm.common.multimodal_projection import migrate_catalogue, project_catalogue


def empty_state():
    return migrate_catalogue({}, {})


@pytest.mark.parametrize("endpoint", ["ws://localhost:18809/v1/duplex", "wss://example.invalid/v1/realtime?duplex=1"])
def test_vllm_realtime_catalogue_allows_explicitly_unauthenticated_deployments(endpoint):
    model = {
        "model_id": f"mm_{uuid4()}", "display_name": "Managed duplex",
        "purpose": "realtime", "capabilities": ["realtime", "realtime_vision"],
        "connection": {"provider": "vllm_omni_ws", "protocol": "realtime",
                       "api_base": endpoint, "api_key": "", "model_name": "served-model", "voice": ""},
    }
    updated, result = transition(empty_state(), "models.upsert", {"mode": "create", "model": model})
    assert updated["models"][0]["connection"] == model["connection"]
    assert result["changed_tools"] == []
    validate_catalogue(updated)


def test_vllm_realtime_import_preserves_saved_optional_credentials(tmp_path, monkeypatch):
    from jiuwenswarm.common.multimodal_store import MultimodalStore

    for key in ("QWEN_OMNI_API_KEY", "DOUBAO_REALTIME_API_KEY", "VIDEO_REALTIME_MODEL_ID", "VLLM_OMNI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VIDEO_REALTIME_PROVIDER", "vllm_omni_ws")
    monkeypatch.setenv("VLLM_OMNI_REALTIME_URL", "ws://localhost:18809/v1/duplex")
    monkeypatch.setenv("VLLM_OMNI_MODEL_NAME", "served-model")
    state = empty_state()
    updates = MultimodalStore._import_realtime_models(tmp_path / "config.yaml", state)
    assert len(state["models"]) == 1
    model = state["models"][0]
    assert model["connection"]["provider"] == "vllm_omni_ws"
    assert model["connection"]["api_key"] == ""
    assert updates["VIDEO_REALTIME_MODEL_ID"] == model["model_id"]
    assert MultimodalStore._import_realtime_models(tmp_path / "config.yaml", state) == {}


@pytest.mark.parametrize("caps", [[], ["realtime"], ["realtime", "realtime_vision"]])
def test_realtime_model_uses_catalogue_without_binding_http_tools(caps):
    model = {
        "model_id": f"mm_{uuid4()}", "display_name": "Realtime",
        "purpose": "realtime", "capabilities": caps,
        "connection": {"provider": "qwen_omni", "protocol": "realtime",
                       "api_base": "wss://example.invalid/realtime", "api_key": "test-key",
                       "model_name": "omni", "voice": "Tina"},
    }
    state = empty_state()
    updated, result = transition(state, "models.upsert", {"mode": "create", "model": model})
    assert updated["tools"] == state["tools"]
    assert result["changed_tools"] == []
    assert updated["models"][0]["connection"] == model["connection"]
    validate_catalogue(updated)
    deleted, _ = transition(updated, "models.delete", {"model_id": model["model_id"]})
    assert deleted["models"] == []


@pytest.mark.parametrize("provider,endpoint", [
    ("qwen_omni", "https://example.invalid"),
    ("unsupported", "wss://example.invalid"),
    ("doubao", "wss://user:secret@example.invalid"),
])
def test_realtime_model_rejects_incompatible_connections(provider, endpoint):
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED"):
        validate_model({
            "model_id": f"mm_{uuid4()}", "display_name": "Realtime",
            "purpose": "realtime", "capabilities": [],
            "connection": {"provider": provider, "protocol": "realtime",
                           "api_base": endpoint, "api_key": "test", "model_name": "omni"},
        })


def test_saved_realtime_connection_is_imported_once(tmp_path, monkeypatch):
    from jiuwenswarm.common.multimodal_store import MultimodalStore

    monkeypatch.delenv("VLLM_OMNI_REALTIME_URL", raising=False)
    monkeypatch.delenv("VLLM_OMNI_MODEL_NAME", raising=False)
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "saved-key")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "saved-model")
    monkeypatch.setenv("VIDEO_REALTIME_PROVIDER", "qwen_omni")
    monkeypatch.delenv("VIDEO_REALTIME_MODEL_ID", raising=False)
    monkeypatch.delenv("DOUBAO_REALTIME_API_KEY", raising=False)
    state = empty_state()
    updates = MultimodalStore._import_realtime_models(tmp_path / "config.yaml", state)
    model = state["models"][0]
    assert model["purpose"] == "realtime"
    assert model["connection"]["api_key"] == "saved-key"
    assert model["connection"]["model_name"] == "saved-model"
    assert updates["VIDEO_REALTIME_MODEL_ID"] == model["model_id"]
    assert MultimodalStore._import_realtime_models(tmp_path / "config.yaml", state) == {}
    assert len(state["models"]) == 1
    validate_catalogue(state)


def model_for(capabilities, name="model-a"):
    generation = capabilities[0] in ("visual_gen", "video_gen")
    return {"model_id": f"mm_{uuid4()}", "display_name": name,
            "purpose": "generation" if generation else "understanding", "capabilities": capabilities,
            "connection": {"provider": "OpenAI", "protocol": "openai", "api_base": "https://example.invalid/v1",
                           "api_key": "test-key", "model_name": name,
                           **({} if generation else {"context_window_tokens": 262144})}}


def create(state, model, enabled=True):
    activation_tools = [tool for tool in model["capabilities"] if not state["tools"][tool]["enabled"]]
    return transition(state, "models.upsert", {"mode": "create", "model": model,
                                              "tool_activation": {"tools": activation_tools, "enabled": enabled}})[0]


@pytest.mark.parametrize("enabled", [False, True])
def test_new_model_confirms_closed_tools_in_batch_and_preserves_enabled_tools(enabled):
    first = model_for(["vision", "audio"])
    state = create(empty_state(), first)
    state["tools"]["audio"]["enabled"] = False
    second = model_for(["vision", "audio", "video"])
    original = deepcopy(state)
    params = {"mode": "create", "model": second}
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED") as error:
        transition(state, "models.upsert", params)
    assert error.value.payload["affected_tools"] == []
    assert error.value.payload["activation_tools"] == ["audio", "video"]
    assert state == original
    updated, _ = transition(state, "models.upsert", {
        **params, "tool_activation": {"tools": ["audio", "video"], "enabled": enabled},
    })
    assert updated["tools"]["vision"] == {"model_id": first["model_id"], "enabled": True}
    assert updated["tools"]["audio"] == {
        "model_id": second["model_id"] if enabled else first["model_id"], "enabled": enabled,
    }
    assert updated["tools"]["video"] == {"model_id": second["model_id"], "enabled": enabled}


@pytest.mark.parametrize("enabled", [False, True])
def test_edit_only_confirms_new_capabilities_and_can_replace_a_disabled_binding(enabled):
    first = model_for(["vision"])
    second = model_for(["audio"])
    state = create(create(empty_state(), first, enabled=False), second, enabled=False)
    edited = deepcopy(first)
    edited["capabilities"] = ["vision", "audio", "video"]
    params = {"mode": "update", "model": edited}
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED") as error:
        transition(state, "models.upsert", params)
    assert error.value.payload["activation_tools"] == ["audio", "video"]
    updated, _ = transition(state, "models.upsert", {
        **params, "tool_activation": {"tools": ["audio", "video"], "enabled": enabled},
    })
    assert updated["tools"]["vision"] == state["tools"]["vision"]
    assert updated["tools"]["audio"] == {
        "model_id": first["model_id"] if enabled else second["model_id"], "enabled": enabled,
    }
    assert updated["tools"]["video"] == {"model_id": first["model_id"], "enabled": enabled}


@pytest.mark.parametrize("activation", [
    None, True, {}, {"tools": ["vision"], "enabled": "true"},
    {"tools": ["vision", "vision"], "enabled": True},
    {"tools": ["vision", None], "enabled": True},
    {"tools": ["audio"], "enabled": False},
])
def test_missing_or_invalid_activation_confirmation_cannot_save(activation):
    state = empty_state()
    original = deepcopy(state)
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED") as error:
        transition(state, "models.upsert", {"mode": "create", "model": model_for(["vision"]),
                                              "tool_activation": activation})
    assert error.value.payload["activation_tools"] == ["vision"]
    assert state == original


def test_confirmation_is_recomputed_when_a_tool_is_enabled_by_another_request():
    existing = model_for(["vision"])
    state = create(empty_state(), existing)
    new = model_for(["vision", "audio"])
    params = {"mode": "create", "model": new,
              "tool_activation": {"tools": ["vision", "audio"], "enabled": True}}
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED") as error:
        transition(state, "models.upsert", params)
    assert error.value.payload["activation_tools"] == ["audio"]
    params["tool_activation"]["tools"] = ["audio"]
    updated, _ = transition(state, "models.upsert", params)
    assert updated["tools"]["vision"] == state["tools"]["vision"]
    assert updated["tools"]["audio"] == {"model_id": new["model_id"], "enabled": True}


def test_create_retry_does_not_reenable_a_model_saved_with_tools_off():
    model = model_for(["vision"])
    state = create(empty_state(), model, enabled=False)
    updated, result = transition(state, "models.upsert", {"mode": "create", "model": model})
    assert updated == state
    assert result["changed"] is False


def test_edit_adds_capability_and_updates_connection_for_enabled_and_disabled_references():
    model = model_for(["vision", "audio"])
    state = create(empty_state(), model)
    state["tools"]["audio"]["enabled"] = False
    model["capabilities"].append("video")
    model["connection"]["api_base"] = "https://updated.invalid/v1"
    candidate, result = transition(state, "models.upsert", {"mode": "update", "model": model,
                                                           "tool_activation": {"tools": ["video"], "enabled": True}})
    assert candidate["tools"]["audio"]["enabled"] is False
    assert candidate["tools"]["video"]["enabled"] is True
    assert result["changed_tools"] == ["vision", "audio", "video"]
    _, env = project_catalogue({}, candidate)
    assert {env[f"{tool}_API_BASE"] for tool in ("VISION", "AUDIO", "VIDEO")} == {"https://updated.invalid/v1"}


@pytest.mark.parametrize("operation", ["models.delete", "models.upsert"])
def test_reference_confirmation_includes_off_tools_and_fallback_preserves_each_switch(operation):
    a = model_for(["vision", "audio"])
    b = model_for(["vision"])
    state = create(create(empty_state(), a), b)
    state["tools"]["vision"]["enabled"] = False
    params = {"model_id": a["model_id"]}
    if operation == "models.upsert":
        edited = deepcopy(a)
        edited["purpose"] = "generation"
        edited["capabilities"] = ["video_gen"]
        edited["connection"].pop("context_window_tokens")
        params.update(mode="update", model=edited)
        params["tool_activation"] = {"tools": ["video_gen"], "enabled": False}
    original = deepcopy(state)
    with pytest.raises(MultimodalError) as error:
        transition(state, operation, params)
    assert error.value.code == "MM_CONFIRM_REQUIRED"
    assert error.value.payload["affected_tools"] == ["vision", "audio"]
    assert state == original
    candidate, _ = transition(state, operation, {**params, "confirmed_tools": ["vision", "audio"]})
    assert candidate["tools"]["vision"] == {"model_id": b["model_id"], "enabled": False}
    assert candidate["tools"]["audio"] == {"model_id": None, "enabled": False}


@pytest.mark.parametrize("operation", ["models.upsert", "models.delete"])
def test_unreferenced_capability_edit_or_model_delete_needs_no_reference_confirmation(operation):
    original = model_for(["vision", "audio"])
    candidate = model_for(["vision", "audio"])
    state = create(create(empty_state(), original), candidate)
    bindings = deepcopy(state["tools"])
    params = {}
    if operation == "models.upsert":
        edited = deepcopy(candidate)
        edited["capabilities"] = ["vision"]
        params.update(mode="update", model=edited)
    else:
        params["model_id"] = candidate["model_id"]
    updated, result = transition(state, operation, params)
    assert updated["tools"] == bindings
    assert result["changed"] is True


def test_fallback_uses_persisted_order_and_not_name():
    models = [model_for(["vision"], name) for name in ("z", "y", "a")]
    state = empty_state()
    for model in models:
        state = create(state, model)
    candidate, _ = transition(state, "models.delete", {"model_id": models[0]["model_id"],
                                                       "confirmed_tools": ["vision"]})
    assert candidate["tools"]["vision"]["model_id"] == models[1]["model_id"]


def test_later_save_updates_target_model_without_overwriting_other_models_or_tool_choices():
    first = model_for(["vision"])
    second = model_for(["audio"])
    state = create(create(empty_state(), first), second)
    earlier_draft = deepcopy(first)
    first["display_name"] = "saved first"
    state, _ = transition(state, "models.upsert", {"mode": "update", "model": first})
    state, _ = transition(state, "tools.update", {"tool_id": "audio", "enabled": False})
    earlier_draft["display_name"] = "saved later"
    updated, _ = transition(state, "models.upsert", {"mode": "update", "model": earlier_draft})
    assert updated["models"][0]["display_name"] == "saved later"
    assert updated["models"][1] == state["models"][1]
    assert updated["tools"] == state["tools"]


def test_edit_deleted_model_cannot_resurrect_it():
    model = model_for(["vision"])
    state = create(empty_state(), model)
    state, _ = transition(state, "models.delete", {"model_id": model["model_id"], "confirmed_tools": ["vision"]})
    with pytest.raises(MultimodalError, match="MM_MODEL_NOT_FOUND"):
        transition(state, "models.upsert", {"mode": "update", "model": model})
    assert state["models"] == []


def test_changed_references_require_current_confirmation_before_deletion():
    first = model_for(["vision", "audio"])
    second = model_for(["audio"])
    state = create(create(empty_state(), first), second)
    state, _ = transition(state, "tools.update", {"tool_id": "audio", "model_id": second["model_id"]})
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED") as error:
        transition(state, "models.delete", {"model_id": first["model_id"], "confirmed_tools": ["vision", "audio"]})
    assert error.value.payload["affected_tools"] == ["vision"]
    assert "revision" not in error.value.payload
    assert state["models"][0]["model_id"] == first["model_id"]


def test_noop_preserves_catalogue_and_enable_without_model_is_rejected():
    state = empty_state()
    with pytest.raises(MultimodalError, match="MM_MODEL_REQUIRED"):
        transition(state, "tools.update", {"tool_id": "vision", "enabled": True})
    candidate, result = transition(state, "tools.update", {"tool_id": "vision", "enabled": False})
    assert candidate == state and result["changed"] is False


def test_migration_merges_same_purpose_and_complete_config_but_keeps_switches():
    env = {}
    for prefix in ("VISION", "AUDIO", "VIDEO", "VISUAL_GEN", "VIDEO_GEN"):
        env.update({f"{prefix}_API_BASE": "https://example.invalid", f"{prefix}_API_KEY": "key",
                    f"{prefix}_MODEL_NAME": "same", f"{prefix}_PROVIDER": "OpenAI"})
    env["AUDIO_ENABLED"] = "false"
    state = migrate_catalogue({}, env)
    assert len(state["models"]) == 2
    assert state["models"][0]["capabilities"] == ["vision", "audio", "video"]
    assert state["models"][1]["capabilities"] == ["visual_gen", "video_gen"]
    assert state["tools"]["vision"]["enabled"] is True
    assert state["tools"]["audio"]["enabled"] is False
    assert state["tools"]["video_gen"]["enabled"] is False


@pytest.mark.parametrize("difference", ["context", "client_options", "alias"])
def test_migration_does_not_merge_advanced_configuration_differences(difference):
    client = {"api_base": "https://example.invalid", "api_key": "key", "model_name": "same", "client_provider": "OpenAI"}
    raw = {"models": {"vision": {"model_client_config": deepcopy(client)}, "audio": {"model_config": deepcopy(client)}}}
    env = {}
    if difference == "context":
        raw["models"]["vision"]["model_client_config"]["context_window_tokens"] = 100
    elif difference == "client_options":
        raw["models"]["vision"]["model_client_config"]["timeout"] = 9
    else:
        env["VISION_MODEL"] = "different"
    state = migrate_catalogue(raw, env)
    assert len(state["models"]) == 2


@pytest.mark.parametrize("effective_name,expected_count", [("real-working-model", 1), ("your-vision-model-name", 0)])
def test_placeholder_filter_uses_the_effective_execution_model(effective_name, expected_count):
    state = migrate_catalogue({}, {
        "VISION_MODEL_NAME": "your-vision-model-name" if expected_count else "unused-name",
        "VISION_MODEL": effective_name, "VISION_BASE_URL": "https://effective.invalid/v1",
        "VISION_API_KEY": "key", "VISION_PROVIDER": "OpenAI",
    })
    assert len(state["models"]) == expected_count
    assert state["tools"]["vision"]["enabled"] is bool(expected_count)
    if expected_count:
        assert state["models"][0]["connection"]["model_name"] == effective_name


def test_partial_history_migrates_without_validation_or_inventing_defaults():
    state = migrate_catalogue({}, {"VISION_API_BASE": "https://partial.invalid", "VISION_ENABLED": "true"})
    model = state["models"][0]
    assert model["connection"] == {"protocol": "openai", "api_base": "https://partial.invalid"}
    assert state["tools"]["vision"]["enabled"] is True
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED"):
        validate_model({key: value for key, value in model.items() if key != "legacy_options"})


@pytest.mark.parametrize("tool", ["vision", "audio", "video"])
@pytest.mark.parametrize("other_fields_filled", [False, True])
def test_template_model_name_alone_excludes_historical_slot(tool, other_fields_filled):
    prefix = tool.upper()
    env = {f"{prefix}_MODEL_NAME": f"your-{tool}-model-name", f"{prefix}_ENABLED": "true"}
    if other_fields_filled:
        env.update({f"{prefix}_API_BASE": "https://filled.invalid", f"{prefix}_API_KEY": "filled-key",
                    f"{prefix}_PROVIDER": "OpenAI"})
    state = migrate_catalogue({}, env)
    assert state["models"] == []
    assert state["tools"][tool] == {"model_id": None, "enabled": False}
    model = model_for([tool])
    state = create(state, model)
    assert state["tools"][tool] == {"model_id": model["model_id"], "enabled": True}


@pytest.mark.parametrize("name", ["your-vision-model-name-custom", "my-your-vision-model-name", "YOUR-VISION-MODEL-NAME"])
def test_placeholder_filter_uses_exact_name_and_preserves_partial_history(name):
    state = migrate_catalogue({}, {"VISION_MODEL_NAME": name})
    assert state["models"][0]["connection"]["model_name"] == name


def test_migration_canonicalizes_effective_vision_aliases_before_merging():
    env = {"VISION_API_BASE": "https://unused.invalid", "VISION_BASE_URL": "https://effective.invalid",
           "VISION_MODEL_NAME": "unused", "VISION_MODEL": "effective", "VISION_API_KEY": "key",
           "VISION_PROVIDER": "OpenAI", "AUDIO_API_BASE": "https://effective.invalid",
           "AUDIO_MODEL_NAME": "effective", "AUDIO_API_KEY": "key", "AUDIO_PROVIDER": "OpenAI"}
    state = migrate_catalogue({}, env)
    assert len(state["models"]) == 1
    model = state["models"][0]
    assert model["capabilities"] == ["vision", "audio"]
    assert model["display_name"] == "effective"
    assert model["connection"]["api_base"] == "https://effective.invalid"
    assert model["connection"]["model_name"] == "effective"
    assert "environment_overrides" not in model["legacy_options"]


@pytest.mark.parametrize("change_name", [False, True])
def test_audio_specialized_names_survive_until_unified_model_name_changes(change_name):
    state = migrate_catalogue({}, {"AUDIO_API_BASE": "https://audio.invalid", "AUDIO_API_KEY": "key",
                                  "AUDIO_MODEL_NAME": "old", "AUDIO_PROVIDER": "OpenAI",
                                  "AUDIO_TRANSCRIPTION_MODEL": "transcription", "AUDIO_QUESTION_ANSWERING_MODEL": "qa"})
    edited = {key: deepcopy(value) for key, value in state["models"][0].items() if key != "legacy_options"}
    edited["display_name"] = "renamed"
    if change_name:
        edited["connection"]["model_name"] = "new"
    state, _ = transition(state, "models.upsert", {"mode": "update", "model": edited})
    _, env = project_catalogue({}, state)
    assert (env["AUDIO_TRANSCRIPTION_MODEL"] or env["AUDIO_MODEL_NAME"]) == ("new" if change_name else "transcription")
    assert (env["AUDIO_QUESTION_ANSWERING_MODEL"] or env["AUDIO_MODEL_NAME"]) == ("new" if change_name else "qa")


@pytest.mark.parametrize("list_models", [False, True])
def test_projection_preserves_ordinary_models_and_clears_old_aliases(list_models):
    a = model_for(["vision", "audio"])
    state = create(empty_state(), a)
    state["models"][0]["legacy_options"] = {"client_options": {"timeout": 9}, "model_options": {"temperature": 0.5}}
    ordinary = {"defaults": [{"model_name": "chat"}], "image_gen": {"keep": "unchanged"}}
    raw = {"models": [{key: value} for key, value in ordinary.items()] if list_models else ordinary}
    projected, env = project_catalogue(raw, state)
    assert env["VISION_MODEL"] is None
    assert env["AUDIO_TRANSCRIPTION_MODEL"] is None
    assert env["VISION_ENABLED"] == "true"
    if list_models:
        assert projected["models"][:2] == raw["models"]
    else:
        assert projected["models"]["defaults"] == ordinary["defaults"]
        assert projected["models"]["image_gen"] == ordinary["image_gen"]


@pytest.mark.parametrize("capabilities", [
    ["vision", "video_gen"], [], ["vision", "vision"], None, "vision", [None], [["vision"]],
])
def test_invalid_purpose_capabilities_rejected(capabilities):
    model = model_for(["vision"])
    model["capabilities"] = capabilities
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED"):
        validate_model(model)


@pytest.mark.parametrize("enabled", [0, 1, "true", None, []])
def test_tool_switch_requires_boolean_in_requests_and_saved_catalogues(enabled):
    state = create(empty_state(), model_for(["vision"]))
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED"):
        transition(state, "tools.update", {"tool_id": "vision", "enabled": enabled})
    assert state["tools"]["vision"]["enabled"] is True
    state["tools"]["vision"]["enabled"] = enabled
    with pytest.raises(MultimodalError, match="MM_CONFIG_READ_FAILED"):
        validate_catalogue(state)


@pytest.mark.parametrize("capabilities", [
    [], ["vision", "vision"], ["video_gen"], None, "vision", [None], [["vision"]],
])
def test_saved_catalogue_rejects_malformed_capabilities(capabilities):
    state = create(empty_state(), model_for(["vision"]))
    state["models"][0]["capabilities"] = capabilities
    with pytest.raises(MultimodalError, match="MM_CONFIG_READ_FAILED"):
        validate_catalogue(state)


def test_generation_optional_credentials_and_utf16_limits_match_existing_form():
    model = model_for(["video_gen"])
    model["connection"].update(protocol="vllm-omni", api_key="", model_name="")
    assert validate_model(model)["connection"]["model_name"] == ""
    model["display_name"] = "😀" * 51
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED"):
        validate_model(model)


def test_generation_trims_protocol_before_applying_optional_credentials():
    model = model_for(["video_gen"])
    model["connection"].update(protocol=" vllm-omni ", api_key="", model_name="")
    assert validate_model(model)["connection"]["protocol"] == "vllm-omni"


@pytest.mark.parametrize("api_base", [None, [], 123])
def test_malformed_ark_address_returns_field_validation_error(api_base):
    model = model_for(["visual_gen"])
    model["connection"].update(protocol="modelark", api_base=api_base)
    with pytest.raises(MultimodalError, match="MM_VALIDATION_FAILED") as error:
        validate_model(model)
    assert {"field": "connection.api_base", "key": "invalid"} in error.value.payload["field_errors"]


def test_malformed_confirmation_cannot_delete_referenced_model():
    model = model_for(["vision"])
    state = create(empty_state(), model)
    with pytest.raises(MultimodalError, match="MM_CONFIRM_REQUIRED"):
        transition(state, "models.delete", {"model_id": model["model_id"],
                                            "confirmed_tools": ["vision", None]})
    assert state["tools"]["vision"]["model_id"] == model["model_id"]


def test_boolean_is_not_a_catalogue_schema_version():
    state = empty_state()
    state["schema_version"] = True
    with pytest.raises(MultimodalError, match="MM_UNSUPPORTED_SCHEMA"):
        validate_catalogue(state)


def catalogue_error(state):
    with pytest.raises(MultimodalError) as error:
        validate_catalogue(state)
    return error.value


@pytest.mark.parametrize("models", [None, {}, "models", 1])
def test_damaged_catalogue_names_models_as_not_a_list(models):
    state = empty_state()
    state["models"] = models
    error = catalogue_error(state)
    assert error.payload["code"] == "MM_CONFIG_READ_FAILED"
    assert error.payload["message_key"] == "settingsPanel.multimodal.errors.MM_CONFIG_READ_FAILED"
    assert error.payload["field_errors"] == [{"field": "models", "key": "not_a_list"}]
    assert str(error) == "MM_CONFIG_READ_FAILED: models=not_a_list"


def test_damaged_catalogue_names_tools_block_and_missing_bindings():
    state = empty_state()
    state["tools"] = []
    assert catalogue_error(state).payload["field_errors"] == [{"field": "tools", "key": "not_a_dict"}]

    state = empty_state()
    state["tools"].pop("video")
    assert catalogue_error(state).payload["field_errors"] == [{"field": "tools.video", "key": "missing"}]

    state = empty_state()
    state["tools"]["audio"] = None
    assert catalogue_error(state).payload["field_errors"] == [{"field": "tools.audio", "key": "not_a_dict"}]


def test_damaged_catalogue_names_non_boolean_tool_switches():
    state = create(empty_state(), model_for(["vision"]))
    state["tools"]["vision"]["enabled"] = 1
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "tools.vision.enabled", "key": "not_a_bool"}]
    assert str(error) == "MM_CONFIG_READ_FAILED: tools.vision.enabled=not_a_bool"


@pytest.mark.parametrize("model_id,key", [("vision-model", "invalid"), (None, "invalid")])
def test_damaged_catalogue_names_invalid_model_identifiers(model_id, key):
    state = create(empty_state(), model_for(["vision"]))
    state["models"][0]["model_id"] = model_id
    state["tools"]["vision"]["model_id"] = None
    state["tools"]["vision"]["enabled"] = False
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "models[0].model_id", "key": key}]


def test_damaged_catalogue_names_duplicate_model_identifiers():
    state = create(empty_state(), model_for(["vision"]))
    state["models"].append(deepcopy(state["models"][0]))
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "models[1].model_id", "key": "duplicate"}]


@pytest.mark.parametrize("capabilities,key", [
    (None, "invalid"), ([], "invalid"), (["vision", "vision"], "invalid"), (["unknown"], "invalid"),
    ("vision", "invalid"), ([None], "invalid"),
])
def test_damaged_catalogue_names_capabilities_that_match_no_purpose(capabilities, key):
    state = create(empty_state(), model_for(["vision"]))
    state["tools"]["vision"] = {"model_id": None, "enabled": False}
    state["models"][0]["purpose"] = "generation"
    state["models"][0]["capabilities"] = capabilities
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "models[0].capabilities", "key": key}]


def test_damaged_catalogue_names_capabilities_that_contradict_the_purpose():
    state = create(empty_state(), model_for(["vision"]))
    state["models"][0]["purpose"] = "generation"
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "models[0].capabilities", "key": "purpose_mismatch"}]


def test_damaged_catalogue_names_dangling_tool_reference():
    state = create(empty_state(), model_for(["vision"]))
    state["tools"]["vision"]["model_id"] = f"mm_{uuid4()}"
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "tools.vision.model_id", "key": "unknown_reference"}]


def test_damaged_catalogue_names_tool_bound_to_model_without_its_capability():
    model = model_for(["vision"])
    state = create(empty_state(), model)
    state["tools"]["audio"]["model_id"] = model["model_id"]
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [{"field": "tools.audio.model_id", "key": "capability_mismatch"}]


def test_damaged_catalogue_accumulates_fields_without_exposing_configured_values():
    state = create(empty_state(), model_for(["vision"]))
    state["models"][0]["model_id"] = "not-a-model-id"
    state["tools"]["vision"]["model_id"] = f"mm_{uuid4()}"
    state["tools"]["audio"]["enabled"] = "true"
    error = catalogue_error(state)
    assert error.payload["field_errors"] == [
        {"field": "models[0].model_id", "key": "invalid"},
        {"field": "tools.vision.model_id", "key": "unknown_reference"},
        {"field": "tools.audio.enabled", "key": "not_a_bool"},
    ]
    assert str(error) == (
        "MM_CONFIG_READ_FAILED: models[0].model_id=invalid; "
        "tools.vision.model_id=unknown_reference; tools.audio.enabled=not_a_bool"
    )
    for configured_value in ("test-key", "model-a", "example.invalid", "OpenAI"):
        assert configured_value not in str(error)
    assert error.payload["code"] == "MM_CONFIG_READ_FAILED"
