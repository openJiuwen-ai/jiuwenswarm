# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.voice import input_audio, input_stream
from jiuwenswarm.extensions.voice.extension import SharedVoiceApplicationPlugin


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


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["pause", "resume"])
async def test_busy_voice_control_can_be_retried(operation):
    ws = SimpleNamespace()
    channel = SimpleNamespace(send_response=AsyncMock())
    stream = input_stream.VoiceInputStream(channel, ws, "session-1", "voice")
    stream.segmenter = Mock()
    stream.segmenter.flush.return_value = None
    stream.listening = operation == "pause"
    ws._voice_input_stream = stream
    identity = {"startup_id": "voice", "stream_id": stream.id}

    async with stream.audio_lock:
        await input_stream.control_voice_input(channel, ws, "busy", identity, stream.session_id, operation=operation)
    response = channel.send_response.await_args.kwargs
    assert (response["ok"], response["code"]) == (False, "VOICE_INPUT_RETRY")
    assert not stream.closed
    assert stream.listening == (operation == "pause")
    stream.segmenter.flush.assert_not_called()

    await input_stream.control_voice_input(channel, ws, "retry", identity, stream.session_id, operation=operation)
    assert channel.send_response.await_args.kwargs == {"ok": True, "payload": {"accepted": True}}
    assert stream.listening == (operation == "resume")
    stream.segmenter.flush.assert_called_once()


@pytest.mark.asyncio
async def test_voice_append_retry_preserves_audio_sequence_and_queue():
    ws = SimpleNamespace()
    channel = SimpleNamespace(send_response=AsyncMock())
    stream = input_stream.VoiceInputStream(channel, ws, "session-1", "voice")
    stream.segmenter = Mock()
    stream.segmenter.feed.return_value = [b"\x01\x00"]
    ws._voice_input_stream = stream
    stream.enqueue([b"\x00\x00"] * input_stream.MAX_PENDING_UTTERANCES)
    identity = {"startup_id": "voice", "stream_id": stream.id}

    async def append(sequence, audio="AQA="):
        await input_stream.control_voice_input(
            channel, ws, str(sequence), {**identity, "sequence": sequence, "audio_base64": audio},
            stream.session_id, operation="append",
        )

    await append(0)
    response = channel.send_response.await_args.kwargs
    assert (response["ok"], response["code"]) == (False, "VOICE_INPUT_RETRY")
    assert stream.sequence == stream.pending_audio_bytes == 0
    stream.segmenter.feed.assert_not_called()

    for _ in range(2):
        stream.queue.get_nowait()
        stream.queue.task_done()
        stream.next_utterance += 1

    await append(1)
    response = channel.send_response.await_args.kwargs
    assert (response["ok"], response["code"]) == (False, "VOICE_INPUT_RETRY")
    assert not stream.closed
    stream.segmenter.feed.assert_not_called()

    # The browser can send consecutive chunks without waiting for each acknowledgement.
    await asyncio.gather(append(0), append(1, "AgA="))
    assert [call.kwargs["ok"] for call in channel.send_response.await_args_list] == [False, False, True, True]
    assert [call.args[0] for call in stream.segmenter.feed.call_args_list] == [b"\x01\x00", b"\x02\x00"]
    assert stream.sequence == 2
    assert stream.pending_utterances == input_stream.MAX_PENDING_UTTERANCES
    assert stream.pending_audio_bytes == 0

    # An already-committed sequence is a fatal protocol error.
    await append(1)
    response = channel.send_response.await_args.kwargs
    assert (response["ok"], response["code"]) == (False, "VOICE_INPUT_FAILED")
    assert stream.closed
    assert stream.sequence == 2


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


def test_segmenter_resets_probability_state_after_utterance(monkeypatch):
    monkeypatch.setenv("MEETING_VAD_START_THRESHOLD", "0.5")
    monkeypatch.setenv("MEETING_VAD_START_FRAMES", "5")
    silence = b"\x00\x00" * input_audio.FRAME_SAMPLES
    speech = b"\x00\x04" * input_audio.FRAME_SAMPLES
    probability = Mock(side_effect=lambda frame: 0.9 if frame == speech else 0.0)
    segmenter = input_audio.UtteranceSegmenter(probability)

    assert segmenter.feed(speech * 5 + silence * 19) == []
    probability.reset.reset_mock()
    assert segmenter.feed(silence) == [speech * 5 + silence * 20]
    probability.reset.assert_called_once()
