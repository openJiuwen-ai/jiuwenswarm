# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for wiring WebUIRuntime.drop_session into session lifecycle paths."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import jiuwenswarm.extensions_v2.assembly as assembly
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderStatus, RenderTarget, UiRenderInput
from jiuwenswarm.runtime.session_lifecycle import (
    SessionDescriptor,
    SessionKind,
    SessionLifecycleTarget,
    SessionRunEndEvent,
    SessionRunEndReason,
)
from jiuwenswarm.server.runtime.session import (
    lifecycle as lc,
    project_store,
    session_archive,
    session_metadata as sm,
)
from jiuwenswarm.server.runtime.session.end_notifications import ExtensionSessionEndParticipant
from jiuwenswarm.server.runtime.session.session_archive import SessionArchiveService
from tests.unit_tests.extensions_v2.webui.test_webui_runtime import (
    FakeTransport,
    INSTANCE,
    PACKAGE,
    SLOT,
    _runtime,
)


def _end_event(session_id: str, reason: SessionRunEndReason, *, generation: int = 1) -> SessionRunEndEvent:
    target = SessionLifecycleTarget(
        SessionDescriptor(
            session_id=session_id,
            channel_id="web",
            mode="agent.work.normal",
            work_mode="work",
        ),
        SessionKind.AGENT,
    )
    return SessionRunEndEvent(target, generation, reason)


async def _drain_finalizers(service: SessionArchiveService) -> None:
    for _ in range(50):
        tasks = [
            task
            for task in service._finalizing.values()
            if task is not None and not task.done()
        ]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)


@pytest.fixture
def archive_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "agent"
    active = root / "sessions"
    active.mkdir(parents=True)
    for module in (lc, project_store):
        monkeypatch.setattr(module, "get_agent_root_dir", lambda: root)
    for module in (lc, sm, session_archive):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: active)
    project_store.invalidate_cache()
    sm._METADATA_CACHE.clear()
    runtime = SimpleNamespace(
        is_session_running=Mock(return_value=False),
        stop_session_for_archive=AsyncMock(),
        delete_session=AsyncMock(return_value=SimpleNamespace(ok=True)),
    )
    service = SessionArchiveService(runtime)

    def create(sid: str, **meta) -> Path:
        directory = active / sid
        directory.mkdir(parents=True, exist_ok=True)
        lc.atomic_json(
            directory / "metadata.json",
            {
                "session_id": sid,
                "channel_id": "web",
                "title": sid,
                "work_mode": "work",
                "project_id": "default",
                **meta,
            },
        )
        (directory / "history.json").write_text('[{"content":"keep me"}]', encoding="utf-8")
        return directory

    yield service, create, root, runtime
    project_store.invalidate_cache()
    sm._METADATA_CACHE.clear()


@pytest.mark.asyncio
async def test_drop_webui_session_handles_missing_runtime_blank_id_and_errors(monkeypatch: pytest.MonkeyPatch, caplog):
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: None)
    await assembly.drop_webui_session("sess-a")

    runtime = SimpleNamespace(drop_session=AsyncMock())
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    await assembly.drop_webui_session("")
    await assembly.drop_webui_session("   ")
    runtime.drop_session.assert_not_awaited()

    await assembly.drop_webui_session("  sess-a  ")
    runtime.drop_session.assert_awaited_once_with("sess-a", permanent=True)

    await assembly.drop_webui_session("sess-a", permanent=False)
    runtime.drop_session.assert_awaited_with("sess-a", permanent=False)

    reopen_runtime = SimpleNamespace(reopen_session=AsyncMock())
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: reopen_runtime)
    await assembly.reopen_webui_session("")
    reopen_runtime.reopen_session.assert_not_awaited()
    await assembly.reopen_webui_session("  sess-a  ")
    reopen_runtime.reopen_session.assert_awaited_once_with("sess-a")

    failing = SimpleNamespace(
        drop_session=AsyncMock(side_effect=RuntimeError("boom")),
        reopen_session=AsyncMock(side_effect=RuntimeError("boom")),
    )
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: failing)
    with caplog.at_level("WARNING"):
        await assembly.drop_webui_session("sess-b")
        await assembly.reopen_webui_session("sess-b")
    assert any("failed to drop WebUI session state" in rec.message for rec in caplog.records)
    assert any("failed to reopen WebUI session state" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_drop_webui_session_clears_only_target_session_from_real_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    transport = FakeTransport()
    webui_runtime, manager = await _runtime(tmp_path, transport)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: webui_runtime)
    target_a = RenderTarget("sess-a", SLOT, PACKAGE, INSTANCE)
    target_b = RenderTarget("sess-b", SLOT, PACKAGE, INSTANCE)
    try:
        res_a = await webui_runtime.render(UiRenderInput(target=target_a, root=RenderNode("Text", {"value": "A"})))
        res_b = await webui_runtime.render(UiRenderInput(target=target_b, root=RenderNode("Text", {"value": "B"})))
        assert res_a is not None and res_a.status is RenderStatus.DELIVERED
        assert res_b is not None and res_b.status is RenderStatus.DELIVERED
        webui_runtime.remember_ready_client("conn-1", "sess-a")
        webui_runtime.remember_ready_client("conn-1", "sess-b")

        drop_resources = AsyncMock()
        monkeypatch.setattr(webui_runtime.resources, "drop", drop_resources)

        await assembly.drop_webui_session("sess-a")

        drop_resources.assert_awaited_once_with(session_id="sess-a", close_session=True)
        assert webui_runtime.registry.get(target_a) is None
        assert webui_runtime.registry.get(target_b) is not None
        assert ("conn-1", "sess-a") not in webui_runtime._ready_clients
        assert ("conn-1", "sess-b") in webui_runtime._ready_clients
        assert len(transport.clears) == 1
        clear_payload = transport.clears[0].to_payload()
        assert clear_payload["reason"] == "session_closed"
        assert clear_payload["target"]["session_id"] == "sess-a"
    finally:
        await webui_runtime.shutdown()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_resources_close_and_reopen_session_semantics(tmp_path: Path):
    transport = FakeTransport()
    webui_runtime, manager = await _runtime(tmp_path, transport)
    try:
        await webui_runtime.drop_session("sess-temp", permanent=False)
        assert "sess-temp" not in webui_runtime.resources._closed_sessions

        await webui_runtime.drop_session("sess-arch", permanent=True)
        assert "sess-arch" in webui_runtime.resources._closed_sessions

        await webui_runtime.reopen_session("sess-arch")
        assert "sess-arch" not in webui_runtime.resources._closed_sessions
    finally:
        await webui_runtime.shutdown()
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "should_drop"),
    [
        (SessionRunEndReason.CLEAR, True),
        (SessionRunEndReason.LOGOUT, True),
        (SessionRunEndReason.RESUME, False),
        (SessionRunEndReason.PROMPT_INPUT_EXIT, False),
        (SessionRunEndReason.OTHER, False),
    ],
)
async def test_session_end_drops_webui_only_for_terminal_close_reasons(
    monkeypatch: pytest.MonkeyPatch, reason: SessionRunEndReason, should_drop: bool
):
    dropped: list[tuple[str, bool]] = []

    async def fake_drop(session_id: str, *, permanent: bool = True) -> None:
        dropped.append((session_id, permanent))

    monkeypatch.setattr(assembly, "drop_webui_session", fake_drop)
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: None)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: None)

    participant = ExtensionSessionEndParticipant(timeout_seconds=1.0)
    await participant.session_run_ended(_end_event("sess-a", reason))
    if participant._tasks:
        await asyncio.wait(tuple(participant._tasks), timeout=1.0)

    assert dropped == ([("sess-a", False)] if should_drop else [])


@pytest.mark.asyncio
async def test_session_end_clear_still_drops_webui_after_handler_error_and_timeout(monkeypatch: pytest.MonkeyPatch):
    dropped: list[tuple[str, bool]] = []
    release_drop = asyncio.Event()
    drop_started = asyncio.Event()

    async def fake_drop(session_id: str, *, permanent: bool = True) -> None:
        if session_id == "sess-timeout":
            drop_started.set()
            await release_drop.wait()
        dropped.append((session_id, permanent))

    class _FakeRuntime:
        def active_packages(self):
            return ()

        def begin_calls(self, packages) -> None:
            del packages

        def end_calls(self, packages) -> None:
            del packages

    class _FailingBus:
        async def trigger(self, event, context):
            del event, context
            raise RuntimeError("plugin failure")

    class _BlockingBus:
        async def trigger(self, event, context):
            del event, context
            await asyncio.Event().wait()

    manager = SimpleNamespace(initialized=True, registry=SimpleNamespace(runtime=_FakeRuntime()))
    monkeypatch.setattr(assembly, "drop_webui_session", fake_drop)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: manager)

    monkeypatch.setattr(assembly, "get_extension_bus", lambda: _FailingBus())
    participant = ExtensionSessionEndParticipant(timeout_seconds=0.05)
    await participant.session_run_ended(_end_event("sess-err", SessionRunEndReason.CLEAR, generation=1))
    if participant._tasks:
        await asyncio.wait(tuple(participant._tasks), timeout=1.0)
    assert dropped == [("sess-err", False)]

    monkeypatch.setattr(assembly, "get_extension_bus", lambda: _BlockingBus())
    await asyncio.wait_for(
        participant.session_run_ended(_end_event("sess-timeout", SessionRunEndReason.LOGOUT, generation=1)),
        timeout=0.5,
    )
    await asyncio.wait_for(drop_started.wait(), timeout=0.5)
    assert dropped == [("sess-err", False)]
    release_drop.set()
    if participant._tasks:
        await asyncio.wait(tuple(participant._tasks), timeout=1.0)
    assert dropped == [("sess-err", False), ("sess-timeout", False)]


@pytest.mark.asyncio
async def test_archive_delete_and_unarchive_drop_webui_expectations(
    archive_env, monkeypatch: pytest.MonkeyPatch
):
    service, create, _root, runtime = archive_env
    dropped: list[tuple[str, bool]] = []
    reopened: list[str] = []

    async def fake_drop(session_id: str, *, permanent: bool = True) -> None:
        dropped.append((session_id, permanent))

    async def fake_reopen(session_id: str) -> None:
        reopened.append(session_id)

    monkeypatch.setattr(assembly, "drop_webui_session", fake_drop)
    monkeypatch.setattr(assembly, "reopen_webui_session", fake_reopen)

    create("sess_a")
    create("sess_b")

    await service.session("sess_a", "archive", "web")
    await _drain_finalizers(service)
    assert dropped == [("sess_a", True)]

    # Already-archived fast path stays idempotent and still cleans up.
    await service.session("sess_a", "archive", "web")
    assert dropped == [("sess_a", True), ("sess_a", True)]

    # Unarchive must never drop WebUI state and reopens the session's resource scope.
    dropped.clear()
    await service.session("sess_a", "unarchive", "web")
    assert dropped == []
    assert reopened == ["sess_a"]

    # Already-active unarchive fast path also clears any stale closed-session marker.
    await service.session("sess_a", "unarchive", "web")
    assert reopened == ["sess_a", "sess_a"]

    # Failed delete before completion must not drop WebUI state.
    runtime.delete_session = AsyncMock(
        return_value=SimpleNamespace(ok=False, error_code="DELETE_FAILED", error_message="busy")
    )
    await service.session("sess_b", "delete", "web")
    await _drain_finalizers(service)
    assert dropped == []

    # Successful delete (including runtime_deleted recovery path) drops WebUI state.
    runtime.delete_session = AsyncMock(return_value=SimpleNamespace(ok=True))
    await service.session("sess_b", "delete", "web")
    await _drain_finalizers(service)
    assert dropped == [("sess_b", True)]


@pytest.mark.asyncio
async def test_delete_failure_in_webui_cleanup_does_not_fail_session_delete(
    archive_env, monkeypatch: pytest.MonkeyPatch
):
    service, create, _root, _runtime = archive_env
    create("sess_a")

    failing = SimpleNamespace(drop_session=AsyncMock(side_effect=RuntimeError("transport down")))
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: failing)

    result = await service.session("sess_a", "delete", "web")
    await _drain_finalizers(service)

    assert result["ok"] is True
    failing.drop_session.assert_awaited_once_with("sess_a", permanent=True)
    state = lc.state("session", "sess_a")
    assert state["deleted"] is True
    assert state["operation"]["status"] == "completed"


@pytest.mark.asyncio
async def test_delete_evaluation_drops_webui_state(archive_env, monkeypatch: pytest.MonkeyPatch):
    service, _create, _root, _runtime = archive_env
    dropped: list[tuple[str, bool]] = []

    async def fake_drop(session_id: str, *, permanent: bool = True) -> None:
        dropped.append((session_id, permanent))

    monkeypatch.setattr(assembly, "drop_webui_session", fake_drop)
    monkeypatch.setattr(service, "_cleanup_evaluation_workspace", AsyncMock())

    result = await service._delete_evaluation("eval_sess", "web", "default", ("web", True))
    assert result["ok"] is True
    assert dropped == [("eval_sess", True)]


@pytest.mark.asyncio
async def test_batch_archive_and_cron_delete_drop_only_succeeded_sessions(
    archive_env, monkeypatch: pytest.MonkeyPatch
):
    service, create, _root, runtime = archive_env
    dropped: list[tuple[str, bool]] = []

    async def fake_drop(session_id: str, *, permanent: bool = True) -> None:
        dropped.append((session_id, permanent))

    monkeypatch.setattr(assembly, "drop_webui_session", fake_drop)

    create("sess_ok")
    create("cron_job1_ok", cron_id="job1")
    create("cron_job1_fail", cron_id="job1")

    batch_res = await service.project_batch("default", "archive", "web")
    await _drain_finalizers(service)
    assert batch_res["succeeded_count"] == 1
    assert dropped == [("sess_ok", True)]

    dropped.clear()

    async def selective_delete(*, channel_id: str, session_id: str):
        del channel_id
        if session_id == "cron_job1_fail":
            return SimpleNamespace(ok=False, error_code="DELETE_FAILED", error_message="locked")
        return SimpleNamespace(ok=True)

    runtime.delete_session = AsyncMock(side_effect=selective_delete)
    cron_res = await service.delete_cron_sessions("job1", "web")
    await _drain_finalizers(service)
    assert cron_res["succeeded_count"] == 2
    assert dropped == [("cron_job1_ok", True)]


@pytest.mark.asyncio
async def test_session_end_normal_and_unavailable_paths_do_not_block_on_drop(monkeypatch: pytest.MonkeyPatch):
    started = asyncio.Event()
    release = asyncio.Event()
    dropped: list[tuple[str, bool]] = []

    async def slow_drop(session_id: str, *, permanent: bool = True) -> None:
        started.set()
        await release.wait()
        dropped.append((session_id, permanent))

    monkeypatch.setattr(assembly, "drop_webui_session", slow_drop)
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: None)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: None)

    participant = ExtensionSessionEndParticipant(timeout_seconds=0.5)
    await asyncio.wait_for(
        participant.session_run_ended(_end_event("sess-unavail", SessionRunEndReason.CLEAR, generation=1)),
        timeout=0.2,
    )
    await asyncio.wait_for(started.wait(), timeout=0.2)
    assert dropped == []
    release.set()
    await asyncio.wait(tuple(participant._tasks), timeout=1.0)
    assert dropped == [("sess-unavail", False)]
