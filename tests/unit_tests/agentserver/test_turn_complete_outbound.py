# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""J12：适配层转发 TurnFinalizerRail 的回合终态帧 turn.complete（S3 契约 §5.2）。

不变量：收尾钩子写入的 turn.complete 相对 answer 帧的先后不固定（驱动方式而定），
出站时必须排在本回合终态帧（chat.final；失败回合为 chat.error / execution.error）
之后，避免前端先关闭任务段、后收到最终回复。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TURN_COMPLETE_STREAM_TYPE,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
    _parse_stream_chunk,
)

# 复用 error 终态出站守卫测试的流式装配 harness（adapter 假实例 / 假输出流）
from tests.unit_tests.agentserver.test_error_terminal_outbound_guard import (
    _FakeInteractionStream,
    _adapter_ready_for_stream,
    _chat_request,
    _collect_stream_events,
    _events_of,
    _payloads_of,
)


def _turn_complete(outcome: str = "completed", *, notice: str | None = None) -> SimpleNamespace:
    payload = {
        "request_id": "req-turn",
        "outcome": outcome,
        "unfinished_todo_ids": [],
        "todo_summary": {"total": 1, "completed": 1},
    }
    if notice:
        payload["undelivered_notice"] = notice
    return SimpleNamespace(
        type=TURN_COMPLETE_STREAM_TYPE,
        payload=payload,
    )


async def _stream_events(monkeypatch, chunks, request_id: str) -> list[str]:
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream(chunks)
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access
    outbound = await _collect_stream_events(
        adapter, _chat_request(request_id, f"sess-{request_id}"), {"query": "测试任务"},
    )
    return outbound


def test_parse_turn_complete_passes_through_payload() -> None:
    parsed = _parse_stream_chunk(_turn_complete("closed_unconfirmed"))

    assert parsed is not None
    assert parsed["event_type"] == TURN_COMPLETE_STREAM_TYPE
    assert parsed["outcome"] == "closed_unconfirmed"
    assert parsed["unfinished_todo_ids"] == []
    assert parsed["todo_summary"] == {"total": 1, "completed": 1}


def test_parse_turn_complete_without_dict_payload_is_dropped() -> None:
    chunk = SimpleNamespace(type=TURN_COMPLETE_STREAM_TYPE, payload="unexpected")

    assert _parse_stream_chunk(chunk) is None


@pytest.mark.anyio
async def test_turn_complete_goes_out_right_after_chat_final(monkeypatch) -> None:
    """实测帧序：钩子帧 turn.complete 先于 answer 到达；出站须排在 chat.final 之后。"""
    chunks = await _stream_events(monkeypatch, [
        _turn_complete("completed"),
        SimpleNamespace(type="answer", payload={"output": "任务已完成。"}),
    ], "req-turn-1")
    events = _events_of(chunks)

    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    final_index = events.index("chat.final")
    assert events[final_index + 1] == TURN_COMPLETE_STREAM_TYPE
    payload = _payloads_of(chunks, TURN_COMPLETE_STREAM_TYPE)[0]
    assert payload["outcome"] == "completed"
    assert payload["request_id"] == "req-turn"


@pytest.mark.anyio
async def test_turn_complete_after_answer_frame_is_still_emitted(monkeypatch) -> None:
    """原生交互输出流的实测帧序：answer 先到，收尾钩子的 turn.complete 后到。

    适配层两种到达顺序都要转发：turn.complete 排在 chat.final 之后，且不得被
    终态帧之后的出站守卫丢弃。
    """
    chunks = await _stream_events(monkeypatch, [
        SimpleNamespace(type="answer", payload={"output": "任务已完成。"}),
        SimpleNamespace(type="context.usage", payload={"event_type": "context.usage"}),
        _turn_complete("closed_unconfirmed"),
    ], "req-turn-6")
    events = _events_of(chunks)

    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    assert events.index("chat.final") < events.index(TURN_COMPLETE_STREAM_TYPE)
    assert _payloads_of(chunks, TURN_COMPLETE_STREAM_TYPE)[0]["outcome"] == "closed_unconfirmed"


@pytest.mark.anyio
async def test_turn_complete_goes_out_after_stream_end_synthesized_final(monkeypatch) -> None:
    """流里没有 answer 帧：暂存帧跟在流末合成的 chat.final 之后。"""
    events = _events_of(await _stream_events(monkeypatch, [_turn_complete()], "req-turn-2"))

    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    assert events[events.index("chat.final") + 1] == TURN_COMPLETE_STREAM_TYPE


@pytest.mark.anyio
async def test_failed_turn_complete_goes_out_after_chat_error(monkeypatch) -> None:
    """钩子帧先到、answer 错误终态后到：turn.complete(outcome=failed) 紧跟 chat.error。"""
    chunks = await _stream_events(monkeypatch, [
        _turn_complete("failed"),
        SimpleNamespace(type="answer", payload={"result_type": "error", "output": "运行失败。"}),
    ], "req-turn-3")
    events = _events_of(chunks)

    assert "chat.final" not in events
    assert events[events.index("chat.error") + 1] == TURN_COMPLETE_STREAM_TYPE
    assert _payloads_of(chunks, TURN_COMPLETE_STREAM_TYPE)[0]["outcome"] == "failed"


@pytest.mark.anyio
async def test_turn_complete_after_error_frame_is_still_emitted(monkeypatch) -> None:
    """错误帧先于钩子帧出站（模型调用失败的 task_failed）：流末补发，仍在错误终态之后。"""
    chunks = await _stream_events(monkeypatch, [
        SimpleNamespace(
            type="controller_output",
            payload={"type": "task_failed", "data": [{"text": "model call failed"}]},
        ),
        _turn_complete("failed"),
    ], "req-turn-4")
    events = _events_of(chunks)

    assert "chat.final" not in events
    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    assert events.index("chat.error") < events.index(TURN_COMPLETE_STREAM_TYPE)


@pytest.mark.anyio
async def test_stream_without_turn_complete_is_unchanged(monkeypatch) -> None:
    """非 flash / 未挂 rail 的流不出 turn.complete。"""
    events = _events_of(await _stream_events(monkeypatch, [
        SimpleNamespace(type="answer", payload={"output": "普通回复。"}),
    ], "req-turn-5"))

    assert TURN_COMPLETE_STREAM_TYPE not in events
    assert "chat.final" in events


@pytest.mark.anyio
async def test_non_terminal_frames_do_not_flush_pending_turn_complete(monkeypatch) -> None:
    """非终态帧不得消费暂存帧：turn.complete 仍须排在 chat.final 之后。"""
    chunks = await _stream_events(monkeypatch, [
        _turn_complete("completed", notice="有 1 个产物未送达。"),
        SimpleNamespace(type="llm_reasoning", payload={"content": "先确认交付范围"}),
        SimpleNamespace(type="llm_output", payload={"content": "正在整理中间结果"}),
        SimpleNamespace(type="answer", payload={"output": "任务已完成。"}),
    ], "req-turn-7")
    events = _events_of(chunks)

    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    final_index = events.index("chat.final")
    notice_index = events.index("chat.system_notice")
    turn_index = events.index(TURN_COMPLETE_STREAM_TYPE)
    assert events.index("chat.reasoning") < final_index
    assert events.index("chat.delta") < final_index
    assert final_index < notice_index < turn_index


@pytest.mark.anyio
async def test_goal_intermediate_demoted_frame_keeps_turn_complete_pending(monkeypatch) -> None:
    """goal 中间轮降级成 chat.delta 的帧同样不得提前放出 turn.complete。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    monkeypatch.setattr(adapter, "_should_demote_goal_intermediate_final", lambda: True)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            _turn_complete("completed"),
            SimpleNamespace(type="answer", payload={"output": "中间轮结论"}),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access
    chunks = await _collect_stream_events(
        adapter, _chat_request("req-turn-8", "sess-req-turn-8"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert events.count(TURN_COMPLETE_STREAM_TYPE) == 1
    final_index = events.index("chat.final")
    assert events[final_index + 1] == TURN_COMPLETE_STREAM_TYPE
    assert events.index("chat.delta") < final_index
