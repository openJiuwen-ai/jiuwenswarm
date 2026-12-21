# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Speech RPCs for the existing chat, with no Agent execution or duplex dependency."""

import asyncio
import base64
import logging
import time
from collections.abc import Callable
from typing import Any

from jiuwenswarm.common import speech, voice_matching
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.common.service_errors import service_failure
from jiuwenswarm.common.utils import append_jsonl_log

logger = logging.getLogger(__name__)


def _voice_summaries(catalog: Any) -> list[dict[str, Any]]:
    return [
        {
            "name": voice.name,
            "voice_id": voice.provider_voice_id,
            "languages": list(voice.languages),
        }
        for voice in catalog.voices
    ]


def _log_speech(event):
    # Transcripts belong to conversation history; diagnostics keep lengths only.
    event = {key: value for key, value in event.items() if key not in {"text_preview", "transcript", "raw_transcript"}}
    try:
        append_jsonl_log(get_user_workspace_dir() / "logs" / "speech.jsonl", event)
    except Exception:
        logger.warning("Could not write speech diagnostics", exc_info=True)


def register_speech_handlers(channel):
    for method, handler in create_voice_handlers(channel, log_event=_log_speech, log_asr=_log_speech).items():
        channel.register_method(method, handler, local_only=True, available_when_disabled=True)


def create_voice_handlers(
    channel: Any,
    *,
    log_event: Callable[[dict[str, Any]], None],
    log_asr: Callable[[dict[str, Any]], None],
) -> dict[str, Callable[..., Any]]:
    """Build speech RPC handlers, independent of the realtime plugin."""

    async def tts_synthesize(ws, req_id, params, session_id):
        started_at = time.perf_counter()
        params = params if isinstance(params, dict) else {}
        text = str(params.get("text") or "").strip()
        voice_error = ""
        try:
            voice = speech.resolve_tts_voice(params.get("voice"), "")
        except (TypeError, ValueError) as exc:
            voice = ""
            voice_error = str(exc)
        request_log = {
            "stage": "tts_requested",
            "request_id": str(req_id),
            "session_id": str(session_id or ""),
            "text_chars": len(text),
            "text_preview": text[:300],
            "voice": voice,
        }
        await asyncio.to_thread(log_event, request_log)
        error = ""
        if not text or len(text) > speech.MAX_TTS_TEXT_CHARS:
            error = f"text must contain 1-{speech.MAX_TTS_TEXT_CHARS} characters"
        elif voice_error:
            error = voice_error
        if error:
            await asyncio.to_thread(log_event, {
                **request_log,
                "stage": "tts_failed",
                "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
                "error": error,
            })
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=error,
                code="BAD_REQUEST",
            )
            return
        try:
            if voice:
                audio, mime, model = await speech.synthesize_speech(text, voice=voice)
            else:
                audio, mime, model = await speech.synthesize_speech(text)
        except Exception as exc:  # noqa: BLE001
            error = service_failure(exc, stage="TTS 合成", request_id=req_id)
            await asyncio.to_thread(log_event, {
                **request_log,
                "stage": "tts_failed",
                "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
                "error": error,
                "error_type": type(exc).__name__,
            })
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=error,
                code="TTS_ERROR",
            )
            return
        await asyncio.to_thread(log_event, {
            **request_log,
            "stage": "tts_completed",
            "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
            "audio_bytes": len(audio),
            "audio_mime": mime,
            "model": model,
        })
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={
                "success": True,
                "audio_base64": base64.b64encode(audio).decode("ascii"),
                "audio_mime": mime,
                "model": model,
            },
        )


    async def voice_catalog_upload(ws, req_id, params, session_id):
        started_at = time.perf_counter()
        content = params.get("content") if isinstance(params, dict) else None
        request_log = {
            "stage": "tts_voice_catalog_upload_requested",
            "request_id": str(req_id),
            "session_id": str(session_id or ""),
            "content_chars": len(content) if isinstance(content, str) else 0,
        }
        await asyncio.to_thread(log_event, request_log)
        if not isinstance(content, str) or not content.strip():
            error = "content must contain a YAML voice catalog"
            await asyncio.to_thread(log_event, {
                **request_log,
                "stage": "tts_voice_catalog_upload_failed",
                "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
                "error": error,
            })
            await channel.send_response(ws, req_id, ok=False, error=error, code="BAD_REQUEST")
            return
        try:
            catalog = await asyncio.to_thread(voice_matching.save_voice_catalog, content)
        except (TypeError, ValueError) as exc:
            error = str(exc)
            await asyncio.to_thread(log_event, {
                **request_log,
                "stage": "tts_voice_catalog_upload_failed",
                "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
                "error": error,
            })
            await channel.send_response(ws, req_id, ok=False, error=error, code="BAD_REQUEST")
            return
        except Exception as exc:  # noqa: BLE001
            error = service_failure(exc, stage="TTS voice catalog", request_id=req_id)
            await asyncio.to_thread(log_event, {
                **request_log,
                "stage": "tts_voice_catalog_upload_failed",
                "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
                "error": error,
                "error_type": type(exc).__name__,
            })
            await channel.send_response(ws, req_id, ok=False, error=error, code="TTS_ERROR")
            return
        await asyncio.to_thread(log_event, {
            **request_log,
            "stage": "tts_voice_catalog_uploaded",
            "latency_ms": round((time.perf_counter() - started_at) * 1_000, 1),
            "voice_count": len(catalog.voices),
        })
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={
                "success": True,
                "path": str(voice_matching.user_voice_catalog_path()),
                "configured": True,
                "voices": _voice_summaries(catalog),
            },
        )


    async def voice_catalog_get(ws, req_id, params, session_id):
        path = voice_matching.user_voice_catalog_path()
        payload: dict[str, Any] = {
            "success": True,
            "path": str(path),
            "configured": path.is_file(),
        }
        if path.is_file():
            try:
                catalog = await asyncio.to_thread(voice_matching.load_voice_catalog_file, path)
            except (TypeError, ValueError, OSError) as exc:
                payload["error"] = str(exc)
            else:
                payload["voices"] = _voice_summaries(catalog)
        await channel.send_response(ws, req_id, ok=True, payload=payload)


    async def video_transcribe(ws, req_id, params, session_id):
        started_at = time.perf_counter()
        data_url = params.get("audio_data_url") if isinstance(params, dict) else None
        request_log: dict[str, Any] = {
            "request_id": str(req_id),
            "session_id": str(session_id or ""),
            "audio_chars": len(data_url) if isinstance(data_url, str) else 0,
            "audio_mime": (
                data_url[5:].partition(";")[0]
                if isinstance(data_url, str) and data_url.startswith("data:")
                else ""
            ),
        }
        if (
            not isinstance(data_url, str)
            or len(data_url) > speech.MAX_AUDIO_CHARS
            or not speech.is_allowed_audio_data_url(data_url)
        ):
            await asyncio.to_thread(log_asr, {
                **request_log,
                "outcome": "rejected",
                "transcript": "",
                "has_transcript": False,
                "latency_ms": round((time.perf_counter() - started_at) * 1000),
                "error": "audio_data_url is invalid",
            })
            await channel.send_response(
                ws, req_id, ok=False, error="audio_data_url is invalid", code="BAD_REQUEST"
            )
            return
        try:
            transcript = await speech.transcribe_audio(
                [(data_url, "用户麦克风")],
            )
        except Exception as exc:  # noqa: BLE001
            error = service_failure(exc, stage="ASR 语音识别", request_id=req_id)
            await asyncio.to_thread(log_asr, {
                **request_log,
                "outcome": "failed",
                "transcript": "",
                "has_transcript": False,
                "latency_ms": round((time.perf_counter() - started_at) * 1000),
                "error": error,
                "error_type": type(exc).__name__,
            })
            await channel.send_response(
                ws, req_id, ok=False, error=error, code="ASR_ERROR"
            )
            return
        raw_transcript = transcript
        ignored_filler = speech.is_ignorable_asr_filler(raw_transcript)
        if ignored_filler:
            transcript = ""
        asr_event = {
            **request_log,
            "outcome": (
                "ignored_filler"
                if ignored_filler
                else ("completed" if transcript.strip() else "empty")
            ),
            "transcript": transcript,
            "has_transcript": bool(transcript.strip()),
            "latency_ms": round((time.perf_counter() - started_at) * 1000),
        }
        if ignored_filler:
            asr_event.update({
                "raw_transcript": raw_transcript,
                "ignored_reason": "filler_only",
            })
        await asyncio.to_thread(log_asr, asr_event)
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={
                "transcript": transcript,
                **({"ignored_reason": "filler_only"} if ignored_filler else {}),
            },
        )

    return {
        "video.transcribe": video_transcribe,
        "tts.synthesize": tts_synthesize,
        "tts.voice_catalog.get": voice_catalog_get,
        "tts.voice_catalog.upload": voice_catalog_upload,
    }
