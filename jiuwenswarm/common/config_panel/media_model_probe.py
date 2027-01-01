# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connection probe for the vector (embedding) model.

``config.validate_model`` dispatches here for the ``validate_embed`` operation.
The probe mirrors the request shape the runtime embedder uses: an
OpenAI-compatible ``POST {base_url}/embeddings`` with a tiny ``"hi"`` input,
judged on the presence of a vector in the response.

Draft fields (``api_base``, ``model``, ``api_key``) override the saved
``embed.*`` config; blank fields fall back to the saved values, so the model
card test sends no fields at all and probes the saved configuration.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.model_error_messages import user_facing_model_error

logger = logging.getLogger(__name__)

OPERATION_EMBED = "validate_embed"
PROBE_OPERATIONS = frozenset({OPERATION_EMBED})

EMBED_TIMEOUT_SECONDS = 30.0


class MediaProbeError(Exception):
    """A probe failure whose message is safe to show to the user."""

    def __init__(self, message: str, *, code: str = "LLM_ERROR") -> None:
        super().__init__(message)
        self.code = code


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


def build_embed_probe_request(api_base: str, api_key: str, model: str) -> httpx.Request:
    """OpenAI-compatible embedding request matching the core memory embedder."""
    payload = {"model": model, "input": ["hi"], "encoding_format": "float"}
    return httpx.Request(
        "POST",
        f"{normalize_embed_api_base(api_base)}/embeddings",
        headers={**_auth_headers(api_key), "Content-Type": "application/json"},
        content=json.dumps(payload).encode("utf-8"),
    )


def send_probe_request(request: httpx.Request, *, timeout: float) -> httpx.Response:
    """Send one probe request synchronously (call via ``asyncio.to_thread``)."""
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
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
# connection resolution and probe
# --------------------------------------------------------------------------- #


def _clean_str(value: Any) -> str:
    return str(value or "").strip()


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


async def _send_probe(
    request: httpx.Request,
    api_key: str,
    *,
    timeout: float,
) -> httpx.Response:
    try:
        return await asyncio.to_thread(
            send_probe_request,
            request,
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[config.validate_model] probe request failed: %s", exc)
        raise MediaProbeError(_sanitize_detail(str(exc) or type(exc).__name__, api_key)) from None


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
        api_key, timeout=EMBED_TIMEOUT_SECONDS,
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
    """Run the vector model connection probe for ``config.validate_model``."""
    try:
        if operation == OPERATION_EMBED:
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
