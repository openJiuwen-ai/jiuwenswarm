# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.chat_params import (
    ChatParamsError, encode_chat_params, read_chat_params, release_chat_params,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.event_types.chat_params import (
    CHAT_PARAMS_EVENT, ChatParamsInput, ChatParamsResult, ChatParamsDenied,
    register_chat_params_events,
)
from jiuwenswarm.server.runtime.chat_params import dispatch


def request(params=None, *, session="session-a", request_id="request-a"):
    return AgentRequest(
        request_id=request_id, channel_id="web", session_id=session,
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "generate a report", "mode": "agent", **(params or {})},
    )


@pytest.fixture
async def bus(monkeypatch):
    instance = ExtensionEventBus()
    register_chat_params_events(instance)
    await instance.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(dispatch, "_get_extension_bus", lambda: instance)
    return instance


@pytest.mark.parametrize("value", [None, [], "", {"pkg": None}, {"pkg": []}, {"": {}},
    {1: {}}, {"pkg": {1: "bad"}}, {"pkg": {"n": float("nan")}},
    {"pkg": {"n": float("inf")}}, {"pkg": {"obj": object()}}, {"pkg": {"x": "a" * 16384}}])
def test_invalid_json_is_rejected(value):
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_INVALID"):
        ChatParamsInput(value)


def test_depth_and_cycle_are_bounded():
    nested = {}
    nested["cycle"] = nested
    with pytest.raises(ChatParamsError):
        ChatParamsInput({"pkg": nested})


def test_unencodable_unicode_is_rejected_as_invalid_params():
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_INVALID") as captured:
        encode_chat_params({"pkg": {"text": "\ud800"}})
    assert isinstance(captured.value.__cause__, UnicodeEncodeError)


def test_unknown_error_code_keeps_diagnostics_and_uses_generic_detail_key():
    error = ChatParamsError("CHAT_PARAMS_FUTURE_FAILURE", "host diagnostics")
    assert str(error) == "CHAT_PARAMS_FUTURE_FAILURE"
    assert error.code == "CHAT_PARAMS_FUTURE_FAILURE"
    assert error.reason == "host diagnostics"
    assert error.detail_key == "chatParams.invalid"


def test_event_collections_are_independent_and_deeply_readonly():
    original = {"pkg": {"items": [{"name": "one"}]}}
    frozen = ChatParamsInput(original)
    original["pkg"]["items"][0]["name"] = "two"
    assert frozen.params["pkg"]["items"][0]["name"] == "one"
    with pytest.raises(TypeError):
        frozen.params["pkg"]["items"][0]["name"] = "mutate"


async def test_unsubscribed_core_and_missing_field_keep_original_behavior(bus):
    value = request()
    await dispatch.prepare_chat_params(value)
    assert read_chat_params(value) == {}
    result = await bus.trigger(Event(CHAT_PARAMS_EVENT, ChatParamsInput({"other": {"x": 1}})))
    assert json.loads(encode_chat_params(result.params)) == {"other": {"x": 1}}


async def test_user_builtin_core_post_next_order_and_final_binding(bus):
    trace = []
    value = request({"extension_params": {"other": {"x": 1}}})

    async def user(event, ops, next_handler):
        trace.append("user-before")
        assert ops.session_context.session_id == "session-a"
        assert ops.session_context.metadata["request_id"] == "request-a"
        result = await next_handler(Event(CHAT_PARAMS_EVENT, ChatParamsInput({
            **event.event_input.params, "pkg": {"value": "pre"},
        })))
        trace.append("user-after")
        assert result.params["pkg"]["value"] == "pre"
        assert read_chat_params(value) == {}
        return ChatParamsResult({**result.params, "pkg": {"value": "post"}})

    async def builtin(event, ops, next_handler):
        trace.append("builtin-before")
        result = await next_handler(event)
        trace.append("builtin-after")
        return result

    bus.register_event_handler(CHAT_PARAMS_EVENT, user, {}, HandlerLevel.USER)
    bus.register_event_handler(CHAT_PARAMS_EVENT, builtin, {}, HandlerLevel.BUILTIN)
    await dispatch.prepare_chat_params(value)
    await dispatch.prepare_chat_params(value)
    assert trace == ["user-before", "builtin-before", "builtin-after", "user-after"]
    assert read_chat_params(value) == {"other": {"x": 1}, "pkg": {"value": "post"}}
    copied = replace(value)
    assert read_chat_params(copied) == read_chat_params(value)
    release_chat_params(value)
    assert read_chat_params(copied) == {}


async def test_denial_does_not_bind_a_snapshot(bus):
    async def deny(event, ops, next_handler):
        return ChatParamsDenied("blocked")
    bus.register_event_handler(CHAT_PARAMS_EVENT, deny, {}, HandlerLevel.USER)
    value = request()
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_DENIED"):
        await dispatch.prepare_chat_params(value)
    assert value.trusted_chat_params is None


async def test_parallel_requests_and_next_turn_do_not_inherit_values(bus):
    async def stamp(event, ops, next_handler):
        await asyncio.sleep(0)
        return ChatParamsResult({**event.event_input.params, "stamp": {
            "session": ops.session_context.session_id,
            "request": ops.session_context.metadata["request_id"],
        }})
    bus.register_event_handler(CHAT_PARAMS_EVENT, stamp, {}, HandlerLevel.USER)
    first = request({"extension_params": {"private": {"style": "brief"}}})
    second = request(session="session-b", request_id="request-b")
    await asyncio.gather(dispatch.prepare_chat_params(first), dispatch.prepare_chat_params(second))
    assert read_chat_params(first)["stamp"]["session"] == "session-a"
    assert read_chat_params(second) == {"stamp": {"session": "session-b", "request": "request-b"}}
    detached = read_chat_params(first)
    detached["private"]["style"] = "changed"
    assert read_chat_params(first)["private"]["style"] == "brief"
    release_chat_params(first)
    await dispatch.prepare_chat_params(first)
    assert read_chat_params(first)["private"]["style"] == "brief"


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
async def test_cancel_and_timeout_leave_no_request_snapshot(bus, monkeypatch, mode):
    entered = asyncio.Event()
    async def block(event, ops, next_handler):
        entered.set()
        await asyncio.Event().wait()
    bus.register_event_handler(CHAT_PARAMS_EVENT, block, {}, HandlerLevel.USER)
    value = request()
    if mode == "timeout":
        monkeypatch.setattr(dispatch, "CHAT_PARAMS_TIMEOUT_SECONDS", 0.01)
        with pytest.raises(ChatParamsError, match="CHAT_PARAMS_TIMEOUT"):
            await dispatch.prepare_chat_params(value)
    else:
        task = asyncio.create_task(dispatch.prepare_chat_params(value))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert value.trusted_chat_params is None


@pytest.mark.parametrize("extra", [{"attach_only": True}, {"is_supplement": True},
    {"source": "cron"}, {"mode": "auto_harness"}, {"skip_a2ui": True},
    {"query": {"type": "a2ui.client_event"}}])
async def test_non_native_inputs_do_not_dispatch(bus, extra):
    async def unexpected(event, ops, next_handler):
        pytest.fail("unexpected chat.params")
    bus.register_event_handler(CHAT_PARAMS_EVENT, unexpected, {}, HandlerLevel.USER)
    value = request(extra)
    await dispatch.prepare_chat_params(value)
    assert value.trusted_chat_params is None


async def test_unbound_fields_cannot_forge_a_prepared_request(bus):
    value = request({"extension_params": {"pkg": {"x": 1}},
                     "trusted_chat_params": {"pkg": {"x": "fake"}},
                     "metadata": {"chat_params": {"pkg": {"x": "fake"}}, "processed": True}})
    value.trusted_chat_params = {"processed": True}
    await dispatch.prepare_chat_params(value)
    assert read_chat_params(value) == {"pkg": {"x": 1}}


async def test_disabled_assembly_retains_old_calls_but_rejects_nonempty_parameters(monkeypatch):
    monkeypatch.setattr(dispatch, "_get_extension_bus", lambda: None)
    old = request()
    await dispatch.prepare_chat_params(old)
    assert read_chat_params(old) == {}
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_UNAVAILABLE"):
        await dispatch.prepare_chat_params(request({"extension_params": {"pkg": {}}}))


async def test_legacy_query_fallback_and_ordinary_fault_isolation(bus):
    async def broken(event, ops, next_handler):
        raise ValueError("broken extension")
    bus.register_event_handler(CHAT_PARAMS_EVENT, broken, {}, HandlerLevel.USER)
    value = request({"content": None, "extension_params": {"pkg": {"x": 1}}})
    await dispatch.prepare_chat_params(value)
    assert read_chat_params(value) == {"pkg": {"x": 1}}


async def test_invalid_final_dispatch_output_is_not_bound(bus, monkeypatch):
    async def invalid(event, context):
        return {"params": {"pkg": {"x": 1}}}
    monkeypatch.setattr(bus, "trigger", invalid)
    value = request()
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_INVALID_RESULT"):
        await dispatch.prepare_chat_params(value)
    assert value.trusted_chat_params is None


async def test_handler_suppressing_timeout_cannot_commit_a_result(bus, monkeypatch):
    async def suppress(event, ops, next_handler):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return ChatParamsResult({"pkg": {"late": True}})
    bus.register_event_handler(CHAT_PARAMS_EVENT, suppress, {}, HandlerLevel.USER)
    monkeypatch.setattr(dispatch, "CHAT_PARAMS_TIMEOUT_SECONDS", 0.01)
    value = request()
    with pytest.raises(ChatParamsError, match="CHAT_PARAMS_TIMEOUT"):
        await dispatch.prepare_chat_params(value)
    assert value.trusted_chat_params is None
