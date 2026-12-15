# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep the Gateway outbound queue from dropping terminal and state frames (#8499).

``agent-gateway`` is an external package pinned in ``pyproject.toml``, but the
Gateway process is always started by JiuwenSwarm, so the two queue defects
reported in #8499 are corrected here until agent-gateway ships the fix:

1. ``WebChannel._coalesce`` only merges *adjacent* frames of one stream. Two
   sessions streaming at the same time alternate (A, B, A, B, ...) on the one
   WebSocket, so nothing coalesces and a few hundred frames per second fill the
   512-slot outbound queue. The patch drains a bounded batch and merges each
   stream independently, while still flushing before any control frame of the
   same session so per-session frame order is unchanged.
2. ``BaseWsChannel._enqueue_send`` drops *any* frame once the queue is full,
   including ``chat.final``, ``chat.processing_status`` and unary control
   responses. The patch sacrifices verbose stream deltas instead: an arriving
   ``chat.delta``/``chat.reasoning`` frame yields, and for any other frame the
   oldest queued stream delta is evicted to make room.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

_STREAM_EVENT_TYPES = frozenset({"chat.delta", "chat.reasoning"})
# The queue holds 512 frames; one drain may merge at most that many at a time.
_COALESCE_BATCH_LIMIT = 512


def _is_stream_delta_frame(frame: Any) -> bool:
    """Whether ``frame`` is merge-safe stream content (chat.delta/reasoning)."""
    if not isinstance(frame, dict) or frame.get("type") != "event":
        return False
    if frame.get("event") not in _STREAM_EVENT_TYPES:
        return False
    payload = frame.get("payload")
    return isinstance(payload, dict) and isinstance(payload.get("content"), str)


def _frame_session_id(frame: Any) -> str:
    payload = frame.get("payload") if isinstance(frame, dict) else None
    if isinstance(payload, dict) and isinstance(payload.get("session_id"), str):
        return payload["session_id"]
    return ""


def _coalesce_interleaved(self: Any, first_frame: Any, queue: asyncio.Queue) -> list[Any]:
    """Merge every stream in one drained batch, even when sessions interleave."""
    parsed = self._coalescible_stream_frame(first_frame)
    if parsed is None:
        self._consume_moa_notice(first_frame, queue)
        return [first_frame]

    entries: list[dict[str, Any]] = []
    frozen_sessions: set[str] = set()
    sentinel = False
    drained = 1

    def add_entry(frame: Any, decoded: dict[str, Any], content: str) -> None:
        entries.append({
            "frame": frame,
            "decoded": decoded,
            "content": content,
            "operation": getattr(frame, "operation", None),
            "pending": getattr(frame, "pending_count", 0),
            "session": _frame_session_id(decoded),
            "count": 1,
        })

    def find_entry(frame: Any, decoded: dict[str, Any]) -> dict[str, Any] | None:
        session = _frame_session_id(decoded)
        if session and session in frozen_sessions:
            return None
        operation = getattr(frame, "operation", None)
        for entry in entries:
            # A traced frame may only merge with the same request trace.
            if entry["operation"] is not operation:
                continue
            if self._same_stream_identity(entry["decoded"], decoded):
                return entry
        return None

    add_entry(first_frame, parsed[0], parsed[1])

    while drained < _COALESCE_BATCH_LIMIT:
        try:
            candidate = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if candidate is None:
            sentinel = True
            break
        drained += 1
        candidate_parsed = self._coalescible_stream_frame(candidate)
        if candidate_parsed is None:
            # A control/terminal frame closes the merge window of its session:
            # later deltas must not be folded into a frame delivered before it.
            self._consume_moa_notice(candidate, queue)
            session = _frame_session_id(candidate)
            if session:
                frozen_sessions.add(session)
            entries.append({
                "frame": candidate,
                "decoded": candidate,
                "content": "",
                "operation": getattr(candidate, "operation", None),
                "pending": getattr(candidate, "pending_count", 0),
                "session": session,
                "count": 1,
            })
            continue
        candidate_decoded, candidate_content = candidate_parsed
        existing = find_entry(candidate, candidate_decoded)
        if existing is None:
            add_entry(candidate, candidate_decoded, candidate_content)
            continue
        existing["content"] += candidate_content
        existing["pending"] += getattr(candidate, "pending_count", 0)
        existing["count"] += 1

    output: list[Any] = []
    for entry in entries:
        if entry["count"] == 1:
            output.append(entry["frame"])
            continue
        merged_payload = {**entry["decoded"]["payload"], "content": entry["content"]}
        if entry["operation"] is not None:
            frame = entry["frame"]
            frame["payload"] = merged_payload
            frame.pending_count = entry["pending"]
            output.append(frame)
        else:
            output.append({**entry["decoded"], "payload": merged_payload})
    if sentinel:
        output.append(None)
    return output


def _evict_one_stream_delta(queue: asyncio.Queue) -> bool:
    """Discard the oldest queued stream delta to free one slot."""
    pending: list[Any] = []
    evicted = False
    while True:
        try:
            frame = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if not evicted and _is_stream_delta_frame(frame):
            evicted = True
            operation = getattr(frame, "operation", None)
            if operation is not None:
                operation.release_delivery(reason="queue_full", count=getattr(frame, "pending_count", 1))
            continue
        pending.append(frame)
    for frame in pending:
        queue.put_nowait(frame)
    return evicted


def _enqueue_send_keep_state(self: Any, ws: Any, data: Any) -> None:
    """Enqueue one frame, never dropping state/terminal frames for stream noise."""
    data, op = self._trace_outbound_frame(ws, data)
    ws_id = getattr(ws, "_jiuwen_ws_id", "")
    queue = self._send_queues.get(ws_id)
    writer = self._writers.get(ws_id)
    if self._is_writer_unavailable(ws, queue, writer):
        if op is not None:
            op.release_delivery(reason="writer_unavailable")
        return
    try:
        queue.put_nowait(data)
        if op is not None:
            op.delivery_pending = True
        return
    except asyncio.QueueFull:
        pass

    if _is_stream_delta_frame(data):
        # Verbose content yields to state, terminal and control frames.
        if op is not None:
            op.release_delivery(reason="queue_full")
        logger.warning(
            "[%s] outbound queue full, dropping stream delta ws_id=%s", self.channel_id, ws_id,
        )
        return

    if _evict_one_stream_delta(queue):
        try:
            queue.put_nowait(data)
            if op is not None:
                op.delivery_pending = True
            logger.warning(
                "[%s] outbound queue full, evicted a stream delta to keep frame ws_id=%s",
                self.channel_id, ws_id,
            )
            return
        except asyncio.QueueFull:
            pass

    if op is not None:
        op.release_delivery(reason="queue_full")
    logger.warning("[%s] outbound queue full, dropping frame ws_id=%s", self.channel_id, ws_id)


def install_gateway_outbound_queue_patch() -> bool:
    """Install the queue fixes into the imported Gateway classes.

    Returns ``True`` when this call installed the patch and ``False`` when it
    was already installed or the Gateway package is unavailable.
    """
    try:
        from agent_gateway.channel_manager.web import web_connect
        from agent_gateway.routing import base_ws_channel
    except Exception:  # noqa: BLE001 - Gateway-only patch; other processes have no use for it
        logger.debug("[OutboundQueuePatch] agent_gateway unavailable; patch skipped", exc_info=True)
        return False

    if getattr(base_ws_channel.BaseWsChannel._enqueue_send, "_jiuwenswarm_patched", False):
        return False
    _enqueue_send_keep_state._jiuwenswarm_patched = True  # type: ignore[attr-defined]
    _coalesce_interleaved._jiuwenswarm_patched = True  # type: ignore[attr-defined]
    base_ws_channel.BaseWsChannel._enqueue_send = _enqueue_send_keep_state
    web_connect.WebChannel._coalesce = _coalesce_interleaved
    return True


__all__ = ["install_gateway_outbound_queue_patch"]
