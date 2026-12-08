# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File mode of the TUI auto-harness config.yaml that stores the GitCode token."""

from __future__ import annotations

import os
import stat

import pytest
import yaml

from jiuwenswarm.common.config_panel import tui_models_handlers as handlers

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    config_dir = tmp_path / "auto-harness"
    path = config_dir / "config.yaml"
    monkeypatch.setattr(handlers, "_AUTO_HARNESS_CONFIG_DIR", config_dir)
    monkeypatch.setattr(handlers, "_AUTO_HARNESS_CONFIG_FILE", path)
    old_umask = os.umask(0o022)
    yield path
    os.umask(old_umask)


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_new_config_file_is_created_owner_only(config_file):
    handlers._save_auto_harness_config({"gitcode": {"access_token": "secret"}})

    assert _mode(config_file) == 0o600
    assert yaml.safe_load(config_file.read_text(encoding="utf-8")) == {
        "gitcode": {"access_token": "secret"}
    }


def test_saving_token_tightens_existing_world_readable_file(config_file):
    config_file.parent.mkdir(parents=True)
    config_file.write_text("git:\n  user_name: alice\n", encoding="utf-8")
    config_file.chmod(0o644)

    handlers._update_auto_harness_gitcode_access_token("secret")

    assert _mode(config_file) == 0o600
    saved = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert saved["git"]["user_name"] == "alice"
    assert saved["gitcode"]["access_token"] == "secret"


def test_save_propagates_write_failure_after_tightening(config_file, monkeypatch):
    config_file.parent.mkdir(parents=True)
    config_file.write_text("git:\n  user_name: alice\n", encoding="utf-8")
    config_file.chmod(0o644)

    def fail_write(self, *args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(type(config_file), "write_text", fail_write)
    with pytest.raises(OSError, match="simulated disk full"):
        handlers._save_auto_harness_config({"gitcode": {"access_token": "secret"}})

    # The mode is tightened before the write is attempted.
    assert _mode(config_file) == 0o600


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses file permission checks",
)
def test_read_only_file_stays_read_only_and_write_fails(config_file):
    original = "git:\n  user_name: alice\n"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(original, encoding="utf-8")
    config_file.chmod(0o444)

    with pytest.raises(PermissionError):
        handlers._update_auto_harness_gitcode_access_token("secret")

    # Only group/other bits are stripped; the owner bits the user chose are kept.
    assert _mode(config_file) == 0o400
    assert config_file.read_text(encoding="utf-8") == original
