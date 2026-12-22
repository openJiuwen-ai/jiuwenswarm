# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Profile migration must never absorb a compatibility alias into itself."""

import os

import pytest

from jiuwenswarm.common import paths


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
    agent_logs = root / "logs" / "agent"
    gateway_logs = root / "logs" / "gateway"
    for directory in (agent_logs, gateway_logs):
        directory.mkdir(parents=True)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setattr(paths, "_workspace_base_dir", root)
    monkeypatch.setattr(paths, "_partition_migration_done", False)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    # Compatibility aliases must not be needed to recreate another process's
    # already prepared logging directories after migration.
    monkeypatch.setattr(paths, "_ensure_legacy_compat_dir_links", lambda _root: None)

    paths.migrate_profile_data_root_layout()

    for directory in (agent_logs, gateway_logs):
        handler = logging.FileHandler(directory / "gateway.log", encoding="utf-8")
        try:
            handler.emit(logging.makeLogRecord({"msg": "gateway ready", "levelno": logging.INFO}))
        finally:
            handler.close()
        assert "gateway ready" in (directory / "gateway.log").read_text(encoding="utf-8")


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
    assert paths.is_migration_link(root / "config" / "runtime_state")
    assert (root / "config" / "runtime_state").resolve() == profile_state.resolve()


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
    assert paths.is_migration_link(root / "config" / "runtime_state")
    assert (root / "config" / "runtime_state").resolve() == state.resolve()
    # 迁移为先建 config/runtime_state 兼容链接会创建空 config 目录（无
    # prepare_workspace 播种环节），_resolve_paths 不能把空目录当作
    # "工作区已初始化"，须回退包内 resources 模板；否则独立启动的进程
    # （supervisor spawn 的 worker）get_config 直接 FileNotFoundError
    monkeypatch.setattr(paths, "_initialized", False)
    monkeypatch.setattr(paths, "_config_dir", None)
    monkeypatch.setattr(paths, "_workspace_dir", None)
    monkeypatch.setattr(paths, "_root_dir", None)
    assert paths.get_config_dir() != root / "config"
    assert paths.get_config_file().is_file()
