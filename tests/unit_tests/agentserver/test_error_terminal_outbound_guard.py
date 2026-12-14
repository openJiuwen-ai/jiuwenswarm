# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""⑦ error 后 final 出站守卫：error 终态帧（chat.error / execution.error）
已终结本轮，后续 chat.final 不得出站。

不变量：错误终态帧之后不得再出 chat.final，否则前端会把后到的 final
当作正常结束帧渲染并覆盖错误提示。溯源见 bugfix 文档 B_13。

adapter 级主守卫两处：
1. note_chat_payload：chat.error / execution.error 置位 emitted_chat_error；
   error 之后的 chat.final 降级为 chat.system_notice（content 原样保留）。
2. _should_emit_stream_end_chat_final：error 后不再合成流末 final。

held chunks flush 无需独立守卫：held 缓冲只缓存 chat.delta 帧，本就不会从中产出
chat.final。host accumulated_text flush 的 not emitted_chat_error 条件是防御性
守卫（该变量在流式收尾路径恒为空串，当前为惰性分支）。

门面级配套（interface.py 两处流循环）：error 终态帧到达时先把 durable 缓冲中的
流式正文落库为 assistant chat.final 历史记录——error 后不再有 final 出站，若不
落库，刷新 / 历史恢复 / IM 代回将取不到已流出的正文。子流镜像（foreign）error
帧不触发父轮 flush。
"""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    ERROR_EVENT_TYPE,
    JiuWenSwarmDeepAdapter,
)


def _adapter_ready_for_stream(monkeypatch: pytest.MonkeyPatch) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(  # pylint: disable=protected-access
        get_context_usage=lambda **_kwargs: {},
    )
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access
    model = SimpleNamespace(model_config=SimpleNamespace(model_name="test-model"))
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_bind_runtime_cron_context", lambda **_kwargs: None)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep._reset_runtime_cron_context",
        lambda _tokens: None,
    )
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: model)
    monkeypatch.setattr(adapter, "_apply_model_to_react_agent", lambda _model: None)
    monkeypatch.setattr(adapter, "_mark_session_active", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_register_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unregister_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(
        adapter, "_unmark_session_active", lambda _session_id, **_kwargs: None
    )

    async def _noop_update_runtime_config(_runtime_config):
        return None

    monkeypatch.setattr(adapter, "_update_runtime_config", _noop_update_runtime_config)
    monkeypatch.setattr(
        adapter, "_handle_slash_command", AsyncMock(return_value=None)
    )
    return adapter


class _FakeInteractionStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._chunks:
            yield chunk

    async def close(self, *, abort_active_round: bool = False) -> None:
        return None


async def _collect_stream_events(adapter, request, inputs):
    chunks = [
        chunk
        async for chunk in adapter.process_message_stream_impl(request, inputs)
    ]
    return chunks


def _chat_request(request_id: str, session_id: str) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id=session_id,
        is_stream=True,
        params={"query": "测试任务", "mode": "agent"},
    )


def _events_of(chunks) -> list:
    return [(chunk.payload or {}).get("event_type") for chunk in chunks]


def _payloads_of(chunks, event_type: str) -> list:
    return [
        chunk.payload
        for chunk in chunks
        if (chunk.payload or {}).get("event_type") == event_type
    ]


@pytest.mark.anyio
async def test_chat_final_after_chat_error_is_demoted_not_emitted(
    monkeypatch, caplog,
):
    """error 之后的模型残余 final：降级 system_notice，chat.final 不出站。"""
    caplog.set_level(
        logging.INFO,
        logger="jiuwenswarm.server.runtime.agent_adapter.interface_deep",
    )
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            SimpleNamespace(
                type="answer",
                payload={"result_type": "error", "output": "思考循环恢复失败，请重试。"},
            ),
            # 软停耗尽后核心仍可能补发的残余 final。
            SimpleNamespace(type="answer", payload={"output": "late final body"}),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-guard-1", "sess-guard-1"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert "chat.error" in events
    # ⑦: chat.error 已终结本轮，其后不得再出现 chat.final（host 合成、
    # 流末合成同样被抑制）。
    assert "chat.final" not in events
    # 残余 final 的 trailer 被降级为 system_notice（位置在 error 之后）；
    # 正文此前已由 drain 路径改走 rescue chat.delta，不承载终态语义。
    error_index = events.index("chat.error")
    assert any(
        idx > error_index and event == "chat.system_notice"
        for idx, event in enumerate(events)
    )
    rescue_deltas = _payloads_of(chunks, "chat.delta")
    assert any(p.get("content") == "late final body" for p in rescue_deltas)
    # 降级点留痕：request_id 与降级计数随 info 日志出，终态异常可取证。
    demote_messages = [
        record.getMessage()
        for record in caplog.records
        if "demoted chat.final" in record.getMessage()
    ]
    assert demote_messages, "error 后 final 降级必须留痕"
    assert any("req-guard-1" in message for message in demote_messages)
    assert any("count=" in message for message in demote_messages)


@pytest.mark.anyio
async def test_chat_final_after_execution_error_is_demoted_not_emitted(monkeypatch):
    """execution.error 同属终态错误帧：其后的 chat.final 同样不得出站。

    框架执行错误 / goal 控制错误经 ERROR_EVENT_TYPE（execution.error）通道出站，
    与 chat.error 等价终结本轮（interface_deep 的 record_stream_metric 口径、
    前端 useWebSocket 的 execution.error 终态消费均已对齐）。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            SimpleNamespace(
                type=ERROR_EVENT_TYPE,
                payload={"code": "execution_error", "message": "框架执行失败。"},
            ),
            SimpleNamespace(type="answer", payload={"output": "late final body"}),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-guard-4", "sess-guard-4"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert ERROR_EVENT_TYPE in events
    assert "chat.final" not in events
    error_index = events.index(ERROR_EVENT_TYPE)
    assert any(
        idx > error_index and event == "chat.system_notice"
        for idx, event in enumerate(events)
    )


@pytest.mark.anyio
async def test_chat_final_before_chat_error_passes_through(monkeypatch):
    """守卫是方向性的：先 final 后 error 的正常顺序不受影响。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            SimpleNamespace(type="answer", payload={"output": "final body"}),
            SimpleNamespace(
                type="answer",
                payload={"result_type": "error", "output": "后续运行失败。"},
            ),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-guard-2", "sess-guard-2"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert "chat.final" in events
    assert "chat.error" in events
    assert events.index("chat.final") < events.index("chat.error")
    # 先到的 final 未被降级。
    assert "chat.system_notice" not in events


@pytest.mark.anyio
async def test_normal_stream_final_not_demoted_without_error(monkeypatch):
    """无 error 的正常流：final 正常出站，不被守卫误伤。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            SimpleNamespace(type="answer", payload={"output": "normal final body"}),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-guard-3", "sess-guard-3"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert "chat.final" in events
    assert "chat.system_notice" not in events
    # 正常流的 final 不被守卫误伤（正文经 rescue delta 送出，trailer 保留）。
    rescue_deltas = _payloads_of(chunks, "chat.delta")
    assert any(p.get("content") == "normal final body" for p in rescue_deltas)


def test_stream_end_synthesis_suppressed_after_chat_error():
    """_should_emit_stream_end_chat_final：error 后不再合成流末 final。"""
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._goal_record_is_active = lambda: False  # pylint: disable=protected-access

    # 基线：无 final 无 error 时仍要合成（前端停止控件依赖它）。
    assert adapter._should_emit_stream_end_chat_final(  # pylint: disable=protected-access
        had_assistant_output=False,
        emitted_terminal_chat_final=False,
    ) is True
    # ⑦: chat.error 已终结本轮。
    assert adapter._should_emit_stream_end_chat_final(  # pylint: disable=protected-access
        had_assistant_output=False,
        emitted_terminal_chat_final=False,
        emitted_chat_error=True,
    ) is False
    # 已有终态 final 时本就不合成（原语义保持）。
    assert adapter._should_emit_stream_end_chat_final(  # pylint: disable=protected-access
        had_assistant_output=False,
        emitted_terminal_chat_final=True,
    ) is False


@pytest.mark.anyio
async def test_terminal_error_resets_stream_content_run_kind(monkeypatch):
    """终态 error 同时复位本轮内容来源标记。

    流末合成与 accumulated flush 的常规复位在 error 轮均被守卫跳过；
    session-scoped adapter 若保留旧值，下一轮首个 delta 之前先出的
    attempt-boundary final 会被误降级。error 置位即复位，状态不跨轮。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._stream_content_run_kind = "goal"  # pylint: disable=protected-access
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([
            SimpleNamespace(
                type="answer",
                payload={"result_type": "error", "output": "运行失败，请重试。"},
            ),
        ])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    await _collect_stream_events(
        adapter, _chat_request("req-guard-kind", "sess-guard-kind"), {"query": "测试任务"},
    )

    assert adapter._stream_content_run_kind is None  # pylint: disable=protected-access


# ---------- 门面级配套：error 终态帧先把 durable 正文落库 ----------

_CHILD_SOURCE_ID = "member_1"


class _ScriptedStreamAdapter:
    """按脚本逐帧 yield 的 fake adapter（payload 可带 stream_source_id 模拟子流镜像）。"""

    def __init__(self, frames: list[dict[str, str] | None]) -> None:
        self._frames = frames

    async def process_message_stream_impl(self, request: AgentRequest, _inputs: dict) -> object:
        for payload in self._frames:
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload=dict(payload) if payload is not None else None,
                is_complete=payload is None,
            )


def _build_facade_swarm(monkeypatch: pytest.MonkeyPatch, frames: list[dict[str, str] | None]):
    swarm = interface_module.JiuWenSwarm()
    swarm._adapter = _ScriptedStreamAdapter(frames)  # pylint: disable=protected-access
    swarm._sdk_name = "harness"  # pylint: disable=protected-access
    monkeypatch.setattr(swarm, "_build_inputs", lambda request: ({}, "local", "生成表单"))
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "is_auto_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "is_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "_schedule_symphony_session_feedback", lambda *_args: None)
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


async def _collect_facade_chunks(swarm, request: AgentRequest) -> list[AgentResponseChunk]:
    return [chunk async for chunk in swarm.process_message_stream(request)]


async def _fake_finalize(content: str, **_kwargs) -> str:
    return content


@pytest.mark.asyncio
async def test_facade_persists_streamed_text_on_chat_error(monkeypatch):
    """检视配套（正文落历史）：delta → chat.error → 降级 notice 后正文仍可取回。

    error 终态后不再有 chat.final 出站，门面若不 flush durable 缓冲，刷新 /
    历史恢复 / IM 代回都取不到已流出的正文，只剩 error 与空 notice。
    """
    frames = [
        {"event_type": "chat.delta", "content": "正文A第一段。"},
        {"event_type": "chat.delta", "content": "正文A第二段。"},
        {"event_type": "chat.error", "content": "思考循环恢复失败，请重试。"},
        {"event_type": "chat.system_notice", "content": ""},
    ]
    swarm = _build_facade_swarm(monkeypatch, frames)
    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)

    try:
        chunks = await _collect_facade_chunks(
            swarm, _facade_request("req-facade-err-1", "sess-facade-err-1"),
        )
    finally:
        await swarm._session_manager.close_all_sessions()

    outbound_events = [(chunk.payload or {}).get("event_type") for chunk in chunks]
    assert "chat.error" in outbound_events
    # 出站侧：error 后无任何 chat.final（adapter 守卫降级 + 门面不合成）。
    assert "chat.final" not in outbound_events

    # 历史侧：durable 正文先落库为 assistant chat.final，chat.error 记录在后
    #（错误提示仍可见，正文刷新后可恢复）。
    roles_events = [(r.get("role"), r.get("event_type")) for r in history]
    assert ("assistant", "chat.final") in roles_events
    assert ("assistant", "chat.error") in roles_events
    assert roles_events.index(("assistant", "chat.final")) < roles_events.index(
        ("assistant", "chat.error")
    )
    final_contents = [
        r.get("content") for r in history if r.get("event_type") == "chat.final"
    ]
    assert final_contents == ["正文A第一段。正文A第二段。"]


@pytest.mark.asyncio
async def test_facade_persists_streamed_text_on_execution_error(monkeypatch):
    """execution.error 终态同样触发门面 flush；该帧自身不落历史（口径不变）。"""
    frames = [
        {"event_type": "chat.delta", "content": "正文B。"},
        {"event_type": "execution.error", "content": "框架执行失败。"},
    ]
    swarm = _build_facade_swarm(monkeypatch, frames)
    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)

    try:
        chunks = await _collect_facade_chunks(
            swarm, _facade_request("req-facade-err-2", "sess-facade-err-2"),
        )
    finally:
        await swarm._session_manager.close_all_sessions()

    outbound_events = [(chunk.payload or {}).get("event_type") for chunk in chunks]
    assert "execution.error" in outbound_events
    assert "chat.final" not in outbound_events

    # flush 照常落库正文；execution.error 不满足 chat./task. 落库口径，自身不落历史。
    final_contents = [
        r.get("content") for r in history if r.get("event_type") == "chat.final"
    ]
    assert final_contents == ["正文B。"]
    assert all(r.get("event_type") != "execution.error" for r in history)


@pytest.mark.asyncio
async def test_facade_skips_flush_for_foreign_error_frame(monkeypatch):
    """子流镜像 error 帧不得把父轮 durable 正文提前落库（父轮尚未终结）。"""
    frames = [
        {"event_type": "chat.delta", "content": "父轮正文。"},
        {
            "event_type": "chat.error",
            "content": "子流出错。",
            "stream_source_id": _CHILD_SOURCE_ID,
        },
    ]
    swarm = _build_facade_swarm(monkeypatch, frames)
    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)

    try:
        chunks = await _collect_facade_chunks(
            swarm, _facade_request("req-facade-err-3", "sess-facade-err-3"),
        )
    finally:
        await swarm._session_manager.close_all_sessions()

    outbound_events = [(chunk.payload or {}).get("event_type") for chunk in chunks]
    assert "chat.error" in outbound_events

    # 父轮 durable 未被 foreign error 帧触发落库。
    assert all(r.get("event_type") != "chat.final" for r in history)
    assert all("父轮正文" not in str(r.get("content") or "") for r in history)


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", ["chat.usage_metadata", "chat.usage_summary"])
@pytest.mark.parametrize("explicit_end", [True, False])
async def test_facade_flushes_missing_final_to_history(monkeypatch, usage, explicit_end):
    frames = [{"event_type": "chat.delta", "content": "正文"}, {"event_type": usage}]
    if explicit_end:
        frames.append(None)  # Deep emits a payload-less is_complete frame.
    swarm = _build_facade_swarm(monkeypatch, frames)
    history = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)
    try:
        chunks = await _collect_facade_chunks(swarm, _facade_request("r", "s"))
    finally:
        await swarm._session_manager.close_all_sessions()
    assert [r["content"] for r in history if r.get("event_type") == "chat.final"] == ["正文"]
    assert sum(frame.is_complete for frame in chunks) == 1
    finals = [chunk.payload for chunk in chunks if (chunk.payload or {}).get("event_type") == "chat.final"]
    assert [frame["content"] for frame in finals] == [""]
    assert chunks[-1].is_complete
    assert chunks[-2].payload == finals[0]
    assert finals[0]["final_mode"] == "patch_segment"


@pytest.mark.asyncio
@pytest.mark.parametrize("frames", [
    [{"event_type": "chat.usage_metadata"}],
    [{"event_type": "chat.delta", "content": "partial"},
     {"event_type": "chat.usage_metadata", "stream_source_id": _CHILD_SOURCE_ID}],
    [{"event_type": "chat.delta", "content": "partial"},
     {"event_type": "chat.usage_metadata"}, {"event_type": "chat.invocation_paused"}],
    [{"event_type": "chat.delta", "content": "partial"},
     {"event_type": "chat.ask_user_question"}, {"event_type": "chat.usage_metadata"}],
    [{"event_type": "chat.delta", "content": "partial"},
     {"event_type": "chat.usage_metadata"}, {"event_type": "plan.approval_required"}],
])
async def test_facade_does_not_infer_answer_on_incomplete_turn(monkeypatch, frames):
    swarm = _build_facade_swarm(monkeypatch, frames)
    history = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)
    try:
        chunks = await _collect_facade_chunks(swarm, _facade_request("r", "s"))
    finally:
        await swarm._session_manager.close_all_sessions()
    assert all(chunk.payload.get("event_type") != "chat.final" for chunk in chunks)
    assert all(row.get("event_type") != "chat.final" for row in history)
