# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""strip_synthetic_markers: whole-line abort-marker scrubbing on answer text.

Line-exact by design: content that merely mentions a marker (quoted or
embedded) stays untouched.
"""

from __future__ import annotations

from jiuwenswarm.common.chat_final import (
    SYNTHETIC_ABORT_MARKERS,
    marker_only_final_error_text,
    strip_synthetic_markers,
)


def test_strips_exact_marker_line() -> None:
    assert strip_synthetic_markers(
        "答案正文。\n[Request failed with unexpected error]\n"
    ) == "答案正文。"


def test_strips_marker_only_text_to_empty() -> None:
    assert strip_synthetic_markers("[Request failed with unexpected error]") == ""
    assert strip_synthetic_markers("  [Request cancelled by user]  ") == ""


def test_strips_every_known_marker_inline() -> None:
    for marker in SYNTHETIC_ABORT_MARKERS:
        assert strip_synthetic_markers(f"前文。\n{marker}\n后文。") == "前文。\n后文。"


def test_collapses_excess_newlines_after_strip() -> None:
    text = "前文。\n\n\n[Request failed with unexpected error]\n\n\n\n后文。"
    assert strip_synthetic_markers(text) == "前文。\n\n后文。"


def test_preserves_embedded_mention() -> None:
    """转述 / 引用 marker 的正常内容绝不剥离。"""
    quoted = '错误是 "[Request failed with unexpected error]"（模型网关返回）'
    assert strip_synthetic_markers(quoted) == quoted
    embedded = "[Request failed with unexpected error] 请重试"
    assert strip_synthetic_markers(embedded) == embedded


def test_passthrough_when_no_marker() -> None:
    assert strip_synthetic_markers("正常回答。\n第二行。") == "正常回答。\n第二行。"


def test_none_and_empty_inputs() -> None:
    assert strip_synthetic_markers(None) == ""
    assert strip_synthetic_markers("") == ""


def test_marker_only_error_text_localized() -> None:
    assert "上一轮模型调用异常" in marker_only_final_error_text("zh")
    assert "model gateway" in marker_only_final_error_text("en")
    # 未知语言回退中文
    assert "上一轮模型调用异常" in marker_only_final_error_text("")
