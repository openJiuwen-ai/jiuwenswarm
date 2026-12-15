# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep Front failure persistence independent of busy business executors."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar
from weakref import ReferenceType, WeakKeyDictionary, ref

_Result = TypeVar("_Result")
_IO_CONCURRENCY = 4
_IO_POOLS = {
    False: ThreadPoolExecutor(max_workers=_IO_CONCURRENCY, thread_name_prefix="failure-history-read"),
    True: ThreadPoolExecutor(max_workers=_IO_CONCURRENCY, thread_name_prefix="failure-history-write"),
}
_IO_SLOTS: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[bool, ReferenceType[asyncio.Semaphore]]
] = WeakKeyDictionary()
_IO_TASKS: set[asyncio.Task] = set()


def _slots(write: bool) -> asyncio.Semaphore:
    references = _IO_SLOTS.setdefault(asyncio.get_running_loop(), {})
    reference = references.get(write)
    slots = reference() if reference is not None else None
    if slots is None:
        slots = asyncio.Semaphore(_IO_CONCURRENCY)
        references[write] = ref(slots)
    return slots


async def run_failure_history_io(operation: Callable[[], _Result], *, write: bool = False) -> _Result:
    """Run scoped disk I/O without using the default or control query pools.

    Slow writes cannot starve pre-dispatch revision reads. Cancellation only
    stops waiting: keep the capacity slot until the native operation finishes.
    """
    slots = _slots(write)
    await slots.acquire()
    context = contextvars.copy_context()

    async def run():
        return await asyncio.get_running_loop().run_in_executor(_IO_POOLS[write], context.run, operation)

    try:
        task = asyncio.create_task(run(), name="front-failure-history-io")
    except BaseException:
        slots.release()
        raise
    _IO_TASKS.add(task)

    def completed(finished: asyncio.Task) -> None:
        _IO_TASKS.discard(finished)
        slots.release()
        if not finished.cancelled():
            finished.exception()

    task.add_done_callback(completed)
    return await asyncio.shield(task)
