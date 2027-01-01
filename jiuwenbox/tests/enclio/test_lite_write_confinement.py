# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Lite write confinement blocks cross-sandbox /proc root writes."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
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
    roots = getattr(_init, "_write_roots")(json.dumps(filesystem))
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


def test_supervisor_init_payload_carries_filesystem_json(monkeypatch):
    import jiuwenbox.enclio._supervisor as supervisor_module
    from jiuwenbox.enclio._protocol import (
        BwrapArgs,
        CgroupLimits,
        CommandPayload,
        NetworkPayload,
        PROTOCOL_VERSION,
        RunPayload,
    )
    from jiuwenbox.enclio._supervisor import Supervisor

    filesystem_json = json.dumps({"read_write": ["/work"]})
    control, control_peer = socket.socketpair()
    registry, registry_peer = socket.socketpair()
    caller, caller_peer = socket.socketpair()
    payload = RunPayload(
        version=PROTOCOL_VERSION,
        run_id="write-confinement",
        startup=5.0,
        startup_deadline=time.monotonic() + 5.0,
        cleanup=1.0,
        deadline=None,
        identity=(os.getuid(), os.getgid()),
        service_identity=(os.getuid(), os.getgid()),
        bwrap=BwrapArgs(
            binary="/usr/bin/bwrap",
            prefix=(
                "/usr/bin/bwrap", "--unshare-user", "--unshare-pid",
                "--unshare-net", "--unshare-ipc", "--unshare-uts",
                "--die-with-parent", "--as-pid-1", "--cap-drop", "ALL",
            ),
            suffix=("--new-session", "--clearenv"),
            sandbox_python="/usr/bin/python3",
        ),
        limits=CgroupLimits(),
        network=NetworkPayload(mode="none"),
        bpf="",
        command=CommandPayload(argv=("/bin/true",), cwd="/tmp"),
        environment=(),
        filesystem_json=filesystem_json,
    )
    supervisor = Supervisor(payload, control, registry, caller.fileno(), 1, 2)
    captured = {}

    def fake_start_bwrap(argv, fds):
        captured["argv"] = argv
        captured["init"] = json.loads(os.pread(fds[1], 1 << 20, 0))

    monkeypatch.setattr(
        supervisor_module,
        "anonymous_file",
        lambda data: os.open(os.devnull, os.O_RDONLY),
    )
    monkeypatch.setattr(supervisor, "_start_bwrap", fake_start_bwrap)
    try:
        getattr(supervisor, "_start_sandbox")()
    finally:
        supervisor.watched.close()
        supervisor.stack.close()
        for sock in (control, control_peer, registry, registry_peer, caller, caller_peer):
            sock.close()

    assert captured["init"]["filesystem_json"] == filesystem_json
    assert captured["init"]["identity"] == [os.getuid(), os.getgid()]


def test_run_reads_filesystem_json_from_payload(monkeypatch):
    applied = []
    monkeypatch.setattr(_init, "_verify_view", lambda payload: None)
    monkeypatch.setattr(_init.os, "chdir", lambda path: None)
    monkeypatch.setattr(_init, "_apply_write_confinement", applied.append)

    def stop_after_confinement(_pid):
        raise RuntimeError("stop-after-confinement")

    monkeypatch.setattr(_init.os, "pidfd_open", stop_after_confinement, raising=False)
    filesystem_json = json.dumps({"read_write": ["/work"]})
    payload = {
        "command": {"cwd": "/tmp"},
        "proxy_fd": -1,
        "filesystem_json": filesystem_json,
    }
    with pytest.raises(RuntimeError, match="stop-after-confinement"):
        getattr(_init, "_run")(payload, object())
    assert applied == [filesystem_json]


@pytest.mark.skipif(sys.platform != "linux", reason="Landlock is Linux-only")
def test_write_confinement_blocks_proc_root_escape():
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
    if (
        getattr(exc, "errno", None) in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM)
        or "Landlock" in str(exc)
    ):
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
            [
                sys.executable, "-c", script, package_root, str(allowed), str(denied),
                str(sibling.pid),
            ],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if result.returncode == 77:
            pytest.skip("Landlock is unavailable on this kernel")
        assert result.returncode == 0, result.stdout + result.stderr
        assert (allowed / "ok").read_text(encoding="utf-8") == "ok"
        assert secret.read_text(encoding="utf-8") == "original"
        assert not (denied / "direct").exists()
        assert not (denied / "escaped").exists()
    finally:
        sibling.terminate()
        sibling.wait()
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "linux", reason="Landlock is Linux-only")
def test_write_confinement_keeps_file_rules_without_widening_to_parent():
    base = Path("/var/tmp")
    if not base.is_dir() or not os.access(base, os.W_OK):
        pytest.skip("no writable /var/tmp for non-/tmp confinement probe")
    root = Path(tempfile.mkdtemp(prefix="enclio-write-landlock-file-", dir=base))
    allowed, sibling = root / "allowed.txt", root / "sibling.txt"
    allowed.write_text("original", encoding="utf-8")
    sibling.write_text("original", encoding="utf-8")
    package_root = str(Path(jiuwenbox.__file__).resolve().parents[1])
    script = r"""
import errno, json, os, sys
sys.path.insert(0, sys.argv[1])
from jiuwenbox.enclio import _init
allowed, sibling = sys.argv[2], sys.argv[3]
try:
    filesystem = json.dumps({"files": [{"path": allowed, "permissions": "0600"}]})
    _init._apply_write_confinement(filesystem)
except Exception as exc:
    if (
        getattr(exc, "errno", None) in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM)
        or "Landlock" in str(exc)
    ):
        sys.exit(77)
    raise
with open(allowed, "w") as handle:
    handle.write("updated")
try:
    with open(sibling, "w") as handle:
        handle.write("changed")
except PermissionError:
    pass
else:
    raise AssertionError("file rule widened write access to its parent directory")
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, package_root, str(allowed), str(sibling)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if result.returncode == 77:
            pytest.skip("Landlock is unavailable on this kernel")
        assert result.returncode == 0, result.stdout + result.stderr
        assert allowed.read_text(encoding="utf-8") == "updated"
        assert sibling.read_text(encoding="utf-8") == "original"
    finally:
        shutil.rmtree(root, ignore_errors=True)
