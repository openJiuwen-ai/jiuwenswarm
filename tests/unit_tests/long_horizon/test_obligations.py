# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Frozen native duties, command receipts, and separate outer delivery evidence."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.long_horizon.flow import implement
from jiuwenswarm.long_horizon.flow.obligations import RoutedGoal, task_sources
from jiuwenswarm.long_horizon.flow.process_evidence import (
    acceptance_blocker,
    capture_coding_evidence,
    evidence_plan,
    process_evidence,
    reviewer_evidence,
)
from jiuwenswarm.long_horizon.flow.report import build_report
from jiuwenswarm.long_horizon.host.checks import CheckResult, CheckSpec, Verification, checks_digest
from tests.unit_tests.long_horizon.test_process_evidence import _call, _run

_TASK = "用现有技能，预算25分钟。实现计时器并写入 REPORT.md。运行 make test，最后在聊天中报告。"


def _packet():
    return {
        "goal_contract": {
            "schema": "pact-runtime/goal-contract/v1", "goal": "Implement a timer and deliver the report",
            "acceptance_criteria": [
                {"id": "timing", "text": "Implement a timer."},
                {"id": "document", "text": "Write REPORT.md."},
                {"id": "verify", "text": "Execute make test."},
            ],
            "non_goals": [],
        },
        "obligations": [
            {"sources": [1], "kind": "launch", "ac_id": "", "command": ""},
            {"sources": [2], "kind": "budget", "ac_id": "", "command": ""},
            {"sources": [3], "kind": "project", "ac_id": "timing", "command": ""},
            {"sources": [3], "kind": "project", "ac_id": "document", "command": ""},
            {"sources": [4], "kind": "command", "ac_id": "verify", "command": "make test"},
            {"sources": [5], "kind": "chat", "ac_id": "", "command": ""},
        ],
    }


def _planned(tmp_path, *, kind="command"):
    run = _run(tmp_path, enabled=False)
    run.task = _TASK
    value = _packet()
    value["obligations"][4].update(kind=kind, command="make test" if "command" in kind else "")
    packet = RoutedGoal.model_validate(value)
    run.contract = packet.goal_contract.model_dump(by_alias=True)
    run.preparation = {"obligations": packet.bind(task_sources(run.task))}
    run.preparation["evidence_plan"] = evidence_plan(run)
    return run


@pytest.mark.parametrize("index,changes", [
    (0, {"sources": [2]}), (0, {"sources": [0]}), (1, {"ac_id": "timing"}),
    (2, {"kind": "chat"}), (3, {"ac_id": "timing"}), (4, {"command": "make build"}),
    (4, {"command": ""}), (4, {"sources": [5]}), (5, {"sources": [5, 5]}),
])
def test_planning_refuses_incomplete_or_invented_ownership(index, changes):
    packet = _packet()
    packet["obligations"][index].update(changes)
    with pytest.raises(ValueError):
        RoutedGoal.model_validate(packet).bind(task_sources(_TASK))


def test_candidate_process_and_chat_obligations_are_bound_separately(tmp_path):
    run = _planned(tmp_path)
    assert not run.ctx.config.process_evidence_enabled
    assert [item["kind"] for item in evidence_plan(run)] == ["code", "code", "process"]
    assert acceptance_blocker(run, run.latest) == "process_command_missing"
    capture_coding_evidence(run, run.latest, _call(run, command="make test"))
    assert acceptance_blocker(run, run.latest) is None
    prompt = reviewer_evidence(run, run.latest)
    assert _TASK in prompt and "REPORT.md" in prompt and "missing mandatory process" in prompt
    run.acceptance = {"accepted": True}
    report = build_report(run, status="accepted", summary="Candidate accepted")
    assert report["acceptance"]["accepted"] and report["status"] == "accepted"
    assert [row["kind"] for row in report["delivery_obligations"]] == ["launch", "budget", "chat"]
    assert all(row["status"] == "pending" for row in report["delivery_obligations"])
    assert acceptance_blocker(run, replace(run.latest, commit="new-commit")) == "process_command_missing"
    resumed = _run(tmp_path, enabled=True)
    resumed.apply_state(run.state())
    assert evidence_plan(resumed) == evidence_plan(run)
    assert acceptance_blocker(resumed, run.latest) is None


@pytest.mark.parametrize("kind", ["history", "unresolved"])
def test_unverified_history_or_unresolved_mapping_cannot_be_waived(tmp_path, kind):
    run = _planned(tmp_path, kind=kind)
    capture_coding_evidence(run, run.latest, _call(run, command="make test"))
    assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"
    assert build_report(run, status="accepted", summary="claimed")["status"] == "partial"
    if kind == "unresolved":
        assert evidence_plan(run)[-1]["code_text"] == "Execute make test."


@pytest.mark.parametrize("kind,output,expected", [
    ("command", "OK", "observed"),
    ("command", "Ran 0 tests in 0.001s\n\nOK", "unverified"),
    ("command", "==== 0 passed in 0.2s ====", "unverified"),
    ("command", "10 passed in 0.5s", "observed"),
    ("coding_command", "OK", "unverified"),
])
def test_only_an_exact_bound_check_can_confirm_unqualified_execution(tmp_path, kind, output, expected):
    run = _planned(tmp_path, kind=kind)
    spec = CheckSpec("suite-check", "make test")
    run.checks.append(spec)
    latest = run.latest
    run.verifications.append(Verification(
        latest.name, latest.tree, checks_digest(run.checks), "passed",
        results=[CheckResult(spec.name, spec.command, spec.fingerprint(), "passed", 0, "", output, 0.1)],
        candidate_commit=latest.commit,
    ))
    assert process_evidence(run, latest)[0]["status"] == expected
    run.checks[0] = replace(spec, command="make build")
    assert process_evidence(run, latest)[0]["status"] == "unverified"


@pytest.mark.parametrize("kind", ["command", "coding_command"])
def test_terminal_receipts_cannot_cross_cleanup_or_a_later_write(tmp_path, kind):
    run = _planned(tmp_path, kind=kind)
    call = _call(run, command="make test")

    def append_shell(command, call_id):
        for event in _call(run, command=command).events():
            payload = event["payload"]
            next(iter(payload.values()))["tool_call_id"] = call_id
            call.add_event(event["event_type"], payload, attempt=call.builds)

    append_shell("make clean", "cleanup")
    capture_coding_evidence(run, run.latest, call)
    assert acceptance_blocker(run, run.latest) == "process_command_missing"
    append_shell("make test", "final-check")
    capture_coding_evidence(run, run.latest, call)
    assert process_evidence(run, run.latest)[0]["receipt"]["tool_call_id"] == "final-check"
    assert acceptance_blocker(run, run.latest) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,language,markers", [
    ("p1", "cn", ("最后一组", "清理", "副作用")),
    ("r1", "en", ("last group", "cleanup", "side effects")),
])
async def test_planned_worker_gets_receipt_rules_at_handoff(tmp_path, monkeypatch, stage, language, markers):
    run = _planned(tmp_path)
    run.ctx.language = language
    monkeypatch.setattr(run.ws, "project_matches", AsyncMock(return_value=True))
    monkeypatch.setattr(run.ws, "save", AsyncMock(return_value=replace(run.latest, name=stage)))
    seen = []

    async def worker(ctx, **kwargs):
        seen.append(kwargs["prompt"])
        return "No command run.", kwargs["record"]

    monkeypatch.setattr(implement, "scoped_agent", worker)
    await implement.run_coding_stage(run, stage=stage, prompt="Original", phase="Implement", label=stage, timeout=60)
    assert seen[0].startswith("Original") and seen[0].endswith('["make test"]')
    assert all(marker in seen[0] for marker in markers)
    assert acceptance_blocker(run, run.latest) == "process_command_missing"
