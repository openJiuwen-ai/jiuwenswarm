# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Custom method contracts, actual EventBus chains and call-scoped cleanup."""

import asyncio
from dataclasses import replace
from types import MappingProxyType

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2.event_types.request_method import (
    RequestMethodError, copy_json, normalize_request_input, normalize_request_output,
    register_request_method_event,
)
from jiuwenswarm.extensions_v2.handler_ops.request import register_request_ops
from jiuwenswarm.extensions_v2.request_methods.dispatch import (
    MAX_METHOD_DEPTH, current_method_frame, dispatch_request_method,
)


async def _bus():
    bus = ExtensionEventBus()
    register_request_method_event(bus)
    register_request_ops(bus)
    await bus.trigger(Event("ops.build", None))
    return bus


@pytest.mark.parametrize("method", [
    None, 1, "", "sum", " example.sum", "example.sum ", "a..b", "a/b", "_a.b", "a._b", "a." + "x" * 255,
])
def test_invalid_names_have_explicit_errors(method):
    with pytest.raises(RequestMethodError, match="INVALID_METHOD"):
        normalize_request_input(method)


@pytest.mark.parametrize("args", [object(), {1: "invalid key"}, {"nan": float("nan")}, float("inf"), b"bytes"])
def test_arguments_are_json_not_arbitrary_python_objects(args):
    with pytest.raises(RequestMethodError, match="INVALID_METHOD_ARGS"):
        normalize_request_input("example.echo", args)


def test_json_cycles_and_structural_limits_are_rejected():
    cycle = []
    cycle.append(cycle)
    deep = None
    for _ in range(34):
        deep = [deep]
    for value in (cycle, deep, [0] * 10_001):
        with pytest.raises(RequestMethodError, match="INVALID_METHOD_ARGS"):
            normalize_request_input("example.echo", value)


def test_frozen_json_data_is_copied_without_losing_false_or_null():
    source = MappingProxyType({"items": (0, False, None, "你好", MappingProxyType({"n": 1.5}))})
    copied = copy_json(source)
    assert copied == {"items": [0, False, None, "你好", {"n": 1.5}]}
    copied["items"][4]["n"] = 9
    assert source["items"][4]["n"] == 1.5


@pytest.mark.parametrize("result", [
    None, {}, {"value": 1, "error": {}}, {"value": object()}, {"value": float("nan")},
    {"error": {"code": "bad code", "message": "x"}},
    {"error": {"code": None, "message": "x"}},
    {"error": {"code": "A" * 65, "message": "x"}},
    {"error": {"code": "DENIED", "message": None}},
    {"error": {"code": "DENIED", "message": " "}},
    {"error": {"code": "DENIED", "message": "x" * 513}},
    {"error": {"code": "DENIED", "message": "x", "traceback": "private"}},
])
def test_invalid_result_envelopes_are_rejected(result):
    with pytest.raises(RequestMethodError, match="INVALID_METHOD_RESULT"):
        normalize_request_output(result)


@pytest.mark.parametrize("code,message", [
    ("A", " x "), ("A" * 64, "x" * 512), ("METHOD_NOT_FOUND", "  方法不存在  "),
])
def test_business_error_code_and_trimmed_message_boundaries(code, message):
    assert normalize_request_output({"error": {"code": code, "message": message}}) == {
        "error": {"code": code, "message": message.strip()},
    }


@pytest.mark.parametrize("name", ["example.missing", "session.cwd", "session.delete", "os.system"])
async def test_unknown_names_never_fall_back_to_host_methods(name):
    bus = await _bus()
    with pytest.raises(RequestMethodError, match="METHOD_NOT_FOUND") as failure:
        await dispatch_request_method(bus, name)
    assert failure.value.message
    assert current_method_frame() is None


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


async def test_method_rewrite_is_isolated_while_original_provider_still_runs():
    bus = await _bus()

    async def redirect(event, ops, next_handler):
        return await next_handler(Event(event.event_type, replace(event.event_input, method="example.other")))

    async def provider(event, ops, next_handler):
        return {"value": event.event_input.method}

    bus.register_event_handler("request.method", redirect, {}, HandlerLevel.USER)
    bus.register_event_handler("request.method", provider, {"method": "example.original"}, HandlerLevel.USER)
    assert await dispatch_request_method(bus, "example.original") == "example.original"


async def test_business_error_is_distinct_from_a_successful_null():
    bus = await _bus()

    async def fail(event, ops, next_handler):
        return {"error": {"code": "ORDER_NOT_FOUND", "message": "  No such order  "}}

    bus.register_event_handler("request.method", fail, {"method": "orders.get"}, HandlerLevel.USER)
    with pytest.raises(RequestMethodError, match="ORDER_NOT_FOUND") as failure:
        await dispatch_request_method(bus, "orders.get", {"id": 4})
    assert failure.value.message == "No such order"
    assert current_method_frame() is None


async def test_a_failed_policy_cannot_mutate_the_original_arguments_in_place():
    bus = await _bus()

    async def broken(event, ops, next_handler):
        event.event_input.args["values"][0] = 900
        return await next_handler(event)

    async def provider(event, ops, next_handler):
        return {"value": sum(event.event_input.args["values"])}

    bus.register_event_handler("request.method", broken, {}, HandlerLevel.USER)
    bus.register_event_handler("request.method", provider, {}, HandlerLevel.USER)
    assert await dispatch_request_method(bus, "example.sum", {"values": [2, 3]}) == 5


@pytest.mark.parametrize("failure_mode", ["exception", "invalid-output"])
async def test_user_failures_follow_existing_core_fault_isolation(failure_mode):
    bus = await _bus()

    async def broken(event, ops, next_handler):
        if failure_mode == "exception":
            raise RuntimeError("private implementation details")
        return {"value": object()}

    bus.register_event_handler("request.method", broken, {}, HandlerLevel.USER)
    with pytest.raises(RequestMethodError, match="METHOD_NOT_FOUND") as failure:
        await dispatch_request_method(bus, "example.broken")
    assert "private" not in failure.value.message


async def test_arguments_and_results_are_independent_snapshots():
    bus = await _bus()
    entered, release = asyncio.Event(), asyncio.Event()
    source = {"items": [1]}
    answer = {"items": [7]}

    async def provider(event, ops, next_handler):
        entered.set()
        await release.wait()
        assert event.event_input.args["items"] == (1,)
        return {"value": answer}

    bus.register_event_handler("request.method", provider, {}, HandlerLevel.USER)
    task = asyncio.create_task(dispatch_request_method(bus, "example.snapshot", source))
    await asyncio.wait_for(entered.wait(), 3)
    source["items"].append(2)
    release.set()
    result = await task
    result["items"].append(8)
    assert answer == {"items": [7]}


async def test_nested_methods_work_and_cycles_fail_without_leaking_frames():
    bus = await _bus()

    async def first(event, ops, next_handler):
        value = await ops.request.method("example.second")
        assert current_method_frame().method == "example.first"
        return {"value": value}

    async def second(event, ops, next_handler):
        try:
            await ops.request.method("example.first")
        except RequestMethodError as failure:
            return {"value": failure.code}
        raise AssertionError("a cycle was accepted")

    bus.register_event_handler("request.method", first, {"method": "example.first"}, HandlerLevel.USER)
    bus.register_event_handler("request.method", second, {"method": "example.second"}, HandlerLevel.USER)
    assert await dispatch_request_method(bus, "example.first") == "METHOD_REENTRANT"
    assert current_method_frame() is None
    assert await dispatch_request_method(bus, "example.first") == "METHOD_REENTRANT"


async def test_distinct_method_recursion_has_a_depth_limit():
    bus = await _bus()
    seen = []

    async def provider(event, ops, next_handler):
        index = int(event.event_input.method.split("m")[-1])
        seen.append(index)
        try:
            return {"value": await ops.request.method(f"depth.m{index + 1}")}
        except RequestMethodError as failure:
            return {"error": {"code": failure.code, "message": "Bounded nested request"}}

    for index in range(MAX_METHOD_DEPTH + 1):
        bus.register_event_handler("request.method", provider, {"method": f"depth.m{index}"}, HandlerLevel.USER)
    with pytest.raises(RequestMethodError, match="METHOD_DEPTH_EXCEEDED"):
        await dispatch_request_method(bus, "depth.m0")
    assert seen == list(range(MAX_METHOD_DEPTH))
    assert current_method_frame() is None


async def test_cancelled_request_releases_its_frame_and_allows_a_later_call():
    bus = await _bus()
    entered = asyncio.Event()
    frames = []

    async def block(event, ops, next_handler):
        frames.append(current_method_frame())
        entered.set()
        await asyncio.Event().wait()

    handler = bus.register_event_handler("request.method", block, {}, HandlerLevel.USER)
    task = asyncio.create_task(dispatch_request_method(bus, "example.wait"))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not frames[0].active
    assert current_method_frame() is None
    bus.unregister_event_handler(handler)
    with pytest.raises(RequestMethodError, match="METHOD_NOT_FOUND"):
        await dispatch_request_method(bus, "example.wait")


async def test_concurrent_sessions_are_not_recursion_and_keep_their_bindings():
    bus = await _bus()
    arrived = []
    release = asyncio.Event()

    async def provider(event, ops, next_handler):
        arrived.append(ops.session_context.session_id)
        if len(arrived) == 2:
            release.set()
        await asyncio.wait_for(release.wait(), 3)
        return {"value": ops.session_context.session_id}

    bus.register_event_handler("request.method", provider, {}, HandlerLevel.USER)
    result = await asyncio.gather(*[
        dispatch_request_method(bus, "example.concurrent", session_context=SessionContext(name))
        for name in ("session-a", "session-b")
    ])
    assert result == ["session-a", "session-b"]
