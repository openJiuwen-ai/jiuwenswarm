# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise forced shutdown paths against a real, isolated Local subprocess."""

import asyncio
import json
import os
import socket
import time
from pathlib import Path

import psutil
import pytest
import yaml

pytest.importorskip("jiuwen_memory_entry.local.swarm", reason="Requires the managed Local service")

from jiuwen_memory_entry.local import discovery, swarm
from jiuwen_memory_entry.local.home import MemoryHome, ModelSettings, init_home
from jiuwen_memory_entry.local.locks import file_lock
from jiuwen_memory_entry.local.scan import HOST_HOME_VARIABLES

from jiuwenswarm.agents.harness.common.memory import local_connection
from jiuwenswarm.common import paths
from jiuwenswarm.server.ipc.client import connect_with_retry, endpoint_is_listening, observe_resident_pipe_peer
from jiuwenswarm.server.runtime.memory_local_service import LocalMemoryServiceOwner
from jiuwenswarm.server.supervisor import resident_lifecycle
from jiuwenswarm.server.supervisor.worker_process import WorkerProcess, default_socket_path

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> MemoryHome:
    """Isolate the default managed home, all host scans and model access."""
    home = MemoryHome(tmp_path / "memory" / "agent-memory")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    previous = paths.get_user_home()
    paths.set_user_home(tmp_path)
    request.addfinalizer(lambda: paths.set_user_home(previous))
    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(home.root))
    for name in HOST_HOME_VARIABLES:
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(local_connection, "update_config", lambda mutate: mutate({}))
    init_home(home, document_root=home.root / "documents", model=ModelSettings(), swarm_managed=True)
    config = yaml.safe_load(home.service_config.read_text(encoding="utf-8"))
    api = config["memory_api"]
    api["globals"].update(watch_document=False, memory_consolidation={"enabled": False})
    api["tokenizer"] = {"default": {"target": "whitespace"}}
    api["shadow_index"]["default"]["params"]["tokenizer"] = "default"
    api["llm"] = {"default": "echo"}
    api["embedder"] = {"default": {"target": "hashing", "params": {"tokenizer": "default", "embedder_dim": 64}}}
    api["extractor"] = {"default": {"target": "keyword", "params": {"tokenizer": "default"}}}
    api["reranker"] = {"default": {"target": "overlap", "params": {"tokenizer": "default"}}}
    home.service_config.write_text(yaml.safe_dump(config), encoding="utf-8")
    (home.data_dir / "keep").write_bytes(b"persistent data")
    return home


def _ready(home: MemoryHome, worker_pid: int) -> tuple[discovery.Discovery, str]:
    live = discovery.live_discovery(home)
    assert live is not None
    session = json.loads((home.run_dir / "worker-session.json").read_text(encoding="utf-8"))
    result = json.loads((home.run_dir / "swarm-result.json").read_text(encoding="utf-8"))
    assert session["pid"] == worker_pid
    assert result["state"] == "ready"
    assert result["instance_nonce"] == live.instance_nonce
    assert result["generation"] == session["generation"]
    assert psutil.Process(live.pid) in psutil.Process(worker_pid).children(recursive=True)
    return live, session["generation"]


def _assert_stopped(home: MemoryHome, live: discovery.Discovery, generation: str, *, reason: str | None) -> None:
    assert not psutil.pid_exists(live.pid)
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(("127.0.0.1", live.port)) != 0
    with file_lock(home.run_dir / "swarm-worker.lock"), file_lock(home.run_dir / "local-server.lock"):
        assert not home.discovery_file.exists()
        assert not (home.run_dir / "worker-session.json").exists()
        assert not list(home.run_dir.glob("*.json*.tmp"))
        result = json.loads((home.run_dir / "swarm-result.json").read_text(encoding="utf-8"))
        assert result["generation"] == generation and result["instance_nonce"] == live.instance_nonce
        if reason is not None:
            assert result["state"] == "failed"
            assert result["reason"] == reason
            assert "shutdown_incomplete" in result["pending"]
        else:
            assert result["state"] == "closed"
            assert result["pending"] == []
    assert (home.data_dir / "keep").read_bytes() == b"persistent data"
    assert home.service_config.is_file() and (home.run_dir / "swarm-owner.json").is_file()


async def _start(owner: LocalMemoryServiceOwner, home: MemoryHome) -> dict:
    settings = {"managed": True, "home": str(home.root), "project": "shutdown-test"}
    return await owner.prepare({"memory": {"builtin": {"jiuwen": settings}}}, settings)


@pytest.mark.parametrize("reason", ["worker_forced_exit", "local_shutdown_timeout", "shutdown_cancelled"])
async def test_worker_forced_memory_exit(home: MemoryHome, reason: str) -> None:
    owner = LocalMemoryServiceOwner()
    try:
        options = await _start(owner, home)
        live, generation = _ready(home, os.getpid())
        if reason == "worker_forced_exit":
            owner.force_stop()
        elif reason == "local_shutdown_timeout":
            await owner.close(timeout=0.0)
        else:
            close = asyncio.create_task(owner.close())
            asyncio.get_running_loop().call_soon(close.cancel)
            with pytest.raises(asyncio.CancelledError):
                await close
        _assert_stopped(home, live, generation, reason=reason)
        assert (home.installs_dir / options["install_id"] / "token").is_file()
    finally:
        await owner.close()


async def test_force_stop_before_start_returns(home: MemoryHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the real launcher after ready, before the owner has received its identity."""
    import threading

    ready, release = threading.Event(), threading.Event()
    launch = swarm.ensure_service

    def delayed_launch(*args, **kwargs):
        instance = launch(*args, **kwargs)
        ready.set()
        assert release.wait(15)
        return instance

    monkeypatch.setattr(swarm, "ensure_service", delayed_launch)
    owner = LocalMemoryServiceOwner()
    preparing = asyncio.create_task(_start(owner, home))
    try:
        async with asyncio.timeout(150):
            while not ready.is_set():
                if preparing.done():
                    await preparing
                    pytest.fail("launcher did not reach the ready barrier")
                await asyncio.sleep(.05)
        live, generation = _ready(home, os.getpid())
        await owner.close(timeout=0)
        _assert_stopped(home, live, generation, reason="local_shutdown_timeout")
        release.set()
        with pytest.raises(RuntimeError, match="stopping"):
            await preparing
        _assert_stopped(home, live, generation, reason="local_shutdown_timeout")
    finally:
        release.set()
        await asyncio.gather(preparing, return_exceptions=True)
        await owner.close()


_HELPER_SHIM = """
import sys
import time
if 'jiuwen_memory_entry.local.service' in sys.orig_argv:
    import json
    import subprocess
    import threading
    from pathlib import Path
    import psutil

    def launch_jobs():
        home = Path(sys.orig_argv[-1])
        while not (home / 'launch-jobs').exists():
            time.sleep(.05)
        python = psutil.Process().exe()
        jobs = [
            subprocess.Popen([python, '-m', 'jiuwen_memory_entry.local.cli', 'scan', 'run',
                              '--background', '--home', str(home)]),
            subprocess.Popen([python, '-m', 'jiuwen_memory_entry.local.portal_agents', str(home), 'sources']),
        ]
        (home / 'jobs.json').write_text(json.dumps([job.pid for job in jobs]))

    threading.Thread(target=launch_jobs, daemon=True).start()
elif any(name in sys.orig_argv for name in ('jiuwen_memory_entry.local.cli', 'jiuwen_memory_entry.local.portal_agents')):
    time.sleep(45)
    sys.exit(0)
"""


async def _launch_jobs(home: MemoryHome, local: psutil.Process) -> list[psutil.Process]:
    (home.root / "launch-jobs").touch()
    jobs = home.root / "jobs.json"
    async with asyncio.timeout(10):
        while not jobs.exists() or not jobs.stat().st_size:
            await asyncio.sleep(.05)
    pids = json.loads(jobs.read_bytes())
    helpers = [child for child in local.children() if child.pid in pids]
    assert len(helpers) == 2
    return helpers


async def test_worker_reaps_running_helpers_with_busy_start_lock(home: MemoryHome, tmp_path, monkeypatch):
    """Real subprocesses with the scan and Portal launch arguments, offline jobs only."""
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_HELPER_SHIM, encoding="utf-8")
    service_env = discovery.service_env
    monkeypatch.setattr(discovery, "service_env", lambda home: {**service_env(home), "PYTHONPATH": str(shim)})
    owner = LocalMemoryServiceOwner()
    helpers = []
    try:
        await _start(owner, home)
        live, generation = _ready(home, os.getpid())
        helpers = await _launch_jobs(home, psutil.Process(live.pid))
        with file_lock(home.start_lock):
            await asyncio.to_thread(owner.force_stop)
        _assert_stopped(home, live, generation, reason="worker_forced_exit")
        assert all(not p.is_running() or p.status() == psutil.STATUS_ZOMBIE for p in helpers)
    finally:
        await owner.close()
        for child in helpers:
            if child.is_running():
                child.kill()


_WORKER_SHIM = """
import sys
if 'jiuwenswarm.server.worker.main' in sys.orig_argv:
    from jiuwenswarm.server.worker import stub
    original = stub.serve_stub

    async def with_local(*args, **kwargs):
        from jiuwen_memory_entry.local.home import resolve_home
        from jiuwen_memory_entry.local.swarm import SwarmLocalService
        service = SwarmLocalService(resolve_home())
        try:
            service.start()
            await original(*args, **kwargs)
        finally:
            service.close()

    stub.serve_stub = with_local
"""


def _worker_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, jobs: bool = False) -> str:
    shim = tmp_path / "shim"
    shim.mkdir()
    script = _WORKER_SHIM
    if jobs:
        script += """
    from pathlib import Path
    from jiuwen_memory_entry.local import discovery
    service_env = discovery.service_env
    discovery.service_env = lambda home: {**service_env(home), 'PYTHONPATH': str(Path(__file__).parent)}
""" + _HELPER_SHIM
    (shim / "sitecustomize.py").write_text(script, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(shim), str(Path(__file__).resolve().parents[2])]))
    monkeypatch.setenv("JIUWENSWARM_IDENTITY_CACHE_DIR", str(tmp_path / "identity"))
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "resident")
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_SOCKET", raising=False)
    return default_socket_path()


@pytest.mark.skipif(os.name != "nt", reason="Windows resident named pipe")
@pytest.mark.parametrize("blocked", [False, True])
async def test_unresponsive_resident_memory_exit(home, tmp_path, monkeypatch, blocked):
    path = _worker_path(tmp_path, monkeypatch, jobs=blocked)
    worker = WorkerProcess(path, host="127.0.0.1", port=0, stub=True)
    await worker.spawn()
    local = None
    helpers = []
    try:
        async with observe_resident_pipe_peer(path):
            conn = await connect_with_retry(path, timeout=90)
        try:
            hello = await asyncio.wait_for(conn.recv(), 10)
            process, born = resident_lifecycle.worker_process(hello, path, expected_pid=worker.pid)
            peer = conn.server_identity
            assert peer and peer[0] == process.pid
            resident_lifecycle.remember_resident_worker(path, hello, born, peer)
            live, generation = _ready(home, process.pid)
            local = psutil.Process(live.pid)
            # No startup acceptance yet, so the native idle lease is still held.
            if blocked:
                helpers = await _launch_jobs(home, local)
                local.suspend()
            assert await resident_lifecycle.retire_unresponsive_worker(path, peer, deadline=time.monotonic() + 5)
            assert not local.is_running(), json.loads((home.run_dir / "swarm-result.json").read_bytes())
            assert all(not helper.is_running() for helper in helpers)
            _assert_stopped(home, live, generation, reason="worker_shutdown_timeout" if blocked else None)
        finally:
            await conn.close()
    finally:
        for child in helpers:
            if child.is_running():
                child.kill()
        if local is not None and local.is_running() and blocked:
            local.resume()
        await worker.stop()
        if local is not None and local.is_running():
            await asyncio.to_thread(local.wait, timeout=10)


@pytest.mark.parametrize("phase", ["ready", "withdrawn", "local_exited"])
async def test_supervisor_forced_memory_exit_then_clean_restart(
    home: MemoryHome, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    """Delay stub readiness after HELLO to exercise OS validation, IPC timeout and tree retirement."""
    path = _worker_path(tmp_path, monkeypatch)
    worker = WorkerProcess(path, host="127.0.0.1", port=0, stub=True, stub_ready_delay=60)
    await worker.spawn()
    try:
        async with asyncio.timeout(150):
            while not endpoint_is_listening(path):
                assert worker.returncode is None, worker.stderr_path.read_text(encoding="utf-8", errors="replace")
                await asyncio.sleep(.05)
        conn = await connect_with_retry(path, timeout=5)
        try:
            hello = await asyncio.wait_for(conn.recv(), 10)
            assert worker.pid is not None and hello["pid"] == worker.pid
            live, generation = _ready(home, worker.pid)
            if phase == "withdrawn":
                # Reproduce the interval between withdrawal and terminal publication.
                home.discovery_file.unlink()
            elif phase == "local_exited":
                # Simulate a Worker interrupted after killing its child but before reconciliation.
                local = psutil.Process(live.pid)
                assert local.ppid() == worker.pid
                send = conn.send

                async def interrupt_cleanup(frame):
                    await send(frame)
                    if frame.get("kind") == "shutdown":
                        local.kill()
                        await asyncio.to_thread(local.wait, timeout=2)

                monkeypatch.setattr(conn, "send", interrupt_cleanup)
            with pytest.raises(resident_lifecycle.WorkerShutdownIncomplete, match="forced to exit"):
                await resident_lifecycle.retire_worker(conn, hello, path, deadline=time.monotonic() + 3)
        finally:
            await conn.close()
        assert await worker.wait(timeout=5) is not None
        _assert_stopped(home, live, generation, reason="worker_shutdown_timeout")
    finally:
        await worker.stop()

    restarted = LocalMemoryServiceOwner()
    try:
        await _start(restarted, home)
        fresh, current = _ready(home, os.getpid())
        assert current != generation and fresh.instance_nonce != live.instance_nonce
    finally:
        await restarted.close()
    _assert_stopped(home, fresh, current, reason=None)
