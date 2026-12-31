from __future__ import annotations

from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, SessionContext

from jiuwenswarm.extensions_v2.event_types.chat_request import (
    CHAT_REQUEST_EVENT,
    ChatRequestAck,
    ChatRequestInput,
    register_chat_request_event,
)


async def test_chat_request_core_returns_identity_ack():
    bus = ExtensionEventBus()
    register_chat_request_event(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    value = ChatRequestInput(
        request_id="req-1",
        session_id="sess-1",
        req_method="chat.send",
        invocation_id="inv-1",
        message="hello",
        is_continuation=False,
        channel_id="web",
        user_id="u-1",
    )
    result = await bus.trigger(
        Event(CHAT_REQUEST_EVENT, value),
        SessionContext("sess-1", metadata={"request_id": "req-1"}),
    )
    assert result == ChatRequestAck("req-1")
