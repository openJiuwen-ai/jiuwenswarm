"""Enterprise HTTP EOF must follow Runtime cleanup, not a complete chunk."""

import asyncio
import json
from contextlib import aclosing
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_http_routes as routes
from jiuwenswarm.server.handlers import _default
from jiuwenswarm.server.transports.http_sink import UnaryHTTPSink


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [True, False])
async def test_invalid_skill_approval_is_reported_as_bad_request(streaming):
    sink = routes._chat_sink() if streaming else UnaryHTTPSink()
    request = AgentRequest(
        request_id="answer", channel_id="web", req_method=ReqMethod.CHAT_SEND,
        params={"source": "permission_interrupt", "answers": [{"action": []}]},
    )
    ctx = SimpleNamespace(request=request, sink=sink, services=SimpleNamespace())
    if streaming:
        response = routes._stream_response(ctx, _default.handle_stream)
        frames = [frame async for frame in response.body_iterator]
        assert len(frames) == 1
        message = json.loads(frames[0].removeprefix("data: "))
    else:
        await _default.handle_unary(ctx)
        message = sink.body
    assert message["ok"] is False
    assert message["payload"]["code"] == "INTERACTION_BAD_REQUEST"


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_tenant_plane")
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
