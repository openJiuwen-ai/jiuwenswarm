# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in wait edges. Track only successful acquisitions and remove cancelled waits."""

import asyncio
import threading
from contextlib import contextmanager
from typing import Callable, Iterator

_owners = {}
_waiting = {}
_depth = {}


def edges() -> list[dict]:
    owners = _owners.copy()
    return [{"waiter": waiter, "lock": key, "owner": owners.get(key)}
            for waiter, key in list(_waiting.items())[:128]]


def _own(key: int, actor: str) -> None:
    _depth[key] = _depth.get(key, 0) + 1 if _owners.get(key) == actor else 1
    _owners[key] = actor


def _drop(key: int, actor: str | None = None) -> None:
    if actor and _owners.get(key) != actor:
        return
    if _depth.get(key, 0) > 1:
        _depth[key] -= 1
    else:
        _owners.pop(key, None)
        _depth.pop(key, None)


@contextmanager
def tracked(lock: object) -> Iterator[None]:
    """Wrap a suspect thread Lock or RLock in a controlled harness."""
    actor = f"thread-{threading.get_ident()}"
    key = id(lock)
    _waiting[actor] = key
    try:
        lock.acquire()
    finally:
        _waiting.pop(actor, None)
    _own(key, actor)
    try:
        yield
    finally:
        lock.release()
        _drop(key, actor)


def instrument_async() -> Callable[[], None]:
    """Temporarily trace standard asyncio.Lock without replacing task factories."""
    original_acquire = asyncio.Lock.acquire
    original_release = asyncio.Lock.release

    async def acquire(lock: asyncio.Lock) -> bool:
        actor = f"task-{id(asyncio.current_task())}"
        key = id(lock)
        _waiting[actor] = key
        try:
            result = await original_acquire(lock)
            if result:
                _own(key, actor)
            return result
        finally:
            _waiting.pop(actor, None)

    def release(lock: asyncio.Lock) -> None:
        original_release(lock)
        _drop(id(lock))

    def restore() -> None:
        if asyncio.Lock.acquire is acquire:
            asyncio.Lock.acquire = original_acquire
        if asyncio.Lock.release is release:
            asyncio.Lock.release = original_release
        _owners.clear()
        _waiting.clear()
        _depth.clear()

    asyncio.Lock.acquire = acquire
    asyncio.Lock.release = release
    return restore
