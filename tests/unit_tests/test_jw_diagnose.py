# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior tests for the project diagnostic skill using isolated local evidence."""

import hashlib
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".agents" / "skills" / "jw-diagnose" / "scripts"
CLI = SCRIPTS / "diagnose.py"
PRIVATE = "should-never-appear-in-output"


@pytest.fixture
def clean_probe_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model a clean target interpreter even when pytest started with a CI sitecustomize."""
    # Only affect module discovery in this test. Worker subprocesses load the real probe bootstrap.
    monkeypatch.setitem(sys.modules, "sitecustomize", None)


def test_probe_launch_refuses_existing_sitecustomize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from probe_launch import environment

    startup = tmp_path / "sitecustomize.py"
    startup.write_text("raise AssertionError('The launcher must not execute the existing hook')\n")
    monkeypatch.delitem(sys.modules, "sitecustomize", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    target = tmp_path / "probes"
    with pytest.raises(ValueError, match="^sitecustomize$"):
        environment(target, 30, False, 0)
    assert not target.exists()


@pytest.fixture
def data(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    for child in ("config", "logs/agent", "profile/agent/sessions", "profile/.agent_teams"):
        (root / child).mkdir(parents=True)
    return root


def invoke(data: Path, *args: str, text: bool = False, expected: int = 0) -> str | dict:
    env = os.environ.copy()
    for key in ("AGENTOS_GATEWAY_LOG_DIR", "JIUWEN_WORKER_LOG_DIR", "JW_DIAGNOSE_CORE_DIR"):
        env.pop(key, None)
    env.update(PYTHONPATH=str(ROOT), PYTHONUTF8="1")
    cmd = [sys.executable, "-B", str(CLI), "--data-dir", str(data), "--format", "text" if text else "json"]
    result = subprocess.run([*cmd, *args], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=20)
    assert result.returncode == expected, result.stderr
    assert PRIVATE not in result.stdout + result.stderr
    raw = result.stderr if expected else result.stdout
    return raw if text else json.loads(raw)


def put_session(data: Path, sid: str, rows: list[dict], archive: bool = False) -> Path:
    base = "sessions_archived" if archive else "sessions"
    folder = data / "profile" / "agent" / base / sid
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps({"mode": "team", "team_name": "alpha", "secret": PRIVATE}))
    history = folder / "history.jsonl"
    history.write_text("".join(json.dumps(r) + "\n" for r in rows) + "{partial", encoding="utf-8")
    return history


def test_prepare_distinguishes_core_configuration_from_actual_runtime(data: Path):
    config = data / "config"
    result = invoke(data, "prepare", "--lang", "zh")
    assert result["capabilities"]["core_config"] == "missing"
    assert any("日志" in item["message"] for item in result["observations"])
    (config / "logging.yaml").write_text("level: DEBUG")
    assert invoke(data, "prepare")["capabilities"]["core_config"] == "invalid"
    (config / "logging.yaml").write_text(f"logging:\n  level: DEBUG\n  log_path: {PRIVATE}\n  output: [file]")
    (config / "config.yaml").write_text(
        "runtime_observability:\n  enabled: true\ntrajectory_ui:\n  diagnosis_enabled: true"
    )
    result = invoke(data, "prepare", "--lang", "en")
    assert result["capabilities"]["core_level"] == "DEBUG"
    assert result["capabilities"]["session_trace_configured"]
    assert result["capabilities"]["runtime_trace_configured"]
    assert any(item["code"] == "custom_dir" for item in result["observations"])
    assert not (data / "diagnostics").exists()


def test_history_pairs_calls_and_filters_other_requests_and_payloads(data: Path):
    history = put_session(data, "s1", [
        {"event_type": "chat.tool_call", "request_id": "r1", "timestamp": 101,
         "tool_calls": [{"id": "t1", "function": {"name": "shell", "arguments": PRIVATE}},
                        {"tool_call_id": "t2", "name": "file"}]},
        {"event_type": "chat.tool_result", "request_id": "r1", "tool_call_id": "t1",
         "rendered_result": PRIVATE, "timestamp": 101.25},
        {"event_type": "chat.error", "request_id": "r2", "content": PRIVATE, "timestamp": 104},
    ], archive=True)
    source = history.read_bytes()
    log = data / "logs/agent/agent_server.log"
    log.write_text(
        "[Front] request_routed session_id=s1 request_id=r1 dispatch_id=d1\n"
        "[Worker] runtime_dispatch_started request_id=r1 dispatch_id=d1\n"
        "[Supervisor] completed dispatch_id=d1 delivered_to_gateway=False\n"
        f"[Front] request_routed session_id=s2 request_id=r1 reason={PRIVATE}\n"
        "[Worker] request_received session_id=s1 request_id=r2\n"
    )
    result = invoke(data, "session", "--session-id", "s1", "--request-id", "r1")
    assert result["session"]["archived"]
    assert result["tools"][0]["elapsed_ms"] == 250
    assert result["open_tools"][0]["tool_call_id"] == "t2"
    assert result["counts"]["front.request_routed"] == 1
    assert result["counts"]["worker.runtime_dispatch_started"] == 1
    assert "chat.error" not in result["counts"]
    assert result["gaps"]["invalid_history"] == 1
    assert any(item["code"] == "delivery" for item in result["observations"])
    assert history.read_bytes() == source


def test_team_wal_and_session_spans_are_read_without_touching_source(data: Path):
    sid = "session-one"
    put_session(data, sid, [])
    team = data / "profile/.agent_teams/team.db"
    suffix = hashlib.blake2s(sid.encode(), digest_size=8).hexdigest()
    db = sqlite3.connect(team)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"CREATE TABLE team_task_{suffix}(team_name, task_id, status, assignee, updated_at, title)")
        db.executemany(f"INSERT INTO team_task_{suffix} VALUES(?,?,?,?,?,?)",
                       [("alpha", "task1", "open", "a", 123, PRIVATE), ("other", PRIVATE, "open", "b", 123, "")])
        db.commit()
        digest = hashlib.sha256(sid.encode()).hexdigest()
        folder = data / ".trace/sessions" / digest[:2]
        folder.mkdir(parents=True)
        trace = sqlite3.connect(folder / f"{digest}.sqlite3")
        trace.execute("CREATE TABLE otlp_span_records(session_id, trace_id, span_id, parent_span_id, request_id, "
                      "run_id, start_time_unix_nano, end_time_unix_nano, has_error, raw_json)")
        trace.execute("INSERT INTO otlp_span_records VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (sid, "trace", "span", None, "request", "run", 1000000000, 1020000000, 0, PRIVATE))
        trace.commit()
        trace.close()
        before = {f.name: f.read_bytes() for f in team.parent.iterdir()}
        result = invoke(data, "session", "--session-id", sid)
        assert result["session"]["team"][f"team_task_{suffix}"][0]["task_id"] == "task1"
        assert result["events"][0]["duration_ms"] == 20
        assert before == {f.name: f.read_bytes() for f in team.parent.iterdir()}
    finally:
        db.close()


def test_snapshot_replay_localization_and_comparison_are_offline(data: Path):
    diagnostics = {
        "observed_at": time.time() - 1, "last_rx_age": 0.3, "worker_loop_beat_age": 12.5, "pid": 99999,
        "ipc": {"send_pending": 3}, "worker_stall_context": {"request_id": "r1", "arguments": PRIVATE,
            "stack": [{"file": f"/{PRIVATE}/tool.py", "function": "read", "line": 18}]},
    }
    log = data / "logs/agent/agent_server.log"
    log.write_text("[Supervisor] runtime diagnostics: " + json.dumps(diagnostics) + "\n")
    first = invoke(data, "snapshot", "--scenario", "stall", "--lang", "en")
    assert first["samples"] == 1
    assert {"loop", "ipc_alive", "queued"} <= {f["code"] for f in first["observations"]}
    assert first["events"][0]["stack"] == ["tool.py:18:read"]
    log.unlink()
    run = first["diagnosis_id"]
    second = invoke(data, "observe", "--duration", "0.2", "--interval", "1")
    comparison = invoke(data, "compare", "--baseline", run, "--target", second["diagnosis_id"])
    assert comparison["first_difference"]["baseline"]["type"] == "supervisor.diagnostics"
    zh = invoke(data, "report", "--diagnosis-id", run, "--lang", "zh", "--save", text=True)
    en = invoke(data, "report", "--diagnosis-id", run, "--lang", "en", text=True)
    assert "业务心跳" in zh and "Worker loop beat" in en
    folder = data / "diagnostics/jw-diagnose" / run
    assert len(list(folder.glob("report-zh-*.md"))) == 1
    assert not list(folder.glob("report-en-*"))
    assert all(PRIVATE not in f.read_text(encoding="utf-8") for f in folder.iterdir())
    assert invoke(data, "timeline", "--diagnosis-id", run)["events"][0]["pid"] == 99999


@pytest.mark.parametrize("args", [
    ("session", "--session-id", "../secret"), ("report", "--diagnosis-id", ".."),
    ("observe", "--duration", "nan"), ("observe", "--duration", "10", "--interval", "0"),
    ("analyze", "--since", "200", "--until", "100"), ("snapshot", "--budget-mib", "-1"),
])
def test_invalid_input_has_no_side_effects(data: Path, args: tuple[str, ...]):
    assert "请" in invoke(data, "--lang", "zh", *args, expected=2)["message"]
    assert not (data / "diagnostics").exists()


def test_resident_worker_and_pid_reuse_are_separate(monkeypatch: pytest.MonkeyPatch, data: Path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    host = importlib.import_module("jwdiag.host")
    analysis = importlib.import_module("jwdiag.analysis")
    monkeypatch.setattr(host.paths, "get_run_dir", lambda: data / "run")
    argv = ["python", "-m", "jiuwenswarm.server.worker.main", "--socket", str(data / "run/runtime-one.sock")]
    assert host.worker_matches(argv)
    assert host.role_from_argv(argv) == "worker"
    assert host.role_from_argv(["sh", "-c", " ".join(argv)]) is None
    assert host.role_from_argv(argv + ["--dotenv", "other.env"]) is None
    samples = []
    for i, rss in enumerate([100, 200, 300, 400, 10]):
        samples.append({"ref": str(i), "monotonic": i, "processes": [{
            "role": "worker", "identity": "1@a" if i < 4 else "1@b", "rss": rss, "cpu_seconds": i / 2,
        }]})
    findings = []
    trends = analysis.process_trends(samples, findings)
    assert [p["rss"] for p in trends] == [400, 10]
    assert trends[0]["cpu_pct_one_core"] == 50
    assert {item["code"] for item in findings} == {"rss_growth", "worker_change"}


@pytest.mark.parametrize("location", ["default", "configured", "environment"])
def test_worker_logs_are_collected_from_current_and_legacy_locations(
    data: Path, monkeypatch: pytest.MonkeyPatch, location: str,
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.evidence import LogReader
    from jwdiag.host import log_files, paths

    monkeypatch.setattr(paths, "_workspace_base_dir", data)
    monkeypatch.delenv("JIUWEN_WORKER_LOG_DIR", raising=False)
    monkeypatch.delenv("JW_DIAGNOSE_CORE_DIR", raising=False)
    core_dir = data / "logs" / "worker"
    current = core_dir
    if location == "configured":
        (data / "config/config.yaml").write_text("logging:\n  worker:\n    dir: custom\n", encoding="utf-8")
        core_dir = current = data / "custom" / "worker"
    if location == "environment":
        current = data / "raw-output"
        monkeypatch.setenv("JIUWEN_WORKER_LOG_DIR", str(current))

    legacy = data / "run" / "worker-logs"
    started = time.time()
    for directory in (core_dir, current, legacy):
        directory.mkdir(parents=True, exist_ok=True)
    (core_dir / "jiuwen.log").write_text("core log\n", encoding="utf-8")
    stderr = f"runtime-worker-{'a' * 32}.stderr.log"
    (current / stderr).write_text("[Worker] request_received request_id=current\n", encoding="utf-8")
    (legacy / stderr).write_text("Fatal Python error: historical crash\n", encoding="utf-8")

    paths.reset_path_caches()
    try:
        files = [(bucket, path) for bucket, path, _ in log_files()]
        assert [(bucket, path) for bucket, path in files if path.name == stderr] == [
            ("worker", current / stderr), ("legacy_worker_run", legacy / stderr),
        ]
        assert ("core", core_dir / "jiuwen.log") in files
        assert {event["source"] for event in LogReader().poll()} == {"worker", "legacy_worker_run"}
        worker_events = LogReader().poll(worker_since=started - 1)
        assert [event["request_id"] for event in worker_events] == ["current"]
    finally:
        paths.reset_path_caches()


def test_incremental_logs_rotate_and_retry_partial_records(data: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    evidence = importlib.import_module("jwdiag.evidence")
    directory = data / "logs/agent"
    log = directory / "agent_server.log"
    monkeypatch.setattr(evidence, "log_files", lambda: [("agent", p, p.stat()) for p in directory.iterdir()])
    reader = evidence.LogReader()
    log.write_text("[Worker] request_received request_id=r1\n[Worker] request_")
    assert [e["request_id"] for e in reader.poll()] == ["r1"]
    with log.open("a") as f:
        f.write("received request_id=r2\n")
    log.rename(directory / "agent_server.log.1")
    log.write_text("[Worker] request_received request_id=r3\n")
    assert sorted(e["request_id"] for e in reader.poll()) == ["r2", "r3"]
    assert reader.poll() == []


def test_optional_heap_probe_and_mismatched_process_rejection(data: Path):
    a, b = data / "heap-a.json", data / "heap-b.json"
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import heap_probe, tracemalloc; "
        "tracemalloc.start(); heap_probe.snapshot(sys.argv[2]); "
        "allocated = bytearray(2000000); heap_probe.snapshot(sys.argv[3])"
    )
    subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS), str(a), str(b)], check=True, timeout=30)
    args = ["compare", "--kind", "heap", "--baseline", str(a), "--target", str(b)]
    assert invoke(data, *args)["traced_bytes_delta"] > 1500000
    second = json.loads(b.read_text())
    second["identity"] = "1@x"
    b.write_text(json.dumps(second))
    assert invoke(data, *args, expected=2)["error"] == "ValueError"


def test_external_observation_finds_real_resident_process_and_leaves_it_running(data: Path):
    # This isolated module only waits on stdin. No product startup or real socket is used.
    modules = data / "fixture"
    worker = modules / "jiuwenswarm/server/worker"
    worker.mkdir(parents=True)
    for folder in (worker, worker.parent, worker.parent.parent):
        (folder / "__init__.py").touch()
    (worker / "main.py").write_text("import sys\nsys.stdin.readline()\n")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(modules)
    command = [sys.executable, "-B", "-m", "jiuwenswarm.server.worker.main",
               "--socket", str(data / "run/runtime-fixture.sock")]
    with subprocess.Popen(command, cwd=modules, env=env, stdin=subprocess.PIPE) as target:
        try:
            found = invoke(data, "discover")
            assert [p["pid"] for p in found["processes"] if p["role"] == "worker"] == [target.pid]
            snapshot = invoke(data, "observe", "--duration", "1.2", "--interval", "1")
            row = next(p for p in snapshot["processes"] if p["role"] == "worker")
            assert row["rss"] > 0 and row["samples"] >= 2
            assert target.poll() is None
        finally:
            target.stdin.close()
            target.wait(timeout=10)


def test_offline_profile_uses_counts_and_strips_directory_names(data: Path):
    profile = data / "profile.raw"
    profile.write_text(
        f"run (/{PRIVATE}/main.py:1);read (/{PRIVATE}/tool.py:20) 80\n"
        "run (main.py:1);write (tool.py:21) 20\nbad line\n"
    )
    report = invoke(data, "profile", "--input", str(profile))
    assert report["stack_samples"] == 100
    assert report["inclusive"][0] == ["main.py:1:run", 100]
    assert report["deepest_python"][0] == ["tool.py:20:read", 80]
    assert report["skipped_lines"] == 1


def test_ambiguous_requests_do_not_join_unattributed_events(data: Path):
    put_session(data, "s1", [{"event_type": "chat.final", "timestamp": 100, "request_id": "shared"}])
    log = data / "logs/agent/agent_server.log"
    log.write_text(
        "[Front] request_received session_id=s2 request_id=shared dispatch_id=foreign\n"
        "[Worker] session_state_event request_id=shared\n"
        "[Worker] completion_sent dispatch_id=foreign\n"
    )
    result = invoke(data, "session", "--session-id", "s1")
    assert result["counts"] == {"chat.final": 1}


def test_untimed_old_dump_excluded_and_runtime_lifecycle_preserved(data: Path):
    dump = data / "logs/agent/runtime_diagnostics"
    dump.mkdir()
    fault = dump / "worker-1.fault.log"
    fault.write_text('File "stale.py", line 1, in stale\n')
    os.utime(fault, (90, 90))
    trace = data / ".trace/runtime/worker"
    trace.mkdir(parents=True)
    db = sqlite3.connect(trace / "run.sqlite3")
    db.execute("CREATE TABLE meta(run_id, role, pid, worker_instance, generation)")
    db.execute("INSERT INTO meta VALUES('run', 'worker', 123, 'w', 2)")
    db.execute("CREATE TABLE span_records(ingest_seq, trace_id, span_id, parent_span_id, name, outcome, start_ns, end_ns)")
    db.execute("INSERT INTO span_records VALUES(1,'t','s',NULL,'worker.unresponsive','failed',101000000000,102000000000)")
    db.commit()
    db.close()
    result = invoke(data, "timeline", "--since", "100", "--until", "110")
    assert result["counts"] == {"worker.unresponsive": 1}
    assert result["events"][0]["duration_ms"] == 1000


def test_known_normal_wait_and_normal_session_comparison(data: Path):
    for sid in ("before", "after"):
        rows = [{"event_type": "chat.ask_user", "timestamp": 100, "request_id": "a"}]
        if sid == "after":
            rows.append({"event_type": "chat.final", "timestamp": 103, "request_id": "a"})
        put_session(data, sid, rows)
    result = invoke(data, "compare", "--kind", "session", "--baseline", "before", "--target", "after")
    assert result["event_count_delta"] == {"chat.final": 1}
    assert result["first_difference"]["index"] == 1
    assert not any(item["code"] in {"error", "loop", "wait"} for item in result["baseline"]["observations"])


def test_rolling_journal_budget_preserves_latest_records(data: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    journal = importlib.import_module("jwdiag.capture").Journal(data, 512)
    for n in range(100):
        journal.append({"event": {"sequence": n}})
    segments = list(data.glob("*.jsonl"))
    assert journal.rolls > 1
    assert sum(p.stat().st_size for p in segments) <= 512
    assert json.loads((data / "samples.jsonl").read_text().splitlines()[-1])["event"]["sequence"] == 99


def test_mirrored_log_does_not_double_count_real_retries(data: Path):
    line = "2026-01-02 03:04:05.006 INFO logger: [Worker] request_received request_id=r\n"
    bucket = data / "logs/agent"
    (bucket / "agent_server.log").write_text(line * 2)
    (bucket / "full.log").write_text(line * 2)
    timeline = invoke(data, "timeline", "--request-id", "r")
    assert timeline["counts"]["worker.request_received"] == 2
    assert all("agent_server.log" in event["ref"] for event in timeline["events"])


def test_stall_request_carries_worker_identity_and_bilingual_values(data: Path):
    diag = {
        "observed_at": 120, "generation": 4, "worker_instance": "worker-b",
        "worker_loop_beat_age": 23, "last_rx_age": 0.02, "ipc": {"receive_pending": 5},
        "worker_stall_context": {"request_id": "r", "session_id": "s",
                                 "stack": [{"file": f"/{PRIVATE}/index.py", "function": "scan", "line": 10}]},
    }
    put_session(data, "s", [{"event_type": "chat.final", "request_id": "r", "timestamp": 121}])
    (data / "logs/agent/agent_server.log").write_text(json.dumps(diag) + "\n")
    args = ["session", "--session-id", "s", "--since", "110", "--until", "130"]
    zh = invoke(data, *args, "--lang", "zh", text=True)
    en = invoke(data, *args, "--lang", "en", text=True)
    assert "业务心跳" in zh and "Worker loop beat" in en
    for output in (zh, en):
        assert "index.py:10:scan" in output and "receive_pending=5" in output
    event = invoke(data, *args)["events"][0]
    assert event["worker_instance"] == "worker-b" and event["generation"] == 4
