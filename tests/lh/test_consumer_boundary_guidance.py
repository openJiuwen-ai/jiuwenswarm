# Copyright (c) 2026 Chrys. All rights reserved.

"""Consumer-boundary guidance must reach real Worker and Reviewer prompts."""

from __future__ import annotations

import json

import pytest

from test_portable_flow import plugin as benchmark_plugin
from test_portable_flow import trial as benchmark_trial
from test_suite_flow import plugin as suite_plugin
from test_suite_flow import trial as suite_trial

from jiuwenswarm.lh import LongHorizonBenchmark
from jiuwenswarm.lh.generalization_check import (
    GENERALIZATION_CHECK_GUIDANCE_VERSION,
    audit_generalization_check_guidance,
    reviewer_generalization_check_guidance,
    worker_generalization_check_guidance,
)
from jiuwenswarm.pact_core.runtime import WorkRuntime


def _assert_prompt_binding(calls) -> None:
    worker_guidance = worker_generalization_check_guidance()
    reviewer_guidance = reviewer_generalization_check_guidance()

    p0 = calls[0]
    assert p0[0] == "worker" and "Implement the fixed benchmark task" in p0[1]
    assert worker_guidance in p0[1]
    assert reviewer_guidance not in p0[1]

    reviewer_prompts = [
        prompt for role, prompt in calls if role == "reviewer" and "# PACT Work Review" in prompt
    ]
    assert reviewer_prompts
    for prompt in reviewer_prompts:
        assert reviewer_guidance in prompt
        assert worker_guidance not in prompt


def test_consumer_boundary_guidance_is_generic_scoped_and_versioned():
    worker = worker_generalization_check_guidance()
    reviewer = reviewer_generalization_check_guidance()

    assert GENERALIZATION_CHECK_GUIDANCE_VERSION == "generalization-self-check/v2"
    assert audit_generalization_check_guidance() == reviewer
    for text in (worker, reviewer):
        assert "existing consumer or caller" in text
        assert "public entry point" in text
        assert "command" in text and "expected" in text and "observed" in text
        assert "multiple callers" in text and "empty input" in text
        assert "before/after state" in text
        assert "the task has a relevant" in text
    assert "self-test can repeat the same wrong" in worker
    assert "same wrong new helper or contract" in reviewer
    assert "blocking" in reviewer
    assert "## Generalization self-check" in worker and "## Novel-input generalization gate" in reviewer


@pytest.mark.asyncio
async def test_default_suite_legacy_prompts_bind_consumer_boundary_guidance(tmp_path, git_repo_factory):
    args, calls = suite_trial(tmp_path, git_repo_factory), []
    outcome = await LongHorizonBenchmark(args, plugin=suite_plugin(calls)).run()
    report = json.loads(outcome.selection.read_text())

    assert not outcome.internal_failure, report["internal_failure"]
    assert report["internal_accepted"] and report["delivered"]
    _assert_prompt_binding([(label, prompt) for label, _, prompt in calls])
    state = WorkRuntime(args.workdir).read_work(outcome.work_id)
    frozen = state.advisory["third-agent_long_horizon_benchmark"]
    assert frozen["generalization_check_guidance"] == GENERALIZATION_CHECK_GUIDANCE_VERSION


@pytest.mark.asyncio
async def test_benchmark_mode_prompts_bind_consumer_boundary_guidance(tmp_path, git_repo_factory):
    args, calls = benchmark_trial(tmp_path, git_repo_factory), []
    outcome = await LongHorizonBenchmark(args, plugin=benchmark_plugin(calls)).run()
    report = json.loads(outcome.selection.read_text())

    assert not outcome.internal_failure, report["internal_failure"]
    assert report["internal_accepted"] and report["delivered"]
    _assert_prompt_binding([(role, prompt) for role, prompt, _ in calls])
