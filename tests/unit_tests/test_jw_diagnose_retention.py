# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Validate retention evidence against real Python ownership and adversarial snapshot gaps."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TextIO

import pytest

from tests.unit_tests.test_jw_diagnose import PRIVATE, ROOT, SCRIPTS, clean_probe_startup, data, invoke


def test_heap_snapshot_publishes_only_complete_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import heap_probe

    destination = tmp_path / "heap-10-0.json"
    payload = {"identity": "10@2", "traced_bytes": 1234}

    def interrupted_dump(data: dict, stream: TextIO, *, ensure_ascii: bool) -> None:
        stream.write('{"identity":')
        stream.flush()
        assert not destination.exists()
        raise OSError("interrupted snapshot")

    with monkeypatch.context() as patch:
        patch.setattr(heap_probe.json, "dump", interrupted_dump)
        with pytest.raises(OSError, match="interrupted snapshot"):
            heap_probe._write(destination, payload)
    assert not list(tmp_path.iterdir())
    heap_probe._write(destination, payload)
    with pytest.raises(FileExistsError):
        heap_probe._write(destination, {"traced_bytes": 0})
    assert list(tmp_path.iterdir()) == [destination]
    assert json.loads(destination.read_bytes()) == payload
    if os.name != "nt":
        assert destination.stat().st_mode & 0o077 == 0


def test_real_lru_ownership_plateau_and_release(data: Path):
    experiment = data / "batches"
    code = """
import functools, sys, tracemalloc
sys.path.insert(0, sys.argv[1])
import heap_probe
class CachedPayload:
    def __init__(self):
        self.secret = sys.argv[3]
        self.buffer = bytearray(180000)
@functools.lru_cache(maxsize=None)
def remember(key):
    return CachedPayload()
@functools.lru_cache(maxsize=2)
def bounded(key):
    return bytearray(128)
def work():
    key = (sys.argv[3], remember.cache_info().currsize)
    remember(key)
    bounded(key)
tracemalloc.start(8)
heap_probe.experiment(sys.argv[2], work, idle=0, force_gc=True, retained_type='CachedPayload')
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(experiment), PRIVATE], cwd=ROOT,
                   check=True, timeout=45)
    args = ["memory", "--experiment", str(experiment)]
    report = invoke(data, *args)
    detail = report["retention"]
    assert detail["basis"] == "equal_idle"
    assert detail["owner"]["counts"] == [1, 2, 3, 4]
    assert detail["owner"]["cache_site"].endswith(":remember")
    assert detail["owner"]["paths"][0]["samples"] == 4
    assert any(row["per_unit"] >= 180000 for row in detail["sites"]["allocations"])
    assert {row["code"] for row in report["observations"]} >= {
        "retaining_path", "at_capacity", "unbounded_growth", "growing_stack",
    }
    assert "观测到的持有缓存" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Repeated owner path" in invoke(data, *args, "--lang", "en", text=True)
    assert all(PRIVATE not in path.read_text() for path in experiment.iterdir())


def test_periodic_real_tasks_do_not_survive_cancellation(data: Path):
    code = """
import asyncio, os, sys, tracemalloc
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import heap_probe
async def linger():
    await asyncio.sleep(100)
async def main():
    tracemalloc.start()
    root = Path(sys.argv[2])
    tasks = []
    for i in range(4):
        if i:
            tasks.append(asyncio.create_task(linger()))
        if i == 3:
            tasks[0].cancel()
            await asyncio.gather(tasks[0], return_exceptions=True)
        await asyncio.sleep(0)
        heap_probe.snapshot(root/f'heap-{os.getpid()}-{i}.json')
asyncio.run(main())
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(data)], cwd=ROOT, check=True, timeout=35)
    args = ["memory", "--snapshots", str(data)]
    report = invoke(data, *args)
    run, = report["heap_runs"]
    assert run["basis"] == "periodic"
    assert run["counters"]["pending_tasks"] == [1, 2, 3, 3]
    cohort, = run["surviving_tasks"]
    assert cohort["first_index"] == 2 and cohort["count"] == 1 and cohort["site"].endswith(":linger")
    assert "持续等待起点" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Periodic heap samples" in invoke(data, *args, "--lang", "en", text=True)


def _record(pid: int, index: int) -> dict:
    return {
        "format": "jw-heap-1", "identity": f"{pid}@1", "time": index + 10, "rss": 5000000 * (index + 1),
        "traced_bytes": 100000 * (index + 1), "tracer_bytes": 100000 * (index + 1),
        "allocations": {"cache.py:3": index + 1} if index != 1 else {},
        "task_tokens": {"3": "job.py:5:run"} if index else {}, "pending_tasks": 1,
    }


def test_snapshot_groups_never_bridge_missing_samples_or_births(data: Path):
    for pid in range(30, 35):
        for i in range(4):
            row = _record(pid, i)
            if pid == 31 and i == 1:
                continue
            if pid == 32 and i >= 2:
                row["identity"] = "32@2"
            if pid == 33 and i == 3:
                row["time"] = 9
            path = data / f"heap-{pid}-{i}.json"
            path.write_text("{partial" if pid == 34 and i == 2 else json.dumps(row))
    result = invoke(data, "memory", "--snapshots", str(data))
    run, = result["heap_runs"]
    assert run["identity"] == "30@1"
    assert not run["sites"]["allocations"] and not run["surviving_tasks"]
    codes = {lead["code"] for lead in result["observations"]}
    assert codes >= {"heap_incomplete", "tracer_growth", "untraced", "periodic_growth"}
    assert not codes.intersection({"post_idle", "growing_stack", "surviving_task"})


@pytest.mark.usefixtures("clean_probe_startup")
def test_owner_selection_requires_explicit_heap_sampling(data: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from probe_launch import environment

    target = data / "probes"
    with pytest.raises(ValueError, match="^retained_type$"):
        environment(target, 30, False, 0, retained_type="PendingRequest")
    with pytest.raises(ValueError, match="^retained_type$"):
        environment(target, 30, False, 10, retained_type="../invalid")
    assert not target.exists()
    assert environment(target, 30, False, 10, retained_type="PendingRequest")["JW_DIAGNOSE_RETAINED_TYPE"] == "PendingRequest"


def test_memray_end_live_delta_and_stack_changes(data: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("memray")
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from heap_probe import native
    from jwdiag.memory import native_summary
    from jwdiag.render import markdown

    before, after = data / "before.bin", data / "after.bin"
    buffers = []
    for path, amount in ((before, 200000), (after, 2500000)):
        with native(path):
            buffers.append(bytearray(amount))
    result = native_summary(after, before)
    diff = result["native_comparison"]
    assert diff["live_delta"] > 2000000
    assert any(row["delta"] > 2000000 for row in diff["changes"])
    assert "相对 Memray 基线" in markdown(result, "zh")
    assert "Changes from the Memray baseline" in markdown(result, "en")
    with pytest.raises(ValueError):
        native_summary(after, after)
