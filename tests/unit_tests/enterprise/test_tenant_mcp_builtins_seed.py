# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Each enterprise tenant gets its own mcp_builtins copy during workspace seed."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from jiuwenswarm.common.paths import get_agent_workspace_dir
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import (
    get_multi_tenant_user_workspace_dir,
    seed_tenant_agent_workspace,
)
from jiuwenswarm.server.runtime.mcp import registry


def _write_seed_zip(template_workspace: Path, version: str = "v0.1") -> None:
    files = {
        "mcp_builtins/.mcp_builtins_version": version,
        "mcp_builtins/huaweiyun-mcp/manifest.json": (
            '{"version":"1.0.0","package_type":"mcp","id":"huaweiyun-mcp",'
            '"name":"华为云","description":"云服务",'
            '"display_name":{"zh":"华为云","en":"Huawei Cloud"},'
            '"display_description":{"zh":"云服务","en":"Cloud service"},'
            '"integration":{"type":"remote-mcp","file":"mcp.json"}}'
        ),
        "mcp_builtins/huaweiyun-mcp/mcp.json": (
            '{"mcpServers":{"x":{"url":"http://h/mcp"}}}'
        ),
    }
    zip_path = template_workspace / "mcp_builtins_v0.1.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in files.items():
            zf.writestr(name, body)


@pytest.fixture
def fake_package_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    package_root = tmp_path / "pkg"
    template = package_root / "resources" / "agent" / "workspace"
    template.mkdir(parents=True)
    (template / "AGENT_ZH.md").write_text("agent", encoding="utf-8")
    (template / "IDENTITY_ZH.md").write_text("identity", encoding="utf-8")
    (template / "SOUL_ZH.md").write_text("soul", encoding="utf-8")
    (template / "USER.md").write_text("user", encoding="utf-8")
    _write_seed_zip(template)
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.find_package_root",
        lambda: package_root,
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.utils._resolve_preferred_language",
        lambda *_args, **_kwargs: "zh",
    )
    return package_root


def test_seed_installs_mcp_builtins_into_each_tenant(
    fake_package_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    tenant_a = get_multi_tenant_user_workspace_dir("tenant-a")
    tenant_b = get_multi_tenant_user_workspace_dir("tenant-b")

    seed_tenant_agent_workspace(tenant_a)
    seed_tenant_agent_workspace(tenant_b)

    builtins_a = tenant_a / "agent" / "workspace" / "mcp" / "mcp_builtins"
    builtins_b = tenant_b / "agent" / "workspace" / "mcp" / "mcp_builtins"
    assert (builtins_a / "huaweiyun-mcp" / "manifest.json").is_file()
    assert (builtins_b / "huaweiyun-mcp" / "manifest.json").is_file()
    assert builtins_a != builtins_b
    assert (builtins_a / ".mcp_builtins_version").read_text(encoding="utf-8") == "v0.1"

    marker = builtins_a / "huaweiyun-mcp" / "tenant-a-only.txt"
    marker.write_text("a", encoding="utf-8")
    assert not (builtins_b / "huaweiyun-mcp" / "tenant-a-only.txt").exists()

    seed_tenant_agent_workspace(tenant_a)
    assert marker.is_file()


def test_seeded_tenant_marketplace_lists_builtin_packages(
    fake_package_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    TenantContext.clear()
    try:
        with TenantContext.scoped(
            "tenant-a", group_id="org-a", bot_id="agent-1", user_id="user-a"
        ):
            seed_tenant_agent_workspace(get_multi_tenant_user_workspace_dir("tenant-a"))
            package_ids = {package.package_id for package in registry.list_local_packages()}
            assert "huaweiyun-mcp" in package_ids
            assert (
                get_agent_workspace_dir() / "mcp" / "mcp_builtins" / "huaweiyun-mcp"
            ).is_dir()

        with TenantContext.scoped(
            "tenant-b", group_id="org-b", bot_id="agent-1", user_id="user-b"
        ):
            package_ids = {package.package_id for package in registry.list_local_packages()}
            assert "huaweiyun-mcp" not in package_ids
    finally:
        TenantContext.clear()
