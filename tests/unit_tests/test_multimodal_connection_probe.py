# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Tests for the multimodal connectivity probe (multimodal.models.test_connection).

The probe verifies reachability and API key validity only: it never runs model
inference and never sends media content. HTTP and realtime transport calls are
faked; payloads and response classification are asserted directly.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import websockets.exceptions

from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.common.realtime_model_defaults import REALTIME_FIELD_DEFAULTS
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.video_duplex.backend import realtime_gateway
from jiuwenswarm.server.runtime import multimodal_connection_probe as probe
from jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter import (
    MultimodalConfigAdapter,
)

UNDERSTANDING = {
    "provider": "OpenAI",
    "protocol": "openai",
    "api_base": "https://vision.test/compatible-mode/v1",
    "api_key": "sk-test",
    "model_name": "qwen-vl",
}


def _qwen_connection():
    return {
        "provider": "qwen_omni",
        "protocol": "realtime",
        "api_base": "wss://example.test/realtime",
        "api_key": "test-key",
        "model_name": "qwen-omni",
        "voice": "Cherry",
    }


def _http_status(monkeypatch, status):
    calls = []

    def fake_get(url, *, headers, timeout, follow_redirects):
        calls.append({"url": url, "headers": headers, "timeout": timeout, "follow_redirects": follow_redirects})
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(probe.httpx, "get", fake_get)
    return calls


def _http_error(monkeypatch, exc):
    def fake_get(url, **kwargs):
        raise exc

    monkeypatch.setattr(probe.httpx, "get", fake_get)


class _AsyncSocket:
    def __init__(self, events):
        self.events = list(events)
        self.sent = []
        self.recv = AsyncMock(side_effect=self._next)

    async def _next(self):
        item = self.events.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def send(self, data):
        self.sent.append(json.loads(data))


class _AsyncContext:
    def __init__(self, value):
        self.value = value
        self.closed = False

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *args):
        self.closed = True


def _fake_connect(monkeypatch, *, events=None, error=None):
    calls = []

    def connect(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        if error is not None:
            raise error
        return _AsyncContext(_AsyncSocket(events or []))

    monkeypatch.setattr(realtime_gateway.websockets, "connect", connect)
    return calls


# --------------------------------------------------------------------------- #
# parameter validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("purpose,connection", [
    ("unknown", UNDERSTANDING),
    ("understanding", "not-a-dict"),
    ("understanding", {**UNDERSTANDING, "api_key": ""}),
    ("understanding", {**UNDERSTANDING, "model_name": " "}),
    ("understanding", {**UNDERSTANDING, "api_base": "ftp://vision.test"}),
    ("understanding", {**UNDERSTANDING, "api_base": "https://"}),
    ("generation", {
        "provider": "OpenAI", "protocol": "modelark", "api_base": "https://ark.test/api/v3",
        "api_key": "", "model_name": "m",
    }),
    ("realtime", {"provider": "other", "api_base": "wss://x.test", "api_key": "k", "model_name": "m"}),
    ("realtime", {"provider": "qwen_omni", "api_base": "https://x.test", "api_key": "k", "model_name": "m"}),
    ("realtime", {"provider": "qwen_omni", "api_base": "wss://user:pw@x.test", "api_key": "k", "model_name": "m"}),
    ("realtime", {"provider": "qwen_omni", "api_base": "wss://[bad", "api_key": "k", "model_name": "m"}),
    ("realtime", {"provider": "qwen_omni", "api_base": "wss://x.test", "api_key": "", "model_name": "m"}),
    ("realtime", {"provider": "qwen_omni", "api_base": "wss://x.test", "api_key": "k", "model_name": ""}),
])
async def test_probe_rejects_invalid_params(purpose, connection):
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection(purpose, connection)
    assert info.value.code == "MM_VALIDATION_FAILED"


async def test_probe_accepts_generation_vllm_omni_without_credentials(monkeypatch):
    calls = _http_status(monkeypatch, 200)
    await probe.probe_multimodal_connection("generation", {
        "provider": "OpenAI", "protocol": "vllm-omni", "api_base": "https://vllm.test/v1",
        "api_key": "", "model_name": "",
    })
    assert calls[0]["url"] == "https://vllm.test/v1/models"
    assert "Authorization" not in calls[0]["headers"]


# --------------------------------------------------------------------------- #
# HTTP probe (understanding / generation)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("status,expected", [
    (200, None),
    (204, None),
    (401, "MM_TEST_AUTH_FAILED"),
    (403, "MM_TEST_AUTH_FAILED"),
    (404, "MM_TEST_UNSUPPORTED"),
    (500, "MM_TEST_UNSUPPORTED"),
    (302, "MM_TEST_UNSUPPORTED"),
])
async def test_http_probe_classifies_status_codes(monkeypatch, status, expected):
    calls = _http_status(monkeypatch, status)
    if expected is None:
        await probe.probe_multimodal_connection("understanding", UNDERSTANDING)
    else:
        with pytest.raises(MultimodalError) as info:
            await probe.probe_multimodal_connection("understanding", UNDERSTANDING)
        assert info.value.code == expected
    assert calls[0]["url"] == "https://vision.test/compatible-mode/v1/models"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-test"
    assert calls[0]["follow_redirects"] is False
    assert calls[0]["timeout"] > 0


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), OSError("dns")])
async def test_http_probe_transport_errors_are_unreachable(monkeypatch, exc):
    _http_error(monkeypatch, exc)
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("understanding", UNDERSTANDING)
    assert info.value.code == "MM_TEST_UNREACHABLE"


async def test_http_probe_uses_anthropic_list_endpoint(monkeypatch):
    calls = _http_status(monkeypatch, 200)
    await probe.probe_multimodal_connection("generation", {
        "provider": "Anthropic", "protocol": "anthropic",
        "api_base": "https://anthropic.test", "api_key": "k", "model_name": "claude",
    })
    assert calls[0]["url"] == "https://anthropic.test/v1/models"
    assert calls[0]["headers"]["x-api-key"] == "k"


async def test_probe_resolves_credential_reference_before_request(monkeypatch):
    calls = []

    async def fake_resolve(api_key, *, api_base, model, params):
        calls.append((api_key, api_base, model, params))
        return "resolved-key"

    monkeypatch.setattr(
        "jiuwenswarm.common.config_panel.models_handlers.resolve_validate_api_key", fake_resolve,
    )
    http_calls = _http_status(monkeypatch, 200)
    connection = {**UNDERSTANDING, "api_key": "sg://vault/record-1"}
    await probe.probe_multimodal_connection("understanding", connection)
    assert calls[0][0] == "sg://vault/record-1"
    assert http_calls[0]["headers"]["Authorization"] == "Bearer resolved-key"


async def test_probe_rejects_unresolved_credential_reference(monkeypatch):
    async def fake_resolve(api_key, *, api_base, model, params):
        return ""

    monkeypatch.setattr(
        "jiuwenswarm.common.config_panel.models_handlers.resolve_validate_api_key", fake_resolve,
    )
    http_calls = _http_status(monkeypatch, 200)
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("understanding", {**UNDERSTANDING, "api_key": "exec:missing"})
    assert info.value.code == "MM_TEST_AUTH_FAILED"
    assert http_calls == []


def test_plain_api_key_skips_reference_resolution(monkeypatch):
    from jiuwenswarm.server.runtime import multimodal_connection_probe as module

    async def fail_resolve(*args, **kwargs):
        raise AssertionError("plain keys must not go through reference resolution")

    monkeypatch.setattr(
        "jiuwenswarm.common.config_panel.models_handlers.resolve_validate_api_key", fail_resolve,
    )
    assert asyncio.run(module._resolve_probe_api_key(
        "sk-plain", api_base="https://x.test", model_name="m", params={},
    )) == "sk-plain"


# --------------------------------------------------------------------------- #
# realtime probe
# --------------------------------------------------------------------------- #


def test_build_realtime_probe_connection_qwen_sets_model_query_and_bearer():
    connection = realtime_gateway.build_realtime_probe_connection({
        "provider": "qwen_omni", "api_base": "wss://dashscope.test/realtime?foo=1",
        "api_key": "k", "model_name": "qwen-omni-realtime", "voice": "Cherry",
    })
    assert connection["url"] == "wss://dashscope.test/realtime?foo=1&model=qwen-omni-realtime"
    assert connection["headers"] == {"Authorization": "Bearer k"}
    assert connection["initialize"] == {
        "type": "session.update",
        "session": {"modalities": ["audio", "text"], "voice": "Cherry"},
    }
    assert connection["ready_event"] == "session.updated"


def test_build_realtime_probe_connection_doubao_uses_api_key_header_and_default_voice():
    connection = realtime_gateway.build_realtime_probe_connection({
        "provider": "doubao", "api_base": "wss://doubao.test/realtime",
        "api_key": "k", "model_name": "1.2.6.1",
    })
    assert connection["url"] == "wss://doubao.test/realtime"
    assert connection["headers"] == {"X-Api-Key": "k"}
    assert connection["initialize"]["type"] == "session.create"
    session = connection["initialize"]["session"]
    assert session["model"] == "1.2.6.1"
    assert session["audio"]["output"]["voice"] == REALTIME_FIELD_DEFAULTS["doubao_voice"]
    assert connection["ready_event"] == "session.created"


def test_build_realtime_probe_connection_rejects_unknown_provider():
    with pytest.raises(ValueError, match="Unknown realtime provider"):
        realtime_gateway.build_realtime_probe_connection({"provider": "unknown", "api_base": "wss://x.test"})


async def test_realtime_probe_qwen_success(monkeypatch):
    calls = _fake_connect(monkeypatch, events=['{"type":"session.updated"}'])
    await probe.probe_multimodal_connection("realtime", _qwen_connection())
    assert calls[0]["url"] == "wss://example.test/realtime?model=qwen-omni"
    assert calls[0]["kwargs"]["additional_headers"] == {"Authorization": "Bearer test-key"}


async def test_realtime_probe_doubao_success(monkeypatch):
    calls = _fake_connect(monkeypatch, events=['{"type":"session.created"}'])
    await probe.probe_multimodal_connection("realtime", {
        "provider": "doubao", "protocol": "realtime", "api_base": "wss://doubao.test/realtime",
        "api_key": "test-key", "model_name": "1.2.6.1", "voice": "zh_female",
    })
    assert calls[0]["kwargs"]["additional_headers"] == {"X-Api-Key": "test-key"}


@pytest.mark.parametrize("event", [
    '{"type":"error","error":{"message":"invalid key"}}',
    '{"code":"AccessDenied.InvalidKey","message":"denied test-key"}',
])
async def test_realtime_probe_provider_rejection_is_auth_failed(monkeypatch, event):
    _fake_connect(monkeypatch, events=[event])
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("realtime", _qwen_connection())
    assert info.value.code == "MM_TEST_AUTH_FAILED"
    assert "test-key" not in json.dumps(info.value.payload)


async def test_realtime_probe_connect_error_is_unreachable(monkeypatch):
    _fake_connect(monkeypatch, error=ConnectionRefusedError("refused"))
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("realtime", _qwen_connection())
    assert info.value.code == "MM_TEST_UNREACHABLE"


@pytest.mark.parametrize("status,expected", [
    (401, "MM_TEST_AUTH_FAILED"),
    (403, "MM_TEST_AUTH_FAILED"),
    (404, "MM_TEST_UNSUPPORTED"),
])
async def test_realtime_probe_handshake_status_classification(monkeypatch, status, expected):
    _fake_connect(monkeypatch, error=websockets.exceptions.InvalidStatus(SimpleNamespace(status_code=status)))
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("realtime", _qwen_connection())
    assert info.value.code == expected


async def test_realtime_probe_timeout_is_unreachable(monkeypatch):
    monkeypatch.setattr(probe, "PROBE_TIMEOUT_SECONDS", 0.05)

    class _HangingSocket:
        async def send(self, data):
            pass

        async def recv(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(
        realtime_gateway.websockets, "connect", lambda *args, **kwargs: _AsyncContext(_HangingSocket()),
    )
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("realtime", _qwen_connection())
    assert info.value.code == "MM_TEST_UNREACHABLE"


async def test_realtime_probe_vllm_omni_accepts_draft_without_key(monkeypatch):
    captured = {}

    async def fake_check(config):
        captured["config"] = config

    monkeypatch.setattr(
        "jiuwenswarm.extensions.video_duplex.backend.duplex_session_bridge.check_connection_for",
        fake_check,
    )
    await probe.probe_multimodal_connection("realtime", {
        "provider": "vllm_omni_ws", "protocol": "realtime",
        "api_base": "wss://vllm.test/v1/duplex", "api_key": "", "model_name": "omni", "voice": "",
    })
    config = captured["config"]
    assert (config.url, config.model, config.api_key) == ("wss://vllm.test/v1/duplex", "omni", "")


async def test_realtime_probe_vllm_omni_rejection_is_auth_failed(monkeypatch):
    async def fake_check(config):
        raise ValueError("The provider rejected the session: AccessDenied: bad key")

    monkeypatch.setattr(
        "jiuwenswarm.extensions.video_duplex.backend.duplex_session_bridge.check_connection_for",
        fake_check,
    )
    with pytest.raises(MultimodalError) as info:
        await probe.probe_multimodal_connection("realtime", {
            "provider": "vllm_omni_ws", "protocol": "realtime",
            "api_base": "wss://vllm.test/v1/duplex", "api_key": "k", "model_name": "omni", "voice": "",
        })
    assert info.value.code == "MM_TEST_AUTH_FAILED"


# --------------------------------------------------------------------------- #
# adapter RPC branch
# --------------------------------------------------------------------------- #


def test_adapter_registers_test_connection_method():
    assert ReqMethod.MULTIMODAL_MODELS_TEST_CONNECTION.value == "multimodal.models.test_connection"
    assert ReqMethod.MULTIMODAL_MODELS_TEST_CONNECTION.value in MultimodalConfigAdapter.methods


async def test_adapter_test_connection_returns_connected_without_touching_store(monkeypatch):
    calls = []

    async def fake_probe(purpose, connection):
        calls.append((purpose, connection))

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter.probe_multimodal_connection",
        fake_probe,
    )
    adapter = MultimodalConfigAdapter()
    response = await adapter.handle(AgentRequest(
        request_id="probe-ok", channel_id="web",
        req_method=ReqMethod.MULTIMODAL_MODELS_TEST_CONNECTION,
        params={"purpose": "understanding", "connection": UNDERSTANDING},
    ))
    assert response.ok is True
    assert response.payload == {"connected": True}
    assert calls == [("understanding", UNDERSTANDING)]


async def test_adapter_test_connection_maps_probe_error_payload(monkeypatch):
    async def fake_probe(purpose, connection):
        raise MultimodalError("MM_TEST_UNREACHABLE")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter.probe_multimodal_connection",
        fake_probe,
    )
    adapter = MultimodalConfigAdapter()
    response = await adapter.handle(AgentRequest(
        request_id="probe-fail", channel_id="web",
        req_method=ReqMethod.MULTIMODAL_MODELS_TEST_CONNECTION,
        params={"purpose": "understanding", "connection": UNDERSTANDING},
    ))
    assert response.ok is False
    assert response.payload == {
        "code": "MM_TEST_UNREACHABLE",
        "message_key": "settingsPanel.multimodal.errors.MM_TEST_UNREACHABLE",
    }


@pytest.mark.parametrize("params", [
    {},
    {"purpose": "understanding"},
    {"purpose": "understanding", "connection": "not-a-dict"},
])
async def test_adapter_test_connection_rejects_malformed_params(monkeypatch, params):
    async def fail_probe(purpose, connection):
        raise AssertionError("probe must not run for malformed params")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.multimodal_config_adapter.probe_multimodal_connection",
        fail_probe,
    )
    adapter = MultimodalConfigAdapter()
    response = await adapter.handle(AgentRequest(
        request_id="probe-bad", channel_id="web",
        req_method=ReqMethod.MULTIMODAL_MODELS_TEST_CONNECTION, params=params,
    ))
    assert response.ok is False
    assert response.payload["code"] == "MM_VALIDATION_FAILED"
