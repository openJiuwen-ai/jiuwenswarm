# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for tenant-scoped MCP server IDs and live client/tool isolation."""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.common.mcp_config import build_mcp_server_config, mcp_owner_prefix
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.mcp import apps as mcp_apps
from jiuwenswarm.server.runtime.mcp import registry as mcp_registry


def test_build_mcp_server_config_isolates_server_ids_by_tenant(monkeypatch):
    entry = {
        "name": "reports",
        "enabled": True,
        "transport": "streamable-http",
        "url": "https://mcp.example.com/reports",
    }

    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: None))
    assert mcp_owner_prefix() == ""
    plain = build_mcp_server_config(entry, server_id_scope="jiuwenswarm")
    assert plain is not None
    assert not plain.server_id.startswith("tenant_")

    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: "org-a:user-1"))
    prefix_a = mcp_owner_prefix()
    cfg_a = build_mcp_server_config(entry)
    assert cfg_a is not None
    assert prefix_a.startswith("tenant_")
    assert cfg_a.server_id.startswith(prefix_a)

    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: "org-b:user-2"))
    prefix_b = mcp_owner_prefix()
    cfg_b = build_mcp_server_config(entry)
    assert cfg_b is not None
    assert cfg_b.server_id.startswith(prefix_b)
    assert cfg_a.server_id != cfg_b.server_id


def test_live_client_and_tools_ignore_other_tenant_servers(monkeypatch):
    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: "org-a:user-1"))
    prefix_a = mcp_owner_prefix()
    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: "org-b:user-2"))
    prefix_b = mcp_owner_prefix()

    sid_a = f"{prefix_a}mcp_jiuwenswarm_reports_1111"
    sid_b = f"{prefix_b}mcp_jiuwenswarm_reports_2222"
    client_a = SimpleNamespace(_session=object(), label="a")
    client_b = SimpleNamespace(_session=object(), label="b")

    class _FakeToolMgr:
        _mcp_server_resources = {
            sid_a: SimpleNamespace(config=SimpleNamespace(server_name="reports")),
            sid_b: SimpleNamespace(config=SimpleNamespace(server_name="reports")),
        }
        _tools = {
            "t_a": SimpleNamespace(card=SimpleNamespace(name="tool_a", description="A")),
            "t_b": SimpleNamespace(card=SimpleNamespace(name="tool_b", description="B")),
        }

        def get_mcp_server_ids(self, name: str):
            return [sid_a, sid_b] if name == "reports" else []

        def get_mcp_client(self, sid: str):
            return client_a if sid == sid_a else client_b

        def get_mcp_tool_ids(self, sid: str):
            return ["t_a"] if sid == sid_a else ["t_b"]

    fake_mgr = _FakeToolMgr()
    monkeypatch.setattr(mcp_apps, "_tool_manager", lambda: fake_mgr)
    monkeypatch.setattr(mcp_apps, "_session_of", lambda c: c._session)

    from openjiuwen.core.runner import Runner

    fake_registry = SimpleNamespace(tool=lambda: fake_mgr)
    monkeypatch.setattr(Runner.resource_mgr, "_resource_registry", fake_registry, raising=False)

    monkeypatch.setattr(TenantContext, "current_tenant_key", staticmethod(lambda: "org-b:user-2"))
    assert mcp_apps._live_client("reports") is client_b
    assert mcp_registry.get_mcp_tools("reports") == [{"name": "tool_b", "description": "B"}]
