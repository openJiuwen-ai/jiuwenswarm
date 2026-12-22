# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Adapted from the LH research branch (lh/plugins/native.py public verification,
# lh/suite.py suite checks, c7a6938): the per-criterion generation, investigation
# and independent review are the LH clarification model's. The hosted progress
# watchdog bounds one concurrent pass without restarting its in-flight lanes.

"""Public checks: reviewed executable checks per acceptance criterion, run on the host.

The generation and review roles each investigate the frozen S0 view once per
compatible batch. Every project criterion still has its own synthesis and
independent review, with separate sessions and receipts. The
complete set becomes the run's ``suite-*`` checks; the host runs them on
scratch copies of each candidate.

LH treats an incomplete review as all-or-nothing: without a reviewed check for
every code criterion, P1 does not start and the run delivers P0. The
frozen responsibility map routes process obligations to host evidence. The
``long_horizon.require_complete_public_review`` setting (default true) keeps
that rule; turning it off continues with the reviewed subset.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from jiuwenswarm.long_horizon.clarification.budget import SideCallIntegrityError, SideCallInterrupted
from jiuwenswarm.long_horizon.flow.governance import acceptance_reserve, acceptance_scope, first_pass_budget
from jiuwenswarm.long_horizon.flow.process_evidence import evidence_plan, process_evidence
from jiuwenswarm.long_horizon.flow.prompts import public_verification_context
from jiuwenswarm.long_horizon.flow.public_progress import PROGRESS, pin_review, pinned_review, restore_reviews
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.flow.understand import CLARIFICATION_SHARE, build_model, planning_deadline
from jiuwenswarm.long_horizon.host.checks import CheckSpec, Verification, checks_digest, run_checks, verification_key
from jiuwenswarm.long_horizon.host.worker import SwarmflowWorker
from jiuwenswarm.long_horizon.host.workspace import Candidate

# LH hosted planning ceiling: public review may run until start + T/2.
PUBLIC_REVIEW_SHARE = 0.50
PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS = 15.0
FIRST_RECEIPT_GRACE_SECONDS = 60.0
CRITERION_LANES = 4
# Each batch creates fresh task-local state. Models never enter persisted run state.
_ACTIVE_MODELS: ContextVar[dict[str, Any] | None] = ContextVar("public_review_models", default=None)
SUITE_CHECK_REASON = "S0-generated public methods; pending independent Reviewer admission; original checks retained"

_BASH_SHEBANG = re.compile(r"#![ \t]*(?:(/bin/bash|/usr/bin/bash)(?:[ \t]+(-[eEufx]+))?|/usr/bin/env[ \t]+bash)[ \t]*")
_PIPEFAIL_PROLOGUE = re.compile(r"set[ \t]+(?:-[a-zA-Z]+[ \t]+)*-[a-zA-Z]*o[ \t]+pipefail(?=$|[ \t;&|])")


@dataclass
class PublicChecks:
    """Outcome of the public review.

    Attributes:
        complete: Every code criterion has a reviewed check and the set is nonempty.
        checks: Registered ``suite-*`` checks (reviewed ones only).
        criteria: Per criterion id, a check or host observation status,
            a reason and the reviewed raw checks.
        reason: Why the review is incomplete ('' when complete).
    """

    complete: bool
    checks: list[CheckSpec]
    criteria: dict[str, dict[str, Any]] = field(default_factory=dict)
    reason: str = ""


def suite_shell_command(command: str) -> str:
    """Honor Bash shebangs and strict pipeline prologues (LH ``_suite_shell_command``)."""
    if os.name == "posix":
        lines = command.split("\n")
        shebang = _BASH_SHEBANG.fullmatch(lines[0])
        if shebang:
            interpreter, options = shebang.groups()
            args = ["exec", interpreter or "/bin/bash"]
            if options:
                args.append(options)
            return shlex.join([*args, "-c", command])
        for line in lines:
            line = line.lstrip(" \t")
            if not line or line.startswith("#") and not line.startswith("#!"):
                continue
            if _PIPEFAIL_PROLOGUE.match(line):
                return shlex.join(["exec", "/bin/bash", "-c", command])
            break
    return command


def _hard_handoff(run: LHRun) -> float:
    """Reserve one P1 turn, first checks, fresh acceptance and final delivery."""
    if not run.ctx.config.require_complete_public_review:
        return run.windows.soft_deadline
    return min(run.windows.started_at + PUBLIC_REVIEW_SHARE * run.windows.total,
               first_pass_budget(run).latest_start)


def public_review_deadline(run: LHRun) -> float:
    """The initial review shares the original planning deadline, subject to handoff."""
    return min(planning_deadline(run), _hard_handoff(run))


def _review_ceiling(run: LHRun, s0: Candidate, soft: float) -> float:
    """Only a strict review of a sealed, changed P0 may earn extra slices."""
    p0 = run.outcomes.get("p0")
    latest = run.latest
    ceiling = _hard_handoff(run)
    if (not run.ctx.config.require_complete_public_review or not isinstance(p0, dict)
            or p0.get("status") != "completed" or p0.get("stage") not in ("p0", "p0-retry")
            or latest is None or p0.get("candidate") != latest.name or not latest.commit
            or not s0.tree or not latest.tree or s0.tree == latest.tree
            or run.scene_unsaved or run.resume_drift or run.project_drift or run.external_changes
            or ceiling - soft <= PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS):
        return soft
    return ceiling


def base_prompt(run: LHRun, *, host_evidence: bool = False) -> str:
    """LH public verification context shared by generation and review (run language)."""
    from jiuwenswarm.long_horizon.clarification.types import RequirementRevision

    revision = RequirementRevision(number=1, messages=(run.task,))
    return public_verification_context(revision.rendered, run.clarification_delta, run.contract, run.plan,
                                       run.language, host_evidence=host_evidence)


async def _criterion(run: LHRun, s0: Candidate, criterion: Any, prompt: str, deadline: float) -> tuple[Any, str]:
    worker = SwarmflowWorker(run.ctx, phase="Public checks")
    active = _ACTIVE_MODELS.get()
    try:
        model = build_model(run, s0, worker, deadline)
        if active is not None:
            active[criterion.id] = model
        verification, _usage = await model.generate_public_verification(prompt, acceptance_criteria=(criterion,))
        # Count only the reviewed value for this exact frozen input. Generation
        # alone, tool activity and unavailable/foreign checks earn no extension.
        verification.validate_coverage({criterion.id})
        verification.validate_generated_commands()
        if not pin_review(run, model, prompt, criterion, verification):
            run.note(f"public review for {criterion.id} usable only in this invocation")
            return verification, "review_receipt_unavailable"
    except (SideCallIntegrityError, SideCallInterrupted):
        raise
    except Exception as exc:  # noqa: BLE001 - recorded per criterion; the review stays incomplete
        return None, f"{type(exc).__name__}: {str(exc)[:400]}"
    finally:
        if active is not None:
            active.pop(criterion.id, None)
        await worker.aclose()
    return verification, ""


def _open_grace(run: LHRun, criteria: dict[int, Any], active: dict[str, Any],
                boundary: float, until: float) -> set[str]:
    """Wait once for proven in-flight reviews, without crediting a generated check."""
    progress = run.outcomes[PROGRESS]
    if ("public_review_grace" in run.outcomes or progress["extension_seconds"] or progress["receipts"]
            or until <= time.time()):
        return set()
    eligible = set()
    for item in criteria.values():
        in_flight = getattr(active.get(item.id), "public_review_in_flight", None)
        if in_flight is not None and in_flight(item):
            eligible.add(item.id)
    if not eligible:
        return set()
    # A restart cannot recreate in-flight sessions or obtain a second grace window.
    run.outcomes["public_review_grace"] = {
        "boundary": boundary, "until": until, "criteria": sorted(eligible), "binding": progress["binding"],
    }
    if not run.checkpoint():
        return set()
    run.note(f"public review waiting until {until:.3f} for {len(eligible)} in-flight reviews")
    return eligible


async def _review_criteria(run: LHRun, s0: Candidate, criteria: dict[int, Any],
                           prompt: str, soft: float, deadline: float) -> list[tuple[int, Any, Any, str]]:
    """Extend only on sealed progress, with one bounded wait for the first receipt."""
    from jiuwenswarm.long_horizon.clarification.public_investigation import shared_public_investigations

    margin = PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS
    ceiling = _review_ceiling(run, s0, soft)
    boundary = deadline - margin
    slice_seconds = CLARIFICATION_SHARE * run.windows.total
    lanes = asyncio.Semaphore(CRITERION_LANES)
    admission = asyncio.Event()
    admission.set()

    async def lane(criterion: Any) -> tuple[Any, str]:
        async with lanes:
            # Do not admit queued criteria during a grace window or before the
            # controller has evaluated receipts at a normal slice boundary.
            if time.time() >= boundary:
                admission.clear()
            await admission.wait()
            return await _criterion(run, s0, criterion, prompt, ceiling)

    active: dict[str, Any] = {}
    token = _ACTIVE_MODELS.set(active)
    share = len(criteria) > 1 and run.ctx.config.require_complete_public_review
    try:
        with shared_public_investigations(admission, share=share):
            tasks = {index: asyncio.create_task(lane(criterion)) for index, criterion in criteria.items()}
    finally:
        _ACTIVE_MODELS.reset(token)

    pending = set(tasks.values())
    previous: set[str] = set()
    grace: set[str] = set()
    until = boundary
    try:
        while pending:
            done, pending = await asyncio.wait(pending, timeout=max(0.0, until - time.time()),
                                               return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()  # Propagate interrupts and integrity failures immediately.
            if done and not grace:
                continue
            current = {criteria[index].id for index, task in tasks.items()
                       if task.done() and task.result()[0] is not None and not task.result()[1]}
            # A receipt is sealed before aclose(). This batch excludes all
            # restored criteria, so only new in-flight completions can count.
            for index, task in tasks.items():
                if task in pending and pinned_review(run, s0, prompt, criteria[index], ceiling) is not None:
                    current.add(criteria[index].id)
            ceiling = min(ceiling, _review_ceiling(run, s0, soft))
            next_boundary = min(ceiling - margin, boundary + slice_seconds)
            if next_boundary <= boundary:
                break
            if grace and not current.intersection(grace):
                if done and any(task in pending and criteria[i].id in grace for i, task in tasks.items()):
                    continue
                break
            if not current > previous:
                if not current and not previous:
                    until = min(next_boundary, boundary + FIRST_RECEIPT_GRACE_SECONDS)
                    grace = _open_grace(run, criteria, active, boundary, until)
                    if grace:
                        admission.clear()
                        continue
                break
            previous = current
            # The ordinary slice is anchored to the original boundary. Grace
            # never adds time to this slice or to the original run deadline.
            progress = run.outcomes[PROGRESS]
            run.outcomes[PROGRESS] = {
                **progress, "extension_seconds": next_boundary + margin - soft,
                "review_until": next_boundary, "credited": sorted(current),
            }
            if not run.checkpoint():
                run.outcomes[PROGRESS] = progress
                break
            boundary = until = next_boundary
            grace.clear()
            admission.set()
            run.note(f"public review extended to {boundary:.3f} after {len(current)} reviewed criteria")
    finally:
        # Drain even the lanes still waiting for a slot. External cancellation
        # and genuine lane errors propagate rather than becoming a partial run.
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
    outcomes = []
    for index, task in tasks.items():
        if task.cancelled():
            verification = pinned_review(run, s0, prompt, criteria[index], ceiling)
            detail = "timeout_before_planning_deadline" if verification is None else ""
        else:
            verification, detail = task.result()
        outcomes.append((index, criteria[index], verification, detail))
    return outcomes


def _record_review(run: LHRun, result: PublicChecks, routing: list[dict]) -> None:
    """Persist the historical evidence snapshot separately from executable coverage."""
    run.public_review = {"complete": result.complete, "reason": result.reason, "criteria": result.criteria}
    if routing:
        evidence = process_evidence(run, run.latest)
        code = [row for row in routing if row["kind"] != "process"]
        reviewed = sum(result.criteria.get(row["id"], {}).get("status") == "reviewed" for row in code)
        for item in evidence:
            if item["kind"] == "process":
                result.criteria[item["id"]] = {
                    "status": item["status"], "reason": item.get("reason", ""), "checks": [],
                }
        run.public_review.update(
            evidence_plan=routing, process_evidence=evidence,
            code_coverage={"required": len(code), "reviewed": reviewed, "checks": len(result.checks)},
        )
    run.write_json("public-review.json", run.public_review)


async def public_checks(run: LHRun, s0: Candidate) -> PublicChecks:
    """Generate and independently review one public check set per criterion."""
    from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion

    record = run.begin_stage("public-checks")
    routing = evidence_plan(run)
    soft = public_review_deadline(run)
    rows = routing or run.contract.get("acceptance_criteria") or []
    criteria = {
        index: PactAcceptanceCriterion(id=row["id"], text=row.get("code_text", row["text"]))
        for index, row in enumerate(rows, start=1) if row.get("kind") != "process"
    }
    prompt = base_prompt(run, host_evidence=any(row["kind"] != "code" for row in routing))
    restored = restore_reviews(run, s0, prompt, criteria, soft)
    progress = run.outcomes[PROGRESS]
    deadline = min(_review_ceiling(run, s0, soft), soft + progress["extension_seconds"])
    if progress["extension_seconds"] and "review_until" in progress:
        deadline = min(deadline, progress["review_until"] + PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS)
    missing = {index: item for index, item in criteria.items() if index not in restored}
    outcomes = [(index, criteria[index], value, "") for index, value in restored.items()]
    if deadline - time.time() <= PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS:
        if not restored:
            reason = ("public_review_time_admission" if soft < planning_deadline(run)
                      else "no_time_before_planning_deadline")
            result = PublicChecks(complete=False, checks=[], reason=reason)
            if routing:
                _record_review(run, result, routing)
            run.end_stage(record, "skipped", detail=result.reason)
            return result
        outcomes.extend((index, item, None, "no_time_before_planning_deadline") for index, item in missing.items())
    elif missing:
        outcomes.extend(await _review_criteria(run, s0, missing, prompt, soft, deadline))
    goal = str(run.contract.get("goal") or run.task)
    checks: list[CheckSpec] = []
    summary: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    for index, criterion, verification, reason in sorted(outcomes, key=lambda row: row[0]):
        if verification is None or not verification.checks:
            reason = reason or "no reviewed checks"
            summary[criterion.id] = {"status": "failed", "reason": reason, "checks": []}
            failures.append(f"{criterion.id}: {reason}")
            continue
        raw = []
        for number, check in enumerate(verification.checks, start=1):
            check_id = f"ac{index}-check{number}"
            raw.append({"id": check_id, "command": check.command, "target_ac_ids": [criterion.id],
                        "rationale": check.rationale})
            checks.append(CheckSpec(name="suite-" + check_id, command=suite_shell_command(check.command),
                                    requirement=goal, source="suite", disposition="pending"))
        summary[criterion.id] = {"status": "reviewed", "reason": reason, "checks": raw}
    complete = not failures and bool(checks)
    result = PublicChecks(complete=complete, checks=checks, criteria=summary,
                          reason="" if complete else "; ".join(failures)[:2000] or "no reviewed checks")
    _record_review(run, result, routing)
    run.note(f"public checks: {len(checks)} reviewed checks for {len(criteria)} criteria"
             + ("" if complete else f" (incomplete: {result.reason[:200]})"))
    run.end_stage(record, "completed" if complete else "incomplete", detail=result.reason[:300])
    run.checkpoint()
    return result


def adopt_checks(run: LHRun, result: PublicChecks) -> None:
    """Register the reviewed suite checks with the run (idempotent by name)."""
    known = {check.name for check in run.checks}
    for check in result.checks:
        if check.name not in known:
            run.checks.append(check)
            known.add(check.name)


async def verify(run: LHRun, candidate: Candidate, *, label: str, fresh: bool = False,
                 deadline_unix: float | None = None) -> Verification:
    """Run active checks. Independent observations bypass the result cache."""
    digest = checks_digest(run.checks)
    key = verification_key(candidate.commit, candidate.tree, digest)
    specs = list(run.checks)

    async def compute() -> Verification:
        deadline = run.windows.hard_deadline
        if run.ctx.config.protect_acceptance_reserve:
            deadline = run.windows.soft_deadline - acceptance_reserve(
                run.windows.total, run.timings, scope=acceptance_scope(run),
            )
        if deadline_unix is not None:
            deadline = min(deadline, deadline_unix)
        scratch = await run.ws.scratch(candidate, f"check-{label}")
        try:
            return await run_checks(specs, cwd=scratch, candidate=candidate.name, candidate_tree=candidate.tree,
                                    candidate_commit=candidate.commit,
                                    deadline_unix=deadline, leader=run.ctx.leader)
        finally:
            await run.ws.discard_scratch(scratch)

    started = time.monotonic()
    verification = await compute() if fresh else await run.ctx.once(key, compute)
    if verification not in run.verifications:
        run.verifications.append(verification)
        run.timings.checks.append(time.monotonic() - started)
        if verification.passed:
            run.passed_candidates.append(candidate.name)
        # A pause in the next reviewer should retain this exact history's completed batch.
        run.checkpoint()
    return verification


__all__ = [
    "PublicChecks",
    "adopt_checks",
    "base_prompt",
    "public_checks",
    "suite_shell_command",
    "verify",
]
