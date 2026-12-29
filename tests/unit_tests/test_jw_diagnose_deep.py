# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise structural evidence across history, trace storage and offline replay."""

import hashlib
import json
import sqlite3
import time
import zlib
from pathlib import Path

import pytest

from tests.unit_tests.test_jw_diagnose import PRIVATE, SCRIPTS, data, invoke, put_session


def _trace(data: Path) -> sqlite3.Connection:
    digest = hashlib.sha256(b"s").hexdigest()
    folder = data / ".trace/sessions" / digest[:2]
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / f"{digest}.sqlite3")
    db.execute("CREATE TABLE otlp_span_records(session_id, trace_id, span_id, parent_span_id, request_id, "
               "run_id, start_time_unix_nano, end_time_unix_nano, has_error, execution_subject_id, raw_json)")
    db.execute("CREATE TABLE trajectory_sequences(seq_hash PRIMARY KEY,prev_hash,blob_hash,depth)")
    db.execute("CREATE TABLE trajectory_blobs(blob_hash PRIMARY KEY, content)")
    return db


def _sequence(db: sqlite3.Connection, messages: list[dict]) -> str:
    previous = None
    for depth, message in enumerate(messages, 1):
        element = json.dumps(message).encode()
        digest = hashlib.sha256(element).hexdigest()
        head = hashlib.sha256(((previous or "") + "\x00" + digest).encode()).hexdigest()
        db.execute("INSERT INTO trajectory_blobs VALUES(?,?)", (digest, zlib.compress(element)))
        db.execute("INSERT INTO trajectory_sequences VALUES(?,?,?,?)", (head, previous, digest, depth))
        previous = head
    return f"@oj-seq:1:{previous}:{len(messages)}"


def _span(db: sqlite3.Connection, key: str, start: float, messages: str, rid: str = "r", subject: str = "main"):
    values = {"gen_ai.input.messages": messages, "gen_ai.usage.input_tokens": "500",
              "gen_ai.tool.definitions": json.dumps([{"description": PRIVATE}]),
              "gen_ai.system_instructions": json.dumps([{"type": "text", "content": PRIVATE}]),
              "openjiuwen.request.id": rid, "gen_ai.conversation.id": "s"}
    span = {"traceId": "1" * 32, "spanId": key, "name": "llm.call",
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in values.items()]}
    blob = zlib.compress(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}).encode())
    db.execute("INSERT INTO otlp_span_records VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("s", "1" * 32, key, None, rid, "run", int(start * 1e9), int(start * 1e9) + 1000000, 0, subject, blob))


def _tool_message(response: str) -> dict:
    return {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call1", "response": response}]}


def test_recorded_input_verifies_rendered_text_and_scope(data: Path):
    now = time.time() - 15
    history = put_session(data, "s", [{"event_type": "chat.tool_result", "timestamp": now, "request_id": "r",
                                       "tool_call_id": "call1", "rendered_result": PRIVATE}])
    db = _trace(data)
    inline = json.dumps([_tool_message(PRIVATE)])
    _span(db, "before", now - 1, inline)
    _span(db, "exact", now + 1, _sequence(db, [{"role": "user", "content": PRIVATE}, _tool_message(PRIVATE)]))
    _span(db, "changed", now + 2, json.dumps([_tool_message("changed")]))
    _span(db, "sibling", now + 3, inline, subject="subagent:a")
    _span(db, "other", now + 4, inline, rid="other")
    db.commit()
    db.close()
    result = invoke(data, "snapshot", "--session-id", "s")
    before, exact, changed, sibling, other = result["execution"]["model_calls"]
    assert not before["matches"] and not sibling["matches"] and not other["matches"]
    assert exact["roles"] == {"tool": 1, "user": 1} and exact["input_tokens"] == 500
    assert exact["tools"] == exact["system_blocks"] == exact["tool_responses"] == 1
    assert exact["matches"] == [{"tool_call_id": "call1", "ref": "history.jsonl#1", "same_text": True}]
    assert changed["matches"][0]["same_text"] is False
    history.unlink()
    args = ["report", "--diagnosis-id", result["diagnosis_id"], "--request-id", "r"]
    assert "记录文本一致" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Recorded texts differ" in invoke(data, *args, "--lang", "en", text=True)
    assert len(invoke(data, "analyze", *args[1:])["execution"]["model_calls"]) == 4
    run = data / "diagnostics/jw-diagnose" / result["diagnosis_id"]
    assert (run / "samples.jsonl").is_file()
    for file in run.iterdir():
        payload = file.read_bytes()
        assert PRIVATE.encode() not in payload and hashlib.sha256(PRIVATE.encode()).hexdigest().encode() not in payload


def test_model_trace_corruption_isolated_and_duplicate_results_unattributed(data: Path):
    event = {"event_type": "chat.tool_result", "timestamp": 1, "request_id": "r",
             "tool_call_id": "call1", "rendered_result": PRIVATE}
    put_session(data, "s", [event, event])
    db = _trace(data)
    _span(db, "corrupt", 2, _sequence(db, [_tool_message(PRIVATE)]))
    db.execute("UPDATE trajectory_blobs SET content=?", (zlib.compress(b"{}"),))
    _span(db, "valid", 3, json.dumps([_tool_message(PRIVATE)]))
    _span(db, "swap", 4, "[]")
    db.execute("UPDATE otlp_span_records SET span_id='wrong' WHERE span_id='swap'")
    _span(db, "oversize", 5, "[]")
    db.execute("UPDATE otlp_span_records SET raw_json=? WHERE span_id='oversize'", (zlib.compress(b"x" * 1100000),))
    db.commit()
    db.close()
    result = invoke(data, "session", "--session-id", "s")
    corrupt, valid = result["execution"]["model_calls"]
    assert "messages" not in corrupt and valid["messages"] == 1 and not valid["matches"]
    assert result["gaps"]["model_input_unavailable"] == 2 and result["gaps"]["model_input_limit"] == 1
    assert sum(e["type"] == "session.span" for e in result["events"]) == 4


def test_team_message_receipts_publish_failure_and_interrupt_are_distinct(data: Path):
    mid = "00000000-0000-4000-8000-000000000001"
    bid = "00000000-0000-4000-8000-000000000002"
    tid = "00000000-0000-4000-8000-000000000003"
    put_session(data, "s", [
        {"event_type": "team.message", "timestamp": 1, "request_id": "r",
         "event": {"type": "team.message.p2p", "message_id": mid, "from_member": "alice", "to_member": "leader",
                   "content": PRIVATE}},
        {"event_type": "team.message", "timestamp": 2, "request_id": "r", "message_id": bid,
         "event": {"type": "team.message.broadcast", "content": PRIVATE}},
        {"event_type": "team.task", "timestamp": 3, "request_id": "r",
         "event": {"type": "team.task.completed", "task_id": tid, "status": "completed", "title": PRIVATE}},
    ])
    suffix = hashlib.blake2s(b"s", digest_size=8).hexdigest()
    db = sqlite3.connect(data / "profile/.agent_teams/team.db")
    db.execute(f"CREATE TABLE team_message_{suffix}(team_name,message_id,from_member_name,to_member_name,"
               "timestamp,broadcast,is_read,meta)")
    meta = json.dumps({"delivery_feedback": {"leader": {"handled": True, "text": PRIVATE},
                                              "alice": {"mode": PRIVATE}}})
    db.executemany(f"INSERT INTO team_message_{suffix} VALUES(?,?,?,?,?,?,?,?)", [
        ("alpha", mid, "alice", "leader", 10, 0, 0, None), ("alpha", bid, "alice", None, 11, 1, 0, meta),
    ])
    db.commit()
    db.close()
    folder = data / "logs/run"
    folder.mkdir()
    prefix = "2026-01-01 12:00:00,000 | team | - | "
    lines = [f"ERROR | Failed to publish message event for {mid}: {PRIVATE}",
             f"INFO | [leader] deferring mailbox message {mid} until pending interrupt is resolved",
             f"DEBUG | Broadcast event published: {bid}",
             f"INFO | Task {tid} completed",
             f"DEBUG | Published: Task completed event for {tid}",
             "DEBUG | task trigger detected, nudging idle agent: member_name=leader",
             "INFO | Task task-1 completed"]
    (folder / "jiuwen.log").write_text("".join(prefix + line + "\n" for line in lines))
    args = ["session", "--session-id", "s", "--request-id", "r"]
    result = invoke(data, *args)
    handoffs = result["execution"]["team_handoffs"]
    assert not handoffs["wake_signals"]
    direct, broadcast, task = handoffs["paths"]
    assert direct["read"] is False
    assert [s["stage"] for s in direct["steps"]] == [
        "team.message.p2p", "team.message_publish_failed", "team.message_deferred",
    ]
    assert broadcast["handled"] == {"leader": True} and "read" not in broadcast
    assert task["steps"][0]["status"] == "completed" and task["steps"][-1]["stage"] == "team.task_published"
    assert {"team_publish", "team_deferred"} <= {item["code"] for item in result["observations"]}
    assert "广播处理回执  leader 是" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Read at collection  no" in invoke(data, *args, "--lang", "en", text=True)


@pytest.mark.parametrize("legacy_layout", [True, False])
def test_wake_signals_require_trace_and_ambiguous_task_cannot_choose_request(data: Path, legacy_layout: bool):
    tid = "00000000-0000-4000-8000-000000000003"
    put_session(data, "s", [
        {"event_type": "team.task", "timestamp": i, "request_id": rid,
         "event": {"type": "team.task.updated", "task_id": tid}} for i, rid in enumerate(("r", "other"), 1)
    ])
    db = _trace(data)
    _span(db, "test", 4, "[]")
    trace = "1" * 32
    db.commit()
    db.close()
    folder = data / "logs" / ("core" if legacy_layout else "worker")
    folder.mkdir()
    def record(level: str, trace_id: str, message: str) -> str:
        timestamp = "2026-01-01 12:00:00.000"
        if legacy_layout:
            return f"{timestamp} | team | {trace_id or '-'} | {level} | {message}\n"
        correlation = f"session_id=s trace_id={trace_id}" if trace_id else ""
        return f"{timestamp} | {level} | team | {correlation} | {message}\n"

    (folder / "team.log").write_text(
        record("DEBUG", trace, "task trigger detected, nudging idle agent: member_name=leader")
        + record("DEBUG", trace, "[leader] scheduled dispatch: board event TaskCompletedEvent observed, no nudge")
        + record("INFO", "", "Woke member alice for a message from leader")
        + record("INFO", "", f"Task {tid} completed"),
        encoding="utf-8",
    )
    result = invoke(data, "session", "--session-id", "s", "--request-id", "r")
    handoffs = result["execution"]["team_handoffs"]
    assert [row["stage"] for row in handoffs["wake_signals"]] == ["team.board_nudge", "team.scheduled_board"]
    assert len(handoffs["paths"][0]["steps"]) == 1
    all_rows = invoke(data, "session", "--session-id", "s")
    assert len(all_rows["execution"]["team_handoffs"]["paths"][0]["steps"]) == 3
    narrowed = invoke(data, "session", "--session-id", "s", "--request-id", "other", "--since", "2")
    assert "team.task_completed" not in narrowed["counts"]


def _protocol(data: Path, rows: list[str]) -> dict:
    log = data / "logs/agent/agent_server.log"
    log.write_text("".join(f"2025-02-01 01:01:{i:02d}.000 {row}\n" for i, row in enumerate(rows)))
    return invoke(data, "timeline", "--request-id", "r")


def test_false_finish_flag_without_forward_failure_and_cancel(data: Path):
    result = _protocol(data, [
        "[Worker] dispatch cancelled: request_id=r generation=1",
        "[Worker] request_finished request_id=r dispatch_id=d generation=1 ok=True delivered_to_gateway=False",
        "[Supervisor] completed dispatch_id=d request_id=r generation=1 ok=True delivered_to_gateway=False",
        f"[Supervisor] dispatch_future_settled request_id=r dispatch_id=d ok=True delivered=False code=None "
        f"error='request_id={PRIVATE} ok=False delivered=True'",
    ])
    route, = result["transport"]["routes"]
    assert route["outcomes"]["dispatch"]["state"] == "cancelled"
    assert route["outcomes"]["receipt"]["state"] == "unconfirmed"
    assert route["outcomes"]["forwarding"]["state"] == route["outcomes"]["client"]["state"] == "unknown"
    assert route["first_deviation"] is None
    assert not any(item["code"] in ("terminal_conflict", "forward_rejected") for item in result["observations"])
    assert "完成时未确认投递" in invoke(data, "timeline", "--request-id", "r", "--lang", "zh", text=True)


def test_delivery_rejection_and_recovery_keep_dispatches_separate(data: Path):
    result = _protocol(data, [
        "[Worker] wire_sent request_id=r dispatch_id=first wire_id=A generation=1 sequence=1 requires_ack=True",
        "[Supervisor] delivery_rejected request_id=r dispatch_id=first wire_id=A generation=1 sequence=1",
        "[Worker] delivery_ack_received wire_id=A generation=1 delivered=False requires_ack=True",
        "[Worker] request_finished request_id=r dispatch_id=first generation=1 ok=True delivered_to_gateway=False",
        "[Supervisor] wire_delivered request_id=r dispatch_id=retry sequence=1 generation=2",
        "[Supervisor] completed dispatch_id=retry request_id=r generation=2 ok=True delivered_to_gateway=True",
        "[Client] render_failed request_id=r dispatch_id=retry generation=2",
    ])
    first, retry = result["transport"]["routes"]
    assert first["outcomes"]["dispatch"]["state"] == "ok"
    assert first["outcomes"]["forwarding"]["state"] == "rejected"
    assert first["outcomes"]["wire_ack"]["state"] == "negative" and first["missing_ack"] == 0
    assert first["outcomes"]["client"]["state"] == "unknown"
    assert retry["outcomes"]["client"]["state"] == "failed"
    assert retry["outcomes"]["wire_ack"]["state"] == "unknown"
    assert {item["code"] for item in result["observations"]} >= {"forward_rejected", "client_failure"}
    assert "Frame forwarding  forwarded" in invoke(data, "timeline", "--request-id", "r", "--lang", "en", text=True)


def test_conflicting_completion_and_positive_ack_cannot_prove_rendering(data: Path):
    result = _protocol(data, [
        "[Worker] wire_sent request_id=r dispatch_id=d wire_id=A generation=2 sequence=1 requires_ack=True",
        "[Supervisor] wire_filtered reason=duplicate_sequence request_id=r dispatch_id=d sequence=1",
        "[Worker] delivery_ack_received wire_id=A generation=2 delivered=True requires_ack=True",
        "[Worker] request_finished request_id=r dispatch_id=d generation=2 ok=True delivered_to_gateway=True",
        "[Supervisor] dispatch_future_settled request_id=r dispatch_id=d ok=False delivered=False",
    ])
    outcomes = result["transport"]["routes"][0]["outcomes"]
    assert outcomes["dispatch"]["state"] == outcomes["receipt"]["state"] == "conflict"
    assert outcomes["wire_ack"]["state"] == "positive"
    assert outcomes["forwarding"]["state"] == outcomes["client"]["state"] == "unknown"
    assert any(item["code"] == "terminal_conflict" for item in result["observations"])


def test_supervisor_timeout_keeps_local_generation_out_of_worker_identity(data: Path):
    result = _protocol(data, [
        "[Worker] request_finished request_id=r dispatch_id=d generation=2 ok=True delivered_to_gateway=False",
        "[Supervisor] Gateway forwarding timed out; request_id=r timeout=10.0s generation=99",
    ])
    route, = result["transport"]["routes"]
    assert route["generation"] == 2 and result["events"][-1]["supervisor_generation"] == 99
    assert route["first_deviation"]["stage"] == "supervisor.gateway_timeout"
    assert any(item["code"] == "wire_rejected" for item in result["observations"])


def test_six_hour_rollover_keeps_early_peaks_and_separates_worker_births(data: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag import capture

    class Clock:
        seconds = 0.0

        def monotonic(self) -> float:
            return self.seconds

        def time(self) -> float:
            return 1700000000 + self.seconds

        def sleep(self, seconds: float) -> None:
            self.seconds += seconds
            if 1200 <= self.seconds < 1201:
                self.seconds += 600

    clock = Clock()
    scans = []

    def discover(excluded: set[int] | None = None) -> list[dict]:
        scans.append((int(clock.seconds), sorted(excluded or set())))
        return [{"pid": 42}]

    def sample(detailed: bool, identities: list) -> dict:
        stamp = int(clock.seconds)
        worker = {"role": "worker", "identity": "42@1" if stamp < 7200 else "42@2",
                  "pid": 42, "rss": (100 if stamp < 7200 else 5) * 1024**2, "cpu_seconds": 1}
        system = {"cpu_pct": 96 if stamp < 1 else 3, "memory_pct": 33, "memory_available": 1024**3,
                  "free_bytes": {"data": 1024**3}, "disk": {"read_bytes": stamp * 10}}
        missing = 20 <= stamp < 21
        return {"timestamp": clock.time(), "monotonic": clock.seconds, "processes": [] if missing else [worker],
                "system": system, "not_sampled": int(missing)}

    monkeypatch.setattr(capture, "time", clock)
    monkeypatch.setattr(capture, "sample", sample)
    monkeypatch.setattr(capture, "discover", discover)
    monkeypatch.setattr(capture.psutil, "pids", lambda: [42, 99] if clock.seconds < 1 else [42, 99, 100])
    monkeypatch.setattr(capture, "capabilities", lambda: {
        "collector": {"python": "test"}, "core_config": "missing", "core_level": None, "logs": [], "tools": {},
        "runtime_trace_configured": False, "session_trace_configured": False,
    })
    monkeypatch.setattr(capture, "log_bounds", lambda: {})
    monkeypatch.setattr(capture, "runtime_spans", lambda gaps, since: [])
    monkeypatch.setattr(capture, "external_load", lambda exclude: [])
    monkeypatch.setattr(capture, "space", lambda root: 1024**3)
    monkeypatch.setattr(capture.LogReader, "poll", lambda self, first: [])
    root = data / "diagnostics/jw-diagnose"
    run = capture.collect(root, 21600, 1, 2, None, "memory", 0)
    args = ["report", "--diagnosis-id", run]
    report = invoke(data, *args)
    coverage = report["coverage"]
    assert report["gaps"]["segments_evicted"] > 1
    assert scans[:4] == [(0, []), (5, [99]), (10, [99]), (15, [])]
    assert any(stamp in (20, 21) and not excluded for stamp, excluded in scans)
    assert coverage["no_worker_samples"] >= 1
    assert coverage["sampled_seconds"] == 21600
    assert coverage["samples"] > 20000 and coverage["retained_samples"] == report["samples"] < 6000
    assert coverage["max_gap_seconds"] == 601 and coverage["late_intervals"] == 1
    assert coverage["extrema"]["cpu_pct"]["value"] == 96 and report["system"]["peak_cpu_pct"] == 3
    assert coverage["trigger_samples"]["host_cpu"] >= 1
    first, second = coverage["workers"]
    assert first["identity"] == "42@1" and second["identity"] == "42@2"
    assert first["rss_peak"] > second["rss_peak"]
    assert 1500 not in {row["offset_seconds"] for row in first["windows"]}
    assert "全程部署观测" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Retained / collected samples" in invoke(data, *args, "--lang", "en", text=True)
    for bounds in (["--since", "1700021000"], ["--request-id", "missing"], ["--incident"]):
        assert "coverage" not in invoke(data, *args, *bounds)


def test_coverage_is_bounded_and_counter_reset_does_not_create_io_peak(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.coverage import Coverage

    coverage = Coverage(1, 60)
    for i in range(20):
        coverage.record({"monotonic": i, "timestamp": 100 + i, "system": {
            "cpu_pct": 2, "free_bytes": {"data": None}, "disk": {"read_bytes": 99 - i},
        }, "processes": [{"role": "worker", "identity": f"42@{i}", "rss": 1}]})
    stats = coverage.summary()
    assert len(stats["workers"]) == 16 and stats["worker_evictions"] == 4
    assert set(stats["extrema"]) == {"cpu_pct"}


def test_narrow_window_keeps_ambiguous_dispatch_and_session_ids_unassigned(data: Path):
    log = data / "logs/agent/agent_server.log"
    rows = [
        {"timestamp": 1, "event_type": "worker.request_received", "request_id": "r", "dispatch_id": "first",
         "session_id": "s", "generation": 1},
        {"timestamp": 2, "event_type": "worker.request_received", "request_id": "r", "dispatch_id": "retry",
         "session_id": "s", "generation": 2},
        {"timestamp": 3, "event_type": "front.request_returned", "request_id": "r"},
        {"timestamp": 1, "event_type": "worker.request_received", "request_id": "shared", "session_id": "other"},
        {"timestamp": 2, "event_type": "worker.request_received", "request_id": "shared", "session_id": "s"},
        {"timestamp": 3, "event_type": "worker.completion_sent", "request_id": "shared"},
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    put_session(data, "s", [])
    result = invoke(data, "session", "--session-id", "s", "--since", "2")
    assert "worker.completion_sent" not in result["counts"]
    returned, = [row for row in result["events"] if row["type"] == "front.request_returned"]
    assert "dispatch_id" not in returned and "generation" not in returned
    assert all(row["timestamp"] >= 2 for row in result["events"])


def test_untimed_protocol_evidence_preserves_outcomes_without_latency(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.transport import communication

    rows = [
        {"type": "worker.runtime_dispatch_started", "request_id": "r", "ref": "a"},
        {"type": "worker.request_finished", "request_id": "r", "ref": "b", "ok": True},
    ]
    route, = communication(rows, [], [])["routes"]
    assert not route["hops"] and route["outcomes"]["dispatch"]["state"] == "ok"
