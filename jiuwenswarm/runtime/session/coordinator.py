# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Product-level Session lifecycle and execution coordinator."""

from __future__ import annotations

import asyncio
import gc
import inspect
import logging
import os
import uuid
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, TypeVar

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.runtime.events import RuntimeEvent

logger = logging.getLogger(__name__)

from jiuwenswarm.runtime.session.execution_registry import SessionExecutionRegistry
from jiuwenswarm.runtime.session.model import (
    AnswerInFlightError,
    CancelExecutionResult,
    CloseSessionResult,
    NoControlTargetError,
    RuntimeSessionSnapshot,
    RuntimeSessionState,
    SessionCloseTimeoutError,
    SessionExecutionEndedError,
    SessionExecutionHandle,
    SessionExecutionSnapshot,
    SessionExecutionState,
    SessionLifecycleContext,
    SessionPersistencePolicy,
    SessionWorkKind,
    TeamExecutionContext,
    TeamExecutionDetails,
    TeamWaiterKind,
)
from jiuwenswarm.runtime.session.work_scheduler import SessionWorkScheduler
from jiuwenswarm.runtime.session_input import SessionInputRejectedError, SessionInputTargetError

T = TypeVar("T")

_TEAM_WORK_KINDS = {
    SessionWorkKind.TEAM_REQUEST,
    SessionWorkKind.TEAM_CONTROL,
    SessionWorkKind.TEAM_BACKGROUND,
}


def _cancel_await_chain(task: asyncio.Task[Any] | None) -> str:
    """Describe suspended Python frames without logging locals or payloads."""
    if task is None:
        return "no_task"
    parts: list[str] = []
    try:
        current = task.get_coro()
        for _ in range(32):
            if inspect.iscoroutine(current):
                frame, child = current.cr_frame, current.cr_await
            elif inspect.isasyncgen(current):
                frame, child = current.ag_frame, current.ag_await
            elif inspect.isgenerator(current):
                frame, child = current.gi_frame, current.gi_yieldfrom
            elif type(current).__name__ in ("async_generator_asend", "async_generator_athrow"):
                # Native async generator wrappers expose no public await link.
                child = next((obj for obj in gc.get_referents(current) if inspect.isasyncgen(obj)), None)
                if child is None:
                    parts.append(type(current).__name__)
                    break
                current = child
                continue
            else:
                parts.append(type(current).__name__)
                break
            if frame is None:
                parts.append("closed")
                break
            code = frame.f_code
            parts.append(f"{os.path.basename(code.co_filename)}:{frame.f_lineno}:{code.co_name}")
            if child is None:
                break
            current = child
        else:
            parts.append("...")
    except Exception:
        # Diagnostics must never change cancellation handling.
        parts.append("unavailable")
    return " -> ".join(parts)


@dataclass(slots=True)
class _Delivery:
    answered: frozenset[str]
    settled: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class _SessionRecord:
    session_id: str
    channel_id: str
    persistence_policy: SessionPersistencePolicy
    generation: int
    state: RuntimeSessionState = RuntimeSessionState.READY
    control_ready: asyncio.Event = field(default_factory=asyncio.Event)
    deliveries: dict[str, _Delivery] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.control_ready.set()


@dataclass(slots=True)
class _StreamItem:
    value: Any = None
    error: BaseException | None = None
    done: bool = False


class RuntimeSessionCoordinator:
    """Owns ephemeral execution state, not durable Session metadata/history."""

    def __init__(
        self,
        *,
        registry: SessionExecutionRegistry | None = None,
        scheduler: SessionWorkScheduler | None = None,
        cancel_timeout: float = 5.0,
        stream_buffer_size: int = 64,
    ) -> None:
        self._registry = registry or SessionExecutionRegistry()
        self._scheduler = scheduler or SessionWorkScheduler()
        self._cancel_timeout = cancel_timeout
        self._stream_buffer_size = max(1, stream_buffer_size)
        self._sessions: dict[str, _SessionRecord] = {}
        self._generations: dict[str, int] = {}
        self._accepting = True
        self._lock = asyncio.Lock()
        # 执行 id → 该 run 的消费者队列。取消"尚未运行的执行"时，producer 永不
        # 启动、终止项无人投递，消费者会在 queue.get() 上挂死（dispatch 僵尸，
        # R-088 族的启动窗口变体）——由 cancel_execution 直接投递终止项唤醒。
        self._stream_queues: dict[str, asyncio.Queue] = {}

    async def register_session(
        self,
        session_id: str,
        channel_id: str,
        persistence_policy: SessionPersistencePolicy = SessionPersistencePolicy.PERSISTENT,
    ) -> RuntimeSessionSnapshot:
        normalized = str(session_id).strip()
        if not normalized:
            raise ValueError("session_id is required")
        async with self._lock:
            if not self._accepting:
                raise RuntimeError("session coordinator is closed")
            current = self._sessions.get(normalized)
            if current is None or current.state is RuntimeSessionState.CLOSED:
                generation = self._generations.get(normalized, 0) + 1
                self._generations[normalized] = generation
                current = _SessionRecord(
                    session_id=normalized,
                    channel_id=channel_id or "default",
                    persistence_policy=persistence_policy,
                    generation=generation,
                )
                self._sessions[normalized] = current
            else:
                current.channel_id = channel_id or current.channel_id
                current.persistence_policy = persistence_policy
            return self._snapshot(current)

    async def run_unary(
        self,
        session_id: str,
        request_id: str,
        work_kind: SessionWorkKind,
        operation: Callable[[], Awaitable[T]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        wait_for_terminal: bool = False,
        timeout_scope: asyncio.Timeout | None = None,
        timeout_error: str = "execution deadline exceeded",
        team: TeamExecutionDetails | None = None,
        control_outcome: Callable[[T], bool | None] | None = None,
        channel_id: str = "default",
        permission_delivery: AgentRequest | None = None,
    ) -> T:
        """Run owned work, retaining a Team question when its delivery is rejected."""
        record = self._require_open_session(session_id)
        team_target = None
        if work_kind is SessionWorkKind.TEAM_CONTROL and team is not None and team.control_id:
            team_target = self._control_target(record, (team.control_id,))
        handle = self._new_execution(
            record, request_id, work_kind, team=team,
            channel_id=permission_delivery.channel_id if permission_delivery else channel_id,
        )
        handle.permission_delivery = permission_delivery
        handle.retain_owner_task = wait_for_terminal
        value = await self._run_unary(
            record,
            handle,
            operation,
            interaction_ids,
            wait_for_terminal=wait_for_terminal,
            timeout_scope=timeout_scope,
            timeout_error=timeout_error,
            control_outcome=control_outcome,
        )
        if team_target is not None and handle.state not in {
            SessionExecutionState.FAILED, SessionExecutionState.CANCELLED,
        }:
            parent, control_id = team_target
            if parent.team is not None:
                self._answered(parent, frozenset({control_id}), was_waiting=False)
                self._refresh_session_state(record)
        return value

    def submit_unary(
        self,
        session_id: str,
        request_id: str,
        work_kind: SessionWorkKind,
        operation: Callable[[], Awaitable[T]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
    ) -> SessionExecutionSnapshot:
        """Queue owned work and return before the operation completes."""
        record = self._require_open_session(session_id)
        existing = self._registry.select(
            session_id=session_id,
            request_id=request_id,
            generation=record.generation,
        )
        if existing:
            if existing[-1].work_kind is not work_kind:
                raise ValueError(
                    f"request_id already belongs to {existing[-1].work_kind.value}"
                )
            return existing[-1].snapshot()
        handle = self._new_execution(record, request_id, work_kind)

        async def submitted() -> None:
            if work_kind is SessionWorkKind.SESSION_MESSAGE:
                await record.control_ready.wait()
            await self._run_unary(record, handle, operation, interaction_ids)

        task = asyncio.create_task(submitted())
        handle.task = task
        task.add_done_callback(self._consume_task)
        return handle.snapshot()

    async def _run_unary(
        self,
        record: _SessionRecord,
        handle: SessionExecutionHandle,
        operation: Callable[[], Awaitable[T]],
        interaction_ids: Callable[[T], frozenset[str]] | None,
        *,
        wait_for_terminal: bool = False,
        timeout_scope: asyncio.Timeout | None = None,
        timeout_error: str = "execution deadline exceeded",
        control_outcome: Callable[[T], bool | None] | None = None,
    ) -> T:
        async def tracked() -> T:
            self._registry.mark_running(handle)
            record.state = RuntimeSessionState.ACTIVE
            try:
                value = await operation()
            except asyncio.CancelledError as exc:
                timed_out = timeout_scope is not None and timeout_scope.expired()
                self._registry.mark_terminal(
                    handle,
                    (
                        SessionExecutionState.FAILED
                        if timed_out
                        else SessionExecutionState.CANCELLED
                    ),
                    error=timeout_error if timed_out else exc,
                )
                raise
            except BaseException as exc:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.FAILED, error=exc
                )
                raise
            else:
                if timeout_scope is not None and timeout_scope.expired():
                    self._registry.mark_terminal(
                        handle,
                        SessionExecutionState.FAILED,
                        error=timeout_error,
                    )
                    raise TimeoutError(timeout_error)
                if (
                    handle.work_kind is SessionWorkKind.TEAM_CONTROL
                    and control_outcome is not None
                    and control_outcome(value) is False
                ):
                    self._registry.mark_terminal(
                        handle, SessionExecutionState.FAILED,
                        error="Team control delivery was rejected",
                    )
                    return value
                if interaction_ids is not None and not (
                    handle.team is not None and handle.team.observation_only
                ):
                    self._registry.mark_awaiting_control(handle, interaction_ids(value))
                if handle.waiting_control_ids:
                    self._registry.mark_waiting(handle)
                else:
                    self._registry.mark_terminal(
                        handle, SessionExecutionState.SUCCEEDED
                    )
                return value
            finally:
                self._refresh_session_state(record)

        try:
            if handle.work_kind.scheduled:
                return await self._scheduler.submit_and_wait(handle, tracked)
            handle.task = asyncio.current_task()
            if handle.retain_owner_task and handle.task is not None:
                handle.task.add_done_callback(
                    lambda task: self._registry.release_owner_task(handle, task)
                )
            value = await tracked()
            if wait_for_terminal and not handle.state.terminal:
                handle.task = asyncio.current_task()
                await handle.terminal_event.wait()
                if handle.state is SessionExecutionState.CANCELLED:
                    raise asyncio.CancelledError(handle.error or "execution cancelled")
                if handle.state is SessionExecutionState.FAILED:
                    raise RuntimeError(handle.error or "execution failed")
            return value
        except asyncio.CancelledError:
            handle.cancellation_requested = True
            if handle.work_kind.scheduled:
                await self._scheduler.cancel_handles(
                    [handle], wait_timeout=self._cancel_timeout
                )
            if not handle.state.terminal:
                timed_out = timeout_scope is not None and timeout_scope.expired()
                self._registry.mark_terminal(
                    handle,
                    (
                        SessionExecutionState.FAILED
                        if timed_out
                        else SessionExecutionState.CANCELLED
                    ),
                    error=timeout_error if timed_out else None,
                )
            await self._cancel_descendants(handle)
            self._refresh_session_state(record)
            raise
        except BaseException:
            await self._cancel_descendants(handle)
            raise
        finally:
            if (
                not handle.work_kind.scheduled
                and not handle.retain_owner_task
                and handle.task is asyncio.current_task()
            ):
                handle.task = None

    def record_interaction(
        self, session_id: str, request_id: str, control_ids: frozenset[str],
        *, on_execution: Callable[[SessionExecutionSnapshot], None] | None = None,
    ) -> bool:
        """Associate an interaction emitted inside an owned callback execution."""
        record = self._sessions.get(session_id)
        if record is None or record.state is not RuntimeSessionState.ACTIVE:
            return False
        for handle in self._registry.select(
            session_id=session_id,
            request_id=request_id,
            generation=record.generation,
            active_only=True,
        ):
            if handle.state is SessionExecutionState.RUNNING:
                self._registry.mark_awaiting_control(handle, control_ids)
                self._refresh_control_gate(record)
                if on_execution is not None:
                    on_execution(handle.snapshot())
                return True
        return False

    def bind_agent(self, session_id: str, request_id: str, agent: Any) -> None:
        record = self._sessions.get(session_id)
        if record is None:
            return
        for handle in self._registry.select(
            session_id=session_id,
            request_id=request_id,
            generation=record.generation,
            active_only=True,
        ):
            handle.agent = agent

    def control_target_agent(self, session_id: str, answered: tuple[str, ...]) -> Any:
        record = self._sessions.get(session_id)
        if record is None or record.state is RuntimeSessionState.CLOSED:
            return None
        target = self._control_target(record, answered)
        return target[0].agent if target is not None else None

    async def deliver_control(
        self,
        session_id: str,
        answered: tuple[str, ...],
        operation: Callable[[], Awaitable[T]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        on_execution: Callable[[SessionExecutionSnapshot], None] | None = None,
    ) -> T:
        """Deliver input to the running Session work without joining its lane."""
        record, parent, request_id = await self._claim_control_parent(
            session_id, answered, duplicate="control input is already being delivered"
        )
        claimed = parent.waiting_control_ids
        try:
            handle = self._new_execution(
                record,
                request_id,
                SessionWorkKind.CONTROL_INPUT,
                parent_execution_id=parent.execution_id,
            )
            handle.answered_control_ids = frozenset(answered)
            parent_was_waiting = (
                parent.state is SessionExecutionState.WAITING_FOR_CONTROL
            )
            if parent_was_waiting:
                self._registry.resume_waiting(parent)
            handle.task = asyncio.current_task()
            self._registry.mark_running(handle)
            try:
                if on_execution is not None:
                    on_execution(handle.snapshot())
                value = await operation()
            except asyncio.CancelledError as exc:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.CANCELLED, error=exc
                )
                if parent_was_waiting and not parent.state.terminal:
                    self._registry.mark_waiting(parent)
                raise
            except BaseException as exc:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.FAILED, error=exc
                )
                if parent_was_waiting and not parent.state.terminal:
                    self._registry.mark_waiting(parent)
                raise

            if (
                parent.state.terminal
                or self._sessions.get(session_id) is not record
                or record.state in {
                    RuntimeSessionState.QUIESCING,
                    RuntimeSessionState.CLOSED,
                }
            ):
                self._registry.mark_terminal(
                    handle, SessionExecutionState.CANCELLED
                )
                raise SessionExecutionEndedError(
                    "control input arrived after its execution ended: "
                    f"session={session_id} request={request_id}"
                )

            control_ids = interaction_ids(value) if interaction_ids is not None else frozenset()
            if control_ids and self._ancestor_of_kind(parent, SessionWorkKind.SESSION_MESSAGE) is None:
                claimed = frozenset(answered) | control_ids
            heartbeat_root = self._ancestor_of_kind(parent, SessionWorkKind.HEARTBEAT)
            if control_ids and heartbeat_root is not None:
                parent.waiting_control_ids -= claimed
                self._registry.mark_awaiting_control(heartbeat_root, control_ids)
                self._registry.mark_waiting(heartbeat_root)
                self._registry.mark_terminal(handle, SessionExecutionState.SUCCEEDED)
            else:
                self._answered(parent, claimed, was_waiting=parent_was_waiting)
            if control_ids and heartbeat_root is None:
                self._registry.mark_awaiting_control(handle, control_ids)
                self._registry.mark_waiting(handle)
            elif not control_ids:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.SUCCEEDED
                )
            return value
        finally:
            self._release_control_parent(record, parent)
            self._refresh_session_state(record)

    def has_control_target(self, session_id: str, request_id: str) -> bool:
        """Return whether control input can resume a live Session execution."""
        record = self._sessions.get(session_id)
        if record is None or record.state is RuntimeSessionState.CLOSED:
            return False
        return self._is_control_claimed(
            record, request_id
        ) or self._control_parent(record, request_id) is not None

    def retain_web_approval(self, session_id: str, entry: dict) -> None:
        """Bind a failed snapshot write to the live execution that emitted the pause."""
        record = self._sessions.get(session_id)
        card = entry["card"]
        owner = self._control_parent(record, card["request_id"]) if record else None
        if owner is not None and self._in_execution_lineage(owner, card["execution_id"]):
            identity = {key: card[key] for key in ("source", "execution_id", "request_id", "interrupt_id")}
            owner.local_web_approvals[card["request_id"]] = {**entry, "card": identity}

    def local_web_approval(self, session_id: str, control_id: str) -> dict | None:
        """Never reuse a fallback from an earlier execution or an answer in flight."""
        record = self._sessions.get(session_id)
        if record is None or self._is_control_claimed(record, control_id):
            return None
        owner = self._control_parent(record, control_id)
        return owner.local_web_approvals.get(control_id) if owner else None

    def recoverable_control(
        self, session_id: str, request_id: str, execution_id: str,
    ) -> SessionExecutionSnapshot | None:
        """Resolve an unclaimed control only within its proven execution lineage."""
        record = self._sessions.get(session_id)
        if record is None or record.state in {RuntimeSessionState.CLOSED, RuntimeSessionState.QUIESCING}:
            return None
        if self._is_control_claimed(record, request_id):
            return None
        owner = self._control_parent(record, request_id)
        if owner is None or owner.execution_id in record.deliveries:
            return None
        return owner.snapshot() if self._in_execution_lineage(owner, execution_id) else None

    def retire_team_permission_control(
        self, session_id: str, generation: int, execution_id: str, control_id: str,
    ) -> tuple[str, AgentRequest | None] | None:
        """Remove one validated Team control and return its original delivery identity."""
        record = self._sessions.get(session_id)
        if (record is None or record.generation != generation
                or record.state in {RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED}):
            return None
        owner = self._control_parent(record, control_id)
        if owner is None or owner.team is None:
            return None
        if not self._in_execution_lineage(owner, execution_id) or self._is_control_claimed(record, control_id):
            return None
        self._answered(owner, frozenset({control_id}), was_waiting=False)
        self._refresh_control_gate(record)
        self._refresh_session_state(record)
        delivery = owner.permission_delivery
        if delivery and delivery.channel_id != owner.channel_id:
            delivery = None
        return owner.execution_id, delivery

    def _in_execution_lineage(self, owner: SessionExecutionHandle, execution_id: str) -> bool:
        ancestor = owner
        while (
            ancestor is not None
            and ancestor.session_id == owner.session_id
            and ancestor.generation == owner.generation
        ):
            if ancestor.execution_id == execution_id:
                return True
            ancestor = self._registry.get(ancestor.parent_execution_id) if ancestor.parent_execution_id else None
        return False

    def waiting_interactions(self, session_id: str, request_id: str) -> frozenset[str]:
        """Every interaction the execution an answer to ``request_id`` resumes waits on."""
        record = self._sessions.get(session_id)
        if record is None or record.state is RuntimeSessionState.CLOSED:
            return frozenset()
        parent = self._control_parent(record, request_id)
        return parent.waiting_control_ids if parent is not None else frozenset()

    def unanswered_interactions(self, session_id: str) -> frozenset[str]:
        """What the Session's executions wait on, less what an answer being delivered names."""
        record = self._sessions.get(session_id)
        if record is None or record.state is RuntimeSessionState.CLOSED:
            return frozenset()
        handles = self._registry.select(session_id=session_id, generation=record.generation, active_only=True)
        waiting = frozenset().union(*(handle.waiting_control_ids for handle in handles))
        return waiting.difference(*(delivery.answered for delivery in record.deliveries.values()))

    def answered_interaction(self, session_id: str, request_id: str) -> bool:
        """Retire a control whose answer reached it outside control delivery.

        ``unanswered_interactions`` reports what live executions wait on less what
        a delivery in flight answers; only ``deliver_control`` retires that
        bookkeeping. An answer arriving on another route must retire its own
        entry, otherwise the paused question is reported as still unanswered and
        re-sent to every client that binds the Session again.
        """
        control_id = str(request_id or "").strip()
        record = self._sessions.get(session_id)
        if not control_id or record is None or record.state is RuntimeSessionState.CLOSED:
            return False
        parent = self._control_parent(record, control_id)
        if parent is None:
            return False
        self._answered(
            parent,
            frozenset({control_id}),
            was_waiting=parent.state is SessionExecutionState.WAITING_FOR_CONTROL,
        )
        self._refresh_session_state(record)
        return True

    def control_target_work_kind(
        self, session_id: str, request_id: str
    ) -> SessionWorkKind | None:
        record = self._sessions.get(session_id)
        if record is None or record.state is RuntimeSessionState.CLOSED:
            return None
        parent = self._control_parent(record, request_id)
        if parent is None:
            parent = self._claimed_control_parent(record, request_id)
        root = None if parent is None else self._ancestor_of_kind(parent, SessionWorkKind.HEARTBEAT)
        return root.work_kind if root is not None else None

    def _record_stream_controls(
        self, handle: SessionExecutionHandle, control_ids: frozenset[str], item: object,
    ) -> None:
        self._registry.mark_awaiting_control(handle, control_ids)
        if (
            (handle.root_work_kind or handle.work_kind) is SessionWorkKind.CHAT_STREAM
            and isinstance(item, RuntimeEvent)
            and item.waits_for_user_input
        ):
            handle.user_input_ids |= control_ids
        else:
            handle.user_input_ids -= control_ids

    async def deliver_control_stream(
        self,
        session_id: str,
        answered: tuple[str, ...],
        operation: Callable[[], AsyncIterator[T] | Awaitable[AsyncIterator[T]]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        on_execution: Callable[[SessionExecutionSnapshot], None] | None = None,
    ) -> AsyncIterator[T]:
        """Stream a matching control operation without joining the work lane.

        Unlike the compatibility unary control API, observations are visible
        before the operation ends, including a second question awaiting input.
        The output consumer owns this generator and must close it on exit.
        """
        record, parent, request_id = await self._claim_control_parent(
            session_id, answered, duplicate="interaction answer is already in progress"
        )
        claimed = parent.waiting_control_ids
        reissued: set[str] = set()
        parent_was_waiting = parent.state is SessionExecutionState.WAITING_FOR_CONTROL
        try:
            handle = self._new_execution(
                record,
                request_id,
                SessionWorkKind.CONTROL_INPUT,
                parent_execution_id=parent.execution_id,
            )
            handle.answered_control_ids = frozenset(answered)
            if parent_was_waiting:
                self._registry.resume_waiting(parent)
            handle.task = asyncio.current_task()
            self._registry.mark_running(handle)
            try:
                if on_execution is not None:
                    on_execution(handle.snapshot())
                candidate = operation()
                stream = await candidate if inspect.isawaitable(candidate) else candidate
                try:
                    async for item in stream:
                        control_ids = interaction_ids(item) if interaction_ids else frozenset()
                        if control_ids:
                            reissued.update(control_ids)
                            self._record_stream_controls(handle, control_ids, item)
                            self._refresh_control_gate(record)
                        yield item
                finally:
                    close = getattr(stream, "aclose", None)
                    if callable(close):
                        await close()
            except (asyncio.CancelledError, GeneratorExit) as exc:
                self._registry.mark_terminal(handle, SessionExecutionState.CANCELLED, error=exc)
                if parent_was_waiting:
                    self._registry.mark_waiting(parent)
                raise
            except BaseException as exc:
                self._registry.mark_terminal(handle, SessionExecutionState.FAILED, error=exc)
                if parent_was_waiting:
                    self._registry.mark_waiting(parent)
                raise
            else:
                if reissued and self._ancestor_of_kind(parent, SessionWorkKind.SESSION_MESSAGE) is None:
                    claimed = frozenset(answered) | reissued
                self._answered(parent, claimed, was_waiting=parent_was_waiting)
                if handle.waiting_control_ids:
                    self._registry.mark_waiting(handle)
                else:
                    self._registry.mark_terminal(handle, SessionExecutionState.SUCCEEDED)
            finally:
                if handle.task is asyncio.current_task():
                    handle.task = None
        finally:
            self._release_control_parent(record, parent)
            self._refresh_session_state(record)

    async def _claim_control_parent(
        self, session_id: str, answered: tuple[str, ...], *, duplicate: str
    ) -> tuple[_SessionRecord, SessionExecutionHandle, str]:
        """Claim the execution ``answered`` names once a delivery to it in flight settles, however long that takes."""
        names = frozenset(answered)
        waiting_for: str | None = None
        while True:
            record = self._require_open_session(session_id)
            if any(names <= delivery.answered for delivery in record.deliveries.values()):
                raise AnswerInFlightError(duplicate)
            target = self._control_target(record, answered)
            if target is None:
                raise NoControlTargetError(f"session has no active execution: {session_id}")
            parent, request_id = target
            if waiting_for is not None and not self._in_execution_lineage(parent, waiting_for):
                raise NoControlTargetError("the task awaiting this answer has ended")
            delivery = record.deliveries.get(parent.execution_id)
            if delivery is None:
                record.deliveries[parent.execution_id] = _Delivery(names)
                return record, parent, request_id
            waiting_for = (self._ancestor_of_kind(parent, SessionWorkKind.HEARTBEAT) or parent).execution_id
            await delivery.settled.wait()

    @staticmethod
    def _release_control_parent(record: _SessionRecord, parent: SessionExecutionHandle) -> None:
        record.deliveries.pop(parent.execution_id).settled.set()

    def _answered(
        self, parent: SessionExecutionHandle, claimed: frozenset[str], *, was_waiting: bool
    ) -> None:
        parent.waiting_control_ids -= claimed
        for control_id in claimed:
            parent.local_web_approvals.pop(control_id, None)
        if was_waiting or parent.state is SessionExecutionState.WAITING_FOR_CONTROL:
            if parent.waiting_control_ids:
                self._registry.mark_waiting(parent)
            else:
                self._registry.mark_terminal(parent, SessionExecutionState.SUCCEEDED)

    async def stream_session_input(
        self,
        session_id: str,
        request_id: str,
        operation: Callable[[str], AsyncIterator[T]],
        idle_operation: Callable[[], AsyncIterator[T]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        expected_execution_id: str | None = None,
    ) -> AsyncIterator[T]:
        """Track an input without acquiring the active task's scheduling lane.

        An input does not resume, complete, or replace a waiting interaction.
        Unbound inputs retain idle fallback. With expected_execution_id the
        parent must still match: this input cannot start its own chat turn.
        """
        record = self._require_open_session(session_id)
        active = self._registry.select(
            session_id=session_id, generation=record.generation, active_only=True,
        )
        for handle in active:
            # Keep answered IDs for duplicate delivery and failure recovery,
            # but do not mistake an in-flight resume for an unanswered card.
            delivery = record.deliveries.get(handle.execution_id)
            answered = delivery.answered if delivery is not None else frozenset()
            if handle.waiting_control_ids - answered:
                raise SessionInputRejectedError(
                    "session is waiting for an interaction answer; supplemental input was not sent"
                )
        parents = []
        for handle in active:
            if handle.state is not SessionExecutionState.RUNNING:
                continue
            if handle.work_kind in {
                SessionWorkKind.SESSION_INPUT, SessionWorkKind.GOAL_CONTROL,
                SessionWorkKind.GOAL_ATTACH,
            }:
                continue
            parents.append(handle)
        if any(handle.cancellation_requested for handle in parents):
            raise SessionInputRejectedError("session execution is being cancelled")
        work_parents = [handle for handle in parents if handle.work_kind is not SessionWorkKind.CONTROL_INPUT]
        candidates = work_parents or parents
        parent = candidates[-1] if candidates else None
        if expected_execution_id is not None:
            target = next((handle for handle in parents if handle.execution_id == expected_execution_id), None)
            # Web can still name the original task or name its resumed stream.
            # A control target must belong to the current task, not another run.
            resumes_parent = (
                target is not None and parent is not None
                and target.work_kind is SessionWorkKind.CONTROL_INPUT
                and self._in_execution_lineage(target, parent.execution_id)
            )
            if target is None or not (target is parent or resumes_parent):
                raise SessionInputTargetError(
                    "the targeted execution has ended or changed; supplemental input was not sent"
                )
            parent = target
        stream = self.run_stream(
            session_id, request_id,
            SessionWorkKind.SESSION_INPUT if parent else SessionWorkKind.CHAT_STREAM,
            (lambda: operation(record.channel_id)) if parent else idle_operation,
            interaction_ids=interaction_ids,
            parent_execution_id=parent.execution_id if parent else None,
        )
        async with aclosing(stream):
            async for item in stream:
                yield item

    async def run_stream(
        self,
        session_id: str,
        request_id: str,
        work_kind: SessionWorkKind,
        operation: Callable[[], AsyncIterator[T] | Awaitable[AsyncIterator[T]]],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        parent_execution_id: str | None = None,
        channel_id: str = "default",
    ) -> AsyncIterator[T]:
        """Run a transport-neutral stream with a parameterless operation."""
        if work_kind in _TEAM_WORK_KINDS:
            raise ValueError("Team work must use run_team_stream")
        stream = self._run_stream(
            session_id,
            request_id,
            work_kind,
            lambda _handle: operation(),
            interaction_ids=interaction_ids,
            parent_execution_id=parent_execution_id,
            channel_id=channel_id,
        )
        async with aclosing(stream):
            async for item in stream:
                yield item

    async def run_team_stream(
        self,
        session_id: str,
        request_id: str,
        work_kind: SessionWorkKind,
        operation: Callable[
            [TeamExecutionContext],
            AsyncIterator[T] | Awaitable[AsyncIterator[T]],
        ],
        *,
        details: TeamExecutionDetails,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        control_outcome: Callable[[T], bool | None] | None = None,
        terminal_error: Callable[[T], str | None] | None = None,
        channel_id: str = "default",
        permission_delivery: AgentRequest | None = None,
        team_work_active: Callable[[str, int], bool] | None = None,
        team_round_active: Callable[[str, int], bool] | None = None,
    ) -> AsyncIterator[T]:
        """Run a Team stream with explicit Team execution ownership.

        Args:
            terminal_error: Classify a terminal business failure without changing delivery.
            control_outcome: Classifies a Team control's delivery receipt.
                True retires its question immediately; False retains it.
                None uses normal completion when no receipt was observed.
            team_work_active: Reports whether a Team round or background
                stream still owns the Session. A persistent response owner
                stays RUNNING instead of completing when its foreground
                stream ends while that work is active.
            team_round_active: Reports whether the Team round itself is still
                active. A deferred persistent owner with no active round has
                no future round release to park it, so a RUNNING execution is
                parked as WAITING_FOR_INPUT: that commits the durable idle
                fact while keeping the same owner resumable by the next round.
        """
        if work_kind not in _TEAM_WORK_KINDS:
            raise ValueError("non-Team work must use run_stream")

        def contextual_operation(
            handle: SessionExecutionHandle,
        ) -> AsyncIterator[T] | Awaitable[AsyncIterator[T]]:
            handle.permission_delivery = permission_delivery
            context = TeamExecutionContext(
                session=SessionLifecycleContext(
                    session_id=handle.session_id,
                    generation=handle.generation,
                ),
                execution_id=handle.execution_id,
                request_id=handle.request_id,
                work_kind=handle.work_kind,
                channel_id=handle.channel_id,
                details=details,
            )
            return operation(context)

        stream = self._run_stream(
            session_id,
            request_id,
            work_kind,
            contextual_operation,
            interaction_ids=interaction_ids,
            channel_id=channel_id,
            team=details,
            control_outcome=control_outcome,
            terminal_error=terminal_error,
            team_work_active=team_work_active,
            team_round_active=team_round_active,
        )
        async with aclosing(stream):
            async for item in stream:
                yield item

    async def _run_stream(
        self,
        session_id: str,
        request_id: str,
        work_kind: SessionWorkKind,
        operation: Callable[
            [SessionExecutionHandle],
            AsyncIterator[T] | Awaitable[AsyncIterator[T]],
        ],
        *,
        interaction_ids: Callable[[T], frozenset[str]] | None = None,
        parent_execution_id: str | None = None,
        channel_id: str = "default",
        team: TeamExecutionDetails | None = None,
        control_outcome: Callable[[T], bool | None] | None = None,
        terminal_error: Callable[[T], str | None] | None = None,
        team_work_active: Callable[[str, int], bool] | None = None,
        team_round_active: Callable[[str, int], bool] | None = None,
    ) -> AsyncIterator[T]:
        """Run the shared stream lifecycle for generic and Team entry points."""
        record = self._require_open_session(session_id)
        team_target = None
        if work_kind is SessionWorkKind.TEAM_CONTROL and team is not None and team.control_id:
            team_target = self._control_target(record, (team.control_id,))
        handle = self._new_execution(
            record,
            request_id,
            work_kind,
            parent_execution_id=parent_execution_id,
            channel_id=channel_id,
            team=team,
        )
        queue: asyncio.Queue[_StreamItem] = asyncio.Queue(self._stream_buffer_size)
        self._stream_queues[handle.execution_id] = queue

        async def produce() -> None:
            self._registry.mark_running(handle)
            record.state = RuntimeSessionState.ACTIVE
            stream: AsyncIterator[T] | None = None
            terminal_item: _StreamItem | None = None
            delivery_outcome: bool | None = None
            failure_reason: str | None = None
            target_answered = False
            try:
                candidate = operation(handle)
                stream = await candidate if inspect.isawaitable(candidate) else candidate
                async for item in stream:
                    if terminal_error is not None and failure_reason is None:
                        failure_reason = terminal_error(item)
                    if work_kind is SessionWorkKind.TEAM_CONTROL and control_outcome is not None:
                        outcome = control_outcome(item)
                        # An accepted answer stays delivered even if later work fails.
                        if delivery_outcome is not True and outcome is not None:
                            delivery_outcome = outcome
                        if delivery_outcome is True and team_target is not None and not target_answered:
                            parent, control_id = team_target
                            if parent.team is not None:
                                self._answered(parent, frozenset({control_id}), was_waiting=False)
                                self._refresh_session_state(record)
                            target_answered = True
                    control_ids = (
                        interaction_ids(item) if interaction_ids is not None else frozenset()
                    )
                    # Observing a broadcast does not transfer its control ownership.
                    if control_ids and not (
                        handle.team is not None and handle.team.observation_only
                    ):
                        self._record_stream_controls(handle, control_ids, item)
                        self._refresh_control_gate(record)
                    await queue.put(_StreamItem(value=item))
            except asyncio.CancelledError as exc:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.CANCELLED, error=exc
                )
                terminal_item = _StreamItem(error=exc, done=True)
                raise
            except BaseException as exc:
                self._registry.mark_terminal(
                    handle, SessionExecutionState.FAILED, error=exc
                )
                terminal_item = _StreamItem(error=exc, done=True)
            else:
                if team_target is not None and not target_answered and delivery_outcome is not False:
                    parent, control_id = team_target
                    if parent.team is not None:
                        self._answered(parent, frozenset({control_id}), was_waiting=False)
                if delivery_outcome is False:
                    self._registry.mark_terminal(
                        handle, SessionExecutionState.FAILED,
                        error="Team control delivery was rejected",
                    )
                elif handle.waiting_control_ids:
                    self._registry.mark_waiting(handle)
                elif failure_reason is not None:
                    self._registry.mark_terminal(
                        handle, SessionExecutionState.FAILED, error=failure_reason,
                    )
                else:
                    team_work_pending = False
                    is_persistent_team_owner = (
                        team is not None
                        and team.waiter_kind is TeamWaiterKind.PERSISTENT
                        and not team.observation_only
                    )
                    if is_persistent_team_owner and team_work_active is not None:
                        try:
                            team_work_pending = bool(
                                team_work_active(handle.session_id, handle.generation)
                            )
                        except Exception:
                            logger.warning(
                                "[Coordinator] team_work_active probe failed: "
                                "session_id=%s execution_id=%s request_id=%s generation=%s",
                                handle.session_id,
                                handle.execution_id,
                                handle.request_id,
                                handle.generation,
                                exc_info=True,
                            )
                            team_work_pending = False
                    if team_work_pending:
                        # The foreground short stream ended after handing the
                        # round to its background runner/session_live stream.
                        # Deferral is only safe while a Team round can still
                        # release and park this owner.  A live stream task
                        # without an active round cannot ever emit that park:
                        # park a still-RUNNING owner now so the durable idle
                        # fact is committed while the persistent owner stays
                        # non-terminal and resumable by the next round.
                        round_active: bool | None = None
                        if team_round_active is not None:
                            try:
                                round_active = bool(
                                    team_round_active(
                                        handle.session_id, handle.generation
                                    )
                                )
                            except Exception:
                                logger.warning(
                                    "[Coordinator] team_round_active probe failed: "
                                    "session_id=%s execution_id=%s request_id=%s "
                                    "generation=%s",
                                    handle.session_id,
                                    handle.execution_id,
                                    handle.request_id,
                                    handle.generation,
                                    exc_info=True,
                                )
                                round_active = None
                        if round_active is False:
                            if handle.state is SessionExecutionState.RUNNING:
                                logger.warning(
                                    "[Coordinator] team_stream_deferral_parked "
                                    "session_id=%s execution_id=%s request_id=%s "
                                    "generation=%s state=%s reason=no_active_round",
                                    handle.session_id,
                                    handle.execution_id,
                                    handle.request_id,
                                    handle.generation,
                                    handle.state.value,
                                )
                                self._registry.mark_waiting_for_input(handle)
                                self._refresh_session_state(record)
                            else:
                                logger.info(
                                    "[Coordinator] team_stream_deferred_terminal "
                                    "session_id=%s execution_id=%s request_id=%s "
                                    "generation=%s round_active=False state=%s",
                                    handle.session_id,
                                    handle.execution_id,
                                    handle.request_id,
                                    handle.generation,
                                    handle.state.value,
                                )
                        else:
                            # Keep the persistent response owner RUNNING so its
                            # terminal fact does not publish a versioned idle
                            # frame while the Team round is still active; round
                            # release parks it via mark_session_waiting_for_input.
                            logger.info(
                                "[Coordinator] team_stream_deferred_terminal session_id=%s "
                                "execution_id=%s request_id=%s generation=%s",
                                handle.session_id,
                                handle.execution_id,
                                handle.request_id,
                                handle.generation,
                            )
                    else:
                        self._registry.mark_terminal(
                            handle, SessionExecutionState.SUCCEEDED
                        )
                terminal_item = _StreamItem(done=True)
            finally:
                if stream is not None:
                    close = getattr(stream, "aclose", None)
                    if callable(close):
                        await close()
                if handle.task is asyncio.current_task():
                    handle.task = None
                self._refresh_session_state(record)
                # A terminal marker must not be dropped when
                # the bounded buffer is full, otherwise the consumer can wait
                # forever after draining the final data item.
                if terminal_item is not None:
                    await queue.put(terminal_item)

        # Streamed mailbox work already owns host admission. Scheduling it in
        # the chat lane can deadlock behind a user turn waiting for that admission.
        use_lane = work_kind.scheduled and work_kind is not SessionWorkKind.SESSION_MESSAGE
        scheduled = asyncio.create_task(
            self._scheduler.submit_and_wait(handle, produce)
            if use_lane else produce()
        )
        if not use_lane:
            handle.task = scheduled
        completed_normally = False
        try:
            while True:
                item = await queue.get()
                if item.error is not None:
                    raise item.error
                if item.done:
                    completed_normally = True
                    break
                yield item.value
            await scheduled
        finally:
            self._stream_queues.pop(handle.execution_id, None)
            if not completed_normally and not scheduled.done():
                logger.warning(
                    "[Coordinator] producer_cancel_requested execution_id=%s session_id=%s "
                    "handle_state=%s",
                    handle.execution_id, session_id, handle.state.value,
                )
                cascade = asyncio.ensure_future(self.cancel_execution(
                    session_id,
                    execution_id=handle.execution_id,
                ))
                try:
                    # 兜底级联必须独立于消费者任务的取消语义完成：消费者可能被
                    # 二次取消（chat.cancel 与 WORKER_CLOSED 清算竞速、双击停止），
                    # 裸 await 会被再次打断，producer 的终态标记随之丢失
                    # （R-088 串轮根因之一）。shield 保证级联跑完；二次取消时
                    # 级联转后台继续，取消语义按原样向上还原。
                    await asyncio.shield(cascade)
                except asyncio.CancelledError:
                    if not cascade.done():
                        logger.warning(
                            "[Coordinator] producer cascade detached under cancellation: "
                            "execution_id=%s session_id=%s",
                            handle.execution_id, session_id,
                        )
                        cascade.add_done_callback(self._consume_task)
                    raise
                except Exception:
                    logger.exception(
                        "[Coordinator] producer cascade failed: execution_id=%s session_id=%s",
                        handle.execution_id, session_id,
                    )
            if scheduled.done():
                try:
                    scheduled.result()
                except (asyncio.CancelledError, Exception):
                    pass
            logger.warning(
                "[Coordinator] producer_finished execution_id=%s session_id=%s "
                "completed_normally=%s task_done=%s handle_state=%s",
                handle.execution_id, session_id, completed_normally,
                scheduled.done(), handle.state.value,
            )

    async def cancel_execution(
        self,
        session_id: str,
        *,
        request_id: str | None = None,
        execution_id: str | None = None,
        generation: int | None = None,
        wait_timeout: float | None = None,
        excluded_execution_ids: tuple[str, ...] = (),
    ) -> CancelExecutionResult:
        """Cancel matching executions and descendants except explicitly retained owners."""
        handles = self._registry.select(
            session_id=session_id,
            request_id=request_id,
            execution_id=execution_id,
            generation=generation,
            active_only=True,
        )
        handles = self._with_descendants(handles)
        excluded_ids = set(excluded_execution_ids)
        handles = [handle for handle in handles if handle.execution_id not in excluded_ids]
        direct = [handle for handle in handles if self._requires_direct_cancel(handle)]
        work = [handle for handle in handles if handle.work_kind.scheduled]
        direct_ids = {handle.execution_id for handle in direct}
        for handle in handles:
            if handle.execution_id not in direct_ids:
                handle.cancellation_requested = True
        timed_out = await self._scheduler.cancel_handles(
            work,
            wait_timeout=self._cancel_timeout if wait_timeout is None else wait_timeout,
        )
        direct_timeouts = await self._request_direct_cancel(
            direct,
            wait_timeout=self._cancel_timeout if wait_timeout is None else wait_timeout,
        )
        timed_out = (*timed_out, *direct_timeouts)
        timed_out_set = set(timed_out)
        cancelled = 0
        for handle in handles:
            if handle.execution_id in timed_out_set:
                frames = handle.task.get_stack(limit=1) if handle.task is not None else []
                logger.warning(
                    "[Coordinator] cancel_pending session_id=%s request_id=%s execution_id=%s "
                    "generation=%s state=%s task_frame=%s await_chain=%s",
                    session_id, handle.request_id, handle.execution_id, handle.generation,
                    handle.state.value, frames[0].f_code.co_name if frames else None,
                    _cancel_await_chain(handle.task),
                )
            if handle.execution_id not in timed_out_set and not handle.state.terminal:
                self._registry.mark_terminal(handle, SessionExecutionState.CANCELLED)
                # 排队取消窗口：produce 任务尚未创建（handle.task is None），它的
                # 终止项永远不会投递，消费者会在 queue.get() 上挂死成 dispatch
                # 僵尸——由这里直接补投终止项唤醒。produce 已启动的情形交给其
                # 自身的 CancelledError 分支，避免双重终止项。
                if handle.task is None:
                    queue = self._stream_queues.pop(handle.execution_id, None)
                    if queue is not None:
                        queue.put_nowait(_StreamItem(
                            error=asyncio.CancelledError(
                                f"execution {handle.execution_id} cancelled before start"
                            ),
                            done=True,
                        ))
            if handle.state is SessionExecutionState.CANCELLED:
                cancelled += 1
        logger.warning(
            "[Coordinator] cancel_execution session_id=%s request_id=%s execution_id=%s "
            "generation=%s matched=%s direct=%s scheduled=%s timed_out=%s cancelled=%s "
            "final_states=%s",
            session_id, request_id, execution_id, generation,
            len(handles), len(direct), len(work), timed_out, cancelled,
            {handle.execution_id: handle.state.value for handle in handles},
        )
        record = self._sessions.get(session_id)
        if record is not None:
            self._refresh_session_state(record)
        return CancelExecutionResult(
            matched=len(handles), cancelled=cancelled, timed_out=timed_out
        )

    async def close_session(
        self,
        session_id: str,
        *,
        generation: int | None = None,
        wait_timeout: float | None = None,
    ) -> CloseSessionResult:
        record = self._sessions.get(session_id)
        if record is None or (generation is not None and record.generation != generation):
            return CloseSessionResult(session_id, generation, False)
        target_generation = record.generation
        record.state = RuntimeSessionState.QUIESCING
        executions = self._registry.select(
            session_id=session_id,
            generation=target_generation,
        )
        active = [handle for handle in executions if not handle.state.terminal]
        settling = []
        for handle in executions:
            if not handle.state.terminal or not handle.retain_owner_task:
                continue
            if handle.task is not None and not handle.task.done():
                settling.append(handle)
        direct = [handle for handle in active if self._requires_direct_cancel(handle)]
        direct_timeouts = await self._request_direct_cancel(
            direct,
            wait_timeout=self._cancel_timeout if wait_timeout is None else wait_timeout,
        )
        scheduler_existed, timed_out = await self._scheduler.close_session(
            session_id,
            generation=target_generation,
            wait_timeout=self._cancel_timeout if wait_timeout is None else wait_timeout,
        )
        if not scheduler_existed:
            for handle in active:
                if not handle.work_kind.scheduled or handle.task is None:
                    continue
                if not handle.task.done():
                    settling.append(handle)
        settling_timeouts = await self._wait_for_handles(
            settling,
            wait_timeout=self._cancel_timeout if wait_timeout is None else wait_timeout,
        )
        timed_out = (*timed_out, *direct_timeouts, *settling_timeouts)
        for handle in self._registry.select(
            session_id=session_id, generation=target_generation, active_only=True
        ):
            handle.cancellation_requested = True
            if handle.execution_id not in timed_out and not handle.state.terminal:
                self._registry.mark_terminal(handle, SessionExecutionState.CANCELLED)
        if timed_out:
            return CloseSessionResult(
                session_id,
                target_generation,
                True,
                tuple(dict.fromkeys(timed_out)),
            )
        if self._sessions.get(session_id) is record:
            record.state = RuntimeSessionState.CLOSED
        return CloseSessionResult(session_id, target_generation, True)

    async def quiesce_session(
        self,
        session_id: str,
        *,
        generation: int | None = None,
    ) -> SessionLifecycleContext | None:
        """Fence one Session generation without cancelling its executions."""
        record = self._sessions.get(session_id)
        if record is None or (generation is not None and record.generation != generation):
            return None
        if record.state is RuntimeSessionState.CLOSED:
            return None
        record.state = RuntimeSessionState.QUIESCING
        return SessionLifecycleContext(
            session_id=record.session_id,
            generation=record.generation,
        )

    def mark_waiting_for_input(self, execution_id: str) -> bool:
        """Park a persistent Team response owner between active rounds."""
        handle = self._registry.get(execution_id)
        if handle is None or handle.state.terminal:
            return False
        if handle.team is None or handle.team.waiter_kind is not TeamWaiterKind.PERSISTENT:
            return False
        handle.state = SessionExecutionState.WAITING_FOR_INPUT
        record = self._sessions.get(handle.session_id)
        if record is not None and record.generation == handle.generation:
            self._refresh_session_state(record)
        return True

    def report_recovered_team_activity(self, context: TeamExecutionContext, *, running: bool) -> None:
        """Commit activity for the one execution that owns the recovered stream."""
        handle = self._registry.get(context.execution_id)
        record = self._sessions.get(context.session.session_id)
        if handle is None or record is None or record.generation != context.session.generation:
            return
        if running:
            self._registry.resume_waiting_for_input(handle)
        else:
            self._registry.mark_waiting_for_input(handle)
        self._refresh_session_state(record)

    def mark_session_waiting_for_input(
        self,
        session_id: str,
        generation: int,
    ) -> None:
        """Park every persistent response owner for one idle Team generation."""
        for handle in self._registry.select(
            session_id=session_id,
            generation=generation,
            active_only=True,
        ):
            if (
                handle.team is not None
                and handle.team.waiter_kind is TeamWaiterKind.PERSISTENT
                and handle.state is SessionExecutionState.RUNNING
            ):
                # Park through the registry so the before_change sink commits
                # the durable waiting_for_input fact; a direct assignment
                # would skip the fact commit and the versioned idle frame.
                self._registry.mark_waiting_for_input(handle)
                logger.info(
                    "[Coordinator] team_round_parked session_id=%s generation=%s execution_id=%s request_id=%s",
                    session_id, generation, handle.execution_id, handle.request_id,
                )
        record = self._sessions.get(session_id)
        if record is not None and record.generation == generation:
            self._refresh_session_state(record)

    def pause_waiting_for_input(self, session_id: str) -> None:
        """S2/R-033 收敛：单 agent pause 生效后，提交 waiting_for_input 事实。

        与 mark_session_waiting_for_input 同族但不限 team PERSISTENT——
        pause 的收敛分支（skip_coordinator_cancel=True）没有状态生产者，
        投影停 running 直到 adapter abort 延迟生效。这里通过 registry
        补投收敛事实（owner=执行创建者 Worker 实例，遵守 owner 围栏）。
        """
        for handle in self._registry.select(
            session_id=session_id,
            active_only=True,
        ):
            if handle.state is SessionExecutionState.RUNNING:
                self._registry.mark_waiting_for_input(handle)
        record = self._sessions.get(session_id)
        if record is not None:
            self._refresh_session_state(record)

    def resume_waiting_for_input(self, session_id: str, generation: int) -> None:
        """Mark persistent Team response owners running for a new input."""
        for handle in self._registry.select(
            session_id=session_id,
            generation=generation,
            active_only=True,
        ):
            if (
                handle.team is not None
                and handle.team.waiter_kind is TeamWaiterKind.PERSISTENT
                and not handle.team.observation_only
            ):
                self._registry.resume_waiting_for_input(handle)
        record = self._sessions.get(session_id)
        if record is not None and record.generation == generation:
            self._refresh_session_state(record)

    @staticmethod
    def _is_persistent_team_owner(handle: SessionExecutionHandle) -> bool:
        return (
            handle.team is not None
            and handle.team.waiter_kind is TeamWaiterKind.PERSISTENT
            and not handle.team.observation_only
        )

    def has_active_persistent_team_owner(self, session_id: str) -> bool:
        """Return whether a non-observation persistent Team owner already exists.

        Enterprise session-live forwards the round output without owning an
        execution, so an interactive-waiter probe cannot tell whether the round
        already has a persistent busy owner (issue #9035). Ownership is keyed on
        the execution instead: the first real user chat becomes the persistent
        owner, later chats attach as follow-ups.
        """
        record = self._sessions.get(session_id)
        if record is None:
            return False
        handles = self._registry.select(
            session_id=session_id,
            generation=record.generation,
            active_only=True,
        )
        return any(self._is_persistent_team_owner(handle) for handle in handles)

    def get_execution(self, execution_id: str) -> SessionExecutionSnapshot | None:
        handle = self._registry.get(execution_id)
        return None if handle is None else handle.snapshot()

    def can_admit_background_notification(
        self, session_id: str, generation: int, request_id: str,
    ) -> bool:
        """Keep a background notification behind user work and pending controls."""
        record = self._sessions.get(session_id)
        if record is None or record.generation != generation:
            return False
        if not record.control_ready.is_set() or record.state in {
            RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED,
        }:
            return False
        return not any(
            row.request_id != request_id
            for row in self._registry.select(session_id=session_id, generation=generation, active_only=True)
        )

    def snapshot_session(self, session_id: str) -> RuntimeSessionSnapshot | None:
        record = self._sessions.get(session_id)
        return None if record is None else self._snapshot(record)

    def snapshot_sessions(self) -> tuple[RuntimeSessionSnapshot, ...]:
        """Return all Session generations currently known to this coordinator."""
        return tuple(self._snapshot(record) for record in self._sessions.values())

    async def close(self) -> None:
        async with self._lock:
            self._accepting = False
            records = tuple(self._sessions.values())
        errors: list[BaseException] = []
        timed_out: list[str] = []
        for record in records:
            if record.state is RuntimeSessionState.CLOSED:
                continue
            try:
                result = await self.close_session(
                    record.session_id,
                    generation=record.generation,
                )
                timed_out.extend(result.timed_out)
            except BaseException as exc:
                errors.append(exc)
        if timed_out:
            raise SessionCloseTimeoutError(
                "runtime", tuple(dict.fromkeys(timed_out))
            )
        try:
            await self._scheduler.close(wait_timeout=self._cancel_timeout)
        except BaseException as exc:
            errors.append(exc)
        if errors:
            raise errors[0]

    def _require_open_session(self, session_id: str) -> _SessionRecord:
        from jiuwenswarm.server.runtime.session.lifecycle import guard
        guard(session_id)
        if not self._accepting:
            raise RuntimeError("session coordinator is closed")
        record = self._sessions.get(session_id)
        if record is None:
            raise RuntimeError(f"session is not registered: {session_id}")
        if record.state in {RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED}:
            raise RuntimeError(f"session is not accepting work: {session_id}")
        return record

    def _new_execution(
        self,
        record: _SessionRecord,
        request_id: str,
        work_kind: SessionWorkKind,
        *,
        parent_execution_id: str | None = None,
        channel_id: str = "default",
        team: TeamExecutionDetails | None = None,
    ) -> SessionExecutionHandle:
        is_team_work = work_kind in _TEAM_WORK_KINDS
        if is_team_work != (team is not None):
            raise ValueError("Team execution details must match the work kind")
        superseded_kinds: set[SessionWorkKind] = set()
        if work_kind in {SessionWorkKind.CHAT_UNARY, SessionWorkKind.CHAT_STREAM}:
            superseded_kinds = {
                SessionWorkKind.CHAT_UNARY,
                SessionWorkKind.CHAT_STREAM,
                SessionWorkKind.HEARTBEAT,
            }
        elif work_kind is SessionWorkKind.GOAL_STREAM:
            superseded_kinds = {
                SessionWorkKind.GOAL_STREAM,
                SessionWorkKind.GOAL_ATTACH,
            }
        if superseded_kinds:
            for previous in self._registry.select(
                session_id=record.session_id,
                generation=record.generation,
                active_only=True,
            ):
                if (
                    previous.work_kind in superseded_kinds
                    and previous.state is SessionExecutionState.WAITING_FOR_CONTROL
                ):
                    previous.cancellation_requested = True
                    self._registry.mark_terminal(
                        previous, SessionExecutionState.CANCELLED
                    )
        parent = self._registry.get(parent_execution_id) if parent_execution_id else None
        handle = SessionExecutionHandle(
            execution_id=uuid.uuid4().hex,
            session_id=record.session_id,
            request_id=str(request_id or ""),
            generation=record.generation,
            work_kind=work_kind,
            channel_id=channel_id,
            team=team,
            parent_execution_id=parent_execution_id,
            root_work_kind=(parent.root_work_kind or parent.work_kind) if parent else None,
            root_request_id=(parent.root_request_id or parent.request_id) if parent else None,
            agent=parent.agent if parent else None,
        )
        self._registry.register(handle)
        record.state = RuntimeSessionState.ACTIVE
        return handle

    @staticmethod
    def _requires_direct_cancel(handle: SessionExecutionHandle) -> bool:
        if handle.work_kind is SessionWorkKind.SESSION_MESSAGE:
            return True
        return not handle.work_kind.scheduled

    @staticmethod
    async def _cancel_direct_handles(
        handles: list[SessionExecutionHandle],
        *,
        wait_timeout: float | None,
    ) -> tuple[str, ...]:
        tasks: dict[str, asyncio.Task[Any]] = {}
        current = asyncio.current_task()
        for handle in handles:
            task = handle.task
            if task is None or task.done() or task is current:
                continue
            task.cancel()
            tasks[handle.execution_id] = task
        if not tasks:
            return ()
        _done, pending = await asyncio.wait(set(tasks.values()), timeout=wait_timeout)
        return tuple(
            execution_id
            for execution_id, task in tasks.items()
            if task in pending
        )

    def _control_parent(
        self, record: _SessionRecord, request_id: str
    ) -> SessionExecutionHandle | None:
        deliverable = {
            SessionExecutionState.RUNNING,
            SessionExecutionState.WAITING_FOR_CONTROL,
        }
        parents: list[SessionExecutionHandle] = []
        for handle in self._registry.select(
            session_id=record.session_id,
            generation=record.generation,
            active_only=True,
        ):
            if handle.cancellation_requested or request_id not in handle.waiting_control_ids:
                continue
            if handle.team is not None and handle.team.observation_only:
                continue
            # Team idle parks the response owner before its question is answered.
            # The matching control must still retire that owner's pending ID.
            parked_team_control = (
                handle.state is SessionExecutionState.WAITING_FOR_INPUT
                and handle.team is not None
                and handle.team.waiter_kind is TeamWaiterKind.PERSISTENT
            )
            if handle.state not in deliverable and not parked_team_control:
                continue
            parents.append(handle)
        if not parents:
            return None
        # A reissued interaction belongs to the nested continuation. Clock
        # ticks can tie (notably on Windows), so ancestry must win over time.
        selected = parents[0]
        for candidate in parents[1:]:
            if self._in_execution_lineage(candidate, selected.execution_id):
                selected = candidate
            elif not self._in_execution_lineage(selected, candidate.execution_id):
                candidate_time = candidate.started_at or candidate.created_at
                selected_time = selected.started_at or selected.created_at
                if candidate_time > selected_time:
                    selected = candidate
        return selected

    def _control_target(
        self, record: _SessionRecord, answered: tuple[str, ...]
    ) -> tuple[SessionExecutionHandle, str] | None:
        for request_id in answered:
            parent = self._control_parent(record, request_id)
            if parent is not None:
                return parent, request_id
        return None

    @staticmethod
    def _claimed_execution_id(
        record: _SessionRecord, request_id: str
    ) -> str | None:
        """Return the execution owning an in-flight control delivery, if any."""
        return next(
            (
                execution_id
                for execution_id, delivery in record.deliveries.items()
                if request_id in delivery.answered
            ),
            None,
        )

    def _is_control_claimed(
        self, record: _SessionRecord, request_id: str
    ) -> bool:
        return self._claimed_execution_id(record, request_id) is not None

    def _claimed_control_parent(
        self, record: _SessionRecord, request_id: str
    ) -> SessionExecutionHandle | None:
        execution_id = self._claimed_execution_id(record, request_id)
        if execution_id is None:
            return None
        return self._registry.get(execution_id)

    def _ancestor_of_kind(
        self, handle: SessionExecutionHandle, kind: SessionWorkKind
    ) -> SessionExecutionHandle | None:
        current = handle
        seen: set[str] = set()
        while current.execution_id not in seen:
            seen.add(current.execution_id)
            if current.work_kind is kind:
                return current
            if current.parent_execution_id is None:
                return None
            parent = self._registry.get(current.parent_execution_id)
            if (
                parent is None
                or parent.session_id != handle.session_id
                or parent.generation != handle.generation
            ):
                return None
            current = parent
        return None

    def _with_descendants(
        self, handles: list[SessionExecutionHandle]
    ) -> list[SessionExecutionHandle]:
        selected = {handle.execution_id: handle for handle in handles}
        frontier = set(selected)
        while frontier:
            child_ids: set[str] = set()
            scopes = {
                (handle.session_id, handle.generation)
                for handle in selected.values()
            }
            for session_id, generation in scopes:
                for handle in self._registry.select(
                    session_id=session_id,
                    generation=generation,
                    active_only=True,
                ):
                    if (
                        handle.parent_execution_id in frontier
                        and handle.execution_id not in selected
                    ):
                        selected[handle.execution_id] = handle
                        child_ids.add(handle.execution_id)
            frontier = child_ids
        return list(selected.values())

    async def _cancel_descendants(self, parent: SessionExecutionHandle) -> None:
        descendants = [
            handle
            for handle in self._with_descendants([parent])
            if handle.execution_id != parent.execution_id
        ]
        if not descendants:
            return
        timed_out = {handle.execution_id for handle in descendants}
        try:
            timed_out = set(
                await self._request_direct_cancel(
                    descendants,
                    wait_timeout=self._cancel_timeout,
                )
            )
        finally:
            for handle in descendants:
                if handle.execution_id not in timed_out and not handle.state.terminal:
                    self._registry.mark_terminal(
                        handle, SessionExecutionState.CANCELLED
                    )
        if timed_out:
            await self._wait_for_handles_uninterruptibly(descendants)

    @staticmethod
    async def _wait_for_handles(
        handles: list[SessionExecutionHandle],
        *,
        wait_timeout: float | None,
    ) -> tuple[str, ...]:
        tasks = {
            handle.execution_id: handle.task
            for handle in handles
            if handle.task is not None and not handle.task.done()
        }
        if not tasks:
            return ()
        _done, pending = await asyncio.wait(set(tasks.values()), timeout=wait_timeout)
        return tuple(
            execution_id
            for execution_id, task in tasks.items()
            if task in pending
        )

    async def _request_direct_cancel(
        self,
        handles: list[SessionExecutionHandle],
        *,
        wait_timeout: float | None,
    ) -> tuple[str, ...]:
        pending = [handle for handle in handles if handle.cancellation_requested]
        fresh = [handle for handle in handles if not handle.cancellation_requested]
        for handle in fresh:
            handle.cancellation_requested = True
        cancelled_timeouts = await self._cancel_direct_handles(
            fresh, wait_timeout=wait_timeout
        )
        pending_timeouts = await self._wait_for_handles(
            pending, wait_timeout=wait_timeout
        )
        return (*cancelled_timeouts, *pending_timeouts)

    @staticmethod
    async def _wait_for_handles_uninterruptibly(
        handles: list[SessionExecutionHandle],
    ) -> None:
        pending = {
            handle.task
            for handle in handles
            if handle.task is not None and not handle.task.done()
        }
        while pending:
            try:
                _done, pending = await asyncio.wait(pending)
            except asyncio.CancelledError:
                continue

    def _refresh_session_state(self, record: _SessionRecord) -> None:
        if self._sessions.get(record.session_id) is not record:
            return
        if record.state in {RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED}:
            return
        active = self._registry.select(
            session_id=record.session_id,
            generation=record.generation,
            active_only=True,
        )
        self._refresh_control_gate(record, active)
        record.state = RuntimeSessionState.ACTIVE if active else RuntimeSessionState.READY

    def _refresh_control_gate(
        self,
        record: _SessionRecord,
        active: list[SessionExecutionHandle] | None = None,
    ) -> None:
        if active is None:
            active = self._registry.select(
                session_id=record.session_id,
                generation=record.generation,
                active_only=True,
            )
        if any(handle.waiting_control_ids for handle in active):
            record.control_ready.clear()
        else:
            record.control_ready.set()

    @staticmethod
    def _consume_task(task: asyncio.Task[Any]) -> None:
        if not task.done():
            return
        try:
            task.result()
        except (asyncio.CancelledError, Exception):
            pass

    def _snapshot(self, record: _SessionRecord) -> RuntimeSessionSnapshot:
        return RuntimeSessionSnapshot(
            session_id=record.session_id,
            channel_id=record.channel_id,
            persistence_policy=record.persistence_policy,
            generation=record.generation,
            state=record.state,
            executions=self._registry.snapshots_for_session(
                record.session_id, generation=record.generation
            ),
        )
