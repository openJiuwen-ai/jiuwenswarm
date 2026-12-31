# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read session properties from an installed command extension."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, SessionContext

from jiuwenswarm.common import paths, version
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError, register_session_query_events
from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops
from jiuwenswarm.runtime.session_lifecycle import (
    SessionDescriptor, SessionForegroundEvent, SessionKind, SessionLifecycleTarget,
)
from jiuwenswarm.server.runtime.commands.run_command_events import NativeCommandResult, dispatch_server_run_command
from jiuwenswarm.server.runtime.session import session_history, session_metadata
from jiuwenswarm.server.runtime.session.attach_notifications import ExtensionSessionAttachParticipant
from jiuwenswarm.server.runtime.session.query_metadata import read_session_metadata_view
from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost


@pytest.fixture
def saved(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    for module in (paths, session_history, session_metadata):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: root)
    path = root / "session-a" / "metadata.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "session_id": "session-a", "title": "Review", "tags": ["review"], "user_id": "owner",
        "channel_id": "web", "delivery_context": {"target": "private"}, "channel_metadata": {"query": "private"},
        "permission_selection": {"profile": "private"}, "model_selection": {"id": "private"},
    }), encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_update_metadata_merges_only_shared_extension_fields(saved):
    bus = assembly._AgentServerEventBus()
    register_session_query_events(bus)
    register_session_ops(bus, invocation_guard=lambda ops: True)
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    ops = builder.build(session_context=SessionContext("session-a"))
    original = json.loads(saved.read_text(encoding="utf-8"))
    await ops.session.update_metadata({})
    assert json.loads(saved.read_text(encoding="utf-8")) == original
    before = await ops.session.metadata()
    assert "extension_data" not in before

    await ops.session.update_metadata({
        "title": {"label": "Review"}, "review": {"step": 1, "old": True}, "note": "draft",
    })
    stale = json.loads(saved.read_text(encoding="utf-8"))
    await ops.session.update_metadata({"review": {"step": 2}, "note": None})
    expected = {"title": {"label": "Review"}, "review": {"step": 2}, "note": None}
    assert json.loads(saved.read_text(encoding="utf-8")) == {**original, "extension_data": expected}
    session_metadata._write_metadata_sync("session-a", stale)
    assert json.loads(saved.read_text(encoding="utf-8"))["extension_data"] == expected
    result = await ops.session.metadata()
    assert result == {**before, "extension_data": expected}
    result["extension_data"]["review"]["step"] = 99
    assert (await ops.session.metadata())["extension_data"] == expected


@pytest.mark.parametrize("extra", [{}, {"extension_data": {}}], ids=["absent", "empty"])
def test_metadata_uses_bound_session_and_returns_public_copy(saved, extra):
    original = json.loads(saved.read_text(encoding="utf-8"))
    saved.write_text(json.dumps({**original, **extra}), encoding="utf-8")
    before = saved.read_bytes()
    context = SessionContext("session-a")
    value = read_session_metadata_view(context)
    assert value == {
        "session_id": "session-a", "title": "Review", "type": "chat", "mode": "unknown", "work_mode": "work",
        "project_id": "", "channel_id": "web", "project_dir": "", "model": "", "model_mode": None,
        "moa_enabled": False, "team_name": "", "team_template_id": "", "round_id": 0, "status": "",
        "persist_session": False, "cron_id": "", "created_at": 0, "last_message_at": 0,
        "last_user_message_at": None, "message_count": 0, "pinned": False, "pin_order": 0, "tags": ["review"],
    }
    value["tags"].clear()
    assert read_session_metadata_view(context)["tags"] == ["review"]
    assert saved.read_bytes() == before
    with pytest.raises(SessionQueryError, match="METADATA_ACCESS_DENIED"):
        read_session_metadata_view(SessionContext("session-a", metadata={"user_id": "other"}))


async def _properties(bus, sid):
    execute = AsyncMock(return_value=NativeCommandResult(None))
    result = await dispatch_server_run_command(
        bus, SessionContext(sid), command="session_metadata", args="", origin=CommandOrigin("composer"),
        execute=execute, record_context=AsyncMock(),
    )
    execute.assert_not_awaited()
    return json.loads(result.output.text)


@pytest.fixture
async def installed(tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.yaml")
    participant = ExtensionSessionAttachParticipant()
    server = SimpleNamespace(_session_association_participant=participant)
    server.session_surfaces = lambda sid: WorkerExecutionHost.session_surfaces(server, sid)
    host = await assembly.install_extensions(server)
    try:
        source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_metadata"
        archive = tmp_path / "session-metadata.zip"
        with ZipFile(archive, "w") as package:
            for path in source.iterdir():
                if path.is_file():
                    package.write(path, path.name)
        assert (await host.manager.install([archive]))[0].status == "SUCCESS"
        yield host.bus, participant.associations
    finally:
        await assembly.shutdown_extensions()


@pytest.mark.asyncio
async def test_installed_plugin_reads_session_properties_across_views(saved, installed):
    bus, associations = installed
    stored = {
        "channel_id": "web", "project_dir": "/projects/orders", "model": "saved-model", "model_mode": "manual",
        "moa_enabled": True, "team_name": "orders", "team_template_id": "review", "round_id": 7,
        "status": "idle", "persist_session": True, "cron_id": "daily",
        "extension_data": {"review_stage": "pending"},
    }
    saved.write_text(json.dumps({**json.loads(saved.read_text(encoding="utf-8")), **stored}), encoding="utf-8")
    descriptor = SessionDescriptor(session_id="session-a", channel_id="web", mode="agent.work.normal",
                                   work_mode="work")
    target = SessionLifecycleTarget(descriptor, SessionKind.AGENT)
    for view, surface in (("one", "desktop"), ("two", "desktop"), ("cli", "terminal")):
        associations.commit(
            SessionForegroundEvent(target, view, True), SessionContext("session-a"), surface=surface,
        )
    value = await _properties(bus, "session-a")
    assert value["session_id"] == value["metadata"]["session_id"] == "session-a"
    assert value["metadata"]["tags"] == ["review"]
    assert {key: value["metadata"][key] for key in stored} == stored
    assert value["surfaces"] == ["terminal", "desktop"]
    assert value["version"]["version"] == version.get_runtime_version()
    assert value["version"]["base"] == version.VERSION
    associations.forget_view("web", "cli")
    assert (await _properties(bus, "session-a"))["surfaces"] == ["desktop"]
    other = await _properties(bus, "session-b")
    assert other["session_id"] == "session-b" and other["metadata"] is None and other["surfaces"] == []


@pytest.mark.asyncio
async def test_metadata_command_handles_denial_without_fallback(saved, installed):
    bus, _ = installed

    async def deny(event, ops, next_handler):
        return {"deny": "private policy reason"}

    bus.register_event_handler("session.metadata", deny, {})
    assert await _properties(bus, "session-a") == {"error": "DENIED"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", [{"tags": None}, {"extension_data": {"n": float("nan")}}], ids=["tags", "extension-data"],
)
async def test_metadata_command_handles_invalid_fields_without_fallback(saved, installed, invalid):
    bus, _ = installed
    saved.write_text(json.dumps({"session_id": "session-a", **invalid}), encoding="utf-8")
    assert await _properties(bus, "session-a") == {"error": "METADATA_UNAVAILABLE"}
