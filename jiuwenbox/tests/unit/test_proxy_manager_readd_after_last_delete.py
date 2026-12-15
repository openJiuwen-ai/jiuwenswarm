"""Regression tests: deleting the last proxy route keeps the policy-enabled proxy manageable."""

from __future__ import annotations

import asyncio
import logging
import socket

import httpx
import pytest
from fastapi import FastAPI

from jiuwenbox.models.policy import InferencePrivacyProxyPolicy, ProxyBasicAuth, ProxyRouteEntry
from jiuwenbox.proxy import inference_privacy_proxy_manager as manager_module
from jiuwenbox.proxy.inference_privacy_proxy import InferencePrivacyProxyConfig, ProxyRoute
from jiuwenbox.proxy.inference_privacy_proxy_manager import (
    InferencePrivacyProxyManager,
    ProxyState,
)
from jiuwenbox.server.routes import proxy as proxy_routes

# Synthetic route keys: the proxy only needs distinct values to inject upstream.
_KEY_NEW = "-".join(("sk", "new"))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _listening(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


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


async def _loaded_manager(port: int, target: str) -> InferencePrivacyProxyManager:
    manager = InferencePrivacyProxyManager()
    await manager.load_from_policy(
        InferencePrivacyProxyPolicy(
            listen_port=port,
            listen_host="127.0.0.1",
            routes=[ProxyRouteEntry(path_prefix="/openai", target_endpoint=target)],
        ),
    )
    return manager


async def _stop_listener(manager: InferencePrivacyProxyManager) -> None:
    instance = manager.get_global_instance()
    if instance is not None and instance.proxy is not None:
        await instance.proxy.stop()


@pytest.mark.asyncio
async def test_delete_last_route_stops_listener_and_keeps_service():
    seen: list[bytes] = []
    upstream = await _upstream(seen)
    target = f"http://127.0.0.1:{upstream.sockets[0].getsockname()[1]}"
    port = _free_port()
    manager = await _loaded_manager(port, target)
    try:
        assert await _get(port, "/openai/v1/models") == 200

        assert await manager.delete_proxy("openai") == {"name": "openai", "deleted": True}

        instance = manager.get_global_instance()
        assert await manager.service_started()
        assert await manager.list_proxies() == []
        assert instance.proxy is None
        assert instance.state == ProxyState.STOPPED
        assert instance.started_at is None
        assert instance.route_states == {}
        assert not _listening(port)

        # Same shape as the REST create path: the request config has listen_port=0.
        created = await manager.create_proxy(
            "openai",
            InferencePrivacyProxyConfig(
                routes=[ProxyRoute(path_prefix="/openai", target_endpoint=target, api_key=_KEY_NEW)],
            ),
        )
        assert created["state"] == "stopped"
        assert not _listening(port)

        await manager.start_proxy("openai")
        proxy = await manager.get_proxy("openai")
        assert proxy["listen_port"] == port
        assert proxy["state"] == "running"
        assert await _get(port, "/openai/v1/models") == 200
        assert _KEY_NEW.encode() in seen[-1]
    finally:
        await _stop_listener(manager)
        upstream.close()
        await upstream.wait_closed()


@pytest.mark.asyncio
async def test_rest_readd_after_deleting_last_route(monkeypatch):
    port = _free_port()
    manager = await _loaded_manager(port, "http://127.0.0.1:9")
    monkeypatch.setattr(proxy_routes, "get_proxy_manager", lambda: manager)
    app = FastAPI()
    app.include_router(proxy_routes.router, prefix="/api/v1")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://box") as api:
            assert (await api.delete("/api/v1/proxies/openai")).status_code == 200
            listed = await api.get("/api/v1/proxies")
            assert listed.status_code == 200
            assert listed.json() == []

            created = await api.post(
                "/api/v1/proxies",
                json={"path_prefix": "/other", "target_endpoint": "http://127.0.0.1:9"},
            )
            assert created.status_code == 201
            assert created.json()["state"] == "stopped"
            assert [p["name"] for p in (await api.get("/api/v1/proxies")).json()] == ["other"]
    finally:
        await _stop_listener(manager)


@pytest.mark.asyncio
async def test_rest_still_503_when_proxy_never_configured(monkeypatch):
    manager = InferencePrivacyProxyManager()
    await manager.load_from_policy(InferencePrivacyProxyPolicy(listen_port=0))
    monkeypatch.setattr(proxy_routes, "get_proxy_manager", lambda: manager)
    app = FastAPI()
    app.include_router(proxy_routes.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://box") as api:
        response = await api.post(
            "/api/v1/proxies",
            json={"path_prefix": "/other", "target_endpoint": "http://127.0.0.1:9"},
        )
    assert response.status_code == 503


@pytest.mark.timeout(10)
@pytest.mark.asyncio
async def test_rest_still_503_without_proxy_policy(monkeypatch):
    manager = InferencePrivacyProxyManager()
    await manager.load_from_policy(None)
    monkeypatch.setattr(proxy_routes, "get_proxy_manager", lambda: manager)
    app = FastAPI()
    app.include_router(proxy_routes.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://box") as api:
        assert (await api.get("/api/v1/proxies")).status_code == 503


@pytest.mark.timeout(10)
@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_route", [False, True])
async def test_policy_without_valid_routes_accepts_api_routes(monkeypatch, tmp_path, invalid_route):
    routes = []
    if invalid_route:
        routes = [
            ProxyRouteEntry(
                path_prefix="/bad",
                target_endpoint="http://127.0.0.1:9",
                basic_auth=ProxyBasicAuth(username="u", password_file=str(tmp_path / "missing")),
            ),
        ]
    port = _free_port()
    manager = InferencePrivacyProxyManager()
    await manager.load_from_policy(
        InferencePrivacyProxyPolicy(listen_port=port, listen_host="127.0.0.1", routes=routes),
    )
    instance = manager.get_global_instance()
    assert instance is not None
    assert instance.proxy is None
    assert not _listening(port)

    monkeypatch.setattr(proxy_routes, "get_proxy_manager", lambda: manager)
    app = FastAPI()
    app.include_router(proxy_routes.router, prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://box") as api:
        assert (await api.get("/api/v1/proxies")).json() == []
        created = await api.post(
            "/api/v1/proxies",
            json={"path_prefix": "/other", "target_endpoint": "http://127.0.0.1:9"},
        )
        assert created.status_code == 201
        assert created.json()["state"] == "stopped"
        proxy = (await api.get("/api/v1/proxies/other")).json()
        assert proxy["listen_port"] == port
        assert proxy["listen_host"] == "127.0.0.1"


class _StreamingUpstream:
    """Upstream that sends a partial response and keeps the stream open."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[bytes] = []
        self.request_seen = asyncio.Event()
        self.closed_by_proxy = asyncio.Event()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.received.append(await reader.read(65536))
        self.request_seen.set()
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nfirst\r\n")
        await writer.drain()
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


_REQUEST = b"GET /openai/v1/models HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer x\r\n\r\n"


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


async def _run_operation(manager: InferencePrivacyProxyManager, operation: str) -> None:
    if operation == "stop":
        await manager.stop_proxy("openai")
    else:
        await manager.delete_proxy("openai")


async def _restart(manager: InferencePrivacyProxyManager, operation: str, target: str) -> None:
    if operation == "delete":
        await manager.create_proxy(
            "openai",
            InferencePrivacyProxyConfig(
                routes=[ProxyRoute(path_prefix="/openai", target_endpoint=target, api_key=_KEY_NEW)],
            ),
        )
    await manager.start_proxy("openai")


async def _connect_live_client(
    instance, upstream: "_StreamingUpstream", port: int, streaming: bool,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    await _wait_until(lambda: "New HTTP connection" in instance.get_logs())
    if streaming:
        writer.write(_REQUEST)
        await writer.drain()
        await asyncio.wait_for(upstream.request_seen.wait(), timeout=2)
        assert b"first" in await asyncio.wait_for(reader.read(65536), timeout=2)
    return reader, writer


@pytest.mark.timeout(15)
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["stop", "delete"])
@pytest.mark.parametrize("streaming", [False, True])
async def test_stop_or_delete_with_live_client_returns_promptly(operation, streaming):
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        manager = await _loaded_manager(port, upstream.target)
        instance = manager.get_global_instance()
        old_proxy = instance.proxy
        reader, writer = await _connect_live_client(instance, upstream, port, streaming)
        try:
            await asyncio.wait_for(_run_operation(manager, operation), timeout=2)

            # The old connection is cut and nothing more reaches the upstream.
            try:
                rest = await asyncio.wait_for(reader.read(), timeout=2)
            except ConnectionResetError:
                rest = b""
            assert rest == b""
            if streaming:
                await asyncio.wait_for(upstream.closed_by_proxy.wait(), timeout=2)
            before = list(upstream.received)
            try:
                writer.write(b"more-request-bytes")
                await writer.drain()
            except ConnectionError:
                pass
            assert upstream.received == before
            assert not old_proxy.is_running

            await asyncio.wait_for(_restart(manager, operation, upstream.target), timeout=2)
            new_reader, new_writer = await asyncio.open_connection("127.0.0.1", port)
            new_writer.write(_REQUEST)
            await new_writer.drain()
            assert b"first" in await asyncio.wait_for(new_reader.read(65536), timeout=2)
            assert upstream.received[-1].startswith(b"GET /v1/models")
            if operation == "delete":
                assert b"Bearer " + _KEY_NEW.encode() in upstream.received[-1]
            new_writer.close()
        finally:
            writer.close()
            await _stop_listener(manager)


@pytest.mark.timeout(15)
@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_update_with_live_client_returns_promptly(streaming):
    # Only the bound is asserted here: whether update restarts the listener
    # (and so cuts other connections) is owned by the update_proxy fix.
    async with _StreamingUpstream() as upstream:
        port = _free_port()
        manager = await _loaded_manager(port, upstream.target)
        instance = manager.get_global_instance()
        _, writer = await _connect_live_client(instance, upstream, port, streaming)
        try:
            result = await asyncio.wait_for(
                manager.update_proxy(
                    "openai",
                    InferencePrivacyProxyConfig(
                        routes=[ProxyRoute(path_prefix="/openai", target_endpoint=upstream.target, api_key=_KEY_NEW)],
                    ),
                ),
                timeout=2,
            )
            assert result["state"] == "running"
            assert _listening(port)
        finally:
            writer.close()
            await _stop_listener(manager)


@pytest.mark.asyncio
async def test_delete_last_never_started_route_keeps_instance():
    manager = InferencePrivacyProxyManager()
    await manager.create_proxy(
        "openai",
        InferencePrivacyProxyConfig(
            listen_port=_free_port(),
            routes=[ProxyRoute(path_prefix="/openai", target_endpoint="http://127.0.0.1:9")],
        ),
    )

    await manager.delete_proxy("openai")

    instance = manager.get_global_instance()
    assert instance is not None
    assert instance.proxy is None
    assert instance.state == ProxyState.STOPPED
    assert await manager.get_proxy("openai") is None


@pytest.mark.asyncio
async def test_delete_last_route_stop_failure_is_logged(monkeypatch, caplog):
    port = _free_port()
    manager = await _loaded_manager(port, "http://127.0.0.1:9")
    instance = manager.get_global_instance()
    live_proxy = instance.proxy
    instance.error_message = "stale"

    async def broken_stop() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(live_proxy, "stop", broken_stop)
    with caplog.at_level(logging.WARNING, logger=manager_module.logger.name):
        result = await manager.delete_proxy("openai")
    monkeypatch.undo()
    await live_proxy.stop()

    assert result == {"name": "openai", "deleted": True}
    assert instance.proxy is None
    assert instance.state == ProxyState.STOPPED
    assert instance.error_message is None
    assert "Error stopping proxy during delete" in caplog.text
