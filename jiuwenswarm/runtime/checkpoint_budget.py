# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Admit one complete checkpoint preparation/persistence per Worker process."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future
from contextlib import asynccontextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_waiters: deque[Future[None]] = deque()
_occupied = False
_owner = ContextVar("swarm_checkpoint_budget_owner", default=None)


def _release_locked() -> None:
    global _occupied
    if _waiters:
        _waiters.popleft().set_result(None)
    else:
        _occupied = False


async def _acquire() -> None:
    global _occupied
    with _lock:
        if not _occupied:
            _occupied = True
            return
        waiter: Future[None] = Future()
        _waiters.append(waiter)
    try:
        await asyncio.shield(asyncio.wrap_future(waiter))
    except asyncio.CancelledError:
        with _lock:
            if waiter.done():
                _release_locked()
            else:
                _waiters.remove(waiter)
                waiter.cancel()
        raise


@asynccontextmanager
async def admit_context_checkpoint(session_id: str | None = None):
    task = asyncio.current_task()
    if _owner.get() is task:
        yield
        return
    # The quota spans event loops. Only this task can reenter its admission.
    started = time.perf_counter()
    await _acquire()
    admitted = time.perf_counter()
    token = _owner.set(task)
    try:
        yield
    finally:
        _owner.reset(token)
        with _lock:
            _release_locked()
        wait_ms = (admitted - started) * 1000
        log = logger.info if wait_ms >= 10 else logger.debug
        log("Context checkpoint slot: session=%s wait_ms=%.1f held_ms=%.1f",
            session_id, wait_ms, (time.perf_counter() - admitted) * 1000)
