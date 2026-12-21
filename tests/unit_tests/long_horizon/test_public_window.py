# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise hosted review slices without waiting on a model or a wall clock."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jiuwenswarm.long_horizon.clarification.budget import SideCallIntegrityError
from jiuwenswarm.long_horizon.clarification.model import JiuwenClarificationModel
from jiuwenswarm.long_horizon.clarification.verification import PublicCheck, PublicVerification
from jiuwenswarm.long_horizon.flow import public_checks as checks
from jiuwenswarm.long_horizon.flow import resume
from jiuwenswarm.long_horizon.flow.public_progress import PROGRESS
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.context import LHRunContext, LongHorizonConfig, RunArgs
from jiuwenswarm.long_horizon.host.workspace import Candidate


def _run(tmp_path, *, strict=True):
    ctx = LHRunContext(
        run_id="public", session_id="team", script_path="", project_dir=tmp_path, team_ws_root=tmp_path,
        artifacts_root=tmp_path / "artifacts", args=RunArgs(task="Optimize"), relaunch_kind=None,
        leader=None, build_context=None, config=LongHorizonConfig(require_complete_public_review=strict),
        bound_at=1000, deadline_unix=2800,
    )
    run = LHRun.from_context(ctx)
    snapshot = SimpleNamespace(artifact_root=ctx.artifacts_root / "source", manifest_hash="frozen")
    run.ws.s0 = Candidate("s0", snapshot, "original", commit="baseline")
    run.ws.latest = Candidate("p0", snapshot, "draft", commit="sealed")
    run.outcomes["p0"] = {"stage": "p0", "candidate": "p0", "status": "completed"}
    run.planning_deadline = 1410  # Understand started at 1050, after P0.
    run.contract["acceptance_criteria"] = [{"id": key, "text": key} for key in ("first", "second", "third")]
    return run


def _reviewed(key):
    check = PublicCheck(id="check", command="python -m pytest", target_ac_ids=[key], rationale="Exercise it")
    return PublicVerification(schema="jiuwenswarm/pact-public-verification/v1", status="ready",
                              reason="Independently reviewed", checks=[check])


@pytest.fixture
def clock(monkeypatch):
    """Advance only when all currently running lanes are waiting."""
    state = SimpleNamespace(now=1360, boundaries=[], release=asyncio.Event())

    async def wait(tasks, *, timeout, return_when):
        assert return_when == asyncio.FIRST_COMPLETED
        await asyncio.sleep(0)
        done = {task for task in tasks if task.done()}
        if not done:
            state.now += timeout
            state.boundaries.append(state.now)
            state.release.set()
        return done, tasks - done

    monkeypatch.setattr(checks, "time", SimpleNamespace(time=lambda: state.now))
    monkeypatch.setattr(checks.asyncio, "wait", wait)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", [True, False])
async def test_new_progress_keeps_the_same_worker_and_caps_the_last_slice(tmp_path, monkeypatch, clock, finish):
    run = _run(tmp_path)
    started = []

    async def review(run, s0, criterion, prompt, deadline):
        started.append((criterion.id, deadline))
        if criterion.id == "second":
            await clock.release.wait()
        if criterion.id == "third":
            if finish:
                await clock.release.wait()
            else:
                await asyncio.Event().wait()
        return _reviewed(criterion.id), ""

    monkeypatch.setattr(checks, "_criterion", review)
    result = await checks.public_checks(run, run.ws.s0)
    assert started == [("first", 1900), ("second", 1900), ("third", 1900)]
    assert run.planning_deadline == 1410
    assert clock.boundaries == ([1395] if finish else [1395, 1755, 1885])
    assert result.complete is finish
    assert len(result.checks) == (3 if finish else 2)
    if not finish:
        assert result.criteria["third"]["reason"] == "timeout_before_planning_deadline"


@pytest.mark.asyncio
async def test_same_reviewed_set_cannot_buy_a_second_extension(tmp_path, monkeypatch, clock):
    run = _run(tmp_path)

    async def review(run, s0, criterion, prompt, deadline):
        if criterion.id == "third":
            await asyncio.Event().wait()
        return _reviewed(criterion.id), ""

    monkeypatch.setattr(checks, "_criterion", review)
    result = await checks.public_checks(run, run.ws.s0)
    assert clock.boundaries == [1395, 1755]
    assert not result.complete and len(result.checks) == 2


@pytest.mark.asyncio
async def test_unavailable_and_foreign_verification_do_not_extend_the_window(tmp_path, monkeypatch, clock):
    run = _run(tmp_path)

    async def generate(prompt, *, acceptance_criteria):
        key = acceptance_criteria[0].id
        if key == "first":
            return _reviewed("foreign"), {}
        if key == "second":
            return _reviewed(key).model_copy(update={"status": "unavailable", "checks": []}), {}
        await asyncio.Event().wait()

    def model(run, s0, worker, deadline):
        return SimpleNamespace(generate_public_verification=generate)

    monkeypatch.setattr(checks, "build_model", model)
    result = await checks.public_checks(run, run.ws.s0)
    assert clock.boundaries == [1395]
    assert not result.complete and not result.checks
    assert "foreign" in result.criteria["first"]["reason"]
    assert "unavailable" in result.criteria["second"]["reason"]


@pytest.mark.parametrize("case", ["optional", "unchanged", "foreign", "failed", "late", "global", "drift"])
def test_extension_never_exceeds_the_handoff_or_loosens_its_eligibility(tmp_path, case):
    run = _run(tmp_path, strict=case != "optional")
    if case == "unchanged":
        run.ws.latest = Candidate("p0", None, "original", commit="sealed")
    elif case == "foreign":
        run.outcomes["p0"]["candidate"] = "another"
    elif case == "failed":
        run.outcomes["p0"]["status"] = "failed"
    elif case == "drift":
        run.external_changes.append({"before_stage": "p0", "expected_candidate": "s0"})
    elif case == "late":
        run.planning_deadline = 2000
    elif case == "global":
        run.windows.soft_deadline = 1420
    soft = checks.public_review_deadline(run)
    expected = {"late": 1900, "global": 640}.get(case, run.planning_deadline)
    assert soft == expected
    assert checks._review_ceiling(run, run.ws.s0, soft) == expected


@pytest.mark.asyncio
async def test_spent_planning_time_never_admits_a_model_on_the_ceiling_alone(tmp_path, clock):
    run = _run(tmp_path)
    clock.now = 1395
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and result.reason == "no_time_before_planning_deadline"
    assert not clock.boundaries


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [SideCallIntegrityError, asyncio.CancelledError])
async def test_interruption_drains_running_and_waiting_lanes(tmp_path, monkeypatch, error):
    run = _run(tmp_path)
    run.contract["acceptance_criteria"] += [{"id": f"extra-{i}", "text": "extra"} for i in range(6)]
    started = []
    finished = []

    async def review(run, s0, criterion, prompt, deadline):
        started.append(criterion.id)
        try:
            if criterion.id == "first":
                await asyncio.sleep(0)
                raise error()
            await asyncio.Event().wait()
        finally:
            finished.append(criterion.id)

    monkeypatch.setattr(checks, "time", SimpleNamespace(time=lambda: 1360))
    monkeypatch.setattr(checks, "_criterion", review)
    with pytest.raises(error):
        await checks.public_checks(run, run.ws.s0)
    assert 1 < len(started) < len(run.contract["acceptance_criteria"])
    assert sorted(started) == sorted(finished)


async def _interrupted(tmp_path, monkeypatch, clock, *, extended):
    """Use actual frozen Git, model checkpoint writes and cancellation; stub only the two LLM passes."""
    template = _run(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.py").write_text("before", encoding="utf-8")
    run = LHRun.from_context(replace(template.ctx, project_dir=project))
    run.planning_deadline = template.planning_deadline
    run.contract = template.contract
    run.outcomes = template.outcomes
    await run.ws.freeze_s0()
    (project / "source.py").write_text("after", encoding="utf-8")
    await run.ws.save("p0")
    calls = SimpleNamespace(pause=True, hold=False, requests=[])

    async def structured(self, stage, prompt, *, response_format, instructions, require_investigation,
                         validate, public_phase):
        payload = prompt.split("Generate checks only for this acceptance criterion: ")[-1]
        key = json.JSONDecoder().raw_decode(payload)[0]["id"]
        calls.requests.append((key, public_phase))
        if key != "first" and calls.pause:
            if extended:
                await clock.release.wait()
            raise asyncio.CancelledError()
        if calls.hold is True or key == calls.hold:
            await asyncio.Event().wait()
        self._public_pass_receipts[stage] = {
            "investigation_session_id": stage + "-investigation", "synthesis_session_id": stage + "-synthesis",
        }
        value = _reviewed(key)
        validate(value)
        return value, {}

    monkeypatch.setattr(JiuwenClarificationModel, "_structured", structured)
    with pytest.raises(asyncio.CancelledError):
        await checks.public_checks(run, run.ws.s0)
    saved = resume.read_state(run)
    assert list(saved["outcomes"][PROGRESS]["receipts"]) == ["first"]
    assert saved["outcomes"][PROGRESS]["extension_seconds"] == (360 if extended else 0)
    calls.requests.clear()
    calls.pause = False
    # A genuine fresh LHRun must recover its window and artifact references from disk.
    resumed = LHRun.from_context(replace(run.ctx, relaunch_kind="resume", bound_at=saved["saved_at"]))
    monkeypatch.setattr(resume, "time", SimpleNamespace(time=lambda: saved["saved_at"] + 5))
    await resume.resume_run(resumed)
    assert resumed.resume_error is None and resumed.paused_seconds == 5
    assert resumed.planning_deadline == 1410
    clock.now += 5
    clock.boundaries.clear()
    return resumed, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [False, True])
async def test_only_missing_criteria_run_after_restart(tmp_path, monkeypatch, clock, extended):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=extended)
    if extended:
        clock.now = 1500  # Already beyond the original planning deadline.
    result = await checks.public_checks(run, run.ws.s0)
    assert result.complete, result.reason
    assert calls.requests == [(key, phase) for key in ("second", "third") for phase in ("generation", "review")]
    assert [item.name for item in result.checks] == [f"suite-ac{i}-check1" for i in range(1, 4)]


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [False, True])
async def test_replayed_criterion_never_buys_another_slice(tmp_path, monkeypatch, clock, extended):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=extended)
    calls.hold = True
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and len(result.checks) == 1
    assert clock.boundaries == ([1755] if extended else [1395])
    assert calls.requests == [("second", "generation"), ("third", "generation")]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["criterion", "model", "receipt", "directory"])
async def test_a_changed_binding_or_receipt_cannot_supply_a_review(tmp_path, monkeypatch, clock, change):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=False)
    entry = run.outcomes[PROGRESS]["receipts"]["first"]
    if change == "criterion":
        run.contract["acceptance_criteria"][0]["text"] = "A different standard"
    elif change == "model":
        run.ctx.build_context = SimpleNamespace(config={"models": {"defaults": [{"model_id": "different"}]}})
    elif change == "directory":
        entry["attempt"] = "../foreign"
    else:
        root = run.ctx.artifacts_root / "clarification" / "native-attempts" / entry["attempt"]
        path = next(root.glob("public-verification-checkpoints/*/*.json"))
        record = json.loads(path.read_text(encoding="utf-8"))
        # This remains a schema-valid checkpoint. The pinned receipt must still reject it.
        record["provenance"]["review"]["synthesis_session_id"] = "swapped"
        path.write_text(json.dumps(record), encoding="utf-8")
    result = await checks.public_checks(run, run.ws.s0)
    assert result.complete, result.reason
    assert calls.requests[:2] == [("first", "generation"), ("first", "review")]
    assert run.outcomes[PROGRESS]["receipts"]["first"]["attempt"] != entry["attempt"]


@pytest.mark.asyncio
async def test_invalid_receipt_cannot_restore_the_previous_extension(tmp_path, monkeypatch, clock):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=True)
    run.outcomes[PROGRESS]["receipts"]["first"]["sha256"] = "0" * 64
    clock.now = 1500
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and not result.checks and not calls.requests
    assert result.reason == "no_time_before_planning_deadline"
    assert run.outcomes[PROGRESS]["extension_seconds"] == 0


@pytest.mark.asyncio
async def test_state_write_failure_keeps_fresh_checks_without_granting_progress(tmp_path, monkeypatch, clock):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=False)
    calls.hold = "third"
    monkeypatch.setattr(run, "write_state", lambda: False)
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and len(result.checks) == 2
    assert result.criteria["second"]["status"] == "reviewed"
    assert result.criteria["second"]["reason"] == "review_receipt_unavailable"
    assert clock.boundaries == [1395]
    assert list(run.outcomes[PROGRESS]["receipts"]) == ["first"]


@pytest.mark.asyncio
async def test_review_sealed_before_slow_session_cleanup_survives_the_boundary(tmp_path, monkeypatch, clock):
    run, calls = await _interrupted(tmp_path, monkeypatch, clock, extended=False)
    calls.hold = "third"
    cleaning = []

    async def slow_close(self):
        cleaning.append(self)
        if len(cleaning) == 1:
            await asyncio.Event().wait()

    monkeypatch.setattr(checks.SwarmflowWorker, "aclose", slow_close)
    result = await checks.public_checks(run, run.ws.s0)
    assert clock.boundaries == [1395, 1755]
    assert not result.complete and len(result.checks) == 2
    assert result.criteria["second"]["status"] == "reviewed"
    assert result.criteria["third"]["status"] == "failed"
    assert calls.requests == [("second", "generation"), ("second", "review"), ("third", "generation")]


def _short_run(tmp_path, clock):
    """Reproduce the public review timing of a 25-minute Team Code run."""
    from jiuwenswarm.long_horizon.flow.run import TimeWindows

    run = _run(tmp_path)
    run.windows = TimeWindows.for_run(1000, 2500)
    run.planning_deadline = 1325.7
    clock.now = 1125.7
    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["generation", "in_flight", "drift", "already_used", "save_failed"])
async def test_only_bound_in_flight_synthesis_can_get_one_grace(tmp_path, monkeypatch, clock, state):
    run = _short_run(tmp_path, clock)
    started = []
    if state == "already_used":
        run.outcomes["public_review_grace"] = {"boundary": 1310.7, "until": 1370.7}
    elif state == "drift":
        run.resume_drift = True
    elif state == "save_failed":
        monkeypatch.setattr(run, "write_state", lambda: False)

    async def generate(prompt, *, acceptance_criteria):
        started.append(acceptance_criteria[0].id)
        await asyncio.Event().wait()

    def model(*args):
        return SimpleNamespace(generate_public_verification=generate,
                               public_review_in_flight=lambda item: state != "generation" and item.id == "first")

    monkeypatch.setattr(checks, "CRITERION_LANES", 1)
    monkeypatch.setattr(checks, "build_model", model)
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and not result.checks
    assert started == ["first"]
    assert run.outcomes[PROGRESS]["extension_seconds"] == 0
    if state == "in_flight":
        assert clock.boundaries == pytest.approx([1310.7, 1370.7])
        saved = resume.read_state(run)
        assert saved["outcomes"]["public_review_grace"]["criteria"] == ["first"]
        # A fresh epoch cannot re-admit any call on the strength of the old grace.
        replay = _short_run(tmp_path, clock)
        replay.apply_state(saved)
        clock.now = 1320
        assert not (await checks.public_checks(replay, replay.ws.s0)).complete
        assert started == ["first"]
    else:
        assert clock.boundaries == pytest.approx([1310.7])


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", [False, True])
async def test_grace_needs_a_receipt_to_release_queued_lanes(tmp_path, monkeypatch, clock, finish):
    run = _short_run(tmp_path, clock)
    started = []

    async def generate(prompt, *, acceptance_criteria):
        key = acceptance_criteria[0].id
        started.append(key)
        if key == "first":
            await clock.release.wait()
            assert run.outcomes["public_review_grace"]["until"] == pytest.approx(1370.7)
            if not finish:
                raise ValueError("review refused the proposal")
        else:
            assert run.outcomes[PROGRESS]["credited"] == ["first"]
        return _reviewed(key), {}

    def model(*args):
        return SimpleNamespace(generate_public_verification=generate,
                               public_review_in_flight=lambda item: item.id == "first")

    monkeypatch.setattr(checks, "CRITERION_LANES", 1)
    monkeypatch.setattr(checks, "build_model", model)
    monkeypatch.setattr(checks, "pin_review", lambda *args: True)
    result = await checks.public_checks(run, run.ws.s0)
    assert result.complete is finish
    assert started == (["first", "second", "third"] if finish else ["first"])
    if finish:
        assert run.outcomes[PROGRESS]["review_until"] == pytest.approx(1585)
        assert run.outcomes[PROGRESS]["extension_seconds"] == pytest.approx(274.3)
    else:
        assert not result.checks


@pytest.mark.asyncio
async def test_grace_is_clipped_to_the_protected_handoff(tmp_path, monkeypatch, clock):
    run = _short_run(tmp_path, clock)
    run.planning_deadline = 1570
    clock.now = 1500

    async def generate(*args, **kwargs):
        await asyncio.Event().wait()

    def model(*args):
        return SimpleNamespace(generate_public_verification=generate,
                               public_review_in_flight=lambda item: True)

    monkeypatch.setattr(checks, "build_model", model)
    result = await checks.public_checks(run, run.ws.s0)
    assert clock.boundaries == [1555, 1585]
    assert not result.complete


@pytest.mark.asyncio
async def test_short_budget_never_borrows_the_minimum_worker_and_check_time(tmp_path, monkeypatch, clock):
    from jiuwenswarm.long_horizon.flow.run import TimeWindows

    run = _run(tmp_path)
    run.windows = TimeWindows.for_run(1000, 2000)
    clock.now = 1200
    monkeypatch.setattr(checks, "_criterion", lambda *args: pytest.fail("review cannot be admitted"))
    result = await checks.public_checks(run, run.ws.s0)
    assert not result.complete and result.reason == "public_review_time_admission"
    assert not clock.boundaries


@pytest.mark.parametrize(("offset", "available"), [(360, 300), (490, 170), (600, 60), (600.01, None)])
def test_p1_worker_time_admission_is_distinct_from_the_estimated_target(
    tmp_path, monkeypatch, clock, offset, available,
):
    from jiuwenswarm.long_horizon.flow import loop

    run = _short_run(tmp_path, clock)
    monkeypatch.setattr(loop, "time", SimpleNamespace(time=lambda: 1000 + offset))
    assert loop.worker_timeout(run, first_pass=True) == available
    budget = run.outcomes["p1_budget"]
    assert budget["past_target"] is (offset > 360)
    assert budget["admitted"] is (available is not None)
    assert (budget["worker_deadline"], budget["checks_deadline"]) == (1660, 1780)


@pytest.mark.asyncio
async def test_first_check_cannot_use_the_fresh_acceptance_window(tmp_path, monkeypatch, clock):
    from jiuwenswarm.long_horizon.flow import loop
    from jiuwenswarm.long_horizon.flow.implement import CodingOutcome

    run = _short_run(tmp_path, clock)
    clock.now = 1490
    monkeypatch.setattr(loop, "time", SimpleNamespace(time=lambda: clock.now))
    assert loop.worker_timeout(run, first_pass=True) == 170
    clock.now = 1660

    async def late_check(run, candidate, *, label, deadline_unix):
        assert deadline_unix == 1780
        clock.now = 1781
        return SimpleNamespace(status="passed")

    monkeypatch.setattr(loop, "verify", late_check)
    outcome = await loop.review_loop(run, CodingOutcome(stage="p1", status="completed", candidate=run.latest))
    assert not outcome.accepted and outcome.stop_reason == "p1_checks_timeout"
    assert not run.reviews


@pytest.mark.asyncio
async def test_latest_p1_handoff_limits_real_verify_and_host_checks(tmp_path, monkeypatch, clock):
    """Exercise review_loop -> verify -> run_checks, stubbing only the clock, scratch and final shell."""
    from unittest.mock import AsyncMock

    from jiuwenswarm.long_horizon.flow import loop
    from jiuwenswarm.long_horizon.flow.implement import CodingOutcome
    from jiuwenswarm.long_horizon.host import checks as host

    run = _short_run(tmp_path, clock)
    clock.now = 1600
    simulated = SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now)
    for module in (loop, checks, host):
        monkeypatch.setattr(module, "time", simulated)
    assert loop.worker_timeout(run, first_pass=True) == 60
    clock.now = 1660
    run.checks = [host.CheckSpec("first", "test-command"), host.CheckSpec("queued", "other-command")]
    monkeypatch.setattr(run.ws, "scratch", AsyncMock(return_value=tmp_path))
    discard = AsyncMock()
    monkeypatch.setattr(run.ws, "discard_scratch", discard)
    monkeypatch.setattr(run, "checkpoint", lambda: True)
    calls = []

    async def expire(command, cwd, *, timeout, leader, environment):
        calls.append((command, timeout))
        clock.now += timeout
        return None, "", "expired", True

    monkeypatch.setattr(host, "run_command", expire)
    outcome = await loop.review_loop(run, CodingOutcome(stage="p1", status="completed", candidate=run.latest))
    assert calls == [("test-command", 120)]
    assert [result.status for result in run.verifications[-1].results] == ["timeout", "skipped"]
    assert clock.now == 1780 and run.windows.soft_deadline - clock.now == 600
    assert not outcome.accepted and outcome.stop_reason == "p1_checks_timeout"
    assert not run.reviews
    discard.assert_awaited_once_with(tmp_path)
