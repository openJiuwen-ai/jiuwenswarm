# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for _FastPongServerProtocol: pong must bypass drain().

Background (outage OA.05000010, 2026-10-26 on the enterprise dev-stable line):
the gateway pings the AgentServer and closes the connection after repeated
pong misses. The default ``WebSocketServerProtocol.pong()`` goes through
``write_frame()`` = ``write_frame_sync()`` + ``await drain()`` — while the
outbound buffer is backed up, the read loop parks on pong's drain line, later
pings are never read, and the gateway eventually kills the connection. With
the fix, the pong path is purely synchronous (the frame is written straight
to the transport) so the read loop never stalls on pong.

Both legacy serve sites (the AgentServer compatibility adapter and the Front
Gateway listener) must inject the same protocol class; the injection tests
fail loudly if either site drops the ``create_protocol`` kwarg.
"""

import asyncio

import pytest
from websockets.protocol import State

from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server import front as front_module


class _FakeTransport:
    """Records written bytes; provides no flow-control semantics."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def write(self, data) -> None:
        self.frames.append(bytes(data))


def _make_protocol(cls):
    """Lightweight __new__ construction with the minimal fields pong() needs."""
    protocol = cls.__new__(cls)
    protocol.state = State.OPEN
    protocol.transport = _FakeTransport()
    protocol.is_client = False
    protocol.debug = False
    protocol.extensions = []
    return protocol


async def _never_returns() -> None:
    """A drain() that never returns: any ``await drain()`` path stalls."""
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_pong_writes_frame_without_awaiting_drain() -> None:
    protocol = _make_protocol(agent_ws_server._FastPongServerProtocol)
    # drain never returns: if pong still went through write_frame() ->
    # await drain(), wait_for would time out — exactly the parked-read-loop
    # shape seen during the outage.
    protocol.drain = _never_returns

    await asyncio.wait_for(protocol.pong(b"hb"), timeout=1.0)

    # The pong frame was written synchronously: FIN=1 + OP_PONG (0x0A) ->
    # 0x8A, payload length 2, unmasked.
    assert protocol.transport.frames == [b"\x8a\x02hb"]


@pytest.mark.asyncio
async def test_pong_skips_when_connection_not_open() -> None:
    protocol = _make_protocol(agent_ws_server._FastPongServerProtocol)
    protocol.state = State.CLOSED

    await asyncio.wait_for(protocol.pong(b"hb"), timeout=1.0)

    assert protocol.transport.frames == []


class _ServeCaptured(Exception):
    """Abort at the serve call site to skip the rest of transport setup."""


def _capture_legacy_serve(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Patch ``websockets.legacy.server.serve`` to record its kwargs and abort."""
    captured: dict = {}

    async def _fake_legacy_serve(handler, host, port, **kwargs):
        captured.update(kwargs)
        raise _ServeCaptured

    monkeypatch.setattr("websockets.legacy.server.serve", _fake_legacy_serve)
    return captured


@pytest.mark.asyncio
async def test_bind_transport_injects_fast_pong_protocol_into_serve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    AgentWebSocketServer = agent_ws_server.AgentWebSocketServer
    captured = _capture_legacy_serve(monkeypatch)

    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._server = None
    server._host = "127.0.0.1"
    server._port = 18000
    server._ping_interval = 30
    server._ping_timeout = 10
    server._connection_handler = lambda _ws: None
    server._process_request = lambda _path, _headers: None

    with pytest.raises(_ServeCaptured):
        await server._bind_transport()

    assert (
        captured["create_protocol"] is agent_ws_server._FastPongServerProtocol
    )


@pytest.mark.asyncio
async def test_front_start_injects_fast_pong_protocol_into_serve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Front Gateway listener runs the same legacy protocol; it must not
    drift back to the drain-blocking default pong (jw-review finding)."""
    AgentServerFront = front_module.AgentServerFront
    captured = _capture_legacy_serve(monkeypatch)

    front = AgentServerFront.__new__(AgentServerFront)
    front._server = None
    front._host = "127.0.0.1"
    front._port = 18092
    front._ping_interval = 30
    front._ping_timeout = 10
    front.connection = object()

    with pytest.raises(_ServeCaptured):
        await front.start()

    assert captured["create_protocol"] is agent_ws_server._FastPongServerProtocol
