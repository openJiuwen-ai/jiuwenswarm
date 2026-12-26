from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import jiuwenswarm.extensions_v2.assembly as assembly
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.constants import CODE_SESSION_MISMATCH, GATEWAY_ONLY_SLOTS
from jiuwenswarm.extensions_v2.webui.contributions import UiCatalog, UiContribution
from jiuwenswarm.extensions_v2.webui.models import UiActionOutput


class FakeServer:
    def __init__(self) -> None:
        self.messages = []

    async def send_push(self, message) -> bool:
        self.messages.append(message)
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "declined", "exception"])
async def test_list_ready_initializes_each_declared_package_once(monkeypatch, failure):
    slot = "conversation.input.above"
    catalog = UiCatalog(items=(
        UiContribution("pkg.b", "web.slot.contribution", "b", slot, order=2),
        UiContribution("pkg.a", "web.slot.contribution", "one", slot, order=1),
        UiContribution("pkg.a", "web.slot.contribution", "two", slot, order=3),
        UiContribution("pkg.other", "web.slot.contribution", "other", "conversation.panel.right"),
    ))

    async def dispatch(action, **kwargs):
        assert action.target.instance_key == "turn-1"
        assert kwargs == {"user_id": "user", "channel_id": "web", "connection_id": "tab-1"}
        if action.target.package_id == "pkg.a":
            if failure == "exception":
                raise RuntimeError("package initialization failed")
            if failure == "declined":
                return UiActionOutput(False, "unavailable", "NOT_READY")
        return UiActionOutput(True, "rendered")

    invoke = AsyncMock(side_effect=dispatch)
    remember_ready = Mock()
    runtime = SimpleNamespace(
        catalog=lambda: SimpleNamespace(current=lambda: catalog), dispatch=invoke,
        remember_ready_client=remember_ready,
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="list-ready", channel_id="web", session_id="s1", user_id="user",
        req_method=ReqMethod.WEBUI_DISPATCH, metadata={"ws_id": "tab-1"}, params={
            "event": "ui.ready", "target": {"slot_id": slot, "instance_key": "turn-1"},
        },
    ))
    remember_ready.assert_called_once_with("tab-1", "s1")
    assert [call.args[0].target.package_id for call in invoke.call_args_list] == ["pkg.a", "pkg.b"]
    assert response.ok
    assert response.payload["accepted"] == (failure is None)
    assert response.payload["status"] == ("ready" if failure is None else "partial")
    assert response.payload["results"][1] == {"package_id": "pkg.b", "accepted": True, "status": "rendered"}


@pytest.mark.asyncio
async def test_application_footer_ready_initializes_each_declared_package(monkeypatch):
    slot = "application.sidebar.footer"
    catalog = UiCatalog(items=(
        UiContribution("pkg.login", "web.slot.contribution", "login", slot, order=20),
        UiContribution("pkg.harness", "web.slot.contribution", "harness", slot, order=10),
    ))

    async def dispatch(action, **kwargs):
        assert action.target.session_id == ""
        assert action.target.scope == "application"
        assert action.target.connection_id == "tab-1"
        assert kwargs == {"user_id": "user", "channel_id": "web", "connection_id": "tab-1"}
        return UiActionOutput(True, "rendered")

    invoke = AsyncMock(side_effect=dispatch)
    runtime = SimpleNamespace(
        catalog=lambda: SimpleNamespace(current=lambda: catalog), dispatch=invoke,
        remember_ready_client=Mock(),
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="footer-ready", channel_id="web", session_id="ignored", user_id="user",
        req_method=ReqMethod.WEBUI_DISPATCH, metadata={"ws_id": "tab-1"}, params={
            "event": "ui.ready",
            "target": {"scope": "application", "slot_id": slot, "instance_key": "footer"},
        },
    ))

    assert [call.args[0].target.package_id for call in invoke.call_args_list] == ["pkg.harness", "pkg.login"]
    assert response.ok
    assert response.payload["status"] == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("changes,code", [
    ({"event": ["ui.click"]}, "SCHEMA_ERROR"),
    ({"payload": []}, "SCHEMA_ERROR"),
    ({"payload": None}, "SCHEMA_ERROR"),
    ({"target": []}, "SCHEMA_ERROR"),
    ({"target": {"slot_id": 1}}, "SCHEMA_ERROR"),
    ({"target": {"slot_id": "conversation.input.below", "package_id": False}}, "SCHEMA_ERROR"),
    ({"target": {"slot_id": "conversation.input.below", "unknown": "field"}}, "SCHEMA_ERROR"),
    ({"session_id": 1}, "SCHEMA_ERROR"),
    ({"session_id": "other"}, "SESSION_MISMATCH"),
    ({"target": {"session_id": "other", "slot_id": "conversation.input.below"}}, "SESSION_MISMATCH"),
    ({"target": {"slot_id": "conversation.input.below", "package_id": "spoofed"}}, "NO_CONTRIBUTION"),
])
async def test_invalid_adapter_requests_do_not_dispatch(monkeypatch, changes, code):
    catalog = UiCatalog(items=(UiContribution("pkg.demo", "web.slot.contribution", "main", "conversation.input.below"),))
    dispatch = AsyncMock(return_value=UiActionOutput(True, "handled"))
    runtime = SimpleNamespace(catalog=lambda: SimpleNamespace(current=lambda: catalog), dispatch=dispatch)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    params = {
        "event": "ui.click", "session_id": "s1",
        "target": {"slot_id": "conversation.input.below", "package_id": "pkg.demo", "instance_key": "main"},
        "payload": {"node_key": "0", "revision": 1, "action_id": "refresh", "args": {}, "data": {}},
    }
    params.update(changes)
    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="invalid", session_id="s1", channel_id="web", req_method=ReqMethod.WEBUI_DISPATCH, params=params,
    ))
    assert response.payload["code"] == code
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_adapter_preserves_component_event_data_and_receipt(monkeypatch):
    catalog = UiCatalog(items=(UiContribution("pkg.demo", "web.slot.contribution", "main", "conversation.input.below"),))
    dispatch = AsyncMock(return_value=UiActionOutput(True, "updated"))
    runtime = SimpleNamespace(catalog=lambda: SimpleNamespace(current=lambda: catalog), dispatch=dispatch)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    payload = {"node_key": "0.1", "revision": 3, "action_id": "edit", "args": {"id": 5},
               "data": {"value": "Beijing", "isComposing": False}}
    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="valid", session_id="s1", channel_id="web", user_id="user",
        req_method=ReqMethod.WEBUI_DISPATCH,
        params={"event": "ui.change", "target": {"slot_id": "conversation.input.below", "package_id": "pkg.demo", "instance_key": "main"},
                "payload": payload},
    ))
    assert response.ok and response.payload == {"event": "ui.change", "accepted": True, "status": "updated"}
    action = dispatch.call_args.args[0]
    assert action.target.session_id == "s1" and action.payload == payload
    assert dispatch.call_args.kwargs == {"user_id": "user", "channel_id": "web"}



@pytest.mark.asyncio
async def test_ready_without_a_contribution_is_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path)
    await assembly.install_extensions(FakeServer())
    try:
        response = await WebUIDispatchAdapter().handle(
            AgentRequest(
                request_id="r2",
                channel_id="web",
                session_id="s1",
                req_method=ReqMethod.WEBUI_DISPATCH,
                params={
                    "event": "ui.ready",
                    "session_id": "s1",
                    "target": {
                        "session_id": "s1",
                        "slot_id": "conversation.panel.right",
                        "package_id": "",
                        "instance_key": "",
                    },
                    "payload": {},
                },
            )
        )
        assert response.ok
        assert response.payload["accepted"] is False
        assert response.payload["code"] == "NO_CONTRIBUTION"
    finally:
        await assembly.shutdown_extensions()


@pytest.mark.asyncio
async def test_session_mismatch_is_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path)
    await assembly.install_extensions(FakeServer())
    try:
        response = await WebUIDispatchAdapter().handle(
            AgentRequest(
                request_id="r3",
                channel_id="web",
                session_id="s2",
                req_method=ReqMethod.WEBUI_DISPATCH,
                params={
                    "event": "ui.ready",
                    "session_id": "s1",
                    "target": {
                        "session_id": "s1",
                        "slot_id": "conversation.input.above",
                        "package_id": "",
                        "instance_key": "",
                    },
                    "payload": {},
                },
            )
        )
        assert response.ok is False
        assert response.payload["code"] == CODE_SESSION_MISMATCH
    finally:
        await assembly.shutdown_extensions()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", sorted(GATEWAY_ONLY_SLOTS))
async def test_gateway_only_slot_ready_is_no_contribution(monkeypatch, slot):
    """Gateway 专属槽位被透传到 AgentServer 时答复无贡献而非 SCHEMA_ERROR。"""
    catalog = Mock(side_effect=AssertionError("gateway-only slots never reach the AgentServer catalog"))
    dispatch = AsyncMock(return_value=UiActionOutput(True, "rendered"))
    runtime = SimpleNamespace(
        catalog=lambda: SimpleNamespace(current=catalog),
        dispatch=dispatch,
        remember_ready_client=Mock(),
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="gw-slot-ready", channel_id="web", session_id="ignored", user_id="user",
        req_method=ReqMethod.WEBUI_DISPATCH, metadata={"ws_id": "tab-1"},
        params={
            "event": "ui.ready",
            "target": {"scope": "application", "slot_id": slot, "package_id": "", "instance_key": ""},
            "payload": {},
        },
    ))

    assert response.ok is True
    assert response.payload == {
        "event": "ui.ready",
        "accepted": False,
        "status": "no_contribution",
        "code": "NO_CONTRIBUTION",
    }
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_slot_is_still_rejected(monkeypatch):
    runtime = SimpleNamespace(
        catalog=Mock(side_effect=AssertionError("unknown slots never reach the AgentServer catalog")),
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)

    response = await WebUIDispatchAdapter().handle(AgentRequest(
        request_id="unknown-slot", channel_id="web", req_method=ReqMethod.WEBUI_DISPATCH,
        params={
            "event": "ui.ready",
            "target": {"scope": "application", "slot_id": "application.unknown", "package_id": "", "instance_key": ""},
            "payload": {},
        },
    ))

    assert response.ok is False
    assert response.payload["code"] == "SCHEMA_ERROR"
