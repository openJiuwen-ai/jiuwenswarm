# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway outbound queue guard keeps terminal/state frames under bursty streaming (#8499)."""

from __future__ import annotations

import asyncio
from weakref import WeakKeyDictionary

import pytest

from jiuwenswarm.gateway.outbound_queue_patch import (
    _coalesce_interleaved,
    _enqueue_send_keep_state,
    install_gateway_outbound_queue_patch,
)


class _Ws:
    closed = False
    _jiuwen_ws_id = "ws-1"


def _channel():
    from agent_gateway.channel_manager.web.web_connect import WebChannel

    channel = object.__new__(WebChannel)
    channel._queued_moa_notices = WeakKeyDictionary()
    channel._send_queues = {"ws-1": asyncio.Queue(maxsize=4)}
    channel._writers = {}
    channel._trace_outbound_frame = lambda ws, data: (data, None)
    return channel


def _delta(session: str, content: str, *, request: str = "req-1") -> dict:
    return {
        "type": "event",
        "event": "chat.delta",
        "payload": {
            "session_id": session,
            "request_id": request,
            "message_id": "msg-1",
            "content": content,
        },
    }


def _status(session: str, processing: bool) -> dict:
    return {
        "type": "event",
        "event": "chat.processing_status",
        "payload": {
            "session_id": session,
            "request_id": "req-1",
            "is_processing": processing,
        },
    }


def _final(session: str) -> dict:
    return {
        "type": "event",
        "event": "chat.final",
        "payload": {
            "session_id": session,
            "request_id": "req-1",
            "message_id": "msg-1",
            "content": "done",
        },
    }


def test_interleaved_sessions_still_coalesce_per_stream():
    channel = _channel()
    queue: asyncio.Queue = asyncio.Queue()
    for frame in (
        _delta("session-a", "a1"),
        _delta("session-b", "b1"),
        _delta("session-a", "a2"),
        _delta("session-b", "b2"),
        _delta("session-a", "a3"),
        _delta("session-b", "b3"),
    ):
        queue.put_nowait(frame)

    first = queue.get_nowait()
    assert first["payload"]["content"] == "a1"
    merged = _coalesce_interleaved(channel, first, queue)

    assert [frame["payload"]["session_id"] for frame in merged] == ["session-a", "session-b"]
    assert merged[0]["payload"]["content"] == "a1a2a3"
    assert merged[1]["payload"]["content"] == "b1b2b3"
    assert queue.empty()


def test_control_frame_closes_its_session_merge_window():
    channel = _channel()
    queue: asyncio.Queue = asyncio.Queue()
    for frame in (_status("session-a", False), _delta("session-a", "a2")):
        queue.put_nowait(frame)
    first = _delta("session-a", "a1")

    merged = _coalesce_interleaved(channel, first, queue)

    # Deltas must not be folded across the state frame that ends the round.
    assert [frame["event"] for frame in merged] == ["chat.delta", "chat.processing_status", "chat.delta"]
    assert merged[0]["payload"]["content"] == "a1"
    assert merged[2]["payload"]["content"] == "a2"


def test_terminal_frame_evicts_stream_delta_when_queue_is_full():
    channel = _channel()
    queue = channel._send_queues["ws-1"]
    for index in range(4):
        queue.put_nowait(_delta(f"session-{index}", f"chunk-{index}"))

    _enqueue_send_keep_state(channel, _Ws(), _final("session-0"))

    queued = [queue.get_nowait() for _ in range(queue.qsize())]
    assert any(frame["event"] == "chat.final" for frame in queued)
    assert len(queued) == 4


def test_incoming_stream_delta_is_dropped_before_state_frames():
    channel = _channel()
    queue = channel._send_queues["ws-1"]
    for index in range(4):
        queue.put_nowait(_status(f"session-{index}", True))

    # Queue holds only state frames; an arriving delta must not evict one.
    _enqueue_send_keep_state(channel, _Ws(), _delta("session-9", "late"))

    queued = [queue.get_nowait() for _ in range(queue.qsize())]
    assert len(queued) == 4
    assert all(frame["event"] == "chat.processing_status" for frame in queued)


def test_control_response_evicts_stream_delta_when_queue_is_full():
    channel = _channel()
    queue = channel._send_queues["ws-1"]
    for index in range(4):
        queue.put_nowait(_delta(f"session-{index}", f"chunk-{index}"))

    response = {"type": "res", "id": "r-1", "payload": {"ok": True}}
    _enqueue_send_keep_state(channel, _Ws(), response)

    queued = [queue.get_nowait() for _ in range(queue.qsize())]
    assert any(frame.get("type") == "res" and frame.get("id") == "r-1" for frame in queued)


@pytest.mark.asyncio
async def test_install_patches_real_gateway_classes_and_is_idempotent():
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.routing.base_ws_channel import BaseWsChannel

    original_enqueue = BaseWsChannel._enqueue_send
    original_coalesce = WebChannel._coalesce
    try:
        assert install_gateway_outbound_queue_patch() is True
        assert BaseWsChannel._enqueue_send is _enqueue_send_keep_state
        assert WebChannel._coalesce is _coalesce_interleaved
        assert install_gateway_outbound_queue_patch() is False
    finally:
        BaseWsChannel._enqueue_send = original_enqueue
        WebChannel._coalesce = original_coalesce
