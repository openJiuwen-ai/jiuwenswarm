# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Observe and retry one JEV request without regenerating reference proposals."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable
from uuid import uuid4

from openjiuwen.core.common.logging import LogEventType, LogManager
from openjiuwen.core.common.logging.events import EventStatus

from jiuwenswarm.server.runtime.moa_retry import retry_delay, retry_reason
from jiuwenswarm.server.runtime.reference_diagnostics import _error_details, _identifiers
from jiuwenswarm.server.runtime.reference_stream_diagnostics import record_diagnostic_failure


def _request_size(state: Any, questions: dict[str, Any], model: str | None) -> int | None:
    """Measure the local request projection without retaining its contents."""
    try:
        def encode(value: Any) -> Any:
            return value.model_dump(exclude_none=True)

        return len(json.dumps(
            {"state": state, "questions": questions, "model": model}, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False, default=encode,
        ))
    except Exception:
        return None


def _emit(data: dict[str, Any], event: str, outcome: str | None = None) -> None:
    from jiuwenswarm.server.runtime.moa_policy_evolution import record_collaboration_event

    record_collaboration_event("jev", event, outcome, stage=data.get("stage"))
    try:
        metadata = {**data, "event": event, "outcome": outcome}
        starting = event in {"start", "attempt_start", "retry_wait"}
        status = EventStatus.PENDING if starting else EventStatus.SUCCESS
        event_type = LogEventType.LLM_CALL_START if starting else LogEventType.LLM_CALL_END
        if outcome not in {None, "success"}:
            status = EventStatus.CANCELLED if outcome == "cancelled" else EventStatus.FAILURE
            event_type = LogEventType.LLM_CALL_ERROR
        LogManager.get_logger("moa_jev").info(
            "MoA JEV call", event_type=event_type, status=status, metadata=metadata,
        )
    except Exception:
        record_diagnostic_failure(data, "jev_emit")


async def invoke_jev(
    invoke: Callable[..., Awaitable[Any]], state: Any, questions: dict[str, Any], *,
    model: str | None, request_timeout: float | None, max_attempts: int, default_timeout: float,
    operation_id: str | None = None,
) -> Any:
    """Share one deadline across retries, request execution and backoff."""
    budget = default_timeout if request_timeout is None else request_timeout
    started = time.monotonic()
    deadline_at = started + budget
    data: dict[str, Any] = {}
    try:
        data.update({
            "jev_call_id": uuid4().hex,
            "operation_id": operation_id,
            "stage": "execution" if set(questions) == {"execution_quality"} else "proposal",
            "request_size_characters": _request_size(state, questions, model),
            "request_size_source": "local_state_questions_projection",
            "result_scope": "client_response_schema", "score_validation_observed": False,
            "budget_seconds": budget, "max_attempts": max_attempts, "attempt_count": 0,
        })
        data.update(_identifiers())
    except Exception:
        record_diagnostic_failure(data, "jev_initialization")
    _emit(data, "start")
    deadline = asyncio.timeout(budget)
    try:
        async with deadline:
            for attempt in range(1, max_attempts + 1):
                attempt_started = time.monotonic()
                remaining = deadline_at - attempt_started
                if remaining <= 0:
                    raise TimeoutError("JEV call deadline exceeded")
                try:
                    data.update({"attempt_id": None, "attempt_count": attempt, "remaining_seconds": remaining})
                    data["attempt_id"] = uuid4().hex
                except Exception:
                    record_diagnostic_failure(data, "jev_attempt")
                _emit(data, "attempt_start")
                try:
                    response = await invoke(
                        state=state, questions=questions, model=model, request_timeout=remaining,
                    )
                except asyncio.CancelledError:
                    _emit({**data, "attempt_elapsed_seconds": time.monotonic() - attempt_started},
                          "attempt_terminal", "cancelled")
                    raise
                except Exception as error:
                    reason = retry_reason(error, jev=True)
                    delay, source = retry_delay(error, attempt) if reason is not None else (0.0, "none")
                    remaining = deadline_at - time.monotonic()
                    retrying = reason is not None and attempt < max_attempts and delay < remaining
                    details = {}
                    try:
                        details = _error_details(error)
                    except Exception:
                        record_diagnostic_failure(data, "jev_attempt_error")
                    _emit({
                        **data, **details, "attempt_elapsed_seconds": time.monotonic() - attempt_started,
                        "retry_reason": reason, "retry_scheduled": retrying, "remaining_seconds": max(0, remaining),
                    }, "attempt_terminal", "error")
                    if not retrying:
                        raise
                    wait_started = time.monotonic()
                    try:
                        await asyncio.sleep(delay)
                    finally:
                        _emit({
                            **data, "retry_reason": reason, "delay_source": source, "planned_delay_seconds": delay,
                            "actual_delay_seconds": time.monotonic() - wait_started,
                            "remaining_seconds": max(0, deadline_at - time.monotonic()),
                        }, "retry_wait")
                else:
                    _emit({**data, "attempt_elapsed_seconds": time.monotonic() - attempt_started},
                          "attempt_terminal", "success")
                    break
        if deadline.expired():
            raise TimeoutError("JEV call deadline exceeded")
    except asyncio.CancelledError:
        _emit({**data, "elapsed_seconds": time.monotonic() - started}, "terminal", "cancelled")
        raise
    except Exception as error:
        details = {}
        try:
            details = _error_details(error)
        except Exception:
            record_diagnostic_failure(data, "jev_terminal_error")
        _emit({**data, **details, "elapsed_seconds": time.monotonic() - started}, "terminal",
              "deadline_exceeded" if deadline.expired() else "error")
        raise
    _emit({**data, "elapsed_seconds": time.monotonic() - started}, "terminal", "success")
    return response
