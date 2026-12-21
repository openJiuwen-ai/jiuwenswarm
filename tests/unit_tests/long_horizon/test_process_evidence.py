# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Keep executable acceptance checks distinct from host-observed process requirements."""

from __future__ import annotations

import json
import time
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.long_horizon.flow import process_evidence as evidence_module
from jiuwenswarm.long_horizon.flow import public_checks as checks
from jiuwenswarm.long_horizon.flow.lh import may_implement
from jiuwenswarm.long_horizon.flow.process_evidence import (
    acceptance_blocker,
    capture_coding_evidence,
    evidence_blocker,
    evidence_plan,
    process_evidence,
    reviewer_evidence,
)
from jiuwenswarm.long_horizon.flow.report import build_report
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.context import LHRunContext, LongHorizonConfig, RunArgs, parse_run_args
from jiuwenswarm.long_horizon.host.observations import HostObservation, OfflinePolicy
from jiuwenswarm.long_horizon.host.scope import CallRecord
from jiuwenswarm.long_horizon.host.workspace import Candidate

_FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "process_criteria.json").read_text(encoding="utf-8"))
_COMMAND = "(cd tests && python3 -m unittest submission_tests -v)"


def _run(tmp_path: Path, *, enabled: bool = True) -> LHRun:
    now = time.time()
    ctx = LHRunContext(
        run_id="run-ac", session_id="session-ac", script_path="", project_dir=tmp_path, team_ws_root=tmp_path,
        artifacts_root=tmp_path / "run", args=RunArgs(task="Optimize"), relaunch_kind=None,
        leader=None, build_context=None, config=LongHorizonConfig(process_evidence_enabled=enabled),
        bound_at=now, deadline_unix=now + 7200,
    )
    run = LHRun.from_context(ctx)
    run.contract["acceptance_criteria"] = _FIXTURE["criteria"]
    run.ws.latest = Candidate("p1", None, "tree", commit="p1-commit")
    return run


def _stub_review(monkeypatch, *, omit=None):
    seen = {}

    async def review(run, s0, criterion, prompt, deadline):
        seen[criterion.id] = (criterion.text, prompt)
        count = _FIXTURE["reviewed_checks"].get(criterion.id, 1)
        if not count or criterion.id == omit:
            return None, "PublicEvidenceUnavailable"
        check = SimpleNamespace(command="python -V", rationale="Example coverage")
        return SimpleNamespace(checks=[check] * count), ""

    monkeypatch.setattr(checks, "_criterion", review)
    return seen


@pytest.mark.asyncio
async def test_public_review_routes_history_before_generation_and_leaves_it_unverified(tmp_path, monkeypatch):
    run = _run(tmp_path)
    seen = _stub_review(monkeypatch)
    result = await checks.public_checks(run, run.latest)
    assert run.ctx.config.require_complete_public_review and may_implement(run, result)
    assert len(result.checks) == 9
    assert {key for key, count in _FIXTURE["reviewed_checks"].items() if count} == set(seen)
    assert "suite-ac11-check1" in {check.name for check in result.checks}
    review = json.loads((run.records_dir / "public-review.json").read_text(encoding="utf-8"))
    assert review["code_coverage"] == {"required": 8, "reviewed": 8, "checks": 9}
    evidence = review["process_evidence"]
    assert {item["source"] for item in evidence} == {"duration", "offline", "command"}
    assert all(item["status"] == "unverified" and item["reason"] for item in evidence)
    assert all(item["id"] in reviewer_evidence(run, run.latest) for item in evidence)
    report = build_report(run, status="partial", summary="No host evidence")
    assert report["process_evidence"] == evidence
    assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"


@pytest.mark.asyncio
async def test_switch_off_requires_checks_for_all_criteria(tmp_path, monkeypatch):
    run = _run(tmp_path, enabled=False)
    seen = _stub_review(monkeypatch)
    result = await checks.public_checks(run, run.latest)
    assert len(seen) == 11 and len(result.checks) == 9 and not may_implement(run, result)
    assert "process_evidence" not in run.public_review and not reviewer_evidence(run, run.latest)


@pytest.mark.asyncio
async def test_failed_code_check_and_mixed_criteria_still_block_p1(tmp_path, monkeypatch):
    run = _run(tmp_path)
    _stub_review(monkeypatch, omit="cycle-count-below-900")
    result = await checks.public_checks(run, run.latest)
    assert not may_implement(run, result) and "cycle-count-below-900" in result.reason
    mixed = _FIXTURE["mixed"]
    run.contract["acceptance_criteria"] = [mixed, _FIXTURE["criteria"][1]]
    seen = _stub_review(monkeypatch, omit=mixed["id"])
    result = await checks.public_checks(run, run.latest)
    assert not may_implement(run, result) and len(result.checks) == 1
    text, prompt = seen[mixed["id"]]
    assert "<900" in text and _COMMAND not in text and "host separately records" in prompt
    assert run.public_review["process_evidence"][0]["text"] == mixed["text"]


@pytest.mark.asyncio
async def test_unknown_code_and_pure_process_only_do_not_open_gate(tmp_path, monkeypatch):
    run = _run(tmp_path)
    run.contract["acceptance_criteria"] = [
        {"id": "offline-work", "text": "All work is performed offline and the app must work offline."},
        {"id": "deadline", "text": "The whole build must finish within two hours."},
        {"id": "cycle", "text": "运行 `pytest` 且性能必须严格低于 900。"},
    ]
    assert [row["kind"] for row in evidence_plan(run)] == ["code", "code", "mixed"]
    run.contract["acceptance_criteria"] = [_FIXTURE["criteria"][8]]
    seen = _stub_review(monkeypatch)
    result = await checks.public_checks(run, run.latest)
    assert not may_implement(run, result) and not seen


def _call(run, *, command=_COMMAND, cwd=None, code=0, success=True, background=False):
    call = CallRecord("call-1", run.latest.name)
    attempt = call.begin_build()
    args = {"command": command, "run_in_background": background}
    call.add_event("chat.tool_call", {"tool_call": {
        "tool_name": "bash", "tool_call_id": "tc1", "arguments": args,
    }}, attempt=attempt)
    call.add_event("chat.tool_result", {"tool_result": {
        "tool_name": "bash", "tool_call_id": "tc1", "success": success, "exit_code": code,
        "cwd": str(cwd or run.project_dir), "rendered_result": "private worker output",
    }}, attempt=attempt)
    return call


def _observation(run: LHRun) -> HostObservation:
    now = time.monotonic()
    return HostObservation(
        context=run.ctx, started_monotonic=now - 1, timeout_seconds=7200,
        offline_policy=OfflinePolicy("execution sandbox", "all_task_execution", now - 3, now + 7200),
    )


def test_host_receipts_are_bound_to_checkpoint_and_elapsed_is_only_as_of_review(tmp_path):
    run = _run(tmp_path)
    capture_coding_evidence(run, run.latest, _call(run))
    observation = _observation(run)
    run.ctx.host_observation = observation
    rows = process_evidence(run, run.latest)
    assert [row["status"] for row in rows] == ["observed", "observed_so_far", "observed_so_far"]
    assert rows[-1]["receipt"]["elapsed_seconds"] >= 1
    assert rows[0]["receipt"]["exit_code"] == 0
    assert "private worker output" not in reviewer_evidence(run, run.latest)
    assert "private worker output" not in json.dumps(run.state())
    assert acceptance_blocker(run, run.latest) is None
    other = replace(run.latest, commit="new-commit")
    assert acceptance_blocker(run, other) == "process_command_missing"
    with pytest.raises(FrozenInstanceError):
        observation.timeout_seconds = 9000
    with pytest.raises(FrozenInstanceError):
        observation.offline_policy.enforced_until_monotonic = 1


@pytest.mark.parametrize("case", ["missing", "verifier", "late_start", "early_end", "nonfinite", "blank", "forged"])
def test_missing_or_incomplete_offline_coverage_cannot_authorize_delivery(tmp_path, case):
    run = _run(tmp_path)
    capture_coding_evidence(run, run.latest, _call(run))
    observation = _observation(run)
    policy = observation.offline_policy
    invalid = {
        "missing": None,
        "verifier": replace(policy, target="verifier"),
        "late_start": replace(policy, started_monotonic=time.monotonic()),
        "early_end": replace(policy, enforced_until_monotonic=time.monotonic() + 1),
        "nonfinite": replace(policy, enforced_until_monotonic=float("inf")),
        "blank": replace(policy, source=" "),
        "forged": {"source": "execution sandbox", "target": "all_task_execution"},
    }
    run.ctx.host_observation = replace(observation, context=run.ctx, offline_policy=invalid[case])
    assert process_evidence(run, run.latest)[1]["status"] == "unverified"
    assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"


@pytest.mark.parametrize("case", ["missing", "arguments", "mapping", "same_ids", "run_id", "epoch"])
def test_untrusted_or_stale_observations_block_acceptance_and_delivery(tmp_path, case):
    run = _run(tmp_path)
    capture_coding_evidence(run, run.latest, _call(run))
    fake = {"run_id": run.run_id, "epoch": run.ctx.epoch, "started_monotonic": time.monotonic(),
            "timeout_seconds": 7200, "offline_policy": {"target": "all_task_execution"}}
    if case == "arguments":
        run.ctx.args = parse_run_args(json.dumps({"task": "Optimize", "host_observation": fake}))
        assert run.ctx.host_observation is None
    elif case == "mapping":
        run.ctx.host_observation = fake
    elif case == "same_ids":
        other = _run(tmp_path)
        run.ctx.host_observation = _observation(other)
    elif case in ("run_id", "epoch"):
        run.ctx.host_observation = _observation(run)
        if case == "run_id":
            run.ctx.run_id = "another"
        else:
            run.ctx.epoch += 1
    rows = process_evidence(run, run.latest)
    assert [row["status"] for row in rows] == ["observed", "unverified", "unverified"]
    assert evidence_blocker(rows) == "process_evidence_unverified"
    assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"
    run.acceptance = {"accepted": True}
    report = build_report(run, status="accepted", summary="Earlier review accepted")
    assert report["status"] == "partial" and report["acceptance"]["accepted"] is False


def test_resumed_run_needs_new_host_observations_even_when_command_receipts_survive(tmp_path):
    original = _run(tmp_path)
    original.ctx.host_observation = _observation(original)
    capture_coding_evidence(original, original.latest, _call(original))
    assert acceptance_blocker(original, original.latest) is None
    resumed = _run(tmp_path)
    resumed.apply_state(json.loads(json.dumps(original.state())))
    resumed.ctx.epoch += 1
    assert resumed.ctx.host_observation is None
    assert acceptance_blocker(resumed, resumed.latest) == "process_evidence_unverified"
    resumed.ctx.host_observation = _observation(resumed)
    assert acceptance_blocker(resumed, resumed.latest) is None


@pytest.mark.parametrize("limit", [None, 0, -1, True, float("nan"), float("inf"), 10 ** 400, 0.1, 7201])
def test_missing_or_inconsistent_host_timeout_never_proves_duration(tmp_path, limit):
    run = _run(tmp_path)
    run.contract["acceptance_criteria"] = [_FIXTURE["criteria"][9]]
    run.ctx.host_observation = replace(_observation(run), context=run.ctx, timeout_seconds=limit)
    assert process_evidence(run, run.latest)[0]["status"] == "unverified"
    assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"


def test_inconsistent_or_nonfinite_host_clock_is_unverified(tmp_path):
    run = _run(tmp_path)
    for start in (time.monotonic() + 30, float("nan"), float("-inf")):
        run.ctx.host_observation = replace(_observation(run), context=run.ctx, started_monotonic=start)
        assert process_evidence(run, run.latest)[2]["reason"] == "inconsistent_host_clock"
        assert acceptance_blocker(run, run.latest) == "process_evidence_unverified"


@pytest.mark.parametrize("case", ["scratch", "background", "incomplete", "conflict", "later_write", "partial"])
def test_nonmatching_commands_and_contradictory_receipts_cannot_authorize_delivery(tmp_path, case):
    run = _run(tmp_path)
    call = _call(run, cwd=tmp_path / "scratch" if case == "scratch" else tmp_path,
                 code=None if case == "incomplete" else 1 if case == "conflict" else 0,
                 background=case == "background", command=_COMMAND + " || true" if case == "partial" else _COMMAND)
    if case == "later_write":
        call.add_event("chat.tool_call", {"tool_call": {"tool_name": "write_file"}}, attempt=1)
    capture_coding_evidence(run, run.latest, call)
    run.ctx.host_observation = _observation(run)
    assert acceptance_blocker(run, run.latest)
    assert process_evidence(run, run.latest)[0]["status"] == "unverified"


def test_same_tree_command_receipt_changes_admission_but_elapsed_time_does_not(tmp_path):
    from jiuwenswarm.long_horizon.flow.loop import _acceptance_input

    run = _run(tmp_path)
    observation = _observation(run)
    run.ctx.host_observation = observation
    first = _acceptance_input(run, run.latest, None)
    assert "process_command_missing" in first
    capture_coding_evidence(run, run.latest, _call(run))
    second = _acceptance_input(run, run.latest, None)
    assert first != second
    run.ctx.host_observation = replace(
        observation, context=run.ctx, started_monotonic=observation.started_monotonic - 1,
    )
    assert second == _acceptance_input(run, run.latest, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_bash_tool_exit_receipts_use_real_shell_and_are_worker_local(tmp_path, enabled):
    from uuid import uuid4

    from openjiuwen.core.single_agent.ability_manager import AbilityManager
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperation, SysOperationCard
    from openjiuwen.harness.tools.shell.bash._tool import BashTool

    from jiuwenswarm.long_horizon.host.coding import CodingCall
    from jiuwenswarm.long_horizon.host.scope import POLICY_FULL, StageScope
    from jiuwenswarm.long_horizon.host.scope_rail import StageScopeRail

    run = _run(tmp_path, enabled=enabled)
    owner = uuid4().hex
    operation = SysOperation(SysOperationCard(id=owner, mode=OperationMode.LOCAL, work_config=LocalWorkConfig()))
    shell = operation.shell()
    tool, sibling = BashTool(operation, agent_id=owner), BashTool(operation)
    manager = AbilityManager(owner_id=owner)
    manager.add_ability(tool.card, tool)
    agent = SimpleNamespace(ability_manager=manager, deep_config=SimpleNamespace())
    call = CallRecord("p1-1", "p1")
    call.coding = CodingCall(run.ctx, call, timeout=30)
    scope = StageScope(run.run_id, "p1", tmp_path, POLICY_FULL, False, (), call)
    rail = StageScopeRail(scope, build_attempt=call.begin_build())
    rail.init(agent)
    try:
        for code in (7, 0):
            call_id = f"bash-{code}"
            args = {"command": f"python3 -c 'raise SystemExit({code})'", "workdir": str(tmp_path)}
            inputs = SimpleNamespace(tool_call=SimpleNamespace(name="bash", id=call_id, arguments=args),
                                     tool_name="bash", tool_args=args, tool_msg=None)
            ctx = SimpleNamespace(inputs=inputs, exception=None)
            await rail.before_tool_call(ctx)
            assert sibling._operation is operation and operation.shell() is shell
            assert tool._operation.shell().__class__ is shell.__class__
            inputs.tool_result = await tool.invoke(args)
            await rail.after_tool_call(ctx)
            event = call.events()[-1]["payload"]["tool_result"]
            assert event["exit_code"] == code
            assert event["success"] is (code == 0)
        assert sibling._operation.shell() is shell and tool._operation is not operation
    finally:
        rail.uninit(agent)
        manager.teardown_tools()
    assert tool._operation is operation


def test_a_trailing_batch_can_prove_multiple_distinct_required_commands(tmp_path):
    run = _run(tmp_path)
    run.contract["acceptance_criteria"] = [
        {"id": "checks", "text": "Run `pytest`."}, {"id": "types", "text": "Run `mypy`."},
    ]
    call = _call(run, command="pytest")
    for event in _call(run, command="mypy").events():
        call.add_event(event["event_type"], event["payload"], attempt=1)
    capture_coding_evidence(run, run.latest, call)
    assert {item["command"] for item in process_evidence(run, run.latest)} == {"pytest", "mypy"}
    assert acceptance_blocker(run, run.latest) is None
    resumed = _run(tmp_path)
    resumed.apply_state(run.state())
    assert acceptance_blocker(resumed, run.latest) is None


@pytest.mark.parametrize("elapsed,expect", [(20, "accepted"), (7201, "partial")])
def test_delivery_rechecks_elapsed_time_after_review(tmp_path, monkeypatch, elapsed, expect):
    run = _run(tmp_path)
    run.contract["acceptance_criteria"] = [_FIXTURE["criteria"][9]]
    observation = _observation(run)
    run.ctx.host_observation = observation
    assert acceptance_blocker(run, run.latest) is None
    run.acceptance = {"accepted": True}
    clock = SimpleNamespace(monotonic=lambda: observation.started_monotonic + elapsed)
    monkeypatch.setattr(evidence_module, "time", clock)
    report = build_report(run, status="accepted", summary="Earlier review accepted")
    assert report["status"] == expect
    assert report["acceptance"]["accepted"] is (elapsed == 20)
    row = report["process_evidence"][0]
    assert row["receipt"]["elapsed_seconds"] == pytest.approx(elapsed)
    assert row["status"] == ("observed_so_far" if elapsed == 20 else "violated")
    if elapsed > 7200:
        assert acceptance_blocker(run, run.latest) == "process_constraint_violated"
        assert report["stop_reason"] == "process_constraint_violated"


@pytest.mark.asyncio
async def test_no_review_time_still_records_unverified_process_obligations(tmp_path, monkeypatch):
    run = _run(tmp_path)
    monkeypatch.setattr(checks, "public_review_deadline", lambda current: 0.0)
    result = await checks.public_checks(run, run.latest)
    assert not may_implement(run, result)
    assert run.public_review["code_coverage"] == {"required": 8, "reviewed": 0, "checks": 0}
    assert len(run.public_review["process_evidence"]) == 3
    assert all(row["status"] == "unverified" for row in run.public_review["process_evidence"])
