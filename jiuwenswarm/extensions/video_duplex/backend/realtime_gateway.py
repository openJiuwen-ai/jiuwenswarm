# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Authenticated WebSocket relays for Qwen-Omni and Doubao Seed-Realtime."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
import logging
import importlib
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState
import websockets
from websockets.exceptions import ConnectionClosed


logger = logging.getLogger(__name__)


async def _send_gateway_error(websocket: WebSocket, code: str, message: str) -> None:
    if websocket.client_state == WebSocketState.DISCONNECTED:
        return
    try:
        await websocket.send_text(json.dumps({
            "type": "error",
            "error": {"code": code, "message": message},
        }, ensure_ascii=False))
    except (RuntimeError, WebSocketDisconnect):
        return


def _safe_upstream_error(exc: BaseException, api_key: str) -> str:
    message = str(exc).strip() or type(exc).__name__
    if api_key:
        message = message.replace(api_key, "******")
    return message[:1_000]


def realtime_upstream_error(event: object, api_key: str) -> tuple[str, str] | None:
    """Read Realtime errors and untyped Model Studio authorization failures."""
    if not isinstance(event, dict):
        return None
    if event.get("type") == "error":
        error = event.get("error")
    elif not event.get("type") and event.get("code") and event.get("message"):
        error = event
    else:
        return None
    if not isinstance(error, dict):
        return None
    code = str(error.get("code") or error.get("type") or "realtime_upstream_error")
    message = str(error.get("message") or "The provider rejected the session")
    return code, _safe_upstream_error(RuntimeError(f"{code}: {message}"), api_key)


async def _relay_browser_to_upstream(websocket: WebSocket, upstream: object) -> None:
    while True:
        message = await websocket.receive()
        message_type = message.get("type")
        if message_type == "websocket.disconnect":
            return
        text = message.get("text")
        data = message.get("bytes")
        if text is not None:
            await upstream.send(text)  # type: ignore[attr-defined]
        elif data is not None:
            await upstream.send(data)  # type: ignore[attr-defined]


async def _relay_upstream_to_browser(websocket: WebSocket, upstream: object, api_key: str = "") -> None:
    async for message in upstream:  # type: ignore[attr-defined]
        if isinstance(message, bytes):
            await websocket.send_bytes(message)
        else:
            try:
                event = json.loads(message)
            except json.JSONDecodeError:
                event = None
            error = realtime_upstream_error(event, api_key)
            if error and not event.get("type"):
                # Preserve the cause before the provider aborts its socket.
                await _send_gateway_error(websocket, error[0], error[1])
                logger.warning("Realtime upstream rejected session code=%s", error[0])
                continue
            if error and api_key:
                message = message.replace(api_key, "******")
            await websocket.send_text(message)


PROVIDER_MODULES = {
    "qwen_omni": ".qwen_omni_gateway",
    "doubao": ".doubao_realtime",
    "vllm_omni_ws": ".duplex_session_bridge",
}


def available_providers():
    result = {}
    for name, path in PROVIDER_MODULES.items():
        module_name = __package__ + path
        try:
            result[name] = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise  # A broken installed provider must not look uninstalled.
    return result


def get_provider(name):
    path = PROVIDER_MODULES.get(name)
    if path is None:
        raise ValueError(f"Unknown realtime provider: {name}")
    module_name = __package__ + path
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:
            raise
        raise ValueError(f"Realtime provider is not installed: {name}") from exc


async def check_realtime_connection(connection: dict) -> None:
    """Probe a JSON Realtime handshake using provider-owned settings."""
    async with websockets.connect(
        connection["url"], additional_headers=connection["headers"],
        open_timeout=10, close_timeout=1,
    ) as socket:
        await socket.send(json.dumps(connection["initialize"]))
        while True:
            event = json.loads(await socket.recv())
            error = realtime_upstream_error(event, connection["key"])
            if error:
                raise ValueError(f"The provider rejected the session: {error[1]}")
            if event.get("type") == connection["ready_event"]:
                return


def build_realtime_probe_connection(connection: Mapping[str, Any]) -> dict:
    """Build a handshake dict for a saved qwen_omni / doubao connection.

    Mirrors the providers' ``connection_settings()`` from the explicit
    connection fields instead of environment settings, so the model card can
    probe the stored model. The handshake carries no audio or video data.
    """
    provider = str(connection.get("provider") or "").strip()
    api_base = str(connection.get("api_base") or "").strip()
    api_key = str(connection.get("api_key") or "").strip()
    model = str(connection.get("model_name") or "").strip()
    voice = str(connection.get("voice") or "").strip() or _default_voice(provider)
    if provider == "qwen_omni":
        parsed = urlsplit(api_base)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["model"] = model
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
        return {
            "url": url, "key": api_key,
            "headers": {"Authorization": f"Bearer {api_key}"},
            "model": model, "voice": voice,
            "initialize": {"type": "session.update", "session": {
                "modalities": ["audio", "text"], "voice": voice,
            }},
            "ready_event": "session.updated",
        }
    if provider == "doubao":
        return {
            "url": api_base, "key": api_key,
            "headers": {"X-Api-Key": api_key},
            "model": model, "voice": voice,
            "initialize": {"type": "session.create", "session": {
                "model": model,
                "audio": {
                    "input": {"format": {"type": "pcm", "rate": 16000}},
                    "output": {"format": {"type": "pcm_s16le", "rate": 24000}, "voice": voice},
                },
            }},
            "ready_event": "session.created",
        }
    raise ValueError(f"Unknown realtime provider: {provider}")


def _default_voice(provider: str) -> str:
    from jiuwenswarm.common.realtime_model_defaults import REALTIME_FIELD_DEFAULTS

    return str(REALTIME_FIELD_DEFAULTS.get(f"{provider}_voice") or "")


async def close_stateless_provider(_manager) -> None:
    """Relays release their sockets in each request and own no manager resources."""


async def close_provider_resources(manager) -> None:
    """Finish every installed provider's cleanup, including when one fails."""
    providers = available_providers()
    results = await asyncio.gather(
        *(provider.close(manager) for provider in providers.values()), return_exceptions=True,
    )
    failures = [result for result in results if isinstance(result, BaseException)]
    for name, result in zip(providers, results):
        if isinstance(result, BaseException):
            logger.error("Realtime provider cleanup failed: %s (%s)", name, type(result).__name__)
    if failures:
        raise failures[0]


async def serve_realtime_websocket(websocket: WebSocket, adapter) -> None:
    await websocket.accept()
    provider, label = adapter.ERROR_PREFIX, adapter.LABEL
    try:
        connection = adapter.connection_settings()
        key, upstream_url, headers = connection["key"], connection["url"], connection["headers"]
    except ValueError as exc:
        await _send_gateway_error(websocket, f"{provider}_gateway_config_error", str(exc))
        await websocket.close(code=1008, reason=f"{label} gateway is not configured")
        return

    close_code, close_reason = 1000, ""
    try:
        async with websockets.connect(
            upstream_url,
            additional_headers=headers,
            open_timeout=15,
            close_timeout=5,
            ping_interval=20,
            ping_timeout=30,
            max_size=8 * 1024 * 1024,
        ) as upstream:
            logger.info("%s relay connected", label)
            browser_task = asyncio.create_task(_relay_browser_to_upstream(websocket, upstream))
            upstream_task = asyncio.create_task(_relay_upstream_to_browser(websocket, upstream, key))
            tasks = {browser_task, upstream_task}
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.cancelled():
                        continue
                    exception = task.exception()
                    if exception is not None:
                        raise exception
                close_code = getattr(upstream, "close_code", None) or 1000
                close_reason = getattr(upstream, "close_reason", "") or ""
                if upstream_task in done and browser_task not in done:
                    message = _safe_upstream_error(
                        RuntimeError(f"{label} 连接已关闭（{close_code}）：{close_reason or '服务端未提供具体原因'}"),
                        key,
                    )
                    await _send_gateway_error(websocket, f"{provider}_gateway_upstream_closed", message)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except ConnectionClosed as exc:
        close_code = exc.rcvd.code if exc.rcvd else 1011
        close_reason = exc.rcvd.reason if exc.rcvd else "Upstream disconnected without a close frame"
        await _send_gateway_error(
            websocket, f"{provider}_gateway_upstream_closed", _safe_upstream_error(exc, key)
        )
    except WebSocketDisconnect:
        return
    except Exception as exc:  # noqa: BLE001 - isolate one upstream session
        message = _safe_upstream_error(exc, key)
        logger.warning("%s relay failed: %s", label, message)
        await _send_gateway_error(websocket, f"{provider}_gateway_upstream_error", message)
        close_code, close_reason = 1011, f"{label} upstream connection failed"
    finally:
        close_reason = _safe_upstream_error(Exception(close_reason), key) if close_reason else ""
        logger.info("%s relay closed code=%s reason=%s", label, close_code, close_reason)
        if close_code in {1004, 1005, 1006, 1015}:
            close_reason = f"Upstream close {close_code}: {close_reason}"
            close_code = 1011
        close_reason = close_reason.encode("utf-8")[:123].decode("utf-8", errors="ignore")
        if websocket.client_state != WebSocketState.DISCONNECTED:
            try:
                await websocket.close(code=close_code, reason=close_reason)
            except (RuntimeError, WebSocketDisconnect):
                pass
