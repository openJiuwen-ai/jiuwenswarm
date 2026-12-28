# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Bounded WebSocket wire sending for AgentServer responses."""

from __future__ import annotations

import json
import logging
from enum import Enum
from typing import Any

from jiuwenswarm.common.e2a.constants import (
    E2A_RESPONSE_KIND_E2A_ERROR,
    E2A_RESPONSE_STATUS_FAILED,
    E2A_WIRE_SERVER_PUSH_KEY,
)
from jiuwenswarm.common.e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
)
from jiuwenswarm.common.schema.agent import AgentResponse, AgentResponseChunk
from jiuwenswarm.common.ws_limits import AGENT_WS_SEND_BUDGET_BYTES

logger = logging.getLogger(__name__)

_ROUTING_KEYS = (
    "session_id",
    "task_id",
    "context_id",
    "correlation_id",
)

_TOOL_RESULT_PREVIEW_CHARS = 60000
_TOOL_RESULT_TRUNCATION_NOTICE = "\n【展示已截断】工具结果过大，客户端未收到完整原始数据。"
_FETCH_TOOL_NAMES = frozenset({"fetch_webpage", "mcp_fetch_webpage"})
_RESEARCH_TOOL_NAMES = frozenset({"deepresearch_execute", "deepresearch_stream"})
# These fields are consumed for terminal/error classification, usage and brief delivery.
_RESEARCH_CONTROL_FIELDS = frozenset({
    "schema_version", "kind", "status", "success", "is_error", "isError",
    "error", "error_code", "errorCode", "error_message", "returncode",
    "prepared_brief_report", "conversation_id", "timing", "workflow_llm_token_usage",
})


class SendBudgetStatus(Enum):
    """Keep transformed data separate from the decision to stop a stream."""

    ORIGINAL = "original"
    REDUCED = "reduced"
    TERMINAL_ERROR = "terminal_error"


def _oversized_payload(actual_bytes: int) -> dict[str, Any]:
    return {
        "error": "AgentServer response exceeds WebSocket send budget",
        "code": "response_too_large",
        "actual_bytes": actual_bytes,
        "max_bytes": AGENT_WS_SEND_BUDGET_BYTES,
    }


def _build_oversized_fallback(
    wire: dict[str, Any], actual_bytes: int
) -> dict[str, Any]:
    request_id = str(wire.get("request_id") or "")
    response_id = str(wire.get("response_id") or request_id)
    channel_id = str(wire.get("channel") or "")
    sequence = int(wire.get("sequence") or 0)
    agent_ref = wire.get("agent_ref")
    payload = _oversized_payload(actual_bytes)

    if wire.get("is_stream"):
        payload["event_type"] = "chat.error"
        fallback = encode_agent_chunk_for_wire(
            AgentResponseChunk(
                request_id=request_id,
                channel_id=channel_id,
                payload=payload,
                is_complete=True,
                agent_ref=agent_ref,
            ),
            response_id=response_id,
            sequence=sequence,
        )
    elif wire.get("type") == "event":
        fallback = {
            "type": "event",
            "event": "response.error",
            "payload": payload,
        }
    else:
        fallback = encode_agent_response_for_wire(
            AgentResponse(
                request_id=request_id,
                channel_id=channel_id,
                ok=False,
                payload=payload,
                agent_ref=agent_ref,
            ),
            response_id=response_id,
            sequence=sequence,
        )

    for key in _ROUTING_KEYS:
        if wire.get(key) is not None:
            fallback[key] = wire[key]

    source_metadata = wire.get("metadata")
    if (
        isinstance(source_metadata, dict)
        and source_metadata.get(E2A_WIRE_SERVER_PUSH_KEY) is True
    ):
        metadata = dict(fallback.get("metadata") or {})
        metadata[E2A_WIRE_SERVER_PUSH_KEY] = True
        fallback["metadata"] = metadata

    return fallback


_ERROR_EVENT_TYPES = frozenset({"chat.error", "execution.error"})


def _is_error_wire(wire: dict[str, Any]) -> bool:
    if wire.get("response_kind") == E2A_RESPONSE_KIND_E2A_ERROR:
        return True
    if wire.get("status") == E2A_RESPONSE_STATUS_FAILED:
        return True
    if wire.get("type") == "event" and wire.get("event") == "response.error":
        return True
    body = wire.get("body")
    return isinstance(body, dict) and body.get("event_type") in _ERROR_EVENT_TYPES


def _log_outbound_error(wire: dict[str, Any], payload: str) -> None:
    """Print the complete error frame handed to the client for diagnosis."""
    if not _is_error_wire(wire):
        return
    logger.error(
        "AgentServer outbound error frame: request_id=%s session_id=%s channel=%s "
        "response_kind=%s payload=%s",
        wire.get("request_id"),
        wire.get("session_id"),
        wire.get("channel") or wire.get("channel_id"),
        wire.get("response_kind"),
        payload,
    )


def enforce_send_budget(wire: dict[str, Any]) -> tuple[str, SendBudgetStatus]:
    """把一帧wire序列化，并施加发送预算"""
    serialized = json.dumps(wire, ensure_ascii=False)
    actual_bytes = len(serialized.encode("utf-8"))
    if actual_bytes <= AGENT_WS_SEND_BUDGET_BYTES:
        _log_outbound_error(wire, serialized)
        return serialized, SendBudgetStatus.ORIGINAL

    body = wire.get("body")
    source = body.get("delta") if isinstance(body, dict) else None
    is_non_final_chunk = (
        wire.get("response_kind") == "e2a.chunk" and not wire.get("is_final")
    )
    is_custom_delta = isinstance(body, dict) and body.get("delta_kind") == "custom"
    is_text_tool_result = (
        isinstance(source, dict) and source.get("event_type") == "chat.tool_result"
        and isinstance(source.get("result"), str)
    )
    if is_non_final_chunk and is_custom_delta and is_text_tool_result:
        # Only known contracts may lose data; copy every layer we modify.
        tool_name = source.get("tool_name")
        raw = source.get("raw_output", source.get("rawOutput"))
        payload = None
        if tool_name in _FETCH_TOOL_NAMES:
            payload = dict(source)
            payload.pop("raw_output", None)
            payload["raw_output_omitted"] = True
        elif tool_name in _RESEARCH_TOOL_NAMES and isinstance(raw, dict):
            signals = ("completed", "error", "cancelled", "interaction", "interrupted")
            if (
                raw.get("schema_version") in (None, "openjiuwen.deepresearch.execute.v1")
                and (raw.get("kind") in signals or raw.get("status") in signals)
            ):
                payload = dict(source)
                payload["raw_output"] = {
                    key: value for key, value in raw.items() if key in _RESEARCH_CONTROL_FIELDS
                }
                payload["raw_output_truncated"] = True
        if payload is not None:
            payload.pop("rawOutput", None)
            # display can duplicate the body and override the bounded result.
            payload.pop("display", None)
            payload["result_truncated"] = True
            text = source["result"][:_TOOL_RESULT_PREVIEW_CHARS]
            reduced_wire = {**wire, "body": {**body, "delta": payload}}
            payload["result"] = _TOOL_RESULT_TRUNCATION_NOTICE.lstrip("\n")
            reduced = json.dumps(reduced_wire, ensure_ascii=False)
            if len(reduced.encode("utf-8")) <= AGENT_WS_SEND_BUDGET_BYTES:
                # Include JSON escaping, envelope and notice in every measurement.
                low, high = 0, len(text)
                while low <= high:
                    middle = (low + high) // 2
                    payload["result"] = text[:middle] + _TOOL_RESULT_TRUNCATION_NOTICE
                    candidate = json.dumps(reduced_wire, ensure_ascii=False)
                    if len(candidate.encode("utf-8")) <= AGENT_WS_SEND_BUDGET_BYTES:
                        reduced = candidate
                        low = middle + 1
                    else:
                        high = middle - 1
                logger.warning(
                    "AgentServer tool result display reduced: request_id=%s actual_bytes=%d sent_bytes=%d max_bytes=%d",
                    wire.get("request_id"), actual_bytes, len(reduced.encode("utf-8")), AGENT_WS_SEND_BUDGET_BYTES,
                )
                return reduced, SendBudgetStatus.REDUCED

    _preview = serialized[:1000]
    if len(serialized) > 1000:
        _preview += "...(truncated)"
    logger.error(
        "AgentServer response too large: "
        "request_id=%s session_id=%s channel=%s type=%s is_stream=%s "
        "response_kind=%s actual_bytes=%d max_bytes=%d preview=%s",
        wire.get("request_id"),
        wire.get("session_id"),
        wire.get("channel") or wire.get("channel_id"),
        wire.get("type"),
        wire.get("is_stream"),
        wire.get("response_kind"),
        actual_bytes,
        AGENT_WS_SEND_BUDGET_BYTES,
        _preview,
    )
    fallback = _build_oversized_fallback(wire, actual_bytes)
    fallback_json = json.dumps(fallback, ensure_ascii=False)
    fallback_bytes = len(fallback_json.encode("utf-8"))
    if fallback_bytes > AGENT_WS_SEND_BUDGET_BYTES:
        raise RuntimeError(
            "oversized fallback exceeds WebSocket send budget: "
            f"actual_bytes={fallback_bytes} "
            f"max_bytes={AGENT_WS_SEND_BUDGET_BYTES}"
        )
    _log_outbound_error(fallback, fallback_json)
    return fallback_json, SendBudgetStatus.TERMINAL_ERROR


async def send_wire_payload(ws: Any, wire: dict[str, Any]) -> bool:
    """Send a bounded payload; False means a terminal error replaced the data."""
    payload, status = enforce_send_budget(wire)
    await ws.send(payload)
    return status is not SendBudgetStatus.TERMINAL_ERROR
