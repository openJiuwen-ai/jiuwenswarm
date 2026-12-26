# pylint: disable=protected-access
"""Orphan cgroup directory sweep and teardown rmdir retry."""

from __future__ import annotations

import errno
import os
from pathlib import Path

from jiuwenbox.supervisor import cgroup as cgroup_module
from jiuwenbox.supervisor.cgroup import (
    CgroupBackend,
    cleanup_orphaned_cgroups,
)


def _no_backoff(monkeypatch) -> None:
    monkeypatch.setattr(cgroup_module, "_TEARDOWN_BACKOFF_SECONDS", 0)


def _use_tmp_cgroup_root(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(cgroup_module, "_CGROUP_ROOT", tmp_path)
    return tmp_path


def _unlink_regular_files(group_dir: Path) -> None:
    for child in list(group_dir.iterdir()):
        if child.is_file():
            child.unlink()


def test_cleanup_removes_empty_v2_and_v1_dirs(monkeypatch, tmp_path):
    _no_backoff(monkeypatch)
    root = _use_tmp_cgroup_root(monkeypatch, tmp_path)
    v2 = root / "jiuwenbox" / "wemptyv2slot00000001"
    v1 = root / "memory" / "jiuwenbox" / "wemptyv1slot00000001"
    v2.mkdir(parents=True)
    v1.mkdir(parents=True)

    result = cleanup_orphaned_cgroups(reason="test-empty")

    assert result.skipped is False
    assert result.removed == 2
    assert not v2.exists()
    assert not v1.exists()
    assert (root / "jiuwenbox").is_dir()
    assert (root / "memory" / "jiuwenbox").is_dir()


def test_cleanup_kills_then_removes_when_procs_present(monkeypatch, tmp_path):
    _no_backoff(monkeypatch)
    root = _use_tmp_cgroup_root(monkeypatch, tmp_path)
    group = root / "memory" / "jiuwenbox" / "woccupiedslot0000001"
    group.mkdir(parents=True)
    fake_pid = 4242
    (group / "cgroup.procs").write_text(f"{fake_pid}\n", encoding="utf-8")
    killed: list[int] = []
    real_kill = os.kill

    def record_kill(pid: int, sig: int) -> None:
        killed.append(pid)
        if pid == fake_pid:
            return
        real_kill(pid, sig)

    monkeypatch.setattr(cgroup_module.os, "kill", record_kill)

    original_kill_cgroup = cgroup_module._kill_cgroup_processes

    def kill_then_clear(group_dir: Path, backend: CgroupBackend) -> None:
        original_kill_cgroup(group_dir, backend)
        _unlink_regular_files(group_dir)

    monkeypatch.setattr(cgroup_module, "_kill_cgroup_processes", kill_then_clear)

    result = cleanup_orphaned_cgroups(reason="test-procs")

    assert killed == [fake_pid]
    assert result.removed == 1
    assert not group.exists()


def test_cleanup_skips_when_env_set(monkeypatch, tmp_path):
    _no_backoff(monkeypatch)
    root = _use_tmp_cgroup_root(monkeypatch, tmp_path)
    leftover = root / "jiuwenbox" / "wskipenvslot000000001"
    leftover.mkdir(parents=True)
    monkeypatch.setenv("JIUWENBOX_SKIP_ORPHAN_NET_CLEANUP", "1")

    result = cleanup_orphaned_cgroups(reason="test-skip")

    assert result.skipped is True
    assert result.removed == 0
    assert leftover.is_dir()


def test_empty_cleanup_does_not_sleep(monkeypatch, tmp_path):
    root = _use_tmp_cgroup_root(monkeypatch, tmp_path)
    parent = root / "jiuwenbox"
    parent.mkdir()
    for index in range(8):
        (parent / f"wempty{index:016d}").mkdir()
    slept: list[float] = []
    monkeypatch.setattr(cgroup_module.time, "sleep", slept.append)

    result = cleanup_orphaned_cgroups(reason="test-no-sleep")

    assert result.removed == 8
    assert slept == []


def test_occupied_cleanup_sleeps_once(monkeypatch, tmp_path):
    _no_backoff(monkeypatch)
    root = _use_tmp_cgroup_root(monkeypatch, tmp_path)
    parent = root / "memory" / "jiuwenbox"
    parent.mkdir(parents=True)
    fake_pid = 4242
    for index in range(3):
        group = parent / f"wbusy{index:016d}"
        group.mkdir()
        (group / "cgroup.procs").write_text(f"{fake_pid}\n", encoding="utf-8")
    monkeypatch.setattr(cgroup_module.os, "kill", lambda pid, sig: None)

    original_kill_cgroup = cgroup_module._kill_cgroup_processes

    def kill_then_clear(group_dir: Path, backend: CgroupBackend) -> None:
        original_kill_cgroup(group_dir, backend)
        _unlink_regular_files(group_dir)

    monkeypatch.setattr(cgroup_module, "_kill_cgroup_processes", kill_then_clear)
    slept: list[float] = []
    monkeypatch.setattr(cgroup_module.time, "sleep", slept.append)

    result = cleanup_orphaned_cgroups(reason="test-one-sleep")

    assert result.removed == 3
    assert slept == [0]


def test_rmdir_retries_after_ebusy(monkeypatch, tmp_path):
    group = tmp_path / "slot"
    group.mkdir()
    attempts = {"n": 0}
    original = Path.rmdir

    def flaky(self: Path) -> None:
        if self == group and attempts["n"] < 3:
            attempts["n"] += 1
            raise OSError(errno.EBUSY, "Device or resource busy")
        original(self)

    monkeypatch.setattr(Path, "rmdir", flaky)
    monkeypatch.setattr(cgroup_module, "_TEARDOWN_BACKOFF_SECONDS", 0)

    assert cgroup_module._rmdir_with_retry(group) is True
    assert attempts["n"] == 3
    assert not group.exists()
