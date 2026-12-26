# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session runtime release publishes the host-owned session.end event."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE, HandlerLevel

import jiuwenswarm.extensions_v2.assembly as extension_assembly
import jiuwenswarm.server.runtime.session.session_metadata as session_metadata
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_end import SESSION_END_EVENT, register_session_end_event


@pytest.mark.asyncio
async def test_session_end_notifies_packages_with_trusted_context(monkeypatch) -> None:
    seen = []

    async def observe(event, ops, next_handler):
        seen.append((event.event_input, ops.session_context))
        return await next_handler(event)

    bus = ExtensionEventBus()
    register_session_end_event(bus)
    bus.register_event_handler(SESSION_END_EVENT, observe, {}, HandlerLevel.USER)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    runtime = SimpleNamespace(
        active_packages=lambda: (),
        begin_calls=lambda package_ids: None,
        end_calls=lambda package_ids: None,
    )
    manager = SimpleNamespace(
        initialized=True,
        registry=SimpleNamespace(runtime=runtime),
    )
    monkeypatch.setattr(extension_assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(extension_assembly, "get_extension_manager", lambda: manager)
    monkeypatch.setattr(
        session_metadata,
        "get_session_metadata",
        lambda session_id, **_kwargs: {"project_dir": "C:/work/project"},
    )

    completed = await host_api.notify_session_end("session-end", reason="clear")

    assert completed is True
    assert len(seen) == 1
    event_input, context = seen[0]
    assert event_input.reason == "clear"
    assert event_input.sessionId == "session-end"
    assert event_input.resume.id == "session-end"
    assert context.session_id == "session-end"
    assert context.metadata["project_root"] == "C:/work/project"


@pytest.mark.asyncio
async def test_end_only_once_per_active_generation_and_shutdown(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import extension_runs as runs

    seen = []

    async def notify(session_id, *, reason, sessions_root, project_root):
        assert project_root == tmp_path
        seen.append((session_id, reason, sessions_root))

    monkeypatch.setattr(runs, "_runs", {})
    monkeypatch.setattr(runs, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(host_api, "notify_session_end", notify)
    await runs.end_run(runs.active_run("archive"), "clear")
    old = runs.begin_run("s", cwd=str(tmp_path), project_root=str(tmp_path))
    assert runs.begin_run("s", cwd=str(tmp_path), project_root=str(tmp_path)) is old
    await runs.end_run(old, "clear")
    runs.begin_run("s", cwd=str(tmp_path), project_root=str(tmp_path))
    await runs.end_run(old, "clear")
    await runs.close_runs()
    await runs.close_runs()
    assert seen == [("s", "clear", tmp_path), ("s", "other", tmp_path)]


@pytest.mark.asyncio
async def test_live_workspace_files_are_confined_and_retired(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import extension_runs as runs
    from jiuwenswarm.server.runtime.session.workspace_files import SessionWorkspaceFiles

    monkeypatch.setattr(runs, "_runs", {})
    monkeypatch.setattr(runs, "get_agent_sessions_dir", lambda: tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "hello.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    service = SessionWorkspaceFiles()
    generation = runs.begin_run("s", cwd=str(project), project_root=str(project))
    assert (await service.files("s", []))["treeData"][0]["title"] == "hello.txt"
    assert (await service.read_file("s", "hello.txt", "web"))["file"]["content"] == "hello"
    assert (await service.read_file("s", "../outside.txt", "web"))["status"] == "forbidden"
    assert (await service.read_file("other", "hello.txt", "web"))["status"] == "unavailable"
    await runs.end_run(generation, "clear")
    assert (await service.files("s", []))["status"] == "unavailable"
