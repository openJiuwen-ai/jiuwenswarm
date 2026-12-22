# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Lite write confinement blocks cross-sandbox /proc root writes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import jiuwenbox
from jiuwenbox.enclio import _init


def test_write_roots_include_policy_writable_paths_only():
    filesystem = {
        "read_only": ["/usr"],
        "read_write": ["/tmp/policy", "/jiuwenbox/secret"],
        "directories": [{"path": "/home/u", "permissions": "0700"}],
        "files": [{"path": "/state/init.json", "permissions": "0600"}],
        "bind_mounts": [
            {"host_path": "/a", "sandbox_path": "/data/ro", "mode": "ro"},
            {"host_path": "/b", "sandbox_path": "/data/rw", "mode": "rw"},
        ],
        "bind_root_entries": [
            {"host_root": "/c", "sandbox_path": "/bulk/ro", "mode": "ro"},
            {"host_root": "/d", "sandbox_path": "/bulk/rw", "mode": "rw"},
        ],
        "device": [{"host_path": "/dev/null", "sandbox_path": "/dev/custom-null"}],
    }
    roots = _init._write_roots(json.dumps(filesystem))
    assert "/tmp/policy" in roots
    assert "/home/u" in roots
    assert "/state/init.json" in roots
    assert "/data/rw" in roots
    assert "/bulk/rw" in roots
    assert "/dev/custom-null" in roots
    for path in ("/usr", "/data/ro", "/bulk/ro", "/jiuwenbox/secret"):
        assert path not in roots
    for path in ("/tmp", "/dev", "/dev/shm", "/run"):
        assert path in roots


@pytest.mark.skipif(sys.platform != "linux", reason="Landlock is Linux-only")
def test_write_confinement_blocks_proc_root_escape(tmp_path):
    base = Path("/var/tmp")
    if not base.is_dir() or not os.access(base, os.W_OK):
        pytest.skip("no writable /var/tmp for non-/tmp confinement probe")
    root = Path(tempfile.mkdtemp(prefix="enclio-write-landlock-", dir=base))
    allowed, denied = root / "allowed", root / "denied"
    allowed.mkdir()
    denied.mkdir()
    secret = denied / "secret"
    secret.write_text("original", encoding="utf-8")
    sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    package_root = str(Path(jiuwenbox.__file__).resolve().parents[1])
    script = r"""
import errno, json, os, sys
sys.path.insert(0, sys.argv[1])
from jiuwenbox.enclio import _init
allowed, denied, sibling = sys.argv[2], sys.argv[3], sys.argv[4]
try:
    _init._apply_write_confinement(json.dumps({"read_write": [allowed]}))
except Exception as exc:
    if getattr(exc, "errno", None) in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM) or "Landlock" in str(exc):
        sys.exit(77)
    raise
assert open(allowed + "/ok", "w").write("ok") == 2
assert open(denied + "/secret").read() == "original"
for target in (denied + "/direct", f"/proc/{sibling}/root{denied}/escaped"):
    try:
        open(target, "w").write("changed")
    except PermissionError:
        pass
    else:
        raise AssertionError(f"write escaped confinement: {target}")
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, package_root, str(allowed), str(denied), str(sibling.pid)],
            capture_output=True, text=True, timeout=20, check=False,
        )
    finally:
        sibling.terminate()
        sibling.wait()
    if result.returncode == 77:
        pytest.skip("Landlock is unavailable on this kernel")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (allowed / "ok").read_text(encoding="utf-8") == "ok"
    assert secret.read_text(encoding="utf-8") == "original"
    assert not (denied / "direct").exists()
    assert not (denied / "escaped").exists()
