# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Additional phase boundaries and explicit unavailable-environment records."""

import asyncio
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from test_functional_boundaries import command, successful
from test_functional_lifecycle import children, ready
from quality_observation import TREE_HOLD, wait_until

from jiuwenbox.enclio import CommandRequest, LiteSandboxEngine, Mount


@pytest.mark.asyncio
async def test_raw_socket_denied_and_empty_limits_create_no_group(vm_engine, vm_policy):
    root = Path("/sys/fs/cgroup/jiuwenbox")
    baseline = set(root.glob("lite-*"))
    result = await vm_engine.run(vm_policy, command("""
import errno,socket
print('READY',flush=True)
try: socket.socket(socket.AF_INET,socket.SOCK_RAW,socket.IPPROTO_ICMP)
except PermissionError as exc: assert exc.errno==errno.EPERM
else: raise AssertionError('CAP_NET_RAW operation succeeded')
"""))
    successful(result)
    assert set(root.glob("lite-*")) == baseline


@pytest.mark.asyncio
async def test_sealed_engine_keeps_validation_and_cancellation_precedence(vm_engine, vm_policy):
    vm_engine._cleanup_failed = True
    stop = asyncio.Event()
    stop.set()
    assert (await vm_engine.run(vm_policy, CommandRequest(()), cancel=stop)).status == "cancelled"
    assert (await vm_engine.run(vm_policy, CommandRequest(()))).status == "invalid_request"
    result = await vm_engine.run(vm_policy, command("print('wrong')"))
    assert (result.status, result.error_code, result.command_started) == ("setup_error", "cleanup_required", False)
    result = await vm_engine.run(vm_policy, command("print('wrong')", timeout_seconds=1e-12))
    assert (result.status, result.command_started) == ("timed_out", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["command", "startup", "supervisor"])
async def test_deadline_during_real_namespace_startup(vm_deployment, vm_policy, tmp_path, kind):
    launcher = tmp_path / "startup-python"
    launcher.write_text("#!/bin/sh\ntouch /work/setup-ready\nsleep 30\nexec /usr/bin/python3 \"$@\"\n")
    launcher.chmod(0o555)
    deployment = replace(
        vm_deployment, sandbox_python="/startup-python", startup_seconds=0.5 if kind == "startup" else 5,
        runtime_mounts=(*vm_deployment.runtime_mounts, Mount(str(launcher), "/startup-python", "file", "ro")),
    )
    baseline = children(os.getpid())
    task = asyncio.create_task(LiteSandboxEngine(deployment).run(vm_policy, command(
        "open('/work/should-not-start','w').close()", timeout_seconds=0.5 if kind == "command" else 5,
    )))
    if kind == "supervisor":
        await ready(tmp_path / "setup-ready")
        supervisor, = children(os.getpid()) - baseline
        fd = os.pidfd_open(supervisor)
        try:
            signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            os.close(fd)
    result = await asyncio.wait_for(task, 15)
    assert (tmp_path / "setup-ready").exists(), result
    assert not (tmp_path / "should-not-start").exists()
    assert result.status == ("timed_out" if kind == "command" else "setup_error"), result
    assert result.cleanup_complete, result


@pytest.mark.asyncio
async def test_no_command_deadline_after_startup(vm_deployment, vm_policy):
    engine = LiteSandboxEngine(replace(vm_deployment, startup_seconds=1))
    result = await engine.run(vm_policy, command("import time; print('started',flush=True); time.sleep(1.4)"))
    successful(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", [False, True])
@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
@pytest.mark.parametrize("phase", ["running", "startup"])
async def test_caller_death_cleans_proxy_workers_and_optional_group(
    vm_deployment, tmp_path, resource, sig, phase, external_observer,
):
    if resource and os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1":
        pytest.skip("BLOCKED: requires writable isolated cgroup view")
    root = Path("/sys/fs/cgroup/jiuwenbox")
    previous = set(root.glob("lite-*"))
    if phase == "startup":
        launcher = tmp_path / "startup-python"
        launcher.write_text("#!/bin/sh\ntouch /work/ready\nsleep 30\nexec /usr/bin/python3 \"$@\"\n")
        launcher.chmod(0o555)
    script = """
import asyncio,sys
from jiuwenbox.enclio import CommandRequest,Deployment,Endpoint,LiteSandboxEngine,Mount,Network,SandboxPolicy
from jiuwenbox.models.policy import CgroupPolicy
workspace,resource,phase,source=sys.argv[1:]
runtime=(Mount('/usr','/usr',mode='ro'),)
if phase=='startup': runtime+=(Mount(workspace+'/startup-python','/startup-python','file','ro'),)
engine=LiteSandboxEngine(Deployment(runtime_mounts=runtime,python=sys.executable,cleanup_seconds=2,
    sandbox_python='/startup-python' if phase=='startup' else '/usr/bin/python3'))
policy=SandboxPolicy(mounts=(Mount(workspace,'/work'),),default_cwd='/work',
    network=Network('isolated',(Endpoint('dns','example.com',443),)),
    limits=CgroupPolicy(pids_max=64) if resource=='True' else CgroupPolicy())
asyncio.run(engine.run(policy,CommandRequest(('/usr/bin/python3','-c',source,'4'))))
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(tmp_path), str(resource), phase, TREE_HOLD,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    observer = external_observer(process.pid)
    try:
        await ready(tmp_path / "ready")
        if phase == "running":
            await observer.assert_topology(tmp_path, workers=4)
        else:
            await wait_until(lambda: len(observer.live_pids()) >= 4 and len(observer.namespace_ids) >= 2)
        if resource:
            assert observer.leaves, "tool cgroup was not independently observed"
        process.send_signal(sig)
        await asyncio.wait_for(process.wait(), 10)
        await observer.assert_clean()
        assert set(root.glob("lite-*")) == previous
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.parametrize("body", [b"1;ext=x\r\nx\r\n0\r\n\r\n", b"0\r\nX-Trailer: x\r\n\r\n", b"4000001\r\n"])
def test_invalid_chunked_upload_never_becomes_complete_message(body):
    from jiuwenbox.enclio._proxy import ProxyFlow, _Input, _Request, _upload

    client, ingress = socket.socketpair()
    upstream, server = socket.socketpair()
    with client, ingress, upstream, server:
        client.sendall(body)
        client.shutdown(socket.SHUT_WR)
        request = _Request(("dns", "example.com", 80), b"", 0, True)
        _upload(_Input(ingress, ProxyFlow(time.monotonic() + 1)), upstream, request)
        assert server.recv(1024) == b""


@pytest.mark.asyncio
async def test_unrelated_thread_exit_does_not_cancel_caller(vm_engine, vm_policy, tmp_path):
    import threading

    task = asyncio.create_task(vm_engine.run(vm_policy, command(
        "import time; open('/work/ready','w').close(); time.sleep(0.3); print('finished')",
    )))
    await ready(tmp_path / "ready")
    worker = threading.Thread(target=lambda: None)
    worker.start()
    await asyncio.to_thread(worker.join)
    result = await task
    successful(result)
    assert result.stdout == b"finished\n"


@pytest.mark.asyncio
async def test_network_body_does_not_consume_stdio_budget(vm_deployment, vm_policy):
    from jiuwenbox.enclio import Endpoint, Network

    if os.environ.get("JIUWENBOX_LITE_PUBLIC") != "1":
        pytest.skip("BLOCKED: public egress not enabled")
    engine = LiteSandboxEngine(replace(vm_deployment, max_output_bytes=0))
    policy = replace(vm_policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
    result = await engine.run(policy, command(
        "import urllib.request; "
        "data=urllib.request.urlopen('https://example.com/',timeout=10).read(); assert len(data)>100",
        timeout_seconds=20,
    ))
    successful(result)
    assert result.stdout == result.stderr == b""


@pytest.mark.asyncio
async def test_cancel_one_run_preserves_other_persistent_data(vm_engine, vm_policy, tmp_path):
    stop = asyncio.Event()
    task = asyncio.create_task(vm_engine.run(vm_policy, command(
        "import time; open('/work/a-ready','w').close(); time.sleep(60)",
    ), cancel=stop))
    await ready(tmp_path / "a-ready")
    other = await vm_engine.run(vm_policy, command("open('/work/b-result','w').write('keep')"))
    successful(other)
    stop.set()
    result = await asyncio.wait_for(task, 15)
    assert result.status == "cancelled" and result.cleanup_complete, result
    assert (tmp_path / "b-result").read_text() == "keep"


@pytest.mark.asyncio
async def test_lost_proxy_worker_does_not_kill_proxy(vm_engine, vm_policy, tmp_path):
    from jiuwenbox.enclio import Endpoint, Network

    policy = replace(vm_policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
    baseline = children(os.getpid())
    task = asyncio.create_task(vm_engine.run(policy, command("""
import pathlib,socket,time
first=socket.create_connection(('127.0.0.1',18080))
first.sendall(b'G')
pathlib.Path('/work/worker-ready').touch()
while not pathlib.Path('/work/release').exists(): time.sleep(0.01)
assert first.recv(1)==b''
second=socket.create_connection(('127.0.0.1',18080))
second.sendall(b'CONNECT example.com:444 HTTP/1.1\\r\\nHost: example.com:444\\r\\n\\r\\n')
assert second.recv(1024).startswith(b'HTTP/1.1 403')
""", timeout_seconds=10)))
    try:
        await ready(tmp_path / "worker-ready")
        supervisor, = children(os.getpid()) - baseline
        # The supervisor always forks proxy before creating bwrap.
        ordered = Path(f"/proc/{supervisor}/task/{supervisor}/children").read_text().split()
        proxy = int(ordered[0])
        async with asyncio.timeout(3):
            while not children(proxy):
                await asyncio.sleep(0.01)
        worker = next(iter(children(proxy)))
        fd = os.pidfd_open(worker)
        try:
            signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            os.close(fd)
        (tmp_path / "release").touch()
        successful(await asyncio.wait_for(task, 15))
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("fixture_name", ["setuid-python", "filecap-python"])
async def test_privileged_executable_cannot_raise_target_permissions(vm_engine, vm_policy, fixture_name):
    directory = os.environ.get("JIUWENBOX_LITE_PRIVILEGE_FIXTURES")
    if directory is None:
        pytest.skip("BLOCKED: root-owned privilege fixtures require the dedicated resource view")
    source = Path(directory) / fixture_name
    assert source.stat().st_uid == 0, "privilege fixture must be root-owned"
    if fixture_name == "setuid-python":
        assert source.stat().st_mode & 0o4000, "setuid fixture lost its privileged mode"
    else:
        assert "security.capability" in os.listxattr(source), "filecap fixture lost its capability xattr"
    policy = replace(vm_policy, mounts=(*vm_policy.mounts, Mount(str(source), "/privileged-python", "file", "ro")))
    result = await vm_engine.run(policy, CommandRequest(("/privileged-python", "-I", "-c", """
import os,sys
s=dict(row.split(':',1) for row in open('/proc/self/status') if ':' in row)
assert os.getuid()==os.geteuid()==int(sys.argv[1])
assert os.getgid()==os.getegid()==int(sys.argv[2])
assert all(int(s[k],16)==0 for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb'))
assert int(s['NoNewPrivs'])==1
print('privilege suppressed')
""", str(os.getuid()), str(os.getgid()))))
    if result.status == "setup_error" and result.error_stage == "exec" and result.command_started is False:
        pytest.skip(f"BLOCKED: privileged executable was denied before the post-exec probe: {result}")
    successful(result)
    assert result.stdout == b"privilege suppressed\n", result


@pytest.mark.asyncio
async def test_outer_root_without_capabilities_cannot_establish_mapping(vm_engine, vm_policy):
    if os.environ.get("JIUWENBOX_LITE_EXPECT_MAPPING_DENIED") != "1":
        pytest.skip("BLOCKED: requires a dedicated UID 0 caller with an empty outer capability bounding set")
    status = dict(row.split(":", 1) for row in Path("/proc/self/status").read_text().splitlines() if ":" in row)
    assert os.getuid() == 0 and int(status["CapBnd"], 16) == 0
    result = await vm_engine.run(vm_policy, command("print('should not start')"))
    assert (result.status, result.command_started, result.cleanup_complete) == ("setup_error", False, True), result


@pytest.mark.asyncio
@pytest.mark.parametrize("handled", [False, True])
async def test_capacity_limited_storage_reports_actual_business_result(vm_engine, vm_policy, handled):
    directory = os.environ.get("JIUWENBOX_LITE_ENOSPC_PATH")
    if directory is None:
        pytest.skip("BLOCKED: requires the dedicated small tmpfs fixture")
    policy = replace(vm_policy, mounts=(*vm_policy.mounts, Mount(directory, "/limited")))
    try:
        result = await vm_engine.run(policy, command("""
import errno,os,sys
print('READY',flush=True)
try:
    with open('/limited/large','wb',buffering=0) as out:
        while True: out.write(b'x'*65536)
except OSError as exc:
    assert exc.errno==errno.ENOSPC,exc
    print('ENOSPC',flush=True)
    if sys.argv[1]=='False': raise
""", str(handled)))
        assert result.status == "exited" and result.cleanup_complete, result
        assert (result.exit_code == 0) == handled, result
        assert b"ENOSPC" in result.stdout and result.limit_reason is None, result
    finally:
        (Path(directory) / "large").unlink(missing_ok=True)
