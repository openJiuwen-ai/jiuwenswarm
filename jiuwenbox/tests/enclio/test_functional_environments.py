# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Real environment-dependent scenarios; missing prerequisites are explicit."""

import asyncio
import ipaddress
import json
import os
import platform
import signal
import socket
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from test_functional_boundaries import command, successful
from test_functional_lifecycle import ready

from jiuwenbox.enclio import CommandRequest, Endpoint, LiteSandboxEngine, Mount, Network
from jiuwenbox.models.policy import CgroupPolicy
from jiuwenbox.supervisor import cgroup


pytestmark = pytest.mark.special


def origin_config(section):
    path = os.environ.get("JIUWENBOX_LITE_ORIGIN_MANIFEST")
    if path is None:
        pytest.skip("BLOCKED: requires JIUWENBOX_LITE_ORIGIN_MANIFEST with controlled public origins")
    return json.loads(Path(path).read_text())[section]


def destination(url):
    value = urllib.parse.urlsplit(url)
    assert value.scheme == "http" and value.hostname and not value.username and not value.fragment
    try:
        ipaddress.ip_address(value.hostname)
    except ValueError:
        kind = "dns"
    else:
        kind = "ip"
    return Endpoint(kind, value.hostname, value.port or 80)


def tagged(url, token):
    value = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(value.query)
    assert not any(key == "run" for key, _ in query)
    return urllib.parse.urlunsplit(value._replace(query=urllib.parse.urlencode([*query, ("run", token)])))


def direct(url):
    # Origin controls and logs bypass service proxy environment independently.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        return response.read()


def events(url, token):
    return json.loads(direct(tagged(url, token)))


@pytest.mark.asyncio
async def test_container_host_network_environment_and_readonly_boundary(
    vm_deployment, vm_policy, tmp_path, monkeypatch,
):
    if os.environ.get("JIUWENBOX_LITE_DOCKER") != "1":
        pytest.skip("BLOCKED: requires the Docker validation deployment")
    assert Path("/.dockerenv").exists(), "Docker deployment flag does not match actual environment"
    for key in (
        "http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
        "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY",
    ):
        monkeypatch.setenv(key, "service-only-marker")
    (tmp_path / "rule").write_text("original")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        engine = LiteSandboxEngine(replace(vm_deployment, allow_host_network=True))
        policy = replace(vm_policy, network=Network("host"),
                         mounts=(*vm_policy.mounts, Mount(str(tmp_path / "rule"), "/rule", "file", "ro")))
        task = asyncio.create_task(engine.run(policy, command("""
import errno,json,os,pathlib,socket,sys
assert os.readlink('/proc/self/ns/net')==sys.argv[1]
assert not any(k.lower() in ('http_proxy','https_proxy','all_proxy','no_proxy') for k in os.environ)
s=dict(row.split(':',1) for row in open('/proc/self/status') if ':' in row)
assert all(int(s[k],16)==0 for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb'))
assert int(s['NoNewPrivs'])==1
try: pathlib.Path('/rule').write_text('wrong')
except OSError as exc: assert exc.errno==errno.EROFS
else: raise AssertionError('read-only boundary disappeared in container host mode')
with socket.create_connection(('127.0.0.1',int(sys.argv[2])),2) as client:
    client.sendall(b'container-host'); assert client.recv(32)==b'ack'
print('verified')
""", os.readlink("/proc/self/ns/net"), str(listener.getsockname()[1]), timeout_seconds=10)))
        try:
            client, _ = await asyncio.wait_for(asyncio.get_running_loop().sock_accept(listener), 5)
            with client:
                assert await asyncio.wait_for(asyncio.get_running_loop().sock_recv(client, 32), 2) == b"container-host"
                await asyncio.get_running_loop().sock_sendall(client, b"ack")
            result = await asyncio.wait_for(task, 12)
            successful(result)
            assert result.stdout == b"verified\n"
            assert (tmp_path / "rule").read_text() == "original"
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_foreign_abi_is_killed_after_working_unfiltered_control(vm_deployment, vm_policy):
    configured = os.environ.get("JIUWENBOX_LITE_FOREIGN_ELF")
    if configured is None:
        pytest.skip(
            "BLOCKED: requires a native-compat static probe in "
            "JIUWENBOX_LITE_FOREIGN_ELF (no QEMU/binfmt emulation)"
        )
    probe = Path(configured).resolve(strict=True)
    header = probe.read_bytes()[:20]
    assert header[:4] == b"\x7fELF" and header[5] in (1, 2)
    machine = int.from_bytes(header[18:20], "little" if header[5] == 1 else "big")
    assert machine != {"aarch64": 183, "x86_64": 62}[platform.machine()]
    control = subprocess.run([
        vm_deployment.bwrap, "--unshare-user", "--unshare-pid", "--unshare-net", "--cap-drop", "ALL",
        "--ro-bind", "/usr", "/usr", "--ro-bind", str(probe), "/foreign-probe",
        "--proc", "/proc", "--dev", "/dev", "--", "/foreign-probe",
    ], capture_output=True, timeout=5)
    if control.returncode != 0:
        pytest.skip(f"BLOCKED: foreign ABI has no working unfiltered namespace control: {control}")
    assert control.stdout == b"foreign-abi-ok\n", control
    policy = replace(vm_policy, mounts=(*vm_policy.mounts, Mount(str(probe), "/foreign-probe", "file", "ro")))
    result = await LiteSandboxEngine(vm_deployment).run(policy, CommandRequest(("/foreign-probe",), timeout_seconds=5))
    assert (result.status, result.term_signal, result.command_started, result.cleanup_complete) == (
        "signalled", signal.SIGSYS, True, True,
    ), result


@pytest.mark.asyncio
async def test_redirect_rechecks_destination_and_remote_request_log(vm_engine, vm_policy):
    config = origin_config("redirect")
    source, target = destination(config["source_url"]), destination(config["target_url"])
    assert source != target, "redirect must cross an endpoint authorization boundary"
    token = uuid.uuid4().hex
    assert await asyncio.to_thread(direct, tagged(config["source_url"], token)) == f"target:{token}".encode()
    assert [x["event"] for x in events(config["source_events_url"], token)] == ["redirect"]
    assert [x["event"] for x in events(config["target_events_url"], token)] == ["target"]
    for authorized in (False, True):
        token = uuid.uuid4().hex
        policy = replace(vm_policy, network=Network("isolated", (source, target) if authorized else (source,)))
        result = await vm_engine.run(policy, command("""
import sys,urllib.error,urllib.request
try:
    with urllib.request.urlopen(sys.argv[1],timeout=8) as response: data=response.read()
except urllib.error.HTTPError as exc:
    assert exc.code==403 and sys.argv[2]=='False'; print('denied')
else:
    assert sys.argv[2]=='True' and data==('target:'+sys.argv[3]).encode(); print('allowed')
""", tagged(config["source_url"], token), str(authorized), token, timeout_seconds=15))
        successful(result)
        assert result.stdout == (b"allowed\n" if authorized else b"denied\n")
        assert [x["event"] for x in events(config["source_events_url"], token)] == ["redirect"]
        assert [x["event"] for x in events(config["target_events_url"], token)] == (["target"] if authorized else [])


@pytest.mark.asyncio
async def test_upload_activity_survives_real_idle_window_but_not_command_deadline(
    vm_deployment, vm_policy, tmp_path, request,
):
    config = origin_config("upload")
    observe = request.getfixturevalue("external_observer")
    token = uuid.uuid4().hex
    policy = replace(vm_policy, network=Network("isolated", (destination(config["url"]),)))
    observer = observe()
    task = asyncio.create_task(LiteSandboxEngine(vm_deployment).run(policy, command("""
import http.client,pathlib,sys,time,urllib.parse
url=urllib.parse.urlsplit(sys.argv[1])
c=http.client.HTTPConnection('127.0.0.1',18080,timeout=60)
c.putrequest('POST',sys.argv[1],skip_host=True)
c.putheader('Host',url.netloc); c.putheader('Content-Length',str(64*65536)); c.endheaders()
for index in range(64):
    c.send(b'x'*65536)
    tick=pathlib.Path('/work/tick'); pending=tick.with_suffix('.pending')
    pending.write_text(str(index)); pending.replace(tick)
    time.sleep(1)
raise AssertionError('command deadline did not terminate the upload')
""", tagged(config["url"], token), timeout_seconds=38)))
    try:
        await ready(tmp_path / "tick")
        await asyncio.sleep(33)
        assert not task.done(), "upload ended before crossing the real 30-second idle window"
        assert int((tmp_path / "tick").read_text()) >= 31
        log = events(config["events_url"], token)
        chunks = [x for x in log if x["event"] == "upload-chunk"]
        assert chunks, "origin received no complete proxy forwarding block"
        assert chunks[-1]["at"] - chunks[0]["at"] >= 30
        assert not any(x["event"] == "response" for x in log), "origin was required to keep response silent"
        assert observer.live_pids() and observer.sockets, "proxy upload worker was not independently observed"
        result = await asyncio.wait_for(task, 10)
        assert (result.status, result.command_started, result.cleanup_complete) == ("timed_out", True, True), result
        await observer.assert_clean()
        for _ in range(50):
            if any(x["event"] == "upload-incomplete" for x in events(config["events_url"], token)):
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("origin still holds the incomplete upload after deadline cleanup")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["cpu", "pids", "memory", "combined"])
async def test_v1_controllers_limits_events_and_cleanup(vm_deployment, vm_policy, tmp_path, request, mode):
    if cgroup.detect_backend() is not cgroup.CgroupBackend.V1:
        pytest.skip("BLOCKED: requires a real cgroup v1 deployment, current backend is not v1")
    if os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1":
        pytest.skip("BLOCKED: requires writable isolated v1 controller subtrees")
    for controller, filename in (("cpu", "cpu.stat"), ("pids", "pids.events"), ("memory", "memory.oom_control")):
        path = Path("/sys/fs/cgroup") / controller / filename
        assert path.is_file(), f"missing v1 kernel evidence: {path}"
    observe = request.getfixturevalue("external_observer")
    for limited in (False, True):
        work = tmp_path / str(limited)
        work.mkdir()
        limits = CgroupPolicy(memory_max="80MiB" if limited and mode in ("memory", "combined") else "256MiB",
            pids_max=16 if limited and mode in ("pids", "combined") else 96,
            cpu_max=(25000, 100000) if limited and mode in ("cpu", "combined") else (100000, 100000))
        policy = replace(vm_policy, mounts=(Mount(str(work), "/work"),), limits=limits)
        observer = observe()
        paths = {name: Path("/sys/fs/cgroup") / name / "jiuwenbox" for name in ("cpu", "memory", "pids")}
        baseline = {name: set(path.glob("lite-*")) for name, path in paths.items()}
        task = asyncio.create_task(LiteSandboxEngine(vm_deployment).run(policy, command("""
import errno,json,os,pathlib,signal,time
p=pathlib.Path('/work'); (p/'ready').touch()
while not (p/'go').exists(): time.sleep(0.01)
memory_status=None
if __import__('sys').argv[1] in ('memory','combined'):
    child=os.fork()
    if child==0:
        allocation=bytearray(100*1024*1024); os._exit(0)
    memory_status=os.waitstatus_to_exitcode(os.waitpid(child,0)[1])
children=[]; hit=False
if __import__('sys').argv[1] in ('pids','combined'):
    for _ in range(24):
        try: child=os.fork()
        except OSError as exc:
            assert exc.errno==errno.EAGAIN; hit=True; break
        if child==0: time.sleep(30); os._exit(0)
        children.append(child)
if __import__('sys').argv[1] in ('cpu','combined'):
    end=time.monotonic()+1.4
    while time.monotonic()<end: pass
(p/'done').write_text(json.dumps({'memory_status':memory_status,'pids_hit':hit,'children':len(children)}))
while not (p/'release').exists(): time.sleep(0.01)
for child in children: os.kill(child,signal.SIGKILL)
for child in children: os.waitpid(child,0)
""", mode, timeout_seconds=15)))
        try:
            await ready(work / "ready")
            leaves = {}
            for name, path in paths.items():
                leaf, = set(path.glob("lite-*")) - baseline[name]
                leaves[name] = leaf
            memory_leaf, pids_leaf, cpu_leaf = (leaves.get(name) for name in ("memory", "pids", "cpu"))
            assert memory_leaf is not None and pids_leaf is not None and cpu_leaf is not None
            assert int((memory_leaf / "memory.limit_in_bytes").read_text()) == limits.memory_max
            assert int((pids_leaf / "pids.max").read_text()) == limits.pids_max
            assert int((cpu_leaf / "cpu.cfs_quota_us").read_text()) == limits.cpu_max[0]
            assert int((cpu_leaf / "cpu.cfs_period_us").read_text()) == limits.cpu_max[1]

            def snapshot(controller_leaves):
                from quality_observation import counters

                readings = {}
                for controller, filename in (
                    ("cpu", "cpu.stat"), ("pids", "pids.events"), ("memory", "memory.oom_control"),
                ):
                    leaf = controller_leaves.get(controller)
                    assert leaf is not None
                    readings[controller] = counters(leaf / filename)
                return readings

            before = snapshot(leaves)
            (work / "go").touch()
            await ready(work / "done")
            after = snapshot(leaves)
            facts = json.loads((work / "done").read_text())
            observer.record("v1", {"mode": mode, "limited": limited, "before": before, "after": after, "facts": facts})
            if mode in ("memory", "combined"):
                assert (after["memory"]["oom_kill"] > before["memory"]["oom_kill"]) == limited
                assert facts["memory_status"] == (-signal.SIGKILL if limited else 0)
            if mode in ("pids", "combined"):
                assert facts["pids_hit"] == limited
                assert (after["pids"]["max"] > before["pids"]["max"]) == limited
                members = set(map(int, (leaves["pids"] / "cgroup.procs").read_text().split()))
                from quality_observation import wait_until

                await wait_until(lambda members=members, observer=observer: members <= observer.live_pids())
            if limited and mode in ("cpu", "combined"):
                assert after["cpu"]["nr_throttled"] > before["cpu"]["nr_throttled"]
            (work / "release").touch()
            result = await asyncio.wait_for(task, 15)
            assert (result.exit_code, result.command_started, result.cleanup_complete) == (0, True, True), result
            assert result.status == ("resource_limit" if limited and mode in ("memory", "combined") else "exited")
            assert result.limit_reason == ("memory" if result.status == "resource_limit" else None)
            assert all(not path.exists() for path in leaves.values())
            await observer.assert_clean()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
