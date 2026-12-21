# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-run flow state of the Long Horizon workflow.

:class:`LHRun` wraps the host context bound by the controller with the state
the stages share: the goal contract, the run workspace (S0, candidates,
scratch copies), worker handoffs, public checks and verifications, review and
acceptance records, and the time windows derived from the run deadline.

Everything here lives in the workflow's own task; records are written under
``<artifacts_root>/records`` so a run can be inspected after it ends, and
``records/state.json`` holds what a resumed epoch needs (see
:mod:`jiuwenswarm.long_horizon.flow.resume`).
"""

from __future__ import annotations

import copy
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.long_horizon.errors import LongHorizonHostError
from jiuwenswarm.long_horizon.flow.governance import ProgressGuard, ReviewAdmissions, Timings
from jiuwenswarm.long_horizon.flow.preparation import ORIGINAL_TASK_CRITERION, original_task_pair
from jiuwenswarm.long_horizon.host.checks import CheckSpec, Verification
from jiuwenswarm.long_horizon.host.context import LHRunContext, compute_deadline, parse_run_args, require_run
from jiuwenswarm.long_horizon.host.workspace import Candidate, RunWorkspace

logger = logging.getLogger(__name__)

# The original task is the single acceptance criterion until the clarified
# goal contract replaces it.
ORIGINAL_REQUIREMENT_ID = ORIGINAL_TASK_CRITERION
_UNBOUNDED_SECONDS = 365 * 24 * 3600.0
STATE_SCHEMA = "jiuwenswarm/long-horizon-state/v1"
STATE_FILE = "state.json"
_HANDOFF_FIELDS = ("last_worker_text", "handoff_commit", "worker_output_missing", "last_coding_failure",
                   "assumptions", "handoff_diagnostics", "ready", "milestone_ready")
# JSON-native LHRun fields saved as they are; typed fields are converted in
# :meth:`LHRun.state` / :meth:`LHRun.apply_state`.
_STATE_FIELDS = (
    "contract", "assumptions", "handoff_diagnostics", "external_changes", "reviews", "acceptance", "brief",
    "plan", "preparation", "planning_deadline", "clarification_delta", "public_review", "passed_candidates",
    "user_decisions", "last_acceptance_input", "last_ready_failure_input", "last_feedback_turn", "audit_status",
    "worker_turns", "last_worker_text", "ready", "milestone_ready", "stop_reason", "notes_log", "scene_unsaved",
    "project_drift", "outcomes", "pending_restore", "paused_seconds",
    "worker_output_missing", "handoff_commit", "unchanged_worker_failures", "last_coding_failure",
)


def facade() -> Any:
    """The SwarmFlow facade (``phase`` / ``log`` / ``agent`` ...)."""
    from openjiuwen.agent_teams.workflow.engine import facade as _facade

    return _facade


def log(message: str) -> None:
    """Emit a progress line to the Monitor (falls back to the module logger)."""
    try:
        facade().log(message)
    except Exception:  # noqa: BLE001 - outside a SwarmFlow run (tests)
        logger.info("[long_horizon] %s", message)


@dataclass
class StageRecord:
    """One executed stage of the run."""

    name: str
    status: str
    started_at: float
    ended_at: float = 0.0
    candidate: str | None = None
    detail: str = ""


@dataclass
class TimeWindows:
    """Wall-clock windows of a run (LH ``H`` / ``F`` / ``S``).

    Attributes:
        started_at: When the run was bound.
        hard_deadline: ``H``: nothing may run past it.
        finish_reserve: ``F = min(T/2, max(120, 0.05 T))``.
        soft_deadline: ``S = H - F``: no new model call is admitted after it.
    """

    started_at: float
    hard_deadline: float
    finish_reserve: float
    soft_deadline: float

    @classmethod
    def for_run(cls, started_at: float, deadline: float | None) -> "TimeWindows":
        hard = deadline if deadline is not None else started_at + _UNBOUNDED_SECONDS
        total = max(1.0, hard - started_at)
        reserve = min(total / 2.0, max(120.0, 0.05 * total))
        return cls(started_at=started_at, hard_deadline=hard, finish_reserve=reserve, soft_deadline=hard - reserve)

    @property
    def total(self) -> float:
        """``T``: the run's whole budget in seconds."""
        return self.hard_deadline - self.started_at

    def soft_remaining(self, now: float | None = None) -> float:
        """Seconds left before the soft deadline (never negative)."""
        return max(0.0, self.soft_deadline - (time.time() if now is None else now))

    def hard_remaining(self, now: float | None = None) -> float:
        """Seconds left before the hard deadline (never negative)."""
        return max(0.0, self.hard_deadline - (time.time() if now is None else now))


@dataclass
class LHRun:
    """Flow state shared by every stage of one LH run."""

    ctx: LHRunContext
    task: str
    notes: str
    windows: TimeWindows
    workspace: RunWorkspace | None
    records_dir: Path
    contract: dict = field(default_factory=dict)
    stages: list[StageRecord] = field(default_factory=list)
    assumptions: list[dict] = field(default_factory=list)
    handoff_diagnostics: list[str] = field(default_factory=list)
    external_changes: list[dict] = field(default_factory=list)
    checks: list[CheckSpec] = field(default_factory=list)
    verifications: list[Verification] = field(default_factory=list)
    reviews: list[dict] = field(default_factory=list)
    acceptance: dict | None = None
    brief: str | None = None
    plan: dict | None = None
    preparation: dict | None = None
    planning_deadline: float | None = None
    clarification_delta: str = ""
    public_review: dict | None = None
    passed_candidates: list[str] = field(default_factory=list)
    user_decisions: list[dict] = field(default_factory=list)
    timings: Timings = field(default_factory=Timings)
    admissions: ReviewAdmissions = field(default_factory=ReviewAdmissions)
    guard: ProgressGuard = field(default_factory=ProgressGuard)
    last_acceptance_input: str | None = None
    last_ready_failure_input: str | None = None
    last_feedback_turn: int = 0
    audit_status: str | None = None
    worker_turns: int = 0
    last_worker_text: str = ""
    worker_output_missing: bool = False
    handoff_commit: str = ""
    unchanged_worker_failures: int = 0
    last_coding_failure: dict[str, Any] | None = None
    ready: bool = False
    milestone_ready: bool = False
    stop_reason: str | None = None
    notes_log: list[str] = field(default_factory=list)
    scene_unsaved: bool = False
    project_drift: bool = False
    # Stage outcomes a resumed epoch reuses instead of running the stage again.
    outcomes: dict[str, Any] = field(default_factory=dict)
    # Candidate a restore was moving the project to (set until it finished).
    pending_restore: str | None = None
    paused_seconds: float = 0.0
    # Per epoch (not saved): why a resume could not continue, and whether the
    # project changed while the run was paused.
    resume_error: str | None = None
    resume_drift: bool = False

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    @classmethod
    def from_context(cls, ctx: LHRunContext) -> "LHRun":
        """Build the flow state for the bound host context."""
        workspace = RunWorkspace(ctx.project_dir, ctx.artifacts_root) if ctx.project_dir is not None else None
        run = cls(
            ctx=ctx,
            task=ctx.args.task,
            notes=ctx.args.notes,
            windows=TimeWindows.for_run(ctx.bound_at, ctx.deadline_unix),
            workspace=workspace,
            records_dir=ctx.artifacts_root / "records",
        )
        if run.task.strip():
            pair = original_task_pair(run.task, run.language)
            run.contract, run.plan = pair["goal_contract"], pair["initial_plan"]
        return run

    # ------------------------------------------------------------------
    # identity and availability
    # ------------------------------------------------------------------

    @property
    def run_id(self) -> str:
        """SwarmFlow run id."""
        return self.ctx.run_id

    @property
    def language(self) -> str:
        """Harness language (``cn`` / ``en``) of the run's model-visible copy."""
        return self.ctx.language if self.ctx.language in ("cn", "en") else "en"

    @property
    def project_dir(self) -> Path:
        """The user's project (only valid for an available run)."""
        if self.ctx.project_dir is None:
            raise LongHorizonHostError("run has no project directory", code="no_project_dir")
        return self.ctx.project_dir

    @property
    def ws(self) -> RunWorkspace:
        """The run workspace (only valid for an available run)."""
        if self.workspace is None:
            raise LongHorizonHostError("run has no workspace", code="no_project_dir")
        return self.workspace

    @property
    def requirement_ids(self) -> list[str]:
        """IDs of the current goal contract's acceptance criteria."""
        rows = self.contract.get("acceptance_criteria") or []
        return [str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id")]

    @property
    def is_resume(self) -> bool:
        """Whether SwarmFlow re-entered an earlier run."""
        return self.ctx.is_resume

    def unavailable_reason(self) -> str | None:
        """Why the run cannot start, or ``None``."""
        if self.ctx.unavailable_reason:
            return self.ctx.unavailable_reason
        if self.ctx.project_dir is None:
            return "Long Horizon Coding needs a Team Code session bound to a project directory"
        if not self.task.strip():
            return "the workflow args carry no task; pass the user's request as args.task"
        return None

    # ------------------------------------------------------------------
    # state helpers
    # ------------------------------------------------------------------

    @property
    def latest(self) -> Candidate | None:
        """The latest saved candidate (S0 before any coding stage)."""
        return self.workspace.latest if self.workspace is not None else None

    @property
    def material_questions(self) -> list[dict]:
        """Unresolved material assumptions (open questions for the user)."""
        return [item for item in self.assumptions if item.get("material") and item.get("resolution") == "unresolved"]

    def begin_stage(self, name: str) -> StageRecord:
        """Start recording a stage (saved at once, so a resume knows what was running)."""
        record = StageRecord(name=name, status="running", started_at=time.time())
        self.stages.append(record)
        self.checkpoint()
        return record

    @staticmethod
    def end_stage(record: StageRecord, status: str, *, candidate: str | None = None, detail: str = "") -> None:
        """Finish a stage record."""
        record.status = status
        record.ended_at = time.time()
        record.candidate = candidate
        record.detail = detail

    def save_handoff(self, slot: str) -> None:
        """Bind a summary and questions to a recoverable candidate, including drafts without a handoff."""
        self.outcomes[slot] = {
            "candidate_commit": self.latest.commit if self.latest else "",
            **{key: copy.deepcopy(getattr(self, key)) for key in _HANDOFF_FIELDS},
        }

    def save_accepted_handoff(self) -> None:
        """Keep the accepted candidate's own handoff across a failed or interrupted audit."""
        self.save_handoff("accepted_handoff")

    def restore_accepted_handoff(self) -> None:
        """Restore the delivery summary and open questions only after a successful rollback."""
        self.restore_handoff("accepted_handoff")

    def restore_handoff(self, slot: str) -> None:
        """Restore only the last selected candidate's own metadata."""
        saved = self.outcomes.get(slot)
        if not saved or self.latest is None:
            return
        if self.latest.commit != saved.get("candidate_commit", saved.get("handoff_commit")):
            return
        for key in _HANDOFF_FIELDS:
            setattr(self, key, copy.deepcopy(saved[key]))

    def record_handoff(self, text: str, *, stage: str) -> None:
        """Merge a worker handoff's assumptions into the run (dedup by text)."""
        from jiuwenswarm.long_horizon.flow.protocol import parse_handoff

        parsed = parse_handoff(text, self.requirement_ids)
        known = {(item.get("assumption"), bool(item.get("material"))) for item in self.assumptions}
        for item in parsed.get("assumptions") or []:
            key = (item.get("assumption"), bool(item.get("material")))
            if key in known:
                continue
            known.add(key)
            self.assumptions.append({**item, "stage": stage})
        for diagnostic in parsed.get("diagnostics") or []:
            self.handoff_diagnostics.append(f"{stage}: {diagnostic}")

    def current_verification(self) -> Verification | None:
        """The verification bound to the latest candidate and checks, if any."""
        from jiuwenswarm.long_horizon.host.checks import checks_digest

        latest = self.latest
        if latest is None:
            return None
        digest = checks_digest(self.checks)
        for verification in reversed(self.verifications):
            if verification.bound_to(latest.tree, digest, commit=latest.commit):
                return verification
        return None

    # ------------------------------------------------------------------
    # records
    # ------------------------------------------------------------------

    def write_text(self, name: str, text: str) -> Path | None:
        """Write a text record under ``records/`` (best effort)."""
        path = self.records_dir / name
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError:
            logger.warning("[long_horizon] record %s not written", path, exc_info=True)
            return None
        return path

    def write_json(self, name: str, payload: Any) -> Path | None:
        """Write a JSON record under ``records/`` (best effort)."""
        return self.write_text(name, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True,
                                                default=str) + "\n")

    def snapshot(self) -> dict:
        """JSON-ready run state for ``records/run.json``."""
        latest = self.latest
        return {
            "run_id": self.run_id,
            "task": self.task,
            "contract": self.contract,
            "plan": self.plan,
            "windows": asdict(self.windows),
            "stages": [asdict(stage) for stage in self.stages],
            "latest_candidate": None if latest is None else {
                "name": latest.name, "tree": latest.tree, "commit": latest.commit,
            },
            "worker_output_missing": self.worker_output_missing,
            "unchanged_worker_failures": self.unchanged_worker_failures,
            "last_coding_failure": self.last_coding_failure,
            "assumptions": self.assumptions,
            "handoff_diagnostics": self.handoff_diagnostics,
            "external_changes": self.external_changes,
            "checks": [asdict(check) for check in self.checks],
            "verifications": [_compact(verification) for verification in self.verifications],
            "reviews": self.reviews,
            "public_review": self.public_review,
            "passed_candidates": self.passed_candidates,
            "user_decisions": self.user_decisions,
            "acceptance": self.acceptance,
            "worker_turns": self.worker_turns,
            "stop_reason": self.stop_reason,
            "notes": self.notes_log,
        }

    def checkpoint(self) -> bool:
        """Persist ``records/run.json`` (for people) and ``records/state.json`` (for a resume)."""
        self.write_json("run.json", self.snapshot())
        return self.write_state()

    def state(self) -> dict[str, Any]:
        """Everything a resumed epoch of this run needs, JSON-ready."""
        value: dict[str, Any] = {name: getattr(self, name) for name in _STATE_FIELDS}
        value.update({
            "schema": STATE_SCHEMA,
            "run_id": self.run_id,
            "task": self.task,
            "language": self.language,
            "epoch": self.ctx.epoch,
            "saved_at": time.time(),
            "deadline_unix": self.ctx.deadline_unix,
            "windows": asdict(self.windows),
            "workspace": self.workspace.manifest() if self.workspace is not None else None,
            "stages": [asdict(stage) for stage in self.stages],
            "checks": [asdict(check) for check in self.checks],
            "verifications": [_compact(verification) for verification in self.verifications],
            "timings": asdict(self.timings),
            "admissions": self.admissions.to_dict(),
            "guard": self.guard.to_dict(),
        })
        return value

    def apply_state(self, state: Mapping[str, Any]) -> None:
        """Restore the flow state an earlier epoch saved (the workspace is reloaded separately).

        Raises:
            KeyError, TypeError, ValueError: The state is malformed.
        """
        for name in _STATE_FIELDS:
            if name in state:
                setattr(self, name, state[name])
        self.windows = TimeWindows(**state["windows"])
        self.stages = [StageRecord(**row) for row in state.get("stages") or []]
        self.checks = [CheckSpec(**row) for row in state.get("checks") or []]
        self.verifications = [Verification.from_dict(row) for row in state.get("verifications") or []]
        self.timings = Timings.from_dict(state.get("timings") or {})
        self.admissions = ReviewAdmissions.from_dict(state.get("admissions") or {})
        self.guard = ProgressGuard.from_dict(state.get("guard") or {})
        if not isinstance(self.outcomes, dict):
            raise TypeError("saved stage outcomes must be an object")
        if state.get("language") in ("cn", "en"):
            self.ctx.language = state["language"]

    def write_state(self) -> bool:
        """Atomically replace ``records/state.json`` (best effort, logged)."""
        path = self.records_dir / STATE_FILE
        temporary = path.with_name(f".{STATE_FILE}.{os.getpid()}.tmp")
        try:
            payload = json.dumps(self.state(), ensure_ascii=False, sort_keys=True, default=str)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(payload, encoding="utf-8")
            os.replace(temporary, path)
            return True
        except (OSError, TypeError, ValueError):
            logger.warning("[long_horizon] resume state not written for %s", self.run_id, exc_info=True)
            return False

    def note(self, message: str) -> None:
        """Log a control decision to the Monitor and keep it in the record."""
        self.notes_log.append(message)
        log(message)


_RECORDED_TAIL_CHARS = 3000


def _compact(verification: Verification) -> dict[str, Any]:
    """A verification for the records, with output tails cut to what prompts use."""
    value = verification.to_dict()
    for row in value["results"]:
        row["stdout_tail"] = row["stdout_tail"][-_RECORDED_TAIL_CHARS:]
        row["stderr_tail"] = row["stderr_tail"][-_RECORDED_TAIL_CHARS:]
    return value


def start_run(args: Any = None) -> LHRun:
    """Return the flow state of the LH run bound to the current task.

    Args:
        args: The ``args`` the engine passed to ``run``. A cold-start relaunch
            (``resume_id`` + ``script_path``, no ``args``) registers without
            them; the engine then recovers them from its journal, so they are
            used when the registration carried no task.
    """
    ctx = require_run()
    if not ctx.args.task.strip() and args is not None:
        recovered = parse_run_args(args)
        if recovered.task.strip():
            ctx.args = recovered
            ctx.deadline_unix = compute_deadline(recovered, ctx.config, now=ctx.bound_at)
    return LHRun.from_context(ctx)


__all__ = [
    "LHRun",
    "ORIGINAL_REQUIREMENT_ID",
    "StageRecord",
    "TimeWindows",
    "facade",
    "log",
    "start_run",
]
