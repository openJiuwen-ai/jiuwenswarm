# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Observe a private reference stream without retaining generated content."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Mapping
import math
import time
from typing import Any

from openjiuwen.harness.moa.verifier.redaction import redact

from jiuwenswarm.common.utils import _sanitize_log_text

_EVENTS = frozenset({
    "response_opened", "first_sdk_event", "message_start", "first_meaningful", "first_reasoning", "first_text",
    "progress", "last_progress", "message_stop", "stream_completed", "stream_error", "stream_cancelled",
    "close_started", "close_completed", "close_error",
})
_COUNTS = (
    "sdk_event_count", "meaningful_event_count", "text_delta_count", "reasoning_delta_count", "text_length",
    "reasoning_length", "tool_block_count",
)
_TIMES = {
    "sdk_first_event_seconds": "first_sdk_event_seconds",
    "sdk_first_meaningful_seconds": "first_meaningful_seconds",
    "sdk_first_reasoning_seconds": "first_reasoning_seconds",
    "sdk_first_text_seconds": "first_text_seconds",
    "sdk_last_progress_seconds": "last_progress_seconds",
}
_WATCHDOG_NUMBERS = {
    "first_output_timeout_seconds": "first_output_timeout",
    "idle_timeout_seconds": "idle_timeout",
    "timeout_budget_seconds": "timeout_budget_seconds",
    "timeout_waited_seconds": "timeout_waited_seconds",
}
_FLAGS = ("response_opened", "message_stop_received", "response_complete_seen", "close_completed", "ping_observable")
_TAGS = (
    "sdk_event_type", "stop_reason", "error_type", "failure_phase", "provider_error_code", "close_error_type",
    "response_id", "response_model", "request_id",
    "timeout_kind", "timeout_source",
)
_USAGE = {
    "input_count": "input_tokens", "output_count": "output_tokens", "cache_read_count": "cache_read_input_tokens",
    "cache_creation_count": "cache_creation_input_tokens",
}


def record_diagnostic_failure(data: dict[str, Any], operation: str) -> None:
    """Count failures by a fixed caller-supplied stage without I/O or error payloads."""
    failures = dict(data.get("diagnostic_failures", {}))
    failures[operation] = min(failures.get(operation, 0) + 1, 128)
    data["diagnostic_failures"] = failures


def _get(value: Any, name: str, default: Any = None) -> Any:
    try:
        return value.get(name, default) if isinstance(value, Mapping) else getattr(value, name, default)
    except Exception:
        return default


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _tag(value: Any) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= 160:
        return None
    try:
        if _sanitize_log_text(redact(value)) != value:
            return None
        safe_characters = all(
            character.isascii() and (character.isalnum() or character in "_.:/-")
            for character in value
        )
        return value if safe_characters else None
    except Exception:
        return None


class ReferenceStreamDiagnostics:
    """Keep one attempt's safe observations; observer failures never escape."""

    def __init__(self, emit: Callable[..., None] | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._emit = emit
        self._clock = clock
        self._started = clock()
        self._last_periodic = self._started
        self._active = True
        self._pending: deque[tuple[str, dict[str, Any], float]] = deque(maxlen=32)
        self._milestones: set[str] = set()
        self._changed = asyncio.Event()
        self.data: dict[str, Any] = {
            **{name: 0 for name in _COUNTS}, **{name: None for name in _TIMES},
            **{name: None for name in _WATCHDOG_NUMBERS},
            **{name: False for name in _FLAGS}, **{name: None for name in _TAGS},
            "http_status": None, "usage_is_partial": True,
            "sdk_elapsed_seconds": None,
            "logical_api": "invoke", "provider_transport": "stream",
            "observability": {"raw_sse_frames": False, "sse_ping": False,
                              "network_first_byte": False, "network_idle": False},
            "observed_milestones": [],
            "provider_usage": {name: None for name in _USAGE},
            "provider_usage_source": "sdk_typed_stream_events",
            "provider_usage_fields": [],
            "provider_usage_missing_fields": list(_USAGE),
            "provider_usage_sources": [{"field": name, "source": "sdk_stream.usage." + source}
                                       for name, source in _USAGE.items()],
        }

    @property
    def completed(self) -> bool:
        return self.data["response_complete_seen"] is True

    def snapshot(self) -> dict[str, Any]:
        return {**self.data, "provider_usage": dict(self.data["provider_usage"]),
                "provider_usage_fields": list(self.data["provider_usage_fields"]),
                "provider_usage_missing_fields": list(self.data["provider_usage_missing_fields"]),
                "observed_milestones": list(self.data["observed_milestones"])}

    def _record(self, event: str, snapshot: dict[str, Any] | None = None, elapsed: float | None = None) -> None:
        try:
            snapshot = self.snapshot() if snapshot is None else snapshot
            if self._emit is not None:
                self._emit("stream_observation", extra={
                    "stream_event": event, "stream_observation": snapshot,
                    "stream_elapsed_seconds": max(0, self._clock() - self._started) if elapsed is None else elapsed,
                    "http_status": snapshot["http_status"],
                })
        except Exception:
            record_diagnostic_failure(self.data, "stream_emit")

    def observe(self, event: Any) -> None:
        try:
            if not self._active:
                return
            kind = _get(event, "event")
            if kind not in _EVENTS:
                return
            elapsed = _get(event, "elapsed_seconds")
            if _finite(elapsed):
                self.data["sdk_elapsed_seconds"] = elapsed
            for name in _COUNTS:
                value = _get(event, name)
                if _finite(value):
                    self.data[name] = value
            for name, source in _TIMES.items():
                value = _get(event, source)
                if _finite(value):
                    self.data[name] = value
            for name, source in _WATCHDOG_NUMBERS.items():
                value = _get(event, source)
                if _finite(value):
                    self.data[name] = value
            for name in _FLAGS:
                value = _get(event, name)
                if isinstance(value, bool):
                    if name in {
                        "response_opened", "message_stop_received", "response_complete_seen",
                    }:
                        self.data[name] = self.data[name] or value
                    else:
                        self.data[name] = value
            for name in _TAGS:
                if (
                    kind.startswith("close_") and name in {"failure_phase", "error_type"}
                    and self.data[name] is not None
                ):
                    continue
                value = _tag(_get(event, name))
                if value is not None:
                    self.data[name] = value
            status = _get(event, "http_status")
            if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
                self.data["http_status"] = status
            usage = _get(event, "usage")
            present = _get(event, "usage_fields", ())
            for name, source in _USAGE.items():
                value = _get(usage, source)
                if source in present and _finite(value):
                    self.data["provider_usage"][name] = value
            self.data["provider_usage_fields"] = [
                name for name, value in self.data["provider_usage"].items() if value is not None
            ]
            self.data["provider_usage_missing_fields"] = [
                name for name, value in self.data["provider_usage"].items() if value is None
            ]
            partial = _get(event, "usage_is_partial")
            if isinstance(partial, bool):
                self.data["usage_is_partial"] = partial
            if kind not in {"last_progress", "progress"} and kind not in self._milestones:
                self._milestones.add(kind)
                self.data["observed_milestones"] = sorted(self._milestones)
                self._pending.append((kind, self.snapshot(), max(0, self._clock() - self._started)))
                self._changed.set()
        except Exception:
            record_diagnostic_failure(self.data, "stream_observe")

    def flush(self) -> None:
        """Write queued lifecycle observations outside the SDK observer callback."""
        try:
            while self._pending:
                event, snapshot, elapsed = self._pending.popleft()
                self._record(event, snapshot, elapsed)
            self._changed.clear()
        except Exception:
            record_diagnostic_failure(self.data, "stream_flush")

    def progress(self) -> None:
        try:
            if not self._active:
                return
            now = self._clock()
            if now - self._last_periodic < 10.0:
                return
            self._last_periodic = now
            self._record("periodic_progress")
        except Exception:
            record_diagnostic_failure(self.data, "stream_progress")

    def finish(self) -> None:
        self._active = False
        self._changed.set()

    async def periodic(self) -> None:
        while self._active:
            self.flush()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=10.0)
            except TimeoutError:
                pass
            self.progress()
