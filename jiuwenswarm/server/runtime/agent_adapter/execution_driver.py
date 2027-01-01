# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Execution ownership between an SDK producer and an independent consumer."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any
import logging


logger = logging.getLogger(__name__)


class ExecutionDriver:
    """Own one bounded producer, its output lease and cancellation terminal state.

    Producer completion is signalled outside the queue: cancellation can never
    deadlock trying to put an EOF into a full queue after the consumer leaves.
    Consumers may attach projection work to the same queue, but its lifetime is
    still owned here, rather than by an SDK adapter or a WebSocket connection.
    """

    def __init__(
        self, produce: Callable[[], AsyncIterator[Any]], *, capacity: int,
        hard_deadline: float | None = None,
        on_producer_error: Callable[[BaseException], None] | None = None,
        on_deadline: Callable[[], Any] | None = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("execution queue must be bounded")
        self._hard_deadline = hard_deadline
        self._on_producer_error = on_producer_error
        self._on_deadline = on_deadline
        self.queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=capacity)
        self.done = asyncio.Event()
        self.cancellation: asyncio.CancelledError | None = None
        self._produce = produce
        self._task: asyncio.Task | None = None
        self._closing = False

    def start(self) -> None:
        if self._task is not None:
            raise RuntimeError("execution producer already started")
        self._task = asyncio.create_task(self._run(), name="adapter-execution-producer")

    async def _put(self, kind: str, value: Any) -> None:
        # An SDK iterator can suppress task cancellation during cleanup. Once
        # the consumer leaves, no one can make space for late chunks or errors.
        if self._closing:
            raise asyncio.CancelledError
        await self.queue.put((kind, value))

    async def _run(self) -> None:
        stream = None
        deadline_scope = None

        async def _relay(producer_stream: AsyncIterator[Any]) -> None:
            async for chunk in producer_stream:
                await self._put("chunk", chunk)

        try:
            stream = self._produce()
            if self._hard_deadline is not None:
                # Hard deadline bounds whatever the producer is blocked on
                # (model call, subprocess wait, MCP call) — the only
                # real-time bound on an in-flight blocking batch.
                deadline_scope = asyncio.timeout_at(self._hard_deadline)
                async with deadline_scope:
                    await _relay(stream)
            else:
                await _relay(stream)
        except asyncio.CancelledError as exc:
            self.cancellation = exc
            raise
        except (TimeoutError, asyncio.TimeoutError) as exc:
            # The timeout context converts its own cancellation into
            # TimeoutError after the CancelledError arm above recorded it;
            # it is not a user cancel and must not be re-raised afterwards.
            if deadline_scope is None or not deadline_scope.expired():
                # Not our scope: a wait_for/aiohttp timeout from inside the
                # producer surfaced as TimeoutError.  It keeps the legacy
                # generic-error contract instead of being booked as a guard
                # trip, which would mislabel the ledger and the client error.
                if self._on_producer_error is not None:
                    self._on_producer_error(exc)
                logger.exception("adapter stream producer failed")
                try:
                    await self._put("error", exc)
                except asyncio.CancelledError as cancel_exc:
                    self.cancellation = cancel_exc
                    raise
            else:
                self.cancellation = None
                deadline_error = self._on_deadline() if self._on_deadline else None
                if deadline_error is None:
                    deadline_error = RuntimeError("producer hard deadline exceeded")
                try:
                    await self._put("error", deadline_error)
                except asyncio.CancelledError as cancel_exc:
                    self.cancellation = cancel_exc
                    raise
        except Exception as exc:
            if self._on_producer_error is not None:
                self._on_producer_error(exc)
            logger.exception("adapter stream producer failed")
            try:
                await self._put("error", exc)
            except asyncio.CancelledError as cancel_exc:
                self.cancellation = cancel_exc
                raise
        finally:
            try:
                close = getattr(stream, "aclose", None)
                if callable(close):
                    try:
                        await close()
                    except asyncio.CancelledError as exc:
                        self.cancellation = exc
                        raise
                    except Exception:
                        logger.debug("adapter producer close failed", exc_info=True)
            finally:
                self.done.set()

    async def close(self) -> None:
        task = self._task
        if task is None:
            return
        if not task.done():
            self._closing = True
            task.cancel()
        cancellation = None
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError as exc:
                if task.done():
                    break
                cancellation = exc
            except Exception:
                logger.debug("adapter producer cleanup failed", exc_info=True)
                break
        if cancellation is not None:
            raise cancellation

    def raise_if_cancelled(self) -> None:
        if self.cancellation is not None:
            raise self.cancellation
