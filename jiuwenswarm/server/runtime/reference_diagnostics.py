# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bound reference calls and record metadata without storing model content."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from copy import deepcopy
import math
import re
import time
import traceback
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from openjiuwen.core.common.logging import LogEventType, LogManager
from openjiuwen.core.common.logging.events import EventStatus
from openjiuwen.core.foundation.llm.call_scope import get_current_llm_call_id
from openjiuwen.core.foundation.llm import ReferenceStreamEvent
from openjiuwen.harness.moa import get_current_reference_context
from openjiuwen.harness.moa.verifier.redaction import redact

from jiuwenswarm.common.utils import _sanitize_log_text
from jiuwenswarm.common.moa_config import DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT, DEFAULT_REFERENCE_IDLE_TIMEOUT
from jiuwenswarm.server.runtime.moa_retry import reference_stream_timeout, retry_delay, retry_reason
from jiuwenswarm.server.runtime.reference_stream_diagnostics import (
    ReferenceStreamDiagnostics, record_diagnostic_failure,
)

_MISSING = object()
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
_USAGE_FIELDS = {
    "input_tokens": "input_tokens", "output_tokens": "output_tokens", "total_tokens": "total_tokens",
    "cache_read_count": "cache_read_tokens", "cache_creation_count": "cache_creation_input_tokens",
    "reasoning_tokens": "reasoning_tokens",
}


def _read(value: Any, name: str, default: Any = None) -> Any:
    try:
        if isinstance(value, Mapping):
            return value.get(name, default)
        return getattr(value, name, default)
    except Exception:
        return default


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _url(value: Any) -> str | None:
    if value is None:
        return None
    try:
        parsed = urlsplit(str(value))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except (ValueError, TypeError):
        return None


def _text(value: Any, limit: int = 1024) -> str | None:
    if value is None:
        return None
    try:
        text = str(value)
        text = _URL_PATTERN.sub(lambda match: _url(match.group(0)) or "[invalid-url]", text)
        return _sanitize_log_text(redact(text))[:limit]
    except Exception:
        return None


def _identifiers() -> dict[str, str | None]:
    from openjiuwen.core.common.logging.utils import get_session_id
    from openjiuwen.core.session import get_current_session
    from openjiuwen.harness.moa.state import active_moa

    session = get_current_session()
    session_id = session.get_session_id() if session is not None else None
    state = active_moa.get()
    trace_id = get_session_id()
    return {
        "session_id": _text(session_id, 200),
        "trace_id": None if trace_id == "default_trace_id" else _text(trace_id, 200),
        "invoke_id": _text(_read(state, "invoke_id"), 100),
    }


def _error_details(error: BaseException) -> dict[str, Any]:
    nodes = []
    seen = set()
    current: BaseException | None = error
    status_code = None
    request_url = None
    connection_error = False
    provider_timeout = False
    payload_index = None
    while current is not None and id(current) not in seen and len(nodes) < 5:
        seen.add(id(current))
        error_type = type(current)
        response = _read(current, "response")
        status = _read(current, "status_code", _read(response, "status_code"))
        validation_payload = error_type.__module__.startswith(("pydantic", "pydantic_core"))
        has_payload = (
            response is not None or status is not None or _read(current, "body") is not None or validation_payload
        )
        if has_payload:
            payload_index = len(nodes)
        nodes.append((current, has_payload))
        if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
            status_code = status
        request = _read(current, "request", _read(response, "request"))
        request_url = _url(_read(request, "url")) or request_url
        connection_error = connection_error or error_type.__name__ in {
            "APIConnectionError", "ConnectionError", "ConnectError", "ProxyError",
            "ReadError", "WriteError", "RemoteProtocolError",
        }
        provider_timeout = provider_timeout or isinstance(current, TimeoutError) or error_type.__name__ in {
            "APITimeoutError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout",
        }
        cause = _read(current, "__cause__")
        context = None if _read(current, "__suppress_context__", False) else _read(current, "__context__")
        current = cause if cause is not None else context
    chain = []
    for index, (node, has_payload) in enumerate(nodes):
        error_type = type(node)
        # HTTP bodies can be echoed by wrappers, so also omit ancestors' text.
        message = (
            "HTTP/provider error details omitted"
            if has_payload or payload_index is not None and index <= payload_index else _text(node)
        )
        chain.append({"type": f"{error_type.__module__}.{error_type.__qualname__}", "message": message})
    frames = traceback.extract_tb(error.__traceback__)
    stack = "\n".join(f"{frame.filename}:{frame.lineno} in {frame.name}" for frame in frames)
    return {
        "exception_type": chain[0]["type"],
        "exception_chain": chain,
        "exception_chain_truncated": current is not None,
        "stacktrace": _text(stack, 4096),
        "http_status": status_code,
        "request_url": request_url,
        "connection_error": connection_error,
        "provider_timeout": provider_timeout,
    }


class _ReferenceCall:
    def __init__(
        self, model: Any, timeout: float, operation_id: str | None,
        route_id: str | None, model_id: str | None,
        *, first_output_timeout: float = DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT,
        idle_timeout: float = DEFAULT_REFERENCE_IDLE_TIMEOUT,
    ) -> None:
        self.started = time.monotonic()
        client = _read(model, "model_client_config")
        request = _read(model, "model_config")
        provider = _read(client, "client_provider")
        self.data: dict[str, Any] = {
            "reference_call_id": uuid4().hex,
            "operation_id": operation_id,
            "route_id": _text(route_id, 200),
            "model_id": _text(model_id, 200),
            "configured_model": _text(_read(request, "model_name"), 200),
            "configured_provider": _text(_read(provider, "value", provider), 100),
            "configured_endpoint": _url(_read(client, "api_base")),
            "configured_sdk_timeout": _number(_read(client, "timeout")),
            "sdk_timeout_source": "model_client_config; tracer_precedes_per_call_timeout_override",
            "reference_budget_seconds": timeout,
            "reference_first_output_timeout_seconds": first_output_timeout,
            "reference_idle_timeout_seconds": idle_timeout,
            "reference_stream_timers_applicability": "pending_transport",
            "timeout_kind": None,
            "timeout_source": None,
            "timeout_budget_seconds": None,
            "timeout_waited_seconds": None,
            "termination_source": None,
            "preceding_timeout": None,
            "core_outer_budget_seconds": timeout + 5.0,
            "provider_call_id": None,
            "actual_parameters": None,
            "actual_sdk_timeout": None,
            "http_status": None,
            "request_url": None,
            "usage": {name: None for name in _USAGE_FIELDS},
            "usage_sources": [
                {"field": name, "source": f"usage_metadata.{source}"}
                for name, source in _USAGE_FIELDS.items()
            ],
            "usage_source": "parsed_response.usage_metadata",
            "usage_scope": "core_normalized",
            "parameter_sources": {
                "output_limit": "llm_params.max_tokens", "thinking_budget": "llm_params.thinking.budget_tokens",
            },
            "content_length": None,
            "content_length_unit": None,
            "stop_reason": None,
            "finish_reason": None,
            "response_blocks": None,
            "response_block_count": None,
            "response_blocks_truncated": None,
            "output_limit_reached": None,
            "reasoning_length": None,
            "reasoning_length_unit": "characters",
            "empty_reason": None,
            "reference_context": None,
            "availability": {
                "actual_parameters": False, "actual_sdk_timeout": False, "usage": False,
                "http_status": False, "request_url": False, "content_length": False,
                "usage_fields": [],
            },
        }
        try:
            self.data.update(_identifiers())
        except Exception:
            self.data.update({"session_id": None, "trace_id": None, "invoke_id": None})
        try:
            context = get_current_reference_context()
            self.data["reference_context"] = dict(context) if context is not None else None
        except Exception:
            record_diagnostic_failure(self.data, "reference_context")

    def emit(self, event: str, outcome: str | None = None, extra: dict[str, Any] | None = None) -> None:
        from jiuwenswarm.server.runtime.moa_policy_evolution import record_collaboration_event

        record_collaboration_event("reference", event, outcome)
        try:
            metadata = dict(self.data)
            metadata.update(extra or {})
            metadata["availability"] = {
                **metadata["availability"],
                "http_status": metadata.get("http_status") is not None,
                "request_url": metadata.get("request_url") is not None,
            }
            metadata["available_fields"] = [name for name, value in metadata.items() if value is not None]
            metadata["missing_fields"] = [name for name, value in metadata.items() if value is None]
            metadata.update({"event": event, "outcome": outcome, "elapsed_seconds": time.monotonic() - self.started})
            metadata["scope"] = (
                "logical" if event in {"start", "terminal"} else
                "stream_phase" if event == "stream_observation" else "attempt"
            )
            starting = event in {"start", "attempt_start", "retry_wait", "stream_observation"}
            status = EventStatus.PENDING if starting else EventStatus.SUCCESS
            event_type = LogEventType.LLM_CALL_START if starting else LogEventType.LLM_CALL_END
            if outcome not in {None, "success", "empty"}:
                status = EventStatus.FAILURE
                if outcome == "cancelled":
                    status = EventStatus.CANCELLED
                elif outcome in {"deadline_exceeded", "provider_timeout", "first_output_timeout", "idle_timeout"}:
                    status = EventStatus.TIMEOUT
                event_type = LogEventType.LLM_CALL_ERROR
            LogManager.get_logger("moa_reference").info(
                "MoA reference call", event_type=event_type, status=status, metadata=metadata,
            )
        except Exception:
            record_diagnostic_failure(self.data, "reference_emit")

    async def trace(self, *, llm_params: Any = None, llm_response: Any = None) -> None:
        try:
            self.data["provider_call_id"] = get_current_llm_call_id() or None
            if llm_params is not None:
                thinking = _read(llm_params, "thinking")
                output_config = _read(llm_params, "output_config")
                self.data["actual_parameters"] = {
                    "model": _text(_read(llm_params, "model"), 200),
                    "output_limit": _number(_read(llm_params, "max_tokens")),
                    "thinking_type": _text(_read(thinking, "type"), 40),
                    "thinking_budget": _number(_read(thinking, "budget_tokens")),
                    "output_effort": _text(_read(output_config, "effort"), 40),
                }
                self.data["availability"]["actual_parameters"] = True
                self.data["availability"]["parameter_fields"] = [
                    name for name, value in self.data["actual_parameters"].items() if value is not None
                ]
            if llm_response is not None:
                self.capture_response(llm_response)
        except Exception:
            record_diagnostic_failure(self.data, "reference_trace")

    def capture_response(self, response: Any) -> bool:
        provider_metadata = _read(response, "provider_metadata")
        self.data["stop_reason"] = _text(_read(provider_metadata, "stop_reason"), 100)
        self.data["finish_reason"] = _text(_read(response, "finish_reason"), 100)
        if self.data["stop_reason"] is not None or self.data["finish_reason"] is not None:
            self.data["output_limit_reached"] = (
                self.data["stop_reason"] == "max_tokens" or self.data["finish_reason"] == "length"
            )
        reasoning = _read(response, "reasoning_content")
        self.data["reasoning_length"] = len(reasoning) if isinstance(reasoning, str) else None
        blocks = _read(_read(response, "metadata"), "anthropic_content_blocks")
        if blocks is None and isinstance(_read(response, "content"), list):
            blocks = _read(response, "content")
        if isinstance(blocks, list):
            self.data["response_block_count"] = len(blocks)
            self.data["response_blocks_truncated"] = len(blocks) > 128
            self.data["response_blocks"] = [
                {
                    "type": _text(_read(block, "type"), 80),
                    "text_length": len(_read(block, "text")) if isinstance(_read(block, "text"), str) else None,
                    "thinking_length": (
                        len(_read(block, "thinking")) if isinstance(_read(block, "thinking"), str) else None
                    ),
                }
                for block in blocks[:128]
            ]
        usage = _read(response, "usage_metadata")
        if usage is not None:
            provided = _read(usage, "model_fields_set")
            self.data["usage"] = {
                name: _number(_read(usage, source)) if provided is None or source in provided else None
                for name, source in _USAGE_FIELDS.items()
            }
            self.data["availability"]["usage"] = True
            self.data["availability"]["usage_fields"] = [
                name for name, value in self.data["usage"].items() if value is not None
            ]
        content = response if isinstance(response, str) else _read(response, "content", _MISSING)
        if content is _MISSING:
            return False
        if content is None:
            self.data["content_length"] = 0
            self.data["content_length_unit"] = "characters"
            self.data["availability"]["content_length"] = True
            return True
        if isinstance(content, (str, list)):
            self.data["content_length"] = len(content)
            self.data["content_length_unit"] = "characters" if isinstance(content, str) else "items"
            self.data["availability"]["content_length"] = True
            return not content or isinstance(content, str) and not content.strip()
        return False


def _reference_timer_details(error: BaseException) -> dict[str, Any]:
    timer = reference_stream_timeout(error)
    if timer is None:
        return {}
    return {
        "timeout_kind": _read(timer, "kind"),
        "timeout_source": _read(timer, "source"),
        "timeout_budget_seconds": _number(_read(timer, "budget_seconds")),
        "timeout_waited_seconds": _number(_read(timer, "waited_seconds")),
    }


def _finish(
    call: _ReferenceCall | None, outcome: str, *,
    error: BaseException | None = None, response: Any = _MISSING,
) -> None:
    if call is None:
        return
    timer_details = {}
    try:
        if error is not None:
            details = _error_details(error)
            timer_details = _reference_timer_details(error)
            details.update(timer_details)
            if details["http_status"] is None and call.data.get("http_status") is not None:
                details["http_status"] = call.data["http_status"]
            call.data.update(details)
            call.data["availability"]["http_status"] = details["http_status"] is not None
            call.data["availability"]["request_url"] = details["request_url"] is not None
            if outcome == "other_error":
                stream = call.data.get("stream_observation") or {}
                from openjiuwen.core.foundation.llm import IncompleteReferenceStreamError
                from jiuwenswarm.server.runtime.moa_retry import exception_chain

                incomplete = next((node for node in exception_chain(error)
                                   if isinstance(node, IncompleteReferenceStreamError)), None)
                if timer_details:
                    outcome = timer_details["timeout_kind"] + "_timeout"
                elif incomplete is not None:
                    call.data["failure_reason"] = incomplete.reason
                    outcome = "incomplete_stream"
                elif stream.get("failure_phase") == "parse" or stream.get("response_opened") and any(
                    type(node).__name__ in {"JSONDecodeError", "ValidationError", "APIResponseValidationError"}
                    for node in exception_chain(error)
                ):
                    outcome = "stream_parse_error"
                elif stream.get("provider_error_code") is not None:
                    outcome = "provider_stream_error"
                elif stream.get("response_opened") and details["connection_error"]:
                    outcome = "stream_connection_error"
                elif stream.get("response_opened"):
                    outcome = "http_error" if (details["http_status"] or 0) >= 400 else "stream_error"
                elif details["http_status"] is not None:
                    outcome = "http_error"
                elif details["provider_timeout"]:
                    outcome = "provider_timeout"
                elif details["connection_error"]:
                    outcome = "connection_error"
        if response is not _MISSING:
            outcome = "empty" if call.capture_response(response) else "success"
            if outcome == "empty":
                stop = call.data.get("stop_reason")
                call.data["empty_reason"] = (
                    "output_limit" if stop == "max_tokens" else
                    "provider_refusal" if stop == "refusal" else
                    "normal_stop_without_text" if stop in {"end_turn", "stop_sequence", "stop"} else "unknown"
                )
    except Exception:
        record_diagnostic_failure(call.data, "reference_finish")
    finally:
        try:
            call.data["termination_source"] = {
                "deadline_exceeded": "logical_total", "cancelled": "external_cancel",
                "first_output_timeout": "first_output", "idle_timeout": "idle",
            }.get(outcome)
            if outcome in {"deadline_exceeded", "cancelled"}:
                if timer_details:
                    call.data["preceding_timeout"] = dict(timer_details)
                logical_budget = (
                    call.data.get("reference_budget_seconds") if outcome == "deadline_exceeded" else None
                )
                call.data.update({
                    "timeout_kind": "logical_total" if outcome == "deadline_exceeded" else None,
                    "timeout_source": "reference_budget" if outcome == "deadline_exceeded" else None,
                    "timeout_budget_seconds": logical_budget,
                    "timeout_waited_seconds": None,
                })
            call.emit("terminal", outcome)
        except Exception:
            record_diagnostic_failure(call.data, "reference_terminal")


def _attempt_start(call: _ReferenceCall | None, attempt: int, remaining: float) -> None:
    """Reset physical observations without allowing diagnostics to affect the call."""
    if call is None:
        return
    try:
        for name in (
            "provider_call_id", "actual_parameters", "actual_sdk_timeout", "http_status", "request_url",
            "content_length", "content_length_unit", "stop_reason", "finish_reason", "response_blocks",
            "response_block_count", "response_blocks_truncated", "output_limit_reached", "reasoning_length",
            "empty_reason",
            "stream_observation",
            "timeout_kind", "timeout_source", "timeout_budget_seconds", "timeout_waited_seconds",
            "termination_source", "preceding_timeout",
        ):
            call.data[name] = None
        call.data["usage"] = {name: None for name in _USAGE_FIELDS}
        call.data["availability"].update({
            "actual_parameters": False, "actual_sdk_timeout": False, "usage": False,
            "http_status": False, "request_url": False, "content_length": False, "usage_fields": [],
        })
        call.data["availability"].pop("parameter_fields", None)
        call.data.update({"attempt_count": attempt, "attempt_id": None})
        call.data["attempt_id"] = uuid4().hex
        call.emit("attempt_start", extra={"remaining_seconds": max(0, remaining)})
    except Exception:
        record_diagnostic_failure(call.data, "reference_attempt")


def _capture_stream(call: _ReferenceCall | None, observation: ReferenceStreamDiagnostics | None) -> None:
    if call is None or observation is None:
        return
    try:
        observation.flush()
        call.data["stream_observation"] = observation.snapshot()
        if observation.data["http_status"] is not None:
            call.data["http_status"] = observation.data["http_status"]
            call.data["availability"]["http_status"] = True
    except Exception:
        record_diagnostic_failure(call.data, "reference_stream_capture")


def _finish_observation(observation: ReferenceStreamDiagnostics | None, diagnostics: dict[str, Any]) -> None:
    if observation is not None:
        try:
            observation.finish()
        except Exception:
            record_diagnostic_failure(diagnostics, "reference_observation_finish")


class _ReferenceAttemptControl:
    """Latch trusted completion independently of fallible diagnostics."""

    def __init__(self, observation: ReferenceStreamDiagnostics | None, diagnostics: dict[str, Any]) -> None:
        self.response_complete_seen = False
        self._observation = observation
        self._diagnostics = diagnostics

    def observe(self, event: ReferenceStreamEvent) -> None:
        if isinstance(event, ReferenceStreamEvent) and event.response_complete_seen is True:
            self.response_complete_seen = True
        if self._observation is not None:
            try:
                self._observation.observe(event)
            except Exception:
                record_diagnostic_failure(self._diagnostics, "reference_observation")


async def invoke_reference(
    model: Any, messages: list[Any], *, tools: list[Any] | None,
    timeout: float, operation_id: str | None = None,
    route_id: str | None = None, model_id: str | None = None,
    max_tokens: int = 64_000, max_attempts: int = 3,
    reference_transport: str = "auto",
    first_output_timeout: float = DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT,
    idle_timeout: float = DEFAULT_REFERENCE_IDLE_TIMEOUT,
) -> Any:
    """Keep one terminal record while preserving provider and cancellation errors."""
    call = None
    try:
        call = _ReferenceCall(
            model, timeout, operation_id, route_id, model_id,
            first_output_timeout=first_output_timeout, idle_timeout=idle_timeout,
        )
        call.data.update({"output_limit_requested": max_tokens, "max_attempts": max_attempts, "attempt_count": 0})
        call.data["reference_transport_requested"] = reference_transport
        call.data["logical_deadline_expired"] = False
        call.emit("start")
    except Exception:
        call = None
    diagnostics = call.data if call is not None else {}
    deadline = asyncio.timeout(timeout)
    deadline_at = time.monotonic() + timeout
    owned_deadline_hit = False

    async def record_data(*, llm_params: Any = None, llm_response: Any = None) -> None:
        try:
            if call is not None:
                await call.trace(llm_params=llm_params, llm_response=llm_response)
        except Exception:
            record_diagnostic_failure(diagnostics, "reference_record_data")

    try:
        if reference_transport not in {"auto", "stream", "invoke"}:
            raise ValueError("invalid_reference_transport")
        supported = False
        if reference_transport != "invoke":
            capability = getattr(model, "supports_reference_streaming", None)
            supported = callable(capability) and capability() is True
        if call is not None:
            call.data["reference_stream_timers_applicability"] = (
                "stream" if reference_transport != "invoke" and supported else "not_applicable"
            )
        if reference_transport == "stream" and not supported:
            raise ValueError("reference_stream_unsupported")
        transport = "stream" if reference_transport != "invoke" and supported else "invoke"
        if call is not None:
            call.data["reference_transport_resolved"] = transport
        frozen_messages = deepcopy(messages)
        frozen_tools = deepcopy(tools)
        async with deadline:
            for attempt in range(1, max_attempts + 1):
                attempt_started = time.monotonic()
                if deadline_at <= attempt_started:
                    owned_deadline_hit = True
                    raise TimeoutError("Reference call deadline exceeded")
                _attempt_start(call, attempt, deadline_at - attempt_started)
                observation = None
                ticker = None
                control = None
                if transport == "stream":
                    try:
                        observation = ReferenceStreamDiagnostics(call.emit if call is not None else None)
                        periodic = observation.periodic()
                        try:
                            ticker = asyncio.create_task(periodic, name="moa-reference-progress")
                        except Exception:
                            periodic.close()
                    except Exception:
                        observation = None
                try:
                    if transport == "stream":
                        from openjiuwen.core.foundation.llm import ReferenceStreamContract

                        control = _ReferenceAttemptControl(observation, diagnostics)
                        response = await model.invoke(
                            messages=deepcopy(frozen_messages), tools=deepcopy(frozen_tools), max_tokens=max_tokens,
                            tracer_record_data=record_data,
                            reference_stream_contract=ReferenceStreamContract(
                                observer=control.observe, cleanup_timeout=5.0,
                                first_output_timeout=first_output_timeout, idle_timeout=idle_timeout,
                            ),
                        )
                    else:
                        response = await model.invoke(
                            messages=deepcopy(frozen_messages), tools=deepcopy(frozen_tools), max_tokens=max_tokens,
                            tracer_record_data=record_data,
                        )
                except asyncio.CancelledError:
                    _finish_observation(observation, diagnostics)
                    _capture_stream(call, observation)
                    if call is not None:
                        call.emit("attempt_terminal", "cancelled", extra={
                            "remaining_seconds": max(0, deadline_at - time.monotonic()),
                        })
                    raise
                except Exception as error:
                    _finish_observation(observation, diagnostics)
                    _capture_stream(call, observation)
                    reason = retry_reason(
                        error, jev=False, reference=True,
                        response_complete_seen=control.response_complete_seen if control is not None else False,
                    )
                    delay, source = retry_delay(error, attempt) if reason is not None else (0.0, "none")
                    remaining = deadline_at - time.monotonic()
                    retrying = reason is not None and attempt < max_attempts and delay < remaining
                    if call is not None:
                        try:
                            details = _error_details(error)
                            details.update(_reference_timer_details(error))
                            if details["http_status"] is None:
                                details.pop("http_status")
                            call.emit("attempt_terminal", "error", {
                                **details, "attempt_elapsed_seconds": time.monotonic() - attempt_started,
                                "retry_reason": reason, "retry_scheduled": retrying,
                                "remaining_seconds": max(0, remaining),
                            })
                        except Exception:
                            record_diagnostic_failure(diagnostics, "reference_attempt_error")
                    if not retrying:
                        if remaining <= 0:
                            owned_deadline_hit = True
                            raise TimeoutError("Reference call deadline exceeded") from error
                        raise
                    wait_started = time.monotonic()
                    try:
                        await asyncio.sleep(delay)
                    finally:
                        if call is not None:
                            call.emit("retry_wait", extra={
                                "retry_reason": reason, "delay_source": source, "planned_delay_seconds": delay,
                                "actual_delay_seconds": time.monotonic() - wait_started,
                                "remaining_seconds": max(0, deadline_at - time.monotonic()),
                            })
                else:
                    _finish_observation(observation, diagnostics)
                    _capture_stream(call, observation)
                    if call is not None:
                        call.emit("attempt_terminal", "success", {
                            "attempt_elapsed_seconds": time.monotonic() - attempt_started,
                        })
                    break
                finally:
                    if ticker is not None:
                        ticker.cancel()
                        await asyncio.gather(ticker, return_exceptions=True)
                    _capture_stream(call, observation)
        if deadline.expired() or time.monotonic() >= deadline_at:
            owned_deadline_hit = True
            raise TimeoutError("Reference call deadline exceeded")
    except asyncio.CancelledError as error:
        if call is not None:
            call.data["logical_deadline_expired"] = deadline.expired()
            call.data["remaining_seconds"] = max(0, deadline_at - time.monotonic())
        _finish(call, "cancelled", error=error)
        raise
    except Exception as error:
        if call is not None:
            call.data["logical_deadline_expired"] = deadline.expired() or owned_deadline_hit
            call.data["remaining_seconds"] = max(0, deadline_at - time.monotonic())
        outcome = "deadline_exceeded" if deadline.expired() or owned_deadline_hit else "other_error"
        _finish(call, outcome, error=error)
        raise
    if call is not None:
        call.data["remaining_seconds"] = max(0, deadline_at - time.monotonic())
    _finish(call, "success", response=response)
    return response
