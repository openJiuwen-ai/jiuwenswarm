# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the engine directly with the current service identity on Linux."""

import asyncio
import os
import signal
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import (
    CommandRequest, Deployment, Endpoint, LiteSandboxEngine, Mount, Network, SandboxPolicy,
)
from jiuwenbox.models.policy import CgroupPolicy, SyscallPolicy

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.environ.get("JIUWENBOX_LITE_E2E") != "1", reason="requires Linux deployment"),
]


@pytest.fixture
def workspace(tmp_path):
    return tmp_path.resolve()


@pytest.fixture
def deployment(workspace):
    paths = [Mount("/usr", "/usr", mode="ro")]
    if Path("/etc/ssl/certs").is_dir():
        paths.append(Mount("/etc/ssl/certs", "/etc/ssl/certs", mode="ro"))
    return Deployment(
        (str(workspace),), tuple(paths), python=sys.executable,
        bwrap=os.environ.get("JIUWENBOX_LITE_BWRAP", "/usr/bin/bwrap"),
    )


@pytest.fixture
def engine(deployment):
    return LiteSandboxEngine(deployment)


@pytest.fixture
def policy(workspace):
    return SandboxPolicy((Mount(str(workspace), "/workspace"),), "/workspace")


def shell(script, **options):
    return CommandRequest(("/bin/sh", "-c", script), **options)


def python(script, *argv, **options):
    return CommandRequest(("/usr/bin/python3", "-c", script, *argv), **options)


async def test_direct_bytes_exit_and_signal(engine, policy):
    data = b"\xff\x00" * 150_000
    result = await engine.run(policy, shell("cat; printf '\\377' >&2; exit 137", stdin=data))
    assert (result.status, result.exit_code, result.term_signal) == ("exited", 137, None), result
    assert (result.stdout, result.stderr, result.command_started, result.cleanup_complete) == (
        data, b"\xff", True, True,
    )
    result = await engine.run(policy, shell("kill -TERM $$"))
    assert (result.status, result.term_signal) == ("signalled", signal.SIGTERM), result
    result = await engine.run(policy, CommandRequest(("/does-not-exist",)))
    assert (result.status, result.error_stage, result.command_started) == ("setup_error", "exec", False), result


async def test_validation_and_pre_cancel(engine, policy, workspace):
    stop = asyncio.Event()
    stop.set()
    command = shell("touch marker")
    results = [
        await engine.run(policy, command, cancel=stop),
        await engine.run(policy, replace(command, env={"HtTp_PrOxY": "bad"})),
        await engine.run(policy, replace(command, cwd="relative")),
        await engine.run(replace(policy, network=Network("host")), command),
        await engine.run(replace(policy, mounts=(Mount(str(workspace), "/jiuwenbox/x"),)), command),
        await engine.run(replace(policy, network=Network("isolated", (Endpoint("ip", "127.0.0.1", 80),))), command),
    ]
    assert [result.status for result in results] == [
        "cancelled", "invalid_request", "invalid_request", "invalid_policy", "invalid_policy", "invalid_policy",
    ]
    assert all(result.command_started is False and result.cleanup_complete for result in results)
    assert not (workspace / "marker").exists()


async def test_workspace_private_tmp_and_readonly_overlays(engine, policy, workspace):
    (workspace / "rules").mkdir()
    (workspace / "rules" / "rule").write_text("rule")
    (workspace / "settings").write_text("settings")
    policy = replace(policy, mounts=(*policy.mounts,
        Mount(str(workspace / "rules"), "/workspace/rules", mode="ro"),
        Mount(str(workspace / "settings"), "/workspace/settings", "file", "ro"),
    ))
    result = await engine.run(policy, shell(
        "set -e; test \"$(cat rules/rule)\" = rule; test \"$(cat settings)\" = settings; "
        "! touch rules/new; ! touch settings; echo persisted > output; touch /tmp/marker /dev/shm/marker",
    ))
    assert result.status == "exited" and result.exit_code == 0, result
    assert (workspace / "output").read_text() == "persisted\n"
    assert not (workspace / "rules" / "new").exists()
    result = await engine.run(policy, shell("test ! -e /tmp/marker && test ! -e /dev/shm/marker && cat output"))
    assert (result.status, result.exit_code, result.stdout) == ("exited", 0, b"persisted\n"), result
    assert result.cleanup_complete


async def test_symlinks_aliases_and_cwd_follow_process_runtime(engine, policy, workspace):
    (workspace / "rules").mkdir()
    (workspace / "rules" / "rule").write_text("original")
    (workspace / "symlink").symlink_to("rules")
    policy = replace(policy, mounts=(*policy.mounts,
        Mount(str(workspace), "/alias"),
        Mount(str(workspace / "symlink"), "/workspace/rules", mode="ro"),
    ))
    result = await engine.run(policy, python(
        "import errno,pathlib; ro=pathlib.Path('/workspace/rules/rule'); "
        "assert ro.read_text()=='original'\n"
        "try: ro.write_text('forbidden')\n"
        "except OSError as exc: assert exc.errno==errno.EROFS,exc\n"
        "else: raise AssertionError('read-only mount permitted write')\n"
        "assert ro.read_text()=='original'\n"
        "pathlib.Path('/alias/rules/rule').write_text('changed\\n')",
        cwd="/workspace/symlink",
    ))
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result
    assert (workspace / "rules" / "rule").read_text() == "changed\n"


async def test_caps_fds_trusted_environment_and_compat(engine, policy, workspace, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(workspace))
    monkeypatch.setenv("LD_PRELOAD", "/bad-host-preload.so")
    (workspace / "sitecustomize.py").write_text('raise RuntimeError("trusted interpreter loaded workspace")')
    effective = SyscallPolicy.model_validate({
        "arm64": {"blocked": ["getppid", "unshare"]},
        "x86_64": {"blocked": ["getppid", "unshare"]},
    })
    result = await engine.run(replace(policy, syscall=effective), python("""
import ctypes, errno, os, platform
s = dict(line.split(':',1) for line in open('/proc/self/status') if ':' in line)
assert all(int(s[x], 16) == 0 for x in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb'))
assert int(s['NoNewPrivs']) == 1
assert not any(os.isatty(fd) for fd in range(3))
assert set(os.listdir('/proc/self/fd')) == {'0','1','2','3'}
assert 'LD_PRELOAD' not in os.environ and os.environ['PYTHONPATH'] == '/explicit'
libc = ctypes.CDLL(None, use_errno=True)
getppid_nr = 173 if platform.machine() == 'aarch64' else 110
assert libc.syscall(getppid_nr) == -1 and ctypes.get_errno() == errno.EPERM
assert libc.unshare(0x10000000) == -1 and ctypes.get_errno() == errno.EPERM
print('target verified')
""", env={"PYTHONPATH": "/explicit"}))
    assert (result.exit_code, result.stdout, result.stderr) == (0, b"target verified\n", b""), result


async def test_bubblewrap_device_view_and_namespace_init(engine, policy):
    result = await engine.run(policy, python("""
import os, stat
assert os.getppid() == 1
assert os.readlink('/dev/fd') == '/proc/self/fd'
assert os.readlink('/dev/stdin') == '/proc/self/fd/0'
for name in ('null', 'zero', 'full', 'random', 'urandom', 'tty', 'ptmx'):
    assert stat.S_ISCHR(os.stat('/dev/' + name).st_mode), name
master, slave = os.openpty()
os.write(slave, b'pty-ok')
assert os.read(master, 6) == b'pty-ok'
os.close(master)
os.close(slave)
print('native devices verified')
"""))
    assert (result.status, result.exit_code, result.stdout, result.cleanup_complete) == (
        "exited", 0, b"native devices verified\n", True,
    ), result


@pytest.mark.skipif(os.getuid() != 0, reason="requires a UID 0 caller")
async def test_uid_zero_target_has_no_capabilities(engine, policy):
    result = await engine.run(policy, python("""
import os
assert os.getuid() == os.geteuid() == 0
status = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
assert all(int(status[key], 16) == 0 for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'))
assert int(status['NoNewPrivs']) == 1
print('uid-zero-unprivileged')
"""))
    assert (result.status, result.exit_code, result.stdout, result.cleanup_complete) == (
        "exited", 0, b"uid-zero-unprivileged\n", True,
    ), result


@pytest.mark.parametrize("field", ["service_uid", "service_gid"])
async def test_configured_identity_must_match_service(deployment, policy, workspace, field):
    current = os.getuid() if field == "service_uid" else os.getgid()
    engine = LiteSandboxEngine(replace(deployment, **{field: current + 1}))
    result = await engine.run(policy, shell("touch identity-mismatch-started"))
    assert (result.status, result.error_stage, result.error_code, result.command_started, result.cleanup_complete) == (
        "setup_error", "identity", "service_identity_mismatch", False, True,
    ), result
    assert not (workspace / "identity-mismatch-started").exists()


async def test_bwrap_rejects_exec_denied_policy(engine, policy):
    blocked = ["execve", "write", "exit", "exit_group"]
    syscall = SyscallPolicy.model_validate({"arm64": {"blocked": blocked}, "x86_64": {"blocked": blocked}})
    result = await engine.run(replace(policy, syscall=syscall), shell("exit 0", timeout_seconds=1))
    assert (result.status, result.error_stage, result.command_started, result.cleanup_complete) == (
        "setup_error", "bwrap", False, True,
    ), result


async def wait_for_path(path):
    async with asyncio.timeout(8):
        while not path.exists():
            await asyncio.sleep(0.01)


async def test_cancel_deadline_backpressure_and_queued_run(deployment, policy, workspace):
    engine = LiteSandboxEngine(replace(deployment, max_concurrent=1))
    stop = asyncio.Event()
    run = asyncio.create_task(engine.run(policy, shell("touch ready; sleep 60", stdin=bytes(3_000_000)), cancel=stop))
    await wait_for_path(workspace / "ready")
    queued = await engine.run(policy, shell("touch queued", timeout_seconds=0.05))
    assert queued.status == "timed_out" and queued.command_started is False, queued
    assert not (workspace / "queued").exists()
    stop.set()
    result = await asyncio.wait_for(run, 8)
    assert (result.status, result.command_started, result.cleanup_complete) == ("cancelled", True, True), result
    result = await engine.run(policy, shell("printf partial; sleep 30", timeout_seconds=1.0))
    assert (result.status, result.stdout, result.cleanup_complete) == ("timed_out", b"partial", True), result
    task = asyncio.create_task(engine.run(policy, shell("touch task-ready; sleep 60")))
    await wait_for_path(workspace / "task-ready")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 8)


async def test_task_cancel_reports_unconfirmed_cleanup_and_blocks_reuse(engine, policy, workspace, monkeypatch):
    from jiuwenbox.enclio._resources import RunResources

    cleanup = RunResources.cleanup
    observations = []

    def unconfirmed_cleanup(resources, seconds):
        # Reap real processes, then inject a failure to confirm the result path.
        observations.append(cleanup(resources, seconds))
        return False

    monkeypatch.setattr(RunResources, "cleanup", unconfirmed_cleanup)
    task = asyncio.create_task(engine.run(policy, shell("printf partial; touch cancel-ready; sleep 60")))
    await wait_for_path(workspace / "cancel-ready")
    task.cancel()
    result = await asyncio.wait_for(task, 8)
    assert (result.status, result.initial_status, result.cleanup_complete, result.stdout) == (
        "cleanup_error", "cancelled", False, b"partial",
    ), result
    assert (result.error_stage, result.error_code) == ("cleanup", "cleanup_unconfirmed"), result
    assert observations == [True]
    later = await engine.run(policy, shell("touch should-not-start"))
    assert (later.status, later.error_stage, later.error_code, later.command_started) == (
        "setup_error", "engine", "cleanup_required", False,
    ), later
    assert not (workspace / "should-not-start").exists()


async def test_both_output_streams_are_bounded(deployment, policy):
    engine = LiteSandboxEngine(replace(deployment, max_output_bytes=170_000))
    result = await engine.run(policy, python("""
import os
while True:
    os.write(1, b'a'*65536)
    os.write(2, b'b'*65536)
""", timeout_seconds=5))
    assert (result.status, result.limit_reason, result.cleanup_complete) == ("resource_limit", "output", True), result
    assert len(result.stdout) + len(result.stderr) == 170_000
    assert result.stdout and result.stderr


async def test_none_host_and_concurrent_isolated_networks(deployment, policy):
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        command = python("import socket, sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2)", str(port))
        engine = LiteSandboxEngine(replace(deployment, allow_host_network=True))
        assert (await engine.run(replace(policy, network=Network("host")), command)).exit_code == 0
        assert (await engine.run(policy, command)).exit_code != 0
        isolated = replace(policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
        probe = python(r"""
import os,socket,sys
assert os.environ['http_proxy'] == 'http://127.0.0.1:18080'
s = socket.create_connection(('127.0.0.1', 18080), 2)
s.sendall(b'CONNECT example.com:444 HTTP/1.1\r\nHost: example.com:444\r\n\r\n')
assert s.recv(1024).startswith(b'HTTP/1.1 403')
assert socket.socket().connect_ex(('127.0.0.1', int(sys.argv[1]))) != 0
""", str(port))
        results = await asyncio.gather(*(engine.run(isolated, probe) for _ in range(4)))
        assert all(result.status == "exited" and result.exit_code == 0 and result.cleanup_complete
                   for result in results), results


@pytest.mark.skipif(os.environ.get("JIUWENBOX_LITE_PUBLIC") != "1", reason="requires public egress")
async def test_public_http_connect_socks_and_disabled_direct_access(engine, policy):
    isolated = replace(policy, network=Network("isolated", (
        Endpoint("dns", "example.com", 80), Endpoint("dns", "example.com", 443),
    )))
    result = await engine.run(isolated, shell("""
set -eu
curl -fsS --max-time 8 --proxy http://127.0.0.1:18080 http://example.com/ | grep -qi example
curl -fsS --max-time 8 --proxy http://127.0.0.1:18080 https://example.com/ | grep -qi example
curl -fsS --max-time 8 --proxy socks5h://127.0.0.1:18080 https://example.com/ | grep -qi example
! curl -fsS --max-time 2 --noproxy '*' --resolve example.com:443:104.18.26.120 https://example.com/
""", timeout_seconds=32))
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result


def children(pid):
    try:
        return [int(value) for value in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except FileNotFoundError:
        return []


def live_matching_marker(marker):
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if marker.encode() in cmdline.read_bytes().split(b"\0"):
                return True
        except OSError:
            continue
    return False


@pytest.mark.parametrize("fault", ["none", "supervisor", "supervisor_group", "proxy"])
async def test_detached_tree_cleanup_and_role_failure(engine, policy, workspace, fault):
    if fault == "proxy":
        policy = replace(policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
    marker = "enclio-fault-" + workspace.name
    initial = set(children(os.getpid()))
    command = python("""
import os,sys,time
r,w = os.pipe()
if os.fork() == 0:
    os.close(r)
    os.setsid()
    if os.fork() != 0: os._exit(0)
    os.write(w, b'x')
    time.sleep(60)
    os._exit(0)
os.close(w)
assert os.read(r,1) == b'x'
open('ready', 'w').close()
if sys.argv[-1] != 'none': time.sleep(60)
""", marker, fault)
    task = asyncio.create_task(engine.run(policy, command))
    await wait_for_path(workspace / "ready")
    async with asyncio.timeout(10):
        if fault != "none":
            assert live_matching_marker(marker)
            supervisor, = set(children(os.getpid())) - initial
            roles = children(supervisor)
            assert len(roles) == (2 if fault == "proxy" else 1)
            if fault == "supervisor_group":
                os.killpg(supervisor, signal.SIGKILL)
            else:
                victim = supervisor if fault == "supervisor" else roles[0]
                os.kill(victim, signal.SIGKILL)
        result = await task
    assert result.cleanup_complete, result
    assert result.status == ("exited" if fault == "none" else "setup_error"), result
    assert set(children(os.getpid())) == initial
    assert not live_matching_marker(marker)


@pytest.mark.skipif(
    os.access("/sys/fs/cgroup/cgroup.subtree_control", os.W_OK),
    reason="requires a resource-control root without write permission",
)
async def test_unwritable_resource_controls_fail_before_start(engine, policy, workspace):
    policy = replace(policy, limits=CgroupPolicy(pids_max=8))
    result = await engine.run(policy, shell("touch forbidden-resource-start"))
    assert (
        result.status, result.error_stage, result.error_code,
        result.command_started, result.cleanup_complete,
    ) == ("setup_error", "cgroup", "resource_setup_failed", False, True), result
    assert not (workspace / "forbidden-resource-start").exists()


@pytest.mark.skipif(
    os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1", reason="requires writable v2 resource controls",
)
async def test_resource_limits_cleanup_and_oom(deployment, policy, workspace):
    parent = Path("/sys/fs/cgroup/jiuwenbox")
    engine = LiteSandboxEngine(deployment)
    baseline = set(parent.glob("lite-*"))
    policy = replace(policy, limits=CgroupPolicy(memory_max="64MiB", cpu_max=(50000, 100000), pids_max=24))
    task = asyncio.create_task(engine.run(policy, shell("touch ready; sleep 1")))
    await wait_for_path(workspace / "ready")
    leaf, = [path for path in set(parent.glob("lite-*")) - baseline if path.is_dir()]
    assert {"memory", "cpu", "pids"} <= set((parent / "cgroup.subtree_control").read_text().split())
    assert (leaf / "memory.max").read_text().strip() == str(64 * 1024**2)
    assert (leaf / "cpu.max").read_text().strip() == "50000 100000"
    assert (leaf / "pids.max").read_text().strip() == "24"
    result = await task
    assert result.status == "exited" and result.cleanup_complete, result
    assert not leaf.exists()
    result = await engine.run(policy, python("x = bytearray(200 * 1024**2)"))
    assert (result.status, result.limit_reason, result.cleanup_complete) == ("resource_limit", "memory", True), result
    assert {path for path in set(parent.glob("lite-*")) - baseline if path.is_dir()} == set()


@pytest.mark.skipif(
    os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1", reason="requires writable v2 resource controls",
)
async def test_proxy_and_workers_stay_outside_tool_cgroup(deployment, policy, workspace):
    parent = Path("/sys/fs/cgroup/jiuwenbox")
    engine = LiteSandboxEngine(deployment)
    policy = replace(
        policy,
        network=Network("isolated", (Endpoint("dns", "example.com", 443),)),
        limits=CgroupPolicy(memory_max="128MiB", cpu_max=(50000, 100000), pids_max=12),
    )
    initial_children = set(children(os.getpid()))
    initial_groups = {path for path in parent.glob("lite-*") if path.is_dir()}
    task = asyncio.create_task(engine.run(policy, python("""
import socket, time
from pathlib import Path
clients = [socket.create_connection(('127.0.0.1', 18080), 2) for _ in range(16)]
for client in clients:
    client.sendall(b'G')
Path('ready').touch()
while not Path('release').exists():
    time.sleep(0.01)
for client in clients:
    client.close()
""", timeout_seconds=15)))
    try:
        await wait_for_path(workspace / "ready")
        leaf, = {path for path in parent.glob("lite-*") if path.is_dir()} - initial_groups
        supervisor, = set(children(os.getpid())) - initial_children
        roles = set(children(supervisor))
        assert len(roles) == 2
        members = {int(pid) for pid in (leaf / "cgroup.procs").read_text().split()}
        bwrap, = roles & members
        proxy, = roles - members
        assert supervisor not in members
        assert children(bwrap) and set(children(bwrap)) <= members
        async with asyncio.timeout(5):
            while len(children(proxy)) < 16:
                await asyncio.sleep(0.01)
        workers = set(children(proxy))
        assert len(workers) == 16  # Exceeds the tool group's pids.max=12.
        members = {int(pid) for pid in (leaf / "cgroup.procs").read_text().split()}
        assert not ({proxy} | workers) & members
        service_group = Path(f"/proc/{supervisor}/cgroup").read_text()
        for pid in {proxy} | workers:
            assert Path(f"/proc/{pid}/cgroup").read_text() == service_group
    finally:
        (workspace / "release").touch()
        result = await asyncio.wait_for(task, 8)
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result
    assert not leaf.exists()
    assert set(children(os.getpid())) == initial_children


async def test_missing_mount_source_is_skipped(engine, policy, workspace):
    policy = replace(policy, mounts=(*policy.mounts, Mount(str(workspace / "missing"), "/missing")))
    result = await engine.run(policy, shell("test ! -e /missing; touch marker"))
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result
    assert (workspace / "marker").exists()


async def test_cancellation_during_launch(deployment, policy, workspace):
    launcher = workspace.parent / (workspace.name + "-launcher")
    marker = workspace / "trusted-stage"
    launcher.write_text(f"#!/bin/sh\ntouch {marker}\nexec /bin/sleep 60\n")
    launcher.chmod(0o700)
    engine = LiteSandboxEngine(replace(deployment, bwrap=str(launcher)))
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run(policy, shell("touch target-stage"), cancel=stop))
    await wait_for_path(marker)
    stop.set()
    result = await asyncio.wait_for(task, 8)
    assert (result.status, result.command_started, result.cleanup_complete) == ("cancelled", False, True), result
    assert not (workspace / "target-stage").exists()


async def test_slow_clients_fill_only_the_bounded_worker_pool(engine, policy):
    policy = replace(policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
    result = await engine.run(policy, python(r"""
import socket, time
address = ('127.0.0.1', 18080)
clients = [socket.create_connection(address, 1) for _ in range(32)]
for client in clients:
    client.sendall(b'G')
# Let the listener accept each partial header before probing the queue.
time.sleep(0.25)
with socket.create_connection(address, 1) as probe:
    probe.sendall(b'CONNECT example.com:444 HTTP/1.1\r\nHost: example.com:444\r\n\r\n')
    probe.settimeout(0.25)
    try:
        probe.recv(1024)
    except TimeoutError:
        pass
    else:
        raise AssertionError('connection exceeded the active worker budget')
    clients.pop().close()
    probe.settimeout(2)
    assert probe.recv(1024).startswith(b'HTTP/1.1 403')
for client in clients:
    client.close()
""", timeout_seconds=6))
    assert (result.status, result.exit_code, result.cleanup_complete) == ("exited", 0, True), result


async def test_caller_process_death_reclaims_target(workspace):
    marker = "enclio-dead-caller-" + workspace.name
    caller = await asyncio.create_subprocess_exec(sys.executable, "-c", """
import asyncio, sys
from jiuwenbox.enclio import CommandRequest, Deployment, LiteSandboxEngine, Mount, SandboxPolicy
workspace, marker = sys.argv[1:]
engine = LiteSandboxEngine(Deployment((workspace,), (Mount('/usr','/usr',mode='ro'),), python=sys.executable))
policy = SandboxPolicy((Mount(workspace, '/work'),), '/work')
target = 'import time; open("ready", "w").close(); time.sleep(60)'
asyncio.run(engine.run(policy, CommandRequest(('/usr/bin/python3', '-c', target, marker))))
""", str(workspace), marker)
    try:
        await wait_for_path(workspace / "ready")
        assert live_matching_marker(marker)
    finally:
        if caller.returncode is None:
            caller.kill()
        await caller.wait()
    async with asyncio.timeout(5):
        while live_matching_marker(marker):
            await asyncio.sleep(0.02)


@pytest.mark.skipif(
    os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1", reason="requires writable v2 resource controls",
)
@pytest.mark.parametrize("group_kill", [False, True])
async def test_caller_cleans_cgroup_after_supervisor_death(deployment, policy, workspace, group_kill):
    parent = Path("/sys/fs/cgroup/jiuwenbox")
    initial_groups = {path for path in parent.glob("lite-*") if path.is_dir()}
    initial_children = set(children(os.getpid()))
    engine = LiteSandboxEngine(deployment)
    policy = replace(policy, limits=CgroupPolicy(memory_max="128MiB", pids_max=32))
    task = asyncio.create_task(engine.run(policy, shell("touch ready; sleep 60")))
    await wait_for_path(workspace / "ready")
    leaf, = {path for path in parent.glob("lite-*") if path.is_dir()} - initial_groups
    assert (leaf / "cgroup.procs").read_text().strip()
    supervisor, = set(children(os.getpid())) - initial_children
    if group_kill:
        os.killpg(supervisor, signal.SIGKILL)
    else:
        os.kill(supervisor, signal.SIGKILL)
    result = await asyncio.wait_for(task, 8)
    assert (result.status, result.cleanup_complete) == ("setup_error", True), result
    assert not leaf.exists()
