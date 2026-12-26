# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stream filtering helpers for silent online evolution tools and follow-up sentinels."""

from __future__ import annotations

from collections.abc import Collection, Mapping
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

NO_USER_OUTPUT_SENTINEL = "<NO_USER_OUTPUT/>"
FOLLOW_UP_ROUND_BOUNDARY_EVENT = "follow_up_round_boundary"
FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK = "evolution_self_check"
_CANONICAL_SENTINELS = (
    NO_USER_OUTPUT_SENTINEL,
    f"`{NO_USER_OUTPUT_SENTINEL}`",
)
_MAX_SENTINEL_BUFFER_CHARS = 48
_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think\b[^>]*>.*\Z", re.IGNORECASE | re.DOTALL)
_NO_USER_OUTPUT_SENTINEL_RE = re.compile(r"<\s*/?\s*NO_USER_OUTPUT\s*/?\s*>", re.IGNORECASE)
_SELF_CHECK_TAG_RE = re.compile(
    r"</?\s*unified_evolution_self_check_followup\b[^>]*>",
    re.IGNORECASE,
)
_SILENT_TOOL_EVENT_TYPES = frozenset({
    "chat.tool_call",
    "chat.tool_result",
    "chat.tool_update",
})


def _parse_json_argument(raw: Any) -> Any:
    """Parse a JSON-encoded tool argument string, returning None on invalid JSON."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.debug("[evolution_stream_filter] skip non-JSON tool args: %s", exc)
        return None


def _unwrap_progressive_tool_call_name(payload: Mapping[str, Any]) -> str:
    """Extract inner tool name when ProgressiveToolRail wraps calls in `tool_call(name=...)`."""
    candidates: list[Any] = []
    for key in ("arguments", "args", "tool_args"):
        if key in payload:
            candidates.append(payload.get(key))
    tool_call = payload.get("tool_call")
    if isinstance(tool_call, Mapping):
        for key in ("arguments", "args", "tool_args"):
            if key in tool_call:
                candidates.append(tool_call.get(key))
        fn = tool_call.get("function")
        if isinstance(fn, Mapping) and "arguments" in fn:
            candidates.append(fn.get("arguments"))

    for raw in candidates:
        parsed = _parse_json_argument(raw)
        if isinstance(parsed, Mapping):
            inner = parsed.get("name") or parsed.get("tool_name")
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    return ""


def extract_tool_name_from_stream_payload(payload: Mapping[str, Any]) -> str:
    """Extract the tool name from a chat.tool_call / chat.tool_result / chat.tool_update payload."""
    resolved = ""
    for key in ("tool_name", "name"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            resolved = value.strip()
            break

    if not resolved:
        tool_call = payload.get("tool_call")
        if isinstance(tool_call, Mapping):
            for key in ("name", "tool_name"):
                value = tool_call.get(key)
                if isinstance(value, str) and value.strip():
                    resolved = value.strip()
                    break
            if not resolved:
                fn = tool_call.get("function")
                if isinstance(fn, Mapping):
                    value = fn.get("name")
                    if isinstance(value, str) and value.strip():
                        resolved = value.strip()

    if resolved == "tool_call":
        unwrapped = _unwrap_progressive_tool_call_name(payload)
        if unwrapped:
            return unwrapped
    return resolved


def is_silent_evolution_tool_event(
    payload: Mapping[str, Any] | None,
    silent_tool_names: Collection[str],
) -> bool:
    """Return True when a stream payload belongs to an internal-silent evolution dispatch tool."""
    if not payload or not silent_tool_names:
        return False
    event_type = str(payload.get("event_type") or "")
    if event_type not in _SILENT_TOOL_EVENT_TYPES:
        return False
    tool_name = extract_tool_name_from_stream_payload(payload)
    return bool(tool_name and tool_name in silent_tool_names)


def _strip_optional_code_fence(text: str) -> str:
    stripped = (text or "").strip()
    if stripped.startswith("```") and stripped.endswith("```") and len(stripped) >= 6:
        inner = stripped[3:-3].strip()
        lines = inner.splitlines()
        if len(lines) >= 2 and lines[0].strip().isalnum():
            inner = "\n".join(lines[1:]).strip()
        return inner
    if stripped.startswith("`") and stripped.endswith("`") and len(stripped) >= 2:
        return stripped[1:-1].strip()
    return stripped


def _strip_inline_thinking(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned


def contains_internal_evolution_marker(text: str) -> bool:
    """Return True when text contains raw internal self-check sentinel or wrapper tags."""
    if not text:
        return False
    return bool(
        _NO_USER_OUTPUT_SENTINEL_RE.search(text)
        or _SELF_CHECK_TAG_RE.search(text)
    )


def is_no_user_output_sentinel(text: str) -> bool:
    """Return True when text is solely the silent fallback self-check sentinel.

    Also tolerates optional single-backtick or triple-backtick markdown fences
    (e.g. `````\\n<NO_USER_OUTPUT/>\\n`````), case/slash variants, and leading
    inline ``<think>...</think>`` blocks.
    """
    stripped = (text or "").strip()
    if stripped in _CANONICAL_SENTINELS:
        return True
    unwrapped = _strip_optional_code_fence(_strip_inline_thinking(stripped))
    if unwrapped in _CANONICAL_SENTINELS:
        return True
    return bool(_NO_USER_OUTPUT_SENTINEL_RE.fullmatch(unwrapped))


def sanitize_self_check_output(text: str) -> str | None:
    """Sanitize a buffered evolution_self_check round reply before user/history emission.

    Returns ``None`` when the round should remain silent:
    - empty after stripping inline ``<think>...</think>`` blocks;
    - contains any ``<NO_USER_OUTPUT/>`` sentinel variant (even mixed with brief
      explanation text or markdown fences);
    - contains only internal ``<unified_evolution_self_check_followup>`` tags.
    """
    if not text:
        return None
    cleaned = _strip_inline_thinking(text)
    if _NO_USER_OUTPUT_SENTINEL_RE.search(cleaned):
        return None
    if _SELF_CHECK_TAG_RE.search(cleaned):
        cleaned = _SELF_CHECK_TAG_RE.sub("", cleaned)
    cleaned = cleaned.strip()
    if not cleaned or is_no_user_output_sentinel(cleaned):
        return None
    return cleaned


def _matches_closing_fence_prefix(tail: str) -> bool:
    """Return True when ``tail`` is empty/whitespace or a prefix of `````."""
    stripped_tail = tail.strip()
    return not stripped_tail or "```".startswith(stripped_tail)


def _matches_canonical_body_prefix(body: str) -> bool:
    """Return True when ``body`` prefixes a canonical sentinel or closes one."""
    if any(sentinel.startswith(body) for sentinel in _CANONICAL_SENTINELS):
        return True
    for sentinel in _CANONICAL_SENTINELS:
        if body.startswith(sentinel):
            return _matches_closing_fence_prefix(body[len(sentinel):])
    return False


def _could_be_fenced_sentinel_prefix(stripped: str) -> bool:
    """Return True when ``stripped`` may still complete into a fenced sentinel."""
    if stripped in ("`", "``"):
        return True
    if not stripped.startswith("```"):
        return False
    if is_no_user_output_sentinel(stripped):
        return True
    after_open = stripped[3:]
    if not after_open or after_open.isspace():
        return True
    if "\n" not in after_open:
        token = after_open.strip()
        if token.isalnum():
            return True
        return _matches_canonical_body_prefix(token)
    first_line, rest = after_open.split("\n", 1)
    first_token = first_line.strip()
    if first_token and not first_token.isalnum():
        if first_token not in _CANONICAL_SENTINELS:
            return False
        return _matches_closing_fence_prefix(rest)
    body = rest.lstrip()
    if not body:
        return True
    return _matches_canonical_body_prefix(body)


def _could_be_sentinel_prefix(text: str) -> bool:
    stripped = text.lstrip()
    if not stripped:
        return len(text) <= _MAX_SENTINEL_BUFFER_CHARS
    if len(stripped) > _MAX_SENTINEL_BUFFER_CHARS:
        return False
    if any(sentinel.startswith(stripped) for sentinel in _CANONICAL_SENTINELS):
        return True
    if _could_be_fenced_sentinel_prefix(stripped):
        return True
    # Allow a complete sentinel followed only by trailing whitespace/newlines
    # (e.g. "<NO_USER_OUTPUT/>\n" or "<NO_USER_OUTPUT/>  ").
    rstripped = stripped.rstrip()
    return rstripped in _CANONICAL_SENTINELS


class EvolutionSelfCheckBuffer:
    """Whole-round buffer for an ``evolution_self_check`` follow-up round.

    When DeepAgent brackets a self-check round with in-band
    ``follow_up_round_boundary`` frames, the adapter routes that round through
    this buffer BEFORE ``note_chat_payload``:
    - ``chat.reasoning`` and silent evolution tool events are dropped outright.
    - Normal user rounds bypass this buffer completely with zero delay.
    - At round end, empty text or ``<NO_USER_OUTPUT/>`` (ignoring surrounding
      whitespace/newlines/backticks) is discarded with zero OTel/history/UI
      pollution; genuine 1-2 sentence proposals are emitted cleanly.
    """

    def __init__(self) -> None:
        self._active: bool = False
        self._deltas: list[str] = []
        self._final_text: str = ""

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True
        self._deltas.clear()
        self._final_text = ""

    def add_delta(self, text: str) -> None:
        if text:
            self._deltas.append(text)

    def set_final(self, text: str) -> None:
        if text:
            self._final_text = text

    def on_tool_boundary(self) -> None:
        """Clear transient pre-tool text so post-tool sentinel is judged cleanly."""
        self._deltas.clear()
        self._final_text = ""

    def finalize(self) -> str | None:
        """Finish the self-check round and return user-visible text, or None if silent."""
        resolved = self._final_text if self._final_text else "".join(self._deltas)
        self._active = False
        self._deltas.clear()
        self._final_text = ""
        return sanitize_self_check_output(resolved)


class EvolutionSentinelStreamFilter:
    """Stateful filter suppressing ``<NO_USER_OUTPUT/>`` across delta/final stream events.

    Normal responses whose first non-whitespace character cannot prefix
    ``<NO_USER_OUTPUT/>`` pass through with zero buffering delay.
    """

    def __init__(self) -> None:
        self._buffer: str = ""
        self._committed_passthrough: bool = False

    def reset_segment(self) -> None:
        """Reset per-turn segment buffering after a final/tool boundary."""
        self._buffer = ""
        self._committed_passthrough = False

    def consume_delta(self, chunk_text: str) -> tuple[bool, str]:
        """Process a ``chat.delta`` content chunk.

        Returns:
            ``(emit, text_to_emit)``. When ``emit`` is False the chunk is still
            buffered as a potential sentinel prefix.
        """
        if not chunk_text:
            return False, ""
        if self._committed_passthrough:
            return True, chunk_text

        candidate = self._buffer + chunk_text
        if _could_be_sentinel_prefix(candidate):
            self._buffer = candidate
            return False, ""

        self._buffer = ""
        self._committed_passthrough = True
        return True, candidate

    def consume_final(self, final_text: str) -> tuple[bool, str]:
        """Process a ``chat.final`` content string.

        Returns:
            ``(emit, text_to_emit)``. When ``emit`` is False the entire turn
            was a silent sentinel and must not be emitted or persisted.
        """
        buffered = self._buffer
        self.reset_segment()

        effective = final_text if final_text else buffered
        if is_no_user_output_sentinel(effective):
            return False, ""
        # Preserve short non-sentinel buffered prefixes (e.g. "<" or "<N")
        # when a streamed turn closes with an empty chat.final.
        if not final_text and buffered:
            return True, buffered
        return True, final_text

    def flush_buffered_delta(self) -> str:
        """Flush any buffered non-sentinel prefix before a tool boundary or stream end."""
        buffered = self._buffer
        self.reset_segment()
        if not buffered or is_no_user_output_sentinel(buffered):
            return ""
        return buffered


__all__ = [
    "EvolutionSelfCheckBuffer",
    "EvolutionSentinelStreamFilter",
    "FOLLOW_UP_ROUND_BOUNDARY_EVENT",
    "FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK",
    "NO_USER_OUTPUT_SENTINEL",
    "contains_internal_evolution_marker",
    "extract_tool_name_from_stream_payload",
    "is_no_user_output_sentinel",
    "is_silent_evolution_tool_event",
    "sanitize_self_check_output",
]
