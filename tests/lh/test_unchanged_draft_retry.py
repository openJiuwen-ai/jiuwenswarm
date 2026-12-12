# Copyright (c) 2026 Chrys. All rights reserved.

"""The default-off retry for a completed P0 that left the exact frozen S0 tree."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shlex
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest
from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.pact_core.review_decision import parse_review_decision
from jiuwenswarm.pact_core.runtime import WorkRuntime
from jiuwenswarm.pact_core.schemas import AdapterProbe, TurnResult

from jiuwenswarm.lh import BenchmarkArguments, Capabilities, ExecutionBinding, LongHorizonBenchmark
from jiuwenswarm.lh import cli, run_json
from jiuwenswarm.lh.cli import split_lh_flag
from jiuwenswarm.lh.file_artifacts import ClarificationBudgetExhausted
from jiuwenswarm.lh.plugins.generic import GenericPlugin
from jiuwenswarm.lh.run_json import find_run_json, run_lh_document
from test_run_json_host_budget import _doc, _enabled, _finished, _records

TASK = "Implement the requested behavior in the repository. Preserve existing behavior.\n"


def baseline_verification() -> str:
    return shlex.join(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; assert Path('src/README.md').read_text().strip() == 'Baseline repository.'",
        ]
    )


def call_label(role: str, prompt: str) -> str:
    if role == "worker":
        if prompt.startswith("Implement the fixed benchmark task"):
            return "p0"
        if prompt.startswith("Re-check the fixed benchmark task"):
            return "retry"
        if prompt.startswith("Continue the fixed benchmark task"):
            return "p1"
        return "worker"
    return "clarify" if prompt.startswith("Read the frozen") else "review"


class RetryAgent:
    budget_failure = None
    configuration_failure = None

    def __init__(
        self,
        role,
        calls,
        *,
        p0_writes=None,
        retry_writes=None,
        p0_status="completed",
        retry_status="completed",
    ):
        self.id = "unchanged-draft-" + role
        self.role, self.calls = role, calls
        self.p0_writes = p0_writes or {}
        self.retry_writes = retry_writes or {}
        self.p0_status, self.retry_status = p0_status, retry_status

    def probe(self):
        return AdapterProbe(adapter_id=self.id, available=True, version="unchanged-draft-v1")

    async def cancel_current_turn(self):
        return None

    def run_turn(self, request):
        label = call_label(self.role, request.prompt)
        self.calls.append((label, self.role, request.prompt, request.workdir))
        if self.role == "worker":
            writes = self.retry_writes if label == "retry" else self.p0_writes if label == "p0" else {}
            for name, value in writes.items():
                path = request.workdir / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
            status = self.retry_status if label == "retry" else self.p0_status if label == "p0" else "completed"
            text = "Draft saved." if status == "completed" else f"Draft {status}."
            return TurnResult(status=status, final_text=text, output_source="unchanged-draft", exit_code=0)
        if label == "clarify":
            return TurnResult(
                status="completed",
                final_text="Implement the requested behavior; preserve the existing repository.",
                output_source="unchanged-draft",
                exit_code=0,
            )
        if request.review_mode == "acceptance":
            text = json.dumps({"verdict": "complete", "reason": "Fixture review only, no independent grade."})
            return TurnResult(
                status="completed",
                final_text=text,
                output_source="unchanged-draft",
                exit_code=0,
                review_decision=parse_review_decision(text, existed=True),
            )
        return TurnResult(
            status="completed",
            final_text="Review feedback: continue the original task.",
            output_source="unchanged-draft",
            exit_code=0,
        )


def plugin(calls, **agent_options):
    return GenericPlugin(
        name="unchanged-draft",
        capabilities=Capabilities(True, True, True, True),
        resolve=lambda workspace, args: ExecutionBinding("unchanged-draft-v1", {"runtime": "scripted"}),
        adapter_factory=lambda role, **kwargs: RetryAgent(role, calls, **agent_options),
    )


def trial(tmp_path, git_repo_factory, **changes):
    workspace = git_repo_factory(tmp_path / "repo")
    task = tmp_path / "task.md"
    task.write_text(TASK)
    values = {
        "workflow": "benchmark",
        "task": task,
        "workdir": workspace,
        "output": tmp_path / "output",
        "task_id": "unchanged-task",
        "trial_id": "unchanged-trial",
        "budget_seconds": 120,
        "turn_timeout_seconds": 20,
        "max_turns": 3,
        "max_role_calls": 4,
        "model": None,
        "worktree_root": tmp_path / "worktrees",
    }
    values.update(changes)
    return BenchmarkArguments(**values)


async def run(args, calls, **agent_options):
    value = plugin(calls, **agent_options)
    outcome = await LongHorizonBenchmark(args, plugin=value).run()
    assert outcome.selection is not None
    report = json.loads(outcome.selection.read_text())
    return outcome, report, value


def progress(report, value):
    return report["long_horizon"]


def state_of(args, report):
    return WorkRuntime(args.workdir, worktree_root=args.worktree_root).read_work(report["work_id"])


def marker_of(args, report, value):
    state = state_of(args, report)
    return state.advisory[value.spec.progress_key].get("unchanged_draft_retry")


class EvidenceBudget:
    """Clock-only budget double for exercising retry eligibility directly."""

    def __init__(self, now, *, stops=()):
        self.now = now
        self.stops = list(stops)

    def clock(self):
        return self.now

    def purpose_deadline(self, window, purpose):
        return self.now + 3600

    def stop_reason(self, deadline, *, purpose=None):
        return self.stops.pop(0) if self.stops else None


class StaleP0Policy:
    """Fail if the retry asks the bounded phase for a fresh P0 window."""

    def __init__(self, deadline):
        self.deadline = deadline
        self.calls = []

    def deadline_for(self, stage):
        self.calls.append(stage)
        if stage == "p0":
            raise AssertionError("retry must reuse the original P0 deadline")
        return self.deadline


def synthetic_p0_state(args, report, value, *, attempts=None, marker=None):
    state = state_of(args, report)
    raw = copy.deepcopy(state.advisory[value.spec.progress_key])
    raw["phase"] = "p0_saved"
    raw.pop("unchanged_draft_retry", None)
    raw["clarification_attempts"] = [] if attempts is None else attempts
    stages = raw.get("stages")
    raw["stages"] = (
        {key: row for key, row in stages.items() if key in ("s0", "p0")}
        if isinstance(stages, dict)
        else {}
    )
    for key in ("first_review", "first_check_outcome"):
        raw.pop(key, None)
    if marker is not None:
        raw["unchanged_draft_retry"] = marker
    return replace(
        state,
        advisory={**state.advisory, value.spec.progress_key: raw},
        acceptance=None,
        delivery=None,
        verification=None,
    )


def retry_controller(args, budget, policy=None, calls=None):
    controller = LongHorizonBenchmark(args, plugin=plugin(calls if calls is not None else []))
    controller._budget = budget
    controller._phase_policy = policy
    return controller


@pytest.mark.asyncio
async def test_retry_shares_original_p0_absolute_deadline_and_retains_evidence(
    tmp_path, git_repo_factory
):
    args, calls = replace(trial(tmp_path, git_repo_factory), retry_unchanged_draft=True), []
    outcome, report, value = await run(args, calls, retry_writes={"memory.db": "task-owned\n"})
    assert not outcome.internal_failure, report["internal_failure"]
    state = state_of(args, report)
    marker = marker_of(args, report, value)
    anchor = marker["original_p0_purpose_deadline"]
    assert isinstance(anchor, float)
    assert marker["original_p0_progress"]["purpose_deadline"] == anchor
    assert marker["original_p0_progress"]["status"] == "completed"
    implementation = [row for row in report["budget"]["calls"] if row["purpose"] == "implementation"]
    assert len(implementation) == 2
    assert implementation[1]["started_at"] + implementation[1]["timeout_seconds"] <= anchor + 0.001
    assert marker["retry_p0"]["candidate_checkpoint"] == state.candidate.checkpoint
    assert marker["retry_p0"]["candidate_tree"] == state.candidate.tree
    original_receipt = args.output / marker["original_p0_receipt"]
    assert original_receipt.is_file()
    assert hashlib.sha256(original_receipt.read_bytes()).hexdigest() == marker["original_p0_receipt_sha256"]


@pytest.mark.asyncio
async def test_stale_p0_fallback_cannot_extend_the_extra_draft(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    assert not outcome.internal_failure, report["internal_failure"]
    state = synthetic_p0_state(args, report, value)
    anchor = state.advisory[value.spec.progress_key]["p0"]["purpose_deadline"]
    budget = EvidenceBudget(anchor + 1)
    policy = StaleP0Policy(anchor + 3600)
    controller = retry_controller(args, budget, policy)
    assert controller._unchanged_draft_retry_evidence(state, budget, args.output) is None
    assert policy.calls == []


@pytest.mark.parametrize("label", ["started", "completed", "partial", "exhausted", "failed"])
@pytest.mark.asyncio
async def test_any_entered_clarification_attempt_blocks_the_extra_draft(
    tmp_path, git_repo_factory, label
):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    assert not outcome.internal_failure, report["internal_failure"]
    state = synthetic_p0_state(args, report, value, attempts=[{"status": label}])
    anchor = state.advisory[value.spec.progress_key]["p0"]["purpose_deadline"]
    budget = EvidenceBudget(anchor - 60)
    controller = retry_controller(args, budget, StaleP0Policy(anchor - 1))
    assert controller._unchanged_draft_retry_evidence(state, budget, args.output) is None


@pytest.mark.parametrize(
    "marker",
    ["finished", 7, {"status": "unexpected"}, {"status": None}],
)
@pytest.mark.asyncio
async def test_malformed_retry_advisory_never_admits_another_draft(
    tmp_path, git_repo_factory, marker
):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    assert not outcome.internal_failure, report["internal_failure"]
    state = synthetic_p0_state(args, report, value, marker=marker)
    anchor = state.advisory[value.spec.progress_key]["p0"]["purpose_deadline"]
    budget = EvidenceBudget(anchor - 60)
    controller = retry_controller(args, budget, StaleP0Policy(anchor - 1))
    assert controller._unchanged_draft_retry_evidence(state, budget, args.output) is None


@pytest.mark.asyncio
async def test_preflight_refusal_marks_terminal_without_a_worker_call(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    assert not outcome.internal_failure, report["internal_failure"]
    state = synthetic_p0_state(args, report, value)
    anchor = state.advisory[value.spec.progress_key]["p0"]["purpose_deadline"]
    budget = EvidenceBudget(anchor - 60, stops=[None, "window_budget_exhausted"])
    role_calls = []
    controller = retry_controller(args, budget, StaleP0Policy(anchor - 1), calls=role_calls)
    runtime = WorkRuntime(args.workdir, worktree_root=args.worktree_root)
    state, ran = controller._retry_unchanged_draft(
        runtime,
        args.output,
        controller._turn_root(args.output, state.work_id),
        budget,
        None,
        state,
    )
    assert ran is False
    assert not role_calls
    persisted = runtime.read_work(state.work_id)
    marker = persisted.advisory[value.spec.progress_key]["unchanged_draft_retry"]
    assert marker["status"] == "refused"
    assert marker["ran"] is False and marker["retry_p0"] is None
    assert marker["changed"] is False
    assert marker["refused_reason"] == "window_budget_exhausted"
    # A terminal refusal is not an admission and must not replay the role call.
    replay = controller._retry_unchanged_draft(
        runtime,
        args.output,
        controller._turn_root(args.output, state.work_id),
        EvidenceBudget(anchor - 60),
        None,
        persisted,
    )
    assert replay[1] is False
    assert not role_calls


@pytest.mark.asyncio
async def test_resume_after_saved_but_unsealed_retry_finalizes_without_replay(
    tmp_path, git_repo_factory
):
    args, calls = replace(trial(tmp_path, git_repo_factory), retry_unchanged_draft=True), []
    outcome, report, value = await run(args, calls, retry_writes={"memory.db": "task-owned\n"})
    assert not outcome.internal_failure, report["internal_failure"]
    state = state_of(args, report)
    raw = copy.deepcopy(state.advisory[value.spec.progress_key])
    marker = raw["unchanged_draft_retry"]
    original_p0 = copy.deepcopy(marker["original_p0"])
    marker["status"] = "saved"
    for key in ("finished_at", "retry_p0", "retry_tree", "changed"):
        marker.pop(key, None)
    raw["stages"].pop("p0", None)
    raw["stages"] = {key: row for key, row in raw["stages"].items() if key == "s0"}
    raw["phase"] = "p0_saved"
    raw["clarification_attempts"] = []
    for key in ("first_review", "first_check_outcome"):
        raw.pop(key, None)
    benchmark = copy.deepcopy(state.advisory.get("benchmark", {}))
    benchmark["review_attempts"] = 0
    benchmark["review_pending"] = False
    runtime = WorkRuntime(args.workdir, worktree_root=args.worktree_root)
    state = runtime.update_advisory(
        state.work_id,
        expected_revision=state.revision,
        advisory={
            **state.advisory,
            "benchmark": benchmark,
            value.spec.progress_key: raw,
        },
    )

    resumed_calls = []
    resumed = await LongHorizonBenchmark(
        replace(args, work_id=state.work_id, expected_revision=state.revision),
        plugin=plugin(resumed_calls),
    ).run()
    resumed_report = json.loads(resumed.selection.read_text())
    assert not resumed.internal_failure, resumed_report["internal_failure"]
    labels = [row[0] for row in resumed_calls]
    assert "p0" not in labels and "retry" not in labels
    final_state = WorkRuntime(args.workdir, worktree_root=args.worktree_root).read_work(state.work_id)
    final = final_state.advisory[value.spec.progress_key]
    saved = final["unchanged_draft_retry"]
    assert saved["status"] == "finished" and saved["ran"] is True
    assert saved["original_p0"] == original_p0
    assert saved["retry_p0"]["candidate_checkpoint"] == final_state.candidate.checkpoint
    assert saved["retry_p0"]["candidate_tree"] == final_state.candidate.tree
    assert final["stages"]["p0"]["candidate_checkpoint"] == final_state.candidate.checkpoint
    assert (args.output / saved["original_p0_receipt"]).is_file()


def test_opt_out_preserves_historical_frozen_input_bytes(tmp_path, git_repo_factory):
    args = trial(tmp_path, git_repo_factory)
    controller = LongHorizonBenchmark(args, plugin=plugin([]))
    frozen = controller._frozen_input(TASK.encode(), args.output)
    assert "retry_unchanged_draft" not in frozen
    opted_in = LongHorizonBenchmark(
        replace(args, retry_unchanged_draft=True), plugin=plugin([])
    )._frozen_input(TASK.encode(), args.output)
    assert opted_in["retry_unchanged_draft"] is True


@pytest.mark.asyncio
async def test_opt_in_runs_one_extra_draft_and_keeps_the_original_p0_receipt(tmp_path, git_repo_factory):
    args, calls = replace(trial(tmp_path, git_repo_factory), retry_unchanged_draft=True), []
    outcome, report, value = await run(
        args, calls, retry_writes={"memory.db": "task-owned memory\n"}
    )
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and labels.count("retry") == 1
    assert labels.index("p0") < labels.index("retry") < labels.index("clarify") < labels.index("review")
    assert [row["purpose"] for row in report["budget"]["calls"] if row["purpose"] == "implementation"] == [
        "implementation",
        "implementation",
    ]

    long_horizon = progress(report, value)
    assert long_horizon["phase"] == "first_review_done"
    assert long_horizon["p0"]["status"] == "completed"
    s0, p0 = long_horizon["stages"]["s0"], long_horizon["stages"]["p0"]
    assert s0["candidate_tree"] != p0["candidate_tree"]
    assert (args.output / p0["snapshot"] / "view" / "memory.db").read_text() == "task-owned memory\n"

    marker = marker_of(args, report, value)
    assert marker["status"] == "finished"
    assert marker["continuation"] == "unchanged_draft_retry"
    assert marker["changed"] is True and marker["ran"] is True
    assert marker["original_p0"]["candidate_tree"] == s0["candidate_tree"]
    assert marker["original_p0"]["export"] != p0["export"]
    original_receipt = args.output / marker["original_p0_receipt"]
    assert original_receipt.is_file()
    assert hashlib.sha256(original_receipt.read_bytes()).hexdigest() == marker["original_p0_receipt_sha256"]
    assert json.loads(original_receipt.read_text())["tree"] == s0["candidate_tree"]
    original_view = args.output / marker["original_p0"]["snapshot"] / "view"
    assert not (original_view / "memory.db").exists()


@pytest.mark.parametrize(("profile", "opt_in"), [("Code", False), ("Doc", True)])
@pytest.mark.asyncio
async def test_default_off_and_non_code_read_only_do_not_retry(
    tmp_path, git_repo_factory, profile, opt_in
):
    args = replace(
        trial(tmp_path, git_repo_factory),
        profile_name=profile,
        retry_unchanged_draft=opt_in,
        max_role_calls=2,
    )
    calls = []
    outcome, report, value = await run(args, calls)
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1
    assert "retry" not in labels
    assert marker_of(args, report, value) is None


@pytest.mark.asyncio
async def test_changed_first_candidate_is_not_retried(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=2
    ), []
    outcome, report, value = await run(args, calls, p0_writes={"feature.txt": "implemented\n"})
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and "retry" not in labels
    long_horizon = progress(report, value)
    assert long_horizon["stages"]["p0"]["candidate_tree"] != long_horizon["stages"]["s0"]["candidate_tree"]
    assert marker_of(args, report, value) is None


@pytest.mark.asyncio
async def test_failed_first_draft_is_not_retried(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=2
    ), []
    outcome, report, value = await run(args, calls, p0_status="error")
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and "retry" not in labels
    assert progress(report, value)["p0"]["status"] == "error"
    assert marker_of(args, report, value) is None


@pytest.mark.asyncio
async def test_passing_s0_and_p0_public_check_blocks_the_retry(tmp_path, git_repo_factory, monkeypatch):
    async def stop_after_retry_check(*args, **kwargs):
        raise ClarificationBudgetExhausted("fixture stop after the pre-clarification decision")

    monkeypatch.setattr("jiuwenswarm.lh.suite.prepare_suite", stop_after_retry_check)
    args = replace(
        trial(tmp_path, git_repo_factory),
        workflow="suite",
        control_profile="bounded",
        verify_command=baseline_verification(),
        retry_unchanged_draft=True,
        max_role_calls=6,
    )
    calls = []
    outcome, report, value = await run(args, calls)
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and "retry" not in labels
    long_horizon = progress(report, value)
    assert long_horizon["stages"]["p0"]["candidate_tree"] == long_horizon["stages"]["s0"]["candidate_tree"]
    state = state_of(args, report)
    assert state.verification is not None and state.verification.status == "passed"
    assert marker_of(args, report, value) is None


@pytest.mark.asyncio
async def test_empty_second_pass_continues_clarification_once(tmp_path, git_repo_factory):
    args, calls = replace(trial(tmp_path, git_repo_factory), retry_unchanged_draft=True), []
    outcome, report, value = await run(args, calls)
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and labels.count("retry") == 1
    assert "clarify" in labels and labels.index("retry") < labels.index("clarify")
    long_horizon = progress(report, value)
    assert long_horizon["stages"]["p0"]["candidate_tree"] == long_horizon["stages"]["s0"]["candidate_tree"]
    marker = marker_of(args, report, value)
    assert marker["status"] == "finished" and marker["changed"] is False and marker["ran"] is True


@pytest.mark.asyncio
async def test_role_cap_is_never_bypassed_for_the_extra_draft(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and "retry" not in labels
    assert marker_of(args, report, value) is None
    assert report["budget"]["role_calls"] == 1


@pytest.mark.asyncio
async def test_active_cutoff_blocks_the_extra_draft(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory),
        retry_unchanged_draft=True,
        cutoff_at_unix=time.time() - 1,
        max_role_calls=2,
    ), []
    outcome, report, value = await run(args, calls)
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and "retry" not in labels
    assert marker_of(args, report, value) is None


@pytest.mark.asyncio
async def test_resume_of_finished_retry_does_not_call_the_worker_again(tmp_path, git_repo_factory):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=3
    ), []
    outcome, report, value = await run(args, calls, retry_writes={"memory.db": "task-owned\n"})
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels.count("p0") == 1 and labels.count("retry") == 1
    marker = marker_of(args, report, value)
    assert marker["status"] == "finished"

    resumed_calls = []
    resumed = await LongHorizonBenchmark(
        replace(args, work_id=report["work_id"], expected_revision=report["revision"]),
        plugin=plugin(resumed_calls),
    ).run()
    resumed_report = json.loads(resumed.selection.read_text())
    assert not resumed.internal_failure, resumed_report["internal_failure"]
    assert not [row for row in resumed_calls if row[0] in ("p0", "retry")]
    assert marker_of(args, resumed_report, value)["status"] == "finished"


@pytest.mark.parametrize("phase", ["p0_saved", "p0_started"])
@pytest.mark.asyncio
async def test_resumed_admitted_marker_fails_closed_without_a_worker_call(
    tmp_path, git_repo_factory, phase
):
    args, calls = replace(
        trial(tmp_path, git_repo_factory), retry_unchanged_draft=True, max_role_calls=1
    ), []
    outcome, report, value = await run(args, calls)
    assert not outcome.internal_failure, report["internal_failure"]
    runtime = WorkRuntime(args.workdir, worktree_root=args.worktree_root)
    state = runtime.read_work(report["work_id"])
    raw = state.advisory[value.spec.progress_key]
    p0 = raw["stages"]["p0"]
    raw["phase"] = phase
    raw["unchanged_draft_retry"] = {
        "schema": "long-horizon/unchanged-draft-retry/v1",
        "status": "admitted",
        "admission_id": "interrupted-fixture",
        "candidate_tree": p0["candidate_tree"],
        "original_p0": p0,
        "original_p0_receipt": p0["export"],
        "original_p0_receipt_sha256": p0["export_sha256"],
    }
    state = runtime.update_advisory(
        state.work_id,
        expected_revision=state.revision,
        advisory={**state.advisory, value.spec.progress_key: raw},
    )

    resumed_calls = []
    resumed = await LongHorizonBenchmark(
        replace(args, work_id=state.work_id, expected_revision=state.revision),
        plugin=plugin(resumed_calls),
    ).run()
    assert resumed.internal_failure
    assert not resumed_calls
    assert resumed.stop_reason == "not_auto_resumable"


JOB_EXTRA_ARGS = "--lh --host-timeout-seconds 10560 --retry-unchanged-draft"
RETRY_SOURCE = "PRODUCTION_VALUE = 'new known source'\n"


async def stop_after_retry(*_args, **_kwargs):
    raise ClarificationBudgetExhausted("fixture stop after the extra draft")


@pytest.mark.asyncio
async def test_suite_default_retry_produces_a_changed_candidate_and_keeps_original_p0(
    tmp_path, git_repo_factory, monkeypatch
):
    monkeypatch.setattr("jiuwenswarm.lh.suite.prepare_suite", stop_after_retry)
    args = replace(
        trial(tmp_path, git_repo_factory),
        workflow="suite",
        control_profile="legacy",
        retry_unchanged_draft=True,
        max_role_calls=3,
    )
    calls = []
    outcome, report, value = await run(
        args, calls, retry_writes={"src/production.py": RETRY_SOURCE}
    )
    labels = [row[0] for row in calls]
    assert not outcome.internal_failure, report["internal_failure"]
    assert labels == ["p0", "retry"]
    assert [
        row["purpose"] for row in report["budget"]["calls"]
        if row["purpose"] == "implementation"
    ] == ["implementation", "implementation"]
    long_horizon = progress(report, value)
    s0, p0 = long_horizon["stages"]["s0"], long_horizon["stages"]["p0"]
    marker = marker_of(args, report, value)
    assert marker["status"] == "finished" and marker["ran"] is True and marker["changed"] is True
    assert marker["original_p0_progress"]["status"] == "completed"
    assert marker["original_p0_progress"]["executed"] is True
    assert marker["original_p0"]["candidate_tree"] == s0["candidate_tree"]
    assert marker["retry_tree"] == p0["candidate_tree"] != s0["candidate_tree"]
    view = args.output / p0["snapshot"] / "view" / "src" / "production.py"
    assert view.read_text() == RETRY_SOURCE


@pytest.mark.asyncio
async def test_job_extra_args_route_to_suite_default_with_host_budget_and_publish(
    tmp_path, git_repo_factory, monkeypatch
):
    monkeypatch.setattr("jiuwenswarm.lh.suite.prepare_suite", stop_after_retry)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_default_worker_bin", lambda: tmp_path / "jiuwenswarm-process")
    monkeypatch.setattr(cli, "_default_config_template", lambda: tmp_path / "config.yaml")
    monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)

    repo = git_repo_factory(tmp_path / "repo")
    source = _doc(tmp_path, repo, timeout=None, name="request.json")
    monkeypatch.setenv("JIUWENSWARM_EXTRA_ARGS", JOB_EXTRA_ARGS)
    argv = shlex.split(os.environ["JIUWENSWARM_EXTRA_ARGS"])
    assert argv == ["--lh", "--host-timeout-seconds", "10560", "--retry-unchanged-draft"]
    has_lh, remaining = split_lh_flag(argv)
    run_json_arg, inner = find_run_json(["--run-json", str(source), *remaining])
    assert has_lh and run_json_arg == str(source)
    assert inner == ["--host-timeout-seconds", "10560", "--retry-unchanged-draft"]

    calls, captured = [], []
    original_factory = cli.arguments_from_namespace

    def capture(options):
        value = original_factory(options)
        captured.append(value)
        return value

    monkeypatch.setattr(cli, "arguments_from_namespace", capture)
    monkeypatch.setattr(
        cli,
        "load_plugin",
        lambda options: plugin(calls, retry_writes={"src/production.py": RETRY_SOURCE}),
    )
    stream = io.StringIO()
    result = await run_lh_document(
        str(source), inner, OneShotWriter(stream, request_id="job-retry")
    )
    records = _records(stream)
    enabled, finished = _enabled(records), _finished(records)
    assert result.exit_code == 0
    assert enabled["argv"] == inner
    assert (enabled["workflow"], enabled["control_profile"]) == ("suite", "legacy")
    assert enabled["budget_seconds"] == pytest.approx(10_530.0, abs=1e-3)
    assert enabled["hard_deadline_source"] == "host_timeout"
    args = captured[-1]
    assert type(args.retry_unchanged_draft) is bool and args.retry_unchanged_draft is True
    assert (args.workflow, args.control_profile) == ("suite", "legacy")
    assert args.external_live_workdir is None and args.external_prompt_verbatim is None
    assert args.budget_seconds == pytest.approx(10_530.0, abs=1e-3)
    assert [row[0] for row in calls] == ["p0", "retry"]
    assert (repo / "src" / "production.py").read_text() == RETRY_SOURCE
    assert finished["apply_error"] is None
    assert finished["applied_files"] == ["src/production.py"]
    report = json.loads(Path(finished["outcome"]["selection"]).read_text())
    s0, p0 = report["long_horizon"]["stages"]["s0"], report["long_horizon"]["stages"]["p0"]
    assert report["long_horizon"]["p0"]["status"] == "completed"
    assert p0["candidate_tree"] != s0["candidate_tree"]
