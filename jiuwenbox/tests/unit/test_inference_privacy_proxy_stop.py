"""InferencePrivacyProxy.stop() cuts live connections and returns promptly."""
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import socket

import pytest

from jiuwenbox.proxy import inference_privacy_proxy as proxy_module
from jiuwenbox.proxy.inference_privacy_proxy import (
    InferencePrivacyProxy,
    InferencePrivacyProxyConfig,
    ProxyRoute,
)

# Synthetic route keys: the proxy only needs distinct values to inject upstream.
_KEY_TEST = "-".join(("sk", "test"))

_REQUEST = b"GET /openai/v1/models HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer x\r\n\r\n"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _listening(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


class _StreamingUpstream:
    """Upstream that sends a partial response and keeps the stream open."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[bytes] = []
        self.request_seen = asyncio.Event()
        self.closed_by_proxy = asyncio.Event()
        self.finish = asyncio.Event()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.received.append(await reader.read(65536))
        self.request_seen.set()
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nfirst\r\n")
        await writer.drain()
        # Anything else the proxy sends is recorded; EOF means the tunnel was cut.
        while True:
            data = await reader.read(65536)
            if not data:
                self.closed_by_proxy.set()
                break
            self.received.append(data)
        writer.close()

    async def __aenter__(self) -> "_StreamingUpstream":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.server.close()

    @property
    def target(self) -> str:
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


async def _started_proxy(
    port: int,
    target: str,
    accepted: asyncio.Event | None = None,
) -> InferencePrivacyProxy:
    def on_log(message: str) -> None:
        if accepted is not None and "New HTTP connection" in message:
            accepted.set()

    proxy = InferencePrivacyProxy(
        InferencePrivacyProxyConfig(
            listen_port=port,
            routes=[ProxyRoute(path_prefix="/openai", target_endpoint=target, api_key=_KEY_TEST)],
        ),
        log_callback=on_log,
    )
    await proxy.start()
    proxy.enable_route("/openai")
    return proxy


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_stop_with_idle_keepalive_client_returns_promptly():
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        accepted = asyncio.Event()
        proxy = await _started_proxy(port, upstream.target, accepted)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.wait_for(accepted.wait(), timeout=2)

        await asyncio.wait_for(proxy.stop(), timeout=2)

        assert not proxy.is_running
        assert not _listening(port)
        assert await asyncio.wait_for(reader.read(), timeout=2) == b""
        assert upstream.received == []
        writer.close()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_stop_cuts_streaming_tunnel_and_nothing_reaches_upstream():
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        proxy = await _started_proxy(port, upstream.target)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_REQUEST)
        await writer.drain()
        await asyncio.wait_for(upstream.request_seen.wait(), timeout=2)
        assert b"first" in await asyncio.wait_for(reader.read(65536), timeout=2)

        await asyncio.wait_for(proxy.stop(), timeout=2)

        await asyncio.wait_for(upstream.closed_by_proxy.wait(), timeout=2)
        try:
            rest = await asyncio.wait_for(reader.read(), timeout=2)
        except ConnectionResetError:
            rest = b""
        assert rest == b""
        before = list(upstream.received)
        try:
            writer.write(b"more-request-bytes")
            await writer.drain()
        except ConnectionError:
            pass
        await asyncio.sleep(0.05)
        assert upstream.received == before
        writer.close()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_stop_cancels_handler_stuck_after_abort(monkeypatch):
    monkeypatch.setattr(proxy_module, "STOP_DRAIN_TIMEOUT_SECONDS", 0.05)
    port = _free_port()
    proxy = await _started_proxy(port, "http://127.0.0.1:9")
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    entered = asyncio.Event()
    real_open_connection = asyncio.open_connection

    async def hanging_open_connection(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "open_connection", hanging_open_connection)
    writer.write(_REQUEST)
    await writer.drain()
    await asyncio.wait_for(entered.wait(), timeout=2)
    monkeypatch.setattr(asyncio, "open_connection", real_open_connection)

    await asyncio.wait_for(proxy.stop(), timeout=2)

    assert not proxy.is_running
    assert await asyncio.wait_for(reader.read(), timeout=2) == b""
    writer.close()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_stopped_listener_does_not_serve_late_connection():
    proxy = InferencePrivacyProxy(InferencePrivacyProxyConfig(listen_port=_free_port()))
    server_sock, client_sock = socket.socketpair()
    reader, writer = await asyncio.open_connection(sock=server_sock)
    client_reader, client_writer = await asyncio.open_connection(sock=client_sock)
    closed: list[bool] = []
    real_close = writer.close

    def recording_close() -> None:
        closed.append(True)
        real_close()

    writer.close = recording_close

    await proxy._handle_connection(reader, writer)  # noqa

    # The writer itself is closed, not only its transport aborted.
    assert closed == [True]
    assert writer.is_closing()
    assert await asyncio.wait_for(client_reader.read(), timeout=2) == b""
    client_writer.close()
    await client_writer.wait_closed()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_stop_after_failed_start_returns():
    port = _free_port()
    blocker = await asyncio.start_server(lambda r, w: None, "127.0.0.1", port)
    proxy = InferencePrivacyProxy(InferencePrivacyProxyConfig(listen_port=port))
    try:
        with pytest.raises(OSError):
            await proxy.start()
        await asyncio.wait_for(proxy.stop(), timeout=2)
        assert not proxy.is_running
    finally:
        blocker.close()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_restart_on_same_port_after_stop_with_live_connections():
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        accepted = asyncio.Event()
        old = await _started_proxy(port, upstream.target, accepted)
        _, idle_writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.wait_for(accepted.wait(), timeout=2)
        await asyncio.wait_for(old.stop(), timeout=2)

        new = await _started_proxy(port, upstream.target)
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(_REQUEST)
            await writer.drain()
            assert b"first" in await asyncio.wait_for(reader.read(65536), timeout=2)
            assert b"Bearer " + _KEY_TEST.encode() in upstream.received[0]
            writer.close()
        finally:
            await asyncio.wait_for(new.stop(), timeout=2)
            idle_writer.close()
