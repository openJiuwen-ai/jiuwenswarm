# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Abort markers must never reach a user-facing chat bubble.

``openjiuwen`` closes a cancelled/failed turn with a synthetic assistant message
whose content is ``[Request failed with unexpected error]`` (or the cancelled
variant). That placeholder keeps role alternation legal for the provider; it is
not a reply. agent-core now neutralises the model-visible copy, and this scrub is
the outbound second line of defence for already-persisted history.
"""

import pytest

from jiuwenswarm.server.runtime.agent_adapter.abort_marker_scrub import (
    ABORT_MARKER_CANCELLED,
    ABORT_MARKER_EMPTY_FALLBACK,
    ABORT_MARKER_TEXTS,
    ABORT_MARKER_UNEXPECTED,
    has_abort_marker,
    scrub_abort_markers,
)


def test_scrub_removes_trailing_marker_from_reply():
    """The production shape: reply body, newline, then the placeholder."""
    raw = "让我先读取这些文件的内容。\n[Request failed with unexpected error]"

    assert scrub_abort_markers(raw) == "让我先读取这些文件的内容。"


def test_scrub_removes_marker_on_its_own_line():
    raw = "任务已中断，我需要重新执行。\n\n[Request failed with unexpected error]\n"

    cleaned = scrub_abort_markers(raw)
    assert "[Request" not in cleaned
    assert cleaned == "任务已中断，我需要重新执行。"


def test_scrub_removes_both_marker_kinds():
    raw = f"正文\n{ABORT_MARKER_UNEXPECTED}\n{ABORT_MARKER_CANCELLED}"

    assert scrub_abort_markers(raw) == "正文"


@pytest.mark.parametrize(
    "raw",
    [
        "[request FAILED with unexpected ERROR]",
        "[Request failed with unexpected error]",
        "[REQUEST CANCELLED BY USER]",
    ],
)
def test_scrub_is_case_insensitive(raw):
    assert scrub_abort_markers(f"正文\n{raw}") == "正文"


def test_scrub_handles_crlf():
    raw = "正文\r\n[Request failed with unexpected error]\r\n"

    cleaned = scrub_abort_markers(raw)
    assert "[Request" not in cleaned
    assert "正文" in cleaned


def test_marker_only_reply_falls_back_to_notice():
    """An empty bubble is worse than a short notice."""
    assert scrub_abort_markers(ABORT_MARKER_UNEXPECTED) == ABORT_MARKER_EMPTY_FALLBACK


def test_marker_only_respects_explicit_empty_fallback():
    assert scrub_abort_markers(ABORT_MARKER_UNEXPECTED, fallback="") == ""


def test_text_without_marker_is_returned_unchanged():
    raw = "这是正常回复，mentioning Request 和 error 但不在括号里。"

    assert scrub_abort_markers(raw) == raw
    assert has_abort_marker(raw) is False


def test_prose_mentioning_marker_words_is_untouched():
    """Only the exact bracketed literals are markers."""
    raw = "之前出现过 Request failed with unexpected error 这个提示"

    assert scrub_abort_markers(raw) == raw
    assert has_abort_marker(raw) is False


@pytest.mark.parametrize("value", [None, 123, "", b"bytes"])
def test_non_string_input_is_safe(value):
    assert scrub_abort_markers(value) == "" or scrub_abort_markers(value) == ""
    assert has_abort_marker(value) is False


def test_scrub_preserves_interior_formatting():
    """Blank-line structure inside the real reply must survive scrubbing."""
    raw = "第一段\n\n第二段\n[Request failed with unexpected error]"

    assert scrub_abort_markers(raw) == "第一段\n\n第二段"


def test_scrub_does_not_collapse_interior_blank_runs():
    """CR-2: only the marker line is dropped; the reply's own spacing is kept."""
    raw = "段落A\n\n\n\n段落B\n[Request cancelled by user]"

    assert scrub_abort_markers(raw) == "段落A\n\n\n\n段落B"


def test_scrub_does_not_glue_words_around_inline_marker():
    """CR-2: an inline marker must not concatenate the neighbouring words."""
    raw = "foo [Request failed with unexpected error] bar"

    assert scrub_abort_markers(raw) == "foo bar"


def test_scrub_keeps_trailing_spaces_within_body_lines():
    """CR-2: per-line whitespace of the real reply is not rewritten."""
    raw = "行1   \n行2\n[Request failed with unexpected error]"

    assert scrub_abort_markers(raw) == "行1   \n行2"


def test_scrub_drops_marker_line_between_body_lines():
    raw = f"A\n{ABORT_MARKER_CANCELLED}\nB"

    assert scrub_abort_markers(raw) == "A\nB"


def test_scrub_reports_no_marker_when_only_prose_matches():
    """has_abort_marker is exported as a cheap pre-check; keep it honest."""
    assert has_abort_marker("提到 Request failed with unexpected error 但没有方括号") is False


def test_marker_constants_match_agent_core():
    """The literals must stay byte-identical to what agent-core writes."""
    assert ABORT_MARKER_UNEXPECTED == "[Request failed with unexpected error]"
    assert ABORT_MARKER_CANCELLED == "[Request cancelled by user]"
    assert set(ABORT_MARKER_TEXTS) == {ABORT_MARKER_UNEXPECTED, ABORT_MARKER_CANCELLED}


def test_has_abort_marker_detects_each_kind():
    for marker in ABORT_MARKER_TEXTS:
        assert has_abort_marker(f"正文\n{marker}") is True
