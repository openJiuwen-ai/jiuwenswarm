# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stage-boundary resume of an interrupted Long Horizon run.

SwarmFlow resumes a paused run by launching the published script again with
the same run id and inputs. The flow does not lean on SwarmFlow's journal for
its own stages: host work (S0, candidate snapshots, checks, restores) is not
journaled, and the calls of a resumed epoch carry their own labels
(:func:`~jiuwenswarm.long_horizon.host.scope.epoch_label`), so nothing
replays a cached result. Instead every stage records its outcome in
``records/state.json`` and a resumed epoch:

* reloads that state with the saved S0 and candidates (identity-checked);
* reports paused time without extending the deadline;
* skips the finished stages and starts the interrupted one again;
* keeps the partial changes of an interrupted coding stage as that stage's
  candidate (status ``interrupted``) and goes on from them (P0 / P1 that
  had not changed the project yet simply run again);
* restarts the review loop from the latest candidate, keeping the recorded
  reviews, checks, fuses and progress guard;
* returns the project to the accepted candidate when the coverage audit was
  interrupted, and delivers it.

Understand, Plan and Public checks are read-only on S0; an interrupted one
simply runs again (within the time that is left). A state that cannot be
loaded ends the run with ``resume_unsupported`` and leaves the project as it
is.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict
from typing import Any

from jiuwenswarm.long_horizon.errors import RuntimeContractError
from jiuwenswarm.long_horizon.flow.implement import CodingOutcome
from jiuwenswarm.long_horizon.flow.loop import LoopOutcome, restore_candidate
from jiuwenswarm.long_horizon.flow.public_checks import PublicChecks
from jiuwenswarm.long_horizon.flow.run import STATE_FILE, STATE_SCHEMA, LHRun, TimeWindows
from jiuwenswarm.long_horizon.host.checks import CheckSpec, verification_key
from jiuwenswarm.long_horizon.host.controller import last_unbound_at
from jiuwenswarm.long_horizon.clarification.snapshot import WorkspaceSnapshotError
from jiuwenswarm.long_horizon.host.workspace import Candidate, view_identity

# Stages that edit the live project (see :func:`.implement.run_coding_stage`).
CODING_STAGE = re.compile(r"p0|p0-retry|p1|r\d+|a\d+|p0-feedback-\d+")


# ----------------------------------------------------------------------
# resume
# ----------------------------------------------------------------------

def read_state(run: LHRun) -> dict[str, Any] | None:
    """The saved state of this run, ``None`` when there is none.

    Raises:
        ValueError: The state file exists but is not a JSON object.
    """
    path = run.records_dir / STATE_FILE
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("the saved state is not a JSON object")
    return value


async def resume_run(run: LHRun) -> None:
    """Continue an interrupted run from its saved state.

    Sets ``run.resume_error`` when the state cannot be used; the run then
    returns ``resume_unsupported`` without touching the project.
    """
    try:
        state = read_state(run)
    except (OSError, ValueError) as exc:
        run.resume_error = f"the saved state cannot be read ({type(exc).__name__})"
        return
    if state is None:
        run.resume_error = "no saved state for this run"
        return
    try:
        _check_identity(run, state)
        run.apply_state(state)
        await asyncio.to_thread(run.ws.load_manifest, state.get("workspace") or {})
        await _check_s0_view(run)
        epoch = int(state.get("epoch") or 1) + 1
        paused = _paused_seconds(run, state)
        _restore_deadline(run, state)
        run.paused_seconds = float(run.paused_seconds or 0.0) + paused
    except (KeyError, TypeError, ValueError, OSError, WorkspaceSnapshotError, RuntimeContractError) as exc:
        run.resume_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        return
    run.ctx.epoch = epoch
    # remember() keeps the first value per key. Prefer the latest (including any fresh recheck).
    for verification in reversed(run.verifications):
        candidate = _candidate(run, verification.candidate)
        if (candidate is not None and candidate.commit
                and verification.bound_to(candidate.tree, verification.checks_digest, commit=candidate.commit)):
            run.ctx.remember(verification_key(candidate.commit, candidate.tree, verification.checks_digest),
                             verification)
    try:
        await _recover_interrupted(run)
    except (OSError, WorkspaceSnapshotError) as exc:
        run.resume_error = f"the interrupted stage could not be recovered ({type(exc).__name__}: {str(exc)[:200]})"
        return
    run.note(f"resumed (epoch {run.ctx.epoch}) after {paused:.0f}s; finished stages are not repeated")
    run.checkpoint()


def _check_identity(run: LHRun, state: dict[str, Any]) -> None:
    if state.get("schema") != STATE_SCHEMA:
        raise RuntimeContractError(f"unsupported state schema {state.get('schema')!r}")
    if state.get("run_id") != run.run_id:
        raise RuntimeContractError("the saved state belongs to another run")
    if state.get("task") != run.task:
        raise RuntimeContractError("the task differs from the interrupted run")


async def _check_s0_view(run: LHRun) -> None:
    """The frozen S0 view must be unchanged (it roots every investigation)."""
    if run.ws.s0 is None:
        return
    expected = (run.outcomes.get("s0") or {}).get("view_identity") if isinstance(run.outcomes.get("s0"), dict) else None
    if expected and await asyncio.to_thread(view_identity, run.ws.s0_view()) != expected:
        raise RuntimeContractError("the frozen S0 view changed while the run was paused")


def _paused_seconds(run: LHRun, state: dict[str, Any]) -> float:
    """Time between the end of the interrupted epoch's work and now.

    The work ended at the epoch's last unregistration (or last saved state)
    but no later than this registration: an epoch that was still unwinding
    when the resume registered did no more work, so waiting for it to unbind
    is not charged either.
    """
    now = time.time()
    saved_at = float(state.get("saved_at") or now)
    ended = max(saved_at, last_unbound_at(run.ctx.artifacts_root) or 0.0)
    return max(0.0, now - min(ended, float(run.ctx.bound_at)))


def _restore_deadline(run: LHRun, state: dict[str, Any]) -> None:
    """Resuming cannot grant a new budget or extend a saved deadline."""
    windows = run.windows
    deadlines = [float(value) for value in (state["deadline_unix"], run.ctx.deadline_unix) if value is not None]
    run.ctx.deadline_unix = min(deadlines + [windows.hard_deadline]) if deadlines else None
    if run.ctx.deadline_unix is not None and run.ctx.deadline_unix < windows.hard_deadline:
        run.windows = TimeWindows.for_run(windows.started_at, run.ctx.deadline_unix)
        run.windows.soft_deadline = min(windows.soft_deadline, run.windows.soft_deadline)
    if run.planning_deadline is not None:
        run.planning_deadline = min(run.planning_deadline, run.windows.soft_deadline)


async def _matches(run: LHRun, candidate: Candidate) -> bool:
    try:
        return await run.ws.project_matches(candidate)
    except OSError:
        return False


async def _recover_interrupted(run: LHRun) -> None:
    """Close the stages the interruption cut short and account for the project."""
    now = time.time()
    running = [record for record in run.stages if record.status == "running"]
    for record in running:
        record.status, record.ended_at = "interrupted", now
    if run.pending_restore:
        await _finish_restore(run)
        return
    latest = run.latest
    if latest is None:
        return
    coding = next((record for record in reversed(running) if CODING_STAGE.fullmatch(record.name)), None)
    unchanged = await _matches(run, latest)
    if coding is None:
        if not unchanged:
            run.external_changes.append({"during": "pause", "expected_candidate": latest.name})
            run.resume_drift = True
            run.note("the project changed while the run was paused")
        return
    if unchanged and coding.name in ("p0", "p1"):
        run.note(f"stage {coding.name} was interrupted before it changed the project; it runs again")
        return
    # The interrupted worker's partial result becomes that stage's candidate.
    name = coding.name if coding.name not in run.ws.candidates else f"{coding.name}-interrupted"
    candidate = latest if unchanged else await run.ws.save(name)
    coding.candidate = candidate.name
    run.ready = run.milestone_ready = False
    run.worker_output_missing = True
    run.handoff_commit = run.last_worker_text = ""
    run.last_coding_failure = None
    if not unchanged:
        run.unchanged_worker_failures = 0
    stage = "p0" if coding.name in ("p0", "p0-retry") else coding.name
    if stage in ("p0", "p1"):
        base = run.ws.s0 if stage == "p0" else _candidate(run, (run.outcomes.get("p0") or {}).get("candidate"))
        store_coding_outcome(run, stage, CodingOutcome(
            stage=coding.name, status="interrupted", candidate=candidate,
            changed=base is None or base.tree != candidate.tree,
        ), checkpoint=False)
    run.note(f"stage {coding.name} was interrupted; its partial changes are kept as candidate {candidate.name}")


async def _finish_restore(run: LHRun) -> None:
    """A restore was cut short: finish it, redo it, or leave a disturbed project alone."""
    target = _candidate(run, run.pending_restore)
    latest = run.latest
    run.pending_restore = None
    if target is None:
        run.scene_unsaved = True
        return
    if await _matches(run, target):
        run.ws.latest = target
    elif latest is not None and await _matches(run, latest):
        await run.ws.restore(target)
    else:
        run.scene_unsaved = True
        run.note("an interrupted restore left the project in an unknown state; it is left as it is")


def _candidate(run: LHRun, name: Any) -> Candidate | None:
    if not isinstance(name, str):
        return None
    if name == "s0":
        return run.ws.s0
    return run.ws.candidates.get(name)


# ----------------------------------------------------------------------
# stage outcomes
# ----------------------------------------------------------------------

def mark_done(run: LHRun, stage: str, value: Any = True) -> None:
    """Record that ``stage`` finished (``value`` is what a resume reuses)."""
    run.outcomes[stage] = value
    run.checkpoint()


def coding_outcome(run: LHRun, stage: str) -> CodingOutcome | None:
    """The saved outcome of coding phase ``stage`` (``p0`` / ``p1``)."""
    row = run.outcomes.get(stage)
    if not isinstance(row, dict):
        return None
    return CodingOutcome(
        stage=str(row["stage"]), status=str(row["status"]), candidate=_candidate(run, row.get("candidate")),
        text=str(row.get("text") or ""), ready=bool(row.get("ready")), milestone=bool(row.get("milestone")),
        changed=bool(row.get("changed")),
    )


def store_coding_outcome(run: LHRun, stage: str, outcome: CodingOutcome, *, checkpoint: bool = True) -> None:
    """Save the outcome of coding phase ``stage``."""
    run.outcomes[stage] = {
        "stage": outcome.stage, "status": outcome.status,
        "candidate": outcome.candidate.name if outcome.candidate is not None else None,
        "text": outcome.text, "ready": outcome.ready, "milestone": outcome.milestone, "changed": outcome.changed,
    }
    if checkpoint:
        run.checkpoint()


def public_checks_outcome(run: LHRun) -> PublicChecks | None:
    """The saved public review, if it finished."""
    row = run.outcomes.get("public_checks")
    if not isinstance(row, dict):
        return None
    return PublicChecks(complete=bool(row["complete"]), checks=[CheckSpec(**item) for item in row["checks"]],
                        criteria=dict(row.get("criteria") or {}), reason=str(row.get("reason") or ""))


def store_public_checks(run: LHRun, result: PublicChecks) -> None:
    """Save the finished public review."""
    mark_done(run, "public_checks", {"complete": result.complete, "checks": [asdict(check) for check in result.checks],
                                     "criteria": result.criteria, "reason": result.reason})


def loop_outcome(run: LHRun) -> LoopOutcome | None:
    """The saved outcome of the review loop, if it finished."""
    row = run.outcomes.get("review")
    if not isinstance(row, dict):
        return None
    return LoopOutcome(accepted=bool(row["accepted"]), stop_reason=str(row["stop_reason"]),
                       candidate=_candidate(run, row.get("candidate")))


def store_loop_outcome(run: LHRun, outcome: LoopOutcome) -> None:
    """Save the finished review loop."""
    mark_done(run, "review", {"accepted": outcome.accepted, "stop_reason": outcome.stop_reason,
                              "candidate": outcome.candidate.name if outcome.candidate is not None else None})


def _interrupted(run: LHRun, stage: str) -> bool:
    return stage not in run.outcomes and any(
        record.name == stage and record.status == "interrupted" for record in run.stages
    )


def review_start(run: LHRun, p1: CodingOutcome) -> tuple[CodingOutcome, LoopOutcome | None]:
    """Where the review loop starts: P1, or the latest candidate after an interruption.

    Returns:
        ``(start, outcome)``: ``outcome`` is set when the interrupted loop had
        already accepted the latest candidate (nothing left to review).
    """
    latest = run.latest
    if not (_interrupted(run, "review") or p1.status == "interrupted") or latest is None:
        return p1, None
    acceptance = run.acceptance or {}
    if (acceptance.get("accepted") and acceptance.get("commit") == latest.commit
            and run.handoff_commit == latest.commit and not run.worker_output_missing):
        return p1, LoopOutcome(True, "accepted", latest)
    return CodingOutcome(stage=latest.name, status="completed", candidate=latest, text=run.last_worker_text,
                         ready=run.ready, milestone=run.milestone_ready, changed=True), None


def audit_interrupted(run: LHRun) -> bool:
    """Whether the coverage audit started but did not finish."""
    return _interrupted(run, "audit")


async def recover_audit(run: LHRun) -> str:
    """The audit was interrupted: return the project to the accepted candidate and deliver it."""
    acceptance = dict(run.acceptance or {})
    accepted = _candidate(run, acceptance.get("candidate"))
    latest = run.latest
    if accepted is None or run.scene_unsaved:
        run.acceptance = {**acceptance, "restore_conflict": "unknown_state"}
    elif latest is not None and latest.commit != accepted.commit:
        if run.resume_drift:
            run.acceptance = {**acceptance, "restore_conflict": "changed_outside_run"}
        elif not (await restore_candidate(run, accepted)).restored:
            run.acceptance = {**acceptance, "restore_conflict": "changed_outside_run"}
    if not (run.acceptance or {}).get("restore_conflict"):
        run.restore_accepted_handoff()
    run.note("the coverage audit was interrupted; only the previously accepted candidate is eligible for delivery")
    return "audit_interrupted"


__all__ = [
    "CODING_STAGE",
    "audit_interrupted",
    "coding_outcome",
    "loop_outcome",
    "mark_done",
    "public_checks_outcome",
    "read_state",
    "recover_audit",
    "resume_run",
    "review_start",
    "store_coding_outcome",
    "store_loop_outcome",
    "store_public_checks",
]
