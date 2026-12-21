"""Context restoration must not overtake accepted history writes."""
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.agents.harness.common import session_ops_service as ops
from jiuwenswarm.common import utils
from jiuwenswarm.server.runtime.session import session_history as history
from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError


def _agent(existing_context=None):
    engine = SimpleNamespace(
        get_context=lambda **_kwargs: existing_context,
        create_context=AsyncMock(),
    )
    agent = SimpleNamespace(react_agent=SimpleNamespace(
        context_engine=engine, _config=SimpleNamespace(context_processors=[]),
    ))
    return agent, engine


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_existing", [False, True])
async def test_restore_waits_for_queued_history(tmp_path, monkeypatch, refresh_existing):
    sessions = tmp_path / "sessions"
    sid = "warmup-write-barrier"
    path = sessions / sid / "history.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"id": "old", "role": "user", "content": "Original task"}) + "\n")
    for module in (utils, history, ops):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: sessions)
    entered = threading.Event()
    release = threading.Event()
    original_write = history._write_item

    def delayed_write(session_id, item, **kwargs):
        if session_id == "other-session-writer-blocker":
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test writer was not released")
            return
        return original_write(session_id, item, **kwargs)

    monkeypatch.setattr(history, "_write_item", delayed_write)
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: object())
    existing = None
    if refresh_existing:
        existing = SimpleNamespace(
            save_state=lambda: {}, context_id=lambda: "default", load_state=MagicMock(),
            get_messages=lambda: [object()],
        )
    agent, engine = _agent(existing)
    restore = None
    try:
        history._enqueue_history_item("other-session-writer-blocker", {"id": "blocker"})
        assert await asyncio.to_thread(entered.wait, 2)
        history._enqueue_history_item(sid, {
            "id": "repair", "role": "assistant", "event_type": "chat.final",
            "content": "PATCH_DONE_TESTS_PASSED",
        })
        restore = asyncio.create_task(ops.warmup_session_context(
            deep_agent=agent, session_id=sid, refresh_existing=refresh_existing,
        ))
        await asyncio.sleep(0.05)
        assert not restore.done()
        engine.create_context.assert_not_awaited()
        release.set()
        assert await asyncio.wait_for(restore, 3)
        messages = engine.create_context.call_args.kwargs["history_messages"]
        assert [message.content for message in messages] == ["Original task", "PATCH_DONE_TESTS_PASSED"]
        assert "PATCH_DONE_TESTS_PASSED" in path.read_text()
    finally:
        release.set()
        if restore is not None and not restore.done():
            restore.cancel()
            await asyncio.gather(restore, return_exceptions=True)
        assert await asyncio.to_thread(history.flush_pending_writes, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_existing", [False, True])
async def test_restore_timeout_stops_before_any_restore_source(monkeypatch, refresh_existing):
    from jiuwenswarm.server.runtime.session import context_snapshot

    agent, engine = _agent()
    flush = MagicMock(return_value=False)
    checkpoint = AsyncMock()
    disk_read = MagicMock()
    snapshot_check = MagicMock()
    monkeypatch.setattr(ops, "flush_pending_writes", flush)
    session = SimpleNamespace(get_state=lambda _key: None)
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: session)
    monkeypatch.setattr(context_snapshot, "restore_checkpoint_context", checkpoint)
    monkeypatch.setattr(ops, "read_history_replay", disk_read)
    monkeypatch.setattr(ops, "_history_snapshot_is_current", snapshot_check)
    with pytest.raises(HistoryReplayError, match="HISTORY_RESTORE_WRITE_TIMEOUT"):
        await ops.warmup_session_context(
            deep_agent=agent, session_id="write-timeout", history_snapshot=SimpleNamespace(records=()),
            refresh_existing=refresh_existing,
        )
    flush.assert_called_once_with()
    checkpoint.assert_not_awaited()
    disk_read.assert_not_called()
    snapshot_check.assert_not_called()
    engine.create_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_context_skips_write_barrier(monkeypatch):
    agent, engine = _agent(SimpleNamespace(get_messages=lambda: [object()]))
    flush = MagicMock(side_effect=AssertionError("Live context must not wait for disk"))
    monkeypatch.setattr(ops, "flush_pending_writes", flush)
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: object())
    assert await ops.warmup_session_context(deep_agent=agent, session_id="live-context")
    flush.assert_not_called()
    engine.create_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_restore_drains_barrier_without_installing_context(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def wait_for_writer():
        entered.set()
        assert release.wait(3)
        return True

    agent, engine = _agent()
    monkeypatch.setattr(ops, "flush_pending_writes", wait_for_writer)
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: object())
    restore = asyncio.create_task(ops.warmup_session_context(deep_agent=agent, session_id="cancel-restore"))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        restore.cancel()
        await asyncio.sleep(0.02)
        assert not restore.done()
        engine.create_context.assert_not_awaited()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(restore, 1)
        engine.create_context.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(restore, return_exceptions=True)


@pytest.mark.asyncio
async def test_real_barrier_timeout_keeps_cached_context_and_allows_retry(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    original_write = history._write_item

    def delayed_write(session_id, item, **kwargs):
        if session_id == "timeout-writer-blocker":
            entered.set()
            assert release.wait(3)
            return
        return original_write(session_id, item, **kwargs)

    existing = SimpleNamespace(save_state=lambda: {}, load_state=MagicMock(), get_messages=lambda: [object()])
    agent, engine = _agent(existing)
    monkeypatch.setattr(history, "_write_item", delayed_write)
    monkeypatch.setattr(ops, "flush_pending_writes", lambda: history.flush_pending_writes(timeout=0.05))
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: object())
    monkeypatch.setattr(ops, "history_exists", lambda _sid: False)
    try:
        history._enqueue_history_item("timeout-writer-blocker", {"id": "blocker"})
        assert await asyncio.to_thread(entered.wait, 1)
        with pytest.raises(HistoryReplayError, match="HISTORY_RESTORE_WRITE_TIMEOUT"):
            await asyncio.wait_for(ops.warmup_session_context(
                deep_agent=agent, session_id="timeout-target", refresh_existing=True,
            ), 1)
        assert engine.get_context(session_id="timeout-target") is existing
        existing.load_state.assert_not_called()
        engine.create_context.assert_not_awaited()
        release.set()
        assert await asyncio.to_thread(history.flush_pending_writes, 1)
        assert not await ops.warmup_session_context(
            deep_agent=agent, session_id="timeout-target", refresh_existing=True,
        )
        existing.load_state.assert_not_called()
    finally:
        release.set()
        assert await asyncio.to_thread(history.flush_pending_writes, 1)


@pytest.mark.asyncio
async def test_new_session_without_history_still_skips_restore(monkeypatch):
    agent, engine = _agent()
    monkeypatch.setattr(ops, "resolve_live_agent_session", lambda *_args: object())
    monkeypatch.setattr(ops, "history_exists", lambda _sid: False)
    assert not await ops.warmup_session_context(deep_agent=agent, session_id="new-session")
    engine.create_context.assert_not_awaited()
