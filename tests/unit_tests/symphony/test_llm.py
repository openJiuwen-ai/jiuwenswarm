from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jiuwenswarm.symphony.adapter import llm_config_signature
from jiuwenswarm.symphony.llm import (
    LLMConfig,
    create_llm_client,
    create_model_response_observer,
    extract_message_content,
    get_llm_token_usage_summary,
    reset_llm_token_usage,
    thinking_disabled_request_overrides,
    _record_usage_from_response,
)


class _FakeInvokeModel:
    def __init__(self):
        self.calls = []

    async def invoke(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(content='{"ok": true}')


def _model_entry(*, reasoning_level=None, client=None, request=None):
    client_config = {
        "api_key": "key",
        "api_base": "https://example.test/v1",
        "model_name": "model-a",
        "client_provider": "openai",
        **(client or {}),
    }
    request_config = dict(request or {})
    if reasoning_level is not None:
        request_config["reasoning_level"] = reasoning_level
    return {
        "model_client_config": client_config,
        "model_config_obj": request_config,
    }


def _llm_config():
    return LLMConfig(
        model="model-a",
        model_client_config=_model_entry()["model_client_config"],
    )


def test_thinking_disabled_request_overrides_returns_isolated_compatibility_fields():
    first = thinking_disabled_request_overrides()
    second = thinking_disabled_request_overrides()

    assert first == {
        "extra_body": {
            "thinking": {"type": "disabled"},
            "enable_thinking": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    }
    first["extra_body"]["thinking"]["type"] = "enabled"
    first["extra_body"]["chat_template_kwargs"]["enable_thinking"] = True

    assert second["extra_body"]["thinking"]["type"] == "disabled"
    assert second["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False


def test_extract_message_content_supports_openjiuwen_response_shape():
    response = SimpleNamespace(content=[{"text": '{"ok": true}'}])

    assert extract_message_content(response) == '{"ok": true}'


def test_llm_config_from_default_models(monkeypatch):
    model_config = {
        "models": {
            "defaults": [
                {
                    "model_client_config": {},
                    "model_config_obj": {},
                }
            ]
        }
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: model_config)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_default_models",
        lambda config=None: [
            {
                "model_client_config": {
                    "api_key": "key",
                    "api_base": "https://example.test/v1/",
                    "model_name": "model-a",
                    "client_provider": "openai",
                    "custom_headers": {"X-Test": "1"},
                    "timeout": 12,
                    "verify_ssl": False,
                },
                "model_config_obj": {
                    "temperature": 0.2,
                    "top_p": 0.8,
                    "max_tokens": 99,
                },
            }
        ],
    )

    config = LLMConfig.from_default_model()

    assert config.model_client_config["api_key"] == "key"
    assert config.base_url == "https://example.test/v1"
    assert config.model == "model-a"
    assert config.model_client_config["client_provider"] == "openai"
    assert "timeout_seconds" not in LLMConfig.__dataclass_fields__
    assert "max_tokens" not in LLMConfig.__dataclass_fields__
    assert config.temperature == 0.0
    assert config.top_p == 1.0
    assert "batch_size" not in LLMConfig.__dataclass_fields__
    assert not hasattr(config, "timeout_seconds")
    assert not hasattr(config, "max_tokens")
    assert config.model_client_kwargs()["custom_headers"] == {"X-Test": "1"}
    assert config.model_client_kwargs()["timeout"] == 12
    assert config.model_client_kwargs()["verify_ssl"] is False
    assert config.model_request_kwargs()["temperature"] == 0.0
    assert config.model_request_kwargs()["top_p"] == 1.0
    assert config.model_request_kwargs()["max_tokens"] == 99


def test_llm_config_removes_internal_reasoning_level():
    config = LLMConfig.from_model_entry(
        _model_entry(reasoning_level="off", request={"max_tokens": 99})
    )

    request_kwargs = config.model_request_kwargs()

    assert "reasoning_level" not in request_kwargs
    assert request_kwargs["max_tokens"] == 99
    assert (
        request_kwargs["extra_body"]
        == thinking_disabled_request_overrides()["extra_body"]
    )


def test_llm_config_forces_high_reasoning_config_to_disabled():
    config = LLMConfig.from_model_entry(
        _model_entry(
            reasoning_level="high",
            client={
                "api_base": "https://api.deepseek.com",
                "model_name": "deepseek-v4-pro",
            },
            request={
                "max_tokens": 99,
                "extra_body": {"custom_option": {"enabled": True}},
            },
        )
    )

    request_kwargs = config.model_request_kwargs()

    assert "reasoning_level" not in request_kwargs
    assert "reasoning_effort" not in request_kwargs
    assert request_kwargs["max_tokens"] == 99
    assert request_kwargs["extra_body"] == {
        "custom_option": {"enabled": True},
        **thinking_disabled_request_overrides()["extra_body"],
    }


def test_llm_config_owns_nested_model_entry_data():
    entry = _model_entry(
        reasoning_level="off",
        client={
            "custom_headers": {"X-Test": "original"},
        },
        request={
            "response_format": {"type": "json_object"},
            "extra_body": {"custom_option": {"enabled": True}},
        },
    )
    original = deepcopy(entry)

    config = LLMConfig.from_model_entry(entry)
    client_kwargs = config.model_client_kwargs()
    request_kwargs = config.model_request_kwargs()
    client_kwargs["custom_headers"]["X-Test"] = "changed"
    request_kwargs["response_format"]["type"] = "text"
    request_kwargs["extra_body"]["custom_option"]["enabled"] = False

    assert entry == original
    assert config.model_client_kwargs()["custom_headers"] == {"X-Test": "original"}
    assert config.model_request_kwargs()["response_format"] == {"type": "json_object"}
    assert config.model_request_kwargs()["extra_body"]["custom_option"] == {
        "enabled": True
    }


def test_llm_config_prefers_resolved_default_model(monkeypatch):
    model_config = {
        "models": {
            "defaults": [
                {"model_client_config": {}, "model_config_obj": {}},
                {"model_client_config": {}, "model_config_obj": {}},
            ]
        }
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: model_config)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_default_models",
        lambda config=None: [
            {
                "is_default": False,
                "model_client_config": {
                    "api_key": "key-a",
                    "api_base": "https://a.example.test/v1",
                    "model_name": "model-a",
                    "client_provider": "openai",
                },
                "model_config_obj": {},
            },
            {
                "is_default": True,
                "model_client_config": {
                    "api_key": "key-b",
                    "api_base": "https://b.example.test/v1",
                    "model_name": "model-b",
                    "client_provider": "openai",
                },
                "model_config_obj": {},
            },
        ],
    )

    config = LLMConfig.from_default_model()

    assert config.model == "model-b"
    assert config.base_url == "https://b.example.test/v1"


def test_llm_config_does_not_fallback_to_environment_model(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"models": {}})
    monkeypatch.setenv("API_KEY", "key")
    monkeypatch.setenv("API_BASE", "https://example.test/v1")
    monkeypatch.setenv("MODEL_NAME", "model-a")

    with pytest.raises(RuntimeError, match="config.yaml"):
        LLMConfig.from_default_model()


def test_create_llm_client_uses_jiuwenswarm_client():
    client = create_llm_client(_llm_config())

    assert type(client).__name__ == "JiuwenSwarmChatClient"


def test_llm_config_creates_native_openjiuwen_model(monkeypatch):
    captured = {}

    class FakeModel:
        def __init__(self, *, model_client_config, model_config):
            captured["client"] = model_client_config
            captured["request"] = model_config

    monkeypatch.setattr("openjiuwen.core.foundation.llm.Model", FakeModel)

    model = _llm_config().create_model()

    assert isinstance(model, FakeModel)
    assert captured["request"].model_name == "model-a"
    assert captured["client"].api_base == "https://example.test/v1"


def test_model_response_observer_preserves_orchestration_usage_context():
    reset_llm_token_usage()
    config = _llm_config()
    observer = create_model_response_observer(config)

    observer(
        SimpleNamespace(
            usage_metadata=SimpleNamespace(
                input_tokens=7,
                output_tokens=3,
                total_tokens=10,
            )
        ),
        "orchestration",
        "beam_final_rerank",
    )

    summary = get_llm_token_usage_summary()
    assert summary["by_stage"]["orchestration"]["total_tokens"] == 10
    assert (
        summary["by_operation"]["orchestration.beam_final_rerank"]["request_count"] == 1
    )
    reset_llm_token_usage()


def test_llm_identity_digest_is_complete_stable_and_redacted():
    config = LLMConfig(
        model="model-a",
        temperature=0.2,
        top_p=0.8,
        model_client_config={
            "api_key": "super-secret-api-key",
            "api_base": "https://private-endpoint.example/v1/",
            "client_provider": "openai",
            "routing": {"region": "region-a", "credential": "route-secret"},
        },
        model_config_obj={
            "max_tokens": 99,
            "extra_body": {
                "request_route": "route-a",
                "token": "request-secret",
            },
        },
    )

    reordered_config = LLMConfig(
        model="model-a",
        temperature=0.2,
        top_p=0.8,
        model_client_config={
            "routing": {"credential": "route-secret", "region": "region-a"},
            "client_provider": "openai",
            "api_base": "https://private-endpoint.example/v1/",
            "api_key": "super-secret-api-key",
        },
        model_config_obj={
            "extra_body": {
                "token": "request-secret",
                "request_route": "route-a",
            },
            "max_tokens": 99,
        },
    )
    digest = config.identity_digest()

    assert digest == reordered_config.identity_digest()
    assert digest == llm_config_signature(config)
    assert len(digest) == 64
    for sensitive_value in (
        "super-secret-api-key",
        "https://private-endpoint.example/v1",
        "route-secret",
        "request-secret",
    ):
        assert sensitive_value not in digest


@pytest.mark.parametrize(
    ("field", "updated_client", "updated_request", "updated_top_p"),
    [
        (
            "endpoint",
            {"api_base": "https://endpoint-b.example/v1"},
            {},
            0.2,
        ),
        ("provider", {"client_provider": "azure"}, {}, 0.2),
        ("routing", {"routing_region": "region-b"}, {}, 0.2),
        (
            "request",
            {},
            {"extra_body": {"request_route": "request-b"}},
            0.2,
        ),
        ("top_p", {}, {}, 0.9),
    ],
)
def test_llm_identity_digest_changes_for_every_client_affecting_setting(
    field,
    updated_client,
    updated_request,
    updated_top_p,
):
    del field
    client_config = {
        "api_key": "secret",
        "api_base": "https://endpoint-a.example/v1",
        "client_provider": "openai",
        "routing_region": "region-a",
    }
    request_config = {
        "max_tokens": 99,
        "extra_body": {"request_route": "request-a"},
    }
    baseline = LLMConfig(
        model="model-a",
        temperature=0.0,
        top_p=0.2,
        model_client_config=client_config,
        model_config_obj=request_config,
    )
    changed = LLMConfig(
        model="model-a",
        temperature=0.0,
        top_p=updated_top_p,
        model_client_config={**client_config, **updated_client},
        model_config_obj={**request_config, **updated_request},
    )

    assert baseline.identity_digest() != changed.identity_digest()


@pytest.mark.asyncio
async def test_complete_json_async_passes_request_overrides_to_invoke():
    client = create_llm_client(_llm_config())
    fake_model = _FakeInvokeModel()
    setattr(client, "_model", fake_model)

    result = await client.complete_json_async(
        system_prompt="system",
        user_content="user",
        request_overrides={
            "extra_body": {"thinking": {"type": "disabled"}},
        },
    )

    assert result == '{"ok": true}'
    assert "reasoning_effort" not in fake_model.calls[0]
    assert fake_model.calls[0]["extra_body"] == {"thinking": {"type": "disabled"}}


@pytest.mark.asyncio
async def test_complete_json_async_omits_request_overrides_by_default():
    client = create_llm_client(_llm_config())
    fake_model = _FakeInvokeModel()
    setattr(client, "_model", fake_model)

    await client.complete_json_async(system_prompt="system", user_content="user")

    assert "reasoning_effort" not in fake_model.calls[0]
    assert "extra_body" not in fake_model.calls[0]


@pytest.mark.asyncio
async def test_complete_json_many_async_passes_request_overrides_to_each_invoke():
    client = create_llm_client(_llm_config())
    fake_model = _FakeInvokeModel()
    setattr(client, "_model", fake_model)

    results = await client.complete_json_many_async(
        [
            {"system_prompt": "system-a", "user_content": "user-a"},
            {"system_prompt": "system-b", "user_content": "user-b"},
        ],
        request_overrides={
            "extra_body": {"thinking": {"type": "disabled"}},
        },
    )

    assert results == ['{"ok": true}', '{"ok": true}']
    assert all("reasoning_effort" not in call for call in fake_model.calls)
    assert [call["extra_body"] for call in fake_model.calls] == [
        {"thinking": {"type": "disabled"}},
        {"thinking": {"type": "disabled"}},
    ]


@pytest.mark.asyncio
async def test_complete_json_many_async_omits_request_overrides_by_default():
    client = create_llm_client(_llm_config())
    fake_model = _FakeInvokeModel()
    setattr(client, "_model", fake_model)

    await client.complete_json_many_async(
        [{"system_prompt": "system", "user_content": "user"}],
    )

    assert "reasoning_effort" not in fake_model.calls[0]
    assert "extra_body" not in fake_model.calls[0]


def test_record_usage_supports_openjiuwen_usage_metadata():
    reset_llm_token_usage()
    config = LLMConfig(
        model="model-a",
        model_client_config={
            "api_key": "key",
            "api_base": "https://example.test/v1",
            "client_provider": "openai",
        },
    )
    response = SimpleNamespace(
        usage_metadata=SimpleNamespace(
            input_tokens=12,
            output_tokens=5,
            total_tokens=17,
        )
    )

    try:
        _record_usage_from_response(
            config=config,
            response=response,
            operation="schema_extraction",
        )

        usage = get_llm_token_usage_summary()
        assert usage["total"]["prompt_tokens"] == 12
        assert usage["total"]["completion_tokens"] == 5
        assert usage["total"]["total_tokens"] == 17
        assert usage["records"][0]["source"] == "usage_metadata"
    finally:
        reset_llm_token_usage()


@pytest.mark.asyncio
async def test_complete_json_async_requests_string_repair_and_returns_result(monkeypatch):
    client = create_llm_client(_llm_config())
    setattr(client, "_model", _FakeInvokeModel())
    calls = []

    def _fake_repair(content, **kwargs):
        calls.append((content, kwargs))
        return '{"repaired": true}'

    monkeypatch.setattr("jiuwenswarm.symphony.llm.safe_repair_json", _fake_repair)

    result = await client.complete_json_async(system_prompt="system", user_content="user")

    assert result == '{"repaired": true}'
    assert calls == [('{"ok": true}', {"return_objects": False})]


@pytest.mark.asyncio
async def test_complete_json_async_raises_when_repair_guard_returns_empty(monkeypatch):
    client = create_llm_client(_llm_config())
    setattr(client, "_model", _FakeInvokeModel())
    monkeypatch.setattr(
        "jiuwenswarm.symphony.llm.safe_repair_json",
        lambda content, **kwargs: "",
    )

    with pytest.raises(RuntimeError, match=r"^Custom context response JSON repair failed\.$"):
        await client.complete_json_async(
            system_prompt="system",
            user_content="user",
            error_context="Custom context",
        )


@pytest.mark.asyncio
async def test_complete_json_async_oversized_response_skips_json_repair(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_JSON_REPAIR_MAX_CHARS", "16")
    oversized_content = '{"ok": true, "extra": 1}'
    assert len(oversized_content) > 16

    class _OversizedModel:
        async def invoke(self, **kwargs):
            return SimpleNamespace(content=oversized_content)

    client = create_llm_client(_llm_config())
    setattr(client, "_model", _OversizedModel())

    with patch("json_repair.repair_json") as mocked_repair:
        with pytest.raises(RuntimeError, match=r"^LLM response JSON repair failed\.$"):
            await client.complete_json_async(system_prompt="system", user_content="user")

    mocked_repair.assert_not_called()
