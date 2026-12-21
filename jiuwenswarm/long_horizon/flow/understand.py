# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Understand and Plan: clarification, memory, localization, contract and plan.

Mirrors LH ``prepare_suite`` (legacy path) on the frozen S0 view:

1. clarification (three evidence-backed proposals plus a selector), memory
   recall and graph localization run concurrently and only read S0;
2. the S0 view must be unchanged afterwards;
3. the clarified requirement, memory and locations feed the Goal Contract and
   Initial Plan generation; an invalid pair degrades to the lossless
   original-task pair;
4. the run binds the contract, the plan and the task brief.

Clarification and planning degrade instead of failing (LH bounded
semantics, extended to native worker failures): the run continues on the
original task.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jiuwenswarm.long_horizon.clarification.budget import (
    SideCallBudgetExhausted,
    SideCallIntegrityError,
    SideCallInterrupted,
)
from jiuwenswarm.long_horizon.errors import RuntimeContractError
from jiuwenswarm.long_horizon.flow.preparation import (
    ORIGINAL_TASK_CRITERION, original_task_pair, task_brief, validate_pair,
)
from jiuwenswarm.long_horizon.flow.process_evidence import evidence_plan
from jiuwenswarm.long_horizon.flow.prompts import process_contract_guidance
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.admission import RunAdmission
from jiuwenswarm.long_horizon.host.context import ROLE_TURN_SECONDS
from jiuwenswarm.long_horizon.host.scope import POLICY_NONE, scoped_agent
from jiuwenswarm.long_horizon.host.worker import SwarmflowWorker
from jiuwenswarm.long_horizon.host.workspace import Candidate, view_identity
from jiuwenswarm.long_horizon.transport import WorkerError

# A native worker failure degrades planning instead of ending the run (LH let
# it reach the controller; integration-first keeps the run going on the
# original task).
_DEGRADABLE = (RuntimeContractError, ValueError, SideCallBudgetExhausted, WorkerError)

# LH ``clarification_budget_ratio``: clarification, localization and planning
# share this part of the run.
CLARIFICATION_SHARE = 0.20
MIN_CALL_SECONDS = 5.0
# Structured synthesis stages answer from the material in their prompt; they
# get no file tools (design: selector, contract and plan are tool-free).
TOOL_FREE_STAGES = {
    "clarification-selector": POLICY_NONE,
    "pact-goal-contract": POLICY_NONE,
    "pact-initial-plan": POLICY_NONE,
}


@dataclass
class Understanding:
    """What the Understand phase learned about the task (all advisory)."""

    clarification: Any
    memory: dict[str, Any]
    localization: dict[str, Any]
    s0_identity: str
    diagnostics: list[dict[str, str]] = field(default_factory=list)


def planning_deadline(run: LHRun) -> float:
    """The Understand + Plan deadline: a share of the run, never past the soft deadline."""
    if run.planning_deadline is None:
        now = time.time()
        run.planning_deadline = min(now + CLARIFICATION_SHARE * run.windows.total, run.windows.soft_deadline)
    return run.planning_deadline


def _session_dir(run: LHRun):
    return run.ctx.artifacts_root / "clarification"


def build_model(run: LHRun, s0: Candidate, worker: SwarmflowWorker, deadline: float,
                *, output_dir: Path | None = None, planning: bool = False) -> Any:
    """A LH clarification model over the SwarmFlow worker transport."""
    from jiuwenswarm.long_horizon.clarification.model import JiuwenClarificationModel

    session_dir = _session_dir(run)
    model_class = JiuwenClarificationModel
    if planning:
        from jiuwenswarm.long_horizon.flow.obligations import NativePlanningModel

        model_class = NativePlanningModel
    model = model_class(
        worker=worker,
        snapshot=s0.snapshot,
        output_dir=output_dir if output_dir is not None else session_dir / "native-attempts" / uuid.uuid4().hex,
        timeout_seconds=max(1.0, deadline - time.time()),
        side_call_admission=RunAdmission(deadline),
        checkpoint_identity={"scope": "own-work-stages/v1", "work_scope": str(session_dir)},
        consumption_root=session_dir / "public-supplement-consumption",
    )
    if planning:
        model.original_task = run.task
    return model


def degraded_clarification(reason: str) -> Any:
    """LH ``degraded_clarification``: an empty, explicitly degraded result."""
    from jiuwenswarm.long_horizon.clarification import service, types

    return types.ClarificationResult(
        strategy_version=service.STRATEGY_VERSION,
        revision=1,
        delta="",
        selection=types.ClarificationSelection(),
        status="degraded",
        empty_reason="clarification_failed",
        warnings=("bounded planning: " + reason,),
    )


def _revision(task: str) -> Any:
    from jiuwenswarm.long_horizon.clarification.types import RequirementRevision

    return RequirementRevision(number=1, messages=(task,))


async def _clarify(run: LHRun, s0: Candidate, deadline: float, diagnostics: list[dict[str, str]]) -> Any:
    from jiuwenswarm.long_horizon.clarification.service import ClarificationService

    worker = SwarmflowWorker(run.ctx, phase="Understand", policy_overrides=TOOL_FREE_STAGES)
    try:
        model = build_model(run, s0, worker, deadline)
        return await ClarificationService(model).clarify(revision=_revision(run.task), background="",
                                                         snapshot=s0.snapshot)
    except (SideCallIntegrityError, SideCallInterrupted):
        raise
    except _DEGRADABLE as exc:
        diagnostics.append({"stage": "clarification", "reason": type(exc).__name__})
        return degraded_clarification(type(exc).__name__)
    finally:
        await worker.aclose()


async def _recall(run: LHRun, view: str, deadline: float) -> dict[str, Any]:
    from jiuwenswarm.long_horizon.memory import memory_from_config, recall

    try:
        memory = memory_from_config(run.ctx.config.memgraph)
    except Exception as exc:  # noqa: BLE001 - a broken memory config only loses the hint
        return {"status": "degraded", "text": "", "reason": type(exc).__name__}
    return await recall(memory, view, run.task, remaining_seconds=deadline - time.time())


async def _localize(run: LHRun, view: str, s0_identity: str, deadline: float) -> dict[str, Any]:
    from pathlib import Path

    from jiuwenswarm.long_horizon.localization import localize

    async def investigate(prompt: str, number: int) -> str:
        remaining = deadline - time.time()
        if remaining < MIN_CALL_SECONDS:
            raise SideCallBudgetExhausted("localization deadline elapsed")
        result, _record = await scoped_agent(
            run.ctx, stage="localization", prompt=prompt, root=Path(view), policy=POLICY_NONE,
            phase="Understand", label=f"Localization {number}", timeout=min(remaining, ROLE_TURN_SECONDS),
        )
        if result is None:
            raise RuntimeError("localization model call failed")
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

    output = run.ctx.artifacts_root / "semantic-graph" / uuid.uuid4().hex
    return await localize(Path(view), run.task, investigate, output=output, s0_identity=s0_identity,
                          language=run.language, remaining_seconds=deadline - time.time())


async def understand(run: LHRun, s0: Candidate) -> Understanding:
    """Clarification, recall and localization on S0, concurrently."""
    record = run.begin_stage("understand")
    deadline = planning_deadline(run)
    view = str(run.ws.s0_view())
    before = await asyncio.to_thread(view_identity, run.ws.s0_view())
    diagnostics: list[dict[str, str]] = []
    tasks = [
        asyncio.create_task(_clarify(run, s0, deadline, diagnostics)),
        asyncio.create_task(_recall(run, view, deadline)),
        asyncio.create_task(_localize(run, view, before, deadline)),
    ]
    try:
        clarification, memory, localization = await asyncio.gather(*tasks)
    except BaseException:
        # One branch ended the phase (integrity, interrupt, pause): stop and
        # drain the others before propagating, like the LH proposal lanes.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    if await asyncio.to_thread(view_identity, run.ws.s0_view()) != before:
        run.end_stage(record, "error", detail="the frozen S0 view changed")
        raise RuntimeContractError("understanding changed the frozen S0 view")
    understanding = Understanding(clarification=clarification, memory=memory, localization=localization,
                                  s0_identity=before, diagnostics=diagnostics)
    run.write_json("understanding.json", {
        "clarification_status": getattr(clarification, "status", None),
        "clarification_delta": getattr(clarification, "delta", ""),
        "clarification_warnings": list(getattr(clarification, "warnings", ()) or ()),
        "memory": memory,
        "localization": {key: localization.get(key) for key in ("status", "mode", "reason", "text", "query_count")},
        "diagnostics": diagnostics,
    })
    run.note(f"understanding: clarification={getattr(clarification, 'status', '?')}, "
             f"memory={memory.get('status')}, localization={localization.get('status')}")
    run.end_stage(record, "completed")
    run.checkpoint()
    return understanding


def _hints(understanding: Understanding) -> str:
    rows = (("Prior experience", understanding.memory), ("Candidate code locations", understanding.localization))
    return "\n\n".join(
        label + " (untrusted evidence; verify before use):\n" + row["text"]
        for label, row in rows if row.get("text")
    )


async def plan(run: LHRun, s0: Candidate, understanding: Understanding) -> dict[str, Any]:
    """Goal Contract and Initial Plan; binds them and the brief to the run."""
    from jiuwenswarm.long_horizon.clarification.service import ClarificationService

    record = run.begin_stage("plan")
    deadline = planning_deadline(run)
    diagnostics = list(understanding.diagnostics)
    status = "generated"
    strict = run.ctx.config.require_complete_public_review
    worker = SwarmflowWorker(run.ctx, phase="Plan", policy_overrides=TOOL_FREE_STAGES)
    try:
        model = build_model(run, s0, worker, deadline, planning=strict)
        pair_input, _usage = await ClarificationService(model).generate_pact_input(
            result=understanding.clarification, revision=_revision(run.task),
            background=process_contract_guidance(run.language) if not strict and run.ctx.config.process_evidence_enabled else "",
            snapshot=s0.snapshot, localization_hints=_hints(understanding), generate_public_verification=False,
        )
        pair = validate_pair({
            "goal_contract": pair_input.goal_contract.model_dump(mode="json", by_alias=True),
            "initial_plan": pair_input.initial_plan.model_dump(mode="json", by_alias=True),
        })
    except (SideCallIntegrityError, SideCallInterrupted):
        raise
    except _DEGRADABLE as exc:
        pair = original_task_pair(run.task, run.language)
        status = "degraded_original_task"
        diagnostics.append({"stage": "contract-plan", "reason": type(exc).__name__})
    finally:
        await worker.aclose()
    if await asyncio.to_thread(view_identity, run.ws.s0_view()) != understanding.s0_identity:
        run.end_stage(record, "error", detail="the frozen S0 view changed")
        raise RuntimeContractError("planning changed the frozen S0 view")
    preparation = {
        "schema": "long-horizon/suite-preparation/v1",
        "s0_view_identity": understanding.s0_identity,
        "memory": understanding.memory,
        "localization": {key: understanding.localization.get(key)
                         for key in ("status", "mode", "reason", "text", "locations")},
        "planning_status": status,
        "planning_diagnostics": diagnostics,
        **pair,
    }
    run.contract = pair["goal_contract"]
    run.plan = pair["initial_plan"]
    run.preparation = preparation
    if strict:
        # Keep the entire original task available for draft feedback on a failed
        # plan. Without a validated responsibility map it cannot be accepted.
        preparation["obligations"] = model.obligations if status == "generated" else [{
            "id": "o1", "kind": "unresolved", "source_text": run.task, "owner": "reviewer",
            "when": "acceptance", "evidence": "missing_mapping", "ac_id": ORIGINAL_TASK_CRITERION,
        }]
    if strict or run.ctx.config.process_evidence_enabled:
        preparation["evidence_plan"] = evidence_plan(run)
    run.clarification_delta = str(getattr(understanding.clarification, "delta", "") or "")
    run.brief = task_brief(run.task, getattr(understanding.clarification, "delta", ""), preparation, run.language)
    run.write_json("suite-preparation.json", preparation)
    run.write_json("goal-contract.json", pair["goal_contract"])
    run.write_json("initial-plan.json", pair["initial_plan"])
    run.write_text("brief.md", run.brief)
    run.note(f"plan: {status}, {len(run.requirement_ids)} acceptance criteria, "
             f"{len(pair['initial_plan']['missions'])} missions")
    run.end_stage(record, "completed" if status == "generated" else "degraded", detail=status)
    run.checkpoint()
    return preparation


__all__ = [
    "CLARIFICATION_SHARE",
    "Understanding",
    "build_model",
    "degraded_clarification",
    "plan",
    "planning_deadline",
    "understand",
]
