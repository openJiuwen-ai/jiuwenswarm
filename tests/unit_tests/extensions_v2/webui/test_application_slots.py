"""Application slots are addressed by the web socket, not by a chat id."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openjiuwen.core.events import SessionContext

import jiuwenswarm.extensions_v2.assembly as assembly
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui import constants
from jiuwenswarm.extensions_v2.webui.constants import (
    CODE_CHANNEL_UNSUPPORTED,
    CODE_CONNECTION_REQUIRED,
    CODE_SCHEMA_ERROR,
    SlotScope,
    SlotSpec,
)
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderStatus, RenderTarget, UiRenderInput
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.schema import validate_target
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport

_EXTENSION = """
from jiuwenswarm.extensions_v2.webui.constants import WebUIEvent
from jiuwenswarm.extensions_v2.webui.models import (
    RenderNode,
    RenderTarget,
    UiActionOutput,
    UiRenderInput,
)


class AppHome:
    def register(self, registrar):
        registrar.register_event_handler(
            WebUIEvent.READY.value,
            self.on_ready,
            {"target.slot_id": "application.test"},
            "user",
        )

    async def on_ready(self, event, ops, next_handler):
        del next_handler
        request = event.event_input
        target = RenderTarget(
            session_id="",
            slot_id=request.target.slot_id,
            package_id="demo.app-home",
            instance_key="home",
        )
        await ops.ui.render(
            UiRenderInput(target=target, root=RenderNode("Text", {"value": "home"}))
        )
        return UiActionOutput(accepted=True, status="rendered")


def create_extension():
    return AppHome()
"""

_MANIFEST = json.dumps({
    "package_type": "extension",
    "schemaVersion": 1,
    "package": {"id": "demo.app-home", "version": "1.0.0", "domain": "agentserver", "displayName": "App Home"},
    "extensions": [{"id": "app-home", "runtime": "backend", "module": "demo_app/extension.py"}],
    "ui": {
        "apiVersion": 1,
        "items": [{
            "type": "web.slot.contribution",
            "id": "home",
            "slot": "application.test",
            "order": 1,
            "renderer": {"kind": "webui-tree"},
        }],
    },
})


class _Push:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_push(self, message: dict) -> bool:
        self.messages.append(message)
        return True


def _write_package(root: Path) -> None:
    package = root / "demo_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "extension.py").write_text(_EXTENSION, encoding="utf-8")
    (root / "manifest.json").write_text(_MANIFEST, encoding="utf-8")


_TEST_SLOT = "application.test"


@pytest.fixture(autouse=True)
def _allow_test_application_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """生产白名单不含应用级槽位；测试临时登记一行。"""

    specs = dict(constants.SLOT_SPECS)
    specs[_TEST_SLOT] = SlotSpec("list", SlotScope.APPLICATION)
    monkeypatch.setattr(constants, "SLOT_SPECS", specs)


def _request(
    channel_id: str, ws_id: str, slot_id: str = _TEST_SLOT, *, session_id: str | None = "web_abc",
) -> AgentRequest:
    metadata = {"ws_id": ws_id} if ws_id else None
    return AgentRequest(
        request_id="ready-1",
        channel_id=channel_id,
        session_id=session_id,
        req_method=ReqMethod.WEBUI_DISPATCH,
        metadata=metadata,
        params={
            "event": "ui.ready",
            "target": {
                "scope": "application",
                "slot_id": slot_id,
                "package_id": "",
                "instance_key": "",
            },
            "payload": {},
        },
    )


@pytest.mark.parametrize("slot_id", ["conversation.panel.right", "conversation.input.model.before"])
def test_session_slot_still_requires_a_chat_id(slot_id: str) -> None:
    report = validate_target(RenderTarget("", slot_id))
    assert report.ok is False
    assert report.code == CODE_SCHEMA_ERROR
    ok_target = RenderTarget("chat-a", slot_id, "pkg.demo", "main")
    assert ok_target.resolved_scope == "session"
    assert validate_target(ok_target).ok


@pytest.mark.parametrize(
    "slot_id",
    [
        "application.menu",
        "application.menu.main",
        "task.function",
        "task.function.main",
        "conversation.input.mode.menu",
        "task.mode.menu",
        "task.mode.main",
    ],
)
def test_navigation_slots_require_a_connection_instead_of_a_chat(slot_id: str) -> None:
    target = RenderTarget("", slot_id, "webui.workbench-v2", "task-inspector", connection_id="socket-a")
    assert target.resolved_scope == "application"
    assert validate_target(target).ok
    assert "session_id" not in target.to_payload()
    assert validate_target(RenderTarget("", slot_id)).code == CODE_CONNECTION_REQUIRED
    assert validate_target(RenderTarget("chat-a", slot_id, connection_id="socket-a")).code == CODE_SCHEMA_ERROR
    assert validate_target(RenderTarget("chat-a", slot_id, scope="session")).code == CODE_SCHEMA_ERROR


@pytest.mark.asyncio
async def test_application_menu_compatibility_and_session_scope_rejection() -> None:
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from jiuwenswarm.extensions_v2.webui.models import UiActionInput
    from jiuwenswarm.extensions_v2.webui.schema import apply_slot_scope

    # apply_slot_scope drops a legacy session_id when scope is omitted, while explicit scope="session" fails.
    normalized, report = apply_slot_scope(
        RenderTarget("legacy-chat", "application.menu", "probe.slot-app-menu", "menu"),
        "sock-1",
    )
    assert report.ok is True
    assert normalized.resolved_scope == "application"
    assert normalized.session_id == ""
    assert normalized.connection_id == "sock-1"

    rejected, bad_report = apply_slot_scope(
        RenderTarget("legacy-chat", "application.menu", "probe.slot-app-menu", "menu", scope="session"),
        "sock-1",
    )
    assert bad_report.ok is False
    assert bad_report.code == CODE_SCHEMA_ERROR
    assert rejected.scope == "session"

    bus = ExtensionEventBus()
    push = _Push()
    runtime = WebUIRuntime(bus=bus, transport=RenderTransport(push=push))
    runtime.register_events()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    observed_contexts: list[object] = []

    async def on_menu_ready(event, ops, next_handler):
        observed_contexts.append(ops.session_context)
        await ops.ui.render(
            UiRenderInput(
                target=RenderTarget("", "application.menu", "probe.slot-app-menu", "menu"),
                root=RenderNode(
                    "MenuItem",
                    {
                        "title": {"zh": "菜单探针", "en": "Menu Probe"},
                        "icon": "git-branch",
                        "order": 150,
                        "extra": {"badge": 2},
                    },
                    events={"ui.click": {"id": "menu.open"}},
                ),
            )
        )
        return await next_handler(event)

    bus.register_event_handler("ui.ready", on_menu_ready, {"target.slot_id": "application.menu"})
    receipt = await runtime.dispatch(
        UiActionInput(
            "ui.ready",
            RenderTarget("", "application.menu", scope="application", connection_id="sock-1"),
        ),
        user_id="user-1",
    )
    assert receipt is not None and receipt.accepted is True
    assert observed_contexts == [None]
    assert push.messages[-1]["metadata"] == {"ws_id": "sock-1"}
    assert "session_id" not in push.messages[-1]


def test_application_menu_enforces_strict_menu_item_contract() -> None:
    from jiuwenswarm.extensions_v2.webui.schema import validate_request

    target = RenderTarget("", "application.menu", "pkg.review", "review", connection_id="sock-1")
    valid = UiRenderInput(
        target=target,
        root=RenderNode(
            "MenuItem",
            {
                "title": {"zh": "代码评审", "en": "Review"},
                "icon": "git-branch",
                "order": -10000,
                "disabled": False,
                "opensMainPage": True,
                "menuPolicy": {
                    "enableOverflow": False,
                    "maxVisible": 1,
                    "priority": 100,
                    "orderOverrides": [
                        {"builtin": "settings", "order": 125},
                        {"builtin": "chat", "order": 500},
                    ],
                },
                "extra": {"meta": {"tags": ["a", "b"], "count": 3, "ok": True, "empty": None}},
            },
            events={"ui.click": {"id": "review.open"}},
        ),
    )
    assert validate_request(valid).ok is True

    valid_upper = UiRenderInput(
        target=target,
        root=RenderNode(
            "MenuItem",
            {
                "title": "Review",
                "icon": "code",
                "order": 10000,
                "menuPolicy": {"enableOverflow": True, "maxVisible": 20},
            },
        ),
    )
    assert validate_request(valid_upper).ok is True

    valid_policy_only = UiRenderInput(
        target=target,
        root=RenderNode(
            "MenuItem",
            {
                "appModes": ["team"],
                "visible": False,
                "menuPolicy": {
                    "visibilityOverrides": [{"builtin": "memory", "visible": False}],
                },
            },
        ),
    )
    assert validate_request(valid_policy_only).ok is True

    valid_independent_dedup = UiRenderInput(
        target=target,
        root=RenderNode(
            "MenuItem",
            {
                "appModes": ["personal", "team"],
                "visible": False,
                "title": "Hidden With Valid Meta",
                "icon": "code",
                "menuPolicy": {
                    "orderOverrides": [{"builtin": "memory", "order": 100}],
                    "visibilityOverrides": [{"builtin": "memory", "visible": True}],
                },
            },
        ),
    )
    assert validate_request(valid_independent_dedup).ok is True

    for policy in (
        {"enableOverflow": False},
        {"maxVisible": 4},
        {"orderOverrides": [{"builtin": "chat", "order": 200}]},
    ):
        assert validate_request(
            UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False, "menuPolicy": policy}))
        ).ok is True

    invalid_cases = [
        # Old Button root rejected on application.menu
        UiRenderInput(target=target, root=RenderNode("Button", {"value": "菜单探针"})),
        # MenuItem rejected on other slots
        UiRenderInput(
            target=RenderTarget("", "task.function", "pkg.review", "review", connection_id="sock-1"),
            root=RenderNode("MenuItem", {"title": "Review", "icon": "code"}),
        ),
        UiRenderInput(
            target=RenderTarget("chat-1", "conversation.input.above", "pkg.review", "review"),
            root=RenderNode("MenuItem", {"title": "Review", "icon": "code"}),
        ),
        # MenuItem rejected as a child node
        UiRenderInput(
            target=RenderTarget("", "task.function", "pkg.review", "review", connection_id="sock-1"),
            root=RenderNode("Box", children=[RenderNode("MenuItem", {"title": "Review", "icon": "code"})]),
        ),
        # Out-of-range / non-integer / boolean order
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "order": 10001})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "order": -10001})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "order": 1.5})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "order": True})),
        # Unknown icon
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "not-in-whitelist"})),
        # Children forbidden
        UiRenderInput(
            target=target,
            root=RenderNode(
                "MenuItem",
                {"title": "Review", "icon": "code"},
                children=[RenderNode("Text", {"value": "child"})],
            ),
        ),
        # Blank and over-limit titles
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": {"zh": "   ", "en": "Review"}, "icon": "code"})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "x" * 201, "icon": "code"})),
        # Visible items still require title and icon
        UiRenderInput(target=target, root=RenderNode("MenuItem", {})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review"})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"icon": "code"})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": True, "title": "Review"})),
        # Invalid appModes and visible types
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "appModes": []})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "appModes": ["team", "team"]})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "appModes": ["enterprise"]})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "appModes": "team"})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "visible": "false"})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "visible": 0})),
        # Policy-only items require at least one effective menuPolicy field
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False, "menuPolicy": {}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False, "menuPolicy": {"priority": 10}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False, "menuPolicy": {"orderOverrides": []}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"visible": False, "menuPolicy": {"visibilityOverrides": []}})),
        # Explicitly provided invalid title/icon on visible: false must still be rejected
        UiRenderInput(
            target=target,
            root=RenderNode(
                "MenuItem",
                {
                    "visible": False,
                    "title": "   ",
                    "menuPolicy": {"visibilityOverrides": [{"builtin": "memory", "visible": False}]},
                },
            ),
        ),
        UiRenderInput(
            target=target,
            root=RenderNode(
                "MenuItem",
                {
                    "visible": False,
                    "title": "x" * 201,
                    "menuPolicy": {"visibilityOverrides": [{"builtin": "memory", "visible": False}]},
                },
            ),
        ),
        UiRenderInput(
            target=target,
            root=RenderNode(
                "MenuItem",
                {
                    "visible": False,
                    "icon": "not-in-whitelist",
                    "menuPolicy": {"visibilityOverrides": [{"builtin": "memory", "visible": False}]},
                },
            ),
        ),
        # Non-string key in extra
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "extra": {1: "a"}})),  # type: ignore[dict-item]
        # Old flat policy fields rejected on MenuItem.props
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "enableOverflow": True})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "maxVisible": 5})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "priority": 10})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "orderOverrides": {"chat": 100}})),
        # Invalid menuPolicy fields
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"enableOverflow": "false"}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"maxVisible": 0}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"maxVisible": 21}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"maxVisible": 1.5}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"maxVisible": True}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"priority": 10001}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"priority": -10001}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"priority": 1.5}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"priority": True}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "chat", "order": 10001}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "", "order": 100}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": " chat ", "order": 100}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "chat ", "order": 100}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "__proto__", "order": 100}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "chat", "order": 1.5}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "chat", "order": 100}, {"builtin": "chat", "order": 200}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": [{"builtin": "chat"}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"orderOverrides": {"chat": 100}}})),
        # Invalid visibilityOverrides
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": "", "visible": False}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": " memory ", "visible": False}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": "prototype", "visible": False}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": "memory", "visible": "false"}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": "memory"}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"visible": False}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": [{"builtin": "memory", "visible": False}, {"builtin": "memory", "visible": True}]}})),
        UiRenderInput(target=target, root=RenderNode("MenuItem", {"title": "Review", "icon": "code", "menuPolicy": {"visibilityOverrides": {"memory": False}}})),
    ]
    for case in invalid_cases:
        report = validate_request(case)
        assert report.ok is False, f"expected rejection for {case.target.slot_id} / {case.root}"
        assert report.code == CODE_SCHEMA_ERROR


def test_application_slot_rejects_a_chat_id_and_a_missing_connection() -> None:
    missing = validate_target(RenderTarget("", "application.test", scope="application"))
    assert missing.ok is False
    assert missing.code == CODE_CONNECTION_REQUIRED
    with_chat = validate_target(
        RenderTarget("web_abc", "application.test", scope="application", connection_id="sock-1")
    )
    assert with_chat.ok is False
    assert "session_id" in with_chat.message


def test_application_frame_omits_the_chat_id_and_names_the_socket() -> None:
    target = RenderTarget(
        "",
        "application.test",
        "demo.app-home",
        "home",
        scope="application",
        connection_id="sock-1",
    )
    assert "session_id" not in target.to_payload()
    assert target.to_payload()["scope"] == "application"
    assert target.key != RenderTarget(
        "",
        "application.test",
        "demo.app-home",
        "home",
        scope="application",
        connection_id="sock-2",
    ).key


@pytest.mark.asyncio
async def test_capacity_is_per_connection_for_application_slots() -> None:
    registry = ActiveRenderRegistry(max_instances_per_session=1)
    first = RenderTarget("", "application.test", "pkg.a", "home", scope="application", connection_id="sock-1")
    other = RenderTarget("", "application.test", "pkg.b", "home", scope="application", connection_id="sock-2")
    second = RenderTarget("", "application.test", "pkg.b", "home", scope="application", connection_id="sock-1")

    async with registry.claim(first):
        pass
    async with registry.claim(other) as claim:
        assert claim.evicted == ()
    async with registry.claim(second) as claim:
        assert [item.target.package_id for item in claim.evicted] == ["pkg.a"]


@pytest.mark.asyncio
async def test_render_uses_the_caller_connection_and_rejects_a_mismatch(tmp_path: Path) -> None:
    from jiuwenswarm.extensions_v2.event_types.context_usage import register_context_usage_events
    from jiuwenswarm.extensions_v2.management import ExtensionManager
    from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
    from openjiuwen.core.events import ExtensionEventBus

    class FakeTransport:
        def __init__(self) -> None:
            self.errors: list[tuple] = []

        async def send_frame(self, frame) -> bool:
            return True

        async def send_clear(self, frame) -> bool:
            return True

        async def send_error(self, target, code, message="", *, revision=0) -> bool:
            self.errors.append((target.connection_id, code))
            return True

    bus = ExtensionEventBus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    transport = FakeTransport()
    runtime = WebUIRuntime(
        bus=bus,
        transport=transport,
        catalog=WebUICatalogService(manager.active_packages),
    )

    def host_event_types(event_bus: ExtensionEventBus) -> None:
        runtime.register_event_types(event_bus)
        register_context_usage_events(event_bus)

    await manager.init(bus, host_event_types=host_event_types, host_handlers=runtime.register_handlers)
    target = RenderTarget("", "application.test", "pkg", "home", connection_id="other")
    output = await runtime.render(
        UiRenderInput(target=target, root=RenderNode("Text", {"value": "x"})),
        SessionContext(session_id="sock-1", metadata={"ws_id": "sock-1"}),
    )
    assert output is not None and output.status is RenderStatus.REJECTED
    assert transport.errors == [("sock-1", CODE_SCHEMA_ERROR)]


@pytest.mark.asyncio
async def test_dispatch_renders_each_socket_and_refuses_other_channels(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.yaml")
    server = _Push()
    installed = await assembly.install_extensions(server)
    assert installed is not None
    try:
        package = tmp_path / "src"
        _write_package(package)
        reports = await installed.manager.install([package])
        assert reports[0].status == "SUCCESS"

        missing = await WebUIDispatchAdapter().handle(_request("web", ""))
        assert missing.ok is False
        assert missing.payload["code"] == CODE_CONNECTION_REQUIRED

        foreign = await WebUIDispatchAdapter().handle(_request("feishu", "sock-feishu"))
        assert foreign.ok is False
        assert foreign.payload["code"] == CODE_CHANNEL_UNSUPPORTED
        assert server.messages == []

        for socket_id in ("sock-1", "sock-2"):
            response = await WebUIDispatchAdapter().handle(_request("web", socket_id))
            assert response.ok is True
            assert response.payload["status"] == "rendered"
        assert [message["metadata"]["ws_id"] for message in server.messages] == ["sock-1", "sock-2"]
        assert "session_id" not in server.messages[0]
        assert server.messages[0]["channel_id"] == "web"
        assert server.messages[0]["payload"]["target"]["scope"] == "application"
        assert "session_id" not in server.messages[0]["payload"]["target"]
        assert installed.webui.registry.get(
            RenderTarget("", "application.test", "demo.app-home", "home", connection_id="sock-1")
        ) is not None
        assert installed.webui.registry.get(
            RenderTarget("", "application.test", "demo.app-home", "home", connection_id="sock-2")
        ) is not None
    finally:
        await assembly.shutdown_extensions()



@pytest.mark.asyncio
async def test_transport_addresses_an_application_frame_by_socket() -> None:
    from jiuwenswarm.extensions_v2.webui.models import RenderFrame, RenderMode

    push = _Push()
    transport = RenderTransport(push=push)
    target = RenderTarget(
        "",
        "application.test",
        "demo.app-home",
        "home",
        scope="application",
        connection_id="sock-1",
    )
    sent = await transport.send_frame(
        RenderFrame(
            target=target,
            revision=1,
            mode=RenderMode.REPLACE,
            root=RenderNode("Text", {"value": "home"}),
        )
    )
    assert sent is True
    message = push.messages[0]
    assert message["channel_id"] == "web"
    assert message["metadata"] == {"ws_id": "sock-1"}
    assert "session_id" not in message


@pytest.mark.asyncio
async def test_gateway_forwards_the_socket_id(monkeypatch) -> None:
    from agent_gateway.channel_manager.web import webui_handlers
    captured: dict = {}

    async def fake_proxy(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(webui_handlers, "proxy_unary_request", fake_proxy)

    class _Channel:
        channel_id = "web"

        def register_method(self, name, handler) -> None:
            del name
            self.handler = handler

    channel = _Channel()
    webui_handlers.register_webui_handlers(channel, lambda: object())
    socket = type("Socket", (), {"_jiuwen_ws_id": "sock-1"})()
    await channel.handler(socket, "req-1", {"event": "ui.ready", "target": {}}, None)
    assert captured["metadata"] == {"ws_id": "sock-1"}
    assert captured["session_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("slot_id, expected_status, forwarded", [
    ("application.presentation", "unhandled", False),
    ("application.menu", "no_contribution", True),
    ("conversation.input.mode.menu", "no_contribution", True),
])
async def test_application_ready_without_providers_routes_to_its_owner(
    slot_id: str, expected_status: str, forwarded: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
    from agent_gateway.channel_manager.web.webui_handlers import register_webui_handlers
    from agent_gateway.extensions_v2.config import GatewayExtensionConfig
    from agent_gateway.extensions_v2.runtime import GatewayRuntime
    from e2a.models import E2AEnvelope
    from openjiuwen.core.events import ExtensionEventBus

    from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
    from jiuwenswarm.common.schema.agent import AgentResponse

    server = WebUIRuntime(bus=ExtensionEventBus(), transport=RenderTransport(push=_Push()))
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: server)
    requests: list[AgentRequest] = []

    async def send_request(envelope: E2AEnvelope) -> AgentResponse:
        request = e2a_to_agent_request(envelope)
        requests.append(request)
        return await WebUIDispatchAdapter().handle(request)

    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    register_webui_handlers(channel, lambda: SimpleNamespace(send_request=send_request))
    config = GatewayExtensionConfig(
        install_dir=tmp_path / "packages", data_dir=tmp_path / "data",
        recovery_data_dir=tmp_path / "recovery", report_path=tmp_path / "report.yaml",
    )
    gateway = GatewayRuntime(channel=channel, config=config)
    monkeypatch.setattr("agent_gateway.extensions_v2.assembly.get_gateway_runtime", lambda: gateway)
    monkeypatch.setattr(channel, "ensure_extensions", AsyncMock())
    monkeypatch.setattr(channel, "send_response", AsyncMock())

    ws = SimpleNamespace(_jiuwen_ws_id="sock-1", closed=False)
    ready = _request("web", "sock-1", slot_id, session_id=None)
    frame = {"type": "req", "id": ready.request_id, "method": ready.req_method.value, "params": ready.params}
    await gateway.start()
    try:
        await channel._handle_raw_message(ws, json.dumps(frame), {})
        assert [request.params for request in requests] == ([ready.params] if forwarded else [])
        channel.send_response.assert_awaited_once()
        response = channel.send_response.await_args.kwargs
        assert response["ok"] is True
        assert response["payload"]["status"] == expected_status
        assert response["payload"]["accepted"] is False
    finally:
        await gateway.shutdown()


def test_chat_mode_menu_only_accepts_select_item_roots() -> None:
    from jiuwenswarm.extensions_v2.webui.schema import validate_request

    target = RenderTarget("", "conversation.input.mode.menu", "probe.options", "one", connection_id="sock-1")
    task = RenderTarget("", "task.mode.menu", "probe.options", "one", connection_id="sock-1")
    option = {"label": {"zh": "分析", "en": "Analyze"}, "value": 0, "order": 50, "icon": "database"}
    item = RenderNode("SelectItem", option)
    assert validate_request(UiRenderInput(target, item)).ok
    assert not validate_request(UiRenderInput(task, item)).ok
    assert not validate_request(UiRenderInput(target, RenderNode("ModeItem", {"title": "Mode"}))).ok
    for invalid in (
        RenderNode("SelectItem", {"label": "Missing value"}),
        RenderNode("SelectItem", {"label": " ", "value": "one"}),
        RenderNode("SelectItem", {**option, "order": "first"}),
        RenderNode("SelectItem", {**option, "openPage": True}),
        RenderNode("SelectItem", option, events={"ui.click": {"id": "pick"}}),
        RenderNode("SelectItem", option, children=(RenderNode("Text", {"value": "nested"}),)),
    ):
        assert not validate_request(UiRenderInput(target, invalid)).ok
    nested = RenderNode("Box", children=(item,))
    assert not validate_request(UiRenderInput(RenderTarget("s", "conversation.input.above"), nested)).ok


@pytest.mark.asyncio
async def test_chat_mode_menu_dispatches_the_selected_option_on_its_owning_connection() -> None:
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from jiuwenswarm.extensions_v2.webui.models import UiActionInput

    slot = "conversation.input.mode.menu"
    target = RenderTarget("", slot, "probe.options", "one", connection_id="sock-1")
    bus = ExtensionEventBus()
    push = _Push()
    runtime = WebUIRuntime(bus=bus, transport=RenderTransport(push=push))
    runtime.register_events()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    changes = []
    own = {"label": {"zh": "分析", "en": "Analyze"}, "value": 7, "order": 0}
    other = {"label": "Agent", "value": "agent", "order": 200}

    async def on_ready(event, ops, next_handler):
        await ops.ui.render(UiRenderInput(
            target=RenderTarget("", slot, target.package_id, target.instance_key),
            root=RenderNode("SelectItem", own, events={"ui.change": {"id": "pick"}}),
        ))
        return await next_handler(event)

    async def on_change(event, ops, next_handler):
        assert ops.session_context is None
        changes.append(event.event_input.payload["data"])
        return await next_handler(event)

    bus.register_event_handler("ui.ready", on_ready, {"target.slot_id": slot})
    bus.register_event_handler("ui.change", on_change, {"target.slot_id": slot})
    ready = UiActionInput("ui.ready", RenderTarget("", slot, connection_id="sock-1"))
    assert (await runtime.dispatch(ready, user_id="user-1")).accepted
    assert push.messages[-1]["metadata"] == {"ws_id": "sock-1"}
    valid = [{"value": option["value"], "option": option} for option in (own, other)]
    invalid = [{"checked": True}, {"value": "7", "option": own}, {"value": 7, "option": {**own, "args": {}}}]
    for data in valid + invalid:
        payload = {"revision": 1, "node_key": "0", "action_id": "pick", "args": {}, "data": data}
        result = await runtime.dispatch(UiActionInput("ui.change", target, payload), user_id="user-1")
        assert result.accepted == (data in valid)
    assert changes == valid


def test_task_mode_menu_and_main_root_validation() -> None:
    from jiuwenswarm.extensions_v2.webui.schema import validate_request

    menu_target = RenderTarget("", "task.mode.menu", "pkg.dataswarm", "data-mode", connection_id="sock-1")
    main_target = RenderTarget("", "task.mode.main", "pkg.dataswarm", "data-mode", connection_id="sock-1")
    other_target = RenderTarget("", "task.function", "pkg.dataswarm", "data-mode", connection_id="sock-1")

    ok_item = RenderNode(
        "ModeItem",
        {
            "title": {"zh": "数据分析", "en": "Data Analysis"},
            "description": {"zh": "连接数据源并分析", "en": "Connect and analyze data"},
            "icon": "database",
        },
        events={"ui.click": {"id": "mode.select"}},
    )
    assert validate_request(UiRenderInput(target=menu_target, root=ok_item)).ok is True
    assert validate_request(
        UiRenderInput(
            target=menu_target,
            root=RenderNode(
                "ModeItem",
                {"title": "Quick Analysis", "openPage": False},
                events={"ui.click": {"id": "mode.select"}},
            ),
        )
    ).ok is True
    assert validate_request(
        UiRenderInput(
            target=menu_target,
            root=RenderNode("ModeItem", {"title": "Quick Analysis", "openPage": "no"}),
        )
    ).ok is False
    assert validate_request(
        UiRenderInput(target=menu_target, root=RenderNode("Button", {"value": "数据分析"}))
    ).ok is False
    assert validate_request(UiRenderInput(target=other_target, root=ok_item)).ok is False
    assert validate_request(
        UiRenderInput(target=menu_target, root=RenderNode("ModeItem", {"title": "   "}))
    ).ok is False
    assert validate_request(
        UiRenderInput(target=menu_target, root=RenderNode("ModeItem", {"title": "OK", "description": ""}))
    ).ok is False
    assert validate_request(
        UiRenderInput(
            target=main_target,
            root=RenderNode("Box", {}, children=(RenderNode("Text", {"value": "Workbench"}),)),
        )
    ).ok is True
    assert validate_request(
        UiRenderInput(
            target=main_target,
            root=RenderNode("Iframe", {"title": "Workbench", "src": "/workbench"}),
        )
    ).ok is True
