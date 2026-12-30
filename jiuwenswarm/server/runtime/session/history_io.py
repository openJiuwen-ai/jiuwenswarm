"""Async boundary for synchronous history persistence and queue backpressure."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from typing import Any, TypeVar

from jiuwenswarm.common.eval_mode import is_eval_mode, is_single_use_evaluation

# Kept as a module-level alias so existing tests can patch this name directly.
_SKIP_EVAL_PROCESS_HISTORY = is_eval_mode()
_EVAL_PROCESS_EVENTS = frozenset({"context.usage", "chat.llm_call_end", "chat.usage_metadata"})
_T = TypeVar("_T")
TEAM_GOAL_LIMIT_NOTICE = "goal_attempt_limit"


def is_team_goal_limit_notice(event: Mapping[str, Any]) -> bool:
    """Identify notices persisted once by the Team stream producer."""
    return event.get("event_type") == "chat.notice" and event.get("notice_type") == TEAM_GOAL_LIMIT_NOTICE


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

    async def operation():
        if fn is append_history_record and not args:
            from jiuwenswarm.server.runtime.session.history_events import (
                try_append_platform_history,
            )
            from jiuwenswarm.server.runtime.session.session_history_ops import (
                SessionHistoryError,
            )

            # Queue ownership is a persistence option, not part of the event's
            # canonical record. The platform event already confirms its commit.
            record = dict(kwargs)
            record.pop("wait_for_write", None)
            handled, receipt = await try_append_platform_history(record)
            if handled:
                if receipt is not None and receipt.status == "rejected":
                    raise SessionHistoryError("APPEND_REJECTED")
                return None
        if fn is append_history_record and kwargs.get("channel_id") == "ag-ui":
            kwargs["wait_for_write"] = True
        return await asyncio.to_thread(fn, *args, **kwargs)

    return await drain_history_io(operation())


async def drain_history_io(operation: Coroutine[Any, Any, _T]) -> _T:
    """Wait for accepted writes before propagating cancellation."""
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


async def run_stream_parser(
    parser: Callable[..., Any], chunk: Any, *, projection_owner: Any = None,
    projection_parent_session_id: str | None = None, **kwargs: Any,
) -> Any:
    """Parse on the loop, then explicitly commit neutral subagent events.

    A parser is a pure SDK adapter. The consumer owns projection and commits;
    ordinary tokens never dispatch a thread, and silent transcripts still pass
    through the accepted-write cancellation barrier.
    """
    parsed = parser(chunk, **kwargs)
    from jiuwenswarm.common.execution_guard_messages import localize_parsed_guard_payload
    from jiuwenswarm.server.runtime.agent_adapter.subagent_projection import (
        project_stream_event,
    )

    parsed = localize_parsed_guard_payload(parsed)
    return await project_stream_event(
        parsed, owner=projection_owner, parent_session_id=projection_parent_session_id,
    )
