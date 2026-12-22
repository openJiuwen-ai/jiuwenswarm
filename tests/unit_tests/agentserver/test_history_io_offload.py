import asyncio
import threading

import pytest

from jiuwenswarm.server.runtime.session.history_io import (
    run_history_io as _run_history_io, run_stream_parser,
)


@pytest.mark.asyncio
async def test_history_backpressure_does_not_block_event_loop():
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    def write():
        assert threading.get_ident() != loop_thread
        entered.set()
        assert release.wait(3)
        return "written"
    task = asyncio.create_task(_run_history_io(write))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        # An unrelated request must finish before the blocked write is released.
        await asyncio.wait_for(asyncio.sleep(0), timeout=0.5)
        assert not task.done()
    finally:
        release.set()
    assert await task == "written"


@pytest.mark.asyncio
async def test_cancellation_drains_running_write_before_next_boundary():
    entered, release = threading.Event(), threading.Event()
    records = []
    def write():
        entered.set()
        assert release.wait(3)
        records.append("first")
    task = asyncio.create_task(_run_history_io(write))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _run_history_io(records.append, "cleanup")
    assert records == ["first", "cleanup"]


@pytest.mark.asyncio
async def test_subagent_parser_persistence_runs_off_loop(monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    loop_thread = threading.get_ident()
    recorded = []
    def append(**kwargs):
        assert threading.get_ident() != loop_thread
        recorded.append(kwargs)
    monkeypatch.setattr(interface_deep, "append_history_record", append)
    chunk = SimpleNamespace(type="subagent_message", payload={"subagent_message": {
        "parent_session_id": "parent", "subagent_id": "child", "seq": 1,
        "content": "done", "role": "assistant", "event_type": "chat.final",
    }})
    await run_stream_parser(interface_deep.JiuWenSwarmDeepAdapter._parse_stream_chunk, chunk)
    assert len(recorded) == 1
    assert recorded[0]["subagent_id"] == "child"


@pytest.mark.asyncio
async def test_plain_token_parser_does_not_dispatch_a_thread():
    from types import SimpleNamespace
    loop_thread = threading.get_ident()
    def parse(chunk):
        assert threading.get_ident() == loop_thread
        return chunk.payload
    assert await run_stream_parser(parse, SimpleNamespace(type="llm_output", payload="hello")) == "hello"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_eval_process_history_filter(monkeypatch, enabled):
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.runtime.session import history_events, history_io, session_history

    append = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(history_events, "try_append_platform_history", append)
    monkeypatch.setattr(history_io, "_SKIP_EVAL_PROCESS_HISTORY", enabled)
    process = ["context.usage", "chat.llm_call_end", "chat.usage_metadata"]
    retained = ["chat.llm_call_start", "chat.final", "chat.usage_summary", "chat.request_completed"]
    for event_type in process + retained:
        await _run_history_io(session_history.append_history_record, event_type=event_type)
    assert [call.args[0]["event_type"] for call in append.await_args_list] == (
        retained if enabled else process + retained
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["persisted", "duplicate", "rejected"])
async def test_platform_append_returns_its_receipt_and_rejects(monkeypatch, status):
    from unittest.mock import AsyncMock

    from jiuwenswarm.extensions_v2.event_types.session_history import SessionAppendResult
    from jiuwenswarm.server.runtime.session import history_events, history_io, session_history
    from jiuwenswarm.server.runtime.session.session_history_ops import SessionHistoryError

    receipt = SessionAppendResult(status, "receipt-session", "receipt-message")
    append = AsyncMock(return_value=(True, receipt))
    monkeypatch.setattr(history_events, "try_append_platform_history", append)
    monkeypatch.setattr(history_io, "_SKIP_EVAL_PROCESS_HISTORY", False)
    kwargs = {"session_id": "receipt-session", "event_type": "chat.error"}
    if status == "rejected":
        with pytest.raises(SessionHistoryError):
            await _run_history_io(session_history.append_history_record, **kwargs)
    else:
        result = await _run_history_io(session_history.append_history_record, **kwargs)
        assert result is receipt


@pytest.mark.asyncio
async def test_eval_cancelled_usage_skips_history_record_preparation(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.session import history_io

    monkeypatch.setattr(history_io, "_SKIP_EVAL_PROCESS_HISTORY", True)

    class UnreadablePayload:
        @property
        def payload(self):
            pytest.fail("Skipped usage must not prepare a transcript record")

    await interface.persist_cancelled_llm_usage(UnreadablePayload(), request=None, session_id="s1")
