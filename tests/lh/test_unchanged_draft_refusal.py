# Copyright (c) 2026 Chrys. All rights reserved.

"""A refused extra draft must leave the original sealed P0 as the active candidate."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from unittest.mock import patch

import pytest
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.lh import LongHorizonBenchmark

from tests.lh.test_unchanged_draft_retry import plugin, run, state_of, trial


def _stop_at_refusal_boundary(
    self, runtime, output, turn_root, store, budget, window, task_text, resolved, state
):
    """Keep the durable refusal boundary observable before ordinary clarification."""
    return state


@pytest.mark.asyncio
async def test_refused_extra_draft_preserves_p0_and_resume_does_not_repeat_it(
    tmp_path, git_repo_factory, monkeypatch
):
    args = replace(trial(tmp_path, git_repo_factory), retry_unchanged_draft=True)
    calls = []
    implementation_attempts = {"count": 0}
    start_call = BenchBudget.start_call

    def refuse_second_implementation(self, request, *, adapter_id, purpose, deadline):
        if purpose == "implementation":
            implementation_attempts["count"] += 1
            if implementation_attempts["count"] == 2:
                return None, 0.0, "window_budget_exhausted"
        return start_call(
            self, request, adapter_id=adapter_id, purpose=purpose, deadline=deadline
        )

    original_clarify = LongHorizonBenchmark._clarify
    monkeypatch.setattr(LongHorizonBenchmark, "_clarify", _stop_at_refusal_boundary)
    with patch.object(BenchBudget, "start_call", refuse_second_implementation):
        outcome, report, value = await run(args, calls)

    assert not outcome.internal_failure, report["internal_failure"]
    assert implementation_attempts["count"] == 2
    # The second budget admission was refused before the worker adapter saw it.
    assert [row[0] for row in calls] == ["p0"]

    state = state_of(args, report)
    progress = state.advisory[value.spec.progress_key]
    assert progress["phase"] == "p0_saved"
    p0 = progress["p0"]
    assert p0["status"] == "completed"
    assert p0["executed"] is True and p0["stopped"] is None

    marker = progress["unchanged_draft_retry"]
    assert marker["status"] == "refused"
    assert marker["ran"] is False and marker["retry_p0"] is None
    assert marker["changed"] is False
    assert marker["retry_tree"] == state.candidate.tree
    assert marker["refused_reason"] == "window_budget_exhausted"
    assert marker["original_p0_progress"]["status"] == "completed"

    # The actual active candidate, sealed P0 record and receipt are unchanged.
    assert progress["stages"]["p0"] == marker["original_p0"]
    assert marker["original_p0_receipt"] == progress["stages"]["p0"]["export"]
    assert marker["original_p0"]["candidate_checkpoint"] == state.candidate.checkpoint
    assert marker["original_p0"]["candidate_tree"] == state.candidate.tree
    receipt = args.output / marker["original_p0_receipt"]
    assert receipt.is_file()
    assert (
        hashlib.sha256(receipt.read_bytes()).hexdigest()
        == marker["original_p0_receipt_sha256"]
    )

    # Restore the ordinary flow for the explicit resume.
    monkeypatch.setattr(LongHorizonBenchmark, "_clarify", original_clarify)
    resumed_calls = []
    resumed = await LongHorizonBenchmark(
        replace(args, work_id=report["work_id"], expected_revision=report["revision"]),
        plugin=plugin(resumed_calls),
    ).run()
    resumed_report = json.loads(resumed.selection.read_text())
    assert not resumed.internal_failure, resumed_report["internal_failure"]
    assert not [row for row in resumed_calls if row[0] in ("p0", "retry")]
