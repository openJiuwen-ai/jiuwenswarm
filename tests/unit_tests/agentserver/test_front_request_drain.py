# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The actual Front keeps accepted replies alive while its listener drains."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from websockets.legacy.client import connect

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.front.server import AgentServerFront
from jiuwenswarm.server.lifecycle import ReadinessState


async def _wait_until_drain_started(front: AgentServerFront, drain: asyncio.Task) -> None:
    deadline = asyncio.get_running_loop().time() + 1.0
    while front.readiness.state is not ReadinessState.DRAINING:
        if drain.done():
            raise AssertionError("drain finished before Front entered DRAINING")
        assert asyncio.get_running_loop().time() < deadline, "Front did not enter DRAINING"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_front_drain_keeps_terminal_reply_before_supervisor_detach() -> None:
    front = AgentServerFront(port=0)
    await front.start()
    port = front._server.sockets[0].getsockname()[1]
    supervisor = AsyncMock()
    front.admission.attach_backend(supervisor)
    tracked = await front.registry.register(AgentRequest(request_id="inflight", channel_id="web", params={}))
    try:
        async with connect(f"ws://127.0.0.1:{port}") as gateway:
            await gateway.recv()  # Initial connection acknowledgement.
            server_connection = next(iter(front._server.websockets))
            # A 1s drain budget is shorter than a loaded CI stall between
            # scheduling drain and the in-flight assertion.
            drain = asyncio.create_task(front.drain(timeout=5.0))
            await _wait_until_drain_started(front, drain)
            assert not drain.done()
            assert front.registry.snapshot()
            supervisor.stop.assert_not_awaited()
            with pytest.raises(OSError):
                async with connect(f"ws://127.0.0.1:{port}"):
                    pass
            await server_connection.send('terminal-reply')
            assert await gateway.recv() == 'terminal-reply'
            await front.registry.complete(tracked.request_id, tracked=tracked)
            await drain
            await supervisor.stop()
            supervisor.stop.assert_awaited_once()
    finally:
        await front.stop()


@pytest.mark.asyncio
async def test_front_drain_timeout_and_cancellation_detach_backend() -> None:
    front = AgentServerFront()
    await front.registry.register(AgentRequest(request_id="inflight", channel_id="web", params={}))
    await asyncio.wait_for(front.drain(timeout=0.02), timeout=0.2)
    assert front.admission._backend is None
    # Cancellation is an independent shutdown; an expired drain is idempotent.
    front = AgentServerFront()
    await front.registry.register(AgentRequest(request_id="cancelled", channel_id="web", params={}))
    front.admission.attach_backend(AsyncMock())
    task = asyncio.create_task(front.drain(timeout=10))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert front.admission._backend is None


@pytest.mark.asyncio
async def test_real_front_drain_and_close_share_one_deadline() -> None:
    """A paused legacy peer cannot receive a fresh close budget after drain."""
    front = AgentServerFront(port=0)
    await front.start()
    client = await connect(f"ws://127.0.0.1:{front._server.sockets[0].getsockname()[1]}")
    await client.recv()
    client.transport.pause_reading()
    tracked = await front.registry.register(AgentRequest(request_id="stalled", channel_id="web", params={}))
    started = asyncio.get_running_loop().time()
    try:
        await front.drain(timeout=0.03)
        await front.stop()
        assert asyncio.get_running_loop().time() - started < 0.2
        assert front._server is None
    finally:
        client.transport.resume_reading()
        client.transport.abort()
        await client.wait_closed()
        await front.registry.complete(tracked.request_id, tracked=tracked)
        await front.stop()
