"""Host-only preparation must follow native commit, interruption, and ownership."""
import asyncio
import copy
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage, ToolMessage

from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer, bind_context_checkpoint
from jiuwenswarm.server.runtime.session import context_snapshot as snapshots
from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError
from tests.unit_tests.test_context_snapshots import stored, user, final, save, native_session


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_native_commit_and_interrupt_prepare_matching_state(stored, monkeypatch, interrupted):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old"), user("pending")])
    engine = await save(stored, [UserMessage(content="old")])
    context = engine.get_context(session_id=stored.sid)
    context.set_messages([UserMessage(content="admitted input")])
    context.history_recovery_covered.add("pending")
    stored.session.update_state({"pending_permission": {"call_id": "write-1"}})
    if interrupted:
        await stored.session.commit_interrupt()
    else:
        await stored.session.commit()
    loaded = snapshots.load_checkpoint_snapshot(stored.sid, delegate.disk[snapshots.SNAPSHOT_KEY], delegate.disk["context"])
    assert loaded.contexts["default_context_id"]["messages"][0].content == "admitted input"
    assert delegate.disk["context"]["default_context_id"]["messages"][0].content == "admitted input"
    assert delegate.disk["pending_permission"]["call_id"] == "write-1"


@pytest.mark.asyncio
async def test_failed_native_commit_keeps_previous_reference(stored, monkeypatch):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="committed")])
    previous = copy.deepcopy(delegate.disk)
    engine.get_context(session_id=stored.sid).set_messages([UserMessage(content="not committed")])
    delegate.fail = True
    with pytest.raises(OSError, match="controlled commit failure"):
        await stored.session.commit()
    assert delegate.disk == previous
    assert stored.session.get_state(snapshots.SNAPSHOT_KEY) == previous[snapshots.SNAPSHOT_KEY]
    loaded = snapshots.load_checkpoint_snapshot(stored.sid, previous[snapshots.SNAPSHOT_KEY], previous["context"])
    assert loaded.contexts["default_context_id"]["messages"][0].content == "committed"


@pytest.mark.asyncio
async def test_stale_session_cannot_replace_new_owner_checkpoint(stored, monkeypatch):
    _, first = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    old_session = stored.session
    engine = await save(stored, [UserMessage(content="first owner")])
    previous = copy.deepcopy(first.disk)
    _, second = await native_session(stored, monkeypatch)
    next_engine = ContextEngine()
    await next_engine.create_context(session=stored.session, history_messages=[UserMessage(content="second owner")])
    bind_context_checkpoint(next_engine, stored.session)
    with pytest.raises(HistoryReplayError) as raised:
        await old_session.commit()
    assert raised.value.code == "HISTORY_RESTORE_CHANGED"
    assert first.disk == previous
    assert not second.disk
    assert engine.get_context(session_id=stored.sid).get_messages()[0].content == "first owner"


@pytest.mark.asyncio
async def test_native_memory_offloads_are_preserved_within_budget(stored, monkeypatch):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="summary")])
    context = engine.get_context(session_id=stored.sid)
    context.offload_messages("handle", [ToolMessage(content="ORIGINAL", tool_call_id="call")])
    await engine.save_contexts(stored.session)
    await stored.session.commit()
    loaded = snapshots.load_checkpoint_snapshot(stored.sid, delegate.disk[snapshots.SNAPSHOT_KEY], delegate.disk["context"])
    message = loaded.contexts["default_context_id"]["offload_messages"]["handle"][0]
    assert isinstance(message, ToolMessage) and message.content == "ORIGINAL"
    assert message.tool_call_id == "call"


@pytest.mark.asyncio
async def test_native_offloads_are_independent_of_the_legacy_file_limit(stored, monkeypatch):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="summary")])
    monkeypatch.setattr(snapshots, "MAX_SNAPSHOT_BYTES", 2048)
    engine.get_context(session_id=stored.sid).offload_messages("large", [UserMessage(content="x" * 8192)])
    await engine.save_contexts(stored.session)
    await stored.session.commit()
    assert delegate.disk["context"]["default_context_id"]["offload_messages"]["large"][0].content == "x" * 8192
    assert not snapshots.snapshot_directory(stored.sid).exists()


@pytest.mark.asyncio
async def test_consumed_inputs_need_no_new_core_metadata_field(stored, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.session_input import SessionInputGuard

    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old"), user("pending")])
    engine = await save(stored, [UserMessage(content="old")])
    context = engine.get_context(session_id=stored.sid)
    agent = object()
    owner = SimpleNamespace(react_agent=agent, loop_session=stored.session,
        active_round=SimpleNamespace(work=SimpleNamespace(kind="user", request_id="pending")))
    callback = SimpleNamespace(agent=agent, session=stored.session,
        inputs=SimpleNamespace(source="query", parts=["admitted input"]), context=context, extra={})
    await SessionInputGuard(owner).on_user_message(callback)
    await stored.session.commit()
    loaded = snapshots.load_checkpoint_snapshot(stored.sid, delegate.disk[snapshots.SNAPSHOT_KEY], delegate.disk["context"])
    assert loaded.cursor.offset == stored.path.stat().st_size


@pytest.mark.asyncio
async def test_core_commits_do_not_reinsert_completed_consumption(stored, monkeypatch):
    from jiuwenswarm.common.schema.message import SESSION_REQUEST_COMPLETED_EVENT
    from jiuwenswarm.server.runtime.agent_adapter.session_input import SessionInputGuard

    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old"),
        {"role": "assistant", "request_id": "old", "event_type": SESSION_REQUEST_COMPLETED_EVENT}, user("pending"),
        {"role": "assistant", "request_id": "pending", "event_type": SESSION_REQUEST_COMPLETED_EVENT}])
    engine = await save(stored, [UserMessage(content="old")])
    context = engine.get_context(session_id=stored.sid)
    agent = object()
    owner = SimpleNamespace(react_agent=agent, loop_session=stored.session,
        active_round=SimpleNamespace(work=SimpleNamespace(kind="user", request_id="pending")))
    callback = SimpleNamespace(agent=agent, session=stored.session, context=context,
        inputs=SimpleNamespace(source="query", parts=["admitted input"]), extra={})
    await SessionInputGuard(owner).on_user_message(callback)
    for _ in range(3):
        await engine.save_contexts(stored.session)
        await stored.session.commit()
        loaded = snapshots.load_checkpoint_snapshot(stored.sid, delegate.disk[snapshots.SNAPSHOT_KEY], delegate.disk["context"])
        assert loaded.cursor.offset == stored.path.stat().st_size
        assert not loaded.covered_requests
        assert not context.history_recovery_covered


@pytest.mark.asyncio
async def test_inherited_owner_does_not_capture_a_child_session(stored, monkeypatch):
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.single_agent import AgentCard
    from jiuwenswarm.runtime.context_checkpointer import OWNER_KEY

    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="parent")])
    child = create_agent_session(session_id=stored.sid + "-child", card=AgentCard(id="child", name="child"))
    await child.pre_run(inputs=None)
    child.update_state({OWNER_KEY: stored.session.get_state(OWNER_KEY), "child_data": "kept"})
    await child.commit()
    assert delegate.disk["child_data"] == "kept"
    assert snapshots.SNAPSHOT_KEY not in delegate.disk
    assert engine.get_context(session_id=stored.sid).get_messages()[0].content == "parent"


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_concurrent_commits_keep_frozen_window_and_order(stored, monkeypatch, explicit):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="initial")])
    entered, release = asyncio.Event(), asyncio.Event()
    original = delegate.post_agent_execute
    recorded = []

    async def delayed(session):
        if not recorded:
            recorded.append("entered")
            entered.set()
            await release.wait()
        await original(session)
        disk = copy.deepcopy(delegate.disk)
        loaded = snapshots.load_checkpoint_snapshot(stored.sid, disk[snapshots.SNAPSHOT_KEY], disk["context"])
        window = disk["context"]["default_context_id"]["messages"][0].content
        assert loaded.contexts["default_context_id"]["messages"][0].content == window
        recorded.append(window)

    monkeypatch.setattr(delegate, "post_agent_execute", delayed)
    context = engine.get_context(session_id=stored.sid)
    context.set_messages([UserMessage(content="first")])
    first = asyncio.create_task(snapshots.commit_context(context_engine=engine, session=stored.session)
                                if explicit else stored.session.commit())
    await asyncio.wait_for(entered.wait(), 5)
    context.set_messages([UserMessage(content="second")])
    await engine.save_contexts(stored.session)
    second = asyncio.create_task(stored.session.commit())
    await asyncio.sleep(0)
    assert not second.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert recorded == ["entered", "first", "second"]


@pytest.mark.asyncio
async def test_cancelled_commit_preserves_committed_reference_and_releases_lock(stored, monkeypatch):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old")])
    engine = await save(stored, [UserMessage(content="committed")])
    previous = copy.deepcopy(delegate.disk)
    entered = asyncio.Event()
    original = delegate.post_agent_execute

    async def blocked(session):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(delegate, "post_agent_execute", blocked)
    engine.get_context(session_id=stored.sid).set_messages([UserMessage(content="not yet committed")])
    task = asyncio.create_task(stored.session.commit())
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert delegate.disk == previous
    assert stored.session.get_state(snapshots.SNAPSHOT_KEY) == previous[snapshots.SNAPSHOT_KEY]
    monkeypatch.setattr(delegate, "post_agent_execute", original)
    await asyncio.wait_for(stored.session.commit(), 5)
    assert delegate.disk["context"]["default_context_id"]["messages"][0].content == "not yet committed"


@pytest.fixture
def open_checkpoint(stored, tmp_path):
    """Every entry opens an independent SQLite backend, including its step cache."""
    from openjiuwen.core.session.agent import create_agent_session
    from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointerProvider
    from openjiuwen.core.single_agent import AgentCard

    @asynccontextmanager
    async def open_session():
        backend = await PersistenceCheckpointerProvider().create({
            "db_type": "sqlite", "db_path": str(tmp_path / "restart"),
        })
        try:
            session = create_agent_session(
                session_id=stored.sid, card=AgentCard(id="member", name="member"),
                checkpointer=ContextCheckpointer(backend), close_stream_on_post_run=False,
            )
            await session.pre_run(inputs=None)
            yield session, backend
        finally:
            await backend._kv_store.engine.dispose()

    return open_session


@pytest.mark.asyncio
async def test_reopen_sqlite_before_final_commit_resumes_native_step_once(stored, open_checkpoint, monkeypatch):
    stored.write([user("old", "question"), user("queued", "next question")])
    async with open_checkpoint() as (session, writer):
        engine = ContextEngine()
        await engine.create_context(session=session, history_messages=[UserMessage(content="question")])
        context = engine.get_context(session_id=stored.sid)
        context.history_recovery_covered = {"old"}
        bind_context_checkpoint(engine, session)
        assert session.checkpointer().delegate is writer
        assert session.begin_agent_steps() is None
        await engine.save_contexts(session)
        with monkeypatch.context() as patch:
            def unexpected_scan(*args, **kwargs):
                pytest.fail("first native step tried to read Swarm history")
            patch.setattr(snapshots, "_history_boundary", unexpected_scan)
            await session.save_agent_step(iteration=0, query="question")
        await context.add_messages([
            AssistantMessage(content="", tool_calls=[{"id": "tc", "name": "read", "arguments": "{}",
                                                      "type": "function"}]),
            ToolMessage(content="tool result", tool_call_id="tc"),
        ])
        await engine.save_contexts(session)
        # No new admitted input, so only the Core delta should be written.
        with monkeypatch.context() as patch:
            def unexpected_scan(*args, **kwargs):
                pytest.fail("second tool step reread the history")
            patch.setattr(snapshots, "_history_boundary", unexpected_scan)
            await session.save_agent_step(iteration=1, query="question")
        keys = await writer._kv_store.get_by_prefix(stored.sid + ":")
        assert len(keys) == 2 and all(":agent-step:" in key for key in keys)

    # Simulate death before end_agent_steps or post_run. Reopen without the writer's step cache.
    with stored.path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(final("old", "late output")) + "\n")
    async with open_checkpoint() as (recovered, reader):
        resume = recovered.peek_agent_step_resume()
        assert resume is not None and (resume.iteration, resume.query) == (1, "question")
        restored = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=restored, session=recovered, processors=[], before_request_id=None,
        )
        messages = restored.get_context(session_id=stored.sid).get_messages()
        assert [m.content for m in messages] == ["question", "", "tool result", "next question"]
        assert messages[1].tool_calls[0].id == messages[2].tool_call_id == "tc"
        assert recovered.begin_agent_steps() == resume
        bind_context_checkpoint(restored, recovered)
        await restored.save_contexts(recovered)
        await recovered.end_agent_steps(interrupted=False)
        await recovered.post_run()
        assert not await reader._kv_store.get_by_prefix(stored.sid + ":agent-step:")
        assert not snapshots.snapshot_directory(stored.sid).exists()


@pytest.mark.asyncio
async def test_input_admission_survives_native_step_without_swarm_commit(stored, open_checkpoint):
    from jiuwenswarm.server.runtime.agent_adapter.session_input import SessionInputGuard

    stored.write([user("first", "query"), user("queued", "later")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session)
        bind_context_checkpoint(engine, session)
        agent = object()
        owner = SimpleNamespace(react_agent=agent, loop_session=session,
            active_round=SimpleNamespace(work=SimpleNamespace(kind="user", request_id="first")))
        callback = SimpleNamespace(agent=agent, session=session, context=context,
            inputs=SimpleNamespace(source="query", parts=["query"]), extra={})
        await SessionInputGuard(owner).on_user_message(callback)
        await context.add_messages([UserMessage(content="query")])
        assert not await backend._kv_store.get_by_prefix(stored.sid + ":")
        session.begin_agent_steps()
        await engine.save_contexts(session)
        await session.save_agent_step(iteration=0, query="query")
    async with open_checkpoint() as (recovered, _):
        assert recovered.peek_agent_step_resume().query == "query"
        engine = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=engine, session=recovered, processors=[], before_request_id=None,
        )
        assert [m.content for m in engine.get_context(session_id=stored.sid).get_messages()] == ["query", "later"]


@pytest.mark.asyncio
async def test_first_step_after_legacy_restore_uses_new_native_window(stored, open_checkpoint):
    from tests.unit_tests.test_context_snapshots import install_legacy_checkpoint

    stored.write([user("old", "saved")])
    await save(stored, [UserMessage(content="old")])
    reference, path = install_legacy_checkpoint(stored)
    original = path.read_bytes()
    async with open_checkpoint() as (session, backend):
        session.update_state({snapshots.SNAPSHOT_KEY: reference})
        engine = ContextEngine()
        bind_context_checkpoint(engine, session)
        assert await snapshots.restore_checkpoint_context(
            context_engine=engine, session=session, processors=[], before_request_id=None,
        )
        assert not await backend._kv_store.get_by_prefix(stored.sid + ":")
        session.begin_agent_steps()
        context = engine.get_context(session_id=stored.sid)
        await context.add_messages([AssistantMessage(content="new result")])
        await engine.save_contexts(session)
        await session.save_agent_step(iteration=0, query="saved")
    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=engine, session=session, processors=[], before_request_id=None,
        )
        assert [m.content for m in engine.get_context(session_id=stored.sid).get_messages()] == ["saved", "new result"]
        assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_native_resume_before_host_warmup_keeps_prior_boundary(stored, monkeypatch):
    _, delegate = await native_session(stored, monkeypatch)
    stored.write([user("old"), user("queued")])
    await save(stored, [UserMessage(content="old")])
    previous = delegate.disk[snapshots.SNAPSHOT_KEY]
    engine = ContextEngine()
    context = await engine.create_context(session=stored.session)
    bind_context_checkpoint(engine, stored.session)
    await stored.session.commit()
    assert delegate.disk[snapshots.SNAPSHOT_KEY] == previous
    assert context.history_recovery_cursor.offset == previous["source"]["offset"] > 0
    assert context.history_recovery_covered == {"old"}


@pytest.mark.asyncio
async def test_failed_step_does_not_advance_cursor_and_retry_covers_the_input(stored, monkeypatch):
    _, backend = await native_session(stored, monkeypatch)
    stored.write([user("old"), user("new")])
    engine = await save(stored, [UserMessage(content="old")])
    context = engine.get_context(session_id=stored.sid)
    previous = context.history_recovery_cursor
    await context.add_messages([UserMessage(content="new", metadata={"jiuwenswarm_request_ids": ["new"]})])
    await engine.save_contexts(stored.session)

    async def fail(*args, **kwargs):
        raise OSError("step failed")

    with monkeypatch.context() as patch:
        patch.setattr(backend, "save_agent_step", fail)
        with pytest.raises(OSError, match="step failed"):
            await stored.session.save_agent_step(iteration=0)
    assert context.history_recovery_cursor == previous
    assert "new" not in context.history_recovery_recorded_ids
    assert stored.session.get_state(snapshots.SNAPSHOT_KEY) == backend.disk[snapshots.SNAPSHOT_KEY]
    await stored.session.commit()
    assert backend.disk[snapshots.SNAPSHOT_KEY]["source"]["offset"] == stored.path.stat().st_size


async def _seed_cold_dispatch(open_checkpoint, source):
    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        if source == "checkpoint":
            assert await snapshots.commit_context(context_engine=engine, session=session, consumed_request_ids={"old"})
        else:
            # A native-only window forces warmup to rebuild the prefix from history.
            await engine.save_contexts(session)
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["checkpoint", "history"])
@pytest.mark.parametrize("already_synced", [False, True])
async def test_cold_dispatch_keeps_input_before_first_step(
    stored, open_checkpoint, monkeypatch, source, already_synced,
):
    from jiuwenswarm.agents.harness.common.session_ops_service import warmup_session_context
    from jiuwenswarm.observability.turn import SessionTurnTracker

    stored.write([user("old", "first"), user("live", "second"), user("queued", "third")])
    await _seed_cold_dispatch(open_checkpoint, source)

    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        host = SimpleNamespace(_loop_session=session, react_agent=SimpleNamespace(context_engine=engine))
        assert await warmup_session_context(deep_agent=host, session_id=stored.sid, history_before_request_id="live")
        tracker = SessionTurnTracker()
        tracker.resolve(session, continues_turn=False)
        session.begin_agent_steps()
        context = engine.get_context(session_id=stored.sid)
        context.history_recovery_covered.add("live")
        snapshots.stage_history_inputs(session, {"live"})
        await context.add_messages([UserMessage(content="second")])
        if already_synced:
            await engine.save_contexts(session)

            async def unexpected_save(*args, **kwargs):
                pytest.fail("Cold dispatch reinstalled an up-to-date Core window")

            monkeypatch.setattr(engine, "save_contexts", unexpected_save)
        await tracker.sync(session)

    # The worker exits before the first step. Replay only the queued input.
    async with open_checkpoint() as (session, _):
        messages = session.get_state("context")["default_context_id"]["messages"]
        assert [m.content for m in messages] == ["first", "second"]
        restored = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=restored, session=session, processors=[], before_request_id=None,
        )
        context = restored.get_context(session_id=stored.sid)
        assert [m.content for m in context.get_messages()] == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_cold_dispatch_preserves_newer_session_without_host_edits(stored, open_checkpoint):
    from jiuwenswarm.agents.harness.common.session_ops_service import warmup_session_context

    stored.write([user("old", "first")])
    await _seed_cold_dispatch(open_checkpoint, "checkpoint")

    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        host = SimpleNamespace(_loop_session=session, react_agent=SimpleNamespace(context_engine=engine))
        assert await warmup_session_context(deep_agent=host, session_id=stored.sid)

        # A Core save replaces the installed window while the original engine stays unchanged.
        writer = ContextEngine()
        context = await writer.create_context(session=session)
        await context.add_messages([AssistantMessage(content="newer")])
        await writer.save_contexts(session)
        await session.commit()

    async with open_checkpoint() as (session, _):
        messages = session.get_state("context")["default_context_id"]["messages"]
        assert [m.content for m in messages] == ["first", "newer"]


@pytest.mark.asyncio
async def test_warmup_replaces_native_only_state_before_dispatch(stored, open_checkpoint):
    from jiuwenswarm.agents.harness.common.session_ops_service import warmup_session_context
    from jiuwenswarm.observability.turn import SessionTurnTracker

    stored.write([user("a", "first"), final("a", "answer"), user("b", "second"), user("live")])
    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        await engine.save_contexts(session)
        await session.commit()
    expected = ["first", "answer", "second"]
    async with open_checkpoint() as (session, _):
        assert session.get_state(snapshots.SNAPSHOT_KEY) is None
        engine = ContextEngine()
        host = SimpleNamespace(_loop_session=session, react_agent=SimpleNamespace(context_engine=engine))
        assert await warmup_session_context(deep_agent=host, session_id=stored.sid, history_before_request_id="live")
        assert [m.content for m in engine.get_context(session_id=stored.sid).get_messages()] == expected
        tracker = SessionTurnTracker()
        tracker.resolve(session, continues_turn=False)
        await tracker.sync(session)
        reloaded = await engine.create_context(session=session)
        assert [m.content for m in reloaded.get_messages()] == expected
    async with open_checkpoint() as (session, _):
        restored = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=restored, session=session, processors=[], before_request_id="live",
        )
        assert [m.content for m in restored.get_context(session_id=stored.sid).get_messages()] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("install_second", [False, True])
async def test_commit_interrupt_freezes_state_before_core_waits_for_writer(
    stored, open_checkpoint, monkeypatch, install_second,
):
    stored.write([user("a", "first"), user("b", "second")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        context.history_recovery_covered = {"a"}
        bind_context_checkpoint(engine, session)
        session.update_state({"approval": {"pending": "first"}})
        await engine.save_contexts(session)
        session.begin_agent_steps()
        original = backend.interrupt_agent_execute

        async def delayed_interrupt(native):
            # Another input arrives after Swarm prepares the boundary but before Core reads the state.
            context.history_recovery_covered.add("b")
            snapshots.stage_history_inputs(session, {"b"})
            session.update_state({"approval": {"pending": "second"}})
            if install_second:
                await context.add_messages([UserMessage(content="second")])
                await engine.save_contexts(session)
            return await original(native)

        monkeypatch.setattr(backend, "interrupt_agent_execute", delayed_interrupt)
        await session.commit_interrupt()
        assert session.get_state("approval")["pending"] == "second"
        assert "b" in session.get_state(snapshots.SNAPSHOT_KEY)["covered_requests"]

    async with open_checkpoint() as (session, _):
        saved = session.get_state("context")["default_context_id"]["messages"]
        assert [message.content for message in saved] == ["first"]
        assert "b" not in session.get_state(snapshots.SNAPSHOT_KEY)["covered_requests"]
        restored = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=restored, session=session, processors=[], before_request_id=None,
        )
        messages = restored.get_context(session_id=stored.sid).get_messages()
        assert [message.content for message in messages] == ["first", "second"]
        assert session.get_state("approval")["pending"] == "first"


@pytest.mark.asyncio
async def test_interrupt_blob_and_step_use_same_state_during_concurrent_input(stored, open_checkpoint, monkeypatch):
    stored.write([user("a", "first")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        context.history_recovery_covered = {"a"}
        bind_context_checkpoint(engine, session)
        session.update_state({"approval": {"pending": "first"}})
        await engine.save_contexts(session)
        session.begin_agent_steps()
        await session.end_agent_steps(interrupted=True)
        entered, release = asyncio.Event(), asyncio.Event()
        original = backend._kv_store.set

        async def delayed(*args, **kwargs):
            result = await original(*args, **kwargs)
            entered.set()
            await release.wait()
            return result

        monkeypatch.setattr(backend._kv_store, "set", delayed)
        commit = asyncio.create_task(session.commit())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            with stored.path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(user("b", "second")) + "\n")
            context.history_recovery_covered.add("b")
            await context.add_messages([UserMessage(content="second")])
            session.update_state({"approval": {"pending": "second"}})
            await engine.save_contexts(session)
        finally:
            release.set()
            await asyncio.wait_for(commit, 5)
        assert session.get_state("approval")["pending"] == "second"
        assert context.history_recovery_covered == {"a", "b"}
    async with open_checkpoint() as (session, _):
        assert session.get_state("approval")["pending"] == "first"
        assert [m.content for m in session.get_state("context")["default_context_id"]["messages"]] == ["first"]
        restored = ContextEngine()
        assert await snapshots.restore_checkpoint_context(
            context_engine=restored, session=session, processors=[], before_request_id=None,
        )
        assert [m.content for m in restored.get_context(session_id=stored.sid).get_messages()] == ["first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [True, False])
async def test_native_close_is_independent_of_swarm_history_errors(
    stored, open_checkpoint, monkeypatch, interrupted,
):
    stored.write([user("a", "first"), user("b", "second")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        context.history_recovery_covered = {"a"}
        bind_context_checkpoint(engine, session)
        session.begin_agent_steps()
        await engine.save_contexts(session)
        await session.save_agent_step(iteration=0, query="first")
        context.history_recovery_covered.add("b")
        await context.add_messages([UserMessage(content="second"), AssistantMessage(content="done")])
        await engine.save_contexts(session)
        session.update_state({"phase": "second"})

        def fail(*args, **kwargs):
            raise OSError("temporary history error")

        with monkeypatch.context() as patch:
            patch.setattr(snapshots, "_history_boundary", fail)
            # Core closes the step exactly once even while Swarm history is unavailable.
            await session.end_agent_steps(interrupted=interrupted)
            with pytest.raises(OSError, match="temporary history error"):
                await session.commit()

        async def unexpected_close(*args, **kwargs):
            pytest.fail("Swarm tried to close a Core step during commit")

        monkeypatch.setattr(backend, "end_agent_steps", unexpected_close)
        await session.commit()
        assert not await backend._kv_store.get_by_prefix(stored.sid + ":agent-step:")
    async with open_checkpoint() as (session, _):
        assert session.peek_agent_step_resume() is None
        assert session.get_state("phase") == "second"
        assert [m.content for m in session.get_state("context")["default_context_id"]["messages"]] == [
            "first", "second", "done",
        ]


@pytest.mark.asyncio
async def test_failed_history_commit_does_not_settle_a_new_active_round(stored, open_checkpoint, monkeypatch):
    stored.write([user("a"), user("b")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[UserMessage(content="first")])
        context.history_recovery_covered = {"a"}
        bind_context_checkpoint(engine, session)
        session.begin_agent_steps()
        await engine.save_contexts(session)
        await session.save_agent_step(iteration=0, query="first")
        context.history_recovery_covered.add("b")

        def fail(*args, **kwargs):
            raise OSError("history unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(snapshots, "_history_boundary", fail)
            await session.end_agent_steps(interrupted=False)
            with pytest.raises(OSError, match="history unavailable"):
                await session.commit()
        session.begin_agent_steps()
        await context.add_messages([UserMessage(content="second")])
        await engine.save_contexts(session)
        await session.save_agent_step(iteration=0, query="second")
        await session.commit()
        assert await backend._kv_store.get_by_prefix(stored.sid + ":agent-step:")
        await session.end_agent_steps(interrupted=False)
        await session.post_run()
        assert not await backend._kv_store.get_by_prefix(stored.sid + ":agent-step:")


@pytest.mark.asyncio
async def test_native_steps_and_post_reuse_installed_messages(stored, open_checkpoint, monkeypatch):
    from openjiuwen.core.session.state.base import GLOBAL_STATE_KEY

    stored.write([user("a")])
    async with open_checkpoint() as (session, backend):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[UserMessage(content="x" * 270000)])
        context.history_recovery_covered = {"a"}
        bind_context_checkpoint(engine, session)
        session.begin_agent_steps()
        await engine.save_contexts(session)

        def unexpected_save(*args, **kwargs):
            pytest.fail("Swarm reinstalled the Core window during a native step or post")

        def messages(native):
            state = native.state().get_state(copied=False)[GLOBAL_STATE_KEY]
            return state["context"]["default_context_id"]["messages"]

        installed = messages(session._inner)
        original = backend.post_agent_execute

        async def check_post(native):
            assert messages(native) is installed
            await original(native)

        monkeypatch.setattr(engine, "save_contexts", unexpected_save)
        monkeypatch.setattr(backend, "post_agent_execute", check_post)
        await session.save_agent_step(iteration=0, query="first")
        await session.end_agent_steps(interrupted=False)
        await session.post_run()
        assert not snapshots.snapshot_directory(stored.sid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["team", "native", "manual"])
async def test_cold_commit_remembers_completed_requests_and_tracks_new_messages(stored, open_checkpoint, mode):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, ToolInterruptionState, ToolInterruptEntry

    from jiuwenswarm.common.schema.message import SESSION_REQUEST_COMPLETED_EVENT
    from jiuwenswarm.server.runtime.agent_adapter import permission_continuation, team_permission_recovery

    stored.write([user("a"), {"role": "assistant", "request_id": "a", "event_type": SESSION_REQUEST_COMPLETED_EVENT}])
    async with open_checkpoint() as (session, _):
        engine = ContextEngine()
        context = await engine.create_context(session=session, history_messages=[
            UserMessage(content="first", metadata={"jiuwenswarm_request_ids": ["a"]}),
        ])
        bind_context_checkpoint(engine, session)
        if mode == "team":
            call = ToolCall(id="pending", type="function", name="read", arguments="{}")
            assistant = AssistantMessage(content="", tool_calls=[call])
            owner = permission_continuation.JiuwenSwarmPermissionInterruptRail
            request = InterruptRequest(interrupt_id="test", interrupt_kind="permission",
                                       interrupt_owner=owner.__module__ + "." + owner.__qualname__)
            entry = ToolInterruptEntry(tool_call=call, paused_call=call, interrupt_requests={call.id: request})
            session.update_state({INTERRUPTION_KEY: ToolInterruptionState(
                ai_message=assistant, iteration=1, interrupted_tools={call.id: entry},
            )})
            await context.add_messages([assistant])
        await engine.save_contexts(session)
        await session.commit()
        assert not session.get_state(snapshots.SNAPSHOT_KEY)["covered_requests"]
    async with open_checkpoint() as (session, _):
        if mode == "team":
            await team_permission_recovery._discard_checkpoint(session, stored.sid)
            assert not session.get_state(INTERRUPTION_KEY)
        else:
            engine = ContextEngine()
            context = await engine.create_context(session=session)
            bind_context_checkpoint(engine, session)
            await context.add_messages([UserMessage(content="new", metadata={"jiuwenswarm_request_ids": ["new"]})])
            if mode == "manual":
                await engine.save_contexts(session)
                await snapshots.commit_context(context_engine=engine, session=session)
            else:
                await session.commit()
    async with open_checkpoint() as (session, _):
        assert session.get_state(snapshots.SNAPSHOT_KEY)["covered_requests"] == ([] if mode == "team" else ["new"])
        assert not snapshots.snapshot_directory(stored.sid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
async def test_context_replaced_during_history_read_is_retryable(stored, monkeypatch, manual):
    _, backend = await native_session(stored, monkeypatch)
    stored.write([user("old"), user("new")])
    engine = await save(stored, [UserMessage(content="old")])
    previous = copy.deepcopy(backend.disk)
    context = engine.get_context(session_id=stored.sid)
    original = snapshots.run_history_io

    async def read_and_replace(*args, **kwargs):
        result = await original(*args, **kwargs)
        await context.add_messages([UserMessage(content="new", metadata={"jiuwenswarm_request_ids": ["new"]})])
        await engine.save_contexts(stored.session)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "run_history_io", read_and_replace)
        with pytest.raises(HistoryReplayError, match="native context changed"):
            if manual:
                await snapshots.commit_context(context_engine=engine, session=stored.session)
            else:
                await stored.session.commit()
    assert backend.disk == previous
    assert stored.session.get_state(snapshots.SNAPSHOT_KEY) == previous[snapshots.SNAPSHOT_KEY]
    assert [m.content for m in stored.session.get_state("context")["default_context_id"]["messages"]] == ["old", "new"]
    await stored.session.commit()
    assert backend.disk[snapshots.SNAPSHOT_KEY]["source"]["offset"] == stored.path.stat().st_size
