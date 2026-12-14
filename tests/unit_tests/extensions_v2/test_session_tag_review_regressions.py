# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Review regressions for metadata ownership, cancellation and usage identity."""

import asyncio
import json
from pathlib import Path
import threading
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.events import Event, HandlerLevel
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types import context_usage
from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
from jiuwenswarm.extensions_v2.session_tags import dispatch
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session import RuntimeSessionCoordinator
from jiuwenswarm.server.runtime.session import history_context, session_metadata as sm
from .management.support import write_package
from .test_session_tags import host, storage, _command, _example


@pytest.mark.parametrize("legacy", ["default-project", "group-marker", "npc-flag"])
@pytest.mark.parametrize(("command", "tags"), [
    ("add added", ["old", "retained", "added"]),
    ("remove old", ["retained"]),
    ("rename old renamed", ["renamed", "retained"]),
])
async def test_installed_tag_writes_preserve_every_legacy_non_tag_field(
    host, monkeypatch, legacy, command, tags,
):
    """A label update must not perform unrelated metadata migrations."""
    store = host.store
    before = {**store.original, "project_dir": str(host.tmp / "saved-workspace"),
              "created_at": 100.0, "last_user_message_at": 123.0,
              "tags": ["old", "retained"], "legacy_data": {"nested": [1, {"keep": True}]}}
    if legacy == "group-marker":
        before["type"] = "single_chat"
        (store.path.parent / "group.json").write_text("{}", encoding="utf-8")
    elif legacy == "npc-flag":
        before["npc_session"] = False
    store.path.write_text(json.dumps(before), encoding="utf-8")
    publications = []
    replace = sm._atomic_replace

    def publish(source, target):
        if Path(target) == store.path:
            publications.append((json.loads(store.path.read_text(encoding="utf-8")),
                                 json.loads(Path(source).read_text(encoding="utf-8"))))
        return replace(source, target)

    monkeypatch.setattr(sm, "_atomic_replace", publish)
    await _example(host)
    assert await _command(host, command) == {"tags": tags, "changed": True}
    expected = {**before, "tags": tags}
    assert json.loads(store.path.read_text(encoding="utf-8")) == expected
    assert publications == [(before, expected)]
    assert not list(store.path.parent.glob("*.tmp"))


@pytest.mark.parametrize("command", ["add old", "remove missing", "rename old old"])
async def test_noop_plugin_tag_writes_do_not_repair_legacy_metadata(host, command):
    store = host.store
    value = {**store.original, "project_dir": str(host.tmp / "saved-workspace"),
             "type": "single_chat", "npc_session": False, "tags": ["old", "retained"]}
    store.path.write_text(json.dumps(value), encoding="utf-8")
    (store.path.parent / "group.json").write_text("{}", encoding="utf-8")
    before = store.path.read_bytes()
    await _example(host)
    assert await _command(host, command) == {"tags": ["old", "retained"], "changed": False}
    assert store.path.read_bytes() == before


async def test_tag_commit_uses_latest_non_tag_fields_from_locked_disk_reread(host, monkeypatch):
    store = host.store
    initial = {**store.original, "project_dir": str(host.tmp / "saved-workspace"), "tags": ["old"]}
    store.path.write_text(json.dumps(initial), encoding="utf-8")
    latest = {**initial, "title": "concurrently updated", "legacy_data": {"keep": "latest"}}
    writer = sm._write_metadata_unfenced

    def reread(session_id, metadata, options=None):
        store.path.write_text(json.dumps(latest), encoding="utf-8")
        return writer(session_id, metadata, options)

    monkeypatch.setattr(sm, "_write_metadata_unfenced", reread)
    await _example(host)
    assert await _command(host, "add added") == {"tags": ["old", "added"], "changed": True}
    assert json.loads(store.path.read_text(encoding="utf-8")) == {**latest, "tags": ["old", "added"]}


async def test_installed_plugin_can_mutate_tags_and_read_state_in_one_assembly(storage, tmp_path, monkeypatch):
    """Both independently added assembly services must retain the same trusted binding."""
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_store_dir", lambda: tmp_path / "store")
    monkeypatch.setattr(assembly, "resolve_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.json")
    coordinator = RuntimeSessionCoordinator()
    initializer = AsyncMock(side_effect=AssertionError("extension queries must not initialize an Agent"))
    runtime = AgentRuntime(agent_manager=SimpleNamespace(), session_coordinator=coordinator, initializer=initializer)
    server = SimpleNamespace(_runtime=runtime, _agent_manager=runtime.agent_manager, send_push=AsyncMock())
    source = '''class Probe:
    def register(self, registrar):
        registrar.register_event_handler("test.tags_state", self.run, {}, "user")
    async def run(self, event, ops, next_handler):
        before = await ops.session.state()
        added = await ops.session.tag("old", action="add")
        renamed = await ops.session.tag("old", action="rename", new_tag="renamed")
        tags = await ops.session.tags()
        removed = await ops.session.tag("renamed", action="remove")
        after = await ops.session.state()
        return {"before": before, "added": added, "renamed": renamed, "tags": tags,
                "removed": removed, "after": after, "session_id": ops.session_context.session_id}
def create_extension():
    return Probe()
'''
    try:
        await coordinator.register_session("session-a", "web")
        instance = await assembly.install_extensions(server)
        assert instance is not None and instance.tags is not None and instance.state_reader is not None

        async def core(event, ops, next_handler):
            raise AssertionError("installed probe must handle the event")

        instance.bus.register_event_type("test.tags_state", lambda value, pattern: True, core)
        package = write_package(tmp_path / "source", package_id="tags-state.probe", module_source=source)
        assert (await instance.manager.install([package]))[0].status == "SUCCESS"
        result = await instance.bus.trigger(Event("test.tags_state", {}), storage.context)
        expected_state = {"session_id": "session-a", "loaded": True, "generation": 1,
                          "state": "ready", "executions": []}
        assert result["session_id"] == "session-a"
        assert result["before"] == result["after"] == expected_state
        assert result["added"] == {"tags": ["old"], "changed": True}
        assert result["renamed"] == {"tags": ["renamed"], "changed": True}
        assert result["tags"] == ["renamed"]
        assert result["removed"] == {"tags": [], "changed": True}
        assert json.loads(storage.path.read_text(encoding="utf-8")) == {**storage.original, "tags": []}
        assert runtime.get_session_snapshot("session-a").state.value == "ready"
    finally:
        await assembly.shutdown_extensions()
        await coordinator.close()
        initializer.assert_not_awaited()


def _usage_bus(monkeypatch):
    bus = SimpleNamespace(trigger=AsyncMock())
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(context_usage, "build_usage_snapshot", lambda *args, **kwargs: None)
    return bus


@pytest.mark.parametrize("metadata", [
    None,
    MappingProxyType({"channel_id": "web", "user_id": "alice", "private": "not public"}),
])
async def test_usage_identity_accepts_missing_or_readonly_metadata(monkeypatch, metadata):
    bus = _usage_bus(monkeypatch)
    monkeypatch.setattr(history_context, "bound_history_context", lambda session_id: SimpleNamespace(metadata=metadata))
    task = context_usage.notify_context_usage(context_usage.ContextUsageUpdate("session-a", "round-a"))
    assert task is not None
    await task
    bus.trigger.assert_awaited_once()
    event, context = bus.trigger.await_args.args
    assert event.event_type == context_usage.CONTEXT_USAGE_EVENT
    assert context.session_id == "session-a"
    identities = {key: value for key, value in context.metadata.items() if key in ("channel_id", "user_id")}
    assert identities == ({} if metadata is None else {"channel_id": "web", "user_id": "alice"})
    assert "private" not in context.metadata


@pytest.mark.parametrize("fault", ["lookup", "attribute", "mapping", "invalid-type"])
async def test_usage_identity_capture_failure_cannot_escape_or_dispatch_anonymous_context(monkeypatch, fault):
    bus = _usage_bus(monkeypatch)

    class BrokenContext:
        @property
        def metadata(self):
            raise RuntimeError("controlled context accessor failure")

    class BrokenMapping(dict):
        def __contains__(self, key):
            raise OSError("controlled identity lookup failure")

    def lookup(session_id):
        if fault == "lookup":
            raise RuntimeError("controlled binding lookup failure")
        if fault == "attribute":
            return BrokenContext()
        metadata = BrokenMapping() if fault == "mapping" else ["invalid metadata"]
        return SimpleNamespace(metadata=metadata)

    monkeypatch.setattr(history_context, "bound_history_context", lookup)
    task = context_usage.notify_context_usage(context_usage.ContextUsageUpdate("session-a", "round-a"))
    if task is not None:
        await task
    assert task is None
    bus.trigger.assert_not_awaited()


@pytest.mark.parametrize("command", ["add added", "remove old", "rename old renamed"])
@pytest.mark.parametrize("fault", ["permission", "missing", "empty", "invalid-json", "non-object", "empty-object"])
async def test_installed_plugin_never_publishes_partial_tags_when_metadata_reread_fails(
    host, monkeypatch, command, fault,
):
    store = host.store
    store.path.write_text(json.dumps({**store.original, "tags": ["old", "retained"]}), encoding="utf-8")
    await _example(host)
    original_writer = sm._write_metadata_unfenced
    original_read = Path.read_text
    original_replace = sm._atomic_replace
    expected = []
    publications = []

    def publish(source, target):
        if Path(target) == store.path:
            publications.append(target)
        return original_replace(source, target)

    def unreadable(path, *args, **kwargs):
        if path == store.path:
            raise PermissionError("controlled writer reread failure")
        return original_read(path, *args, **kwargs)

    def writer(session_id, metadata, options=None):
        # The service has validated a complete file; fail only the writer reread.
        if fault == "missing":
            store.path.unlink()
        elif fault != "permission":
            contents = {"empty": "", "invalid-json": "{broken", "non-object": "[]", "empty-object": "{}"}
            store.path.write_text(contents[fault], encoding="utf-8")
        expected.append(store.path.read_bytes() if store.path.exists() else None)
        with monkeypatch.context() as reader:
            if fault == "permission":
                reader.setattr(Path, "read_text", unreadable)
            return original_writer(session_id, metadata, options)

    monkeypatch.setattr(sm, "_atomic_replace", publish)
    monkeypatch.setattr(sm, "_write_metadata_unfenced", writer)
    assert await _command(host, command) == {"error": "TAG_WRITE_FAILED"}
    assert publications == []
    actual = store.path.read_bytes() if store.path.exists() else None
    assert actual == expected[0]
    assert not list(store.path.parent.glob("*.tmp"))


@pytest.mark.parametrize("command", ["add added", "remove old", "rename old renamed"])
@pytest.mark.parametrize("code", ["TAG_WRITE_FAILED", "TAG_LIFECYCLE_BLOCKED"])
async def test_cancelled_plugin_write_failure_preserves_original_cancellation_and_releases_frame(
    host, monkeypatch, command, code,
):
    store = host.store
    store.path.write_text(json.dumps({**store.original, "tags": ["old", "retained"]}), encoding="utf-8")
    before = store.path.read_bytes()
    await _example(host)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    frames = []

    def blocked(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(5)
            raise SessionTagError(code)
        finally:
            finished.set()

    async def capture(event, ops, next_handler):
        frames.append(dispatch.current_tag_frame())
        return await next_handler(event)

    monkeypatch.setattr(dispatch, "update_session_tag", blocked)
    host.instance.bus.register_event_handler("session.tag", capture, {}, HandlerLevel.BUILTIN)
    task = asyncio.create_task(_command(host, command))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel("requested cancellation")
        await asyncio.sleep(0)
        task.cancel("repeated cancellation")
        await asyncio.sleep(0)
        assert not task.done()
        assert frames[0].active
        release.set()
        with pytest.raises(asyncio.CancelledError, match="requested cancellation"):
            await asyncio.wait_for(task, 3)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert finished.is_set()
    assert not frames[0].active
    assert isinstance(frames[0].failure, asyncio.CancelledError)
    assert frames[0].receipt is None
    assert store.path.read_bytes() == before
