# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Strip agent-core abort placeholders from model-visible outbound text.

``openjiuwen`` closes a turn that ended by cancellation or unexpected exception
with a synthetic ``AssistantMessage`` whose content is the marker below. That
placeholder exists only to keep user/assistant alternation legal for providers
that reject a trailing bare ``UserMessage``; it is never an answer.

agent-core now rewrites the model-visible copy to neutral wording, so a resumed
turn no longer sees the raw English error text in its own history. This module is
the second line of defence on the way out:

* history persisted before that fix still carries the original marker text;
* a provider or a rail can still echo the marker into a reply;
* channels other than the deep adapter render text through this same stage.

Scrubbing here is deliberately conservative: only the two known marker literals
are removed, and a reply that becomes empty is replaced with a stable sentence
rather than dropped, because an empty bubble is worse than a short notice.
"""

from __future__ import annotations

import re
from typing import Any

from jiuwenswarm.common.utils import logger

# Kept in sync with openjiuwen.core.single_agent.agents.react_agent.
# Duplicated as literals on purpose: jiuwenswarm must scrub markers written by
# any agent-core version, including ones predating the exported constants, and a
# hard import of a private core module would couple the two at import time.
ABORT_MARKER_CANCELLED = "[Request cancelled by user]"
ABORT_MARKER_UNEXPECTED = "[Request failed with unexpected error]"
ABORT_MARKER_TEXTS = (ABORT_MARKER_CANCELLED, ABORT_MARKER_UNEXPECTED)

# Replacement when scrubbing leaves nothing visible. Mirrors the tone of
# ``reasoning_only_empty_reply_fallback_text`` so the product keeps one voice.
ABORT_MARKER_EMPTY_FALLBACK = "本轮回复中断，请重试。"

# Tolerant of surrounding whitespace and case drift; anchored on the brackets so
# ordinary prose that merely contains the words is untouched.
_MARKER_BODY = (
    r"\[Request[ \t]+(?:failed[ \t]+with[ \t]+unexpected[ \t]+error"
    r"|cancelled[ \t]+by[ \t]+user)\]"
)
_MARKER_RE = re.compile(r"[ \t]*" + _MARKER_BODY + r"[ \t]*", re.IGNORECASE)
# A line that holds nothing but a marker (plus optional surrounding blanks).
# Matched as a whole line so the line can be dropped without leaving a blank one.
_MARKER_ONLY_RE = re.compile(r"[ \t]*" + _MARKER_BODY + r"[ \t]*", re.IGNORECASE)


def has_abort_marker(text: Any) -> bool:
    """True when the text still carries an abort placeholder.

    Exported as a cheap pre-check for callers that want to avoid a scrub pass on
    the (overwhelmingly common) marker-free case, and used by the tests to assert
    the negative branch. ``scrub_abort_markers`` already short-circuits on the
    same regex, so production callers may skip this.
    """
    if not isinstance(text, str) or not text:
        return False
    return _MARKER_RE.search(text) is not None


def scrub_abort_markers(text: Any, *, fallback: str | None = None) -> str:
    """Remove abort placeholders from outbound text.

    Line-oriented: a marker that occupies its own line is dropped together with
    that line's newline, so no blank line is left behind and the reply's own
    paragraph spacing is untouched. A marker embedded mid-line is replaced by a
    single space so the surrounding words stay separated.

    Args:
        text: Candidate chat text. Non-strings are returned as ``""`` so callers
            can keep treating the result as a string.
        fallback: Replacement when the text becomes empty after scrubbing.
            Defaults to ``ABORT_MARKER_EMPTY_FALLBACK``; pass ``""`` to allow an
            empty result (e.g. when the caller already handles empties).

    Returns:
        Scrubbed text. Text without markers is returned unchanged, so this is
        safe to call unconditionally on the hot path.
    """
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""

    if _MARKER_RE.search(text) is None:
        return text

    kept_lines: list[str] = []
    marker_count = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]
        # Whole-line marker: drop the line (and its newline) entirely.
        if _MARKER_ONLY_RE.fullmatch(body):
            marker_count += len(_MARKER_RE.findall(body))
            continue
        if _MARKER_RE.search(body):
            # Mid-line marker: keep the words apart instead of gluing them.
            marker_count += len(_MARKER_RE.findall(body))
            body = _MARKER_RE.sub(" ", body)
            body = re.sub(r"[ \t]{2,}", " ", body)
        kept_lines.append(body + eol)

    if not marker_count:
        return text

    cleaned = "".join(kept_lines)
    # Only trim whitespace that a dropped marker line could have orphaned: the
    # reply's trailing newlines. Interior blank runs are left exactly as written.
    cleaned = cleaned.rstrip("\r\n")
    if not cleaned.strip():
        replacement = ABORT_MARKER_EMPTY_FALLBACK if fallback is None else fallback
        logger.info(
            "[AbortMarkerScrub] reply was marker-only (%d marker(s)); replaced with fallback",
            marker_count,
        )
        return replacement

    logger.info(
        "[AbortMarkerScrub] stripped %d abort marker(s) from outbound text",
        marker_count,
    )
    return cleaned


__all__ = [
    "ABORT_MARKER_CANCELLED",
    "ABORT_MARKER_EMPTY_FALLBACK",
    "ABORT_MARKER_TEXTS",
    "ABORT_MARKER_UNEXPECTED",
    "has_abort_marker",
    "scrub_abort_markers",
]
