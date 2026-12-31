"""Tests for the browser decision model (Jev) functional probe.

The probe runs through ``config.validate_model`` with
``operation="validate_decision"`` (see
``jiuwenswarm.common.config_panel.decision_model_probe``). The core System One client is
faked; connection resolution, provider-specific model/path rules, response
validation, and failure classification are asserted directly.
"""

import json
from types import SimpleNamespace

import httpx
import pytest
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error

from jiuwenswarm.common.config_panel import decision_model_probe as probe
from jiuwenswarm.common.config_panel import models_handlers


class _FakeChannel:
    def __init__(self):
        self.responses = []

    async def send_response(self, ws, req_id, *, ok, error=None, code=None, payload=None):
        self.responses.append({
            "ws": ws,
            "req_id": req_id,
            "ok": ok,
            "error": error,
            "code": code,
            "payload": payload,
        })


def _wrapped(cause):
    """Wrap a transport failure the way ``JevSystemOneClient.system_one`` does."""
    return build_error(
        StatusCode.MODEL_CALL_FAILED,
        error_msg=f"Jev System One request failed: {cause}",
        cause=cause,
    )


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://jev.test/systemone")
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status, request=request),
    )


GOOD_ANSWER = {"type": "choice", "choice": "ok", "confidence": 0.9, "probabilities": {"ok": 0.9, "other": 0.1}}


def _install_fake_client(monkeypatch, *, model=None, answer=None, error=None):
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False

        async def system_one(self, state, questions, *, model=None):
            calls.append({"state": state, "questions": questions, "model": model, "client": self})
            if error is not None:
                raise error
            return SimpleNamespace(model=model, answers={"probe": answer if answer is not None else GOOD_ANSWER})

        async def aclose(self):
            self.closed = True

    monkeypatch.setattr(
        "openjiuwen.core.foundation.llm.system_one.JevSystemOneClient", FakeClient,
    )
    return calls


def _saved_config(monkeypatch, section, *, env_key=None, env_value=None):
    monkeypatch.setattr(probe, "get_config", lambda: {"browser": {"decision": section}})
    if env_key is not None:
        monkeypatch.setenv(env_key, env_value or "")
    for name in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "JEV_CUSTOM_API_KEY"):
        if name != env_key:
            monkeypatch.delenv(name, raising=False)


def test_resolve_decision_connection_uses_draft_provider_paths(monkeypatch):
    _saved_config(monkeypatch, {})
    openrouter = probe.resolve_decision_probe_connection({
        "provider": "openrouter", "api_key": "k",
    })
    assert openrouter["endpoint_path"] == "/decisions"
    assert openrouter["api_base"] == "https://openrouter.ai/api/alpha"
    assert openrouter["model"] == "typesafe/jev-1.13"
    typesafe = probe.resolve_decision_probe_connection({
        "provider": "typesafe", "api_key": "k", "model": "jev-1.13.0",
        "api_base": "https://api.typesafe.ai/v1/",
    })
    assert typesafe["endpoint_path"] == "/systemone"
    assert typesafe["api_base"] == "https://api.typesafe.ai/v1"
    custom = probe.resolve_decision_probe_connection({
        "provider": "custom", "api_key": "k", "model": "jev-preview",
        "api_base": "https://jev.example.test/v1",
    })
    assert custom["endpoint_path"] == "/systemone"


def test_resolve_decision_connection_falls_back_to_saved_config_and_env_key(monkeypatch):
    _saved_config(
        monkeypatch,
        {
            "provider": "typesafe", "model": "jev-1.13.0",
            "api_base": "https://api.typesafe.ai/v1", "api_key_env": "TYPESAFE_API_KEY",
        },
        env_key="TYPESAFE_API_KEY", env_value="saved-env-key",
    )
    connection = probe.resolve_decision_probe_connection({})
    assert connection["provider"] == "typesafe"
    assert connection["model"] == "jev-1.13.0"
    assert connection["api_key"] == "saved-env-key"


def test_resolve_decision_connection_prefers_draft_key_and_validates(monkeypatch):
    _saved_config(monkeypatch, {}, env_key="TYPESAFE_API_KEY", env_value="saved-env-key")
    connection = probe.resolve_decision_probe_connection({"provider": "typesafe", "api_key": "draft-key"})
    assert connection["api_key"] == "draft-key"
    with pytest.raises(probe.DecisionProbeError) as info:
        probe.resolve_decision_probe_connection({"provider": "unknown", "api_key": "k"})
    assert info.value.code == "BAD_REQUEST"
    with pytest.raises(probe.DecisionProbeError) as info:
        probe.resolve_decision_probe_connection({"provider": "typesafe", "api_key": "k", "api_base": "http://x.test"})
    assert info.value.code == "BAD_REQUEST"
    with pytest.raises(probe.DecisionProbeError) as info:
        probe.resolve_decision_probe_connection({"provider": "openrouter"})
    assert info.value.code == "BAD_REQUEST"
    assert "api_key" in str(info.value)


def test_response_model_matches_provider_rules():
    assert probe.response_model_matches("openrouter", "typesafe/jev-1.13", "typesafe/jev-1.13")
    assert probe.response_model_matches("openrouter", "typesafe/jev-1.13", "typesafe/jev-1.13-20260101")
    assert probe.response_model_matches("openrouter", "~typesafe/jev-latest", "typesafe/jev-1.14")
    assert probe.response_model_matches("openrouter", "typesafe/jev-1.13.0", "typesafe/jev-1.13.0")
    assert not probe.response_model_matches("openrouter", "typesafe/jev-1.13.0", "typesafe/jev-1.13-20260101")
    assert not probe.response_model_matches("openrouter", "typesafe/jev-1.13", "typesafe/jev-1.14")
    assert not probe.response_model_matches("openrouter", "typesafe/jev-1.13", "see-1.13")
    assert probe.response_model_matches("typesafe", "jev-1.13.0", "jev-1.13.0")
    assert probe.response_model_matches("typesafe", "jev-latest", "jev-1.14.0")
    assert probe.response_model_matches("typesafe", "jev-preview", "jev-1.15.0-preview")
    assert not probe.response_model_matches("typesafe", "jev-1.13.0", "jev-1.14.0")
    assert not probe.response_model_matches("typesafe", "jev-1.13.0", "typesafe/jev-1.13.0")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,expected_path", [
    ("openrouter", "/decisions"),
    ("typesafe", "/systemone"),
])
async def test_probe_decision_connection_sends_minimal_typed_request(monkeypatch, provider, expected_path):
    _saved_config(monkeypatch, {})
    calls = _install_fake_client(monkeypatch)
    await probe.probe_decision_connection({
        "provider": provider, "api_key": "probe-key",
        "model": "typesafe/jev-1.13" if provider == "openrouter" else "jev-1.13.0",
    })
    client = calls[0]["client"]
    assert client.kwargs["endpoint_path"] == expected_path
    assert client.kwargs["api_key"] == "probe-key"
    assert client.kwargs["max_retries"] == 0
    assert calls[0]["questions"]["probe"]["type"] == "choice"
    assert calls[0]["model"] == client.kwargs["model_name"]
    assert client.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("cause,expected", [
    (_status_error(401), "authentication failed (HTTP 401)"),
    (_status_error(403), "authentication failed (HTTP 403)"),
    (_status_error(404), "the decision service returned HTTP 404"),
    (httpx.ConnectError("refused"), "could not reach the decision service"),
    (httpx.ReadTimeout("slow"), "the decision service timed out"),
    (json.JSONDecodeError("bad", "doc", 0), "the decision service returned an invalid response"),
])
async def test_probe_decision_connection_classifies_failures(monkeypatch, cause, expected):
    _saved_config(monkeypatch, {})
    _install_fake_client(monkeypatch, error=_wrapped(cause))
    with pytest.raises(probe.DecisionProbeError) as info:
        await probe.probe_decision_connection({"provider": "typesafe", "api_key": "k"})
    assert expected in str(info.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("cause,expected", [
    (_status_error(401), "authentication failed (HTTP 401)"),
    (httpx.ReadTimeout("slow"), "the decision service timed out"),
])
async def test_probe_decision_connection_classifies_unwrapped_failures(monkeypatch, cause, expected):
    _saved_config(monkeypatch, {})
    _install_fake_client(monkeypatch, error=cause)
    with pytest.raises(probe.DecisionProbeError) as info:
        await probe.probe_decision_connection({"provider": "typesafe", "api_key": "k"})
    assert expected in str(info.value)


@pytest.mark.asyncio
async def test_probe_decision_connection_redacts_api_key_from_fallback_messages(monkeypatch):
    _saved_config(monkeypatch, {})
    # A custom-provider key with no recognizable prefix: generic sensitive-value
    # masking leaves it untouched, so only the probe's own redaction hides it.
    api_key = "jev-custom-9f8e7d6c5b4a"
    _install_fake_client(
        monkeypatch, error=RuntimeError(f"upstream rejected the credential {api_key}"),
    )
    with pytest.raises(probe.DecisionProbeError) as info:
        await probe.probe_decision_connection({"provider": "typesafe", "api_key": api_key})
    assert api_key not in str(info.value)
    assert "***" in str(info.value)


@pytest.mark.asyncio
async def test_probe_decision_connection_rejects_mismatched_model(monkeypatch):
    _saved_config(monkeypatch, {})
    calls = _install_fake_client(monkeypatch)

    async def fake_system_one(self, state, questions, *, model=None):
        calls.append({"model": model})
        return SimpleNamespace(model="jev-9.9.9", answers={"probe": GOOD_ANSWER})

    monkeypatch.setattr(
        "openjiuwen.core.foundation.llm.system_one.JevSystemOneClient.system_one",
        fake_system_one,
    )
    with pytest.raises(probe.DecisionProbeError) as info:
        await probe.probe_decision_connection({"provider": "typesafe", "api_key": "k"})
    assert "returned model" in str(info.value)
    assert calls


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    {"type": "choice", "choice": "unknown", "confidence": 0.9, "probabilities": {"ok": 0.9, "other": 0.1}},
    {"type": "choice", "choice": "ok", "confidence": 0.9, "probabilities": {"ok": 0.2, "other": 0.2}},
    {"type": "noul", "noul": 0.9},
])
async def test_probe_decision_connection_rejects_invalid_answers(monkeypatch, answer):
    _saved_config(monkeypatch, {})
    _install_fake_client(monkeypatch, answer=answer)
    with pytest.raises(probe.DecisionProbeError) as info:
        await probe.probe_decision_connection({"provider": "typesafe", "api_key": "k"})
    assert "invalid choice answer" in str(info.value)


@pytest.mark.asyncio
async def test_decision_handler_reports_success_and_failure(monkeypatch):
    _saved_config(monkeypatch, {})
    _install_fake_client(monkeypatch)
    channel = _FakeChannel()
    await probe.config_validate_decision_handler(
        channel, "ws", "req-1", {"provider": "typesafe", "api_key": "k"},
    )
    assert channel.responses[0]["ok"] is True
    assert channel.responses[0]["payload"] == {"ok": True, "operation": "validate_decision"}

    _install_fake_client(monkeypatch, error=_wrapped(_status_error(401)))
    channel = _FakeChannel()
    await probe.config_validate_decision_handler(
        channel, "ws", "req-2", {"provider": "typesafe", "api_key": "k"},
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "LLM_ERROR"
    assert "authentication failed" in response["error"]


@pytest.mark.asyncio
async def test_validate_model_handler_dispatches_decision_probe(monkeypatch):
    calls = []

    async def fake_decision(channel, ws, req_id, params):
        calls.append(params)
        await channel.send_response(ws, req_id, ok=True, payload={"ok": True})

    monkeypatch.setattr(models_handlers, "config_validate_decision_handler", fake_decision)
    channel = _FakeChannel()
    await models_handlers.config_validate_model_handler(
        channel, "ws", "req-3", {"operation": probe.OPERATION_DECISION, "provider": "typesafe"},
    )
    assert calls == [{"operation": probe.OPERATION_DECISION, "provider": "typesafe"}]
    assert channel.responses[0]["ok"] is True
