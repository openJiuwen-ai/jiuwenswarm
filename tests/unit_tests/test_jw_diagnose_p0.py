# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Isolated behavioral acceptance cases for runtime diagnostics."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from tests.unit_tests.test_jw_diagnose import PRIVATE, ROOT, SCRIPTS, clean_probe_startup, data, invoke


@pytest.fixture(autouse=True)
def scripts_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))


def test_logging_resolution_windows_and_preparation(data: Path):
    directory = data / "custom/run"
    directory.mkdir(parents=True)
    (data / "config/logging.yaml").write_text("logging:\n  log_path: custom\n  output: [file]")
    (directory / "jiuwen.log").write_text('{"timestamp":100}\n{"timestamp":115}\n')
    plan = invoke(data, "prepare", "--scenario", "memory", "--lang", "zh")
    assert plan["capabilities"]["log_bounds"]["core"] == [100, 115]
    assert plan["capabilities"]["core_path_resolved"]
    assert "--heap-interval" in plan["preparation"]["commands"][0]
    assert "--lang zh" in plan["preparation"]["commands"][1]
    assert not (data / "diagnostics").exists()


def test_scope_and_probe_identity(data: Path):
    from jwdiag.readiness import verified_probe

    row = {"identity": "31@2", "role": "worker", "pid": 31}
    path = data / "31.json"
    for identity, stamp in [("31@1", time.time()), ("31@2", time.time() - 20)]:
        path.write_text(json.dumps(dict(row, timestamp=stamp, identity=identity)))
        assert verified_probe(data, row) is None
    path.write_text(json.dumps(dict(row, timestamp=time.time())))
    assert verified_probe(data, row)["pid"] == 31
    assert invoke(data, "profile", "--identity", "wrong", expected=2)["error"] == "ValueError"


@pytest.mark.parametrize("service_dir", ["agent", "server"])
def test_freeze_and_replay_burst(data: Path, service_dir: str):
    log = data / "logs" / service_dir / "agent_server.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text(json.dumps({"observed_at": time.time(), "worker_loop_beat_age": 9, "last_rx_age": 0.1}) + "\n")
    result = invoke(data, "observe", "--interval", "5", "--duration", "1.4", "--lookback", "60")
    assert result["samples"] >= 3
    assert "loop" in result["incident"]["reasons"]
    assert result["incident"]["after"] >= 2
    log.unlink()
    args = ["report", "--diagnosis-id", result["diagnosis_id"], "--incident"]
    assert "首次触发现场" in invoke(data, *args, "--lang", "zh", text=True)
    assert "First incident" in invoke(data, *args, "--lang", "en", text=True)
    frozen = invoke(data, *args)
    assert "coverage" in result and "coverage" not in frozen
    assert frozen["samples"] == result["samples"]
    assert frozen["events"][0]["worker_loop_beat_age"] == 9


def test_protocol_attempts_and_unmatched_ack(data: Path):
    rows = [
        "[Worker] wire_sent request_id=r dispatch_id=d sequence=1 wire_id=a generation=1 requires_ack=True",
        "[Supervisor] wire_delivered request_id=r dispatch_id=d sequence=1 generation=1",
        "[Worker] delivery_ack_received wire_id=a generation=1 delivered=True",
        "[Worker] wire_sent request_id=r dispatch_id=d sequence=3 wire_id=b generation=1 requires_ack=True",
        "[Worker] wire_sent request_id=r dispatch_id=d sequence=3 wire_id=c generation=1 requires_ack=False",
        "[Worker] wire_sent request_id=r dispatch_id=d sequence=2 wire_id=q generation=1 requires_ack=False",
        "[Worker] delivery_ack_received wire_id=b generation=2 delivered=True",
        "[Worker] wire_sent request_id=r dispatch_id=d sequence=3 wire_id=b generation=2 requires_ack=True",
        "[Worker] wire_retained request_id=r dispatch_id=d sequence=4 generation=2 reason=no_ipc",
    ]
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(f"2025-03-04 05:06:0{i}.000 {row} payload={PRIVATE}\n" for i, row in enumerate(rows)))
    result = invoke(data, "timeline", "--request-id", "r")
    first, second = result["transport"]["routes"]
    assert first["acked"] == first["missing_ack"] == 1
    assert [r["kind"] for r in first["issues"]] == ["gap", "duplicate", "reordered"]
    assert [r["ms"] for r in first["hops"]] == [1000, 2000]
    assert second["generation"] == 2 and second["missing_ack"] == 0
    assert second["first_deviation"]["kind"] == "no_ipc"
    assert any(r["code"] == "ack_missing" for r in result["observations"])


def test_local_http_sse_connection_and_queue_rates(data: Path):
    log = data / "logs/agent/agent_server.log"
    events = [
        {"timestamp": 100 + i, "event_type": name, "request_id": "http", "connection_id": "c"}
        for i, name in enumerate(("socket.connect_started", "socket.connected", "http.request_started",
                                  "http.first_byte", "sse.open", "sse.first_event", "sse.completed"))
    ]
    events.extend({"observed_at": 101 + i, "worker_instance": "w", "generation": 1,
                   "ipc": {"send_pending": 2 * i, "receive_credit_control": True}} for i in range(3))
    log.write_text("".join(json.dumps(e) + "\n" for e in events))
    result = invoke(data, "analyze")
    assert len(result["transport"]["routes"][0]["hops"]) == 4
    assert result["transport"]["queues"][0]["net_per_sec"] == 2
    assert any(item["code"] == "backlog" for item in result["observations"])


def test_credit_monitor_real_protocol_and_cleanup():
    from jiuwenswarm.server.ipc.flow_control import ReceiveCredits
    from jwdiag.credits import CreditMonitor
    from jwdiag.transport import communication

    before = ReceiveCredits.received
    credits = ReceiveCredits(lambda message: None)
    monitor = CreditMonitor()
    try:
        monitor.sample()
        credits._state = "active"
        credits._rx_messages = 2
        credits._rx_bytes = 100
        credits.received(5)
        first = monitor.sample()
        credits.received(5)
        assert not credits.reserve(5)
        second = monitor.sample()
        credits.consumed(5)
        third = monitor.sample()
    finally:
        monitor.restore()
    assert before is ReceiveCredits.received
    leads = []
    samples = [{"monotonic": n, "ref": str(n), "processes": [{"identity": "w", "probe": {"ipc": ipc}}]}
               for n, ipc in enumerate([first, second, third])]
    result = communication([], samples, leads)
    assert result["credit_rates"][0]["remaining"]["rx"] == 0
    assert result["credit_rates"][1]["per_second"]["consumed"] == 1
    assert [item["code"] for item in leads] == ["credits"]


def test_cpu_flame_excludes_unrecognized_labels(data: Path):
    folded = data / "folded"
    folded.write_text(f"main (/{PRIVATE}/a.py:2);busy (b.py:3) 32\nmain (a.py:2) 8\n")
    svg = data / "chart.svg"
    result = invoke(data, "profile", "--input", str(folded), "--svg", str(svg))
    assert result["stack_samples"] == 40
    assert "b.py:3:busy" in svg.read_text() and PRIVATE not in svg.read_text()
    assert invoke(data, "profile", "--input", str(folded), "--svg", str(svg), expected=2)["error"] == "FileExistsError"


def test_equal_work_retention_and_native_gap(data: Path):
    target = data / "batches"
    code = """
import sys,tracemalloc
sys.path.insert(0,sys.argv[1])
import heap_probe
class OwnedPayload:
    def __init__(self):
        self.buffer = bytearray(400000)
retained = []
tracemalloc.start(5)
heap_probe.experiment(sys.argv[2],lambda:retained.append(OwnedPayload()),units=2,idle=0,force_gc=True,
                      retained_type="OwnedPayload")
"""
    subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(target)], check=True, timeout=40)
    result = invoke(data, "memory", "--experiment", str(target))
    assert result["trends"]["traced_bytes"]["per_unit"] > 350000
    assert result["holders"][0][:2] == ["OwnedPayload", "list"]
    assert any(r["code"] == "post_idle" for r in result["observations"])
    assert "空闲后" in invoke(data, "memory", "--experiment", str(target), "--lang", "zh", text=True)
    assert "After idle" in invoke(data, "memory", "--experiment", str(target), "--lang", "en", text=True)
    for index in range(4):
        path = target / f"{index}-idle.json"
        entry = json.loads(path.read_text())
        entry.update(traced_bytes=500000, rss=(20 + index * 4) * 1024**2, handles=10 + index)
        path.write_text(json.dumps(entry))
    result = invoke(data, "memory", "--experiment", str(target))
    assert result["trends"]["handles"]["persistent_growth"]
    assert any(r["code"] == "untraced" for r in result["observations"])


def test_memray_native_workload_if_available(data: Path):
    pytest.importorskip("memray")
    from heap_probe import native
    from jwdiag.memory import native_summary

    path = data / "workload.bin"
    with native(path):
        retained = bytearray(3000000)
    result = native_summary(path)
    assert result["live_bytes"] >= len(retained)
    assert result["native_traces"] and result["live_stacks"]


def test_competition_uses_deltas_and_birth():
    from jwdiag.host import competition

    prior = [{"pid": 1, "birth": 3, "cpu": 10, "io": 10}, {"pid": 2, "birth": 3, "cpu": 9}]
    current = [{"pid": 1, "birth": 3, "cpu": 12, "io": 30, "rss": 1},
               {"pid": 2, "birth": 4, "cpu": 13, "rss": 5}]
    rows = competition(prior, current, 2)
    assert rows[0]["cpu_pct"] == 100 and rows[0]["io_bytes_per_sec"] == 10
    assert "cpu_pct" not in rows[1]


@pytest.mark.usefixtures("clean_probe_startup")
def test_fault_injection_blocked_loop_starved_pool_and_deadlock(data: Path):
    """Use a real interpreter, event loop, executor and two contended locks."""
    from probe_launch import environment

    module = data / "fixture/jiuwenswarm/server/worker"
    module.mkdir(parents=True)
    for root in (module, module.parent, module.parent.parent):
        (root / "__init__.py").touch()
    (module / "main.py").write_text("""
import asyncio, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

async def compete(first, second):
    async with first:
        await asyncio.sleep(0)
        async with second:
            return

async def main():
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    a, b = asyncio.Lock(), asyncio.Lock()
    tasks = [asyncio.create_task(compete(a,b)), asyncio.create_task(compete(b,a))]
    loop.run_in_executor(None,time.sleep,6)
    loop.run_in_executor(None,time.sleep,0)
    await asyncio.sleep(0.2)
    Path("ready").touch()
    await asyncio.sleep(1)
    time.sleep(4)
    await asyncio.sleep(1.5)
    for task in tasks:
        task.cancel()

asyncio.run(main())
""")
    probes = data / "probes"
    env = environment(probes, 15, True, 0)
    env["PYTHONPATH"] = os.pathsep.join((env["PYTHONPATH"].split(os.pathsep)[0], str(data / "fixture")))
    command = [sys.executable, "-B", "-m", "jiuwenswarm.server.worker.main",
               "--socket", str(data / "run/runtime-case.sock")]
    with subprocess.Popen(command, cwd=data / "fixture", env=env) as target:
        try:
            for _ in range(100):
                if (data / "fixture/ready").exists() or target.poll() is not None:
                    break
                time.sleep(0.05)
            assert target.poll() is None and (data / "fixture/ready").exists()
            result = invoke(data, "observe", "--scenario", "stall", "--probe-dir", str(probes),
                            "--duration", "5.5", "--interval", "1", "--lang", "zh")
            assert target.wait(timeout=10) == 0
        finally:
            if target.poll() is None:
                target.terminate()
                target.wait(timeout=10)
    codes = {entry["code"] for entry in result["observations"]}
    assert {"schedule", "lock_cycle", "pool", "repeated_stack"} <= codes
    assert "busy_loop" not in codes
    runtime = result["runtime"][0]
    assert runtime["peak_lag"] >= 2 and runtime["pool_peak"] >= 1 and runtime["locks"]
    assert any("main.py" in p["stack"][-1] for p in runtime["persistent"])
    en = invoke(data, "report", "--diagnosis-id", result["diagnosis_id"], "--lang", "en", text=True)
    assert "wait cycle" in en and "thread" in en and "main.py" in en


def test_real_thread_owner_and_cancelled_async_wait():
    import threading

    from jwdiag.locks import edges, instrument_async, tracked
    from jwdiag.runtime import cycles

    lock = threading.Lock()
    with tracked(lock):
        def wait() -> None:
            with tracked(lock):
                pass

        thread = threading.Thread(target=wait)
        thread.start()
        for _ in range(100):
            if edges():
                break
            time.sleep(0.01)
        assert edges() == [{"waiter": f"thread-{thread.ident}", "owner": f"thread-{threading.get_ident()}",
                            "lock": id(lock)}]
        assert not cycles(edges())
    thread.join(timeout=2)
    assert not edges()

    async def exercise() -> None:
        lock = asyncio.Lock()
        async with lock:
            task = asyncio.create_task(lock.acquire())
            await asyncio.sleep(0)
            assert len(edges()) == 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not edges()

    original = asyncio.Lock.acquire
    restore = instrument_async()
    try:
        asyncio.run(exercise())
    finally:
        restore()
    assert asyncio.Lock.acquire is original


def test_incident_retention_over_two_hours_of_simulated_time(data: Path):
    from jwdiag.capture import Journal
    from jwdiag.incident import Incident

    trigger = Incident(data, 8192, 5)
    journal = Journal(data, 32768)
    for second in range(7201):
        current = {"timestamp": second, "monotonic": second, "system": {}, "processes": []}
        trigger.record(current, [], ["cpu"] if second in (30, 6000) else [])
        journal.append({"sample": current})
    assert journal.rolls > 2
    rows = (data / "incident.jsonl").read_text().splitlines()
    assert [json.loads(line)["sample"]["timestamp"] for line in rows] == list(range(25, 36))
    assert trigger.meta["before"] == 5 and trigger.meta["after"] == 5
    assert sum(p.stat().st_size for p in data.glob("*.jsonl")) <= 8192 + 32768


def test_missing_profile_and_limited_storage(data: Path, monkeypatch: pytest.MonkeyPatch):
    from jwdiag import profiles

    monkeypatch.setattr(profiles, "discover", lambda: [{"identity": "1@3", "role": "worker", "pid": 1}])
    monkeypatch.setattr(profiles.shutil, "which", lambda name: None)
    assert profiles.attach("1@3", 1, False, None)["attach"] == "missing"
    assert invoke(data, "snapshot", "--budget-mib", "20", "--storage-mib", "10", expected=2)["error"] == "ValueError"
    assert not (data / "diagnostics").exists()


def test_scoped_browser_har_redaction_and_failure(data: Path):
    source = data / "browser.har"
    entry = {
        "startedDateTime": "2025-04-01T12:00:00Z", "time": 410, "connection": 6,
        "timings": {"connect": 100, "send": 10, "wait": 200, "receive": 100},
        "request": {"url": PRIVATE, "headers": [{"name": "Authorization", "value": PRIVATE},
                                                 {"name": "X-Request-ID", "value": "rid"}]},
        "response": {"status": 503, "content": {"text": PRIVATE}},
        "_webSocketMessages": [{"time": 1743508801, "type": "send", "data": PRIVATE},
                               {"time": 1743508802, "type": "receive", "data": PRIVATE}],
    }
    source.write_text(json.dumps({"log": {"entries": [entry]}}))
    payload = invoke(data, "timeline", "--har", str(source), "--request-id", "rid")
    route = payload["transport"]["routes"][0]
    assert route["first_deviation"]["stage"] == "http.completed"
    assert [hop["ms"] for hop in route["hops"]] == [100, 310, 100, 1000]
    assert all(e["source"] == "har" for e in payload["events"])


def test_new_and_disappeared_allocations_do_not_imply_exact_counts(data: Path):
    first = {"format": "jw-heap-1", "identity": "1@2", "time": 1, "allocations": {"a.py:1": 900},
             "objects": {}, "tasks": {}, "traced_bytes": 900, "rss": 900}
    last = dict(first, time=2, allocations={"b.py:2": 2500}, traced_bytes=2500)
    a, b = data / "a", data / "b"
    a.write_text(json.dumps(first))
    b.write_text(json.dumps(last))
    diff = invoke(data, "compare", "--kind", "heap", "--baseline", str(a), "--target", str(b))
    assert not diff["matched_delta"]["allocations"]
    assert diff["entered_top"]["allocations"] == [["b.py:2", 2500]]
    assert diff["left_top"]["allocations"] == [["a.py:1", 900]]


def test_diagnostic_accuracy_on_labeled_windows():
    """Score detection against independently labeled normal and abnormal cases."""
    from collections import Counter

    from jwdiag.analysis import analyze
    from jwdiag.render import localize

    def measure(kind: str, n: int) -> list[dict]:
        samples = []
        events = []
        for step in range(5):
            cpu = 0.99 if kind == "cpu" else 0.1
            row = {"role": "worker", "identity": "9@99", "cpu_seconds": step * cpu,
                   "rss": 100000 + (step * 10000000 if kind == "rss_growth" else (step % 2) * n),
                   "handles": step + 10 if kind == "resource_growth" else 10}
            system = {"memory_pct": 95 if kind == "memory_pressure" else 40,
                      "cpu_pct": 99 if kind == "host_cpu" else 15,
                      "free_bytes": {"data": 1 if kind == "disk" else 10000000000}}
            samples.append({"processes": [row], "system": system, "monotonic": step, "timestamp": step,
                            "ref": f"s{step}"})
            events.append({"type": "supervisor.diagnostics", "generation": 1, "pid": 9, "timestamp": step,
                           "worker_loop_beat_age": 12 if kind == "loop" else 0,
                           "event_loop_lag_seconds": 3 if kind == "front_lag" else 0,
                           "forward_queued": step if kind == "backlog" else 0, "ref": f"e{step}"})
        result = analyze({"samples": samples, "events": events, "session": {}, "since": 0, "until": 4,
                          "gaps": Counter(), "capabilities": {"core_config": "present",
                          "runtime_trace_configured": True, "session_trace_configured": True}})
        localize(result, "en")
        localize(result, "zh")
        return result["observations"]

    faults = ["loop", "front_lag", "backlog", "cpu", "host_cpu", "memory_pressure", "disk",
              "rss_growth", "resource_growth"]
    for case in faults:
        observed = measure(case, 1)
        assert any(item["code"] == case for item in observed)
        assert all(item["refs"] and item["message"] for item in observed)
    assert sum(bool(measure("normal", n)) for n in range(20)) == 0


def test_worker_exit_and_recovery_trace_attribute_projection(data: Path):
    import sqlite3
    import zlib

    folder = data / ".trace/runtime/front"
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / "run.sqlite3")
    try:
        db.execute("CREATE TABLE meta(run_id,role,pid,worker_instance,generation)")
        db.execute("INSERT INTO meta VALUES ('run','front',22,NULL,1)")
        db.execute("CREATE TABLE span_records(trace_id,span_id,parent_span_id,name,outcome,start_ns,end_ns,"
                   "ingest_seq,raw_json BLOB)")
        for n, name in enumerate(("worker.exited", "worker.restart"), 1):
            attrs = [
                {"key": "runtime.worker_instance", "value": {"stringValue": "worker-old"}},
                {"key": "runtime.worker_pid", "value": {"intValue": "33"}},
                {"key": "runtime.reason_code", "value": {"stringValue": "process_exit"}},
                {"key": "unrelated", "value": {"stringValue": PRIVATE}},
            ]
            if n == 1:
                attrs.append({"key": "runtime.exit_code", "value": {"intValue": "7"}})
            payload = {"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": attrs}]}]}]}
            blob = zlib.compress(json.dumps(payload).encode())
            db.execute("INSERT INTO span_records VALUES ('t',?,NULL,?,'ok',?,?,?,?)",
                       (str(n), name, n * 10**9, n * 10**9 + 100, n, blob))
        db.commit()
    finally:
        db.close()
    events = invoke(data, "timeline")["transport"]["lifecycle"]
    assert events[0]["worker_exit_code"] == 7 and events[0]["worker_pid"] == 33
    assert events[1]["reason_code"] == "process_exit"
    assert events[0]["worker_instance"] == events[1]["worker_instance"] == "worker-old"


def test_busy_gateway_lock_not_misdiagnosed_as_worker(data: Path):
    event = {"observed_at": 100, "worker_loop_beat_age": 10, "forward_request_id": "r",
             "gateway": {"lock_wait_seconds": 10, "ws_send_seconds": 0},
             "ipc": {"last_rx_age": 0.008, "write_lock_seconds": 0.0001}}
    (data / "logs/agent/agent_server.log").write_text(json.dumps(event) + "\n")
    result = invoke(data, "analyze", "--request-id", "r")
    codes = {item["code"] for item in result["observations"]}
    assert "gateway_lock" in codes and "ipc_alive" not in codes and "gateway_send" not in codes


@pytest.mark.parametrize(
    ("cpu_delta", "lag", "busy"),
    [(0.9, 2.0, True), (0.7, 2.0, False), (0.9, 0.2, False)],
)
def test_runtime_busy_loop_requires_cpu_progress_and_delayed_loop(cpu_delta: float, lag: float, busy: bool):
    from jwdiag.runtime import inspect_runtime

    samples = []
    for step in range(2):
        probe = {"timestamp": step, "runtime": {}, "threads": [], "tasks": [], "waits": [],
                 "loops": [{"loop": 1, "thread": "thread-1", "lag": lag if step else 0}]}
        worker = {"role": "worker", "identity": "7@1", "cpu_seconds": step * cpu_delta, "probe": probe}
        samples.append({"ref": f"sample-{step}", "system": {}, "timestamp": step, "monotonic": step,
                        "processes": [worker]})

    leads = []
    inspect_runtime({"samples": samples}, leads)
    assert [lead["refs"] for lead in leads if lead["code"] == "busy_loop"] == (
        [["sample-0", "sample-1"]] if busy else []
    )


@pytest.mark.slow
@pytest.mark.usefixtures("clean_probe_startup")
def test_prelaunch_probe_captures_cpu_allocations_tasks_and_sockets(data: Path):
    from probe_launch import environment

    module = data / "heap-fixture/jiuwenswarm/server/worker"
    module.mkdir(parents=True)
    for root in (module, module.parent, module.parent.parent):
        (root / "__init__.py").touch()
    (module / "main.py").write_text("""
import asyncio, os, socket, time
from pathlib import Path

async def main():
    Path("started").touch()
    await asyncio.sleep(0.8)
    until = time.monotonic() + 4
    while time.monotonic() < until:
        pass
    # Poll the exact file. Directory iteration can add a transient descriptor to the baseline.
    probes = Path("../probes")
    while not (probes / f"heap-{os.getpid()}-0.json").is_file():
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.3)
    allocations = [bytearray(2000000) for _ in range(4)]
    files = [open("started") for _ in range(4)]
    connections = [socket.socket() for _ in range(3)]
    for sock in connections:
        sock.bind(("127.0.0.1",0))
        sock.listen()
    tasks = [asyncio.create_task(asyncio.sleep(60)) for _ in range(10)]
    try:
        while not (probes / f"heap-{os.getpid()}-1.json").is_file():
            await asyncio.sleep(0.1)
    finally:
        for handle in files + connections:
            handle.close()
        for task in tasks:
            task.cancel()

asyncio.run(asyncio.wait_for(main(),timeout=35))
""")
    probes = data / "probes"
    env = environment(probes, 35, False, 10)
    env["PYTHONPATH"] = os.pathsep.join((env["PYTHONPATH"].split(os.pathsep)[0], str(data / "heap-fixture")))
    command = [sys.executable, "-B", "-m", "jiuwenswarm.server.worker.main",
               "--socket", str(data / "run/runtime-heap.sock")]
    with subprocess.Popen(command, cwd=data / "heap-fixture", env=env) as target:
        try:
            for _ in range(100):
                if (data / "heap-fixture/started").exists() or target.poll() is not None:
                    break
                time.sleep(0.05)
            assert target.poll() is None and (data / "heap-fixture/started").exists()
            result = invoke(data, "observe", "--scenario", "cpu", "--duration", "5.5", "--interval", "1",
                            "--probe-dir", str(probes))
            assert target.wait(timeout=38) == 0
        finally:
            if target.poll() is None:
                target.terminate()
                target.wait(timeout=10)
    assert result["runtime"][0]["runtime"]["tracing"]
    assert result["runtime"][0]["peak_lag"] > 2
    worker, = (row for row in result["processes"] if row["role"] == "worker")
    # The shared CI host controls the fraction of a core the Worker receives.
    assert worker["cpu_pct_one_core"] > 0
    heaps = sorted(probes.glob("heap-*.json"))
    result = invoke(data, "compare", "--kind", "heap", "--baseline", str(heaps[0]), "--target", str(heaps[1]))
    assert result["traced_bytes_delta"] > 7000000
    assert result["resource_delta"]["pending_tasks"] >= 10
    if os.name != "nt":
        assert result["resource_delta"]["handles"] >= 7
    assert any("main.py" in name for name, _ in result["entered_top"]["allocations"])


@pytest.mark.slow
@pytest.mark.skipif(not os.environ.get("JW_DIAGNOSE_SOAK_SECONDS"), reason="Opt in to launch the isolated local app")
def test_default_launch_soak_and_overhead(tmp_path: Path):
    """Exercise the installed launcher and verify both report languages from one collection."""
    seconds = int(os.environ["JW_DIAGNOSE_SOAK_SECONDS"])
    assert 60 <= seconds <= 86300
    probes = tmp_path / "probes"
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    root = home / ".jiuwenswarm"
    allowed = ("PATH", "LANG", "VIRTUAL_ENV", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "PATHEXT")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), JIUWENSWARM_HOME=str(home), JIUWENSWARM_DATA_DIR=str(root),
               PYTHONPATH=str(ROOT), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    sockets = []
    try:
        for name in ("GATEWAY", "WEB", "AGENT_SERVER", "FRONTEND", "OFFICE_TLS"):
            listener = socket.socket()
            sockets.append(listener)
            listener.bind(("127.0.0.1", 0))
            env[f"JIUWENSWARM_{name}_PORT"] = str(listener.getsockname()[1])
            env[f"{name}_HOST"] = "127.0.0.1"
        subprocess.run(["jiuwenswarm-init"], env=env, cwd=ROOT, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=True)
    finally:
        for listener in sockets:
            listener.close()
    command = [sys.executable, "-B", str(SCRIPTS / "probe_launch.py"), "--directory", str(probes),
               "--seconds", str(seconds + 90), "--ipc"]
    children = set()
    with (tmp_path / "startup.log").open("wb") as output:
        target = subprocess.Popen(command, env=env, cwd=ROOT, stdout=output, stderr=output,
                                  stdin=subprocess.DEVNULL, start_new_session=os.name != "nt")
        try:
            owner = psutil.Process(target.pid)
            for _ in range(60):
                assert target.poll() is None
                children.update(owner.children(recursive=True))
                if any(json.loads(p.read_bytes())["role"] == "worker" for p in probes.glob("*.json")):
                    break
                time.sleep(1)
            command = [sys.executable, "-B", str(SCRIPTS / "diagnose.py"), "observe", "--probe-dir", str(probes),
                       "--duration", str(seconds), "--interval", "1", "--scenario", "ipc", "--format", "json"]
            result = subprocess.run(command, env=env, cwd=ROOT, capture_output=True, timeout=seconds + 60, check=True)
            report = json.loads(result.stdout)
            assert target.poll() is None
            assert {"launcher", "app", "agentserver", "worker", "gateway", "web"} <= {
                row["role"] for row in report["runtime"]
            }
            coverage = report["coverage"]
            assert coverage["requested_seconds"] == seconds
            assert coverage["sampled_seconds"] >= seconds - 1
            assert coverage["workers"] and 0 < coverage["retained_samples"] <= coverage["samples"]
            assert report["observer"]["rss_peak"] < 100 * 1024**2
            assert report["observer"]["cpu_pct_one_core"] <= 2.0
            for lang in ("en", "zh"):
                saved = invoke(root, "report", "--diagnosis-id", report["diagnosis_id"], "--lang", lang)
                assert saved["window"] == report["window"]
                assert saved["observer"] == report["observer"]
                assert saved["coverage"] == coverage
        finally:
            if target.poll() is None:
                children.update(owner.children(recursive=True))
                target.terminate()
                try:
                    target.wait(timeout=40)
                except subprocess.TimeoutExpired:
                    target.kill()
                    target.wait(timeout=10)
            for child in children:
                try:
                    if child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
                        child.terminate()
                except psutil.NoSuchProcess:
                    continue
            _, alive = psutil.wait_procs(children, timeout=20)
            assert not [p.pid for p in alive if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]


def test_large_peer_generations_and_supervisor_epoch_are_independent(data: Path):
    generation = 8421091095919331358
    events = [
        {"event_type": "worker.wire_sent", "timestamp": 100, "request_id": "r", "wire_id": "w",
         "dispatch_id": "d", "generation": generation, "requires_ack": True},
        {"event_type": "worker.delivery_ack_received", "timestamp": 101, "wire_id": "w",
         "generation": generation + 1, "delivered": True},
    ]
    for index in range(3):
        events.append({"observed_at": 105 + index, "worker_instance": "a", "generation": 1,
                       "worker_loop_beat_age": 5 + index,
                       "worker_stall_context": {"request_id": "r", "dispatch_id": "d",
                       "stack": [{"file": "/source/main.py", "function": "blocked", "line": 10}]}})
    (data / "logs/agent/agent_server.log").write_text("".join(json.dumps(e) + "\n" for e in events))
    result = invoke(data, "analyze", "--request-id", "r")
    assert len(result["transport"]["routes"]) == 1
    route = result["transport"]["routes"][0]
    assert route["generation"] == generation and route["missing_ack"] == 1
    assert result["events"][-1]["supervisor_generation"] == 1
    assert any(r["code"] == "worker_stack" for r in result["observations"])


def test_heap_series_keeps_missing_readings_in_their_round(data: Path):
    (data / "experiment.json").write_text(json.dumps({"units": 2, "rounds": 3}))
    for index in range(4):
        for offset, phase in enumerate(("busy", "idle")):
            row = {
                "format": "jw-heap-1", "identity": "31@2", "time": index * 2 + offset,
                "rss": 1024**2 * (index + 1), "traced_bytes": 40000, "handles": 3 + index,
            }
            if not index and phase == "idle":
                del row["rss"]
            if index == 2 and phase == "busy":
                row["handles"] = None
            (data / f"{index}-{phase}.json").write_text(json.dumps(row))
    args = ["memory", "--experiment", str(data)]
    result = invoke(data, *args)
    assert result["rss_delta"] is None and result["trends"]["rss"]["idle"][0] is None
    assert "per_unit" not in result["trends"]["rss"]
    assert result["trends"]["handles"]["recovered"] == [0, 0, None, 0]
    assert result["trends"]["handles"]["per_unit"] == 0.5
    assert "部分读数缺失" in invoke(data, *args, "--lang", "zh", text=True)
    path = data / "0-idle.json"
    row = json.loads(path.read_text())
    row.update(rss=1024**2, traced_bytes=None)
    path.write_text(json.dumps(row))
    result = invoke(data, *args, "--lang", "en")
    assert result["trends"]["rss"]["persistent_growth"]
    assert not any(item["code"] == "untraced" for item in result["observations"])
    assert any("Missing readings" in item["message"] for item in result["observations"])
