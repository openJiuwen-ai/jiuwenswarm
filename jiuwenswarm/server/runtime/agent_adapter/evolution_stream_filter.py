# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stream filtering helpers for silent online evolution tools and follow-up sentinels."""

from __future__ import annotations

from collections.abc import Collection, Mapping
import json
from typing import Any

NO_USER_OUTPUT_SENTINEL = "<NO_USER_OUTPUT/>"
_CANONICAL_SENTINELS = (
    NO_USER_OUTPUT_SENTINEL,
    f"`{NO_USER_OUTPUT_SENTINEL}`",
)
_MAX_SENTINEL_BUFFER_CHARS = 48
_SILENT_TOOL_EVENT_TYPES = frozenset({
    "chat.tool_call",
    "chat.tool_result",
    "chat.tool_update",
})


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
        parsed = raw
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except Exception:
                continue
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


def is_no_user_output_sentinel(text: str) -> bool:
    """Return True when text is solely the silent fallback self-check sentinel."""
    stripped = (text or "").strip()
    return stripped in _CANONICAL_SENTINELS


def _could_be_sentinel_prefix(text: str) -> bool:
    stripped = text.lstrip()
    if not stripped:
        return True
    if len(stripped) > _MAX_SENTINEL_BUFFER_CHARS:
        return False
    return any(sentinel.startswith(stripped) for sentinel in _CANONICAL_SENTINELS)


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
        return True, final_text

    def flush_buffered_delta(self) -> str:
        """Flush any buffered non-sentinel prefix before a tool boundary or stream end."""
        buffered = self._buffer
        self.reset_segment()
        if not buffered or is_no_user_output_sentinel(buffered):
            return ""
        return buffered


__all__ = [
    "EvolutionSentinelStreamFilter",
    "NO_USER_OUTPUT_SENTINEL",
    "extract_tool_name_from_stream_payload",
    "is_no_user_output_sentinel",
    "is_silent_evolution_tool_event",
]
