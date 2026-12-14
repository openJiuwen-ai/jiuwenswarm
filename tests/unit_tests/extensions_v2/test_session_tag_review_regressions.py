# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Review regressions for failed writes, cancellation and usage identity capture."""

import asyncio
import json
from pathlib import Path
import threading
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.events import HandlerLevel
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types import context_usage
from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
from jiuwenswarm.extensions_v2.session_tags import dispatch
from jiuwenswarm.server.runtime.session import history_context, session_metadata as sm
from .test_session_tags import host, storage, _command, _example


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
