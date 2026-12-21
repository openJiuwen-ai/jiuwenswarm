# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the published partial route with real checkouts, shells and guarded restores."""

from __future__ import annotations

import json
import os
import shlex
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.workflow.engine.errors import WorkflowAborted

from jiuwenswarm.long_horizon.flow import lh, partial_feedback, public_checks
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.checks import CheckSpec
from jiuwenswarm.long_horizon.host.context import LongHorizonConfig
from tests.unit_tests.long_horizon.test_resume import _Provider, _handle, _paused, _records, _run

pytestmark = [pytest.mark.usefixtures("check_permissions"),
              pytest.mark.skipif(os.name == "nt", reason="checks use bash")]


def _check(letter):
    source = (
        "from pathlib import Path\n"
        f"assert '{letter}' in Path('feature.py').read_text(), 'missing {letter}'\n"
    )
    return SimpleNamespace(command="python3 -c " + shlex.quote(source), rationale="Check " + letter)


@pytest.fixture
def partial(monkeypatch):
    async def plan(run, s0, understanding):
        run.contract = {"goal": run.task, "acceptance_criteria": [
            {"id": "letters", "text": "The output requires o and k."},
            {"id": "time-limit", "text": "Finish in 30 minutes."},
        ]}

    async def criterion(run, s0, criterion, prompt, deadline):
        if criterion.id == "time-limit":
            return None, "PublicEvidenceUnavailable"
        return SimpleNamespace(checks=[_check("o"), _check("k")]), ""

    monkeypatch.setattr(lh, "_plan", plan)
    monkeypatch.setattr(public_checks, "_criterion", criterion)


def _worker(drafts, *, route="author_defect", after=None):
    async def coding(scope, prompt):
        if scope.stage == "public-failure-routing":
            data = json.loads(prompt.splitlines()[-1])
            answers = []
            for row in data["checks"]:
                cause = row["observed"].get("first_cause") or row["observed"].get("final_summary")
                answers.append({"check": row["check"], "route": route, "requirement": data["original_task"],
                                "observation": cause, "suggestion": "Use ok", "rationale": "Missing output"})
            return "<pact-public-failure-routing>" + json.dumps(answers) + "</pact-public-failure-routing>"
        if scope.stage.startswith("public-coverage"):
            return None
        assert scope.stage != "p1"
        text = drafts[scope.stage]
        (scope.root / "feature.py").write_text(text, encoding="utf-8")
        if after:
            after(scope)
        return "Summary " + text

    return _Provider(coding=coding)


def _record(tmp_path):
    return json.loads((_records(tmp_path) / "partial-review-feedback.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_feedback_fixes_the_draft_without_reopening_p1(tmp_path, partial, language):
    handle = _handle(tmp_path)
    handle.native.build_context.language = language
    provider = _worker({"p0": "o", "p0-feedback-1": "ok"})
    report = await _run(provider, handle)
    marker = _record(tmp_path)
    assert report["status"] == "partial" and report["stop_reason"] == "public_review_incomplete"
    assert not report["acceptance"]["accepted"] and "p1" not in provider.coding_stages
    assert marker["stop_reason"] == "all_reviewed_checks_passed", marker
    assert marker["rounds"][0]["fixed"] == ["suite-ac1-check2"]
    assert marker["selected"] == "p0-feedback-1" == report["candidate"]["name"]
    assert report["public_checks"]["status"] == "passed" and report["worker_summary"] == "Summary ok"
    assert (tmp_path / "project/feature.py").read_text() == "ok"
    state = json.loads((_records(tmp_path) / "state.json").read_text())
    assert state["public_review"]["complete"] is False
    assert [v["candidate"] for v in state["verifications"]] == ["p0", "p0", "s0", "p0-feedback-1", "p0-feedback-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("draft,reason", [("o", "unchanged_draft"), ("other", "not_repaired"), ("x", "regressed")])
async def test_feedback_reverts_unproved_change_and_handoff(tmp_path, partial, draft, reason):
    report = await _run(_worker({"p0": "o", "p0-feedback-1": draft}), _handle(tmp_path))
    assert _record(tmp_path)["stop_reason"] == reason
    assert report["candidate"]["name"] == report["public_checks"]["candidate"] == "p0"
    assert report["worker_summary"] == "Summary o"
    assert (tmp_path / "project/feature.py").read_text() == "o"


@pytest.mark.asyncio
async def test_feedback_follow_up_repairs_a_regression_against_kept_draft(tmp_path, partial):
    provider = _worker({"p0": "o", "p0-feedback-1": "k", "p0-feedback-2": "ok"})
    report = await _run(provider, _handle(tmp_path))
    marker = _record(tmp_path)
    assert [r["reason"] for r in marker["rounds"]] == ["regressed", "repaired"]
    assert report["candidate"]["name"] == "p0-feedback-2"
    assert report["status"] == "partial" and (tmp_path / "project/feature.py").read_text() == "ok"


@pytest.mark.asyncio
async def test_feedback_accepts_successive_improvements(tmp_path, partial):
    provider = _worker({"p0": "x", "p0-feedback-1": "o", "p0-feedback-2": "ok"})
    report = await _run(provider, _handle(tmp_path))
    assert [r["reason"] for r in _record(tmp_path)["rounds"]] == ["repaired", "repaired"]
    assert report["candidate"]["name"] == "p0-feedback-2"


@pytest.mark.asyncio
async def test_method_problem_is_not_a_repair_request(tmp_path, partial):
    provider = _worker({"p0": "o"}, route="check_beyond_requirement")
    report = await _run(provider, _handle(tmp_path))
    assert _record(tmp_path)["stop_reason"] == "verification_blocked"
    assert report["partial_review_feedback"]["rounds"] == 0
    assert report["candidate"]["name"] == "p0"


@pytest.mark.asyncio
async def test_no_author_admission_when_disabled(tmp_path, partial):
    handle = _handle(tmp_path)
    handle.native.build_context.config["long_horizon"]["partial_review_feedback"] = False
    assert LongHorizonConfig().partial_review_feedback
    result = await _run(_worker({"p0": "x"}), handle)
    assert result["status"] == "partial" and "partial_review_feedback" not in result
    assert result["public_checks"]["status"] == "failed"
    assert not (_records(tmp_path) / "partial-review-feedback.json").exists()


@pytest.mark.asyncio
async def test_failed_worker_does_not_qualify_for_feedback(tmp_path, partial):
    async def fail(scope, prompt):
        (scope.root / "feature.py").write_text("o")
        return None

    result = await _run(_Provider(coding=fail), _handle(tmp_path))
    assert "partial_review_feedback" not in result
    assert result["status"] == "partial"


@pytest.mark.asyncio
async def test_interrupted_author_never_repeats_the_side_effect(tmp_path, partial):
    def interrupt(scope):
        if scope.stage.startswith("p0-feedback"):
            raise WorkflowAborted()

    await _paused(_worker({"p0": "o", "p0-feedback-1": "ok"}, after=interrupt), _handle(tmp_path))
    resumed = _worker({})
    report = await _run(resumed, _handle(tmp_path, relaunch="resume"))
    assert not resumed.coding_stages
    assert report["partial_review_feedback"]["stop_reason"] == "author_interrupted"
    assert report["candidate"]["name"] == "p0"
    assert (tmp_path / "project/feature.py").read_text() == "o"


@pytest.mark.asyncio
async def test_saved_feedback_is_only_judged_after_resume(tmp_path, partial, monkeypatch):
    real_measure = partial_feedback._measure

    async def interrupt(run, candidate, *, confirm, first=None):
        if confirm:
            raise WorkflowAborted()
        return await real_measure(run, candidate, confirm=confirm, first=first)

    monkeypatch.setattr(partial_feedback, "_measure", interrupt)
    await _paused(_worker({"p0": "o", "p0-feedback-1": "ok"}), _handle(tmp_path))
    monkeypatch.setattr(partial_feedback, "_measure", real_measure)
    provider = _worker({})
    handle = _handle(tmp_path, relaunch="resume")
    handle.native.build_context.config["long_horizon"]["require_complete_public_review"] = False
    report = await _run(provider, handle)
    assert "p1" not in provider.coding_stages
    assert not any(s.startswith("p0-feedback") for s in provider.coding_stages)
    assert report["candidate"]["name"] == "p0-feedback-1"
    assert report["status"] == "partial" and report["worker_summary"] == "Summary ok"


@pytest.mark.asyncio
async def test_external_edit_after_failed_test_prevents_restore(tmp_path, partial, monkeypatch):
    real_measure = partial_feedback._measure

    async def edit(run, candidate, *, confirm, first=None):
        result = await real_measure(run, candidate, confirm=confirm, first=first)
        if confirm:
            (run.project_dir / "user.txt").write_text("user")
        return result

    monkeypatch.setattr(partial_feedback, "_measure", edit)
    report = await _run(_worker({"p0": "o", "p0-feedback-1": "x"}), _handle(tmp_path))
    assert report["partial_review_feedback"]["restore_conflict"] == "changed_outside_run"
    assert report["project_state"] == "changed_outside_run"
    assert (tmp_path / "project/user.txt").read_text() == "user"


@pytest.mark.asyncio
async def test_no_author_without_a_full_turn_budget(tmp_path, partial, monkeypatch):
    import time

    original = lh.public_checks

    async def almost_spent(run, s0):
        result = await original(run, s0)
        # The review was admitted with sufficient time, but the partial
        # feedback phase now has less than one turn remaining.
        run.windows.soft_deadline = time.time() + 45
        return result

    monkeypatch.setattr(lh, "public_checks", almost_spent)
    provider = _worker({"p0": "o"})
    report = await _run(provider, _handle(tmp_path))
    assert report["partial_review_feedback"]["stop_reason"] == "insufficient_time"
    assert provider.coding_stages == ["p0"]


@pytest.mark.asyncio
async def test_budget_too_short_for_p1_is_reported_before_review(tmp_path, partial):
    provider = _worker({"p0": "o"})
    report = await _run(provider, _handle(tmp_path, budget_minutes=1.5))
    assert report["status"] == "partial" and report["stop_reason"] == "public_review_time_admission"
    assert "partial_review_feedback" not in report
    assert provider.coding_stages == ["p0"]


@pytest.mark.asyncio
async def test_author_requires_a_saved_recovery_point(tmp_path, partial, monkeypatch):
    write_state = LHRun.write_state

    def fail_save(run):
        if run.outcomes.get("partial_review_feedback", {}).get("status") == "author":
            return False
        return write_state(run)

    monkeypatch.setattr(LHRun, "write_state", fail_save)
    provider = _worker({"p0": "o"})
    report = await _run(provider, _handle(tmp_path))
    assert report["partial_review_feedback"]["stop_reason"] == "checkpoint_unavailable"
    assert "p0-feedback-1" not in provider.coding_stages
    assert (tmp_path / "project/feature.py").read_text() == "o"


@pytest.mark.asyncio
async def test_resume_never_rolls_back_an_author_without_a_shutdown_receipt(tmp_path, partial, monkeypatch):
    coding = partial_feedback.run_coding_stage

    async def interrupt(run, **kwargs):
        await coding(run, **kwargs)
        run.last_coding_failure = {"stage": kwargs["stage"], "worker_stopped": False}
        run.stages[-1].status = "timeout"
        run.checkpoint()
        raise WorkflowAborted()

    monkeypatch.setattr(partial_feedback, "run_coding_stage", interrupt)
    await _paused(_worker({"p0": "o", "p0-feedback-1": "x"}), _handle(tmp_path))
    provider = _worker({})
    report = await _run(provider, _handle(tmp_path, relaunch="resume"))
    assert report["partial_review_feedback"]["restore_conflict"] == "worker_shutdown_unknown"
    assert report["project_state"] == "unknown_unsaved_changes"
    assert report["status"] == "partial" and not provider.coding_stages
    assert (tmp_path / "project/feature.py").read_text() == "x"


@pytest.mark.asyncio
async def test_interrupt_after_coverage_registration_remeasures_without_reauthoring(tmp_path, partial, monkeypatch):
    calls = []
    measure = partial_feedback._measure

    async def add(run, observation, marker):
        calls.append("registered")
        run.checks.append(CheckSpec(name="suite-ac1-check101", command=_check("k").command,
                                    requirement=run.task, source="suite"))
        marker["coverage"] = {"status": "registered"}
        return True

    async def pause(run, candidate, **kwargs):
        if len(run.checks) == 3:
            await public_checks.verify(run, candidate, label="before-interrupt", fresh=True)
            raise WorkflowAborted()
        return await measure(run, candidate, **kwargs)

    monkeypatch.setattr(partial_feedback, "extend_coverage", add)
    monkeypatch.setattr(partial_feedback, "_measure", pause)
    await _paused(_worker({"p0": "ok"}), _handle(tmp_path))
    monkeypatch.setattr(partial_feedback, "_measure", measure)
    report = await _run(_worker({}), _handle(tmp_path, relaunch="resume"))
    assert report["status"] == "partial" and calls == ["registered"]
    assert report["partial_review_feedback"]["stop_reason"] == "all_reviewed_checks_passed"
    assert len(_record(tmp_path)["selected_observation"]["checks"]) == 3
