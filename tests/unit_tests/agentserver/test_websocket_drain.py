# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Graceful AgentServer WebSocket shutdown (#8170)."""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.server.worker import websocket_drain


class _Connection:
    def __init__(self, *, async_close: bool = False) -> None:
        self.closed_with: tuple[int, str] | None = None
        self._async_close = async_close

    def close(self, code: int = 1000, reason: str = "") -> object:
        if not self._async_close:
            self.closed_with = (code, reason)
            return None

        async def _close() -> None:
            await asyncio.sleep(0)
            self.closed_with = (code, reason)

        # websockets < 14 legacy WebSocketServerProtocol.close() returns a
        # coroutine instead of closing synchronously.
        return _close()


class _AsyncServer:
    """websockets >= 14 asyncio Server double.

    Like the real ``Server.connections``, the property rebuilds the set on every
    access, so an implementation that snapshots the pool once would not see a
    connection leave.
    """

    def __init__(self, connections=()) -> None:
        self._connections = set(connections)
        self.close_calls: list[bool] = []

    @property
    def connections(self) -> set:
        return set(self._connections)

    def remove(self, connection) -> None:
        self._connections.discard(connection)

    def close(self, close_connections: bool = True) -> None:
        self.close_calls.append(close_connections)


class _LegacyServer:
    """websockets < 14 legacy WebSocketServer double: bare close() + .server.

    The real legacy server keeps established protocols in ``websockets`` and
    has no ``connections`` attribute.
    """

    def __init__(self, connections=()) -> None:
        self.websockets = set(connections)
        self.closed = 0
        self.server = _InnerServer()

    def close(self) -> None:
        self.closed += 1


class _InnerServer:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _BareCloseServer:
    """Server double exposing only the legacy bare ``close()``."""

    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_close_for_drain_keeps_established_connections():
    server = _AsyncServer()

    assert websocket_drain.close_for_drain(server) is True
    assert server.close_calls == [False]


def test_close_for_drain_stops_legacy_listener_only():
    server = _LegacyServer([_Connection()])

    assert websocket_drain.close_for_drain(server) is True
    assert server.server.closed == 1
    assert server.closed == 0
    assert len(server.websockets) == 1


def test_close_for_drain_leaves_bare_close_to_the_caller():
    # A server that only has the plain close() cannot lose its listener alone,
    # so the helper must not call it: the caller closes right after the drain
    # block, and a second close() on the same server is a real double close
    # (test_personal_context_lifecycle.py counts those calls).
    server = _BareCloseServer()

    assert websocket_drain.close_for_drain(server) is False
    assert server.closed == 0


def test_drain_returns_immediately_without_connections():
    server = _AsyncServer()

    assert asyncio.run(websocket_drain.drain_server(server)) == 0


def test_drain_waits_for_connection_that_finishes():
    connection = _Connection()
    server = _AsyncServer([connection])

    async def finish_soon() -> None:
        await asyncio.sleep(0.1)
        server.remove(connection)

    async def exercise() -> int:
        task = asyncio.create_task(finish_soon())
        forced = await websocket_drain.drain_server(server, timeout=2.0)
        await task
        return forced

    assert asyncio.run(exercise()) == 0
    assert connection.closed_with is None


def test_drain_sees_connections_removed_after_start():
    """The connection set is re-read each poll, not snapshotted once."""
    connection = _Connection()
    server = _AsyncServer([connection])

    async def remove_later() -> None:
        await asyncio.sleep(0.1)
        server.remove(connection)

    async def exercise() -> int:
        task = asyncio.create_task(remove_later())
        forced = await websocket_drain.drain_server(server, timeout=0.3)
        await task
        return forced

    assert asyncio.run(exercise()) == 0
    assert connection.closed_with is None


def test_drain_force_closes_stragglers_after_timeout():
    connection = _Connection()
    server = _AsyncServer([connection])

    forced = asyncio.run(websocket_drain.drain_server(server, timeout=0.05))

    assert forced == 1
    assert connection.closed_with == (
        websocket_drain._FORCE_CLOSE_CODE,
        websocket_drain._FORCE_CLOSE_REASON,
    )


def test_drain_awaits_coroutine_close():
    connection = _Connection(async_close=True)
    server = _LegacyServer([connection])

    forced = asyncio.run(websocket_drain.drain_server(server, timeout=0.05))

    assert forced == 1
    assert connection.closed_with == (
        websocket_drain._FORCE_CLOSE_CODE,
        websocket_drain._FORCE_CLOSE_REASON,
    )


def test_live_connections_reads_legacy_websockets():
    connection = _Connection()

    assert websocket_drain._live_connections(_LegacyServer([connection])) == [connection]


def test_live_connections_merges_both_pools_without_duplicates():
    class _BothServer:
        def __init__(self, connection) -> None:
            self.connections = {connection}
            self.websockets = {connection}

    connection = _Connection()

    assert websocket_drain._live_connections(_BothServer(connection)) == [connection]


def test_drain_waits_for_legacy_connection_that_finishes():
    connection = _Connection()
    server = _LegacyServer([connection])

    async def finish_soon() -> None:
        await asyncio.sleep(0.1)
        server.websockets.discard(connection)

    async def exercise() -> int:
        task = asyncio.create_task(finish_soon())
        forced = await websocket_drain.drain_server(server, timeout=2.0)
        await task
        return forced

    assert asyncio.run(exercise()) == 0
    assert connection.closed_with is None


@pytest.mark.parametrize("server", [None, object()])
def test_drain_tolerates_missing_connection_set(server):
    assert asyncio.run(websocket_drain.drain_server(server)) == 0


def test_wait_closed_is_bounded():
    class _StuckServer:
        async def wait_closed(self) -> None:
            await asyncio.sleep(3600)

    async def exercise() -> None:
        original = websocket_drain._WAIT_CLOSED_TIMEOUT_SECONDS
        websocket_drain._WAIT_CLOSED_TIMEOUT_SECONDS = 0.05
        try:
            await websocket_drain.wait_closed(_StuckServer())
        finally:
            websocket_drain._WAIT_CLOSED_TIMEOUT_SECONDS = original

    asyncio.run(exercise())


def test_wait_closed_tolerates_missing_hook():
    asyncio.run(websocket_drain.wait_closed(object()))


def test_force_close_does_not_serialize_stuck_connections():
    """One stuck closing handshake must not delay the rest of the batch."""

    class _Slow(_Connection):
        def close(self, code: int = 1000, reason: str = "") -> object:
            async def _close() -> None:
                await asyncio.sleep(0.15)
                self.closed_with = (code, reason)

            return _close()

    first = _Slow()
    second = _Slow()
    server = _AsyncServer([first, second])

    async def exercise() -> tuple[int, float]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        forced = await websocket_drain.drain_server(server, timeout=0.0)
        return forced, loop.time() - started

    forced, elapsed = asyncio.run(exercise())

    assert forced == 2
    assert first.closed_with == (1001, "server shutting down")
    assert second.closed_with == (1001, "server shutting down")
    assert elapsed < 0.25


@pytest.mark.asyncio
async def test_real_legacy_close_uses_shared_deadline() -> None:
    from websockets.legacy.client import connect
    from websockets.legacy.server import serve

    finished = asyncio.Event()

    async def handler(connection) -> None:
        try:
            await connection.wait_closed()
        finally:
            finished.set()

    server = await serve(handler, "127.0.0.1", 0, close_timeout=0.6)
    port = server.sockets[0].getsockname()[1]
    client = await connect(f"ws://127.0.0.1:{port}", close_timeout=0.6)
    client.transport.pause_reading()
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + 0.03
    try:
        assert websocket_drain.close_for_drain(server)
        assert await websocket_drain.drain_server(server, timeout=0.0, deadline=deadline) == 1
        server.close()
        await websocket_drain.wait_closed(server, deadline=deadline)
        assert loop.time() - started < 0.15
    finally:
        client.transport.resume_reading()
        client.transport.abort()
        await asyncio.wait_for(finished.wait(), 1)
        await server.wait_closed()
