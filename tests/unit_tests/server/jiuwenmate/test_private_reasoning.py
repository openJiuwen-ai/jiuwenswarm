"""Private Web reasoning observes native chunks without changing core or group streams."""

import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest
from openjiuwen.harness.persistent_agent.execution import entries

from jiuwenswarm.server.jiuwenmate.execution_repository import ExecutionRepository


@pytest.mark.asyncio
@pytest.mark.parametrize("as_dict", [False, True])
async def test_private_reasoning_streams_separately_and_survives_repository_reopen(
    monkeypatch,
    tmp_path,
    as_dict,
):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import attach_private_reasoning, install_private_reasoning

    chunks = [SimpleNamespace(type=kind, payload={"content": text}) for kind, text in [
        ("llm_reasoning", "先分析"), ("llm_reasoning", "地图规则"),
        ("llm_output", "开始实现"), ("llm_reasoning", "检查边界"),
    ]]
    if as_dict:
        chunks = [vars(chunk) for chunk in chunks]

    async def stream(agent, inputs, *, context, stream_modes=None):
        for chunk in chunks:
            yield chunk

    monkeypatch.setattr(entries, "stream_bound", stream)
    monkeypatch.delattr(entries, "_chunk_parts")
    install_private_reasoning()
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", session_id="session", request_id="request", execution_id="execution")
    context = SimpleNamespace(execution=execution, extras={})
    pushed = []
    attach_private_reasoning(context, repository, pushed.append)
    received = [chunk async for chunk in entries.stream_bound(None, None, context=context)]

    assert received == chunks
    assert [event.text for event in pushed if event.kind == "reasoning"] == ["先分析", "地图规则", "检查边界"]
    assert [event.kind for event in pushed] == ["reasoning", "reasoning", "reasoning_end", "reasoning", "reasoning_end"]
    rows = ExecutionRepository(repository.db_path).private_reasoning("local", "request")
    assert [row["text"] for row in rows] == ["先分析地图规则", "检查边界"]
    assert all(row["closed"] for row in rows)
    assert rows[0]["segment_id"] != rows[1]["segment_id"]
    assert repository.private_reasoning("another-namespace", "request") == []
    assert repository.private_reasoning("local", "another-request") == []


@pytest.mark.asyncio
async def test_native_group_stream_without_private_capture_is_unchanged(monkeypatch, tmp_path):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import install_private_reasoning

    chunk = SimpleNamespace(type="llm_reasoning", payload={"content": "group internal reasoning"})

    async def stream(agent, inputs, *, context, stream_modes=None):
        yield chunk

    monkeypatch.setattr(entries, "stream_bound", stream)
    install_private_reasoning()
    context = SimpleNamespace(extras={})
    assert [item async for item in entries.stream_bound(None, None, context=context)] == [chunk]
    assert ExecutionRepository(tmp_path / "agents.sqlite3").private_reasoning("local", "request") == []


@pytest.mark.asyncio
async def test_interrupted_native_stream_closes_private_reasoning(monkeypatch, tmp_path):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import attach_private_reasoning, install_private_reasoning

    async def stream(agent, inputs, *, context, stream_modes=None):
        yield SimpleNamespace(type="llm_reasoning", payload={"content": "未完成的分析"})
        raise RuntimeError("provider disconnected")

    monkeypatch.setattr(entries, "stream_bound", stream)
    install_private_reasoning()
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", session_id="session", request_id="request", execution_id="execution")
    context = SimpleNamespace(execution=execution, extras={})
    attach_private_reasoning(context, repository, lambda event: None)
    with pytest.raises(RuntimeError, match="provider disconnected"):
        async for _ in entries.stream_bound(None, None, context=context):
            pass
    assert repository.private_reasoning("local", "request")[0]["closed"] is True


@pytest.mark.asyncio
async def test_cancelled_native_stream_flushes_private_reasoning_before_exiting(monkeypatch, tmp_path):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import attach_private_reasoning, install_private_reasoning

    waiting = asyncio.Event()

    async def stream(agent, inputs, *, context, stream_modes=None):
        yield SimpleNamespace(type="llm_reasoning", payload={"content": "尚未结束的分析"})
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(entries, "stream_bound", stream)
    install_private_reasoning()
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    context = SimpleNamespace(execution=execution, extras={})
    pushed = []
    attach_private_reasoning(context, repository, pushed.append)

    async def consume():
        async for _ in entries.stream_bound(None, None, context=context):
            pass

    consuming = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(waiting.wait(), timeout=2)
    finally:
        consuming.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consuming

    row = ExecutionRepository(repository.db_path).private_reasoning("local", "request")[0]
    assert row["text"] == "尚未结束的分析"
    assert row["closed"] is True
    assert [event.kind for event in pushed] == ["reasoning", "reasoning_end"]


@pytest.mark.asyncio
async def test_display_failures_do_not_interrupt_the_native_answer(monkeypatch, tmp_path):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import attach_private_reasoning, install_private_reasoning

    chunks = [SimpleNamespace(type="llm_reasoning", payload={"content": "分析"}),
              SimpleNamespace(type="llm_output", payload={"content": "正常回复"})]

    async def stream(agent, inputs, *, context, stream_modes=None):
        for chunk in chunks:
            yield chunk

    def fail_save(*args):
        raise OSError("display storage unavailable")

    def fail_observer(event):
        raise RuntimeError("display subscriber unavailable")

    monkeypatch.setattr(entries, "stream_bound", stream)
    install_private_reasoning()
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    monkeypatch.setattr(repository, "save_private_reasoning", fail_save)
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", session_id="session", request_id="request", execution_id="execution")
    context = SimpleNamespace(execution=execution, extras={})
    attach_private_reasoning(context, repository, fail_observer)
    assert [chunk async for chunk in entries.stream_bound(None, None, context=context)] == chunks


@pytest.mark.asyncio
async def test_reasoning_offsets_use_browser_utf16_units(tmp_path):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import PrivateReasoningCapture

    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", session_id="session", request_id="request", execution_id="execution")
    pushed = []
    capture = PrivateReasoningCapture(repository, execution, pushed.append)
    await capture.observe("llm_reasoning", {"content": "🧠"})
    await capture.observe("llm_reasoning", {"content": "检查规则"})
    await capture.close()
    assert [event.offset for event in pushed] == [0, 2, 6]
    assert repository.private_reasoning("local", "request")[0]["text"] == "🧠检查规则"


@pytest.mark.asyncio
async def test_a_display_boundary_failure_does_not_replace_the_model_result():
    from jiuwenswarm.server.jiuwenmate.private_reasoning import PrivateReasoningBoundaryRail

    async def unavailable(chunk):
        raise OSError("display queue closed")

    context = SimpleNamespace(session=SimpleNamespace(write_stream=unavailable))
    rail = PrivateReasoningBoundaryRail()
    await rail.after_model_call(context)
    await rail.on_model_exception(context)


@pytest.mark.asyncio
async def test_reasoning_end_uses_the_actual_close_time_for_personal_timeline_settling(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate import private_reasoning

    clock = {"now": 1700000000.0}
    monkeypatch.setattr(private_reasoning, "time", SimpleNamespace(time=lambda: clock["now"]))
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    pushed = []
    capture = private_reasoning.PrivateReasoningCapture(repository, execution, pushed.append)
    await capture.observe("llm_reasoning", {"content": "检查规则"})
    clock["now"] += 5
    await capture.close()
    assert pushed[-1].started_at == 1700000000000
    assert pushed[-1].updated_at == 1700000005000
    assert repository.private_reasoning("local", "request")[0]["updated_at"] == 1700000005000


@pytest.mark.asyncio
async def test_reasoning_burst_pushes_each_fragment_but_saves_one_final_snapshot(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import PrivateReasoningCapture

    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    save = repository.save_private_reasoning
    snapshots = []

    def record_save(namespace_id, request_id, segment):
        snapshots.append(segment)
        save(namespace_id, request_id, segment)

    monkeypatch.setattr(repository, "save_private_reasoning", record_save)
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    pushed = []
    capture = PrivateReasoningCapture(repository, execution, pushed.append)
    try:
        for _ in range(200):
            await capture.observe("llm_reasoning", {"content": "字"})
        assert [event.text for event in pushed] == ["字"] * 200
        assert snapshots == []
    finally:
        await capture.close()

    assert len(snapshots) == 1
    rows = ExecutionRepository(repository.db_path).private_reasoning("local", "request")
    assert rows[0]["text"] == "字" * 200
    assert rows[0]["closed"] is True
    assert rows[0]["seq"] == 201
    await capture.close()
    assert len(snapshots) == 1


@pytest.mark.asyncio
async def test_reasoning_snapshot_is_saved_during_a_model_pause(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import PrivateReasoningCapture

    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    save = repository.save_private_reasoning
    loop = asyncio.get_running_loop()
    saved = asyncio.Event()
    snapshots = []

    def record_save(namespace_id, request_id, segment):
        save(namespace_id, request_id, segment)
        snapshots.append(segment)
        loop.call_soon_threadsafe(saved.set)

    monkeypatch.setattr(repository, "save_private_reasoning", record_save)
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    capture = PrivateReasoningCapture(repository, execution, None)
    try:
        await capture.observe("llm_reasoning", {"content": "先分析"})
        await capture.observe("llm_reasoning", {"content": "地图规则"})
        await asyncio.wait_for(saved.wait(), timeout=2)
        assert len(snapshots) == 1
        row = repository.private_reasoning("local", "request")[0]
        assert row["text"] == "先分析地图规则"
        assert row["closed"] is False
    finally:
        await capture.close()

    assert len(snapshots) == 2
    assert repository.private_reasoning("local", "request")[0]["closed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_close", [False, True])
async def test_slow_snapshot_does_not_delay_pushes_and_close_flushes_the_latest_text(
    tmp_path, monkeypatch, cancel_close,
):
    from jiuwenswarm.server.jiuwenmate.private_reasoning import PrivateReasoningCapture

    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    save = repository.save_private_reasoning
    loop = asyncio.get_running_loop()
    saving = asyncio.Event()
    release = threading.Event()
    snapshots = []

    def slow_save(namespace_id, request_id, segment):
        snapshots.append(segment)
        if len(snapshots) == 1:
            loop.call_soon_threadsafe(saving.set)
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release the first snapshot")
        save(namespace_id, request_id, segment)

    monkeypatch.setattr(repository, "save_private_reasoning", slow_save)
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    pushed = []
    capture = PrivateReasoningCapture(repository, execution, pushed.append)
    observing = asyncio.create_task(capture.observe("llm_reasoning", {"content": "先分析"}))
    closing = None
    try:
        await asyncio.wait_for(saving.wait(), timeout=2)
        assert observing.done()
        await observing
        await asyncio.wait_for(capture.observe("llm_reasoning", {"content": "地图规则"}), timeout=1)
        assert [event.text for event in pushed] == ["先分析", "地图规则"]
        closing = asyncio.create_task(capture.close())
        await asyncio.sleep(0)
        assert pushed[-1].kind == "reasoning_end"
        assert not closing.done()
        if cancel_close:
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
    finally:
        release.set()
        await observing
        if closing is not None:
            if cancel_close:
                with pytest.raises(asyncio.CancelledError):
                    await closing
            else:
                await closing
        await capture.close()

    assert len(snapshots) == 2
    assert snapshots[0]["text"] == "先分析"
    assert snapshots[0]["closed"] is False
    row = ExecutionRepository(repository.db_path).private_reasoning("local", "request")[0]
    assert row["text"] == "先分析地图规则"
    assert row["closed"] is True
    assert row["seq"] == 3


@pytest.mark.asyncio
async def test_failed_background_snapshot_does_not_prevent_the_final_save(tmp_path, monkeypatch, caplog):
    from jiuwenswarm.server.jiuwenmate import private_reasoning

    caplog.set_level(logging.WARNING, logger=private_reasoning.logger.name)
    repository = ExecutionRepository(tmp_path / "agents.sqlite3")
    save = repository.save_private_reasoning
    loop = asyncio.get_running_loop()
    attempted = asyncio.Event()

    def fail_open_snapshot(namespace_id, request_id, segment):
        if not segment["closed"]:
            loop.call_soon_threadsafe(attempted.set)
            raise OSError("display storage temporarily unavailable")
        save(namespace_id, request_id, segment)

    monkeypatch.setattr(repository, "save_private_reasoning", fail_open_snapshot)
    execution = SimpleNamespace(namespace_id="local", agent_id="employee", request_id="request", execution_id="execution")
    pushed = []
    capture = private_reasoning.PrivateReasoningCapture(repository, execution, pushed.append)
    try:
        await capture.observe("llm_reasoning", {"content": "检查规则"})
        await asyncio.wait_for(attempted.wait(), timeout=2)
        assert [event.text for event in pushed] == ["检查规则"]
    finally:
        await capture.close()

    assert "private reasoning save failed" in caplog.text
    row = repository.private_reasoning("local", "request")[0]
    assert row["text"] == "检查规则"
    assert row["closed"] is True
