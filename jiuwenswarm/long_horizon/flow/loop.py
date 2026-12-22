# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Implementation and review loop: P1, reviews, rework, acceptance and audit.

A simplified port of the LH post-planning control (``run_repair`` → first
review → ``BenchDriver`` loop → final acceptance / open questions → early
acceptance audit → delivery), driven by in-memory state on :class:`LHRun`:

* every coding stage edits the live project and is saved as a candidate;
* the host runs the public checks on a scratch copy of each candidate;
* a Manager side call advises each Reviewer, which reviews a scratch copy;
* only an acceptance review with passing checks, a ``complete`` verdict and
  no open questions accepts a candidate;
* time admission, review fuses and the progress guard stop a loop that cannot
  finish or no longer progresses.

The deliberate simplifications are documented on each function.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from jiuwenswarm.long_horizon.errors import RECOVERABLE
from jiuwenswarm.long_horizon.flow import prompts as P
from jiuwenswarm.long_horizon.flow.governance import (
    MIN_TURN_SECONDS,
    TimeAdmission,
    acceptance_reserve,
    acceptance_scope,
    first_pass_budget,
    parse_check_decisions,
    parse_review_decision,
    review_gap_ids,
    review_input_key,
    time_admission,
)
from jiuwenswarm.long_horizon.flow.implement import (
    CodingOutcome, coding_budget_exhausted, run_coding_stage, save_failure_scene, truncation_source,
)
from jiuwenswarm.long_horizon.flow.preparation import validate_pair
from jiuwenswarm.long_horizon.flow.process_evidence import acceptance_blocker, reviewer_evidence
from jiuwenswarm.long_horizon.flow.protocol import parse_check_proposals, strip_protocol
from jiuwenswarm.long_horizon.flow.public_checks import verify
from jiuwenswarm.long_horizon.flow.run import LHRun, facade
from jiuwenswarm.long_horizon.host.checks import CheckSpec, Verification, checks_digest, run_checks
from jiuwenswarm.long_horizon.host.context import ROLE_TURN_SECONDS
from jiuwenswarm.long_horizon.host.scope import (
    POLICY_READ_ONLY,
    POLICY_REVIEW,
    ScopedSession,
    epoch_label,
    scoped_agent,
)
from jiuwenswarm.long_horizon.host.workspace import Candidate, RestoreOutcome, changed_paths

REVIEW_INTERVAL = 2
# LH early acceptance audit triggers.
AUDIT_MIN_REMAINING_RATIO = 0.40
AUDIT_MIN_REMAINING_SECONDS = 2700.0
AUDIT_MAX_STALLED_ROUNDS = 2
MAX_QUESTION_ROUNDS = 3
MAX_UNCHANGED_FAILURES = 2
PROCESS_STOPS = frozenset({"process_evidence_unverified", "process_constraint_violated"})


@dataclass
class ReviewRecord:
    """One Reviewer turn and what the controller extracted from it."""

    review_id: str
    candidate: str
    tree: str
    purpose: str
    text: str
    valid: bool
    verdict: str | None = None
    decision_source: str = ""
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    advice_status: str = ""
    decision_turn: int = 0
    decision_reason: str = ""


@dataclass
class LoopOutcome:
    """How the loop ended."""

    accepted: bool
    stop_reason: str
    candidate: Candidate | None


# ----------------------------------------------------------------------
# timing
# ----------------------------------------------------------------------

def _soft_remaining(run: LHRun) -> float:
    return run.windows.soft_remaining()


def reviewer_timeout(remaining: float) -> float:
    """LH ``reviewer_timeout_seconds``: half the remaining time within [600, 21600], minus a margin."""
    if remaining <= 0:
        return 0.0
    bounded = min(max(0.5 * remaining, 600.0), ROLE_TURN_SECONDS)
    return max(1.0, min(bounded, remaining - min(60.0, 0.5 * remaining)))


def worker_timeout(run: LHRun, *, first_pass: bool = False) -> float | None:
    """Protect both the first checks and fresh acceptance on a strict P1 turn."""
    if first_pass and run.ctx.config.require_complete_public_review:
        budget = first_pass_budget(run)
        now = time.time()
        available = budget.worker_deadline - now
        run.outcomes["p1_budget"] = {
            **asdict(budget), "handoff_at": now, "available_seconds": max(0.0, available),
            "past_target": now > budget.target_start, "admitted": available >= MIN_TURN_SECONDS,
        }
        if now > budget.target_start:
            run.note(f"P1 handoff after estimated target, {max(0.0, available):.1f}s available for implementation")
        return available if available >= MIN_TURN_SECONDS else None
    remaining = _soft_remaining(run)
    if remaining <= MIN_TURN_SECONDS:
        return None
    if run.ctx.config.protect_acceptance_reserve:
        with_reserve = remaining - _acceptance_reserve(run)
        return with_reserve if with_reserve >= MIN_TURN_SECONDS else None
    return remaining


def _side_timeout(run: LHRun, reserve: float = 0.0) -> float | None:
    remaining = _soft_remaining(run) - reserve
    if remaining <= MIN_TURN_SECONDS:
        return None
    return min(ROLE_TURN_SECONDS, remaining)


def _acceptance_reserve(run: LHRun) -> float:
    scope = acceptance_scope(run) if run.timings.full_acceptance else ""
    return acceptance_reserve(run.windows.total, run.timings, scope=scope)


def _time_admission(run: LHRun) -> TimeAdmission:
    return time_admission(run.windows.soft_deadline, run.windows.total, run.timings, scope=acceptance_scope(run))


# ----------------------------------------------------------------------
# context helpers
# ----------------------------------------------------------------------

def _check_rows(run: LHRun) -> list[dict]:
    return [{"name": check.name, "command": check.command, "requirement": check.requirement[:2000],
             "source": check.source, "disposition": check.disposition, "version": check.version}
            for check in run.checks]


def _verification_value(verification: Verification | None) -> dict | None:
    if verification is None:
        return None
    return {"candidate": verification.candidate, "status": verification.status,
            "results": [{"name": row.name, "status": row.status, "exit_code": row.exit_code,
                         "stdout_tail": row.stdout_tail[-3000:], "stderr_tail": row.stderr_tail[-3000:]}
                        for row in verification.results]}


def _observations(verification: Verification | None) -> list[dict]:
    if verification is None or verification.passed:
        return []
    return [{"check": row.name, "status": row.status, "exit_code": row.exit_code,
             "detail": (row.stderr_tail or row.stdout_tail)[-1500:]}
            for row in verification.results if row.status != "passed"]


def _handoff(run: LHRun) -> dict:
    evidence = {"assumptions": run.assumptions[-20:], "diagnostics": run.handoff_diagnostics[-20:]}
    if run.worker_output_missing:
        evidence["worker_output_missing"] = True
        evidence["checkpoint_summary"] = run.last_worker_text[:3000]
    return evidence


def _work_context(run: LHRun) -> str:
    """Review evidence beyond the verification block (PACT ``_review_context``)."""
    return json.dumps({
        "brief": run.brief or "",
        "open_questions": run.material_questions,
        "user_decisions": run.user_decisions,
        "checks": _check_rows(run),
        "handoff": _handoff(run),
    }, ensure_ascii=False)[:60000]


def _acceptance_input(run: LHRun, candidate: Candidate, verification: Verification | None) -> str:
    return json.dumps([candidate.tree, checks_digest(run.checks), verification.status if verification else None,
                       len(run.material_questions), len(run.user_decisions), acceptance_blocker(run, candidate)])


# ----------------------------------------------------------------------
# side calls
# ----------------------------------------------------------------------

async def _side_call(run: LHRun, *, stage: str, prompt: str, root: Any, policy: str, label: str,
                     phase: str, reserve: float = 0.0) -> str | None:
    """One bounded read-only/scratch side call that leaves ``reserve`` seconds; ``None`` without text."""
    timeout = _side_timeout(run, reserve)
    if timeout is None:
        return None
    try:
        result, _record = await scoped_agent(run.ctx, stage=stage, prompt=prompt, root=root, policy=policy,
                                             phase=phase, label=label, timeout=timeout)
    except TimeoutError:
        return None
    if result is None:
        return None
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


async def planner(run: LHRun, request: str) -> dict:
    """``[SUITE_PLANNER]`` on the live project (read-only); keeps the initial plan when invalid."""
    text = await _side_call(run, stage="planner", prompt=P.planner_prompt(run.contract, run.brief or "", request,
                                                                          run.language),
                            root=run.project_dir, policy=POLICY_READ_ONLY, label="Planner", phase="Implement",
                            reserve=_acceptance_reserve(run) if run.ctx.config.protect_acceptance_reserve else 0.0)
    if text:
        try:
            candidate = text.strip()
            if candidate.startswith("```"):
                import re

                candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", candidate)
            plan = validate_pair({"goal_contract": run.contract, "initial_plan": json.loads(candidate)})
            run.note("planner: replanned")
            return plan["initial_plan"]
        except (ValueError, TypeError, KeyError):
            run.note("planner: invalid plan; keeping the initial plan")
    return run.plan or {}


async def manager(run: LHRun, candidate: Candidate, render: Callable[[str], str], *,
                  reserve: float = 0.0) -> tuple[str, str]:
    """``[SUITE_MANAGER]`` advice on its own scratch copy; fixed text when unavailable.

    Args:
        run: The run.
        candidate: The candidate under review.
        render: Renders the Reviewer's prompt for a candidate copy path, so the
            Manager reads the paths of its own scratch copy.
        reserve: Seconds to keep for a later acceptance.
    """
    if _side_timeout(run, reserve) is None:
        return P.management_unavailable(run.language, "budget"), "budget_unavailable"
    scratch = await run.ws.scratch(candidate, "manager")
    try:
        text = await _side_call(run, stage="manager", prompt=P.manager_prompt(run.brief or "", render(str(scratch)),
                                                                              run.language),
                                root=scratch, policy=POLICY_REVIEW, label="Manager", phase="Review", reserve=reserve)
    finally:
        await run.ws.discard_scratch(scratch)
    if not text:
        return P.management_unavailable(run.language, "failed"), "degraded"
    return text[:12000], "available"


# ----------------------------------------------------------------------
# review
# ----------------------------------------------------------------------

async def review_candidate(run: LHRun, candidate: Candidate, verification: Verification | None, purpose: str, *,
                           first: bool = False, audit_prompt: str | None = None) -> ReviewRecord:
    """Manager advice, then one Reviewer session on a scratch copy of ``candidate``.

    Acceptance reviews end with a JSON verdict; a missing or contradictory
    verdict gets one format repair turn in the same session. A Reviewer that
    changed the live project invalidates its own review.
    """
    review_id = f"review-{len(run.reviews) + 1}"
    reserve = (_acceptance_reserve(run)
               if run.ctx.config.protect_acceptance_reserve and purpose != "acceptance" else 0.0)
    s0 = run.ws.s0
    changed = changed_paths(s0, candidate) if s0 is not None else {}
    scratch = await run.ws.scratch(candidate, review_id)
    s0_view = str(run.ws.s0_view())
    try:
        if audit_prompt is not None:
            prompt = audit_prompt.replace("{scratch}", str(scratch))
            advice_status = "not_used"
        else:
            context = (_work_context(run) if purpose == "acceptance"
                       else P.feedback_context(purpose, _observations(verification), run.language, first=first)
                       + "\n" + _work_context(run))

            def render(path: str) -> str:
                return P.reviewer_prompt(
                    purpose=purpose, scratch=path, s0_view=s0_view, changed=changed, contract=run.contract,
                    summary=strip_protocol(run.last_worker_text, 12000),
                    verification=verification.summary() if verification else "", context=context,
                    language=run.language,
                ) + reviewer_evidence(run, candidate)

            advice, advice_status = await manager(run, candidate, render, reserve=reserve)
            prompt = render(str(scratch)) + P.managed_reviewer_appendix(advice, run.user_decisions, str(scratch),
                                                                         run.language)
        timeout = reviewer_timeout(_soft_remaining(run) - reserve)
        text: str | None = None
        repair_text: str | None = None
        decision = None
        decision_turn = 0
        if timeout > 0:
            session = ScopedSession(run.ctx, stage="reviewer", root=scratch, policy=POLICY_REVIEW, phase="Review",
                                    label=f"Reviewer ({purpose})", trusted_dirs=(s0_view,))
            started = time.monotonic()
            try:
                reply = await session.send(prompt, timeout=timeout)
                text = reply if isinstance(reply, str) or reply is None else json.dumps(reply, ensure_ascii=False)
                if text and purpose == "acceptance":
                    decision = parse_review_decision(text)
                    decision_turn = 1
                    if decision.source == "missing":
                        repair_timeout = reviewer_timeout(_soft_remaining(run) - reserve)
                        if repair_timeout > 0:
                            repaired = await session.send(P.decision_repair_prompt(run.language),
                                                          timeout=repair_timeout)
                            if isinstance(repaired, str):
                                repair_text = repaired
                                fixed = parse_review_decision(repaired)
                                if fixed.source != "missing":
                                    decision, decision_turn = fixed, 2
            except TimeoutError:
                text = None
            finally:
                await session.aclose()
                if purpose == "acceptance" and text:
                    run.timings.reviewer.append(time.monotonic() - started)
    finally:
        await run.ws.discard_scratch(scratch)
    reasons: list[str] = []
    valid = bool(text)
    if not valid:
        reasons.append("reviewer_output_missing")
    latest = run.latest
    if latest is not None and not await run.ws.project_matches(latest):
        reasons.append("reviewer_mutation")
        run.external_changes.append({"during": review_id, "expected_candidate": latest.name})
        valid = False
    record = ReviewRecord(
        review_id=review_id, candidate=candidate.name, tree=candidate.tree, purpose=purpose, text=text or "",
        valid=valid, verdict=decision.verdict if decision else None,
        decision_source=decision.source if decision else "", reasons=reasons,
        gaps=review_gap_ids(text or ""), advice_status=advice_status, decision_turn=decision_turn,
        decision_reason=decision.reason if decision else "",
    )
    if purpose == "acceptance" and valid and decision is not None and decision.source == "missing":
        record.reasons.append("reviewer_protocol_error")
    run.reviews.append({key: value for key, value in asdict(record).items() if key != "text"})
    run.write_text(f"reviews/{review_id}-{purpose}.md", text or "")
    if repair_text is not None:
        run.write_text(f"reviews/{review_id}-{purpose}-decision-repair.md", repair_text)
    if valid and purpose not in ("acceptance", "audit"):
        apply_review_checks(run, record)
    if purpose != "acceptance":  # Acceptance checkpoints the decision and the whole operation together.
        run.checkpoint()
    return record


def apply_review_checks(run: LHRun, record: ReviewRecord) -> None:
    """Apply ``<pact-check-decisions>`` and register ``<pact-checks>`` from a valid feedback review."""
    decisions, diagnostics = parse_check_decisions(record.text)
    by_name = {check.name: index for index, check in enumerate(run.checks)}
    for decision in decisions:
        index = by_name.get(decision["name"])
        if index is None or run.checks[index].version != decision["version"]:
            diagnostics.append(f"Ignored decision for unknown or stale check {decision['name']!r}")
            continue
        current = run.checks[index]
        if current.source == "supplied":
            diagnostics.append(f"Ignored decision for supplied check {current.name!r}")
            continue
        run.checks[index] = CheckSpec(current.name, current.command, current.requirement, current.source,
                                      "admitted" if decision["action"] == "admit" else "suspended", current.version)
    # Decisions only apply to definitions that existed before this reply.
    register_proposals(run, record.text, source="role")
    run.handoff_diagnostics.extend(f"{record.review_id}: {item}" for item in diagnostics)


def register_proposals(run: LHRun, text: str, *, source: str) -> None:
    """Register ``<pact-checks>`` proposals (same name + new definition bumps the version)."""
    proposals, _reason, diagnostics = parse_check_proposals(text)
    for proposal in proposals:
        spec = CheckSpec(name=proposal["name"], command=proposal["command"], requirement=proposal["requirement"],
                         source=source, disposition="pending")
        existing = next((index for index, check in enumerate(run.checks) if check.name == spec.name), None)
        current = run.checks[existing] if existing is not None else None
        if current is not None and current.source == "supplied":
            diagnostics.append(f"Ignored proposal for supplied check {spec.name!r}")
            continue
        same = current is not None and current.fingerprint() == spec.fingerprint()
        # Only the host assigns versions. A proposed number is a precondition.
        expected = 1 if current is None else current.version + (0 if same else 1)
        if proposal.get("version", expected) != expected:
            diagnostics.append(f"Ignored proposal for {spec.name!r}: expected version {expected}")
        elif same:
            if "version" in proposal:
                diagnostics.append(f"Unchanged check {spec.name!r} at version {expected}")
        elif existing is None:
            run.checks.append(spec)
        else:
            run.checks[existing] = CheckSpec(spec.name, spec.command, spec.requirement, source, "pending", expected)
    run.handoff_diagnostics.extend(diagnostics)


# ----------------------------------------------------------------------
# acceptance
# ----------------------------------------------------------------------

async def acceptance_verification(run: LHRun, candidate: Candidate) -> Verification:
    """Re-run every active check for acceptance (a previous result is never reused)."""
    scratch = await run.ws.scratch(candidate, "acceptance-check")
    started = time.monotonic()
    try:
        verification = await run_checks(list(run.checks), cwd=scratch, candidate=candidate.name,
                                        candidate_commit=candidate.commit,
                                        candidate_tree=candidate.tree,
                                        deadline_unix=(
                                            run.windows.soft_deadline
                                            if run.ctx.config.protect_acceptance_reserve or "p1_budget" in run.outcomes
                                            else run.windows.hard_deadline
                                        ),
                                        leader=run.ctx.leader)
    finally:
        await run.ws.discard_scratch(scratch)
    run.timings.checks.append(time.monotonic() - started)
    run.verifications.append(verification)
    if verification.passed:
        run.passed_candidates.append(candidate.name)
    return verification


async def attempt_acceptance(run: LHRun, candidate: Candidate) -> tuple[bool, str, ReviewRecord | None]:
    """PACT ``accept_candidate``: fresh checks pass, a handoff exists, the verdict is complete, no open question."""
    if run.worker_output_missing or not candidate.commit or run.handoff_commit != candidate.commit:
        return False, "worker_output_missing", None
    scope = acceptance_scope(run)
    started = time.monotonic()
    try:
        accepted, reason, record = await _accept_with_handoff(run, candidate)
    finally:
        elapsed = time.monotonic() - started
        run.timings.acceptance.append(elapsed)
    if (accepted and record is not None and record.advice_status == "available"
            and time.time() <= run.windows.soft_deadline):
        run.timings.record_acceptance(scope, candidate.tree, elapsed)
    run.checkpoint()
    return accepted, reason, record


async def _accept_with_handoff(run: LHRun, candidate: Candidate) -> tuple[bool, str, ReviewRecord | None]:
    """Time the whole fresh verification and independent review as one unit."""
    verification = await acceptance_verification(run, candidate)
    if verification.status == "unavailable":
        return False, "verification_unavailable", None
    if not verification.passed:
        return False, f"verification_{verification.status}", None
    if not run.last_worker_text.strip():
        return False, "handoff_missing", None
    record = await review_candidate(run, candidate, verification, "acceptance")
    if not record.valid:
        return False, ",".join(record.reasons) or "reviewer_output_missing", record
    blocker = acceptance_blocker(run, candidate)
    if blocker:
        record.reasons.append(blocker)
        return False, blocker, record
    if record.verdict != "complete":
        return False, "reviewer_protocol_error" if "reviewer_protocol_error" in record.reasons else (
            f"verdict_{record.verdict or 'continue'}"), record
    if run.material_questions:
        record.reasons.append("unresolved_user_questions")
        return False, "unresolved_user_questions", record
    run.acceptance = {"accepted": True, "candidate": candidate.name, "tree": candidate.tree, "commit": candidate.commit,
                      "review_id": record.review_id, "verification": verification.status}
    run.save_accepted_handoff()
    return True, "accepted", record


# ----------------------------------------------------------------------
# open questions
# ----------------------------------------------------------------------

def _resolve_assumptions(run: LHRun, entries: list[tuple[dict, str, str]]) -> None:
    for assumption, answer, authority in entries:
        assumption["resolution"] = "resolved"
        run.user_decisions.append({"question": assumption.get("assumption"), "answer": answer,
                                   "authority": authority})


async def resolve_questions(run: LHRun) -> str:
    """Ask the user, else classify unanswered questions using read-only evidence.

    Returns:
        ``answered`` / ``assumed`` (decisions recorded, accept again) or
        ``implementation_gap`` (fix items appended to the brief, rework next),
        or ``needs_user_decision`` (no authority to resolve a material question).
    """
    questions = run.material_questions
    if not questions:
        return "answered"
    rows = [{"id": f"q{index}", "question": str(item.get("assumption") or "")[:4000],
             "basis": item.get("basis"), "requirement_ids": item.get("requirement_ids")}
            for index, item in enumerate(questions, start=1)]
    answer = await _ask_user(run, rows)
    if answer:
        _resolve_assumptions(run, [(item, answer, "user") for item in questions])
        run.note("open questions answered by the user")
        return "answered"
    evidence = {"handoff": _handoff(run), "verification": _verification_value(run.current_verification()),
                "brief": (run.brief or "")[:12000]}
    text = await _side_call(run, stage="question-resolution",
                            prompt=P.resolution_prompt(run.task, rows, evidence, run.language),
                            root=run.project_dir, policy=POLICY_READ_ONLY, label="Question resolution",
                            phase="Review", reserve=_acceptance_reserve(run))
    resolutions = _parse_resolutions(text, rows)
    if any(entry["kind"] == "user_decision" for entry in resolutions):
        run.note("a material question still needs a user decision")
        return "needs_user_decision"
    gaps = [entry for entry in resolutions if entry["kind"] == "implementation_gap"]
    if gaps:
        fixes = "\n".join(f"- {entry['resolution']}" for entry in gaps)
        run.brief = (run.brief or "") + "\n\n[UNATTENDED_IMPLEMENTATION_FIXES]\n" + fixes + "\n"
        run.note(f"open questions: {len(gaps)} implementation gaps go back to the worker")
        return "implementation_gap"
    entries = []
    for item, entry in zip(questions, resolutions):
        entries.append((item, entry["assumption"], "evidence"))
    _resolve_assumptions(run, entries)
    run.note("open questions resolved from evidence")
    return "assumed"


def _parse_resolutions(text: str | None, rows: list[dict]) -> list[dict]:
    """LH ``_normalize_question_resolutions``: unknown entries stay unresolved."""
    parsed: Any = None
    if text:
        candidate = text.strip()
        for value in (candidate, candidate[candidate.find("{"): candidate.rfind("}") + 1]):
            try:
                parsed = json.loads(value)
                break
            except (TypeError, ValueError):
                continue
    raw = parsed.get("resolutions") if isinstance(parsed, dict) else None
    by_id = {item["id"]: item for item in (raw if isinstance(raw, list) else [])
             if isinstance(item, dict) and isinstance(item.get("id"), str)}
    result = []
    for row in rows:
        item = by_id.get(row["id"], {})
        kind = item.get("kind")
        detail = item.get("assumption") or item.get("resolution")
        if kind not in ("evidence_resolved", "implementation_gap") or not isinstance(detail, str) or not detail.strip():
            result.append({"kind": "user_decision", "assumption": "", "resolution": ""})
            continue
        result.append({"kind": kind, "assumption": detail.strip()[:4000],
                       "resolution": str(item.get("resolution") or detail)[:4000]})
    return result


async def _ask_user(run: LHRun, rows: list[dict]) -> str | None:
    """Ask through ``human()``: the configured timeout, at most half the time beyond the acceptance reserve."""
    share = (_soft_remaining(run) - _acceptance_reserve(run)) / 2
    if share < MIN_TURN_SECONDS / 2:
        return None
    limit = min(run.ctx.config.human_question_timeout_seconds, share)
    try:
        async with asyncio.timeout(limit):
            answer = await facade().human(P.user_question_prompt(run.task, rows, run.language),
                                          label=epoch_label(run.ctx, "Long Horizon question"), phase="Review")
    except (TimeoutError, NotImplementedError, AttributeError):
        return None
    except Exception:  # noqa: BLE001 - the host may have no human channel
        run.note("user question unavailable; checking existing evidence")
        return None
    text = answer if isinstance(answer, str) else (json.dumps(answer, ensure_ascii=False) if answer else "")
    return text.strip() or None


# ----------------------------------------------------------------------
# loop
# ----------------------------------------------------------------------

async def implement_p1(run: LHRun, p0: CodingOutcome) -> CodingOutcome:
    """``[SUITE_P1_REPAIR]``: the planned pass on top of P0 (no Planner, like LH)."""
    listing = P.public_check_listing([
        {"id": check.name.removeprefix("suite-"), "command": check.command} for check in run.checks
        if check.source == "suite"
    ], run.language)
    prompt = P.p1_prompt(run.brief or "", listing, run.language)
    started = time.monotonic()
    outcome = await run_coding_stage(run, stage="p1", prompt=prompt, phase="Implement", label="P1 implementation",
                                     timeout=worker_timeout(run, first_pass=True), expected_base=p0.candidate)
    run.timings.worker.append(time.monotonic() - started)
    return outcome


async def _rework(run: LHRun, number: int, verification: Verification | None,
                  review: ReviewRecord | None) -> CodingOutcome:
    request = P.worker_prompt(
        contract=run.contract, user_decisions=run.user_decisions, brief=run.brief or "", checks=_check_rows(run),
        verification=_verification_value(verification),
        review=({"feedback": review.text[:20000], "reasons": review.reasons, "candidate": review.candidate}
                if review is not None and review.valid else None),
        observations=_observations(verification), handoff=_handoff(run), questions=run.material_questions,
        language=run.language,
    )
    plan = await planner(run, request)
    prompt = request + P.worker_plan_appendix(run.brief or "", plan, run.language)
    started = time.monotonic()
    outcome = await run_coding_stage(run, stage=f"r{number}", prompt=prompt, phase="Implement",
                                     label=f"Rework {number}", timeout=worker_timeout(run))
    run.timings.worker.append(time.monotonic() - started)
    if outcome.text:
        register_proposals(run, outcome.text, source="role")
    return outcome


def _review_purpose(run: LHRun, *, passed: bool, ready: bool, acceptance_input: str,
                    feedback_due: bool) -> str | None:
    """LH R4-R7: acceptance on a new ready+passing input, else feedback / diagnostic when due."""
    if ready and passed and acceptance_input != run.last_acceptance_input:
        return "acceptance"
    if feedback_due or (ready and run.last_ready_failure_input != acceptance_input):
        return "feedback" if passed else "diagnostic"
    return None


async def _reviewed(run: LHRun, candidate: Candidate, verification: Verification, purpose: str, *,
                    first: bool = False) -> tuple[str | None, ReviewRecord | None]:
    """Admit and run one review; returns ``(stop_reason, record)``; acceptance may finish the run."""
    admission = _time_admission(run)
    if purpose == "acceptance" and not admission.acceptance_allowed:
        return "review_time_admission", None
    if purpose != "acceptance" and not admission.worker_allowed:
        return "review_time_admission", None
    if purpose != "acceptance" and run.guard.diagnosis_paused:
        return None, None
    key = review_input_key(candidate.tree, checks_digest(run.checks), run.user_decisions)
    if purpose == "acceptance" and (
        run.ctx.config.process_evidence_enabled or (run.preparation or {}).get("obligations")
    ):
        key += ":" + (acceptance_blocker(run, candidate) or "verified")
    refusal = run.admissions.admit(purpose, key)
    if refusal is not None:
        return refusal, None
    if purpose == "acceptance":
        run.last_acceptance_input = _acceptance_input(run, candidate, verification)
        accepted, reason, record = await attempt_acceptance(run, candidate)
        if accepted:
            return "accepted", record
        if reason.startswith("verification_"):
            run.last_ready_failure_input = run.last_acceptance_input
        run.note(f"acceptance refused: {reason}")
        if reason in PROCESS_STOPS:
            return reason, record
        return None, record
    record = await review_candidate(run, candidate, verification, purpose, first=first)
    run.last_feedback_turn = run.worker_turns
    return None, record


async def _failure_stop(run: LHRun, candidate: Candidate) -> str | None:
    """Only a finished, checkpointed worker may hand its partial work to diagnosis."""
    failure = run.last_coding_failure
    if not failure or failure.get("commit") != candidate.commit:
        return "worker_failure_unknown"
    if not failure["worker_started"] or not failure["worker_stopped"]:
        return "worker_stop_unconfirmed"
    if failure["reason"] in ("admission_denied", "budget_exhausted", "cancelled", "aborted"):
        return failure["reason"]
    if run.scene_unsaved or run.pending_restore or run.resume_drift or run.external_changes:
        return "worker_scene_untrusted"
    if run.latest is not candidate or not await _project_is_latest(run):
        return "worker_scene_drift"
    if candidate.name == "p1" and (run.ws.s0 is None or candidate.tree == run.ws.s0.tree):
        if run.ws.s0 is None or failure.get("changed") is not False or not truncation_source(run):
            return "worker_no_candidate"
    if coding_budget_exhausted():
        return "token_budget_exhausted"
    return _loop_stop(run)


def _missing_policy(run: LHRun) -> tuple[str | None, bool]:
    """After verify, cap consecutive unchanged failures and skip empty rework reviews."""
    failure = run.last_coding_failure
    if not run.worker_output_missing or failure is None:
        return None, False
    if run.unchanged_worker_failures >= MAX_UNCHANGED_FAILURES:
        return "worker_failed_unchanged_limit", True
    return None, failure["stage"].startswith("r") and not failure["changed"]


async def review_loop(run: LHRun, p1: CodingOutcome) -> LoopOutcome:
    """First review, then rework/review rounds until acceptance or a stop condition."""
    record = run.begin_stage("review")
    candidate = p1.candidate or run.latest
    budget = run.outcomes.get("p1_budget") if p1.stage == "p1" else None
    if budget is not None and not budget["admitted"]:
        stop = "p1_time_admission"
    elif p1.candidate is None or candidate is None or p1.status not in ("completed", "failed", "timeout"):
        stop = f"worker_{p1.status}"
    elif p1.status != "completed" or run.last_coding_failure:
        stop = await _failure_stop(run, candidate)
    else:
        stop = None
    if stop:
        run.end_stage(record, "stopped", detail=stop)
        return LoopOutcome(False, stop, candidate)
    # The saved absolute cutoff survives a pause. A tighter host cap takes precedence.
    deadline = None
    if budget is not None:
        deadline = min(budget["checks_deadline"], run.windows.soft_deadline - _acceptance_reserve(run))
    verification = await verify(run, candidate, label=candidate.name, deadline_unix=deadline)
    if deadline is not None and (verification.status == "timeout" or time.time() > deadline):
        run.end_stage(record, "stopped", detail="p1_checks_timeout")
        return LoopOutcome(False, "p1_checks_timeout", candidate)
    stop, skip = _missing_policy(run)
    review = None
    if not skip:
        first_purpose = ("acceptance" if run.ready and not run.worker_output_missing and verification.passed
                         else "feedback" if verification.passed else "diagnostic")
        stop, review = await _reviewed(run, candidate, verification, first_purpose, first=True)
    number = stage_number(run, "r")
    while stop is None:
        stop = _loop_stop(run)
        if stop is not None:
            break
        if (not run.worker_output_missing and run.material_questions
                and review is not None and review.verdict == "complete"):
            resolution = await resolve_questions(run)
            if resolution == "needs_user_decision":
                stop = resolution
                break
            if resolution in ("answered", "assumed"):
                stop, review = await _reviewed(run, candidate, verification, "acceptance")
                continue
        admission = _time_admission(run)
        if not admission.worker_allowed:
            stop = "review_time_admission"
            break
        number += 1
        outcome = await _rework(run, number, verification, review)
        if outcome.status == "skipped" and run.ctx.config.protect_acceptance_reserve:
            stop = "review_time_admission"
            break
        if outcome.candidate is None or outcome.status not in ("completed", "failed", "timeout"):
            stop = f"worker_{outcome.status}"
            break
        candidate = outcome.candidate
        if outcome.status != "completed":
            stop = await _failure_stop(run, candidate)
            if stop:
                break
        previous = verification
        verification = await verify(run, candidate, label=candidate.name)
        if _checks_improved(previous, verification):
            # Measured progress (LH round window epoch): reopen fuses, clear the guard.
            run.admissions.progressed()
            run.guard.recover()
        stop, skip = _missing_policy(run)
        if skip:
            continue
        purpose = _review_purpose(
            run, passed=verification.passed, ready=outcome.ready,
            acceptance_input=_acceptance_input(run, candidate, verification),
            feedback_due=run.worker_output_missing or bool(_observations(verification)) or outcome.milestone
            or run.worker_turns - run.last_feedback_turn >= REVIEW_INTERVAL,
        )
        if purpose is None:
            continue
        stop, new_review = await _reviewed(run, candidate, verification, purpose)
        if new_review is not None:
            review = new_review
            advanced = run.guard.observe(
                purpose=purpose, gaps=new_review.gaps,
                failures=sum(1 for row in verification.results if row.status != "passed"), tree=candidate.tree)
            if advanced:
                run.admissions.progressed()
    if stop in ("review_time_admission", "review_fuse_reached", "review_limit_reached") and run.ready:
        if await _final_acceptance(run):
            stop = "accepted"
    if (stop not in ("accepted", "needs_user_decision") and stop not in PROCESS_STOPS and run.ready
            and run.material_questions and _latest_passed(run) and _acceptance_admitted(run)):
        # LH final acceptance: open questions the loop could not settle are asked
        # once, then acceptance is retried only after successful resolution.
        # Without time for that acceptance the questions stay open in the report.
        if await resolve_questions(run) in ("answered", "assumed") and await _final_acceptance(run):
            stop = "accepted"
    accepted = stop == "accepted"
    run.stop_reason = stop
    run.end_stage(record, "accepted" if accepted else "stopped", candidate=candidate.name, detail=stop or "")
    run.checkpoint()
    return LoopOutcome(accepted, stop or "stopped", candidate)


def _latest_passed(run: LHRun) -> bool:
    verification = run.current_verification()
    return run.latest is not None and verification is not None and verification.passed


def _acceptance_admitted(run: LHRun) -> bool:
    return _time_admission(run).acceptance_allowed


async def _final_acceptance(run: LHRun) -> bool:
    """One acceptance attempt on the latest passing candidate when the time admission allows it."""
    if not _latest_passed(run) or not _acceptance_admitted(run):
        return False
    accepted, _reason, _record = await attempt_acceptance(run, run.latest)
    return accepted


def _failures(verification: Verification | None) -> int | None:
    if verification is None or verification.status == "unavailable":
        return None
    return sum(1 for row in verification.results if row.status != "passed")


def _checks_improved(before: Verification | None, after: Verification | None) -> bool:
    """LH round progress: fewer failing checks, or failed -> passed."""
    old, new = _failures(before), _failures(after)
    if old is None or new is None:
        return False
    return new < old or (not before.passed and after.passed)


def _loop_stop(run: LHRun) -> str | None:
    """LH R1/R2: the soft deadline and the progress guard end the loop."""
    if _soft_remaining(run) <= 0:
        return "window_budget_exhausted"
    if run.guard.stop:
        return run.guard.stop
    return None


# ----------------------------------------------------------------------
# early acceptance audit
# ----------------------------------------------------------------------

def stage_number(run: LHRun, prefix: str) -> int:
    """Highest ``<prefix><n>`` candidate number saved so far (0 when none)."""
    pattern = re.compile(re.escape(prefix) + r"(\d+)")
    numbers = [int(match.group(1)) for match in map(pattern.fullmatch, run.ws.candidates) if match]
    return max(numbers, default=0)


async def restore_candidate(run: LHRun, candidate: Candidate) -> RestoreOutcome:
    """Restore the project to ``candidate``; saved as pending until it finished.

    The marker stays set when the restore is interrupted, so a resumed epoch
    can tell a finished, an unfinished and a disturbed restore apart.
    """
    run.pending_restore = candidate.name
    run.checkpoint()
    outcome = await run.ws.restore(candidate)
    run.pending_restore = None
    run.checkpoint()
    return outcome


async def _project_is_latest(run: LHRun) -> bool:
    latest = run.latest
    if latest is None:
        return True
    try:
        return await run.ws.project_matches(latest)
    except OSError:
        return False


def audit_triggered(run: LHRun) -> bool:
    """LH ``EarlyAuditPolicy``: enough time is left after acceptance."""
    remaining = run.windows.hard_remaining()
    return remaining > AUDIT_MIN_REMAINING_RATIO * run.windows.total and remaining >= AUDIT_MIN_REMAINING_SECONDS


async def early_audit(run: LHRun, accepted: Candidate) -> str:
    """Coverage audit of an accepted candidate; a gap fix must pass checks and a fresh acceptance.

    The project is returned to the accepted candidate when an unaccepted fix
    is left in it, unless that would cross a change made outside the run: a
    user edit noticed before a fix stops the audit instead of being absorbed
    into the fix and later rolled back.

    Returns:
        ``clean`` / ``replacement_accepted`` / ``fallback_retained`` (a fix
        was tried and not accepted) / ``audit_inconclusive`` (no usable audit,
        nothing changed) / ``audit_external_change`` / ``audit_error``.
    """
    from jiuwenswarm.long_horizon.flow.audit_report import parse_audit_report

    record = run.begin_stage("audit")
    fallback = accepted
    fallback_acceptance = dict(run.acceptance or {})
    status = "fallback_retained"
    fix_attempted = False
    in_fix = False
    drift = False
    try:
        stalled = 0
        last_gaps: frozenset[str] | None = None
        number = stage_number(run, "a")
        while _soft_remaining(run) > MIN_TURN_SECONDS:
            number += 1
            current = run.latest or accepted
            verification = run.current_verification()
            prompt = P.audit_prompt(run.task, run.brief or "", _check_rows(run),
                                    json.dumps(_verification_value(verification), ensure_ascii=False)[:8000],
                                    "{scratch}", run.language)
            review = await review_candidate(run, current, verification, "audit", audit_prompt=prompt)
            if not review.valid:
                break
            report = parse_audit_report(review.text)
            if report.clean:
                if current.commit == fallback.commit:
                    status = "clean"
                    break
                # A clean audit of a later (unaccepted) fix still needs its own acceptance.
                accepted_current, reason, _review = await attempt_acceptance(run, current)
                if accepted_current:
                    fallback, fallback_acceptance = current, dict(run.acceptance or {})
                    status = "replacement_accepted"
                else:
                    run.note(f"clean audit of an unaccepted fix, acceptance refused: {reason}")
                break
            gaps = list(report.gaps) or ["The auditor did not return a usable coverage report."]
            current_gaps = frozenset(gaps)
            stalled = 0 if last_gaps is not None and current_gaps < last_gaps else stalled + 1
            last_gaps = current_gaps
            if stalled >= AUDIT_MAX_STALLED_ROUNDS:
                run.note("audit repair stalled")
                break
            if _soft_remaining(run) <= MIN_TURN_SECONDS:
                break
            if not await run.ws.project_matches(current):
                run.external_changes.append({"before_stage": f"a{number}", "expected_candidate": current.name})
                run.note("project changed outside the run during the audit; the audit stops without a fix")
                status = "audit_external_change"
                break
            fix_attempted = True
            in_fix = True
            fix = await run_coding_stage(
                run, stage=f"a{number}", prompt=P.audit_fix_prompt(
                    run.task, gaps, run.brief or "", _check_rows(run),
                    json.dumps(_verification_value(verification), ensure_ascii=False)[:8000], run.language),
                phase="Review", label=f"Audit fix {number}", timeout=worker_timeout(run))
            in_fix = False
            if fix.status != "completed" or fix.candidate is None:
                failure = run.last_coding_failure or {}
                if failure.get("worker_started") and not failure.get("worker_stopped"):
                    run.scene_unsaved = True
                    run.note("audit worker shutdown unconfirmed; leaving the project untouched")
                break
            fixed = await verify(run, fix.candidate, label=fix.candidate.name)
            if not fixed.passed:
                break
            accepted_fix, reason, _review = await attempt_acceptance(run, fix.candidate)
            if accepted_fix:
                fallback = fix.candidate
                fallback_acceptance = dict(run.acceptance or {})
                status = "replacement_accepted"
                break
            run.note(f"audit fix not accepted: {reason}")
    except RECOVERABLE as exc:
        # Pause, stop and cancellation propagate; other failures keep the accepted candidate.
        run.note(f"audit stopped by an error: {type(exc).__name__}")
        status = "audit_error"
        if in_fix:
            # Only the fix worker edits the project: keep its partial scene as the run's own.
            await save_failure_scene(run, "audit")
        else:
            # Reviews and checks never edit the project, so any difference from the
            # latest candidate came from outside the run and must not be rolled back.
            drift = not await _project_is_latest(run)
            if drift:
                run.external_changes.append({"during": "audit", "expected_candidate": run.latest.name})
    run.acceptance = fallback_acceptance
    latest = run.latest
    if run.scene_unsaved:
        # Unknown project state: never restore over it, never report it as accepted.
        run.acceptance = {**fallback_acceptance, "restore_conflict": "unknown_state"}
    elif latest is not None and latest.commit != fallback.commit:
        if drift or status == "audit_external_change":
            run.acceptance = {**fallback_acceptance, "restore_conflict": "changed_outside_run"}
        else:
            outcome = await restore_candidate(run, fallback)
            if not outcome.restored:
                run.note(f"could not restore the accepted candidate: {outcome.reason}")
                run.acceptance = {**fallback_acceptance, "restore_conflict": "changed_outside_run"}
    if not run.acceptance.get("restore_conflict"):
        run.restore_accepted_handoff()
    if status == "fallback_retained" and not fix_attempted:
        status = "audit_inconclusive"
    run.end_stage(record, status, candidate=fallback.name)
    run.checkpoint()
    return status


__all__ = [
    "LoopOutcome",
    "ReviewRecord",
    "attempt_acceptance",
    "audit_triggered",
    "early_audit",
    "implement_p1",
    "resolve_questions",
    "restore_candidate",
    "review_candidate",
    "review_loop",
    "reviewer_timeout",
    "stage_number",
    "worker_timeout",
]
