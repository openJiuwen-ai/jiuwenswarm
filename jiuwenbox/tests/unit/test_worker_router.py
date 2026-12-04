# pylint: disable=protected-access
"""Worker ids and the HTTP router in front of them."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from httpx import ASGITransport

from jiuwenbox.models.sandbox import (
    configured_worker_count,
    generate_sandbox_id,
    worker_for_sandbox_id,
)
from jiuwenbox.server.launcher import build_worker_env
from jiuwenbox.server.worker_router import create_router_app, forward_connection_limit, split_count
from tests.performance.conftest import _perf_client_kwargs, dedicated_perf_limits


def test_generate_sandbox_id_stays_unprefixed_without_a_worker_index(monkeypatch) -> None:
    monkeypatch.delenv("JIUWENBOX_WORKER_INDEX", raising=False)
    sandbox_id = generate_sandbox_id()
    assert sandbox_id.startswith("w") is False
    assert len(sandbox_id) == 12


def test_generate_sandbox_id_uses_the_worker_prefix(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENBOX_WORKER_INDEX", "3")
    sandbox_id = generate_sandbox_id()
    assert sandbox_id.startswith("w3-")
    assert len(sandbox_id) == 15


def test_prefixed_id_routes_to_that_worker_and_custom_ids_hash_stably() -> None:
    assert worker_for_sandbox_id("w2-abc123def456", 8) == 2
    assert worker_for_sandbox_id("w9-abc123def456", 8) == worker_for_sandbox_id("w9-abc123def456", 8)
    assert worker_for_sandbox_id("w9-abc123def456", 8) != 9
    first = worker_for_sandbox_id("my-sandbox", 8)
    assert first == worker_for_sandbox_id("my-sandbox", 8)
    assert 0 <= first < 8
    assert configured_worker_count() == 1


def test_worker_env_splits_the_pool_and_isolates_home() -> None:
    source = {
        "JIUWENBOX_WORKERS": "8",
        "JIUWENBOX_WARM_POOL": "128",
        "JIUWENBOX_WARM_POOL_WORKERS": "32",
        "JIUWENBOX_HOME": "/var/lib/jiuwenbox",
        "JIUWENBOX_LISTEN": "http://0.0.0.0:8321",
    }
    env = build_worker_env(1, 8, 8330, source)
    assert env["JIUWENBOX_WORKERS"] == "1"
    assert env["JIUWENBOX_WORKER_INDEX"] == "1"
    assert env["JIUWENBOX_LISTEN"] == "http://127.0.0.1:8331"
    assert env["JIUWENBOX_HOME"] == "/var/lib/jiuwenbox/workers/1"
    assert env["JIUWENBOX_WARM_POOL"] == "16"
    assert env["JIUWENBOX_WARM_POOL_WORKERS"] == "4"
    assert env["JIUWENBOX_NO_SUPERVISOR"] == "1"
    assert env["JIUWENBOX_SKIP_ORPHAN_NET_CLEANUP"] == "1"
    assert split_count(128, 8, 7) == 16
    assert sum(split_count(10, 3, index) for index in range(3)) == 10


class _Upstream:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bytes]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, str(request.url), request.content))
        path = request.url.path
        if path == "/health":
            index = 0 if request.url.port == 8330 else 1
            body = {
                "status": "ok",
                "version": "t",
                "runtime": "process",
                "landlock_supported": True,
                "sandboxes_active": index + 1,
            }
            return httpx.Response(200, json=body)
        if path == "/api/v1/sandboxes" and request.method == "GET":
            owner = "w0" if request.url.port == 8330 else "w1"
            return httpx.Response(200, json=[{"id": owner}])
        if path == "/api/v1/sandboxes" and request.method == "POST":
            return httpx.Response(201, json={"id": "created", "port": request.url.port})
        return httpx.Response(200, json={"port": request.url.port, "path": path})


@pytest.mark.asyncio
async def test_router_round_robin_hash_list_and_health() -> None:
    upstream = _Upstream()
    transport = httpx.MockTransport(upstream.handler)
    client = httpx.AsyncClient(transport=transport)
    app = create_router_app(["http://127.0.0.1:8330", "http://127.0.0.1:8331"], client)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://router") as router:
        first = await router.post("/api/v1/sandboxes", json={})
        second = await router.post("/api/v1/sandboxes", json={})
        custom = await router.post("/api/v1/sandboxes", json={"sandbox_id": "my-sandbox"})
        prefixed = await router.get("/api/v1/sandboxes/w1-abc123def456/stop")
        listed = await router.get("/api/v1/sandboxes")
        health = await router.get("/health")

    assert first.status_code == 201 and first.json()["port"] == 8330
    assert second.json()["port"] == 8331
    expected = worker_for_sandbox_id("my-sandbox", 2)
    assert custom.json()["port"] == 8330 + expected
    assert prefixed.json()["port"] == 8331
    assert prefixed.json()["path"] == "/api/v1/sandboxes/w1-abc123def456/stop"
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()} == {"w0", "w1"}
    assert health.status_code == 200
    assert health.json()["sandboxes_active"] == 3


@pytest.mark.asyncio
async def test_router_reports_a_down_worker() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
    app = create_router_app(["http://127.0.0.1:8330"], client)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://router") as router:
        response = await router.get("/api/v1/sandboxes/w0-abc123def456")
    body = json.loads(response.content)
    assert response.status_code == 503
    assert body["error"] == "worker_unavailable"


@pytest.mark.asyncio
async def test_each_worker_pool_is_at_least_the_create_gate(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENBOX_CREATE_CONCURRENCY", "16")
    app = create_router_app(["http://127.0.0.1:8330", "http://127.0.0.1:8331"])
    try:
        assert forward_connection_limit() == 16
        assert len(app.state.worker_clients) == 2
        assert app.state.worker_clients[0] is not app.state.worker_clients[1]
        for client in app.state.worker_clients:
            pool = client._transport._pool
            assert pool._max_connections >= 16
            assert pool._max_keepalive_connections >= 16
    finally:
        for client in app.state.worker_clients:
            await client.aclose()


@pytest.mark.asyncio
async def test_two_creates_for_one_worker_stay_in_flight_together() -> None:
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    inflight = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        if peak == 1:
            first_started.set()
            await release_first.wait()
        inflight -= 1
        return httpx.Response(201, json={"id": "created", "port": request.url.port})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_router_app(["http://127.0.0.1:8330"], client)

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://router") as router:
        async def post() -> None:
            response = await router.post("/api/v1/sandboxes", json={})
            assert response.status_code == 201

        first = asyncio.create_task(post())
        await asyncio.wait_for(first_started.wait(), timeout=2)
        second = asyncio.create_task(post())
        for _ in range(50):
            if peak >= 2:
                break
            await asyncio.sleep(0.01)
        release_first.set()
        await asyncio.gather(first, second)
    assert peak == 2


def test_uds_transport_opens_one_connection_per_inflight_post() -> None:
    limits = dedicated_perf_limits()
    first = _perf_client_kwargs("unix:///tmp/jiuwenbox.sock", httpx.Timeout(1.0), limits)
    second = _perf_client_kwargs("unix:///tmp/jiuwenbox.sock", httpx.Timeout(1.0), limits)
    assert first["transport"] is not second["transport"]
    for kwargs in (first, second):
        pool = kwargs["transport"]._pool
        assert pool._uds == "/tmp/jiuwenbox.sock"
        assert pool._max_connections == 1
        assert pool._max_keepalive_connections == 1
