# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise Memory credentials at the public HTTP and SSE entry points."""

import asyncio

import httpx
import pytest

from jiuwenswarm.enterprise.memory_request_auth import bind_memory_key, current_memory_key
from jiuwenswarm.common.request_ext import INTERNAL_HEADER_NAME, encode_internal_header, get_ext
from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.agent_http_routes import build_http_app
from jiuwenswarm.server.app_services import AppServices


pytestmark = pytest.mark.usefixtures("isolated_enterprise_plane")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("route", ["/api/v1/chat", "/api/v1/chat/completions", "/api/v1/chat/resume"])
async def test_enterprise_memory_credentials_are_request_local(monkeypatch, route, stream):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    seen = []
    everyone_entered = asyncio.Event()
    observations = []
    requests = [
        ("first-key", {"X-Memory-Token": "first-key"}),
        ("second-key", {"X-Memory-Token": "second-key"}),
        (None, {}),
    ]

    async def handle(ctx):
        before = current_memory_key()
        seen.append(before)
        if len(seen) == len(requests):
            everyone_entered.set()
        await asyncio.wait_for(everyone_entered.wait(), timeout=5)
        observations.append((before, current_memory_key()))
        assert "x-memory-token" not in {name.lower() for name in get_ext()}
        assert "ext-injection" not in str(ctx.request.metadata)
        assert not any(key and key in str(ctx.request) for key, _ in requests)
        await ctx.sink.send_response(AgentResponse(
            request_id=ctx.request.request_id, channel_id="http", ok=True,
            payload={}, metadata=ctx.request.metadata,
        ))

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", handle)
    transport = httpx.ASGITransport(app=build_http_app(AppServices()))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async def post(headers):
            headers = {
                **headers,
                "X-Group-Id": "org", "X-User-Id": "alice",
                "accept": "text/event-stream" if stream else "application/json",
                INTERNAL_HEADER_NAME: encode_internal_header({"x-mEmory-Token": "ext-injection"}),
            }
            response = await client.post(
                route, headers=headers, params={"X-Memory-Token": "query-injection"},
                json={"is_stream": stream, "user_id": "alice",
                      "metadata": {"routing": {"group_id": "org"}, "ext": {"X-Memory-Token": "body-injection"}}},
            )
            assert response.status_code == 200
            assert all(value not in response.text for value in ("first-key", "second-key", "ext-injection"))

        with TenantContext.scoped("ambient", group_id="host", user_id="test"), bind_memory_key("ambient"):
            await asyncio.gather(*(post(headers) for _, headers in requests))
            assert current_memory_key() == "ambient"
    assert set(observations) == {(expected, expected) for expected, _ in requests}


@pytest.mark.asyncio
async def test_memory_credentials_end_with_the_originating_request(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    released = asyncio.Event()
    observers = []

    async def delayed():
        await released.wait()
        return current_memory_key()

    async def fail(ctx):
        assert current_memory_key() == "ephemeral"
        observers.append(asyncio.create_task(delayed()))
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", fail)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/chat", headers={"X-Memory-Token": "ephemeral", "X-Group-Id": "org", "X-User-Id": "alice"},
            json={"user_id": "alice", "metadata": {"routing": {"group_id": "org"}}},
        )
    released.set()
    assert await observers[0] is None
    assert response.status_code == 500
    assert "ephemeral" not in response.text
    assert current_memory_key() is None


@pytest.mark.asyncio
async def test_memory_credentials_reject_ambiguous_headers(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())), base_url="http://test",
    ) as client:
        for headers in (
            [("X-Memory-Token", "duplicate-first"), ("X-Memory-Token", "duplicate-second")],
            [("X-Memory-Token", "duplicate-first,duplicate-second")],
        ):
            response = await client.post("/api/v1/chat", headers=headers, json={})
            assert response.status_code == 400
            assert "duplicate" not in response.text


@pytest.mark.asyncio
async def test_personal_chat_ignores_memory_credentials(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    observed = []

    async def handle(ctx):
        observed.append(current_memory_key())
        await ctx.sink.send_response(AgentResponse(request_id="test", channel_id="http", ok=True, payload={}))

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", handle)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())), base_url="http://test",
    ) as client:
        response = await client.post("/api/v1/chat", headers={"X-Memory-Token": "ignored"}, json={})
    assert response.status_code == 200
    assert observed == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["chat", "chat/completions", "chat/resume"])
async def test_explicit_routing_prevents_fallback_and_allows_literal_default(monkeypatch, route):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    observed = []

    async def handle(ctx):
        observed.append(current_memory_key())
        with TenantContext.scoped("other", group_id="other", user_id="default"):
            assert current_memory_key() is None
        await ctx.sink.send_response(AgentResponse(request_id="id", channel_id="http", ok=True, payload={}))

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", handle)
    url = f"/api/v1/{route}"
    body = {"user_id": "default", "metadata": {"routing": {"group_id": "default"}}}
    headers = {"X-Memory-Token": "test-key", "X-Group-Id": "default", "X-User-Id": "default"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())), base_url="http://test",
    ) as client:
        for name in ("X-Group-Id", "X-User-Id"):
            missing = {field: value for field, value in headers.items() if field != name}
            assert (await client.post(url, json=body, headers=missing)).status_code == 400
            duplicates = [*headers.items(), (name, "other")]
            assert (await client.post(url, json=body, headers=duplicates)).status_code == 400
        if route == "chat":
            assert (await client.post(url, json={}, headers=headers)).status_code == 400
            assert (await client.post(url, json={**body, "user_id": "other"}, headers=headers)).status_code == 403
        assert (await client.post(url, json=body, headers=headers)).status_code == 200
    assert observed == ["test-key"]


@pytest.mark.asyncio
async def test_memory_error_uses_enterprise_user_or_default_language(monkeypatch):
    from jiuwenswarm.common.i18n import t
    from jiuwenswarm.enterprise.config import preferred_language

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    lookups = []

    async def preference(user_id):
        lookups.append(user_id)
        return "zh" if user_id == "alice" else "en"

    monkeypatch.setattr(preferred_language, "_db_get_language", preference)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())), base_url="http://test",
    ) as client:
        for routing, language in (({"X-User-Id": "alice"}, "zh"), ({}, "en")):
            response = await client.post("/api/v1/chat/resume", headers={**routing, "X-Memory-Token": "test-key"})
            assert response.status_code == 400
            detail = response.json()["detail"]
            assert detail == t("enterprise.memory_http.explicit_routing_required", language=language)
            assert detail != "enterprise.memory_http.explicit_routing_required"
    assert lookups == ["alice", preferred_language.DEFAULT_USER_ID]
