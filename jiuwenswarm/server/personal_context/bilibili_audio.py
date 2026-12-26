"""PCS video audio adaptation using the Host's existing speech configuration."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import wave

from jiuwenswarm.common.asr_client import AsrClient, AsrError, _find_ffmpeg
from jiuwenswarm.common.speech import asr_model_config, asr_transcription_mode


def configuration_key(*, home=None):
    if home is not None:
        from jiuwenswarm.server.personal_context.bilibili_transcription import cached_selection

        selection = cached_selection(home)
        if selection is None:
            return ""
        chosen, resources = selection
        if chosen:
            return resources["key"] if resources else ""
    endpoint, key, model = asr_model_config()
    if not endpoint or not model or not key:
        return ""
    return hashlib.sha256(json.dumps([endpoint, model, key, asr_transcription_mode()]).encode()).hexdigest()


async def transcribe_segment(path, start, duration, *, home=None):
    async with asyncio.timeout(45):
        if home is not None:
            from jiuwenswarm.server.personal_context.bilibili_transcription import cached_selection

            selection = cached_selection(home)
            if selection is None:
                raise ValueError("transcription_not_ready")
            if selection[0]:
                return await _transcribe_local(path, start, duration, home)
        return await _transcribe_segment(path, start, duration)


async def _transcribe_local(path, start, duration, home):
    from jiuwenswarm.server.personal_context.bilibili_transcription import installed, run_io, run_worker

    resources = await run_io(installed, home)
    ffmpeg = _find_ffmpeg()
    if not resources or not ffmpeg:
        raise ValueError("transcription_not_ready")
    if not 0 <= start or not 0 < duration <= 31:
        raise ValueError("invalid_audio_segment")
    folder = Path(await run_io(tempfile.mkdtemp, "", ".segment-", str(home / "state/bilibili-transcription")))
    options = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
            "-ss", str(start), "-t", str(duration), "-i", str(path),
            "-ac", "1", "-ar", "16000", "-f", "wav", str(folder / "audio.wav"),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, **options,
        )
        try:
            async with asyncio.timeout(15):
                await process.wait()
            if process.returncode:
                raise ValueError("audio_decode_failed")
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), 1)
        return await run_worker(resources, folder, audio=folder / "audio.wav")
    finally:
        with contextlib.suppress(OSError, TimeoutError):
            await run_io(shutil.rmtree, folder)


async def _transcribe_segment(path, start, duration):
    """Own and reap only this segment's decoder, including on caller cancellation."""
    endpoint, key, model = asr_model_config()
    ffmpeg = _find_ffmpeg()
    if not all((endpoint, key, model, ffmpeg)):
        raise ValueError("speech_configuration_required")
    if not 0 <= start or not 0 < duration <= 31:
        raise ValueError("invalid_audio_segment")
    options = {"creationflags": 0x08000000} if os.name == "nt" else {}
    process = await asyncio.create_subprocess_exec(
        ffmpeg, "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
        "-ss", str(start), "-t", str(duration), "-i", str(path),
        "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **options,
    )
    try:
        async with asyncio.timeout(15):
            audio, _ = await process.communicate()
        if process.returncode or not audio or len(audio) > 2 * 1024 * 1024:
            raise ValueError("audio_decode_failed")
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 1)
    mime = "audio/wav"
    if endpoint.startswith(("ws://", "wss://")):
        # PCM is already decoded by our owned subprocess; avoid a detached decoder thread.
        with wave.open(io.BytesIO(audio), "rb") as stream:
            audio = stream.readframes(int(duration * 16000) + 1)
        mime = "audio/pcm"
    client = AsrClient(endpoint, key, model, timeout=45, max_retries=0,
                       transcription_mode=asr_transcription_mode(), output_token_limit=2048,
                       input_is_pcm16k=mime == "audio/pcm")
    try:
        return await client.transcribe(audio, mime, filename="pcs-segment.wav")
    except AsrError as exc:
        if exc.code != "ASR_TRUNCATED" or duration <= 7.5:
            raise
        half = duration / 2
        first = await _transcribe_segment(path, start, half)
        second = await _transcribe_segment(path, start + half, duration - half)
        if not first.strip() or not second.strip():
            raise AsrError("ASR_INCOMPLETE", "部分语音片段未取得文字") from exc
        return first + "\n" + second
