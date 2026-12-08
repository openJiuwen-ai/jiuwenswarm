# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bound concurrent checkpoint preparation and persistence across Worker loops."""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)
OWNED_ROUND_CHECKPOINT = "_jiuwenswarm_owned_round_checkpoint"
_DEFAULT_CONCURRENCY = 4
_MAX_CONCURRENCY = 4


def _configured_concurrency() -> int:
    raw = os.getenv("JIUWENSWARM_CHECKPOINT_CONCURRENCY", str(_DEFAULT_CONCURRENCY))
    try:
        value = int(raw)
        if 1 <= value <= _MAX_CONCURRENCY:
            return value
    except ValueError:
        pass
    logger.warning("Invalid JIUWENSWARM_CHECKPOINT_CONCURRENCY; using %s", _DEFAULT_CONCURRENCY)
    return _DEFAULT_CONCURRENCY


_concurrency = _configured_concurrency()
_lock = threading.Lock()
_waiters: deque[tuple[str | None, Future[None]]] = deque()
_active_sessions: set[str] = set()
_occupied = 0
_owner = ContextVar("swarm_checkpoint_budget_owner", default=None)
_source = ContextVar("swarm_checkpoint_source", default="native")
_phases: ContextVar[dict[str, float] | None] = ContextVar("swarm_checkpoint_phases", default=None)


@contextmanager
def checkpoint_source(source: str):
    """Label an existing native commit without changing its storage path."""
    token = _source.set(source)
    try:
        yield
    finally:
        _source.reset(token)


@contextmanager
def checkpoint_phase(name: str):
    phases = _phases.get()
    if phases is None or _owner.get() is not asyncio.current_task():
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        phases[name] = phases.get(name, 0.0) + (time.perf_counter() - started) * 1000


def _reserve_locked(session_id: str | None) -> None:
    global _occupied
    _occupied += 1
    if session_id is not None:
        _active_sessions.add(session_id)


def _release_locked(session_id: str | None) -> None:
    global _occupied
    _occupied -= 1
    if session_id is not None:
        _active_sessions.remove(session_id)
    # Preserve FIFO among eligible requests without letting a busy Session
    # prevent a different Session from using a free slot.
    for entry in _waiters:
        waiting_session, waiter = entry
        if waiting_session not in _active_sessions:
            _waiters.remove(entry)
            _reserve_locked(waiting_session)
            waiter.set_result(None)
            break


async def _acquire(session_id: str | None) -> None:
    with _lock:
        if _occupied < _concurrency and session_id not in _active_sessions:
            _reserve_locked(session_id)
            return
        waiter: Future[None] = Future()
        entry = (session_id, waiter)
        _waiters.append(entry)
    try:
        await asyncio.shield(asyncio.wrap_future(waiter))
    except asyncio.CancelledError:
        with _lock:
            if waiter.done():
                _release_locked(session_id)
            else:
                _waiters.remove(entry)
                waiter.cancel()
        raise


@asynccontextmanager
async def admit_context_checkpoint(session_id: str | None = None, *, source: str | None = None):
    task = asyncio.current_task()
    if _owner.get() is task:
        yield
        return
    # The quota spans event loops. Only this task can reenter its admission.
    started = time.perf_counter()
    await _acquire(session_id)
    admitted = time.perf_counter()
    token = _owner.set(task)
    phases: dict[str, float] = {}
    phase_token = _phases.set(phases)
    try:
        yield
    finally:
        _phases.reset(phase_token)
        _owner.reset(token)
        with _lock:
            _release_locked(session_id)
        wait_ms = (admitted - started) * 1000
        log = logger.info if wait_ms >= 10 else logger.debug
        if logger.isEnabledFor(logging.INFO if wait_ms >= 10 else logging.DEBUG):
            timing = " ".join(f"{name}_ms={elapsed:.1f}" for name, elapsed in phases.items())
            log("Context checkpoint slot: session=%s wait_ms=%.1f held_ms=%.1f source=%s %s",
                session_id, wait_ms, (time.perf_counter() - admitted) * 1000, source or _source.get(), timing)
