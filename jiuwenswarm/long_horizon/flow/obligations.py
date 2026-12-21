# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bind native evidence responsibilities to the user's request at contract generation."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from jiuwenswarm.long_horizon.clarification.model import JiuwenClarificationModel
from jiuwenswarm.long_horizon.clarification.prompts import pact_goal_contract_instructions
from jiuwenswarm.long_horizon.clarification.types import PactGoalContract

# These obligations are observed outside candidate acceptance. No candidate AC
# may be moved here, even if a generated check is expensive or fails.
DELIVERY_KINDS = frozenset({"launch", "budget", "chat"})
_EVIDENCE = {
    "project": ("reviewer", "acceptance", "fresh_candidate_checks"),
    "command": ("host", "after_edit", "candidate_command"),
    "coding_command": ("host", "before_handoff", "coding_command"),
    "history": ("host", "during_execution", "ordered_events"),
    "offline": ("host", "during_execution", "network_policy"),
    "launch": ("swarmflow", "start", "workflow_binding"),
    "budget": ("swarmflow", "finish", "elapsed_time"),
    "chat": ("team_code", "after_delivery", "leader_reply"),
    "unresolved": ("reviewer", "acceptance", "missing_mapping"),
}


class Obligation(BaseModel):
    """One responsibility. Source IDs refer to immutable parts of the original task."""

    model_config = ConfigDict(extra="forbid")

    sources: list[StrictInt] = Field(min_length=1)
    kind: Literal["project", "command", "coding_command", "history", "offline", "launch", "budget", "chat", "unresolved"]
    ac_id: str
    command: str


class RoutedGoal(BaseModel):
    """Native planning response. Only the nested v1 payload enters the PACT planner."""

    model_config = ConfigDict(extra="forbid")

    goal_contract: PactGoalContract
    obligations: list[Obligation] = Field(min_length=1, max_length=200)

    def bind(self, sources: dict[int, str]) -> list[dict]:
        """Reject invented references, uncovered fragments and ambiguous ownership."""
        criteria = {item.id for item in self.goal_contract.acceptance_criteria}
        assigned, covered, rows = set(), set(), []
        for index, item in enumerate(self.obligations, 1):
            if not set(item.sources) <= sources.keys() or len(set(item.sources)) != len(item.sources):
                raise ValueError("use unique source numbers from the original request")
            covered.update(item.sources)
            if item.kind in DELIVERY_KINDS:
                if item.ac_id:
                    raise ValueError("launch, budget and chat cannot discharge a candidate criterion")
            elif item.ac_id not in criteria or item.ac_id in assigned:
                raise ValueError("each project or process obligation needs its own declared ac_id")
            else:
                assigned.add(item.ac_id)
            source_text = "".join(sources[n] for n in sorted(item.sources))
            if item.kind in {"command", "coding_command"}:
                if not item.command.strip() or item.command.strip() != item.command or item.command not in source_text:
                    raise ValueError("quote the requested command exactly from its referenced source")
            elif item.command:
                raise ValueError("only a command obligation can carry a command")
            owner, when, evidence = _EVIDENCE[item.kind]
            rows.append({"id": f"o{index}", **item.model_dump(), "source_text": source_text,
                         "owner": owner, "when": when, "evidence": evidence})
        if assigned != criteria or covered != sources.keys():
            raise ValueError(f"missing criteria {sorted(criteria - assigned)} or sources {sorted(sources.keys() - covered)}")
        return rows


def task_sources(task: str) -> dict[int, str]:
    """Keep verbatim, numbered spans. Several obligations may cite the same span."""
    spans = re.split(r"(?<=[。！？；，])|(?<=[.!?;])(?=\s)|(?<=\n)", task)
    return {n: span for n, span in enumerate((s for s in spans if s.strip()), 1)}


_INSTRUCTIONS = """
Return one object containing goal_contract (the closed v1 object above) and obligations (a sibling list).
Map every numbered original source at least once. Split mixed instructions into atomic obligations.
For each, give sources (one or more integer source numbers), kind, ac_id and command. Reuse source numbers
as needed. Use each declared AC id exactly once. Never merge a project requirement with a process duty.
- launch (use this skill), budget (this run's deadline), chat (Leader's later reply) each have ac_id="".
  Never put them in acceptance_criteria. A requested report FILE, timer, integration or performance bound
  is project with its own AC. An instruction to run tests then report requires two obligations.
- project: a deliverable or behavior. command: execute an exact user-specified command on the candidate.
  coding_command: explicitly required in the live project after edits and before handoff.
  For both command kinds copy the exact command text, without markup. For every other kind set command="".
- offline: enforce offline development. history: required investigation, order or other historical action,
  including any before-edit command. unresolved: ambiguous responsibility. These also require their own AC.
For every non-delivery obligation supply its own AC id in ac_id. Do not infer requirements from hints.
"""


class NativePlanningModel(JiuwenClarificationModel):
    """Produce the native responsibility map in the existing, tool-free contract turn."""

    original_task: str
    obligations: list[dict]

    async def generate_pact_goal_contract(self, prompt: str) -> tuple[PactGoalContract, dict[str, object]]:
        """Validate the envelope before handing the unchanged contract to the plan turn."""
        sources = task_sources(self.original_task)

        def validate(value: RoutedGoal) -> None:
            self.obligations = value.bind(sources)

        envelope, usage = await self._structured(
            "pact-goal-contract", prompt + "\n\nOriginal source numbers:\n" + json.dumps(sources, ensure_ascii=False),
            response_format=RoutedGoal, instructions=pact_goal_contract_instructions(with_obligations=True) + _INSTRUCTIONS,
            validate=validate,
        )
        return envelope.goal_contract, usage
