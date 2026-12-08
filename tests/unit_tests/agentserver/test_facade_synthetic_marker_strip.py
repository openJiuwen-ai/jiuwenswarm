# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

# pylint: disable=protected-access

"""流级回归：合成 abort marker 不得以假成功终稿落地。

agent-core 在模型流异常 / 取消收尾时把英文占位符持久化进会话上下文，模型会在
后续轮把该串复述进正文。facade 层三道闸门：

- 整段拼接后整行剥离 chat.final / durable 段落里的 marker（分词切碎场景）。
- 整轮只剩 marker（剥离后无任何可见正文）→ 转 coded ``chat.error``，不发
  假成功 ``chat.final``。
- 正常内容里转述 / 引用 marker 不受影响；合法空 final（纯工具轮）不误转错误。
"""

from __future__ import annotations

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

_MARKER = "[Request failed with unexpected error]"


class _ScriptedStreamAdapter:
    """按脚本逐帧 yield 的 fake adapter（与 test_foreign_stream_bookkeeping 同款）。"""

    def __init__(self, frames: list[dict[str, str]]) -> None:
        self._frames = frames

    async def process_message_stream_impl(self, request: AgentRequest, _inputs: dict) -> object:
        for payload in self._frames:
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload=dict(payload),
                is_complete=False,
            )


def _build_swarm(monkeypatch: pytest.MonkeyPatch, frames: list[dict[str, str]]):
    swarm = interface_module.JiuWenSwarm()
    swarm._adapter = _ScriptedStreamAdapter(frames)
    swarm._sdk_name = "harness"
    monkeypatch.setattr(swarm, "_build_inputs", lambda request: ({}, "local", "查询"))
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "is_auto_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "is_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "_schedule_symphony_session_feedback", lambda *_args: None)
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    return swarm


def _request() -> AgentRequest:
    return AgentRequest(
        request_id="req-marker-strip",
        req_method=ReqMethod.CHAT_SEND,
        channel_id="web",
        session_id="session-marker-strip",
        params={"query": "查询", "mode": "agent"},
        is_stream=True,
    )


async def _collect(swarm, request: AgentRequest) -> list[AgentResponseChunk]:
    return [chunk async for chunk in swarm.process_message_stream(request)]


def _assistant_finals(history: list[dict]) -> list[str]:
    return [
        record["content"]
        for record in history
        if record.get("role") == "assistant" and record.get("event_type") == "chat.final"
    ]


def _assistant_errors(history: list[dict]) -> list[str]:
    return [
        record["content"]
        for record in history
        if record.get("role") == "assistant" and record.get("event_type") == "chat.error"
    ]


@pytest.mark.asyncio
async def test_marker_line_in_final_is_stripped_from_history_and_wire(monkeypatch):
    """final 帧里整行 marker 剥离：history 与 wire 都不含占位符。"""
    frames = [
        {"event_type": "chat.delta", "content": "答案正文。"},
        {"event_type": "chat.final", "content": f"答案正文。\n{_MARKER}\n"},
    ]
    swarm = _build_swarm(monkeypatch, frames)

    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))

    finalized_inputs: list[str] = []

    async def fake_finalize(content, **_kwargs):
        finalized_inputs.append(content)
        return content

    monkeypatch.setattr(
        interface_module, "finalize_assistant_response_if_a2ui", fake_finalize
    )

    try:
        chunks = await _collect(swarm, _request())
    finally:
        await swarm._session_manager.close_all_sessions()

    # history 里的 final 不含 marker
    assert _assistant_finals(history) == ["答案正文。"]
    # 收尾组装（a2ui finalize / memory hook 输入）不含 marker
    assert finalized_inputs == ["答案正文。"]
    # wire 上的 final 帧内容已剥离
    wire_finals = [
        (chunk.payload or {}).get("content", "")
        for chunk in chunks
        if (chunk.payload or {}).get("event_type") == "chat.final"
    ]
    assert wire_finals == ["答案正文。"]
    # 没有任何历史记录携带 marker
    assert all(_MARKER not in str(record.get("content") or "") for record in history)


@pytest.mark.asyncio
async def test_marker_only_turn_converts_to_chat_error(monkeypatch):
    """整轮只剩被分词切碎的 marker（delta 跨 chunk + 空 final）→ coded chat.error。"""
    frames = [
        {"event_type": "chat.delta", "content": "[Request failed"},
        {"event_type": "chat.delta", "content": " with unexpected error]"},
        {"event_type": "chat.final", "content": ""},
    ]
    swarm = _build_swarm(monkeypatch, frames)

    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))

    finalized_inputs: list[str] = []

    async def fake_finalize(content, **_kwargs):
        finalized_inputs.append(content)
        return content

    monkeypatch.setattr(
        interface_module, "finalize_assistant_response_if_a2ui", fake_finalize
    )

    try:
        chunks = await _collect(swarm, _request())
    finally:
        await swarm._session_manager.close_all_sessions()

    # 没有假成功 final 落库
    assert _assistant_finals(history) == []
    # 有 coded chat.error（带用户可读中文文案）
    errors = _assistant_errors(history)
    assert len(errors) == 1
    assert "模型调用异常" in errors[0]
    # wire 上有 chat.error 帧
    wire_error_types = [
        (chunk.payload or {}).get("event_type")
        for chunk in chunks
        if isinstance(chunk.payload, dict)
    ]
    assert "chat.error" in wire_error_types
    # a2ui finalize 收到的是空串（错误帧不进正文组装）
    assert finalized_inputs == [""]


@pytest.mark.asyncio
async def test_marker_straddling_deltas_with_real_final_keeps_answer(monkeypatch):
    """delta 里跨 chunk 的 marker + 真实 final：final 原样保留，marker 不落库。"""
    frames = [
        {"event_type": "chat.delta", "content": "[Request failed"},
        {"event_type": "chat.delta", "content": " with unexpected error]"},
        {"event_type": "chat.final", "content": "真实答案。"},
    ]
    swarm = _build_swarm(monkeypatch, frames)

    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))

    finalized_inputs: list[str] = []

    async def fake_finalize(content, **_kwargs):
        finalized_inputs.append(content)
        return content

    monkeypatch.setattr(
        interface_module, "finalize_assistant_response_if_a2ui", fake_finalize
    )

    try:
        chunks = await _collect(swarm, _request())
    finally:
        await swarm._session_manager.close_all_sessions()

    assert _assistant_finals(history) == ["真实答案。"]
    assert finalized_inputs == ["真实答案。"]
    assert all(_MARKER not in str(record.get("content") or "") for record in history)


@pytest.mark.asyncio
async def test_tool_call_boundary_marker_only_deltas_not_persisted(monkeypatch):
    """tool_call 边界持久化 durable 段落：marker-only 段剥空后不写假成功 history。"""
    frames = [
        {"event_type": "chat.delta", "content": "[Request failed"},
        {"event_type": "chat.delta", "content": " with unexpected error]"},
        # 工具调用边界触发 _persist_pending_final_text
        {"event_type": "chat.tool_call", "content": ""},
        # 工具后有真实正文
        {"event_type": "chat.delta", "content": "查询结果如下。"},
        {"event_type": "chat.final", "content": "查询结果如下。"},
    ]
    swarm = _build_swarm(monkeypatch, frames)

    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))

    finalized_inputs: list[str] = []

    async def fake_finalize(content, **_kwargs):
        finalized_inputs.append(content)
        return content

    monkeypatch.setattr(
        interface_module, "finalize_assistant_response_if_a2ui", fake_finalize
    )

    try:
        chunks = await _collect(swarm, _request())
    finally:
        await swarm._session_manager.close_all_sessions()

    # 边界持久化只有真实正文段；marker-only 段被剥空跳过
    persisted_finals = _assistant_finals(history)
    assert persisted_finals == ["查询结果如下。"]
    assert finalized_inputs == ["查询结果如下。"]
    assert all(_MARKER not in str(record.get("content") or "") for record in history)


@pytest.mark.asyncio
async def test_legitimate_empty_final_without_markers_not_converted(monkeypatch):
    """纯工具轮的合法空 final（无 marker）不得误转 chat.error。"""
    frames = [
        {"event_type": "chat.delta", "content": "第一段正文。"},
        {"event_type": "chat.tool_call", "content": ""},
        # 工具后无正文、无 reasoning 的空 final（trailer 收口）
        {"event_type": "chat.final", "content": ""},
    ]
    swarm = _build_swarm(monkeypatch, frames)

    history: list[dict] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))

    finalized_inputs: list[str] = []

    async def fake_finalize(content, **_kwargs):
        finalized_inputs.append(content)
        return content

    monkeypatch.setattr(
        interface_module, "finalize_assistant_response_if_a2ui", fake_finalize
    )

    try:
        chunks = await _collect(swarm, _request())
    finally:
        await swarm._session_manager.close_all_sessions()

    # 边界段落照常落库；空 final 原样落库（不转错误）。
    # 结算 assistant_message 为空是既有行为（tool_call 边界清空
    # final_answer_chunks，与本修复无关）。
    persisted_finals = _assistant_finals(history)
    assert "第一段正文。" in persisted_finals
    assert "" in persisted_finals
    assert _assistant_errors(history) == []
    assert finalized_inputs == [""]
