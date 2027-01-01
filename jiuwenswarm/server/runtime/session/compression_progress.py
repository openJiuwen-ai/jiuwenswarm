# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real-time streaming progress tracking for context compression operations.

Subscribes to openjiuwen's callback framework (``ContextEvents.CONTEXT_COMPRESSION_STATE``
and ``LLMCallEvents.LLM_STREAM_OUTPUT``) using ``current_context_compression_operation_id()``
so streaming compression chunks advance progress monotonically with zero changes to
``agent-core``.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

_BRIDGE_NAMESPACE = "jiuwenswarm_compression_progress"

DEFAULT_EXPECTED_COMPRESSION_CHARS = 3000
_MIN_EXPECTED_COMPRESSION_CHARS = 200
_MAX_EXPECTED_COMPRESSION_CHARS = 100_000

DEFAULT_THROTTLE_CHARS = 100
DEFAULT_THROTTLE_INTERVAL_SECONDS = 0.25

_STAGE_PREPARING_PERCENT = 5
_STAGE_OFFLOADING_PERCENT = 12
_STAGE_OFFLOADING_DONE_PERCENT = 15
_STAGE_SUMMARIZING_START_PERCENT = 15
_STAGE_SUMMARIZING_TARGET_PERCENT = 92
_STAGE_SUMMARIZING_MAX_PERCENT = 95
_STAGE_COMMITTING_PERCENT = 96
_STAGE_COMPLETED_PERCENT = 100

_SUMMARY_PROCESSORS = frozenset({
    "DialogueCompressor",
    "CurrentRoundCompressor",
    "RoundLevelCompressor",
    "SessionMemoryCompressor",
})

_TERMINAL_STATUSES = frozenset({
    "completed",
    "noop",
    "skipped",
    "failed",
    "error",
    "paused",
    "cancelled",
})


def resolve_expected_compression_chars(override: int | None = None) -> int:
    """Resolve the expected streaming output character budget for compaction.

    Args:
        override: Optional explicit positive integer override.

    Returns:
        Clamped positive character count used to map streaming output to progress.
    """
    raw: Any = override
    if raw is None:
        env_value = (os.getenv("JIUWEN_COMPRESSION_EXPECTED_CHARS") or "").strip()
        if env_value:
            try:
                raw = int(env_value)
            except ValueError:
                raw = None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return DEFAULT_EXPECTED_COMPRESSION_CHARS
    return max(_MIN_EXPECTED_COMPRESSION_CHARS, min(raw, _MAX_EXPECTED_COMPRESSION_CHARS))


def _extract_text_chars(value: Any) -> int:
    """Count character length across plain strings and multimodal text blocks."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (list, tuple)):
        total = 0
        for item in value:
            total += _extract_text_chars(item)
        return total
    if isinstance(value, dict):
        total = 0
        for key in ("text", "thinking", "content"):
            nested = value.get(key)
            if isinstance(nested, str):
                total += len(nested)
            elif isinstance(nested, (list, tuple)):
                total += _extract_text_chars(nested)
        return total
    return 0


def count_stream_chunk_chars(chunk: Any) -> int:
    """Count streamed characters in one LLM chunk, including reasoning output.

    Matches the fields consumed by ``CompressionExecutor.invoke_stream()`` while
    also counting ``reasoning_content`` so thinking models advance progress during
    the reasoning phase instead of stalling at 0%.

    Args:
        chunk: ``AssistantMessageChunk`` or mapping emitted by ``LLM_STREAM_OUTPUT``.

    Returns:
        Non-negative character delta carried by the chunk.
    """
    if chunk is None:
        return 0
    if isinstance(chunk, dict):
        content = chunk.get("content")
        reasoning = chunk.get("reasoning_content")
    else:
        content = getattr(chunk, "content", None)
        reasoning = getattr(chunk, "reasoning_content", None)
    return _extract_text_chars(content) + _extract_text_chars(reasoning)


def compute_summarizing_percent(
    generated_chars: int,
    expected_chars: int = DEFAULT_EXPECTED_COMPRESSION_CHARS,
) -> int:
    """Map streamed character count to a monotonic summarizing progress percent.

    Maps ``[0, expected_chars]`` linearly across ``[15, 92]`` and asymptotically
    approaches ``95`` when output exceeds ``expected_chars``, never reaching 100
    prematurely.

    Args:
        generated_chars: Cumulative streamed characters generated so far.
        expected_chars: Expected total characters for the summary output.

    Returns:
        Integer percentage bounded in ``[15, 95]``.
    """
    safe_generated = max(0, int(generated_chars))
    safe_expected = max(1, int(expected_chars))
    if safe_generated <= safe_expected:
        ratio = safe_generated / safe_expected
        span = _STAGE_SUMMARIZING_TARGET_PERCENT - _STAGE_SUMMARIZING_START_PERCENT
        value = _STAGE_SUMMARIZING_START_PERCENT + span * ratio
        return int(round(max(_STAGE_SUMMARIZING_START_PERCENT, min(value, _STAGE_SUMMARIZING_TARGET_PERCENT))))
    excess = (safe_generated - safe_expected) / safe_expected
    overflow_span = _STAGE_SUMMARIZING_MAX_PERCENT - _STAGE_SUMMARIZING_TARGET_PERCENT
    value = _STAGE_SUMMARIZING_TARGET_PERCENT + overflow_span * (1.0 - math.exp(-excess))
    return int(round(max(_STAGE_SUMMARIZING_TARGET_PERCENT, min(value, _STAGE_SUMMARIZING_MAX_PERCENT))))


def resolve_compression_stage(
    processor: str | None,
    phase: str | None,
    status: str | None,
) -> str:
    """Resolve the normalized UI stage name from processor, phase, and status."""
    normalized_status = str(status or "").strip().lower()
    if normalized_status == "completed":
        return "completed"
    normalized_processor = str(processor or "").strip()
    if normalized_processor == "MessageSummaryOffloader":
        return "offloading"
    if normalized_processor in _SUMMARY_PROCESSORS:
        return "summarizing"
    normalized_phase = str(phase or "").strip().lower()
    if normalized_phase == "active_compress" and not normalized_processor:
        return "preparing"
    return "summarizing"


def _extract_before_targets(before: Any) -> tuple[int | None, int | None]:
    """Extract ``(tokens, messages)`` from a ``before`` metric object or dict."""
    if before is None:
        return None, None
    if isinstance(before, dict):
        raw_tokens = before.get("tokens")
        raw_messages = before.get("messages")
    else:
        raw_tokens = getattr(before, "tokens", None)
        raw_messages = getattr(before, "messages", None)
    tokens = raw_tokens if isinstance(raw_tokens, int) and not isinstance(raw_tokens, bool) else None
    messages = raw_messages if isinstance(raw_messages, int) and not isinstance(raw_messages, bool) else None
    return tokens, messages


def build_compression_progress(
    *,
    stage: str,
    percent: int,
    step_index: int | None = None,
    total_steps: int | None = None,
    generated_chars: int = 0,
    expected_chars: int = DEFAULT_EXPECTED_COMPRESSION_CHARS,
    estimated: bool = True,
    target_tokens: int | None = None,
    target_messages: int | None = None,
) -> dict[str, Any]:
    """Build a normalized ``progress`` sub-payload for compression events."""
    clamped_percent = max(0, min(100, int(round(percent))))
    payload: dict[str, Any] = {
        "stage": stage,
        "percent": clamped_percent,
        "generated_chars": max(0, int(generated_chars)),
        "expected_chars": max(1, int(expected_chars)),
        "estimated": bool(estimated),
    }
    if step_index is not None:
        payload["step_index"] = int(step_index)
    if total_steps is not None:
        payload["total_steps"] = int(total_steps)
    if target_tokens is not None:
        payload["target_tokens"] = int(target_tokens)
    if target_messages is not None:
        payload["target_messages"] = int(target_messages)
    return payload


def enrich_compression_state_payload(
    payload: dict[str, Any],
    *,
    expected_chars: int | None = None,
) -> dict[str, Any]:
    """Ensure a ``context.compression_state`` payload carries normalized ``progress``.

    Existing ``progress`` dictionaries are preserved untouched. Non-running
    terminal states other than ``completed`` are returned without inventing a
    misleading running progress bar.
    """
    enriched = dict(payload)
    enriched.setdefault("event_type", "context.compression_state")
    if isinstance(enriched.get("progress"), dict):
        return enriched

    status = str(enriched.get("status") or "").strip().lower()
    processor = str(enriched.get("processor") or "").strip()
    phase = str(enriched.get("phase") or "").strip()
    resolved_expected = resolve_expected_compression_chars(expected_chars)
    target_tokens, target_messages = _extract_before_targets(enriched.get("before"))

    if status == "completed":
        enriched["progress"] = build_compression_progress(
            stage="completed",
            percent=_STAGE_COMPLETED_PERCENT,
            step_index=4 if phase == "active_compress" else 2,
            total_steps=4 if phase == "active_compress" else 2,
            generated_chars=0,
            expected_chars=resolved_expected,
            estimated=False,
            target_tokens=target_tokens,
            target_messages=target_messages,
        )
        return enriched

    if status in {"started", "running"}:
        stage = resolve_compression_stage(processor, phase, status)
        if stage == "preparing":
            percent = _STAGE_PREPARING_PERCENT
            step_index = 1
            total_steps = 4 if phase == "active_compress" else 2
        elif stage == "offloading":
            percent = _STAGE_OFFLOADING_PERCENT
            step_index = 2 if phase == "active_compress" else 1
            total_steps = 4 if phase == "active_compress" else 2
        else:
            percent = _STAGE_SUMMARIZING_START_PERCENT
            step_index = 3 if phase == "active_compress" else 1
            total_steps = 4 if phase == "active_compress" else 2
        enriched["progress"] = build_compression_progress(
            stage=stage,
            percent=percent,
            step_index=step_index,
            total_steps=total_steps,
            generated_chars=0,
            expected_chars=resolved_expected,
            estimated=True,
            target_tokens=target_tokens,
            target_messages=target_messages,
        )
    return enriched


def _state_to_dict(state: Any) -> dict[str, Any]:
    """Convert a ``ContextCompressionState`` model or mapping to a plain dict."""
    if isinstance(state, dict):
        return dict(state)
    model_dump = getattr(state, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="json")
        if isinstance(dumped, dict):
            return dumped
    return {}


@dataclass
class ManualCompactProgressSink:
    """Per-session manual ``/compact`` progress sink bound during ``_run_compact_core``."""

    session_id: str
    operation_id: str
    on_emit: Callable[[dict[str, Any]], Awaitable[None]]
    expected_chars: int = DEFAULT_EXPECTED_COMPRESSION_CHARS
    started_at: float = field(default_factory=time.time)
    last_percent: int = 0
    generated_chars: int = 0
    latest_progress: dict[str, Any] | None = None

    async def emit_stage(
        self,
        *,
        stage: str,
        percent: int,
        step_index: int,
        total_steps: int = 4,
        processor: str = "",
        summary: str = "",
        before: dict[str, Any] | None = None,
        context_max: int | None = None,
        estimated: bool = True,
        generated_chars: int | None = None,
    ) -> dict[str, Any]:
        """Emit a monotonic ``status='running'`` progress frame for manual compact."""
        if generated_chars is not None:
            self.generated_chars = max(self.generated_chars, int(generated_chars))
        monotonic_percent = max(self.last_percent, max(0, min(99, int(round(percent)))))
        self.last_percent = monotonic_percent
        target_tokens, target_messages = _extract_before_targets(before)
        progress = build_compression_progress(
            stage=stage,
            percent=monotonic_percent,
            step_index=step_index,
            total_steps=total_steps,
            generated_chars=self.generated_chars,
            expected_chars=self.expected_chars,
            estimated=estimated,
            target_tokens=target_tokens,
            target_messages=target_messages,
        )
        self.latest_progress = progress
        payload: dict[str, Any] = {
            "type": "context.compression_state",
            "event_type": "context.compression_state",
            "operation_id": self.operation_id,
            "status": "running",
            "phase": "active_compress",
            "processor": processor,
            "summary": summary or f"Context compression ({stage})",
            "progress": progress,
        }
        if before is not None:
            payload["before"] = before
        if context_max is not None:
            payload["context_max"] = context_max
        await self.on_emit(payload)
        return progress

    async def emit_payload(self, payload: dict[str, Any]) -> None:
        """Forward a pre-built running payload while keeping monotonic progress."""
        progress = payload.get("progress")
        if isinstance(progress, dict):
            raw_percent = progress.get("percent")
            if isinstance(raw_percent, (int, float)) and not isinstance(raw_percent, bool):
                monotonic_percent = max(self.last_percent, max(0, min(99, int(round(raw_percent)))))
                self.last_percent = monotonic_percent
                progress = {**progress, "percent": monotonic_percent}
                payload = {**payload, "progress": progress}
            raw_chars = progress.get("generated_chars")
            if isinstance(raw_chars, int) and not isinstance(raw_chars, bool):
                self.generated_chars = max(self.generated_chars, raw_chars)
            self.latest_progress = progress
        normalized = {
            **payload,
            "type": "context.compression_state",
            "event_type": "context.compression_state",
            "operation_id": self.operation_id,
            "status": "running",
            "phase": "active_compress",
        }
        await self.on_emit(normalized)

    def build_completed_progress(
        self,
        *,
        before: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build the final 100% progress payload after manual compact succeeds."""
        target_tokens, target_messages = _extract_before_targets(before)
        progress = build_compression_progress(
            stage="completed",
            percent=_STAGE_COMPLETED_PERCENT,
            step_index=4,
            total_steps=4,
            generated_chars=self.generated_chars,
            expected_chars=self.expected_chars,
            estimated=False,
            target_tokens=target_tokens,
            target_messages=target_messages,
        )
        self.last_percent = _STAGE_COMPLETED_PERCENT
        self.latest_progress = progress
        return progress


@dataclass
class _ActiveCompressionOp:
    """In-flight processor operation tracked between started and terminal states."""

    operation_id: str
    session_id: str
    session_ref: Any
    phase: str
    processor: str
    before: dict[str, Any] | None
    context_max: int | None
    summary: str
    stage: str
    step_index: int
    total_steps: int
    expected_chars: int
    manual_sink: ManualCompactProgressSink | None = None
    target_tokens: int | None = None
    target_messages: int | None = None
    generated_chars: int = 0
    last_percent: int = _STAGE_SUMMARIZING_START_PERCENT
    last_emitted_chars: int = 0
    last_emitted_at: float = 0.0
    emitted_chunks: int = 0


class CompressionProgressBridge:
    """Bridge openjiuwen compression lifecycle & LLM stream chunks to live progress."""

    def __init__(
        self,
        *,
        expected_chars: int | None = None,
        throttle_chars: int = DEFAULT_THROTTLE_CHARS,
        throttle_interval_seconds: float = DEFAULT_THROTTLE_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._expected_chars = resolve_expected_compression_chars(expected_chars)
        self._throttle_chars = max(1, int(throttle_chars))
        self._throttle_interval_seconds = max(0.0, float(throttle_interval_seconds))
        self._clock = clock
        self._active_ops: dict[str, _ActiveCompressionOp] = {}
        self._manual_sinks: dict[str, ManualCompactProgressSink] = {}
        self._installed_framework_ids: set[int] = set()

    def install(self, framework: Any | None = None) -> bool:
        """Idempotently register callbacks on the given callback framework."""
        if framework is None:
            try:
                from openjiuwen.core.runner import Runner

                framework = getattr(Runner, "callback_framework", None)
            except Exception:  # noqa: BLE001
                logger.debug("[CompressionProgressBridge] Runner unavailable", exc_info=True)
                return False
        if framework is None:
            return False
        framework_id = id(framework)
        if framework_id in self._installed_framework_ids:
            return True
        try:
            from openjiuwen.core.runner.callback.events import ContextEvents, LLMCallEvents

            framework.register_sync(
                ContextEvents.CONTEXT_COMPRESSION_STATE,
                self.on_context_compression_state,
                namespace=_BRIDGE_NAMESPACE,
            )
            framework.register_sync(
                LLMCallEvents.LLM_STREAM_OUTPUT,
                self.on_llm_stream_output,
                namespace=_BRIDGE_NAMESPACE,
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[CompressionProgressBridge] failed to register callbacks",
                exc_info=True,
            )
            return False
        self._installed_framework_ids.add(framework_id)
        return True

    @asynccontextmanager
    async def manual_compact_scope(
        self,
        *,
        session_id: str,
        operation_id: str,
        on_emit: Callable[[dict[str, Any]], Awaitable[None]],
        expected_chars: int | None = None,
        framework: Any | None = None,
    ) -> AsyncIterator[ManualCompactProgressSink]:
        """Bind a manual ``/compact`` sink for the lifetime of one command run."""
        self.install(framework=framework)
        resolved_expected = (
            resolve_expected_compression_chars(expected_chars)
            if expected_chars is not None
            else self._expected_chars
        )
        sink = ManualCompactProgressSink(
            session_id=session_id,
            operation_id=operation_id,
            on_emit=on_emit,
            expected_chars=resolved_expected,
        )
        previous = self._manual_sinks.get(session_id)
        self._manual_sinks[session_id] = sink
        try:
            yield sink
        finally:
            if self._manual_sinks.get(session_id) is sink:
                if previous is not None:
                    self._manual_sinks[session_id] = previous
                else:
                    self._manual_sinks.pop(session_id, None)
            # Clean up any orphaned operations still pointing to this sink.
            stale_ids = [
                op_id
                for op_id, op in self._active_ops.items()
                if op.manual_sink is sink
            ]
            for op_id in stale_ids:
                self._active_ops.pop(op_id, None)

    async def on_context_compression_state(
        self,
        *,
        context: Any = None,
        session_ref: Any = None,
        session_id: str = "",
        context_id: str = "",
        state: Any = None,
        **_extra: Any,
    ) -> None:
        """Track processor lifecycle start/end and forward manual stage milestones."""
        _ = context, context_id
        try:
            state_dict = _state_to_dict(state)
            operation_id = str(state_dict.get("operation_id") or "").strip()
            if not operation_id:
                return
            status = str(state_dict.get("status") or "").strip().lower()
            resolved_session_id = str(session_id or "").strip()
            processor = str(state_dict.get("processor") or "").strip()
            phase = str(state_dict.get("phase") or "").strip()
            before = state_dict.get("before") if isinstance(state_dict.get("before"), dict) else None
            context_max = state_dict.get("context_max")
            if not isinstance(context_max, int) or isinstance(context_max, bool):
                context_max = None
            summary = str(state_dict.get("summary") or "").strip()
            manual_sink = self._manual_sinks.get(resolved_session_id) if resolved_session_id else None

            if status in {"started", "running"}:
                stage = resolve_compression_stage(processor, phase, status)
                is_manual = manual_sink is not None
                if is_manual:
                    total_steps = 4
                    step_index = 2 if stage == "offloading" else 3
                    initial_percent = (
                        _STAGE_OFFLOADING_PERCENT
                        if stage == "offloading"
                        else _STAGE_SUMMARIZING_START_PERCENT
                    )
                    initial_percent = max(initial_percent, manual_sink.last_percent)
                else:
                    total_steps = 2
                    step_index = 1
                    initial_percent = (
                        _STAGE_OFFLOADING_PERCENT
                        if stage == "offloading"
                        else _STAGE_SUMMARIZING_START_PERCENT
                    )
                target_tokens, target_messages = _extract_before_targets(before)
                expected_chars = manual_sink.expected_chars if manual_sink is not None else self._expected_chars
                self._active_ops[operation_id] = _ActiveCompressionOp(
                    operation_id=operation_id,
                    session_id=resolved_session_id,
                    session_ref=session_ref,
                    phase=phase or ("active_compress" if is_manual else "get_context_window"),
                    processor=processor,
                    before=before,
                    context_max=context_max,
                    summary=summary,
                    stage=stage,
                    step_index=step_index,
                    total_steps=total_steps,
                    expected_chars=expected_chars,
                    manual_sink=manual_sink,
                    target_tokens=target_tokens,
                    target_messages=target_messages,
                    last_percent=initial_percent,
                )
                if manual_sink is not None:
                    await manual_sink.emit_stage(
                        stage=stage,
                        percent=initial_percent,
                        step_index=step_index,
                        total_steps=total_steps,
                        processor=processor,
                        summary=summary,
                        before=before,
                        context_max=context_max,
                        estimated=True,
                    )
                return

            if status in _TERMINAL_STATUSES:
                finished = self._active_ops.pop(operation_id, None)
                if (
                    manual_sink is not None
                    and processor == "MessageSummaryOffloader"
                    and status in {"completed", "noop", "skipped"}
                ):
                    await manual_sink.emit_stage(
                        stage="offloading",
                        percent=_STAGE_OFFLOADING_DONE_PERCENT,
                        step_index=2,
                        total_steps=4,
                        processor=processor,
                        summary=summary,
                        before=before or (finished.before if finished is not None else None),
                        context_max=context_max,
                        estimated=True,
                    )
        except Exception:  # noqa: BLE001
            logger.debug(
                "[CompressionProgressBridge] on_context_compression_state failed",
                exc_info=True,
            )

    async def on_llm_stream_output(
        self,
        *,
        result: Any = None,
        **_extra: Any,
    ) -> None:
        """Consume streamed LLM chunks inside an active compression scope."""
        operation_id = _current_compression_operation_id()
        if not operation_id:
            return
        op = self._active_ops.get(operation_id)
        if op is None:
            return
        try:
            delta_chars = count_stream_chunk_chars(result)
            if delta_chars <= 0:
                return
            op.generated_chars += delta_chars
            now = self._clock()
            chars_since_emit = op.generated_chars - op.last_emitted_chars
            interval_elapsed = (now - op.last_emitted_at) >= self._throttle_interval_seconds
            should_emit = (
                op.emitted_chunks == 0
                or chars_since_emit >= self._throttle_chars
                or (interval_elapsed and chars_since_emit > 0)
            )
            if not should_emit:
                return

            computed_percent = compute_summarizing_percent(
                op.generated_chars,
                op.expected_chars,
            )
            next_percent = max(op.last_percent, computed_percent)
            if op.manual_sink is not None:
                next_percent = max(next_percent, op.manual_sink.last_percent)
            op.last_percent = next_percent
            op.last_emitted_chars = op.generated_chars
            op.last_emitted_at = now
            op.emitted_chunks += 1

            progress = build_compression_progress(
                stage="summarizing",
                percent=next_percent,
                step_index=op.step_index,
                total_steps=op.total_steps,
                generated_chars=op.generated_chars,
                expected_chars=op.expected_chars,
                estimated=False,
                target_tokens=op.target_tokens,
                target_messages=op.target_messages,
            )
            payload: dict[str, Any] = {
                "type": "context.compression_state",
                "event_type": "context.compression_state",
                "operation_id": op.operation_id,
                "status": "running",
                "phase": op.phase,
                "processor": op.processor,
                "summary": op.summary or "Compressing context",
                "progress": progress,
            }
            if op.before is not None:
                payload["before"] = op.before
            if op.context_max is not None:
                payload["context_max"] = op.context_max

            if op.manual_sink is not None:
                await op.manual_sink.emit_payload(payload)
                return

            session_ref = op.session_ref
            if session_ref is not None and hasattr(session_ref, "write_stream"):
                from openjiuwen.core.session.stream.base import OutputSchema

                await session_ref.write_stream(
                    OutputSchema(
                        type="context.compression_state",
                        index=0,
                        payload=payload,
                    )
                )
        except Exception:  # noqa: BLE001
            logger.debug(
                "[CompressionProgressBridge] on_llm_stream_output failed",
                exc_info=True,
            )


def _current_compression_operation_id() -> str:
    """Read the active compression operation id from openjiuwen's ContextVar."""
    try:
        from openjiuwen.core.context_engine.context.compression_scope import (
            current_context_compression_operation_id,
        )

        return current_context_compression_operation_id()
    except Exception:  # noqa: BLE001
        return ""


_GLOBAL_BRIDGE = CompressionProgressBridge()


def get_compression_progress_bridge() -> CompressionProgressBridge:
    """Return the process-wide ``CompressionProgressBridge`` singleton."""
    return _GLOBAL_BRIDGE


def ensure_compression_progress_bridge_installed(framework: Any | None = None) -> bool:
    """Install the process-wide compression progress bridge if not already active."""
    return _GLOBAL_BRIDGE.install(framework=framework)


__all__ = [
    "CompressionProgressBridge",
    "DEFAULT_EXPECTED_COMPRESSION_CHARS",
    "DEFAULT_THROTTLE_CHARS",
    "DEFAULT_THROTTLE_INTERVAL_SECONDS",
    "ManualCompactProgressSink",
    "build_compression_progress",
    "compute_summarizing_percent",
    "count_stream_chunk_chars",
    "enrich_compression_state_payload",
    "ensure_compression_progress_bridge_installed",
    "get_compression_progress_bridge",
    "resolve_compression_stage",
    "resolve_expected_compression_chars",
]
