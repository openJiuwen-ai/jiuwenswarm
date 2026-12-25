# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""ACK-only 受理帧在 Gateway 出站侧必须按终流哨兵吞掉，不能当业务事件下发。"""

from __future__ import annotations

from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.gateway.message_handler.message_handler import MessageHandler


def _ack_chunk() -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id="req-ack",
        channel_id="web",
        payload={
            "event_type": "chat.invocation_ack",
            "ack_only": True,
            "accepted_request_id": "req-ack",
        },
        is_complete=True,
    )


def test_ack_only_chunk_is_terminal_sentinel():
    assert MessageHandler._is_terminal_stream_chunk(_ack_chunk()) is True


def test_ack_only_body_without_event_type_is_terminal_sentinel():
    chunk = AgentResponseChunk(
        request_id="req-ack",
        channel_id="web",
        payload={"ack_only": True, "accepted_request_id": "req-ack"},
        is_complete=True,
    )
    assert MessageHandler._is_terminal_stream_chunk(chunk) is True


def test_normal_final_event_is_not_sentinel():
    chunk = AgentResponseChunk(
        request_id="req-final",
        channel_id="web",
        payload={"event_type": "chat.final", "content": "done"},
        is_complete=True,
    )
    assert MessageHandler._is_terminal_stream_chunk(chunk) is False


def test_empty_terminal_frame_still_sentinel():
    chunk = AgentResponseChunk(request_id="req-done", channel_id="web", is_complete=True)
    assert MessageHandler._is_terminal_stream_chunk(chunk) is True
