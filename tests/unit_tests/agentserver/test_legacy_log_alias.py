# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Legacy ``server.log`` alias (#8158)."""

from __future__ import annotations

import os

from jiuwenswarm.common.utils import _ensure_legacy_log_alias


def test_alias_points_at_agent_server_log(tmp_path):
    (tmp_path / "agent_server.log").write_text("hello\n", encoding="utf-8")

    _ensure_legacy_log_alias(tmp_path)

    alias = tmp_path / "server.log"
    assert alias.is_symlink()
    assert os.readlink(alias) == "agent_server.log"
    assert alias.read_text(encoding="utf-8") == "hello\n"


def test_alias_is_idempotent(tmp_path):
    (tmp_path / "agent_server.log").write_text("hello\n", encoding="utf-8")

    _ensure_legacy_log_alias(tmp_path)
    _ensure_legacy_log_alias(tmp_path)

    assert os.readlink(tmp_path / "server.log") == "agent_server.log"


def test_existing_regular_file_is_moved_aside_not_deleted(tmp_path):
    # The upgrade-site state from #8158: a real server.log with the old
    # content still there. Leaving it in place keeps the monitor globs fed
    # with frozen lines, so the file moves aside and the name becomes an alias.
    (tmp_path / "agent_server.log").write_text("new\n", encoding="utf-8")
    legacy = tmp_path / "server.log"
    legacy.write_text("old layout\n", encoding="utf-8")

    _ensure_legacy_log_alias(tmp_path)

    backup = tmp_path / "server.log.pre-0.2.10"
    assert backup.read_text(encoding="utf-8") == "old layout\n"
    assert os.readlink(legacy) == "agent_server.log"
    assert legacy.read_text(encoding="utf-8") == "new\n"


def test_second_real_file_gets_a_unique_backup_name(tmp_path):
    (tmp_path / "agent_server.log").write_text("new\n", encoding="utf-8")
    (tmp_path / "server.log.pre-0.2.10").write_text("earlier\n", encoding="utf-8")
    (tmp_path / "server.log").write_text("old layout\n", encoding="utf-8")

    _ensure_legacy_log_alias(tmp_path)

    assert (tmp_path / "server.log.pre-0.2.10").read_text(encoding="utf-8") == "earlier\n"
    assert os.readlink(tmp_path / "server.log") == "agent_server.log"


def test_directory_is_not_relinked(tmp_path):
    (tmp_path / "agent_server.log").write_text("new\n", encoding="utf-8")
    (tmp_path / "server.log").mkdir()

    _ensure_legacy_log_alias(tmp_path)

    assert (tmp_path / "server.log").is_dir()


def test_stale_symlink_is_repointed(tmp_path):
    (tmp_path / "agent_server.log").write_text("hello\n", encoding="utf-8")
    (tmp_path / "other.log").write_text("elsewhere\n", encoding="utf-8")
    (tmp_path / "server.log").symlink_to("other.log")

    _ensure_legacy_log_alias(tmp_path)

    assert os.readlink(tmp_path / "server.log") == "agent_server.log"


def test_unwritable_directory_is_ignored(tmp_path, monkeypatch):
    def _raise(self, target, target_is_directory=False):
        raise OSError("read-only")

    monkeypatch.setattr(type(tmp_path / "server.log"), "symlink_to", _raise)

    _ensure_legacy_log_alias(tmp_path)


def test_failed_link_restores_the_moved_file(tmp_path, monkeypatch, caplog):
    # Windows without Developer Mode, FAT/exFAT and sandboxed runtimes refuse
    # symlink(2). Moving the real file aside and then failing would leave the
    # site worse off than before: the globs would match nothing at all.
    (tmp_path / "agent_server.log").write_text("new\n", encoding="utf-8")
    legacy = tmp_path / "server.log"
    legacy.write_text("old layout\n", encoding="utf-8")

    def _raise(self, target, target_is_directory=False):
        raise OSError("symlink not permitted")

    monkeypatch.setattr(type(legacy), "symlink_to", _raise)

    _ensure_legacy_log_alias(tmp_path)

    assert not legacy.is_symlink()
    assert legacy.read_text(encoding="utf-8") == "old layout\n"
    assert not (tmp_path / "server.log.pre-0.2.10").exists()
    assert "now aliases" not in caplog.text


def test_failed_link_keeps_the_previous_target(tmp_path, monkeypatch):
    (tmp_path / "agent_server.log").write_text("new\n", encoding="utf-8")
    (tmp_path / "other.log").write_text("elsewhere\n", encoding="utf-8")
    legacy = tmp_path / "server.log"
    legacy.symlink_to("other.log")

    original = type(legacy).symlink_to

    def _refuse_alias(self, target, target_is_directory=False):
        # Only the link to agent_server.log is refused; putting the old link
        # back must still work, otherwise the site loses the name entirely.
        if str(target) == "agent_server.log":
            raise OSError("symlink not permitted")
        return original(self, target, target_is_directory=target_is_directory)

    monkeypatch.setattr(type(legacy), "symlink_to", _refuse_alias)

    _ensure_legacy_log_alias(tmp_path)

    assert os.readlink(legacy) == "other.log"
    assert legacy.read_text(encoding="utf-8") == "elsewhere\n"
