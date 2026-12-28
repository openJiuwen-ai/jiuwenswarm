# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extension transcript notes use the local session.append event chain."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import pytest_asyncio

from openjiuwen.core.events import Event, ExtensionEventBus, SessionContext
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from jiuwenswarm.extensions_v2.compat import host_api
from jiuwenswarm.extensions_v2.event_types.session_history import register_session_history_events
from jiuwenswarm.extensions_v2.event_types.session_queries import register_session_query_events
from jiuwenswarm.extensions_v2.handler_ops.session_ops import register_session_ops
from jiuwenswarm.server.runtime.session import session_metadata, session_history


@pytest_asyncio.fixture
async def host(tmp_path: Path, monkeypatch):
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_metadata, "_METADATA_CACHE", {})
    monkeypatch.delenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", raising=False)
    session_dir = sessions / "s1"
    session_dir.mkdir(parents=True)
    (session_dir / "metadata.json").write_text(
        json.dumps({"session_id": "s1", "title": "Existing title", "mode": "agent"}),
        encoding="utf-8",
    )
    bus = ExtensionEventBus()
    register_session_history_events(bus)
    register_session_query_events(bus)
    register_session_ops(bus)
    builder = await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    yield bus, session_dir, builder
    session_history.flush_session_history("s1")


@pytest.mark.asyncio
async def test_extension_note_commits_once_and_is_queryable(host) -> None:
    bus, session_dir, _ = host
    context = host_api_session_context("s1")
    message = {"id": "note-1", "role": "assistant", "content": "hello"}
    prepared, message_id, key, fingerprint = host_api.prepare_extension_append("s1", "example.package", message)

    first = await host_api.dispatch_session_append(
        bus,
        context,
        prepared,
        message_id=message_id,
        source="extension",
        append_key=key,
        fingerprint=fingerprint,
        update_metadata=False,
    )
    retry = await host_api.dispatch_session_append(
        bus,
        context,
        host_api.prepare_extension_append("s1", "example.package", message)[0],
        message_id=message_id,
        source="extension",
        append_key=key,
        fingerprint=fingerprint,
        update_metadata=False,
    )

    assert first.status == "persisted"
    assert retry.status == "duplicate"
    assert first.uuid == retry.uuid
    assert first.message_id == retry.message_id == "note-1"
    assert first.message is not None and first.message.content == [{"type": "text", "text": "hello"}]
    history_path = session_history.get_read_history_path("s1")
    stored = [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()]
    assert len(stored) == 1
    assert stored[0]["_session_append"]["fingerprint"] == fingerprint
    assert "_session_append" not in first.to_dict()["history_record"]

    messages = await host_api.read_session_query("session.messages", {}, context)
    assert messages[-1]["text"] == "hello"


def host_api_session_context(session_id: str):
    from openjiuwen.core.events import SessionContext

    return SessionContext(session_id)


@pytest.mark.asyncio
async def test_public_session_ops_append_and_messages(host) -> None:
    _bus, _session_dir, builder = host
    ops = builder.build(session_context=SessionContext("s1"))

    receipt = await ops.session.append({"id": "public-note", "role": "user", "content": "public note"})
    messages = await ops.session.messages()

    assert receipt["status"] == "persisted"
    assert receipt["message_id"] == "public-note"
    assert receipt["message"]["content"] == [{"type": "text", "text": "public note"}]
    assert messages[-1]["text"] == "public note"


@pytest.mark.asyncio
async def test_concurrent_notes_preserve_raw_history_and_retry_identity(host):
    _, directory, builder = host
    ops = builder.build(session_context=SessionContext("s1"))
    path = session_history.get_write_history_path("s1")
    prefix = b'{"id":"platform","role":"user","content":"<file-content>body</file-content>"}'
    path.write_bytes(prefix)
    messages = [{"id": f"n-{idx}", "role": "user", "content": "note"} for idx in range(8)]
    await asyncio.gather(*(ops.session.append(note) for note in messages * 2))
    assert path.read_bytes().startswith(prefix + b"\n")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert len(rows) == 9 and {r["extension_message_id"] for r in rows[1:]} == {m["id"] for m in messages}
    with pytest.raises(host_api.SessionHistoryError, match="APPEND_ID_CONFLICT"):
        await ops.session.append(dict(messages[0], content="other"))


@pytest.mark.asyncio
async def test_bad_tail_blocks_append_without_rewriting_history(host):
    _, directory, builder = host
    path = session_history.get_write_history_path("s1")
    original = b'{"id":"before"}\n{"unfinished"'
    path.write_bytes(original)
    ops = builder.build(session_context=SessionContext("s1"))
    with pytest.raises(host_api.SessionHistoryError, match="HISTORY_IO_FAILED"):
        await ops.session.append({"id": "note", "role": "user", "content": "hi"})
    assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_facade_dispatches_main_transcript_and_preserves_product_grouping(host, monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

    bus, directory, _ = host
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    seen = []

    async def rewrite(event, ops, next_handler):
        value = event.event_input
        seen.append((value.door, value.uuid))
        value.message.content[0]["text"] += "!"
        return await next_handler(event)

    bus.register_event_handler("session.append", rewrite, {})
    facade = object.__new__(JiuWenSwarm)
    facade._sessions_dir = directory.parent
    request = SimpleNamespace(params={"mode": "agent"})
    for role, text in [("user", "question"), ("assistant", "a"), ("assistant", "b")]:
        await facade._append_transcript_message(
            request=request, session_id="s1", request_id="r", channel_id="web", role=role,
            content=text, timestamp=1234, event_type="chat.final" if role == "assistant" else None,
        )
    rows = [json.loads(line) for line in session_history.get_read_history_path("s1").read_bytes().splitlines()]
    assert [row["content"] for row in rows] == ["question!", "a!", "b!"]
    assert [row["id"] for row in rows] == ["r:user", "r:assistant", "r:assistant"]
    assert seen == [(door, row["uuid"]) for door, row in zip(["prompt", "response", "response"], rows)]
    assert len({row["uuid"] for row in rows}) == 3
    assert not await session_history.try_append_platform_message(bus, sessions_root=directory / "other")
    assert not await session_history.try_append_platform_message(bus, subagent_id="child")


@pytest.mark.asyncio
async def test_generation_change_during_handler_does_not_recreate_history(host):
    bus, directory, builder = host

    async def replace_session(event, ops, next_handler):
        directory.rename(directory.with_name("retired"))
        directory.mkdir()
        (directory / "metadata.json").write_text("{}", encoding="utf-8")
        return await next_handler(event)

    bus.register_event_handler("session.append", replace_session, {})
    ops = builder.build(session_context=SessionContext("s1"))
    with pytest.raises(host_api.SessionHistoryError, match="SNAPSHOT_CHANGED"):
        await ops.session.append({"id": "old", "role": "user", "content": "late"})
    assert not session_history.get_read_history_path("s1").exists()


@pytest.mark.asyncio
async def test_cancelled_caller_drains_commit_and_can_retry_legacy_key(host, monkeypatch):
    import threading

    _, directory, builder = host
    started, release = threading.Event(), threading.Event()
    commit = session_history.commit_history_append

    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return commit(*args, **kwargs)

    monkeypatch.setattr(session_history, "commit_history_append", blocked)
    ops = builder.build(session_context=SessionContext("s1"))
    note = {"id": "cancelled", "role": "user", "content": "hello"}
    task = asyncio.create_task(ops.session.append(note))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    path = session_history.get_read_history_path("s1")
    row = json.loads(path.read_bytes())
    marker = row["_session_append"]
    marker["key"] = marker.pop("append_key")
    path.write_text(json.dumps([row]), encoding="utf8")
    assert (await ops.session.append(note))["status"] == "duplicate"
    assert (await ops.session.append(dict(note, id="second")))["status"] == "persisted"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert rows[0] == row and len(rows) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bad_tail", "replaced", "unknown", "stat"])
async def test_platform_history_failure_does_not_abort_or_replay(host, monkeypatch, failure):
    from types import SimpleNamespace
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter import interface

    bus, directory, _ = host
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(interface, "append_history_record", lambda **kw: pytest.fail("unsafe replay"))
    path = session_history.get_write_history_path("s1")
    broken = b'{"unfinished"'
    if failure == "bad_tail":
        path.write_bytes(broken)
    elif failure == "stat":
        def denied(*args):
            raise PermissionError("unreadable metadata")

        monkeypatch.setattr(session_history, "history_generation", denied)
    elif failure == "unknown":
        def uncertain(target, prefix, row, **kwargs):
            with target.open("ab") as stream:
                stream.write(row)
            raise session_history.HistoryCommitError("APPEND_OUTCOME_UNKNOWN")

        monkeypatch.setattr(session_history, "_commit_history_bytes", uncertain)

    async def observe(event, ops, next_handler):
        if failure == "replaced":
            directory.rename(directory.with_name("retired"))
            directory.mkdir()
            (directory / "metadata.json").write_text("{}", encoding="utf-8")
        return await next_handler(event)

    bus.register_event_handler("session.append", observe, {})
    facade = object.__new__(interface.JiuWenSwarm)
    facade._sessions_dir = directory.parent
    await facade._append_transcript_message(
        request=SimpleNamespace(params={}), session_id="s1", request_id="r", channel_id="web",
        role="assistant", content="final", timestamp=1234, event_type="chat.final",
    )
    if failure == "bad_tail":
        assert path.read_bytes() == broken
    elif failure == "unknown":
        assert json.loads(path.read_bytes())["content"] == "final"
    else:
        assert not path.exists()


@pytest.mark.asyncio
async def test_append_subscription_tracks_registration_and_removal(host):
    from jiuwenswarm.extensions_v2.event_types.session_history import has_session_append_handlers

    bus, _, _ = host

    async def observe(event, ops, next_handler):
        return await next_handler(event)

    assert not has_session_append_handlers(bus)
    handler_id = bus.register_event_handler("session.append", observe, {})
    assert has_session_append_handlers(bus)
    bus.unregister_event_handler(handler_id)
    assert not has_session_append_handlers(bus)


@pytest.mark.asyncio
async def test_delete_drains_queued_child_before_removing_directory(host, monkeypatch):
    import threading

    _, directory, _ = host
    started, release = threading.Event(), threading.Event()
    write = session_history._write_subagent_items_sync
    drain = session_history._flush_subagent_history_writes
    writes = []

    def delayed(*args):
        started.set()
        if release.wait(5):
            write(*args)
            writes.append(directory.exists())

    def unblock_and_drain():
        release.set()
        drain()

    monkeypatch.setattr(session_history, "_write_subagent_items_sync", delayed)
    monkeypatch.setattr(session_history, "_flush_subagent_history_writes", unblock_and_drain)
    session_history._batch_write_subagent_items("s1", "child", [{"content": "late"}], str(directory.parent))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await asyncio.to_thread(session_history.remove_session_history_directory, "s1", directory, directory.parent)
    finally:
        release.set()
        await asyncio.to_thread(drain)
    assert writes == [True]
    assert not directory.exists()
