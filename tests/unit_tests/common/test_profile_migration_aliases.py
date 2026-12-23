# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Profile migration must never absorb a compatibility alias into itself."""

import os
import pathlib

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
