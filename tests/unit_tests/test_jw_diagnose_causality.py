# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Check dispatch, frame, Worker and session associations using isolated captures."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import pytest

from tests.unit_tests.test_jw_diagnose import PRIVATE, SCRIPTS, data, invoke, put_session


def _signals(when: float) -> list[dict]:
    context = "request_id=r session_id=s dispatch_id=d generation=8 worker_instance=wk"
    return [
        {"timestamp": when - 9, "message": f"[Supervisor] request_sending {context}"},
        {"timestamp": when - 8, "message": f"[Worker] request_received {context} pid=731"},
        {"timestamp": when - 7, "message": f"[Worker] runtime_dispatch_started {context}"},
        {"observed_at": when, "pid": 731, "worker_instance": "wk", "generation": 3,
         "last_rx_age": 0.01, "forward_request_id": "other", "gateway": {"lock_wait_seconds": 5},
         "worker_loop_beat_age": 6, "worker_stall_context": {
             "operation": "request", "task": PRIVATE, "request_id": "r", "session_id": "s", "dispatch_id": "d",
             "stack": [{"file": f"/{PRIVATE}/busy.py", "line": 27, "function": "process"}],
         }},
        {"timestamp": when + 3, "message": f"[Worker] request_finished {context} ok=False delivered_to_gateway=False"},
    ]


def _sample(stamp: float, cpu: float, birth: int = 10) -> dict:
    identity = f"731@{birth}"
    probe = {
        "role": "worker", "identity": identity, "timestamp": stamp - 0.1,
        "threads": [{"actor": "thread-7", "stack": ["loop.py:111:run", "busy.py:27:process"]}],
        "loops": [{"thread": "thread-7", "loop": 1, "lag": 4}], "waits": [],
        "tasks": [{"actor": "task-5", "loop": 1, "stack": ["busy.py:27:process"]},
                  {"actor": "task-6", "loop": 2, "stack": ["busy.py:27:process"]}],
        "runtime": {"python": "3.13", "fault_handler": True, "tracing": False, "packages": {}, "loggers": []},
    }
    worker = {"identity": identity, "pid": 731, "role": "worker", "birth": birth, "rss": 1024000,
              "cpu_seconds": cpu, "probe": probe, "read_bytes": 10 * cpu}
    return {"timestamp": stamp, "monotonic": stamp, "processes": [worker], "ref": str(stamp),
            "system": {"memory_pct": 20, "cpu_pct": 30, "free_bytes": {}}}


def test_saved_chain_joins_worker_stack_to_tool_window_and_later_error(data: Path):
    when = time.time() - 10
    rows = _signals(when)
    put_session(data, "s", [
        {"event_type": "chat.tool_call", "timestamp": when - 5, "request_id": "r", "tool_call_id": "c",
         "tool_name": "reader", "arguments": PRIVATE},
        {"event_type": "chat.tool_result", "timestamp": when + 1, "request_id": "r", "tool_call_id": "c"},
        {"event_type": "chat.error", "timestamp": when + 4, "request_id": "r", "content": PRIVATE},
    ])
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = invoke(data, "snapshot", "--session-id", "s")
    folder = data / "diagnostics/jw-diagnose" / result["diagnosis_id"]
    journal = folder / "samples.jsonl"
    records = [json.loads(line) for line in journal.read_text().splitlines()]
    records = [r for r in records if "event" in r]
    records.extend([{"sample": _sample(when - 1, 2)}, {"sample": _sample(when + 1, 3.9)}])
    journal.write_text("".join(json.dumps(row) + "\n" for row in records))
    log.unlink()
    args = ["--diagnosis-id", result["diagnosis_id"], "--request-id", "r"]
    report = invoke(data, "timeline", *args, "--limit", "1")
    assert len(report["events"]) == 1
    chain, = report["causality"]["chains"]
    assert chain["boundary"] == "worker_stall" and chain["support"] == "probe"
    assert chain["generation"] == 8 and chain["stall"]["supervisor_generation"] == 3
    assert chain["last_progress"]["type"] == "worker.runtime_dispatch_started"
    assert chain["resources"]["cpu_pct_one_core"] == 95 and chain["resources"]["read_bytes_per_second"] == 10
    assert chain["resources"]["task_candidates"] == ["task-5"]
    assert chain["overlapping"][0]["tool_name"] == "reader"
    assert [x["type"] for x in chain["subsequent"]] == ["worker.request_finished", "chat.error"]
    assert "gateway_lock" not in {item["code"] for item in report["observations"]}
    assert "两次独立探针采样" in invoke(data, "report", *args, "--lang", "zh", "--save", text=True)
    assert "Overlapping activity" in invoke(data, "report", *args, "--lang", "en", text=True)
    assert all(PRIVATE not in f.read_text() for f in folder.glob("report-*"))
    narrowed = invoke(data, "timeline", *args, "--since", str(when - 1))
    assert [row["boundary"] for row in narrowed["causality"]["chains"]] == ["worker_failure"]
    assert any(entry["code"] == "unbound_stall" for entry in narrowed["causality"]["gaps"])


@pytest.mark.parametrize("case", ["pid", "instance", "unknown", "duplicate", "late", "session"])
def test_stall_requires_live_matching_attempt(case: str, data: Path):
    rows = _signals(100)
    if case == "pid":
        rows[3]["pid"] = 732
    if case == "instance":
        rows[3]["worker_instance"] = "old"
    if case == "unknown":
        rows[3]["worker_stall_context"]["operation"] = "event_loop_callback"
    if case == "duplicate":
        rows.append(dict(rows[1], timestamp=91.2))
    if case == "late":
        rows[3]["observed_at"] = 104
    if case == "session":
        rows[3]["worker_stall_context"]["session_id"] = "other"
    (data / "logs/agent/agent_server.log").write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = invoke(data, "timeline", "--request-id", "r")["causality"]
    assert all(chain["boundary"] != "worker_stall" for chain in result["chains"])
    assert any(gap["code"] == "unbound_stall" for gap in result["gaps"])
    forward = invoke(data, "timeline", "--request-id", "other")
    assert all("stack" not in row and "dispatch_id" not in row for row in forward["events"])
    assert "gateway_lock" in {r["code"] for r in forward["observations"]}


@pytest.mark.parametrize("case", ["birth", "stale", "thread", "clock", "duplicate_probe", "wide"])
def test_nearby_samples_alone_do_not_corroborate_stall(case: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.causality import reconstruct
    from jwdiag.evidence import parse_log

    events = [parse_log(json.dumps(raw), "agent", str(i)) for i, raw in enumerate(_signals(100))]
    samples = [_sample(99, 2), _sample(101, 4)]
    probe = samples[1]["processes"][0]["probe"]
    if case == "birth":
        samples[1] = _sample(101, 4, birth=100)
    if case == "stale":
        probe["timestamp"] = 95
    if case == "duplicate_probe":
        probe["timestamp"] = 98.9
    if case == "thread":
        probe["loops"][0]["thread"] = "thread-8"
    if case == "clock":
        samples[1]["monotonic"] = 125
    if case == "wide":
        samples[0] = _sample(94, 1)
    result = reconstruct({"events": events, "samples": samples}, [])
    chain, = result["chains"]
    assert chain["support"] == "observed"
    assert "matched_frame" not in chain.get("resources", {})
    assert result["gaps"]


def test_wire_path_and_retry_do_not_share_credit(data: Path):
    def path(generation: int, dispatch: str) -> list[str]:
        scope = f"request_id=r dispatch_id={dispatch} generation={generation}"
        return [
            f"[Worker] wire_sent {scope} wire_id=w sequence=3 requires_ack=True",
            f"[Supervisor] delivery_rejected {scope} wire_id=w sequence=3",
            f"[Worker] delivery_ack_received wire_id=w generation={generation} delivered=False requires_ack=True",
            f"[Worker] request_finished {scope} ok=False",
        ]

    first = path(3, "first")
    retry = path(4, "retry")
    retry[2] = retry[2].replace("wire_id=w", "wire_id=missing")
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(f"2025-02-01 01:01:{i:02d}.000 {row}\n" for i, row in enumerate(first + retry)))
    result = invoke(data, "timeline", "--request-id", "r")
    first, second = result["causality"]["chains"]
    assert first["support"] == "wire" and first["wire_path"][-1]["delivered"] is False
    assert second["support"] == "observed" and "wire_path" not in second


def test_front_send_wait_is_distinct_from_socket_write_and_cached_metrics(data: Path):
    records = [
        "[Supervisor] request_sending request_id=a dispatch_id=x generation=1",
        "[Front] slow Gateway send; request_id=a lock_wait=2.3s ws_send=0.1s",
        "[Supervisor] request_sending request_id=b dispatch_id=y generation=1",
        "[Front] slow Gateway send; request_id=b lock_wait=0.003s ws_send=1.5s",
    ]
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(f"2025-02-01 01:01:{i:02d}.000 {row}\n" for i, row in enumerate(records)))
    result = invoke(data, "timeline")
    assert [c["boundary"] for c in result["causality"]["chains"]] == ["gateway_lock", "gateway_write"]


@pytest.mark.parametrize("case", ["same", "sequence", "missing_epoch", "duplicate", "positive", "order", "conflict"])
def test_forwarding_failure_needs_exact_wire_path(case: str, data: Path):
    rows = [
        "[Worker] wire_sent request_id=r dispatch_id=d wire_id=w generation=4 sequence=0 requires_ack=True",
        "[Front] response_sent request_id=r session_id=s connection_id=9 sequence=0 is_complete=True delivered=False",
        "[Supervisor] wire_not_delivered request_id=r dispatch_id=d sequence=0 reason=sender_returned_false",
        "[Supervisor] delivery_rejected request_id=r dispatch_id=d wire_id=w generation=4 sequence=0",
        "[Worker] delivery_ack_received wire_id=w generation=4 delivered=False requires_ack=True",
    ]
    if case == "sequence":
        rows[1] = rows[1].replace("sequence=0", "sequence=1")
    if case == "missing_epoch":
        rows[3] = rows[3].replace(" generation=4", "")
    if case == "duplicate":
        rows.append(rows[-1])
    if case == "conflict":
        rows.append(rows[0].replace("sequence=0", "sequence=1"))
    if case == "positive":
        rows[4] = rows[4].replace("delivered=False", "delivered=True")
    if case == "order":
        rows[3], rows[4] = rows[4], rows[3]
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(f"2025-02-01 01:01:{i:02d}.000 {row}\n" for i, row in enumerate(rows)))
    result = invoke(data, "timeline", "--request-id", "r")["causality"]
    chain, = result["chains"]
    assert any(gap["code"] == "unconfirmed_wire" for gap in result["gaps"]) == (case != "same")
    assert chain["first_deviation"]["type"] == "front.response_sent"
    assert chain["boundary"] == "gateway_forward"
    assert (chain["support"] == "wire") == (case == "same")


def test_shared_request_does_not_bind_history_or_model_to_one_retry(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.causality import ambiguous_links, reconstruct
    from jwdiag.evidence import parse_log

    events = [parse_log(json.dumps(row), "agent", str(i)) for i, row in enumerate(_signals(100))]
    events.extend([
        {"type": "chat.error", "source": "history", "request_id": "r", "session_id": "s",
         "timestamp": 95, "ref": "child", "subagent_id": "child"},
        {"type": "chat.error", "source": "history", "request_id": "r", "session_id": "s",
         "timestamp": 84, "ref": "earlier"},
        {"type": "chat.error", "source": "history", "request_id": "r", "session_id": "s",
         "timestamp": 105, "ref": "error"},
        {"type": "model", "source": "trajectory", "request_id": "r", "session_id": "s",
         "timestamp": 98, "duration_ms": 3000, "model_input": {"subject": "main"}, "ref": "span"},
    ])
    data = {"events": events, "samples": []}
    chain, = reconstruct(data, [])["chains"]
    assert chain["boundary"] == "worker_stall" and chain["overlapping"][0]["ref"] == "span"
    assert chain["subsequent"][-1]["ref"] == "error"
    other = dict(events[0], dispatch_id="another", timestamp=12)
    data["ambiguous_links"] = ambiguous_links([*events, other])
    chain, = reconstruct(data, [])["chains"]
    assert not chain["overlapping"] and [r["ref"] for r in chain["subsequent"]] == ["4"]
    data["ambiguous_links"] = ambiguous_links([*events, dict(events[0], generation=9)])
    report = reconstruct(data, [])
    assert not report["chains"] and report["gaps"][0]["code"] == "ambiguous_attempt"


def test_blocked_business_loop_matches_two_live_probes(monkeypatch: pytest.MonkeyPatch):
    """Use the Worker tracker and the actual sampler on a deliberately blocked Python loop."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jiuwenswarm.server.worker.stall_context import BusinessTracker
    from jwdiag.causality import reconstruct
    from jwdiag.evidence import parse_log
    from jwdiag.host import process_sample
    from jwdiag.probe import Sampler

    proc = psutil.Process()
    birth = proc.create_time()
    identity = {"pid": proc.pid, "birth": birth, "identity": f"{proc.pid}@{birth}", "role": "worker"}
    sampler = Sampler()
    ready = threading.Event()
    release = threading.Event()
    trackers = []

    async def block() -> None:
        tracker = BusinessTracker()
        trackers.append(tracker)
        try:
            with tracker.activity({"operation": "request", "request_id": "r", "session_id": "s", "dispatch_id": "d"}):
                ready.set()
                release.wait(15)
        finally:
            tracker.close()

    def sample() -> dict:
        worker = process_sample(identity, detailed=False)
        worker["probe"] = dict(sampler.inspect(), timestamp=time.time(), role="worker", identity=identity["identity"])
        return {"timestamp": time.time(), "monotonic": time.monotonic(), "processes": [worker],
                "ref": str(time.time_ns()), "system": {"memory_pct": psutil.virtual_memory().percent,
                                                       "cpu_pct": psutil.cpu_percent()}}

    started = time.time()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, block())
        try:
            assert ready.wait(5)
            sampler.inspect()
            time.sleep(5.1)
            before = sample()
            context = trackers[0].snapshot()
            when = time.time()
            time.sleep(0.1)
            after = sample()
        finally:
            release.set()
        future.result(timeout=5)
    rows = _signals(when)
    for row in rows[:3]:
        row["timestamp"] = started
    rows[1]["message"] = rows[1]["message"].replace("pid=731", f"pid={proc.pid}")
    rows[3].update(pid=proc.pid, worker_stall_context=context, worker_loop_beat_age=when - started)
    rows[-1]["timestamp"] = time.time()
    events = [parse_log(json.dumps(row), "agent", str(i)) for i, row in enumerate(rows)]
    chain, = reconstruct({"events": events, "samples": [before, after]}, [])["chains"]
    assert chain["support"] == "probe"
    assert chain["resources"]["identity"] == identity["identity"]
    assert chain["resources"]["matched_frame"] == chain["stall"]["stack"][0]
