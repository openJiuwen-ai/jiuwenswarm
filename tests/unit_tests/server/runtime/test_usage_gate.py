# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""usage_gate：附件物化配额门禁（库内用量判定，零目录统计）。"""

from __future__ import annotations

from pathlib import Path

import pytest

import jiuwenswarm.common.workspace.quota as quota_mod
import jiuwenswarm.server.runtime.workspace.usage_gate as usage_gate
from jiuwenswarm.common.workspace.quota import (
    WorkspaceQuotaExceeded,
    resolve_tenant_root,
    set_cached_used,
)
from jiuwenswarm.server.runtime.enterprise_attachment_materializer import (
    enterprise_files_known_bytes,
)

IDENT = {"user_id": "u1", "group_id": "g1", "bot_id": "b1"}


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "jwshome"
    home.mkdir()
    monkeypatch.setenv("JIUWENSWARM_HOME", str(home))
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(home))
    monkeypatch.setenv("JIUWENSWARM_CONFIG_DIR", str(home))
    # 进程级用量缓存跨用例共享，逐用例清空避免相互污染。
    quota_mod.clear_used_bytes_cache()


def _enable_quota(monkeypatch, limit_bytes: int) -> None:
    monkeypatch.setenv("WORKSPACE_QUOTA_ENABLED", "true")
    monkeypatch.setenv("AGENT_WORKSPACE_QUOTA_DEFAULT_LIMIT_BYTES", str(limit_bytes))


def _patch_db_rows(monkeypatch, rows: list[dict]) -> None:
    from jiuwenswarm.server.runtime.enterprise_config import db_queries

    async def fake_list_records(table, *, filters=None, order_by=""):
        assert table == "workspace_quota_usage"
        return list(rows)

    monkeypatch.setattr(db_queries, "list_records", fake_list_records)


def _forbid_dir_scan(monkeypatch) -> None:
    """性能契约：门禁全程不得触发工作区目录统计。"""

    def _boom(*args, **kwargs):
        raise AssertionError("usage gate must not scan the workspace directory")

    monkeypatch.setattr(quota_mod, "measure_and_cache", _boom)
    monkeypatch.setattr(quota_mod, "measure_used_bytes", _boom)


async def test_blocked_usage_rejects(monkeypatch):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [{"used_bytes": 1000, **IDENT}])
    _forbid_dir_scan(monkeypatch)
    with pytest.raises(WorkspaceQuotaExceeded):
        await usage_gate.check_workspace_materialize_quota(**IDENT)


async def test_under_limit_allows_without_dir_scan(monkeypatch):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [{"used_bytes": 500, **IDENT}])
    _forbid_dir_scan(monkeypatch)
    await usage_gate.check_workspace_materialize_quota(
        additional_bytes=100, **IDENT
    )


async def test_additional_bytes_over_limit_rejects(monkeypatch):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [{"used_bytes": 950, **IDENT}])
    _forbid_dir_scan(monkeypatch)
    with pytest.raises(WorkspaceQuotaExceeded):
        await usage_gate.check_workspace_materialize_quota(
            additional_bytes=100, **IDENT
        )


async def test_no_db_row_falls_back_to_process_cache(monkeypatch, tmp_path):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [])
    _forbid_dir_scan(monkeypatch)
    root = tmp_path / "tenant_root" / "workspace_x"
    set_cached_used(root, 1000, **IDENT)
    with pytest.raises(WorkspaceQuotaExceeded):
        await usage_gate.check_workspace_materialize_quota(
            tenant_root=root, **IDENT
        )


async def test_gate_registers_active_root(monkeypatch, tmp_path):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [{"used_bytes": 500, **IDENT}])
    _forbid_dir_scan(monkeypatch)
    root = tmp_path / "tenant_root"
    root.mkdir()
    await usage_gate.check_workspace_materialize_quota(
        additional_bytes=100, tenant_root=root, **IDENT
    )
    # 门禁须登记活跃根，后台统计任务据此周期刷新库内用量。
    from jiuwenswarm.common.workspace.quota import list_usage_reconcile_targets

    targets = list_usage_reconcile_targets()
    assert any(str(t.root).startswith(str(root)) for t in targets)


async def test_no_data_allows(monkeypatch):
    _enable_quota(monkeypatch, 1000)
    _patch_db_rows(monkeypatch, [])
    _forbid_dir_scan(monkeypatch)
    await usage_gate.check_workspace_materialize_quota(**IDENT)


async def test_feature_disabled_skips_db(monkeypatch):
    monkeypatch.delenv("WORKSPACE_QUOTA_ENABLED", raising=False)
    from jiuwenswarm.server.runtime.enterprise_config import db_queries

    async def _boom(*args, **kwargs):
        raise AssertionError("disabled feature must not query the db")

    monkeypatch.setattr(db_queries, "list_records", _boom)
    await usage_gate.check_workspace_materialize_quota(**IDENT)


def test_tenant_root_derivation(tmp_path):
    from jiuwenswarm.server.runtime.workspace.usage_gate import (
        tenant_root_from_workspace_dir,
    )

    tenant = tmp_path / "workspace_abc123"
    jcw = tenant / "agent" / "jiuwenclaw_workspace"
    jcw.mkdir(parents=True)
    project = jcw / "projects" / "demo"
    project.mkdir(parents=True)

    # 工作区本体 / 深层项目目录 → 都应推导回租户根
    assert tenant_root_from_workspace_dir(jcw) == tenant.resolve()
    assert tenant_root_from_workspace_dir(project) == tenant.resolve()

    # 跨根场景：project_dir 指向另一租户根下 → 推导到那个根
    other = tmp_path / "workspace_other"
    other_project = other / "agent" / "jiuwenclaw_workspace" / "projects" / "p2"
    other_project.mkdir(parents=True)
    assert tenant_root_from_workspace_dir(other_project) == other.resolve()

    # 无该结构的目录 → 回退到请求绑定的租户根（默认多租户根），非祖先目录
    plain = tmp_path / "x" / "y"
    expected_default = resolve_tenant_root()
    assert tenant_root_from_workspace_dir(plain) == expected_default
    assert tenant_root_from_workspace_dir(plain) != Path("/")
    assert tenant_root_from_workspace_dir(plain) != Path.cwd()

    # 文件系统根正下方的目录（容器挂载直接叫 /workspace 场景）也不会推导成 /
    assert tenant_root_from_workspace_dir("/workspace") != Path("/")
    # 相对路径也不会退化成当前目录
    assert tenant_root_from_workspace_dir("relative/dir") != Path.cwd()
    assert tenant_root_from_workspace_dir("relative/dir") == expected_default


def test_known_bytes_helper_sums_only_downloadable(tmp_path):
    local = tmp_path / "already-here.bin"
    local.write_bytes(b"x" * 8)
    files = [
        # 待下载（有 url、无本地路径）→ 计入
        {"url": "http://x/a", "size": 100},
        # 已带本地有效路径 → 不计入（字节已在现有用量里）
        {"url": "http://x/b", "size": 800, "path": str(local)},
        # 非 URL 附件 / size 非法 / 缺 size → 不计入
        {"path": str(local), "size": 50},
        {"url": "http://x/c", "size": "bad"},
        {"url": "http://x/d"},
        "not-a-dict",
    ]
    assert enterprise_files_known_bytes(files) == 100
    assert enterprise_files_known_bytes({"key": [{"size": 30}, {"size": 5}]}) == 0
    assert enterprise_files_known_bytes(None) == 0
