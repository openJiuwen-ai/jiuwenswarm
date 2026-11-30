# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Authenticated WebSocket relays for Qwen-Omni and Doubao Seed-Realtime."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState
import websockets
from websockets.exceptions import ConnectionClosed

from jiuwenswarm.extensions.video_duplex.backend import doubao_realtime
from jiuwenswarm.extensions.video_duplex.backend.settings import FIELD_DEFAULTS

logger = logging.getLogger(__name__)

QWEN_OMNI_PROXY_PATH = "/ws/video/qwen-omni"


@dataclass(frozen=True)
class QwenOmniRealtimeConfig:
    upstream_url: str
    api_key: str
    model: str
    voice: str

    @classmethod
    def from_environment(cls) -> QwenOmniRealtimeConfig:
        return cls(
            upstream_url=(
                os.environ.get("QWEN_OMNI_REALTIME_URL", "").strip()
                or FIELD_DEFAULTS["qwen_omni_realtime_url"]
            ),
            api_key=os.environ.get("QWEN_OMNI_API_KEY", "").strip(),
            model=os.environ.get("QWEN_OMNI_MODEL_NAME", "").strip() or FIELD_DEFAULTS["qwen_omni_model"],
            voice=os.environ.get("QWEN_OMNI_VOICE", "").strip() or FIELD_DEFAULTS["qwen_omni_voice"],
        )

    def validate(self) -> None:
        if not self.upstream_url:
            raise ValueError("请配置 QWEN_OMNI_REALTIME_URL")
        parsed = urlsplit(self.upstream_url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.netloc:
            raise ValueError("QWEN_OMNI_REALTIME_URL 必须是有效的 ws:// 或 wss:// 地址")
        if parsed.username or parsed.password:
            raise ValueError("QWEN_OMNI_REALTIME_URL 不得包含用户名或密码")
        if not self.api_key:
            raise ValueError("请配置 QWEN_OMNI_API_KEY")
        if not self.model:
            raise ValueError("请配置 QWEN_OMNI_MODEL_NAME")

    def upstream_with_model(self) -> str:
        self.validate()
        parsed = urlsplit(self.upstream_url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["model"] = self.model
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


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


def qwen_upstream_error(event: object, api_key: str) -> tuple[str, str] | None:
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
    code = str(error.get("code") or error.get("type") or "qwen_upstream_error")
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
            error = qwen_upstream_error(event, api_key)
            if error and not event.get("type"):
                # Preserve the cause before the provider aborts its socket.
                await _send_gateway_error(websocket, error[0], error[1])
                logger.warning("Qwen-Omni upstream rejected session code=%s", error[0])
                continue
            if error and api_key:
                message = message.replace(api_key, "******")
            await websocket.send_text(message)


async def serve_qwen_omni_websocket(websocket: WebSocket) -> None:
    """Relay one browser session to Qwen-Omni without exposing its API key."""
    await _serve_realtime_websocket(websocket, doubao=False)


async def serve_doubao_websocket(websocket: WebSocket) -> None:
    """Relay one browser session to Seed-Realtime without exposing its API key."""
    await _serve_realtime_websocket(websocket, doubao=True)


async def _serve_realtime_websocket(websocket: WebSocket, *, doubao: bool) -> None:
    await websocket.accept()
    provider = "doubao" if doubao else "qwen"
    label = "Doubao Seed-Realtime" if doubao else "Qwen-Omni Realtime"
    try:
        if doubao:
            key = doubao_realtime.api_key()
            upstream_url = doubao_realtime.upstream_url()
            headers = {"X-Api-Key": key}
        else:
            config = QwenOmniRealtimeConfig.from_environment()
            upstream_url = config.upstream_with_model()
            key = config.api_key
            headers = {"Authorization": f"Bearer {key}"}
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
