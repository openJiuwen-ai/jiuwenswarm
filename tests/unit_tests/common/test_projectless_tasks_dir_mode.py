# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JIUWENSWARM_TASKS_DIR_MODE shared-tree permission switch tests."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from jiuwenswarm.common import projectless_workspace


def _prepare_tasks_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(tmp_path / "registry"))


def _mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_mode_unset_keeps_umask_derived_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR_MODE", raising=False)
    _prepare_tasks_root(tmp_path, monkeypatch)

    workspace = projectless_workspace.get_projectless_task_workspace(
        "sess-default", "task"
    )

    reference = tmp_path / "reference"
    reference.mkdir()
    assert workspace.work_dir.is_dir()
    assert workspace.outputs_dir.is_dir()
    if sys.platform != "win32":
        for path in (workspace.root_dir, workspace.work_dir, workspace.outputs_dir):
            assert _mode_of(path) == _mode_of(reference)


def test_invalid_mode_value_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR_MODE", "0999")
    _prepare_tasks_root(tmp_path, monkeypatch)

    workspace = projectless_workspace.get_projectless_task_workspace(
        "sess-invalid", "task"
    )

    assert workspace.work_dir.is_dir()
    assert workspace.outputs_dir.is_dir()
    if sys.platform != "win32":
        reference = tmp_path / "reference"
        reference.mkdir()
        for path in (workspace.root_dir, workspace.work_dir, workspace.outputs_dir):
            assert _mode_of(path) == _mode_of(reference)


@pytest.mark.skipif(sys.platform == "win32", reason="chmod bits are POSIX-only")
def test_mode_applies_to_platform_created_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR_MODE", "2775")
    _prepare_tasks_root(tmp_path, monkeypatch)

    workspace = projectless_workspace.get_projectless_task_workspace(
        "sess-mode", "task"
    )

    # Date dir, chat-<n> root, work/ and outputs/ are all platform-created.
    for path in (
        workspace.root_dir.parent,
        workspace.root_dir,
        workspace.work_dir,
        workspace.outputs_dir,
    ):
        assert _mode_of(path) == 0o2775, path

    reused = projectless_workspace.get_projectless_task_workspace(
        "sess-mode", "task"
    )
    assert reused.root_dir == workspace.root_dir
    # Re-application is idempotent and self-heals a drifted mode.
    assert _mode_of(reused.outputs_dir) == 0o2775
