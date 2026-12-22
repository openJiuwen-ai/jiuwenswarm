# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stage scopes: one LH stage per SwarmFlow worker call.

The workflow never calls ``agent()`` / ``agent_session()`` directly. It goes
through :func:`scoped_agent` / :class:`ScopedSession`, which set a
``ContextVar`` around the native call. SwarmFlow builds the worker inside that
call's task, so the ``long_horizon.stage_scope`` rail provider can read the
scope at build time and hand it to a :class:`~.scope_rail.StageScopeRail`
instance (the agent's inner loop runs in another task and cannot read the
``ContextVar``).

A :class:`CallRecord` collects the real tool events of the call in the native
``chat.tool_call`` / ``chat.tool_result`` shape the LH evidence checks expect.
Single-shot calls count one attempt per worker build; session turns are
counted by the wrapper (their in-turn retries reuse the same avatar and are
recorded as ``attempt=None``).
"""

from __future__ import annotations

import asyncio
import json
import math
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from jiuwenswarm.long_horizon.host.coding import CodingCall

EVENT_SCHEMA_VERSION = "jiuwenswarm/long-horizon-tool-event/v1"
STRUCTURED_OUTPUT_TOOL = "structured_output"

# Tool keep-lists per stage policy. ``None`` keeps every tool.
POLICY_FULL = "full"
POLICY_READ_ONLY = "read_only"
POLICY_NONE = "none"
POLICY_REVIEW = "review"

_POLICY_TOOLS: dict[str, frozenset[str] | None] = {
    POLICY_FULL: None,
    # Matches the LH read-only role (read_file + grep on the frozen S0 view).
    POLICY_READ_ONLY: frozenset({"read_file", "grep"}),
    POLICY_NONE: frozenset(),
    # Manager / Reviewer in a scratch copy: inspect, build and run checks.
    POLICY_REVIEW: frozenset({"read_file", "grep", "glob", "list_files", "bash"}),
}
POLICIES = frozenset(_POLICY_TOOLS)
# Policies whose file tools may only touch paths under the stage root.
PATH_SCOPED_POLICIES = frozenset({POLICY_READ_ONLY, POLICY_NONE, POLICY_REVIEW})


def policy_tools(policy: str) -> frozenset[str] | None:
    """Return the tool keep-list of ``policy`` (``None`` keeps all tools)."""
    if policy not in _POLICY_TOOLS:
        raise ValueError(f"unknown stage policy {policy!r}")
    return _POLICY_TOOLS[policy]


class CallRecord:
    """Tool evidence and turn bookkeeping for one logical LH call.

    Attributes:
        call_id: Run-unique logical call id (also the session identity seen by
            the LH libraries).
        stage: LH stage name.
        turn: Current turn number (1-based once a turn started).
        builds: Worker builds observed for this call (single-shot attempts).
        attempts: Redacted per-build and per-request coding diagnostics.
        worker_started: At least one native invocation was observed.
        worker_stopped: All coding builds exited with no outstanding tool calls.
        failure_reason: Final coding failure classification or the empty string.
        recovery_from: Truncated coding call that triggered incremental execution.
    """

    def __init__(self, call_id: str, stage: str) -> None:
        self.call_id = call_id
        self.stage = stage
        self.turn = 0
        self.builds = 0
        self.coding: CodingCall | None = None
        self.attempts: list[dict[str, Any]] = []
        self.worker_started = False
        self.worker_stopped = False
        self.failure_reason = ""
        self.recovery_from: str | None = None
        self.single_shot = True
        self._sequence = 0
        self._events: list[dict] = []

    @property
    def session_id(self) -> str:
        """Identity reported to the LH libraries as the native session id."""
        return self.call_id

    def begin_turn(self) -> int:
        """Start the next turn and return its number."""
        self.turn += 1
        return self.turn

    def begin_build(self) -> int:
        """Record a worker build; returns the attempt number for single shots."""
        self.builds += 1
        return self.builds

    def current_attempt(self, build_attempt: int) -> int | None:
        """Attempt number for an event (unknown inside session turns)."""
        return build_attempt if self.single_shot else None

    def request_id(self, attempt: int | None) -> str:
        """Request identity of the current turn / attempt."""
        suffix = "unknown" if attempt is None else str(attempt)
        return f"{self.call_id}:t{self.turn}:a{suffix}"

    def add_event(self, event_type: str, payload: dict, *, attempt: int | None) -> dict:
        """Append one native-shaped event and return it."""
        self._sequence += 1
        event = {
            "type": "event",
            "event_type": event_type,
            "schema_version": EVENT_SCHEMA_VERSION,
            "sequence": self._sequence,
            "session_id": self.session_id,
            "request_id": self.request_id(attempt),
            "turn": self.turn,
            "attempt": attempt,
            "payload": payload,
        }
        self._events.append(event)
        return event

    def events(self, *, turn: int | None = None, attempt: int | None = None,
               include_structured_output: bool = False) -> list[dict]:
        """Return recorded events, optionally filtered to one turn / attempt.

        ``structured_output`` submissions are a result channel, not
        investigation evidence; they are excluded unless requested.
        """
        selected = []
        for event in self._events:
            if turn is not None and event.get("turn") != turn:
                continue
            if attempt is not None and event.get("attempt") != attempt:
                continue
            if not include_structured_output and _event_tool_name(event) == STRUCTURED_OUTPUT_TOOL:
                continue
            selected.append(event)
        return selected

    def last_attempt(self) -> int | None:
        """Highest attempt number seen in the current turn."""
        attempts = [event.get("attempt") for event in self._events if event.get("turn") == self.turn]
        numbers = [value for value in attempts if isinstance(value, int)]
        return max(numbers) if numbers else None


def _event_tool_name(event: dict) -> str:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return ""
    info = payload.get("tool_call") or payload.get("tool_result") or {}
    return str(info.get("tool_name") or "") if isinstance(info, dict) else ""


@dataclass(frozen=True)
class StageScope:
    """What one worker call may see and do.

    Attributes:
        run_id: Owning LH run.
        stage: LH stage name (shown in the stage prompt section).
        root: Stage root: shell cwd, project dir for downstream providers and
            the boundary for path-scoped policies.
        policy: One of :data:`POLICIES`.
        allow_structured_output: Keep ``structured_output`` (calls with schema).
        trusted_dirs: Extra directories trusted for this worker only.
        record: Evidence sink of this call.
        extra_tools: Callables returning ``(card, tool)`` pairs to mount
            (e.g. MemGraph query tools for coding stages).
        language: Run language (``cn`` / ``en``) of the stage's model-visible copy.
        bounded_one_shot: A finite LH timeout covers the entire single-shot call and its retries.
    """

    run_id: str
    stage: str
    root: Path
    policy: str
    allow_structured_output: bool
    trusted_dirs: tuple[str, ...]
    record: CallRecord
    extra_tools: tuple[Any, ...] = field(default_factory=tuple)
    language: str = "en"
    bounded_one_shot: bool = False

    def allowed_tools(self) -> frozenset[str] | None:
        """Keep-list for this scope (``None`` keeps every tool)."""
        tools = policy_tools(self.policy)
        if tools is None:
            return None
        extra = {STRUCTURED_OUTPUT_TOOL} if self.allow_structured_output else set()
        return frozenset(tools | extra | set(self.extra_tool_names()))

    def extra_tool_names(self) -> tuple[str, ...]:
        """Names of the stage-specific tools this scope mounts."""
        names = []
        for factory in self.extra_tools:
            name = getattr(factory, "tool_name", None)
            if isinstance(name, str) and name:
                names.append(name)
        return tuple(names)

    @property
    def path_scoped(self) -> bool:
        """Whether file tool paths must stay under :attr:`root`."""
        return self.policy in PATH_SCOPED_POLICIES


_ACTIVE_SCOPE: ContextVar[StageScope | None] = ContextVar("long_horizon_stage_scope", default=None)


@contextmanager
def stage_scope(scope: StageScope) -> Iterator[StageScope]:
    """Make ``scope`` the active stage scope for calls in this block."""
    token = _ACTIVE_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _ACTIVE_SCOPE.reset(token)


def active_scope() -> StageScope | None:
    """Return the stage scope active in the current task, if any."""
    return _ACTIVE_SCOPE.get()


def _facade() -> Any:
    from openjiuwen.agent_teams.workflow.engine import facade

    return facade


async def _bounded(awaitable: Any, timeout: float | None) -> Any:
    if timeout is None:
        return await awaitable
    # Bound the whole call instead of passing ``options.timeout``: the engine
    # retries a timed-out attempt with the same timeout, which would let an LH
    # deadline overrun up to three times. ``asyncio.timeout`` keeps the call in
    # the current task, so the engine's per-scope ordinal owner stays the same.
    async with asyncio.timeout(timeout):
        return await awaitable


def _scope_for(run: Any, *, stage: str, root: Path, policy: str, allow_structured_output: bool,
               record: CallRecord, trusted_dirs: tuple[str, ...], extra_tools: tuple[Any, ...],
               timeout: float | None = None) -> StageScope:
    if policy not in POLICIES:
        raise ValueError(f"unknown stage policy {policy!r}")
    return StageScope(
        run_id=str(getattr(run, "run_id", "")),
        stage=stage,
        root=Path(root),
        policy=policy,
        allow_structured_output=allow_structured_output,
        trusted_dirs=tuple(trusted_dirs),
        record=record,
        extra_tools=tuple(extra_tools),
        language=str(getattr(run, "language", "en") or "en"),
        bounded_one_shot=record.single_shot and timeout is not None and 0 < timeout < math.inf,
    )


def epoch_label(run: Any, label: str) -> str:
    """The SwarmFlow label of a call; a resumed epoch gets its own.

    The label is part of the SwarmFlow journal signature, so no call of a
    resumed epoch can replay a cached result of the interrupted epoch: every
    stage that runs again runs live (finished stages are skipped by the flow).
    """
    epoch = int(getattr(run, "epoch", 1) or 1)
    return label if epoch <= 1 else f"{label} [resume {epoch - 1}]"


async def scoped_agent(run: Any, *, stage: str, prompt: str, root: Path, policy: str,
                       schema: Any = None, phase: str | None = None, label: str | None = None,
                       timeout: float | None = None, trusted_dirs: tuple[str, ...] = (),
                       extra_tools: tuple[Any, ...] = (), coding: bool = False,
                       record: CallRecord | None = None) -> tuple[Any, CallRecord]:
    """Run one single-shot native worker call inside a stage scope.

    Args:
        run: The LH run context (provides ``run_id`` and call ids).
        stage: LH stage name.
        prompt: The worker prompt.
        root: Stage root directory.
        policy: Stage tool policy.
        schema: Optional structured-output schema (adds ``structured_output``).
        phase: SwarmFlow progress phase.
        label: SwarmFlow label; defaults to the call id.
        timeout: Total seconds for the call (all engine attempts included).
        trusted_dirs: Extra trusted directories for this worker.
        extra_tools: Stage-specific tool factories to mount.
        coding: Apply the coding-only round limit and model overrides.
        record: Preallocated record for callers that need evidence on timeout.

    Returns:
        ``(result, record)`` where ``result`` is what ``agent()`` returned
        (``None`` when the engine gave up) and ``record`` holds the evidence.
    """
    if record is None:
        record = CallRecord(run.next_call_id(stage), stage)
    if coding:
        record.coding = CodingCall(run, record, timeout)
    scope = _scope_for(run, stage=stage, root=root, policy=policy, allow_structured_output=schema is not None,
                       record=record, trusted_dirs=trusted_dirs, extra_tools=extra_tools, timeout=timeout)
    with stage_scope(scope):
        record.begin_turn()
        invocation = _facade().agent(prompt, label=epoch_label(run, label or record.call_id), phase=phase, schema=schema)
        if record.coding is not None:
            result = await record.coding.invoke(invocation)
        else:
            result = await _bounded(invocation, timeout)
    return result, record


class ScopedSession:
    """A SwarmFlow ``agent_session`` pinned to one stage scope.

    The avatar is built on the first live turn inside the scope; later turns
    reuse it, so the stage root, policy and tools stay fixed for the session
    (the LH libraries continue a session only with an identical identity).
    """

    def __init__(self, run: Any, *, stage: str, root: Path, policy: str,
                 phase: str | None = None, label: str | None = None,
                 trusted_dirs: tuple[str, ...] = (), extra_tools: tuple[Any, ...] = ()) -> None:
        self.record = CallRecord(run.next_call_id(stage), stage)
        self.record.single_shot = False
        # A session's tool surface is fixed when its avatar is built; keep the
        # submission tool available because any later turn may ask for a schema.
        self._scope = _scope_for(run, stage=stage, root=root, policy=policy, allow_structured_output=True,
                                 record=self.record, trusted_dirs=trusted_dirs, extra_tools=extra_tools)
        self._session = _facade().agent_session(label=epoch_label(run, label or self.record.call_id), phase=phase)
        self.closed = False

    @property
    def scope(self) -> StageScope:
        """The pinned stage scope."""
        return self._scope

    async def send(self, prompt: str, *, schema: Any = None, timeout: float | None = None) -> Any:
        """Send one turn; returns the turn result (``None`` when it failed)."""
        if self.closed:
            raise RuntimeError(f"session {self.record.call_id} is closed")
        with stage_scope(self._scope):
            self.record.begin_turn()
            return await _bounded(self._session.send(prompt, schema=schema), timeout)

    async def aclose(self) -> None:
        """Close the backing avatar session (idempotent)."""
        if self.closed:
            return
        self.closed = True
        await self._session.aclose()


def render_events_json(events: list[dict]) -> str:
    """Serialize events for run records (stable key order)."""
    return json.dumps(events, ensure_ascii=False, sort_keys=True, default=str)


__all__ = [
    "CallRecord",
    "PATH_SCOPED_POLICIES",
    "POLICIES",
    "POLICY_FULL",
    "POLICY_NONE",
    "POLICY_READ_ONLY",
    "POLICY_REVIEW",
    "STRUCTURED_OUTPUT_TOOL",
    "ScopedSession",
    "epoch_label",
    "StageScope",
    "active_scope",
    "policy_tools",
    "render_events_json",
    "scoped_agent",
    "stage_scope",
]
