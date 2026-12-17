# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP speech synthesis and audio transcription using the shared ASR client."""

from __future__ import annotations

import base64
import os
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from jiuwenswarm.common import asr_client
from jiuwenswarm.common.asr_client import AUDIO_SUFFIXES, AsrClient, decrypt_api_key
from jiuwenswarm.common.service_errors import safe_error_detail


MAX_AUDIO_CHARS = 2_000_000
MAX_TTS_TEXT_CHARS = 800
MAX_TTS_VOICE_CHARS = 200
_ALLOWED_AUDIO_MIME_TYPES = {
    "audio/webm",
    "audio/ogg",
    "audio/wav",
    "audio/mp4",
    "audio/mpeg",
}
_ASR_FILLER_ONLY = re.compile(
    r"^(?:(?:嗯|恩|呃|啊|哦|噢|唔|哼|额|诶|欸|哎|呀|唉|hmm|uhhuh|uh|um|ah|oh|ああ|ええ))+$",
    flags=re.IGNORECASE,
)


def is_allowed_audio_data_url(value: str) -> bool:
    header, separator, _ = value.partition(",")
    if not separator or not header.lower().startswith("data:"):
        return False
    parts = header[5:].lower().split(";")
    return parts[0] in _ALLOWED_AUDIO_MIME_TYPES and "base64" in parts[1:]


def tts_model_config() -> tuple[str, str, str, str]:
    """Read the dedicated TTS endpoint without guessing from other models."""
    # VOICE_API_KEY is stored in plain text; the config panel encrypts TTS_API_KEY.
    api_key = (os.environ.get("VOICE_API_KEY") or "").strip() or decrypt_api_key(
        (os.environ.get("TTS_API_KEY") or "").strip()
    )
    return (
        (os.environ.get("VOICE_TTS_ENDPOINT") or os.environ.get("TTS_API_BASE") or "")
        .strip()
        .rstrip("/"),
        api_key,
        (os.environ.get("VOICE_TTS_MODEL") or os.environ.get("TTS_MODEL_NAME") or "").strip(),
        (os.environ.get("VOICE_TTS_VOICE") or os.environ.get("TTS_VOICE") or "").strip(),
    )


def asr_model_config() -> tuple[str, str, str]:
    """Read the normalized ASR endpoint, with legacy ASR_* fallback."""
    # VOICE_API_KEY is stored in plain text; the config panel encrypts ASR_API_KEY.
    api_key = (os.environ.get("VOICE_API_KEY") or "").strip() or decrypt_api_key(
        (os.environ.get("ASR_API_KEY") or "").strip()
    )
    return (
        (os.environ.get("VOICE_ASR_ENDPOINT") or os.environ.get("ASR_API_BASE") or "")
        .strip()
        .rstrip("/"),
        api_key,
        (os.environ.get("VOICE_ASR_MODEL") or os.environ.get("ASR_MODEL_NAME") or "").strip(),
    )


def asr_transcription_mode() -> str:
    return (os.environ.get("VOICE_ASR_MODE") or os.environ.get("ASR_API_MODE") or "").strip()


def resolve_asr_endpoint(endpoint: str, model: str) -> tuple[str, str]:
    """Resolve a full ASR endpoint to its request kind and SDK base URL."""
    return asr_client.resolve_asr_endpoint(endpoint, model, asr_transcription_mode())


def clean_model_text(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def is_ignorable_asr_filler(transcript: str) -> bool:
    """Return true only when ASR produced punctuation and filler sounds."""
    normalized = re.sub(r"[\W_]+", "", str(transcript or "").lower())
    return bool(normalized and _ASR_FILLER_ONLY.fullmatch(normalized))


def resolve_tts_endpoint(endpoint: str) -> str:
    """Accept a full speech endpoint while retaining legacy API-base compatibility."""
    normalized = endpoint.rstrip("/")
    if urlsplit(normalized).path.casefold().endswith("/audio/speech"):
        return normalized
    return f"{normalized}/audio/speech"


def resolve_tts_voice(voice: object, default_voice: str) -> str:
    """Use an explicit voice override, or fall back to the configured voice."""
    if voice is None:
        return default_voice
    if not isinstance(voice, str):
        raise TypeError("voice must be a string")
    selected = voice.strip()
    if not selected:
        return default_voice
    if len(selected) > MAX_TTS_VOICE_CHARS:
        raise ValueError(f"voice must contain at most {MAX_TTS_VOICE_CHARS} characters")
    return selected


def _decode_audio_data_url(data_url: str, index: int) -> tuple[str, bytes, str]:
    header, separator, encoded = data_url.partition(",")
    if not separator or not is_allowed_audio_data_url(data_url):
        raise ValueError("audio data URL is invalid")
    mime_type = header[5:].partition(";")[0].casefold()
    suffix = AUDIO_SUFFIXES.get(mime_type, ".audio")
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("audio base64 payload is invalid") from exc
    if not audio:
        raise ValueError("audio payload is empty")
    return f"microphone-{index}{suffix}", audio, mime_type


async def transcribe_audio(
    audio_inputs: list[tuple[str, str]],
) -> str:
    endpoint, api_key, model = asr_model_config()
    if not audio_inputs or not all((endpoint, api_key, model)):
        return ""
    # 来源: 沿用原 AsyncOpenAI(timeout=45.0) 与 openai SDK 默认 max_retries=2
    client = AsrClient(
        endpoint, api_key, model, timeout=45.0, max_retries=2,
        transcription_mode=asr_transcription_mode(),
    )
    transcripts: list[str] = []
    for index, (data_url, _) in enumerate(audio_inputs, start=1):
        filename, audio, mime_type = _decode_audio_data_url(data_url, index)
        cleaned = clean_model_text(await client.transcribe(audio, mime_type, filename=filename))
        if cleaned:
            transcripts.append(cleaned)
    return "。".join(transcripts)


async def synthesize_speech(text: str, voice: str | None = None) -> tuple[bytes, str, str]:
    endpoint, api_key, model, default_voice = tts_model_config()
    voice = resolve_tts_voice(voice, default_voice)
    if not endpoint or not model:
        raise RuntimeError("请配置 VOICE_TTS_ENDPOINT 和 VOICE_TTS_MODEL")
    payload: dict[str, Any] = {
        "model": model,
        "input": text,
        "response_format": "mp3",
    }
    if voice:
        payload["voice"] = voice
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=45.0) as client:
        response = await client.post(
            resolve_tts_endpoint(endpoint), headers=headers, json=payload
        )
    if response.status_code >= 400:
        try:
            body = response.json()
        except ValueError:
            body = {"message": response.text[:1500]}
        error = body.get("error", body) if isinstance(body, dict) else {}
        if isinstance(error, dict):
            detail = "; ".join(f"{key}={error[key]}" for key in ("code", "type", "message", "detail") if error.get(key))
        else:
            detail = str(error)
        headers = getattr(response, "headers", {})
        provider_request_id = headers.get("x-request-id") or headers.get("request-id") or (
            body.get("request_id") if isinstance(body, dict) else ""
        )
        diagnostic = (
            f"TTS 请求失败 (HTTP {response.status_code}); model={model}; voice={voice or '(未配置)'}; "
            f"provider_request_id={provider_request_id or '(未提供)'}; {detail or '服务未提供具体原因'}"
        )
        if api_key:
            diagnostic = diagnostic.replace(api_key, "******")
        raise RuntimeError(safe_error_detail(diagnostic))
    if not response.content:
        raise RuntimeError(f"TTS 没有返回音频 (HTTP {response.status_code}); model={model}; voice={voice or '(未配置)'}")
    return response.content, "audio/mpeg", model
