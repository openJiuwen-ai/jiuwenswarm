# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Form declarations and events crossing the AgentServer WebUI boundary."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel

import jiuwenswarm.extensions_v2.assembly as assembly
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.action_validation import validate_upstream
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.contributions import UiCatalog, UiContribution
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderTarget, UiActionInput, UiRenderInput
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.schema import validate_root
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport

TARGET = RenderTarget("session", "conversation.input.below", "pkg.editor", "main")
CLICK = {"ui.click": {"id": "save"}}
CHANGE = {"ui.values_change": {"id": "edit"}}
SUBMIT = RenderNode("Button", {"htmlType": "submit"}, events=CLICK)


def _field(name: str, control: RenderNode) -> RenderNode:
    return RenderNode("Form.Item", {"name": name}, children=(control,))


def _action(path: str, data: dict[str, Any], *, change: bool = False) -> UiActionInput:
    return UiActionInput("ui.values_change" if change else "ui.click", TARGET, {
        "revision": 1, "node_key": path, "action_id": "edit" if change else "save", "args": {}, "data": data,
    })


async def _register(root: RenderNode) -> ActiveRenderRegistry:
    assert validate_root(root).ok
    registry = ActiveRenderRegistry()
    async with registry.claim(TARGET) as claim:
        registry.commit(claim.instance, UiRenderInput(TARGET, root))
    return registry


@pytest.mark.parametrize("root", [
    RenderNode("Form", {"name": " "}),
    RenderNode("Form", {"id": ""}),
    RenderNode("Form", {"ariaLabel": "not the HTML attribute"}),
    RenderNode("Form", {"submitOnEnter": True}),
    RenderNode("Form", {"validateTrigger": True}),
    RenderNode("Form", {"styles": {"root": {"position": "fixed"}}}),
    RenderNode("Form.Item", {"style": {"backgroundImage": "/x.png"}}),
    RenderNode("Form", {"initialValues": {"absent": 2}}),
    RenderNode("Form", {"initialValues": {"x": 0}}, children=(_field("x", RenderNode("Checkbox")),)),
    RenderNode("Form", children=(RenderNode("Box", children=(RenderNode("Form"),)),)),
    RenderNode("Box", children=(RenderNode("Form", {"id": "x"}), RenderNode("Form", {"name": "x"}))),
    _field("x", RenderNode("Input")),
    RenderNode("Form", children=(_field("x", RenderNode("Title")),)),
    RenderNode("Form", children=(_field("x", RenderNode("Input.Password", {"value": False})),)),
    RenderNode("Title", children=(RenderNode("Text"),)),
    RenderNode("Title", events=CLICK),
    RenderNode("Input.Password", children=(RenderNode("Text"),)),
    RenderNode("Form", children=(_field("x", RenderNode("Text")),)),
    RenderNode("Form", children=(_field("constructor", RenderNode("Input")),)),
    RenderNode("Form", children=(_field("x", RenderNode("Switch", {"preference": {"key": "a"}})),)),
    RenderNode("Form", children=(_field("x", RenderNode("Input")), _field("x", RenderNode("Slider")))),
    RenderNode("Form", children=(RenderNode("Form.Item", {"name": "x"}, (RenderNode("Input"), RenderNode("Input"))),)),
    RenderNode("Form", children=(RenderNode("Form.Item", {"name": "x", "initialValue": 0}, (RenderNode("Input"),)),)),
    RenderNode("Form.Item", {"rules": [{"message": "No constraint"}]}),
    RenderNode("Form.Item", {"rules": [{"min": 3, "max": 2}]}),
    RenderNode("Form.Item", {"rules": [{"required": True, "message": {"zh": "必填", "en": " "}}]}),
    RenderNode("Button", {"form": "missing"}),
    RenderNode("Button", {"href": "/other", "htmlType": "submit"}),
    RenderNode("Button", {"htmlType": "reset"}),
    SUBMIT,
])
def test_reject_invalid_form_declarations(root: RenderNode) -> None:
    assert not validate_root(root).ok


@pytest.mark.asyncio
async def test_anonymous_forms_and_layout_items_keep_independent_fields() -> None:
    layout = RenderNode("Form.Item", children=(RenderNode("Text"), SUBMIT))
    root = RenderNode("Box", children=(
        RenderNode("Form"),
        RenderNode("Form", children=(_field("x.y", RenderNode("Input")), layout)),
        RenderNode("Form", children=(_field("x.y", RenderNode("Checkbox")), layout)),
    ))
    registry = await _register(root)
    assert validate_upstream(_action("0.1.1.1", {"x.y": ""}), registry) is None
    assert validate_upstream(_action("0.2.1.1", {"x.y": False}), registry) is None
    assert validate_upstream(_action("0.1.1.1", {"x.y": False}), registry) is not None
    assert validate_upstream(_action("0.2.1.1", {"x": {"y": True}}), registry) is not None


@pytest.mark.asyncio
async def test_modal_footer_submits_only_its_form_with_typed_values() -> None:
    fields = (
        _field("title", RenderNode("Input")),
        _field("body", RenderNode("TextArea")),
        _field("password", RenderNode("Input.Password")),
        _field("enabled", RenderNode("Switch")),
        _field("agree", RenderNode("Checkbox")),
        _field("level", RenderNode("Slider", {"step": 2})),
        _field("option", RenderNode("Select", {"options": [{"value": 1, "label": "One"}]})),
        _field("tags", RenderNode("TreeSelect", {"multiple": True, "treeData": [{"value": "a", "title": "A"}]})),
    )
    form = RenderNode("Form", {"name": "example", "id": "editor"}, (RenderNode("Box", children=fields),))
    footer = [
        RenderNode("Button", {"form": "editor", "htmlType": "submit"}, events=CLICK),
        RenderNode("Button", {"form": "editor", "htmlType": "button"}, events=CLICK),
        RenderNode("Button", {"form": "editor", "htmlType": "reset"}, events=CLICK),
    ]
    other = RenderNode("Form", {"name": "other"}, (_field("secret", RenderNode("Input")),))
    registry = await _register(RenderNode("Modal", {"open": True, "footer": footer}, (form, other)))
    values = {
        "title": "", "body": "a\nb", "password": "example", "enabled": False,
        "agree": True, "level": 0, "option": None, "tags": [],
    }
    assert validate_upstream(_action("0.footer.0", values), registry) is None
    assert validate_upstream(_action("0.footer.0", {**values, "password": 0}), registry) is not None
    for invalid in ({"level": 3}, {"enabled": 0}, {"option": 2}, {"tags": ["b"]}, {"secret": ""}):
        assert validate_upstream(_action("0.footer.0", {**values, **invalid}), registry) is not None
    for path in ("0.footer.1", "0.footer.2"):
        assert validate_upstream(_action(path, {}), registry) is None
        assert validate_upstream(_action(path, values), registry) is not None


@pytest.mark.asyncio
async def test_form_change_checks_identity_values_and_disabled_inheritance() -> None:
    inherited = RenderNode("Input", events=CLICK)
    explicit = RenderNode("Checkbox", {"disabled": False})
    form = RenderNode("Form", {"disabled": True}, (
        _field("inherited", inherited), _field("explicit", explicit), SUBMIT,
    ), events=CHANGE)
    registry = await _register(form)
    values = {"inherited": "locked", "explicit": False}
    assert validate_upstream(_action("0.0.0", {"value": "locked"}), registry) is not None
    assert validate_upstream(_action("0.2", values), registry) is not None
    for changed in ({}, {"explicit": 0}, {"explicit": True}, {"inherited": "locked"}, {"extra": "x"}):
        data = {"allValues": values, "changedValues": changed}
        assert validate_upstream(_action("0", data, change=True), registry) is not None
    data = {"allValues": values, "changedValues": {"explicit": False}}
    assert validate_upstream(_action("0", data, change=True), registry) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("component", ["Select", "TreeSelect"])
@pytest.mark.parametrize("source", ["item", "form"])
async def test_field_and_form_events_respect_the_same_disabled_options(component: str, source: str) -> None:
    options = [{"value": value, "disabled": value != "new"} for value in ("old", "new", "disabled")]
    if component == "Select":
        props = {"options": [{**entry, "label": entry["value"]} for entry in options], "mode": "multiple"}
    else:
        props = {"treeData": [{**entry, "title": entry["value"]} for entry in options], "multiple": True}
    control = RenderNode(component, props, events={"ui.change": {"id": "edit"}})
    item = RenderNode("Form.Item", {"name": "x", "initialValue": ["old"] if source == "item" else []}, (control,))
    form_props = {"initialValues": {"x": ["old"]}} if source == "form" else {}
    registry = await _register(RenderNode("Form", form_props, (item, SUBMIT), events=CHANGE))
    for selected, allowed in ((["old", "new"], True), (["disabled", "new"], False)):
        values = {"x": selected}
        action = _action("0.0.0", {"value": selected}, change=True)
        field = UiActionInput("ui.change", TARGET, action.payload)
        edit = _action("0", {"changedValues": values, "allValues": values}, change=True)
        for request in (field, edit, _action("0.1", values)):
            assert (validate_upstream(request, registry) is None) == allowed


@pytest.mark.asyncio
async def test_select_empty_snapshot_and_loading_submit() -> None:
    field = _field("x", RenderNode("Select", {"options": []}))
    loading = RenderNode("Button", {"htmlType": "submit", "loading": {}}, events=CLICK)
    registry = await _register(RenderNode("Form", children=(field, loading, SUBMIT), events=CHANGE))
    values = {"x": None}
    assert validate_upstream(_action("0.1", values), registry) is not None
    assert validate_upstream(_action("0.2", values), registry) is None
    edit = _action("0", {"changedValues": values, "allValues": values}, change=True)
    assert validate_upstream(edit, registry) is not None


def test_form_fields_fit_in_a_single_event_object() -> None:
    def group(start: int, end: int) -> RenderNode:
        return RenderNode("Box", children=tuple(_field(str(i), RenderNode("Input")) for i in range(start, end)))

    assert validate_root(RenderNode("Form", children=(group(0, 50), group(50, 100)))).ok
    assert not validate_root(RenderNode("Form", children=(group(0, 50), group(50, 101)))).ok


@pytest.mark.asyncio
async def test_values_change_reaches_only_the_registered_handler(monkeypatch: pytest.MonkeyPatch) -> None:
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
        observed.append(event.event_input.payload["data"])
        return await next_handler(event)

    runtime.bus.register_event_handler("ui.values_change", edit, {}, HandlerLevel.USER)
    await runtime.bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    field = _field("notes", RenderNode("TextArea"))
    form = RenderNode("Form", {"layout": "vertical"}, (field,), events=CHANGE)
    await runtime.render(UiRenderInput(TARGET, form))
    data = {"changedValues": {"notes": "草稿"}, "allValues": {"notes": "草稿"}}
    action = _action("0", data, change=True)
    request = AgentRequest(
        request_id="edit-1", channel_id="web", session_id=TARGET.session_id, user_id="editor",
        req_method=ReqMethod.WEBUI_DISPATCH,
        params={"target": TARGET.to_payload(), "event": action.event_type, "payload": dict(action.payload)},
    )
    response = await WebUIDispatchAdapter().handle(request)
    assert response.ok and response.payload["accepted"]
    request.params["payload"]["data"] = {"changedValues": {"other": "x"}, "allValues": {"other": "x"}}
    assert not (await WebUIDispatchAdapter().handle(request)).payload["accepted"]
    await runtime.render(UiRenderInput(TARGET, form))
    request.params["payload"]["data"] = data
    assert (await WebUIDispatchAdapter().handle(request)).payload["status"] == "stale"
    assert observed == [data]
