# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""⑦/⑨ error 终态出站守卫与停流：error 终态帧（chat.error / execution.error）
已终结本轮，后续 chat.final 不得出站，且消费循环就此停止。

不变量：
- ⑦（B_13，防御纵深）：错误终态帧之后不得再出 chat.final，否则前端会把后到的
  final 当作正常结束帧渲染并覆盖错误提示。
- ⑨：错误终态帧出站即本轮请求级终态——消费循环停止等待
  run 自然结束，finally 以 close(abort_active_round=True) 终止错误帧后仍续跑的
  run（软停恢复耗尽家族在错误帧出站后 run 不收口，持续占用会话 MCP 生命周期锁，
  后续新消息撞锁超时被 OA.05000050 拒绝）。

⑨ 豁免（不停流）：
- HITL 卡在飞等作答（awaiting_hitl_answer；ask_user 合法暂停，轮次由用户
  作答续跑。resume 确认后复位——续跑后的错误终态帧不再豁免，否则 #8387
  锁泄漏在 HITL 续跑路径重现；CR-12413-002）；
- 子流镜像帧（原始 payload 带 stream_source_id 非 main——解析层错误分支
  build_chat_error_event 不透传来源标记，豁免判定必须查原始 payload）。

⑨ 非流式同口径（CR-12413-001）：answer 形态错误帧（answer + result_type
="error"，事故根因形态）在 llm_output/answer content 分支补解析判定——
旧实现只收 content，该形态不带 content 键被静默吞掉且流不停。

⑦ 现存守卫面（⑨ 之后主要作为防御纵深）：
1. note_chat_payload：chat.error / execution.error 置位 emitted_chat_error；
   error 之后的 chat.final 降级为 chat.system_notice。
2. _should_emit_stream_end_chat_final：error 后不再合成流末 final。

门面级配套（interface.py 两处流循环）：error 终态帧到达时先把 durable 缓冲中的
流式正文落库为 assistant chat.final 历史记录——error 后不再有 final 出站，若不
落库，刷新 / 历史恢复 / IM 代回将取不到已流出的正文。子流镜像（foreign）error
帧不触发父轮 flush。
"""

import contextlib
import logging
from types import SimpleNamespace
from typing import Iterator
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import (
    interface as interface_module,
    interface_deep as interface_deep_module,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    ERROR_EVENT_TYPE,
    JiuWenSwarmDeepAdapter,
    _is_request_terminal_error_frame,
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
    """Records close() kwargs so tests can assert the abort decision."""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.close_calls: list[dict] = []

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._chunks:
            yield chunk

    async def close(self, *, abort_active_round: bool = False) -> None:
        self.close_calls.append({"abort_active_round": abort_active_round})


async def _collect_stream_events(adapter, request, inputs):
    chunks = [
        chunk
        async for chunk in adapter.process_message_stream_impl(request, inputs)
    ]
    return chunks


def _chat_request(request_id: str, session_id: str, *, is_stream: bool = True) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="web",
        session_id=session_id,
        is_stream=is_stream,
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


class _LogCapture:
    """In-memory log capture（caplog 在本仓 logging 配置下不可靠）。"""

    def __init__(self) -> None:
        self.records: list[logging.LogRecord] = []

    def add_record(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    @property
    def text(self) -> str:
        return "\n".join(record.getMessage() for record in self.records)


def _make_log_capture() -> tuple[_LogCapture, logging.Handler]:
    """Custom handler 直接挂目标 logger（先例：test_extra_tools_env.py 等）。

    N-12413-002：caplog 依赖 root 传播，本仓 root propagate=False 时检视
    环境偶发收不到记录；自定义 Handler 不受传播链影响。
    """
    capture = _LogCapture()
    handler = logging.Handler()
    handler.emit = capture.add_record
    return capture, handler


@contextlib.contextmanager
def _capture_interface_deep_logs() -> Iterator[_LogCapture]:
    """挂接 interface_deep 模块 logger 并放开 INFO 级（离开时恢复）。"""
    logger = interface_deep_module.logger
    capture, handler = _make_log_capture()
    old_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield capture
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


# ---------- ⑨ helper：请求级错误终态判定（含 foreign 豁免） ----------


def test_request_terminal_error_frame_detection():
    """⑨ 判定口径：chat.error / execution.error 为请求终态；foreign 帧豁免。

    解析层错误分支（build_chat_error_event）不透传 stream_source_id，所以
    foreign 豁免必须查原始 payload——parsed 自身的标记只是兜底。
    """
    assert _is_request_terminal_error_frame({"event_type": "chat.error"}) is True
    assert _is_request_terminal_error_frame({"event_type": ERROR_EVENT_TYPE}) is True
    # 非终态事件与非 dict 不触发。
    assert _is_request_terminal_error_frame({"event_type": "chat.final"}) is False
    assert _is_request_terminal_error_frame({"event_type": "chat.delta"}) is False
    assert _is_request_terminal_error_frame(None) is False
    assert _is_request_terminal_error_frame("chat.error") is False
    # foreign 豁免：原始 payload 带非 main 来源（解析产物已丢失标记）。
    assert (
        _is_request_terminal_error_frame(
            {"event_type": "chat.error"},
            raw_payload={"stream_source_id": "member_1"},
        )
        is False
    )
    # parsed 自带标记时同样豁免（无原始 payload 的兜底路径）。
    assert (
        _is_request_terminal_error_frame(
            {"event_type": "chat.error", "stream_source_id": "member_1"}
        )
        is False
    )
    # main 哨兵不算 foreign（网关侧填充的默认来源）。
    assert (
        _is_request_terminal_error_frame(
            {"event_type": "chat.error"},
            raw_payload={"stream_source_id": "main"},
        )
        is True
    )


# ---------- ⑨ 错误终态停流（消费停止 + abort 关流） ----------


@pytest.mark.anyio
async def test_stream_consumer_stops_after_chat_error_frame(monkeypatch):
    """⑨ chat.error 出站即停：残余 final 不再被消费，close 以 abort 终止 run。

    事故形态：软停恢复耗尽的错误帧出站后，run 仍在续跑
    并占用会话 MCP 生命周期锁。停流 + abort 关流让 finally 杀掉 run。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="answer",
            payload={"result_type": "error", "output": "思考循环恢复失败，请重试。"},
        ),
        # 软停耗尽后核心仍可能补发的残余帧（pre-⑨ 会被消费，现必须被丢弃）。
        SimpleNamespace(type="answer", payload={"output": "late final body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    with _capture_interface_deep_logs() as capture:
        chunks = await _collect_stream_events(
            adapter, _chat_request("req-stop-1", "sess-stop-1"), {"query": "测试任务"},
        )
    events = _events_of(chunks)

    assert "chat.error" in events
    # ⑨: 错误帧出站后不再消费任何帧——残余 final 既不出站也不被降级转发
    # （后续至多只剩 payload=None 的流结束帧）。
    assert all(event is None for event in events[events.index("chat.error") + 1:])
    assert "chat.final" not in events
    assert "chat.system_notice" not in events
    assert not _payloads_of(chunks, "chat.delta") or all(
        p.get("content") != "late final body" for p in _payloads_of(chunks, "chat.delta")
    )
    # 停流必须留痕（request_id 可取证）。
    stop_messages = [
        record.getMessage()
        for record in capture.records
        if "error-terminal-stop" in record.getMessage()
    ]
    assert stop_messages, "错误终态停流必须留痕"
    assert any("req-stop-1" in message for message in stop_messages)
    # ⑨ 核心：close 必须以 abort_active_round=True 终止仍在续跑的 run。
    assert stream.close_calls == [{"abort_active_round": True}]


@pytest.mark.anyio
async def test_stream_consumer_stops_after_execution_error_frame(monkeypatch):
    """⑨ execution.error 同属终态错误帧：同样停流 + abort 关流。

    框架执行错误 / goal 控制错误经 ERROR_EVENT_TYPE（execution.error）通道出站，
    与 chat.error 等价终结本轮（B_13 双口径）。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type=ERROR_EVENT_TYPE,
            payload={"code": "execution_error", "message": "框架执行失败。"},
        ),
        SimpleNamespace(type="answer", payload={"output": "late final body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-stop-2", "sess-stop-2"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert ERROR_EVENT_TYPE in events
    error_index = events.index(ERROR_EVENT_TYPE)
    assert all(event is None for event in events[error_index + 1:])
    assert "chat.final" not in events
    assert stream.close_calls == [{"abort_active_round": True}]


@pytest.mark.anyio
async def test_foreign_error_frame_keeps_consumer_alive(monkeypatch):
    """⑨ 豁免：子流镜像错误帧（原始 payload 带来源标记）不停父轮消费。

    解析产物会丢失 stream_source_id，豁免依赖站点传入的原始 chunk payload；
    父轮未终结，后续帧继续转发，close 不 abort。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="answer",
            payload={
                "result_type": "error",
                "output": "子流出错。",
                "stream_source_id": "member_1",
            },
        ),
        # 父轮后续帧必须继续消费（父轮尚未终结）。
        SimpleNamespace(
            type="answer",
            payload={"output": "父轮收尾正文"},
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-stop-3", "sess-stop-3"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    # 错误帧已出站（子会话终态可见），父轮收尾帧也被消费。
    assert "chat.error" in events
    rescue_deltas = _payloads_of(chunks, "chat.delta")
    assert any(p.get("content") == "父轮收尾正文" for p in rescue_deltas)
    # 父轮未终结：close 不 abort（轮次保留正常收尾语义）。
    assert stream.close_calls == [{"abort_active_round": False}]


@pytest.mark.anyio
async def test_normal_stream_close_does_not_abort(monkeypatch):
    """⑨ 不误伤：正常完成的流 close 不 abort（run 已自然收口）。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(type="answer", payload={"output": "normal final body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-stop-4", "sess-stop-4"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert "chat.final" in events
    assert "chat.system_notice" not in events
    rescue_deltas = _payloads_of(chunks, "chat.delta")
    assert any(p.get("content") == "normal final body" for p in rescue_deltas)
    assert stream.close_calls == [{"abort_active_round": False}]


@pytest.mark.anyio
async def test_non_stream_consumer_stops_after_error_frame(monkeypatch):
    """⑨ 非流式同口径：错误终态帧后停止消费，close 以 abort 终止 run。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(type="error", payload={"error": "思考循环恢复失败。"}),
        SimpleNamespace(type="answer", payload={"output": "late body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    with _capture_interface_deep_logs() as capture:
        response = await adapter.process_message_impl(
            _chat_request("req-stop-5", "sess-stop-5", is_stream=False),
            {"query": "测试任务"},
        )

    assert response.ok is False
    assert response.payload.get("error") == "思考循环恢复失败。"
    # 残余帧未被消费：错误后无正文进入 response。
    assert response.payload.get("content", "") == ""
    stop_messages = [
        record.getMessage()
        for record in capture.records
        if "error terminal stops non-stream consumer" in record.getMessage()
    ]
    assert stop_messages, "非流式停流必须留痕"
    assert any("req-stop-5" in message for message in stop_messages)
    assert stream.close_calls == [{"abort_active_round": True}]


@pytest.mark.anyio
async def test_non_stream_consumer_stops_after_answer_error_frame(monkeypatch):
    """CR-12413-001：answer 形态错误帧在非流式 content 分支不再被吞。

    answer + result_type="error"（事故根因形态）不带 content 键——旧实现
    只收集 content，取到空串静默吞错且流不停，#8387 锁泄漏在非流式子场景
    原样残留。错误文本必须采集进 response（ok=False），消费停止，close
    以 abort 终止 run。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="answer",
            payload={"result_type": "error", "output": "思考循环恢复失败。"},
        ),
        # 残余帧（pre-fix 会被收集进 content）现必须被丢弃。
        SimpleNamespace(type="answer", payload={"content": "late body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    with _capture_interface_deep_logs() as capture:
        response = await adapter.process_message_impl(
            _chat_request("req-ans-err", "sess-ans-err", is_stream=False),
            {"query": "测试任务"},
        )

    assert response.ok is False
    assert response.payload.get("error") == "思考循环恢复失败。"
    # 残余帧未被消费：错误后无正文进入 response。
    assert response.payload.get("content", "") == ""
    stop_messages = [
        record.getMessage()
        for record in capture.records
        if "error terminal stops non-stream consumer" in record.getMessage()
    ]
    assert stop_messages, "answer 形态停流必须留痕"
    assert any("req-ans-err" in message for message in stop_messages)
    assert stream.close_calls == [{"abort_active_round": True}]


@pytest.mark.anyio
async def test_non_stream_error_payload_preserves_structured_code(monkeypatch):
    """非流式 answer 错误帧的结构化 code 必须同步回 AgentResponse.payload。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="answer",
            payload={
                "result_type": "error",
                "output": "Error code: 429 - too many requests",
                "code": "model_rate_limited",
            },
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    response = await adapter.process_message_impl(
        _chat_request("req-code-unary", "sess-code-unary", is_stream=False),
        {"query": "测试任务"},
    )

    assert response.ok is False
    assert response.payload.get("error") == "Error code: 429 - too many requests"
    assert response.payload.get("code") == "model_rate_limited"


@pytest.mark.anyio
async def test_non_stream_error_code_resets_when_terminal_frame_has_no_code(monkeypatch):
    """父轮无码终态帧覆盖子流镜像错误帧后，不得残留子流错误码。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="answer",
            payload={
                "result_type": "error",
                "output": "child failed",
                "code": "model_rate_limited",
                "stream_source_id": "child",
            },
        ),
        SimpleNamespace(
            type="error",
            payload={"error": "Error code: 401 - invalid api key"},
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    response = await adapter.process_message_impl(
        _chat_request("req-code-reset", "sess-code-reset", is_stream=False),
        {"query": "测试任务"},
    )

    assert response.ok is False
    assert response.payload.get("error") == "Error code: 401 - invalid api key"
    assert "code" not in response.payload


# ---------- ⑨ HITL 豁免口径（CR-12413-002：awaiting_hitl_answer） ----------


@pytest.mark.anyio
async def test_stream_stops_after_error_frame_following_hitl_resume(monkeypatch):
    """CR-12413-002：HITL 作答复跑后的错误终态帧不再被粘滞豁免。

    事故链：ask_user 卡 → 作答 resume（suppress 清除、同流续跑）→ 续跑后
    软停恢复耗尽错误帧——hitl_pending_stream 粘滞为 True，豁免停流且
    finally abort 被同一标记抑制，#8387 锁泄漏在 HITL 续跑路径原样重现。
    修复后（awaiting_hitl_answer 随 resume 复位）：错误帧出站即停流，
    close 以 abort 终止仍在续跑的 run。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        # 1) ask_user 卡（permission 中断，合法暂停）。
        SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "source": "permission_interrupt",
                "request_id": "call_hitl_resume",
                "questions": [{"id": "q1", "text": "是否继续？"}],
            },
        ),
        # 2) 作答复跑：协议化恢复信号清除 suppress（in-place 续跑）。
        SimpleNamespace(type="__resume_signal__", payload={"source": "chat"}),
        # 3) 续跑后的软停恢复耗尽错误帧——豁免已随 resume 复位，必须停流。
        SimpleNamespace(
            type="answer",
            payload={"result_type": "error", "output": "思考循环恢复失败，请重试。"},
        ),
        # 4) 残余帧（pre-fix 会被消费转发）现必须被丢弃。
        SimpleNamespace(type="answer", payload={"content": "late final body"}),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-hitl-res", "sess-hitl-res"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    # 卡片与错误帧都出站（错误不吞、卡不丢）。
    assert "chat.ask_user_question" in events
    assert "chat.error" in events
    # 续跑后错误帧出站即停：其后只允许 invocation_paused 收尾帧（hitl 粘性
    # 语义：本轮出过卡——既有口径不变）与 payload=None 的收尾帧。
    tail = events[events.index("chat.error") + 1:]
    assert set(tail) <= {None, "chat.invocation_paused"}
    assert "chat.final" not in tail
    assert not any(
        p.get("content") == "late final body"
        for p in _payloads_of(chunks, "chat.delta")
    )
    # ⑨ 核心：close 必须以 abort 终止续跑中的 run（豁免已随 resume 复位）。
    assert stream.close_calls == [{"abort_active_round": True}]


@pytest.mark.anyio
async def test_stream_pause_without_resume_keeps_round_alive(monkeypatch):
    """CR-12413-002 反向不误伤：卡在飞未作答时 abort 必须被抑制。

    暂停是合法状态（轮次等作答续跑，HITL 暂停保留铁律）：close 不得
    abort，收尾帧为 chat.invocation_paused。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "source": "permission_interrupt",
                "request_id": "call_hitl_wait",
                "questions": [{"id": "q1", "text": "是否继续？"}],
            },
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    chunks = await _collect_stream_events(
        adapter, _chat_request("req-hitl-wait", "sess-hitl-wait"), {"query": "测试任务"},
    )
    events = _events_of(chunks)

    assert "chat.ask_user_question" in events
    # 暂停收尾帧：前端气泡保持开启等作答。
    assert "chat.invocation_paused" in events
    assert "chat.error" not in events
    # 暂停保留：close 不 abort（abort 会清掉中断，破坏暂停）。
    assert stream.close_calls == [{"abort_active_round": False}]


@pytest.mark.anyio
async def test_generator_exit_at_card_yield_keeps_round_alive(monkeypatch):
    """CR-12413-002 修法陷阱回归：GeneratorExit 打在卡片 yield 点。

    调度器收到审批卡即 aclose 消费生成器：GeneratorExit 落在卡片 yield
    点，此刻 suppress_stream_after_hitl 尚未置位（置位点在 yield 之后）。
    若 abort 抑制换用 suppress 判定会误 abort——清掉中断破坏暂停保留。
    awaiting_hitl_answer 在卡片 yield 前置位，能正确抑制。
    """
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(
            type="chat.ask_user_question",
            payload={
                "source": "permission_interrupt",
                "request_id": "call_hitl_exit",
                "questions": [{"id": "q1", "text": "是否继续？"}],
            },
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    gen = adapter.process_message_stream_impl(
        _chat_request("req-hitl-exit", "sess-hitl-exit"), {"query": "测试任务"},
    )
    card = None
    while True:
        chunk = await gen.__anext__()
        if (chunk.payload or {}).get("event_type") == "chat.ask_user_question":
            card = chunk
            break
    assert card is not None
    # 调度器收到卡即断开自己的流：GeneratorExit 打在卡片 yield 点。
    await gen.aclose()

    # 暂停保留：close 不 abort（GeneratorExit 时刻卡仍在等作答）。
    assert stream.close_calls == [{"abort_active_round": False}]


@pytest.mark.anyio
async def test_chat_final_before_chat_error_passes_through(monkeypatch):
    """守卫是方向性的：先 final 后 error 的正常顺序不受影响。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    stream = _FakeInteractionStream([
        SimpleNamespace(type="answer", payload={"output": "final body"}),
        SimpleNamespace(
            type="answer",
            payload={"result_type": "error", "output": "后续运行失败。"},
        ),
    ])
    adapter._instance.attach_output = AsyncMock(return_value=stream)  # pylint: disable=protected-access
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


class _RaisingStreamAdapter:
    """Fake adapter that raises a stream exception to exercise facade error frames."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def process_message_stream_impl(self, request: AgentRequest, _inputs: dict) -> object:
        if False:
            yield None
        raise self._exc


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "expected_code"),
    [
        ("Error code: 401 - invalid api key", None),
        ("model failed", "internal_error"),
        ("Error code: 400 - image_url content unsafe", "image_url_unsafe"),
    ],
)
async def test_facade_stream_exception_error_frame_codes(monkeypatch, message, expected_code):
    swarm = _build_facade_swarm(monkeypatch, [])
    swarm._adapter = _RaisingStreamAdapter(RuntimeError(message))  # pylint: disable=protected-access
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)
    chunks = await _collect_facade_chunks(swarm, _facade_request("r", "s"))
    errors = [chunk.payload for chunk in chunks if (chunk.payload or {}).get("event_type") == "chat.error"]
    assert errors, "stream exception must surface as chat.error"
    error = errors[-1]
    assert "Error code:" in error["error"] or error["error"] == message
    assert error["error_type"] == "RuntimeError"
    if expected_code is None:
        assert "code" not in error
    else:
        assert error["code"] == expected_code


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("message", "expected_code"),
    [
        ("Error code: 401 - invalid api key", None),
        ("model failed", "internal_error"),
        ("Error code: 400 - image_url content unsafe", "image_url_unsafe"),
    ],
)
async def test_adapter_outer_exception_error_frame_codes(monkeypatch, message, expected_code):
    adapter = _adapter_ready_for_stream(monkeypatch)
    adapter._instance.attach_output = AsyncMock(side_effect=RuntimeError(message))  # pylint: disable=protected-access
    chunks = await _collect_stream_events(
        adapter, _chat_request("req-outer-err", "sess-outer-err"), {"query": "测试任务"}
    )
    errors = _payloads_of(chunks, "chat.error")
    assert errors, "outer exception must surface as chat.error"
    error = errors[-1]
    assert message in error["error"]
    assert error["error_type"] == "RuntimeError"
    if expected_code is None:
        assert "code" not in error
    else:
        assert error["code"] == expected_code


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
