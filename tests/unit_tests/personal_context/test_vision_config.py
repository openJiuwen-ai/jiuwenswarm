import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import yaml

from jiuwenswarm.server.personal_context import host_api, vision_config
from jiuwenswarm.common.config import get_default_models
from openjiuwen.harness.personal_context import PersonalContext
from openjiuwen.core.common.security.ssl_utils import SslUtils
from openjiuwen.core.common.security.url_utils import UrlUtils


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
    context = ssl.create_default_context()
    monkeypatch.setattr(UrlUtils, "get_global_proxy_url", lambda _url: None)
    monkeypatch.setattr(SslUtils, "create_strict_ssl_context", lambda _cert: context)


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
async def test_every_selection_revalidates_and_yaml_contains_only_reference(vision_host, monkeypatch):
    await initialize(vision_host)
    validate = AsyncMock()
    monkeypatch.setattr(host_api, "validate_vision_model", validate)
    for _ in range(2):
        result = await vision_host.patch_runtime_config({"vision_model_ref": "model-a"})
        assert result["vision_model_ref"] == "model-a"
        assert "vision_model_config" not in result
        assert "native_image_support" not in result
        assert result == await vision_host.get_runtime_config()
        assert result["vision_resolution"] == "disabled"
    assert validate.await_count == 2
    persisted = yaml.safe_load(vision_host._config_path.read_text(encoding="utf-8"))
    assert persisted["vision_model_ref"] == "model-a"
    assert "secret" not in vision_host._config_path.read_text(encoding="utf-8")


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
async def test_model_edit_during_validation_rejects_save(vision_host, monkeypatch):
    await initialize(vision_host)
    config = {"api_key": "before", "base_url": "https://example.invalid/v1", "model": "a", "max_retries": 0}
    monkeypatch.setattr(host_api, "resolve_vision_reference", lambda ref, **_snapshot: deepcopy(config))

    async def validate(_config):
        config["api_key"] = "after"

    monkeypatch.setattr(host_api, "validate_vision_model", validate)
    with pytest.raises(PersonalContext.Error) as caught:
        await vision_host.patch_runtime_config({"vision_model_ref": "a"})
    assert caught.value.pcs_reason == "vision_model_changed"
    assert (await vision_host.get_runtime_config())["vision_model_ref"] is None


@pytest.mark.asyncio
async def test_cancelled_validation_does_not_save(vision_host, monkeypatch):
    await initialize(vision_host)
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await vision_host.patch_runtime_config({"vision_model_ref": "a"})
    assert (await vision_host.get_runtime_config())["vision_model_ref"] is None


@pytest.mark.asyncio
async def test_active_collection_allows_validation_but_not_save(vision_host, monkeypatch):
    await initialize(vision_host)
    validate = AsyncMock()
    monkeypatch.setattr(host_api, "validate_vision_model", validate)
    vision_host._personal_context.snapshot.return_value = SimpleNamespace(
        state="RUNNING", fetch_run_progress={"source": {"run_state": "running"}},
    )
    with pytest.raises(PersonalContext.Error) as caught:
        await vision_host.patch_runtime_config({"vision_model_ref": "a"})
    assert validate.await_count == 1
    assert caught.value.pcs_reason == "service_running"
    assert (await vision_host.get_runtime_config())["vision_model_ref"] is None


@pytest.mark.asyncio
async def test_hot_switch_keeps_effective_vision_snapshot_and_reselection_applies_new_credentials(vision_host, monkeypatch):
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: [{
        "model_client_config": {"client_provider": "OpenAI", "api_key": "main", "api_base": "https://example.invalid/v1", "model_name": "a"},
        "model_config_obj": {},
    }])
    connection = {"api_key": "before", "base_url": "https://example.invalid/v1", "model": "aux", "max_retries": 0}
    monkeypatch.setattr(host_api, "resolve_vision_reference", lambda ref, **_snapshot: dict(connection) if ref else None)
    validate = AsyncMock()
    monkeypatch.setattr(host_api, "validate_vision_model", validate)
    core = vision_host._personal_context
    core.start_agent_use = AsyncMock()
    core.stop_agent_use = AsyncMock()
    await vision_host.configure({"collection_enabled": False, "agent_use_enabled": False,
                                 "strategy_profile": "balanced", "model_index": 0, "fetch_services": []})
    await vision_host.patch_runtime_config({"vision_model_ref": "aux-id"})
    applied = core.set_configuration.await_count
    connection["api_key"] = "after"
    await vision_host.set_agent_use_enabled(True)
    assert vision_host._config.vision_model_config.api_key == "before"
    assert core.set_configuration.await_count == applied
    await vision_host.patch_runtime_config({"vision_model_ref": "aux-id"})
    assert validate.await_count == 2
    assert core.set_configuration.await_count == applied + 1
    assert core.set_configuration.await_args.args[0].vision_model_config.api_key == "after"
    assert vision_host._config.vision_model_config.api_key == "after"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["native_probe", "auxiliary_connection"])
async def test_capacity_hot_update_keeps_active_vision_snapshot(vision_host, monkeypatch, change):
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: [{
        "model_client_config": {"client_provider": "OpenAI", "api_key": "main", "api_base": "https://example.invalid/v1", "model_name": "a"},
        "model_config_obj": {},
    }])
    native = None
    connection = {"api_key": "before", "base_url": "https://example.invalid/v1", "model": "aux", "max_retries": 0}
    monkeypatch.setattr(host_api, "native_image_support", lambda *_args: native)
    monkeypatch.setattr(host_api, "resolve_vision_reference", lambda ref, **_snapshot: dict(connection) if ref else None)
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock())
    await vision_host.configure({"collection_enabled": False, "agent_use_enabled": False,
                                 "strategy_profile": "balanced", "model_index": 0, "fetch_services": []})
    if change == "auxiliary_connection":
        await vision_host.patch_runtime_config({"vision_model_ref": "aux"})
    before = vision_host._config
    vision_host._personal_context.snapshot.return_value = SimpleNamespace(
        state="RUNNING", fetch_run_progress={"source": {"run_state": "running"}},
    )
    native = True
    connection["api_key"] = "after"
    result = await vision_host.patch_runtime_config({"max_context_size_mb": 80})
    assert result["max_context_size_mb"] == 80
    applied = vision_host._personal_context.set_configuration.await_args.args[0]
    assert applied.max_context_size_mb == 80
    assert applied.native_image_support is before.native_image_support
    assert applied.vision_model_config == before.vision_model_config
    assert applied.vision_model_client == before.vision_model_client
    assert applied.vision_model_request == before.vision_model_request
    assert yaml.safe_load(vision_host._config_path.read_text(encoding="utf-8"))["max_context_size_mb"] == 80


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


@pytest.mark.asyncio
async def test_configured_model_selection_validates_and_persists_only_its_id(vision_host, monkeypatch):
    await initialize(vision_host)
    _set_models(monkeypatch, [{
        "model_id": "mdl-existing", "model_client_config": {
            "client_provider": "OpenAI", "model_name": "existing-model", "api_key": "existing-key",
            "api_base": "https://example.invalid/v1",
        },
    }])
    monkeypatch.setattr(host_api, "resolve_vision_reference", vision_config.resolve_vision_reference)
    validate = AsyncMock()
    monkeypatch.setattr(host_api, "validate_vision_model", validate)
    for _ in range(2):
        result = await vision_host.patch_runtime_config({"vision_model_ref": "mdl-existing"})
        assert result["vision_model_ref"] == "mdl-existing"
    assert validate.await_count == 2
    assert validate.await_args.args[0]["model"] == "existing-model"
    assert validate.await_args.args[0]["api_key"] == "existing-key"
    persisted = vision_host._config_path.read_text(encoding="utf-8")
    assert yaml.safe_load(persisted)["vision_model_ref"] == "mdl-existing"
    assert "existing-key" not in persisted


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


@pytest.mark.asyncio
async def test_validation_timeout_closes_client(monkeypatch):
    client_type = httpx.AsyncClient
    clients = []

    async def slow_response(request):
        raise httpx.ReadTimeout("controlled visual timeout", request=request)

    class ImageClient(client_type):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(slow_response), **kwargs)
            clients.append(self)

    monkeypatch.setattr(vision_config.httpx, "AsyncClient", ImageClient)
    with pytest.raises(vision_config.MultimodalError, match="vision_timeout"):
        await vision_config.validate_vision_model({"api_key": "secret", "base_url": "https://example.invalid/v1", "model": "a"})
    assert clients[0].is_closed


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


@pytest.mark.asyncio
async def test_vision_selection_lock_wait_is_bounded_and_does_not_release_other_operation(vision_host, monkeypatch):
    await initialize(vision_host)
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock())
    before = vision_host._config_path.read_bytes()
    await vision_host._operation_lock.acquire()
    try:
        async def timeout_acquiring_lock(operation, *, timeout):
            operation.close()
            raise TimeoutError("controlled lock contention")

        with monkeypatch.context() as scoped:
            scoped.setattr(host_api.asyncio, "wait_for", timeout_acquiring_lock)
            with pytest.raises(PersonalContext.Error) as caught:
                await vision_host.patch_runtime_config({"vision_model_ref": "a"})
        assert caught.value.status.name == "CONTEXT_PROACTIVE_STATE_INVALID"
        assert vision_host._operation_lock.locked()
        assert vision_host._config_path.read_bytes() == before
    finally:
        vision_host._operation_lock.release()
    await vision_host.patch_runtime_config({"vision_model_ref": "a"})
    assert (await vision_host.get_runtime_config())["vision_model_ref"] == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize("explanation", [False, True])
async def test_fresh_validation_sends_real_image_and_closes_client(monkeypatch, explanation):
    answer, image = vision_config._image_challenge()
    monkeypatch.setattr(vision_config, "_image_challenge", lambda: (answer, image))
    calls, clients = [], []

    def handle(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert payload["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,iVBOR")
        content = f"Looking at the image, the four bars from left to right are:\n\n{answer}." if explanation else answer
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client_type = httpx.AsyncClient

    class ImageClient(client_type):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(handle), **kwargs)
            clients.append(self)

    monkeypatch.setattr(vision_config.httpx, "AsyncClient", ImageClient)
    for _ in range(2):
        await vision_config.validate_vision_model({"api_key": "secret", "base_url": "https://example.invalid/v1", "model": "a"})
    assert len(calls) == 2
    assert all(instance.is_closed for instance in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,reason", [
    (400, {"error": {"message": "image input is not supported"}}, "vision_unsupported"),
    (401, {"error": {"message": "secret credential"}}, "vision_connection_failed"),
    (200, {"choices": [{"message": {"content": "I cannot see images"}}]}, "vision_unconfirmed"),
    (200, {"choices": [{"message": {"content": "YELLOW BLUE GREEN RED"}}]}, "vision_unconfirmed"),
])
async def test_validation_errors_are_safe(monkeypatch, status, body, reason):
    monkeypatch.setattr(vision_config, "_image_challenge", lambda: ("RED GREEN BLUE YELLOW", "data:image/png;base64,test"))
    client_type = httpx.AsyncClient
    class ImageClient(client_type):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)), **kwargs)

    monkeypatch.setattr(vision_config.httpx, "AsyncClient", ImageClient)
    with pytest.raises(vision_config.MultimodalError) as caught:
        await vision_config.validate_vision_model({"api_key": "secret", "base_url": "https://example.invalid/v1", "model": "a"})
    assert str(caught.value) == reason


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


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_mode,api_key", [("api_key", "key"), ("none", ""), ("custom_headers", "")])
@pytest.mark.parametrize("verify_ssl", [True, False])
async def test_validation_reuses_connection_headers_tls_auth_and_full_endpoint(monkeypatch, auth_mode, api_key, verify_ssl):
    from openjiuwen.core.common.security.ssl_utils import SslUtils

    connection = {
        "client_provider": "OpenAI", "model_name": "vision", "api_key": api_key, "auth_mode": auth_mode,
        "api_base": " https://example.invalid/v1/chat/completions/ ", "verify_ssl": verify_ssl, "ssl_cert": "ca.pem",
        "custom_headers": {"X-Workspace": "original", "AUTHORIZATION": "untrusted", "Host": "wrong.invalid"},
    }
    _set_models(monkeypatch, [{"model_id": "configured", "model_client_config": connection}])
    client_type = httpx.AsyncClient
    calls, options, certificates = [], [], []
    sentinel_context = object()

    def ssl_context(cert):
        certificates.append(cert)
        return sentinel_context

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "RED GREEN BLUE YELLOW"}}]})

    class ImageClient(client_type):
        def __init__(self, **kwargs):
            options.append(dict(kwargs))
            kwargs["verify"] = False
            super().__init__(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(SslUtils, "create_strict_ssl_context", ssl_context)
    monkeypatch.setattr(vision_config.httpx, "AsyncClient", ImageClient)
    monkeypatch.setattr(vision_config, "_image_challenge", lambda: ("RED GREEN BLUE YELLOW", "data:image/png;base64,test"))
    await vision_config.validate_vision_model(_resolve("configured"))
    assert str(calls[0].url) == "https://example.invalid/v1/chat/completions"
    assert calls[0].headers["X-Workspace"] == "original"
    assert calls[0].headers["Host"] == "example.invalid"
    assert calls[0].headers.get("Authorization") == ("Bearer key" if api_key else None)
    assert options[0]["verify"] is (sentinel_context if verify_ssl else False)
    assert certificates == (["ca.pem"] if verify_ssl else [])


@pytest.mark.asyncio
async def test_full_client_is_runtime_only_and_non_model_updates_preserve_its_snapshot(vision_host, monkeypatch):
    models = [{"model_id": "configured", "model_client_config": {
        "client_provider": "OpenAI", "model_name": "vision", "api_key": "private-key", "api_base": "https://example.invalid/v1",
        "custom_headers": {"X-Workspace": "private-header"}, "verify_ssl": False,
    }, "model_config_obj": {}}]
    _set_models(monkeypatch, models)
    monkeypatch.setattr(host_api, "get_default_models", lambda _config=None: models)
    monkeypatch.setattr(host_api, "resolve_vision_reference", vision_config.resolve_vision_reference)
    monkeypatch.setattr(host_api, "validate_vision_model", AsyncMock())
    await vision_host.configure({"collection_enabled": False, "agent_use_enabled": False,
                                 "strategy_profile": "balanced", "model_index": 0, "fetch_services": [],
                                 "vision_model_client": {"api_key": "injected"}})
    assert vision_host._config.vision_model_client is None
    result = await vision_host.patch_runtime_config({"vision_model_ref": "configured"})
    assert vision_host._config.vision_model_client.custom_headers == {"X-Workspace": "private-header"}
    applied = vision_host._personal_context.set_configuration.await_count
    await vision_host.patch_runtime_config({"vision_model_ref": "configured"})
    assert vision_host._personal_context.set_configuration.await_count == applied
    old = vision_host._config.vision_model_client
    models[0]["model_client_config"]["custom_headers"]["X-Workspace"] = "changed"
    vision_host._personal_context.start_agent_use = AsyncMock()
    vision_host._personal_context.stop_agent_use = AsyncMock()
    await vision_host.set_agent_use_enabled(True)
    assert vision_host._config.vision_model_client == old
    await vision_host.patch_runtime_config({"vision_model_ref": "configured"})
    assert vision_host._config.vision_model_client.custom_headers == {"X-Workspace": "changed"}
    persisted = vision_host._config_path.read_text(encoding="utf-8")
    assert "vision_model_client" not in result
    assert "vision_model_client" not in persisted
    assert "private-key" not in persisted and "private-header" not in persisted
    assert "vision_model_client" not in host_api._project_stored_config({"vision_model_client": {"api_key": "hidden"}})


@pytest.mark.parametrize("mode", ["responses", "anthropic_messages"])
def test_auxiliary_selection_preserves_shared_endpoint_mode(monkeypatch, mode):
    _set_models(monkeypatch, [{"model_id": "configured", "model_client_config": {
        "client_provider": "Anthropic" if mode == "anthropic_messages" else "OpenAI",
        "model_name": "vision", "api_key": "key", "api_base": "https://example.invalid/v1", "api_mode": mode,
    }}])
    assert _resolve("configured")["model_client"]["api_mode"] == mode
