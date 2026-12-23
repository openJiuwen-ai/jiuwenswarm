# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Unit tests for reasoning-only empty visible-reply fallback."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

import pytest

from jiuwenswarm.common.chat_final import (
    fill_reasoning_only_empty_final_content,
    reasoning_only_empty_reply_fallback_text,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.deep.pure_helpers import (
    _apply_reasoning_only_empty_reply_fallback,
    _should_fill_reasoning_only_empty_final,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
    _drain_final_content_to_deltas,
)


def test_reasoning_only_empty_reply_fallback_text_zh_and_en() -> None:
    zh = reasoning_only_empty_reply_fallback_text("zh")
    en = reasoning_only_empty_reply_fallback_text("en")
    assert zh.startswith("本轮未生成可见回复")
    assert en.startswith("No visible reply was generated this turn")


def test_fill_reasoning_only_empty_final_content_gates() -> None:
    fallback = reasoning_only_empty_reply_fallback_text("zh")

    assert (
        fill_reasoning_only_empty_final_content(
            content="",
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == fallback
    )
    assert (
        fill_reasoning_only_empty_final_content(
            content="",
            has_visible_streamed_text=True,
            has_reasoning=True,
            lang="zh",
        )
        == ""
    )
    assert (
        fill_reasoning_only_empty_final_content(
            content="",
            has_visible_streamed_text=False,
            has_reasoning=False,
            lang="zh",
        )
        == ""
    )
    assert (
        fill_reasoning_only_empty_final_content(
            content="已添加待办",
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == "已添加待办"
    )


def test_fill_reasoning_only_empty_final_content_treats_outbound_envelope_as_empty() -> None:
    fallback = reasoning_only_empty_reply_fallback_text("zh")

    # 仅含出站信封 = 空可见回复 → 兜底（issue #8428 的现象）
    assert (
        fill_reasoning_only_empty_final_content(
            content="[[reply_to_current]] [[end]]",
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == fallback
    )
    assert (
        fill_reasoning_only_empty_final_content(
            content="[[reply_to_current]]\n[[end]]",
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == fallback
    )
    # 空白 / 大小写变体
    assert (
        fill_reasoning_only_empty_final_content(
            content="  [[ reply_to_current ]]  [[ END ]]  ",
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == fallback
    )

    # 信封里包了正文 → 非空，保持原文不覆盖
    body = "[[reply_to_current]] 审查结论如下 [[end]]"
    assert (
        fill_reasoning_only_empty_final_content(
            content=body,
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == body
    )
    # 正文中间提到标记 → 不误伤
    mention = "用户问 [[reply_to_current]] 和 [[end]] 是什么意思"
    assert (
        fill_reasoning_only_empty_final_content(
            content=mention,
            has_visible_streamed_text=False,
            has_reasoning=True,
            lang="zh",
        )
        == mention
    )

    # 不满足补白条件时，仅信封仍等同空正文：既不复用流式文案，也不返回协议信封。
    envelope = "[[reply_to_current]] [[end]]"
    assert (
        fill_reasoning_only_empty_final_content(
            content=envelope,
            has_visible_streamed_text=True,
            has_reasoning=True,
            lang="zh",
        )
        == ""
    )
    assert (
        fill_reasoning_only_empty_final_content(
            content=envelope,
            has_visible_streamed_text=False,
            has_reasoning=False,
            lang="zh",
        )
        == ""
    )


@pytest.mark.parametrize(
    "content",
    [
        "[[reply_to_current]] [[end]]",
        "  [[ reply_to_current ]]\n[[ END ]]  ",
    ],
)
@pytest.mark.parametrize("preserve_final_content", [False, True])
def test_deep_adapter_fills_envelope_only_final_before_draining_delta(
    content: str,
    preserve_final_content: bool,
) -> None:
    """生产 deep 链路：仅信封 final 先走兜底，再由 drain 送出真实可见文案。"""
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._resolve_runtime_language = MagicMock(return_value="zh")
    parsed = {"event_type": "chat.final", "content": content}

    assert _should_fill_reasoning_only_empty_final(
        parsed,
        had_reasoning_output=True,
        visible_text_since_last_final=False,
    )
    adapter._fill_reasoning_only_empty_final_if_needed(
        parsed,
        had_reasoning_output=True,
        visible_text_since_last_final=False,
    )
    assert parsed["content"] == fallback

    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text="",
        chunk_payload=None,
        preserve_final_content=preserve_final_content,
    )
    assert deltas == [{"event_type": "chat.delta", "content": fallback}]
    # 普通轮 final 只留尾标记；cron_* 保留兜底正文作为落库/镜像回退。
    assert parsed["content"] == (fallback if preserve_final_content else "")


def test_deep_envelope_gate_keeps_non_empty_body_and_visibility_rules() -> None:
    """只有仅含信封才等同空；正文包信封、无 reasoning、已有可见流均不误补白。"""
    for body in (
        "[[reply_to_current]] 审查结论如下 [[end]]",
        "用户问 [[reply_to_current]] 和 [[end]] 是什么意思",
    ):
        assert not _should_fill_reasoning_only_empty_final(
            {"event_type": "chat.final", "content": body},
            had_reasoning_output=True,
            visible_text_since_last_final=False,
        )
    envelope = {"event_type": "chat.final", "content": "[[reply_to_current]] [[end]]"}
    assert not _should_fill_reasoning_only_empty_final(
        envelope,
        had_reasoning_output=False,
        visible_text_since_last_final=False,
    )
    assert not _should_fill_reasoning_only_empty_final(
        envelope,
        had_reasoning_output=True,
        visible_text_since_last_final=True,
    )


def test_deep_adapter_apply_preserves_dedicated_fallback() -> None:
    assert (
        _apply_reasoning_only_empty_reply_fallback(
            has_streamed_content=False,
            had_reasoning_output=True,
            fallback_content="Plan approved.",
            reasoning_only_fallback="FALLBACK",
        )
        == "Plan approved."
    )
    assert (
        _apply_reasoning_only_empty_reply_fallback(
            has_streamed_content=False,
            had_reasoning_output=True,
            fallback_content="",
            reasoning_only_fallback="FALLBACK",
        )
        == "FALLBACK"
    )
    assert (
        _apply_reasoning_only_empty_reply_fallback(
            has_streamed_content=True,
            had_reasoning_output=True,
            fallback_content="",
            reasoning_only_fallback="FALLBACK",
        )
        == ""
    )


def test_deep_adapter_apply_skips_generic_fallback_after_chat_error() -> None:
    """报错轮次的尾部合成 final 不得再注入“本轮未生成可见回复”。"""
    assert (
        _apply_reasoning_only_empty_reply_fallback(
            has_streamed_content=False,
            had_reasoning_output=True,
            fallback_content="",
            reasoning_only_fallback="FALLBACK",
            emitted_chat_error=True,
        )
        == ""
    )
    # 专用 fallback（如 plan-exit）仍优先于错误门控。
    assert (
        _apply_reasoning_only_empty_reply_fallback(
            has_streamed_content=False,
            had_reasoning_output=True,
            fallback_content="Plan approved.",
            reasoning_only_fallback="FALLBACK",
            emitted_chat_error=True,
        )
        == "Plan approved."
    )


def test_deep_adapter_fallback_follows_runtime_language() -> None:
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._resolve_runtime_language = MagicMock(return_value="en")
    assert adapter._reasoning_only_empty_reply_fallback().startswith("No visible reply")
    adapter._resolve_runtime_language.return_value = "zh"
    assert adapter._reasoning_only_empty_reply_fallback().startswith("本轮未生成可见回复")


# ── 外层 interface.py 模型空响应降级为结尾语气泡（BUG20261208434153 / B_15） ──


class _ScriptedFacadeAdapter:
    """支持同时模拟 AgentResponseChunk 路与 raw dict 路的脚本化适配器。"""

    def __init__(self, items: list[Any]) -> None:
        self._items = items

    async def process_message_stream_impl(self, request: AgentRequest, _inputs: dict) -> Any:
        for item in self._items:
            if isinstance(item, tuple) and item[0] == "raw_dict":
                yield dict(item[1])
            elif isinstance(item, tuple) and item[0] == "chunk":
                payload, is_complete = item[1], item[2]
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=dict(payload),
                    is_complete=is_complete,
                )
            else:
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=dict(item),
                    is_complete=False,
                )


def _build_facade_swarm(monkeypatch: pytest.MonkeyPatch, items: list[Any]):
    swarm = interface_module.JiuWenSwarm()
    swarm._adapter = _ScriptedFacadeAdapter(items)  # pylint: disable=protected-access
    swarm._sdk_name = "harness"  # pylint: disable=protected-access
    monkeypatch.setattr(swarm, "_build_inputs", lambda request: ({}, "local", "测试任务"))
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "is_auto_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "is_memory_enabled", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(interface_module, "_schedule_symphony_session_feedback", lambda *_args: None)
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    return swarm


def _facade_request(
    request_id: str,
    session_id: str,
    *,
    channel_id: str = "web",
    params: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> AgentRequest:
    base_params: dict[str, Any] = {"query": "测试任务", "mode": "agent"}
    if params:
        base_params.update(params)
    return AgentRequest(
        request_id=request_id,
        req_method=ReqMethod.CHAT_SEND,
        channel_id=channel_id,
        session_id=session_id,
        params=base_params,
        metadata=metadata,
        is_stream=True,
    )


async def _fake_finalize(content: str, **_kwargs) -> str:
    return content


async def _run_facade(
    monkeypatch: pytest.MonkeyPatch,
    items: list[Any],
    request: AgentRequest,
) -> tuple[list[AgentResponseChunk], list[dict[str, Any]]]:
    swarm = _build_facade_swarm(monkeypatch, items)
    history: list[dict[str, Any]] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)
    try:
        chunks = [chunk async for chunk in swarm.process_message_stream(request)]
    finally:
        await swarm._session_manager.close_all_sessions()
    return chunks, history


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dict_path", [False, True])
async def test_main_stream_already_filled_swallows_empty_response_error(
    monkeypatch, caplog, use_dict_path: bool,
):
    """本案顺序：先补白 final、后到 model_empty_response error → 仅 1 个结尾语，无 error。"""
    caplog.set_level(logging.WARNING)
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    raw_frames = [
        {"event_type": "chat.reasoning", "content": "思考了一下"},
        {"event_type": "chat.final", "content": ""},
        {
            "event_type": "chat.error",
            "code": "model_empty_response",
            "finish_reason": "stop",
            "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
        },
    ]
    items = [("raw_dict", f) for f in raw_frames] if use_dict_path else raw_frames
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request("req-degrade-filled", "sess-degrade-filled"),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" not in events
    final_payloads = [
        c.payload for c in chunks if (c.payload or {}).get("event_type") == "chat.final"
    ]
    assert len(final_payloads) == 1
    assert final_payloads[0].get("content") == fallback
    assert chunks[-1].is_complete is True

    assert all(r.get("event_type") != "chat.error" for r in history)
    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 1
    assert history_finals[0].get("content") == fallback

    warn_logs = [
        r.getMessage()
        for r in caplog.records
        if "[empty-response-degraded]" in r.getMessage()
    ]
    assert len(warn_logs) == 1
    assert "already_filled=True" in warn_logs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dict_path", [False, True])
async def test_facade_fills_envelope_only_final_without_visible_deltas(
    monkeypatch, use_dict_path: bool,
):
    """facade 两路消费：只有 reasoning + 仅信封 final 时也必须补白，不能把信封当正文。"""
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    raw_frames = [
        {"event_type": "chat.reasoning", "content": "思考了一下"},
        {"event_type": "chat.final", "content": "[[reply_to_current]] [[end]]"},
    ]
    items = [("raw_dict", f) for f in raw_frames] if use_dict_path else raw_frames
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request(
            f"req-envelope-fill-{use_dict_path}",
            f"sess-envelope-fill-{use_dict_path}",
        ),
    )

    final_payloads = [
        c.payload for c in chunks if (c.payload or {}).get("event_type") == "chat.final"
    ]
    assert len(final_payloads) == 1
    assert final_payloads[0].get("content") == fallback
    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 1
    assert history_finals[0].get("content") == fallback
    assert all("[[reply_to_current]]" not in str((c.payload or {}).get("content")) for c in chunks)
    assert all("[[reply_to_current]]" not in str(r.get("content")) for r in history)


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dict_path", [False, True])
async def test_facade_merges_streamed_answer_into_envelope_only_final(
    monkeypatch, use_dict_path: bool,
):
    """facade 两路消费：已有可见 delta 时，仅信封 final 视为空体并合并真实正文，不补兜底。"""
    answer = "这是已经流式送达的审查结果。"
    raw_frames = [
        {"event_type": "chat.delta", "content": answer},
        {"event_type": "chat.final", "content": "[[reply_to_current]] [[end]]"},
    ]
    items = [("raw_dict", f) for f in raw_frames] if use_dict_path else raw_frames
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request(
            f"req-envelope-merge-{use_dict_path}",
            f"sess-envelope-merge-{use_dict_path}",
        ),
    )

    final_payloads = [
        c.payload for c in chunks if (c.payload or {}).get("event_type") == "chat.final"
    ]
    assert len(final_payloads) == 1
    # 正文已经流式送达：wire final 清空防重复追加，历史保留真实答案。
    assert final_payloads[0].get("content") == ""
    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 1
    assert history_finals[0].get("content") == answer
    assert all("[[reply_to_current]]" not in str((c.payload or {}).get("content")) for c in chunks)
    assert all("[[reply_to_current]]" not in str(r.get("content")) for r in history)


@pytest.mark.asyncio
async def test_already_filled_with_terminal_error_chunk_preserves_is_complete_without_history_dup(
    monkeypatch,
):
    """已补发后若吞掉的 error 帧带 is_complete=True，发纯终结帧且不重复写历史。"""
    items = [
        ("chunk", {"event_type": "chat.reasoning", "content": "思考"}, False),
        ("chunk", {"event_type": "chat.final", "content": ""}, False),
        (
            "chunk",
            {
                "event_type": "chat.error",
                "code": "model_empty_response",
                "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
            },
            True,
        ),
    ]
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request("req-degrade-term", "sess-degrade-term"),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" not in events
    assert chunks[-1].is_complete is True
    assert chunks[-1].payload == {"is_complete": True}

    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 1
    assert history_finals[0].get("content") == reasoning_only_empty_reply_fallback_text("zh")


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dict_path", [False, True])
async def test_main_stream_unfilled_degrades_error_to_notice_delta_and_final(
    monkeypatch, caplog, use_dict_path: bool,
):
    """未补白（error 先到）：显式出站结尾语 delta + final，无 chat.error，并写入历史。"""
    caplog.set_level(logging.WARNING)
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    raw_frames = [
        {
            "event_type": "chat.error",
            "code": "model_empty_response",
            "finish_reason": "null",
            "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
        },
    ]
    items = [("raw_dict", f) for f in raw_frames] if use_dict_path else raw_frames
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request("req-degrade-unfilled", "sess-degrade-unfilled"),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" not in events
    assert "chat.delta" in events
    assert "chat.final" in events
    assert events.index("chat.delta") < events.index("chat.final")

    delta_payloads = [
        c.payload for c in chunks if (c.payload or {}).get("event_type") == "chat.delta"
    ]
    assert any(p.get("content") == fallback for p in delta_payloads)
    assert chunks[-1].is_complete is True

    assert all(r.get("event_type") != "chat.error" for r in history)
    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 1
    assert history_finals[0].get("content") == fallback

    warn_logs = [
        r.getMessage()
        for r in caplog.records
        if "[empty-response-degraded]" in r.getMessage()
    ]
    assert len(warn_logs) == 1
    assert "already_filled=False" in warn_logs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dict_path", [False, True])
async def test_tool_call_resets_filled_flag_so_later_empty_error_emits_notice(
    monkeypatch, caplog, use_dict_path: bool,
):
    """前段补白后经 chat.tool_call 再遇空响应 error，应重新发出结尾语而不静默吞掉。"""
    caplog.set_level(logging.WARNING)
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    raw_frames = [
        {"event_type": "chat.reasoning", "content": "第一段思考"},
        {"event_type": "chat.final", "content": ""},
        {"event_type": "chat.tool_call", "tool_call": {"name": "bash"}},
        {
            "event_type": "chat.error",
            "code": "model_empty_response",
            "finish_reason": "stop",
            "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
        },
    ]
    items = [("raw_dict", f) for f in raw_frames] if use_dict_path else raw_frames
    chunks, history = await _run_facade(
        monkeypatch,
        items,
        _facade_request("req-degrade-tool-reset", "sess-degrade-tool-reset"),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" not in events
    tool_idx = events.index("chat.tool_call")
    assert any(
        idx > tool_idx
        and (c.payload or {}).get("event_type") == "chat.delta"
        and (c.payload or {}).get("content") == fallback
        for idx, c in enumerate(chunks)
    )
    assert all(r.get("event_type") != "chat.error" for r in history)
    history_finals = [r for r in history if r.get("event_type") == "chat.final"]
    assert len(history_finals) == 2

    warn_logs = [
        r.getMessage()
        for r in caplog.records
        if "[empty-response-degraded]" in r.getMessage()
    ]
    assert len(warn_logs) == 1
    assert "already_filled=False" in warn_logs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_name,frame_extra,req_kwargs",
    [
        (
            "foreign_substream",
            {"code": "model_empty_response", "stream_source_id": "member_1"},
            {},
        ),
        (
            "cron_params",
            {"code": "model_empty_response"},
            {"params": {"cron": {"job_id": "job-1"}}},
        ),
        (
            "scheduler_metadata",
            {"code": "model_empty_response"},
            {"metadata": {"officeace_scheduler": {"source": "scheduler", "task_id": "t1"}}},
        ),
        (
            "moderation_sensitive",
            {"code": "sensitive"},
            {},
        ),
        (
            "moderation_content_filter",
            {"code": "content_filter"},
            {},
        ),
    ],
)
async def test_non_target_streams_and_moderation_keep_chat_error(
    monkeypatch, caplog, case_name: str, frame_extra: dict[str, Any], req_kwargs: dict[str, Any],
):
    """子流、定时任务、审核拦截均不降级，原样下发 chat.error。"""
    caplog.set_level(logging.WARNING)
    error_frame = {
        "event_type": "chat.error",
        "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
        **frame_extra,
    }
    chunks, _ = await _run_facade(
        monkeypatch,
        [error_frame],
        _facade_request(f"req-keep-{case_name}", f"sess-keep-{case_name}", **req_kwargs),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" in events
    assert "chat.final" not in events
    assert not any("[empty-response-degraded]" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a2ui_suppressed_degraded_empty_response_not_duplicated_at_stream_end(
    monkeypatch,
):
    """A2UI suppress 激活后再遇空响应降级，流结束处不重复落库也不重发 a2ui_resend final。"""
    fallback = reasoning_only_empty_reply_fallback_text("zh")
    monkeypatch.setattr(
        interface_module,
        "_a2ui_suppress_should_engage",
        lambda _suppress_active, _split, is_foreign: (not is_foreign),
    )
    frames = [
        {"event_type": "chat.delta", "content": "前置 A2UI 片段"},
        {"event_type": "chat.tool_call", "tool_call": {"name": "bash"}},
        {
            "event_type": "chat.error",
            "code": "model_empty_response",
            "finish_reason": "stop",
            "error": "模型未返回有效内容（空响应），请重试或检查上下文。",
        },
    ]
    chunks, history = await _run_facade(
        monkeypatch,
        frames,
        _facade_request("req-degrade-a2ui", "sess-degrade-a2ui"),
    )

    events = [(c.payload or {}).get("event_type") for c in chunks]
    assert "chat.error" not in events
    assert not any((c.payload or {}).get("a2ui_resend") for c in chunks)

    final_chunks = [
        c.payload for c in chunks if (c.payload or {}).get("event_type") == "chat.final"
    ]
    assert len(final_chunks) == 1

    history_finals = [
        r for r in history if r.get("event_type") == "chat.final" and r.get("content") == fallback
    ]
    assert len(history_finals) == 1
