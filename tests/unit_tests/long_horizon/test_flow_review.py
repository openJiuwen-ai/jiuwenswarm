# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The full published workflow on a fake provider: public checks, P1, review, acceptance."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.runtime.background_task_controller import SwarmflowRunHandle
from openjiuwen.agent_teams.workflow.engine import seam
from openjiuwen.agent_teams.workflow.engine.loader import load_workflow_source
from openjiuwen.agent_teams.workflow.engine.seam import use_provider

from jiuwenswarm.long_horizon.flow import public_checks as public_checks_module
from jiuwenswarm.long_horizon.host.controller import LongHorizonAwareController
from jiuwenswarm.long_horizon.host.scope import active_scope
from jiuwenswarm.long_horizon.host.trust import _PUBLISHED_WORKFLOW
from tests.unit_tests.long_horizon.check_host import PRINTS_OK, check_leader, planned_feature

pytestmark = [pytest.mark.usefixtures("check_permissions"),
              pytest.mark.skipif(os.name == "nt", reason="host checks run through bash")]

_HANDOFF_WITH_QUESTION = (
    'Done.\n<pact-handoff>{"assumptions":[{"requirement_ids":["original-task-complete"],'
    '"assumption":"Should ok be printed in upper case?","basis":"the task is silent","material":true}]}'
    "</pact-handoff>\nPACT_REVIEW_READY"
)


class _Session:
    def __init__(self, provider):
        self.provider = provider

    async def send(self, prompt, *, schema=None):
        scope = active_scope()
        self.provider.session_stages.append(scope.stage)
        if scope.stage == "reviewer":
            self.provider.reviews.append(prompt)
            return self.provider.review_reply(prompt)
        return planned_feature(scope.stage)

    async def aclose(self):
        return None


class _Provider:
    def __init__(self, *, coding, review_reply, human_answer=None):
        self.coding = coding
        self.review_reply = review_reply
        self.human_answer = human_answer
        self.coding_stages = []
        self.side_stages = []
        self.session_stages = []
        self.reviews = []
        self.human_prompts = []
        self.phases = []
        self.manager_calls = []

    async def agent(self, prompt, *, label=None, phase=None, schema=None, options=None):
        scope = active_scope()
        if scope.stage == "localization":
            return None
        if scope.stage == "manager":
            self.side_stages.append("manager")
            self.manager_calls.append((str(scope.root), prompt))
            return "Check that feature.py prints ok."
        if scope.stage == "planner":
            self.side_stages.append("planner")
            return "not json"
        if scope.stage == "question-resolution":
            self.side_stages.append(scope.stage)
            return '{"resolutions":[{"id":"q1","kind":"user_decision","assumption":"Use lower case."}]}'
        self.coding_stages.append(scope.stage)
        return await self.coding(scope, prompt)

    def agent_session(self, *, label=None, phase=None, instructions=None, options=None):
        return _Session(self)

    async def human(self, prompt, *, schema=None, label=None, phase=None, options=None):
        self.human_prompts.append(prompt)
        return self.human_answer

    def phase(self, title):
        self.phases.append(title)

    def log(self, message):
        return None


def _handle(tmp_path, *, budget_minutes=30, language="en"):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    (project / "app.py").write_text("print('hi')\n", encoding="utf-8")
    build_context = SimpleNamespace(config={"long_horizon": {"human_question_timeout_seconds": 5}},
                                    project_dir=str(project), team_ws_root=str(tmp_path / "team"),
                                    session_id="sess-1", language=language)
    inputs = {"script_path": str(_PUBLISHED_WORKFLOW),
              "args": json.dumps({"task": "Add feature.py that prints ok", "time_budget_minutes": budget_minutes})}
    return SwarmflowRunHandle(task_id="t", run_id="run-1", abort_event=None, backend=None,
                              native=check_leader(build_context), inputs=inputs,
                              session_id="sess-1")


@pytest.fixture
def reviewed_checks(monkeypatch):
    """Every criterion gets one reviewed check: feature.py exists and prints ok."""

    async def criterion(run, s0, criterion, prompt, deadline):
        check = SimpleNamespace(command=PRINTS_OK, rationale="prints ok")
        return SimpleNamespace(status="ready", checks=[check], reason="ok"), ""

    monkeypatch.setattr(public_checks_module, "_criterion", criterion)


async def _run(tmp_path, provider, handle):
    controller = LongHorizonAwareController()
    controller.register(handle)
    token = use_provider(provider)
    try:
        loaded = load_workflow_source(str(_PUBLISHED_WORKFLOW))
        return await loaded.module.run(handle.inputs["args"])
    finally:
        seam._provider.reset(token)
        controller.deregister(handle.run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "cn"])
async def test_reviewed_checks_p1_and_a_complete_verdict_accept_the_candidate(tmp_path, reviewed_checks, language):
    async def coding(scope, prompt):
        if scope.stage == "p0":
            (scope.root / "feature.py").write_text("print('draft')\n", encoding="utf-8")
            return "Draft."
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented feature.py.\nPACT_REVIEW_READY"

    def review_reply(prompt):
        advice = "管理建议" if language == "cn" else "Management advice"
        assert "# PACT Work Review" in prompt and advice in prompt
        return 'Looks complete.\n<pact-gaps>\n[]\n</pact-gaps>\n{"verdict": "complete", "reason": "prints ok"}'

    provider = _Provider(coding=coding, review_reply=review_reply)
    report = await _run(tmp_path, provider, _handle(tmp_path, language=language))
    assert report["status"] == "accepted", report
    assert provider.coding_stages == ["p0", "p1"]
    assert provider.phases == ["P0", "Understand", "Plan", "Public checks", "Implement", "Review", "Deliver"]
    assert report["acceptance"]["candidate"] == "p1"
    assert report["public_checks"]["status"] == "passed"
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert "manager" in provider.side_stages
    manager_root, manager_prompt = provider.manager_calls[0]
    assert f"`{manager_root}`" in manager_prompt
    reviewer_prompt = provider.reviews[0]
    assert f"`{manager_root}`" not in reviewer_prompt


@pytest.mark.asyncio
async def test_a_reviewer_that_never_completes_stops_on_no_progress(tmp_path, reviewed_checks):
    turns = {"n": 0}

    async def coding(scope, prompt):
        turns["n"] += 1
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        (scope.root / f"note{turns['n']}.txt").write_text("x", encoding="utf-8")
        return "Another attempt.\nPACT_REVIEW_READY"

    def review_reply(prompt):
        return 'Missing docs.\n<pact-gaps>\n["document the flag"]\n</pact-gaps>\n{"verdict": "continue"}'

    provider = _Provider(coding=coding, review_reply=review_reply)
    report = await _run(tmp_path, provider, _handle(tmp_path))
    assert report["status"] == "partial"
    assert report["stop_reason"] in {"review_no_progress", "review_no_progress_same_gap"}
    assert provider.coding_stages[:2] == ["p0", "p1"] and provider.coding_stages[2].startswith("r")
    assert "planner" in provider.side_stages


@pytest.mark.asyncio
async def test_open_questions_are_asked_and_the_answer_unblocks_acceptance(tmp_path, reviewed_checks):
    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return _HANDOFF_WITH_QUESTION if scope.stage == "p1" else "Draft."

    def review_reply(prompt):
        return '<pact-gaps>\n[]\n</pact-gaps>\n{"verdict": "complete"}'

    provider = _Provider(coding=coding, review_reply=review_reply, human_answer="Lower case is fine.")
    report = await _run(tmp_path, provider, _handle(tmp_path))
    assert provider.human_prompts and "upper case" in provider.human_prompts[0]
    assert report["status"] == "accepted", report
    assert report["open_questions"] == []


_COMPLETE = '<pact-gaps>\n[]\n</pact-gaps>\n{"verdict": "complete"}'
_AUDIT_GAPS = ('<pact-coverage-audit>{"verdict":"gaps","checked":[],"gaps":[{"requirement":"usage",'
               '"expected":"a usage note","observed":"none"}]}</pact-coverage-audit>')


@pytest.mark.asyncio
async def test_forged_unattended_mode_does_not_skip_user_decisions(tmp_path, reviewed_checks):
    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return _HANDOFF_WITH_QUESTION if scope.stage == "p1" else "Draft."

    provider = _Provider(coding=coding, review_reply=lambda prompt: _COMPLETE, human_answer=None)
    handle = _handle(tmp_path)
    handle.inputs["args"] = json.dumps({**json.loads(handle.inputs["args"]), "unattended": True})
    report = await _run(tmp_path, provider, handle)
    assert provider.human_prompts and "question-resolution" in provider.side_stages
    assert report["status"] != "accepted" and report["open_questions"]
    record_path = tmp_path / "team" / "long-horizon" / handle.run_id / "records" / "run.json"
    assert json.loads(record_path.read_text(encoding="utf-8"))["user_decisions"] == []


def _audited(coding_a1):
    async def coding(scope, prompt):
        if scope.stage.startswith("a"):
            return await coding_a1(scope)
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    return coding


def _audit_reply(audit_text):
    def review_reply(prompt):
        return audit_text if "[SUITE_COVERAGE_AUDIT]" in prompt else _COMPLETE

    return review_reply


@pytest.mark.asyncio
async def test_an_audit_gap_fix_that_is_accepted_replaces_the_accepted_candidate(tmp_path, reviewed_checks):
    async def fix(scope):
        (scope.root / "USAGE.md").write_text("python3 feature.py\n", encoding="utf-8")
        return "Added the usage note.\nPACT_REVIEW_READY"

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "replacement_accepted"
    assert report["acceptance"]["candidate"] == "a1"
    assert (tmp_path / "project" / "USAGE.md").exists()
    assert report["project_state"] == "matches_candidate"


@pytest.mark.asyncio
async def test_an_audit_fix_that_breaks_the_checks_is_rolled_back(tmp_path, reviewed_checks):
    from jiuwenswarm.long_horizon.flow.report import SUMMARIES

    async def fix(scope):
        (scope.root / "feature.py").write_text("print('broken')\n", encoding="utf-8")
        (scope.root / "USAGE.md").write_text("python3 feature.py\n", encoding="utf-8")
        return "Rewrote feature.py.\nPACT_REVIEW_READY"

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "fallback_retained"
    assert report["acceptance"]["candidate"] == "p1"
    assert report["summary"] == SUMMARIES["en"]["audit_fallback"]
    assert report["worker_summary"] == "Implemented."
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert not (tmp_path / "project" / "USAGE.md").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True])
async def test_shutdown_confirmation_controls_audit_rollback(tmp_path, reviewed_checks, finished):
    from jiuwenswarm.long_horizon.host.coding import CodingBuild

    async def fix(scope):
        build = CodingBuild(scope.record.coding, scope.record.begin_build())
        build.start()
        (scope.root / "feature.py").write_text("print('broken')\n")
        if finished:
            build.finish(None)
        return None

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    if finished:
        assert report["status"] == "accepted" and report["worker_summary"] == "Implemented."
        assert (tmp_path / "project" / "feature.py").read_text() == "print('ok')\n"
    else:
        assert report["status"] == "partial" and report["stop_reason"] == "audit_restore_conflict"
        assert (tmp_path / "project" / "feature.py").read_text() == "print('broken')\n"


@pytest.mark.asyncio
async def test_an_unusable_audit_keeps_the_accepted_candidate_as_inconclusive(tmp_path, reviewed_checks):
    async def fix(scope):  # pragma: no cover - an unusable audit never asks for a fix
        raise AssertionError("no fix expected")

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(""))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_inconclusive"
    assert report["acceptance"]["candidate"] == "p1"


@pytest.mark.asyncio
async def test_an_external_edit_after_acceptance_is_reported_not_rolled_back(tmp_path, reviewed_checks):
    project = tmp_path / "project"

    def review_reply(prompt):
        if "[SUITE_COVERAGE_AUDIT]" in prompt:
            (project / "notes.txt").write_text("edited by the user\n", encoding="utf-8")
            return _AUDIT_GAPS
        return _COMPLETE

    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    provider = _Provider(coding=coding, review_reply=review_reply)
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_inconclusive"
    assert report["project_state"] == "changed_outside_run"
    assert "not the accepted candidate" in report["summary"]
    assert report["external_changes"]
    assert (project / "notes.txt").exists()


@pytest.mark.asyncio
async def test_a_user_edit_before_an_audit_fix_stops_the_audit_without_rollback(tmp_path, reviewed_checks,
                                                                                 monkeypatch):
    from jiuwenswarm.long_horizon.flow import audit_report

    project = tmp_path / "project"
    parse = audit_report.parse_audit_report

    def parse_after_a_user_edit(text):
        # The user edits the project after the audit review, before any fix starts.
        (project / "user.txt").write_text("mine\n", encoding="utf-8")
        return parse(text)

    monkeypatch.setattr(audit_report, "parse_audit_report", parse_after_a_user_edit)

    async def fix(scope):  # pragma: no cover - the audit must stop before fixing
        raise AssertionError("no fix expected")

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_external_change"
    assert report["acceptance"]["candidate"] == "p1"
    assert report["project_state"] == "changed_outside_run"
    assert (project / "user.txt").read_text(encoding="utf-8") == "mine\n"
    assert not any(stage.startswith("a") for stage in provider.coding_stages)


@pytest.mark.asyncio
async def test_an_audit_fix_error_returns_the_project_to_the_accepted_candidate(tmp_path, reviewed_checks):
    from jiuwenswarm.long_horizon.flow.report import SUMMARIES

    async def fix(scope):
        (scope.root / "feature.py").write_text("print('half')\n", encoding="utf-8")
        raise RuntimeError("worker crashed")

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_error"
    assert report["summary"] == SUMMARIES["en"]["audit_error"]
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('ok')\n"


@pytest.mark.asyncio
async def test_a_missing_verdict_is_repaired_and_the_repair_reply_is_recorded(tmp_path, reviewed_checks):
    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    def review_reply(prompt):
        if "format-repair" in prompt:
            return '{"verdict": "complete"}'
        return "Everything requested works; I ran feature.py and it prints ok."

    provider = _Provider(coding=coding, review_reply=review_reply)
    report = await _run(tmp_path, provider, _handle(tmp_path))
    assert report["status"] == "accepted", report
    review_id = report["acceptance"]["review_id"]
    records = tmp_path / "team" / "long-horizon" / "run-1" / "records" / "reviews"
    repair = records / f"{review_id}-acceptance-decision-repair.md"
    assert repair.read_text(encoding="utf-8") == '{"verdict": "complete"}'
    run_record = json.loads((records.parent / "run.json").read_text(encoding="utf-8"))
    review = next(item for item in run_record["reviews"] if item["review_id"] == review_id)
    assert review["decision_turn"] == 2


@pytest.mark.asyncio
async def test_open_questions_are_asked_after_a_loop_that_never_completes(tmp_path, reviewed_checks):
    turns = {"n": 0}

    async def coding(scope, prompt):
        turns["n"] += 1
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        (scope.root / f"note{turns['n']}.txt").write_text("x", encoding="utf-8")
        return _HANDOFF_WITH_QUESTION

    def review_reply(prompt):
        if '"open_questions": []' in prompt:
            return _COMPLETE
        return 'The user question is open.\n<pact-gaps>\n["upper case undecided"]\n</pact-gaps>\n{"verdict": "continue"}'

    provider = _Provider(coding=coding, review_reply=review_reply, human_answer="Lower case is fine.")
    report = await _run(tmp_path, provider, _handle(tmp_path))
    assert provider.human_prompts and "upper case" in provider.human_prompts[0]
    assert report["status"] == "accepted", report
    assert report["open_questions"] == []


@pytest.mark.asyncio
async def test_a_user_edit_then_an_audit_review_error_is_not_rolled_back(tmp_path, reviewed_checks):
    project = tmp_path / "project"

    def review_reply(prompt):
        if "[SUITE_COVERAGE_AUDIT]" in prompt:
            (project / "user.txt").write_text("mine\n", encoding="utf-8")
            raise RuntimeError("reviewer crashed")
        return _COMPLETE

    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
        return "Implemented.\nPACT_REVIEW_READY"

    provider = _Provider(coding=coding, review_reply=review_reply)
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "accepted", report
    assert report["audit"] == "audit_error"
    assert report["project_state"] == "changed_outside_run"
    assert "not the accepted candidate" in report["summary"]
    assert (project / "user.txt").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.asyncio
async def test_an_unsaved_audit_scene_is_kept_and_not_reported_accepted(tmp_path, reviewed_checks, monkeypatch):
    from jiuwenswarm.long_horizon.host.workspace import RunWorkspace

    save = RunWorkspace.save

    async def save_or_fail(self, name):
        if "failure" in name:
            raise OSError("disk full")
        return await save(self, name)

    monkeypatch.setattr(RunWorkspace, "save", save_or_fail)

    async def fix(scope):
        (scope.root / "feature.py").write_text("print('half')\n", encoding="utf-8")
        raise RuntimeError("worker crashed")

    provider = _Provider(coding=_audited(fix), review_reply=_audit_reply(_AUDIT_GAPS))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=120))
    assert report["status"] == "partial", report
    assert report["stop_reason"] == "audit_restore_conflict"
    assert report["project_state"] == "unknown_unsaved_changes"
    assert (tmp_path / "project" / "feature.py").read_text(encoding="utf-8") == "print('half')\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("protect", [False, True])
async def test_strict_first_checks_protect_fresh_acceptance_by_default(
    tmp_path, reviewed_checks, monkeypatch, protect,
):
    import asyncio

    from jiuwenswarm.long_horizon.flow import loop

    deadlines = []
    original = loop.run_checks

    async def measured(*args, **kwargs):
        deadlines.append(kwargs["deadline_unix"])
        await asyncio.sleep(0.04)
        return await original(*args, **kwargs)

    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n")
        return "Complete.\nPACT_REVIEW_READY"

    monkeypatch.setattr(loop, "run_checks", measured)
    monkeypatch.setattr(public_checks_module, "run_checks", measured)
    handle = _handle(tmp_path)
    if protect:
        handle.native.build_context.config["long_horizon"]["protect_acceptance_reserve"] = True
    provider = _Provider(coding=coding, review_reply=lambda _: '{"verdict":"complete"}')
    report = await _run(tmp_path, provider, handle)
    assert report["status"] == "accepted", report
    state = json.loads((tmp_path / "team/long-horizon/run-1/records/state.json").read_text())
    soft = state["windows"]["soft_deadline"]
    # The P1 prompt lists checks. The first actual batch runs on P1, then acceptance reruns it.
    assert deadlines == [soft - 600, soft]
    budget = state["outcomes"]["p1_budget"]
    assert budget["worker_deadline"] == soft - 720
    assert budget["admitted"] is True and not budget["past_target"]
    assert len(state["timings"]["acceptance"]) == 1
    assert state["timings"]["acceptance"][0] >= 0.04


def test_worker_does_not_dip_into_the_acceptance_reserve():
    from jiuwenswarm.long_horizon.flow.governance import Timings
    from jiuwenswarm.long_horizon.flow.loop import worker_timeout

    run = SimpleNamespace(ctx=SimpleNamespace(config=SimpleNamespace(protect_acceptance_reserve=True)),
                          timings=Timings(), windows=SimpleNamespace(soft_deadline=1000.0, total=1800.0,
                                                                    soft_remaining=lambda: 659.0))
    assert worker_timeout(run) is None
    run.windows.soft_remaining = lambda: 670.0
    assert worker_timeout(run) == 70.0


@pytest.mark.asyncio
async def test_delay_after_complete_review_stops_p1_before_any_worker(tmp_path, reviewed_checks, monkeypatch):
    import time

    from jiuwenswarm.long_horizon.flow import lh

    public = lh.public_checks

    async def delayed(run, s0):
        checks = await public(run, s0)
        assert checks.complete
        # Cleanup took too long to leave a full 60s worker, 120s checks and 600s acceptance.
        run.windows.soft_deadline = time.time() + 779.9
        return checks

    async def coding(scope, prompt):
        (scope.root / "feature.py").write_text("print('ok')\n")
        return "Draft."

    monkeypatch.setattr(lh, "public_checks", delayed)
    provider = _Provider(coding=coding, review_reply=lambda _: pytest.fail("no acceptance"))
    report = await _run(tmp_path, provider, _handle(tmp_path, budget_minutes=25))
    assert provider.coding_stages == ["p0"]
    assert report["status"] == "partial" and report["stop_reason"] == "p1_time_admission"
    assert report["candidate"]["name"] == "p0" and not report["acceptance"]["accepted"]
