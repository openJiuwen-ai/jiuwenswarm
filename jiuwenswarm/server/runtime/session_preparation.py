# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Background builds behind ``session.prepare``, owned by one ``AgentManager``."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError, checked_session_path

logger = logging.getLogger(__name__)

MAX_RUNNING = 2
MAX_PENDING = 8
BUILD_TIMEOUT_SEC = 60.0
CANCEL_GRACE_SEC = 5.0
MAX_REMEMBERED = 1024


class SessionPreparePending(LifecycleError):
    """The preparation this chat must join has neither finished nor stopped in time."""

    def __init__(self) -> None:
        super().__init__(
            "SESSION_PREPARE_PENDING",
            "Session preparation is still finishing. Please retry shortly.",
            {"detail_key": "chat.sessionPreparePending", "retryable": True},
        )

    def wire_fields(self) -> dict[str, Any]:
        return {"event_type": "chat.error", "code": self.code, **self.details}


def require_new_session(session_id: str) -> None:
    """Only a session without saved state can be prepared.

    Raises:
        LifecycleError: A chat has already saved the session, or it is archived or deleted.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    checked_session_path(session_id)
    if get_session_metadata(session_id, cache_bust=True, enable_writeback=False):
        raise LifecycleError("SESSION_EXISTS", "session already exists")


@dataclass(eq=False)
class _Job:
    target: tuple[str, str]
    task: asyncio.Task[None] | None = None
    # Stays None while the job waits for a free slot.
    deadline: float | None = None
    timer: asyncio.Timeout | None = None

    def cancel(self) -> None:
        """Cancel the build once, even if its timeout has fired or it has just finished."""
        if self.task.done() or self.task.cancelling():
            return
        if self.timer is not None and not self.timer.expired():
            # The timeout must not cancel a second time while the build rolls back.
            self.timer.reschedule(None)
        self.task.cancel()


class SessionPreparations:
    """Run at most one preparation per session, with a bounded number at a time."""

    def __init__(
        self,
        *,
        max_running: int = MAX_RUNNING,
        max_pending: int = MAX_PENDING,
        build_timeout: float = BUILD_TIMEOUT_SEC,
        cancel_grace: float = CANCEL_GRACE_SEC,
    ) -> None:
        self._slots = asyncio.Semaphore(max_running)
        self._max_jobs = max_running + max_pending
        self._build_timeout = build_timeout
        self._cancel_grace = cancel_grace
        self._jobs: dict[str, _Job] = {}
        # Outlives the job, so that a later first chat can tell whether the finished build is for it.
        self._targets: dict[str, tuple[str, str]] = {}
        self._closed = False

    def __contains__(self, session_id: object) -> bool:
        return session_id in self._targets

    def submit(self, session_id: str, target: tuple[str, str], build: Callable[[], Awaitable[None]]) -> str:
        """Start ``build`` in the background and return the status for the caller."""
        if self._closed:
            return "disabled"
        if session_id in self._jobs:
            return "already_running"
        if len(self._jobs) >= self._max_jobs:
            logger.info("[session.prepare] queue full: session_id=%s", session_id)
            return "queue_full"
        self._targets.pop(session_id, None)
        self._targets[session_id] = target
        if len(self._targets) > MAX_REMEMBERED:
            # Preparations that never got a chat.
            self._targets.pop(next(iter(self._targets)))
        job = self._jobs[session_id] = _Job(target)
        job.task = asyncio.create_task(self._run(session_id, job, build), name=f"session-prepare-{session_id}")
        # A task cancelled before its first step never runs its own cleanup.
        job.task.add_done_callback(lambda _: self._jobs.pop(session_id, None))
        return "scheduled"

    async def _run(self, session_id: str, job: _Job, build: Callable[[], Awaitable[None]]) -> None:
        async with self._slots:
            started = time.monotonic()
            job.deadline = started + self._build_timeout
            try:
                async with asyncio.timeout(self._build_timeout) as job.timer:
                    await build()
            except TimeoutError:
                result = "timed out"
            except LifecycleError as exc:
                result = f"skipped ({exc.code})"
            except Exception:  # A failed preparation only costs the chat its head start.
                logger.warning("[session.prepare] build failed: session_id=%s", session_id, exc_info=True)
                return
            else:
                result = "ready"
            logger.info(
                "[session.prepare] %s: session_id=%s duration_ms=%.0f",
                result, session_id, (time.monotonic() - started) * 1000,
            )

    async def join(self, session_id: str, target: tuple[str, str] | None) -> bool:
        """Let a chat take over: wait for the build it can use, drop any other.

        Args:
            target: The Agent root the chat will use, or None when no preparation can serve it.

        Returns:
            Whether the chat must release the session that was built under another root.

        Raises:
            SessionPreparePending: The build is stuck beyond its timeout and the grace period.
        """
        job = self._jobs.get(session_id)
        if job is None:
            prepared = self._targets.pop(session_id, None)
            return prepared is not None and prepared != target
        if job.deadline is None:
            # Waiting for a slot would only delay the chat.
            job.cancel()
            self._targets.pop(session_id, None)
            logger.info("[session.prepare] dropped by chat: session_id=%s", session_id)
            return False
        started = time.monotonic()
        usable = target == job.target
        if not usable:
            job.cancel()
        remaining = max(0.0, job.deadline - started) if usable else 0.0
        # Cancelling the chat ends this wait only, never the build.
        _, pending = await asyncio.wait({job.task}, timeout=remaining + self._cancel_grace)
        logger.info(
            "[session.prepare] chat %s: session_id=%s wait_ms=%.0f",
            "joined" if usable else "replaced the build", session_id, (time.monotonic() - started) * 1000,
        )
        if pending:
            if usable:
                raise SessionPreparePending()
            return False
        self._targets.pop(session_id, None)
        return not usable

    async def close(self) -> None:
        """Cancel every job and wait a bounded time for them to release their resources."""
        self._closed = True
        tasks = [job.task for job in self._jobs.values()]
        for job in list(self._jobs.values()):
            job.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=self._cancel_grace)
