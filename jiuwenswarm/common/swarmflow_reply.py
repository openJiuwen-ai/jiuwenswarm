# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared helpers for building ``chat.swarmflow_reply`` payloads across CLI channels."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

SWARMFLOW_HUMAN_SOURCE = "swarmflow_human"

_SWARMFLOW_TARGET_PREFIX = "swarmflow:"
_SKIP_OR_CANCEL_DISPOSITIONS: frozenset[str] = frozenset({"skipped", "cancelled"})
_SKIP_OR_CANCEL_MARKERS: frozenset[str] = frozenset(
    {
        "[ASK_USER_SKIPPED]",
        "[ASK_USER_CANCELLED]",
        "用户已跳过此题，未选择任何选项。",
        "Skipped. No option selected.",
        "用户已取消本次问答，未作答。",
        "Cancelled. No answer provided.",
    }
)


def is_swarmflow_human_source(source: object) -> bool:
    """Return True when an interaction payload originates from a SwarmFlow human turn."""
    return str(source or "").strip() == SWARMFLOW_HUMAN_SOURCE


def _parse_swarmflow_target(request_id: str) -> tuple[str, str]:
    """Parse ``swarmflow:[<run_id>:]<correlation_id>`` matching agent-core conventions."""
    if not request_id.startswith(_SWARMFLOW_TARGET_PREFIX):
        return "", ""
    rest = request_id[len(_SWARMFLOW_TARGET_PREFIX):].strip()
    if not rest:
        return "", ""
    colon_count = rest.count(":")
    if colon_count == 1 or colon_count >= 3:
        run_id, corr = rest.split(":", 1)
        return run_id.strip(), corr.strip()
    return "", rest


def extract_swarmflow_reply_target(payload: Mapping[str, Any]) -> tuple[str, str]:
    """Resolve ``(run_id, correlation_id)`` from a ``swarmflow_human`` question payload.

    Priority matches the Web UI transport: ``swarmflow_meta`` first, then top-level
    ``run_id`` / ``correlation_id``, and finally ``request_id`` if it carries the
    canonical ``swarmflow:[<run_id>:]<correlation_id>`` target.
    """
    meta = payload.get("swarmflow_meta")
    run_id = ""
    correlation_id = ""
    if isinstance(meta, Mapping):
        run_id = str(meta.get("run_id") or "").strip()
        correlation_id = str(meta.get("correlation_id") or "").strip()
    if not run_id:
        run_id = str(payload.get("run_id") or "").strip()
    if not correlation_id:
        correlation_id = str(payload.get("correlation_id") or "").strip()
    if not run_id or not correlation_id:
        parsed_run_id, parsed_corr = _parse_swarmflow_target(
            str(payload.get("request_id") or "").strip()
        )
        if not run_id:
            run_id = parsed_run_id
        if not correlation_id:
            correlation_id = parsed_corr
    return run_id, correlation_id


def _is_skip_or_cancel_text(text: str) -> bool:
    """Return True when text represents a bare or legacy skip/cancel sentinel."""
    if not text:
        return True
    for marker in _SKIP_OR_CANCEL_MARKERS:
        if marker in text:
            return True
    return False


def _extract_answer_text_and_skip(
    answers: Sequence[Mapping[str, Any]],
) -> tuple[str, bool]:
    """Extract the reply body and skip flag from collected interaction answers."""
    if not answers or not isinstance(answers[0], Mapping):
        return "", True
    first = answers[0]
    disposition = str(first.get("disposition") or "").strip().lower()
    if disposition in _SKIP_OR_CANCEL_DISPOSITIONS:
        return "", True
    selected_raw = first.get("selected_options")
    selected_parts: list[str] = []
    if isinstance(selected_raw, list):
        for item in selected_raw:
            part = str(item or "").strip()
            if part:
                selected_parts.append(part)
    answer_text = ", ".join(selected_parts)
    if not answer_text:
        answer_text = str(first.get("custom_input") or "").strip()
    if not answer_text:
        answer_text = str(first.get("answer") or "").strip()
    is_skip = _is_skip_or_cancel_text(answer_text)
    return ("", True) if is_skip else (answer_text, False)


def build_swarmflow_reply_params(
    session_id: str | None,
    payload: Mapping[str, Any],
    answers: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build ``chat.swarmflow_reply`` request params from a CLI interaction answer."""
    run_id, correlation_id = extract_swarmflow_reply_target(payload)
    answer_text, skip = _extract_answer_text_and_skip(answers)
    resolved_session_id = str(session_id or payload.get("session_id") or "").strip()
    params: dict[str, Any] = {
        "session_id": resolved_session_id,
        "run_id": run_id,
        "correlation_id": correlation_id,
    }
    if skip:
        params["skip"] = True
    else:
        params["answer"] = answer_text
    return params


__all__ = [
    "SWARMFLOW_HUMAN_SOURCE",
    "build_swarmflow_reply_params",
    "extract_swarmflow_reply_target",
    "is_swarmflow_human_source",
]
