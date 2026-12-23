"""``config.validate_model`` 的 ``operation="list_models"``：按自定义地址拉取模型列表。

背景：设置页选“自定义”模型提供商时模型名只能手输。该操作让前端在填好 API
地址和 Key 后先拉取 ``{api_base}/models`` 供下拉选择；拉取失败返回
``source="unavailable"`` 而不是报错，前端据此回退到手输。
"""

import json

import httpx
import pytest

from jiuwenswarm.common.config_panel import models_handlers
from jiuwenswarm.common.config_panel.models_handlers import (
    MODEL_LIST_REASON_EMPTY,
    MODEL_LIST_REASON_FETCH_FAILED,
    MODEL_LIST_REASON_UNEXPECTED_BODY,
    ModelListFetchError,
    build_model_list_request,
    config_validate_model_handler,
    parse_model_list_ids,
)

BASE = "https://models.example.test/v1"
LIST_PARAMS = {
    "operation": "list_models",
    "api_base": BASE,
    "api_key": "secret-key",
    "model_provider": "OpenAI",
}


class _Channel:
    def __init__(self):
        self.responses = []

    async def send_response(self, _ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append(
            {"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code}
        )


async def _list(params):
    channel = _Channel()
    await config_validate_model_handler(channel, object(), "req-list", params)
    return channel.responses[-1]


def _patch_get(monkeypatch, response=None, error=None):
    calls = []

    def fake_get(url, **kwargs):
        calls.append({"url": url, **kwargs})
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


class TestBuildModelListRequest:
    def test_openai_base_is_used_as_is(self):
        url, headers = build_model_list_request(f"{BASE}/", "OpenAI", "secret-key")
        assert url == f"{BASE}/models"
        assert headers == {"Accept": "application/json", "Authorization": "Bearer secret-key"}

    @pytest.mark.parametrize("api_base", ["https://api.anthropic.com", "https://api.anthropic.com/"])
    def test_anthropic_base_gets_v1_appended(self, api_base):
        url, headers = build_model_list_request(api_base, "Anthropic", "secret-key")
        assert url == "https://api.anthropic.com/v1/models"
        assert headers["x-api-key"] == "secret-key"
        assert headers["anthropic-version"] == "2023-06-01"
        assert headers["Authorization"] == "Bearer secret-key"

    def test_anthropic_base_already_ending_in_v1_is_untouched(self):
        url, _headers = build_model_list_request("https://relay.test/v1", "Anthropic", "")
        assert url == "https://relay.test/v1/models"

    def test_provider_match_is_case_insensitive(self):
        url, headers = build_model_list_request("https://api.anthropic.com", "anthropic", "k")
        assert url == "https://api.anthropic.com/v1/models"
        assert headers["x-api-key"] == "k"

    @pytest.mark.parametrize("provider", ["OpenAI", "Anthropic"])
    def test_no_credentials_are_sent_without_an_api_key(self, provider):
        _url, headers = build_model_list_request(BASE, provider, "")
        assert "Authorization" not in headers
        assert "x-api-key" not in headers


class TestParseModelListIds:
    def test_openai_shape_is_sorted_and_deduplicated(self):
        payload = {"object": "list", "data": [{"id": "b"}, {"id": "a"}, {"id": "a"}, {"id": "  "}]}
        assert parse_model_list_ids(payload) == ["a", "b"]

    def test_entries_may_use_name_or_be_plain_strings(self):
        assert parse_model_list_ids({"data": [{"name": "n"}, {"id": "i"}]}) == ["i", "n"]
        assert parse_model_list_ids(["y", "x", "x"]) == ["x", "y"]
        assert parse_model_list_ids([{"id": "m"}, "s"]) == ["m", "s"]

    @pytest.mark.parametrize("payload", [{}, {"data": "not-a-list"}, {"error": {"message": "x"}}, "text", None, 7])
    def test_unexpected_shape_is_rejected(self, payload):
        with pytest.raises(ModelListFetchError, match=MODEL_LIST_REASON_UNEXPECTED_BODY):
            parse_model_list_ids(payload)

    @pytest.mark.parametrize("payload", [[], {"data": []}, {"data": [{"id": ""}, {"object": "model"}]}])
    def test_empty_list_is_rejected(self, payload):
        with pytest.raises(ModelListFetchError, match=MODEL_LIST_REASON_EMPTY):
            parse_model_list_ids(payload)


class TestConfigListModels:
    async def test_remote_models_are_returned(self, monkeypatch):
        calls = _patch_get(
            monkeypatch,
            httpx.Response(200, json={"data": [{"id": "m2"}, {"id": "m1"}, {"id": "m2"}]}),
        )

        response = await _list(LIST_PARAMS)

        assert response["ok"] is True
        assert response["payload"] == {"models": ["m1", "m2"], "source": "remote"}
        assert calls[0]["url"] == f"{BASE}/models"
        assert calls[0]["headers"]["Authorization"] == "Bearer secret-key"
        assert calls[0]["timeout"] == models_handlers.MODEL_LIST_TIMEOUT_SECONDS
        assert calls[0]["follow_redirects"] is False

    @pytest.mark.parametrize("status_code", [401, 403, 404, 429, 500])
    async def test_http_error_reports_the_status_without_failing(self, monkeypatch, status_code):
        _patch_get(monkeypatch, httpx.Response(status_code, text="provider detail"))

        response = await _list(LIST_PARAMS)

        assert response["ok"] is True
        assert response["payload"] == {
            "models": [],
            "source": "unavailable",
            "reason": f"remote returned HTTP {status_code}",
        }
        assert "provider detail" not in json.dumps(response)

    async def test_non_json_body_is_unavailable(self, monkeypatch):
        _patch_get(monkeypatch, httpx.Response(200, text="<html>login</html>"))

        response = await _list(LIST_PARAMS)

        assert response["payload"]["reason"] == MODEL_LIST_REASON_UNEXPECTED_BODY

    async def test_empty_model_list_is_unavailable(self, monkeypatch):
        _patch_get(monkeypatch, httpx.Response(200, json={"data": []}))

        response = await _list(LIST_PARAMS)

        assert response["payload"]["reason"] == MODEL_LIST_REASON_EMPTY

    async def test_transport_error_hides_the_exception_and_the_key(self, monkeypatch):
        _patch_get(monkeypatch, error=httpx.ConnectError("secret-key rejected by secret-key-proxy"))

        response = await _list(LIST_PARAMS)

        assert response["ok"] is True
        assert response["payload"] == {
            "models": [],
            "source": "unavailable",
            "reason": MODEL_LIST_REASON_FETCH_FAILED,
        }
        assert "secret-key" not in json.dumps(response)

    async def test_missing_api_key_still_lists_unauthenticated(self, monkeypatch):
        calls = _patch_get(monkeypatch, httpx.Response(200, json={"data": [{"id": "local"}]}))

        response = await _list({**LIST_PARAMS, "api_key": ""})

        assert response["payload"] == {"models": ["local"], "source": "remote"}
        assert "Authorization" not in calls[0]["headers"]

    async def test_anthropic_provider_uses_anthropic_headers(self, monkeypatch):
        calls = _patch_get(monkeypatch, httpx.Response(200, json={"data": [{"id": "claude-x"}]}))

        response = await _list({**LIST_PARAMS, "api_base": "https://api.anthropic.com", "model_provider": "Anthropic"})

        assert response["payload"]["models"] == ["claude-x"]
        assert calls[0]["url"] == "https://api.anthropic.com/v1/models"
        assert calls[0]["headers"]["x-api-key"] == "secret-key"

    async def test_credential_reference_is_resolved_before_the_request(self, monkeypatch):
        calls = _patch_get(monkeypatch, httpx.Response(200, json={"data": [{"id": "m"}]}))
        resolved = []

        async def fake_resolve(api_key, **kwargs):
            resolved.append((api_key, kwargs))
            return "resolved-key"

        monkeypatch.setattr(models_handlers, "resolve_validate_api_key", fake_resolve)

        response = await _list({**LIST_PARAMS, "api_key": "sg://vault/1", "model_id": "mdl-1"})

        assert response["payload"]["models"] == ["m"]
        assert calls[0]["headers"]["Authorization"] == "Bearer resolved-key"
        assert resolved == [
            (
                "sg://vault/1",
                {"api_base": BASE, "model": "", "params": {
                    **LIST_PARAMS, "api_key": "sg://vault/1", "model_id": "mdl-1",
                }},
            )
        ]

    async def test_failed_reference_resolve_is_unavailable(self, monkeypatch):
        calls = _patch_get(monkeypatch)

        async def failing_resolve(api_key, **_kwargs):
            raise RuntimeError("vault unreachable")

        monkeypatch.setattr(models_handlers, "resolve_validate_api_key", failing_resolve)

        response = await _list(LIST_PARAMS)

        assert response["ok"] is True
        assert response["payload"]["reason"] == MODEL_LIST_REASON_FETCH_FAILED
        assert calls == []

    @pytest.mark.parametrize(
        ("params", "fragment"),
        [
            ({**LIST_PARAMS, "api_base": ""}, "api_base"),
            ({**LIST_PARAMS, "api_base": "models.example.test/v1"}, "api_base"),
            ({**LIST_PARAMS, "model_provider": ""}, "model_provider"),
            ({**LIST_PARAMS, "model_provider": "VolcEngine"}, "model_provider"),
        ],
    )
    async def test_invalid_params_are_a_bad_request(self, monkeypatch, params, fragment):
        calls = _patch_get(monkeypatch)

        response = await _list(params)

        assert response["ok"] is False
        assert response["code"] == "BAD_REQUEST"
        assert fragment in response["error"]
        assert calls == []


class TestValidateModelUnchanged:
    async def test_request_without_operation_still_validates_the_model(self, monkeypatch):
        calls = _patch_get(monkeypatch, error=AssertionError("list request must not be sent"))

        response = await _list({"api_base": BASE, "api_key": "secret-key", "model_provider": "OpenAI"})

        assert response["ok"] is False
        assert response["code"] == "BAD_REQUEST"
        assert "model" in response["error"]
        assert calls == []

    async def test_unknown_operation_is_not_treated_as_list(self, monkeypatch):
        calls = _patch_get(monkeypatch, error=AssertionError("list request must not be sent"))

        response = await _list({**LIST_PARAMS, "operation": "ping"})

        assert response["ok"] is False
        assert response["code"] == "BAD_REQUEST"
        assert calls == []
