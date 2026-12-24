# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded incident files survive Worker replacement without mixed stderr."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from jiuwenswarm.server.supervisor.diagnostics import dump_runtime_state, process_resources


def test_resource_collection_failure_is_not_a_supervisor_failure(monkeypatch):
    import psutil

    def unavailable():
        raise OSError("OS counters unavailable")

    monkeypatch.setattr(psutil, "virtual_memory", unavailable)
    assert process_resources(os.getpid()) == {"resources_unavailable": "OSError"}


@pytest.fixture
def stall_sampler(monkeypatch, tmp_path):
    from jiuwenswarm.common import paths
    from jiuwenswarm.server.worker import diagnostics

    def unexpected_native_timer(*args, **kwargs):
        pytest.fail("Worker must not schedule an unlocked native stack walk")

    monkeypatch.setattr(paths, "get_worker_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(diagnostics, "_STALL_DUMP_TIMEOUT", 0.05)
    monkeypatch.setattr(diagnostics.faulthandler, "enable", lambda **kwargs: None)
    monkeypatch.setattr(diagnostics.faulthandler, "disable", lambda: None)
    monkeypatch.setattr(diagnostics.faulthandler, "dump_traceback_later", unexpected_native_timer)
    diagnostics.enable_worker_diagnostics()
    try:
        yield diagnostics
    finally:
        diagnostics.disable_worker_diagnostics()


@pytest.mark.parametrize("error", [OSError, TypeError, MemoryError])
def test_diagnostic_storage_error_does_not_break_worker_heartbeat(monkeypatch, stall_sampler, error):
    attempts = []
    finished = threading.Event()

    def unavailable(*, file, all_threads):
        attempts.append(threading.current_thread())
        finished.set()
        if len(attempts) == 1:
            raise error("sample failed")

    monkeypatch.setattr(stall_sampler.faulthandler, "dump_traceback", unavailable)
    for _ in range(2):
        finished.clear()
        stall_sampler.arm_stall_dump(beat_age=0.0)
        assert finished.wait(3)
    assert attempts == [stall_sampler._stall_thread] * 2


@pytest.mark.parametrize("stale_reference", [False, True])
def test_stall_sampler_restarts_after_early_exit(monkeypatch, stall_sampler, stale_reference):
    with monkeypatch.context() as patch:
        patch.setattr(stall_sampler, "_watch_stalls", lambda: None)
        with stall_sampler._stall_changed:
            stall_sampler.arm_stall_dump()
            stopped = stall_sampler._stall_thread
        stopped.join(timeout=3)
    assert stall_sampler._stall_thread is None
    if stale_reference:
        monkeypatch.setattr(stall_sampler, "_stall_thread", stopped)

    captured = threading.Event()
    monkeypatch.setattr(stall_sampler.faulthandler, "dump_traceback", lambda **kwargs: captured.set())
    stall_sampler.arm_stall_dump(beat_age=0.0)
    assert captured.wait(3)


def test_stall_dump_is_synchronous_one_shot_and_rearmable(monkeypatch, stall_sampler):
    output = stall_sampler._fault_output
    output.truncate(5 * 1024 * 1024 + 1)
    captured = threading.Event()
    calls = []
    dump = stall_sampler.faulthandler.dump_traceback

    def record(*, file, all_threads):
        dump(file=file, all_threads=all_threads)
        calls.append((threading.current_thread(), all_threads))
        captured.set()

    monkeypatch.setattr(stall_sampler.faulthandler, "dump_traceback", record)
    stall_sampler.arm_stall_dump()
    sampler = stall_sampler._stall_thread
    assert captured.wait(3)
    captured.clear()
    assert not captured.wait(0.15)
    stall_sampler.arm_stall_dump()
    assert captured.wait(3)
    assert calls == [(sampler, True)] * 2
    text = Path(output.name).read_text(encoding="utf-8")
    assert text.startswith("Timeout (0:00:00.050000)!\n")
    assert text.count("Timeout (") == 2
    assert "in _watch_stalls" in text
    assert "in test_stall_dump_is_synchronous_one_shot_and_rearmable" in text


def test_shutdown_does_not_reuse_a_descriptor_during_a_slow_dump(monkeypatch, stall_sampler):
    entered = threading.Event()
    resume = threading.Event()
    output = stall_sampler._fault_output

    def slow_dump(*, file, all_threads):
        entered.set()
        if resume.wait(5):
            os.write(file, b"sample complete")

    monkeypatch.setattr(stall_sampler.faulthandler, "dump_traceback", slow_dump)
    stall_sampler.arm_stall_dump()
    sampler = stall_sampler._stall_thread
    try:
        assert entered.wait(3)
        stall_sampler.arm_stall_dump()
        stall_sampler.cancel_stall_dump()
        stall_sampler.disable_worker_diagnostics()
        assert output.closed
        assert sampler.is_alive()
        stall_sampler.enable_worker_diagnostics()
        stall_sampler.arm_stall_dump()
        replacement = stall_sampler._stall_thread
    finally:
        resume.set()
        sampler.join(timeout=3)
    assert not sampler.is_alive()
    assert stall_sampler._stall_thread is replacement
    assert Path(output.name).read_bytes().endswith(b"sample complete")


@pytest.mark.asyncio
async def test_supervisor_dump_contains_resource_evidence(tmp_path):
    snapshot = {"reason": "runtime worker closed", "resources": process_resources(os.getpid())}
    path = dump_runtime_state(tmp_path, snapshot)
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["resources"]["rss"] > 0
    assert first["resources"]["threads"] > 0
    assert "command_line" not in first["resources"]


@pytest.mark.parametrize("fail_enable", [False, True])
def test_fault_file_is_closed_after_handlers_or_failed_enable(monkeypatch, tmp_path, fail_enable):
    from contextlib import ExitStack
    from jiuwenswarm.common import paths
    from jiuwenswarm.server.worker import diagnostics

    monkeypatch.setattr(paths, "get_worker_logs_dir", lambda: tmp_path / "worker")
    monkeypatch.setattr(diagnostics, "_enabled", False)
    monkeypatch.setattr(diagnostics, "_fault_output", None)
    monkeypatch.setattr(diagnostics, "_fault_resources", ExitStack())
    monkeypatch.setattr(diagnostics, "_last_arm", None)
    opened = []
    events = []
    original_open = Path.open
    fault_directory = tmp_path / "worker"

    def open_file(path, *args, **kwargs):
        output = original_open(path, *args, **kwargs)
        if path.parent == fault_directory:
            opened.append(output)
        return output

    def enable(*, file=None, all_threads=True):
        if file is not None and fail_enable:
            raise OSError("fault handler unavailable")
        events.append("enable")

    def disable():
        assert all(not output.closed for output in opened) or fail_enable
        events.append("disable")

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(diagnostics.faulthandler, "enable", enable)
    monkeypatch.setattr(diagnostics.faulthandler, "disable", disable)
    monkeypatch.setattr(diagnostics.faulthandler, "cancel_dump_traceback_later", lambda: events.append("cancel"))
    try:
        diagnostics.enable_worker_diagnostics()
        diagnostics.enable_worker_diagnostics()
        assert len(opened) == 1
        assert opened[0].closed is fail_enable
        assert diagnostics._enabled is True
        diagnostics.arm_stall_dump()
        sampler = diagnostics._stall_thread
        assert sampler is not None and sampler.is_alive()
    finally:
        diagnostics.disable_worker_diagnostics()
    assert events == ["enable", "disable"]
    assert not sampler.is_alive()
    assert opened[0].closed
    assert diagnostics._fault_output is None
    assert diagnostics._enabled is False
    diagnostics.disable_worker_diagnostics()


def test_native_process_abort_leaves_its_own_fault_file(tmp_path):
    env = dict(os.environ)
    env["JIUWENSWARM_DATA_DIR"] = str(tmp_path / "data")
    old_directory = tmp_path / "data" / "logs" / "worker"
    old_directory.mkdir(parents=True)
    for index in range(10):
        (old_directory / f"worker-old-{index}.fault.log").write_text("old", encoding="utf-8")
    source = Path(__file__).resolve().parents[3]
    env["PYTHONPATH"] = str(source)
    # Disable Windows' interactive crash dialog only in this expendable child.
    code = (
        "import os, sys\n"
        "if sys.platform == 'win32':\n"
        " import ctypes; ctypes.windll.kernel32.SetErrorMode(0x0002)\n"
        "from jiuwenswarm.server.worker.diagnostics import enable_worker_diagnostics\n"
        "enable_worker_diagnostics()\n"
        "os.abort()\n"
    )
    completed = subprocess.run([sys.executable, "-X", "utf8", "-c", code], env=env,
                               cwd=tmp_path, capture_output=True, timeout=60)
    assert completed.returncode != 0
    files = list((tmp_path / "data").rglob("worker-*.fault.log"))
    assert len(files) == 8
    current = [path for path in files if not path.name.startswith("worker-old-")]
    assert len(current) == 1
    assert "Fatal Python error" in current[0].read_text(encoding="utf-8")
