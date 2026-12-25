# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session and team evidence with deliberately overlapping identifiers."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from tests.unit_tests.test_jw_diagnose import PRIVATE, SCRIPTS, data, invoke, put_session


def test_budget_and_context_survive_offline_replay(data: Path):
    now = time.time() - 10
    main = {"event_type": "context.usage", "request_id": "r", "timestamp": now, "content": PRIVATE,
            "context_window": {"input_tokens": 900, "limit_tokens": 1000},
            "parts": {"system_prompt": {"tokens": 100, "content": PRIVATE}, PRIVATE: {"tokens": 42}}}
    put_session(data, "one", [
        main,
        {"event_type": "context.compact_boundary", "request_id": "r", "timestamp": now + 1,
         "compact_metadata": {"summarized_messages": 3, "body": PRIVATE}},
        dict(main, member_name="child", timestamp=now + 2),
        dict(main, timestamp=now + 3, context_window={"input_tokens": 200, "limit_tokens": 1000}),
        {"event_type": "chat.usage_summary", "request_id": "r", "timestamp": now + 4, "usage": {"total_tokens": 333}},
    ])
    folder = data / "profile/runtime_state"
    folder.mkdir()
    path = folder / f"one.{hashlib.sha256(b'one').hexdigest()[:16]}.skill-retrieval.json"
    payload = {
        "session_id": "one", "enabled": True, "schema_version": 2, "selection_cards": {PRIVATE: PRIVATE},
        "candidate_budget_tokens": 120, "estimated_candidate_tokens": 150,
        "prompt_snapshot": {"mode": "indexed-stale", "index_state": "stale", "total_count": 9,
                            "entries": [{"worker_id": PRIVATE}], "omitted_branch_count": 2},
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload["profile_checksum"] = hashlib.sha256(canonical.encode()).hexdigest()
    path.write_text(json.dumps(payload))
    result = invoke(data, "snapshot", "--session-id", "one")
    assert {"skill_stale", "skill_omitted"} <= {item["code"] for item in result["observations"]}
    assert result["session"]["skill_profile"]["entry_count"] == 1
    main_turn, child = result["execution"]["turns"]
    assert main_turn["latest_context"]["usage_pct"] == 20
    assert main_turn["latest_context"]["parts"] == {"system_prompt": {"tokens": 100}}
    assert main_turn["usage"][0]["total_tokens"] == 333
    assert child["latest_context"]["usage_pct"] == 90
    assert main_turn["compactions"][0]["after"]["tokens_used"] == 200
    payload["candidate_budget_tokens"] = 100
    path.write_text(json.dumps(payload))
    changed = invoke(data, "session", "--session-id", "one")
    assert changed["gaps"]["skill_profile_invalid"] == 1 and not changed["session"]["skill_profile"]
    args = ["report", "--diagnosis-id", result["diagnosis_id"]]
    assert "压缩前后观测窗口  900 → 200" in invoke(data, *args, "--lang", "zh", text=True)
    assert "Skill retrieval snapshot" in invoke(data, *args, "--lang", "en", text=True)


def test_parallel_rounds_and_ambiguous_tool_ids(data: Path):
    call = {"event_type": "chat.tool_call", "request_id": "r", "tool_call_id": "x", "tool_name": "memory_search"}
    end = {"event_type": "chat.tool_result", "request_id": "r", "tool_call_id": "x", "rendered_result": PRIVATE}
    put_session(data, "s", [
        dict(call, timestamp=1, round_id="a"), dict(call, timestamp=2, round_id="b"),
        dict(end, timestamp=3, round_id="a"), dict(end, timestamp=5, round_id="b"),
        dict(call, timestamp=6), dict(call, timestamp=7), dict(end, timestamp=8),
    ])
    report = invoke(data, "session", "--session-id", "s")
    assert [row["elapsed_ms"] for row in report["tools"]] == [2000, 3000]
    assert report["unmatched"] == 2
    assert any(o["code"] == "ambiguous_tool" for o in report["observations"])


def test_team_pending_edges_and_distinct_read_cursors(data: Path):
    put_session(data, "s", [])
    suffix = hashlib.blake2s(b"s", digest_size=8).hexdigest()
    db = sqlite3.connect(data / "profile/.agent_teams/team.db")
    db.executescript(f"""
        CREATE TABLE team_task_dependency_{suffix}(team_name,task_id,depends_on_task_id,resolved);
        INSERT INTO team_task_dependency_{suffix} VALUES ('alpha','a','b',0),('alpha','b','c',1);
        CREATE TABLE team_message_{suffix}(team_name,message_id,from_member_name,to_member_name,timestamp,broadcast,is_read);
        INSERT INTO team_message_{suffix} VALUES ('alpha','m1','a','b',10,0,0),('alpha','m2','a',NULL,12,1,NULL);
        CREATE TABLE message_read_status_{suffix}(team_name,member_name,read_at);
        INSERT INTO message_read_status_{suffix} VALUES ('alpha','a',1),('alpha','b',11),('alpha','c',12);
    """)
    db.close()
    report = invoke(data, "session", "--session-id", "s")
    assert report["execution"]["team_snapshot"] == {
        "unresolved": [{"task": "a", "requires": "b"}], "unread_direct": 1,
        "broadcasts_after_cursor": {"a": 0, "b": 1, "c": 0},
    }


def test_comparison_reorders_concurrent_requests_but_keeps_retry(data: Path):
    for sid, order in (("baseline", ["search", "read"]), ("other", ["read", "search"])):
        rows = []
        for index, name in enumerate(order):
            key = f"{sid}-{name}"
            rows.append({"event_type": "chat.tool_call", "request_id": key, "tool_call_id": key,
                         "timestamp": 100 + index, "tool_name": name})
            rows.append({"event_type": "chat.tool_result", "request_id": key, "tool_call_id": key,
                         "timestamp": 102 + index + (sid == "other"), "rendered_result": PRIVATE})
        put_session(data, sid, rows)
    args = ["compare", "--kind", "session", "--baseline", "baseline", "--target", "other"]
    comparison = invoke(data, *args)
    assert comparison["first_difference"]
    stages = comparison["stages"]
    assert stages["matched"] == 2 and stages["difference_count"] == 0
    assert stages["median_durations"]["tool.search"] == {
        "baseline_ms": 2000, "target_ms": 3000, "delta_ms": 1000, "counts": [1, 1],
    }
    with (data / "profile/agent/sessions/other/history.jsonl").open("a") as output:
        output.write('\n{"event_type":"chat.error","request_id":"other-read","attempt":2,"timestamp":110}\n')
    changes = invoke(data, *args)["stages"]["differences"]
    assert len(changes) == 1 and changes[0]["kind"] == "added"
    assert changes[0]["target"]["type"] == "chat.error"
    assert "各阶段耗时中位数" in invoke(data, *args, "--lang", "zh", text=True)


def test_comparison_keeps_missing_io_and_worker_replacements_unknown(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag.comparison import compare_stages

    baseline = {"role": "worker", "identity": "1@0", "seconds": 5, "rss_peak": 100, "read_bytes_delta": 100,
                "cpu_pct_one_core": 5, "refs": ["a", "b"]}
    target = dict(baseline, identity="4@20", seconds=10, rss_peak=130, cpu_pct_one_core=7)
    left, right = {"processes": [baseline]}, {"processes": [target]}
    empty = {"events": []}
    result = compare_stages(empty, empty, left, right)["resources"]["worker"]
    assert result["delta"] == {"cpu_pct_one_core": 2, "rss_peak": 30, "read_bytes_per_sec": -10}
    del target["read_bytes_delta"]
    result = compare_stages(empty, empty, left, right)["resources"]["worker"]
    assert "read_bytes_per_sec" not in result["delta"]
    right["processes"].append(dict(target, identity="5@21"))
    result = compare_stages(empty, empty, left, right)["resources"]["worker"]
    assert result["target"]["identities"] == 2 and not result["delta"]


def test_saved_evidence_chart_is_local_scoped_and_bilingual(data: Path):
    import xml.etree.ElementTree as xml

    log = data / "logs/agent/agent_server.log"
    now = time.time()
    log.write_text("".join(
        json.dumps({"timestamp": now - 3 + index, "request_id": "visible", "dispatch_id": "d",
                    "message": f"[Worker] {stage}"}) + "\n"
        for index, stage in enumerate(("request_received", "runtime_dispatch_started", "request_finished"))
    ))
    run = invoke(data, "snapshot")["diagnosis_id"]
    directory = data / "diagnostics/jw-diagnose" / run
    args = ["report", "--diagnosis-id", run, "--limit", "1"]
    assert "chart" not in invoke(data, *args)
    for lang, title in (("zh", "资源观测"), ("en", "Observed resources")):
        saved = invoke(data, *args, "--lang", lang, "--save")
        assert saved["chart"] == saved["saved"] + ".svg"
        graph = (directory / saved["chart"]).read_text()
        assert title in graph and "visible" in graph and "1,000.00 ms" in graph
        assert "<script" not in graph and "href=" not in graph
        assert xml.fromstring(graph).tag.endswith("svg")
        assert saved["chart"] in (directory / (saved["saved"] + ".md")).read_text()
    filtered = invoke(data, *args, "--save", "--request-id", "unrelated")
    assert "visible" not in (directory / filtered["chart"]).read_text()


def test_local_records_require_matching_signals_and_existing_files(
    data: Path, monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from jwdiag import related

    folder = data / "bugfix"
    folder.mkdir()
    monkeypatch.setattr(related, "DOCS", data)
    name = "B_20261124_1214_event-loop-block"
    (folder / (name + ".md")).write_text(PRIVATE)
    row = f"| [{name}]({name}.md) | B | Worker 事件循环阻塞 | {PRIVATE} |\n"
    (folder / "INDEX.md").write_text(row + row + row.replace(name, "B_absent"))
    assert related.related([])["matches"] == []
    result = related.related([{"code": "worker_stack", "refs": ["a", "b"]}])
    assert result["unavailable"] == ["specs"]
    assert result["matches"] == [{
        "id": name, "path": f".agents/agent-docs/bugfix/{name}.md", "signals": {"worker_stack": ["a", "b"]},
    }]


def test_related_replays_stall_evidence_without_session_text(data: Path):
    for index in range(3):
        row = {"observed_at": time.time() - 5 + index, "worker_loop_beat_age": 15, "last_rx_age": 0.5,
               "worker_instance": "wk", "worker_stall_context": {"stack": [
                   {"file": "skill.py", "line": 30, "function": "scan"},
               ]}}
        with (data / "logs/agent/agent_server.log").open("a") as output:
            output.write("[Supervisor] runtime diagnostics: " + json.dumps(row) + "\n")
    run = invoke(data, "snapshot")["diagnosis_id"]
    args = ["report", "--diagnosis-id", run, "--related"]
    report = invoke(data, *args, "--lang", "en")
    assert not report["related"]["unavailable"]
    matches = report["related"]["matches"]
    assert any("worker_stack" in item["signals"] for item in matches)
    assert len({item["path"] for item in matches}) == len(matches)
    assert "本地相关记录" in invoke(data, *args, "--lang", "zh", text=True)


def test_case_failures_join_by_explicit_request_and_hide_assertions(data: Path):
    put_session(data, "one", [
        {"event_type": "chat.error", "request_id": "r", "timestamp": 10},
        {"event_type": "chat.final", "request_id": "ok", "timestamp": 12},
    ])
    path = data / "cases.xml"
    path.write_text(f"""<testsuites><testsuite><testcase name="{PRIVATE}"><properties>
      <property name="session_id" value="one"/><property name="request_id" value="r"/></properties>
      <failure message="{PRIVATE}">{PRIVATE}</failure></testcase>
      <testcase name="ok"><properties><property name="request_id" value="ok"/></properties><error/></testcase>
      <testcase><failure/></testcase><testcase><skipped/></testcase></testsuite></testsuites>""")
    args = ["session", "--session-id", "one", "--test-report", str(path), "--limit", "1"]
    evidence = invoke(data, *args)["test_evidence"]
    assert evidence["failed"] == 3 and evidence["cases"] == 4
    assert evidence["failures"][0]["errors"] == ["history.jsonl#1"]
    assert evidence["failures"][1]["final_seen"]
    assert evidence["failures"][2]["match"] == "unlinked"
    assert "失败用例与运行证据" in invoke(data, *args, "--lang", "zh", text=True)
    path.write_text('<!DOCTYPE testsuite><testsuite/>')
    assert invoke(data, *args, expected=2)["error"] == "ValueError"


def test_web_test_session_match_is_not_request_attribution(data: Path):
    put_session(data, "one", [{"event_type": "chat.error", "request_id": "r", "timestamp": 10}])
    path = data / "report.json"
    path.write_text(json.dumps({
        "context": {"session_id": "one", "workspace_home": PRIVATE, "backend_log": PRIVATE},
        "cases": [{"status": "PASS"}, {"status": "FAIL", "details": PRIVATE, "screenshots": [PRIVATE]},
                  {"status": "FAIL", "request_id": "r", "session_id": "foreign"}],
    }))
    args = ["session", "--session-id", "one", "--test-report", str(path)]
    result = invoke(data, *args)["test_evidence"]
    first, second = result["failures"]
    assert first["case"] == 2 and first["match"] == "session" and "errors" not in first
    assert second["match"] == "unlinked"
    assert "session only" in invoke(data, *args, "--lang", "en", text=True)


def test_compare_includes_repeated_call_counts_alongside_first_changed_result(data: Path):
    call = {"event_type": "chat.tool_call", "tool_name": "lookup", "request_id": "r"}
    result = {"event_type": "chat.tool_result", "request_id": "r"}
    put_session(data, "a", [
        dict(call, tool_call_id="first", timestamp=1), dict(result, tool_call_id="first", ok=False, timestamp=2),
        dict(call, tool_call_id="next", timestamp=3), dict(result, tool_call_id="next", ok=True, timestamp=4),
    ])
    put_session(data, "b", [
        dict(call, tool_call_id="new", timestamp=1), dict(result, tool_call_id="new", ok=True, timestamp=2),
    ])
    args = ["compare", "--kind", "session", "--baseline", "a", "--target", "b"]
    change = invoke(data, *args)["stages"]["differences"][0]
    assert change["step"] == 2 and change["target"]["ok"] and not change["baseline"]["ok"]
    assert change["call_count_changes"] == [{
        "tool": "lookup", "counts": [2, 1], "baseline_refs": ["history.jsonl#1", "history.jsonl#3"],
        "target_refs": ["history.jsonl#1"],
    }]
    text = invoke(data, *args, "--lang", "zh", text=True)
    assert "lookup  2 → 1" in text and "ok  否 → 是" in text
