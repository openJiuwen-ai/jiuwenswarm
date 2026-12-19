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
from collections import OrderedDict
from typing import Any, NamedTuple

from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY

from jiuwenswarm.server.ws_send import send_wire_payload

logger = logging.getLogger(__name__)

_RECENT_IDLE_LIMIT = 256


class _WebStatus(NamedTuple):
    key: tuple[str, str]
    revision: int
    busy: bool


def _web_status(payload: dict[str, Any]) -> _WebStatus | None:
    """Identify a committed Web state without treating a business event as an idle."""
    if payload.get("channel") != "web":
        return None
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict) or metadata.get(E2A_WIRE_SERVER_PUSH_KEY) is not True:
        return None
    body = payload.get("body")
    delta = body.get("delta") if isinstance(body, dict) else None
    if not isinstance(delta, dict) or delta.get("event_type") != "chat.processing_status":
        return None
    if delta.get("is_complete") is not True or delta.get("source") == "org_expert_direct":
        return None
    sid = payload.get("session_id")
    rid = payload.get("request_id")
    revision = delta.get("runtime_state_revision")
    busy = delta.get("is_processing")
    if not isinstance(sid, str) or not sid:
        return None
    if not isinstance(rid, str) or not rid:
        return None
    if type(revision) is not int or not isinstance(busy, bool):
        return None
    if (delta.get("request_id") or rid) != rid or (delta.get("session_id") or sid) != sid:
        return None
    return _WebStatus((sid, rid), revision, busy)


class EventForwarder:
    """Send already-encoded E2A frames on the Front-owned connection."""

    def __init__(self) -> None:
        self._ws: Any = None
        self._send_lock: asyncio.Lock | None = None
        self._lock_wait_seconds = self._ws_send_seconds = 0.0
        self._web_idles: OrderedDict[tuple[str, str], int] = OrderedDict()

    def diagnostics(self) -> dict[str, float]:
        return {
            "lock_wait_seconds": self._lock_wait_seconds,
            "ws_send_seconds": self._ws_send_seconds,
        }

    def _is_current_connection(self, ws: Any, send_lock: asyncio.Lock) -> bool:
        return ws is self._ws and send_lock is self._send_lock

    def _already_delivered_idle(self, status: _WebStatus | None) -> bool:
        if status is None or status.busy:
            return False
        return self._web_idles.get(status.key) == status.revision

    def attach(self, ws: Any, send_lock: asyncio.Lock) -> None:
        if not self._is_current_connection(ws, send_lock):
            self._web_idles.clear()
        self._ws = ws
        self._send_lock = send_lock

    def detach(self, ws: Any | None = None) -> None:
        if ws is not None and self._ws is not ws:
            return
        self._web_idles.clear()
        self._ws = None
        self._send_lock = None

    @property
    def current_ws(self) -> Any:
        return self._ws

    @property
    def current_send_lock(self) -> asyncio.Lock | None:
        return self._send_lock

    async def send(
        self, payload: dict[str, Any], *, ws: Any = None, send_lock: Any = None,
        idle_fallback: bool = False,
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
                # Only a live dispatch fallback can be redundant. Explicit recovery
                # and Worker events (which can carry sequence data) always pass.
                status = _web_status(payload) if self._is_current_connection(target_ws, lock) else None
                if idle_fallback and self._already_delivered_idle(status):
                    return True
                send_frame = getattr(target_ws, "send_e2a_frame", None)
                if send_frame is not None:
                    delivered = await send_frame(payload)
                else:
                    delivered = await send_wire_payload(target_ws, payload)
                # A reconnect can replace the socket or its lock while the send is suspended.
                if delivered and status is not None and self._is_current_connection(target_ws, lock):
                    self._web_idles.pop(status.key, None)
                    if not status.busy:
                        self._web_idles[status.key] = status.revision
                        if len(self._web_idles) > _RECENT_IDLE_LIMIT:
                            self._web_idles.popitem(last=False)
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
