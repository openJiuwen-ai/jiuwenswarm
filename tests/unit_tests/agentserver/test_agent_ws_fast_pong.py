"""Regression tests for the synchronous pong path of the AgentServer WebSocket."""

import asyncio

import pytest
from websockets.frames import OP_PONG
from websockets.protocol import State

from jiuwenswarm.server import agent_ws_server


@pytest.mark.skipif(
    agent_ws_server._FastPongServerProtocol is None,
    reason="websockets legacy server API is unavailable",
)
def test_fast_pong_writes_frame_without_awaiting_drain() -> None:
    protocol_cls = agent_ws_server._FastPongServerProtocol
    assert protocol_cls is not None
    protocol = protocol_cls.__new__(protocol_cls)
    protocol.state = State.OPEN
    writes: list[tuple[bool, int, bytes]] = []
    protocol.write_frame_sync = lambda fin, opcode, data, **_kwargs: writes.append((fin, opcode, data))

    asyncio.run(protocol.pong("ping"))

    # drain() is intentionally absent on this instance: awaiting it would raise.
    assert writes == [(True, OP_PONG, b"ping")]


@pytest.mark.skipif(
    agent_ws_server._FastPongServerProtocol is None,
    reason="websockets legacy server API is unavailable",
)
def test_fast_pong_skips_closed_connections() -> None:
    protocol_cls = agent_ws_server._FastPongServerProtocol
    assert protocol_cls is not None
    protocol = protocol_cls.__new__(protocol_cls)
    protocol.state = State.CLOSED
    writes: list[tuple[bool, int, bytes]] = []
    protocol.write_frame_sync = lambda fin, opcode, data, **_kwargs: writes.append((fin, opcode, data))

    asyncio.run(protocol.pong(b"ping"))

    assert writes == []


@pytest.mark.skipif(
    agent_ws_server._FastPongServerProtocol is None,
    reason="websockets legacy server API is unavailable",
)
def test_bind_transport_uses_fast_pong_auth_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    import websockets.legacy.server as legacy_server

    captured: dict[str, object] = {}

    async def fake_serve(handler, host, port, **kwargs):
        captured["handler"] = handler
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(legacy_server, "serve", fake_serve)
    # Startup admission validation is covered by the S1 tests; skip the real
    # mode/credential resolution so this test never touches the data root.
    monkeypatch.setattr(
        agent_ws_server, "ensure_startup_auth", lambda bind_host, entry: "loopback-exempt"
    )
    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._host = "127.0.0.1"
    server._port = 0
    server._ping_interval = 30.0
    server._ping_timeout = 300.0
    server._connection_handler = object()
    server._process_request = object()

    asyncio.run(server._bind_transport())

    assert captured["create_protocol"] is agent_ws_server._AuthFastPongServerProtocol
    assert captured["ping_interval"] == 30.0
