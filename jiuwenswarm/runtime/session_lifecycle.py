# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transport-neutral Session lifecycle facts and participant registry."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.runtime.session.model import (
    ExecutionLifecycleContext,
    SessionLifecycleContext,
)


class SessionKind(str, Enum):
    """Stable business kind used by lifecycle participants."""

    AGENT = "agent"
    TEAM = "team"


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionDescriptor:
    """Transport-neutral persisted Session identity and routing metadata."""

    session_id: str
    channel_id: str
    mode: str
    work_mode: str
    project_id: str = ""
    project_dir: str = ""
    user_id: str = ""


@dataclass(frozen=True, slots=True)
class SessionLifecycleTarget:
    """Resolved identity shared by activity, run-end and delete events."""

    descriptor: SessionDescriptor
    kind: SessionKind
    team_name: str = ""


@dataclass(frozen=True, slots=True)
class SessionInputIntentEvent:
    """A user intends to continue the Session, independent of any consumer."""

    target: SessionLifecycleTarget
    has_history: bool = False
    view_id: str = ""
    intent_id: str = ""


@dataclass(frozen=True, slots=True)
class SessionForegroundEvent:
    target: SessionLifecycleTarget
    view_id: str
    visible: bool
    has_history: bool = False


@dataclass(frozen=True, slots=True)
class SessionExecutionEvent:
    target: SessionLifecycleTarget
    request_id: str
    has_history: bool = False


@dataclass(frozen=True, slots=True)
class SessionExecutionFinishedEvent:
    target: SessionLifecycleTarget
    request_id: str
    succeeded: bool


@dataclass(frozen=True, slots=True)
class SessionInactiveEvent:
    target: SessionLifecycleTarget


class SessionRunEndReason(str, Enum):
    """Host-owned reasons matching Claude Mods session.end."""

    CLEAR = "clear"
    RESUME = "resume"
    LOGOUT = "logout"
    PROMPT_INPUT_EXIT = "prompt_input_exit"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class SessionRunEndEvent:
    """One quiesced Runtime session generation, independent of history deletion."""

    target: SessionLifecycleTarget
    generation: int
    reason: SessionRunEndReason


class SessionRunEndParticipant(Protocol):
    async def session_run_ended(self, event: SessionRunEndEvent) -> None:
        ...


class SessionInputIntentDisposition(str, Enum):
    SCHEDULED = "scheduled"
    NOT_NEEDED = "not_needed"


class SessionActivityParticipant(Protocol):
    async def session_input_intent(
        self,
        event: SessionInputIntentEvent,
    ) -> SessionInputIntentDisposition:
        ...

    async def foreground_changed(self, event: SessionForegroundEvent) -> None:
        ...

    async def execution_started(self, event: SessionExecutionEvent) -> None:
        ...

    def execution_finished(self, event: SessionExecutionFinishedEvent) -> None:
        ...

    async def session_inactive(self, event: SessionInactiveEvent) -> None:
        ...


class SessionForegroundParticipant(Protocol):
    """Observe committed view transitions without changing other activity APIs."""

    async def foreground_changed(self, event: SessionForegroundEvent) -> None:
        ...


class SessionDeleteParticipant(Protocol):
    @property
    def name(self) -> str:
        ...

    async def before_delete(self, target: SessionLifecycleTarget) -> None:
        ...

    async def release_resources(self, target: SessionLifecycleTarget) -> None:
        ...

    async def delete_failed(
        self,
        target: SessionLifecycleTarget,
        *,
        destructive_started: bool,
    ) -> None:
        ...

    async def delete_committed(self, target: SessionLifecycleTarget) -> None:
        ...


class RuntimeParticipantRegistry:
    """Compose fixed host lifecycle observers with replaceable derived ones.

    Args:
        host_delete: Runtime-lifetime observers unaffected by dynamic provider
            publication, suspension or lease release. They run before the
            replaceable delete participants.
        host_run_end: Runtime-lifetime observers of quiesced session runs,
            independent of dynamic activity and delete provider publication.
    """

    def __init__(
        self,
        *,
        host_delete: tuple[SessionDeleteParticipant, ...] = (),
        host_run_end: tuple[SessionRunEndParticipant, ...] = (),
    ) -> None:
        self._host_delete = tuple(host_delete)
        self._host_run_end = tuple(host_run_end)
        self._host_foreground: tuple[SessionForegroundParticipant, ...] = ()
        self._activity: tuple[SessionActivityParticipant, ...] = ()
        self._delete: tuple[SessionDeleteParticipant, ...] = ()
        self._targets: dict[str, SessionLifecycleTarget] = {}

    def replace_session_participants(
        self,
        *,
        activity: tuple[SessionActivityParticipant, ...],
        delete: tuple[SessionDeleteParticipant, ...],
    ) -> None:
        self._activity = tuple(activity)
        self._delete = tuple(delete)

    def snapshot_activity(self) -> tuple[SessionActivityParticipant, ...]:
        return self._activity

    def register_host_run_end(self, participant: SessionRunEndParticipant) -> None:
        """Keep run-end observers outside replaceable activity/delete providers."""
        if not any(current is participant for current in self._host_run_end):
            self._host_run_end += (participant,)

    def snapshot_run_end(self) -> tuple[SessionRunEndParticipant, ...]:
        return self._host_run_end

    def register_host_foreground(self, participant: SessionForegroundParticipant) -> None:
        """Register a Runtime-lifetime observer unaffected by provider toggles."""
        if not any(current is participant for current in self._host_foreground):
            self._host_foreground += (participant,)

    def snapshot_foreground(self) -> tuple[SessionForegroundParticipant, ...]:
        """Compose fixed view observers with replaceable activity participants."""
        return self._host_foreground + self._activity

    def snapshot_delete(self) -> tuple[SessionDeleteParticipant, ...]:
        return self._host_delete + self._delete

    def remember_target(self, target: SessionLifecycleTarget) -> None:
        self._targets[target.descriptor.session_id] = target

    def target(self, session_id: str) -> SessionLifecycleTarget | None:
        return self._targets.get(session_id)

    def forget_target(self, session_id: str) -> None:
        self._targets.pop(session_id, None)

    def clear_targets(self) -> None:
        self._targets.clear()


class RuntimeResourceLease(Protocol):
    async def release(self) -> None:
        ...


class SessionRuntimeLifecyclePort(Protocol):
    """Define Team-domain lifecycle actions orchestrated by AgentRuntime."""

    async def remove_response_waiter(
        self,
        context: ExecutionLifecycleContext,
        *,
        reason: str,
    ) -> None:
        """Remove the response waiter owned by the current request."""
        ...

    async def pause_session(
        self,
        context: SessionLifecycleContext,
        *,
        reason: str,
        channel_id: str | None = None,
        expected_request_ids: frozenset[str] | None = None,
    ) -> Any:
        """Return structured pause result (or legacy bool) for one Team generation."""
        ...

    async def stop_session(
        self,
        context: SessionLifecycleContext,
        *,
        reason: str,
    ) -> bool:
        """Return whether one Team Session generation was stopped."""
        ...

    def begin_request_stop(
        self,
        session_id: str,
    ) -> None:
        """Hold new team input until the caller's pause teardown finishes."""
        ...

    def end_request_stop(
        self,
        session_id: str,
    ) -> None:
        """Release one ``begin_request_stop`` hold for the session."""
        ...

    async def publish_member_permission_retired(
        self, session_id: str, *, generation: int, delivery: AgentRequest, control_id: str,
    ) -> None:
        """Publish the exact successfully retired Team Smart control identity."""
        ...

    async def publish_pause_completed(
        self,
        session_id: str,
        *,
        generation: int | None,
        channel_id: str | None = None,
    ) -> None:
        """Publish pause completion through surviving Session observers."""
        ...

    def is_running(self, context: SessionLifecycleContext) -> bool:
        """Return whether one Team generation owns active work."""
        ...


__all__ = [
    "SessionRunEndEvent",
    "SessionRunEndParticipant",
    "SessionRunEndReason",
    "RuntimeParticipantRegistry",
    "RuntimeResourceLease",
    "SessionRuntimeLifecyclePort",
    "SessionActivityParticipant",
    "SessionDeleteParticipant",
    "SessionDescriptor",
    "SessionExecutionEvent",
    "SessionExecutionFinishedEvent",
    "SessionForegroundEvent",
    "SessionForegroundParticipant",
    "SessionInactiveEvent",
    "SessionInputIntentDisposition",
    "SessionInputIntentEvent",
    "SessionKind",
    "SessionLifecycleTarget",
]
