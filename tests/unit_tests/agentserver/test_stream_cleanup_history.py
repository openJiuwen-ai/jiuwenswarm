# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A slow durable write must not retain a disconnected Team subscription."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, aclosing
import threading
import time
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.session import session_history


async def _open_team_stream(monkeypatch, session_id, payload):
    manager = TeamManager()
    producer_finished = asyncio.Event()
    producer_buffered = asyncio.Event()
    monkeypatch.setattr(manager, "has_stream_task", lambda *_args, **_kwargs: True)

    class Adapter:
        @staticmethod
        async def process_message_stream_impl(request, _inputs):
            async with AsyncExitStack() as startup:
                try:
                    attached = team_helpers._consume_attach_only_stream(
                        request=request, team_manager=manager, startup=startup, generation=None,
                    )
                    async with aclosing(attached) as stream:
                        count = 0
                        async for chunk in stream:
                            count += 1
                            if count >= 4:
                                producer_buffered.set()
                            yield chunk
                finally:
                    producer_finished.set()

    monkeypatch.setattr(interface_module.JiuWenSwarm, "_ensure_adapter", lambda *_args, **_kwargs: Adapter())
    monkeypatch.setattr(interface_module, "get_config", lambda: {
        "preferred_language": "zh", "memory": {"mode": "disabled"},
    })
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    swarm = interface_module.JiuWenSwarm()
    swarm.STREAM_QUEUE_MAXSIZE = 2
    request = AgentRequest(
        request_id=session_id, channel_id="web", session_id=session_id,
        params={"query": "initial input", "mode": "team"}, is_stream=True,
    )
    stream = swarm.process_message_stream(request)
    first_task = asyncio.create_task(anext(stream))
    async with asyncio.timeout(3):
        while not manager.has_waiters(session_id):
            await asyncio.sleep(0)
    await manager.broadcast_event(session_id, payload)
    first = await asyncio.wait_for(first_task, 3)
    assert first.payload["event_type"] == payload["event_type"]
    queue = manager._pending_waiters[session_id][0][1]
    released = AsyncMock()
    manager.begin_round(session_id, session_id, terminal_armed=True, release_admission=released)
    return stream, manager, queue, producer_finished, producer_buffered, released


def _delay_record(monkeypatch, session_id, event_type):
    entered, release = threading.Event(), threading.Event()
    write_item = session_history._write_item

    def write(sid, item, **kwargs):
        if sid == session_id and item.get("event_type") == event_type:
            entered.set()
            assert release.wait(5), "test did not release the history writer"
        return write_item(sid, item, **kwargs)

    monkeypatch.setattr(session_history, "_write_item", write)
    return entered, release


async def _fill_waiter(queue, producer_buffered):
    while not queue.full():
        queue.put_nowait({"event_type": "chat.delta", "content": "unconsumed output"})
    await asyncio.wait_for(producer_buffered.wait(), 1)
    while not queue.full():
        queue.put_nowait({"event_type": "chat.delta", "content": "unconsumed output"})
    assert queue.qsize() == queue.maxsize == 64


def _terminal(manager, session_id):
    return asyncio.create_task(manager.broadcast_event(session_id, {
        "event_type": "chat.processing_status", "is_processing": False, "is_complete": True,
    }, channel_id="web"))


async def _finish_test(stream, closing, terminal, release, manager, session_id):
    release.set()
    if closing is not None:
        await asyncio.wait_for(asyncio.gather(closing, return_exceptions=True), 3)
    await stream.aclose()
    if terminal is not None:
        if not terminal.done():
            terminal.cancel()
        await asyncio.gather(terminal, return_exceptions=True)
    await manager.release_current_round(session_id)
    assert await asyncio.to_thread(session_history.flush_pending_writes, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown", ["aclose", "cancel"])
@pytest.mark.parametrize("buffer", ["reasoning", "goal", "member"])
async def test_stream_releases_waiter_before_pending_history_write(monkeypatch, shutdown, buffer):
    session_id = f"cleanup-pending-{shutdown}-{buffer}"
    payload = {"event_type": "chat.reasoning", "content": "accepted reasoning"}
    record_type = "chat.reasoning"
    if buffer == "goal":
        payload = {"event_type": "chat.delta", "content": "accepted answer", "goal_intermediate": True}
        record_type = "chat.final"
    elif buffer == "member":
        payload = {
            "event_type": "chat.delta", "content": "accepted member answer", "role": "teammate",
            "member_name": "writer", "team_id": "team-cleanup", "rid": "round-cleanup",
        }
        record_type = "chat.final"
    entered, release = _delay_record(monkeypatch, session_id, record_type)
    stream, manager, queue, finished, buffered, released = await _open_team_stream(
        monkeypatch, session_id, payload,
    )
    closing = terminal = None
    try:
        if shutdown == "aclose":
            await _fill_waiter(queue, buffered)
            terminal = _terminal(manager, session_id)
            closing = asyncio.create_task(stream.aclose())
        else:
            closing = asyncio.create_task(anext(stream))
            await asyncio.sleep(0.01)
            assert not closing.done()
            closing.cancel()
        assert await asyncio.to_thread(entered.wait, 2)
        # The real writer and its receipt remain blocked. Subscription release
        # must already have completed, rather than waiting for this disk write.
        assert finished.is_set(), "producer still owns the disconnected waiter during history I/O"
        assert not manager.has_waiters(session_id)
        assert not closing.done()
        if terminal is None:
            terminal = _terminal(manager, session_id)
        await asyncio.wait_for(terminal, 1)
        assert not manager.is_round_active(session_id)
        released.assert_awaited_once()
        if shutdown == "cancel":
            closing.cancel("second cancellation during durable cleanup")
            await asyncio.sleep(0)
            closing.cancel("third cancellation during durable cleanup")
            await asyncio.sleep(0)
            assert not closing.done()
        release.set()
        result = await asyncio.wait_for(asyncio.gather(closing, return_exceptions=True), 3)
        if shutdown == "cancel":
            assert isinstance(result[0], asyncio.CancelledError)
        else:
            assert result == [None]
    finally:
        await _finish_test(stream, closing, terminal, release, manager, session_id)
    records = session_history.load_history_records(session_id)
    output = [record for record in records if record.get("event_type") == record_type]
    assert len(output) == 1
    if buffer == "reasoning":
        assert output[0]["reasoning_content"] == payload["content"]
    else:
        assert output[0]["content"] == payload["content"]
        if buffer == "member":
            assert output[0]["member_name"] == "writer"


@pytest.mark.asyncio
@pytest.mark.parametrize("write_kind", ["input_boundary", "final"])
async def test_cancelling_inflight_history_stops_producer_before_write_drains(monkeypatch, write_kind):
    session_id = f"cleanup-inflight-{write_kind}"
    record_type = "chat.reasoning" if write_kind == "input_boundary" else "chat.final"
    entered, release = _delay_record(monkeypatch, session_id, record_type)
    stream, manager, queue, finished, buffered, released = await _open_team_stream(
        monkeypatch, session_id, {"event_type": "chat.reasoning", "content": "before boundary"},
    )
    closing = terminal = None
    try:
        if write_kind == "input_boundary":
            payload = {
                "event_type": "chat.input_received", "timestamp": time.time() * 1000,
                "input_request_id": "accepted-followup", "content": "supplemental input",
                "output_order": {"sequence": 2},
            }
        else:
            payload = {"event_type": "chat.final", "content": "accepted final answer"}
        await manager.broadcast_event(session_id, payload)
        closing = asyncio.create_task(anext(stream))
        assert await asyncio.to_thread(entered.wait, 2)
        await _fill_waiter(queue, buffered)
        terminal = _terminal(manager, session_id)
        closing.cancel("consumer disconnected during an accepted write")
        await asyncio.wait_for(finished.wait(), 1)
        assert not manager.has_waiters(session_id)
        assert not closing.done(), "accepted history must still drain before propagating cancellation"
        await asyncio.wait_for(terminal, 1)
        assert not manager.is_round_active(session_id)
        released.assert_awaited_once()
        closing.cancel("cancel again while the accepted write drains")
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        result = await asyncio.wait_for(asyncio.gather(closing, return_exceptions=True), 3)
        assert isinstance(result[0], asyncio.CancelledError)
    finally:
        await _finish_test(stream, closing, terminal, release, manager, session_id)
    records = session_history.load_history_records(session_id)
    if write_kind == "input_boundary":
        reasoning = [record for record in records if record.get("event_type") == "chat.reasoning"]
        assert len(reasoning) == 1
        assert reasoning[0]["reasoning_content"] == "before boundary"
        inputs = [record for record in records if record.get("request_id") == "accepted-followup"]
        assert len(inputs) == 1 and inputs[0]["content"] == "supplemental input"
        assert records.index(reasoning[0]) < records.index(inputs[0])
    else:
        results = [record for record in records if record.get("event_type") == "chat.final"]
        assert len(results) == 1 and results[0]["content"] == "accepted final answer"
        assert results[0]["reasoning_content"] == "before boundary"


@pytest.mark.asyncio
async def test_repeated_cancellation_does_not_interrupt_producer_cleanup(monkeypatch):
    cleanup_entered, release_cleanup, cleanup_finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Adapter:
        @staticmethod
        async def process_message_stream_impl(*_args, **_kwargs):
            from jiuwenswarm.common.schema.agent import AgentResponseChunk

            try:
                yield AgentResponseChunk(
                    request_id="repeated-cleanup", channel_id="web",
                    payload={"event_type": "chat.delta", "content": "partial"},
                )
                await asyncio.Event().wait()
            finally:
                cleanup_entered.set()
                await release_cleanup.wait()
                cleanup_finished.set()

    monkeypatch.setattr(interface_module.JiuWenSwarm, "_ensure_adapter", lambda *_args, **_kwargs: Adapter())
    monkeypatch.setattr(interface_module, "get_config", lambda: {
        "preferred_language": "zh", "memory": {"mode": "disabled"},
    })
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _config: "disabled")
    monkeypatch.setattr(interface_module, "append_history_record", lambda **_kwargs: None)
    swarm = interface_module.JiuWenSwarm()
    stream = swarm.process_message_stream(AgentRequest(
        request_id="repeated-cleanup", channel_id="web", session_id="repeated-cleanup",
        params={"query": "hello", "mode": "agent"}, is_stream=True,
    ))
    await anext(stream)
    closing = asyncio.create_task(stream.aclose())
    try:
        await asyncio.wait_for(cleanup_entered.wait(), 1)
        closing.cancel("cancel while the producer releases its resources")
        await asyncio.sleep(0)
        closing.cancel("cancel again during the same cleanup")
        await asyncio.sleep(0)
        assert not closing.done()
        assert not cleanup_finished.is_set()
    finally:
        release_cleanup.set()
        result = await asyncio.wait_for(asyncio.gather(closing, return_exceptions=True), 2)
    assert isinstance(result[0], asyncio.CancelledError)
    assert cleanup_finished.is_set()
