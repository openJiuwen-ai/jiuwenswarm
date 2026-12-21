# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-run host context for the Long Horizon workflow.

The context is created by :class:`~.controller.LongHorizonAwareController`
when SwarmFlow registers a run whose script is the published LH workflow, and
bound to a ``ContextVar`` in the run's own task. The workflow script and every
``agent()`` call it makes run in that task (or in child tasks created later),
so they see the context; unrelated runs and team members never do.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, TypeVar

from jiuwenswarm.long_horizon.errors import LongHorizonHostError
from jiuwenswarm.long_horizon.host.observations import HostObservation

T = TypeVar("T")

RESUME_RELAUNCH_KINDS = frozenset({"resume", "relaunch"})
_DEFAULT_TIME_BUDGET_MINUTES = 120.0
_DEFAULT_HUMAN_TIMEOUT_SECONDS = 600.0
# The legacy suite limits each role call independently of its purpose deadline.
ROLE_TURN_SECONDS = 6 * 60 * 60.0


@dataclass(frozen=True)
class LongHorizonConfig:
    """Resolved ``long_horizon`` configuration section.

    Attributes:
        enabled: Whether the stage-scope rail and host binding are active.
        default_time_budget_minutes: Wall-clock cap. A request may shorten it.
        human_question_timeout_seconds: How long a blocking clarification
            question waits for a reply before checking the available evidence.
        memgraph: Memory recall command settings (``command``, ``receipt``).
        require_complete_public_review: LH all-or-nothing rule: without a
            reviewed public check for every criterion, P1 does not start.
        process_evidence_enabled: Route process constraints to host evidence.
        partial_review_feedback: Let the author improve a retained draft using reviewed checks only.
        protect_acceptance_reserve: Reserve time for a fresh acceptance review.
        retry_unchanged_draft: Allow one more turn inside the original P0 window.
        recover_failed_p1: Experimentally continue from a failed, sealed P1.
        coding_round_timeout_seconds: Optional tighter limit on a native coding round.
        coding_max_tokens: Optional output cap for the coding-only experiment.
        coding_reasoning_level: Alternative coding-only reasoning experiment.
    """

    enabled: bool = True
    default_time_budget_minutes: float | None = _DEFAULT_TIME_BUDGET_MINUTES
    human_question_timeout_seconds: float = _DEFAULT_HUMAN_TIMEOUT_SECONDS
    memgraph: Mapping[str, Any] = field(default_factory=dict)
    require_complete_public_review: bool = True
    process_evidence_enabled: bool = False
    protect_acceptance_reserve: bool = False
    coding_round_timeout_seconds: float | None = None
    coding_max_tokens: int | None = None
    coding_reasoning_level: str | None = None
    partial_review_feedback: bool = True
    retry_unchanged_draft: bool = False
    recover_failed_p1: bool = False

    @classmethod
    def from_mapping(cls, config: Mapping[str, Any] | None) -> "LongHorizonConfig":
        """Build from the full resolved config mapping (or ``None``)."""
        section = config.get("long_horizon") if isinstance(config, Mapping) else None
        if not isinstance(section, Mapping):
            return cls()
        budget = section.get("default_time_budget_minutes", _DEFAULT_TIME_BUDGET_MINUTES)
        if budget is not None and not _positive_number(budget):
            budget = _DEFAULT_TIME_BUDGET_MINUTES
        human_timeout = section.get("human_question_timeout_seconds", _DEFAULT_HUMAN_TIMEOUT_SECONDS)
        if not _positive_number(human_timeout):
            human_timeout = _DEFAULT_HUMAN_TIMEOUT_SECONDS
        memgraph = section.get("memgraph")
        round_timeout = section.get("coding_round_timeout_seconds")
        return cls(
            enabled=section.get("enabled", True) is not False,
            default_time_budget_minutes=None if budget is None else float(budget),
            human_question_timeout_seconds=float(human_timeout),
            memgraph=dict(memgraph) if isinstance(memgraph, Mapping) else {},
            require_complete_public_review=section.get("require_complete_public_review", True) is not False,
            process_evidence_enabled=section.get("process_evidence_enabled") is True,
            partial_review_feedback=section.get("partial_review_feedback", True) is not False,
            protect_acceptance_reserve=section.get("protect_acceptance_reserve") is True,
            retry_unchanged_draft=section.get("retry_unchanged_draft") is True,
            recover_failed_p1=section.get("recover_failed_p1") is True,
            coding_round_timeout_seconds=float(round_timeout) if _positive_number(round_timeout) else None,
            coding_max_tokens=section.get("coding_max_tokens"),
            coding_reasoning_level=section.get("coding_reasoning_level"),
        )


def _positive_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 < value <= sys.float_info.max / 60.0
        and math.isfinite(value)
    )


@dataclass(frozen=True)
class RunArgs:
    """Parsed ``swarmflow(args=...)`` input of the LH workflow.

    Attributes:
        task: The user's original request (the Leader passes it verbatim).
        time_budget_minutes: Optional wall-clock budget given by the user.
        notes: Optional Leader context; treated as unverified hints.
        raw: The original ``args`` value.
    """

    task: str
    time_budget_minutes: float | None = None
    notes: str = ""
    raw: Any = None


def parse_run_args(raw: Any) -> RunArgs:
    """Parse the workflow ``args`` (a JSON string, a mapping or plain text).

    Args:
        raw: The value SwarmFlow passes to ``run(args)``.

    Returns:
        The parsed arguments. Plain text becomes the task itself.
    """
    payload: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except ValueError:
                payload = text
        else:
            payload = text
    if isinstance(payload, Mapping):
        task = payload.get("task")
        budget = payload.get("time_budget_minutes")
        notes = payload.get("notes")
        return RunArgs(
            task=task.strip() if isinstance(task, str) else "",
            time_budget_minutes=float(budget) if _positive_number(budget) else None,
            notes=notes.strip() if isinstance(notes, str) else "",
            raw=raw,
        )
    if isinstance(payload, str):
        return RunArgs(task=payload, raw=raw)
    return RunArgs(task="", raw=raw)


@dataclass
class LHRunContext:
    """Host facts and per-run state of one LH workflow run.

    Attributes:
        run_id: SwarmFlow run id.
        session_id: Team session id.
        script_path: Script the run executes.
        project_dir: User project the run modifies (``None`` for projectless
            teams, which LH does not support).
        team_ws_root: Team shared workspace root.
        artifacts_root: ``<team_ws_root>/long-horizon/<run_id>``; S0, scratch
            copies and run records live here.
        args: Parsed workflow arguments.
        relaunch_kind: SwarmFlow relaunch marker (``resume`` / ``relaunch``)
            when this registration re-enters an earlier run.
        leader: The Leader ``NativeHarness`` hosting the run.
        build_context: The Leader's ``SwarmBuildContext``.
        config: Resolved ``long_horizon`` configuration.
        bound_at: Wall-clock time the context was bound.
        deadline_unix: Wall-clock deadline, or ``None`` when unbounded.
        lock_held: Whether this run holds the project lock.
        unavailable_reason: Why the run cannot proceed (set instead of
            raising inside SwarmFlow's synchronous registration callback).
        language: Harness language (``cn`` / ``en``) of the model-visible
            copy, fixed when the run is bound.
        epoch: 1 for the first registration of the run, then one more for
            every resumed registration (keeps call ids and SwarmFlow labels
            of a resumed epoch distinct).
        waiting_for_previous: An earlier registration of the same run was
            still bound when this one registered; the project lock is taken
            through ``take_over`` once it is gone.
        host_observation: Optional evidence attached by the host for this run only.
        workflow_sha256: Digest attested at registration, never taken from the tool arguments.
        take_over: Tries to take the project lock for a waiting registration.
    """

    run_id: str
    session_id: str
    script_path: str
    project_dir: Path | None
    team_ws_root: Path | None
    artifacts_root: Path
    args: RunArgs
    relaunch_kind: str | None
    leader: Any
    build_context: Any
    config: LongHorizonConfig
    bound_at: float
    deadline_unix: float | None
    lock_held: bool = False
    unavailable_reason: str | None = None
    language: str = "en"
    epoch: int = 1
    waiting_for_previous: bool = False
    host_observation: HostObservation | None = field(default=None, kw_only=True)
    workflow_sha256: str | None = field(default=None, kw_only=True)
    take_over: Callable[[], bool] | None = field(default=None, repr=False)
    _memo: dict[str, Any] = field(default_factory=dict, repr=False)
    _counters: dict[str, int] = field(default_factory=dict, repr=False)

    @property
    def is_resume(self) -> bool:
        """Whether SwarmFlow re-entered an earlier run (resume or relaunch)."""
        return self.relaunch_kind in RESUME_RELAUNCH_KINDS

    def remaining_seconds(self, now: float | None = None) -> float | None:
        """Seconds left before the deadline (``None`` when unbounded)."""
        if self.deadline_unix is None:
            return None
        return max(0.0, self.deadline_unix - (time.time() if now is None else now))

    def next_call_id(self, stage: str) -> str:
        """Return a run-unique, deterministic call id for ``stage``."""
        number = self._counters.get(stage, 0) + 1
        self._counters[stage] = number
        return f"{stage}-{number}" if self.epoch <= 1 else f"{stage}-e{self.epoch}-{number}"

    def remember(self, key: str, value: Any) -> None:
        """Seed :meth:`once` with a result an earlier epoch of the run computed."""
        self._memo.setdefault(key, value)

    async def once(self, key: str, compute: Callable[[], Awaitable[T]]) -> T:
        """Run a host operation at most once per run for ``key``.

        Only wrap host-side operations that do not call SwarmFlow primitives;
        the key must bind every input that changes the result.
        """
        if key in self._memo:
            return self._memo[key]
        value = await compute()
        self._memo[key] = value
        return value

    def require_available(self) -> None:
        """Raise when the run cannot proceed (no project, lock conflict ...)."""
        if self.unavailable_reason is not None:
            raise LongHorizonHostError(self.unavailable_reason, code="run_unavailable")
        if self.project_dir is None:
            raise LongHorizonHostError(
                "Long Horizon Coding needs a Team Code session bound to a project directory",
                code="no_project_dir",
            )


def resolve_run_language(build_context: Any) -> str:
    """Harness ``cn`` / ``en`` for the run's model-visible copy.

    Follows the turn / session language lock when a runtime language provider
    is registered, otherwise the Leader build context language.
    """
    try:
        from jiuwenswarm.common.i18n import translate

        if translate._runtime_language_provider is not None:  # noqa: SLF001 - read-only probe
            return translate.resolved_runtime_language()
        mapped = translate.to_runtime_language(getattr(build_context, "language", None))
    except Exception:  # noqa: BLE001 - language never blocks a run
        return "en"
    return mapped or "en"


def resolve_artifacts_root(team_ws_root: Path | None, run_id: str) -> Path:
    """Return where the run keeps S0, scratch copies and records."""
    base = team_ws_root if team_ws_root is not None else Path(tempfile.gettempdir()) / "jiuwenswarm"
    return base / "long-horizon" / _safe_segment(run_id)


def _safe_segment(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in value).strip(".-")
    return cleaned or "run"


def compute_deadline(args: RunArgs, config: LongHorizonConfig, *, now: float) -> float | None:
    """Return the wall-clock deadline of a fresh run."""
    cap = config.default_time_budget_minutes
    if cap is not None and not _positive_number(cap):
        cap = _DEFAULT_TIME_BUDGET_MINUTES
    budgets = [value for value in (cap, args.time_budget_minutes) if _positive_number(value)]
    return now + min(budgets) * 60.0 if budgets else None


_CURRENT_RUN: ContextVar[LHRunContext | None] = ContextVar("long_horizon_run", default=None)


def bind_run(context: LHRunContext) -> Token:
    """Bind ``context`` in the current task context; returns the reset token."""
    return _CURRENT_RUN.set(context)


def reset_run(token: Token) -> None:
    """Undo :func:`bind_run` (ignored when called from another context)."""
    try:
        _CURRENT_RUN.reset(token)
    except ValueError:
        # The token belongs to another Context (e.g. deregister from a
        # different task); the binding dies with its task anyway.
        pass


def current_run() -> LHRunContext | None:
    """Return the LH run bound to the current task, if any."""
    return _CURRENT_RUN.get()


def require_run() -> LHRunContext:
    """Return the bound LH run or raise a host error explaining how to launch."""
    context = _CURRENT_RUN.get()
    if context is None:
        raise LongHorizonHostError(
            "Long Horizon Coding must run as the published built-in workflow "
            "(swarmflow script_path=<skill_dir>/scripts/workflow.py) inside a "
            "Team Code session with SwarmFlow enabled",
            code="host_unbound",
        )
    return context


__all__ = [
    "LHRunContext",
    "LongHorizonConfig",
    "RESUME_RELAUNCH_KINDS",
    "RunArgs",
    "bind_run",
    "compute_deadline",
    "current_run",
    "parse_run_args",
    "require_run",
    "reset_run",
    "resolve_artifacts_root",
    "resolve_run_language",
]
