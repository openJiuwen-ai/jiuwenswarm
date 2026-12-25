# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for tenant-isolated MCP server IDs and lookups."""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.common import mcp_config
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.mcp import apps as mcp_apps
from jiuwenswarm.server.runtime.mcp import registry as mcp_registry


def test_mcp_owner_prefix_requires_enterprise_edition(monkeypatch) -> None:
    entry = {
        "name": "demo",
        "transport": "streamable-http",
        "url": "https://mcp.example/sse",
    }

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with TenantContext.scoped("org-a:bot-1:user-1"):
        assert mcp_config.mcp_owner_prefix() == ""
        personal_cfg = mcp_config.build_mcp_server_config(
            entry, server_id_scope="jiuwenswarm"
        )
        assert personal_cfg is not None
        assert not personal_cfg.server_id.startswith("tenant_")

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with TenantContext.scoped("org-a:bot-1:user-1"):
        prefix_a = mcp_config.mcp_owner_prefix()
        cfg_a = mcp_config.build_mcp_server_config(entry)
    with TenantContext.scoped("org-b:bot-1:user-2"):
        prefix_b = mcp_config.mcp_owner_prefix()
        cfg_b = mcp_config.build_mcp_server_config(entry)

    assert prefix_a.startswith("tenant_")
    assert prefix_b.startswith("tenant_")
    assert prefix_a != prefix_b
    assert cfg_a is not None and cfg_b is not None
    assert cfg_a.server_id.startswith(prefix_a)
    assert cfg_b.server_id.startswith(prefix_b)
    assert cfg_a.server_id != cfg_b.server_id


def test_explicit_server_id_is_preserved_in_enterprise_mode(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    entry = {
        "name": "managed-demo",
        "server_id": "mcp-detail-12345",
        "transport": "streamable-http",
        "url": "https://mcp.example/detail",
    }
    with TenantContext.scoped("org-a:bot-1:user-1"):
        cfg = mcp_config.build_mcp_server_config(entry, server_id_scope="jiuwenswarm")

    assert cfg is not None
    assert cfg.server_id == "mcp-detail-12345"


def test_filter_server_ids_fail_closed_when_unbound(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with TenantContext.scoped("tenant-a"):
        prefix_a = mcp_config.mcp_owner_prefix()
    with TenantContext.scoped("tenant-b"):
        prefix_b = mcp_config.mcp_owner_prefix()

    sid_a = f"{prefix_a}mcp_jiuwenswarm_shared_1111"
    sid_b = f"{prefix_b}mcp_jiuwenswarm_shared_2222"
    sid_local = "mcp_jiuwenswarm_shared_0000"
    all_ids = [sid_a, sid_b, sid_local]

    with TenantContext.scoped("tenant-a"):
        assert mcp_config.filter_mcp_server_ids_for_current_tenant(all_ids) == [sid_a]

    TenantContext.clear()
    assert mcp_config.filter_mcp_server_ids_for_current_tenant(all_ids) == [sid_local]


def test_live_client_and_registry_tools_filter_by_tenant_prefix(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with TenantContext.scoped("tenant-a"):
        prefix_a = mcp_config.mcp_owner_prefix()
    with TenantContext.scoped("tenant-b"):
        prefix_b = mcp_config.mcp_owner_prefix()

    sid_a = f"{prefix_a}mcp_jiuwenswarm_shared_1111"
    sid_b = f"{prefix_b}mcp_jiuwenswarm_shared_2222"

    client_a = SimpleNamespace(name="client-a", _session=object())
    client_b = SimpleNamespace(name="client-b", _session=object())
    clients = {sid_a: client_a, sid_b: client_b}
    tools_by_sid = {sid_a: ["tool-a"], sid_b: ["tool-b"]}
    tool_objs = {
        "tool-a": SimpleNamespace(card=SimpleNamespace(name="search_a", description="A")),
        "tool-b": SimpleNamespace(card=SimpleNamespace(name="search_b", description="B")),
    }

    class FakeToolMgr:
        _tools = tool_objs

        def get_mcp_server_ids(self, name: str) -> list[str]:
            return [sid_a, sid_b] if name == "shared" else []

        def get_mcp_client(self, sid: str):
            return clients.get(sid)

        def get_mcp_tool_ids(self, sid: str) -> list[str]:
            return tools_by_sid.get(sid, [])

    fake_mgr = FakeToolMgr()
    monkeypatch.setattr(mcp_apps, "_tool_manager", lambda: fake_mgr)

    from openjiuwen.core.runner import Runner

    fake_registry = SimpleNamespace(tool=lambda: fake_mgr)
    monkeypatch.setattr(Runner.resource_mgr, "_resource_registry", fake_registry, raising=False)

    with TenantContext.scoped("tenant-a"):
        assert mcp_apps._live_client("shared") is client_a
        assert [t["name"] for t in mcp_registry.get_mcp_tools("shared")] == ["search_a"]

    with TenantContext.scoped("tenant-b"):
        assert mcp_apps._live_client("shared") is client_b
        assert [t["name"] for t in mcp_registry.get_mcp_tools("shared")] == ["search_b"]

    TenantContext.clear()
    assert mcp_apps._live_client("shared") is None
    assert mcp_registry.get_mcp_tools("shared") == []
