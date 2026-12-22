"""Async boundary for synchronous history persistence and queue backpressure."""
from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, Callable, TypeVar

from jiuwenswarm.common.eval_mode import is_eval_mode, is_single_use_evaluation


# Kept as a module-level alias so existing tests can patch this name directly.
_SKIP_EVAL_PROCESS_HISTORY = is_eval_mode()
_EVAL_PROCESS_EVENTS = frozenset({"context.usage", "chat.llm_call_end", "chat.usage_metadata"})
_T = TypeVar("_T")


def skips_process_history(event_type: str | None) -> bool:
    """Apply the evaluation filter to transcript persistence only."""
    return _SKIP_EVAL_PROCESS_HISTORY and event_type in _EVAL_PROCESS_EVENTS


async def run_history_io(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Drain an accepted write before propagating cancellation to its caller.

    Cancelling a to_thread await cannot stop the running function. Waiting for
    it preserves the ordering between the record and subsequent cleanup writes.
    """
    from jiuwenswarm.server.runtime.session.session_history import append_history_record

    if fn is append_history_record and not args:
        if is_single_use_evaluation(kwargs.get("mode")) or skips_process_history(kwargs.get("event_type")):
            return None
        from jiuwenswarm.server.runtime.session.history_events import try_append_platform_history
        from jiuwenswarm.server.runtime.session.session_history_ops import SessionHistoryError

        handled, receipt = await try_append_platform_history(kwargs)
        if handled:
            if receipt is not None and receipt.status == "rejected":
                raise SessionHistoryError("APPEND_REJECTED")
            return receipt
    return await drain_history_io(asyncio.to_thread(fn, *args, **kwargs))


async def drain_history_io(operation: Coroutine[Any, Any, _T]) -> _T:
    """Drain queue admission and its accepted write before propagating cancellation."""
    task = asyncio.create_task(operation)
    cancelled = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancelled = exc
    if cancelled is not None:
        raise cancelled
    return result


def stream_chunk_writes_history(chunk: Any) -> bool:
    kind = getattr(chunk, "type", None)
    if kind is None and isinstance(chunk, dict):
        kind = chunk.get("type")
    return getattr(kind, "value", kind) in (
        "subagent_updated", "subagent_message", "subagent_activity",
    )


async def run_stream_parser(parser: Callable[..., Any], chunk: Any, **kwargs: Any) -> Any:
    """Only persistence-bearing chunks need a thread; tokens stay on the loop."""
    if stream_chunk_writes_history(chunk):
        return await run_history_io(parser, chunk, **kwargs)
    return parser(chunk, **kwargs)
