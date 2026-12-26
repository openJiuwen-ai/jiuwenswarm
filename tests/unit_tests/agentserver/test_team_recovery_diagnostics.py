# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded incident files survive Worker replacement without mixed stderr."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jiuwenswarm.server.supervisor.diagnostics import process_resources


def test_resource_collection_failure_is_not_a_supervisor_failure(monkeypatch):
    import psutil

    def unavailable():
        raise OSError("OS counters unavailable")

    monkeypatch.setattr(psutil, "virtual_memory", unavailable)
    assert process_resources(os.getpid()) == {"resources_unavailable": "OSError"}


@pytest.mark.asyncio
async def test_supervisor_dump_contains_resource_evidence(monkeypatch):
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    monkeypatch.delenv("JIUWEN_WORKER_LOG_DIR", raising=False)
    data = Path(os.environ["JIUWENSWARM_DATA_DIR"])
    config = data / "config" / "config.yaml"
    config.write_text("logging:\n  worker:\n    dir: .trace/worker-logs\n", encoding="utf-8")
    supervisor = RuntimeSupervisor(Readiness(), socket_path=str(data / "ipc" / "worker"))
    supervisor._worker_pid = os.getpid()

    supervisor._write_diagnostics("runtime worker closed")

    path, = (data / ".trace" / "worker-logs" / "worker").glob("supervisor-*.txt")
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["reason"] == "runtime worker closed"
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
    monkeypatch.setattr(diagnostics, "_fault_resources", ExitStack())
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
        assert all_threads is False
        if file is not None and fail_enable:
            raise OSError("fault handler unavailable")
        assert file is (None if fail_enable else opened[0])
        events.append("enable")

    def disable():
        assert all(not output.closed for output in opened) or fail_enable
        events.append("disable")

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(diagnostics.faulthandler, "enable", enable)
    monkeypatch.setattr(diagnostics.faulthandler, "disable", disable)
    try:
        diagnostics.enable_worker_diagnostics()
        diagnostics.enable_worker_diagnostics()
        assert len(opened) == 1
        assert opened[0].closed is fail_enable
        assert diagnostics._enabled is True
    finally:
        diagnostics.disable_worker_diagnostics()
    assert opened[0].closed
    assert diagnostics._enabled is False
    diagnostics.disable_worker_diagnostics()
    assert events == ["enable", "disable"]


def test_native_process_abort_leaves_its_own_fault_file(tmp_path):
    env = dict(os.environ)
    env["JIUWENSWARM_DATA_DIR"] = str(tmp_path / "data")
    old_directory = tmp_path / "data" / "logs" / "worker"
    old_directory.mkdir(parents=True)
    for index in range(10):
        old = old_directory / f"worker-old-{index}.fault.log"
        old.write_text("old", encoding="utf-8")
        old.with_suffix(".log.1").write_bytes(b"previous")
        old.with_suffix(".log.tmp").write_bytes(b"incomplete")
    source = Path(__file__).resolve().parents[3]
    env["PYTHONPATH"] = str(source)
    # Disable Windows' interactive crash dialog only in this expendable child.
    code = (
        "import os, sys\n"
        "if sys.platform == 'win32':\n"
        " import ctypes; ctypes.windll.kernel32.SetErrorMode(0x0002)\n"
        "from jiuwenswarm.server.worker.diagnostics import enable_worker_diagnostics\n"
        "from jiuwenswarm.server.worker import output_logs\n"
        "from jiuwenswarm.common.paths import get_worker_logs_dir\n"
        "import time\n"
        "output_logs._FAULT_LOG_CHECK_INTERVAL = 0.02\n"
        "enable_worker_diagnostics()\n"
        "path, = get_worker_logs_dir().glob(f'worker-{os.getpid()}-*.fault.log')\n"
        "with path.open('r+b', buffering=0) as f:\n"
        " f.truncate(5 * 1024 * 1024 + 1)\n"
        " deadline = time.monotonic() + 5\n"
        " while os.fstat(f.fileno()).st_size:\n"
        "  assert time.monotonic() < deadline, 'standalone fault file was not trimmed'\n"
        "  time.sleep(0.01)\n"
        "def abort_worker():\n"
        " os.abort()\n"
        "abort_worker()\n"
    )
    completed = subprocess.run([sys.executable, "-X", "utf8", "-c", code], env=env,
                               cwd=tmp_path, capture_output=True, timeout=60)
    assert completed.returncode != 0
    files = list((tmp_path / "data").rglob("worker-*.fault.log"))
    assert len(files) == 8
    current = [path for path in files if not path.name.startswith("worker-old-")]
    assert len(current) == 1
    report = current[0].read_text(encoding="utf-8")
    assert "Fatal Python error" in report
    assert "in abort_worker" in report
    # The maintenance thread is still running when the child aborts.
    assert "output_logs.py" not in report
    assert current[0].with_suffix(".log.1").stat().st_size == 5 * 1024 * 1024
    assert set(old_directory.glob("*.fault.log.1")) == {path.with_suffix(".log.1") for path in files}
    assert set(old_directory.glob("*.fault.log.tmp")) == {
        path.with_suffix(".log.tmp") for path in files if path != current[0]
    }
