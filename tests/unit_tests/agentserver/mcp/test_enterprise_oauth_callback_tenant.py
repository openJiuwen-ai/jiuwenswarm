# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise OAuth callbacks must restore the tenant that started the flow."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from jiuwenswarm.common.paths import get_agent_workspace_dir, get_profile_data_dir
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.server.runtime.mcp.credential import CredentialStore
from jiuwenswarm.server.runtime.mcp.oauth_flow import McpOAuthError, OAuthFlowManager


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, routes: dict[str, _FakeResponse]):
        self._routes = routes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str):
        return self._routes[url]

    def post(self, url: str, json=None, data=None):
        return self._routes[url]


_ROUTES = {
    "https://mcp.canva.cn/.well-known/oauth-protected-resource": _FakeResponse(200, {
        "authorization_servers": ["https://mcp.canva.cn"],
    }),
    "https://mcp.canva.cn/.well-known/oauth-authorization-server": _FakeResponse(200, {
        "authorization_endpoint": "https://mcp.canva.cn/authorize",
        "token_endpoint": "https://mcp.canva.cn/token",
        "registration_endpoint": "https://mcp.canva.cn/register",
        "response_types_supported": ["code"],
        "token_endpoint_auth_methods_supported": ["none"],
    }),
    "https://mcp.canva.cn/register": _FakeResponse(201, {"client_id": "client-1"}),
    "https://mcp.canva.cn/token": _FakeResponse(200, {
        "access_token": "tenant-a-access",
        "refresh_token": "tenant-a-refresh",
    }),
}


def _manager() -> OAuthFlowManager:
    return OAuthFlowManager(http_client=lambda: _FakeClient(_ROUTES))


def _start_for_tenant(tenant_key: str) -> tuple[dict, Path]:
    with TenantContext.scoped(
        tenant_key, group_id="org-a", bot_id="agent-1", user_id="user-a"
    ):
        started = _manager().start("canva", "http://127.0.0.1:19000/")
        workspace = get_agent_workspace_dir()
    return started, workspace


@pytest.fixture
def enterprise_edition(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    TenantContext.clear()
    yield
    TenantContext.clear()


def test_callback_without_request_tenant_completes_in_starting_workspace(
    enterprise_edition,
):
    started, tenant_a = _start_for_tenant("tenant-a")
    state = parse_qs(urlsplit(started["auth_url"]).query)["state"][0]
    assert state.startswith("tenant-a.")
    flow_file = tenant_a / "mcp" / "oauth_flows.json"
    persisted = json.loads(flow_file.read_text(encoding="utf-8"))
    record = next(iter(persisted["flows"].values()))
    assert record["workspace"] == str(tenant_a)
    assert record["tenant_key"] == "tenant-a"

    default_workspace = None
    with TenantContext.scoped(build_tenant_key()):
        default_workspace = get_agent_workspace_dir()
        assert default_workspace != tenant_a
        assert _manager().complete({"state": state, "code": "code-1"}) is True

    stored = CredentialStore(workspace_dir=tenant_a).get_all("canva")
    assert stored["OAUTH_ACCESS_TOKEN"] == "tenant-a-access"
    assert stored["OAUTH_REFRESH_TOKEN"] == "tenant-a-refresh"
    assert CredentialStore(workspace_dir=default_workspace).get_all("canva") == {}
    with TenantContext.scoped(
        "tenant-b", group_id="org-b", bot_id="agent-1", user_id="user-b"
    ):
        assert CredentialStore(workspace_dir=get_agent_workspace_dir()).get_all("canva") == {}
    assert json.loads(flow_file.read_text(encoding="utf-8"))["flows"] == {}


def test_restarted_manager_completes_callback_from_persisted_tenant_flow(
    enterprise_edition,
):
    started, tenant_a = _start_for_tenant("tenant-a")
    state = parse_qs(urlsplit(started["auth_url"]).query)["state"][0]

    restarted = _manager()
    assert restarted.complete({"state": state, "code": "code-1"}) is True
    stored = CredentialStore(workspace_dir=tenant_a).get_all("canva")
    assert stored["OAUTH_ACCESS_TOKEN"] == "tenant-a-access"


def test_callback_rejects_unknown_state_after_tenant_restore(enterprise_edition):
    started, tenant_a = _start_for_tenant("tenant-a")
    state = parse_qs(urlsplit(started["auth_url"]).query)["state"][0]
    forged = "tenant-a.unknown-nonce"

    with pytest.raises(McpOAuthError, match="OAuth flow is unknown or expired"):
        _manager().complete({"state": forged, "code": "code-1"})
    assert CredentialStore(workspace_dir=tenant_a).get_all("canva").get("OAUTH_ACCESS_TOKEN") in {
        None,
        "",
    }
    assert state.startswith("tenant-a.")


def test_callback_unknown_tenant_does_not_create_workspace(enterprise_edition):
    forged_key = "forgedtenant"
    profile = get_profile_data_dir() / f"profile_{forged_key}"
    assert not profile.exists()

    with pytest.raises(McpOAuthError, match="OAuth flow is unknown or expired"):
        _manager().complete({"state": f"{forged_key}.nonce", "code": "code-1"})

    assert not profile.exists()
    assert TenantContext.current_tenant_key() is None


@pytest.mark.parametrize("state", ["bad/key.nonce", "..nonce", ".nonce", "bad\\key.nonce"])
def test_callback_illegal_tenant_key_raises_oauth_error(enterprise_edition, state):
    with pytest.raises(McpOAuthError, match="OAuth flow is unknown or expired"):
        _manager().complete({"state": state, "code": "code-1"})
    assert TenantContext.current_tenant_key() is None


def test_personal_callback_does_not_restore_tenant(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    manager = OAuthFlowManager(http_client=lambda: _FakeClient(_ROUTES))
    started = manager.start("canva", "http://127.0.0.1:19000/")
    state = parse_qs(urlsplit(started["auth_url"]).query)["state"][0]
    assert not state.startswith("tenant-")
    assert manager.complete({"state": state, "code": "code-1"}) is True
    stored = CredentialStore().get_all("canva")
    assert stored["OAUTH_ACCESS_TOKEN"] == "tenant-a-access"
    assert TenantContext.current_tenant_key() is None
