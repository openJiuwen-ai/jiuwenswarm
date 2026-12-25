import asyncio
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.server.personal_context import host_api, vision_config
from jiuwenswarm.common.config import get_default_models
from openjiuwen.harness.personal_context import PersonalContext


def _set_models(monkeypatch, models):
    for entry in models:
        if isinstance(entry, dict):
            entry.setdefault("model_config_obj", {})
    snapshot = {"models": {"defaults": models}}
    monkeypatch.setattr(host_api, "get_config", lambda: snapshot)
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: models)


def _resolve(reference):
    snapshot = host_api.get_config()
    return vision_config.resolve_vision_reference(
        reference, swarm_config=snapshot, models=host_api.get_default_models(snapshot),
    )


@pytest.fixture(autouse=True)
def isolate_visual_validation_transport(monkeypatch):
    monkeypatch.setattr(host_api, "get_config", lambda: {})
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: [])


@pytest.fixture
def vision_host(tmp_path, monkeypatch):
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: [])
    monkeypatch.setattr(host_api, "get_config", lambda: {})
    monkeypatch.setattr(host_api, "resolve_vision_reference", lambda ref, **_snapshot: None if not ref else {
        "api_key": "secret", "base_url": "https://example.invalid/v1", "model": ref, "max_retries": 0,
    })
    host = host_api.PersonalContextHostAPI(home=tmp_path)
    host._personal_context = SimpleNamespace(
        set_configuration=AsyncMock(), deactivate_runtime=AsyncMock(), activate_runtime=AsyncMock(),
        snapshot=AsyncMock(return_value=SimpleNamespace(state="STOPPED", fetch_run_progress={})),
    )
    return host


async def initialize(host):
    await host.configure({"collection_enabled": False, "agent_use_enabled": False,
                          "strategy_profile": "rules", "fetch_services": []})


@pytest.mark.asyncio
async def test_failed_validation_preserves_effective_configuration(vision_host, monkeypatch):
    await initialize(vision_host)
    before = vision_host._config_path.read_bytes()
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock(side_effect=vision_config.MultimodalError("vision_timeout")))
    with pytest.raises(PersonalContext.Error) as caught:
        await vision_host.patch_runtime_config({"vision_model_ref": "model-a"})
    assert caught.value.pcs_reason == "vision_timeout"
    assert vision_host._config_path.read_bytes() == before


@pytest.mark.asyncio
async def test_cancelled_validation_does_not_save(vision_host, monkeypatch):
    await initialize(vision_host)
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await vision_host.patch_runtime_config({"vision_model_ref": "a"})
    assert (await vision_host.get_runtime_config())["vision_model_ref"] is None


def test_configured_model_reference_uses_stable_id_without_multimodal_registration(monkeypatch):
    models = [
        None,
        {"model_id": "broken", "model_client_config": None},
        {"model_id": "mdl-first", "model_client_config": {
            "client_provider": "OpenAI", "model_name": "same-name", "api_key": "first-key",
            "api_base": "https://first.invalid/v1", "supports_vision": False,
        }},
        {"model_id": "mdl-second", "model_client_config": {
            "client_provider": "OpenAI", "model_name": "same-name", "api_key": "second-key",
            "api_base": "https://second.invalid/v1",
        }},
    ]
    _set_models(monkeypatch, models)
    monkeypatch.setattr(
        vision_config.MultimodalStore, "load_catalogue_locked",
        lambda *args: pytest.fail("Configured models use their existing configuration"),
    )
    expected = {"api_key": "second-key", "base_url": "https://second.invalid/v1", "model": "same-name", "max_retries": 0}
    result = _resolve("mdl-second")
    assert {key: result[key] for key in expected} == expected
    assert result["model_client"]["api_key"] == "second-key"
    models.reverse()
    assert _resolve("mdl-second") == result


def test_legacy_configured_model_without_business_id_uses_its_existing_name(monkeypatch):
    _set_models(monkeypatch, [{"model_client_config": {
        "client_provider": "OpenAI", "model_name": " legacy-model ", "api_key": "key", "api_base": "https://example.invalid/v1",
    }}])
    assert _resolve("legacy-model")["model"].strip() == "legacy-model"


def test_ambiguous_legacy_model_name_requires_reselection(monkeypatch):
    entry = {"model_client_config": {"client_provider": "OpenAI", "model_name": "same-name"}}
    _set_models(monkeypatch, [entry, deepcopy(entry)])
    with pytest.raises(vision_config.MultimodalError, match="vision_model_invalid"):
        _resolve("same-name")


def test_configured_anthropic_model_uses_shared_compiler(monkeypatch):
    _set_models(monkeypatch, [{"model_id": "mdl-anthropic", "model_client_config": {
        "client_provider": "Anthropic", "model_name": "vision-model", "api_key": "key", "api_base": "https://example.invalid",
    }}])
    resolved = _resolve("mdl-anthropic")
    assert resolved["model_client"]["client_provider"] == "Anthropic"
    assert resolved["model_request"]["model"] == "vision-model"


def test_catalogue_reference_uses_short_lock_and_copies_only_runtime_connection(monkeypatch):
    events = []

    @contextmanager
    def lock(*, config_path, lock_timeout):
        assert lock_timeout == 0.05
        events.append("acquired")
        try:
            yield
        finally:
            events.append("released")

    def load(path):
        assert events[-1] == "acquired"
        return {}, {"models": [{"model_id": "model-id", "capabilities": ["vision"], "connection": {
            "protocol": "openai", "api_key": "secret", "api_base": "https://example.invalid/v1", "model_name": "a",
        }}]}

    monkeypatch.setattr(vision_config, "config_write_lock", lock)
    monkeypatch.setattr(vision_config.MultimodalStore, "load_catalogue_locked", load)
    assert _resolve("model-id") == {
        "api_key": "secret", "base_url": "https://example.invalid/v1", "model": "a", "max_retries": 0,
    }
    assert events == ["acquired", "released"]
    with pytest.raises(vision_config.MultimodalError, match="vision_model_invalid"):
        _resolve("missing")
    assert events == ["acquired", "released", "acquired", "released"]


def test_busy_catalogue_does_not_disable_normal_text_configuration(monkeypatch):
    monkeypatch.setattr(vision_config, "config_write_lock", lambda **kwargs: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(vision_config.MultimodalError):
        _resolve("busy")
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: [{
        "model_client_config": {"client_provider": "OpenAI", "api_key": "key", "api_base": "https://example.invalid/v1", "model_name": "a"},
        "model_config_obj": {},
    }])
    monkeypatch.setattr(host_api, "get_config", lambda: {})
    stored, config = host_api._prepare_stored_config({
        "collection_enabled": False, "agent_use_enabled": False, "strategy_profile": "balanced",
        "model_index": 0, "vision_model_ref": "busy", "fetch_services": [],
    })
    assert config.strategy_profile == "balanced"
    assert config.vision_model_config is None
    assert stored["vision_model_ref"] == "busy"


def test_native_declaration_then_cache_and_unknown(monkeypatch):
    monkeypatch.setattr(vision_config, "get_cached_image_support", lambda model: True)
    assert not vision_config.native_image_support({"supports_vision": False}, {}, {})
    assert vision_config.native_image_support({}, {"model": "a"}, {})
    monkeypatch.setattr(vision_config, "get_cached_image_support", lambda model: None)
    assert not vision_config.native_image_support({}, {}, {})


@pytest.mark.parametrize("configured,cached,expected", [(True, False, True), (False, True, False), (None, True, True), (None, None, None)])
def test_native_uses_actual_react_configuration_then_cache(monkeypatch, configured, cached, expected):
    monkeypatch.setattr(vision_config, "get_cached_image_support", lambda model: cached)
    assert vision_config.native_image_support({}, {"model": "a"}, {
        "react": {"enable_read_image_multimodal": configured},
    }) is expected
    assert vision_config.native_image_support({"supports_vision": False}, {"model": "a"}, {
        "react": {"enable_read_image_multimodal": True},
    }) is False


def test_configured_model_keeps_full_stable_connection_snapshot(monkeypatch):
    source = {"model_id": "configured", "model_client_config": {
        "client_provider": "OpenAI", "model_name": "vision", "api_key": "key", "api_base": "https://example.invalid/v1",
        "custom_headers": {"X-Workspace": "original"}, "verify_ssl": False, "ssl_cert": "ca.pem",
    }}
    _set_models(monkeypatch, [source])
    first = _resolve("configured")
    assert first["model_client"]["custom_headers"] == {"X-Workspace": "original"}
    assert first["model_client"]["verify_ssl"] is False
    assert first["model_client"]["ssl_cert"] == "ca.pem"
    assert _resolve("configured") == first
    source["model_client_config"]["custom_headers"]["X-Workspace"] = "changed"
    assert first["model_client"]["custom_headers"] == {"X-Workspace": "original"}
    assert _resolve("configured") != first


def test_preparation_compiles_both_models_from_one_host_snapshot(monkeypatch):
    models = [{
        "model_id": name,
        "model_client_config": {
            "client_provider": "OpenAI", "model_name": "same-name", "api_key": name,
            "api_base": f"https://{name}.invalid/v1", "supports_vision": name == "primary",
            "custom_headers": {"X-Workspace": name}, "provider_streaming": False,
        },
        "model_config_obj": {"temperature": 0.2, "reasoning_level": ""},
    } for name in ("primary", "auxiliary")]
    snapshot = {"models": {"defaults": models}, "react": {"enable_read_image_multimodal": False}}
    before = deepcopy(snapshot)
    read = Mock(side_effect=[snapshot, {"models": {"defaults": []}}])
    monkeypatch.setattr(host_api, "get_config", read)
    monkeypatch.setattr(host_api, "get_default_models", get_default_models)
    stored, config = host_api._prepare_stored_config({
        "strategy_profile": "balanced", "model_id": "primary", "model_index": 0,
        "vision_model_ref": "auxiliary", "fetch_services": [],
    })
    assert read.call_count == 1
    assert config.model_client.api_base == "https://primary.invalid/v1"
    assert config.vision_model_client.api_base == "https://auxiliary.invalid/v1"
    assert config.model_client.provider_streaming is False
    assert config.vision_model_client.provider_streaming is False
    assert config.model_client.custom_headers == {"X-Workspace": "primary"}
    assert config.vision_model_client.custom_headers == {"X-Workspace": "auxiliary"}
    assert config.native_image_support is True
    assert config.model_request.model_name == config.vision_model_request.model_name == "same-name"
    assert stored["model_id"] == "primary" and stored["vision_model_ref"] == "auxiliary"
    assert snapshot == before


@pytest.mark.parametrize("mode", ["responses", "anthropic_messages"])
def test_auxiliary_selection_preserves_shared_endpoint_mode(monkeypatch, mode):
    _set_models(monkeypatch, [{"model_id": "configured", "model_client_config": {
        "client_provider": "Anthropic" if mode == "anthropic_messages" else "OpenAI",
        "model_name": "vision", "api_key": "key", "api_base": "https://example.invalid/v1", "api_mode": mode,
    }}])
    assert _resolve("configured")["model_client"]["api_mode"] == mode
