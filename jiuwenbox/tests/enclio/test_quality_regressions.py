# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Counterexamples and fully constructed interactions from the test review."""

import asyncio
import array
import json
import os
import subprocess
import socket
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from quality_observation import TREE_HOLD, wait_until
from test_functional_boundaries import command, successful
from test_functional_lifecycle import ready

from jiuwenbox.enclio import Endpoint, LiteSandboxEngine, Mount, Network, RunResult, SandboxPolicy
from jiuwenbox.enclio._engine import _Output, _notify, _read_result


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["output", "cancel"])
async def test_output_limit_competes_with_cancel_with_full_tree(
    vm_deployment, vm_policy, tmp_path, monkeypatch, external_observer, first,
):
    import jiuwenbox.enclio._engine as module

    budget = 96 * 1024
    engine = LiteSandboxEngine(replace(vm_deployment, max_output_bytes=budget))
    original_notify, original_output = _notify, _Output
    original_collect = engine._collect
    original_read = _read_result
    limit_seen, cancel_seen, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pending, pumps, order = [], [], []
    supervisor_codes = []
    receive_errors = []

    async def read_result(channel, deadline, startup_deadline, cleanup, internal_stop):
        try:
            return await original_read(channel, deadline, startup_deadline, cleanup, internal_stop)
        except BaseException as exc:
            receive_errors.append({"type": type(exc).__name__, "text": str(exc)})
            raise

    async def collect(
        proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, internal_stop,
    ):
        result = await original_collect(
            proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, internal_stop,
        )
        supervisor_codes.append(proc.returncode)
        return result

    def output(maximum, control):
        pump = original_output(maximum, control)
        pumps.append(pump)
        return pump

    def notify(channel, value):
        order.append(value.decode())
        if value == b"L":
            if first == "cancel":
                pending.append((channel, value))
            else:
                original_notify(channel, value)
            limit_seen.set()
        else:
            original_notify(channel, value)
            if value == b"C":
                cancel_seen.set()

    monkeypatch.setattr(module, "_Output", output)
    monkeypatch.setattr(module, "_notify", notify)
    monkeypatch.setattr(module, "_read_result", read_result)
    monkeypatch.setattr(engine, "_collect", collect)
    observer = external_observer()
    source = TREE_HOLD + """
os.write(1,b'o'*32768); os.write(2,b'e'*32768)
(root/'prefill').touch()
while not (root/'flood').exists(): time.sleep(0.01)
while True:
    os.write(1,b'o'*8192); os.write(2,b'e'*8192)
"""
    task = asyncio.create_task(engine.run(
        vm_policy, command(source, "0", stdin=b"i" * 3_000_000, timeout_seconds=15), cancel=stop,
    ))
    await ready(tmp_path / "ready")
    await observer.assert_topology(tmp_path)
    (tmp_path / "release").touch()
    await ready(tmp_path / "prefill")
    await wait_until(lambda: pumps and pumps[0].remaining <= budget - 65542)
    (tmp_path / "flood").touch()
    await asyncio.wait_for(limit_seen.wait(), 5)
    assert pumps[0].exceeded
    stop.set()
    if first == "cancel":
        await asyncio.wait_for(cancel_seen.wait(), 5)
        for channel, value in pending:
            original_notify(channel, value)
    result = await asyncio.wait_for(task, 15)
    observer.record("notification-order", {
        "first_forwarded": first, "observed": order, "budget": budget,
        "supervisor_exit": supervisor_codes, "returned_status": result.status,
        "error_stage": result.error_stage, "error_code": result.error_code,
        "receive_errors": receive_errors,
    })
    await observer.assert_clean()
    assert receive_errors == [], receive_errors
    assert supervisor_codes == [0], supervisor_codes
    assert result.status == ("resource_limit" if first == "output" else "cancelled"), result
    assert result.limit_reason == ("output" if first == "output" else None), result
    assert result.stdout.startswith(b"READY\n" + b"o" * 32768) and result.stderr.startswith(b"e" * 32768), result
    assert set(result.stdout[6:]) <= {ord("o")} and set(result.stderr) <= {ord("e")}, result
    assert len(result.stdout) + len(result.stderr) == budget and result.cleanup_complete, result


@pytest.mark.asyncio
async def test_distinct_concurrent_network_policies_cannot_cross_authorize(vm_deployment, tmp_path, external_observer):
    if os.environ.get("JIUWENBOX_LITE_PUBLIC") != "1":
        pytest.skip("BLOCKED: real authorized TCP controls require public egress")
    engine = LiteSandboxEngine(replace(vm_deployment, max_concurrent=2))
    observer = external_observer()
    tasks, roots = [], []
    source = """
import json,pathlib,socket,sys,time
root=pathlib.Path('/work'); (root/'ready').touch()
while not (root/'go').exists(): time.sleep(0.01)
def connect(port):
    with socket.create_connection(('127.0.0.1',18080),timeout=5) as client:
        client.settimeout(25)
        client.sendall(('CONNECT example.com:'+port+' HTTP/1.1\\r\\nHost: example.com:'+port+'\\r\\n\\r\\n').encode())
        return client.recv(1024).split(b' ')[1].decode()
print(json.dumps([connect(sys.argv[1]),connect(sys.argv[2])]))
"""
    for own, other in ((443, 80), (80, 443)):
        work = tmp_path / str(own)
        work.mkdir()
        roots.append(work)
        policy = SandboxPolicy(
            (Mount(str(work), "/work"),), "/work", Network("isolated", (Endpoint("dns", "example.com", own),)),
        )
        tasks.append(asyncio.create_task(engine.run(policy, command(source, str(own), str(other), timeout_seconds=40))))
    await asyncio.gather(*(ready(work / "ready") for work in roots))
    assert all(not task.done() for task in tasks), "both policies must be in flight together"
    for work in roots:
        (work / "go").touch()
    results = await asyncio.wait_for(asyncio.gather(*tasks), 45)
    for result in results:
        successful(result)
        assert json.loads(result.stdout) == ["200", "403"], result
    await observer.assert_clean()


@pytest.mark.asyncio
async def test_external_observer_rejects_a_live_descendant(tmp_path, external_observer):
    observer = external_observer()
    child = subprocess.Popen([sys.executable, "-c", "import os,time; os.setsid(); time.sleep(30)"])
    try:
        await wait_until(lambda: child.pid in observer.live_pids())
        with pytest.raises(AssertionError, match="external resources remain"):
            await observer.assert_clean(seconds=0.05)
    finally:
        child.kill()
        child.wait()
    await observer.assert_clean()


@pytest.mark.asyncio
async def test_external_observer_rejects_retained_socket_and_namespace(
    vm_engine, vm_policy, tmp_path, external_observer,
):
    observer = external_observer()
    retained = []
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(tmp_path / "observer.sock"))
        listener.listen()
        listener.settimeout(5)

        def receive():
            with listener.accept()[0] as peer:
                data, records, _, _ = peer.recvmsg(1, socket.CMSG_SPACE(2 * array.array("i").itemsize))
                assert data == b"R"
                values = array.array("i")
                for level, kind, raw in records:
                    assert (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS)
                    values.frombytes(raw)
                assert len(values) == 2
                return list(values)

        task = asyncio.create_task(vm_engine.run(vm_policy, command("""
import array,os,pathlib,socket,time
p=pathlib.Path('/work')
with socket.socket(socket.AF_UNIX) as peer,socket.socket() as tcp:
    peer.connect('/work/observer.sock')
    tcp.bind(('127.0.0.1',0)); tcp.listen()
    ns=os.open('/proc/self/ns/net',os.O_RDONLY)
    peer.sendmsg([b'R'],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',[tcp.fileno(),ns]))])
    (p/'ready').touch()
    while not (p/'release').exists(): time.sleep(0.01)
    os.close(ns)
""", timeout_seconds=10)))
        try:
            retained = await asyncio.to_thread(receive)
            await ready(tmp_path / "ready")
            observer.sample()
            assert observer.namespace_ids and observer.sockets
            (tmp_path / "release").touch()
            successful(await asyncio.wait_for(task, 15))
            with pytest.raises(AssertionError, match="external resources remain"):
                await observer.assert_clean(seconds=0.05)
        finally:
            for fd in retained:
                os.close(fd)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    await observer.assert_clean()


@pytest.mark.asyncio
async def test_cleanup_failure_keeps_real_b_running_and_rejects_c_d(
    vm_deployment, tmp_path, monkeypatch, external_observer,
):
    engine = LiteSandboxEngine(replace(vm_deployment, max_concurrent=2))
    observer = external_observer()
    original_collect = engine._collect
    original_acquire = engine._slots.acquire
    third_waiting = asyncio.Event()
    claims, actual_clean = [], []

    async def claim():
        claims.append(True)
        if len(claims) == 3:
            third_waiting.set()
        return await original_acquire()

    async def collect(proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, stop):
        if payload["command"]["argv"][-1] == "A":
            cleanup = resources.cleanup

            def unconfirmed(seconds):
                actual_clean.append(cleanup(seconds))
                return False

            monkeypatch.setattr(resources, "cleanup", unconfirmed)
        return await original_collect(
            proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, stop,
        )

    monkeypatch.setattr(engine._slots, "acquire", claim)
    monkeypatch.setattr(engine, "_collect", collect)
    roots = {}
    for label in ("A", "B", "C", "D"):
        work = tmp_path / label
        work.mkdir()
        roots[label] = work

    def policy(label):
        return SandboxPolicy((Mount(str(roots[label]), "/work"),), "/work")

    source = """
import pathlib,sys,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'release').exists():
    (p/'heartbeat').write_text(str(time.monotonic()))
    time.sleep(0.02)
print(sys.argv[1]+' finished')
"""
    a = asyncio.create_task(engine.run(policy("A"), command(source, "A", timeout_seconds=20)))
    await ready(roots["A"] / "ready")
    b = asyncio.create_task(engine.run(policy("B"), command(source, "B", timeout_seconds=20)))
    await ready(roots["B"] / "ready")
    c = asyncio.create_task(engine.run(policy("C"), command("open('/work/wrong','w').close()", "C")))
    await asyncio.wait_for(third_waiting.wait(), 3)
    (roots["A"] / "release").touch()
    a_result = await asyncio.wait_for(a, 15)
    assert (a_result.status, a_result.initial_status, a_result.stdout) == (
        "cleanup_error", "exited", b"A finished\n",
    ), a_result
    assert actual_clean == [True], "injection must not leave real resources behind"
    heartbeat = (roots["B"] / "heartbeat").read_text()
    await wait_until(lambda: (roots["B"] / "heartbeat").read_text() != heartbeat)
    assert not b.done(), "real B must continue running after A's cleanup result"
    c_result = await asyncio.wait_for(c, 3)
    d_result = await engine.run(policy("D"), command("open('/work/wrong','w').close()", "D"))
    for result in (c_result, d_result):
        assert (result.status, result.error_code, result.command_started) == (
            "setup_error", "cleanup_required", False,
        ), result
    assert not any((roots[label] / "wrong").exists() for label in ("C", "D"))
    (roots["B"] / "release").touch()
    successful(await asyncio.wait_for(b, 15))
    await observer.assert_clean()
