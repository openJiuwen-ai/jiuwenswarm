# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep the resident Worker's shared SDK registry on its business event loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, wait
from contextvars import Context, copy_context
from functools import wraps
from typing import Any

_ASYNC_METHODS = (
    "register", "unregister", "unregister_namespace", "unregister_by_tags", "unregister_event",
)
_SYNC_METHODS = (
    "register_sync", "unregister_sync", "add_filter", "add_global_filter", "add_circuit_breaker",
    "add_hook", "enable_event_history", "reset_metrics", "has_subscribers", "get_metrics",
    "get_slow_callbacks", "get_event_history", "list_events", "list_callbacks", "get_statistics",
)


class CallbackRegistryOwner:
    """Delegate registry access from initializer threads to one owning loop.

    Only this Worker-owned framework instance is adapted. Callback execution
    retains the SDK's existing semantics. No SDK private lock is replaced.
    """

    def __init__(self, framework: Any) -> None:
        self._loop = asyncio.get_running_loop()
        self._thread = threading.get_ident()
        self._state_lock = threading.Lock()
        self._closed = False
        self._pending: set[Future] = set()
        self._tasks: set[asyncio.Task] = set()
        self._submissions: list[tuple[Future, Context, Callable, tuple, dict]] = []
        for name in _ASYNC_METHODS:
            method = getattr(framework, name, None)
            if callable(method):
                setattr(framework, name, self._wrap_async(method))
        for name in _SYNC_METHODS:
            method = getattr(framework, name, None)
            if callable(method):
                setattr(framework, name, self._wrap_sync(method))

    def _require_open(self) -> None:
        with self._state_lock:
            if self._closed or not self._loop.is_running():
                raise RuntimeError("Worker callback registry owner is closed")

    def check_owner_loop(self) -> None:
        """Require an open registry on the loop that originally bound it."""
        self._require_open()
        if self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Worker callback registry already belongs to another event loop")

    def _forget(self, future: Future) -> None:
        with self._state_lock:
            self._pending.discard(future)

    def _wrap_async(self, method: Callable) -> Callable:
        @wraps(method)
        async def invoke(*args: Any, **kwargs: Any) -> Any:
            self._require_open()
            if asyncio.get_running_loop() is self._loop:
                return await method(*args, **kwargs)
            future: Future = Future()
            with self._state_lock:
                if self._closed:
                    raise RuntimeError("Worker callback registry owner is closed")
                if not self._submissions:
                    self._loop.call_soon_threadsafe(self._flush_submissions)
                self._submissions.append((future, copy_context(), method, args, kwargs))
                self._pending.add(future)
            future.add_done_callback(self._forget)
            return await asyncio.wrap_future(future)

        setattr(invoke, "_worker_callback_registry_owner", self)
        return invoke

    def _flush_submissions(self) -> None:
        """One wakeup per burst. Keep the original context and result of each SDK call."""
        with self._state_lock:
            batch, self._submissions = self._submissions, []
        for future, context, method, args, kwargs in batch:
            if future.cancelled():
                continue
            operation = self._invoke_async(future, method, args, kwargs)
            try:
                task = context.run(self._loop.create_task, operation)
            except Exception as exc:  # noqa: BLE001 - any scheduling failure must reject the future
                operation.close()
                if future.set_running_or_notify_cancel():
                    future.set_exception(exc)
                continue
            self._tasks.add(task)
            task.add_done_callback(lambda done, target=future: self._complete(target, done))
            future.add_done_callback(lambda result, child=task: self._cancel_child(result, child))

    def _cancel_child(self, future: Future, task: asyncio.Task) -> None:
        if future.cancelled() and not self._closed:
            if not task.done() and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(task.cancel)

    def _complete(self, future: Future, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            future.cancel()
            return
        error = task.exception()
        if future.set_running_or_notify_cancel():
            if error is None:
                future.set_result(task.result())
            else:
                future.set_exception(error)

    async def _invoke_async(self, future: Future, method: Callable, args: tuple, kwargs: dict) -> Any:
        if future.cancelled():
            raise asyncio.CancelledError
        self._require_open()
        return await method(*args, **kwargs)

    def _wrap_sync(self, method: Callable) -> Callable:
        @wraps(method)
        def invoke(*args: Any, **kwargs: Any) -> Any:
            self._require_open()
            if threading.get_ident() == self._thread:
                return method(*args, **kwargs)
            future: Future = Future()
            with self._state_lock:
                if self._closed:
                    raise RuntimeError("Worker callback registry owner is closed")
                self._pending.add(future)
                try:
                    self._loop.call_soon_threadsafe(self._invoke_sync, future, method, args, kwargs)
                except RuntimeError:
                    self._pending.discard(future)
                    raise
            future.add_done_callback(self._forget)
            while not future.done():
                wait((future,), timeout=0.25)
                if not future.done() and not self._loop.is_running():
                    future.cancel()
                    if not future.done():
                        raise RuntimeError("Worker callback registry owner is closed")
            try:
                return future.result()
            except CancelledError:
                raise RuntimeError("Worker callback registry owner is closed") from None

        return invoke

    def _invoke_sync(self, future: Future, method: Callable, args: tuple, kwargs: dict) -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            self._require_open()
            result = method(*args, **kwargs)
        except BaseException as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)

    def close(self) -> None:
        """Reject submissions and release waiters without a cancellation point."""
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("Worker callback registry must close on its owner loop")
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            pending = tuple(self._pending)
            self._submissions.clear()
        for future in pending:
            future.cancel()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()

    async def aclose(self) -> None:
        """Join forwarded tasks after closing the registry dispatch entrance."""
        self.close()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        # Let already queued submissions observe closure and settle their
        # concurrent futures before the Worker's event loop is closed.
        await asyncio.sleep(0)


def bind_callback_registry_owner(framework: Any) -> CallbackRegistryOwner:
    """Bind once before extensions and agents can initialize in other threads."""
    method = getattr(framework, "register", None)
    owner = getattr(method, "_worker_callback_registry_owner", None)
    if isinstance(owner, CallbackRegistryOwner):
        owner.check_owner_loop()
        return owner
    return CallbackRegistryOwner(framework)
