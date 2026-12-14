# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read-only interrupt request classification without rail implementations."""

from __future__ import annotations

from typing import Any

from agent_gateway.common.interrupt_resume import answers_paused_calls
from jiuwenswarm.enterprise import is_enterprise

SKILL_EVOLUTION_APPROVAL_SCHEMA = "openjiuwen.skill_evolution_approval.v1"
EVOLUTION_INTERRUPT_SOURCE = "evolution_interrupt"
LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE = "skill_evolution_approval"
EVOLUTION_INTERRUPT_METADATA_SOURCES = frozenset(
    {
        EVOLUTION_INTERRUPT_SOURCE,
        LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE,
    }
)
SKILL_EVOLUTION_APPROVAL_TOOL_KINDS = {
    "evolve_skill_experiences": "evolve",
    "simplify_skill_experiences": "simplify",
}


def has_interrupt_resume_payload(params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    if not str(params.get("request_id") or "").strip():
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


def is_interrupt_resume_payload(params: Any) -> bool:
    if answers_paused_calls(params) or is_subagent_approval_answer(params):
        return True
    if not has_interrupt_resume_payload(params):
        return False
    if str(params.get("source") or "").strip() != LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE:
        return False
    evolution_meta = params.get("evolution_meta")
    return (
        isinstance(evolution_meta, dict)
        and evolution_meta.get("approval_transport") == "interrupt"
    )


def is_subagent_approval_answer(params: Any) -> bool:
    """Route enterprise delegated answers outside the waiting parent's work lane."""
    if not is_enterprise() or not has_interrupt_resume_payload(params):
        return False
    source = str(params.get("source") or "").strip()
    return source in {"subagent_skill_load", "subagent_tool_permission"} and str(
        params["request_id"]
    ).startswith(source + "_")
