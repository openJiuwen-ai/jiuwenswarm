# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-owned delivery callback and cross-session extension boundaries."""

from dataclasses import replace

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_send import SessionSendDenied, register_session_send_event
from jiuwenswarm.extensions_v2.event_types.session_receive import SessionReceiveConsumed, register_session_receive_event
from jiuwenswarm.server.runtime.session.session_message_events import route_session_message


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["rewrite", "deny", "consume", "unavailable"])
async def test_delivery_receipts_and_contexts(action, monkeypatch):
    bus = ExtensionEventBus()
    register_session_send_event(bus)
    register_session_receive_event(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus if action != "unavailable" else None)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: None)
    seen, writes = [], []

    async def send(event, ops, next_handler):
        seen.append(ops.session_context.session_id)
        if action == "deny":
            return SessionSendDenied("source")
        return await next_handler(Event(event.event_type, replace(event.event_input, text="sent")))

    async def receive(event, ops, next_handler):
        seen.append(ops.session_context.session_id)
        if action == "consume":
            return SessionReceiveConsumed("target")
        updated = Event(event.event_type, replace(event.event_input, text=event.event_input.text + "!"))
        await next_handler(updated)
        return await next_handler(updated)

    async def commit(body):
        writes.append(body)
        return {"accepted": True, "message_id": "real"}

    bus.register_event_handler("session.send", send, {})
    bus.register_event_handler("session.receive", receive, {})
    receipt = await route_session_message(
        source_session_id="source", target_session_id="target", text="original", input_mode="follow_up",
        source_metadata={}, target_metadata={}, commit=commit,
    )
    assert seen == {"unavailable": [], "deny": ["source"]}.get(action, ["source", "target"])
    assert writes == {"rewrite": ["sent!"], "unavailable": ["original"]}.get(action, [])
    if writes:
        assert receipt == {"accepted": True, "message_id": "real"}
    else:
        assert receipt["accepted"] is False
        assert receipt["code"] == ("SESSION_SEND_DENIED" if action == "deny" else "SESSION_RECEIVE_CONSUMED")
    assert host_api.send_invocation() is None
    assert host_api.receive_invocation() is None


def test_delivery_uses_host_byte_limit_for_ascii_and_utf8():
    from jiuwenswarm.extensions_v2.event_types.session_delivery import valid_delivery_text

    limit = host_api.MAX_SESSION_MESSAGE_BYTES
    assert valid_delivery_text("a" * (32 * 1024))
    assert valid_delivery_text("a" * (32 * 1024 + 1))
    assert valid_delivery_text("a" * limit)
    assert not valid_delivery_text("a" * (limit + 1))
    assert valid_delivery_text("界" * (limit // 3))
    assert not valid_delivery_text("界" * (limit // 3 + 1))
