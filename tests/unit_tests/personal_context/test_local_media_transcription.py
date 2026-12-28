"""User-visible boundaries of the local media transcriber, without network or codecs."""

import asyncio
import hashlib
import io
import wave
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.server.personal_context import local_audio as audio


@pytest.fixture(name="media")
def media_fixture(tmp_path, monkeypatch):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"local fixture")
    monkeypatch.setattr(audio, "_find_ffmpeg", lambda: "test-ffmpeg")
    monkeypatch.setattr(audio, "asr_model_config", lambda: ("https://asr.invalid", "test", "model"))
    monkeypatch.setattr(audio, "asr_transcription_mode", lambda: "")
    return path


async def collect(path: Path, revision: str | None = None):
    expected = revision if revision is not None else hashlib.sha256(path.read_bytes()).hexdigest()
    return await audio.make_local_audio_transcriber(path.parent)(
        path, extension=path.suffix, expected_revision_id=expected,
    )


def stub_audio(monkeypatch, length, *, short_first=False):
    async def decode(_ffmpeg, _path, start, duration, *, accurate_seek=False):
        actual = max(0.0, min(duration, length - start))
        if short_first and start == 0 and not accurate_seek:
            actual = min(actual, duration - 0.5)
        return b"wave", b"pcm", actual

    monkeypatch.setattr(audio, "_decode_segment", decode)
    transcribe = AsyncMock(return_value="spoken")
    monkeypatch.setattr(audio.AsrClient, "transcribe", transcribe)
    return transcribe


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [7199.9, 7200.0, 7200.0625, 7200.5])
async def test_duration_limit_is_elapsed_audio_not_the_segment_count(media, monkeypatch, length):
    transcribe = stub_audio(monkeypatch, length, short_first=True)
    if length > 7200:
        with pytest.raises(audio.AsrError) as error:
            await collect(media)
        assert error.value.code == "ASR_AUDIO_TOO_LONG"
        return

    result = await collect(media)
    assert result["duration_seconds"] == length
    segments = result["segments"]
    assert segments[0]["start"] == 0 and segments[-1]["end"] == length
    assert [s["end"] for s in segments[:-1]] == [s["start"] for s in segments[1:]]
    assert result["segment_count"] == transcribe.await_count == len(segments) == 240
    assert all(s["text"] == "spoken" for s in segments)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "endpoint", "payload", "mime_type", "filename", "title"),
    [
        (".wav", "https://asr.invalid", b"wave", "audio/wav", "pcs-segment.wav", "本地音频转写"),
        (".mp4", "wss://asr.invalid", b"pcm", "audio/pcm", "pcs-segment.pcm", "本地视频转写"),
    ],
)
async def test_optional_audio_track_keeps_source_timestamps(
    media, monkeypatch, suffix, endpoint, payload, mime_type, filename, title,
):
    path = media.with_suffix(suffix)
    path.write_bytes(b"asset")
    monkeypatch.setattr(audio, "asr_model_config", lambda: (endpoint, "test", "model"))
    transcribe = stub_audio(monkeypatch, 32.5)
    result = await collect(path)
    assert result["segments"] == [
        {"start": 0.0, "end": 30.0, "text": "spoken"},
        {"start": 30.0, "end": 32.5, "text": "spoken"},
    ]
    assert result["content"] == f"{title}：{path.name}\n\n[00:00-00:30] spoken\n\n[00:30-00:32] spoken"
    assert transcribe.await_count == 2
    for call in transcribe.await_args_list:
        assert call.args == (payload, mime_type) and call.kwargs == {"filename": filename}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["recovered", "truncated-again", "empty-half", "source-changed"])
async def test_split_and_revision_never_return_a_partial_success(media, monkeypatch, outcome):
    transcribe = stub_audio(monkeypatch, 12.0)
    original_decode = audio._decode_segment
    # Distinct halves let the test assert that recovery actually sends all samples.
    half = int(6 * 16000)
    source = b"\x01\x00" * half + b"\x02\x00" * half

    async def parent_pcm(_ffmpeg, _path, start, duration, *, accurate_seek=False):
        if start == 0 and duration == audio.SEGMENT_SECONDS:
            return b"original wave", source, 12.0
        return await original_decode(_ffmpeg, _path, start, duration, accurate_seek=accurate_seek)

    monkeypatch.setattr(audio, "_decode_segment", parent_pcm)

    async def change_file(*args, **kwargs):
        media.write_bytes(b"changed")
        return "old transcript"

    truncated = audio.AsrError("ASR_TRUNCATED", "truncated")
    if outcome == "source-changed":
        transcribe.side_effect = change_file
    else:
        second = {"recovered": "right", "truncated-again": truncated, "empty-half": ""}[outcome]
        transcribe.side_effect = [truncated, "left", second]
    if outcome == "recovered":
        result = await collect(media)
        assert result["segments"] == [{"start": 0.0, "end": 12.0, "text": "left\nright"}]
        recovered = []
        for call in transcribe.await_args_list[1:]:
            with wave.open(io.BytesIO(call.args[0]), "rb") as reader:
                recovered.append(reader.readframes(reader.getnframes()))
        assert recovered == [source[:half * 2], source[half * 2:]]
    else:
        with pytest.raises(audio.AsrError) as error:
            await collect(media)
        expected = "ASR_AUDIO_CHANGED" if outcome == "source-changed" else "ASR_INCOMPLETE"
        assert error.value.code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_decoder_failure_or_cancellation_always_reaps_child(media, monkeypatch, cancelled):
    process = Mock(returncode=None)
    process.communicate = AsyncMock(side_effect=asyncio.CancelledError if cancelled else TimeoutError)
    process.kill.side_effect = lambda: setattr(process, "returncode", -9)
    process.wait = AsyncMock(return_value=-9)
    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(asyncio.CancelledError if cancelled else audio.AsrError) as error:
        await collect(media)
    if not cancelled:
        assert error.value.code == "ASR_AUDIO_DECODE_FAILED"
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


@pytest.mark.parametrize("malformed", [False, True])
def test_decoder_format_errors_preserve_their_meaning(malformed):
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x00\x00")
    with pytest.raises(audio.AsrError) as error:
        audio._parse_wav_segment(b"bad bytes" if malformed else output.getvalue())
    assert error.value.code == "ASR_AUDIO_DECODE_FAILED"
    expected = "音频解码结果无法解析" if malformed else "音频解码结果格式无效"
    assert error.value.detail == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("unsupported", "ASR_AUDIO_UNSUPPORTED_FORMAT"),
        ("too-large", "ASR_AUDIO_TOO_LARGE"),
        ("changed", "ASR_AUDIO_CHANGED"),
        ("missing-config", "ASR_NOT_CONFIGURED"),
        ("missing-ffmpeg", "ASR_AUDIO_DECODE_FAILED"),
        ("missing-file", "ASR_AUDIO_NOT_FOUND"),
    ],
)
async def test_invalid_source_does_not_reach_asr(media, monkeypatch, case, expected):
    path = media
    revision = hashlib.sha256(path.read_bytes()).hexdigest()
    transcribe = stub_audio(monkeypatch, 1)
    if case == "unsupported":
        path = media.with_suffix(".txt")
    elif case == "too-large":
        monkeypatch.setattr(audio, "MAX_SOURCE_BYTES", 1)
    elif case == "changed":
        media.write_bytes(b"different version")
    elif case == "missing-config":
        monkeypatch.setattr(audio, "asr_model_config", lambda: ("", "", ""))
    elif case == "missing-ffmpeg":
        monkeypatch.setattr(audio, "_find_ffmpeg", lambda: None)
    elif case == "missing-file":
        path = media.with_name("absent.mp4")
    with pytest.raises(audio.AsrError) as error:
        await collect(path, revision)
    assert error.value.code == expected
    transcribe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["empty", "over-output-limit", "upstream-error"])
async def test_no_partial_success_on_asr_output_failure(media, monkeypatch, case):
    transcribe = stub_audio(monkeypatch, 31)
    if case == "empty":
        transcribe.return_value = ""
        expected = "ASR_EMPTY_TRANSCRIPT"
    elif case == "over-output-limit":
        monkeypatch.setattr(audio, "MAX_TRANSCRIPT_CHARS", len("spoken"))
        expected = "ASR_INCOMPLETE"
    else:
        transcribe.side_effect = ["spoken", audio.AsrError("ASR_TIMEOUT", "failed")]
        expected = "ASR_TIMEOUT"
    with pytest.raises(audio.AsrError) as error:
        await collect(media)
    assert error.value.code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("exact", [0.0, 0.5])
async def test_inconsistent_exact_read_never_returns_partial_transcript(media, monkeypatch, exact):
    transcribe = stub_audio(monkeypatch, 7201)
    decoded = []

    async def decode(_ffmpeg, _path, start, duration, *, accurate_seek=False):
        decoded.append((start, duration, accurate_seek))
        if duration == audio.SEGMENT_SECONDS and start == 30:
            actual = exact if accurate_seek else 29.5
        else:
            actual = duration
        return b"wav", b"pcm", actual

    monkeypatch.setattr(audio, "_decode_segment", decode)
    with pytest.raises(audio.AsrError) as error:
        await collect(media)
    assert error.value.code == "ASR_AUDIO_DECODE_FAILED"
    assert decoded == [(0, 30, False), (30, 30, False), (30, 30, True), (29 + exact, 1.25, True)]
    assert transcribe.await_count == 1


@pytest.mark.asyncio
async def test_end_probe_must_recover_known_audio_before_reporting_success(media, monkeypatch):
    transcribe = stub_audio(monkeypatch, 7201)
    decoder = audio._decode_segment

    async def lose_known_samples(ffmpeg, path, start, duration, *, accurate_seek=False):
        if accurate_seek and start == 7199:
            return b"", b"", 0.0
        return await decoder(ffmpeg, path, start, duration, accurate_seek=accurate_seek)

    monkeypatch.setattr(audio, "_decode_segment", lose_known_samples)
    with pytest.raises(audio.AsrError) as error:
        await collect(media)
    assert error.value.code == "ASR_AUDIO_DECODE_FAILED"
    assert transcribe.await_count == 239


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_frames", [0, 1])
async def test_last_sample_survives_ffmpeg_argument_precision(media, monkeypatch, extra_frames):
    # Simulate a short first seek at the command boundary, without a real child.
    # Recover a missing sample inside the initial ASR window; reject even one extra.
    rate = 16000
    monkeypatch.setattr(audio, "MAX_DURATION_SECONDS", 1.0)
    monkeypatch.setattr(audio, "SEGMENT_SECONDS", 1.0)
    monkeypatch.setattr(audio, "MAX_SEGMENTS", 1)
    decoded = []

    async def spawn(*args, **kwargs):
        requested = round(float(args[args.index("-t") + 1]) * rate)
        start = round(float(args[args.index("-ss") + 1]) * rate) if "-ss" in args else 0
        avail = max(0, rate + extra_frames - start)
        size = min(requested, avail)
        if not decoded:
            size = min(size, rate - 1)
        decoded.append((start, requested, size))
        output = io.BytesIO()
        with wave.open(output, "wb") as writer:
            writer.setparams((1, 2, rate, size, "NONE", "not compressed"))
            writer.writeframes(bytes(2 * size))
        return Mock(returncode=0, communicate=AsyncMock(return_value=(output.getvalue(), b"")))

    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", spawn)
    transcribe = AsyncMock(return_value="spoken")
    monkeypatch.setattr(audio.AsrClient, "transcribe", transcribe)
    if extra_frames:
        with pytest.raises(audio.AsrError) as error:
            await collect(media)
        assert error.value.code == "ASR_AUDIO_TOO_LONG"
    else:
        result = await collect(media)
        assert result["duration_seconds"] == 1 and result["segment_count"] == 1
    assert decoded[0] == (0, rate, rate - 1)
    assert (0, rate, rate) in decoded
    # The FFmpeg command must also preserve offsets smaller than a millisecond.
    _, _, actual = await audio._decode_segment("ffmpeg", media, (rate - 1) / rate, 1 / rate, accurate_seek=True)
    assert actual == 1 / rate
    assert decoded[-1] == (rate - 1, 1, 1)
