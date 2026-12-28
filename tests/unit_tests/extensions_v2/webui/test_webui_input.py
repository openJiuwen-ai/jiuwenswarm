from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel

import jiuwenswarm.extensions_v2.assembly as assembly
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.contributions import UiCatalog, UiContribution
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderTarget, UiRenderInput
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport


TARGET = RenderTarget("s1", "conversation.input.above", "pkg.demo", "main")


def _input(props, event_name="ui.change"):
    return RenderNode("Input", props, events={
        event_name: {"id": "edit", "args": {"field": "city"}},
    })


def _request(data, event_name="ui.change"):
    return AgentRequest(
        request_id="edit-1",
        channel_id="web",
        session_id=TARGET.session_id,
        user_id="user",
        req_method=ReqMethod.WEBUI_DISPATCH,
        params={
            "event": event_name,
            "session_id": TARGET.session_id,
            "target": TARGET.to_payload(),
            "payload": {
                "node_key": "0", "revision": 1, "action_id": "edit",
                "args": {"field": "city"}, "data": data,
            },
        },
    )


async def _setup(monkeypatch, props, event_name="ui.change"):
    catalog = UiCatalog(items=(UiContribution(TARGET.package_id, "web.slot.contribution", "main", TARGET.slot_id),))
    push = SimpleNamespace(send_push=AsyncMock(return_value=True))
    runtime = WebUIRuntime(
        bus=ExtensionEventBus(),
        transport=RenderTransport(push=push),
        catalog=SimpleNamespace(current=lambda: catalog),
    )
    runtime.register_events()
    observed = []

    async def edit(event, ops, next_handler):
        data = event.event_input.payload["data"]
        observed.append((data, ops.session_context.metadata))
        if event_name == "ui.press_enter" or not data["isComposing"]:
            await ops.ui.render(UiRenderInput(TARGET, _input({"value": data["value"]}, event_name)))
        return await next_handler(event)

    runtime.bus.register_event_handler(event_name, edit, {}, HandlerLevel.USER)
    await runtime.bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    await runtime.render(UiRenderInput(TARGET, _input(props, event_name)))
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    return runtime, push, observed


@pytest.mark.asyncio
async def test_input_change_reaches_handler_ops_render_and_returns_correlated_receipt(monkeypatch):
    runtime, push, observed = await _setup(monkeypatch, {"value": "Initial"})
    for value in ("北", "北京"):
        draft = await WebUIDispatchAdapter().handle(_request({"value": value, "isComposing": True}))
        assert draft.ok and draft.payload["accepted"]
        assert runtime.registry.get(TARGET).revision == 1
    request = _request({"value": "北京", "isComposing": False})
    response = await WebUIDispatchAdapter().handle(request)
    assert response.ok
    assert response.request_id == request.request_id and response.channel_id == "web"
    assert response.payload == {"event": "ui.change", "accepted": True, "status": "handled"}
    assert [data for data, _ in observed] == [
        {"value": "北", "isComposing": True}, {"value": "北京", "isComposing": True},
        {"value": "北京", "isComposing": False},
    ]
    assert observed[-1][1] == {"user_id": "user", "channel_id": "web"}
    assert push.send_push.await_count == 2
    frame = push.send_push.call_args.args[0]
    assert frame["session_id"] == TARGET.session_id
    assert frame["payload"]["event_type"] == "webui.render"
    assert frame["payload"]["revision"] == 2
    assert frame["payload"]["root"]["props"]["value"] == "北京"
    stale = await WebUIDispatchAdapter().handle(request)
    assert stale.payload["status"] == "stale" and len(observed) == 3
    request.params["payload"].update(revision=2, data={"value": "", "isComposing": False})
    cleared = await WebUIDispatchAdapter().handle(request)
    assert cleared.payload["accepted"]
    assert runtime.registry.get(TARGET).root.props["value"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("props,section,changes,code", [
    ({"disabled": True}, "payload", {}, "SCHEMA_ERROR"),
    ({"readOnly": True}, "payload", {}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "x"}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": 1, "isComposing": False}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "x", "isComposing": 0}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "x", "isComposing": False, "extra": True}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "北" * 6000, "isComposing": False}}, "SCHEMA_ERROR"),
    ({}, "payload", {"action_id": "forged"}, "SCHEMA_ERROR"),
    ({}, "payload", {"args": {"field": "other"}}, "SCHEMA_ERROR"),
    ({}, "payload", {"revision": 0}, "TARGET_INACTIVE"),
    ({}, "payload", {"node_key": "0.1"}, "TARGET_INACTIVE"),
    ({}, "params", {"event": "ui.press_enter"}, "SCHEMA_ERROR"),
    ({}, "params", {"session_id": "other"}, "SESSION_MISMATCH"),
    ({}, "target", {"package_id": "other"}, "NO_CONTRIBUTION"),
    ({}, "target", {"instance_key": "other"}, "TARGET_INACTIVE"),
])
async def test_invalid_input_changes_never_reach_business_handler(monkeypatch, props, section, changes, code):
    runtime, push, observed = await _setup(monkeypatch, props)
    request = _request({"value": "x", "isComposing": False})
    selected = request.params if section == "params" else request.params[section]
    selected.update(deepcopy(changes))
    response = await WebUIDispatchAdapter().handle(request)
    assert response.payload["code"] == code
    assert observed == []
    assert push.send_push.await_count == 1
    assert runtime.registry.get(TARGET).revision == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event_name", ["ui.change", "ui.press_enter"])
async def test_input_keeps_text_above_a_lowered_max_length(monkeypatch, event_name):
    original = "文" * 600
    _, _, observed = await _setup(monkeypatch, {"maxLength": 500, "value": original}, event_name)
    data = {"value": original}
    if event_name == "ui.change":
        data = {"value": original[:-1], "isComposing": False}
    response = await WebUIDispatchAdapter().handle(_request(data, event_name))
    assert response.payload["accepted"]
    assert [item for item, _ in observed] == [data]


@pytest.mark.asyncio
async def test_input_enter_reaches_handler_ops_render_and_returns_correlated_receipt(monkeypatch):
    runtime, push, observed = await _setup(monkeypatch, {"value": "Initial"}, "ui.press_enter")
    request = _request({"value": "北京"}, "ui.press_enter")
    response = await WebUIDispatchAdapter().handle(request)
    assert response.ok
    assert response.request_id == request.request_id and response.channel_id == "web"
    assert response.payload == {"event": "ui.press_enter", "accepted": True, "status": "handled"}
    assert observed == [({"value": "北京"}, {"user_id": "user", "channel_id": "web"})]
    frame = push.send_push.call_args.args[0]
    assert frame["session_id"] == TARGET.session_id
    assert frame["payload"]["event_type"] == "webui.render"
    assert frame["payload"]["revision"] == 2
    assert frame["payload"]["root"]["props"]["value"] == "北京"
    stale = await WebUIDispatchAdapter().handle(request)
    assert stale.payload["status"] == "stale" and len(observed) == 1
    request.params["payload"].update(revision=2, data={"value": ""})
    cleared = await WebUIDispatchAdapter().handle(request)
    assert cleared.payload["accepted"]
    assert runtime.registry.get(TARGET).root.props["value"] == ""
    assert push.send_push.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["ui.press_enter", "ui.change"])
async def test_read_only_input_enter_requires_a_matching_binding(monkeypatch, binding):
    _, _, observed = await _setup(monkeypatch, {"readOnly": True, "value": "北京"}, binding)
    response = await WebUIDispatchAdapter().handle(_request({"value": "北京"}, "ui.press_enter"))
    if binding == "ui.press_enter":
        assert response.payload["accepted"]
        assert [data for data, _ in observed] == [{"value": "北京"}]
    else:
        assert response.payload["code"] == "SCHEMA_ERROR"
        assert observed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("props,section,changes,code", [
    ({"disabled": True}, "payload", {}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": 1}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "x", "isComposing": False}}, "SCHEMA_ERROR"),
    ({}, "payload", {"data": {"value": "北" * 6000}}, "SCHEMA_ERROR"),
    ({}, "payload", {"action_id": "forged"}, "SCHEMA_ERROR"),
    ({}, "payload", {"args": {"field": "other"}}, "SCHEMA_ERROR"),
    ({}, "payload", {"revision": 0}, "TARGET_INACTIVE"),
    ({}, "payload", {"node_key": "0.1"}, "TARGET_INACTIVE"),
    ({}, "params", {"event": "ui.click"}, "SCHEMA_ERROR"),
    ({}, "params", {"session_id": "other"}, "SESSION_MISMATCH"),
    ({}, "target", {"package_id": "other"}, "NO_CONTRIBUTION"),
    ({}, "target", {"instance_key": "other"}, "TARGET_INACTIVE"),
])
async def test_invalid_input_submissions_never_reach_business_handler(monkeypatch, props, section, changes, code):
    runtime, push, observed = await _setup(monkeypatch, props, "ui.press_enter")
    request = _request({"value": "x"}, "ui.press_enter")
    selected = request.params if section == "params" else request.params[section]
    selected.update(deepcopy(changes))
    response = await WebUIDispatchAdapter().handle(request)
    assert response.payload["code"] == code
    assert observed == []
    assert push.send_push.await_count == 1
    assert runtime.registry.get(TARGET).revision == 1
