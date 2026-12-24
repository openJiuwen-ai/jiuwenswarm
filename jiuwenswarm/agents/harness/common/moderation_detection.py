# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Strong-signal detection for gateway content-moderation blocks.

Both response shapes (canned text / output finish_reason, and exceptions with
dedicated moderation markers) require a combination of signals so healthy
traffic such as 429, timeouts or context overflow is never treated as a block.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

CANNED_REFUSAL_MARK = "作为一个人工智能语言模型，我还没学习如何回答这个问题"
CANNED_REFUSAL_MAX_CHARS = 80

MODERATION_ERROR_MARKERS: tuple[str, ...] = (
    "modelarts.81011",
    "input text may contain sensitive information",
    "data_inspection_failed",
    "content_filter",
    "content_policy_violation",
    "moderation_blocked",
    "sensitive_input",
)

OUTPUT_BLOCK_FINISH_REASONS: frozenset[str] = frozenset({"content_filter", "sensitive"})

# Explicit output-side wording in a gateway exception: the input passed, so
# dropping the input would discard a verified round.
OUTPUT_MODERATION_ERROR_MARKERS: tuple[str, ...] = (
    "output text may contain sensitive information",
    "output text contains sensitive information",
    "output text is sensitive",
    "output content may contain sensitive information",
)

# Non-moderation failures matched before moderation markers. Providers may
# echo request text next to rate-limit / timeout / overflow failures.
_EXCLUDED_ERROR_MARKERS: tuple[str, ...] = (
    "rate limit", "rate_limit", "too many requests", "throttl",
    "timed out", "timeout", "connection reset", "connection refused",
    "connection error", "network error", "ssl", "tls",
    "502 bad gateway", "503 service", "504 gateway", "service unavailable",
    "internal server error", "overloaded",
    "context_length_exceeded", "context length exceeded", "maximum context length",
    "maximum input length", "input token limit", "prompt is too long",
    "input too long", "must less than the maximum input",
)

_MODERATION_STATUS_CODES = frozenset({400, 403, 422})


def compact_refusal_text(content: Any) -> str:
    return "".join(str(content or "").split())


def is_canned_refusal_text(
    content: Any,
    *,
    marker: str = CANNED_REFUSAL_MARK,
    max_chars: int = CANNED_REFUSAL_MAX_CHARS,
) -> bool:
    compact = compact_refusal_text(content)
    return bool(compact and marker and len(compact) <= max_chars and compact.startswith(marker))


def _usage_value(usage: Any, name: str, default: Any = None) -> Any:
    if usage is None:
        return default
    return usage.get(name, default) if isinstance(usage, dict) else getattr(usage, name, default)


def has_no_reasoning(response: Any) -> bool:
    if str(getattr(response, "reasoning_content", None) or "").strip():
        return False
    try:
        return int(
            _usage_value(getattr(response, "usage_metadata", None), "reasoning_tokens", 0) or 0
        ) == 0
    except (TypeError, ValueError):
        return False


def has_no_cache_hit(response: Any) -> bool:
    usage = getattr(response, "usage_metadata", None)
    cache_read = _usage_value(usage, "cache_read_tokens", None)
    value = cache_read if cache_read is not None else _usage_value(usage, "cache_tokens", 0)
    try:
        return int(value or 0) == 0
    except (TypeError, ValueError):
        return False


def is_canned_moderation_refusal(
    response: Any,
    *,
    marker: str = CANNED_REFUSAL_MARK,
    max_chars: int = CANNED_REFUSAL_MAX_CHARS,
) -> bool:
    if response is None or getattr(response, "tool_calls", None):
        return False
    if not is_canned_refusal_text(
        getattr(response, "content", None), marker=marker, max_chars=max_chars
    ):
        return False
    return has_no_reasoning(response) and has_no_cache_hit(response)


def is_output_moderation_block(response: Any) -> bool:
    if response is None:
        return False
    reason = str(getattr(response, "finish_reason", "") or "").strip().lower()
    return reason in OUTPUT_BLOCK_FINISH_REASONS


def _contains_any(text: str, markers: Iterable[str]) -> bool:
    return any(marker in text for marker in markers)


def _exception_signals(exc: BaseException) -> tuple[str, set[int]]:
    """Collect text and HTTP-like status codes across the whole cause chain."""
    parts: list[str] = []
    codes: set[int] = set()
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        try:
            rendered = str(current)
        except Exception:  # noqa: BLE001
            rendered = ""
        if rendered:
            parts.append(rendered)
        for attr in ("message", "body"):
            value = getattr(current, attr, None)
            if isinstance(value, str) and value:
                parts.append(value)
        for candidate in (current, getattr(current, "response", None)):
            if candidate is None:
                continue
            for attr in ("status_code", "status"):
                value = getattr(candidate, attr, None)
                if isinstance(value, bool) or value is None:
                    continue
                try:
                    codes.add(int(value))
                except (TypeError, ValueError):
                    pass
        next_exc = current.__cause__ or current.__context__
        if next_exc is None:
            candidate = getattr(current, "cause", None)
            next_exc = candidate if isinstance(candidate, BaseException) else None
        current = next_exc
    return "\n".join(parts).lower(), codes


def moderation_error_kind(
    exc: Exception | None,
    *,
    markers: Iterable[str] = MODERATION_ERROR_MARKERS,
) -> str | None:
    """Return ``input`` / ``output`` / ``None`` for a gateway exception.

    Any non-moderation status on the chain (for example 429 / 502 hidden under
    an SDK ``FrameworkError``) wins over a marker match. Explicit output wording
    wins over input wording because the input already passed moderation.
    """
    if exc is None:
        return None
    text, status_codes = _exception_signals(exc)
    if not text or _contains_any(text, _EXCLUDED_ERROR_MARKERS):
        return None
    if status_codes and any(code not in _MODERATION_STATUS_CODES for code in status_codes):
        return None
    if _contains_any(text, OUTPUT_MODERATION_ERROR_MARKERS):
        return "output"
    return "input" if _contains_any(text, markers) else None


def is_moderation_error(
    exc: Exception | None,
    *,
    markers: Iterable[str] = MODERATION_ERROR_MARKERS,
) -> bool:
    return moderation_error_kind(exc, markers=markers) is not None


__all__ = [
    "CANNED_REFUSAL_MARK",
    "CANNED_REFUSAL_MAX_CHARS",
    "MODERATION_ERROR_MARKERS",
    "OUTPUT_BLOCK_FINISH_REASONS",
    "OUTPUT_MODERATION_ERROR_MARKERS",
    "compact_refusal_text",
    "has_no_cache_hit",
    "has_no_reasoning",
    "is_canned_moderation_refusal",
    "is_canned_refusal_text",
    "is_moderation_error",
    "is_output_moderation_block",
    "moderation_error_kind",
]
