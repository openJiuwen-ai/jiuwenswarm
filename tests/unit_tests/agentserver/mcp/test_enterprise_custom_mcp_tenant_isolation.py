# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise personal connectors must stay inside the bound tenant workspace."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.common.paths import get_agent_workspace_dir, get_workspace_dir
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import (
    get_multi_tenant_user_workspace_dir,
    seed_tenant_agent_workspace,
)
from jiuwenswarm.server.runtime.mcp import registry
from jiuwenswarm.server.runtime.mcp.paths import resolve_mcp_workspace_dir
from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record, list_registered_mcps


_CUSTOM = {
    "transport": "streamable-http",
    "url": "https://a.example/mcp",
}


def _names() -> set[str]:
    return {str(item.get("name") or "") for item in list_registered_mcps()}


def test_personal_mcp_workspace_keeps_process_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_workspace_dir",
        lambda: tmp_path / "personal",
    )
    assert resolve_mcp_workspace_dir() == tmp_path / "personal"


def test_enterprise_custom_connectors_are_isolated_by_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    process_root = get_workspace_dir() / "mcp" / "state.json"

    with TenantContext.scoped(
        "tenant-a", group_id="org-a", bot_id="agent-1", user_id="user-a"
    ):
        seed_tenant_agent_workspace(get_multi_tenant_user_workspace_dir("tenant-a"))
        builtins = get_agent_workspace_dir() / "mcp" / "mcp_builtins"
        assert builtins.is_dir()
        registry.register_custom_mcp("mine", _CUSTOM)
        record = get_mcp_record("mine")
        assert record is not None
        assert record["url"] == "https://a.example/mcp"
        assert "mine" in _names()
        listed = {
            str(item.get("name") or "")
            for item in registry.list_marketplace_mcps("local")
        }
        assert "mine" in listed
        tenant_a_state = get_agent_workspace_dir() / "mcp" / "state.json"
        assert tenant_a_state.is_file()

    with TenantContext.scoped(
        "tenant-b", group_id="org-b", bot_id="agent-1", user_id="user-b"
    ):
        assert get_mcp_record("mine") is None
        assert "mine" not in _names()
        listed = {
            str(item.get("name") or "")
            for item in registry.list_marketplace_mcps("local")
        }
        assert "mine" not in listed
        seed_tenant_agent_workspace(get_multi_tenant_user_workspace_dir("tenant-b"))
        builtins_b = get_agent_workspace_dir() / "mcp" / "mcp_builtins"
        assert builtins_b.is_dir()
        registry.register_custom_mcp(
            "mine",
            {"transport": "streamable-http", "url": "https://b.example/mcp"},
        )
        record = get_mcp_record("mine")
        assert record is not None
        assert record["url"] == "https://b.example/mcp"
        tenant_b_state = get_agent_workspace_dir() / "mcp" / "state.json"
        assert tenant_b_state.is_file()
        assert tenant_b_state != tenant_a_state

    with TenantContext.scoped(
        "tenant-a", group_id="org-a", bot_id="agent-1", user_id="user-a"
    ):
        record = get_mcp_record("mine")
        assert record is not None
        assert record["url"] == "https://a.example/mcp"

    assert not process_root.exists()
