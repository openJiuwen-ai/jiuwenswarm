# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Enclio filesystem, environment and syscall policy behavior."""

import asyncio
import os
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import CommandRequest, Deployment, LiteSandboxEngine, Mount, SandboxPolicy
from jiuwenbox.enclio._engine import create_bpf_compiler
from jiuwenbox.enclio._mounts import build_mounts
from jiuwenbox.enclio._policy import compile_plan
from jiuwenbox.models.policy import FilesystemPolicy, SyscallPolicy
from jiuwenbox.supervisor.seccomp import build_seccomp_filter


@pytest.fixture
def deployment():
    return Deployment((), (Mount("/usr", "/usr", mode="ro"),), python=sys.executable)


@pytest.mark.parametrize("filesystem,valid", [
    ({"read_only": ["/usr"], "read_write": ["/tmp"]}, True),
    ({"read_only": ["/"]}, True),
    ({"read_write": ["/jiuwenbox"]}, False),
    ({"read_only": ["/jiuwenbox/script.py"]}, False),
    ({"directories": ["/data/x"], "files": ["/data/x"]}, False),
    ({"directories": ["relative"]}, False),
    ({"files": ["/data/x"], "bind_mounts": [{"host_path": "/usr", "sandbox_path": "/data/x"}]}, False),
])
def test_filesystem_policy_validation(deployment, deployment_snapshot, filesystem, valid):
    fs = FilesystemPolicy.model_validate(filesystem)
    policy = SandboxPolicy(filesystem_policy=fs)
    if fs.directories or fs.files:
        deployment = replace(deployment, backing_root="/tmp/lite-contract-backing")
    config = deployment_snapshot(deployment)
    if valid:
        compile_plan(policy, config)
    else:
        with pytest.raises(ValueError):
            compile_plan(policy, config)


def test_mount_arguments_use_shared_rules(deployment, deployment_snapshot, tmp_path):
    fs = FilesystemPolicy.model_validate({
        "bind_mounts": [
            {"host_path": str(tmp_path), "sandbox_path": "/data", "mode": "ro"},
            {"host_path": str(tmp_path), "sandbox_path": "/data/output", "mode": "rw"},
            {"host_path": "/not-present", "sandbox_path": "/missing"},
        ],
        "read_only": ["/data/output"], "read_write": ["/tmp"],
    })
    config = deployment_snapshot(deployment)
    plan = compile_plan(SandboxPolicy(filesystem_policy=fs), config)
    config = {**config, "runtime": [asdict(row) for row in deployment.runtime_mounts]}
    cfg = build_mounts(config, asdict(plan))
    args = cfg.to_args()
    assert (str(tmp_path), "/data/output") in cfg.rw_binds
    assert "/data/output" in cfg.remount_ro
    assert not any(target == "/missing" for _, target in cfg.ro_binds)
    assert args.index("--ro-bind") < args.index("--remount-ro")


def test_daemon_guard_default_and_cache_are_distinct():
    policy = SyscallPolicy()
    assert build_seccomp_filter(policy) == build_seccomp_filter(policy, protect_daemon_signals=True)
    assert build_seccomp_filter(policy) != build_seccomp_filter(policy, protect_daemon_signals=False)
    compiler = create_bpf_compiler()
    protected = compiler("test-abi", policy.model_dump_json(), True)
    unprotected = compiler("test-abi", policy.model_dump_json(), False)
    assert protected != unprotected
    assert compiler.cache_info().currsize == 2


linux = pytest.mark.skipif(os.environ.get("JIUWENBOX_LITE_E2E") != "1", reason="Linux deployment")


@pytest.mark.asyncio
@linux
async def test_visible_writable_paths_need_no_access_allowlist(deployment):
    engine = LiteSandboxEngine(deployment)
    policy = SandboxPolicy(filesystem_policy=FilesystemPolicy(read_only=["/usr"]))
    command = CommandRequest((
        "/bin/sh", "-c", "printf writable > /tmp/unlisted-path; cat /tmp/unlisted-path",
    ))
    result = await engine.run(policy, command)
    assert (result.status, result.exit_code, result.stdout, result.cleanup_complete) == (
        "exited", 0, b"writable", True,
    ), result


@pytest.mark.asyncio
@linux
async def test_home_inheritance_and_override_precedence(deployment, monkeypatch):
    monkeypatch.setenv("HOME", "/root")
    engine = LiteSandboxEngine(deployment)
    command = CommandRequest(("/bin/sh", "-c", "printf '%s' \"$HOME\""))
    policy = SandboxPolicy()
    assert (await engine.run(policy, command)).stdout == b"/root"
    assert (await engine.run(replace(policy, environment={"HOME": "/policy-home"}), command)).stdout == b"/policy-home"
    assert (await engine.run(replace(policy, environment={"HOME": "/policy-home"}),
                             replace(command, env={"HOME": "/request-home"}))).stdout == b"/request-home"
    monkeypatch.setenv("HOME", "/home/another-user")
    assert (await engine.run(policy, command)).stdout == b"/home/another-user"
    monkeypatch.delenv("HOME")
    assert (await engine.run(policy, command)).stdout == b""


@pytest.mark.asyncio
@linux
async def test_readonly_parent_writable_child_and_explicit_remount(deployment, tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    output = workspace / "output"
    output.mkdir()
    fs = FilesystemPolicy.model_validate({
        "bind_mounts": [
            {"host_path": str(workspace), "sandbox_path": "/project", "mode": "ro"},
            {"host_path": str(output), "sandbox_path": "/project/output", "mode": "rw"},
        ],
    })
    engine = LiteSandboxEngine(deployment)
    command = CommandRequest(("/bin/sh", "-c", "! touch /project/denied; echo ok > /project/output/result"))
    policy = SandboxPolicy(filesystem_policy=fs)
    result = await engine.run(policy, command)
    assert (result.status, result.exit_code) == ("exited", 0), result
    assert (output / "result").read_text() == "ok\n"
    assert not (workspace / "denied").exists()
    fs.read_only.append("/project/output")
    result = await engine.run(policy, CommandRequest(("/bin/sh", "-c", "echo blocked > /project/output/result")))
    assert result.status == "exited" and result.exit_code != 0, result
    assert (output / "result").read_text() == "ok\n"


@pytest.mark.asyncio
@linux
async def test_backing_paths_permissions_and_repeat_runs(deployment, tmp_path):
    root = tmp_path / "backing"
    engine = LiteSandboxEngine(replace(deployment, backing_root=str(root)))
    fs = FilesystemPolicy.model_validate({
        "directories": [{"path": "/cache", "permissions": "0700"}],
        "files": [{"path": "/settings", "permissions": "0600"}],
    })
    policy = SandboxPolicy(filesystem_policy=fs)
    command = CommandRequest(("/bin/sh", "-c", "echo stored > /cache/item; echo configured > /settings"))
    result = await engine.run(policy, command)
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result
    result = await engine.run(policy, CommandRequest(("/bin/sh", "-c", "cat /cache/item /settings")))
    assert result.stdout == b"stored\nconfigured\n", result
    directory, = (root / "directories").iterdir()
    file, = (root / "files").iterdir()
    assert directory.stat().st_mode & 0o777 == 0o700
    assert file.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
@linux
async def test_guard_disabled_preserves_pid2_signals_and_bwrap_filter_inheritance(deployment):
    policy = SandboxPolicy()
    engine = LiteSandboxEngine(deployment)
    command = CommandRequest(("/usr/bin/python3", "-c", """
import ctypes, errno, os, signal
assert os.getpid() == 2
libc = ctypes.CDLL(None, use_errno=True)
nr = 173 if os.uname().machine == 'aarch64' else 110
assert libc.syscall(nr) == -1 and ctypes.get_errno() == errno.EPERM
os.kill(os.getpid(), signal.SIGTERM)
"""))
    blocked = {"blocked": ["getppid"]}
    policy = replace(policy, syscall=SyscallPolicy.model_validate({"arm64": blocked, "x86_64": blocked}))
    result = await engine.run(policy, command)
    assert (result.status, result.term_signal, result.cleanup_complete) == ("signalled", 15, True), result


@pytest.mark.asyncio
@linux
async def test_bulk_mounts_and_same_path_permission_precedence(deployment, tmp_path):
    (tmp_path / "visible").write_text("visible")
    (tmp_path / ".hidden").write_text("hidden")
    fs = FilesystemPolicy.model_validate({
        "bind_root_entries": [{"host_root": str(tmp_path), "sandbox_path": "/bulk", "mode": "ro"}],
        "read_only": ["/bulk"],
    })
    engine = LiteSandboxEngine(deployment)
    command = CommandRequest(("/bin/sh", "-c", "cat /bulk/visible; test ! -e /bulk/.hidden; ! touch /bulk/visible"))
    result = await engine.run(SandboxPolicy(filesystem_policy=fs), command)
    assert (result.status, result.exit_code, result.stdout) == ("exited", 0, b"visible"), result

    fs = FilesystemPolicy.model_validate({
        "bind_mounts": [{"host_path": str(tmp_path), "sandbox_path": "/bulk", "mode": "rw"}],
        "read_only": ["/bulk"], "read_write": ["/bulk"],
    })
    result = await engine.run(SandboxPolicy(filesystem_policy=fs),
                              CommandRequest(("/bin/sh", "-c", "echo written > /bulk/result")))
    assert (result.status, result.exit_code) == ("exited", 0), result
    assert (tmp_path / "result").read_text() == "written\n"


@pytest.mark.asyncio
@linux
async def test_supervisor_stall_timeout_uses_caller_cleanup(deployment, tmp_path):
    marker = tmp_path / "ready"
    engine = LiteSandboxEngine(deployment)
    policy = SandboxPolicy(mounts=(Mount(str(tmp_path), "/work"),))
    initial = set(Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children").read_text().split())
    command = CommandRequest(("/bin/sh", "-c", "touch /work/ready; sleep 60"), timeout_seconds=1.0)
    task = asyncio.create_task(engine.run(policy, command))
    async with asyncio.timeout(8):
        while not marker.exists():
            await asyncio.sleep(0.01)
    running = set(Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children").read_text().split())
    supervisor, = running - initial
    os.kill(int(supervisor), 19)  # SIGSTOP prevents all supervisor cleanup.
    result = await asyncio.wait_for(task, 12)
    assert (result.status, result.command_started, result.cleanup_complete) == ("timed_out", True, True), result
