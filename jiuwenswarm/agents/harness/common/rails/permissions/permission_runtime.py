# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-side permission runtime decisions for enterprise full_access / cron sessions.

Division of labour with the composition layer (``permission_compose`` /
``session_authorization``): the composition layer only builds the effective permissions from
the real administrator configuration and appends the session-level supplementary rule; it
**never rewrites** ``tools`` / ``defaults`` / ``approval_overrides`` / guards. Once the engine
returns ASK, the host confirmation hook tells the "routine tool baseline" apart from a "red
line" by the actual ``matched_rule``: the former is granted once per call, the latter keeps the
confirmation (unattended cron rejects it non-interactively).
"""

from __future__ import annotations

import json
from typing import Any

from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
    _FULL_ACCESS_PRESERVE_ASK_TOOLS,
)

# Fallback ASK source returned by the engine when there is no configuration at all; like tools.*,
# it belongs to the routine baseline.
_SHELL_FALLBACK_RULE = "tiered_policy:fallback(no_config)"
# Source prefix the engine assembles for compound commands (&& / ; / | etc.) after evaluating
# every sub-command.
_SHELL_SUBCOMMANDS_PREFIX = "tiered_policy:shell_subcommands:"


def _is_routine_rule(rule: str) -> bool:
    """Whether a single ``matched_rule`` belongs to the routine tool baseline."""
    return rule == "default" or rule.startswith("tools.") or rule == _SHELL_FALLBACK_RULE


def is_routine_session_ask(result: Any, tool_name: str) -> bool:
    """Whether a routine tool baseline ASK may be granted once by the host; no risk signal may be lost.

    - ``tools.*`` / ``default`` / ``tiered_policy:fallback(no_config)``: routine baseline;
    - the ``tiered_policy:shell_subcommands:`` source of a compound command, only when every
      sub-command hits the routine baseline;
    - explicit ``rules`` / builtin / ``defaults.*`` / ``shell_guard`` / ``shell_ast`` / unknown
      sources: keep the confirmation;
    - merged same-level ASK (``tools.x|guard``), non-empty ``external_paths``, sensitive path
      guards (``ask_accesses``) and high risk (``risk_level``): keep the confirmation;
    - tools that can execute arbitrary commands or drive an external Agent: keep the confirmation.
    """
    if tool_name in _FULL_ACCESS_PRESERVE_ASK_TOOLS:
        return False
    matched_rule = str(getattr(result, "matched_rule", "") or "").strip()
    if not matched_rule or "|" in matched_rule:
        return False
    if getattr(result, "external_paths", None):
        return False
    # PermissionResult in this repository has no ask_accesses / risk_level fields yet; duck typing
    # keeps this forward compatible.
    if getattr(result, "ask_accesses", None):
        return False
    if str(getattr(result, "risk_level", "") or "").lower() == "high":
        return False
    if matched_rule.startswith(_SHELL_SUBCOMMANDS_PREFIX):
        tail = matched_rule[len(_SHELL_SUBCOMMANDS_PREFIX):].strip()
        if not tail or tail.endswith(":fallback") or tail == "fallback":
            return False
        segments = [seg.strip() for seg in tail.split("+") if seg.strip()]
        if not segments:
            return False
        for segment in segments:
            # Shaped like ``<cmd>=><rule>``; the command text may itself contain ``=``, so only the
            # first ``=>`` is the separator.
            _, sep, rule = segment.partition("=>")
            if not sep or not _is_routine_rule(rule.strip()):
                return False
        return True
    return _is_routine_rule(matched_rule)


def reject_unattended_ask(
    *,
    session_id: str,
    tool_name: str,
    tool_args: Any,
    result: Any,
    audit_logger: Any,
) -> None:
    """Reject red-line ASK for unattended cron and audit the actual blocked call."""
    try:
        args_summary = (
            json.dumps(tool_args, ensure_ascii=False)[:200]
            if tool_args is not None else ""
        )
    except Exception:  # noqa: BLE001
        args_summary = "<unserializable>"
    audit_logger.warning(
        "[permission.unattended.reject] session_id=%s tool=%s "
        "matched_rule=%s reason=%s args=%s",
        session_id,
        tool_name,
        str(getattr(result, "matched_rule", "") or "").strip() or None,
        getattr(result, "reason", None),
        args_summary,
    )


__all__ = [
    "is_routine_session_ask",
    "reject_unattended_ask",
]
