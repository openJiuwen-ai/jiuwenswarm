# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Profile migration must never absorb a compatibility alias into itself."""

import os
import pathlib
import stat as stat_mod
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import paths
from jiuwenswarm.common import utils as common_utils


@pytest.mark.skipif(os.name != "nt", reason="Real Windows directory junctions")
@pytest.mark.parametrize("alias_kind", ["agent-child", "workspace"])
def test_profile_migration_preserves_data_reached_through_junction(
    tmp_path, monkeypatch, alias_kind,
):
    import _winapi

    root = tmp_path / "data"
    profile = root / "profile"
    sessions = profile / "agent" / "sessions"
    saved = sessions / "saved-team"
    saved.mkdir(parents=True)
    empty = saved / "empty-directory"
    empty.mkdir()
    metadata = saved / "metadata.json"
    history = saved / "history.jsonl"
    metadata.write_text('{"session_id":"saved-team","team_name":"owner"}', encoding="utf-8")
    history.write_text('{"role":"user","content":"saved input"}\n', encoding="utf-8")
    expected = {item.name: item.read_bytes() for item in (metadata, history)}
    if alias_kind == "agent-child":
        (root / "agent").mkdir()
        _winapi.CreateJunction(str(sessions), str(root / "agent" / "sessions"))
    else:
        _winapi.CreateJunction(str(profile), str(root / "workspace"))

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    paths.migrate_profile_data_root_layout()

    assert metadata.read_bytes() == expected[metadata.name]
    assert history.read_bytes() == expected[history.name]
    assert empty.is_dir()


def test_file_absorption_preserves_the_same_entry(tmp_path):
    saved = tmp_path / "metadata.json"
    saved.write_bytes(b"saved metadata")

    paths._migrate_absorb_file(saved, saved)

    assert saved.read_bytes() == b"saved metadata"


def test_file_absorption_still_removes_a_distinct_duplicate(tmp_path):
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    old.write_bytes(b"same content")
    new.write_bytes(b"same content")

    paths._migrate_absorb_file(old, new)

    assert not old.exists()
    assert new.read_bytes() == b"same content"


def test_profile_migration_preserves_prepared_log_directories(tmp_path, monkeypatch):
    import logging

    root = tmp_path / "data"
    server_logs = root / "logs" / "server"
    gateway_logs = root / "logs" / "gateway"
    for directory in (server_logs, gateway_logs):
        directory.mkdir(parents=True)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    # Compatibility aliases must not be needed to recreate another process's
    # already prepared logging directories after migration.
    monkeypatch.setattr(paths, "_ensure_legacy_compat_dir_links", lambda _root: None)

    paths.migrate_profile_data_root_layout()

    for directory in (server_logs, gateway_logs):
        handler = logging.FileHandler(directory / "gateway.log", encoding="utf-8")
        try:
            handler.emit(logging.makeLogRecord({"msg": "gateway ready", "levelno": logging.INFO}))
        finally:
            handler.close()
        assert "gateway ready" in (directory / "gateway.log").read_text(encoding="utf-8")


def _link_directory(target, link):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_stale_log_compat_links_are_removed_but_real_directories_stay(tmp_path):
    """The three log links of an earlier release go; what they point to and real directories stay."""
    root = tmp_path / "data"
    old_logs = root / "logs" / "agent"
    old_logs.mkdir(parents=True)
    (old_logs / "old.log").write_text("old log", encoding="utf-8")
    (root / "profile" / "agent").mkdir(parents=True)
    real_logs = root / "profile" / "agent" / "process_cli_logs"
    real_logs.mkdir()
    (real_logs / "trace.txt").write_text("real data", encoding="utf-8")
    _link_directory(old_logs, root / "profile" / "agent" / ".logs")
    _link_directory(old_logs, root / "logs" / "logs")

    paths._remove_stale_log_compat_links(root)
    paths._remove_stale_log_compat_links(root)

    assert not os.path.lexists(root / "profile" / "agent" / ".logs")
    assert not os.path.lexists(root / "logs" / "logs")
    assert (old_logs / "old.log").read_text(encoding="utf-8") == "old log"
    assert (real_logs / "trace.txt").read_text(encoding="utf-8") == "real data"


def test_leftover_old_log_directory_is_not_pending_migration(tmp_path):
    """Old logs stay where they are, so a leftover ``.logs`` is not data waiting to be migrated.

    Otherwise Windows would look for processes holding files under the data root at every start.
    """
    root = tmp_path / "data"
    (root / ".logs").mkdir(parents=True)
    (root / ".logs" / "old.log").write_text("old line", encoding="utf-8")

    assert paths._has_unmigrated_legacy_layout(root) is False

    # A directory of the old layout counts only when it holds a file.
    (root / "agent" / "sessions").mkdir(parents=True)
    (root / "agent" / "sessions" / "session.json").write_text("{}", encoding="utf-8")

    assert paths._has_unmigrated_legacy_layout(root) is True


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length paths")
def test_legacy_tree_scan_walks_paths_longer_than_max_path(tmp_path):
    """A file under a >260 character legacy directory is still found for lock release."""
    root = tmp_path / "long"
    deep = root / ("segment-" * 12) / ("nested-" * 12) / ("leaf-" * 12)
    extended = pathlib.Path("\\\\?\\" + str(deep))
    extended.mkdir(parents=True)
    (extended / "payload.txt").write_text("x", encoding="utf-8")

    found = paths._iter_legacy_tree_files(root, 10)

    assert len(found) == 1
    assert found[0].name == "payload.txt"
    assert not str(found[0]).startswith("\\\\?\\")


def test_legacy_tree_scan_skips_unreadable_subtree(tmp_path, monkeypatch, caplog):
    """A directory that disappears or is blocked must not abort the whole migration."""
    root = tmp_path / "legacy"
    good = root / "good"
    good.mkdir(parents=True)
    (good / "ok.txt").write_text("x", encoding="utf-8")
    blocked = root / "blocked"
    blocked.mkdir()

    real_scandir = os.scandir

    def fake_scandir(path):
        if str(path).endswith("blocked"):
            raise FileNotFoundError(3, "The system cannot find the path specified", path)
        return real_scandir(path)

    monkeypatch.setattr(paths.os, "scandir", fake_scandir)

    found = paths._iter_legacy_tree_files(root, 10)

    assert [entry.name for entry in found] == ["ok.txt"]
    assert any("skip unreadable directory during lock scan" in record.message for record in caplog.records)


def test_skip_link_like_entry_detects_reparse_point_attribute(tmp_path):
    """重解析点属性命中即跳过，不依赖路径能否 lstat（junction 可能已失效）。"""
    entry = SimpleNamespace(
        path=str(tmp_path / "junc"),
        stat=lambda follow_symlinks=False: SimpleNamespace(
            st_file_attributes=stat_mod.FILE_ATTRIBUTE_REPARSE_POINT
        ),
    )

    assert paths._skip_link_like_entry(entry)


def test_skip_link_like_entry_allows_plain_directory(tmp_path):
    """普通目录（无重解析点属性、非链接）不被跳过。"""
    plain = tmp_path / "plain"
    plain.mkdir()
    entry = SimpleNamespace(
        path=str(plain),
        stat=lambda follow_symlinks=False: SimpleNamespace(st_file_attributes=0),
    )

    assert not paths._skip_link_like_entry(entry)


def test_profile_migration_reclaims_runtime_state_for_rollback(tmp_path, monkeypatch):
    """损坏回滚态（两侧真实目录并存）也必须建出 runtime_state 兼容链接。

    老版本（0.2.10）gateway 启动时要求 root/runtime_state 是 profile/runtime_state
    的别名，两个真实目录并存会触发 "Conflicting personal layout" 拒绝启动。
    """
    root = tmp_path / "data"
    profile_state = root / "profile" / "runtime_state"
    profile_state.mkdir(parents=True)
    legacy_state = root / "runtime_state"
    legacy_state.mkdir()
    (legacy_state / "electron-browser-endpoints.json").write_text('{"pid": 1}', encoding="utf-8")
    canonical = profile_state / "electron-browser-endpoints.json"
    canonical.write_text('{"pid": 2}', encoding="utf-8")

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    paths.migrate_profile_data_root_layout()

    assert paths.is_migration_link(legacy_state)
    assert legacy_state.resolve() == profile_state.resolve()
    assert canonical.read_text() == '{"pid": 2}'
    assert (profile_state / "electron-browser-endpoints.json.migrated").read_text() == '{"pid": 1}'
    # config/runtime_state 兼容链保持既有建链时刻：config 目录尚未由
    # prepare_workspace 播种时不在迁移期预建，绝不为建链预创空 config 目录
    # （独立启动的 worker 会把空目录误判为"工作区已初始化"）。
    assert not (root / "config").exists()


def test_profile_migration_creates_runtime_state_link_without_legacy_data(tmp_path, monkeypatch):
    """全新安装（无任何 legacy 数据）也必须建出 runtime_state 兼容链接。

    任意时点降级后，老版本（0.2.10）electron 壳按数据根 runtime_state/ 写
    心跳——链接缺失时 mkdir 会重建真实目录并触发同样的冲突检查。
    """
    root = tmp_path / "data"
    root.mkdir()

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    paths.migrate_profile_data_root_layout()

    state = root / "profile" / "runtime_state"
    assert state.is_dir()
    assert paths.is_migration_link(root / "runtime_state")
    assert (root / "runtime_state").resolve() == state.resolve()
    # 迁移不为建链预创空 config 目录：config/runtime_state 兼容链保持既有
    # 建链时刻（config 目录播种后的下一次迁移补建）。
    assert not (root / "config").exists()

    # prepare_workspace 播种 config.yaml 后，下一次迁移补建 config/runtime_state
    # 兼容链——建链时刻与改动前一致。
    (root / "config").mkdir()
    (root / "config" / "config.yaml").write_text("mode: personal\n", encoding="utf-8")
    paths._partition_migration_done = False
    paths.migrate_profile_data_root_layout()
    assert paths.is_migration_link(root / "config" / "runtime_state")
    assert (root / "config" / "runtime_state").resolve() == state.resolve()


def _stub_runtime_workspace_steps(monkeypatch, prepare_workspace=None) -> None:
    """隔离 prepare_runtime_workspace 的重步骤，只留迁移与兼容链真实执行。"""
    monkeypatch.setattr(common_utils, "cleanup_team_files", lambda _workspace: None)
    monkeypatch.setattr(common_utils, "mcp_builtins_seed_update_needed", lambda _workspace: False)
    monkeypatch.setattr(
        common_utils,
        "prepare_workspace",
        prepare_workspace
        or (lambda *, overwrite, workspace_dir, migrate_config: None),
    )
    monkeypatch.setattr(common_utils, "ensure_config_migrated_from_template", lambda _workspace: None)
    monkeypatch.setattr(common_utils, "ensure_default_builtin_skills", lambda: None)


def test_prepare_runtime_workspace_backfills_config_runtime_state_link(tmp_path, monkeypatch):
    """config 播种后迁移不再运行时，prepare_runtime_workspace 必须补建兼容链。

    打包桌面流中唯一一次迁移在 workspace-prepare 进程 import 时执行，此刻
    config/ 尚未播种，ensure_config_runtime_state_compat_link 按
    "config 目录缺席" 跳过；迁移缓存与 READY=1 子进程跳过使 "下一次迁移"
    不存在，兼容链永久缺失，降级 0.2.10 后老版本会话运行态分叉。
    """
    root = tmp_path / "data"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text("mode: personal\n", encoding="utf-8")

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    # 模拟 workspace-prepare 进程：迁移已在 config 缺席时执行完毕并被缓存。
    monkeypatch.setattr(paths, "_partition_migration_done", True)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    _stub_runtime_workspace_steps(monkeypatch)

    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)

    state = root / "profile" / "runtime_state"
    assert paths.is_migration_link(root / "config" / "runtime_state")
    assert (root / "config" / "runtime_state").resolve() == state.resolve()


def test_prepare_runtime_workspace_backfills_config_runtime_state_link_on_fresh_install(
    tmp_path, monkeypatch,
):
    """全新安装（数据根在整个启动前不存在）也必须在播种后补建兼容链。"""
    root = tmp_path / "data"

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr(paths, "_legacy_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)

    def seed_workspace(*, overwrite, workspace_dir, migrate_config):
        config_dir = workspace_dir / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "config.yaml").write_text("mode: personal\n", encoding="utf-8")

    _stub_runtime_workspace_steps(monkeypatch, prepare_workspace=seed_workspace)

    common_utils.prepare_runtime_workspace(cleanup_stale_descs=False)

    state = root / "profile" / "runtime_state"
    assert paths.is_migration_link(root / "config" / "runtime_state")
    assert (root / "config" / "runtime_state").resolve() == state.resolve()
