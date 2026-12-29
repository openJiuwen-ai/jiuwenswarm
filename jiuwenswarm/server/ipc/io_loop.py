# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Own IPC transports on one process-local thread, separate from Runtime."""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import threading
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any, ParamSpec, TypeVar
from weakref import WeakValueDictionary

_P = ParamSpec("_P")
_T = TypeVar("_T")
_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop, _thread
    with _lock:
        if _loop is None:
            ready = threading.Event()

            def run() -> None:
                global _loop
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                _loop = loop
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    tasks = asyncio.all_tasks(loop)
                    for task in tasks:
                        task.cancel()
                    if tasks:
                        loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
                    loop.run_until_complete(loop.shutdown_asyncgens())
                    loop.close()

            _thread = threading.Thread(target=run, name="runtime-ipc-loop", daemon=True)
            _thread.start()
            if not ready.wait(5):
                raise RuntimeError("IPC event loop did not start")
        loop = _loop
        if loop is None:
            raise RuntimeError("IPC event loop is unavailable")
        return loop


class _CallbackBatch(list[Callable[[], None]]):
    """Weak-referenceable batch owned by the scheduled event-loop handle."""


# Closing a loop can discard a handle without ever running _drain. The index
# must not keep either the loop or its callbacks alive in that case.
_batch_lock = threading.Lock()
_pending: WeakValueDictionary[int, _CallbackBatch] = WeakValueDictionary()
_BATCH_LIMIT = 64


def _post(loop: asyncio.AbstractEventLoop, callback: Callable[[], None]) -> None:
    with _batch_lock:
        batch = _pending.get(id(loop))
        if batch is not None and len(batch) < _BATCH_LIMIT and not loop.is_closed():
            batch.append(callback)
            return
        batch = _CallbackBatch([callback])
        loop.call_soon_threadsafe(_drain, loop, batch, context=contextvars.Context())
        _pending[id(loop)] = batch


def _post_if_open(loop: asyncio.AbstractEventLoop, callback: Callable[[], None]) -> None:
    """A peer may finish shutdown between cancellation and its acknowledgement."""
    try:
        _post(loop, callback)
    except RuntimeError:
        if not loop.is_closed():
            raise


def _drain(loop: asyncio.AbstractEventLoop, batch: _CallbackBatch) -> None:
    with _batch_lock:
        if _pending.get(id(loop)) is batch:
            del _pending[id(loop)]
    for callback in batch:
        try:
            callback()
        except Exception as exc:  # noqa: BLE001 - one failed callback must not break the batch
            loop.call_exception_handler({"message": "IPC callback failed", "exception": exc})


async def on_loop(loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, _T]) -> _T:
    """Await on the owner loop, propagating cancellation to the submitted work."""
    caller = asyncio.get_running_loop()
    if caller is loop:
        return await coro
    reply = caller.create_future()
    context = contextvars.copy_context()
    task = None

    def completed(done: asyncio.Future[_T]) -> None:
        # Read the task only on its owner loop, even after it has completed.
        cancelled = done.cancelled()
        error = None if cancelled else done.exception()
        if not cancelled and error is None:
            result = done.result()

        def settle() -> None:
            if reply.done():
                return
            if cancelled:
                reply.cancel()
            elif error is not None:
                reply.set_exception(error)
            else:
                reply.set_result(result)

        _post_if_open(caller, settle)

    def start() -> None:
        nonlocal task
        try:
            task = context.run(loop.create_task, coro)
        except Exception as exc:  # noqa: BLE001 - route any scheduling failure to the caller
            coro.close()
            failure = loop.create_future()
            failure.set_exception(exc)
            completed(failure)
            return
        task.add_done_callback(completed)

    def cancel() -> None:
        if task is not None:
            task.cancel()

    try:
        _post(loop, start)
    except BaseException:
        coro.close()
        raise
    try:
        return await reply
    except asyncio.CancelledError:
        _post_if_open(loop, cancel)
        raise


def ipc_io(func: Callable[_P, Coroutine[Any, Any, _T]]) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """Keep connection establishment, authentication and disposal on the I/O loop."""
    @wraps(func)
    async def call(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        return await on_loop(_get_loop(), func(*args, **kwargs))

    return call


def _shutdown() -> None:
    loop, thread = _loop, _thread
    if loop is not None and not loop.is_closed():
        loop.call_soon_threadsafe(loop.stop)
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2)


atexit.register(_shutdown)
