# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Deterministic fault protocol boundaries, without modifying production code."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenbox.enclio import LiteSandboxEngine
from jiuwenbox.enclio._engine import _read_result, _register_resources
from jiuwenbox.enclio._linux import socket_pair
from jiuwenbox.enclio._supervisor import _send_result

from test_functional_boundaries import command


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux SOCK_SEQPACKET")
@pytest.mark.parametrize("notifications,status", [(b"LC", "resource_limit"), (b"CL", "cancelled")])
@pytest.mark.parametrize("late", [False, True])
def test_terminal_result_survives_queued_and_late_notifications(notifications, status, late):
    engine, supervisor = socket_pair()
    with engine, supervisor:
        for packet in notifications:
            engine.send(bytes([packet]))
        assert supervisor.recv(1) == notifications[:1]
        result = {"status": status, "cleanup_complete": True}
        _send_result(supervisor, result)
        if late:
            from jiuwenbox.enclio._engine import _notify

            _notify(engine, b"D")
        supervisor.close()
        assert json.loads(engine.recv(16384)) == result
        assert engine.recv(1) == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [0o4755, 0o2755, 0o775, 0o757, 0o755, "installed", None])
async def test_untrusted_bwrap_is_rejected_before_command(vm_deployment, vm_policy, tmp_path, mode, request):
    target = tmp_path / "bwrap"
    if mode == "installed":
        target = Path(vm_deployment.bwrap)
    elif mode is None:
        target.mkdir()
    else:
        shutil.copyfile(vm_deployment.bwrap, target)
        target.chmod(mode)
    if mode != "installed":
        request.addfinalizer(lambda: target.rmdir() if mode is None else target.unlink(missing_ok=True))
    engine = LiteSandboxEngine(replace(vm_deployment, bwrap=str(target)))
    result = await engine.run(vm_policy, command("open('/work/wrong','w').close()"))
    if mode in (0o755, "installed"):
        if mode == 0o755:
            args = ["--unshare-user", "--ro-bind", "/", "/", "--", "/bin/true"]
            direct = subprocess.run([str(target), *args], capture_output=True, timeout=5)
            reference = subprocess.run([vm_deployment.bwrap, *args], capture_output=True, timeout=5)
            if direct.returncode and reference.returncode == 0:
                assert result.error_code != "untrusted_binary_mode", result
                pytest.skip(f"BLOCKED: copied bwrap cannot establish namespaces outside engine either: {direct.stderr!r}")
        assert (result.status, result.exit_code, result.command_started) == ("exited", 0, True), result
        assert (tmp_path / "wrong").exists()
    else:
        assert (result.status, result.error_stage, result.error_code, result.command_started) == (
            "setup_error", "bwrap", "untrusted_binary_mode", False,
        ), result
        assert not (tmp_path / "wrong").exists()
    assert result.cleanup_complete, result


@pytest.mark.asyncio
async def test_compiler_error_never_starts_supervisor(vm_deployment, vm_policy, monkeypatch):
    engine = LiteSandboxEngine(vm_deployment)

    def failed_compile(*args):
        raise ValueError("injected BPF compilation failure")

    monkeypatch.setattr(engine, "_compile", failed_compile)
    result = await engine.run(vm_policy, command("print('wrong')"))
    assert (result.status, result.error_stage, result.error_code, result.command_started) == (
        "setup_error", "seccomp", "compile_failed", False,
    ), result


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux SOCK_SEQPACKET")
async def test_registration_denies_unowned_group_intent():
    engine, supervisor = socket_pair()
    with engine, supervisor:
        engine.setblocking(False)
        supervisor.setblocking(False)
        resources = SimpleNamespace(prepare_groups=lambda: False)
        task = asyncio.create_task(_register_resources(engine, resources))
        await asyncio.get_running_loop().sock_sendall(supervisor, b"R")
        assert await asyncio.wait_for(asyncio.get_running_loop().sock_recv(supervisor, 1), 1) == b"N"
        supervisor.close()
        await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux SOCK_SEQPACKET")
async def test_invalid_resource_registration_is_not_acknowledged():
    engine, supervisor = socket_pair()
    with engine, supervisor:
        engine.setblocking(False)
        supervisor.send(b"?")
        with pytest.raises(ValueError, match="invalid_resource_registration"):
            await _register_resources(engine, SimpleNamespace())


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux SOCK_SEQPACKET")
async def test_result_parser_rejects_malformed_json():
    engine, supervisor = socket_pair()
    with engine, supervisor:
        engine.setblocking(False)
        supervisor.send(b"not-json")
        with pytest.raises(ValueError):
            await _read_result(engine, None, __import__("time").monotonic() + 1, 0.1, asyncio.Event())


@pytest.mark.asyncio
@pytest.mark.parametrize("stall", [False, True])
async def test_collect_preserves_result_when_pipe_or_cleanup_fails(vm_deployment, monkeypatch, stall):
    engine = LiteSandboxEngine(replace(vm_deployment, cleanup_seconds=0.03, max_output_bytes=4))
    control, peer = socket_pair()
    registry, registered = socket_pair()
    with control, peer, registry, registered:
        control.setblocking(False)
        registry.setblocking(False)
        registered.close()
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data(b"known output")
        if not stall:
            stdout.feed_eof()
        stderr.feed_eof()

        async def waited():
            return 0

        process = SimpleNamespace(
            stdin=SimpleNamespace(close=lambda: None), stdout=stdout, stderr=stderr, wait=waited,
        )
        resources = SimpleNamespace(cleanup=lambda seconds: stall)
        peer.send(json.dumps({
            "status": "exited", "exit_code": 0, "command_started": True, "cleanup_complete": True,
        }).encode())
        result = await engine._collect(
            process, None, control, registry, resources,
            {"id": "fault-test", "deadline": None}, b"", __import__("time").monotonic() + 1, asyncio.Event(),
        )
    assert (result.status, result.initial_status, result.stdout, result.command_started, result.cleanup_complete) == (
        "cleanup_error", "exited", b"know", True, False,
    ), result


def test_existing_group_is_not_adopted_or_removed(monkeypatch, tmp_path):
    from jiuwenbox.enclio import _resources
    from jiuwenbox.models.policy import CgroupPolicy

    existing = tmp_path / "existing"
    existing.mkdir()
    sentinel = existing / "owned-by-other"
    sentinel.write_text("preserved")
    monkeypatch.setattr(_resources, "possible_groups", lambda *_: [existing])
    resources = _resources.RunResources("collision", CgroupPolicy(pids_max=16))
    assert not resources.prepare_groups()
    assert resources.cleanup(0.1)
    assert sentinel.read_text() == "preserved"


def test_target_inherits_deployment_rlimits_in_dedicated_caller(vm_deployment, tmp_path):
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-c", """
import asyncio,json,resource,sys
from jiuwenbox.enclio import CommandRequest,Deployment,LiteSandboxEngine,Mount,SandboxPolicy
resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
engine=LiteSandboxEngine(Deployment(runtime_mounts=(Mount('/usr','/usr',mode='ro'),),python=sys.executable))
run=asyncio.run(engine.run(SandboxPolicy(),CommandRequest(('/usr/bin/python3','-c',
    "import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE))"))))
assert run.status=='exited' and run.exit_code==0 and run.cleanup_complete,run
assert run.stdout==b'(256, 256)\\n',run
"""], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
