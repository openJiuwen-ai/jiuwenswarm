# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behavior regressions for trusted mounts, launch cancellation and proxy idle time."""

import selectors
import socket
import sys
import time
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenbox.enclio import CommandRequest, Deployment, LiteSandboxEngine, Mount, SandboxPolicy
from jiuwenbox.enclio._mounts import build_mounts
from jiuwenbox.enclio._policy import compile_plan
from jiuwenbox.enclio._protocol import (
    BwrapArgs, CgroupLimits, CommandPayload, NetworkPayload, PROTOCOL_VERSION, RunPayload,
)
from jiuwenbox.enclio._supervisor import Supervisor, _Stop
from jiuwenbox.models.policy import FilesystemPolicy
from jiuwenbox.server.runtime.errors import PolicyValidationError


@pytest.fixture
def deployment():
    return Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable)


@pytest.fixture
def engine(deployment):
    return LiteSandboxEngine(deployment)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    "/jiuwenbox", "/jiuwenbox/enclio", "/tmp/../jiuwenbox/enclio", "//jiuwenbox/enclio",
])
async def test_bulk_reserved_target_is_invalid_policy(engine, deployment, deployment_snapshot, tmp_path, target):
    config = deployment_snapshot(deployment)
    filesystem = FilesystemPolicy(bind_root_entries=[{
        "host_root": str(tmp_path), "sandbox_path": target, "mode": "rw",
    }])
    with pytest.raises(ValueError):
        compile_plan(SandboxPolicy(filesystem_policy=filesystem), config)
    result = await engine.run(SandboxPolicy(filesystem_policy=filesystem), CommandRequest(("/bin/true",)))
    assert (result.status, result.command_started) == ("invalid_policy", False)


@pytest.mark.parametrize("mode", ["ro", "rw"])
def test_bulk_children_cannot_overlay_trusted_init(deployment, deployment_snapshot, tmp_path, mode):
    config = deployment_snapshot(deployment)
    policy = SandboxPolicy(filesystem_policy=FilesystemPolicy(bind_root_entries=[{
        "host_root": str(tmp_path), "sandbox_path": "/", "mode": mode,
    }]))
    plan = compile_plan(policy, config)
    config = {**config, "runtime": [asdict(row) for row in deployment.runtime_mounts]}
    # The source can change after policy compilation; inspect the actual expansion.
    (tmp_path / "jiuwenbox" / "enclio").mkdir(parents=True)
    (tmp_path / "jiuwenbox" / "enclio" / "_init.py").write_text("raise RuntimeError('replacement')")
    with pytest.raises(PolicyValidationError, match="reserved by"):
        build_mounts(config, asdict(plan))


def test_bulk_normal_target_still_builds(deployment, deployment_snapshot, tmp_path):
    config = deployment_snapshot(deployment)
    (tmp_path / "file").write_text("visible")
    plan = compile_plan(SandboxPolicy(filesystem_policy=FilesystemPolicy(bind_root_entries=[{
        "host_root": str(tmp_path), "sandbox_path": "/bulk", "mode": "rw",
    }])), config)
    config = {**config, "runtime": [asdict(row) for row in deployment.runtime_mounts]}
    mounts = build_mounts(config, asdict(plan))
    assert (str(tmp_path / "file"), "/bulk/file") in mounts.rw_binds
    package_root = config.get("package_root")
    assert package_root is not None
    assert (str(Path(package_root) / "jiuwenbox"), "/jiuwenbox") in mounts.ro_binds


@pytest.fixture
def supervisor_channels(monkeypatch):
    import jiuwenbox.enclio._supervisor as module

    with ExitStack() as stack:
        sockets = [stack.enter_context(peer) for _ in range(4) for peer in socket.socketpair()]
        control, engine_control, registry, _, caller, _, status, init = sockets
        payload = RunPayload(
            version=PROTOCOL_VERSION,
            run_id="regression",
            startup=5.0,
            startup_deadline=time.monotonic() + 5.0,
            cleanup=1.0,
            deadline=None,
            identity=(1000, 1000),
            service_identity=(1000, 1000),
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
        )
        supervisor = Supervisor(payload, control, registry, caller.fileno(), 1, 2)
        supervisor.watched.register(status, selectors.EVENT_READ, "status")
        stack.callback(supervisor.watched.close)
        stack.callback(supervisor.stack.close)
        # Descriptor transport and cleanup are Linux-tested elsewhere. These
        # tests exercise the state boundary with real control/status sockets.
        monkeypatch.setattr(supervisor, "_register", lambda *_: None)
        monkeypatch.setattr(module, "receive_fd", lambda channel, _: channel.recv(1) and -1)
        yield supervisor, engine_control, status, init
        supervisor.resources.tracked.clear()


@pytest.mark.parametrize("notification,expected", [(b"C", "cancelled"), (b"D", "timed_out")])
def test_stop_after_ack_never_reports_not_started(supervisor_channels, tmp_path, notification, expected):
    supervisor, control, status, init = supervisor_channels
    init.sendall(b"K")
    supervisor._consume_status(status)
    assert init.recv(1) == b"A"
    marker = tmp_path / "business-side-effect"
    marker.touch()
    init.sendall(b"P")
    control.sendall(notification)
    with pytest.raises(_Stop) as stopped:
        supervisor._events(startup=True)
    assert stopped.value.status == expected
    assert marker.exists()
    assert supervisor.command_started is None


def test_cancel_before_ack_still_reports_not_started(supervisor_channels):
    supervisor, control, _, _ = supervisor_channels
    control.sendall(b"C")
    with pytest.raises(_Stop):
        supervisor._events(startup=True)
    assert supervisor.command_started is False


@pytest.mark.parametrize("packet,started", [(b"S", True), (b"Eexec", False)])
def test_exec_result_resolves_unknown_state(supervisor_channels, packet, started):
    supervisor, _, status, init = supervisor_channels
    init.sendall(b"K")
    supervisor._consume_status(status)
    assert init.recv(1) == b"A"
    init.sendall(packet)
    if packet == b"Eexec":
        with pytest.raises(_Stop):
            supervisor._consume_status(status)
    else:
        supervisor._consume_status(status)
    assert supervisor.command_started is started


def test_proxy_wait_refreshes_idle_deadline(monkeypatch):
    import jiuwenbox.enclio._proxy as proxy

    clock = [0.0]
    monkeypatch.setattr(proxy, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    flow = proxy.ProxyFlow(100)
    waits = []

    def select(readers, writers, errors, timeout):
        waits.append(timeout)
        if len(waits) == 1:
            # Upload activity occurs while the response select is blocked.
            flow.last = 20
            clock[0] = 30
            return [], [], []
        clock[0] = 31
        return readers, [], []

    monkeypatch.setattr(proxy.select, "select", select)
    assert flow.wait([7], [], 100) == ([7], [])
    assert waits == [30, 20]


@pytest.mark.parametrize("run_end,phase,activity", [(100, 100, None), (30, 100, 20), (100, 30, 20)])
def test_proxy_wait_preserves_idle_and_absolute_timeouts(monkeypatch, run_end, phase, activity):
    import jiuwenbox.enclio._proxy as proxy

    clock = [0.0]
    monkeypatch.setattr(proxy, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    flow = proxy.ProxyFlow(run_end)
    calls = []

    def select(*args):
        calls.append(args[-1])
        if activity is not None:
            flow.last = activity
        clock[0] = 30
        return [], [], []

    monkeypatch.setattr(proxy.select, "select", select)
    with pytest.raises(TimeoutError):
        flow.wait([7], [], phase)
    assert calls == [30]
