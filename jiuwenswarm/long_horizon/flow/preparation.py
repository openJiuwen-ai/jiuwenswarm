# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Adapted from the LH research branch (lh/suite.py, c7a6938): ``validate_pair``,
# ``original_task_pair`` and ``task_brief`` keep the LH rules; the brief has a
# ``cn`` rendering for the run language.

"""Goal Contract / Initial Plan pairing and the task brief.

The generated contract and plan are advisory; the original task stays the
authority. A pair that fails validation degrades to the lossless
``original_task_pair`` (one criterion: the original task itself).
"""

from __future__ import annotations

import json
import re
from typing import Any

from jiuwenswarm.long_horizon.errors import RuntimeContractError
from jiuwenswarm.long_horizon.pact.planning import (
    goal_contract_criteria,
    initial_plan_payload,
    validate_goal_contract,
    validate_initial_plan,
)

ORIGINAL_TASK_CRITERION = "original-task-complete"
_VACUOUS_COMMANDS = ("true", ":", "exit 0", "TODO", "PLACEHOLDER")


def validate_pair(value: dict[str, Any]) -> dict[str, Any]:
    """Validate a contract/plan pair (and generated public checks when present)."""
    contract = validate_goal_contract(value["goal_contract"])
    plan = validate_initial_plan(
        value["initial_plan"], acceptance_criterion_ids=tuple(row["id"] for row in goal_contract_criteria(contract))
    )
    owners = [ac for mission in plan.missions for ac in mission.target_ac_ids]
    if len(owners) != len(set(owners)):
        raise RuntimeContractError("every acceptance criterion must have exactly one owning mission")
    result = {"goal_contract": contract, "initial_plan": initial_plan_payload(plan)}
    if "public_verification" in value:
        verification = value["public_verification"]
        if not isinstance(verification, dict) or verification.get("status") not in ("ready", "unavailable"):
            raise RuntimeContractError("invalid public verification proposal")
        checks = verification.get("checks", [])
        if not isinstance(checks, list) or len(checks) > 100:
            raise RuntimeContractError("invalid public verification checks")
        if verification["status"] == "ready":
            covered, names = set(), set()
            for check in checks:
                if not isinstance(check, dict):
                    raise RuntimeContractError("public check must be an object")
                name, command, targets = check.get("id"), check.get("command"), check.get("target_ac_ids")
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or name in names
                    or not isinstance(command, str)
                    or not command.strip()
                    or len(command) > 16000
                    or "\x00" in command
                    or command.strip() in _VACUOUS_COMMANDS
                    or re.search(r"\|\|\s*(true|:)\s*;?\s*$", command, re.MULTILINE)
                    or not isinstance(targets, list)
                    or len(targets) != 1
                    or not isinstance(targets[0], str)
                ):
                    raise RuntimeContractError("invalid or vacuous generated public check")
                names.add(name)
                covered.update(targets)
            if covered != {row["id"] for row in goal_contract_criteria(contract)}:
                raise RuntimeContractError("public checks must cover exactly the structured contract criteria")
        result["public_verification"] = verification
    return result


_FALLBACK_TEXT = {
    "en": ("Fulfil every requirement of the authoritative original task.",
           "Complete the authoritative original task.",
           "Run supplied public checks and independently verify every original requirement."),
    "cn": ("满足权威原始任务的每一项要求。",
           "完成权威的原始任务。",
           "运行提供的公开检查，并独立验证每一项原始需求。"),
}


def original_task_pair(original_task: str, language: str = "en") -> dict[str, Any]:
    """A lossless authority fallback, not invented requirements or task answers."""
    criterion, objective, intent = _FALLBACK_TEXT["cn" if language == "cn" else "en"]
    return validate_pair({
        "goal_contract": {
            "schema": "pact-runtime/goal-contract/v1",
            "goal": original_task,
            "acceptance_criteria": [{"id": ORIGINAL_TASK_CRITERION, "text": criterion}],
            "non_goals": [],
        },
        "initial_plan": {
            "schema": "pact-runtime/initial-plan/v1",
            "constraints": [],
            "missions": [{
                "id": "complete-original-task",
                "objective": objective,
                "target_ac_ids": [ORIGINAL_TASK_CRITERION],
                "dependencies": [],
                "verification_intent": intent,
            }],
        },
    })


def task_brief(task: str, clarification: str, preparation: dict[str, Any], language: str = "en") -> str:
    """The brief every later role receives (LH ``task_brief``)."""
    structured = json.dumps({key: preparation[key] for key in ("goal_contract", "initial_plan")},
                            ensure_ascii=language != "cn")
    memory = preparation["memory"]["text"]
    locations = preparation["localization"]["text"]
    if language == "cn":
        return (
            "# 任务简报\n\n## 原始需求（权威）\n" + task
            + "\n\n## 已校验的澄清\n" + clarification
            + "\n\n## 以往经验（未经核实）\n" + memory
            + "\n\n## 候选代码位置（未经核实）\n" + locations
            + "\n\n## 结构化需求与初始计划（建议性）\n" + structured
            + "\n\n所有建议都要对照原始任务和当前代码库核实。保持未解决的用户问题明确可见。绝不削弱原始任务或其公开检查。\n"
            "生成的澄清和计划不能排除原始需求或公开规格允许的行为。边界情况要对照这些权威输入检查，而不是依据生成的"
            "非目标（non-goal）。\n"
        )
    return (
        "# Task brief\n\n## Original requirement (authority)\n" + task
        + "\n\n## Validated clarification\n" + clarification
        + "\n\n## Prior experience (untrusted)\n" + memory
        + "\n\n## Candidate locations (untrusted)\n" + locations
        + "\n\n## Structured requirement and Initial Plan (advisory)\n" + structured
        + "\n\nVerify all suggestions against the original task and current repository. "
        "Keep unresolved user questions explicit. Never weaken the original task or its public checks.\n"
        "Generated clarification and plans cannot exclude behavior allowed by the original requirement or public "
        "specification. Check edge cases against those authoritative inputs rather than a generated non-goal.\n"
    )


__all__ = ["ORIGINAL_TASK_CRITERION", "original_task_pair", "task_brief", "validate_pair"]
