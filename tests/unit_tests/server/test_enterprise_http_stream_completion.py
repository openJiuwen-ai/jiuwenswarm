"""Enterprise HTTP EOF must follow Runtime cleanup, not a complete chunk."""

import asyncio
from contextlib import aclosing
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server import agent_http_routes as routes


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [True, False])
async def test_http_eof_waits_for_chat_cleanup(monkeypatch, enterprise):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if enterprise else "personal")
    sink = routes._chat_sink()
    release_cleanup = asyncio.Event()
    cleanup_finished = asyncio.Event()
    complete_queued = asyncio.Event()

    async def handler(ctx):
        await ctx.sink.send_chunk(AgentResponseChunk(
            request_id="root", channel_id="web", payload=None, is_complete=True,
        ), sequence=1)
        complete_queued.set()
        await release_cleanup.wait()
        accepted = await ctx.sink.send_chunk(AgentResponseChunk(
            request_id="root", channel_id="web", payload={"event_type": "chat.processing_status"},
        ), sequence=2)
        assert accepted is enterprise
        cleanup_finished.set()

    ctx = SimpleNamespace(request=AgentRequest(request_id="root", channel_id="web"),
                          sink=sink, services=SimpleNamespace())
    response = routes._stream_response(ctx, handler)
    async with aclosing(response.body_iterator) as frames:
        first = asyncio.create_task(anext(frames))
        try:
            await asyncio.wait_for(complete_queued.wait(), timeout=2)
            if enterprise:
                assert not first.done()
            else:
                assert '"is_complete": true' in await asyncio.wait_for(first, timeout=2)
            assert not cleanup_finished.is_set()
        finally:
            release_cleanup.set()
        assert '"is_complete": true' in await asyncio.wait_for(first, timeout=2)
        assert await anext(frames, None) is None
        assert cleanup_finished.is_set()
