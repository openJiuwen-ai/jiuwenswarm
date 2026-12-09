# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The public stream must release request MCP resources before its terminal frame."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.mcp_config import OfficeClawMcpRegistration
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import JiuwenSwarmFlashAdapter


@pytest.fixture(params=[JiuWenSwarmDeepAdapter, JiuwenSwarmFlashAdapter])
def parent(request):
    adapter = object.__new__(request.param)
    adapter._is_session_scoped_adapter = False
    adapter._evict_idle_session_adapters = AsyncMock()
    return adapter


def _request():
    return AgentRequest(
        request_id="resume-current", channel_id="officeclaw", session_id="session-test",
        params={"query": "continue"},
    )


def _chunk(payload=None, *, complete=False, request_id="resume-current"):
    return AgentResponseChunk(
        request_id=request_id, channel_id="officeclaw", payload=payload,
        is_complete=complete,
    )


def _attach_child(parent, stream, cleanup):
    registration = OfficeClawMcpRegistration("resume-current", ("tool-id",), ("tool",))
    child = SimpleNamespace(
        process_message_stream_impl=stream,
        register_request_scoped_office_claw_mcp=AsyncMock(return_value=registration),
        cleanup_request_scoped_office_claw_mcp=AsyncMock(side_effect=cleanup),
    )
    parent._get_or_create_session_adapter = AsyncMock(return_value=child)
    return child, registration


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    None,
    {"event_type": "chat.invocation_paused", "awaiting_user_input": True},
    {"event_type": "chat.error", "error": "execution failed"},
], ids=["complete", "paused", "error"])
async def test_own_terminal_waits_for_mcp_cleanup(parent, payload):
    cleanup_started, release_cleanup = asyncio.Event(), asyncio.Event()
    progress = _chunk({"event_type": "chat.delta", "text": "working"})
    question = _chunk({"event_type": "chat.ask_user_question", "request_id": "outline-card"})
    foreign_terminal = _chunk(complete=True, request_id="other-request")
    terminal = _chunk(payload, complete=True)
    visible = []
    events = []

    async def stream(request, inputs):
        try:
            yield progress
            yield question
            yield foreign_terminal
            yield terminal
        finally:
            events.append("child-finished")

    async def cleanup(registration):
        events.append("cleanup-started")
        cleanup_started.set()
        await release_cleanup.wait()
        events.append("cleanup-finished")

    child, registration = _attach_child(parent, stream, cleanup)

    async def consume():
        async for chunk in parent.process_message_stream_impl(_request(), {}):
            visible.append(chunk)
            if chunk is terminal:
                events.append("terminal-visible")

    consumer = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(cleanup_started.wait(), 5)
        assert visible == [progress, question, foreign_terminal]
        assert events == ["child-finished", "cleanup-started"]
    finally:
        release_cleanup.set()
        await asyncio.wait_for(consumer, 5)
    assert visible == [progress, question, foreign_terminal, terminal]
    assert events[-2:] == ["cleanup-finished", "terminal-visible"]
    child.cleanup_request_scoped_office_claw_mcp.assert_awaited_once_with(registration)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_cleanup_failure_does_not_emit_buffered_success(parent, failure):
    progress = _chunk({"event_type": "chat.delta", "text": "working"})
    visible = []

    async def stream(request, inputs):
        yield progress
        yield _chunk(complete=True)

    async def cleanup(registration):
        raise failure("cleanup interrupted")

    child, registration = _attach_child(parent, stream, cleanup)
    with pytest.raises(failure, match="cleanup interrupted"):
        async for chunk in parent.process_message_stream_impl(_request(), {}):
            visible.append(chunk)
    assert visible == [progress]
    child.cleanup_request_scoped_office_claw_mcp.assert_awaited_once_with(registration)
    parent._evict_idle_session_adapters.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_child_failure_after_terminal_cleans_up_without_success(parent, failure):
    events, visible = [], []
    progress = _chunk({"event_type": "chat.delta", "text": "working"})
    error = failure("child stream interrupted")

    async def stream(request, inputs):
        try:
            yield progress
            yield _chunk(complete=True)
            raise error
        finally:
            events.append("child-closed")

    async def cleanup(registration):
        events.append("mcp-cleanup")

    child, registration = _attach_child(parent, stream, cleanup)
    with pytest.raises(failure) as caught:
        async for chunk in parent.process_message_stream_impl(_request(), {}):
            visible.append(chunk)
    assert caught.value is error
    assert visible == [progress]
    assert events == ["child-closed", "mcp-cleanup"]
    child.cleanup_request_scoped_office_claw_mcp.assert_awaited_once_with(registration)
    parent._evict_idle_session_adapters.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancellation_during_cleanup_does_not_emit_success(parent):
    cleanup_started = asyncio.Event()
    visible = []

    async def stream(request, inputs):
        yield _chunk(complete=True)

    async def cleanup(registration):
        cleanup_started.set()
        await asyncio.Event().wait()

    _attach_child(parent, stream, cleanup)

    async def consume():
        async for chunk in parent.process_message_stream_impl(_request(), {}):
            visible.append(chunk)

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(cleanup_started.wait(), 5)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert visible == []
    parent._evict_idle_session_adapters.assert_awaited_once()


@pytest.mark.asyncio
async def test_aclose_closes_child_before_mcp_cleanup(parent):
    events = []
    delegates = []
    original = parent._process_message_stream_impl

    def track_delegate(request, inputs):
        stream = original(request, inputs)
        delegates.append(stream)
        return stream

    parent._process_message_stream_impl = track_delegate

    async def stream(request, inputs):
        try:
            yield _chunk({"event_type": "chat.delta", "text": "working"})
            yield _chunk(complete=True)
        finally:
            events.append("child-closed")

    child_streams = []

    def track_child(request, inputs):
        child_stream = stream(request, inputs)
        child_streams.append(child_stream)
        return child_stream

    async def cleanup(registration):
        events.append("mcp-cleanup")

    child, registration = _attach_child(parent, track_child, cleanup)
    iterator = parent.process_message_stream_impl(_request(), {})
    try:
        await anext(iterator)
        await iterator.aclose()
        assert events == ["child-closed", "mcp-cleanup"]
        child.cleanup_request_scoped_office_claw_mcp.assert_awaited_once_with(registration)
    finally:
        # Keep the original failing implementation's generators in their owning Task.
        for delegate in delegates:
            await delegate.aclose()
        for child_stream in child_streams:
            await child_stream.aclose()
        await iterator.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {
    "event_type": "chat.invocation_paused", "awaiting_user_input": True,
}], ids=["complete", "paused"])
async def test_terminal_does_not_wait_for_unrelated_idle_eviction(parent, payload):
    eviction_started, release_eviction = asyncio.Event(), asyncio.Event()
    terminal = _chunk(payload, complete=True)
    visible, events = [], []

    async def stream(request, inputs):
        yield terminal

    async def cleanup(registration):
        events.append("mcp-cleanup")

    async def evict():
        eviction_started.set()
        await release_eviction.wait()

    _attach_child(parent, stream, cleanup)
    parent._evict_idle_session_adapters = AsyncMock(side_effect=evict)

    async def consume():
        async for chunk in parent.process_message_stream_impl(_request(), {}):
            visible.append(chunk)
            events.append("terminal-visible")

    consumer = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(eviction_started.wait(), 5)
        assert visible == [terminal]
        assert events == ["mcp-cleanup", "terminal-visible"]
    finally:
        release_eviction.set()
        await asyncio.wait_for(consumer, 5)
    parent._evict_idle_session_adapters.assert_awaited_once()


@pytest.mark.asyncio
async def test_idle_eviction_failure_does_not_replace_completed_request(parent):
    terminal = _chunk(complete=True)

    async def stream(request, inputs):
        yield terminal

    _attach_child(parent, stream, AsyncMock())
    parent._evict_idle_session_adapters = AsyncMock(side_effect=RuntimeError("idle eviction failed"))
    visible = [chunk async for chunk in parent.process_message_stream_impl(_request(), {})]
    assert visible == [terminal]
    parent._evict_idle_session_adapters.assert_awaited_once()
