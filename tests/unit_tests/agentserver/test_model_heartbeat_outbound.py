# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""压缩心跳块经 deep adapter 出站为 ``model.heartbeat`` 帧。

不变量：
- write_stream 产生的 ``model_heartbeat`` 内部块转为 ``{"event_type": "model.heartbeat"}``
  出站帧，且不带 ``content``（relay transform 对无 content 未知事件返回 null，
  看门狗仍被重置）；
- 心跳不得被 todo_close_hold / refusal_scrub 缓冲或跳过（须先于后续业务帧出站）；
- 心跳不计入 first_token / t_first_out 时延指标（first_chunk_seen 不被心跳置位）。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
    MODEL_HEARTBEAT_EVENT_TYPE,
    MODEL_HEARTBEAT_STREAM_TYPE,
)

# 复用 error 终态出站守卫测试的流式装配 harness（adapter 假实例 / 假输出流）
from tests.unit_tests.agentserver.test_error_terminal_outbound_guard import (
    _adapter_ready_for_stream,
    _chat_request,
    _collect_stream_events,
    _events_of,
    _FakeInteractionStream,
    _payloads_of,
)


def _heartbeat(op: str = "op-1") -> SimpleNamespace:
    return SimpleNamespace(type=MODEL_HEARTBEAT_STREAM_TYPE, payload={"operation_id": op})


def _answer(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="answer", payload={"output": text})


async def _stream_events(monkeypatch, chunks, request_id: str) -> list:
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream(chunks)
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access
    return await _collect_stream_events(
        adapter, _chat_request(request_id, f"sess-{request_id}"), {"query": "测试任务"},
    )


@pytest.mark.anyio
async def test_heartbeat_chunk_becomes_contentless_outbound_frame(monkeypatch) -> None:
    chunks = await _stream_events(monkeypatch, [
        _heartbeat(),
        _answer("任务已完成。"),
    ], "req-hb-1")
    events = _events_of(chunks)

    assert events.count(MODEL_HEARTBEAT_EVENT_TYPE) == 1
    # 心跳先于本回合业务帧出站：不被 hold/scrub 缓冲
    assert events.index(MODEL_HEARTBEAT_EVENT_TYPE) < events.index("chat.final")
    payload = _payloads_of(chunks, MODEL_HEARTBEAT_EVENT_TYPE)[0]
    assert payload == {"event_type": MODEL_HEARTBEAT_EVENT_TYPE}
    assert "content" not in payload


@pytest.mark.anyio
async def test_multiple_heartbeats_pass_through_between_business_frames(monkeypatch) -> None:
    chunks = await _stream_events(monkeypatch, [
        _heartbeat("op-1"),
        _answer("第一段。"),
        _heartbeat("op-1"),
        _answer("第二段。"),
        _heartbeat("op-1"),
    ], "req-hb-2")
    events = _events_of(chunks)

    assert events.count(MODEL_HEARTBEAT_EVENT_TYPE) == 3
    final_index = events.index("chat.final")
    assert events[final_index + 1] == MODEL_HEARTBEAT_EVENT_TYPE


@pytest.mark.anyio
async def test_heartbeat_never_counts_as_first_token(monkeypatch) -> None:
    """首帧指标只认业务帧：心跳先到时，first chunk 日志必须落在 answer 上。

    ``server_logger.info`` 的首帧日志为纯位置参数：
    ``(msg, session_id, rid, cid, mode, elapsed_ms, chunk_type)``。
    """
    import jiuwenswarm.server.runtime.agent_adapter.interface_deep as interface_deep_module

    first_chunk_logs: list[str] = []
    original_info = interface_deep_module.server_logger.info

    def patched_info(*args, **kwargs):
        if args and isinstance(args[0], str) and "runner streaming first chunk" in args[0]:
            first_chunk_logs.append(args[6] if len(args) > 6 else None)
            return None
        return original_info(*args, **kwargs)

    monkeypatch.setattr(interface_deep_module.server_logger, "info", patched_info)

    await _stream_events(monkeypatch, [
        _heartbeat(),
        _answer("任务已完成。"),
    ], "req-hb-3")

    assert first_chunk_logs, "first chunk log must still be emitted for the business frame"
    assert all(chunk_type != MODEL_HEARTBEAT_STREAM_TYPE for chunk_type in first_chunk_logs)
    assert first_chunk_logs[0] == "answer"


def test_interface_first_token_gate_skips_heartbeat_only():
    """interface.py 首帧计时门控（检视意见）：心跳不抢占首帧计时；
    真实业务帧仍计时；计时发出后不再重复。"""
    import jiuwenswarm.server.runtime.agent_adapter.interface as interface_module

    gate = interface_module._is_first_business_token

    assert gate(False, MODEL_HEARTBEAT_EVENT_TYPE) is False
    assert gate(False, "") is True
    assert gate(False, "chat.delta") is True
    assert gate(True, "chat.delta") is False
    assert gate(True, MODEL_HEARTBEAT_EVENT_TYPE) is False
