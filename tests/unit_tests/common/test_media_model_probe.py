"""Tests for the vision/audio/embedding connection probes.

These probes run through ``config.validate_model`` with the ``validate_vision``
/ ``validate_audio`` / ``validate_embed`` operations (see
``jiuwenswarm.common.config_panel.media_model_probe``). Network access and the
chat probe are faked; payload generation, response judgement, connection
resolution, and the handler responses are covered as pure behaviour.
"""

import base64
import io
import json
import struct
import wave
import zlib
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.common.config_panel import media_model_probe as probe
from jiuwenswarm.common.config_panel import models_handlers
from jiuwenswarm.common.multimodal_models import MultimodalError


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


# --------------------------------------------------------------------------- #
# payload generation
# --------------------------------------------------------------------------- #


def test_build_solid_png_is_valid_rgba_png():
    png = probe.build_solid_png()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (probe.VISION_PROBE_SIZE, probe.VISION_PROBE_SIZE)
    assert png[-8:-4] == b"IEND"
    # Every chunk carries a valid CRC.
    offset = 8
    while offset < len(png):
        length = struct.unpack(">I", png[offset:offset + 4])[0]
        tag = png[offset + 4:offset + 8]
        data = png[offset + 8:offset + 8 + length]
        crc = struct.unpack(">I", png[offset + 8 + length:offset + 12 + length])[0]
        assert crc == zlib.crc32(tag + data) & 0xFFFFFFFF
        if tag == b"IDAT":
            raw = zlib.decompress(data)
            assert len(raw) == probe.VISION_PROBE_SIZE * (1 + probe.VISION_PROBE_SIZE * 4)
        offset += 12 + length


def test_build_vision_probe_messages_embeds_png_data_url():
    messages = probe.build_vision_probe_messages()
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    text_block, image_block = messages[0]["content"]
    assert text_block == {"type": "text", "text": probe.VISION_PROBE_PROMPT}
    assert image_block["type"] == "image_url"
    url = image_block["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == probe.build_solid_png()


def test_vision_probe_matches_requires_color_name():
    assert probe.vision_probe_matches("Red")
    assert probe.vision_probe_matches("The image is red.")
    assert probe.vision_probe_matches("红色")
    assert not probe.vision_probe_matches("I cannot see any image")
    assert not probe.vision_probe_matches("")
    assert not probe.vision_probe_matches(None)


def test_build_beep_wav_is_readable_pcm():
    data = probe.build_beep_wav()
    assert data[:4] == b"RIFF"
    with wave.open(io.BytesIO(data), "rb") as reader:
        assert reader.getnchannels() == 1
        assert reader.getsampwidth() == 2
        assert reader.getframerate() == 8000
        assert reader.getnframes() == 1600


def test_uses_transcription_endpoint_matches_core_runtime_set():
    assert probe.uses_transcription_endpoint("whisper-1")
    assert probe.uses_transcription_endpoint("GPT-4o-Transcribe")
    assert probe.uses_transcription_endpoint("FunaudioLLM/SenseVoiceSmall")
    assert not probe.uses_transcription_endpoint("qwen-omni-turbo")
    assert not probe.uses_transcription_endpoint("")


def test_normalize_embed_api_base_strips_suffix_and_slashes():
    assert probe.normalize_embed_api_base("https://e.test/v1") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/embeddings") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/Embeddings/") == "https://e.test/v1"
    assert probe.normalize_embed_api_base("https://e.test/v1/embedding") == "https://e.test/v1"
    assert probe.normalize_embed_api_base(" https://e.test/v1/ ") == "https://e.test/v1"


# --------------------------------------------------------------------------- #
# request builders
# --------------------------------------------------------------------------- #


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


def test_build_audio_transcription_request_is_multipart_wav_upload():
    request = probe.build_audio_transcription_request("https://a.test/v1/", "k", "whisper-1")
    assert str(request.url) == "https://a.test/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer k"
    body = request.read()
    assert b'name="model"' in body
    assert b"whisper-1" in body
    assert b'filename="probe.wav"' in body
    assert b"RIFF" in body


def test_build_audio_chat_request_carries_input_audio_wav():
    request = probe.build_audio_chat_request("https://a.test/v1", "k", "qwen-omni-turbo")
    assert str(request.url) == "https://a.test/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == "qwen-omni-turbo"
    assert body["max_tokens"] == 16
    audio_block = body["messages"][1]["content"][1]
    assert audio_block["type"] == "input_audio"
    assert audio_block["input_audio"]["format"] == "wav"
    assert base64.b64decode(audio_block["input_audio"]["data"]) == probe.build_beep_wav()


# --------------------------------------------------------------------------- #
# response judgement
# --------------------------------------------------------------------------- #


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


def test_check_audio_probe_response_accepts_empty_transcript_for_tones():
    request = _request()
    # A tone has no speech, so the transcription endpoint returns no text.
    probe.check_audio_probe_response(_response(200, request, json={"text": ""}), model="whisper-1")


def test_check_audio_probe_response_requires_choices_for_chat_models():
    request = _request()
    probe.check_audio_probe_response(
        _response(200, request, json={"choices": [{"message": {"content": "beep"}}]}),
        model="qwen-omni-turbo",
    )
    with pytest.raises(probe.MediaProbeError, match="no choices"):
        probe.check_audio_probe_response(_response(200, request, json={"choices": []}), model="qwen-omni-turbo")
    with pytest.raises(probe.MediaProbeError, match="HTTP 401"):
        probe.check_audio_probe_response(
            _response(401, request, json={"error": {"message": "bad key"}}), model="qwen-omni-turbo",
        )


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


# --------------------------------------------------------------------------- #
# connection resolution
# --------------------------------------------------------------------------- #


def test_resolve_probe_connection_uses_draft_fields():
    connection = probe.resolve_probe_connection({
        "api_base": " https://v.test/v1 ",
        "api_key": "k",
        "model": "qwen-vl",
        "model_provider": "OpenAI",
        "endpoint_profile": "dashscope",
        "vendor_key": "vk",
    })
    assert connection == {
        "api_base": "https://v.test/v1",
        "api_key": "k",
        "model": "qwen-vl",
        "provider": "OpenAI",
        "endpoint_profile": "dashscope",
        "vendor_key": "vk",
    }


def _stored_model(**connection_overrides):
    connection = {
        "api_base": "https://saved.test/v1",
        "api_key": "saved-key",
        "model_name": "saved-vl",
        "provider": "OpenAI",
        "endpoint_profile": "",
        "vendor_key": "",
    }
    connection.update(connection_overrides)
    return {"model": {"connection": connection}, "references": []}


def test_resolve_probe_connection_loads_stored_model_and_keeps_saved_key(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.common.multimodal_store.MultimodalStore.read",
        lambda self, model_id=None: _stored_model(),
    )
    connection = probe.resolve_probe_connection({
        "model_id": "mm_8d1a0f8e-5f6b-4c1d-9c0e-1d2f3a4b5c6d",
        "api_base": "https://draft.test/v1",
        "api_key": "",
        "model": "draft-vl",
    })
    assert connection["api_base"] == "https://draft.test/v1"
    assert connection["api_key"] == "saved-key"
    assert connection["model"] == "draft-vl"
    assert connection["provider"] == "OpenAI"


def test_resolve_probe_connection_maps_missing_model_to_bad_request(monkeypatch):
    def _raise(self, model_id=None):
        raise MultimodalError("MM_MODEL_NOT_FOUND", {"model_id": model_id})

    monkeypatch.setattr("jiuwenswarm.common.multimodal_store.MultimodalStore.read", _raise)
    with pytest.raises(probe.MediaProbeError) as excinfo:
        probe.resolve_probe_connection({"model_id": "mm_8d1a0f8e-5f6b-4c1d-9c0e-1d2f3a4b5c6d"})
    assert excinfo.value.code == "BAD_REQUEST"
    assert "does not exist" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# handler flow
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_media_handler_vision_probe_passes_on_color_match(monkeypatch):
    captured = {}

    async def fake_probe(model, *, token_limits, messages=None, require_content=False, **kwargs):
        captured["messages"] = messages
        captured["token_limits"] = token_limits
        captured["require_content"] = require_content
        return SimpleNamespace(content="Red")

    monkeypatch.setattr("jiuwenswarm.common.model_config_validation.probe_model_connection", fake_probe)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-1",
        {
            "api_base": "https://vision.test/v1",
            "api_key": "sk-vision-secret",
            "model": "qwen-vl",
            "model_provider": "OpenAI",
        },
        probe.OPERATION_VISION,
    )
    assert channel.responses == [{
        "ws": "ws",
        "req_id": "req-1",
        "ok": True,
        "error": None,
        "code": None,
        "payload": {"ok": True, "operation": "validate_vision"},
    }]
    assert captured["messages"][0]["content"][1]["type"] == "image_url"
    assert captured["token_limits"] == probe.VISION_PROBE_TOKEN_LIMITS
    assert captured["require_content"] is True


@pytest.mark.asyncio
async def test_media_handler_vision_probe_reports_reasoning_only_model(monkeypatch):
    async def fake_probe(model, **kwargs):
        del model, kwargs
        raise ValueError("Empty response from model")

    monkeypatch.setattr("jiuwenswarm.common.model_config_validation.probe_model_connection", fake_probe)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-16",
        {"api_base": "https://vision.test/v1", "api_key": "k", "model": "reasoner", "model_provider": "OpenAI"},
        probe.OPERATION_VISION,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "LLM_ERROR"
    assert "no visible answer" in response["error"]


@pytest.mark.asyncio
async def test_media_handler_vision_probe_fails_when_model_ignores_image(monkeypatch):
    async def fake_probe(model, *, messages=None, **kwargs):
        del model, messages, kwargs
        return SimpleNamespace(content="I cannot see any image")

    monkeypatch.setattr("jiuwenswarm.common.model_config_validation.probe_model_connection", fake_probe)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-2",
        {"api_base": "https://vision.test/v1", "api_key": "k", "model": "text-only", "model_provider": "OpenAI"},
        probe.OPERATION_VISION,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "LLM_ERROR"
    assert "image input" in response["error"]


@pytest.mark.asyncio
async def test_media_handler_vision_probe_redacts_key_from_probe_error(monkeypatch):
    async def fake_probe(model, **kwargs):
        del model, kwargs
        raise RuntimeError("[181001] 401 Unauthorized: Invalid API key provided: sk-leak-secret")

    monkeypatch.setattr("jiuwenswarm.common.model_config_validation.probe_model_connection", fake_probe)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-3",
        {"api_base": "https://vision.test/v1", "api_key": "sk-leak-secret", "model": "qwen-vl", "model_provider": "OpenAI"},
        probe.OPERATION_VISION,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert "sk-leak-secret" not in response["error"]


@pytest.mark.asyncio
async def test_media_handler_requires_connection_fields():
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(channel, "ws", "req-4", {}, probe.OPERATION_VISION)
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"
    assert "api_base, model, and api_key are required" in response["error"]


@pytest.mark.asyncio
async def test_media_handler_audio_transcription_probe_accepts_empty_transcript(monkeypatch):
    sent = {}

    def fake_send(request, *, verify, timeout):
        sent["request"] = request
        sent["verify"] = verify
        sent["timeout"] = timeout
        return _response(200, request, json={"text": ""})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-5",
        {"api_base": "https://audio.test/v1", "api_key": "k", "model": "whisper-1"},
        probe.OPERATION_AUDIO,
    )
    assert channel.responses[0]["ok"] is True
    assert str(sent["request"].url) == "https://audio.test/v1/audio/transcriptions"
    assert sent["verify"] is True


@pytest.mark.asyncio
async def test_media_handler_audio_chat_probe_requires_choices(monkeypatch):
    sent = {}

    def fake_send(request, *, verify, timeout):
        sent["request"] = request
        return _response(200, request, json={"choices": [{"message": {"content": "tone"}}]})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-6",
        {"api_base": "https://audio.test/v1", "api_key": "k", "model": "qwen-omni-turbo"},
        probe.OPERATION_AUDIO,
    )
    assert channel.responses[0]["ok"] is True
    assert str(sent["request"].url) == "https://audio.test/v1/chat/completions"


@pytest.mark.asyncio
async def test_media_handler_audio_probe_reports_http_error_without_key(monkeypatch):
    def fake_send(request, *, verify, timeout):
        return _response(
            401, request,
            json={"error": {"message": "Incorrect API key provided: sk-audio-secret"}},
        )

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-7",
        {"api_base": "https://audio.test/v1", "api_key": "sk-audio-secret", "model": "qwen-omni-turbo"},
        probe.OPERATION_AUDIO,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "LLM_ERROR"
    assert "sk-audio-secret" not in response["error"]


@pytest.mark.asyncio
async def test_media_handler_audio_probe_reports_transport_error(monkeypatch):
    def fake_send(request, *, verify, timeout):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-8",
        {"api_base": "https://audio.test/v1", "api_key": "k", "model": "qwen-omni-turbo"},
        probe.OPERATION_AUDIO,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert response["code"] == "LLM_ERROR"
    assert response["error"]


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

    def fake_send(request, *, verify, timeout):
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

    def fake_send(request, *, verify, timeout):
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
    def fake_send(request, *, verify, timeout):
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
    def fake_send(request, *, verify, timeout):
        raise KeyError("internal-secret-detail")

    monkeypatch.setattr(probe, "send_probe_request", fake_send)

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


# --------------------------------------------------------------------------- #
# dispatch from config.validate_model
# --------------------------------------------------------------------------- #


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


@pytest.mark.asyncio
async def test_media_handler_vision_probe_passes_stored_endpoint_profile(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.common.multimodal_store.MultimodalStore.read",
        lambda self, model_id=None: _stored_model(endpoint_profile="dashscope"),
    )
    captured = {}

    async def fake_probe(model, *, messages=None, **kwargs):
        del messages, kwargs
        captured["endpoint_profile"] = model.model_client_config.endpoint_profile
        return SimpleNamespace(content="Red")

    monkeypatch.setattr("jiuwenswarm.common.model_config_validation.probe_model_connection", fake_probe)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-15",
        {"model_id": "mm_8d1a0f8e-5f6b-4c1d-9c0e-1d2f3a4b5c6d"},
        probe.OPERATION_VISION,
    )
    assert channel.responses[0]["ok"] is True
    assert captured["endpoint_profile"] == "dashscope"


def test_build_audio_chat_request_can_send_data_url_audio():
    request = probe.build_audio_chat_request("https://a.test/v1", "k", "qwen3.8-omni-flash", data_url=True)
    body = json.loads(request.content)
    data = body["messages"][1]["content"][1]["input_audio"]["data"]
    assert data.startswith("data:audio/wav;base64,")
    assert base64.b64decode(data.split(",", 1)[1]) == probe.build_beep_wav()


@pytest.mark.asyncio
async def test_media_handler_audio_chat_probe_retries_with_data_url_on_400(monkeypatch):
    sent = []

    def fake_send(request, *, verify, timeout):
        sent.append(request)
        if len(sent) == 1:
            return _response(400, request, json={"error": {"message": "The provided URL does not appear to be valid."}})
        return _response(200, request, json={"choices": [{"message": {"content": "tone"}}]})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-17",
        {"api_base": "https://audio.test/v1", "api_key": "k", "model": "qwen3.8-omni-flash"},
        probe.OPERATION_AUDIO,
    )
    assert channel.responses[0]["ok"] is True
    assert len(sent) == 2
    first = json.loads(sent[0].content)["messages"][1]["content"][1]["input_audio"]["data"]
    second = json.loads(sent[1].content)["messages"][1]["content"][1]["input_audio"]["data"]
    assert not first.startswith("data:")
    assert second.startswith("data:audio/wav;base64,")


@pytest.mark.asyncio
async def test_media_handler_audio_chat_probe_reports_error_when_both_encodings_fail(monkeypatch):
    sent = []

    def fake_send(request, *, verify, timeout):
        sent.append(request)
        return _response(400, request, json={"error": {"message": "still rejected"}})

    monkeypatch.setattr(probe, "send_probe_request", fake_send)
    channel = _FakeChannel()
    await probe.config_validate_media_model_handler(
        channel, "ws", "req-18",
        {"api_base": "https://audio.test/v1", "api_key": "k", "model": "qwen3.8-omni-flash"},
        probe.OPERATION_AUDIO,
    )
    response = channel.responses[0]
    assert response["ok"] is False
    assert len(sent) == 2
    assert "HTTP 400" in response["error"]
