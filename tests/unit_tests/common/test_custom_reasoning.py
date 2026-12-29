"""Custom model reasoning must agree across preview, probe and production requests."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from agent_gateway.common.model_selection import ModelSelection
from openjiuwen.core.foundation.llm import reasoning

from jiuwenswarm.common.config_panel import models_handlers as handlers
from jiuwenswarm.common.custom_reasoning import PROFILE_KEY, profile_plan
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_config_validation import raise_if_invalid
from jiuwenswarm.common.model_errors import MODEL_REASONING_INVALID, ModelSelectionError
from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
from jiuwenswarm.common.reasoning_injector import build_reasoning_model_request_kwargs
from jiuwenswarm.server.runtime.model_compiler_adapter import compile_model_selection


def _profile(template: str = "deepseek", value: str = "Ultra", level: str = "low") -> dict[str, str]:
    return {"template": template, "level": level, "value": value}


def _entry(profile: dict[str, str], model_id: str = "a") -> dict:
    return {
        "model_id": model_id,
        "model_client_config": {
            "client_provider": "OpenAI",
            "api_base": "https://example.test/v1",
            "api_key": "test-key",
            "model_name": "glm-5.4",
            "extensions": {PROFILE_KEY: profile},
        },
        "model_config_obj": {"extra_body": {"keep": True}},
    }


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize(
    "profile, expected",
    [
        (_profile("openai"), {"reasoning_effort": "Ultra"}),
        (_profile(), {"thinking": {"type": "enabled"}, "reasoning_effort": "Ultra"}),
        (_profile("zai"), {"thinking": {"type": "enabled", "clear_thinking": False}, "reasoning_effort": "Ultra"}),
        (_profile("qwen"), {"enable_thinking": True, "reasoning_effort": "Ultra"}),
        (_profile("together"), {"reasoning": {"enabled": True}, "reasoning_effort": "Ultra"}),
        (_profile("openrouter"), {"reasoning": {"effort": "Ultra"}}),
        (_profile("string-thinking"), {"thinking": "Ultra"}),
        (_profile("thinking-budget", "4096"), {"thinking_budget": 4096}),
        (_profile("openai", "none", "off"), {"reasoning_effort": "none"}),
        (_profile("openrouter", "zero", "off"), {"reasoning": {"effort": "zero"}}),
        (_profile("deepseek", "disabled", "off"), {"thinking": {"type": "disabled"}}),
        (_profile("zai", "disabled", "off"), {"thinking": {"type": "disabled"}}),
        (_profile("qwen", "false", "off"), {"enable_thinking": False}),
        (_profile("vllm", "false", "off"), {"chat_template_kwargs": {"enable_thinking": False}}),
        (_profile("together", "false", "off"), {"reasoning": {"enabled": False}}),
    ],
)
@pytest.mark.asyncio
async def test_explicit_profile_matches_preview_and_runtime(monkeypatch, profile, expected, pinned):
    if pinned:
        monkeypatch.delattr(reasoning, "build_chat_effort_plan", raising=False)
    channel = SimpleNamespace(send_response=AsyncMock())
    monkeypatch.setattr(handlers, "resolve_validate_api_key", AsyncMock(side_effect=AssertionError))
    await handlers.config_validate_model_handler(
        channel, None, "preview", {"operation": "preview_reasoning", PROFILE_KEY: profile},
    )
    assert channel.send_response.await_args.kwargs == {"ok": True, "payload": {"reasoning_params": expected}}

    entry = _entry(profile)
    before = deepcopy(entry)
    request = build_reasoning_model_request_kwargs(
        model_client_config=entry["model_client_config"],
        model_config_obj=entry["model_config_obj"],
        model_name="glm-5.4",
    )
    # Team setup may run the shared builder a second time on a compiled request.
    assert build_reasoning_model_request_kwargs(
        model_client_config=entry["model_client_config"], model_config_obj=request, model_name="glm-5.4",
    ) == request
    assert entry == before
    extra = request.pop("extra_body")
    assert {**request, **extra} == {"model": "glm-5.4", "keep": True, **expected}


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", [_profile("openrouter"), None])
async def test_probe_uses_draft_and_matching_model_credentials(monkeypatch, draft):
    entries = [_entry(_profile(), "first"), _entry(_profile("qwen"), "second")]
    for entry in entries:
        entry["model_client_config"]["custom_headers"] = {"X-Test": entry["model_id"]}
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda _: entries)
    monkeypatch.setattr(handlers, "Model", SimpleNamespace)
    probe = AsyncMock()
    monkeypatch.setattr(handlers, "probe_model_connection", probe)
    channel = SimpleNamespace(send_response=AsyncMock())
    params = {
        "api_base": "https://example.test/v1/",
        "model_provider": "OpenAI",
        "model_id": "second",
        "model": "glm-5.4",
        "api_key": "test-key",
        PROFILE_KEY: draft,
    }
    await handlers.config_validate_model_handler(channel, None, "test", params)
    assert channel.send_response.await_args.kwargs["ok"]
    model = probe.await_args.args[0]
    assert model.model_client_config.custom_headers["X-Test"] == "second"
    request = model.model_config.model_dump(exclude_none=True)
    expected = {"keep": True}
    if draft:
        expected["reasoning"] = {"effort": "Ultra"}
    assert request["extra_body"] == expected
    assert "reasoning_effort" not in request
    assert PROFILE_KEY not in str(model.model_client_config.model_dump())
    assert not handlers.resolve_persisted_mcc_for_validate("glm-5.4", {**params, "api_base": "https://new.test"})


@pytest.mark.parametrize("pinned", [True, False])
@pytest.mark.parametrize("profile", [
    {}, "bad", _profile("unknown"), _profile(value=""), _profile(value="a b"), _profile(level="on"),
    _profile("thinking-budget", "-1"), _profile("thinking-budget", "0"), _profile("thinking-budget", "20", "off"),
    _profile("vllm", "false"), _profile("vllm", "true", "off"), _profile("anthropic-qwen", "false", "off"),
    _profile("anthropic-qwen-budget", "16"),
    _profile("zai", "max", "off"), {**_profile(), "messages": []},
])
def test_invalid_input_is_a_translatable_model_error(monkeypatch, pinned, profile):
    if pinned:
        monkeypatch.delattr(reasoning, "build_chat_effort_plan", raising=False)
    with pytest.raises(ModelSelectionError) as error:
        profile_plan(profile)
    assert error.value.code == MODEL_REASONING_INVALID
    assert error.value.to_payload()["detail_key"] == "settingsPanel.models.reasoningProfileInvalid"


@pytest.mark.parametrize("client", [
    {"api_mode": "responses"}, {"vendor_key": "deepseek"}, {"plan": "token_plan"},
    {"vendor_key": "deepseek", "plan": "token_plan"}, {"client_provider": "Anthropic"},
    {"client_provider": "OpenAIAccount"}, {"client_provider": "intelli_router"},
])
def test_reject_profiles_for_non_custom_chat_models(client):
    entry = _entry(_profile())
    entry["model_client_config"].update(client)
    with pytest.raises(ModelSelectionError, match="custom reasoning"):
        raise_if_invalid({"defaults": [entry]})


def test_group_inherits_each_model_profile_and_rejects_conflicting_overrides():
    group = {"model_group_id": "group", "routes": [{"route_id": "first", "model_id": "a"}]}
    models = {"defaults": [_entry(_profile())], "groups": [group]}
    raise_if_invalid(models)
    resolver = ModelSelectionResolver(ModelCatalog({"models": models}))
    resolved = resolver.resolve(ModelSelection(type="model_group", id="group"))
    request = compile_model_selection(resolved).model_request_config.model_dump(exclude_none=True)
    assert request["reasoning_effort"] == "Ultra"
    assert request["extra_body"] == {"keep": True, "thinking": {"type": "enabled"}}
    group["routes"][0]["request_overrides"] = {"extra_body": {"enable_thinking": True}}
    with pytest.raises(ModelSelectionError) as error:
        raise_if_invalid(models)
    assert error.value.code == MODEL_REASONING_INVALID
    with pytest.raises(ModelSelectionError):
        ModelSelectionResolver(ModelCatalog({"models": models})).resolve(
            ModelSelection(type="model_group", id="group"),
        )


@pytest.mark.parametrize("replacement", [None, _profile("openai", "max", "high")])
def test_replace_all_keeps_siblings_and_does_not_merge_stale_profiles(replacement):
    entry = _entry(_profile("openrouter"))
    entry["model_client_config"]["extensions"]["kv_cache"] = {"mode": "none"}
    draft = {
        "model_id": "a", "model_name": "glm-5.4", "model_provider": "OpenAI",
        "alias": "example", "api_base": "https://example.test/v1", "api_key": "test-key",
        "temperature": None, "is_default": True, "extensions": {PROFILE_KEY: replacement},
    }
    updated, = handlers.merge_models_for_replace_all([draft], [entry], [deepcopy(entry)], crypto=None)
    expected = {"kv_cache": {"mode": "none"}}
    if replacement is not None:
        expected[PROFILE_KEY] = replacement
    assert updated["model_client_config"]["extensions"] == expected
    assert entry["model_client_config"]["extensions"][PROFILE_KEY]["template"] == "openrouter"


@pytest.mark.asyncio
@pytest.mark.parametrize("save_all", [True, False])
async def test_invalid_profile_returns_model_error_without_saving(monkeypatch, save_all):
    from jiuwenswarm.common.config_panel import config_set_handlers

    channel = SimpleNamespace(send_response=AsyncMock())
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda: [])
    write = Mock()
    for module in (handlers, config_set_handlers):
        monkeypatch.setattr(module, "update_default_models_in_config", write)
    model = {
        "model_name": "example",
        "api_key": "test-key",
        "model_provider": "OpenAI",
        "api_base": "https://example.test/v1",
        "extensions": {PROFILE_KEY: _profile("invalid")},
    }
    save = config_set_handlers.config_save_all_handler if save_all else handlers.models_replace_all_handler
    await save(channel, None, "save", {"models": [model]}, None)

    response = channel.send_response.await_args.kwargs
    assert not response["ok"]
    assert response["code"] == MODEL_REASONING_INVALID
    assert response["payload"]["detail_key"] == "settingsPanel.models.reasoningProfileInvalid"
    write.assert_not_called()


@pytest.mark.asyncio
async def test_bad_preview_does_not_fall_through_to_model_probe(monkeypatch):
    channel = SimpleNamespace(send_response=AsyncMock())
    monkeypatch.setattr(handlers, "resolve_validate_api_key", AsyncMock(side_effect=AssertionError))
    await handlers.config_validate_model_handler(
        channel, None, "preview", {"operation": "preview_reasoning", PROFILE_KEY: _profile("invalid")},
    )
    error = channel.send_response.await_args.kwargs
    assert not error["ok"]
    assert error["code"] == MODEL_REASONING_INVALID
    assert error["payload"]["detail_key"] == "settingsPanel.models.reasoningProfileInvalid"


def test_new_custom_model_probe_does_not_inherit_headers_from_same_name(monkeypatch):
    entry = _entry(_profile())
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda _: [entry])
    params = {"model_provider": "OpenAI", "model": "glm-5.4", PROFILE_KEY: None}
    assert handlers.resolve_persisted_mcc_for_validate("glm-5.4", params) == {}
    assert handlers.resolve_model_config_obj_for_validate("glm-5.4", params) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("profile, expected", [
    (_profile("anthropic"), {"thinking": {"type": "adaptive"}, "output_config": {"effort": "Ultra"}}),
    (_profile("anthropic-deepseek"), {"thinking": {"type": "enabled"}, "output_config": {"effort": "Ultra"}}),
    (_profile("anthropic-zai"), {"thinking": {"type": "enabled"}, "reasoning_effort": "Ultra"}),
    (_profile("anthropic-budget", "2048"), {"thinking": {"type": "enabled", "budget_tokens": 2048}}),
    (_profile("anthropic", "disabled", "off"), {"thinking": {"type": "disabled"}}),
    (_profile("anthropic-qwen", "false", "off"), {"enable_thinking": False}),
    (_profile("anthropic-qwen-budget", "16", "medium"), {"thinking_budget": 16}),
])
async def test_messages_preview_save_and_execution_agree(monkeypatch, pinned, profile, expected):
    if pinned:
        monkeypatch.delattr(reasoning, "build_anthropic_effort_plan", raising=False)
    channel = SimpleNamespace(send_response=AsyncMock())
    params = {"operation": "preview_reasoning", "model_provider": "Anthropic", PROFILE_KEY: profile}
    await handlers.config_validate_model_handler(channel, None, "preview", params)
    assert channel.send_response.await_args.kwargs == {"ok": True, "payload": {"reasoning_params": expected}}

    entry = _entry(_profile())
    draft = {
        "model_id": "a", "model_name": "glm-5.4", "model_provider": "Anthropic",
        "alias": "example", "api_base": "https://example.test/v1", "api_key": "test-key",
        "temperature": None, "is_default": True, "extensions": {PROFILE_KEY: profile},
    }
    saved, = handlers.merge_models_for_replace_all([draft], [entry], [deepcopy(entry)], crypto=None)
    client = saved["model_client_config"]
    assert client["client_provider"] == "Anthropic"
    assert client["extensions"][PROFILE_KEY] == profile
    raise_if_invalid({"defaults": [saved]})
    request = build_reasoning_model_request_kwargs(
        model_client_config=client, model_config_obj={"extra_body": {"keep": True}}, model_name="glm-5.4",
    )
    assert build_reasoning_model_request_kwargs(
        model_client_config=client, model_config_obj=request, model_name="glm-5.4",
    ) == request
    extra = request.pop("extra_body")
    assert {**request, **extra} == {"model": "glm-5.4", "keep": True, **expected}


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("profile", [
    _profile("anthropic-budget", "1023"), _profile("anthropic-budget", "2.5"), _profile("anthropic", "high", "off"),
    _profile("anthropic-qwen", "false"), _profile("anthropic-qwen", "true", "off"),
    _profile("anthropic-qwen-budget", "8", "off"), _profile("anthropic-qwen-budget", "0"),
    _profile("anthropic-qwen-budget", "1.2"), _profile("anthropic-qwen-budget", "1000000000"),
    _profile("vllm", "false", "off"),
    _profile("anthropic", "high", "max"), _profile("anthropic", "bad value"), _profile("deepseek"),
])
def test_reject_invalid_or_wrong_protocol_messages_profile(monkeypatch, profile, pinned):
    if pinned:
        monkeypatch.delattr(reasoning, "build_anthropic_effort_plan", raising=False)
    with pytest.raises(ModelSelectionError):
        profile_plan(profile, "Anthropic")
    with pytest.raises(ModelSelectionError):
        profile_plan(_profile("anthropic"), "OpenAI")


def test_messages_effort_preserves_format_but_rejects_conflicting_effort_and_budget():
    entry = _entry(_profile("anthropic"))
    client = entry["model_client_config"]
    client.update(client_provider="Anthropic", api_mode="anthropic_messages")
    request = entry["model_config_obj"]
    request["output_config"] = {"format": {"type": "json_schema"}}
    raise_if_invalid({"defaults": [entry]})
    for _ in range(2):
        request = build_reasoning_model_request_kwargs(
            model_client_config=client, model_config_obj=request, model_name="glm-5.4",
        )
        assert request["output_config"] == {"format": {"type": "json_schema"}, "effort": "Ultra"}
    entry["model_config_obj"]["output_config"]["effort"] = "low"
    with pytest.raises(ModelSelectionError):
        raise_if_invalid({"defaults": [entry]})
    client["extensions"][PROFILE_KEY] = _profile("anthropic-budget", "2048")
    entry["model_config_obj"] = {"max_tokens": 2048}
    with pytest.raises(ModelSelectionError):
        raise_if_invalid({"defaults": [entry]})


@pytest.mark.asyncio
async def test_messages_probe_matches_id_and_honors_explicit_budget(monkeypatch):
    entries = [_entry(_profile(), "first"), _entry(_profile("anthropic-budget", "2048"), "second")]
    entries[1]["model_client_config"]["client_provider"] = "Anthropic"
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda _: entries)
    monkeypatch.setattr(handlers, "Model", SimpleNamespace)
    probe = AsyncMock()
    monkeypatch.setattr(handlers, "probe_model_connection", probe)
    channel = SimpleNamespace(send_response=AsyncMock())
    params = {
        "api_base": "https://example.test/v1/", "model_provider": "Anthropic", "model_id": "second",
        "model": "glm-5.4", "api_key": "test-key",
    }
    await handlers.config_validate_model_handler(channel, None, "probe", params)
    assert channel.send_response.await_args.kwargs["ok"]
    assert min(probe.await_args.kwargs["token_limits"]) > 2048
    assert probe.await_args.args[0].model_config.thinking == {"type": "enabled", "budget_tokens": 2048}
    await handlers.config_validate_model_handler(channel, None, "probe", {**params, "max_tokens": 2048})
    assert not channel.send_response.await_args.kwargs["ok"]
    probe.assert_awaited_once()
    await handlers.config_validate_model_handler(channel, None, "probe", {**params, PROFILE_KEY: None})
    assert channel.send_response.await_args.kwargs["ok"]
    assert probe.await_args.kwargs["token_limits"] == (3, 16)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, profile", [
    ("OpenAI", None),
    ("OpenAI", _profile("openai")),
    ("OpenAI", _profile("deepseek")),
    ("OpenAI", _profile("zai")),
    ("OpenAI", _profile("qwen")),
    ("OpenAI", _profile("together")),
    ("OpenAI", _profile("openrouter")),
    ("OpenAI", _profile("thinking-budget", "1024")),
    ("OpenAI", _profile("openai", "none", "off")),
    ("OpenAI", _profile("deepseek", "disabled", "off")),
    ("OpenAI", _profile("qwen", "false", "off")),
    ("OpenAI", _profile("vllm", "false", "off")),
    ("Anthropic", _profile("anthropic-qwen", "false", "off")),
    ("Anthropic", _profile("anthropic-qwen-budget", "16", "medium")),
    ("OpenAI", _profile("together", "false", "off")),
    ("OpenAI", _profile("openrouter", "none", "off")),
    ("Anthropic", None),
    ("Anthropic", _profile("anthropic")),
    ("Anthropic", _profile("anthropic-deepseek")),
    ("Anthropic", _profile("anthropic-zai")),
    ("Anthropic", _profile("anthropic-budget", "1024")),
    ("Anthropic", _profile("anthropic", "disabled", "off")),
])
async def test_custom_preview_matches_final_sdk_request(monkeypatch, provider, profile):
    """Check the production model factory and SDK without connecting to a provider."""
    client = {
        "model_name": "custom-model", "client_provider": provider, "api_base": "https://example.invalid/v1",
        "api_key": "test-key", "extensions": {PROFILE_KEY: profile} if profile else {},
    }
    expected = {}
    if profile:
        channel = SimpleNamespace(send_response=AsyncMock())
        params = {"operation": "preview_reasoning", "model_provider": provider, PROFILE_KEY: profile}
        await handlers.config_validate_model_handler(channel, None, "preview", params)
        expected = channel.send_response.await_args.kwargs["payload"]["reasoning_params"]
    await _assert_sdk_controls(monkeypatch, client, {"max_tokens": 2048}, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, profile, config, expected", [
    ("OpenAI", _profile("openai", "high"), {"reasoning_effort": None}, {"reasoning_effort": "high"}),
    ("Anthropic", _profile("anthropic", "disabled", "off"), {"thinking": None}, {"thinking": {"type": "disabled"}}),
    ("OpenAI", _profile("qwen", "false", "off"), {"extra_body": {"enable_thinking": None}}, {"enable_thinking": False}),
    (
        "Anthropic", _profile("anthropic", "high"),
        {"extra_body": {"output_config": {"format": {"type": "json_schema"}}}},
        {"thinking": {"type": "adaptive"}, "output_config": {"format": {"type": "json_schema"}, "effort": "high"}},
    ),
])
async def test_legacy_fields_do_not_hide_explicit_controls(monkeypatch, provider, profile, config, expected):
    entry = _entry(profile)
    client = entry["model_client_config"]
    client.update(client_provider=provider, model_name="custom-model")
    entry["model_config_obj"] = config
    original = deepcopy(entry)
    raise_if_invalid({"defaults": [entry]})
    await _assert_sdk_controls(monkeypatch, client, config, expected)
    assert entry == original


async def _assert_sdk_controls(monkeypatch, client: dict, config: dict, expected: dict) -> None:
    from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry

    provider = client["client_provider"]
    requests = []

    async def capture(_client, request, **_kwargs):
        requests.append(request)
        content = {"role": "assistant", "content": "ok"}
        if provider == "Anthropic":
            body = {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "custom-model",
                "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        else:
            body = {
                "id": "chatcmpl-1", "object": "chat.completion", "model": "custom-model", "created": 1,
                "choices": [{"message": content, "index": 0, "finish_reason": "stop"}],
            }
        return httpx.Response(200, request=request, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "send", capture)
    model = build_model_from_entry(client, config)
    await model.invoke(messages=[{"role": "user", "content": "Hi"}])
    request, = requests
    assert request.url.path == ("/v1/messages" if provider == "Anthropic" else "/v1/chat/completions")
    body = json.loads(request.content)
    assert body["model"] == "custom-model"
    assert PROFILE_KEY not in body and "reasoning_level" not in body
    controls = {
        "reasoning_effort", "thinking", "enable_thinking", "output_config", "thinking_budget", "reasoning",
        "chat_template_kwargs",
    }
    assert {key: body[key] for key in controls if key in body} == expected


@pytest.mark.parametrize("provider, profile, fields", [
    ("OpenAI", _profile("vllm", "false", "off"), {"chat_template_kwargs": {"enable_thinking": False}}),
    ("Anthropic", _profile("anthropic-qwen", "false", "off"), {"enable_thinking": False}),
    ("Anthropic", _profile("anthropic-qwen-budget", "32"), {"thinking_budget": 32}),
])
def test_older_builder_without_new_templates_still_encodes_controls(monkeypatch, provider, profile, fields):
    from openjiuwen.core.common.exception.errors import build_error
    from openjiuwen.core.common.exception.codes import StatusCode

    def reject_unknown(template, value, *, disabled):
        raise build_error(StatusCode.MODEL_INVOKE_PARAM_ERROR, error_msg="Unsupported template")

    name = "build_chat_effort_plan" if provider == "OpenAI" else "build_anthropic_effort_plan"
    monkeypatch.setattr(reasoning, name, reject_unknown, raising=False)
    plan = profile_plan(profile, provider)
    assert not plan.sdk_params
    assert plan.extra_body == fields


@pytest.mark.parametrize("pinned", [True, False])
def test_vllm_keeps_sibling_arguments_on_repeat_and_rejects_conflicts(monkeypatch, pinned):
    if pinned:
        monkeypatch.delattr(reasoning, "build_chat_effort_plan", raising=False)
    entry = _entry(_profile("vllm", "false", "off"))
    client = entry["model_client_config"]
    client["extensions"]["request_extra_body"] = {"chat_template_kwargs": {"client_option": "a"}}
    request = entry["model_config_obj"]
    request["extra_body"]["chat_template_kwargs"] = {"other": 7, "language": "en"}
    request["chat_template_kwargs"] = {"language": "zh"}
    before = deepcopy(request)
    actual = build_reasoning_model_request_kwargs(
        model_client_config=client, model_config_obj=request, model_name="custom",
    )
    assert "chat_template_kwargs" not in actual
    assert actual["extra_body"] == {
        "keep": True,
        "chat_template_kwargs": {"client_option": "a", "language": "zh", "other": 7, "enable_thinking": False},
    }
    assert request == before
    assert build_reasoning_model_request_kwargs(
        model_client_config=client, model_config_obj=actual, model_name="custom",
    ) == actual
    for value in ({"enable_thinking": True}, {"thinking": True}, {"reasoning_effort": "high"}, "invalid"):
        request["extra_body"]["chat_template_kwargs"] = value
        with pytest.raises(ModelSelectionError):
            build_reasoning_model_request_kwargs(
                model_client_config=client, model_config_obj=request, model_name="custom",
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider, template", [("OpenAI", "thinking-budget"), ("Anthropic", "anthropic-qwen-budget")])
async def test_top_level_budget_respects_probe_and_saved_output_limit(monkeypatch, provider, template):
    profile = _profile(template, "32", "high")
    entry = _entry(profile)
    entry["model_client_config"]["client_provider"] = provider
    entry["model_config_obj"]["max_tokens"] = 36
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda _: [entry])
    monkeypatch.setattr(handlers, "Model", SimpleNamespace)
    probe = AsyncMock()
    monkeypatch.setattr(handlers, "probe_model_connection", probe)
    channel = SimpleNamespace(send_response=AsyncMock())
    params = {
        "api_base": "https://example.test/v1/", "model_provider": provider, "model_id": "a",
        "model": "glm-5.4", "api_key": "test-key", PROFILE_KEY: profile, "max_tokens": 36,
    }
    await handlers.config_validate_model_handler(channel, None, "probe", params)
    assert channel.send_response.await_args.kwargs["ok"]
    assert probe.await_args.kwargs["token_limits"] == (33, 36)
    assert probe.await_args.args[0].model_config.extra_body["thinking_budget"] == 32
    await handlers.config_validate_model_handler(channel, None, "probe", {**params, "max_tokens": 32})
    assert not channel.send_response.await_args.kwargs["ok"]
    probe.assert_awaited_once()
    entry["model_config_obj"]["max_tokens"] = 32
    with pytest.raises(ModelSelectionError):
        raise_if_invalid({"defaults": [entry]})

@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["DeepSeek", "OpenRouter", "SiliconFlow", "DashScope"])
async def test_legacy_chat_provider_retains_identity_and_profile_on_probe(monkeypatch, provider):
    profile = _profile("openai", "high")
    entry = _entry(profile)
    client = entry["model_client_config"]
    client.update(client_provider=provider, endpoint_profile=provider.lower())
    draft = {
        "model_id": "a", "model_name": "glm-5.4", "model_provider": provider,
        "alias": "example", "api_base": client["api_base"], "api_key": "test-key",
        "temperature": None, "is_default": True, "extensions": {PROFILE_KEY: profile},
        "endpoint_profile": provider.lower(),
    }
    saved, = handlers.merge_models_for_replace_all([draft], [entry], [deepcopy(entry)], crypto=None)
    raise_if_invalid({"defaults": [saved]})
    assert saved["model_client_config"]["client_provider"] == provider
    assert saved["model_client_config"]["endpoint_profile"] == provider.lower()
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "get_default_models", lambda _: [saved])
    monkeypatch.setattr(handlers, "Model", SimpleNamespace)
    probe = AsyncMock()
    monkeypatch.setattr(handlers, "probe_model_connection", probe)
    channel = SimpleNamespace(send_response=AsyncMock())
    params = {
        "api_base": client["api_base"], "model_provider": provider, "model_id": "a",
        "model": "glm-5.4", "api_key": "test-key",
    }
    await handlers.config_validate_model_handler(channel, None, "probe", params)
    assert channel.send_response.await_args.kwargs["ok"]
    assert probe.await_args.args[0].model_config.reasoning_effort == "high"


@pytest.mark.parametrize("field", ["request", "extra_body", "client", "group", "route"])
def test_explicit_template_rejects_legacy_thinking_strategy(field):
    entry = _entry(_profile())
    route = {"route_id": "r", "model_id": "a"}
    group = {"model_group_id": "g", "routes": [route]}
    targets = {
        "request": entry["model_config_obj"],
        "extra_body": entry["model_config_obj"]["extra_body"],
        "client": entry["model_client_config"]["extensions"].setdefault("request_extra_body", {}),
        "group": group.setdefault("request_config", {}),
        "route": route.setdefault("request_overrides", {}),
    }
    targets[field]["thinking_strategy"] = "none"
    with pytest.raises(ModelSelectionError) as error:
        raise_if_invalid({"defaults": [entry], "groups": [group]})
    assert error.value.code == MODEL_REASONING_INVALID
