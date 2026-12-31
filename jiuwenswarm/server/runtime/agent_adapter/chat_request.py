# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dispatch the read-only V2 ``chat.request`` observation."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.event_types.chat_request import (
    CHAT_REQUEST_EVENT,
    ChatRequestAck,
    ChatRequestInput,
    valid_chat_request_input,
)

logger = logging.getLogger(__name__)

_CHAT_REQUEST_TIMEOUT_SECONDS = 0.1
_CHAT_REQUEST_METHODS = frozenset({
    ReqMethod.CHAT_SEND.value,
    ReqMethod.CHAT_ANSWER.value,
    "chat.resume",
    "chat.answer",
})


def _req_method_value(request: AgentRequest) -> str:
    method = request.req_method
    return str(getattr(method, "value", method) or "").strip()


def _request_message(request: AgentRequest) -> str:
    params = request.params if isinstance(request.params, dict) else {}
    raw = params.get("query")
    if raw is None or raw == "":
        raw = params.get("content")
    if raw is None or raw == "":
        raw = params.get("message")
    return raw[:8192] if isinstance(raw, str) else ""


def _request_ext(request: AgentRequest) -> dict[str, Any]:
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    raw = metadata.get("ext")
    return dict(raw) if isinstance(raw, dict) else {}


def is_chat_request_applicable(request: AgentRequest) -> bool:
    """Only real chat requests with a host session may observe this event."""
    return (
        bool(getattr(request, "session_id", ""))
        and _req_method_value(request) in _CHAT_REQUEST_METHODS
    )


async def trigger_chat_request(request: AgentRequest) -> None:
    """Notify V2 handlers without changing admission or request control flow."""
    if not is_chat_request_applicable(request):
        return
    params = request.params if isinstance(request.params, dict) else {}
    req_method = _req_method_value(request)
    raw_query = str(params.get("query") or "").strip()
    invocation_id = str(params.get("invocation_id") or "").strip()
    event_input = ChatRequestInput(
        request_id=str(request.request_id or "").strip(),
        session_id=str(request.session_id or "").strip(),
        req_method=req_method,
        invocation_id=invocation_id,
        message=_request_message(request),
        is_continuation=req_method in {"chat.answer", "chat.resume"} or not raw_query,
        channel_id=request.channel_id,
        user_id=getattr(request, "user_id", None),
    )
    if not valid_chat_request_input(event_input):
        return
    try:
        from jiuwenswarm.extensions_v2.assembly import get_extension_bus
        bus = get_extension_bus()
    except Exception:  # noqa: BLE001 - disabled assembly is a valid state
        bus = None
    if bus is None:
        return
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    context = SessionContext(
        session_id=event_input.session_id,
        cwd=None,
        metadata={
            "request_id": event_input.request_id,
            "channel_id": event_input.channel_id or "",
            "user_id": event_input.user_id or "",
            "req_method": event_input.req_method,
        },
    )
    try:
        async with asyncio.timeout(_CHAT_REQUEST_TIMEOUT_SECONDS):
            result = await bus.trigger(Event(CHAT_REQUEST_EVENT, event_input), context)
        if not isinstance(result, ChatRequestAck):
            logger.warning("[chat.request] invalid ack request_id=%s", event_input.request_id)
    except TimeoutError:
        logger.warning("[chat.request] timeout request_id=%s", event_input.request_id)
    except Exception as exc:  # noqa: BLE001 - observation must fail open
        logger.warning("[chat.request] handler failed request_id=%s error=%s",
                       event_input.request_id, type(exc).__name__)
