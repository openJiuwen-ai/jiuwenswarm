# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Regression: chat.final body must not triple on delta + final + post-tool \\n\\n."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import _drain_final_content_to_deltas


def test_drain_final_clears_content_after_reroute() -> None:
    parsed = {"event_type": "chat.final", "content": "已为你添加待办事项"}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text="",
        chunk_payload=None,
    )
    assert len(deltas) == 1
    assert deltas[0]["event_type"] == "chat.delta"
    assert deltas[0]["content"] == "已为你添加待办事项"
    assert parsed["content"] == ""


def test_drain_final_clears_when_already_streamed_without_reroute() -> None:
    body = "已为你添加待办事项"
    parsed = {"event_type": "chat.final", "content": body}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text=body,
        chunk_payload=None,
    )
    assert deltas == []
    assert parsed["content"] == ""


def test_drain_final_skips_when_substantial_stream_already_present() -> None:
    body = "已为你添加待办事项：完整确认正文会比较长一些"
    # Partial but substantial stream (simulates llm_output before answer).
    streamed = body[: max(8, len(body) // 2)]
    parsed = {"event_type": "chat.final", "content": body}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text=streamed,
        chunk_payload=None,
    )
    assert deltas == []
    assert parsed["content"] == ""


def test_drain_final_noop_for_non_final() -> None:
    parsed = {"event_type": "chat.delta", "content": "x"}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text="",
        chunk_payload=None,
    )
    assert deltas == []
    assert parsed["content"] == "x"


@pytest.mark.parametrize("preserve_final_content", [False, True])
@pytest.mark.parametrize(
    "content",
    [
        "[[reply_to_current]] [[end]]",
        "[[ reply_to_current ]]\n[[ END ]]",
        "[[reply_to_current]] [[reply_to_current]] [[end]]",
    ],
)
def test_drain_discards_envelope_only_final_without_rerouting_delta(
    content: str,
    preserve_final_content: bool,
) -> None:
    """仅含出站信封的 final 等同空体：不重路由成 chat.delta，也不残留到 final。"""
    parsed = {"event_type": "chat.final", "content": content}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text="",
        chunk_payload=None,
        preserve_final_content=preserve_final_content,
    )
    assert deltas == []
    assert parsed["content"] == ""


@pytest.mark.parametrize("preserve_final_content", [False, True])
@pytest.mark.parametrize(
    "content, expected",
    [
        (
            "[[reply_to_current]] 审查结论如下 [[end]]",
            "审查结论如下",
        ),
        (
            "  [[ reply_to_current ]]\n审查结论如下\n[[ END ]]  ",
            "审查结论如下",
        ),
        (
            "[[reply_to_current]] 第一段\n\n第二段 [[end]]",
            "第一段\n\n第二段",
        ),
        (
            "用户问 [[reply_to_current]] 和 [[end]] 是什么意思",
            "用户问 [[reply_to_current]] 和 [[end]] 是什么意思",
        ),
    ],
)
def test_drain_strips_boundary_envelope_before_rerouting_visible_body(
    content: str,
    expected: str,
    preserve_final_content: bool,
) -> None:
    """包裹实质正文时去壳后只送纯正文；正文中间提及标记不误伤。"""
    parsed = {"event_type": "chat.final", "content": content}
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text="",
        chunk_payload=None,
        preserve_final_content=preserve_final_content,
    )
    assert deltas == [{"event_type": "chat.delta", "content": expected}]
    # 普通轮 final 只留尾标记；cron_* 回退保留的 final 也必须是不带信封的正文。
    assert parsed["content"] == (expected if preserve_final_content else "")


@pytest.mark.parametrize("preserve_final_content", [False, True])
def test_drain_dedups_unwrapped_final_against_plain_streamed_body(
    preserve_final_content: bool,
) -> None:
    """已流式送达纯正文时，包裹同一正文的 final 去壳后识别为重复，不再补发。"""
    body = "审查结论如下"
    parsed = {
        "event_type": "chat.final",
        "content": f"[[reply_to_current]] {body} [[end]]",
    }
    deltas = _drain_final_content_to_deltas(
        parsed,
        segment_streamed_text=body,
        chunk_payload=None,
        preserve_final_content=preserve_final_content,
    )
    assert deltas == []
    assert parsed["content"] == (body if preserve_final_content else "")
