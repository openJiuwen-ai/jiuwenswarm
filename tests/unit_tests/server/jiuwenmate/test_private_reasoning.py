"""Private Web reasoning observes native chunks without changing core or group streams."""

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
