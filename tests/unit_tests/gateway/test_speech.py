# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Chat speech must remain available without loading the duplex plugin."""

import base64
import io
import json
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import openai
import pytest
import websockets

from jiuwenswarm.common import speech, voice_matching
from jiuwenswarm.common.asr_client import AsrError
from jiuwenswarm.extensions.speech.extension import register_extensions
from jiuwenswarm.gateway.channel_manager.web.speech_handlers import (
    create_voice_handlers,
)


@pytest.mark.asyncio
async def test_speech_extension_registers_and_synthesizes_without_duplex(monkeypatch):
    monkeypatch.setenv("VIDEO_DUPLEX_ENABLED", "false")
    registry = SimpleNamespace(register_application_plugin=Mock())
    extension, = await register_extensions(registry)
    methods = {}
    channel = SimpleNamespace(
        register_method=lambda name, handler, **kwargs: methods.setdefault(name, handler),
        send_response=AsyncMock(),
    )
    extension.bind_web_channel(channel, None)
    assert set(methods) == {
        "tts.synthesize",
        "tts.voice_catalog.get",
        "tts.voice_catalog.upload",
        "video.transcribe",
    }
    synthesize = AsyncMock(return_value=(b"audio", "audio/mpeg", "test-model"))
    monkeypatch.setattr(speech, "synthesize_speech", synthesize)
    await methods["tts.synthesize"](None, "speech-test", {"text": "hello"}, "session")
    synthesize.assert_awaited_once_with("hello")
    assert channel.send_response.call_args.kwargs["payload"]["audio_base64"] == base64.b64encode(b"audio").decode()
    await methods["video.transcribe"](None, "invalid-audio", {}, "session")
    assert channel.send_response.call_args.kwargs["code"] == "BAD_REQUEST"


@pytest.fixture(autouse=True)
def _isolate_speech_environment(monkeypatch):
    for name in ("VOICE_ASR_ENDPOINT", "VOICE_API_KEY", "VOICE_ASR_MODEL", "VOICE_ASR_MODE",
                 "VOICE_TTS_ENDPOINT", "VOICE_TTS_MODEL", "VOICE_TTS_VOICE", "ASR_API_MODE",
                 "ASR_API_BASE", "ASR_API_KEY", "ASR_MODEL_NAME", "TTS_API_BASE", "TTS_API_KEY",
                 "TTS_MODEL_NAME", "TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)


def _speech_channel(*, event_logs=None, asr_logs=None):
    class Channel:
        def __init__(self):
            self.responses = []

        async def send_response(self, ws, request_id, **payload):
            self.responses.append((request_id, payload))

    channel = Channel()
    channel.handlers = create_voice_handlers(
        channel, log_event=(event_logs if event_logs is not None else []).append,
        log_asr=(asr_logs if asr_logs is not None else []).append,
    )
    return channel


def test_tts_config_does_not_guess_other_endpoints(monkeypatch) -> None:
    for name in ("TTS_API_BASE", "TTS_API_KEY", "TTS_MODEL_NAME", "TTS_VOICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUDIO_API_BASE", "https://wrong.example/v1")

    assert speech.tts_model_config() == ("", "", "", "")


def test_tts_key_from_config_panel_is_decrypted(monkeypatch) -> None:
    monkeypatch.setenv("TTS_API_BASE", "https://tts.example/v1")
    monkeypatch.setenv("TTS_API_KEY", "encrypted-key")
    monkeypatch.setenv("TTS_MODEL_NAME", "tts-model")
    monkeypatch.setenv("TTS_VOICE", "anna")
    monkeypatch.setattr(speech, "decrypt_api_key", lambda value: f"decrypted:{value}")

    assert speech.tts_model_config() == (
        "https://tts.example/v1",
        "decrypted:encrypted-key",
        "tts-model",
        "anna",
    )


@pytest.mark.parametrize(
    ("voice", "expected"),
    [(None, "anna"), ("", "anna"), ("   ", "anna"), (" bella ", "bella")],
)
def test_resolve_tts_voice(voice, expected) -> None:
    assert speech.resolve_tts_voice(voice, "anna") == expected


def test_resolve_tts_voice_rejects_non_string() -> None:
    with pytest.raises(TypeError):
        speech.resolve_tts_voice(123, "anna")


def test_resolve_tts_voice_rejects_overlong_voice() -> None:
    with pytest.raises(ValueError):
        speech.resolve_tts_voice("x" * (speech.MAX_TTS_VOICE_CHARS + 1), "anna")


class _FakeHttpResponse:
    def __init__(self, *, payload=None, content=b"", status_code=200, text="") -> None:
        self._payload = payload
        self.content = content
        self.status_code = status_code
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload


@pytest.mark.asyncio
async def test_tts_failure_retains_provider_details_and_redacts_credentials(monkeypatch) -> None:
    response = _FakeHttpResponse(status_code=400, payload={
        "error": {"code": "invalid_voice", "message": "voice anna unavailable for secret-key"},
    })
    response.headers = {"x-request-id": "provider-42"}
    monkeypatch.setattr(speech.httpx, "AsyncClient", _recording_http_client([], response))
    monkeypatch.setattr(speech, "tts_model_config", lambda: (
        "https://tts.example/v1", "secret-key", "tts-model", "anna",
    ))
    with pytest.raises(RuntimeError) as caught:
        await speech.synthesize_speech("测试")
    message = str(caught.value)
    for detail in ("HTTP 400", "model=tts-model", "voice=anna", "invalid_voice", "provider-42"):
        assert detail in message
    assert "secret-key" not in message


def _recording_http_client(calls: list, response: _FakeHttpResponse):
    class RecordingHttpClient:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, **kwargs):
            calls.append({"url": url, **kwargs})
            return response

    return RecordingHttpClient


def test_unified_voice_config_precedes_legacy_fields(monkeypatch) -> None:
    monkeypatch.setenv("VOICE_ASR_ENDPOINT", "https://voice.example/asr/v1")
    monkeypatch.setenv("VOICE_TTS_ENDPOINT", "https://voice.example/tts/v1")
    monkeypatch.setenv("VOICE_API_KEY", "voice-key")
    monkeypatch.setenv("VOICE_ASR_MODEL", "voice-asr")
    monkeypatch.setenv("VOICE_TTS_MODEL", "voice-tts")
    monkeypatch.setenv("VOICE_TTS_VOICE", "voice-name")
    monkeypatch.setenv("ASR_API_BASE", "https://legacy.example/asr/v1")
    monkeypatch.setenv("TTS_API_BASE", "https://legacy.example/tts/v1")

    assert speech.asr_model_config() == (
        "https://voice.example/asr/v1",
        "voice-key",
        "voice-asr",
    )
    assert speech.tts_model_config() == (
        "https://voice.example/tts/v1",
        "voice-key",
        "voice-tts",
        "voice-name",
    )


@pytest.mark.parametrize(
    ("endpoint", "model", "expected"),
    [
        (
            "https://api.example.com/v1/audio/transcriptions",
            "custom-asr",
            ("transcription", "https://api.example.com/v1"),
        ),
        (
            "https://api.example.com/v1/chat/completions",
            "custom-omni",
            ("chat", "https://api.example.com/v1"),
        ),
        (
            "https://api.example.com/v1",
            "FunAudioLLM/SenseVoiceSmall",
            ("transcription", "https://api.example.com/v1"),
        ),
    ],
)
def test_resolve_asr_endpoint(endpoint, model, expected) -> None:
    assert speech.resolve_asr_endpoint(endpoint, model) == expected


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (
            "https://api.example.com/v1/audio/speech",
            "https://api.example.com/v1/audio/speech",
        ),
        (
            "https://api.example.com/v1",
            "https://api.example.com/v1/audio/speech",
        ),
    ],
)
def test_resolve_tts_endpoint(endpoint, expected) -> None:
    assert speech.resolve_tts_endpoint(endpoint) == expected


@pytest.mark.asyncio
async def test_transcribe_audio_uses_audio_endpoint_for_sensevoice(monkeypatch) -> None:
    calls = []

    class FakeTranscriptions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text="你好 世界")

    class FakeClient:
        def __init__(self, **kwargs):
            self.audio = SimpleNamespace(transcriptions=FakeTranscriptions())
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.fail_chat)
            )

        async def fail_chat(self, **kwargs):
            raise AssertionError("SenseVoice must not use chat completions")

        async def close(self):
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    monkeypatch.setenv("VOICE_PROTOCOL", "openai_http")
    monkeypatch.setattr(
        speech, "asr_model_config",
        lambda: ("https://asr.example/v1", "key", "FunAudioLLM/SenseVoiceSmall"),
    )
    monkeypatch.delenv("ASR_API_MODE", raising=False)

    transcript = await speech.transcribe_audio(
        [("data:audio/wav;base64,ZmFrZQ==", "用户麦克风")],

    )

    assert transcript == "你好 世界"
    assert calls[0]["model"] == "FunAudioLLM/SenseVoiceSmall"
    assert calls[0]["file"] == ("microphone-1.wav", b"fake", "audio/wav")


@pytest.mark.asyncio
async def test_synthesize_speech_uses_openai_tts(monkeypatch) -> None:
    calls = []

    monkeypatch.setenv("VOICE_PROTOCOL", "openai_http")
    monkeypatch.setattr(
        speech.httpx,
        "AsyncClient",
        _recording_http_client(calls, _FakeHttpResponse(content=b"mp3-audio")),
    )
    monkeypatch.setattr(
        speech, "tts_model_config",
        lambda: (
            "https://api.siliconflow.cn/v1",
            "secret-key",
            "FunAudioLLM/CosyVoice2-0.5B",
            "FunAudioLLM/CosyVoice2-0.5B:anna",
        ),
    )

    audio, mime, model = await speech.synthesize_speech(
        "你好"
    )

    request = calls[1]
    assert request["url"] == "https://api.siliconflow.cn/v1/audio/speech"
    assert request["headers"] == {"Authorization": "Bearer secret-key"}
    assert request["json"] == {
        "model": "FunAudioLLM/CosyVoice2-0.5B",
        "input": "你好",
        "response_format": "mp3",
        "voice": "FunAudioLLM/CosyVoice2-0.5B:anna",
    }
    assert (audio, mime, model) == (
        b"mp3-audio",
        "audio/mpeg",
        "FunAudioLLM/CosyVoice2-0.5B",
    )


@pytest.mark.asyncio
async def test_synthesize_speech_uses_requested_voice(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        speech.httpx,
        "AsyncClient",
        _recording_http_client(calls, _FakeHttpResponse(content=b"mp3-audio")),
    )
    monkeypatch.setattr(
        speech, "tts_model_config",
        lambda: ("https://api.siliconflow.cn/v1", "secret-key", "tts-model", "anna"),
    )

    await speech.synthesize_speech("你好", voice=" bella ")

    assert calls[1]["json"]["voice"] == "bella"


@pytest.mark.asyncio
async def test_transcribe_audio_keeps_chat_endpoint_for_omni(monkeypatch) -> None:
    calls = []

    class FakeCompletions:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="测试语音"))]
            )

    class FakeClient:
        def __init__(self, **kwargs):
            self.audio = SimpleNamespace(
                transcriptions=SimpleNamespace(create=self.fail_audio)
            )
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def fail_audio(self, **kwargs):
            raise AssertionError("Omni ASR must keep using chat completions")

        async def close(self):
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    monkeypatch.setattr(
        speech, "asr_model_config",
        lambda: ("https://asr.example/v1", "key", "Qwen/Qwen3-Omni-30B-A3B-Instruct"),
    )
    monkeypatch.delenv("ASR_API_MODE", raising=False)

    transcript = await speech.transcribe_audio(
        [("data:audio/wav;base64,ZmFrZQ==", "用户麦克风")],

    )

    assert transcript == "测试语音"
    assert calls[0]["model"] == "Qwen/Qwen3-Omni-30B-A3B-Instruct"
    assert calls[0]["messages"][0]["content"][0]["type"] == "audio_url"


@pytest.mark.asyncio
async def test_transcribe_audio_reports_empty_chat_choices_as_invalid(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        async def create(self, **kwargs):
            return SimpleNamespace(choices=[])

        async def close(self):
            return None

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    monkeypatch.setattr(
        speech, "asr_model_config", lambda: ("https://asr.example/v1/chat/completions", "key", "omni")
    )

    with pytest.raises(AsrError) as error:
        await speech.transcribe_audio(
            [("data:audio/wav;base64,ZmFrZQ==", "用户麦克风")]
        )
    assert error.value.code == "ASR_INVALID_RESPONSE"


@pytest.mark.asyncio
async def test_transcribe_audio_uses_dashscope_run_task_for_wss_fallback(monkeypatch) -> None:
    pcm = b"\x01\x00\xff\xff" * 1600
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm)
    seen: dict = {}

    async def handler(conn):
        seen["path"] = conn.request.path
        seen["auth"] = conn.request.headers.get("Authorization")
        await conn.recv()
        await conn.send(json.dumps({"header": {"event": "task-started"}}))
        audio = b""
        while True:
            message = await conn.recv()
            if not isinstance(message, bytes):
                break
            audio += message
        seen["audio"] = audio
        sentence = {"text": "<think>x</think>你好。", "sentence_end": True}
        await conn.send(json.dumps({
            "header": {"event": "result-generated"},
            "payload": {"output": {"sentence": sentence}},
        }))
        await conn.send(json.dumps({"header": {"event": "task-finished"}}))

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **_: pytest.fail("wss must not use OpenAI"))
    for name in ("VOICE_ASR_ENDPOINT", "VOICE_API_KEY", "VOICE_ASR_MODEL"):
        monkeypatch.delenv(name, raising=False)
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        monkeypatch.setenv("ASR_API_BASE", f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        monkeypatch.setenv("ASR_API_KEY", "task-key")
        monkeypatch.setenv("ASR_MODEL_NAME", "qwen-audio-3.0-asr-flash-streaming")
        data_url = "data:audio/wav;base64," + base64.b64encode(buffer.getvalue()).decode()
        transcript = await speech.transcribe_audio(
            [(data_url, "用户麦克风")]
        )

    assert transcript == "你好。"
    assert seen == {"path": "/api-ws/v1/inference", "auth": "Bearer task-key", "audio": pcm}


@pytest.mark.parametrize(
    "transcript",
    [
        "嗯。",
        "呃……",
        "啊嗯",
        "hmm",
        "uh-huh",
        "ああ。",
    ],
)
def test_asr_filler_only_detection(transcript) -> None:
    assert speech.is_ignorable_asr_filler(transcript) is True


@pytest.mark.parametrize(
    "transcript",
    [
        "停止",
        "嗯，今天香港天气怎么样？",
        "好",
    ],
)
def test_asr_filler_detection_preserves_real_requests(transcript) -> None:
    assert speech.is_ignorable_asr_filler(transcript) is False


@pytest.mark.asyncio
async def test_transcribe_handler_returns_verified_text(monkeypatch) -> None:

    async def fake_transcribe(audio_inputs, **_kwargs):
        assert audio_inputs[0][1] == "用户麦克风"
        return "这个是什么"

    monkeypatch.setattr(speech, "transcribe_audio", fake_transcribe)
    event_logs = []
    asr_logs = []
    channel = _speech_channel(asr_logs=asr_logs)
    await channel.handlers["video.transcribe"](
        object(),
        "request-1",
        {"audio_data_url": "data:audio/wav;base64,ZmFrZQ=="},
        "session",
    )

    assert channel.responses[-1][1]["payload"] == {"transcript": "这个是什么"}
    assert event_logs == []
    assert asr_logs == [
        {
            "request_id": "request-1",
            "session_id": "session",
            "audio_chars": 30,
            "audio_mime": "audio/wav",
            "outcome": "completed",
            "transcript": "这个是什么",
            "has_transcript": True,
            "latency_ms": asr_logs[0]["latency_ms"],
        }
    ]


@pytest.mark.asyncio
async def test_transcribe_handler_ignores_filler_only_result(monkeypatch) -> None:

    async def filler_transcribe(audio_inputs, **_kwargs):
        del audio_inputs
        return "嗯。"

    monkeypatch.setattr(speech, "transcribe_audio", filler_transcribe)
    event_logs = []
    asr_logs = []
    channel = _speech_channel(asr_logs=asr_logs)
    await channel.handlers["video.transcribe"](
        object(),
        "filler-request",
        {"audio_data_url": "data:audio/wav;base64,ZmFrZQ=="},
        "session",
    )

    assert channel.responses[-1][1]["payload"] == {
        "transcript": "",
        "ignored_reason": "filler_only",
    }
    assert asr_logs[0]["outcome"] == "ignored_filler"
    assert asr_logs[0]["raw_transcript"] == "嗯。"
    assert asr_logs[0]["transcript"] == ""
    assert asr_logs[0]["ignored_reason"] == "filler_only"
    assert event_logs == []


@pytest.mark.asyncio
async def test_transcribe_handler_logs_empty_and_failed_results(monkeypatch) -> None:
    asr_logs = []
    channel = _speech_channel(asr_logs=asr_logs)

    async def empty_transcribe(audio_inputs, **_kwargs):
        del audio_inputs
        return ""

    monkeypatch.setattr(speech, "transcribe_audio", empty_transcribe)
    await channel.handlers["video.transcribe"](
        object(),
        "empty-request",
        {"audio_data_url": "data:audio/wav;base64,ZmFrZQ=="},
        "session",
    )

    async def failed_transcribe(audio_inputs, **_kwargs):
        del audio_inputs
        raise RuntimeError("upstream disconnected")

    monkeypatch.setattr(speech, "transcribe_audio", failed_transcribe)
    await channel.handlers["video.transcribe"](
        object(),
        "failed-request",
        {"audio_data_url": "data:audio/wav;base64,ZmFrZQ=="},
        "session",
    )

    assert asr_logs[0]["outcome"] == "empty"
    assert asr_logs[0]["transcript"] == ""
    assert asr_logs[1]["outcome"] == "failed"
    assert "ASR 语音识别失败：RuntimeError: upstream disconnected" in asr_logs[1]["error"]
    assert "request_id=failed-request" in asr_logs[1]["error"]
    assert channel.responses[-1][1]["code"] == "ASR_ERROR"


@pytest.mark.asyncio
async def test_tts_handler_returns_audio(monkeypatch) -> None:
    event_logs = []
    channel = _speech_channel(event_logs=event_logs)

    async def fake_synthesize(text, **_kwargs):
        assert text == "hello"
        return b"audio", "audio/mpeg", "speech-model"

    monkeypatch.setattr(speech, "synthesize_speech", fake_synthesize)
    await channel.handlers["tts.synthesize"](
        object(), "request-3", {"text": "hello"}, "session"
    )

    assert (
        channel.responses[-1][1]["payload"]["audio_base64"]
        == base64.b64encode(b"audio").decode()
    )
    assert [item["stage"] for item in event_logs] == ["tts_requested", "tts_completed"]
    assert event_logs[-1]["audio_bytes"] == 5
    assert event_logs[-1]["model"] == "speech-model"


@pytest.mark.asyncio
async def test_tts_handler_forwards_requested_voice(monkeypatch) -> None:
    event_logs = []
    channel = _speech_channel(event_logs=event_logs)
    seen = {}

    async def fake_synthesize(text, *, voice=None):
        seen.update(text=text, voice=voice)
        return b"audio", "audio/mpeg", "speech-model"

    monkeypatch.setattr(speech, "synthesize_speech", fake_synthesize)
    await channel.handlers["tts.synthesize"](
        object(), "request-voice", {"text": "hello", "voice": " bella "}, "session"
    )

    assert seen == {"text": "hello", "voice": "bella"}
    assert event_logs[0]["voice"] == "bella"
    assert channel.responses[-1][1]["ok"] is True


@pytest.mark.asyncio
async def test_tts_handler_rejects_invalid_voice(monkeypatch) -> None:
    synthesize = AsyncMock()
    monkeypatch.setattr(speech, "synthesize_speech", synthesize)
    event_logs = []
    channel = _speech_channel(event_logs=event_logs)

    await channel.handlers["tts.synthesize"](
        object(), "request-bad-voice", {"text": "hello", "voice": ["bella"]}, "session"
    )

    assert channel.responses[-1][1]["code"] == "BAD_REQUEST"
    assert event_logs[-1]["stage"] == "tts_failed"
    synthesize.assert_not_awaited()


@pytest.mark.asyncio
async def test_voice_catalog_upload_persists_valid_catalog(monkeypatch, tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"
    monkeypatch.setattr(voice_matching, "user_voice_catalog_path", lambda: path)
    event_logs = []
    channel = _speech_channel(event_logs=event_logs)
    content = (
        "voices:\n"
        "  - name: Custom\n"
        "    voice_id: custom-voice\n"
        "    languages: [en]\n"
    )

    await channel.handlers["tts.voice_catalog.upload"](
        object(), "catalog-1", {"content": content}, "session"
    )

    assert channel.responses[-1][1]["ok"] is True
    assert channel.responses[-1][1]["payload"]["path"] == str(path)
    assert channel.responses[-1][1]["payload"]["configured"] is True
    assert channel.responses[-1][1]["payload"]["voices"] == [
        {"name": "Custom", "voice_id": "custom-voice", "languages": ["en"]}
    ]
    assert path.read_text(encoding="utf-8") == content
    assert [item["stage"] for item in event_logs] == [
        "tts_voice_catalog_upload_requested",
        "tts_voice_catalog_uploaded",
    ]


@pytest.mark.asyncio
async def test_voice_catalog_upload_rejects_invalid_catalog(monkeypatch, tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"
    monkeypatch.setattr(voice_matching, "user_voice_catalog_path", lambda: path)
    event_logs = []
    channel = _speech_channel(event_logs=event_logs)

    await channel.handlers["tts.voice_catalog.upload"](
        object(), "catalog-bad", {"content": "voices: []\n"}, "session"
    )

    assert channel.responses[-1][1]["code"] == "BAD_REQUEST"
    assert not path.exists()
    assert event_logs[-1]["stage"] == "tts_voice_catalog_upload_failed"


@pytest.mark.asyncio
async def test_voice_catalog_get_reports_path_and_voices(monkeypatch, tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"
    path.write_text(
        "voices:\n"
        "  - name: Custom\n"
        "    voice_id: custom-voice\n"
        "    languages: [en]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(voice_matching, "user_voice_catalog_path", lambda: path)
    channel = _speech_channel()

    await channel.handlers["tts.voice_catalog.get"](
        object(), "catalog-get", {}, "session"
    )

    assert channel.responses[-1][1]["payload"] == {
        "success": True,
        "path": str(path),
        "configured": True,
        "voices": [{"name": "Custom", "voice_id": "custom-voice", "languages": ["en"]}],
    }


@pytest.mark.asyncio
async def test_voice_catalog_get_reports_missing_file(monkeypatch, tmp_path) -> None:
    path = tmp_path / "voice_catalog.yaml"
    monkeypatch.setattr(voice_matching, "user_voice_catalog_path", lambda: path)
    channel = _speech_channel()

    await channel.handlers["tts.voice_catalog.get"](
        object(), "catalog-get-missing", {}, "session"
    )

    assert channel.responses[-1][1]["payload"] == {
        "success": True,
        "path": str(path),
        "configured": False,
    }


@pytest.mark.asyncio
async def test_transcribe_handler_logs_rejected_input(monkeypatch) -> None:
    asr_logs = []
    channel = _speech_channel(asr_logs=asr_logs)

    await channel.handlers["video.transcribe"](
        object(), "bad-request", {"audio_data_url": "not-a-data-url"}, "session"
    )

    assert asr_logs[0]["outcome"] == "rejected"
    assert asr_logs[0]["error"] == "audio_data_url is invalid"
    assert channel.responses[-1][1]["code"] == "BAD_REQUEST"


def test_speech_diagnostics_omit_text_but_keep_metadata(monkeypatch, tmp_path):
    from jiuwenswarm.gateway.channel_manager.web import speech_handlers

    monkeypatch.setattr(speech_handlers, "get_video_logs_dir", lambda: tmp_path / "logs" / "video")
    event = {
        "text_preview": "spoken reply",
        "transcript": "user instruction",
        "raw_transcript": "嗯。",
        "outcome": "ignored_filler",
        "ignored_reason": "filler_only",
        "text_chars": 12,
        "latency_ms": 30,
    }
    speech_handlers._log_speech(event)
    logged = json.loads((tmp_path / "logs" / "video" / "speech.jsonl").read_text(encoding="utf-8"))
    assert logged == {key: event[key] for key in (
        "outcome", "ignored_reason", "text_chars", "latency_ms",
    )}
    assert event["raw_transcript"] == "嗯。"
