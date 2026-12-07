"""Regression tests: deleting a proxy route clears its enabled prefix and route state."""
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import socket
import ssl

import httpx
import pytest

from jiuwenbox.proxy.inference_privacy_proxy import InferencePrivacyProxyConfig, ProxyRoute
from jiuwenbox.proxy.inference_privacy_proxy_manager import (
    InferencePrivacyProxyManager,
    ProxyState,
)

# Synthetic route keys: the proxy only needs distinct values to inject upstream.
_KEY_OLD = "-".join(("sk", "old"))
_KEY_NEW = "-".join(("sk", "new"))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _route(prefix: str, target: str, api_key: str = _KEY_OLD) -> ProxyRoute:
    return ProxyRoute(path_prefix=prefix, target_endpoint=target, api_key=api_key)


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


def _listening(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


class _Env:
    def __init__(self) -> None:
        self.seen: list[bytes] = []
        self.port = _free_port()
        self.manager = InferencePrivacyProxyManager()
        self.upstream: asyncio.Server | None = None
        self.target = ""

    async def __aenter__(self) -> "_Env":
        self.upstream = await _upstream(self.seen)
        self.target = f"http://127.0.0.1:{self.upstream.sockets[0].getsockname()[1]}"
        config = InferencePrivacyProxyConfig(
            listen_port=self.port,
            routes=[_route("/openai", self.target), _route("/keep", self.target)],
        )
        await self.manager.create_proxy("openai", config)
        return self

    async def __aexit__(self, *exc: object) -> None:
        instance = self.manager.get_global_instance()
        if instance is not None and instance.proxy is not None:
            await instance.proxy.stop()
        self.upstream.close()
        await self.upstream.wait_closed()


@pytest.mark.asyncio
async def test_recreated_route_does_not_forward_until_started():
    async with _Env() as env:
        await env.manager.start_proxy("openai")
        await env.manager.start_proxy("keep")

        await env.manager.delete_proxy("openai")
        created = await env.manager.create_proxy(
            "openai",
            InferencePrivacyProxyConfig(routes=[_route("/openai", env.target, api_key=_KEY_NEW)]),
        )

        assert created["state"] == "stopped"
        env.seen.clear()
        assert await _get(env.port, "/openai/v1/models") == 404
        assert env.seen == []
        assert await _get(env.port, "/keep/v1/models") == 200

        await env.manager.start_proxy("openai")
        assert await _get(env.port, "/openai/v1/models") == 200
        assert _KEY_NEW.encode() in env.seen[-1]


@pytest.mark.asyncio
async def test_delete_running_route_then_stop_rest_stops_listener():
    async with _Env() as env:
        await env.manager.start_proxy("openai")
        await env.manager.start_proxy("keep")

        await env.manager.delete_proxy("openai")
        instance = env.manager.get_global_instance()
        assert "openai" not in instance.route_states
        assert instance.proxy is not None and instance.proxy.is_running

        await env.manager.stop_proxy("keep")

        assert instance.proxy is None
        assert instance.state == ProxyState.STOPPED
        assert not _listening(env.port)


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_delete_only_running_route_stops_listener_like_stop_proxy():
    async with _Env() as env:
        await env.manager.start_proxy("openai")

        await env.manager.delete_proxy("openai")

        instance = env.manager.get_global_instance()
        assert instance.proxy is None
        assert instance.state == ProxyState.STOPPED
        assert instance.started_at is None
        assert set(instance.route_states) == {"keep"}
        assert (await env.manager.get_proxy("keep"))["state"] == "stopped"
        assert not _listening(env.port)

        await env.manager.start_proxy("keep")
        assert await _get(env.port, "/keep/v1/models") == 200


@pytest.mark.asyncio
async def test_delete_never_started_route_clears_state():
    async with _Env() as env:
        await env.manager.delete_proxy("openai")

        instance = env.manager.get_global_instance()
        assert instance.proxy is None
        assert set(instance.route_states) == {"keep"}
        assert [p["name"] for p in await env.manager.list_proxies()] == ["keep"]


@pytest.mark.asyncio
async def test_delete_returns_promptly_with_idle_keepalive_client():
    async with _Env() as env:
        await env.manager.start_proxy("openai")
        # An idle pooled client connection must not block route deletion, even
        # when the deleted route was the only enabled one.
        _, writer = await asyncio.open_connection("127.0.0.1", env.port)
        try:
            result = await asyncio.wait_for(env.manager.delete_proxy("openai"), timeout=2)
            assert result == {"name": "openai", "deleted": True}
            assert await asyncio.wait_for(env.manager.list_proxies(), timeout=2)
        finally:
            writer.close()
            await writer.wait_closed()


@pytest.mark.asyncio
async def test_delete_nonexistent_route_raises():
    async with _Env() as env:
        with pytest.raises(ValueError, match="not found"):
            await env.manager.delete_proxy("missing")


class _KeepAliveUpstream:
    """Upstream that answers every request on a connection and keeps it open."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[bytes] = []
        self.closed = asyncio.Event()
        self.writers: list[asyncio.StreamWriter] = []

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

    def drop_connections(self) -> None:
        for writer in self.writers:
            writer.close()

    async def __aenter__(self) -> "_KeepAliveUpstream":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.drop_connections()
        self.server.close()

    @property
    def target(self) -> str:
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


async def _send_on(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, path: str) -> bytes:
    """Send a request on an existing connection; return the response or b"" if cut."""
    try:
        writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer x\r\n\r\n".encode())
        await writer.drain()
        return await asyncio.wait_for(reader.read(65536), timeout=2)
    except ConnectionError:
        return b""


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_reused_connection_does_not_reach_old_route_after_delete_and_recreate():
    async with _KeepAliveUpstream() as old, _KeepAliveUpstream() as new:
        port = _free_port()
        manager = InferencePrivacyProxyManager()
        await manager.create_proxy(
            "openai",
            InferencePrivacyProxyConfig(
                listen_port=port,
                routes=[_route("/openai", old.target), _route("/keep", old.target)],
            ),
        )
        writers: list[asyncio.StreamWriter] = []
        try:
            await manager.start_proxy("openai")
            await manager.start_proxy("keep")
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            keep_reader, keep_writer = await asyncio.open_connection("127.0.0.1", port)
            writers += [writer, keep_writer]
            assert b"200 OK" in await _send_on(reader, writer, "/openai/v1/a")
            assert b"200 OK" in await _send_on(keep_reader, keep_writer, "/keep/v1/a")
            assert len(old.received) == 2

            await asyncio.wait_for(manager.delete_proxy("openai"), timeout=2)
            await manager.create_proxy(
                "openai",
                InferencePrivacyProxyConfig(routes=[_route("/openai", new.target, api_key=_KEY_NEW)]),
            )
            await manager.start_proxy("openai")

            # The pooled connection of the deleted route was closed with it.
            await asyncio.wait_for(old.closed.wait(), timeout=2)
            assert await _send_on(reader, writer, "/openai/v1/b") == b""
            assert len(old.received) == 2
            # The other route's pooled connection is untouched.
            assert b"200 OK" in await _send_on(keep_reader, keep_writer, "/keep/v1/b")
            assert len(old.received) == 3
            # A new connection reaches the re-created route only.
            new_reader, new_writer = await asyncio.open_connection("127.0.0.1", port)
            writers.append(new_writer)
            assert b"200 OK" in await _send_on(new_reader, new_writer, "/openai/v1/c")
            assert b"Bearer " + _KEY_NEW.encode() in new.received[-1]
        finally:
            for w in writers:
                w.close()
            old.drop_connections()
            new.drop_connections()
            instance = manager.get_global_instance()
            if instance.proxy is not None:
                await instance.proxy.stop()


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_delete_drops_cached_tls_context_of_route():
    port = _free_port()
    manager = InferencePrivacyProxyManager()
    await manager.create_proxy(
        "secure",
        InferencePrivacyProxyConfig(
            listen_port=port,
            routes=[
                ProxyRoute(path_prefix="/secure", target_endpoint="https://127.0.0.1:9"),
                ProxyRoute(path_prefix="/keep", target_endpoint="https://127.0.0.1:9"),
            ],
        ),
    )
    try:
        await manager.start_proxy("secure")
        await manager.start_proxy("keep")
        instance = manager.get_global_instance()
        proxy = instance.proxy
        assert proxy._get_ssl_context(instance.config.routes[0]).verify_mode == ssl.CERT_REQUIRED  # noqa
        keep_ctx = proxy._get_ssl_context(instance.config.routes[1])  # noqa

        await manager.delete_proxy("secure")
        await manager.create_proxy(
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
        recreated = next(r for r in instance.config.routes if r.path_prefix == "/secure")
        assert proxy._get_ssl_context(recreated).verify_mode == ssl.CERT_NONE  # noqa
        assert proxy._get_ssl_context(instance.config.routes[0]) is keep_ctx  # noqa
    finally:
        if manager.get_global_instance().proxy is not None:
            await manager.get_global_instance().proxy.stop()


async def _two_route_manager(port: int, target: str, first: str, second: str) -> InferencePrivacyProxyManager:
    manager = InferencePrivacyProxyManager()
    await manager.create_proxy(
        first.lstrip("/"),
        InferencePrivacyProxyConfig(listen_port=port, routes=[_route(first, target), _route(second, target)]),
    )
    await manager.start_proxy(first.lstrip("/"))
    await manager.start_proxy(second.lstrip("/"))
    return manager


async def _close_all(manager: InferencePrivacyProxyManager, writers: list[asyncio.StreamWriter]) -> None:
    for w in writers:
        w.close()
        try:
            await w.wait_closed()
        except ConnectionError:
            pass
    instance = manager.get_global_instance()
    if instance.proxy is not None:
        await instance.proxy.stop()


@pytest.mark.timeout(15)
@pytest.mark.asyncio
async def test_stop_route_closes_its_connections_while_listener_keeps_running():
    async with _KeepAliveUpstream() as upstream:
        port = _free_port()
        manager = await _two_route_manager(port, upstream.target, "/openai", "/keep")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        keep_reader, keep_writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            assert b"200 OK" in await _send_on(reader, writer, "/openai/v1/a")
            assert b"200 OK" in await _send_on(keep_reader, keep_writer, "/keep/v1/a")

            await asyncio.wait_for(manager.stop_proxy("openai"), timeout=2)

            proxy = manager.get_global_instance().proxy
            assert proxy is not None and proxy.is_running
            # The stopped route's pooled connection no longer forwards.
            assert await _send_on(reader, writer, "/openai/v1/b") == b""
            assert len(upstream.received) == 2
            # The running route's pooled connection is untouched.
            assert b"200 OK" in await _send_on(keep_reader, keep_writer, "/keep/v1/b")
            assert len(upstream.received) == 3
        finally:
            upstream.drop_connections()
            await _close_all(manager, [writer, keep_writer])


@pytest.mark.timeout(15)
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["update", "delete", "stop"])
async def test_route_operation_closes_only_exact_prefix_connections(operation):
    async with _KeepAliveUpstream() as upstream:
        port = _free_port()
        manager = await _two_route_manager(port, upstream.target, "/a", "/ab")
        a_reader, a_writer = await asyncio.open_connection("127.0.0.1", port)
        ab_reader, ab_writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            assert b"200 OK" in await _send_on(a_reader, a_writer, "/a/v1/x")
            assert b"200 OK" in await _send_on(ab_reader, ab_writer, "/ab/v1/x")

            if operation == "update":
                operation_call = manager.update_proxy(
                    "a",
                    InferencePrivacyProxyConfig(routes=[_route("/a", upstream.target, api_key=_KEY_NEW)]),
                )
            elif operation == "delete":
                operation_call = manager.delete_proxy("a")
            else:
                operation_call = manager.stop_proxy("a")
            await asyncio.wait_for(operation_call, timeout=2)

            assert await _send_on(a_reader, a_writer, "/a/v1/y") == b""
            assert len(upstream.received) == 2
            assert b"200 OK" in await _send_on(ab_reader, ab_writer, "/ab/v1/y")
            # Later requests on an established tunnel are passed through as-is.
            assert upstream.received[-1].startswith(b"GET /ab/v1/y")
            assert len(upstream.received) == 3
            assert (await manager.get_proxy("ab"))["state"] == "running"
        finally:
            upstream.drop_connections()
            await _close_all(manager, [a_writer, ab_writer])
