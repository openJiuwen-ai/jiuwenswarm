# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest

from jiuwenswarm.channels.web import hub_oauth
from jiuwenswarm.channels.web.enterprise_web_server.enterprise_hub_oauth import register


@dataclass(frozen=True)
class _FakeUser:
    user_id: str


def _build_app() -> FastAPI:
    app = FastAPI()

    async def current_user(request: Request) -> _FakeUser:
        uid = request.headers.get("x-test-user", "").strip()
        if not uid:
            raise HTTPException(401, "unauthorized")
        return _FakeUser(user_id=uid)

    register(app, current_user)
    return app


def test_enterprise_hub_oauth_isolates_flows_by_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLHUB_OAUTH_BASE_URL", "https://hub.example")
    hub_oauth._attempts.clear()

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size=None) -> bytes:
            return json.dumps(
                {
                    "data": {
                        "provider": "gitcode",
                        "access_token": "alice-token",
                        "user": {"login": "alice"},
                    }
                }
            ).encode()

    monkeypatch.setattr(hub_oauth, "urlopen", lambda _req, timeout=15: _Response())
    client = TestClient(_build_app())

    # Unauthenticated requests are rejected.
    unauth = client.post(
        "/marketplace-oauth/hub/start",
        json={"provider": "gitcode"},
        headers={"Host": "127.0.0.1:6173"},
    )
    assert unauth.status_code == 401

    # Alice starts an OAuth flow.
    started_resp = client.post(
        "/marketplace-oauth/hub/start",
        json={"provider": "gitcode"},
        headers={"Host": "127.0.0.1:6173", "X-Test-User": "alice"},
    )
    assert started_resp.status_code == 200
    assert started_resp.headers["cache-control"] == "no-store"
    assert started_resp.headers["referrer-policy"] == "no-referrer"
    started = started_resp.json()
    authorize = urlparse(started["authorize_url"])
    redirect_to = parse_qs(authorize.query)["redirect_to"][0]
    flow = parse_qs(urlparse(redirect_to).query)["flow"][0]
    assert flow == started["flow"]

    # Callback completes the flow and redirects to /oauth/hub/done.
    cb = client.get(
        "/oauth/hub/callback",
        params={"flow": flow, "oauth_session": "one-time-session", "oauth_provider": "gitcode"},
        follow_redirects=False,
    )
    assert cb.status_code == 303
    assert cb.headers["location"] == "/oauth/hub/done"
    assert cb.headers["cache-control"] == "no-store"

    done = client.get("/oauth/hub/done")
    assert done.status_code == 200
    assert "window.close()" in done.text

    # Bob cannot claim Alice's completed flow even with the exact flow + claim.
    bob = client.post(
        "/marketplace-oauth/hub/result",
        json={"flow": flow, "claim": started["claim"]},
        headers={"X-Test-User": "bob"},
    )
    assert bob.status_code == 404

    # Alice can still claim her own completed flow once.
    alice = client.post(
        "/marketplace-oauth/hub/result",
        json={"flow": flow, "claim": started["claim"]},
        headers={"X-Test-User": "alice"},
    )
    assert alice.status_code == 200
    assert alice.json()["access_token"] == "alice-token"

    # Flow is consumed after successful claim.
    again = client.post(
        "/marketplace-oauth/hub/result",
        json={"flow": flow, "claim": started["claim"]},
        headers={"X-Test-User": "alice"},
    )
    assert again.status_code == 404


def test_enterprise_hub_oauth_rejects_bad_content_type_oversized_and_invalid_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKILLHUB_OAUTH_BASE_URL", "https://hub.example")
    hub_oauth._attempts.clear()
    client = TestClient(_build_app())

    wrong_ct = client.post(
        "/marketplace-oauth/hub/start",
        content='{"provider":"gitcode"}',
        headers={"Content-Type": "text/plain", "Host": "127.0.0.1:6173", "X-Test-User": "alice"},
    )
    assert wrong_ct.status_code == 415

    oversized = client.post(
        "/marketplace-oauth/hub/start",
        content=b'{"provider":"' + (b"a" * 5000) + b'"}',
        headers={"Content-Type": "application/json", "Host": "127.0.0.1:6173", "X-Test-User": "alice"},
    )
    assert oversized.status_code == 413

    bad_field = client.post(
        "/marketplace-oauth/hub/start",
        json={"provider": "非ASCII"},
        headers={"Host": "127.0.0.1:6173", "X-Test-User": "alice"},
    )
    assert bad_field.status_code == 400
