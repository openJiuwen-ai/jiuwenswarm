"""Unit tests for M1-E1 generic Manager-governed MCP user-identity delegation."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import delegated_mcp
from jiuwenswarm.enterprise.config.effective.apply_mcp import mcp_entity_to_server_entry
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


def test_valid_entry_and_provenance_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_TRUST_PROXY_URL", "http://trust-proxy:8090")
    monkeypatch.setenv("JIUWENSWARM_TRUST_PROXY_SECRET", "proxy-sec-1")

    row = {
        "template_id": "tpl-kb",
        "enabled": True,
        "mcp_entry": {
            "name": "kb_mcp",
            "transport": "streamable-http",
            "url": "http://kb-gateway:8000/mcp",
            "delegate_user_identity": True,
            "delegation_audience": "kb-gateway",
            "auth_headers": {"Authorization": "Bearer static-secret"},
        },
    }
    managed = mcp_entity_to_server_entry(row)
    assert isinstance(managed, delegated_mcp.ManagerMcpEntry)
    assert delegated_mcp.valid_entry(managed)

    # JSON round-trip strips ManagerMcpEntry provenance so user payloads cannot forge approval.
    forged = json.loads(json.dumps(managed))
    assert not isinstance(forged, delegated_mcp.ManagerMcpEntry)

    policy = SimpleNamespace(mcp=[row])
    token = delegated_mcp.bind_policy(policy)
    try:
        assert delegated_mcp.approved(managed) is True
        assert delegated_mcp.approved(forged) is False
        assert delegated_mcp.managed_name("kb_mcp") is True
        assert delegated_mcp.managed_name("other") is False

        ctx = TenantContext.bind("tk-1", group_id="org-1", bot_id="bot-1", user_id="u-42")
        try:
            rewritten = delegated_mcp.rewrite_delegated_mcp_entry(managed, session_id="sess-9")
            assert rewritten["url"] == "http://trust-proxy:8090/v1/mcp/kb_mcp"
            assert rewritten["headers"]["X-Swarm-User-Id"] == "u-42"
            assert rewritten["headers"]["X-Swarm-Tenant-Id"] == "org-1"
            assert rewritten["headers"]["X-Swarm-Bot-Id"] == "bot-1"
            assert rewritten["headers"]["X-Swarm-Session-Id"] == "sess-9"
            assert rewritten["headers"]["X-Swarm-Delegation-Audience"] == "kb-gateway"
            assert rewritten["headers"]["X-Swarm-Proxy-Secret"] == "proxy-sec-1"
            assert "auth_headers" not in rewritten

            # Unapproved / forged entry is NOT rewritten to trust-proxy.
            untouched = delegated_mcp.rewrite_delegated_mcp_entry(forged, session_id="sess-9")
            assert untouched["url"] == "http://kb-gateway:8000/mcp"
        finally:
            ctx.reset()
    finally:
        delegated_mcp._ENDPOINTS.reset(token)  # noqa: SLF001


def test_invalid_delegation_rejected_by_apply_mcp() -> None:
    bad_reserved = {
        "template_id": "tpl-bad",
        "enabled": True,
        "mcp_entry": {
            "name": "bad_mcp",
            "transport": "streamable-http",
            "url": "http://kb-gateway:8000/mcp",
            "delegate_user_identity": True,
            "delegation_audience": "identity-center",
        },
    }
    assert mcp_entity_to_server_entry(bad_reserved) is None

    bad_stdio = {
        "template_id": "tpl-stdio",
        "enabled": True,
        "mcp_entry": {
            "name": "stdio_mcp",
            "transport": "stdio",
            "command": "echo",
            "delegate_user_identity": True,
        },
    }
    assert mcp_entity_to_server_entry(bad_stdio) is None


def test_changed_connections_detects_delegation_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_TRUST_PROXY_URL", "http://trust-proxy:8090")
    adapter = SimpleNamespace(
        _registered_mcp_servers={
            "id1": SimpleNamespace(
                server_name="kb_mcp",
                server_path="http://kb-gateway:8000/mcp",
            )
        },
        _config_base_cache={
            "mcp": {"servers": [{"name": "kb_mcp", "url": "http://kb-gateway:8000/mcp"}]}
        },
    )
    row = {
        "template_id": "tpl-kb",
        "enabled": True,
        "mcp_entry": {
            "name": "kb_mcp",
            "transport": "streamable-http",
            "url": "http://kb-gateway:8000/mcp",
            "delegate_user_identity": True,
        },
    }
    token = delegated_mcp.bind_policy(SimpleNamespace(mcp=[row]))
    try:
        assert delegated_mcp.changed_connections(adapter, {"kb_mcp"}) == {"kb_mcp"}
    finally:
        delegated_mcp._ENDPOINTS.reset(token)  # noqa: SLF001
