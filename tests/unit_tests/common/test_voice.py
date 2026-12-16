# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import base64
from collections import Counter
from importlib.resources import files
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import wave

import pytest
from pytest_mock import MockerFixture

from jiuwenswarm.common import voice_matching
from jiuwenswarm.common.voice import input_audio, input_stream
from jiuwenswarm.common.voice.config import TtsConfig, tts_panel_defaults
from jiuwenswarm.common.voice_matching import load_tts_voice_catalog


@pytest.fixture
def asr_settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    settings = {"ASR_API_BASE": "https://asr.example.test/v1", "ASR_MODEL_NAME": "test-asr"}
    monkeypatch.setattr(input_stream.task_asr, "read_env", settings.get)
    return settings


@pytest.mark.asyncio
@pytest.mark.parametrize(("transcript", "expected"), [("  Hello there.  ", "Hello there."), ("Um, 嗯。", "")])
async def test_transcribe_utterance_wraps_pcm_and_filters_filler(
    monkeypatch: pytest.MonkeyPatch,
    asr_settings: dict[str, str],
    transcript: str,
    expected: str,
) -> None:
    pcm = b"\x01\x00\x02\x00"
    transcribe = AsyncMock(return_value=transcript)
    monkeypatch.setattr(input_stream.task_asr, "transcribe_task_audio", transcribe)

    assert await input_stream.transcribe_utterance(pcm) == expected

    transcribe.assert_awaited_once()
    request = transcribe.await_args.args[0]
    assert request["mime_type"] == "audio/wav"
    with wave.open(io.BytesIO(base64.b64decode(request["audio_base64"]))) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        assert wav.readframes(wav.getnframes()) == pcm


@pytest.mark.asyncio
async def test_transcribe_utterance_treats_empty_asr_output_as_silence(
    monkeypatch: pytest.MonkeyPatch,
    asr_settings: dict[str, str],
) -> None:
    transcribe = AsyncMock(side_effect=input_stream.task_asr.TaskAsrError("No speech", "ASR_EMPTY_TRANSCRIPT"))
    monkeypatch.setattr(input_stream.task_asr, "transcribe_task_audio", transcribe)

    assert await input_stream.transcribe_utterance(b"\x00\x00") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_setting", ["ASR_API_BASE", "ASR_MODEL_NAME"])
async def test_voice_start_rejects_missing_configuration_before_allocating_a_stream(
    monkeypatch: pytest.MonkeyPatch,
    asr_settings: dict[str, str],
    missing_setting: str,
) -> None:
    asr_settings[missing_setting] = " "
    segmenter = Mock()
    monkeypatch.setattr(input_stream, "UtteranceSegmenter", segmenter)
    ws = SimpleNamespace()
    channel = SimpleNamespace(send_response=AsyncMock())

    await input_stream.start_voice_input(channel, ws, "request-1", {"startup_id": "startup-1"}, "session-1")

    channel.send_response.assert_awaited_once()
    response = channel.send_response.await_args.kwargs
    assert response["ok"] is False
    assert response["code"] == "ASR_NOT_CONFIGURED"
    assert response["payload"]["detail_key"] == "voiceStreaming.errors.asrNotConfigured"
    assert not hasattr(ws, "_voice_input_stream")
    segmenter.assert_not_called()


@pytest.mark.asyncio
async def test_append_rejects_out_of_order_audio_and_byte_backlog() -> None:
    stream = input_stream.VoiceInputStream(None, None, "session-1", "startup-1")
    stream.segmenter = Mock()
    stream.segmenter.feed.return_value = []
    audio = base64.b64encode(b"\x00\x00").decode("ascii")

    with pytest.raises(ValueError, match="Out-of-order"):
        await stream.append({"sequence": 1, "audio_base64": audio})

    stream.pending_audio_bytes = 64_000
    with pytest.raises(ValueError, match="microphone backlog is full"):
        await stream.append({"sequence": 0, "audio_base64": audio})

    assert stream.sequence == 0
    stream.segmenter.feed.assert_not_called()
    stream.pending_audio_bytes = 0
    await stream.append({"sequence": 0, "audio_base64": audio})
    assert stream.sequence == 1
    assert stream.pending_audio_bytes == 0
    stream.segmenter.feed.assert_called_once_with(b"\x00\x00")


@pytest.mark.asyncio
async def test_append_rejects_utterance_backlog() -> None:
    stream = input_stream.VoiceInputStream(None, None, "session-1", "startup-1")
    stream.segmenter = Mock()
    pcm = b"\x01\x00"
    audio = base64.b64encode(pcm).decode("ascii")
    stream.segmenter.feed.side_effect = [[pcm] * input_stream.MAX_PENDING_UTTERANCES, [pcm]]
    try:
        await stream.append({"sequence": 0, "audio_base64": audio})
        with pytest.raises(ValueError, match="transcription backlog is full"):
            await stream.append({"sequence": 1, "audio_base64": audio})
        assert stream.queue.qsize() == input_stream.MAX_PENDING_UTTERANCES
        assert stream.pending_audio_bytes == 0
    finally:
        await stream.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asr_error", "expected_code"),
    [
        (input_stream.task_asr.TaskAsrError("Provider unavailable", "ASR_CONNECTION_ERROR"), "ASR_CONNECTION_ERROR"),
        (input_stream.task_asr.TaskAsrError("Settings removed", "ASR_NOT_CONFIGURED"), "ASR_NOT_CONFIGURED"),
        (RuntimeError("Unexpected provider failure"), "transcriptionFailed"),
    ],
)
async def test_microphone_publishes_batched_transcripts_and_errors_in_order(
    monkeypatch: pytest.MonkeyPatch,
    asr_settings: dict[str, str],
    asr_error: Exception,
    expected_code: str,
) -> None:
    release_first = asyncio.Event()
    last_finished = asyncio.Event()
    segmenter = Mock()
    segmenter.feed.return_value = [b"first", b"second", b"third", b"fourth"]
    monkeypatch.setattr(input_stream, "UtteranceSegmenter", lambda: segmenter)

    async def transcribe(pcm: bytes) -> str:
        if pcm == b"first":
            await release_first.wait()
        if pcm == b"second":
            raise asr_error
        if pcm == b"fourth":
            last_finished.set()
        return pcm.decode("ascii")

    monkeypatch.setattr(input_stream, "transcribe_utterance", transcribe)
    channel = SimpleNamespace(send_response=AsyncMock(), send_event=AsyncMock())
    ws = SimpleNamespace()
    params = {"startup_id": "startup-1"}
    try:
        await input_stream.start_voice_input(channel, ws, "start", params, "session-1")
        start_response = channel.send_response.await_args.kwargs
        assert start_response["ok"] is True
        stream_id = start_response["payload"]["stream_id"]
        await input_stream.control_voice_input(
            channel, ws, "append",
            {**params, "stream_id": stream_id, "sequence": 0, "audio_base64": "AAA="},
            "session-1", operation="append",
        )
        assert channel.send_response.await_args.kwargs["ok"] is True
        async with asyncio.timeout(3):
            await last_finished.wait()
            assert all(call.args[1] == "voice.input.transcribing" for call in channel.send_event.await_args_list)
            release_first.set()
            await ws._voice_input_stream.queue.join()

        delivered = [
            (call.args[1], call.args[2])
            for call in channel.send_event.await_args_list
            if call.args[1] != "voice.input.transcribing"
        ]
        envelope = {"session_id": "session-1", "stream_id": stream_id}
        assert delivered == [
            ("voice.input.transcript", {**envelope, "utterance_id": 1, "transcript": "first"}),
            ("voice.input.error", {**envelope, "utterance_id": 2, "code": expected_code}),
            ("voice.input.transcript", {**envelope, "utterance_id": 4, "transcript": "third fourth"}),
        ]
    finally:
        await input_stream.close_voice_input(ws)


def test_segmenter_confirms_speech_then_ends_after_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEETING_VAD_START_THRESHOLD", "0.5")
    monkeypatch.setenv("MEETING_VAD_START_FRAMES", "5")
    silence = b"\x00\x00" * input_audio.FRAME_SAMPLES
    speech = b"\x00\x04" * input_audio.FRAME_SAMPLES
    probability = Mock(side_effect=lambda frame: 0.9 if frame == speech else 0.0)
    segmenter = input_audio.UtteranceSegmenter(probability)

    assert segmenter.feed(silence * 20) == []
    assert segmenter.feed(speech * 4 + silence * 20) == []
    assert segmenter.flush() is None
    assert segmenter.feed(silence * 2 + speech * 5 + silence * 19) == []
    assert segmenter.feed(silence) == [silence * 2 + speech * 5 + silence * 20]
    assert segmenter.flush() is None


def test_segmenter_caps_continuous_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEETING_VAD_START_THRESHOLD", "0.5")
    monkeypatch.setenv("MEETING_VAD_START_FRAMES", "5")
    speech = b"\x00\x04" * input_audio.FRAME_SAMPLES
    segmenter = input_audio.UtteranceSegmenter(Mock(return_value=0.9))
    utterance = speech * input_audio.MAX_UTTERANCE_FRAMES

    assert segmenter.feed(utterance[:-len(speech)]) == []
    assert segmenter.feed(speech) == [utterance]
    assert segmenter.flush() is None


def test_packaged_tts_catalog_reads_each_yaml_once(
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
) -> None:
    monkeypatch.setattr(voice_matching, "_packaged_voice_catalogs", {})
    read_text = mocker.spy(Path, "read_text")
    catalog_dir = files("jiuwenswarm").joinpath("resources/voices")

    for provider, url in (
        ("cosyvoice", "https://tts.example.test/v1"),
        ("qwen_omni", "wss://tts.example.test/realtime"),
        ("cosyvoice", "https://tts.example.test/v1"),
    ):
        settings = tts_panel_defaults({"TTS_PROVIDER": provider, "TTS_API_BASE": url})
        TtsConfig(
            settings["tts_api_base"],
            "test-key",
            settings["tts_model"],
            settings["tts_voice"],
            provider,
        ).validate()

    catalog_reads = Counter(
        call.args[0].name
        for call in read_text.call_args_list
        if call.args[0].parent == catalog_dir
    )
    assert catalog_reads == {"cosyvoice.yaml": 1, "qwen_omni.yaml": 1}


@pytest.mark.parametrize(
    ("provider", "url", "endpoint"),
    [
        ("cosyvoice", "https://tts.example.test/v1/", "https://tts.example.test/v1/audio/speech"),
        ("cosyvoice", "https://tts.example.test/v1/audio/speech/", "https://tts.example.test/v1/audio/speech"),
        ("qwen_omni", "wss://tts.example.test/realtime?model=omni", "wss://tts.example.test/realtime?model=omni"),
    ],
)
def test_tts_config_preserves_expected_provider_endpoint(provider: str, url: str, endpoint: str) -> None:
    catalog = load_tts_voice_catalog(provider)

    assert TtsConfig(url, "test-key", catalog.default_model, catalog.default_voice, provider).endpoint == endpoint


@pytest.mark.parametrize(
    ("provider", "url", "error"),
    [
        ("cosyvoice", "https://tts.example.test/v1/audio/transcriptions", "ASR endpoint"),
        ("cosyvoice", "https://user:pass@tts.example.test/v1", "valid"),
        ("cosyvoice", "https://tts.example.test/v1#fragment", "valid"),
        ("qwen_omni", "https://tts.example.test/realtime", "valid WebSocket"),
    ],
)
def test_tts_config_rejects_unusable_endpoint(provider: str, url: str, error: str) -> None:
    catalog = load_tts_voice_catalog(provider)
    config = TtsConfig(url, "test-key", catalog.default_model, catalog.default_voice, provider)

    with pytest.raises(ValueError, match=error):
        config.validate()


def test_tts_config_rejects_incompatible_voice() -> None:
    catalog = load_tts_voice_catalog("cosyvoice")
    config = TtsConfig("https://tts.example.test/v1", "test-key", catalog.default_model, "unlisted-voice")

    with pytest.raises(ValueError, match="compatible"):
        config.validate()
