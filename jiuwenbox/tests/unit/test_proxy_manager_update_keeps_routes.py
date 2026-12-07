"""Regression tests: updating a route on a running proxy updates it in place.

The listener is not restarted, running routes stay enabled, stopped routes stay
disabled, and in-flight requests on other routes are not interrupted.
"""
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import socket
import ssl

import httpx
import pytest

from jiuwenbox.proxy.inference_privacy_proxy import InferencePrivacyProxyConfig, ProxyRoute
from jiuwenbox.proxy.inference_privacy_proxy_manager import InferencePrivacyProxyManager

# Synthetic route keys: the proxy only needs distinct values to inject upstream.
_KEY_OLD = "-".join(("sk", "old"))
_KEY_ROTATED = "-".join(("sk", "rotated"))

_TARGET = "http://127.0.0.1:9"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _route(prefix: str, target: str = _TARGET, api_key: str = _KEY_OLD) -> ProxyRoute:
    return ProxyRoute(path_prefix=prefix, target_endpoint=target, api_key=api_key)


async def _manager_with_routes(port: int, target: str = _TARGET) -> InferencePrivacyProxyManager:
    manager = InferencePrivacyProxyManager()
    config = InferencePrivacyProxyConfig(
        listen_port=port,
        routes=[_route("/openai", target), _route("/other", target)],
    )
    await manager.create_proxy("openai", config)
    return manager


async def _stop_listener(manager: InferencePrivacyProxyManager) -> None:
    instance = manager.get_global_instance()
    if instance is not None and instance.proxy is not None:
        await instance.proxy.stop()


async def _upstream(seen: list[bytes]) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(await reader.read(65536))
        body = b"upstream-ok"
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body,
        )
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def _get(port: int, path: str) -> int:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
        return (await client.get(path, headers={"Authorization": "Bearer sandbox-token"})).status_code


@pytest.mark.asyncio
async def test_update_running_route_keeps_all_running_routes_forwarding():
    seen: list[bytes] = []
    upstream = await _upstream(seen)
    target = f"http://127.0.0.1:{upstream.sockets[0].getsockname()[1]}"
    port = _free_port()
    manager = await _manager_with_routes(port, target)
    try:
        await manager.start_proxy("openai")
        await manager.start_proxy("other")

        result = await manager.update_proxy(
            "openai",
            InferencePrivacyProxyConfig(routes=[_route("/openai", target, api_key=_KEY_ROTATED)]),
        )

        assert result["state"] == "running"
        assert (await manager.get_proxy("openai"))["state"] == "running"
        assert (await manager.get_proxy("other"))["state"] == "running"
        assert 200 == await _get(port, "/openai/v1/models")
        assert _KEY_ROTATED.encode() in seen[-1]
        assert 200 == await _get(port, "/other/v1/models")
    finally:
        await _stop_listener(manager)
        upstream.close()
        await upstream.wait_closed()


@pytest.mark.asyncio
async def test_update_keeps_stopped_routes_disabled():
    port = _free_port()
    manager = await _manager_with_routes(port)
    try:
        await manager.start_proxy("openai")

        await manager.update_proxy(
            "other",
            InferencePrivacyProxyConfig(routes=[_route("/other", api_key=_KEY_ROTATED)]),
        )

        proxy = manager.get_global_instance().proxy
        assert proxy is not None and proxy.is_running
        assert proxy.is_route_enabled("/openai")
        assert not proxy.is_route_enabled("/other")
        assert 404 == await _get(port, "/other/v1/models")
        assert (await manager.get_proxy("other"))["state"] == "stopped"
    finally:
        await _stop_listener(manager)


@pytest.mark.asyncio
async def test_update_while_stopped_does_not_start_listener():
    manager = await _manager_with_routes(_free_port())

    result = await manager.update_proxy(
        "openai",
        InferencePrivacyProxyConfig(routes=[_route("/openai", api_key=_KEY_ROTATED)]),
    )

    instance = manager.get_global_instance()
    assert result["state"] == "stopped"
    assert instance.proxy is None
    assert instance.config.routes[0].api_key == _KEY_ROTATED


class _StreamingUpstream:
    """Upstream that streams a chunked response until ``finish`` is set."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[bytes] = []
        self.finish = asyncio.Event()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.received.append(await reader.read(65536))
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nfirst\r\n")
        await writer.drain()
        await self.finish.wait()
        writer.write(b"5\r\nfinal\r\n0\r\n\r\n")
        await writer.drain()
        writer.close()

    async def __aenter__(self) -> "_StreamingUpstream":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.finish.set()
        self.server.close()

    @property
    def target(self) -> str:
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


async def _open_stream(port: int, path: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer x\r\n\r\n".encode())
    await writer.drain()
    assert b"first" in await asyncio.wait_for(reader.read(65536), timeout=2)
    return reader, writer


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_update_keeps_listener_and_live_stream_on_other_route():
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        manager = await _manager_with_routes(port, upstream.target)
        try:
            await manager.start_proxy("openai")
            await manager.start_proxy("other")
            instance = manager.get_global_instance()
            proxy, started_at = instance.proxy, instance.started_at
            stream_reader, stream_writer = await _open_stream(port, "/other/v1/chat")

            result = await asyncio.wait_for(
                manager.update_proxy(
                    "openai",
                    InferencePrivacyProxyConfig(routes=[_route("/openai", upstream.target, api_key=_KEY_ROTATED)]),
                ),
                timeout=2,
            )

            assert result["state"] == "running"
            assert instance.proxy is proxy and proxy.is_running
            assert instance.started_at == started_at
            # A new connection on the updated route uses the new key right away.
            new_reader, new_writer = await _open_stream(port, "/openai/v1/chat")
            assert b"Bearer " + _KEY_ROTATED.encode() in upstream.received[-1]
            # The stream on the other route was not interrupted and completes.
            upstream.finish.set()
            rest = b""
            while not rest.endswith(b"0\r\n\r\n"):
                chunk = await asyncio.wait_for(stream_reader.read(65536), timeout=2)
                assert chunk, "stream on the other route was cut"
                rest += chunk
            assert b"final" in rest
            stream_writer.close()
            new_writer.close()
        finally:
            await _stop_listener(manager)


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_update_resets_cached_tls_context():
    port = _free_port()
    manager = InferencePrivacyProxyManager()
    await manager.create_proxy(
        "secure",
        InferencePrivacyProxyConfig(
            listen_port=port,
            routes=[ProxyRoute(path_prefix="/secure", target_endpoint="https://127.0.0.1:9")],
        ),
    )
    try:
        await manager.start_proxy("secure")
        instance = manager.get_global_instance()
        proxy = instance.proxy
        assert proxy._get_ssl_context(instance.config.routes[0]).verify_mode == ssl.CERT_REQUIRED  # noqa

        await manager.update_proxy(
            "secure",
            InferencePrivacyProxyConfig(
                routes=[
                    ProxyRoute(
                        path_prefix="/secure",
                        target_endpoint="https://127.0.0.1:9",
                        skip_cert_verify=True,
                    ),
                ],
            ),
        )

        assert instance.proxy is proxy
        assert proxy._get_ssl_context(instance.config.routes[0]).verify_mode == ssl.CERT_NONE  # noqa
    finally:
        await _stop_listener(manager)


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_update_keeps_route_prefix():
    port = _free_port()
    manager = await _manager_with_routes(port)
    try:
        await manager.start_proxy("openai")

        await manager.update_proxy(
            "openai",
            InferencePrivacyProxyConfig(routes=[_route("/renamed", api_key=_KEY_ROTATED)]),
        )

        instance = manager.get_global_instance()
        assert [r.path_prefix for r in instance.config.routes] == ["/openai", "/other"]
        assert instance.config.routes[0].api_key == _KEY_ROTATED
        assert instance.proxy.is_route_enabled("/openai")
        assert not instance.proxy.is_route_enabled("/renamed")
        assert (await manager.get_proxy("openai"))["state"] == "running"
    finally:
        await _stop_listener(manager)


class _KeepAliveUpstream:
    """Upstream that answers every request on a connection and keeps it open."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[bytes] = []
        self.closed = asyncio.Event()
        self.writers: list[asyncio.StreamWriter] = []

    def drop_connections(self) -> None:
        for writer in self.writers:
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)
        while True:
            data = await reader.read(65536)
            if not data:
                break
            self.received.append(data)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
        self.closed.set()
        writer.close()

    async def __aenter__(self) -> "_KeepAliveUpstream":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.server.close()

    @property
    def target(self) -> str:
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


def _request(path: str) -> bytes:
    return f"GET {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer x\r\n\r\n".encode()


async def _send_on(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, path: str) -> bytes:
    """Send a request on an existing connection; return the response or b"" if cut."""
    try:
        writer.write(_request(path))
        await writer.drain()
        return await asyncio.wait_for(reader.read(65536), timeout=2)
    except ConnectionError:
        return b""


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_reused_connection_does_not_reach_old_route_after_update():
    async with _KeepAliveUpstream() as old, _KeepAliveUpstream() as new:
        port = _free_port()
        manager = await _manager_with_routes(port, old.target)
        try:
            await manager.start_proxy("openai")
            await manager.start_proxy("other")
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            assert b"200 OK" in await _send_on(reader, writer, "/openai/v1/a")
            other_reader, other_writer = await asyncio.open_connection("127.0.0.1", port)
            assert b"200 OK" in await _send_on(other_reader, other_writer, "/other/v1/a")
            assert len(old.received) == 2

            await asyncio.wait_for(
                manager.update_proxy(
                    "openai",
                    InferencePrivacyProxyConfig(routes=[_route("/openai", new.target, api_key=_KEY_ROTATED)]),
                ),
                timeout=2,
            )

            # The pooled connection of the updated route was closed: reusing it
            # reaches neither the old upstream nor the old key.
            await asyncio.wait_for(old.closed.wait(), timeout=2)
            assert await _send_on(reader, writer, "/openai/v1/b") == b""
            assert len(old.received) == 2
            # The connection of the other route stays live.
            assert b"200 OK" in await _send_on(other_reader, other_writer, "/other/v1/b")
            assert len(old.received) == 3
            # A new connection on the updated route uses the new upstream and key.
            new_reader, new_writer = await asyncio.open_connection("127.0.0.1", port)
            assert b"200 OK" in await _send_on(new_reader, new_writer, "/openai/v1/c")
            assert b"Bearer " + _KEY_ROTATED.encode() in new.received[-1]
            for w in (writer, other_writer, new_writer):
                w.close()
                await w.wait_closed()
        finally:
            old.drop_connections()
            new.drop_connections()
            await _stop_listener(manager)


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_update_interrupts_in_flight_stream_on_updated_route():
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        manager = await _manager_with_routes(port, upstream.target)
        try:
            await manager.start_proxy("openai")
            reader, writer = await _open_stream(port, "/openai/v1/chat")

            await asyncio.wait_for(
                manager.update_proxy(
                    "openai",
                    InferencePrivacyProxyConfig(routes=[_route("/openai", upstream.target, api_key=_KEY_ROTATED)]),
                ),
                timeout=2,
            )

            try:
                rest = await asyncio.wait_for(reader.read(), timeout=2)
            except ConnectionResetError:
                rest = b""
            assert b"final" not in rest
            writer.close()
            await writer.wait_closed()
        finally:
            await _stop_listener(manager)


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_update_while_connecting_does_not_send_request_to_old_route(monkeypatch):
    async with _KeepAliveUpstream() as old:
        port = _free_port()
        manager = await _manager_with_routes(port, old.target)
        try:
            await manager.start_proxy("openai")
            instance = manager.get_global_instance()
            real_open_connection = asyncio.open_connection
            entered = asyncio.Event()
            release = asyncio.Event()

            async def gated_open_connection(*args, **kwargs):
                entered.set()
                await release.wait()
                return await real_open_connection(*args, **kwargs)

            reader, writer = await real_open_connection("127.0.0.1", port)
            monkeypatch.setattr(asyncio, "open_connection", gated_open_connection)
            writer.write(_request("/openai/v1/a"))
            await writer.drain()
            await asyncio.wait_for(entered.wait(), timeout=2)
            monkeypatch.setattr(asyncio, "open_connection", real_open_connection)

            await manager.update_proxy(
                "openai",
                InferencePrivacyProxyConfig(routes=[_route("/openai", old.target, api_key=_KEY_ROTATED)]),
            )
            release.set()

            await asyncio.wait_for(old.closed.wait(), timeout=2)
            assert old.received == []
            assert "route was updated while connecting" in instance.get_logs()
            writer.close()
            await writer.wait_closed()
        finally:
            await _stop_listener(manager)
