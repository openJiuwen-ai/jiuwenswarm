# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connection probes for multimodal (vision/audio) and embedding models.

``config.validate_model`` dispatches here for the ``validate_vision``,
``validate_audio`` and ``validate_embed`` operations. Each probe mirrors the
request shape the runtime uses for that modality, so a passing probe means the
saved or draft connection works where it is actually called:

- vision: a chat completion carrying a small solid-color PNG; the reply must
  name the color, so a gateway that silently drops the image fails the probe;
- audio: a short synthesized beep sent to ``/audio/transcriptions`` (models
  with a dedicated transcription endpoint) or as ``input_audio`` inside a chat
  completion, judged on HTTP acceptance alone because a tone has no speech;
  the chat payload carries raw base64 like the runtime and falls back to a
  ``data:audio/wav;base64,...`` value when the gateway rejects the raw form;
- embed: an OpenAI-compatible ``/embeddings`` request, judged on the presence
  of a vector in the response.

Parameters carry either a stored ``model_id`` (multimodal catalogue entry) or
draft connection fields (``api_base``, ``api_key``, ``model``,
``model_provider``, ``endpoint_profile``, ``vendor_key``). Draft values
override the stored ones; a blank draft ``api_key`` keeps the stored key, which
matches the edit dialog leaving the key field empty to keep it unchanged. The
embed probe falls back to the saved ``embed.*`` config the same way.
"""

from __future__ import annotations

import array
import asyncio
import base64
import io
import json
import logging
import math
import struct
import wave
import zlib
from collections.abc import Mapping
from typing import Any

import httpx

from jiuwenswarm.common.config import coerce_config_bool, get_config
from jiuwenswarm.common.model_error_messages import user_facing_model_error

logger = logging.getLogger(__name__)

OPERATION_VISION = "validate_vision"
OPERATION_AUDIO = "validate_audio"
OPERATION_EMBED = "validate_embed"
PROBE_OPERATIONS = frozenset({OPERATION_VISION, OPERATION_AUDIO, OPERATION_EMBED})

PROBE_TIMEOUT_SECONDS = 25.0
EMBED_TIMEOUT_SECONDS = 30.0
# Reasoning vision models spend the first allowance on thinking; retry with
# larger budgets until the visible answer (the color word) fits.
VISION_PROBE_TOKEN_LIMITS = (64, 256, 1024)

# Mirrors ``openjiuwen.harness.tools.multimodal.audio``: the runtime routes
# these model names to the dedicated ``/audio/transcriptions`` upload endpoint
# and every other audio model through a chat completion with ``input_audio``.
DEFAULT_TRANSCRIPTION_ENDPOINT_MODELS = frozenset({
    "funaudiollm/sensevoicesmall",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
    "whisper-1",
})

VISION_PROBE_PROMPT = "What color is this image? Answer with a single English word."
VISION_PROBE_RGBA = (255, 0, 0, 255)
VISION_PROBE_SIZE = 32
VISION_PROBE_EXPECTED_TOKENS = ("red", "红")

_AUDIO_PROBE_SYSTEM_PROMPT = "You are a helpful assistant specializing in audio analysis."
_AUDIO_PROBE_PROMPT = (
    "Answer the following question based on the given audio information:\n\n"
    "What do you hear in this audio? Reply with one word."
)


class MediaProbeError(Exception):
    """A probe failure whose message is safe to show to the user."""

    def __init__(self, message: str, *, code: str = "LLM_ERROR") -> None:
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# probe payload generation (stdlib only)
# --------------------------------------------------------------------------- #


def build_solid_png(
    size: int = VISION_PROBE_SIZE,
    rgba: tuple[int, int, int, int] = VISION_PROBE_RGBA,
) -> bytes:
    """Build a valid single-color RGBA PNG without third-party image libraries."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes(rgba) * size for _ in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def build_vision_probe_messages() -> list[dict[str, Any]]:
    """Chat messages carrying a tiny red PNG for the vision probe."""
    encoded = base64.b64encode(build_solid_png()).decode("ascii")
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": VISION_PROBE_PROMPT},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                },
            ],
        }
    ]


def vision_probe_matches(content: str) -> bool:
    """Whether a vision probe reply actually saw the red test image."""
    lowered = str(content or "").lower()
    return any(token in lowered for token in VISION_PROBE_EXPECTED_TOKENS)


def build_beep_wav(seconds: float = 0.2, rate: int = 8000, freq: float = 440.0) -> bytes:
    """Build a short mono 16-bit PCM tone WAV without third-party audio libraries."""
    frame_count = max(1, int(rate * seconds))
    samples = array.array(
        "h",
        (
            int(8000 * math.sin(2 * math.pi * freq * index / rate))
            for index in range(frame_count)
        ),
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(samples.tobytes())
    return buffer.getvalue()


def _load_transcription_endpoint_models() -> frozenset[str]:
    try:
        from openjiuwen.harness.tools.multimodal.audio import (
            OPENAI_TRANSCRIPTION_ENDPOINT_MODELS,
        )
    except Exception:  # noqa: BLE001 - keep probing with the mirrored set
        logger.debug("openjiuwen audio module unavailable, using mirrored probe model set")
        return DEFAULT_TRANSCRIPTION_ENDPOINT_MODELS
    return frozenset(str(name).strip().lower() for name in OPENAI_TRANSCRIPTION_ENDPOINT_MODELS)


TRANSCRIPTION_ENDPOINT_MODELS = _load_transcription_endpoint_models()


def uses_transcription_endpoint(model_name: str) -> bool:
    """Whether the runtime sends this audio model to ``/audio/transcriptions``."""
    return str(model_name or "").strip().lower() in TRANSCRIPTION_ENDPOINT_MODELS


def normalize_embed_api_base(api_base: str) -> str:
    """Normalize an embedding base URL so ``/embeddings`` is appended exactly once.

    The vector model form accepts both ``https://host/v1`` and the full
    ``https://host/v1/embeddings`` (the runtime embedder strips the suffix
    itself); the probe mirrors that so either form probes the same endpoint.
    """
    url = str(api_base or "").strip().rstrip("/")
    lowered = url.lower()
    for suffix in ("/embeddings", "/embedding"):
        if lowered.endswith(suffix):
            return url[: -len(suffix)].rstrip("/")
    return url


# --------------------------------------------------------------------------- #
# request builders
# --------------------------------------------------------------------------- #


def _auth_headers(api_key: str) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def build_audio_chat_probe_payload(model: str, *, data_url: bool = False) -> dict[str, Any]:
    """Chat completion body with an inline WAV for audio understanding models.

    Raw base64 matches the OpenAI ``input_audio`` spec and the runtime; some
    OpenAI-compatible gateways (DashScope compatible mode) instead require a
    ``data:audio/wav;base64,...`` URL, which ``data_url=True`` produces.
    """
    encoded = base64.b64encode(build_beep_wav()).decode("ascii")
    if data_url:
        encoded = f"data:audio/wav;base64,{encoded}"
    return {
        "model": model,
        "max_tokens": 16,
        "messages": [
            {"role": "system", "content": _AUDIO_PROBE_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _AUDIO_PROBE_PROMPT},
                    {
                        "type": "input_audio",
                        "input_audio": {"data": encoded, "format": "wav"},
                    },
                ],
            },
        ],
    }


def build_audio_transcription_request(api_base: str, api_key: str, model: str) -> httpx.Request:
    """Multipart transcription upload request with a synthesized WAV file."""
    return httpx.Request(
        "POST",
        f"{api_base.rstrip('/')}/audio/transcriptions",
        headers=_auth_headers(api_key),
        data={"model": model},
        files={"file": ("probe.wav", build_beep_wav(), "audio/wav")},
    )


def build_audio_chat_request(
    api_base: str, api_key: str, model: str, *, data_url: bool = False,
) -> httpx.Request:
    payload = build_audio_chat_probe_payload(model, data_url=data_url)
    return httpx.Request(
        "POST",
        f"{api_base.rstrip('/')}/chat/completions",
        headers={**_auth_headers(api_key), "Content-Type": "application/json"},
        content=json.dumps(payload).encode("utf-8"),
    )


def build_embed_probe_request(api_base: str, api_key: str, model: str) -> httpx.Request:
    """OpenAI-compatible embedding request matching the core memory embedder."""
    payload = {"model": model, "input": ["hi"], "encoding_format": "float"}
    return httpx.Request(
        "POST",
        f"{normalize_embed_api_base(api_base)}/embeddings",
        headers={**_auth_headers(api_key), "Content-Type": "application/json"},
        content=json.dumps(payload).encode("utf-8"),
    )


def send_probe_request(request: httpx.Request, *, verify: bool = True, timeout: float) -> httpx.Response:
    """Send one probe request synchronously (call via ``asyncio.to_thread``)."""
    with httpx.Client(verify=verify, timeout=timeout, follow_redirects=False) as client:
        return client.send(request)


# --------------------------------------------------------------------------- #
# response checks
# --------------------------------------------------------------------------- #


def _sanitize_detail(message: str, api_key: str) -> str:
    from jiuwenswarm.common.config_panel.models_handlers import _redact_probe_error

    text = str(message or "").strip()
    if not text:
        return text
    return _redact_probe_error(user_facing_model_error(text), api_key)


def response_error_detail(response: httpx.Response) -> str:
    """Extract a short error detail from a non-200 probe response."""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("code") or "")
        elif error:
            detail = str(error)
        if not detail:
            detail = str(body.get("message") or body.get("detail") or "")
    if not detail:
        try:
            detail = response.text
        except Exception:  # noqa: BLE001 - unreadable body degrades to the status line
            detail = ""
    detail = " ".join(detail.split())
    if len(detail) > 200:
        detail = detail[:199] + "…"
    return f"HTTP {response.status_code}: {detail}" if detail else f"HTTP {response.status_code}"


def check_audio_probe_response(response: httpx.Response, *, model: str) -> None:
    """Judge an audio probe response.

    A transcription endpoint returns 200 with an empty transcript for a tone,
    so HTTP acceptance is the whole criterion there. The chat path additionally
    requires a non-empty ``choices`` list.
    """
    if response.status_code != 200:
        raise MediaProbeError(response_error_detail(response))
    if uses_transcription_endpoint(model):
        return
    try:
        payload = response.json()
    except ValueError:
        raise MediaProbeError("audio chat response was not valid JSON") from None
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        raise MediaProbeError("audio chat response contained no choices")


def check_embed_probe_response(response: httpx.Response) -> None:
    """Judge an embedding probe response: 200 with one non-empty vector."""
    if response.status_code != 200:
        raise MediaProbeError(response_error_detail(response))
    try:
        payload = response.json()
    except ValueError:
        raise MediaProbeError("embedding response was not valid JSON") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data:
        raise MediaProbeError("embedding response contained no data")
    first = data[0]
    embedding = first.get("embedding") if isinstance(first, dict) else None
    if not isinstance(embedding, list) or not embedding:
        raise MediaProbeError("embedding response contained no vector")


# --------------------------------------------------------------------------- #
# connection resolution
# --------------------------------------------------------------------------- #


def _clean_str(value: Any) -> str:
    return str(value or "").strip()


def _load_stored_multimodal_connection(model_id: str) -> dict[str, str]:
    """Return the saved multimodal catalogue connection, keys decrypted."""
    from jiuwenswarm.common.multimodal_models import MultimodalError
    from jiuwenswarm.common.multimodal_store import MultimodalStore

    try:
        stored = MultimodalStore().read(model_id)
    except MultimodalError as exc:
        message = {
            "MM_MODEL_NOT_FOUND": "the saved model does not exist; reopen the settings page",
            "MM_NOT_CONFIGURED": "no multimodal model is configured",
        }.get(str(exc), "the saved model configuration could not be read")
        raise MediaProbeError(message, code="BAD_REQUEST") from None
    model = stored.get("model") if isinstance(stored, dict) else None
    connection = model.get("connection") if isinstance(model, dict) else None
    if not isinstance(connection, dict):
        raise MediaProbeError("the saved model configuration could not be read", code="BAD_REQUEST")
    return {
        "api_base": _clean_str(connection.get("api_base")),
        "api_key": _clean_str(connection.get("api_key")),
        "model": _clean_str(connection.get("model_name")),
        "provider": _clean_str(connection.get("provider")),
        "endpoint_profile": _clean_str(connection.get("endpoint_profile")),
        "vendor_key": _clean_str(connection.get("vendor_key")),
    }


def resolve_probe_connection(params: Mapping[str, Any]) -> dict[str, str]:
    """Resolve the vision/audio connection to probe from stored and draft fields."""
    model_id = _clean_str(params.get("model_id"))
    connection = _load_stored_multimodal_connection(model_id) if model_id else {
        "api_base": "",
        "api_key": "",
        "model": "",
        "provider": "",
        "endpoint_profile": "",
        "vendor_key": "",
    }
    draft_fields = (
        ("api_base", ("api_base",)),
        ("api_key", ("api_key",)),
        ("model", ("model", "model_name")),
        ("provider", ("model_provider", "provider")),
        ("endpoint_profile", ("endpoint_profile",)),
        ("vendor_key", ("vendor_key",)),
    )
    for target, sources in draft_fields:
        for source in sources:
            value = _clean_str(params.get(source))
            if value:
                connection[target] = value
                break
    return connection


def _stored_embed_config() -> dict[str, str]:
    try:
        config = get_config() or {}
    except Exception:  # noqa: BLE001 - a broken config surfaces as missing fields
        return {"api_base": "", "api_key": "", "model": ""}
    embed = config.get("embed") if isinstance(config, dict) else None
    if not isinstance(embed, dict):
        return {"api_base": "", "api_key": "", "model": ""}
    return {
        # config.yaml stores ``embed_base_url``; the settings form field is
        # ``embed_api_base`` (persisted as EMBED_API_BASE in .env).
        "api_base": _clean_str(
            embed.get("embed_base_url") or embed.get("embed_api_base") or embed.get("base_url")
        ),
        "api_key": _clean_str(embed.get("embed_api_key") or embed.get("api_key")),
        "model": _clean_str(embed.get("embed_model") or embed.get("model")),
    }


def _require_connection(connection: Mapping[str, str]) -> None:
    api_base = connection["api_base"]
    if not api_base or not connection["model"] or not connection["api_key"]:
        raise MediaProbeError("api_base, model, and api_key are required", code="BAD_REQUEST")
    if not api_base.startswith(("http://", "https://")):
        raise MediaProbeError("api_base must be an http(s) URL", code="BAD_REQUEST")


def _resolve_verify_ssl(params: Mapping[str, Any]) -> bool:
    if "verify_ssl" in params:
        return coerce_config_bool(params.get("verify_ssl"), True)
    return True


def _normalize_media_provider(provider: str) -> str:
    from openjiuwen.core.foundation.llm import ProviderType

    from jiuwenswarm.common.config_panel.models_handlers import normalize_provider_value

    normalized = normalize_provider_value(provider) or "OpenAI"
    valid = {item.value for item in ProviderType}
    # Understanding connections only speak the OpenAI-compatible protocol; an
    # unrecognised stored label must not fail the probe on provider lookup.
    return normalized if normalized in valid else "OpenAI"


# --------------------------------------------------------------------------- #
# probes
# --------------------------------------------------------------------------- #


async def _probe_vision(params: Mapping[str, Any]) -> None:
    from openjiuwen.core.foundation.llm import Model
    from openjiuwen.core.foundation.llm.schema.config import ModelRequestConfig

    from jiuwenswarm.common.config_panel import models_handlers
    from jiuwenswarm.common.model_config_validation import probe_model_connection

    connection = resolve_probe_connection(params)
    _require_connection(connection)
    api_base = connection["api_base"].rstrip("/")
    model_name = connection["model"]
    api_key = await models_handlers.resolve_validate_api_key(
        connection["api_key"], api_base=api_base, model=model_name, params=dict(params),
    )
    if not api_key:
        raise MediaProbeError("the api_key failed to resolve; check the configured reference", code="BAD_REQUEST")
    provider = _normalize_media_provider(connection["provider"])
    endpoint_profile = connection["endpoint_profile"] or (
        models_handlers.resolve_validate_endpoint_profile(dict(params), {}, api_base) or ""
    )
    model_client_config = models_handlers.build_probe_model_client_config(
        provider,
        api_key,
        api_base,
        endpoint_profile=endpoint_profile,
        verify_ssl=_resolve_verify_ssl(params),
        vendor_key=connection["vendor_key"],
    )
    llm = Model(
        model_config=ModelRequestConfig(model_name=model_name),
        model_client_config=model_client_config,
    )
    try:
        result = await probe_model_connection(
            llm,
            token_limits=VISION_PROBE_TOKEN_LIMITS,
            messages=build_vision_probe_messages(),
            require_content=True,
            timeout_seconds=PROBE_TIMEOUT_SECONDS,
            log_context="config.validate_model.vision",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config.validate_model] vision probe failed: %s", exc)
        if "Empty response" in str(exc):
            raise MediaProbeError(
                "the model returned no visible answer within the token budget "
                "(it may spend the budget on reasoning); check that it supports image input",
            ) from None
        raise MediaProbeError(
            models_handlers._redact_probe_error(user_facing_model_error(exc, api_base=api_base), api_key),
        ) from None
    if not vision_probe_matches(result.content):
        reply = " ".join(str(result.content or "").split())[:100]
        raise MediaProbeError(
            f"the model answered {reply!r} instead of naming the test image color; "
            "it may not support image input",
        )


async def _send_probe(
    request: httpx.Request,
    params: Mapping[str, Any],
    api_key: str,
    *,
    timeout: float,
) -> httpx.Response:
    try:
        return await asyncio.to_thread(
            send_probe_request,
            request,
            verify=_resolve_verify_ssl(params),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config.validate_model] probe request failed: %s", exc)
        raise MediaProbeError(_sanitize_detail(str(exc) or type(exc).__name__, api_key)) from None


async def _probe_audio(params: Mapping[str, Any]) -> None:
    from jiuwenswarm.common.config_panel import models_handlers

    connection = resolve_probe_connection(params)
    _require_connection(connection)
    api_base = connection["api_base"].rstrip("/")
    model_name = connection["model"]
    api_key = await models_handlers.resolve_validate_api_key(
        connection["api_key"], api_base=api_base, model=model_name, params=dict(params),
    )
    if not api_key:
        raise MediaProbeError("the api_key failed to resolve; check the configured reference", code="BAD_REQUEST")
    if uses_transcription_endpoint(model_name):
        response = await _send_probe(
            build_audio_transcription_request(api_base, api_key, model_name),
            params, api_key, timeout=PROBE_TIMEOUT_SECONDS,
        )
    else:
        response = await _send_probe(
            build_audio_chat_request(api_base, api_key, model_name),
            params, api_key, timeout=PROBE_TIMEOUT_SECONDS,
        )
        if response.status_code == 400:
            # DashScope-compatible gateways reject raw base64 in
            # input_audio.data and expect a data: URL instead.
            response = await _send_probe(
                build_audio_chat_request(api_base, api_key, model_name, data_url=True),
                params, api_key, timeout=PROBE_TIMEOUT_SECONDS,
            )
    try:
        check_audio_probe_response(response, model=model_name)
    except MediaProbeError as exc:
        raise MediaProbeError(_sanitize_detail(str(exc), api_key)) from None


async def _probe_embed(params: Mapping[str, Any]) -> None:
    from jiuwenswarm.common.config_panel import models_handlers

    stored = _stored_embed_config()
    api_base = _clean_str(params.get("api_base")) or stored["api_base"]
    model_name = _clean_str(params.get("model")) or stored["model"]
    raw_key = _clean_str(params.get("api_key")) or stored["api_key"]
    api_key = await models_handlers.resolve_validate_api_key(
        raw_key, api_base=api_base, model=model_name, params=dict(params),
    )
    if not api_base or not model_name or not api_key:
        raise MediaProbeError(
            "api_base, model, and api_key are required for the vector model", code="BAD_REQUEST",
        )
    if not api_base.startswith(("http://", "https://")):
        raise MediaProbeError("api_base must be an http(s) URL", code="BAD_REQUEST")
    response = await _send_probe(
        build_embed_probe_request(api_base, api_key, model_name),
        params, api_key, timeout=EMBED_TIMEOUT_SECONDS,
    )
    try:
        check_embed_probe_response(response)
    except MediaProbeError as exc:
        raise MediaProbeError(_sanitize_detail(str(exc), api_key)) from None


async def config_validate_media_model_handler(
    channel: Any,
    ws: Any,
    req_id: Any,
    params: dict[str, Any],
    operation: str,
) -> None:
    """Run a vision/audio/embed connection probe for ``config.validate_model``."""
    try:
        if operation == OPERATION_VISION:
            await _probe_vision(params)
        elif operation == OPERATION_AUDIO:
            await _probe_audio(params)
        elif operation == OPERATION_EMBED:
            await _probe_embed(params)
        else:
            raise MediaProbeError(f"unknown probe operation: {operation}", code="BAD_REQUEST")
    except MediaProbeError as exc:
        logger.info("[config.validate_model] %s probe failed: %s", operation, exc)
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code)
        return
    except Exception:  # noqa: BLE001 - never leak internals to the caller
        logger.exception("[config.validate_model] %s probe failed unexpectedly", operation)
        await channel.send_response(
            ws,
            req_id,
            ok=False,
            error="unexpected error while testing the connection; see the logs",
            code="INTERNAL_ERROR",
        )
        return
    await channel.send_response(ws, req_id, ok=True, payload={"ok": True, "operation": operation})
