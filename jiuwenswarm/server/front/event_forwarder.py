# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Front-owned Gateway stream writer.

Runtime must not own the Gateway socket. Phase 1 still lets the in-process
backend attach the same connection for send_push compatibility, but Front
writes control/health/warming frames through this forwarder.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from jiuwenswarm.common.log_context import log_request_scope
from jiuwenswarm.server.ws_send import send_wire_payload

logger = logging.getLogger(__name__)


class EventForwarder:
    """Send already-encoded E2A frames on the Front-owned connection."""

    def __init__(self) -> None:
        self._ws: Any = None
        self._send_lock: asyncio.Lock | None = None
        self._lock_wait_seconds = self._ws_send_seconds = 0.0

    def diagnostics(self) -> dict[str, float]:
        return {
            "lock_wait_seconds": self._lock_wait_seconds,
            "ws_send_seconds": self._ws_send_seconds,
        }

    def attach(self, ws: Any, send_lock: asyncio.Lock) -> None:
        self._ws = ws
        self._send_lock = send_lock

    def detach(self, ws: Any | None = None) -> None:
        if ws is not None and self._ws is not ws:
            return
        self._ws = None
        self._send_lock = None

    @property
    def current_ws(self) -> Any:
        return self._ws

    @property
    def current_send_lock(self) -> asyncio.Lock | None:
        return self._send_lock

    async def send(
        self, payload: dict[str, Any], *, ws: Any = None, send_lock: Any = None
    ) -> bool:
        # Logs written while this frame is sent carry the ids of its request.
        with log_request_scope(payload.get("session_id"), payload.get("request_id")):
            return await self._send(payload, ws=ws, send_lock=send_lock)

    async def _send(
        self, payload: dict[str, Any], *, ws: Any = None, send_lock: Any = None
    ) -> bool:
        target_ws = ws if ws is not None else self._ws
        lock = send_lock if send_lock is not None else self._send_lock
        if target_ws is None or lock is None:
            logger.warning(
                "[Front] response_not_sent reason=no_gateway request_id=%s session_id=%s sequence=%s",
                payload.get("request_id"), payload.get("session_id"), payload.get("sequence"),
            )
            return False
        started = time.monotonic()
        acquired = 0.0
        try:
            async with lock:
                acquired = time.monotonic()
                send_frame = getattr(target_ws, "send_e2a_frame", None)
                if send_frame is not None:
                    delivered = await send_frame(payload)
                else:
                    delivered = await send_wire_payload(target_ws, payload)
                streaming = bool(payload.get("is_stream") or payload.get("is_complete") is not None)
                if not delivered or not streaming or payload.get("is_complete") is True:
                    log = logger.info if delivered else logger.warning
                    log("[Front] response_sent request_id=%s session_id=%s connection_id=%s "
                        "sequence=%s is_complete=%s delivered=%s",
                        payload.get("request_id"), payload.get("session_id"), id(target_ws),
                        payload.get("sequence"), payload.get("is_complete"), delivered)
                return delivered
        except asyncio.CancelledError:
            logger.info("[Front] response_not_sent reason=cancelled request_id=%s connection_id=%s",
                        payload.get("request_id"), id(target_ws))
            raise
        except Exception as exc:
            logger.warning("[Front] response_not_sent reason=send_failed request_id=%s connection_id=%s error_type=%s",
                           payload.get("request_id"), id(target_ws), type(exc).__name__)
            raise
        finally:
            finished = time.monotonic()
            self._lock_wait_seconds = (acquired or finished) - started
            self._ws_send_seconds = finished - acquired if acquired else 0.0
            if finished - started >= 1.0:
                logger.warning(
                    "[Front] slow Gateway send; request_id=%s lock_wait=%.3fs ws_send=%.3fs",
                    payload.get("request_id"),
                    self._lock_wait_seconds,
                    self._ws_send_seconds,
                )
