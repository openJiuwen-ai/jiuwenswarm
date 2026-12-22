# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public stage API used by the published ``long-horizon-coding`` workflow.

The workflow script only orchestrates; every stage lives here::

    from jiuwenswarm.long_horizon.flow import lh

    async def run(args):
        run = await lh.start(args)
        early = lh.early_report(run)
        if early is not None:
            return early
        try:
            s0 = await lh.freeze(run)
            p0 = await lh.implement_p0(run, s0)
            ...
            return await lh.deliver(run, outcome)
        except lh.RECOVERABLE as exc:
            return await lh.deliver_failure(run, exc)

``lh.start`` raises a host error when the script was not launched as the
trusted built-in workflow (no bound host context), so an unpublished copy can
never reach the host layer. On a SwarmFlow resume it reloads the saved state;
every stage then returns its saved outcome instead of running again (see
:mod:`.resume`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from jiuwenswarm.long_horizon.errors import RECOVERABLE
from jiuwenswarm.long_horizon.errors import BudgetExhausted as _BudgetExhausted
from jiuwenswarm.long_horizon.flow import resume
from jiuwenswarm.long_horizon.flow.implement import CodingOutcome, save_failure_scene, truncation_source
from jiuwenswarm.long_horizon.flow.implement import implement_p0 as _implement_p0
from jiuwenswarm.long_horizon.flow.loop import LoopOutcome, audit_triggered, early_audit, restore_candidate, review_loop
from jiuwenswarm.long_horizon.flow.loop import implement_p1 as _implement_p1
from jiuwenswarm.long_horizon.flow.partial_feedback import improve_draft
from jiuwenswarm.long_horizon.flow.public_checks import PublicChecks, adopt_checks, verify
from jiuwenswarm.long_horizon.flow.public_checks import public_checks as _public_checks
from jiuwenswarm.long_horizon.flow.report import build_report, early_report, restore_conflict_text, summary_text
from jiuwenswarm.long_horizon.flow.run import LHRun, start_run
from jiuwenswarm.long_horizon.flow.understand import Understanding
from jiuwenswarm.long_horizon.flow.understand import plan as _plan
from jiuwenswarm.long_horizon.flow.understand import understand as _understand
from jiuwenswarm.long_horizon.host.workspace import Candidate, view_identity

logger = logging.getLogger(__name__)


async def start(args: Any) -> LHRun:
    """Bind the flow to the host context of this run; on a resume, reload its saved state.

    Args:
        args: The workflow ``args`` the engine passed to ``run``; used when the
            registration carried none (a cold-start relaunch recovers them
            from the SwarmFlow journal).

    Raises:
        LongHorizonHostError: The script was not launched as the trusted
            built-in workflow inside a Team Code session.
    """
    run = start_run(args)
    if run.ctx.waiting_for_previous:
        await _wait_for_previous(run)
    if run.unavailable_reason() is None:
        if run.is_resume:
            await resume.resume_run(run)
        else:
            run.checkpoint()
    return run


PREVIOUS_EPOCH_WAIT_SECONDS = 120.0
_PREVIOUS_EPOCH_POLL_SECONDS = 0.5


async def _wait_for_previous(run: LHRun) -> None:
    """A resume arrived while the interrupted epoch was still unwinding: wait for it."""
    deadline = time.monotonic() + PREVIOUS_EPOCH_WAIT_SECONDS
    take_over = run.ctx.take_over
    while take_over is not None and not take_over():
        if time.monotonic() >= deadline:
            run.ctx.unavailable_reason = (
                "the interrupted run did not stop in time, or another Long Horizon run holds the project"
            )
            return
        await asyncio.sleep(_PREVIOUS_EPOCH_POLL_SECONDS)


async def freeze(run: LHRun) -> Candidate:
    """Freeze S0 (the pre-run project state and its read-only view)."""
    if run.ws.s0 is not None and "s0" in run.outcomes:
        return run.ws.s0
    record = run.begin_stage("s0")
    s0 = await run.ws.freeze_s0()
    identity = await asyncio.to_thread(view_identity, run.ws.s0_view())
    run.end_stage(record, "completed", candidate=s0.name)
    run.note(f"S0 frozen: {len(s0.files)} files")
    resume.mark_done(run, "s0", {"view_identity": identity})
    return s0


async def implement_p0(run: LHRun, s0: Candidate) -> CodingOutcome:
    """P0: the first implementation draft on the live project."""
    saved = resume.coding_outcome(run, "p0")
    if saved is not None:
        return saved
    outcome = await _implement_p0(run, s0)
    resume.store_coding_outcome(run, "p0", outcome)
    return outcome


async def understand(run: LHRun, s0: Candidate) -> Understanding | None:
    """Clarification, recall and localization on S0 (``None`` when Plan already finished)."""
    if "plan" in run.outcomes:
        return None
    return await _understand(run, s0)


async def plan(run: LHRun, s0: Candidate, understanding: Understanding | None) -> None:
    """Goal Contract, Initial Plan and the brief (skipped when already finished)."""
    if "plan" in run.outcomes or understanding is None:
        return
    await _plan(run, s0, understanding)
    resume.mark_done(run, "plan")


async def public_checks(run: LHRun, s0: Candidate) -> PublicChecks:
    """Generate and independently review public checks; adopt them when P1 may use them."""
    saved = resume.public_checks_outcome(run)
    if saved is not None:
        return saved
    result = await _public_checks(run, s0)
    if result.complete or not run.ctx.config.require_complete_public_review:
        adopt_checks(run, result)
    resume.store_public_checks(run, result)
    return result


async def implement_p1(run: LHRun, p0: CodingOutcome) -> CodingOutcome:
    """P1: the planned implementation on top of P0."""
    saved = resume.coding_outcome(run, "p1")
    if saved is not None:
        return saved
    # Freeze the policy when P1 starts. A relaunch cannot reclassify a
    # failed repair after a newer candidate has already entered review.
    if not run.outcomes.setdefault("recover_failed_p1", run.ctx.config.recover_failed_p1):
        run.save_handoff("p0_handoff")
    outcome = await _implement_p1(run, p0)
    # Persist the routing decision with P1. Rework replaces last_coding_failure
    # and a resumed review must never restore P0 over the newer candidate.
    source = truncation_source(run)
    if (source and outcome.status == "failed" and outcome.candidate is not None
            and (not outcome.changed or outcome.candidate.tree != run.ws.s0.tree)):
        run.outcomes["p1_length_recovery"] = source
    resume.store_coding_outcome(run, "p1", outcome)
    return outcome


def may_implement(run: LHRun, checks: PublicChecks) -> bool:
    """LH all-or-nothing rule (configurable): P1 needs a complete public review."""
    if "partial_review_feedback" in run.outcomes:
        # A cold relaunch must finish selecting the draft even if configuration changed.
        return False
    return checks.complete or not run.ctx.config.require_complete_public_review


_AUDIT_SUMMARY = {"fallback_retained": "audit_fallback", "audit_error": "audit_error",
                  "audit_interrupted": "audit_interrupted"}


async def _check_drift(run: LHRun) -> None:
    """Record whether the live project still equals the latest saved candidate."""
    latest = run.latest
    if latest is None or run.workspace is None:
        return
    try:
        run.project_drift = not await run.ws.project_matches(latest)
    except OSError:
        run.project_drift = True


async def deliver_partial(run: LHRun, p0: CodingOutcome, checks: PublicChecks) -> dict[str, Any]:
    """Improve the retained draft if possible, without opening P1 or acceptance."""
    adopt_checks(run, checks)
    if checks.reason == "public_review_time_admission":
        return await deliver(run, LoopOutcome(False, checks.reason, p0.candidate))
    if p0.candidate is not None and run.checks:
        if "partial_review_feedback" not in run.outcomes:
            await verify(run, p0.candidate, label="p0-partial")
        await improve_draft(run, p0, checks)
    await _check_drift(run)
    feedback = run.outcomes.get("partial_review_feedback") or {}
    summary = summary_text(run, "review_incomplete")
    if feedback.get("restore_conflict") or run.scene_unsaved or run.project_drift:
        summary = summary_text(run, "feedback_conflict")
    elif feedback.get("rounds") and run.latest is not None:
        summary = summary_text(run, "feedback_retained", stage=run.latest.name)
    return build_report(run, status="partial", summary=summary,
                        stop_reason="public_review_incomplete")


async def _retain_p0(run: LHRun, p1: CodingOutcome) -> LoopOutcome:
    """Keep a failed repair inspectable, restoring only its own verified parent."""
    draft = resume.coding_outcome(run, "p0")
    base = draft.candidate if draft else None
    failed = p1.candidate
    failure = run.last_coding_failure or {}
    if (base is None or failed is None or not base.commit or failed.parent_commit != base.commit
            or (run.outcomes.get("p0_handoff") or {}).get("candidate_commit") != base.commit
            or run.scene_unsaved or run.resume_drift or run.project_drift or run.external_changes):
        return LoopOutcome(False, "worker_scene_untrusted", run.latest)
    if failure.get("commit") != failed.commit or not failure.get("worker_stopped"):
        return LoopOutcome(False, "worker_stop_unconfirmed", run.latest)
    # An interrupted restore may have already returned the project to P0.
    if run.latest == failed:
        restored = await restore_candidate(run, base)
        if not restored.restored:
            return LoopOutcome(False, "worker_scene_drift", run.latest)
    elif run.latest != base or not await run.ws.project_matches(base):
        return LoopOutcome(False, "worker_scene_drift", run.latest)
    run.restore_handoff("p0_handoff")
    return LoopOutcome(False, f"repair_{p1.status}_retained_p0", base)


async def review(run: LHRun, p1: CodingOutcome) -> LoopOutcome:
    """The review loop, then the early coverage audit of an accepted candidate.

    After an interruption the loop starts again from the latest candidate; an
    interrupted audit is not repeated: the accepted candidate is delivered.
    """
    outcome = resume.loop_outcome(run)
    if (outcome is None and p1.status in ("failed", "timeout")
            and run.outcomes.get("recover_failed_p1") is False and not run.outcomes.get("p1_length_recovery")):
        outcome = await _retain_p0(run, p1)
        resume.store_loop_outcome(run, outcome)
    if outcome is None:
        start, outcome = resume.review_start(run, p1)
        if outcome is None:
            outcome = await review_loop(run, start)
        resume.store_loop_outcome(run, outcome)
    if not outcome.accepted or outcome.candidate is None or "audit" in run.outcomes:
        return outcome
    if resume.audit_interrupted(run):
        run.audit_status = await resume.recover_audit(run)
    elif audit_triggered(run):
        run.audit_status = await early_audit(run, run.latest or outcome.candidate)
    else:
        return outcome
    resume.mark_done(run, "audit", run.audit_status)
    return outcome


async def deliver(run: LHRun, outcome: CodingOutcome | LoopOutcome | None = None) -> dict[str, Any]:
    """Return the run result for the current state."""
    await _check_drift(run)
    if run.acceptance and run.acceptance.get("accepted"):
        candidate = run.acceptance.get("candidate")
        conflict = run.acceptance.get("restore_conflict")
        if conflict:
            # The run's own unaccepted changes may be in the project: do not report it as accepted.
            return build_report(run, status="partial", stop_reason="audit_restore_conflict",
                                summary=summary_text(run, "restore_conflict", candidate=candidate,
                                                     reason=restore_conflict_text(run, conflict)))
        key = _AUDIT_SUMMARY.get(run.audit_status or "", "accepted")
        if run.project_drift:
            key = "accepted_drift"
        return build_report(run, status="accepted", summary=summary_text(run, key, candidate=candidate),
                            stop_reason="accepted")
    latest = run.latest
    stage = latest.name if latest is not None else "s0"
    if isinstance(outcome, LoopOutcome):
        key = "not_accepted"
        if run.scene_unsaved or run.project_drift or outcome.stop_reason == "worker_stop_unconfirmed":
            key = "worker_uncertain"
        elif outcome.stop_reason in ("repair_failed_retained_p0", "repair_timeout_retained_p0"):
            key = "draft_restored"
        return build_report(run, status="partial",
                            summary=summary_text(run, key, stage=stage, reason=outcome.stop_reason),
                            stop_reason=outcome.stop_reason)
    if isinstance(outcome, CodingOutcome):
        stage, status = outcome.stage, outcome.status
    else:
        status = "completed"
    return build_report(run, status="partial", summary=summary_text(run, "partial", stage=stage, status=status),
                        stop_reason=run.stop_reason or "not_accepted")


async def deliver_failure(run: LHRun, exc: BaseException) -> dict[str, Any]:
    """Return a ``stopped`` result after an unexpected error (no rollback)."""
    logger.warning("[long_horizon] run %s stopped by an error", run.run_id, exc_info=exc)
    try:
        await save_failure_scene(run, "stop")
    except Exception:  # noqa: BLE001 - reported through scene_unsaved
        run.scene_unsaved = True
    kind = type(exc).__name__
    stop_reason = "token_budget_exhausted" if isinstance(exc, _BudgetExhausted) else "error"
    message = str(exc)[:600] or kind
    try:
        return build_report(
            run, status="stopped", summary=summary_text(run, "stopped"),
            stop_reason=stop_reason, error=f"{kind}: {message}",
        )
    except Exception:  # noqa: BLE001 - never mask the original failure with a reporting error
        logger.warning("[long_horizon] failure report incomplete", exc_info=True)
        return {"status": "stopped", "stop_reason": stop_reason, "error": f"{kind}: {message}",
                "artifacts_dir": str(run.ctx.artifacts_root)}


__all__ = [
    "LoopOutcome",
    "PublicChecks",
    "RECOVERABLE",
    "deliver_partial",
    "implement_p1",
    "may_implement",
    "public_checks",
    "review",
    "Understanding",
    "plan",
    "understand",
    "deliver",
    "deliver_failure",
    "early_report",
    "freeze",
    "implement_p0",
    "start",
]
