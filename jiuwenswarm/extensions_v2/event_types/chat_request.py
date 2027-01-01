# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public ``chat.request`` observation contract."""

from __future__ import annotations

from dataclasses import dataclass

from openjiuwen.core.events import Event, EventHandlerOps, EventNext, ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

CHAT_REQUEST_EVENT = "chat.request"


@dataclass(frozen=True, slots=True)
class ChatRequestInput:
    """Read-only facts for one user chat request."""

    request_id: str
    session_id: str
    req_method: str
    invocation_id: str = ""
    message: str = ""
    is_continuation: bool = False
    channel_id: str | None = None
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChatRequestAck:
    """Receipt preserving the host-created request identity."""

    request_id: str


def valid_chat_request_input(value: object) -> bool:
    return (
        isinstance(value, ChatRequestInput)
        and value.__class__ is ChatRequestInput
        and isinstance(value.request_id, str)
        and bool(value.request_id.strip())
        and isinstance(value.session_id, str)
        and bool(value.session_id.strip())
        and isinstance(value.req_method, str)
        and bool(value.req_method.strip())
        and isinstance(value.invocation_id, str)
        and isinstance(value.message, str)
        and isinstance(value.is_continuation, bool)
        and (value.channel_id is None or isinstance(value.channel_id, str))
        and (value.user_id is None or isinstance(value.user_id, str))
    )


def valid_chat_request_output(value: object) -> bool:
    return (
        isinstance(value, ChatRequestAck)
        and value.__class__ is ChatRequestAck
        and isinstance(value.request_id, str)
        and bool(value.request_id.strip())
    )


async def chat_request_core(
    event: Event,
    ops: EventHandlerOps | None,
    next_handler: EventNext,
) -> ChatRequestAck:
    """Return an identity ack for the observation-only event."""
    del ops, next_handler
    value = event.event_input
    if not isinstance(value, ChatRequestInput):
        raise TypeError(f"{CHAT_REQUEST_EVENT} requires ChatRequestInput")
    return ChatRequestAck(request_id=value.request_id)


def register_chat_request_event(bus: ExtensionEventBus) -> None:
    """Register the host event type and identity CORE handler."""
    bus.register_event_type(
        CHAT_REQUEST_EVENT,
        match_pattern_subset,
        chat_request_core,
        input_validator=valid_chat_request_input,
        output_validator=valid_chat_request_output,
    )
