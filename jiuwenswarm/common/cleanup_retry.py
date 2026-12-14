# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Rate-limited cancellation of a task already requested to stop."""

import asyncio
import logging
import time
from collections.abc import Callable
from uuid import uuid4

logger = logging.getLogger(__name__)


_STALL_SECONDS = 300.0
_STALLED = {}


def cleanup_guidance(age: float, pending_message: str) -> str:
    if age >= _STALL_SECONDS:
        return "Cleanup stalled. Contact an operator to check the previous execution before retrying."
    return pending_message


def stalled_cleanups() -> dict[str, dict]:
    """Local operator snapshot, scoped to the calling AgentServer event loop."""
    loop = asyncio.get_running_loop()
    return {
        key: {"scope": watch.scope, "age_s": round(time.monotonic() - watch.started, 1), "task": task.get_name()}
        for key, (task, watch) in list(_STALLED.items())
        if task.get_loop() is loop and not task.done()
    }


def release_stalled_cleanup(key: str, *, writes_fenced: bool) -> bool:
    """Release one admission guard only after an operator has isolated the old writer."""
    if writes_fenced is not True or key not in stalled_cleanups():
        return False
    task, watch = _STALLED.pop(key)
    watch.released = True
    logger.error("Operator released cleanup guard: %s key=%s task=%s", watch.scope, key, task.get_name())
    if watch.on_release is not None:
        watch.on_release()
        watch.on_release = None
    return True


class CleanupRetry:
    """Retry once automatically, then only on a later explicit request."""

    def __init__(self, task: asyncio.Task, interval: float | None, scope: str = "cleanup"):
        self.started = time.monotonic()
        self.scope = scope
        self.released = False
        self.on_release: Callable[[], None] | None = None
        self._key = None
        self._interval = 0.0
        self._next = 0.0
        self._timer = None
        if interval is not None:
            self.enable_retry(task, interval)
        loop = task.get_loop()
        self._alarm = loop.call_later(_STALL_SECONDS, self._escalate, task)
        task.add_done_callback(self._finished)

    @property
    def retry_enabled(self) -> bool:
        return self._timer is not None

    def enable_retry(self, task: asyncio.Task, interval: float) -> None:
        self._interval = interval
        self._next = time.monotonic() + interval
        self._timer = task.get_loop().call_later(interval, self._retry, task)

    def _escalate(self, task: asyncio.Task) -> None:
        if task.done():
            return
        self._key = uuid4().hex
        _STALLED[self._key] = (task, self)
        logger.error("Cleanup stalled: %s key=%s age_s=%.1f", self.scope, self._key, time.monotonic() - self.started)

    def _finished(self, task: asyncio.Task) -> None:
        if self._timer:
            self._timer.cancel()
        self._alarm.cancel()
        self.on_release = None
        _STALLED.pop(self._key, None)

    def _retry(self, task: asyncio.Task) -> None:
        if task.done() or self.released:
            return
        self._next = time.monotonic() + self._interval
        logger.warning("Cleanup stalled, retrying cancellation of %s", task.get_name())
        task.cancel()

    def retry_if_due(self, task: asyncio.Task) -> None:
        if self._timer is None or self.released:
            return
        if time.monotonic() >= self._next and task.get_loop() is asyncio.get_running_loop():
            self._timer.cancel()
            self._retry(task)
