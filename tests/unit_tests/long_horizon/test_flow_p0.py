# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The published workflow end to end on a fake SwarmFlow provider (M1 stages)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.runtime.background_task_controller import SwarmflowRunHandle
from openjiuwen.agent_teams.workflow.engine.loader import load_workflow_meta, load_workflow_source
from openjiuwen.agent_teams.workflow.engine.seam import use_provider

from jiuwenswarm.long_horizon.host import locks
from jiuwenswarm.long_horizon.host.controller import LongHorizonAwareController
from jiuwenswarm.long_horizon.host.scope import POLICY_FULL, active_scope
from jiuwenswarm.long_horizon.host.trust import _PUBLISHED_WORKFLOW


class _FailingSession:
    """Native session whose turns fail: clarification and planning degrade."""

    def __init__(self, provider):
        self.provider = provider

    async def send(self, prompt, *, schema=None):
        scope = active_scope()
        assert scope is not None and scope.policy in ("read_only", "none")
        self.provider.session_turns.append(scope.stage)
        return None

    async def aclose(self):
        return None


class _Provider:
    """Just enough of the SwarmFlow provider seam for the LH flow."""

    def __init__(self, behave):
        self.behave = behave
        self.calls = []
        self.session_turns = []
        self.side_calls = []
        self.phases = []
        self.logs = []

    async def agent(self, prompt, *, label=None, phase=None, schema=None, options=None):
        scope = active_scope()
        assert scope is not None, "the stage scope must be visible where the worker is built"
        if scope.stage == "localization":
            self.side_calls.append(scope.stage)
            return None  # graph localization degrades to its deterministic fallback
        self.calls.append({"label": label, "phase": phase, "stage": scope.stage, "policy": scope.policy,
                           "root": scope.root, "prompt": prompt})
        return await self.behave(scope, len(self.calls))

    def agent_session(self, *, label=None, phase=None, instructions=None, options=None):
        return _FailingSession(self)

    def phase(self, title):
        self.phases.append(title)

    def log(self, message):
        self.logs.append(str(message))


def _handle(tmp_path, *, run_id="run-1", relaunch=None):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    (project / "app.py").write_text("print('hi')\n", encoding="utf-8")
    build_context = SimpleNamespace(config={}, project_dir=str(project), team_ws_root=str(tmp_path / "team"),
                                    session_id="sess-1")
    inputs = {"script_path": str(_PUBLISHED_WORKFLOW),
              "args": json.dumps({"task": "Add feature.py that prints ok", "time_budget_minutes": 30})}
    if relaunch:
        inputs["_relaunch_kind"] = relaunch
    return SwarmflowRunHandle(task_id="t", run_id=run_id, abort_event=None, backend=None,
                              native=SimpleNamespace(build_context=build_context), inputs=inputs,
                              session_id="sess-1")


async def _run_workflow(tmp_path, provider, handle):
    controller = LongHorizonAwareController()
    controller.register(handle)
    token = use_provider(provider)
    try:
        loaded = load_workflow_source(str(_PUBLISHED_WORKFLOW))
        return await loaded.module.run(handle.inputs["args"])
    finally:
        from openjiuwen.agent_teams.workflow.engine import seam

        seam._provider.reset(token)
        controller.deregister(handle.run_id)


def test_published_script_meta_is_a_static_literal():
    meta = load_workflow_meta(str(_PUBLISHED_WORKFLOW))
    assert meta["name"] == "long-horizon-coding"
    assert [phase["title"] for phase in meta["phases"]][0] == "P0"


@pytest.mark.asyncio
async def test_p0_runs_on_the_project_and_the_run_reports_partial(tmp_path):
    async def behave(scope, number):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented feature.py.\nPACT_REVIEW_READY"

    provider = _Provider(behave)
    report = await _run_workflow(tmp_path, provider, _handle(tmp_path))
    assert report["status"] == "partial"
    assert report["changed_files"]["added"] == ["feature.py"]
    assert [call["stage"] for call in provider.calls] == ["p0"]
    assert provider.calls[0]["policy"] == POLICY_FULL
    assert provider.calls[0]["root"] == (tmp_path / "project").resolve()
    assert "Add feature.py that prints ok" in provider.calls[0]["prompt"]
    # Failing native sessions leave the public review incomplete: LH delivers P0 without P1.
    assert provider.phases == ["P0", "Understand", "Plan", "Public checks", "Deliver"]
    assert report["stop_reason"] == "public_review_incomplete"
    artifacts = tmp_path / "team" / "long-horizon" / "run-1"
    assert json.loads((artifacts / "records" / "result.json").read_text(encoding="utf-8"))["status"] == "partial"
    assert locks.holder(tmp_path / "project") is None
    # Failing native sessions degrade clarification and planning to the original-task pair.
    preparation = json.loads((artifacts / "records" / "suite-preparation.json").read_text(encoding="utf-8"))
    assert preparation["planning_status"] == "degraded_original_task"
    assert preparation["obligations"][0]["kind"] == "unresolved"
    assert preparation["obligations"][0]["ac_id"] == preparation["goal_contract"]["acceptance_criteria"][0]["id"]
    pending = report["delivery_obligations"]
    assert [item["kind"] for item in pending] == ["launch", "budget", "chat"]
    assert all(item["status"] == "pending" and item["applicability"] == "unresolved" for item in pending)
    assert all(item["source_ref"] == "goal_contract.goal" for item in pending)
    assert preparation["localization"]["status"] == "degraded"
    assert "clarification-proposal-1" in provider.session_turns
    brief = (artifacts / "records" / "brief.md").read_text(encoding="utf-8")
    assert "Add feature.py that prints ok" in brief


@pytest.mark.asyncio
@pytest.mark.parametrize(("minutes", "expected"), [(120, 6840), (480, 21600)])
async def test_default_draft_uses_the_implementation_deadline_and_only_one_turn(tmp_path, minutes, expected):
    async def behave(scope, number):
        assert expected - 30 < scope.record.coding.timeout <= expected
        return "unchanged"

    provider = _Provider(behave)
    handle = _handle(tmp_path)
    # Let the long case exercise the independent single-turn limit under an explicit host cap.
    handle.native.build_context.config["long_horizon"] = {"default_time_budget_minutes": minutes}
    handle.inputs["args"] = json.dumps({"task": "Inspect the project", "time_budget_minutes": minutes})
    report = await _run_workflow(tmp_path, provider, handle)
    assert report["status"] == "partial", report
    assert [call["stage"] for call in provider.calls] == ["p0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [59.0, 95.0])
async def test_unchanged_p0_rechecks_only_inside_its_original_window(tmp_path, monkeypatch, left):
    from jiuwenswarm.long_horizon.flow.run import TimeWindows

    remaining = 1400.0
    monkeypatch.setattr(TimeWindows, "soft_remaining", lambda self: remaining)

    async def behave(scope, number):
        nonlocal remaining
        assert remaining - 30 < scope.record.coding.timeout <= remaining
        remaining = left
        if number == 2:
            (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return f"turn {number}"

    provider = _Provider(behave)
    handle = _handle(tmp_path)
    handle.native.build_context.config["long_horizon"] = {"retry_unchanged_draft": True}
    report = await _run_workflow(tmp_path, provider, handle)
    if left < 60:
        assert [call["stage"] for call in provider.calls] == ["p0"]
        assert report["status"] == "partial"
        return
    assert [call["stage"] for call in provider.calls] == ["p0", "p0-retry"]
    assert "Re-check the task" in provider.calls[1]["prompt"]
    assert report["changed_files"]["added"] == ["feature.py"]


@pytest.mark.asyncio
async def test_failed_worker_still_saves_the_candidate(tmp_path):
    async def behave(scope, number):
        (scope.root / "half.py").write_text("x = 1\n", encoding="utf-8")
        return None

    report = await _run_workflow(tmp_path, _Provider(behave), _handle(tmp_path))
    assert report["status"] == "partial"
    assert {"name": "p0", "status": "failed", "candidate": "p0"} in report["stages"]
    assert report["changed_files"]["added"] == ["half.py"]


@pytest.mark.asyncio
async def test_unexpected_error_returns_a_stopped_report_without_rollback(tmp_path):
    async def behave(scope, number):
        (scope.root / "partial.py").write_text("x = 1\n", encoding="utf-8")
        raise RuntimeError("backend exploded")

    report = await _run_workflow(tmp_path, _Provider(behave), _handle(tmp_path))
    assert report["status"] == "stopped"
    assert "backend exploded" in report["error"]
    assert (tmp_path / "project" / "partial.py").is_file()
    # The report reflects the live scene the failed worker left behind.
    assert report["candidate"]["name"] == "p0-failure"
    assert report["changed_files"]["added"] == ["partial.py"]
    assert report["project_state"] == "matches_candidate"


@pytest.mark.asyncio
async def test_a_resumed_delivered_run_returns_its_result_before_any_call(tmp_path):
    async def behave(scope, number):
        raise AssertionError("no worker may run again after delivery")

    async def first(scope, number):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "done"

    delivered = await _run_workflow(tmp_path, _Provider(first), _handle(tmp_path))
    provider = _Provider(behave)
    report = await _run_workflow(tmp_path, provider, _handle(tmp_path, relaunch="resume"))
    assert report == delivered
    assert provider.calls == []


@pytest.mark.asyncio
async def test_locked_project_blocks_a_second_run(tmp_path):
    async def behave(scope, number):
        raise AssertionError("a blocked run must not start workers")

    holder = tmp_path / "project"
    holder.mkdir()
    assert locks.try_acquire(holder, "other-run")
    try:
        report = await _run_workflow(tmp_path, _Provider(behave), _handle(tmp_path))
    finally:
        locks.release(holder, "other-run")
    assert report["status"] == "blocked"
    assert "other-run" in report["summary"]
