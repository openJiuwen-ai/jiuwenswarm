# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from jiuwenswarm.common import voice_matching
from jiuwenswarm.common.config_panel.config_set_handlers import config_get_handler
from jiuwenswarm.common.voice import input_audio, input_stream
from jiuwenswarm.common.voice.config import TtsConfig, tts_panel_defaults
from jiuwenswarm.common.voice.providers import siliconflow
from jiuwenswarm.common.voice.tts import TtsError, TtsSession
from jiuwenswarm.extensions.voice.extension import SharedVoiceApplicationPlugin
from jiuwenswarm.server.control import config_service


async def test_tts_key_is_write_only(monkeypatch, tmp_path):
    monkeypatch.setenv("TTS_API_KEY", "saved-tts-key")
    monkeypatch.setattr(config_service, "get_env_file", lambda: tmp_path / ".env")
    channel = SimpleNamespace(send_response=AsyncMock())
    await config_get_handler(channel, None, "config", {}, None)
    for panel in (channel.send_response.await_args.kwargs["payload"], config_service.get_panel()):
        assert "tts_api_key" not in panel
        assert panel["tts_key_configured"] is True


@pytest.fixture
def asr_settings(monkeypatch):
    settings = {"ASR_API_BASE": "https://asr.example.test/v1", "ASR_MODEL_NAME": "test-asr"}
    monkeypatch.setattr(input_stream.task_asr, "read_env", settings.get)
    return settings


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_setting", ["ASR_API_BASE", "ASR_MODEL_NAME"])
async def test_start_rejects_missing_asr_settings(asr_settings, missing_setting):
    asr_settings[missing_setting] = " "
    ws = SimpleNamespace()
    channel = SimpleNamespace(send_response=AsyncMock())

    await input_stream.start_voice_input(channel, ws, "start", {"startup_id": "voice"}, "session-1")

    response = channel.send_response.await_args.kwargs
    assert (response["ok"], response["code"]) == (False, "ASR_NOT_CONFIGURED")
    assert response["payload"]["detail_key"] == "voiceStreaming.errors.asrNotConfigured"
    assert not hasattr(ws, "_voice_input_stream")


@pytest.mark.parametrize("explicit_stop", [False, True])
async def test_voice_startup_cancellation_closes_stream(monkeypatch, asr_settings, explicit_stop):
    initializing = asyncio.Event()

    async def initialize(self):
        initializing.set()
        await asyncio.Future()

    monkeypatch.setattr(input_stream.VoiceInputStream, "initialize", initialize)
    ws = Mock(_voice_input_stream=None)
    channel = Mock(send_response=AsyncMock())
    plugin = SharedVoiceApplicationPlugin()
    plugin.bind_web_channel(channel, None)
    methods = {call.args[0]: call.args[1] for call in channel.register_method.call_args_list}
    params = {"startup_id": "voice"}

    async with asyncio.timeout(3):
        startup = asyncio.create_task(methods["voice.input.start"](ws, "start", params, "session-1"))
        await initializing.wait()
        if explicit_stop:
            await methods["voice.input.stop"](ws, "stop", params, "session-1")
            await startup
            responses = {call.args[1]: call.kwargs for call in channel.send_response.await_args_list}
            assert responses["stop"]["payload"] == {"accepted": True}
            assert responses["start"]["code"] == "CANCELLED"
        else:
            startup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await startup
            channel.send_response.assert_not_awaited()

    assert ws._voice_input_stream.closed
    assert ws._voice_input_stream.initializing.cancelled()
    assert ws not in plugin._connections


@pytest.mark.asyncio
async def test_stream_delivers_transcripts_and_provider_errors_in_order(monkeypatch, asr_settings):
    release_first, later_finished = asyncio.Event(), asyncio.Event()
    segmenter = Mock()
    segmenter.feed.return_value = [b"\x01\x00", b"\x02\x00", b"\x03\x00", b"\x04\x00"]
    monkeypatch.setattr(input_stream, "UtteranceSegmenter", lambda: segmenter)

    async def provider(request):
        assert request["mime_type"] == "audio/wav"
        utterance = base64.b64decode(request["audio_base64"])[-2]
        if utterance == 1:
            await release_first.wait()
        if utterance == 2:
            raise input_stream.task_asr.TaskAsrError("Provider unavailable", "ASR_CONNECTION_ERROR")
        if utterance == 4:
            later_finished.set()
        return f" Speech {utterance}. "

    monkeypatch.setattr(input_stream.task_asr, "transcribe_task_audio", provider)
    channel = SimpleNamespace(send_event=AsyncMock())
    stream = input_stream.VoiceInputStream(channel, None, "session-1", "voice")
    try:
        async with asyncio.timeout(3):
            await stream.start()
            await stream.append({"sequence": 0, "audio_base64": "AAA="})
            await later_finished.wait()
            assert all(call.args[1] == "voice.input.transcribing" for call in channel.send_event.await_args_list)
            release_first.set()
            await stream.queue.join()
    finally:
        await stream.close()

    delivered = [
        call.args[1:] for call in channel.send_event.await_args_list if call.args[1] != "voice.input.transcribing"
    ]
    envelope = {"stream_id": stream.id, "session_id": "session-1"}
    assert delivered == [
        ("voice.input.transcript", {**envelope, "utterance_id": 1, "transcript": "Speech 1."}),
        ("voice.input.error", {**envelope, "utterance_id": 2, "code": "ASR_CONNECTION_ERROR"}),
        ("voice.input.transcript", {**envelope, "utterance_id": 4, "transcript": "Speech 3. Speech 4."}),
    ]


def test_segmenter_requires_speech_then_silence(monkeypatch):
    monkeypatch.setenv("MEETING_VAD_START_THRESHOLD", "0.5")
    monkeypatch.setenv("MEETING_VAD_START_FRAMES", "5")
    silence = b"\x00\x00" * input_audio.FRAME_SAMPLES
    speech = b"\x00\x04" * input_audio.FRAME_SAMPLES
    segmenter = input_audio.UtteranceSegmenter(Mock(side_effect=lambda frame: 0.9 if frame == speech else 0.0))

    assert segmenter.feed(speech * 4 + silence * 20) == []
    assert segmenter.flush() is None
    assert segmenter.feed(speech * 5 + silence * 19) == []
    assert segmenter.feed(silence) == [speech * 5 + silence * 20]


@pytest.fixture
async def siliconflow_session(monkeypatch):
    settings = tts_panel_defaults({})
    config = TtsConfig(settings["tts_api_base"], "test-key", settings["tts_model"], settings["tts_voice"])
    session = None

    def create(respond):
        nonlocal session
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        monkeypatch.setattr(siliconflow.httpx, "AsyncClient", lambda **_: client)
        session = TtsSession(config)
        return session, client

    yield create
    if session is not None:
        await session.aclose()


async def test_siliconflow_synthesis_uses_the_cosyvoice2_model(siliconflow_session):
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.siliconflow.cn/v1/audio/speech"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert json.loads(request.content) == {
            "model": "FunAudioLLM/CosyVoice2-0.5B",
            "input": "Hello",
            "voice": "FunAudioLLM/CosyVoice2-0.5B:anna",
            "response_format": "mp3",
        }
        return httpx.Response(200, content=b"test audio")

    session, _ = siliconflow_session(respond)
    audio = await session.synthesize("Hello", session.config.voice)
    assert (audio.audio, audio.audio_mime) == (b"test audio", "audio/mpeg")


async def test_siliconflow_close_waits_for_synthesis(siliconflow_session):
    reading, release = asyncio.Event(), asyncio.Event()

    class PausedAudio(httpx.AsyncByteStream):
        async def __aiter__(self):
            reading.set()
            await release.wait()
            yield b"test audio"

    session, client = siliconflow_session(lambda _: httpx.Response(200, stream=PausedAudio()))
    voice = session.config.voice

    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        synthesis = tasks.create_task(session.synthesize("Hello", voice))
        await reading.wait()
        closing = tasks.create_task(session.aclose())
        await asyncio.sleep(0)  # Let the close task run while the audio stream is paused.
        assert not client.is_closed
        assert not closing.done()
        release.set()

    assert synthesis.result().audio == b"test audio"
    assert client.is_closed
    with pytest.raises(TtsError) as exc:
        await session.synthesize("Hello", voice)
    assert exc.value.code == "SESSION_CLOSED"


@pytest.mark.parametrize("timeout_error", [httpx.ReadTimeout, TimeoutError])
async def test_siliconflow_reports_timeout(siliconflow_session, timeout_error):
    class TimedOutAudio(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise timeout_error("audio stream timed out")

    session, _ = siliconflow_session(lambda _: httpx.Response(200, stream=TimedOutAudio()))
    with pytest.raises(TtsError) as exc:
        await session.synthesize("Hello", session.config.voice)
    assert exc.value.code == "TIMEOUT"


async def test_siliconflow_cancellation_closes_response(siliconflow_session):
    reading, closed = asyncio.Event(), asyncio.Event()

    class PausedAudio(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            reading.set()
            await asyncio.Future()

        async def aclose(self):
            closed.set()

    session, _ = siliconflow_session(lambda _: httpx.Response(200, stream=PausedAudio()))
    async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
        synthesis = tasks.create_task(session.synthesize("Hello", session.config.voice))
        await reading.wait()
        synthesis.cancel()
        with pytest.raises(asyncio.CancelledError):
            await synthesis
    assert closed.is_set()


async def test_siliconflow_rejects_oversized_audio(monkeypatch, siliconflow_session):
    class OversizedAudio(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"1234"
            yield b"5"

    monkeypatch.setattr(siliconflow, "MAX_AUDIO_BYTES", 4)
    session, _ = siliconflow_session(lambda _: httpx.Response(200, stream=OversizedAudio()))
    with pytest.raises(TtsError) as exc:
        await session.synthesize("Hello", session.config.voice)
    assert exc.value.code == "AUDIO_TOO_LARGE"


@pytest.mark.parametrize(("url", "error"), [
    ("https://tts.example.test/v1/audio/transcriptions", "ASR endpoint"),
    ("wss://tts.example.test/realtime", r"valid HTTP\(S\)"),
])
def test_tts_rejects_endpoints_for_other_transports(url, error):
    catalog = voice_matching.load_tts_voice_catalog()
    with pytest.raises(ValueError, match=error):
        TtsConfig(url, "key", catalog.default_model, catalog.default_voice).validate()
