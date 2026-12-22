# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stage-boundary resume: a paused run continues from its saved state."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.runtime.background_task_controller import SwarmflowRunHandle
from openjiuwen.agent_teams.workflow.engine import seam
from openjiuwen.agent_teams.workflow.engine.errors import WorkflowAborted
from openjiuwen.agent_teams.workflow.engine.loader import load_workflow_source
from openjiuwen.agent_teams.workflow.engine.seam import use_provider

from jiuwenswarm.long_horizon.flow import public_checks as public_checks_module
from jiuwenswarm.long_horizon.flow.governance import ProgressGuard, ReviewAdmissions
from jiuwenswarm.long_horizon.host.controller import LongHorizonAwareController
from jiuwenswarm.long_horizon.host.scope import active_scope
from jiuwenswarm.long_horizon.host.trust import _PUBLISHED_WORKFLOW
from tests.unit_tests.long_horizon.check_host import PRINTS_OK, check_leader, planned_feature

pytestmark = [pytest.mark.usefixtures("check_permissions"),
              pytest.mark.skipif(os.name == "nt", reason="host checks run through bash")]

_CONTINUE = 'Not yet.\n<pact-gaps>\n["document the flag"]\n</pact-gaps>\n{"verdict": "continue"}'
_COMPLETE = '<pact-gaps>\n[]\n</pact-gaps>\n{"verdict": "complete"}'
_AUDIT_GAPS = ('<pact-coverage-audit>{"verdict":"gaps","checked":[],"gaps":[{"requirement":"usage",'
               '"expected":"a usage note","observed":"none"}]}</pact-coverage-audit>')


class _Session:
    def __init__(self, provider):
        self.provider = provider

    async def send(self, prompt, *, schema=None):
        scope = active_scope()
        if scope.stage == "reviewer":
            self.provider.reviews.append(prompt)
            return self.provider.review_reply(prompt)
        return planned_feature(scope.stage)

    async def aclose(self):
        return None


class _Provider:
    def __init__(self, *, coding, review_reply=lambda prompt: _COMPLETE, on_side_call=None):
        self.coding = coding
        self.review_reply = review_reply
        self.on_side_call = on_side_call
        self.coding_stages = []
        self.labels = []
        self.reviews = []

    async def agent(self, prompt, *, label=None, phase=None, schema=None, options=None):
        scope = active_scope()
        self.labels.append(label)
        if scope.stage in ("localization", "manager", "planner"):
            if self.on_side_call is not None:
                self.on_side_call(scope.stage)
            return {"manager": "Check that feature.py prints ok."}.get(scope.stage)
        self.coding_stages.append(scope.stage)
        return await self.coding(scope, prompt)

    def agent_session(self, *, label=None, phase=None, instructions=None, options=None):
        self.labels.append(label)
        return _Session(self)

    async def human(self, prompt, *, schema=None, label=None, phase=None, options=None):
        return None

    def phase(self, title):
        return None

    def log(self, message):
        return None


def _handle(tmp_path, *, relaunch=None, budget_minutes=30):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    if not (project / "app.py").exists():
        (project / "app.py").write_text("print('hi')\n", encoding="utf-8")
    build_context = SimpleNamespace(config={"long_horizon": {"human_question_timeout_seconds": 5}},
                                    project_dir=str(project), team_ws_root=str(tmp_path / "team"),
                                    session_id="sess-1", language="en")
    inputs = {"script_path": str(_PUBLISHED_WORKFLOW),
              "args": json.dumps({"task": "Add feature.py that prints ok", "time_budget_minutes": budget_minutes})}
    if relaunch:
        inputs["_relaunch_kind"] = relaunch
    return SwarmflowRunHandle(task_id="t", run_id="run-1", abort_event=None, backend=None,
                              native=check_leader(build_context), inputs=inputs,
                              session_id="sess-1")


async def _run(provider, handle, *, args=None):
    controller = LongHorizonAwareController()
    controller.register(handle)
    token = use_provider(provider)
    try:
        loaded = load_workflow_source(str(_PUBLISHED_WORKFLOW))
        return await loaded.module.run(handle.inputs["args"] if args is None else args)
    finally:
        seam._provider.reset(token)
        controller.deregister(handle.run_id)


async def _paused(provider, handle):
    with pytest.raises(WorkflowAborted):
        await _run(provider, handle)


def _records(tmp_path):
    return tmp_path / "team" / "long-horizon" / "run-1" / "records"


@pytest.fixture
def reviewed_checks(monkeypatch):
    async def criterion(run, s0, criterion, prompt, deadline):
        check = SimpleNamespace(command=PRINTS_OK, rationale="prints ok")
        return SimpleNamespace(status="ready", checks=[check], reason="ok"), ""

    monkeypatch.setattr(public_checks_module, "_criterion", criterion)


def _writes(text):
    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text(text, encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    return coding


@pytest.mark.asyncio
async def test_a_pause_during_understand_resumes_without_repeating_p0(tmp_path, reviewed_checks):
    def pause_on_localization(stage):
        if stage == "localization":
            raise WorkflowAborted()

    await _paused(_Provider(coding=_writes("print('ok')\n"), on_side_call=pause_on_localization), _handle(tmp_path))
    resumed = _Provider(coding=_writes("print('ok')\n"))
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "accepted", report
    assert resumed.coding_stages == ["p1"]
    assert report["resumed"] == 1
    assert {"name": "understand", "status": "interrupted", "candidate": None} in report["stages"]
    assert all("[resume 1]" in label for label in resumed.labels)


@pytest.mark.asyncio
async def test_an_interrupted_p1_keeps_its_partial_changes_and_the_review_goes_on(tmp_path, reviewed_checks):
    async def pause_in_p1(scope, prompt):
        if scope.stage == "p1":
            (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
            raise WorkflowAborted()
        (scope.root / "feature.py").write_text("print('draft')\n", encoding="utf-8")
        return "Draft."

    await _paused(_Provider(coding=pause_in_p1), _handle(tmp_path))
    resumed = _Provider(coding=_writes("print('ok')\n"))
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "accepted", report
    assert resumed.coding_stages == ["r1"]
    assert {"name": "p1", "status": "interrupted", "candidate": "p1"} in report["stages"]
    assert report["acceptance"]["candidate"] == "r1"


@pytest.mark.asyncio
async def test_a_pause_inside_the_review_loop_continues_the_rework_numbering(tmp_path, reviewed_checks):
    async def pause_in_r2(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        if scope.stage == "r2":
            (scope.root / "notes.md").write_text("half\n", encoding="utf-8")
            raise WorkflowAborted()
        (scope.root / f"{scope.stage}.txt").write_text("x", encoding="utf-8")
        return "Another pass.\nPACT_REVIEW_READY"

    await _paused(_Provider(coding=pause_in_r2, review_reply=lambda prompt: _CONTINUE), _handle(tmp_path))
    resumed = _Provider(coding=_writes("print('ok')\n"))
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "accepted", report
    assert resumed.coding_stages == ["r3"]
    assert {"name": "r2", "status": "interrupted", "candidate": "r2"} in report["stages"]
    assert (tmp_path / "project" / "notes.md").read_text(encoding="utf-8") == "half\n"


@pytest.mark.asyncio
async def test_an_interrupted_audit_fix_is_rolled_back_and_the_accepted_candidate_delivered(tmp_path,
                                                                                            reviewed_checks):
    async def pause_in_fix(scope, prompt):
        if scope.stage.startswith("a"):
            (scope.root / "feature.py").write_text("print('broken')\n", encoding="utf-8")
            raise WorkflowAborted()
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    def review_reply(prompt):
        return _AUDIT_GAPS if "[SUITE_COVERAGE_AUDIT]" in prompt else _COMPLETE

    await _paused(_Provider(coding=pause_in_fix, review_reply=review_reply), _handle(tmp_path, budget_minutes=120))
    resumed = _Provider(coding=_writes("print('never')\n"))
    report = await _run(resumed, _handle(tmp_path, relaunch="resume", budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_interrupted"
    assert report["acceptance"]["candidate"] == "p1"
    assert resumed.coding_stages == [] and resumed.reviews == []
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('ok')\n"


@pytest.mark.asyncio
async def test_pause_never_extends_the_original_deadline(tmp_path, reviewed_checks):
    def pause_on_localization(stage):
        if stage == "localization":
            raise WorkflowAborted()

    await _paused(_Provider(coding=_writes("print('ok')\n"), on_side_call=pause_on_localization), _handle(tmp_path))
    records = _records(tmp_path)
    state = json.loads((records / "state.json").read_text(encoding="utf-8"))
    soft_before = state["windows"]["soft_deadline"]
    # Pretend the run was paused for ten minutes.
    state["saved_at"] -= 600
    (records / "state.json").write_text(json.dumps(state), encoding="utf-8")
    lifecycle = json.loads((records / "lifecycle.json").read_text(encoding="utf-8"))
    lifecycle[-1]["unbound_at"] -= 600
    (records / "lifecycle.json").write_text(json.dumps(lifecycle), encoding="utf-8")
    report = await _run(_Provider(coding=_writes("print('ok')\n")), _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "accepted", report
    assert report["paused_seconds"] >= 600
    resumed = json.loads((records / "state.json").read_text(encoding="utf-8"))
    assert resumed["windows"]["soft_deadline"] == soft_before
    assert resumed["windows"]["hard_deadline"] == state["windows"]["hard_deadline"]
    assert resumed["deadline_unix"] == state["deadline_unix"]


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["resume", "relaunch"])
async def test_relaunch_without_a_host_checkpoint_never_starts_a_worker(tmp_path, marker):
    async def never(*args):
        raise AssertionError("missing checkpoint must not start a worker")

    provider = _Provider(coding=never)
    report = await _run(provider, _handle(tmp_path, relaunch=marker))
    assert report["status"] == "resume_unsupported", report
    assert not provider.coding_stages
    assert not (tmp_path / "project" / "feature.py").exists()


@pytest.mark.asyncio
async def test_an_unreadable_state_returns_resume_unsupported_and_leaves_the_project(tmp_path, reviewed_checks):
    async def pause_in_p1(scope, prompt):
        (scope.root / "feature.py").write_text(f"print('{scope.stage}')\n", encoding="utf-8")
        if scope.stage == "p1":
            raise WorkflowAborted()
        return "Draft."

    await _paused(_Provider(coding=pause_in_p1), _handle(tmp_path))
    (_records(tmp_path) / "state.json").write_text("{", encoding="utf-8")

    async def never(scope, prompt):
        raise AssertionError("no worker may run")

    report = await _run(_Provider(coding=never), _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "resume_unsupported"
    assert "cannot be read" in report["resume_error"]
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('p1')\n"


@pytest.mark.asyncio
async def test_a_changed_s0_view_refuses_to_resume(tmp_path, reviewed_checks):
    async def pause_in_p1(scope, prompt):
        if scope.stage == "p1":
            raise WorkflowAborted()
        return "Draft."

    await _paused(_Provider(coding=pause_in_p1), _handle(tmp_path))
    state = json.loads((_records(tmp_path) / "state.json").read_text(encoding="utf-8"))
    s0_root = tmp_path / "team" / "long-horizon" / "run-1" / state["workspace"]["s0"]["snapshot"]
    manifest = json.loads((s0_root / "manifest.json").read_text(encoding="utf-8"))
    view = Path(manifest["roots"][0]["view_root"])
    target = view / "app.py"
    view.chmod(0o755)
    target.chmod(0o644)
    target.write_text("print('tampered')\n", encoding="utf-8")
    report = await _run(_Provider(coding=_writes("x")), _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "resume_unsupported"
    assert "S0 view changed" in report["resume_error"]


def test_review_governance_survives_the_state_round_trip():
    admissions = ReviewAdmissions()
    admissions.admit("feedback", "k1")
    admissions.admit("acceptance", "k2")
    admissions.progressed()
    restored = ReviewAdmissions.from_dict(json.loads(json.dumps(admissions.to_dict())))
    assert restored == admissions
    guard = ProgressGuard()
    guard.observe(purpose="feedback", gaps=["gap:a", "gap:b"], failures=1, tree="t1")
    assert ProgressGuard.from_dict(json.loads(json.dumps(guard.to_dict()))) == guard


@pytest.mark.asyncio
async def test_a_resume_waits_until_the_interrupted_epoch_is_unbound(tmp_path, monkeypatch):
    import asyncio

    from jiuwenswarm.long_horizon.flow import lh
    from jiuwenswarm.long_horizon.host import locks
    from jiuwenswarm.long_horizon.host.context import current_run

    monkeypatch.setattr(lh, "_PREVIOUS_EPOCH_POLL_SECONDS", 0.01)
    controller = LongHorizonAwareController()
    first_bound, release = asyncio.Event(), asyncio.Event()
    handles = {}

    async def first_epoch():
        controller.register(_handle(tmp_path))
        first_bound.set()
        await release.wait()
        controller.deregister("run-1")

    async def second_epoch():
        await first_bound.wait()
        handles["second"] = _handle(tmp_path, relaunch="resume")
        controller.register(handles["second"])
        context = current_run()
        assert context.waiting_for_previous and not context.lock_held
        waiter = asyncio.create_task(lh._wait_for_previous(SimpleNamespace(ctx=context)))
        await asyncio.sleep(0.05)
        assert not waiter.done()
        release.set()
        await asyncio.wait_for(waiter, 2)
        assert context.lock_held and context.unavailable_reason is None
        assert locks.holder(tmp_path / "project") == "run-1"
        # The first epoch's deregister kept the resumed run's control handle.
        assert controller._active.get("run-1") is handles["second"]
        controller.deregister("run-1")

    await asyncio.gather(first_epoch(), second_epoch())
    assert locks.holder(tmp_path / "project") is None
    assert controller.bound_context("run-1") is None
    assert "run-1" not in controller._active


@pytest.mark.asyncio
async def test_a_p1_interrupted_before_any_change_runs_again(tmp_path, reviewed_checks):
    async def pause_in_p1(scope, prompt):
        if scope.stage == "p1":
            raise WorkflowAborted()
        (scope.root / "feature.py").write_text("print('draft')\n", encoding="utf-8")
        return "Draft."

    await _paused(_Provider(coding=pause_in_p1), _handle(tmp_path))
    resumed = _Provider(coding=_writes("print('ok')\n"))
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "accepted", report
    assert resumed.coding_stages == ["p1"]
    assert report["acceptance"]["candidate"] == "p1"


@pytest.mark.asyncio
async def test_a_cold_start_relaunch_uses_the_args_the_engine_recovered(tmp_path, reviewed_checks):
    def pause_on_localization(stage):
        if stage == "localization":
            raise WorkflowAborted()

    first = _handle(tmp_path)
    original_args = first.inputs["args"]
    await _paused(_Provider(coding=_writes("print('ok')\n"), on_side_call=pause_on_localization), first)
    relaunch = _handle(tmp_path, relaunch="relaunch")
    del relaunch.inputs["args"]  # resume_id + script_path only; the engine reads args from its journal
    resumed = _Provider(coding=_writes("print('ok')\n"))
    report = await _run(resumed, relaunch, args=original_args)
    assert report["status"] == "accepted", report
    assert resumed.coding_stages == ["p1"]


@pytest.mark.asyncio
async def test_a_saved_state_with_bad_field_types_returns_resume_unsupported(tmp_path, reviewed_checks):
    async def pause_in_p1(scope, prompt):
        (scope.root / "feature.py").write_text(f"print('{scope.stage}')\n", encoding="utf-8")
        if scope.stage == "p1":
            raise WorkflowAborted()
        return "Draft."

    await _paused(_Provider(coding=pause_in_p1), _handle(tmp_path))
    path = _records(tmp_path) / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["epoch"] = "bad"
    path.write_text(json.dumps(state), encoding="utf-8")

    async def never(scope, prompt):
        raise AssertionError("no worker may run")

    report = await _run(_Provider(coding=never), _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "resume_unsupported"
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('p1')\n"


@pytest.mark.asyncio
async def test_an_unknown_scene_blocks_the_interrupted_audit_from_reporting_accepted(tmp_path, reviewed_checks):
    def review_reply(prompt):
        if "[SUITE_COVERAGE_AUDIT]" in prompt:
            raise WorkflowAborted()
        return _COMPLETE

    await _paused(_Provider(coding=_writes("print('ok')\n"), review_reply=review_reply),
                  _handle(tmp_path, budget_minutes=120))
    path = _records(tmp_path) / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["scene_unsaved"] = True  # an earlier failure scene could not be saved
    path.write_text(json.dumps(state), encoding="utf-8")
    report = await _run(_Provider(coding=_writes("x")), _handle(tmp_path, relaunch="resume", budget_minutes=120))
    assert report["status"] == "partial", report
    assert report["stop_reason"] == "audit_restore_conflict"
    assert report["project_state"] == "unknown_unsaved_changes"


def test_waiting_for_the_previous_epoch_is_not_charged(tmp_path, monkeypatch):
    from jiuwenswarm.long_horizon.flow import resume

    records = tmp_path / "records"
    records.mkdir()
    # The resume registered at t=101; the old epoch only unbound at t=161; loading starts at t=162.
    (records / "lifecycle.json").write_text(json.dumps([{"epoch": 1, "bound_at": 0, "unbound_at": 161.0}]),
                                            encoding="utf-8")
    monkeypatch.setattr(resume.time, "time", lambda: 162.0)
    run = SimpleNamespace(ctx=SimpleNamespace(artifacts_root=tmp_path, bound_at=101.0))
    assert resume._paused_seconds(run, {"saved_at": 100.0}) == 61.0


def _truncated(scope, *, finish="length", pending=False):
    """Send the same structured terminal signal as the model exception rail."""
    from jiuwenswarm.long_horizon.host.coding import CodingBuild

    build = CodingBuild(scope.record.coding, scope.record.begin_build())
    build.start()
    build.row["requests"].append({"started_unix": 1.0})
    response = SimpleNamespace(finish_reason=finish, usage_metadata={"output_tokens": 65536})
    build.after_request(SimpleNamespace(inputs=SimpleNamespace(response=response)), failed=True)
    if pending:
        build.start_tool("unknown", str(scope.root))
    build.finish(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["retry", "changed", "twice", "cn"])
async def test_truncated_draft_switches_only_the_next_coding_call_to_small_steps(tmp_path, reviewed_checks, mode):
    prompts = {}

    async def coding(scope, prompt):
        prompts[scope.stage] = prompt
        if scope.stage == "p0":
            if mode == "changed":
                (scope.root / "feature.py").write_text("print('partial')\n")
            _truncated(scope, finish="max_tokens")
            return None
        if scope.stage == "p0-retry" and mode == "twice":
            _truncated(scope)
            return None
        if mode == "changed":
            assert (scope.root / "feature.py").read_text() == "print('partial')\n"
        return await _writes("print('ok')\n")(scope, prompt)

    provider = _Provider(coding=coding)
    handle = _handle(tmp_path)
    if mode == "cn":
        handle.native.build_context.language = "cn"
    report = await _run(provider, handle)
    assert report["status"] == "accepted", report
    assert provider.coding_stages == (["p0", "p1"] if mode == "changed" else ["p0", "p0-retry", "p1"])
    target = "p1" if mode == "changed" else "p0-retry"
    assert "[OUTPUT_LIMIT_RECOVERY]" not in prompts["p0"]
    assert prompts[target].count("[OUTPUT_LIMIT_RECOVERY]") == 1
    assert ("小改动" if mode == "cn" else "small change") in prompts[target]
    assert ("[OUTPUT_LIMIT_RECOVERY]" in prompts["p1"]) == (mode in ("changed", "twice"))
    assert all("[OUTPUT_LIMIT_RECOVERY]" not in prompt for prompt in provider.reviews)
    records = _records(tmp_path) / "coding-calls"
    assert json.loads((records / f"{target}-1.json").read_text())["recovery_from"] == "p0-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["pending", "time", "tokens", "unknown", "earlier_length"])
async def test_l1_recheck_requires_a_stopped_truncated_worker_and_existing_budget(tmp_path, monkeypatch, mode):
    from jiuwenswarm.long_horizon.flow import lh
    from jiuwenswarm.long_horizon.flow.public_checks import PublicChecks
    from jiuwenswarm.long_horizon.flow.run import TimeWindows

    async def incomplete(*args):
        return PublicChecks(False, [])

    async def coding(scope, prompt):
        _truncated(scope, pending=mode == "pending", finish="stop" if mode == "unknown" else "length")
        if mode == "time":
            monkeypatch.setattr(TimeWindows, "soft_remaining", lambda self: 59)
        if mode == "earlier_length":
            scope.record.attempts[-1]["requests"].append({"failed": True, "finish_reason": None})
        return None

    monkeypatch.setattr(lh, "_public_checks", incomplete)
    provider = _Provider(coding=coding)
    if mode == "tokens":
        provider.budget = SimpleNamespace(remaining=lambda: 0)
    report = await _run(provider, _handle(tmp_path))
    assert report["status"] == "partial"
    assert provider.coding_stages == ["p0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["same", "changed", "s0", "limit", "pause"])
async def test_l1_repair_verifies_a_partial_tree_before_rework_and_never_accepts_empty_output(
    tmp_path, reviewed_checks, mode,
):
    prompts = {}

    async def coding(scope, prompt):
        prompts[scope.stage] = prompt
        if scope.stage == "p0":
            if mode == "s0":
                return "No changes."
            return await _writes("print('ok')\n")(scope, prompt)
        if scope.stage == "p1":
            if mode == "changed":
                (scope.root / "partial.txt").write_text("retained")
            _truncated(scope)
            return None
        if scope.stage == "r1" and mode == "limit":
            _truncated(scope)
            return None
        if scope.stage == "r1" and mode == "pause":
            (scope.root / "rework.txt").write_text("retained")
            return "Intermediate progress.\nPACT_MILESTONE_READY"
        return await _writes("print('ok')\n")(scope, prompt)

    def review_reply(prompt):
        if mode == "pause" and "r1" in prompts:
            raise WorkflowAborted()
        return _COMPLETE

    provider = _Provider(coding=coding, review_reply=review_reply)
    if mode == "pause":
        await _paused(provider, _handle(tmp_path))
        provider = _Provider(coding=coding)
        report = await _run(provider, _handle(tmp_path, relaunch="resume"))
        assert (tmp_path / "project/rework.txt").read_text() == "retained"
        assert "[OUTPUT_LIMIT_RECOVERY]" not in prompts["r2"]
    else:
        report = await _run(provider, _handle(tmp_path))
    records = _records(tmp_path)
    state = json.loads((records / "state.json").read_text())
    assert state["verifications"][0]["candidate"] == "p1"
    assert "[OUTPUT_LIMIT_RECOVERY]" not in prompts["p1"]
    assert prompts["r1"].count("[OUTPUT_LIMIT_RECOVERY]") == 1
    assert json.loads((records / "coding-calls/r1-1.json").read_text())["recovery_from"] == "p1-1"
    if mode == "limit":
        assert report["stop_reason"] == "worker_failed_unchanged_limit" and report["status"] == "partial"
        assert provider.coding_stages == ["p0", "p1", "r1"]
        assert state["worker_output_missing"] and not state["handoff_commit"]
    else:
        assert report["status"] == "accepted", report
        assert report["candidate"]["name"] == ("r2" if mode == "pause" else "r1")
    if mode == "changed":
        assert (tmp_path / "project/partial.txt").read_text() == "retained"


def _failed_builds(scope, *, unfinished=False):
    from jiuwenswarm.long_horizon.host.coding import CodingBuild

    for reason in ("length", "completion_timeout", "length"):
        build = CodingBuild(scope.record.coding, scope.record.begin_build())
        build.start()
        build.row["failure_reason"] = reason
        if not unfinished:
            build.finish(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["changed", "unchanged", "timeout", "unfinished", "drift", "pause"])
async def test_default_failed_p1_keeps_the_sealed_draft_if_safe(tmp_path, reviewed_checks, monkeypatch, mode):
    from jiuwenswarm.long_horizon.host.workspace import RunWorkspace

    project = tmp_path / "project"
    draft = "print('draft')\n"

    async def coding(scope, prompt):
        if scope.stage == "p0":
            return await _writes(draft)(scope, prompt)
        assert scope.stage == "p1"
        assert json.dumps(PRINTS_OK) in prompt and "Host check observation" not in prompt
        if mode != "unchanged":
            (scope.root / "feature.py").write_text("partial\n")
        _failed_builds(scope, unfinished=mode == "unfinished")
        if mode == "timeout":
            raise TimeoutError
        return None

    original = RunWorkspace.restore

    async def restore(workspace, target):
        if mode == "drift":
            (project / "user.txt").write_text("keep")
        if mode == "pause":
            raise WorkflowAborted()
        return await original(workspace, target)

    monkeypatch.setattr(RunWorkspace, "restore", restore)
    provider = _Provider(coding=coding)
    if mode == "pause":
        await _paused(provider, _handle(tmp_path))
        assert json.loads((_records(tmp_path) / "state.json").read_text())["pending_restore"] == "p0"
        monkeypatch.setattr(RunWorkspace, "restore", original)
        handle = _handle(tmp_path, relaunch="resume")
        handle.native.build_context.config["long_horizon"]["recover_failed_p1"] = True
        report = await _run(provider, handle)
    else:
        report = await _run(provider, _handle(tmp_path))
    assert provider.coding_stages == ["p0", "p1"] and not provider.reviews
    assert report["status"] == "partial" and not report["acceptance"]["accepted"]
    assert report["public_checks"]["status"] == "not_run"
    state = json.loads((_records(tmp_path) / "state.json").read_text())
    assert state["verifications"] == []
    assert [row["name"] for row in state["workspace"]["candidates"]] == ["p0", "p1"]
    if mode in ("unfinished", "drift"):
        assert (project / "feature.py").read_text() == "partial\n"
        assert report["candidate"]["name"] == "p1"
        if mode == "drift":
            assert (project / "user.txt").read_text() == "keep"
            assert report["stop_reason"] == "worker_scene_drift"
            assert report["project_state"] == "changed_outside_run"
        else:
            assert report["stop_reason"] == "worker_stop_unconfirmed"
            assert report["project_state"] == "unknown_unsaved_changes"
        return
    status = "timeout" if mode == "timeout" else "failed"
    assert report["stop_reason"] == f"repair_{status}_retained_p0"
    assert (project / "feature.py").read_text() == draft
    assert report["candidate"]["name"] == "p0" and "Implemented." in report["worker_summary"]
    assert state["handoff_commit"] == state["workspace"]["candidates"][0]["commit"]
    assert not state["pending_restore"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["recover", "limit", "changed", "skip", "unfinished", "unstarted", "budget"])
async def test_missing_coding_output_is_never_an_acceptance_handoff(tmp_path, reviewed_checks, mode):
    async def coding(scope, prompt):
        if scope.stage == "p0":
            return await _writes("print('ok')\n")(scope, prompt)
        if scope.stage == "p1" and mode == "skip":
            return "Not ready yet."
        if scope.stage == "p1" or (scope.stage == "r1" and mode in ("skip", "limit", "changed")):
            if scope.stage == "r1" and mode == "changed":
                (scope.root / "edit.txt").write_text("keep me")
            if mode != "unstarted":
                _failed_builds(scope, unfinished=mode == "unfinished")
            return None
        assert "worker_output_missing" in prompt
        return "New handoff.\nPACT_REVIEW_READY"

    provider = _Provider(coding=coding)
    if mode == "budget":
        provider.budget = SimpleNamespace(remaining=lambda: 0)
    handle = _handle(tmp_path)
    handle.native.build_context.config["long_horizon"]["recover_failed_p1"] = True
    report = await _run(provider, handle)
    records = _records(tmp_path)
    state = json.loads((records / "state.json").read_text())
    if mode in ("unstarted", "unfinished", "budget"):
        assert report["status"] == "partial"
        assert report["stop_reason"] == ("token_budget_exhausted" if mode == "budget" else "worker_stop_unconfirmed")
        assert provider.coding_stages == ["p0", "p1"]
        assert not provider.reviews
        return
    if mode != "skip":
        assert state["outcomes"]["p1"]["status"] == "failed"
        failure = json.loads((records / "p1-failure.json").read_text())
        assert failure["builds"] == 3 and failure["reason"] == "length"
        assert "No usable worker handoff" in provider.reviews[0]
    if mode == "limit":
        assert report["status"] == "partial"
        assert report["stop_reason"] == "worker_failed_unchanged_limit"
        assert provider.coding_stages == ["p0", "p1", "r1"]
        assert len(provider.reviews) == 1
        assert state["worker_output_missing"] and not state["handoff_commit"]
        assert state["unchanged_worker_failures"] == 2
        assert [row["candidate"] for row in state["verifications"]] == ["p1", "r1"]
        return
    assert report["status"] == "accepted", report
    assert report["acceptance"]["candidate"] == ("r1" if mode == "recover" else "r2")
    assert report["acceptance"]["commit"] == state["handoff_commit"]
    assert not state["worker_output_missing"] and state["unchanged_worker_failures"] == 0
    assert len(provider.reviews) == (3 if mode == "changed" else 2)
    if mode == "changed":
        assert (tmp_path / "project" / "edit.txt").read_text() == "keep me"


@pytest.mark.asyncio
async def test_resume_does_not_forgive_an_unchanged_failure_or_a_stale_ready_marker(tmp_path, reviewed_checks):
    async def coding(scope, prompt):
        if scope.stage == "p0":
            return await _writes("print('ok')\n")(scope, prompt)
        _failed_builds(scope)
        return "   "

    def pause(prompt):
        raise WorkflowAborted()

    handle = _handle(tmp_path)
    handle.native.build_context.config["long_horizon"]["recover_failed_p1"] = True
    await _paused(_Provider(coding=coding, review_reply=pause), handle)
    state_file = _records(tmp_path) / "state.json"
    state = json.loads(state_file.read_text())
    assert state["worker_output_missing"] and state["unchanged_worker_failures"] == 1
    assert not state["ready"] and not state["handoff_commit"]
    # No legacy verification or verification from another history is reusable.
    assert state["verifications"][-1]["candidate"] == "p1"
    state["verifications"][-1].pop("runtime_contract")
    state_file.write_text(json.dumps(state))
    resumed = _Provider(coding=coding)
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "partial" and report["stop_reason"] == "worker_failed_unchanged_limit"
    assert resumed.coding_stages == ["r1"]
    final = json.loads(state_file.read_text())
    assert [v["candidate"] for v in final["verifications"]] == ["p1", "p1", "r1"]
    p1, r1 = final["verifications"][-2:]
    assert p1["candidate_commit"] != r1["candidate_commit"]
    assert p1["candidate_tree"] == r1["candidate_tree"]
