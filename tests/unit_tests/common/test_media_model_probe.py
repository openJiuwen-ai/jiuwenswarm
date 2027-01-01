"""Tests for the vector (embedding) model connection probe.

The probe runs through ``config.validate_model`` with
``operation="validate_embed"`` (see
``jiuwenswarm.common.config_panel.media_model_probe``). Network access is
faked; payload generation, response judgement, saved-config fallback, and the
handler responses are covered directly.
"""

import json

import httpx
import pytest

from jiuwenswarm.common.config_panel import media_model_probe as probe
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


def _response(status, request, **kwargs):
    return httpx.Response(status, request=request, **kwargs)


def _request():
    return httpx.Request("POST", "https://probe.test/v1")


def test_normalize_embed_api_base_strips_suffix_and_slashes():
    assert probe.normalize_embed_api_base("https://e.test/v1") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/embeddings") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/Embeddings/") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/embedding") == "https://e.test/v1"
    assert probe.normalize_embed_api_base(" https://e.test/v1/ ") == "https://e.test/v1"


def test_build_embed_probe_request_matches_openai_shape():
    request = probe.build_embed_probe_request("https://e.test/v1/embeddings", "sk-test", "bge-m3")
    assert str(request.url) == "https://e.test/v1/embeddings"
    assert request.headers["authorization"] == "Bearer sk-test"
    assert request.headers["content-type"].startswith("application/json")
    assert json.loads(request.content) == {
        "model": "bge-m3",
        "input": ["hi"],
        "encoding_format": "float",
    }


def test_response_error_detail_reads_provider_message():
    request = _request()
    assert probe.response_error_detail(
        _response(401, request, json={"error": {"message": "Invalid API key"}}),
    ) == "HTTP 401: Invalid API key"
    assert probe.response_error_detail(_response(500, request, text="boom\nboom")) == "HTTP 500: boom boom"
    assert probe.response_error_detail(_response(404, request)) == "HTTP 404"
    truncated = probe.response_error_detail(_response(400, request, text="x" * 500))
    assert truncated.startswith("HTTP 400: ")
    assert truncated.endswith("…")
    assert len(truncated) <= 215


def test_check_embed_probe_response_requires_vector():
    request = _request()
    probe.check_embed_probe_response(_response(200, request, json={"data": [{"embedding": [0.1, 0.2]}]}))
    with pytest.raises(probe.MediaProbeError, match="no vector"):
        probe.check_embed_probe_response(_response(200, request, json={"data": [{"embedding": []}]}))
    with pytest.raises(probe.MediaProbeError, match="no data"):
        probe.check_embed_probe_response(_response(200, request, json={"data": []}))
    with pytest.raises(probe.MediaProbeError, match="not valid JSON"):
        probe.check_embed_probe_response(_response(200, request, text="not json"))
    with pytest.raises(probe.MediaProbeError, match="HTTP 500"):
        probe.check_embed_probe_response(_response(500, request, text="down"))


@pytest.mark.asyncio
async def test_media_handler_embed_probe_falls_back_to_saved_embed_config(monkeypatch):
    monkeypatch.setattr(probe, "get_config", lambda: {
        "embed": {
            "embed_base_url": "https://embed.test/v1/embeddings",
            "embed_api_key": "sk-embed-saved",
            "embed_model": "bge-m3",
        },
    })
    sent = {}

    def fake_send(request, *, timeout):
        sent["request"] = request
        return _response(200, request, json={"data": [{"embedding": [0.1, 0.2]}]})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(channel, "ws", "req-9", {}, probe.OPERATION_EMBED)
    assert channel.responses[0]["ok"] is True
    assert str(sent["request"].url) == "https://embed.test/v1/embeddings"
    assert sent["request"].headers["authorization"] == "Bearer sk-embed-saved"
    assert json.loads(sent["request"].content)["model"] == "bge-m3"


@pytest.mark.asyncio
async def test_media_handler_embed_probe_prefers_draft_fields(monkeypatch):
    monkeypatch.setattr(probe, "get_config", lambda: {
        "embed": {
            "embed_base_url": "https://saved.test/v1",
            "embed_api_key": "saved-key",
            "embed_model": "saved-model",
        },
    })
    sent = {}

    def fake_send(request, *, timeout):
        sent["request"] = request
        return _response(200, request, json={"data": [{"embedding": [0.1]}]})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-10",
        {"api_base": "https://draft.test/v1", "api_key": "draft-key", "model": "draft-model"},
        probe.OPERATION_EMBED,
    )
    assert channel.responses[0]["ok"] is True
    assert str(sent["request"].url) == "https://draft.test/v1/embeddings"
    assert sent["request"].headers["authorization"] == "Bearer draft-key"
    assert json.loads(sent["request"].content)["model"] == "draft-model"


@pytest.mark.asyncio
async def test_media_handler_embed_probe_requires_connection(monkeypatch):
    monkeypatch.setattr(probe, "get_config", lambda: {})
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(channel, "ws", "req-11", {}, probe.OPERATION_EMBED)
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"
    assert "vector model" in response["error"]


@pytest.mark.asyncio
async def test_media_handler_embed_probe_rejects_missing_vector(monkeypatch):
    def fake_send(request, *, timeout):
        return _response(200, request, json={"data": []})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-12",
        {"api_base": "https://embed.test/v1", "api_key": "k", "model": "bge-m3"},
        probe.OPERATION_EMBED,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert "no data" in response["error"]


@pytest.mark.asyncio
async def test_media_handler_hides_unexpected_internal_errors(monkeypatch):
    async def boom(params):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(probe, "_probe_embed", boom)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-13",
        {"api_base": "https://embed.test/v1", "api_key": "k", "model": "bge-m3"},
        probe.OPERATION_EMBED,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "INTERNAL_ERROR"
    assert "internal-secret-detail" not in response["error"]


@pytest.mark.asyncio
async def test_validate_model_handler_dispatches_media_probe_operations(monkeypatch):
    calls = []

    async def fake_media(channel, ws, req_id, params, operation):
        calls.append((params, operation))
        await channel.send_response(ws, req_id, ok=True, payload={"ok": True})

    monkeypatch.setattr(models_handlers, "config_validate_media_model_handler", fake_media)
    channel = _FakeChannel()
    await models_handlers.config_validate_model_handler(
        channel, "ws", "req-14", {"operation": probe.OPERATION_EMBED},
    )
    assert calls == [({"operation": probe.OPERATION_EMBED}, probe.OPERATION_EMBED)]
    assert channel.responses[0]["ok"] is True
