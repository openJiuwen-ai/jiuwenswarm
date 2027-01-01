# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from jiuwenswarm.enterprise.tenant import tenant_agent_pool, tenant_paths


def _make_expert_pkg(root: Path, pkg_id: str, extra_file: str = "PROMPT.md") -> Path:
    pkg = root / pkg_id
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "manifest.json").write_text(
        json.dumps({"id": pkg_id, "name": pkg_id, "version": "1.0.0"}),
        encoding="utf-8",
    )
    (pkg / extra_file).write_text(f"# {pkg_id}\n", encoding="utf-8")
    return pkg


def test_seed_tenant_expert_packages_noop_when_env_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(tenant_paths.TENANT_EXPERT_SEED_DIRS_ENV, raising=False)
    workspace = tmp_path / "workspace"
    assert tenant_paths.tenant_expert_seed_update_needed(workspace) is False
    assert tenant_paths.seed_tenant_expert_packages(workspace) == []
    assert not (workspace / "plugins").exists()


def test_seed_tenant_expert_packages_multi_dir_idempotent_and_preserves_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_a = tmp_path / "seed_a"
    seed_b = tmp_path / "seed_b"
    _make_expert_pkg(seed_a, "alpha-expert")
    _make_expert_pkg(seed_b, "beta-expert")
    # Duplicate package ID in a later seed dir must not overwrite first-seen seed.
    dup = _make_expert_pkg(seed_b, "alpha-expert")
    (dup / "PROMPT.md").write_text("# duplicate\n", encoding="utf-8")

    # Ignored entries: hidden dir, invalid ID, missing manifest.json, symlink escaping root.
    _make_expert_pkg(seed_a, ".hidden-expert")
    (seed_a / "no-manifest").mkdir()
    outside = _make_expert_pkg(tmp_path / "outside", "escaped-expert")
    (seed_a / "escaped-expert").symlink_to(outside)

    monkeypatch.setenv(
        tenant_paths.TENANT_EXPERT_SEED_DIRS_ENV,
        os.pathsep.join([str(seed_a), str(tmp_path / "nonexistent"), str(seed_b)]),
    )

    workspace = tmp_path / "tenant_ws"
    registry = workspace / "plugins" / "agent_templates" / "marketplace.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps({"plugins": [{"id": "preexisting", "source": "local", "installed": True}]}),
        encoding="utf-8",
    )

    assert tenant_paths.tenant_expert_seed_update_needed(workspace) is True
    seeded = tenant_paths.seed_tenant_expert_packages(workspace)
    assert seeded == ["alpha-expert", "beta-expert"]
    assert tenant_paths.tenant_expert_seed_update_needed(workspace) is False

    local_root = workspace / "plugins" / "agent_templates" / "local"
    assert (local_root / "alpha-expert" / "PROMPT.md").read_text(encoding="utf-8") == "# alpha-expert\n"
    assert (local_root / "beta-expert" / "manifest.json").is_file()
    assert not (local_root / ".hidden-expert").exists()
    assert not (local_root / "no-manifest").exists()
    assert not (local_root / "escaped-expert").exists()

    plugins = json.loads(registry.read_text(encoding="utf-8"))["plugins"]
    ids = [item["id"] for item in plugins]
    assert ids == ["preexisting", "alpha-expert", "beta-expert"]

    # Second run is strictly idempotent and preserves tenant customizations.
    (local_root / "alpha-expert" / "PROMPT.md").write_text("# customized\n", encoding="utf-8")
    assert tenant_paths.seed_tenant_expert_packages(workspace) == []
    assert (local_root / "alpha-expert" / "PROMPT.md").read_text(encoding="utf-8") == "# customized\n"


@pytest.mark.asyncio
async def test_tenant_agent_pool_seeds_new_experts_on_cached_manager_hit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_dir = tmp_path / "experts"
    _make_expert_pkg(seed_dir, "gamma-expert")
    monkeypatch.setenv(tenant_paths.TENANT_EXPERT_SEED_DIRS_ENV, str(seed_dir))

    tenant_root = tmp_path / "tenant_root"
    (tenant_root / "agent" / "workspace").mkdir(parents=True)
    monkeypatch.setattr(tenant_agent_pool, "is_enterprise", lambda: True)
    monkeypatch.setattr(
        tenant_agent_pool,
        "get_multi_tenant_user_workspace_dir",
        lambda _key: tenant_root,
    )

    pool = tenant_agent_pool.TenantAgentPool()
    await pool._ensure_tenant_experts("tenant-1")

    target = tenant_root / "agent" / "workspace" / "plugins" / "agent_templates" / "local" / "gamma-expert"
    assert (target / "manifest.json").is_file()


def test_seed_skips_package_containing_escaping_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_dir = tmp_path / "experts"
    pkg_dir = _make_expert_pkg(seed_dir, "bad-link-expert")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (pkg_dir / "leak.txt").symlink_to(outside)

    monkeypatch.setenv(tenant_paths.TENANT_EXPERT_SEED_DIRS_ENV, str(seed_dir))
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    assert tenant_paths.seed_tenant_expert_packages(workspace) == []
    assert not (workspace / "plugins" / "agent_templates" / "local" / "bad-link-expert").exists()
