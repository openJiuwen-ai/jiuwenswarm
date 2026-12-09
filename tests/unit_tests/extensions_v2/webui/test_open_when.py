# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for conversation.panel.right ``open_when`` stage trigger contract."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus
from openjiuwen.core.extension.data import JsonState, StateAddress, StateDependencies

from jiuwenswarm.extensions_v2.webui.core_handlers.render_core import build_render_core_handler
from jiuwenswarm.extensions_v2.webui.models import (
    RenderMode,
    RenderNode,
    RenderStatus,
    RenderTarget,
    UiRenderInput,
)
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.schema import validate_request

RIGHT_TARGET = RenderTarget("sess-1", "conversation.panel.right", "pkg.files", "tree")
PANEL_ROOT = RenderNode("Panel", {"title": "Workspace Files"}, children=(RenderNode("Text", {"value": "root"}),))
IFRAME_ROOT = RenderNode("Iframe", {"title": "Browser Preview", "src": "https://example.com"})


@pytest.mark.parametrize(
    "open_when",
    [
        ("file",),
        ["tool.call:*"],
        ("tool.call:browser_*", "subagent:browser_agent"),
        ["  tool.done:write_file  ", "tool.done:mcp__fs__edit_file", "mode:team"],
    ],
)
def test_valid_open_when_tokens_are_accepted_on_right_panel(open_when) -> None:
    assert validate_request(UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=open_when)).ok
    assert validate_request(UiRenderInput(RIGHT_TARGET, IFRAME_ROOT, open_when=open_when)).ok


@pytest.mark.parametrize(
    "request_factory",
    [
        lambda: UiRenderInput(
            RenderTarget("sess-1", "conversation.input.above", "pkg.files", "bar"),
            RenderNode("Text", {"value": "inline"}),
            open_when=("file",),
        ),
        lambda: UiRenderInput(
            RenderTarget("", "application.menu.main", "pkg.files", "main", connection_id="sock-1"),
            IFRAME_ROOT,
            open_when=("file",),
        ),
        lambda: UiRenderInput(
            RenderTarget("sess-1", "conversation.panel.right", "", "tree"),
            PANEL_ROOT,
            open_when=("file",),
        ),
        lambda: UiRenderInput(RIGHT_TARGET, mode=RenderMode.CLEAR, open_when=("file",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=()),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=tuple(f"mode:m{i}" for i in range(17))),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when="file"),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=(123,)),  # type: ignore[arg-type]
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("   ",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("unknown:write_file",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("file:extra",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("tool.call:",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("tool.done:mid*wild",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("mode:bad*mode",)),
        lambda: UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=(f"tool.done:{'a' * 130}",)),
    ],
)
def test_invalid_open_when_declarations_are_rejected(request_factory) -> None:
    report = validate_request(request_factory())
    assert not report.ok
    assert report.code == "SCHEMA_ERROR"


@pytest.mark.asyncio
async def test_open_when_is_snapshotted_trimmed_and_rolled_back() -> None:
    registry = ActiveRenderRegistry()
    transport = SimpleNamespace(
        send_frame=AsyncMock(return_value=True),
        send_clear=AsyncMock(return_value=True),
        send_error=AsyncMock(return_value=True),
    )
    handler = build_render_core_handler(transport, registry)

    mutable_tokens = ["  tool.done:write_file  ", "file"]
    request = UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=mutable_tokens)
    result = await handler(Event("ui.render", request), None, AsyncMock())
    assert result.status == RenderStatus.DELIVERED

    first_frame = transport.send_frame.call_args.args[0]
    assert first_frame.to_payload()["open_when"] == ["tool.done:write_file", "file"]
    mutable_tokens[0] = "mode:team"
    assert registry.get(RIGHT_TARGET).open_when == ("tool.done:write_file", "file")

    transport.send_frame.return_value = False
    failed = await handler(
        Event("ui.render", replace(request, open_when=("mode:team",))),
        None,
        AsyncMock(),
    )
    assert failed.status == RenderStatus.DELIVERY_FAILED
    assert registry.get(RIGHT_TARGET).open_when == ("tool.done:write_file", "file")

    transport.send_frame.return_value = True
    plain = await handler(Event("ui.render", UiRenderInput(RIGHT_TARGET, PANEL_ROOT)), None, AsyncMock())
    assert plain.status == RenderStatus.DELIVERED
    assert "open_when" not in transport.send_frame.call_args.args[0].to_payload()
    assert registry.get(RIGHT_TARGET).open_when is None


@pytest.mark.asyncio
async def test_state_refresh_retains_open_when_declaration(tmp_path) -> None:
    import asyncio
    from openjiuwen.core.events import SessionContext
    from jiuwenswarm.extensions_v2.management import ExtensionManager
    from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
    from tests.unit_tests.extensions_v2.management.support import write_package

    extension_source = '''\
from dataclasses import replace
from openjiuwen.core.events import Event
from openjiuwen.core.extension.data import StateRef
from jiuwenswarm.extensions_v2.webui.models import RenderNode

PACKAGE_ID = "pkg.files"

class Extension:
    def register(self, registrar):
        registrar.register_event_handler("ui.render", self.render, {"target.package_id": PACKAGE_ID})
        registrar.register_event_handler("test.bump", self.bump, {})

    async def render(self, event, ops, next_handler):
        ref = StateRef(PACKAGE_ID, "count")
        snapshot = await ops.state.get(ref)
        count = snapshot.value if snapshot.exists else 0
        panel = RenderNode("Panel", {"title": f"Files ({count})"}, children=(RenderNode("Text", {"value": str(count)}),))
        return await next_handler(Event(event.event_type, replace(event.event_input, root=panel)))

    async def bump(self, event, ops, next_handler):
        await ops.state.set(StateRef(PACKAGE_ID, "count"), event.event_input["count"])
        return await next_handler(event)

def create_extension():
    return Extension()
'''
    bus = ExtensionEventBus()
    bus.register_event_type("test.bump", lambda event_input, pattern: not pattern, AsyncMock(return_value=True))
    frames = []
    transport = SimpleNamespace(
        send_frame=AsyncMock(side_effect=lambda frame: frames.append(frame) or True),
        send_clear=AsyncMock(return_value=True),
        send_error=AsyncMock(return_value=True),
    )
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml", state_dir=tmp_path / "state")
    runtime = WebUIRuntime(bus=bus, transport=transport, catalog=WebUICatalogService(manager.active_packages))  # type: ignore[arg-type]
    manager.set_inactive_callback(runtime.drop_package)
    await manager.init(bus, host_event_types=runtime.register_event_types, host_handlers=runtime.register_handlers)
    assert manager.state_store is not None and manager.state_dependencies is not None
    runtime.bind_state(manager.state_store, manager.state_dependencies)

    pkg = write_package(
        tmp_path / "source",
        package_id="pkg.files",
        module_source=extension_source,
    )
    assert (await manager.install([pkg]))[0].status == "SUCCESS"
    try:
        context = SessionContext("sess-1")
        output = await runtime.render(
            UiRenderInput(RIGHT_TARGET, PANEL_ROOT, open_when=("tool.done:write_file", "file")),
            context,
        )
        assert output is not None and output.status == RenderStatus.DELIVERED
        assert frames[-1].to_payload()["open_when"] == ["tool.done:write_file", "file"]

        await bus.trigger(Event("test.bump", {"count": 2}), context)
        for _ in range(100):
            if len(frames) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(frames) == 2
        assert frames[-1].root.props["title"] == "Files (2)"
        assert frames[-1].to_payload()["open_when"] == ["tool.done:write_file", "file"]
    finally:
        await runtime.shutdown()
        await manager.shutdown()
