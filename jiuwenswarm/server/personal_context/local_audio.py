"""Bounded local audio transcription for PersonalContext local-file collection.

Every supported audio file is decoded by ffmpeg into fixed-length 16 kHz mono
PCM WAV segments and sent to the existing shared ASR client. Segments stay
bounded so long recordings never require an unbounded read or a single
oversized ASR request, and each segment keeps its source offset in the output.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import os
import wave
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from jiuwenswarm.common.asr_client import (
    AsrClient,
    AsrError,
    _CREATE_NO_WINDOW,
    _find_ffmpeg,
)
from jiuwenswarm.common.speech import (
    asr_model_config,
    asr_transcription_mode,
    clean_model_text,
)

LOCAL_AUDIO_EXTENSIONS = frozenset({
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".opus",
    ".wma",
    ".amr",
})
LOCAL_VIDEO_EXTENSIONS = frozenset({
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".m4v",
    ".webm",
    ".flv",
    ".wmv",
    ".mpeg",
    ".mpg",
    ".ts",
})
SEGMENT_SECONDS = 30.0
MAX_DURATION_SECONDS = 7200.0
MAX_SEGMENTS = 240
MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024
MAX_SEGMENT_WAV_BYTES = 2 * 1024 * 1024
MAX_TRANSCRIPT_CHARS = 2_000_000
MIN_SPLIT_SECONDS = 7.5
FFMPEG_TIMEOUT_SECONDS = 15.0
REAP_TIMEOUT_SECONDS = 5.0
ASR_TIMEOUT_SECONDS = 45.0
ASR_OUTPUT_TOKEN_LIMIT = 2048
_READ_CHUNK_SIZE = 64 * 1024
_PCM_SAMPLE_RATE = 16000
_PROTOCOL_WHITELIST = "file,pipe"


def make_local_audio_transcriber(
    home: str | Path,
) -> Callable[..., Awaitable[dict[str, object]]]:
    """Return the host-owned async transcriber injected into Core local files.

    ``home`` records Host ownership only; decoding uses pipes and never creates
    files under it, so constructing the transcriber does not touch the
    filesystem.
    """

    async def transcribe(
        path: str | Path,
        *,
        extension: str,
        expected_revision_id: str,
    ) -> dict[str, object]:
        return await _transcribe_local_audio(
            Path(path), str(extension), str(expected_revision_id)
        )

    return transcribe


async def _transcribe_local_audio(
    path: Path,
    extension: str,
    expected_revision_id: str,
) -> dict[str, object]:
    normalized = _normalized_extension(path, extension)
    await asyncio.to_thread(_validate_source, path)
    actual_revision = await asyncio.to_thread(_file_sha256, path)
    if actual_revision != expected_revision_id:
        raise AsrError("ASR_AUDIO_CHANGED", "音频文件在读取后发生变化")
    endpoint, api_key, model = asr_model_config()
    if not endpoint or not api_key or not model:
        raise AsrError("ASR_NOT_CONFIGURED", "未配置语音识别服务（ASR）")
    mode = asr_transcription_mode()
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise AsrError("ASR_AUDIO_DECODE_FAILED", "未找到 ffmpeg，无法解码本地音频")
    use_pcm = urlsplit(endpoint.strip()).scheme.casefold() in {"ws", "wss"}

    segments: list[dict[str, object]] = []
    transcript_chars = 0
    total_duration = 0.0
    window = round(SEGMENT_SECONDS * _PCM_SAMPLE_RATE)
    limit = min(round(MAX_DURATION_SECONDS * _PCM_SAMPLE_RATE), MAX_SEGMENTS * window)
    for cursor in range(0, limit, window):
        wanted = min(window, limit - cursor)
        start = cursor / _PCM_SAMPLE_RATE
        wav_bytes, raw_pcm, frames = await _decode_window(ffmpeg, path, cursor, wanted)
        if not frames:
            if not cursor:
                raise AsrError("ASR_AUDIO_DECODE_FAILED", "未解码出音频数据")
            break
        end = cursor + frames
        if end == limit and await _has_audio_after(ffmpeg, path, end):
            raise AsrError("ASR_AUDIO_TOO_LONG", f"音频时长超过限制 {int(limit / _PCM_SAMPLE_RATE)} 秒")
        text = await _transcribe_decoded(
            wav_bytes, raw_pcm,
            endpoint=endpoint, api_key=api_key, model=model, mode=mode, use_pcm=use_pcm,
        )
        total_duration = end / _PCM_SAMPLE_RATE
        if text:
            if transcript_chars + len(text) > MAX_TRANSCRIPT_CHARS:
                raise AsrError("ASR_INCOMPLETE", "转写文本超过长度限制")
            segments.append({
                "start": round(start, 3),
                "end": round(total_duration, 3),
                "text": text,
            })
            transcript_chars += len(text)
        if frames < wanted:
            break

    post_revision = await _changed_revision(path)
    if post_revision != expected_revision_id:
        raise AsrError("ASR_AUDIO_CHANGED", "音频文件在转写过程中发生变化")
    if not segments:
        raise AsrError("ASR_EMPTY_TRANSCRIPT", "未识别到可转写的音频内容")

    title = (
        "本地视频转写"
        if normalized in LOCAL_VIDEO_EXTENSIONS
        else "本地音频转写"
    )
    parts = [f"{title}：{path.name}"]
    for segment in segments:
        start_text = _format_timestamp(float(segment["start"]))
        end_text = _format_timestamp(float(segment["end"]))
        parts.append(f"[{start_text}-{end_text}] {segment['text']}")
    return {
        "content": "\n\n".join(parts),
        "segments": segments,
        "segment_count": len(segments),
        "duration_seconds": round(total_duration, 3),
        "model": model,
    }


def _normalized_extension(path: Path, extension: str) -> str:
    candidate = str(extension or "").strip().casefold() or path.suffix.casefold()
    if candidate and not candidate.startswith("."):
        candidate = f".{candidate}"
    if candidate not in LOCAL_AUDIO_EXTENSIONS and candidate not in LOCAL_VIDEO_EXTENSIONS:
        detail = candidate.lstrip(".") or "未知"
        raise AsrError("ASR_AUDIO_UNSUPPORTED_FORMAT", f"不支持的本地音频格式: {detail}")
    return candidate


def _validate_source(path: Path) -> None:
    try:
        if not path.is_file():
            raise AsrError("ASR_AUDIO_NOT_FOUND", "音频文件不存在或不可读取")
        size = path.stat().st_size
    except OSError as exc:
        raise AsrError("ASR_AUDIO_NOT_FOUND", "音频文件不存在或不可读取") from exc
    if size > MAX_SOURCE_BYTES:
        raise AsrError(
            "ASR_AUDIO_TOO_LARGE", f"音频文件超过大小上限 {MAX_SOURCE_BYTES} 字节"
        )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        chunk = handle.read(_READ_CHUNK_SIZE)
        while chunk:
            total += len(chunk)
            if total > MAX_SOURCE_BYTES:
                raise AsrError(
                    "ASR_AUDIO_TOO_LARGE",
                    f"音频文件超过大小上限 {MAX_SOURCE_BYTES} 字节",
                )
            digest.update(chunk)
            chunk = handle.read(_READ_CHUNK_SIZE)
    return digest.hexdigest()


async def _changed_revision(path: Path) -> str:
    try:
        return await asyncio.to_thread(_file_sha256, path)
    except AsrError as exc:
        raise AsrError(
            "ASR_AUDIO_CHANGED", "音频文件在转写过程中发生变化"
        ) from exc
    except OSError as exc:
        raise AsrError(
            "ASR_AUDIO_CHANGED", "音频文件在转写过程中发生变化"
        ) from exc


async def _has_audio_after(ffmpeg: str, path: Path, offset_frames: int) -> bool:
    # Seeking directly to EOF may replay codec padding. Start before the
    # boundary and count samples across it, even for a one-sample overrun.
    lookback = min(_PCM_SAMPLE_RATE, offset_frames)
    _, _, actual = await _decode_segment(
        ffmpeg, path, (offset_frames - lookback) / _PCM_SAMPLE_RATE,
        lookback / _PCM_SAMPLE_RATE + 0.25, accurate_seek=True,
    )
    frames = round(actual * _PCM_SAMPLE_RATE)
    if frames < lookback:
        raise AsrError("ASR_AUDIO_DECODE_FAILED", "无法核实音频结尾")
    return frames > lookback


async def _decode_window(
    ffmpeg: str, path: Path, start_frame: int, wanted: int,
) -> tuple[bytes, bytes, int]:
    start = start_frame / _PCM_SAMPLE_RATE
    duration = wanted / _PCM_SAMPLE_RATE
    wav, pcm, actual = await _decode_segment(ffmpeg, path, start, duration)
    frames = round(actual * _PCM_SAMPLE_RATE)
    if frames < wanted:
        # A short input seek is not EOF. Read the same logical window exactly
        # so the missing samples do not consume another primary ASR segment.
        wav, pcm, actual = await _decode_segment(ffmpeg, path, start, duration, accurate_seek=True)
        frames = round(actual * _PCM_SAMPLE_RATE)
        if frames < wanted and await _has_audio_after(ffmpeg, path, start_frame + frames):
            raise AsrError("ASR_AUDIO_DECODE_FAILED", "无法连续解码剩余的音频片段")
    if frames > wanted:
        pcm = pcm[:wanted * 2]
        return _as_wav(pcm), pcm, wanted
    return wav, pcm, frames


async def _decode_segment(
    ffmpeg: str,
    path: Path,
    start: float,
    duration: float,
    *,
    accurate_seek: bool = False,
) -> tuple[bytes, bytes, float]:
    args = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        _PROTOCOL_WHITELIST,
    ]
    # Do not input-seek to zero: that discards AAC priming samples. Apply the
    # duration on the output so decoded padding cannot exceed a requested window.
    if not accurate_seek and start > 0:
        args += ["-ss", f"{start:.7f}"]
    args += ["-i", str(path)]
    if accurate_seek:
        args += ["-ss", f"{start:.7f}"]
    args += [
        "-t", f"{duration:.7f}",
        "-vn",
        "-map",
        "0:a:0",
        "-f",
        "wav",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        str(_PCM_SAMPLE_RATE),
        "pipe:1",
    ]
    kwargs: dict[str, object] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        process = await asyncio.create_subprocess_exec(*args, **kwargs)
    except OSError as exc:
        raise AsrError(
            "ASR_AUDIO_DECODE_FAILED", f"无法启动音频解码器: {exc}"
        ) from exc
    try:
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=FFMPEG_TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            await _terminate_process(process)
            raise AsrError("ASR_AUDIO_DECODE_FAILED", "音频解码超时") from exc
        except BaseException:
            await _terminate_process(process)
            raise
    finally:
        if process.returncode is None:
            await _terminate_process(process)
    if process.returncode != 0:
        detail = stderr.decode("utf-8", "replace").strip()[-300:]
        raise AsrError(
            "ASR_AUDIO_DECODE_FAILED", f"音频解码失败: {detail or '音频解码失败'}"
        )
    if not stdout:
        return b"", b"", 0.0
    if len(stdout) > MAX_SEGMENT_WAV_BYTES:
        raise AsrError("ASR_AUDIO_DECODE_FAILED", "音频解码结果超过大小上限")
    return _parse_wav_segment(stdout)


async def _terminate_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
    with contextlib.suppress(ProcessLookupError, OSError, TimeoutError):
        await asyncio.shield(
            asyncio.wait_for(process.wait(), timeout=REAP_TIMEOUT_SECONDS)
        )


def _parse_wav_segment(wav_bytes: bytes) -> tuple[bytes, bytes, float]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
            if (
                reader.getnchannels() != 1
                or reader.getsampwidth() != 2
                or reader.getframerate() != _PCM_SAMPLE_RATE
            ):
                raise AsrError(
                    "ASR_AUDIO_DECODE_FAILED", "音频解码结果格式无效"
                )
            raw = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError, ValueError) as exc:
        raise AsrError(
            "ASR_AUDIO_DECODE_FAILED", "音频解码结果无法解析"
        ) from exc
    frame_count = len(raw) // 2
    if frame_count <= 0:
        return wav_bytes, b"", 0.0
    raw = raw[: frame_count * 2]
    return wav_bytes, raw, frame_count / float(_PCM_SAMPLE_RATE)


def _as_wav(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(_PCM_SAMPLE_RATE)
        writer.writeframes(pcm)
    return buffer.getvalue()


async def _transcribe_decoded(
    wav_bytes: bytes,
    raw_pcm: bytes,
    *,
    endpoint: str,
    api_key: str,
    model: str,
    mode: str,
    use_pcm: bool,
) -> str:
    if use_pcm:
        payload, mime_type, filename = raw_pcm, "audio/pcm", "pcs-segment.pcm"
    else:
        payload, mime_type, filename = wav_bytes, "audio/wav", "pcs-segment.wav"
    try:
        raw = await _call_asr(
            payload,
            mime_type,
            filename,
            endpoint=endpoint,
            api_key=api_key,
            model=model,
            mode=mode,
            use_pcm=use_pcm,
        )
    except AsrError as exc:
        if exc.code != "ASR_TRUNCATED":
            raise
        frames = len(raw_pcm) // 2
        if frames <= round(MIN_SPLIT_SECONDS * _PCM_SAMPLE_RATE):
            raise AsrError("ASR_INCOMPLETE", "语音片段转写不完整") from exc
        # Split the samples already decoded for the failed request. Seeking
        # again can return short windows and silently lose speech at the join.
        mid = (frames // 2) * 2
        texts = []
        for pcm in (raw_pcm[:mid], raw_pcm[mid:]):
            part = await _transcribe_decoded(
                b"" if use_pcm else _as_wav(pcm), pcm,
                endpoint=endpoint, api_key=api_key, model=model, mode=mode, use_pcm=use_pcm,
            )
            if not part.strip():
                raise AsrError("ASR_INCOMPLETE", "语音片段转写不完整") from exc
            texts.append(part)
        return "\n".join(texts)
    return clean_model_text(str(raw or ""))


async def _call_asr(
    payload: bytes,
    mime_type: str,
    filename: str,
    *,
    endpoint: str,
    api_key: str,
    model: str,
    mode: str,
    use_pcm: bool,
) -> str:
    client = AsrClient(
        endpoint,
        api_key,
        model,
        timeout=ASR_TIMEOUT_SECONDS,
        max_retries=0,
        transcription_mode=mode,
        output_token_limit=ASR_OUTPUT_TOKEN_LIMIT,
        input_is_pcm16k=use_pcm,
    )
    return await client.transcribe(payload, mime_type, filename=filename)


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"
