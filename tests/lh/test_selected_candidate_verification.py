# Copyright (c) 2026 Chrys. All rights reserved.

"""The published public proof must describe the full exported candidate.

These tests use the real GenericPlugin benchmark path for a normal report and
real Core candidate/verification/export operations for the historical receipt
cases. They deliberately do not reimplement selection, export or check policy.
"""

from __future__ import annotations

import json
import shlex
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.lh.candidate_gate import PublicCandidateGate
from jiuwenswarm.lh.checkpoint_guard import sha256_file
from jiuwenswarm.lh.controller import BenchmarkArguments, LongHorizonBenchmark
from jiuwenswarm.pact_core.runtime import AcceptancePolicy, WorkRuntime
from jiuwenswarm.pact_core.runtime.export import LatestCandidateExport

from test_control_regressions import BAD, GOOD, VERIFY, FixturePlugin, repository

CANDIDATE_KEYS = {"work_id", "artifact", "checkpoint", "tree"}
PUBLIC_VERIFICATION_KEYS = {
    "artifact",
    "candidate",
    "status",
    "command",
    "exit_code",
    "stdout_tail",
    "stderr_tail",
    "check_results",
}


def _controller(tmp_path: Path) -> LongHorizonBenchmark:
    """Build a real controller whose candidate and verification values stay real."""
    root = tmp_path / "controller"
    root.mkdir()
    repo = repository(root, GOOD)
    task = root / "instruction.txt"
    task.write_text("Implement calculate correctly; preserve original requirements.")
    args = BenchmarkArguments(
        task=task,
        workdir=repo,
        output=root / "output",
        task_id="selected-candidate-task",
        trial_id="selected-candidate-trial",
        budget_seconds=120,
        turn_timeout_seconds=120,
        budget_started_at_unix=time.time(),
    )
    return LongHorizonBenchmark(args, plugin=FixturePlugin({"steps": [], "calls": []}))


async def _run_generic_fixture(tmp_path: Path):
    repo = repository(tmp_path, GOOD)
    task = tmp_path / "instruction.txt"
    task.write_text("Implement calculate correctly; preserve original requirements.")
    state = {"steps": [(BAD, "timeout"), (BAD, "timeout")], "calls": []}
    args = BenchmarkArguments(
        task=task,
        workdir=repo,
        output=tmp_path / "output",
        task_id="fixture",
        trial_id="case",
        budget_seconds=120,
        turn_timeout_seconds=120,
        budget_started_at_unix=time.time(),
        max_turns=2,
        control_profile="bounded",
        verify_command=VERIFY,
        worktree_root=tmp_path / "worktrees",
    )
    controller = LongHorizonBenchmark(args, plugin=FixturePlugin(state))
    localization = {"status": "unavailable", "text": "", "artifacts": []}
    with patch("jiuwenswarm.lh.suite.localize_suite", AsyncMock(return_value=localization)):
        outcome = await controller.run()
    assert outcome.selection is not None
    selection = json.loads(outcome.selection.read_text())
    record = json.loads((outcome.selection.parent / selection["record"]).read_text())
    return selection, record


def _two_real_candidates(tmp_path: Path, git_repo_factory):
    """Pass candidate one, then make and fail a genuinely different candidate two."""
    repo = git_repo_factory(tmp_path / "repo")
    runtime = WorkRuntime(repo, worktree_root=tmp_path / "worktrees")
    command = shlex.join(
        [sys.executable, "-c", "from pathlib import Path; assert Path('value.txt').read_text() == 'one\\n'"]
    )
    work = runtime.create_work(
        request_id="selected-candidate",
        contract={
            "schema": "pact-runtime/goal-contract/v1",
            "goal": "Keep the original value.",
            "acceptance_criteria": [{"id": "value", "text": "value.txt is one"}],
            "non_goals": [],
        },
        policy=AcceptancePolicy(verify_command=command),
    )
    with runtime.begin_execution(work.work_id, expected_revision=work.revision, draft=True) as handle:
        (handle.workdir / "value.txt").write_text("one\n")
        first = runtime.save_candidate(handle, summary="first candidate")
    first = runtime.verify_candidate(first.work_id, expected_revision=first.revision)
    second_unverified = _save_candidate(runtime, first, "two\n", "regressed candidate")
    second = runtime.verify_candidate(second_unverified.work_id, expected_revision=second_unverified.revision)
    assert first.verification is not None and first.verification.status == "passed"
    assert second.verification is not None and second.verification.status == "failed"
    assert first.candidate.tree != second.candidate.tree
    return runtime, first, second_unverified, second


def _save_candidate(runtime: WorkRuntime, state, value: str, summary: str):
    with runtime.begin_execution(state.work_id, expected_revision=state.revision, draft=True) as handle:
        (handle.workdir / "value.txt").write_text(value)
        return runtime.save_candidate(handle, summary=summary)


@pytest.mark.asyncio
async def test_normal_report_binds_full_candidate_and_matching_digest(tmp_path):
    selection, record = await _run_generic_fixture(tmp_path)
    verification = selection["public_verification"]

    assert verification is not None
    assert set(verification) == PUBLIC_VERIFICATION_KEYS
    assert set(verification["candidate"]) == CANDIDATE_KEYS
    assert verification["status"] == "passed"
    assert verification["candidate"] == selection["candidate"]
    assert selection["public_verification_sha256"] == sha256_file(Path(verification["artifact"]))
    assert record["public_verification"] == verification
    assert record["public_verification_sha256"] == selection["public_verification_sha256"]


def test_legacy_retained_pass_is_the_same_json_proof_in_record_and_report(
    tmp_path, git_repo_factory
):
    runtime, first, second_unverified, second = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-legacy"
    output.mkdir()
    controller = _controller(tmp_path)

    evidence: dict[str, object] = {}
    controller._retain_review_quota_passed_candidate(
        runtime, output, second_unverified, evidence, first, "review-quota-entry"
    )
    retained = controller._review_quota_passed_receipt
    first_digest = sha256_file(first.verification.artifact)
    assert retained is not None and retained.candidate == first.candidate
    assert controller._review_quota_passed_verification == first.verification
    assert controller._review_quota_passed_sha256 == first_digest
    assert evidence["delivery_candidate"]["verification_sha256"] == first_digest

    record_path, record = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(retained, ()), {}
    )
    verification = record["public_verification"]
    export = LatestCandidateExport(retained, ())
    report = controller._report(
        state=second_unverified,
        output=output,
        frozen=None,
        record=record,
        record_path=record_path,
        export=export,
        export_status="exported",
        export_error=None,
        final_stage=None,
        budget_snapshot={},
    )
    missing_record = controller._report(
        state=second_unverified,
        output=output,
        frozen=None,
        record=None,
        record_path=None,
        export=export,
        export_status="exported",
        export_error=None,
        final_stage=None,
        budget_snapshot={},
    )

    assert verification is not None
    assert set(verification) == PUBLIC_VERIFICATION_KEYS
    assert set(verification["candidate"]) == CANDIDATE_KEYS
    assert verification["status"] == "passed"
    assert verification["candidate"]["checkpoint"] == first.candidate.checkpoint
    assert verification["candidate"]["tree"] == first.candidate.tree
    assert verification["candidate"]["artifact"] == str(first.candidate.artifact)
    assert verification["artifact"] == str(first.verification.artifact)
    assert record["public_verification_sha256"] == first_digest
    assert report["public_verification"] == verification
    assert report["public_verification_sha256"] == first_digest
    assert missing_record["public_verification"] == verification
    assert missing_record["public_verification_sha256"] == first_digest
    json.dumps(report["public_verification"])
    json.dumps(missing_record["public_verification"])
    # The current Work still fails its own, different check; that proof is not borrowed.
    assert second.verification.status == "failed"
    assert second.verification.candidate == second.candidate
    assert second.candidate.tree != first.candidate.tree


def test_gate_history_finds_an_older_fully_bound_pass_after_a_later_gate(tmp_path, git_repo_factory):
    runtime, first, second_unverified, second = _two_real_candidates(tmp_path, git_repo_factory)
    third = _next_passing_candidate(runtime, second)
    output = tmp_path / "out-gate-history"
    output.mkdir()
    gate = PublicCandidateGate(output / "candidate-gates" / "history.json")
    assert gate.record(first, "p0")
    assert gate.record(third, "p1")
    assert gate.selected is not None and gate.selected[0] == third.candidate
    first_receipt = runtime.export_candidate(first.candidate, output / "exports" / "first")
    controller = _controller(tmp_path)
    controller._gate = gate

    _, record = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(first_receipt, ()), {}
    )

    verification = record["public_verification"]
    assert verification is not None
    assert verification["candidate"]["checkpoint"] == first.candidate.checkpoint
    assert verification["candidate"]["artifact"] == str(first.candidate.artifact)
    assert record["public_verification_sha256"] == sha256_file(first.verification.artifact)


def _next_passing_candidate(runtime: WorkRuntime, state):
    saved = _save_candidate(runtime, state, "one\n", "restored passing candidate")
    passed = runtime.verify_candidate(saved.work_id, expected_revision=saved.revision)
    assert passed.verification is not None and passed.verification.status == "passed"
    return passed


def test_gate_entry_with_a_different_verification_candidate_is_not_borrowed(tmp_path, git_repo_factory):
    runtime, first, second_unverified, second = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-gate-mismatch"
    output.mkdir()
    receipt = runtime.export_candidate(first.candidate, output / "exports" / "first")
    gate = PublicCandidateGate(output / "candidate-gates" / "mismatch.json")
    gate.entries.append(
        (
            first.candidate,
            replace(first.verification, candidate=second.candidate),
            "p0",
            sha256_file(first.verification.artifact),
        )
    )
    controller = _controller(tmp_path)
    controller._gate = gate

    _, record = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(receipt, ()), {}
    )

    assert record["public_verification"] is None
    assert record["public_verification_sha256"] is None


def test_tampered_gate_digest_fails_closed_even_when_state_repeats_the_artifact(
    tmp_path, git_repo_factory
):
    runtime, first, _, _ = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-gate-tampered"
    output.mkdir()
    gate = PublicCandidateGate(output / "candidate-gates" / "tampered.json")
    assert gate.record(first, "p0")
    receipt = runtime.export_candidate(first.candidate, output / "exports" / "first")
    controller = _controller(tmp_path)
    controller._gate = gate
    controller._early_audit_fallback_receipt = receipt
    controller._early_audit_verification = json.loads(json.dumps(asdict(first.verification), default=str))
    first.verification.artifact.write_bytes(first.verification.artifact.read_bytes() + b"\n")

    _, record = controller._record(
        runtime, output, first, LatestCandidateExport(receipt, ()), {}
    )

    assert record["public_verification"] is None
    assert record["public_verification_sha256"] is None


def test_tampered_retained_digest_fails_closed_even_when_state_repeats_the_artifact(
    tmp_path, git_repo_factory
):
    runtime, first, second_unverified, _ = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-retained-tampered"
    output.mkdir()
    controller = _controller(tmp_path)
    evidence: dict[str, object] = {}
    controller._retain_review_quota_passed_candidate(
        runtime, output, second_unverified, evidence, first, "review-quota-entry"
    )
    retained = controller._review_quota_passed_receipt
    assert retained is not None and controller._review_quota_passed_sha256 is not None
    first.verification.artifact.write_bytes(first.verification.artifact.read_bytes() + b"\n")

    _, record = controller._record(
        runtime, output, first, LatestCandidateExport(retained, ()), {}
    )

    assert record["public_verification"] is None
    assert record["public_verification_sha256"] is None


def test_gate_proof_for_a_different_candidate_is_not_attached(tmp_path, git_repo_factory):
    runtime, first, second_unverified, second = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-gate"
    output.mkdir()
    gate = PublicCandidateGate(output / "candidate-gates" / "different.json")
    assert gate.record(first, "p0")
    second_receipt = runtime.export_candidate(second.candidate, output / "exports" / "second")
    controller = _controller(tmp_path)
    controller._gate = gate

    _, record = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(second_receipt, ()), {}
    )

    assert record["public_verification"] is None
    assert record["public_verification_sha256"] is None


def test_early_audit_proof_for_a_different_candidate_is_not_attached(tmp_path, git_repo_factory):
    runtime, first, second_unverified, second = _two_real_candidates(tmp_path, git_repo_factory)
    output = tmp_path / "out-early"
    output.mkdir()
    first_receipt = runtime.export_candidate(first.candidate, output / "exports" / "first")
    controller = _controller(tmp_path)
    controller._early_audit_fallback_receipt = first_receipt
    controller._early_audit_verification = json.loads(json.dumps(asdict(second.verification), default=str))

    _, record = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(first_receipt, ()), {}
    )

    assert record["public_verification"] is None
    assert record["public_verification_sha256"] is None


def test_empty_evidence_and_absent_receipt_yield_no_borrowed_digest(tmp_path, git_repo_factory):
    runtime, first, second_unverified, _ = _two_real_candidates(tmp_path, git_repo_factory)
    controller = _controller(tmp_path)
    output = tmp_path / "out-empty"
    output.mkdir()
    receipt = runtime.export_candidate(first.candidate, output / "exports" / "first")

    _, empty = controller._record(
        runtime, output, second_unverified, LatestCandidateExport(receipt, ()), {}
    )
    assert empty["public_verification"] is None
    assert empty["public_verification_sha256"] is None

    absent_output = tmp_path / "out-absent"
    absent_output.mkdir()
    _, absent = controller._record(
        runtime, absent_output, second_unverified, LatestCandidateExport(None, ()), {}
    )
    assert absent["export"] is None
    assert absent["public_verification"] is None
    assert absent["public_verification_sha256"] is None
