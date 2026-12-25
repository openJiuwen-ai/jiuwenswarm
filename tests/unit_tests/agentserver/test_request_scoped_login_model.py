# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import pytest
from e2a.constants import E2A_MODEL_AUTH_PARAM_KEY

from jiuwenswarm.common.auth import login_credentials
from jiuwenswarm.common.auth.login_credentials import placeholder_api_key
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    build_model_from_entry,
)

API_BASE = "https://apig.test/v1"
ID_TOKEN = "id-token-of-this-user"
REF = "abe633f3a47a2758174eabe9160daf36"
AUTH = {"api_base": API_BASE, "api_key": ID_TOKEN, "credential_ref": REF}


@pytest.fixture(autouse=True)
def _clean_registry():
    login_credentials.reset_for_test()
    yield
    login_credentials.reset_for_test()


def _adapter() -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._last_resolved_model = None
    return adapter


def _request(auth=None, model_name: str = "GLM-5.2") -> AgentRequest:
    params = {"model_name": model_name}
    if auth is not None:
        params[E2A_MODEL_AUTH_PARAM_KEY] = auth
    return AgentRequest(request_id="req-1", params=params)


def test_builds_the_model_from_the_forwarded_id_token():
    adapter = _adapter()
    model = adapter._request_scoped_login_model(_request(AUTH), "GLM-5.2")
    mcc = model.model_client_config
    assert mcc.api_base == API_BASE
    assert mcc.api_key == placeholder_api_key(REF)
    assert ID_TOKEN not in mcc.api_key
    assert login_credentials._lookup(REF).token == ID_TOKEN
    assert adapter._last_resolved_model is model


def test_global_index_suffix_is_stripped_from_the_model_name():
    model = _adapter()._request_scoped_login_model(_request(AUTH), "GLM-5.2#3")
    assert model.model_config.model_name == "GLM-5.2"


def test_request_scoped_login_model_uses_single_agent_timeouts_only():
    from openjiuwen.core.foundation.llm import ModelClientConfig

    adapter = _adapter()
    adapter._config_base_cache = {"models": {"stream_first_chunk_timeout": 237, "stream_idle_timeout": 143}}
    adapter._session_instance_mode = "agent"
    model = adapter._request_scoped_login_model(_request(AUTH), "GLM-5.2")
    assert model.model_client_config.stream_first_chunk_timeout == 237
    assert model.model_client_config.stream_idle_timeout == 143

    adapter._session_instance_mode = "team"
    model = adapter._request_scoped_login_model(_request(AUTH), "GLM-5.2")
    assert model.model_client_config.stream_idle_timeout == ModelClientConfig.model_fields["stream_idle_timeout"].default


@pytest.mark.parametrize(
    "auth",
    [
        None,
        "not-a-dict",
        {"api_base": API_BASE, "credential_ref": REF},
        {"api_key": ID_TOKEN, "credential_ref": REF},
        {"api_base": "  ", "api_key": ID_TOKEN, "credential_ref": REF},
        {"api_base": API_BASE, "api_key": ID_TOKEN},
    ],
)
def test_without_usable_credentials_falls_back_to_normal_resolution(auth):
    assert _adapter()._request_scoped_login_model(_request(auth), "GLM-5.2") is None


PLACEHOLDER_ENTRY = {  # .env 模板里的占位值：新装、没配过模型
    "model_name": "your-model-name",
    "api_base": "https://example.com/compatible-mode/v1",
    "api_key": "sk-xxxxxxxxx",
    "client_provider": "OpenAI",
}


def _adapter_whose_default_is(entry) -> JiuWenSwarmDeepAdapter:
    adapter = _adapter()
    adapter._requested_model_name = lambda _request: ""
    adapter._is_uncredentialed_login_model = lambda _request, _requested: False
    adapter._resolve_model_by_name = lambda _name: build_model_from_entry(dict(entry), {})
    return adapter


def test_placeholder_default_model_asks_the_user_to_configure_or_sign_in():
    code, message = _adapter_whose_default_is(PLACEHOLDER_ENTRY)._model_config_error(_request())
    assert code == "model_not_configured"
    assert "登录" in message


def test_forwarded_login_credentials_skip_the_check():
    assert _adapter_whose_default_is(PLACEHOLDER_ENTRY)._model_config_error(_request(AUTH)) is None


def test_placeholder_login_endpoint_fails_before_model_invocation():
    adapter = _adapter_whose_default_is(PLACEHOLDER_ENTRY)
    auth = {**AUTH, "api_base": PLACEHOLDER_ENTRY["api_base"]}
    code, _ = adapter._model_config_error(_request(auth))
    assert code == "free_model_endpoint_error"


@pytest.mark.parametrize("requested", ["GLM-5.2", "my-glm"])
@pytest.mark.parametrize("login_api_base", [API_BASE, PLACEHOLDER_ENTRY["api_base"]])
def test_configured_name_and_alias_resolve_to_the_configured_api_base(monkeypatch, requested, login_api_base):
    from jiuwenswarm.common import config

    entry = {
        **PLACEHOLDER_ENTRY,
        "model_name": "GLM-5.2",
        "api_base": "https://api.openai.com/v1",
        "api_key": "sk-real",
    }
    monkeypatch.setattr(
        config, "get_default_models", lambda _config: [{"model_client_config": entry, "alias": "my-glm"}],
    )
    adapter = _adapter_whose_default_is(entry)
    adapter._requested_model_name = lambda _request: requested
    auth = {**AUTH, "api_base": login_api_base}
    request = AgentRequest(
        request_id="req-1", session_id="configured", params={"model_name": requested, E2A_MODEL_AUTH_PARAM_KEY: auth},
    )
    login_credentials.note_session_model("configured", uses_login_model=True)
    assert adapter._model_config_error(request) is None
    assert not login_credentials.session_uses_login_model("configured")
    model = adapter._resolve_base_model_for_request(request)
    assert model.model_client_config.api_base == entry["api_base"]
    assert model.model_client_config.api_key == entry["api_key"]


def test_qualified_namesake_keeps_the_login_endpoint_and_preflight_guard(monkeypatch):
    from jiuwenswarm.common import config

    monkeypatch.setattr(config, "get_default_models", lambda _config: [{
        "model_client_config": {"model_name": "GLM-5.2", "api_base": "https://api.openai.com/v1"},
    }])
    adapter = _adapter()
    adapter._requested_model_name = lambda request: request.params["model_name"]
    request = _request(AUTH, model_name="GLM-5.2#login")
    assert adapter._model_config_error(request) is None
    model = adapter._resolve_base_model_for_request(request)
    assert model.model_client_config.api_base == API_BASE
    assert model.model_config.model_name == "GLM-5.2"
    assert model.model_client_config.api_key == placeholder_api_key(REF)

    invalid = _request({**AUTH, "api_base": PLACEHOLDER_ENTRY["api_base"]}, model_name="GLM-5.2#login")
    assert adapter._model_config_error(invalid)[0] == "free_model_endpoint_error"


def test_model_check_registers_the_token_even_when_the_model_is_not_rebuilt():
    adapter = _adapter_whose_default_is(PLACEHOLDER_ENTRY)
    adapter._model_config_error(_request({**AUTH, "api_key": "id-token-1"}))
    adapter._model_config_error(_request({**AUTH, "api_key": "id-token-2"}))
    assert login_credentials._lookup(REF).token == "id-token-2"


def test_usable_model_passes():
    entry = {**PLACEHOLDER_ENTRY, "model_name": "my-gpt", "api_base": "https://api.openai.com/v1", "api_key": "sk-real"}
    assert _adapter_whose_default_is(entry)._model_config_error(_request()) is None


@pytest.mark.parametrize(
    ("preferred_language", "expected"),
    [("en", "No model is configured"), ("zh", "还没有配置可用的模型"), ("cn", "还没有配置可用的模型")],
)
def test_model_not_configured_message_follows_preferred_language(monkeypatch, preferred_language, expected):
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter, "_resolve_prompt_language", staticmethod(lambda: preferred_language)
    )
    code, message = _adapter_whose_default_is(PLACEHOLDER_ENTRY)._model_config_error(_request())
    assert code == "model_not_configured"
    assert message.startswith(expected)


def test_model_not_configured_message_falls_back_to_chinese_when_language_unreadable(monkeypatch):
    def _boom():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_resolve_prompt_language", staticmethod(_boom))
    _code, message = _adapter_whose_default_is(PLACEHOLDER_ENTRY)._model_config_error(_request())
    assert message.startswith("还没有配置可用的模型")
