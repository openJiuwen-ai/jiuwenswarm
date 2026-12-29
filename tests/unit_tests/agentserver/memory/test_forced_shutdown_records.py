# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Only the retiring Worker and Local instance may lose their runtime records."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.server import memory_shutdown


def _write(path: Path, **values) -> None:
    record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.write_text(json.dumps({**record, **values}), encoding="utf-8")


@pytest.fixture
def run(tmp_path: Path) -> Path:
    home = os.path.normcase(str(tmp_path.resolve()))
    directory = tmp_path.resolve() / "run"
    directory.mkdir()
    for name in ("start.lock", "local-server.lock", "swarm-worker.lock"):
        (directory / name).touch()
    _write(directory / "swarm-owner.json", home=home)
    _write(directory / "worker-session.json", home=home, generation="g1", pid=os.getpid())
    _write(directory / "service.json", home=home, instance_nonce="n1", pid=123456)
    _write(directory / "swarm-result.json", generation="g1", instance_nonce="n1", state="ready")
    return directory


def _owner(run: Path) -> SimpleNamespace:
    return SimpleNamespace(
        home=SimpleNamespace(run_dir=run), generation="g1",
        instance=SimpleNamespace(pid=123456, instance_nonce="n1"),
        force_stop=Mock(return_value={"state": "killed"}),
    )


def _records(run: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in run.iterdir()}


def test_force_stop_writes_failure_only_after_kill(run):
    owner = _owner(run)
    result = run / "swarm-result.json"

    def kill():
        assert json.loads(result.read_bytes())["state"] == "ready"
        assert (run / "worker-session.json").is_file()
        return {"state": "killed"}

    owner.force_stop.side_effect = kill
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    assert json.loads(result.read_bytes()) == {
        "generation": "g1", "instance_nonce": "n1", "state": "failed",
        "reason": "worker_forced_exit", "pending": ["shutdown_incomplete"],
    }
    assert set(_records(run)) == {
        "swarm-result.json", "swarm-owner.json", "start.lock", "local-server.lock", "swarm-worker.lock",
    }


@pytest.mark.parametrize(("filename", "field", "value"), [
    ("swarm-owner.json", "home", "elsewhere"),
    ("worker-session.json", "pid", -1),
    ("worker-session.json", "generation", "g2"),
    ("service.json", "instance_nonce", "n2"),
    ("service.json", "pid", 654321),
    ("swarm-result.json", "instance_nonce", "n2"),
    ("swarm-result.json", "generation", "g2"),
])
def test_unrelated_records_are_untouched(run, filename, field, value):
    _write(run / filename, **{field: value})
    before = _records(run)
    owner = _owner(run)
    kill = owner.force_stop
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    kill.assert_called_once_with()
    assert _records(run) == before


@pytest.mark.parametrize("state,pending", [("closed", []), ("failed", ["sync_tasks"])])
def test_preserve_authoritative_service_receipt(run, state, pending):
    result = run / "swarm-result.json"
    _write(result, state=state, pending=pending)
    before = result.read_bytes()
    memory_shutdown.force_stop_local(_owner(run), "worker_forced_exit")
    assert result.read_bytes() == before
    assert not (run / "service.json").exists()
    assert not (run / "worker-session.json").exists()


def test_retiring_worker_does_not_delete_replacement(run):
    owner = _owner(run)

    def replaced():
        _write(run / "worker-session.json", generation="g2")
        _write(run / "service.json", instance_nonce="n2")
        _write(run / "swarm-result.json", generation="g2", instance_nonce="n2", state="ready")
        return {"state": "killed"}

    owner.force_stop.side_effect = replaced
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    assert json.loads((run / "worker-session.json").read_bytes())["generation"] == "g2"
    assert json.loads((run / "service.json").read_bytes())["instance_nonce"] == "n2"
    assert json.loads((run / "swarm-result.json").read_bytes())["state"] == "ready"


def test_malformed_receipt_does_not_prevent_owned_child_exit(run):
    (run / "swarm-result.json").write_bytes(b"{")
    before = _records(run)
    owner = _owner(run)
    kill = owner.force_stop
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    kill.assert_called_once_with()
    assert _records(run) == before


def test_transient_file_contention_after_exit(run, monkeypatch):
    original = Path.unlink
    attempts = []

    def busy_once(path, *, missing_ok=False):
        if path.name == "worker-session.json":
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError("busy")
        return original(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", busy_once)
    memory_shutdown.force_stop_local(_owner(run), "worker_forced_exit")
    assert len(attempts) == 2
    assert not (run / "worker-session.json").exists()
    assert not (run / "service.json").exists()


def test_busy_service_lock_prevents_premature_removal(run):
    from jiuwen_memory_entry.local.locks import file_lock

    with file_lock(run / "local-server.lock"):
        memory_shutdown.force_stop_local(_owner(run), "worker_forced_exit")
    assert (run / "worker-session.json").exists() and (run / "service.json").exists()
    assert json.loads((run / "swarm-result.json").read_bytes())["state"] == "ready"


def test_supervisor_ignores_unrelated_child_or_home(run):
    child = Mock(pid=123456)
    child.ppid.return_value = os.getpid()
    child.cmdline.return_value = ["python", "-m", "other", str(run.parent)]
    before = _records(run)
    assert memory_shutdown.prepare_child_shutdown(os.getpid(), child) is None
    child.cmdline.return_value[2] = "jiuwen_memory_entry.local.service"
    child.ppid.return_value = -1
    assert memory_shutdown.prepare_child_shutdown(os.getpid(), child) is None
    assert _records(run) == before


@pytest.mark.parametrize("state,pending", [("closed", []), ("failed", ["sync_tasks"])])
def test_preserve_terminal_receipt_published_during_stop(run, state, pending, monkeypatch):
    result = run / "swarm-result.json"
    owner = _owner(run)
    monkeypatch.setattr(memory_shutdown.psutil, "pid_exists", lambda pid: False)

    def finish():
        assert json.loads(result.read_bytes())["state"] == "ready"
        _write(result, state=state, pending=pending)
        return {"state": "unconfirmed"}

    owner.force_stop.side_effect = finish
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    assert json.loads(result.read_bytes()) == {
        "generation": "g1", "instance_nonce": "n1", "state": state, "pending": pending,
    }
    assert not list(run.glob("*.tmp"))
    assert not (run / "worker-session.json").exists()


def test_unconfirmed_stop_leaves_live_instance_untouched(run, monkeypatch):
    before = _records(run)
    owner = _owner(run)
    owner.force_stop.return_value = {"state": "unconfirmed"}
    monkeypatch.setattr(memory_shutdown.psutil, "pid_exists", lambda pid: True)
    memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    assert _records(run) == before


def test_failed_kill_resumes_local_without_publishing_failure(run, monkeypatch):
    owner = _owner(run)
    owner.force_stop.side_effect = PermissionError("still alive")
    local = Mock(pid=123456)
    local.ppid.return_value = os.getpid()
    local.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.service", str(run.parent)]
    local.children.return_value = []
    monkeypatch.setattr(memory_shutdown.psutil, "Process", lambda pid: local)
    before = _records(run)
    with pytest.raises(PermissionError, match="still alive"):
        memory_shutdown.force_stop_local(owner, "worker_forced_exit")
    local.resume.assert_called_once_with()
    assert _records(run) == before


@pytest.mark.parametrize("changed", ["pid", "parent", "home"])
def test_orphan_shutdown_rechecks_process_before_signalling(run, changed):
    child = Mock(pid=123456)
    child.ppid.return_value = os.getpid()
    child.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.service", str(run.parent)]
    cleanup = memory_shutdown.prepare_child_shutdown(os.getpid(), child)
    assert cleanup is not None
    if changed == "pid":
        child.pid += 1
    elif changed == "parent":
        child.ppid.return_value += 1
    else:
        child.cmdline.return_value[-1] = str(run.parent / "other")
    with pytest.raises(RuntimeError, match="no longer matches"):
        memory_shutdown.force_stop_orphan(child, cleanup, deadline=time.monotonic())
    child.suspend.assert_not_called()
    child.children.assert_not_called()
    child.kill.assert_not_called()


@pytest.mark.parametrize("generation", ["g1", "g2"])
def test_discovery_withdrawn_before_supervisor_inspection(run, generation):
    child = Mock(pid=123456)
    child.ppid.return_value = os.getpid()
    child.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.service", str(run.parent)]
    (run / "service.json").unlink()
    _write(run / "swarm-result.json", generation=generation)
    before = _records(run)
    cleanup = memory_shutdown.prepare_child_shutdown(os.getpid(), child)
    assert _records(run) == before
    if generation != "g1":
        assert cleanup is None
        return
    assert cleanup is not None
    assert cleanup.reconcile(deadline=time.monotonic())
    assert not (run / "worker-session.json").exists()
    assert json.loads((run / "swarm-result.json").read_bytes())["state"] == "failed"


@pytest.mark.parametrize("broken_record", [None, "swarm-result.json", "local-server.lock"])
def test_only_stop_scan_and_portal_jobs_of_owned_local(run, monkeypatch, broken_record):
    if broken_record:
        (run / broken_record).unlink()
    home = str(run.parent)
    local = Mock()
    local.ppid.return_value = os.getpid()
    local.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.service", home]
    scan, portal, unrelated, other_home = Mock(), Mock(), Mock(), Mock()
    scan.cmdline.return_value = [
        "python", "-m", "jiuwen_memory_entry.local.cli", "scan", "run", "--background", "--home", home,
    ]
    portal.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.portal_agents", home, "sources"]
    unrelated.cmdline.return_value = ["python", "-m", "user_tool", home]
    other_home.cmdline.return_value = ["python", "-m", "jiuwen_memory_entry.local.portal_agents", "elsewhere"]
    local.children.return_value = [scan, portal, unrelated, other_home]
    monkeypatch.setattr(memory_shutdown.psutil, "Process", lambda pid: local)
    wait = Mock(return_value=([scan, portal], []))
    monkeypatch.setattr(memory_shutdown.psutil, "wait_procs", wait)
    memory_shutdown.force_stop_local(_owner(run), "worker_forced_exit")
    local.suspend.assert_called_once_with()
    assert set(wait.call_args.args[0]) == {scan, portal}
    scan.kill.assert_called_once_with()
    portal.kill.assert_called_once_with()
    unrelated.kill.assert_not_called()
    other_home.kill.assert_not_called()
    local.kill.assert_not_called()
