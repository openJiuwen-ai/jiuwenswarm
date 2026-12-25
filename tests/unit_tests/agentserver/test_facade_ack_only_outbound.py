# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Facade 主路径 ACK-only 出站组合守卫。

ACK 受理帧（输入已受理、输出租约在另一条流）在 facade `process_message_stream`
里必须透出并置位终帧标记：若 facade 把 ack 帧吞掉又不置位，流末兜底会合成
`{"is_complete": True}` 假终态，线编码后仍是 `e2a.complete + is_final=True`，
上游据此清理 invocation 队列、丢弃主段迟到的产物帧——与未修复行为逐字节等价。

本文件把 facade 透传与 `encode_agent_chunk_for_wire` 线编码串成一条用例，锁住
「ACK-only 请求出站不是 e2a.complete / is_final=True」这一不变量。
"""

import pytest

from jiuwenswarm.common.e2a.wire_codec import encode_agent_chunk_for_wire
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module


class _ScriptedAckStreamAdapter:
    """按 ACK-only 委托流的出帧脚本 yield：runtime.accepted + ack（传输终态）。"""

    def __init__(self, request_id: str) -> None:
        self._request_id = request_id

    async def process_message_stream_impl(self, request: AgentRequest, _inputs: dict):
        yield AgentResponseChunk(
            request_id=self._request_id,
            channel_id=request.channel_id,
            payload={"event_type": "runtime.accepted", "request_id": self._request_id},
            is_complete=False,
        )
        yield AgentResponseChunk(
            request_id=self._request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "chat.invocation_ack",
                "ack_only": True,
                "accepted_request_id": self._request_id,
            },
            is_complete=True,
        )


def _build_facade_swarm(monkeypatch: pytest.MonkeyPatch, adapter) -> interface_module.JiuWenSwarm:
    swarm = interface_module.JiuWenSwarm()
    swarm._adapter = adapter  # pylint: disable=protected-access
    swarm._sdk_name = "harness"  # pylint: disable=protected-access
    monkeypatch.setattr(swarm, "_build_inputs", lambda request: ({}, "local", "测试任务"))
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "is_auto_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "is_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        interface_module, "_schedule_symphony_session_feedback", lambda *_args: None
    )
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    return swarm


def _facade_request(request_id: str, session_id: str) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        req_method=ReqMethod.CHAT_SEND,
        channel_id="web",
        session_id=session_id,
        params={"query": "测试任务", "mode": "agent"},
        is_stream=True,
    )


@pytest.mark.asyncio
async def test_facade_emits_ack_only_frame_and_wire_stays_non_terminal(monkeypatch):
    """facade 透出 ack 帧且置位终帧标记，线编码为非终态 e2a.chunk。"""
    request = _facade_request("req-ack-wire", "sess-ack-wire")
    swarm = _build_facade_swarm(
        monkeypatch, _ScriptedAckStreamAdapter("req-ack-wire")
    )

    chunks = [chunk async for chunk in swarm.process_message_stream(request)]

    # 委托流只有 accepted + ack 两帧；流末不得再合成 {"is_complete": True} 兜底假终态。
    assert [(chunk.payload or {}).get("event_type") for chunk in chunks] == [
        "runtime.accepted",
        "chat.invocation_ack",
    ]
    assert all((chunk.payload or {}) != {"is_complete": True} for chunk in chunks)

    ack_chunk = chunks[-1]
    assert ack_chunk.is_complete is True
    assert ack_chunk.payload["ack_only"] is True

    # 线编码（生产出站链 sink.send_chunk 同款）：非终态 e2a.chunk，不是 e2a.complete。
    wire = encode_agent_chunk_for_wire(
        ack_chunk, response_id="resp-ack-wire", sequence=2
    )
    assert wire["is_final"] is False
    assert wire["response_kind"] == "e2a.chunk"
    assert wire["status"] == "in_progress"
    assert wire["body"]["event_type"] == "chat.invocation_ack"
    assert wire["body"]["ack_only"] is True
    assert wire["body"]["accepted_request_id"] == "req-ack-wire"
