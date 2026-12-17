# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The user backend forwards data requests to the Gateway unchanged.

Authentication, declared-identity reconciliation and admission are decided by the
Gateway for every forwarded request. The user backend only selects the instance
and keeps authenticating its own control endpoints.
"""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import uvicorn
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import InvalidStatus
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, insert
from sqlalchemy.ext.asyncio import create_async_engine

from jiuwenswarm.channels.web.enterprise_web_server.enterprise_backend import Settings, create_app
from jiuwenswarm.channels.web.enterprise_web_server.enterprise_catalog import Catalog

_COOKIE = "cluster_id=X"


def _settings(tmp_path) -> Settings:
    return Settings(
        database=URL.create("sqlite+aiosqlite", database=str(tmp_path / "manager.db")),
        schema=None, identity="https://identity.example", manager="",
        default_http="", default_ws="",
    )


async def _database(settings: Settings) -> None:
    """One instance the browser can select, and a grant that lets Alice select it."""
    catalog = Catalog(None)
    engine = create_async_engine(settings.database)
    try:
        async with engine.begin() as db:
            await db.run_sync(catalog.instances.metadata.create_all)
            await db.execute(insert(catalog.instances), [{
                "cluster_id": "X", "cluster_name": "Cluster X",
                "gateway_http": "http://gateway-x:19000", "gateway_ws": "ws://gateway-x:19000",
            }])
            await db.execute(insert(catalog.grants), [{
                "cluster_id": "X", "subject_type": "user", "subject_id": "alice",
                "login_policy": "allow", "enabled": True,
            }])
    finally:
        await engine.dispose()


@pytest.fixture
def backend(monkeypatch, tmp_path):
    """The user backend with a recorded Gateway and identity service behind it."""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    settings = _settings(tmp_path)
    asyncio.run(_database(settings))
    forwarded: list[httpx.Request] = []
    identity_calls: list[httpx.Request] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        forwarded.append(request)
        # The proxy streams the Gateway response; give it a stream it can read.
        return httpx.Response(200, stream=httpx.ByteStream(request.url.path.encode()))

    def identity(request: httpx.Request) -> httpx.Response:
        identity_calls.append(request)
        if request.headers.get("Authorization") == "Bearer alice":
            return httpx.Response(200, json={"user_id": "alice", "orgs": [{"group_id": "A"}]})
        return httpx.Response(401, json={})

    async_client = httpx.AsyncClient

    def client(**kwargs):
        # The lifespan creates the Gateway client with a cookie jar and the
        # identity client without one.
        transport = httpx.MockTransport(gateway if "cookies" in kwargs else identity)
        return async_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    app = create_app(settings)
    with TestClient(app) as browser:
        yield SimpleNamespace(browser=browser, forwarded=forwarded, identity_calls=identity_calls)


def test_a_data_request_is_forwarded_unchanged(backend):
    response = backend.browser.get(
        "/gateway-api/v1/chat/completions?session_id=s-1",
        headers={
            "Authorization": "Bearer whatever-the-browser-sent",
            "X-User-Id": "declared-by-client",
            "X-Bot-Id": "bot-1",
            "Cookie": f"{_COOKIE}; openjiuwen_user_access_token=cookie-token",
        },
    )

    assert response.status_code == 200
    assert response.text == "/api/v1/chat/completions"
    request = backend.forwarded[0]
    # The Gateway authenticates with these; nothing is replaced or added here.
    assert request.headers["authorization"] == "Bearer whatever-the-browser-sent"
    assert request.headers["cookie"] == f"{_COOKIE}; openjiuwen_user_access_token=cookie-token"
    assert request.headers["x-user-id"] == "declared-by-client"
    assert request.headers["x-bot-id"] == "bot-1"
    assert backend.identity_calls == []


def test_the_request_body_is_forwarded_as_sent(backend):
    body = {"session_id": "s-1", "query": "hello", "user_id": "declared-by-client"}

    response = backend.browser.post(
        "/api/v1/chat/completions", json=body,
        headers={"Authorization": "Bearer whatever", "Cookie": _COOKIE},
    )

    assert response.status_code == 200
    assert json.loads(backend.forwarded[0].content) == body
    assert backend.identity_calls == []


@pytest.mark.parametrize("cookie", ["", "cluster_id=unknown"])
def test_a_request_without_a_selected_instance_never_reaches_the_gateway(backend, cookie):
    headers = {"Authorization": "Bearer alice"} | ({"Cookie": cookie} if cookie else {})

    response = backend.browser.get("/api/v1/sessions", headers=headers)

    assert response.status_code == 403
    assert backend.forwarded == []
    assert backend.identity_calls == []


def test_selecting_an_instance_still_requires_a_valid_session(backend):
    # No credentials: the control endpoint refuses before anything is forwarded.
    denied = backend.browser.post("/api/v1/user-console/active-cluster", json={"cluster_id": "X"})
    assert denied.status_code == 401
    assert backend.browser.cookies.get("cluster_id") is None

    selected = backend.browser.post(
        "/api/v1/user-console/active-cluster", json={"cluster_id": "X"},
        headers={"Authorization": "Bearer alice"},
    )
    assert selected.status_code == 200
    assert selected.json()["data"] == {"cluster_id": "X"}
    assert backend.browser.cookies["cluster_id"] == "X"

    # An instance the user has no grant for is still refused here.
    other = backend.browser.post(
        "/api/v1/user-console/active-cluster", json={"cluster_id": "Y"},
        headers={"Authorization": "Bearer alice"},
    )
    assert other.status_code == 403
    assert backend.forwarded == []


def test_agent_contexts_still_authenticate_the_user(backend):
    response = backend.browser.get(
        "/api/v1/user-console/agent-contexts", headers={"Authorization": "Bearer alice"},
    )

    assert response.status_code == 200
    # Alice holds a grant but no Agent is configured for the instance.
    assert response.json()["data"] == {"contexts": [], "empty_reason": "no_grant"}
    assert backend.forwarded == []


@pytest.fixture
def served(monkeypatch, tmp_path):
    """The user backend served over a real socket, with the Gateway end recorded."""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    settings = _settings(tmp_path)
    asyncio.run(_database(settings))
    seen: dict = {}

    def gateway(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(b""))

    async_client = httpx.AsyncClient

    def client(**kwargs):
        if "transport" in kwargs:
            return async_client(**kwargs)
        return async_client(transport=httpx.MockTransport(gateway), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)

    def connect(url, *, extra_headers, max_size):
        seen["url"] = url
        seen["headers"] = {name.lower(): value for name, value in extra_headers}

        class _Connection:
            async def __aenter__(self):
                return _GatewaySocket(seen.setdefault("uplink", []))

            async def __aexit__(self, *exc):
                return False

        return _Connection()

    monkeypatch.setattr("jiuwenswarm.channels.web.enterprise_web_server.enterprise_backend.connect_ws", connect)
    server = uvicorn.Server(uvicorn.Config(
        create_app(settings), host="127.0.0.1", port=0, log_level="warning", lifespan="on",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    host, port = next(iter(next(iter(server.servers)).sockets)).getsockname()[:2]
    try:
        yield f"ws://{host}:{port}", seen
    finally:
        server.should_exit = True
        thread.join(timeout=10)


class _GatewaySocket:
    """Stand-in for the Gateway end of the forwarded WebSocket."""

    def __init__(self, sink: list) -> None:
        self.sink = sink

    async def send(self, data) -> None:
        self.sink.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        # Nothing comes downstream in these tests; wait until the connection closes.
        await asyncio.sleep(3600)
        raise StopAsyncIteration


_HEADERS = {
    "Authorization": "Bearer whatever",
    "X-User-Id": "declared-by-client",
    "Cookie": _COOKIE,
}


@pytest.mark.asyncio
async def test_a_websocket_is_forwarded_unchanged(served):
    url, seen = served

    async with websocket_connect(f"{url}/ws?bot_id=bot-1&session_id=s-1", additional_headers=_HEADERS) as browser:
        await browser.send('{"type":"req","id":"1","method":"chat.send"}')
        await browser.send('{"type":"req","id":"2","method":"chat.send"}')
        # The proxy re-checks nothing between messages: every message goes out.
        deadline = time.monotonic() + 5
        while len(seen.get("uplink", [])) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

    assert [json.loads(item)["id"] for item in seen["uplink"]] == ["1", "2"]
    assert seen["url"] == "ws://gateway-x:19000/ws?bot_id=bot-1&session_id=s-1"
    # Nothing is replaced or added: the Gateway receives what the browser sent.
    assert seen["headers"]["authorization"] == "Bearer whatever"
    assert seen["headers"]["x-user-id"] == "declared-by-client"
    assert seen["headers"]["cookie"] == _COOKIE


@pytest.mark.asyncio
async def test_a_websocket_without_a_selected_instance_is_refused(served):
    url, seen = served

    # A handshake refused before it is accepted reaches the browser as HTTP 403.
    with pytest.raises(InvalidStatus) as refused:
        async with websocket_connect(f"{url}/ws", additional_headers={"Cookie": "cluster_id=unknown"}):
            pass

    assert refused.value.response.status_code == 403
    assert "url" not in seen
