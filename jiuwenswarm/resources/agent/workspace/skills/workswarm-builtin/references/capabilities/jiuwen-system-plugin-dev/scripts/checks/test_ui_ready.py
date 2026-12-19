"""Check the first plain Text response to a conversation slot's ui.ready event."""

from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import ExtensionEventBus

from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.extensions_v2 import bootstrap
from jiuwenswarm.extensions_v2.management import ExtensionManager
from jiuwenswarm.extensions_v2.webui.constants import FRAME_RENDER, SESSION_SLOTS, WebUIEvent
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport


class RecordingPush:
    """Capture outbound frames at the transport boundary without a browser."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_push(self, message: dict[str, Any]) -> bool:
        if message["payload"]["event_type"] == FRAME_RENDER:
            self.frames.append(message["payload"])
        return True


@pytest.mark.asyncio
async def test_ui_ready(tmp_path: Path) -> None:
    """Install the delivery candidate, trigger ready and inspect the first render."""
    archive = Path(os.environ["JIUWEN_SYSTEM_PLUGIN_ZIP"])
    slot = os.environ["JIUWEN_SYSTEM_PLUGIN_UI_SLOT"]
    expected = os.environ["JIUWEN_SYSTEM_PLUGIN_UI_TEXT"]
    assert slot in SESSION_SLOTS, f"Expected an AgentServer conversation slot, got {slot!r}"
    with ZipFile(archive) as package:
        manifest = json.loads(package.read("manifest.json"))
    assert manifest["package"].get("domain") == "agentserver", "This check only runs standalone AgentServer plugins"
    package_id = manifest["package"]["id"]

    bus = ExtensionEventBus()
    manager = ExtensionManager(
        tmp_path / "install",
        report_path=tmp_path / "report.yaml",
        store_dir=tmp_path / "store",
        state_dir=tmp_path / "state",
    )
    push = RecordingPush()
    runtime = WebUIRuntime(
        bus=bus,
        transport=RenderTransport(push=push),
        catalog=WebUICatalogService(manager.active_packages),
    )
    manager.set_inactive_callback(runtime.drop_package)
    try:
        await manager.init(
            bus,
            host_version=get_runtime_version(),
            # Mixed plugins may subscribe to business events even for a UI-only check.
            host_event_types=partial(bootstrap.register_event_types, webui=runtime),
            host_handlers=runtime.register_handlers,
        )
        reports = await manager.install([archive])
        assert len(reports) == 1 and reports[0].status == "SUCCESS", reports
        catalog = runtime.catalog().current()
        assert catalog.allows_target(slot, package_id), (package_id, slot, catalog.errors)

        session = "ui-ready-session"
        request = UiActionInput(WebUIEvent.READY.value, RenderTarget(session, slot, package_id))
        push.frames.clear()
        with bind_preferred_language_memo(user_id="tester", language="zh", preference_language="zh"):
            receipt = await runtime.dispatch(request, user_id="tester")
        assert receipt is not None and receipt.accepted, receipt
        assert push.frames, "ui.ready produced no webui.render"
        first = push.frames[0]
        target = first["target"]
        assert target["package_id"] == package_id
        assert target["session_id"] == session
        assert target["slot_id"] == slot
        assert first["root"]["component"] == "Text"
        assert first["root"]["props"]["value"] == expected
    finally:
        await manager.shutdown()
