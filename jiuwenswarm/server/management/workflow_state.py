# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Workflow state models — aggregate state for a single workflow run."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar, Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Fallback names when an event carries no ``phase`` / ``label`` — placeholder
# values, not real author-written ones. Kind-aware so a label-less ``human()``
# node surfaces as "unnamed human" instead of the misleading "agent".
_UNNAMED_PHASE = "unnamed phase"
_UNNAMED_HUMAN = "unnamed human"
_UNNAMED_AGENT = "unnamed agent"

# Per-node activity ring cap — keeps a long-running worker's tool history
# bounded (oldest dropped) so a delta / snapshot never unboundedly grows.
_ACTIVITY_RING_CAP = 200


# ---------------------------------------------------------------------------
# Input model — mirrors WorkflowProgressTeamEvent fields
# ---------------------------------------------------------------------------


class PhasePlan(BaseModel):
    """One phase entry from the script's META ``phases`` list.

    Mirrors agent-core ``PhasePlan`` (dataclass). Normalized by the engine
    before emitting ``WORKFLOW_STARTED``, so downstream receives uniform
    structured entries — no ``isinstance`` checks needed.
    """

    title: str
    description: Optional[str] = None


class WorkflowProgress(BaseModel):
    """Incoming workflow progress event data.

    Field mapping from agent-core WorkflowProgressTeamEvent:
      kind           -> kind
      run_id         -> run_id  (unique run identifier, set by SwarmflowTool)
      workflow_name  -> workflow_name
      description    -> description  (META description, on workflow_started/completed)
      phase          -> phase
      label          -> label
      prompt         -> prompt
      model          -> model
      outcome        -> outcome
      text           -> text  (free narration text; term phrase on
                               workflow_started/completed, e.g. "Workflow started")
      correlation_id -> correlation_id  (session turn id on AGENT_STARTED for
                           agent_session / human_session / human; NOT plain agent())
      node_type      -> node_type  (AGENT_STARTED only:
                           agent/agent_session/human/human_session;
                           sole source of node kind — kind derives:
                           node_type in {human, human_session} -> human)
      agent_id       -> agent_id  (AGENT_*: deterministic resume-stable node id)
      agent_type     -> agent_type  (AGENT_STARTED: external provider kind
                           claude/codex; None for native workers)
      agent_template -> agent_template  (AGENT_STARTED: AgentGroup member picked
                           via options.agent_template; None for the generic worker)
      display_name   -> display_name  (AGENT_STARTED: that expert's display name)
      answer         -> answer  (HUMAN_REPLIED: the person's raw reply text)
      activity_type  -> activity_type  (AGENT_ACTIVITY: "tool_call" / "tool_result")
      tool_call_id   -> tool_call_id  (AGENT_ACTIVITY: pairs a call with its result)
      tool_name      -> tool_name  (AGENT_ACTIVITY: the invoked tool)
      content        -> content  (AGENT_ACTIVITY: 512-char preview; result preview
                           rides the call's row via tool_result_preview)

    """

    kind: str
    run_id: Optional[str] = None
    workflow_name: Optional[str] = None
    description: Optional[str] = None
    # Absolute path of the script driving this run, carried on workflow_started;
    # advisory context for a cold-start resume (None on legacy events).
    script_path: Optional[str] = None
    phase: Optional[str] = None
    label: Optional[str] = None
    prompt: Optional[str] = None
    model: Optional[str] = None
    outcome: Optional[str] = None
    text: Optional[str] = None
    phases: Optional[list[PhasePlan]] = None
    correlation_id: Optional[str] = None
    node_type: Optional[str] = None
    agent_id: Optional[str] = None
    # AGENT_STARTED: external provider kind (claude / codex); None for native workers.
    agent_type: Optional[str] = None
    # AGENT_STARTED: AgentGroup member picked via options.agent_template (None = generic worker)
    agent_template: Optional[str] = None
    # AGENT_STARTED: display name of that expert (None when no expert)
    display_name: Optional[str] = None
    answer: Optional[str] = None
    # AGENT_ACTIVITY: "tool_call" | "tool_result" (structured worker activity)
    activity_type: Optional[str] = None
    # AGENT_ACTIVITY: pairs a tool call with its result (result previews ride the
    # call's row on WorkflowAgentActivity.tool_result_preview).
    tool_call_id: Optional[str] = None
    tool_name: Optional[str] = None
    # AGENT_ACTIVITY: preview text (engine-truncated to 512 chars)
    content: Optional[str] = None
    tokens: Optional[int] = None
    budget: Optional[dict] = None
    workflow_budget: Optional[dict] = None
    budget_exhausted_scope: Optional[str] = None
    relaunch_kind: Optional[str] = None
    phase_type: Optional[str] = None
    nested_phase: Optional[str] = None
    parent_phase: Optional[str] = None
    phase_iteration: Optional[int] = None
    parent_session_id: Optional[str] = None
    # the session's avatar member name (agent_started, session nodes); the
    # join key a UI uses to resolve parent_session_id to a session card
    member_name: Optional[str] = None
    # verify round fields (verify_started / verify_settled)
    verify_reviewers: Optional[int] = None
    verify_verdict: Optional[str] = None
    verify_threshold: Optional[float] = None
    verify_votes: Optional[list[dict]] = None
    # reviewer label roster in fan-out order (verify_started); unique across rounds
    verify_reviewer_labels: Optional[list[str]] = None
    # reviewer business role roster (verify_started), same fan-out order;
    # display-only — judgement never reads it
    verify_reviewer_roles: Optional[list[Optional[str]]] = None
    # engine round identity (structural call position) — pairs started/settled
    # of the SAME round among concurrent same-label verify() calls
    verify_id: Optional[str] = None
    # prompt-cache-hit tokens of the call (agent_completed); subset of tokens
    cache_tokens: Optional[int] = None
    # prompt / completion split of tokens (agent_completed); None when the
    # provider reported no split
    token_input: Optional[int] = None
    token_output: Optional[int] = None
    # Run attribution: the member currently hosting the run via swarmflow
    # (the relaunch host on a resume; the leader itself for a leader-hosted
    # run). Narration, completion injections and resume handoff all read it;
    # None only when the event carries no team context.
    executor: Optional[str] = None


# ---------------------------------------------------------------------------
# Slug helper — for ID generation
# ---------------------------------------------------------------------------

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_MULTI_DASH_RE = re.compile(r"-{2,}")


def _slugify(name: str) -> str:
    """Convert a name string to a lowercase slug with single dashes."""
    s = _NON_ALNUM_RE.sub("-", name.lower().strip())
    s = _MULTI_DASH_RE.sub("-", s)
    return s.strip("-") or "anon"


# ---------------------------------------------------------------------------
# State models
# ---------------------------------------------------------------------------


class WorkflowAgentActivity(BaseModel):
    """A single activity entry for a workflow agent.

    Agent lifecycle (started/completed/failed) is already captured by
    ``status`` / ``started_at`` / ``completed_at`` / ``outcome`` / ``error``
    / ``duration_ms`` on ``WorkflowAgentState`` itself, so no status-type
    activity is written. Only tool activity is recorded here: the engine's
    ``AGENT_ACTIVITY`` pair (``type="tool_call"`` / ``type="tool_result"``)
    carries a 512-char preview in ``content``.

    A ``tool_result`` pairs back onto its ``tool_call`` row (same
    ``tool_call_id``): the result preview fills ``tool_result_preview`` on
    that row and no second entry is appended. An orphan result (no matching
    call — e.g. after the ring cap dropped it) appends as its own
    ``type="tool_result"`` row, in order.

    Human nodes never produce activity (their question/answer live on
    ``human_prompt`` / ``human_reply``); only agent nodes' tool_call /
    tool_result activity is recorded here.
    """

    timestamp: str  # required — every entry must be timestamped
    type: str  # "tool_call" | "tool_result"
    content: str = ""
    tool_name: Optional[str] = None
    tool_call_id: Optional[str] = None
    # Paired result preview, filled when a matching tool_result arrives;
    # None on the call row until then.
    tool_result_preview: Optional[str] = None


class WorkflowAgentState(BaseModel):
    """State of a single agent within a workflow phase."""

    id: str
    name: str
    status: str = "running"  # running / completed / failed / waiting_for_human
    model: Optional[str] = None
    prompt: Optional[str] = None
    activity: list[WorkflowAgentActivity] = []
    outcome: Optional[str] = None
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    # reserved — pending upstream token accounting
    token_count: Optional[int] = None
    # prompt-cache-hit tokens (agent_completed); subset of token_count, None
    # when the provider reported none (old runs / non-reporting providers)
    cache_token_count: Optional[int] = None
    # prompt / completion split of token_count; None when the provider
    # reported no split (old runs keep only the total)
    input_token_count: Optional[int] = None
    output_token_count: Optional[int] = None
    duration_ms: Optional[int] = None
    kind: str = "agent"  # "agent" | "human" — derived: node_type in {"human","human_session"} -> "human"
    node_type: Optional[str] = None
    agent_type: Optional[str] = None  # "claude" | "codex" | None (native)
    agent_template: Optional[str] = None  # AgentGroup member name; None for the generic worker
    display_name: Optional[str] = None  # expert display name shown instead of the label
    correlation_id: Optional[str] = None
    # Fork child (node_type=agent_session_fork): the parent session's avatar
    # member name (unique per session), carried on every AGENT_STARTED turn so
    # a UI can draw the fork edge and resolve the exact parent even for
    # chained / same-label forks.
    parent_session_id: Optional[str] = None
    # This session's avatar member name (constant across its turns); the
    # join key for parent_session_id. None on one-shot agent()/human() nodes.
    member_name: Optional[str] = None
    human_prompt: Optional[str] = None
    human_reply: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dict for event payload."""
        return self.model_dump(exclude_none=True)


class WorkflowVerifyGroupState(BaseModel):
    """One ``verify()`` round folded under a phase.

    Created on ``verify_started`` (reviewer count + threshold), settled on
    ``verify_completed`` (``verify_settled`` compat alias — verdict + per-reviewer
    votes + full ``outcome``). ``verdict=None`` after settling means undecided
    (a reviewer did not vote) — never a silent pass. ``votes`` entries mirror
    the engine's shape: ``{name, kind, role, decision, score, feedback, voted}``
    where ``name`` matches the reviewer agent node's label in the same phase.

    Concurrent same-label rounds: each round is one card entry carrying its
    engine ``verify_id`` (the verify analog of an agent node's agent_id —
    parallel rounds differ structurally even under a shared label). The
    frontend folds same-label entries into one visual container ×N rounds,
    exactly like same-name agents. Legacy events without ``verify_id`` fall
    back to the label-matching folding below.
    """

    id: str
    label: str
    # engine round identity (structural call position); None on legacy events
    verify_id: Optional[str] = None
    status: str = "running"  # running / settled
    threshold: Optional[float] = None
    reviewers: Optional[int] = None
    # reviewer label roster in fan-out order (verify_started); same default
    # label repeats across same-label rounds — rounds are told apart by
    # verify_id, not by label uniqueness
    reviewer_labels: list[str] = []
    # reviewer business role roster (verify_started), same fan-out order;
    # display-only — judgement never reads it
    reviewer_roles: list[Optional[str]] = []
    verdict: Optional[str] = None  # "pass" / "fail" / None = undecided
    votes: list[dict] = []
    # complete round output as a JSON string (engine _preview(VerifyResult));
    # None on legacy events — frontend falls back to votes aggregation
    outcome: Optional[str] = None
    started_at: Optional[str] = None
    settled_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dict for event payload."""
        return self.model_dump(exclude_none=True)


class WorkflowPhaseState(BaseModel):
    """State of a single phase within a workflow run."""

    id: str
    name: str
    description: Optional[str] = None
    status: str = "running"  # running / completed / failed / planned
    agent_count: int = 0
    completed_agent_count: int = 0
    agents: list[WorkflowAgentState] = []
    verify_groups: list[WorkflowVerifyGroupState] = []
    phase_type: Optional[str] = None
    parent_phase: Optional[str] = None
    iteration: Optional[int] = None
    """1-based ordinal of this phase title within the run (loop-aware).
    Same title called N times in a ``for`` loop → N phase cards with
    iteration 1..N. ``None``/1 on legacy events or planned phases."""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dict for event payload."""
        return self.model_dump(exclude_none=True)


@dataclass
class _BackfillTerminalCtx:
    """Inputs for :meth:`WorkflowRunState._backfill_terminal`."""

    phase: WorkflowPhaseState
    agent: WorkflowAgentState
    progress: WorkflowProgress
    status: str
    outcome: Optional[str]
    error: Optional[str]


class WorkflowRunState(BaseModel):
    """Complete state of a single workflow run.

    Maintains aggregate state, provides apply(progress) -> delta
    for incremental push, and to_workflow_run_dict() for full snapshots.
    """

    id: str = ""
    name: str = ""
    summary: str = ""
    status: str = "running"  # running / paused / completed / failed / stopped
    agent_count: int = 0
    completed_agent_count: int = 0
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    script: Optional[str] = None
    # Absolute path of the script driving this run, set from the workflow_started
    # event for advisory cold-start context; distinct from ``script`` above.
    script_path: Optional[str] = None
    # Member name currently hosting the run (relaunch host on a resume; the
    # leader's own name for a leader-hosted run). Latched from every progress
    # event in apply(), so badge and resume handoff always follow the latest
    # host; None only when no event ever carried team context.
    executor: Optional[str] = None
    # Disk-restored after a cold start with no live controller handle; the
    # frontend greys this run's control buttons until a launch-plane relaunch
    # (leader advisory) brings it back.
    recovered: bool = False
    result: Optional[str] = None
    error: Optional[str] = None
    logs: list[str] = []
    phases: list[WorkflowPhaseState] = []

    # reserved — pending upstream token accounting
    token_count: Optional[int] = None
    duration_ms: Optional[int] = None
    estimated_token_count: Optional[int] = None
    budget: Optional[dict] = None
    # Per-run (workflow-level) ledger snapshot from META.workflow_token_limit;
    # None when the script declares no per-run ceiling.
    workflow_budget: Optional[dict] = None
    # Which ledger triggered a budget failure: 'session' | 'workflow';
    # None on non-budget failures. Mirrors agent-core BudgetExhausted.scope.
    budget_exhausted_scope: Optional[str] = None

    # Private mutable state for ID generation sequencing (not serialized)
    _phase_counter: int = 0  # Global phase counter (1-based)
    _agent_slug_counter: dict[str, int] = {}  # Per-slug agent counter
    # Last phase card entered via agent events (not serialized). Drives phase
    # sealing across different names and successive same-name iterations.
    # A card with live agents remains running. See ``_switch_to_phase``.
    _last_phase: Optional[WorkflowPhaseState] = None

    model_config = {"arbitrary_types_allowed": True}

    _KIND_HANDLERS: dict[str, str] = {
        "workflow_started": "_on_workflow_started",
        "phase": "_on_phase",
        "agent_started": "_on_agent_started",
        "agent_completed": "_on_agent_completed",
        "agent_failed": "_on_agent_failed",
        "agent_activity": "_on_agent_activity",
        "human_prompt": "_on_human_prompt",
        "human_replied": "_on_human_replied",
        "verify_started": "_on_verify_started",
        "verify_completed": "_on_verify_settled",
        "verify_settled": "_on_verify_settled",
        "workflow_completed": "_on_workflow_completed",
        "workflow_failed": "_on_workflow_failed",
        "workflow_paused": "_on_workflow_paused",
        "workflow_stopped": "_on_workflow_stopped",
        "log": "_on_log",
    }
    _TERMINAL_STATUSES: ClassVar[frozenset[str]] = frozenset(
        {"completed", "failed", "stopped"}
    )

    @property
    def is_terminal(self) -> bool:
        return self._is_terminal_status(self.status)

    def _phase_may_run(self) -> bool:
        """True while the run itself is live, so phase cards may enter running.

        A phase/agent event landing after the run was parked or finalized must
        not resurrect its phase card to ``running`` — a paused run card
        carrying a running phase is a mixed UI state. A resume re-emits
        ``workflow_started`` first (which flips the run back to running), so
        the normal pause→resume path is untouched.
        """
        return not self.is_terminal and self.status != "paused"

    @staticmethod
    def _is_terminal_status(status: str) -> bool:
        return status in WorkflowRunState._TERMINAL_STATUSES

    @staticmethod
    def _now_iso() -> str:
        """Return current local time as timezone-aware ISO 8601 string.

        Matches agent-core memory/timestamp convention:
        ``datetime.now(timezone.utc).astimezone()`` so the offset is inline
        (e.g. ``+08:00`` on China hosts) rather than bare UTC.
        """
        return datetime.now(timezone.utc).astimezone().isoformat()

    @staticmethod
    def _calc_duration_ms(started_at: str, completed_at: str) -> int:
        """Calculate duration in milliseconds between two ISO timestamps."""
        start = datetime.fromisoformat(started_at)
        end = datetime.fromisoformat(completed_at)
        elapsed = end - start
        # Keep whole milliseconds exact and truncate clock regressions toward zero.
        millis = abs(elapsed) // timedelta(milliseconds=1)
        return -millis if elapsed < timedelta(0) else millis

    @staticmethod
    def _find_agent_in_phase(
        phase: WorkflowPhaseState, agent_label: str
    ) -> Optional[WorkflowAgentState]:
        """Fallback locator: last same-label agent not yet terminal.

        Main path resolves by ``agent_id`` / ``correlation_id`` (see
        ``_resolve_agent``); this only handles legacy events without those ids.
        Returning the *last* non-terminal match (rather than the first) lands a
        late completion on the currently-running instance — e.g. the 2nd
        iteration of a same-label loop, not the already-completed 1st.
        """
        last_running: Optional[WorkflowAgentState] = None
        for agent in phase.agents:
            if agent.name == agent_label and agent.status not in (
                "completed",
                "failed",
                "stopped",
                "waiting_for_human",
            ):
                last_running = agent
        return last_running

    @staticmethod
    def _find_agent_in_phase_by_id(
        phase: WorkflowPhaseState,
        agent_id: str,
    ) -> Optional[WorkflowAgentState]:
        """Exact ``id`` match within a single phase — the resume dedup key.

        Unlike :meth:`_find_agent_in_phase` (label fallback), this matches the
        structural ``id`` only, which is stable across a pause/resume relaunch.
        A label alone may legitimately repeat within a phase, so a resume must
        dedup on ``id`` and never on the label.
        """
        for agent in phase.agents:
            if agent.id == agent_id:
                return agent
        return None

    @staticmethod
    def _find_completed_agent_needing_outcome(
        phase: WorkflowPhaseState,
        agent_label: str,
    ) -> Optional[WorkflowAgentState]:
        """Last same-label agent sealed ``completed`` without an outcome yet.

        Phase switches and workflow teardown can mark still-running agents as
        ``completed`` before ``agent_completed`` arrives. When ``agent_id`` is
        missing or mismatched, fall back to the most recent outcome-less
        completed instance with the same label.
        """
        for agent in reversed(phase.agents):
            if (
                agent.name == agent_label
                and agent.status == "completed"
                and not agent.outcome
            ):
                return agent
        return None

    def apply(self, progress: WorkflowProgress) -> Optional[dict[str, Any]]:
        """Apply a progress event, update state, return incremental delta dict.

        Returns None if no push is needed (e.g. log, or unknown kind).
        """
        # Run attribution: the publisher stamps executor on every progress
        # event, so latch it here — an observer that missed the started event
        # (recovered / re-attached mid-run) still learns the host, and the
        # cold-restore snapshot reads it back. None clears nothing.
        if progress.executor is not None:
            self.executor = progress.executor
        kind = progress.kind
        handler = self._KIND_HANDLERS.get(kind)
        if handler is None:
            return None
        method = getattr(self, handler)
        delta = method(progress)
        # Attach attribution to every emitted delta while known, so a consumer
        # joining mid-run self-heals from the next frame. Never attach an
        # explicit None: the frontend's incremental merge would overwrite a
        # cold-restored name.
        if delta is not None and self.executor is not None:
            delta["executor"] = self.executor
        return delta

    def finalize_if_running(self, terminal_status: str = "stopped") -> bool:
        """Force a non-terminal run to a terminal status. Returns True if changed.

        Used when the owning team runtime is torn down without a
        ``workflow_completed`` / ``workflow_failed`` event (e.g. session cancel
        or stop). Without this, a run left in ``running`` would persist that
        status to the checkpoint forever — no further events will ever arrive,
        so a restored snapshot would show a perpetually-running workflow.
        """
        if self.is_terminal:
            return False
        self._finalize_workflow(status=terminal_status)
        return True

    def pause_if_running(self) -> bool:
        """Park a non-terminal run as paused (non-terminal, resumable). Returns True if changed.

        Mirrors ``_on_workflow_paused`` but returns a bool instead of a delta —
        used by teardown to park a run without stamping completed_at/duration.
        An already-paused run is re-scanned rather than skipped: a parked run
        whose phases were left ``running`` (stale events after the park, or a
        restore-time run-level flip) reads as a mixed paused-run / running-phase
        state, and a re-park heals it.
        """
        if self.is_terminal:
            return False
        changed = self.status != "paused"
        self.status = "paused"
        for phase in self.phases:
            if phase.status == "running":
                phase.status = "paused"
                changed = True
            if self._pause_running_agents(phase):
                changed = True
        return changed

    def _stamp_workflow_terminal(self, status: str) -> None:
        """Set workflow to a terminal status with completion timestamp and duration."""
        self.status = status
        self.completed_at = self._now_iso()
        if self.started_at:
            self.duration_ms = self._calc_duration_ms(
                self.started_at, self.completed_at
            )

    def _finalize_running_agents(
        self, phase: WorkflowPhaseState, terminal_status: str
    ) -> None:
        """Finalize any still-running agents in ``phase`` to ``terminal_status``.

        A node left ``waiting_for_human`` at teardown (the run was torn down
        while a human_session turn was pending) is also closed — otherwise the
        frontend would spin forever on a reply that will never arrive. A
        ``paused`` node is closed too: stopping a paused run is the same
        interruption as stopping a running one, just later.

        Counters are derived, so after stamping we refresh the phase card —
        otherwise the teardown / phase-seal path (which does not go through
        :meth:`_bump_completion`) would leave ``completed_agent_count`` stale,
        diverging from the run-level totals that :meth:`_refresh_run_agent_counts`
        recomputes from the same agent list.
        """
        for agent in phase.agents:
            if agent.status in ("running", "waiting_for_human", "paused"):
                self._stamp_agent_terminal(agent, terminal_status)
        self._refresh_phase_counts(phase)

    def _pause_running_agents(self, phase: WorkflowPhaseState) -> bool:
        """Pause still-running agents in ``phase`` to ``paused`` (non-terminal).

        Unlike :meth:`_finalize_running_agents`, this does NOT stamp
        ``completed_at`` / ``duration_ms`` — a paused agent is not finished, it
        will be reactivated on resume. ``waiting_for_human`` nodes are also
        paused (their pending reply is cancelled by the pause's abort), so the
        frontend does not spin forever. Returns True when any agent changed.
        """
        changed = False
        for agent in phase.agents:
            if agent.status in ("running", "waiting_for_human"):
                agent.status = "paused"
                changed = True
        self._refresh_phase_counts(phase)
        return changed

    def _finalize_running_phases(self, terminal_status: str) -> None:
        """Mark all running / paused phases and their agents as terminal.

        Only ``running`` and ``paused`` phases are affected. A ``planned`` phase that never
        started (no agent ever entered it) is left untouched on purpose — by
        design an unexecuted/skipped phase stays ``planned`` in the terminal
        snapshot rather than being forced to a terminal status.
        """
        for phase in self.phases:
            if phase.status in ("running", "paused"):
                phase.status = terminal_status
            self._finalize_running_agents(phase, terminal_status)

    def _finalize_workflow(
        self,
        status: str,
        *,
        result: Optional[str] = None,
        error: Optional[str] = None,
    ) -> dict[str, Any]:
        """Transition workflow to terminal status, finalize phases/agents, return delta."""
        self._stamp_workflow_terminal(status)
        if result is not None:
            self.result = result
        if error is not None:
            self.error = error
        self._finalize_running_phases(status)
        # Re-aggregate parent cards after all leaf/child phases were finalized —
        # _finalize_running_agents refreshed each card, but parent totals are a
        # derived sum over children and must be recomputed here so the terminal
        # delta's parent ``done/total`` matches its children.
        for phase in self.phases:
            if phase.parent_phase is not None and phase.phase_type == "child":
                parent = self._find_parent_author_phase(name=phase.parent_phase)
                if parent is not None:
                    self._refresh_parent_counts(parent)
        self._refresh_run_agent_counts()
        return self._build_terminal_delta()

    def _generate_phase_id(self, phase_name: str) -> str:
        """Generate a phase ID: slug for first phase, slug+global_seq for subsequent.

        First phase gets just its slug as ID. Subsequent phases get slug + global
        sequence number appended, ensuring uniqueness across different phase names.
        """
        slug = _slugify(phase_name)
        self._phase_counter += 1
        return f"{slug}-{self._phase_counter}"

    def _generate_agent_id(self, agent_label: str) -> str:
        """Generate an agent ID: slugified label + per-slug sequence number.

        Per-slug counter is always appended, so same-name agents within a phase
        get incrementing sequence numbers.
        """
        slug = _slugify(agent_label)
        counter = self._agent_slug_counter.get(slug, 0) + 1
        self._agent_slug_counter[slug] = counter
        return f"{slug}-{counter}"

    def _find_phase_by_name(
        self,
        phase_name: str,
        iteration: Optional[int] = None,
    ) -> Optional[WorkflowPhaseState]:
        """Find a phase by name, optionally disambiguated by iteration.

        When ``iteration`` is given, matches both name and iteration (treating
        ``None`` iteration on planned phases as 1). When ``None``, matches by
        name only (legacy behaviour — returns the first match).
        """
        if iteration is not None:
            iter_key = iteration or 1
            for phase in self.phases:
                if phase.name == phase_name and (phase.iteration or 1) == iter_key:
                    return phase
            return None
        for phase in self.phases:
            if phase.name == phase_name:
                return phase
        return None

    def _switch_to_phase(
        self,
        phase_name: str,
        iteration: Optional[int] = None,
    ) -> tuple[WorkflowPhaseState, Optional[WorkflowPhaseState]]:
        """Enter ``phase_name`` (running), sealing the previous phase on change.

        Loop-aware: when ``iteration`` is set, a **new card is created per
        iteration** (round 1/2/3 of ``phase("生成")`` → 3 distinct cards).
        Legacy events without ``iteration`` fall back to one-card-per-name.

        Returns ``(target_phase, sealed_phase_or_None)``.
        """
        iter_key = iteration or 1
        target = self._find_phase_by_name(phase_name, iter_key)
        phase_may_run = self._phase_may_run()
        if target is None:
            # Fallback: try a planned card with iteration=None (treated as 1)
            # so the first real phase() call reuses the planned card.
            if iter_key == 1:
                target = self._find_phase_by_name(phase_name, None)
                if target is not None and target.status == "planned":
                    target.iteration = 1
            if target is None:
                phase_id = self._generate_phase_id(phase_name)
                target = WorkflowPhaseState(
                    id=phase_id, name=phase_name,
                    status="running" if phase_may_run else "paused",
                    iteration=iter_key,
                )
                self.phases.append(target)
                logger.warning(
                    "[WF_DBG WorkflowRunState] phase %s#%s not in plan, created on the fly",
                    phase_name,
                    iter_key,
                )
            elif phase_may_run:
                target.status = "running"
        elif phase_may_run:
            target.status = "running"

        sealed: Optional[WorkflowPhaseState] = None
        prev = self._last_phase
        can_seal_prev = (
            prev is not None
            and prev is not target
            and prev.status == "running"
        )
        if can_seal_prev and self._phase_quiescent(prev):
            prev.status = self._phase_status_from_agents(prev)
            self._finalize_running_agents(prev, prev.status)
            sealed = prev
            logger.info(
                "[WF_DBG WorkflowRunState] phase %s -> %s (sealed on switch to %s)",
                prev.name,
                prev.status,
                phase_name,
            )
        elif can_seal_prev:
            # Interleaved branches (pipe([impl, verify]) running in parallel per
            # spec) legitimately start the next phase's agents while siblings of
            # the previous phase are still running. Sealing here would stamp
            # live agents completed; the phase stays running and the last
            # terminal agent seals it (see _seal_child_and_propagate).
            logger.info(
                "[WF_DBG WorkflowRunState] phase %s still has live agents; "
                "deferring seal on switch to %s",
                prev.name,
                phase_name,
            )

        self._last_phase = target
        return target, sealed

    @staticmethod
    def _phase_quiescent(phase: WorkflowPhaseState) -> bool:
        """True when a phase holds no live agent (empty, or all terminal)."""
        return not phase.agents or WorkflowRunState._all_agents_terminal(phase)

    @staticmethod
    def _verify_rounds_all_settled(phase: WorkflowPhaseState) -> bool:
        """True for a verify phase (has rounds) whose every round has settled.

        A settled round emits nothing more, so with every agent terminal the
        phase can close even while it is still the active phase. A phase with
        no verify rounds is not eligible: a plain phase's "next event" is
        unknowable (another sequential agent may follow).
        """
        groups = phase.verify_groups
        return bool(groups) and all(g.status == "settled" for g in groups)

    def _author_phase_sealable(
        self, phase: WorkflowPhaseState, *, require_settled: bool
    ) -> bool:
        """True when a running author phase has gone quiet enough to seal.

        Every agent must be terminal. Then either the phase is no longer the
        active one (no further event can reach it), or it is a verify phase
        whose rounds have all settled; ``require_settled`` demands the latter
        regardless of the active slot (the settle event re-check).
        """
        if phase.phase_type == "child" or phase.status != "running":
            return False
        if not self._all_agents_terminal(phase):
            return False
        if require_settled or phase is self._last_phase:
            return self._verify_rounds_all_settled(phase)
        return True

    @staticmethod
    def _phase_status_from_agents(phase: WorkflowPhaseState) -> str:
        """Phase status mirrored from its agents by priority.

        any stopped → stopped (external termination wins); all failed → failed;
        otherwise completed (at least one completed, partial OK).
        """
        statuses = [a.status for a in phase.agents] if phase.agents else []
        if statuses and any(s == "stopped" for s in statuses):
            return "stopped"
        if statuses and all(s == "failed" for s in statuses):
            return "failed"
        return "completed"

    def _resolve_agent(
        self,
        phase_name: str,
        agent_label: str,
        *,
        agent_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        iteration: Optional[int] = None,
    ) -> tuple[Optional[WorkflowPhaseState], Optional[WorkflowAgentState]]:
        """Locate an agent node by priority: agent_id -> correlation_id -> label fallback.

        1. ``agent_id`` — exact match across all phases (AGENT_COMPLETED /
           AGENT_FAILED). The only sound way to disambiguate same-label nodes
           in for-loops, multi-turn sessions, and ``parallel``.
        2. ``correlation_id`` — cross-phase match (HUMAN_PROMPT /
           HUMAN_REPLIED carry no ``phase``, so this scans every phase).
        3. Fallback — label + last non-terminal instance within the named
           phase (disambiguated by ``iteration`` when set), then every phase.
           Only for legacy events without ids.

        Late ``agent_completed`` after a phase seal (node already ``completed``
        with no outcome, and ``agent_id`` may not match) is handled by
        ``_resolve_sealed_agent_for_outcome_backfill``, not here.
        """
        if agent_id:
            for phase in self.phases:
                for agent in phase.agents:
                    if agent.id == agent_id:
                        return phase, agent
        if correlation_id:
            for phase in self.phases:
                for agent in phase.agents:
                    if agent.correlation_id == correlation_id:
                        return phase, agent
        phase = self._find_phase_by_name(phase_name, iteration)
        if phase is not None:
            agent = self._find_agent_in_phase(phase, agent_label)
            if agent is not None:
                return phase, agent
        for candidate in self.phases:
            agent = self._find_agent_in_phase(candidate, agent_label)
            if agent is not None:
                return candidate, agent
        return None, None

    def _resolve_agent_for_finalize(
        self,
        progress: WorkflowProgress,
        *,
        status: str,
        outcome: Optional[str],
    ) -> tuple[Optional[WorkflowPhaseState], Optional[WorkflowAgentState]]:
        """Resolve the node targeted by a terminal agent_completed / agent_failed.

        Tries the normal id/label path first. When a late ``agent_completed``
        carries an outcome but primary resolve misses (phase seal already
        stamped the node completed, and agent_id may be absent/mismatched),
        falls back to ``_resolve_sealed_agent_for_outcome_backfill``.
        """
        phase_name = progress.phase or _UNNAMED_PHASE
        agent_label = progress.label or ""
        phase, agent = self._resolve_agent(
            phase_name,
            agent_label,
            agent_id=progress.agent_id,
            correlation_id=progress.correlation_id,
            iteration=progress.phase_iteration,
        )
        need_outcome_backfill = (
            (phase is None or agent is None)
            and status == "completed"
            and outcome is not None
        )
        if need_outcome_backfill:
            phase, agent = self._resolve_sealed_agent_for_outcome_backfill(
                phase_name,
                agent_label,
            )
        return phase, agent

    def _resolve_sealed_agent_for_outcome_backfill(
        self,
        phase_name: str,
        agent_label: str,
    ) -> tuple[Optional[WorkflowPhaseState], Optional[WorkflowAgentState]]:
        """Find a phase-sealed completed node still missing an outcome.

        Used when primary ``_resolve_agent`` misses because phase switch /
        teardown already stamped the node ``completed`` (so the non-terminal
        label fallback skips it) and ``agent_id`` is absent or mismatched.
        Prefers the named phase, then scans every phase.
        """
        phase = self._find_phase_by_name(phase_name)
        if phase is not None:
            agent = self._find_completed_agent_needing_outcome(phase, agent_label)
            if agent is not None:
                return phase, agent
        for candidate in self.phases:
            agent = self._find_completed_agent_needing_outcome(candidate, agent_label)
            if agent is not None:
                return candidate, agent
        return None, None

    def _stamp_agent_terminal(
        self, agent: WorkflowAgentState, terminal_status: str
    ) -> None:
        """Set agent to a terminal status with completion timestamp and duration."""
        agent.status = terminal_status
        agent.completed_at = self._now_iso()
        if agent.started_at:
            agent.duration_ms = self._calc_duration_ms(
                agent.started_at, agent.completed_at
            )

    def _finalize_agent(
        self,
        progress: WorkflowProgress,
        *,
        status: str,
        outcome: Optional[str] = None,
        error: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Resolve agent from progress, mark terminal, bump counters, return phase delta."""
        self._apply_nested_phase(progress, "finalize")
        phase, agent = self._resolve_agent_for_finalize(
            progress,
            status=status,
            outcome=outcome,
        )
        if phase is None or agent is None:
            logger.warning(
                "[WF_DBG WorkflowRunState] finalize %s dropped: phase=%r label=%r agent_id=%r",
                status,
                progress.phase,
                progress.label,
                progress.agent_id,
            )
            return None

        if self._is_terminal_status(agent.status):
            return self._backfill_terminal(
                _BackfillTerminalCtx(
                    phase=phase,
                    agent=agent,
                    progress=progress,
                    status=status,
                    outcome=outcome,
                    error=error,
                )
            )

        self._stamp_agent_terminal(agent, status)
        if outcome is not None:
            agent.outcome = outcome
        if error is not None:
            agent.error = error
        if progress.model:
            agent.model = (
                progress.model
            )  # the CLI-reported model beats the assembly-time guess

        self._bump_completion(phase, progress, agent)
        logger.info(
            "[WF_DBG WorkflowRunState] agent %s -> %s, phase=%s outcome_len=%s",
            agent.name,
            status,
            phase.name,
            len(outcome) if isinstance(outcome, str) else 0,
        )
        return self._seal_child_and_propagate(phase)

    # -- _finalize_agent helpers ----------------------------------------------

    def _leaf_agent_counts(self) -> tuple[int, int]:
        """Run-level totals from real agents only — not parent aggregate fields.

        ``completed_agent_count`` counts **all terminal agents**
        (``completed`` / ``failed`` / ``stopped``), not just ``completed`` —
        aligned with phase-level :meth:`_refresh_phase_counts` and the
        phase-seal check :meth:`_all_agents_terminal`, so the top-level
        ``done/total`` equals the sum of every phase card's ``done/total``.
        """
        total = 0
        completed = 0
        for phase in self.phases:
            total += len(phase.agents)
            completed += sum(
                1 for a in phase.agents if self._is_terminal_status(a.status)
            )
        return completed, total

    @staticmethod
    def _all_agents_terminal(phase: WorkflowPhaseState) -> bool:
        """True when every agent on the phase has reached a terminal status."""
        return bool(phase.agents) and all(
            WorkflowRunState._is_terminal_status(a.status) for a in phase.agents
        )

    @staticmethod
    def _refresh_phase_counts(phase: WorkflowPhaseState) -> None:
        """Recompute a phase card's counters from its agent list (derived).

        ``agent_count`` is the total number of agent instances on the card;
        ``completed_agent_count`` is the number that reached a **terminal**
        status (``completed`` / ``failed`` / ``stopped``) — same terminal set
        as :meth:`_all_agents_terminal` so the card's ``done/total`` matches
        its seal check. Derived, not incrementally maintained, so the teardown
        path (:meth:`_finalize_running_agents` stamps terminal status without
        bumping a counter) is reflected here automatically.
        """
        phase.agent_count = len(phase.agents)
        phase.completed_agent_count = sum(
            1 for a in phase.agents if WorkflowRunState._is_terminal_status(a.status)
        )

    def _refresh_run_agent_counts(self) -> None:
        """Write de-duplicated run totals (for deltas / snapshots)."""
        completed, total = self._leaf_agent_counts()
        self.completed_agent_count = completed
        self.agent_count = total

    def _refresh_parent_counts(self, parent: WorkflowPhaseState) -> None:
        """Recompute a parent phase's counts from its direct agents + child cards.

        Direct agents (author-phase agents like the final merge agent) plus
        every child phase's ``agent_count`` / ``completed_agent_count``. Derived,
        not accumulated, so concurrent out-of-order agent events can't corrupt
        the parent's totals the way scattered ``+= 1`` did.
        """
        self._refresh_phase_counts(parent)
        for child in self.phases:
            if child.phase_type == "child" and child.parent_phase == parent.name:
                parent.agent_count += child.agent_count or 0
                parent.completed_agent_count += child.completed_agent_count or 0

    def _backfill_terminal(
        self,
        ctx: _BackfillTerminalCtx,
    ) -> Optional[dict[str, Any]]:
        """Backfill outcome / error / counters for a late terminal event."""
        phase, agent, progress = ctx.phase, ctx.agent, ctx.progress
        status, outcome, error = ctx.status, ctx.outcome, ctx.error
        if status == "completed" and agent.status == "completed":
            updated = False
            if outcome is not None and not agent.outcome:
                agent.outcome = outcome
                updated = True
            if error is not None and not agent.error:
                agent.error = error
                updated = True
            if progress.model and not agent.model:
                agent.model = progress.model
                updated = True
            if updated:
                if progress.tokens is not None:
                    agent.token_count = progress.tokens
                if progress.cache_tokens is not None:
                    agent.cache_token_count = progress.cache_tokens
                if progress.token_input is not None:
                    agent.input_token_count = progress.token_input
                if progress.token_output is not None:
                    agent.output_token_count = progress.token_output
                if progress.budget is not None:
                    self.budget = progress.budget
                if progress.workflow_budget is not None:
                    self.workflow_budget = progress.workflow_budget
                self._refresh_phase_counts(phase)
                self._refresh_run_agent_counts()
                self.token_count = sum(
                    a.token_count or 0 for ph in self.phases for a in ph.agents
                )
                return self._build_phase_delta(phase)
            return None
        if status == "failed" and agent.status == "failed":
            if error is not None and not agent.error:
                agent.error = error
                self._refresh_phase_counts(phase)
                self._refresh_run_agent_counts()
                return self._build_phase_delta(phase)
        # Mixed statuses: the node was stamped by a phase seal (an inference
        # from the phase aggregate) while it was actually still running, and
        # the engine's genuine verdict arrived after the seal. A real terminal
        # event — one whose agent_id exactly matches the node — overrides the
        # inference; a label-fallback event (no id match) never does, because
        # it may have resolved to the wrong same-label node.
        id_backed = bool(progress.agent_id and progress.agent_id == agent.id)
        seal_status = agent.status
        if (
            id_backed
            and seal_status in ("completed", "stopped", "failed")
            and seal_status != status
        ):
            self._stamp_agent_terminal(agent, status)
            if outcome is not None:
                agent.outcome = outcome
            if error is not None:
                agent.error = error
            self._refresh_phase_counts(phase)
            self._refresh_run_agent_counts()
            logger.info(
                "[WF_DBG WorkflowRunState] late %s overrode seal stamp %s on %r",
                status,
                seal_status,
                agent.name,
            )
            return self._build_phase_delta(phase)
        return None

    def _bump_completion(
        self,
        phase: WorkflowPhaseState,
        progress: WorkflowProgress,
        agent: WorkflowAgentState,
    ) -> None:
        """Refresh phase counters, write tokens / budget, refresh run totals."""
        if progress.tokens is not None:
            agent.token_count = progress.tokens
        if progress.cache_tokens is not None:
            agent.cache_token_count = progress.cache_tokens
        if progress.token_input is not None:
            agent.input_token_count = progress.token_input
        if progress.token_output is not None:
            agent.output_token_count = progress.token_output
        if progress.budget is not None:
            self.budget = progress.budget
        if progress.workflow_budget is not None:
            self.workflow_budget = progress.workflow_budget
        self.token_count = sum(
            a.token_count or 0 for ph in self.phases for a in ph.agents
        )
        if progress.tokens is not None and progress.tokens > 0:
            logger.debug(
                "[WF_DBG tok] agent=%s tokens=%s run_sum=%s",
                agent.name,
                progress.tokens,
                self.token_count,
            )
        self._refresh_phase_counts(phase)
        if phase.phase_type == "child" and phase.parent_phase:
            parent = self._find_parent_author_phase(name=phase.parent_phase)
            if parent is not None:
                self._refresh_parent_counts(parent)
                logger.debug(
                    "[WF_DBG parent] parent=%s completed=%s/%s (refreshed after child=%s done)",
                    parent.name,
                    parent.completed_agent_count,
                    parent.agent_count,
                    phase.name,
                )
        self._refresh_run_agent_counts()

    def _seal_child_and_propagate(self, phase: WorkflowPhaseState) -> dict:
        """Seal child phase when all its agents are done, then try sealing parent."""
        # Author phase whose last agent just went terminal seals here — but only
        # when no more events can flip the card back: either another phase has
        # taken the active slot, or (the active phase) it is a verify phase whose
        # every round has settled. Sealing between same-phase events (sequential
        # agents, a verify settle still pending) flips the card completed/running
        # and makes the task mirror flap claimed/completed; a verify phase with
        # all rounds settled gets nothing further by construction, and waiting
        # for the next phase to displace it leaves a finished card spinning for
        # as long as a sibling branch keeps retrying elsewhere.
        if self._author_phase_sealable(phase, require_settled=False):
            phase.status = self._phase_status_from_agents(phase)
            logger.info(
                "[WF_DBG WorkflowRunState] sealed author phase=%s (last agent terminal, status=%s)",
                phase.name,
                phase.status,
            )
            return self._build_phase_delta(phase)
        if phase.phase_type == "child" and self._all_agents_terminal(phase):
            phase.status = self._phase_status_from_agents(phase)
            logger.info(
                "[WF_DBG child] sealed child phase=%s (all agents done, status=%s)",
                phase.name,
                phase.status,
            )
            parent = self._propagate_child_completion_to_parent(phase)
            if parent is not None:
                # Parent just sealed — push parent + child together.
                return self._build_phases_delta([parent, phase])
        if phase.phase_type == "child" and phase.parent_phase:
            parent = self._find_parent_author_phase(name=phase.parent_phase)
            if parent is not None:
                return self._build_phases_delta([parent, phase])
        return self._build_phase_delta(phase)

    # --- Kind handler dispatch table ---

    def _on_workflow_started(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Create new WorkflowRunState on workflow_started.

        When ``progress.phases`` is present (from script META, already
        normalized to ``PhasePlan`` by the engine), pre-create every step
        as ``planned`` so the first delta shows the full phase list on
        the frontend.

        ``workflow_name`` carries the script's META name; ``description``
        carries its META description; ``text`` is a term phrase
        (e.g. "Workflow started").
        """
        self.id = progress.run_id
        self.name = progress.workflow_name or "workflow"
        self.summary = progress.description or ""
        self.script_path = progress.script_path
        self.status = "running"
        was_recovered = self.recovered
        self.recovered = False
        if self.started_at is None:
            self.started_at = self._now_iso()

        # Script-edit relaunch (same run_id, relaunch_kind="relaunch"): reset the
        # whole phase/agent tree — the edited script may drop or rename phases and
        # agents, so stale cards from the prior run must not survive. A normal
        # pause→resume (relaunch_kind="resume" or absent) keeps the tree.
        relaunch_kind = progress.relaunch_kind
        if relaunch_kind == "relaunch":
            self.phases = []
            # The previous card belongs to the discarded phase tree.
            self._last_phase = None
            # Drop every terminal leftover from the prior run so the frontend does
            # not show a stale "budget exhausted" / failed badge over the fresh
            # attempt, and the run-level counts rebuild from zero.
            self.agent_count = 0
            self.completed_agent_count = 0
            self.completed_at = None
            self.duration_ms = None
            self.result = None
            self.error = None
            self.budget_exhausted_scope = None
            self.token_count = None

        # Resume guard: on a paused/stopped run, the engine re-emits
        # WORKFLOW_STARTED with the same full META ``phases`` list for the same
        # run_id, and the Monitor reuses this existing state — populate the
        # phase list only once, so a resume does not re-append every phase into
        # duplicate cards (slug, slug-2, slug-3, ...). Status reset above stays
        # unconditional (resume must flip paused -> running).
        if not self.phases:
            for phase_plan in progress.phases or []:
                phase_id = self._generate_phase_id(phase_plan.title)
                self.phases.append(
                    WorkflowPhaseState(
                        id=phase_id,
                        name=phase_plan.title,
                        description=phase_plan.description,
                        status="planned",
                    )
                )

        # Budget ledgers ride the started event too (the engine snapshots them
        # before the first agent runs), so the badges render from run start —
        # including the unbounded "no ceiling declared" case.
        if progress.budget is not None:
            self.budget = progress.budget
        if progress.workflow_budget is not None:
            self.workflow_budget = progress.workflow_budget

        delta = self._build_top_level_delta()
        # The frontend's incremental merge keeps any field the delta omits, so
        # the recovered clear must ride THIS started delta to re-enable buttons.
        if was_recovered:
            delta["recovered"] = False
        # Carry the relaunch kind on THIS started delta only, so the frontend can
        # distinguish "replace the whole phase tree" (relaunch) from "continue
        # merging" (resume / fresh). Not persisted on the run state.
        if relaunch_kind:
            delta["relaunch_kind"] = relaunch_kind
        # On a relaunch, explicitly null out the terminal leftovers so the
        # frontend's incremental merge clears the stale error / exhausted pill
        # from the prior run (these fields are only in _build_terminal_delta,
        # so _build_top_level_delta omits them and the merge keeps the old value).
        if relaunch_kind == "relaunch":
            delta["error"] = None
            delta["result"] = None
            delta["budget_exhausted_scope"] = None
            delta["completed_at"] = None
            delta["duration_ms"] = None
        return delta

    def _find_child_phase_by_name(self, name: str):
        for ph in self.phases:
            if ph.phase_type == "child" and ph.name == name:
                return ph
        return None

    def _find_parent_author_phase(self, name: str | None = None):
        """Return the author phase with the given name, or the last non-child phase."""
        if name:
            for ph in self.phases:
                if ph.phase_type != "child" and ph.name == name:
                    return ph
            return None
        for ph in reversed(self.phases):
            if ph.phase_type != "child":
                return ph
        return None

    def _propagate_child_completion_to_parent(self, child_phase):
        """If all child phases under the same parent are done, seal the parent.

        Returns the sealed parent phase object, else ``None``. Caller builds the
        combined delta — avoids the previous double-build where this returned a
        delta only for the caller to discard it and rebuild ``[parent, phase]``.
        """
        parent_name = child_phase.parent_phase
        siblings = [
            ph
            for ph in self.phases
            if ph.phase_type == "child" and ph.parent_phase == parent_name
        ]
        if not siblings:
            return None
        if all(self._all_agents_terminal(ph) for ph in siblings):
            parent = (
                self._find_parent_author_phase(name=parent_name)
                if parent_name
                else self._find_parent_author_phase()
            )
            if parent is not None and parent.status == "running":
                # Parent status mirrors its children's agents by priority:
                #   any stopped → stopped (external termination wins)
                #   all failed  → failed (every agent errored)
                #   otherwise   → completed (at least one completed)
                all_child_agents = [a for ph in siblings for a in ph.agents]
                statuses = [a.status for a in all_child_agents]
                if statuses and any(s == "stopped" for s in statuses):
                    parent.status = "stopped"
                elif statuses and all(s == "failed" for s in statuses):
                    parent.status = "failed"
                else:
                    parent.status = "completed"
                self._finalize_running_agents(parent, parent.status)
                # Parent totals are a derived sum over its child cards — refresh
                # after sealing so its completed_agent_count reflects the just-sealed
                # children, not only its own (possibly empty) direct-agent list.
                self._refresh_parent_counts(parent)
                logger.info(
                    "[WF_DBG child] sealed parent phase=%s (all sibling child phases done, status=%s)",
                    parent.name,
                    parent.status,
                )
                return parent
        return None

    def _on_child_phase_declared(self, progress) -> dict:
        parent_name = progress.parent_phase
        parent = (
            self._find_parent_author_phase(name=parent_name)
            if parent_name
            else self._find_parent_author_phase()
        )
        if parent is None and parent_name:
            logger.warning("[WF_DBG child] parent_phase=%s NOT FOUND in phases=%s",
                           parent_name, [p.name for p in self.phases])
        phase_may_run = self._phase_may_run()
        if parent is not None and parent.status == "planned" and phase_may_run:
            parent.status = "running"
        # Resume replays the script's ``workflow()`` calls, re-emitting the same
        # child PHASE events. Reuse the existing child card (by name, which
        # already carries the unique ``▸ {name} #{N}`` display id) instead of
        # appending a duplicate — otherwise every pause/resume cycle grows the
        # phase list by one card per child.
        existing = self._find_child_phase_by_name(progress.phase)
        if existing is not None:
            if phase_may_run and not self._is_terminal_status(existing.status):
                existing.status = "running"
            logger.info(
                "[WF_DBG child] run=%s reuse card=%s parent=%s (resume re-declared)",
                self.id,
                existing.name,
                parent_name,
            )
            if parent is not None:
                return self._build_phases_delta([parent, existing])
            return self._build_phase_delta(existing)
        phase = WorkflowPhaseState(
            id=self._generate_phase_id(progress.phase),
            name=progress.phase,
            phase_type="child",
            parent_phase=parent_name,
            status="running" if phase_may_run else "paused",
        )
        self.phases.append(phase)
        logger.info(
            "[WF_DBG child] run=%s card=%s parent=%s parent_status=%s",
            self.id,
            phase.name,
            parent_name,
            getattr(parent, "status", None),
        )
        if parent is not None:
            return self._build_phases_delta([parent, phase])
        return self._build_phase_delta(phase)

    def _has_live_child_phases(self, parent: WorkflowPhaseState) -> bool:
        """True when ``parent`` owns any child sub-workflow phase not yet terminal."""
        fallback_parent = self._find_parent_author_phase()
        for ph in self.phases:
            if ph.phase_type != "child":
                continue
            if self._is_terminal_status(ph.status):
                continue
            if ph.parent_phase == parent.name:
                return True
            if ph.parent_phase is None and fallback_parent is parent:
                return True
        return False

    def _find_activatable_author_phase(
        self, phase_name: str
    ) -> Optional[WorkflowPhaseState]:
        """Return the first declared author phase awaiting activation or resume."""
        for ph in self.phases:
            if ph.phase_type == "child":
                continue
            if ph.name == phase_name and ph.status in ("planned", "paused"):
                return ph
        return None

    def _can_seal_previous_phase(
        self,
        prev: WorkflowPhaseState,
        target: WorkflowPhaseState,
    ) -> bool:
        """True when ``prev`` is a quiescent running phase safe to seal on transition."""
        if prev is target or prev.status != "running":
            return False
        return self._phase_quiescent(prev) and not self._has_live_child_phases(prev)

    def _on_phase(self, progress: WorkflowProgress) -> Optional[dict[str, Any]]:
        """Handle phase event: fork to child card builder when phase_type="child",
        or activate an already-declared ``planned``/``paused`` author phase card."""
        self._apply_nested_phase(progress, "on_phase")
        if progress.phase_type == "child":
            return self._on_child_phase_declared(progress)
        phase_name = progress.phase
        if not phase_name or not self._phase_may_run():
            return None
        target = self._find_activatable_author_phase(phase_name)
        if target is None:
            logger.info(
                "[WF_DBG WorkflowRunState] id=%s name=%s phase event: %s (ignored, state unchanged)",
                self.id,
                self.name,
                phase_name,
            )
            return None

        target.status = "running"
        if target.iteration is None:
            target.iteration = 1

        sealed: Optional[WorkflowPhaseState] = None
        prev = self._last_phase
        if prev is not None and self._can_seal_previous_phase(prev, target):
            prev.status = self._phase_status_from_agents(prev)
            self._finalize_running_agents(prev, prev.status)
            sealed = prev
            logger.info(
                "[WF_DBG WorkflowRunState] phase %s -> %s (sealed on phase %s)",
                prev.name,
                prev.status,
                phase_name,
            )

        self._last_phase = target
        changed = [sealed, target] if sealed is not None else [target]
        return self._build_phases_delta(changed)

    # -- nested_phase override (shared) --------------------------------------
    @staticmethod
    def _apply_nested_phase(progress: WorkflowProgress, caller: str) -> None:
        if progress.nested_phase:
            logger.debug(
                "[WF_DBG nested] %s phase replaced: %s -> %s",
                caller,
                progress.phase,
                progress.nested_phase,
            )
            progress.phase = progress.nested_phase

    # -- verify round folding (verify_started / verify_settled) --------------
    @staticmethod
    def _verify_group_shares_roster(
        group: WorkflowVerifyGroupState,
        vote_names: "set[str]",
    ) -> bool:
        """True when the group's roster (labels or prior votes) overlaps the settled votes."""
        if set(group.reviewer_labels) & vote_names:
            return True
        prior = {v.get("name") for v in group.votes if v.get("name")}
        return bool(prior & vote_names)

    def _resolve_verify_phase(
        self,
        progress: WorkflowProgress,
    ) -> tuple[WorkflowPhaseState, Optional[WorkflowPhaseState]]:
        """Locate (or create) the phase a verify round belongs to.

        Reuses the agent-flow resolution: child phases match by name, top-level
        phases go through ``_switch_to_phase`` so the previous phase is sealed
        at the moment the verify round begins (a true boundary in the run's
        timeline — the reviewers follow in the same phase).
        """
        phase_name = progress.phase or _UNNAMED_PHASE
        child = self._find_child_phase_by_name(phase_name)
        if child is not None:
            return child, None
        return self._switch_to_phase(phase_name, iteration=progress.phase_iteration)

    def _on_verify_started(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Open a verify round card under the round's phase (reviewers + threshold).

        Round-keyed folding: one card per engine round (``verify_id`` = the
        verify analog of an agent node's agent_id — concurrent same-label
        rounds differ structurally). Legacy events without a verify_id keep the
        label+running folding (a rework loop re-verifying under one label in
        one phase still yields one card per round).
        """
        self._apply_nested_phase(progress, "verify_started")
        label = progress.label or "verify"
        phase, sealed = self._resolve_verify_phase(progress)
        if progress.verify_id:
            group = next(
                (g for g in phase.verify_groups if g.verify_id == progress.verify_id),
                None,
            )
            if group is None:
                group = WorkflowVerifyGroupState(
                    id=f"{phase.id}-verify-{len(phase.verify_groups) + 1}",
                    label=label,
                    verify_id=progress.verify_id,
                    started_at=WorkflowRunState._now_iso(),
                )
                phase.verify_groups.append(group)
        else:
            group = next(
                (
                    g
                    for g in reversed(phase.verify_groups)
                    if g.label == label and g.status != "settled"
                ),
                None,
            )
            if group is None:
                group = WorkflowVerifyGroupState(
                    id=f"{phase.id}-verify-{len(phase.verify_groups) + 1}",
                    label=label,
                    started_at=WorkflowRunState._now_iso(),
                )
                phase.verify_groups.append(group)
        group.status = "running"
        group.reviewers = progress.verify_reviewers
        group.threshold = progress.verify_threshold
        if progress.verify_reviewer_labels is not None:
            group.reviewer_labels = list(progress.verify_reviewer_labels)
        if progress.verify_reviewer_roles is not None:
            group.reviewer_roles = list(progress.verify_reviewer_roles)
        if sealed is not None:
            return self._build_phases_delta([sealed, phase])
        return self._build_phase_delta(phase)

    def _on_verify_settled(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Settle the round's verify group: verdict + per-reviewer votes.

        Idempotent: re-settling the same round overwrites its card (journal
        replay). verdict=None is undecided — kept explicit so the frontend can
        render a "did not adjudicate, retry" hint.

        Round-keyed match first (exact, engine-guaranteed); legacy events fall
        back to label matching (roster/vote-name intersection, then the plain
        latest same-label card).
        """
        self._apply_nested_phase(progress, "verify_settled")
        label = progress.label or "verify"
        phase, sealed = self._resolve_verify_phase(progress)
        group = None
        if progress.verify_id:
            group = next(
                (g for g in phase.verify_groups if g.verify_id == progress.verify_id),
                None,
            )
        if group is None:
            vote_names = {
                v["name"]
                for v in (progress.verify_votes or [])
                if isinstance(v.get("name"), str) and v["name"]
            }
            if vote_names:
                group = None
                for candidate in reversed(phase.verify_groups):
                    if candidate.label == label and self._verify_group_shares_roster(candidate, vote_names):
                        group = candidate
                        break
        if group is None:
            group = next(
                (g for g in reversed(phase.verify_groups) if g.label == label),
                None,
            )
        if group is None:
            # Defensive: settled without a started card (partial replay) —
            # materialize the card directly with the settled data.
            group = WorkflowVerifyGroupState(
                id=f"{phase.id}-verify-{len(phase.verify_groups) + 1}",
                label=label,
                verify_id=progress.verify_id,
                started_at=WorkflowRunState._now_iso(),
            )
            phase.verify_groups.append(group)
        group.status = "settled"
        group.reviewers = progress.verify_reviewers
        group.threshold = progress.verify_threshold
        group.verdict = progress.verify_verdict
        group.votes = list(progress.verify_votes or [])
        if progress.outcome is not None:
            group.outcome = progress.outcome
        group.settled_at = WorkflowRunState._now_iso()
        # The settle may land after the last reviewer's terminal event (the
        # engine aggregates votes once every reviewer returned): re-run the
        # author seal so a fully settled verify phase closes on this event.
        if self._author_phase_sealable(phase, require_settled=True):
            phase.status = self._phase_status_from_agents(phase)
            logger.info(
                "[WF_DBG WorkflowRunState] sealed verify phase=%s (all rounds settled, status=%s)",
                phase.name,
                phase.status,
            )
        if sealed is not None:
            return self._build_phases_delta([sealed, phase])
        return self._build_phase_delta(phase)

    def _on_agent_started(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Add a new agent, entering its phase and sealing the previous one."""
        self._apply_nested_phase(progress, "agent_started")
        # Agent cards follow the run's liveness like phase cards do: an
        # agent_started landing after the run was parked enters paused, so a
        # paused run never shows a running agent. A resume re-emits
        # workflow_started first (it flips the run back to running), so the
        # relaunch path still enters running.
        agent_status = "running" if self._phase_may_run() else "paused"

        def _label() -> str:
            if progress.label:
                return progress.label
            if progress.node_type in ("human", "human_session"):
                return _UNNAMED_HUMAN
            return _UNNAMED_AGENT

        def _agent_id(label: str) -> str:
            if not progress.agent_id:
                logger.warning(
                    "[WF_DBG WorkflowRunState] agent_started missing agent_id for %r; "
                    "generated slug may not match later agent_completed",
                    label,
                )
            return progress.agent_id or self._generate_agent_id(label)

        def _make_state(aid: str, label: str) -> WorkflowAgentState:
            return WorkflowAgentState(
                id=aid, name=label, status=agent_status,
                prompt=progress.prompt, model=progress.model,
                started_at=WorkflowRunState._now_iso(),
                kind="human"
                if progress.node_type in ("human", "human_session")
                else "agent",
                node_type=progress.node_type,
                correlation_id=progress.correlation_id,
                parent_session_id=progress.parent_session_id,
                member_name=progress.member_name,
                agent_type=progress.agent_type,
                agent_template=progress.agent_template,
                display_name=progress.display_name,
            )

        def _reuse_existing(existing: WorkflowAgentState) -> None:
            """Resume path: reactivate a stopped node — do NOT append a duplicate.

            On resume the engine re-emits ``agent_started`` for cache-hit nodes
            with the same ``agent_id`` (the structural, relaunch-stable key).
            Reusing the existing node instead of appending keeps ``agent_count``
            from doubling; its pause-time ``completed_at`` / ``duration_ms``
            stamps are cleared so a running node does not carry stale terminal
            timestamps.
            """
            existing.status = agent_status
            existing.prompt = progress.prompt
            existing.model = progress.model
            existing.agent_type = progress.agent_type
            existing.agent_template = progress.agent_template
            existing.display_name = progress.display_name
            existing.parent_session_id = progress.parent_session_id
            existing.member_name = progress.member_name
            existing.completed_at = None
            existing.duration_ms = None

        def _attach_child(
            child_phase: WorkflowPhaseState, agent_state: WorkflowAgentState
        ) -> dict:
            existing = (
                self._find_agent_in_phase_by_id(child_phase, progress.agent_id)
                if progress.agent_id
                else None
            )
            if existing is not None:
                _reuse_existing(existing)
            else:
                child_phase.agents.append(agent_state)
            phase_may_run = self._phase_may_run()
            if phase_may_run and (
                self._is_terminal_status(child_phase.status) or child_phase.status == "paused"
            ):
                child_phase.status = "running"
                logger.info(
                    "[WF_DBG child] reactivated child phase=%s (new agent arrived)",
                    child_phase.name,
                )
            self._refresh_phase_counts(child_phase)
            parent: Optional[WorkflowPhaseState] = None
            if child_phase.parent_phase:
                parent = self._find_parent_author_phase(name=child_phase.parent_phase)
                if parent is not None:
                    if phase_may_run and (
                        self._is_terminal_status(parent.status) or parent.status == "paused"
                    ):
                        parent.status = "running"
                        logger.info(
                            "[WF_DBG parent] reactivated parent=%s (new agent on child=%s)",
                            parent.name,
                            child_phase.name,
                        )
                    self._refresh_parent_counts(parent)
                    logger.debug(
                        "[WF_DBG parent] parent=%s agent_count=%s (refreshed after child=%s start)",
                        parent.name,
                        parent.agent_count,
                        child_phase.name,
                    )
            self._refresh_run_agent_counts()
            logger.debug("[WF_DBG WorkflowRunState] agent %s -> %s, child_phase=%s",
                         label, agent_status, child_phase.name)
            if parent is not None:
                return self._build_phases_delta([parent, child_phase])
            return self._build_phase_delta(child_phase)

        label = _label()
        agent_id = _agent_id(label)
        agent_state = _make_state(agent_id, label)

        child_phase = self._find_child_phase_by_name(progress.phase or _UNNAMED_PHASE)
        if child_phase is not None:
            return _attach_child(child_phase, agent_state)

        target_phase, sealed_phase = self._switch_to_phase(
            progress.phase or _UNNAMED_PHASE,
            iteration=progress.phase_iteration,
        )
        existing = (
            self._find_agent_in_phase_by_id(target_phase, progress.agent_id)
            if progress.agent_id
            else None
        )
        if existing is not None:
            _reuse_existing(existing)
        else:
            target_phase.agents.append(agent_state)
        self._refresh_phase_counts(target_phase)
        if sealed_phase is not None:
            self._refresh_phase_counts(sealed_phase)
        self._refresh_run_agent_counts()
        logger.info("[WF_DBG WorkflowRunState] agent %s -> %s, phase=%s", label, agent_status, target_phase.name)
        if sealed_phase is not None:
            return self._build_phases_delta([sealed_phase, target_phase])
        return self._build_phase_delta(target_phase)

    def _on_agent_completed(
        self, progress: WorkflowProgress
    ) -> Optional[dict[str, Any]]:
        """Mark an agent as completed with outcome."""
        return self._finalize_agent(
            progress,
            status="completed",
            outcome=progress.outcome,
        )

    def _on_agent_failed(self, progress: WorkflowProgress) -> Optional[dict[str, Any]]:
        """Mark an agent as failed with error."""
        return self._finalize_agent(
            progress,
            status="failed",
            error=progress.text or progress.outcome or "agent failed",
        )

    def _on_agent_activity(
        self, progress: WorkflowProgress
    ) -> Optional[dict[str, Any]]:
        """Append one tool-call / tool-result activity row to the target node.

        Locates the node by ``agent_id`` (resume-stable, distinguishes
        parallel same-label nodes); legacy events without it fall back to the
        latest running same-label node in the phase. A ``tool_result`` with a
        matching ``tool_call_id`` pairs back onto its call row (fills
        ``tool_result_preview``, no second row); an orphan result appends as
        its own ``tool_result`` row, in order. The per-node activity list is
        capped at 200 rows (oldest dropped). The delta carries only the
        touched phase — statuses are untouched by activity.
        """
        self._apply_nested_phase(progress, "agent_activity")
        phase, agent = self._resolve_agent(
            progress.phase or _UNNAMED_PHASE,
            progress.label or "",
            agent_id=progress.agent_id,
            correlation_id=progress.correlation_id,
            iteration=progress.phase_iteration,
        )
        if phase is None or agent is None:
            logger.warning(
                "[WF_DBG WorkflowRunState] agent_activity dropped: "
                "phase=%r label=%r agent_id=%r",
                progress.phase,
                progress.label,
                progress.agent_id,
            )
            return None

        activity_type = progress.activity_type or "tool_call"
        tool_call_id = progress.tool_call_id
        if activity_type == "tool_result" and tool_call_id:
            # Pair back: fill the matching call row's result preview, in order —
            # never append a second row for a matched result.
            for entry in reversed(agent.activity):
                if entry.type == "tool_call" and entry.tool_call_id == tool_call_id:
                    entry.tool_result_preview = progress.content or ""
                    return self._build_phase_delta(phase)

        agent.activity.append(
            WorkflowAgentActivity(
                timestamp=self._now_iso(),
                type=activity_type,
                content=progress.content or "",
                tool_name=progress.tool_name,
                tool_call_id=tool_call_id,
                tool_result_preview=None,
            )
        )
        if len(agent.activity) > _ACTIVITY_RING_CAP:
            # Ring cap: drop the oldest rows so the node list stays bounded.
            del agent.activity[: len(agent.activity) - _ACTIVITY_RING_CAP]
        return self._build_phase_delta(phase)

    def _on_human_prompt(self, progress: WorkflowProgress) -> Optional[dict[str, Any]]:
        """A human turn is now waiting for the person's reply.

        Resolve the node by ``correlation_id`` (HUMAN_PROMPT carries no phase),
        stamp it ``waiting_for_human`` and store the question. No activity is
        appended — the question/answer live on the node itself.
        """
        phase, agent = self._resolve_agent(
            progress.phase or _UNNAMED_PHASE,
            progress.label or "",
            correlation_id=progress.correlation_id,
        )
        if phase is None or agent is None:
            return None
        # A human turn landing while the run is parked must not flip the card
        # to waiting_for_human — same liveness gate as _on_human_replied.
        agent.status = "waiting_for_human" if self._phase_may_run() else "paused"
        agent.correlation_id = progress.correlation_id
        agent.human_prompt = progress.prompt
        logger.info(
            "[WF_DBG WorkflowRunState] agent %s -> %s, phase=%s",
            agent.name, agent.status, phase.name,
        )
        return self._build_phase_delta(phase)

    def _on_human_replied(self, progress: WorkflowProgress) -> Optional[dict[str, Any]]:
        """The person replied to a pending human turn — clear waiting, store answer."""
        phase, agent = self._resolve_agent(
            progress.phase or _UNNAMED_PHASE,
            progress.label or "",
            correlation_id=progress.correlation_id,
        )
        if phase is None or agent is None:
            return None
        # A reply landing while the run is parked must not flip the card back
        # to running — same liveness gate as _on_agent_started.
        agent.status = "running" if self._phase_may_run() else "paused"
        agent.human_reply = progress.answer
        logger.info(
            "[WF_DBG WorkflowRunState] agent %s -> replied, phase=%s",
            agent.name,
            phase.name,
        )
        return self._build_phase_delta(phase)

    def _on_workflow_completed(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Mark workflow as completed (terminal state) and finalize all running phases/agents.

        ``text`` is a term phrase (e.g. "Workflow completed") from the engine;
        ``workflow_name`` carries the script's META name; ``description`` carries
        its META description. Use description for the result summary if available.
        """
        return self._finalize_workflow(
            status="completed",
            result=progress.text or "",
        )

    def _on_workflow_failed(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Mark workflow as failed (terminal state) and finalize all running phases/agents."""
        if progress.budget is not None:
            self.budget = progress.budget
            logger.warning(
                "[WF_DBG budget] run=%s exhausted=%s spent=%s/%s",
                self.id,
                self.budget.get("exhausted") if self.budget else None,
                self.budget.get("spent") if self.budget else None,
                self.budget.get("total") if self.budget else None,
            )
        if progress.workflow_budget is not None:
            self.workflow_budget = progress.workflow_budget
        # Structured exhausted-layer flag from agent-core BudgetExhausted.scope;
        # the frontend keys off this instead of matching error text.
        if progress.budget_exhausted_scope is not None:
            self.budget_exhausted_scope = progress.budget_exhausted_scope
        return self._finalize_workflow(
            status="failed",
            error=progress.text or progress.outcome or "workflow failed",
        )

    def _on_workflow_paused(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Mark workflow as paused (non-terminal, resumable).

        A pause is a control state, not a terminal one: it never stamps
        ``completed_at`` / ``duration_ms`` on the workflow. But the in-flight
        agents ARE stopped by the abort — spec requires agent-level status to
        show ``stopped`` for both pause and stop — so finalize each running /
        waiting agent to ``stopped`` while leaving the phase (and workflow)
        non-terminal so a resume can continue.
        """
        self.status = "paused"
        for phase in self.phases:
            if phase.status == "running":
                phase.status = "paused"
            self._pause_running_agents(phase)
        return self._build_top_level_delta()

    def _on_workflow_stopped(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Mark workflow as stopped (terminal, control outcome — not a failure).

        Reuses ``_finalize_workflow`` like completed/failed: stamps the terminal
        status with completion timestamp, finalizes running phases/agents to
        ``stopped``. No result/error text — a stop is a control decision, not a
        leader failure.

        A session budget hit also arrives as WORKFLOW_STOPPED (terminal, not
        recoverable by script edit) carrying budget fields + the exhausted scope;
        preserve them so the frontend can render the exhausted layer.
        """
        if progress.budget is not None:
            self.budget = progress.budget
        if progress.workflow_budget is not None:
            self.workflow_budget = progress.workflow_budget
        if progress.budget_exhausted_scope is not None:
            self.budget_exhausted_scope = progress.budget_exhausted_scope
        return self._finalize_workflow(status="stopped")

    def _on_log(self, progress: WorkflowProgress) -> dict[str, Any]:
        """Append log text to top-level ``self.logs`` and emit delta with logs.

        Log text is stored at the workflow level only — not routed to any
        agent or phase activity. The returned delta includes ``logs`` at the
        same level as ``phases`` so the frontend receives log updates via the
        ``workflow.updated`` event.
        """
        log_text = progress.text or ""
        self.logs.append(log_text)
        return self._build_log_delta(log_text)

    # --- Delta builders ---

    def _build_log_delta(self, log_text: str) -> dict[str, Any]:
        """Build delta with **incremental** log entry — mirrors ``_build_phases_delta``.

        Only the newly appended log text is included in ``logs``, not the full
        history. The surrounding top-level fields match ``_build_phases_delta``
        so the frontend can merge this delta the same way.
        """
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "agent_count": self.agent_count,
            "completed_agent_count": self.completed_agent_count,
            "started_at": self.started_at,
            "token_count": self.token_count,
            "budget": self.budget,
            "workflow_budget": self.workflow_budget,
            "logs": [log_text],
        }

    def _build_top_level_delta(self) -> dict[str, Any]:
        """Build delta with workflow top-level fields and pre-populated phases."""
        return {
            "id": self.id,
            "name": self.name,
            "summary": self.summary,
            "status": self.status,
            "agent_count": self.agent_count,
            "completed_agent_count": self.completed_agent_count,
            "started_at": self.started_at,
            "token_count": self.token_count,
            "budget": self.budget,
            "workflow_budget": self.workflow_budget,
            "phases": [p.to_dict() for p in self.phases],
            "logs": list(self.logs),
        }

    def _build_phase_delta(self, phase: WorkflowPhaseState) -> dict[str, Any]:
        """Build delta containing only one changed phase (with all its agents)."""
        return self._build_phases_delta([phase])

    def _build_phases_delta(self, phases: list[WorkflowPhaseState]) -> dict[str, Any]:
        """Build delta containing multiple changed phases (each with all its agents)."""
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "agent_count": self.agent_count,
            "completed_agent_count": self.completed_agent_count,
            "started_at": self.started_at,
            "token_count": self.token_count,
            "budget": self.budget,
            "workflow_budget": self.workflow_budget,
            "phases": [p.to_dict() for p in phases],
        }

    def _build_terminal_delta(self) -> dict[str, Any]:
        """Build terminal delta (status=completed/failed) with all phases."""
        result: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "summary": self.summary,
            "status": self.status,
            "agent_count": self.agent_count,
            "completed_agent_count": self.completed_agent_count,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "token_count": self.token_count,
            "budget": self.budget,
            "workflow_budget": self.workflow_budget,
        }
        if self.error:
            result["error"] = self.error
        if self.result:
            result["result"] = self.result
        if self.budget_exhausted_scope is not None:
            result["budget_exhausted_scope"] = self.budget_exhausted_scope
        # Terminal delta includes all phases for completeness
        result["phases"] = [p.to_dict() for p in self.phases]
        result["logs"] = list(self.logs)
        return result

    def to_workflow_run_dict(self) -> dict[str, Any]:
        """Return complete WorkflowRun dict for command.workflows snapshot.

        Structure matches the workflow.updated event's workflow field
        but includes ALL phases and ALL agents (not just deltas).
        """
        self._refresh_run_agent_counts()
        result: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "summary": self.summary,
            "status": self.status,
            "agent_count": self.agent_count,
            "completed_agent_count": self.completed_agent_count,
            "started_at": self.started_at,
            "phases": [p.to_dict() for p in self.phases],
            "logs": list(self.logs),
        }
        if self.completed_at:
            result["completed_at"] = self.completed_at
        if self.duration_ms:
            result["duration_ms"] = self.duration_ms
        if self.error:
            result["error"] = self.error
        if self.result:
            result["result"] = self.result
        # reserved fields — pending upstream token accounting
        result["token_count"] = self.token_count
        result["estimated_token_count"] = self.estimated_token_count
        result["budget"] = self.budget
        result["workflow_budget"] = self.workflow_budget
        # Run attribution: the member currently hosting the run (None = legacy
        # event without team context — the frontend renders no badge).
        result["executor"] = self.executor
        if self.budget_exhausted_scope is not None:
            result["budget_exhausted_scope"] = self.budget_exhausted_scope
        # A disk-restored run with no live controller ticket: the frontend
        # greys its control buttons until a relaunch clears it.
        if self.recovered:
            result["recovered"] = True
        return result
