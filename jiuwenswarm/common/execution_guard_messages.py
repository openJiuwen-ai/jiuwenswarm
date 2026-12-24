# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""User-facing execution-guard error copy, keyed by UI language."""

from __future__ import annotations

import re
from typing import Any

_CODE_PREFIX = re.compile(r"^\[(\d+)\]\s*")

_REPEAT_MARKERS = (
    "LLM repeated stream output detected",
    "检测到模型重复输出",
    "Detected repeated model output",
)
_TIMEOUT_MARKERS = (
    "LLM stream timeout",
    "stream frame timeout",
    "模型流式输出超时",
    "The model stream timed out",
)
_TOOL_LOOP_MARKERS = (
    "Detected that the model fell into repeated tool calls",
    "检测到模型陷入重复工具调用",
)
_CRON_BUDGET_MARKERS = (
    "[cron_guard]",
    "CRON_BUDGET_EXCEEDED",
    "cron run ",
)
_CRON_CHECKPOINT_MARKERS = (
    "checkpoint quarantine failed",
    "checkpoint quarantined",
    "定时任务检查点",
)


def _ui_language(explicit: str | None = None) -> str:
    from jiuwenswarm.common.i18n import to_runtime_language

    mapped = to_runtime_language(explicit)
    if mapped in {"cn", "en"}:
        return mapped
    try:
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_team_notice_language,
        )

        mapped = to_runtime_language(resolve_team_notice_language())
        if mapped in {"cn", "en"}:
            return mapped
    except Exception:  # noqa: BLE001
        pass
    return "en"


def _catalog_language(runtime_language: str) -> str:
    return "zh" if runtime_language == "cn" else "en"


def localize_retry_reason(reason: str, language: str | None = None) -> str:
    """Translate known guard diagnostics used inside retry notices."""
    text = (reason or "").strip()
    if not text:
        return text
    runtime = _ui_language(language)
    catalog = _catalog_language(runtime)
    from jiuwenswarm.common.i18n import t

    if any(marker in text for marker in _REPEAT_MARKERS):
        return t("execution_guard.repeat_stream", language=catalog)
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return t("execution_guard.stream_timeout", language=catalog)
    return text


def localize_retry_notice_fallback(count: str, language: str | None = None) -> str:
    runtime = _ui_language(language)
    catalog = _catalog_language(runtime)
    from jiuwenswarm.common.i18n import t

    counter = ""
    if count:
        counter = f"（{count}）" if catalog == "zh" else f" ({count})"
    return t("model_retry.notice_plain", language=catalog, counter=counter)


def localize_execution_guard_user_error(
    text: Any,
    language: str | None = None,
) -> str:
    """Rewrite known execution-guard failures into the current UI language."""
    if not isinstance(text, str):
        return "" if text is None else str(text)
    raw = text.strip()
    if not raw:
        return text

    runtime = _ui_language(language)
    catalog = _catalog_language(runtime)
    from jiuwenswarm.common.i18n import t

    code_match = _CODE_PREFIX.match(raw)
    prefix = f"[{code_match.group(1)}] " if code_match else ""
    body = raw[code_match.end():] if code_match else raw

    if any(marker in raw for marker in _TOOL_LOOP_MARKERS):
        return prefix + t("execution_guard.tool_loop_abort", language=catalog)
    if any(marker in raw for marker in _REPEAT_MARKERS):
        return prefix + t(
            "execution_guard.model_call_failed",
            language=catalog,
            reason=t("execution_guard.repeat_stream", language=catalog),
        )
    if any(marker in raw for marker in _TIMEOUT_MARKERS):
        return prefix + t(
            "execution_guard.model_call_failed",
            language=catalog,
            reason=t("execution_guard.stream_timeout", language=catalog),
        )
    if any(marker in raw for marker in _CRON_CHECKPOINT_MARKERS):
        return t("execution_guard.cron_checkpoint_refused", language=catalog)
    if any(marker in raw for marker in _CRON_BUDGET_MARKERS) and (
        "cron run " in raw or "CRON_BUDGET_EXCEEDED" in raw
    ):
        return t("execution_guard.cron_budget_exceeded", language=catalog)
    if re.match(
        r"^(?:model (?:call|invoke) failed\b|模型调用失败)",
        body,
        flags=re.I,
    ):
        reason = _model_failure_reason(body)
        if reason:
            localized_reason = localize_retry_reason(reason, language=runtime)
            return prefix + t(
                "execution_guard.model_call_failed",
                language=catalog,
                reason=localized_reason,
            )
        return prefix + t("execution_guard.model_call_failed_plain", language=catalog)
    return text


def localize_parsed_guard_payload(parsed: Any) -> Any:
    """Localize chat.error / execution.error payloads in place-safe copies."""
    if not isinstance(parsed, dict):
        return parsed
    event_type = str(parsed.get("event_type") or "")
    if event_type not in {"chat.error", "error", "execution.error", "execution_error"}:
        return parsed

    updated = dict(parsed)
    if isinstance(updated.get("error"), str):
        updated["error"] = localize_execution_guard_user_error(updated["error"])
    if isinstance(updated.get("message"), str):
        updated["message"] = localize_execution_guard_user_error(updated["message"])
    return updated


def _model_failure_reason(body: str) -> str:
    stripped = re.sub(
        r"^(?:model (?:call|invoke) failed|模型调用失败)(?:\s*[,，]\s*(?:reason|原因))?\s*[:：]\s*",
        "",
        body,
        flags=re.I,
    )
    if stripped == body:
        return ""
    return stripped.strip()
