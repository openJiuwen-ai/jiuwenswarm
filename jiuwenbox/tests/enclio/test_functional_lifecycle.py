# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Observe process death, admission, persistent data and cgroup boundaries."""

import asyncio
import json
import os
import signal
from dataclasses import replace
from pathlib import Path

import pytest

from test_functional_boundaries import command, successful
from quality_observation import TREE_HOLD, counters, wait_until

from jiuwenbox.enclio import CommandRequest, Endpoint, LiteSandboxEngine, Mount, Network


pytestmark = pytest.mark.asyncio


def children(pid):
    path = Path(f"/proc/{pid}/task/{pid}/children")
    return set(map(int, path.read_text().split())) if path.exists() else set()


async def ready(path):
    async with asyncio.timeout(10):
        while not path.exists():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("victim,sig", [
    ("supervisor", signal.SIGTERM), ("supervisor", signal.SIGKILL), ("bwrap", signal.SIGKILL),
])
async def test_component_signal_reclaims_target(vm_engine, vm_policy, tmp_path, victim, sig):
    baseline = children(os.getpid())
    task = asyncio.create_task(vm_engine.run(vm_policy, command(
        "import time; print('partial',flush=True); open('/work/ready','w').close(); time.sleep(60)",
    )))
    await ready(tmp_path / "ready")
    supervisor, = children(os.getpid()) - baseline
    process = supervisor if victim == "supervisor" else next(iter(children(supervisor)))
    fd = os.pidfd_open(process)
    try:
        signal.pidfd_send_signal(fd, sig)
        result = await asyncio.wait_for(task, 15)
    finally:
        os.close(fd)
    assert result.status == "setup_error" and result.cleanup_complete, result
    assert result.stdout == b"partial\n", result
    assert children(os.getpid()) == baseline


async def test_timeout_reclaims_backpressured_stdin_and_descendants(vm_engine, vm_policy, tmp_path, external_observer):
    observer = external_observer()
    task = asyncio.create_task(vm_engine.run(vm_policy, command(
        TREE_HOLD, "0", stdin=b"x" * 2_000_000, timeout_seconds=3,
    )))
    await ready(tmp_path / "ready")
    await observer.assert_topology(tmp_path)
    result = await asyncio.wait_for(task, 15)
    assert (result.status, result.command_started, result.cleanup_complete) == ("timed_out", True, True), result
    assert result.stdout == b"READY\n", result
    await observer.assert_clean()


async def test_queue_expiration_does_not_steal_slot(vm_deployment, vm_policy, tmp_path):
    engine = LiteSandboxEngine(replace(vm_deployment, max_concurrent=1))
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run(vm_policy, command(
        "import time; open('/work/ready','w').close(); time.sleep(60)",
    ), cancel=stop))
    await ready(tmp_path / "ready")
    try:
        result = await engine.run(vm_policy, command("open('/work/wrong','w').close()", timeout_seconds=0.03))
        assert (result.status, result.command_started) == ("timed_out", False), result
        assert not (tmp_path / "wrong").exists()
    finally:
        stop.set()
        await asyncio.wait_for(task, 15)
    successful(await engine.run(vm_policy, command("print('slot restored')")))


async def test_repeated_execution_returns_to_fd_and_process_baseline(vm_engine, vm_policy):
    baseline_children = children(os.getpid())
    baseline_fds = len(os.listdir("/proc/self/fd"))
    ids = set()
    for index in range(12):
        result = await vm_engine.run(vm_policy, command("import sys; print(sys.argv[1])", str(index)))
        successful(result)
        assert result.stdout == f"{index}\n".encode()
        assert result.run_id not in ids
        ids.add(result.run_id)
        assert children(os.getpid()) == baseline_children
    assert len(os.listdir("/proc/self/fd")) <= baseline_fds


async def test_cpu_quota_throttles_without_forcing_business_failure(
    vm_engine, resource_policy, tmp_path, external_observer,
):
    from jiuwenbox.models.policy import CgroupPolicy

    for limited in (False, True):
        work = tmp_path / str(limited)
        work.mkdir()
        policy = replace(resource_policy, mounts=(Mount(str(work), "/work"),), limits=CgroupPolicy(
            cpu_max=(25000, 100000) if limited else None, pids_max=64,
        ))
        observer = external_observer()
        task = asyncio.create_task(vm_engine.run(policy, command("""
import pathlib,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'go').exists(): time.sleep(0.01)
start=time.monotonic()
while time.monotonic()-start<1.2: pass
(p/'done').touch()
while not (p/'release').exists(): time.sleep(0.01)
""", timeout_seconds=15)))
        await ready(work / "ready")
        await wait_until(lambda observer=observer: bool(observer.leaves))
        leaf, = observer.leaves
        quota = (leaf / "cpu.max").read_text().strip()
        assert quota == ("25000 100000" if limited else "max 100000"), quota
        before = counters(leaf / "cpu.stat")
        (work / "go").touch()
        await ready(work / "done")
        after = counters(leaf / "cpu.stat")
        observer.record("cpu", {"limited": limited, "quota": quota, "before": before, "after": after})
        assert after["usage_usec"] > before["usage_usec"]
        assert (after["nr_throttled"] > before["nr_throttled"]) == limited
        if limited:
            assert after["throttled_usec"] > before["throttled_usec"]
        (work / "release").touch()
        successful(await asyncio.wait_for(task, 15))
        await observer.assert_clean()
        observer.close()


async def test_process_limit_is_observable_even_when_tool_handles_it(
    vm_engine, resource_policy, tmp_path, external_observer,
):
    from jiuwenbox.models.policy import CgroupPolicy

    for maximum in (96, 16):
        work = tmp_path / str(maximum)
        work.mkdir()
        policy = replace(resource_policy, mounts=(Mount(str(work), "/work"),), limits=CgroupPolicy(pids_max=maximum))
        observer = external_observer()
        task = asyncio.create_task(vm_engine.run(policy, command("""
import errno,json,os,pathlib,signal,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'go').exists(): time.sleep(0.01)
pids=[]
limited=False
try:
    for i in range(24):
        try: pid=os.fork()
        except OSError as exc:
            assert exc.errno==errno.EAGAIN
            limited=True
            break
        if pid==0:
            time.sleep(30)
            os._exit(0)
        pids.append(pid)
    (p/'done').write_text(json.dumps([limited,len(pids)]))
    while not (p/'release').exists(): time.sleep(0.01)
finally:
    for pid in pids: os.kill(pid,signal.SIGKILL)
    for pid in pids: os.waitpid(pid,0)
""", timeout_seconds=15)))
        await ready(work / "ready")
        await wait_until(lambda observer=observer: bool(observer.leaves))
        leaf, = observer.leaves
        assert int((leaf / "pids.max").read_text()) == maximum
        before = counters(leaf / "pids.events")
        (work / "go").touch()
        await ready(work / "done")
        hit, count = json.loads((work / "done").read_text())
        after = counters(leaf / "pids.events")
        members = list(map(int, (leaf / "cgroup.procs").read_text().split()))
        await wait_until(lambda members=members, observer=observer: set(members) <= observer.live_pids())
        observer.record("pids", {
            "limit": maximum, "before": before, "after": after, "members": members, "created": count,
        })
        assert hit == (maximum == 16)
        assert (after["max"] > before["max"]) == hit
        assert len(members) <= maximum and len(members) >= count + 2
        if not hit:
            assert count == 24
        (work / "release").touch()
        successful(await asyncio.wait_for(task, 15))
        await observer.assert_clean()
        observer.close()


async def test_child_memory_is_aggregated(vm_engine, resource_policy, tmp_path, external_observer):
    from jiuwenbox.models.policy import CgroupPolicy

    other = tmp_path / "other"
    other.mkdir()
    b_policy = replace(resource_policy, mounts=(Mount(str(other), "/work"),))
    observer = external_observer()
    b_task = asyncio.create_task(vm_engine.run(b_policy, command("""
import pathlib,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'release').exists():
    (p/'heartbeat').write_text(str(time.monotonic()))
    time.sleep(0.02)
print('B survived')
""", timeout_seconds=30)))
    await ready(other / "ready")
    for memory in (256, 80):
        work = tmp_path / str(memory)
        work.mkdir()
        policy = replace(
            resource_policy, mounts=(Mount(str(work), "/work"),),
            limits=CgroupPolicy(memory_max=f"{memory}MiB", pids_max=32),
        )
        task = asyncio.create_task(vm_engine.run(policy, command("""
import json,os,pathlib,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'go').exists(): time.sleep(0.01)
for i in range(2):
    if os.fork()==0:
        open('/proc/self/oom_score_adj','w').write('1000')
        x=bytearray(55*1024**2)
        time.sleep(0.3)
        os._exit(0)
codes=[os.waitstatus_to_exitcode(os.wait()[1]) for _ in range(2)]
(p/'done').write_text(json.dumps(codes))
while not (p/'release').exists(): time.sleep(0.01)
""", timeout_seconds=15)))
        await ready(work / "ready")
        leaves = list(Path("/sys/fs/cgroup/jiuwenbox").glob("lite-*"))
        leaf, = [path for path in leaves if int((path / "memory.max").read_text()) == memory * 1024**2]
        before = counters(leaf / "memory.events")
        (work / "go").touch()
        await ready(work / "done")
        after = counters(leaf / "memory.events")
        codes = json.loads((work / "done").read_text())
        observer.record("memory", {"limit_mib": memory, "before": before, "after": after, "child_exits": codes})
        assert (after["oom_kill"] > before["oom_kill"]) == (memory == 80)
        assert (-signal.SIGKILL in codes) == (memory == 80)
        heartbeat = (other / "heartbeat").read_text()
        await wait_until(lambda heartbeat=heartbeat: (other / "heartbeat").read_text() != heartbeat)
        assert not b_task.done(), "unrelated in-flight B was stopped by A"
        (work / "release").touch()
        result = await asyncio.wait_for(task, 15)
        assert (result.status, result.limit_reason, result.cleanup_complete) == (
            ("resource_limit", "memory", True) if memory == 80 else ("exited", None, True)
        ), result
        assert not leaf.exists()
    (other / "release").touch()
    b_result = await asyncio.wait_for(b_task, 15)
    successful(b_result)
    assert b_result.stdout == b"B survived\n"
    await observer.assert_clean()


@pytest.mark.parametrize("fault", ["timeout", "supervisor"])
async def test_network_and_resource_cleanup_on_fault(vm_engine, resource_policy, tmp_path, fault):
    baseline = children(os.getpid())
    root = Path("/sys/fs/cgroup/jiuwenbox")
    previous = set(root.glob("lite-*"))
    policy = replace(resource_policy, network=Network("isolated", (Endpoint("dns", "example.com", 443),)))
    task = asyncio.create_task(vm_engine.run(policy, command("""
import socket,time
clients=[socket.create_connection(('127.0.0.1',18080)) for i in range(3)]
for client in clients: client.sendall(b'G')
print('partial',flush=True)
open('/work/ready','w').close()
time.sleep(60)
""", timeout_seconds=1.5 if fault == "timeout" else 15)))
    await ready(tmp_path / "ready")
    if fault == "supervisor":
        supervisor, = children(os.getpid()) - baseline
        fd = os.pidfd_open(supervisor)
        try:
            signal.pidfd_send_signal(fd, signal.SIGKILL)
        finally:
            os.close(fd)
    result = await asyncio.wait_for(task, 15)
    assert result.status == ("timed_out" if fault == "timeout" else "setup_error"), result
    assert result.cleanup_complete and result.stdout == b"partial\n", result
    assert set(root.glob("lite-*")) == previous
    assert children(os.getpid()) == baseline
