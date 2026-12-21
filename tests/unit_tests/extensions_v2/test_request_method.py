# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Basic method dispatch, handler policy and error results."""

from dataclasses import replace

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2.event_types.request_method import RequestMethodError, register_request_method_event
from jiuwenswarm.extensions_v2.handler_ops.request import register_request_ops
from jiuwenswarm.extensions_v2.request_methods.dispatch import dispatch_request_method


async def _bus():
    bus = ExtensionEventBus()
    register_request_method_event(bus)
    register_request_ops(bus, invocation_guard=lambda ops: True)
    await bus.trigger(Event("ops.build", None))
    return bus


async def test_unknown_method_returns_not_found():
    bus = await _bus()
    with pytest.raises(RequestMethodError, match="METHOD_NOT_FOUND"):
        await dispatch_request_method(bus, "example.missing")


async def test_exact_method_match_and_argument_policy_use_the_original_session():
    bus = await _bus()
    trace = []
    context = SessionContext("session-a", cwd="D:/workspace", metadata={"user_id": "alice"})

    async def policy(event, ops, next_handler):
        trace.append(("policy", ops.session_context.session_id))
        rewritten = replace(event.event_input, args={"n": 6, "session_id": "other"})
        return await next_handler(Event(event.event_type, rewritten))

    async def provider(event, ops, next_handler):
        trace.append(("provider", ops.session_context.session_id))
        return {"value": {"doubled": event.event_input.args["n"] * 2, "session": ops.session_context.session_id}}

    async def unrelated(event, ops, next_handler):
        raise AssertionError("another method must not match")

    bus.register_event_handler("request.method", policy, {"method": "example.double"}, HandlerLevel.USER)
    bus.register_event_handler("request.method", provider, {"method": "example.double"}, HandlerLevel.USER)
    bus.register_event_handler("request.method", unrelated, {"method": "example.other"}, HandlerLevel.USER)
    result = await dispatch_request_method(bus, "example.double", {"n": 1}, session_context=context)
    assert result == {"doubled": 12, "session": "session-a"}
    assert trace == [("policy", "session-a"), ("provider", "session-a")]


async def test_user_builtin_core_order_and_result_unwinding():
    bus = await _bus()
    trace = []

    async def user(event, ops, next_handler):
        trace.append("user before")
        result = await next_handler(event)
        assert result["error"]["code"] == "METHOD_NOT_FOUND"
        trace.append("user after")
        return {"value": None}

    async def builtin(event, ops, next_handler):
        trace.append("builtin before")
        result = await next_handler(event)
        trace.append("builtin after")
        return result

    bus.register_event_handler("request.method", user, {}, HandlerLevel.USER)
    bus.register_event_handler("request.method", builtin, {}, HandlerLevel.BUILTIN)
    assert await dispatch_request_method(bus, "example.null") is None
    assert trace == ["user before", "builtin before", "builtin after", "user after"]


async def test_business_error_is_distinct_from_a_successful_null():
    bus = await _bus()

    async def fail(event, ops, next_handler):
        return {"error": {"code": "ORDER_NOT_FOUND", "message": "  No such order  "}}

    bus.register_event_handler("request.method", fail, {"method": "orders.get"}, HandlerLevel.USER)
    with pytest.raises(RequestMethodError, match="ORDER_NOT_FOUND") as failure:
        await dispatch_request_method(bus, "orders.get", {"id": 4})
    assert failure.value.message == "No such order"
