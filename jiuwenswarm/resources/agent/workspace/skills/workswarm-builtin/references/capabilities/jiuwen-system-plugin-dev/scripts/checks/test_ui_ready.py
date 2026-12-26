"""Check an AgentServer conversation view on ready or after one declared interaction."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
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
from jiuwenswarm.extensions_v2.webui.constants import FRAME_RENDER, FRAME_RENDER_ERROR, SESSION_SLOTS, WebUIEvent
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport


class RecordingPush:
    """Capture outbound frames at the transport boundary without a browser."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.errors: list[str] = []

    async def send_push(self, message: dict[str, Any]) -> bool:
        payload = message["payload"]
        if payload["event_type"] == FRAME_RENDER:
            self.frames.append(payload)
        elif payload["event_type"] == FRAME_RENDER_ERROR:
            target = payload["target"]
            self.errors.append(f"{target['slot_id']}/{target['instance_key']}: {payload['code']} {payload['message']}")
        return True


async def _dispatch(runtime: WebUIRuntime, push: RecordingPush, request: UiActionInput) -> None:
    receipt = await runtime.dispatch(request, user_id="tester")
    # A handler can acknowledge the event even when the host rejects its render.
    assert not push.errors, "\n".join(push.errors)
    assert receipt is not None and receipt.accepted, receipt


def _current_frames(
    runtime: WebUIRuntime, push: RecordingPush, slot: RenderTarget,
) -> Iterator[tuple[RenderTarget, dict[str, Any]]]:
    """Ignore stale, cleared and unrelated renders, even if the transport saw them."""
    for frame in push.frames:
        key = frame["target"]["instance_key"]
        target = RenderTarget(slot.session_id, slot.slot_id, slot.package_id, key)
        if frame["target"] != target.to_payload():
            continue
        active = runtime.registry.get(target)
        if active and active.root and active.revision == frame["revision"]:
            yield target, frame


def _controls(node: dict[str, Any], key: str = "0") -> Iterator[tuple[str, dict[str, Any]]]:
    if node.get("events"):
        yield key, node
    for index, child in enumerate(node.get("children", ())):
        yield from _controls(child, f"{key}.{index}")


def _action_request(
    frames: Iterator[tuple[RenderTarget, dict[str, Any]]],
    event: str,
    action_id: str,
    data: dict[str, Any],
) -> tuple[UiActionInput, str | None]:
    """Use the revision, node path and arguments actually sent to the client."""
    matches = []
    for target, frame in frames:
        for key, node in _controls(frame["root"]):
            if node["events"].get(event, {}).get("id") == action_id:
                matches.append((target, frame["revision"], key, node))
    assert len(matches) == 1, f"Expected one {event} action {action_id!r}, found {len(matches)}"
    target, revision, key, node = matches[0]
    payload = {
        "revision": revision,
        "node_key": key,
        "action_id": action_id,
        "args": node["events"][event].get("args", {}),
        "data": data,
    }
    return UiActionInput(event, target, payload), node["props"].get("openPanel")


async def _check_view(runtime: WebUIRuntime, push: RecordingPush, output: RenderTarget) -> None:
    """Mount the requested slots once and inspect the result of ready or one action."""
    action = os.environ.get("JIUWEN_SYSTEM_PLUGIN_UI_ACTION")
    source_slot, event, action_id, data = json.loads(action) if action else (output.slot_id, "", "", {})
    source = RenderTarget(output.session_id, source_slot, output.package_id)
    catalog = runtime.catalog().current()
    for slot in dict.fromkeys((source, output)):
        assert slot.slot_id in SESSION_SLOTS, f"Expected a conversation slot, got {slot.slot_id!r}"
        assert catalog.allows_target(slot.slot_id, slot.package_id), (slot, catalog.errors)
        await _dispatch(runtime, push, UiActionInput(WebUIEvent.READY.value, slot))

    instance_key = None
    if action:
        request, panel = _action_request(_current_frames(runtime, push, source), event, action_id, data)
        # Navigation may reveal an existing instance. Other actions must publish a result.
        if output.slot_id == "conversation.panel.right":
            instance_key = panel
        if not instance_key:
            push.frames.clear()
        await _dispatch(runtime, push, request)

    roots = {
        target.instance_key: frame["root"] for target, frame in _current_frames(runtime, push, output)
        if not instance_key or target.instance_key == instance_key
    }
    assert roots, f"No active render for {output.slot_id}, instance={instance_key!r}"
    assert len(roots) == 1, f"Ambiguous render for {output.slot_id}: multiple instances {sorted(roots)}"
    (root,) = roots.values()
    text = os.environ.get("JIUWEN_SYSTEM_PLUGIN_UI_TEXT")
    expected = "Text" if text else os.environ["JIUWEN_SYSTEM_PLUGIN_UI_ROOT"]
    assert root["component"] == expected
    if text:
        value = root["props"]["value"]
        assert (value["zh"] if isinstance(value, dict) else value) == text


@pytest.mark.asyncio
async def test_ui_ready(tmp_path: Path) -> None:
    """Install the delivery candidate and check the selected conversation view."""
    archive = Path(os.environ["JIUWEN_SYSTEM_PLUGIN_ZIP"])
    slot = os.environ["JIUWEN_SYSTEM_PLUGIN_UI_SLOT"]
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
        with bind_preferred_language_memo(user_id="tester", language="zh", preference_language="zh"):
            push.frames.clear()
            await _check_view(runtime, push, RenderTarget("ui-ready-session", slot, package_id))
    finally:
        await manager.shutdown()
