# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connectivity probe for multimodal models (reachability + API key only).

``multimodal.models.test_connection`` calls :func:`probe_multimodal_connection`
with the ``connection`` of the model being tested from the model card. The probe never runs
model inference and never sends media content:

- ``understanding`` / ``generation`` issue an authenticated
  ``GET {api_base}/models`` (the model-list endpoint; any 2xx status proves the
  service is reachable and the credential is accepted);
- ``realtime`` runs the provider's JSON session handshake via
  ``realtime_gateway.check_realtime_connection`` (qwen_omni / doubao) or the
  vLLM-Omni duplex handshake, without audio or video data.

Failures map to stable ``MultimodalError`` codes so the frontend can translate
them through ``settingsPanel.multimodal.errors.*``:

- ``MM_TEST_UNREACHABLE`` — DNS, connection, or timeout failure;
- ``MM_TEST_AUTH_FAILED`` — HTTP 401/403 or provider-rejected session;
- ``MM_TEST_UNSUPPORTED`` — service reachable but the endpoint/status does not
  allow verification (for example no ``/models`` endpoint);
- ``MM_VALIDATION_FAILED`` — invalid ``purpose`` or ``connection`` fields.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from jiuwenswarm.common.multimodal_models import MultimodalError

logger = logging.getLogger(__name__)

PURPOSES = ("understanding", "generation", "realtime")
REALTIME_PROVIDERS = ("qwen_omni", "doubao", "vllm_omni_ws")
PROBE_TIMEOUT_SECONDS = 15.0

_HTTP_BASE_RE = re.compile(r"^https?://", re.IGNORECASE)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _validate_probe_params(purpose: Any, connection: Any) -> dict[str, str]:
    """Validate the connection fields required by the probe."""
    if not isinstance(purpose, str) or purpose not in PURPOSES or not isinstance(connection, Mapping):
        raise MultimodalError("MM_VALIDATION_FAILED")
    fields = {
        "provider": _clean(connection.get("provider")),
        "protocol": _clean(connection.get("protocol")),
        "api_base": _clean(connection.get("api_base")),
        "api_key": _clean(connection.get("api_key")),
        "model_name": _clean(connection.get("model_name")),
        "voice": _clean(connection.get("voice")),
    }
    if purpose == "realtime":
        if fields["provider"] not in REALTIME_PROVIDERS:
            raise MultimodalError("MM_VALIDATION_FAILED")
        try:
            endpoint = urlsplit(fields["api_base"])
        except ValueError:  # e.g. an invalid IPv6 bracket in the netloc
            raise MultimodalError("MM_VALIDATION_FAILED") from None
        if endpoint.scheme not in {"ws", "wss"} or not endpoint.hostname:
            raise MultimodalError("MM_VALIDATION_FAILED")
        if endpoint.username is not None or endpoint.password is not None:
            raise MultimodalError("MM_VALIDATION_FAILED")
        if not fields["model_name"]:
            raise MultimodalError("MM_VALIDATION_FAILED")
        if fields["provider"] != "vllm_omni_ws" and not fields["api_key"]:
            raise MultimodalError("MM_VALIDATION_FAILED")
        return fields
    if not _HTTP_BASE_RE.match(fields["api_base"]):
        raise MultimodalError("MM_VALIDATION_FAILED")
    try:
        endpoint = urlsplit(fields["api_base"])
    except ValueError:
        raise MultimodalError("MM_VALIDATION_FAILED") from None
    if endpoint.scheme not in {"http", "https"} or not endpoint.hostname:
        raise MultimodalError("MM_VALIDATION_FAILED")
    optional_credentials = purpose == "generation" and fields["protocol"] == "vllm-omni"
    if not optional_credentials and (not fields["api_key"] or not fields["model_name"]):
        raise MultimodalError("MM_VALIDATION_FAILED")
    if not fields["provider"]:
        fields["provider"] = "OpenAI"
    return fields


async def _resolve_probe_api_key(
    raw_key: str,
    *,
    api_base: str,
    model_name: str,
    params: Mapping[str, Any],
) -> str:
    """Resolve ``sg://`` / ``exec:`` credential references before probing."""
    if not raw_key:
        return ""
    from jiuwenswarm.common.config_panel.models_handlers import resolve_validate_api_key
    from jiuwenswarm.common.credentials.resolver import is_reference
    from jiuwenswarm.common.security.security_gateway import is_secret_reference

    if not (is_reference(raw_key) or is_secret_reference(raw_key)):
        return raw_key
    resolved = await resolve_validate_api_key(
        raw_key, api_base=api_base, model=model_name, params=dict(params),
    )
    if not resolved:
        logger.info("multimodal connection probe credential reference failed to resolve")
        raise MultimodalError("MM_TEST_AUTH_FAILED")
    return resolved


def _http_get_status(url: str, headers: dict[str, str], timeout: float) -> int:
    response = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=False)
    return response.status_code


async def _probe_http_connection(
    api_base: str,
    api_key: str,
    *,
    provider: str = "OpenAI",
    protocol: str = "",
) -> None:
    """Probe an OpenAI/Anthropic-style HTTP endpoint with an authenticated GET."""
    from jiuwenswarm.common.config_panel.models_handlers import (
        MODEL_LIST_TIMEOUT_SECONDS,
        build_model_list_request,
    )

    model_provider = provider or ("anthropic" if protocol.lower() == "anthropic" else "OpenAI")
    url, headers = build_model_list_request(api_base, model_provider, api_key)
    try:
        status_code = await asyncio.to_thread(
            _http_get_status, url, headers, MODEL_LIST_TIMEOUT_SECONDS,
        )
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        logger.info("multimodal connection probe unreachable: %s", type(exc).__name__)
        raise MultimodalError("MM_TEST_UNREACHABLE") from None
    if 200 <= status_code < 300:
        return
    if status_code in (401, 403):
        raise MultimodalError("MM_TEST_AUTH_FAILED")
    raise MultimodalError("MM_TEST_UNSUPPORTED")


def _realtime_error_code(exc: BaseException) -> str:
    import websockets.exceptions

    if isinstance(exc, (TimeoutError, OSError)):
        return "MM_TEST_UNREACHABLE"
    if isinstance(exc, websockets.exceptions.InvalidStatus):
        response = getattr(exc, "response", None)
        return "MM_TEST_AUTH_FAILED" if getattr(response, "status_code", None) in (401, 403) else "MM_TEST_UNSUPPORTED"
    if isinstance(exc, websockets.exceptions.ConnectionClosed):
        return "MM_TEST_UNREACHABLE"
    if isinstance(exc, ValueError):
        text = str(exc)
        if "rejected the session" in text:
            return "MM_TEST_AUTH_FAILED"
        if "closed before confirming" in text:
            return "MM_TEST_UNREACHABLE"
        return "MM_TEST_UNSUPPORTED"
    return "MM_TEST_UNREACHABLE"


async def _probe_realtime_connection(fields: Mapping[str, str]) -> None:
    """Run the realtime provider's session handshake without media data."""
    provider = fields["provider"]
    try:
        from jiuwenswarm.extensions.video_duplex.backend import realtime_gateway

        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            if provider == "vllm_omni_ws":
                from jiuwenswarm.extensions.video_duplex.backend import duplex_session_bridge
                from jiuwenswarm.extensions.video_duplex.backend.tool_adapters.vllm_omni import (
                    VllmOmniConfig,
                )

                config = VllmOmniConfig(
                    url=fields["api_base"],
                    model=fields["model_name"],
                    api_key=fields["api_key"],
                )
                await duplex_session_bridge.check_connection_for(config)
            else:
                probe_connection = realtime_gateway.build_realtime_probe_connection(dict(fields))
                await realtime_gateway.check_realtime_connection(probe_connection)
    except MultimodalError:
        raise
    except Exception as exc:  # noqa: BLE001 - map every transport/protocol error to a stable code
        code = _realtime_error_code(exc)
        logger.info(
            "multimodal realtime probe failed: provider=%s code=%s error=%s",
            provider, code, type(exc).__name__,
        )
        raise MultimodalError(code) from None


async def probe_multimodal_connection(purpose: str, connection: dict[str, Any]) -> None:
    """Probe a multimodal connection; raise ``MultimodalError`` on failure.

    Args:
        purpose: ``understanding``, ``generation``, or ``realtime``.
        connection: Connection fields of the model under test. The probe is
            read-only and never writes configuration or catalogue state.
    """
    fields = _validate_probe_params(purpose, connection)
    try:
        api_key = await _resolve_probe_api_key(
            fields["api_key"],
            api_base=fields["api_base"],
            model_name=fields["model_name"],
            params=connection,
        )
    except MultimodalError:
        raise
    except Exception:  # noqa: BLE001 - treat a broken credential reference as auth failure
        logger.info("multimodal connection probe credential resolution failed")
        raise MultimodalError("MM_TEST_AUTH_FAILED") from None
    if purpose == "realtime":
        await _probe_realtime_connection({**fields, "api_key": api_key})
        return
    await _probe_http_connection(
        fields["api_base"], api_key,
        provider=fields["provider"], protocol=fields["protocol"],
    )
