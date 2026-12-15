# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Activity projection, truncation, and oversized-output persistence for PTC.

Implements Section 5.3.4, 5.5, and 5.10 of D-20261202-1105-ptc-mode:
- Emits ``chat.ptc_activity`` stream chunks (parallel to ``chat.subagent_activity``).
- Caps per-activity argument/result/console summaries at 2000 characters.
- Budgets outer model-facing return text at ``max_output_bytes`` (default 24 KB),
  spilling full text to ``<root>/profile/agent/sessions/<session_id>/ptc_outputs/<run_id>.log``
  via ``get_agent_sessions_dir()`` (data ownership rule).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_agent_sessions_dir

logger = logging.getLogger(__name__)

PTC_ACTIVITY_EVENT_TYPE = "chat.ptc_activity"
MAX_ACTIVITY_SUMMARY_CHARS = 2000
DEFAULT_MAX_OUTPUT_BYTES = 24_576
DEFAULT_MAX_CONSOLE_OUTPUT_BYTES = 3_072
_HEAD_KEEP_BYTES = 12_288
_TAIL_KEEP_BYTES = 8_192


def truncate_summary(value: Any, *, max_chars: int = MAX_ACTIVITY_SUMMARY_CHARS) -> str:
    """Serialize *value* and clamp its length to ``max_chars``."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:  # noqa: BLE001
            text = str(value)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _truncate_utf8_prefix(data: bytes, max_bytes: int) -> str:
    if len(data) <= max_bytes:
        return data.decode("utf-8", errors="replace")
    return data[:max_bytes].decode("utf-8", errors="ignore")


def _truncate_utf8_suffix(data: bytes, max_bytes: int) -> str:
    if len(data) <= max_bytes:
        return data.decode("utf-8", errors="replace")
    return data[-max_bytes:].decode("utf-8", errors="ignore")


def _serialize_return_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return str(value)


def _normalized_output(value: str) -> tuple[str, Any | None]:
    compact = " ".join(value.split())
    try:
        return compact, json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return compact, None


def _is_equivalent_output(console_delta: str, return_text: str) -> bool:
    console_compact, console_json = _normalized_output(console_delta)
    return_compact, return_json = _normalized_output(return_text)
    if console_compact == return_compact:
        return True
    return console_json is not None and return_json is not None and console_json == return_json


def _truncate_console_output(console_delta: str, max_bytes: int) -> tuple[str, bool]:
    raw = console_delta.encode("utf-8")
    if len(raw) <= max_bytes:
        return console_delta, False
    marker = (
        f"\n... [console output truncated at {max_bytes} bytes; use return for the compact result "
        "and store/load for large data.] ..."
    )
    keep_bytes = max(0, max_bytes - len(marker.encode("utf-8")))
    return f"{_truncate_utf8_prefix(raw, keep_bytes)}{marker}", True


def persist_oversized_ptc_output(
    session_id: str,
    run_id: str,
    full_text: str,
) -> Path:
    """Write full PTC output under ``<sessions_dir>/<session_id>/ptc_outputs/<run_id>.log``."""
    safe_sid = str(session_id or "default").strip() or "default"
    safe_rid = str(run_id or "ptc_run").strip() or "ptc_run"
    out_dir = Path(get_agent_sessions_dir()) / safe_sid / "ptc_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{safe_rid}.log"
    out_path.write_text(full_text, encoding="utf-8")
    return out_path


def apply_outer_output_budget(
    full_text: str,
    *,
    session_id: str,
    run_id: str,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> tuple[str, bool, Path | None]:
    """Enforce the model-facing output byte budget, spilling oversized output to disk.

    Returns ``(rendered_text, was_truncated, spilled_path)``.
    """
    raw = full_text.encode("utf-8")
    if len(raw) <= max_output_bytes:
        return full_text, False, None

    spilled_path: Path | None = None
    try:
        spilled_path = persist_oversized_ptc_output(session_id, run_id, full_text)
    except Exception:  # noqa: BLE001
        logger.warning("[PTC] Failed to spill oversized output for run_id=%s", run_id, exc_info=True)

    head_budget = min(_HEAD_KEEP_BYTES, max(1024, max_output_bytes // 2))
    tail_budget = min(_TAIL_KEEP_BYTES, max(512, max_output_bytes // 3))
    omitted = max(0, len(raw) - head_budget - tail_budget)
    head = _truncate_utf8_prefix(raw, head_budget)
    tail = _truncate_utf8_suffix(raw, tail_budget)
    path_hint = str(spilled_path) if spilled_path is not None else "<unavailable>"
    marker = (
        f"\n... [truncated {omitted} bytes; full output saved to {path_hint}. "
        "Do NOT read and print the whole log verbatim; inspect it inside a script "
        "and extract only needed fields or matched lines.] ...\n"
    )
    return f"{head}{marker}{tail}", True, spilled_path


class PTCActivityTransformer:
    """Formats and emits ``chat.ptc_activity`` stream chunks onto a session."""

    def __init__(
        self,
        *,
        session: Any = None,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        max_console_output_bytes: int = DEFAULT_MAX_CONSOLE_OUTPUT_BYTES,
    ) -> None:
        self._session = session
        self._max_output_bytes = max_output_bytes
        self._max_console_output_bytes = max(512, min(max_output_bytes, max_console_output_bytes))

    async def emit_activity(
        self,
        *,
        run_id: str,
        parent_tool_call_id: str,
        kind: str,
        description: str | None = None,
        status: str | None = None,
        sub_call_id: str | None = None,
        sub_call_index: int | None = None,
        tool_name: str | None = None,
        arguments_summary: Any = None,
        result_summary: Any = None,
        duration_ms: int | None = None,
        chunk_text: str | None = None,
        approval_wait_ms: int | None = None,
        store_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build and write a ``chat.ptc_activity`` payload to the session stream."""
        body: dict[str, Any] = {
            "run_id": run_id,
            "parent_tool_call_id": parent_tool_call_id,
            "kind": kind,
        }
        if description is not None:
            body["description"] = description
        if status is not None:
            body["status"] = status
        if sub_call_id is not None:
            body["sub_call_id"] = sub_call_id
        if sub_call_index is not None:
            body["sub_call_index"] = sub_call_index
        if tool_name is not None:
            body["tool_name"] = tool_name
        if arguments_summary is not None:
            body["arguments_summary"] = truncate_summary(arguments_summary)
        if result_summary is not None:
            body["result_summary"] = truncate_summary(result_summary)
        if duration_ms is not None:
            body["duration_ms"] = max(0, int(duration_ms))
        if approval_wait_ms is not None:
            body["approval_wait_ms"] = max(0, int(approval_wait_ms))
        if chunk_text is not None:
            body["chunk_text"] = truncate_summary(chunk_text)
        if store_stats is not None:
            body["store_stats"] = store_stats

        payload = {
            "event_type": PTC_ACTIVITY_EVENT_TYPE,
            "ptc_activity": body,
        }
        await self._write_to_session(payload)
        return payload

    async def _write_to_session(self, payload: dict[str, Any]) -> None:
        session = self._session
        if session is None:
            return
        write_stream = getattr(session, "write_stream", None)
        if not callable(write_stream):
            return
        try:
            from openjiuwen.core.session.stream.base import OutputSchema

            await write_stream(
                OutputSchema(type=PTC_ACTIVITY_EVENT_TYPE, index=0, payload=payload)
            )
        except Exception:  # noqa: BLE001 - UI activity emission must never break script execution
            logger.debug("[PTC] Failed to emit chat.ptc_activity chunk", exc_info=True)

    def format_outer_result(
        self,
        *,
        status_label: str,
        run_id: str,
        session_id: str,
        duration_seconds: float,
        subcall_count: int,
        console_delta: str,
        has_return_value: bool = False,
        return_value: Any = None,
        error_text: str | None = None,
    ) -> tuple[str, bool, Path | None]:
        """Format model-facing text for ``run_code`` / ``wait_code`` and enforce output budget."""
        header = (
            f"[PTC Status: {status_label} | run_id={run_id} | "
            f"duration={duration_seconds:.2f}s | subcalls={subcall_count}]"
        )
        sections = [header]
        return_text = _serialize_return_value(return_value) if has_return_value else ""
        console_is_duplicate = bool(
            console_delta and has_return_value and _is_equivalent_output(console_delta, return_text)
        )
        if console_delta and not console_is_duplicate:
            bounded_console, console_truncated = _truncate_console_output(
                console_delta, self._max_console_output_bytes
            )
            console_label = "--- Console Output (truncated) ---" if console_truncated else "--- Console Output (delta) ---"
            sections.append(f"{console_label}\n{bounded_console}")
        if error_text:
            sections.append(f"--- Error ---\n{error_text}")
        if has_return_value:
            sections.append(f"--- Return Value ---\n{return_text}")

        full_text = "\n".join(sections)
        return apply_outer_output_budget(
            full_text,
            session_id=session_id,
            run_id=run_id,
            max_output_bytes=self._max_output_bytes,
        )


__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_CONSOLE_OUTPUT_BYTES",
    "MAX_ACTIVITY_SUMMARY_CHARS",
    "PTCActivityTransformer",
    "PTC_ACTIVITY_EVENT_TYPE",
    "apply_outer_output_budget",
    "persist_oversized_ptc_output",
    "truncate_summary",
]
