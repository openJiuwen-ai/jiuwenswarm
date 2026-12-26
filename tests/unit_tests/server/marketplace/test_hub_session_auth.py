# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import httpx
import pytest

from jiuwenswarm.server.runtime.marketplace import hub_session_auth
from jiuwenswarm.server.runtime.marketplace.hub_session_auth import (
    HubSessionAuthError,
    ensure_hub_session_token,
    invalidate_hub_session_token,
    is_hub_session_token,
    reset_hub_session_cache,
    session_token_from_set_cookie,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    reset_hub_session_cache()
    yield
    reset_hub_session_cache()


def test_session_token_prefix_and_cookie_parser():
    assert is_hub_session_token("skhub_sess_abc")
    assert not is_hub_session_token("gitcode-pat")
    token = session_token_from_set_cookie(
        [
            "HWWAFSESID=ignore; path=/",
            "skillhub_session=skhub_sess_from_cookie; HttpOnly; Path=/",
        ]
    )
    assert token == "skhub_sess_from_cookie"


@pytest.mark.asyncio
async def test_ensure_hub_session_token_exchanges_provider_token():
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/api/v1/auth/token"
        assert request.headers["authorization"] == "Bearer gitcode-pat"
        assert request.headers["x-oauth-provider"] == "gitcode"
        return httpx.Response(
            200,
            json={"code": 200, "data": {"token": "skhub_sess_exchanged"}},
        )

    token = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=httpx.MockTransport(handler),
    )
    assert token == "skhub_sess_exchanged"
    cached = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=httpx.MockTransport(handler),
    )
    assert cached == "skhub_sess_exchanged"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_ensure_hub_session_token_keeps_session_and_keycloak_tokens():
    async def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("session and keycloak tokens must not be exchanged")

    transport = httpx.MockTransport(handler)
    assert (
        await ensure_hub_session_token(
            "https://hub.example.test",
            "skhub_sess_ready",
            transport=transport,
        )
        == "skhub_sess_ready"
    )
    assert (
        await ensure_hub_session_token(
            "https://hub.example.test",
            "keycloak-jwt",
            provider="keycloak",
            transport=transport,
        )
        == "keycloak-jwt"
    )


@pytest.mark.asyncio
async def test_ensure_hub_session_token_falls_back_when_exchange_missing():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "not found"})

    token = await ensure_hub_session_token(
        "https://old-hub.example.test",
        "legacy-pat",
        provider="github",
        transport=httpx.MockTransport(handler),
    )
    assert token == "legacy-pat"


@pytest.mark.asyncio
async def test_ensure_hub_session_token_rejects_unauthorized_exchange():
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "invalid"})

    with pytest.raises(HubSessionAuthError) as exc:
        await ensure_hub_session_token(
            "https://hub.example.test",
            "expired-pat",
            transport=httpx.MockTransport(handler),
        )
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_ensure_hub_session_token_reexchanges_after_cache_ttl(monkeypatch):
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        token = "skhub_sess_first" if len(requests) == 1 else "skhub_sess_second"
        return httpx.Response(200, json={"code": 200, "data": {"token": token}})

    transport = httpx.MockTransport(handler)
    first = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=transport,
    )
    monkeypatch.setattr(hub_session_auth, "SESSION_CACHE_TTL_SECONDS", 0.0)
    second = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=transport,
    )
    assert first == "skhub_sess_first"
    assert second == "skhub_sess_second"
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_ensure_hub_session_token_retries_github_when_provider_omitted():
    providers = []

    async def handler(request: httpx.Request) -> httpx.Response:
        providers.append(request.headers.get("x-oauth-provider"))
        if request.headers.get("x-oauth-provider") != "github":
            return httpx.Response(401, json={"detail": "invalid"})
        return httpx.Response(
            200,
            json={"code": 200, "data": {"token": "skhub_sess_github"}},
        )

    token = await ensure_hub_session_token(
        "https://hub.example.test",
        "github-pat",
        transport=httpx.MockTransport(handler),
    )
    assert token == "skhub_sess_github"
    assert providers == [None, "github"]


@pytest.mark.asyncio
async def test_invalidate_hub_session_token_forces_reexchange():
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        token = "skhub_sess_old" if len(requests) == 1 else "skhub_sess_new"
        return httpx.Response(200, json={"code": 200, "data": {"token": token}})

    transport = httpx.MockTransport(handler)
    first = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=transport,
    )
    invalidate_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
    )
    second = await ensure_hub_session_token(
        "https://hub.example.test",
        "gitcode-pat",
        provider="gitcode",
        transport=transport,
    )
    assert first == "skhub_sess_old"
    assert second == "skhub_sess_new"
    assert len(requests) == 2
