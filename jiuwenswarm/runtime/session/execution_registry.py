"""Bounded registry of queued, running, and recently completed executions."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import replace
from typing import Callable, Iterable

from jiuwenswarm.runtime.session.model import (
    SessionExecutionHandle,
    SessionExecutionSnapshot,
    SessionExecutionState,
)


class SessionExecutionRegistry:
    """Indexes executions without becoming the durable Session repository."""

    def __init__(
        self, *, terminal_capacity: int = 512, terminal_ttl: float = 900.0,
        before_change: Callable[[SessionExecutionSnapshot], None] | None = None,
    ):
        if terminal_capacity < 0:
            raise ValueError("terminal_capacity must be non-negative")
        self._terminal_capacity = terminal_capacity
        self._terminal_ttl = max(0.0, terminal_ttl)
        self._executions: dict[str, SessionExecutionHandle] = {}
        self._by_session: dict[str, set[str]] = {}
        self._by_request: dict[tuple[str, str], set[str]] = {}
        self._terminal: deque[str] = deque()
        self._before_change = before_change

    def set_before_change(self, callback: Callable[[SessionExecutionSnapshot], None] | None) -> None:
        """Install a durable commit boundary before an in-memory transition."""
        self._before_change = callback

    def _commit_before_change(
        self, handle: SessionExecutionHandle, state: SessionExecutionState,
        *, error: BaseException | str | None = None,
    ) -> None:
        if self._before_change is not None:
            snapshot = handle.snapshot()
            self._before_change(replace(
                snapshot, state=state,
                wait_kind=handle.control_wait_kind if state is SessionExecutionState.WAITING_FOR_CONTROL else None,
                error=str(error) if error is not None else snapshot.error,
            ))

    def register(self, handle: SessionExecutionHandle) -> None:
        self._evict_terminal()
        if handle.execution_id in self._executions:
            raise ValueError(f"duplicate execution_id: {handle.execution_id}")
        self._commit_before_change(handle, handle.state)
        self._executions[handle.execution_id] = handle
        self._by_session.setdefault(handle.session_id, set()).add(handle.execution_id)
        self._by_request.setdefault(
            (handle.session_id, handle.request_id), set()
        ).add(handle.execution_id)

    def mark_running(self, handle: SessionExecutionHandle) -> None:
        if handle.state is not SessionExecutionState.QUEUED:
            return
        self._commit_before_change(handle, SessionExecutionState.RUNNING)
        handle.state = SessionExecutionState.RUNNING
        handle.started_at = time.monotonic()

    @staticmethod
    def mark_awaiting_control(
        handle: SessionExecutionHandle, control_ids: frozenset[str]
    ) -> None:
        if not handle.state.terminal:
            handle.waiting_control_ids |= control_ids

    def mark_waiting(self, handle: SessionExecutionHandle) -> None:
        if handle.state.terminal:
            return
        self._commit_before_change(handle, SessionExecutionState.WAITING_FOR_CONTROL)
        handle.state = SessionExecutionState.WAITING_FOR_CONTROL
        if not handle.retain_owner_task:
            handle.task = None

    def resume_waiting(self, handle: SessionExecutionHandle) -> None:
        if handle.state is SessionExecutionState.WAITING_FOR_CONTROL:
            self._commit_before_change(handle, SessionExecutionState.RUNNING)
            handle.state = SessionExecutionState.RUNNING

    def resume_waiting_for_input(self, handle: SessionExecutionHandle) -> None:
        """Commit the persistent owner's running state before the follow-up stream ends."""
        if handle.state is SessionExecutionState.WAITING_FOR_INPUT:
            self._commit_before_change(handle, SessionExecutionState.RUNNING)
            handle.state = SessionExecutionState.RUNNING

    def mark_waiting_for_input(self, handle: SessionExecutionHandle) -> None:
        """Park a running persistent execution between Team rounds.

        Commit-then-mutate like the other mark_* transitions: the park must go
        through ``_commit_before_change`` so the durable execution fact is
        written (revision bump → versioned idle frame). A direct ``handle.state``
        assignment here would leave the fact ``running`` forever and the client
        waiting on a versioned idle frame that never exists.
        """
        if handle.state is not SessionExecutionState.RUNNING:
            return
        self._commit_before_change(handle, SessionExecutionState.WAITING_FOR_INPUT)
        handle.state = SessionExecutionState.WAITING_FOR_INPUT

    def mark_terminal(
        self,
        handle: SessionExecutionHandle,
        state: SessionExecutionState,
        *,
        error: BaseException | str | None = None,
    ) -> None:
        if not state.terminal:
            raise ValueError("terminal state required")
        if handle.state.terminal:
            handle.terminal_event.set()
            return
        self._commit_before_change(handle, state, error=error)
        handle.state = state
        handle.waiting_control_ids = frozenset()
        handle.local_web_approvals.clear()
        handle.user_input_ids = frozenset()
        handle.agent = None
        handle.finished_at = time.monotonic()
        if error is not None:
            handle.error = str(error)
        if not handle.retain_owner_task:
            handle.task = None
        handle.terminal_event.set()
        if handle.task is None or handle.task.done():
            self._terminal.append(handle.execution_id)
        self._evict_terminal()

    def release_owner_task(
        self, handle: SessionExecutionHandle, task: object
    ) -> None:
        """Move a terminal execution into history after its owner has exited."""
        if handle.task is not task:
            return
        handle.task = None
        if handle.state.terminal:
            self._terminal.append(handle.execution_id)
            self._evict_terminal()

    def get(self, execution_id: str) -> SessionExecutionHandle | None:
        self._evict_terminal()
        return self._executions.get(execution_id)

    def select(
        self,
        *,
        session_id: str,
        request_id: str | None = None,
        execution_id: str | None = None,
        generation: int | None = None,
        active_only: bool = False,
    ) -> list[SessionExecutionHandle]:
        self._evict_terminal()
        if execution_id is not None:
            candidate_ids: Iterable[str] = (execution_id,)
        elif request_id is not None:
            candidate_ids = tuple(self._by_request.get((session_id, request_id), ()))
        else:
            candidate_ids = tuple(self._by_session.get(session_id, ()))
        selected: list[SessionExecutionHandle] = []
        for candidate_id in candidate_ids:
            handle = self._executions.get(candidate_id)
            if handle is None or handle.session_id != session_id:
                continue
            if generation is not None and handle.generation != generation:
                continue
            if active_only and handle.state.terminal:
                continue
            selected.append(handle)
        return sorted(selected, key=lambda item: item.created_at)

    def snapshots_for_session(
        self, session_id: str, *, generation: int | None = None
    ) -> tuple[SessionExecutionSnapshot, ...]:
        return tuple(
            handle.snapshot()
            for handle in self.select(session_id=session_id, generation=generation)
        )

    def active(self) -> tuple[SessionExecutionHandle, ...]:
        self._evict_terminal()
        return tuple(
            handle for handle in self._executions.values() if not handle.state.terminal
        )

    def _evict_terminal(self) -> None:
        now = time.monotonic()
        while self._terminal:
            execution_id = self._terminal[0]
            handle = self._executions.get(execution_id)
            expired = (
                handle is None
                or handle.finished_at is None
                or now - handle.finished_at > self._terminal_ttl
            )
            over_capacity = len(self._terminal) > self._terminal_capacity
            if not expired and not over_capacity:
                break
            self._terminal.popleft()
            if handle is None or not handle.state.terminal:
                continue
            if handle.task is None or handle.task.done():
                self._remove(handle)

    def _remove(self, handle: SessionExecutionHandle) -> None:
        self._executions.pop(handle.execution_id, None)
        session_ids = self._by_session.get(handle.session_id)
        if session_ids is not None:
            session_ids.discard(handle.execution_id)
            if not session_ids:
                self._by_session.pop(handle.session_id, None)
        request_key = (handle.session_id, handle.request_id)
        request_ids = self._by_request.get(request_key)
        if request_ids is not None:
            request_ids.discard(handle.execution_id)
            if not request_ids:
                self._by_request.pop(request_key, None)
