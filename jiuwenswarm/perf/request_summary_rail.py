# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""RequestSummaryRail — collect per-request performance summaries via DeepAgent hooks."""

from __future__ import annotations

import functools
import itertools
import logging
import os
import time
from typing import Any

from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.perf.collector import get_perf_collector
from jiuwenswarm.perf.config import get_perf_summary_config
from jiuwenswarm.perf.context import (
    clear_current_llm_call,
    clear_request_context,
    extract_session_id_from_callback,
    get_current_llm_call,
    get_request_context,
    increment_react_iteration,
    pop_tool_start,
    reset_react_iteration,
    resolve_task_id,
    set_current_llm_call,
    set_tool_start,
    set_request_context,
)
from jiuwenswarm.perf.events import LlmPerfEvent, ToolPerfEvent
from jiuwenswarm.perf.extract import (
    current_trace_id_hex,
    extract_agent_id,
    extract_llm_error,
    extract_llm_result,
    extract_model_info,
    extract_react_iteration,
    extract_stream_source_id,
    extract_tool_call_info,
    extract_tool_error,
    extract_tool_result,
    extract_usage_tokens,
    llm_status_from_ctx,
    tool_status_from_result,
)
from jiuwenswarm.perf.guard import run_perf_safe
from jiuwenswarm.perf.timing_log import CallTimingKey

logger = logging.getLogger(__name__)
_MODEL_TIMING = "agent.model.call"
_TOOL_TIMING = "agent.tool.call"
_TOOL_TIMING_SEQ_ATTR = "jiuwenswarm_tool_timing_sequence"
_MEMORY_SEARCH_TOOLS = frozenset({"memory_search", "external_memory_search"})
_timing_call_sequence = itertools.count()


def _timing_iteration(ctx: Any) -> int:
    # The summary's perf counter also advances on retries. Use the SDK's
    # iteration for detail logs so retries stay in the same ReAct round.
    iteration = getattr(getattr(ctx, "inputs", None), "react_iteration", 0)
    if not iteration:
        iteration = (getattr(ctx, "extra", None) or {}).get("_react_iteration", 0)
    return iteration if isinstance(iteration, int) else 0


def _hook_safe(method):
    @functools.wraps(method)
    async def wrapper(self: RequestSummaryRail, *args, **kwargs):
        if self.is_hook_degraded():
            return None
        try:
            return await method(self, *args, **kwargs)
        except Exception as exc:
            self.register_hook_failure(method.__name__, exc)
            return None

    return wrapper


def _resolve_request_id(req_ctx: dict[str, Any] | None) -> str | None:
    if req_ctx is None:
        return None
    request_id = str(req_ctx.get("request_id") or "").strip()
    return request_id or None


class RequestSummaryRail(DeepAgentRail):
    """Collect llm/tool timings into request_summaries.jsonl."""

    priority = 11

    def __init__(self, *, record_only: bool = False) -> None:
        super().__init__()
        self._record_only = record_only
        self._deep_agent: Any | None = None
        self._fixed_agent_id: str = ""
        self._bound_request_ctx: dict[str, Any] | None = None
        self._failure_count = 0
        self._degraded = False
        try:
            self._failure_threshold = int(os.getenv("PERF_SUMMARY_HOOK_FAILURE_THRESHOLD", "10"))
        except ValueError:
            self._failure_threshold = 10

    def init(self, agent: Any) -> None:
        """Store DeepAgent reference for stable card.id extraction."""
        self._deep_agent = agent
        # Freeze owner id at init so TaskTool's nested subagent invoke cannot
        # relabel this rail's subsequent parent after_tool_call events.
        self._fixed_agent_id = extract_agent_id(agent, deep_agent=agent)

    def _event_agent_id(self, ctx: Any) -> str:
        if self._fixed_agent_id:
            return self._fixed_agent_id
        agent = getattr(ctx, "agent", None) if ctx is not None else None
        return extract_agent_id(agent, deep_agent=self._deep_agent)

    def is_hook_degraded(self) -> bool:
        return self._degraded

    def register_hook_failure(self, hook_name: str, exc: Exception) -> None:
        self._failure_count += 1
        logger.warning(
            "[RequestSummaryRail] hook %s failed (%d/%d): %s",
            hook_name,
            self._failure_count,
            self._failure_threshold,
            exc,
        )
        if self._failure_count >= self._failure_threshold:
            self._degraded = True
            logger.warning(
                "[RequestSummaryRail] circuit breaker tripped — hooks disabled until restart"
            )

    def bind_request_context(self, ctx: dict[str, Any] | None) -> None:
        """Keep a task-independent binding for interaction-round hooks."""
        self._bound_request_ctx = ctx

    def clear_bound_request_context(self) -> None:
        self._bound_request_ctx = None

    def _active_request_context(self, callback_ctx: Any = None) -> dict[str, Any] | None:
        """Resolve request meta across stream Task vs interaction-round Task.

        Preference order:
        1. task-local ContextVar (stream / same-task callers)
        2. rail instance binding (parent adapter set at request entry)
        3. session registry (subagent rails / round Task without ContextVar)
        """
        ctx = get_request_context()
        if ctx is not None:
            return ctx
        if self._bound_request_ctx is not None:
            return self._bound_request_ctx
        session_id = extract_session_id_from_callback(callback_ctx)
        if session_id:
            return get_request_context(session_id=session_id)
        return None

    def set_request_context(
        self,
        *,
        channel_id: str = "",
        session_id: str = "",
        request_id: str = "",
        mode: str = "agent.plan",
        trace_id: str | None = None,
        service_id: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        if not get_perf_summary_config().enabled:
            return

        def _bind() -> None:
            ctx = set_request_context(
                session_id=session_id,
                request_id=request_id,
                channel_id=channel_id,
                mode=mode,
                trace_id=trace_id,
                service_id=service_id,
                agent_id=agent_id,
            )
            self.bind_request_context(ctx)

        run_perf_safe(
            "RequestSummaryRail",
            "set_request_context",
            _bind,
        )

    @_hook_safe
    async def before_invoke(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return
        reset_react_iteration()

    @_hook_safe
    async def after_invoke(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return
        if self._record_only:
            return
        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is None:
            return

        status = "error" if getattr(ctx, "error", None) else "ok"
        trace_id = current_trace_id_hex()
        acc = get_perf_collector().get_accumulator(request_id)
        if acc is not None and trace_id:
            acc.meta = acc.meta.with_trace_id(trace_id)
        get_perf_collector().finalize_request(request_id, status=status)
        session_id = str((req_ctx or {}).get("session_id") or "") or None
        clear_request_context(session_id=session_id, request_id=request_id)
        self.clear_bound_request_context()

    @_hook_safe
    async def before_model_call(self, ctx: Any) -> None:
        config = get_perf_summary_config()
        if not config.enabled:
            return
        increment_react_iteration()
        call_id = str(time.monotonic_ns())
        if config.timing_logs_enabled:
            # Windows may return the same clock tick for consecutive attempts.
            call_id = f"{call_id}-{next(_timing_call_sequence)}"
        started_at = time.monotonic()
        set_current_llm_call(call_id, started_at)
        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is not None:
            collector = get_perf_collector()
            collector.mark_llm_in_flight(request_id, True)
            if config.timing_logs_enabled and not getattr(ctx, "has_force_finish_request", False):
                model, _ = extract_model_info(getattr(ctx, "agent", None))
                collector.begin_call_timing(
                    request_id, _MODEL_TIMING, call_id, started_at,
                    llm_call_id=call_id, model=model, agent_id=self._event_agent_id(ctx),
                    iteration=_timing_iteration(ctx), attempt=getattr(ctx, "retry_attempt", 0) + 1,
                )

    @_hook_safe
    async def after_model_call(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return
        call_id, start_monotonic = get_current_llm_call()
        if not call_id or start_monotonic is None:
            clear_current_llm_call()
            return

        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is None:
            clear_current_llm_call()
            return
        get_perf_collector().mark_llm_in_flight(request_id, False)

        duration_ms = max(0.0, (time.monotonic() - start_monotonic) * 1000.0)
        agent = getattr(ctx, "agent", None)
        model_name, _ = extract_model_info(agent)
        result = extract_llm_result(ctx)
        input_tokens, output_tokens, cache_read, reasoning_tokens = extract_usage_tokens(
            result
        )
        acc = get_perf_collector().get_accumulator(request_id)
        if acc is not None and cache_read:
            acc.cache_read_tokens += cache_read

        llm_status = llm_status_from_ctx(ctx)
        if get_perf_summary_config().timing_logs_enabled:
            get_perf_collector().finish_call_timing(request_id, _MODEL_TIMING, call_id, llm_status)
        event = LlmPerfEvent(
            llm_call_id=str(call_id),
            duration_ms=duration_ms,
            model=model_name,
            iteration=extract_react_iteration(ctx),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            status=llm_status,
            agent_id=self._event_agent_id(ctx),
            task_id=resolve_task_id(request_ctx=req_ctx),
            stream_source_id=extract_stream_source_id(ctx),
            error_message=extract_llm_error(ctx) if llm_status != "ok" else None,
            reasoning_tokens=reasoning_tokens,
        )
        get_perf_collector().record_llm(request_id, event)
        clear_current_llm_call()

    @_hook_safe
    async def on_model_exception(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return
        call_id, start_monotonic = get_current_llm_call()
        if not call_id or start_monotonic is None:
            clear_current_llm_call()
            return

        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is None:
            clear_current_llm_call()
            return
        get_perf_collector().mark_llm_in_flight(request_id, False)

        if get_perf_summary_config().timing_logs_enabled:
            get_perf_collector().finish_call_timing(request_id, _MODEL_TIMING, call_id, "error")

        duration_ms = max(0.0, (time.monotonic() - start_monotonic) * 1000.0)
        agent = getattr(ctx, "agent", None)
        model_name, _ = extract_model_info(agent)
        event = LlmPerfEvent(
            llm_call_id=str(call_id),
            duration_ms=duration_ms,
            model=model_name,
            iteration=extract_react_iteration(ctx),
            input_tokens=0,
            output_tokens=0,
            status="error",
            agent_id=self._event_agent_id(ctx),
            task_id=resolve_task_id(request_ctx=req_ctx),
            stream_source_id=extract_stream_source_id(ctx),
            error_message=extract_llm_error(ctx) or "model exception",
        )
        get_perf_collector().record_llm(request_id, event)
        clear_current_llm_call()

    @_hook_safe
    async def before_tool_call(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return
        tool_name, tool_call_id, arguments = extract_tool_call_info(ctx)
        started_at = time.monotonic()
        set_tool_start(tool_call_id, tool_name, started_at)
        self._record_skill_usage(ctx, tool_name)
        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is not None:
            collector = get_perf_collector()
            collector.mark_tool_in_flight(request_id, True)
            if get_perf_summary_config().timing_logs_enabled:
                extra = getattr(ctx, "extra", None) or {}
                if extra.get("_skip_tool") or getattr(ctx, "has_force_finish_request", False):
                    return
                memory_search = tool_name in _MEMORY_SEARCH_TOOLS or (
                    tool_name == "memory" and arguments.get("mode") == "search"
                )
                if not tool_call_id:
                    # AbilityManager shares ctx.extra across parallel tools. The
                    # fallback token belongs on the individual callback context.
                    setattr(ctx, _TOOL_TIMING_SEQ_ATTR, next(_timing_call_sequence))
                key = self._tool_timing_key(ctx, tool_call_id)
                if key is None:
                    return
                collector.begin_call_timing(
                    request_id, _TOOL_TIMING, key, started_at,
                    tool_call_id=tool_call_id or f"tool_{key}",
                    tool=tool_name or "unknown", agent_id=self._event_agent_id(ctx),
                    iteration=_timing_iteration(ctx), attempt=getattr(ctx, "retry_attempt", 0) + 1,
                    tool_category="memory_recall" if memory_search else "",
                )

    @_hook_safe
    async def on_tool_exception(self, ctx: Any) -> None:
        if not get_perf_summary_config().timing_logs_enabled:
            return
        request_id = _resolve_request_id(self._active_request_context(ctx))
        if request_id is not None:
            _, tool_call_id, _ = extract_tool_call_info(ctx)
            self._finish_tool_timing(ctx, request_id, tool_call_id, "error")

    def _tool_timing_key(self, ctx: Any, tool_call_id: str) -> CallTimingKey | None:
        if tool_call_id:
            return (self._fixed_agent_id, _timing_iteration(ctx), getattr(ctx, "retry_attempt", 0), tool_call_id)
        return getattr(ctx, _TOOL_TIMING_SEQ_ATTR, None)

    def _finish_tool_timing(self, ctx: Any, request_id: str, tool_call_id: str, status: str) -> None:
        key = self._tool_timing_key(ctx, tool_call_id)
        if key is not None:
            get_perf_collector().finish_call_timing(request_id, _TOOL_TIMING, key, status)

    def _record_skill_usage(self, ctx: Any, tool_name: str) -> None:
        """Attribute skill_tool / skill_complete invocations on the summary.

        Reuses the telemetry extractor (plain functions, no OTel dependency);
        skipped silently when the tool is not a skill call.
        """
        try:
            from jiuwenswarm.telemetry.enrichment.skills import extract_skill

            skill = extract_skill(tool_name, getattr(ctx, "inputs", None), None)
        except Exception as exc:
            logger.debug("[request_summary] skill usage extract skipped: %s", exc)
            return
        if skill is None or not str(getattr(skill, "name", "") or "").strip():
            return
        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is None:
            return
        get_perf_collector().record_skill_usage(
            request_id, str(getattr(skill, "name") or "").strip()
        )

    @_hook_safe
    async def after_tool_call(self, ctx: Any) -> None:
        if not get_perf_summary_config().enabled:
            return

        tool_name, tool_call_id, _ = extract_tool_call_info(ctx)
        tool_start = pop_tool_start(tool_call_id, tool_name)
        if tool_start is not None:
            resolved_name, start_monotonic = tool_start
            tool_name = tool_name or resolved_name
            duration_ms = max(0.0, (time.monotonic() - start_monotonic) * 1000.0)
        else:
            duration_ms = 0.0

        req_ctx = self._active_request_context(ctx)
        request_id = _resolve_request_id(req_ctx)
        if request_id is None:
            return
        get_perf_collector().mark_tool_in_flight(request_id, False)

        result = extract_tool_result(ctx)
        tool_status = tool_status_from_result(result)
        if get_perf_summary_config().timing_logs_enabled:
            self._finish_tool_timing(ctx, request_id, tool_call_id, tool_status)
        event = ToolPerfEvent(
            tool_call_id=tool_call_id or f"tool_{time.monotonic_ns()}",
            name=tool_name or "unknown",
            duration_ms=duration_ms,
            status=tool_status,
            agent_id=self._event_agent_id(ctx),
            task_id=resolve_task_id(request_ctx=req_ctx),
            iteration=extract_react_iteration(ctx),
            error_message=extract_tool_error(result) if tool_status != "ok" else None,
        )
        get_perf_collector().record_tool(request_id, event)
