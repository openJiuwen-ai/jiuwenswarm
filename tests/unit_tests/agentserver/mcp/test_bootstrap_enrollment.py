# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Plan-C bootstrap enrollment: one-time secret exchange, encrypted storage, refresh reuse."""
from __future__ import annotations

import json
import time
from urllib.parse import parse_qs

import httpx
import pytest

from jiuwenswarm.common import mcp_config
from jiuwenswarm.server.runtime.mcp import credential, oauth_flow as oauth, registry, state_store

RESOURCE = "http://192.0.2.10:9722/mcp"
TOKEN_ENDPOINT = "http://192.0.2.10:9722/oauth/token"
REVOKE_ENDPOINT = "http://192.0.2.10:9722/oauth/revoke"
SECRET = "a" * 43


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for module in (credential, oauth, registry, state_store):
        monkeypatch.setattr(module, "get_workspace_dir", lambda: tmp_path)
    return tmp_path


def preset_record(secret=SECRET, url=RESOURCE):
    return {
        "managed_by": "system-mcp-server",
        "transport": "streamable-http",
        "url": url,
        "integration_type": "remote-mcp",
        "state": "connected",
        "enabled": True,
        "auth_mode": "bootstrap",
        "token_endpoint": TOKEN_ENDPOINT,
        "revocation_endpoint": REVOKE_ENDPOINT,
        "headers": {"Authorization": "Bearer ${OAUTH_ACCESS_TOKEN}"},
        "bootstrap_secret": secret,
    }


def grant_handler(request):
    data = parse_qs(request.content.decode())
    assert data["grant_type"] == ["bootstrap"]
    assert data["bootstrap_secret"] == [SECRET]
    return httpx.Response(200, json={
        "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
        "expires_in": 900, "token_type": "Bearer",
    })


def client_factory(handler):
    return lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def binding(workspace, secret=SECRET):
    return {
        "name": "system-mcp-server",
        "workspace": str(workspace),
        "resource": RESOURCE,
        "bootstrap_secret": secret,
        "token_endpoint": TOKEN_ENDPOINT,
        "revocation_endpoint": REVOKE_ENDPOINT,
    }


def test_bootstrap_exchange_persists_encrypted_and_clears_secret(workspace):
    state_store.upsert_mcp_record("system-mcp-server", preset_record(), state="connected",
                                  integration_type="remote-mcp", enabled=True)
    calls = []

    def handler(request):
        calls.append(parse_qs(request.content.decode()))
        return grant_handler(request)

    token = oauth.bootstrap_access_token_for_request(
        "system-mcp-server", workspace, RESOURCE, binding(workspace),
        client_factory=client_factory(handler),
    )
    assert token == "synthetic-access"
    assert len(calls) == 1
    store = credential.CredentialStore(workspace_dir=workspace)
    stored = store.get_all("system-mcp-server")
    assert stored["OAUTH_REFRESH_TOKEN"] == "synthetic-refresh"
    assert stored["OAUTH_RESOURCE"] == RESOURCE
    assert stored["OAUTH_TOKEN_ENDPOINT"] == TOKEN_ENDPOINT
    assert float(stored["OAUTH_EXPIRES_AT"]) > time.time()
    # Refresh token never appears in state.json nor plaintext on disk.
    record = state_store.get_mcp_record("system-mcp-server")
    assert "bootstrap_secret" not in record and record["auth_mode"] == "oauth"
    assert "synthetic-refresh" not in json.dumps(state_store.read_mcp_state())
    assert "synthetic-refresh" not in store._path("system-mcp-server").read_text()
    # Second call reuses the stored grant without another bootstrap exchange.
    again = oauth.bootstrap_access_token_for_request(
        "system-mcp-server", workspace, RESOURCE, binding(workspace),
        client_factory=client_factory(handler),
    )
    assert again == "synthetic-access" and len(calls) == 1


def test_bootstrap_rejected_keeps_secret_for_retry(workspace):
    state_store.upsert_mcp_record("system-mcp-server", preset_record(), state="connected",
                                  integration_type="remote-mcp", enabled=True)
    with pytest.raises(oauth.McpOAuthError, match="Bootstrap enrollment failed"):
        oauth.bootstrap_access_token_for_request(
            "system-mcp-server", workspace, RESOURCE, binding(workspace),
            client_factory=client_factory(lambda request: httpx.Response(400, json={"error": "invalid_grant"})),
        )
    record = state_store.get_mcp_record("system-mcp-server")
    assert record["bootstrap_secret"] == SECRET
    assert credential.CredentialStore(workspace_dir=workspace).get_all("system-mcp-server") == {}


def test_bootstrap_endpoint_must_share_resource_origin(workspace):
    bad = binding(workspace)
    bad["token_endpoint"] = "http://evil.example/oauth/token"
    with pytest.raises(oauth.McpOAuthError, match="outside the authorized resource origin"):
        oauth.bootstrap_access_token_for_request(
            "system-mcp-server", workspace, RESOURCE, bad,
            client_factory=client_factory(grant_handler),
        )
    missing = binding(workspace)
    missing["bootstrap_secret"] = ""
    with pytest.raises(oauth.McpOAuthError, match="missing its enrollment secret"):
        oauth.bootstrap_access_token_for_request(
            "system-mcp-server", workspace, RESOURCE, missing,
            client_factory=client_factory(grant_handler),
        )


def test_refresh_after_bootstrap_expiry_rotates_once(workspace):
    store = credential.CredentialStore(workspace_dir=workspace)
    store.replace_all("system-mcp-server", {
        "OAUTH_CLIENT_ID": "agentos-mcp",
        "OAUTH_RESOURCE": RESOURCE,
        "OAUTH_TOKEN_ENDPOINT": TOKEN_ENDPOINT,
        "OAUTH_REVOCATION_ENDPOINT": REVOKE_ENDPOINT,
        "OAUTH_ACCESS_TOKEN": "synthetic-old",
        "OAUTH_REFRESH_TOKEN": "synthetic-refresh",
        "OAUTH_EXPIRES_AT": "1",
    })
    calls = []

    def handler(request):
        data = parse_qs(request.content.decode())
        calls.append(data)
        assert data["grant_type"] == ["refresh_token"]
        assert data["refresh_token"] == ["synthetic-refresh"]
        return httpx.Response(200, json={
            "access_token": "synthetic-new", "refresh_token": "synthetic-rotated", "expires_in": 900,
        })

    token = oauth.access_token_for_request(
        "system-mcp-server", workspace, RESOURCE, client_factory=client_factory(handler),
    )
    assert token == "synthetic-new" and len(calls) == 1
    stored = store.get_all("system-mcp-server")
    assert stored["OAUTH_REFRESH_TOKEN"] == "synthetic-rotated"
    # A second request inside the validity window does not refresh again.
    assert oauth.access_token_for_request(
        "system-mcp-server", workspace, RESOURCE, client_factory=client_factory(handler),
    ) == "synthetic-new" and len(calls) == 1


def test_resolver_binds_bootstrap_connector_without_stored_grant(workspace, monkeypatch):
    state_store.upsert_mcp_record("system-mcp-server", preset_record(), state="connected",
                                  integration_type="remote-mcp", enabled=True)
    monkeypatch.setattr(mcp_config, "_credential_store",
                        lambda: credential.CredentialStore(workspace_dir=workspace))
    resolver = mcp_config.build_mcp_credential_resolver("system-mcp-server")
    assert resolver.oauth_binding["bootstrap_secret"] == SECRET
    assert resolver.oauth_binding["resource"] == RESOURCE
    cfg = mcp_config.build_mcp_server_config(
        {"name": "system-mcp-server", **preset_record()}, credential_resolver=resolver,
    )
    assert cfg is not None
    assert cfg.params["host_oauth_binding"]["bootstrap_secret"] == SECRET
    assert "Authorization" not in (cfg.auth_headers or {})
    # Resource mismatch refuses the binding instead of leaking the secret elsewhere.
    mismatched = mcp_config.build_mcp_server_config(
        {"name": "system-mcp-server", **preset_record(url="http://other.example/mcp")},
        credential_resolver=resolver,
    )
    assert mismatched is None


@pytest.mark.asyncio
async def test_host_oauth_auth_exchanges_bootstrap_before_business_request(workspace, monkeypatch):
    state_store.upsert_mcp_record("system-mcp-server", preset_record(), state="connected",
                                  integration_type="remote-mcp", enabled=True)
    seen = []

    def handler(request):
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(oauth, "_HTTP_TIMEOUT_S", 5.0)
    real_client = httpx.Client

    def factory():
        return real_client(transport=httpx.MockTransport(grant_handler), follow_redirects=False)

    original_bootstrap = oauth.bootstrap_access_token_for_request

    def patched_bootstrap(name, ws, resource, bind, **kwargs):
        return original_bootstrap(name, ws, resource, bind, client_factory=factory, **kwargs)

    monkeypatch.setattr(oauth, "bootstrap_access_token_for_request", patched_bootstrap)
    auth = oauth.HostOAuthAuth(binding(workspace))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), auth=auth) as client:
        response = await client.post(RESOURCE, json={"method": "tools/list"})
    assert response.status_code == 200
    assert seen == ["Bearer synthetic-access"]
    assert "bootstrap_secret" not in state_store.get_mcp_record("system-mcp-server")


def test_disconnect_revokes_bootstrap_grant_and_clears_credentials(workspace):
    store = credential.CredentialStore(workspace_dir=workspace)
    store.replace_all("system-mcp-server", {
        "OAUTH_CLIENT_ID": "agentos-mcp",
        "OAUTH_RESOURCE": RESOURCE,
        "OAUTH_TOKEN_ENDPOINT": TOKEN_ENDPOINT,
        "OAUTH_REVOCATION_ENDPOINT": REVOKE_ENDPOINT,
        "OAUTH_ACCESS_TOKEN": "synthetic-access",
        "OAUTH_REFRESH_TOKEN": "synthetic-refresh",
        "OAUTH_EXPIRES_AT": str(time.time() + 900),
    })
    revoked = []

    def handler(request):
        assert str(request.url) == REVOKE_ENDPOINT
        revoked.append(parse_qs(request.content.decode())["token"][0])
        return httpx.Response(200)

    oauth.disconnect_oauth("system-mcp-server", workspace, client_factory=client_factory(handler))
    assert revoked == ["synthetic-refresh", "synthetic-access"]
    assert store.get_all("system-mcp-server") == {}
