# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A correction may change a derived method, never its approval or the user's checks."""

from __future__ import annotations

import json

import pytest

from jiuwenswarm.long_horizon.flow.loop import ReviewRecord, apply_review_checks, register_proposals
from jiuwenswarm.long_horizon.host.checks import CheckSpec, checks_digest
from tests.unit_tests.long_horizon.test_process_evidence import _run


def _proposal(command="test-runner", **kwargs):
    row = {"name": " tests ", "requirement": " Run the suite. ", "command": command, **kwargs}
    return "<pact-checks>" + json.dumps([row]) + "</pact-checks>"


def _review(run, version, text="", action="admit"):
    decision = {"name": "tests", "version": version, "action": action, "reason": "Runner format changed"}
    body = "<pact-check-decisions>" + json.dumps([decision]) + "</pact-check-decisions>" + text
    apply_review_checks(run, ReviewRecord("feedback", "p1", "tree", "diagnostic", body, True))


@pytest.mark.parametrize("version", [True, False, 0, -1, 1.0, "1", None, 2])
def test_invalid_or_skipped_initial_version_discards_the_row(tmp_path, version):
    run = _run(tmp_path)
    register_proposals(run, _proposal(version=version), source="role")
    assert not run.checks and run.handoff_diagnostics


@pytest.mark.parametrize("version", [1, 3])
def test_old_or_future_revision_cannot_replace_a_different_definition(tmp_path, version):
    run = _run(tmp_path)
    original = CheckSpec("tests", "old", "Run the suite.", disposition="admitted")
    run.checks = [original]
    register_proposals(run, _proposal(version=version), source="role")
    assert run.checks == [original] and run.handoff_diagnostics


@pytest.mark.parametrize("fields", [{}, {"version": 2}])
def test_corrected_check_invalidates_prior_verification_and_stays_pending(tmp_path, fields):
    run = _run(tmp_path)
    run.checks = [CheckSpec("tests", "old", "Run the suite.", disposition="admitted")]
    before = checks_digest(run.checks)
    _review(run, 2, _proposal(**fields))
    assert run.checks == [CheckSpec("tests", "test-runner", "Run the suite.", "role", "pending", 2)]
    assert checks_digest(run.checks) != before
    _review(run, 1)
    assert run.checks[0].disposition == "pending"
    _review(run, 2)
    assert run.checks[0].disposition == "admitted"


def test_new_proposal_cannot_approve_itself_or_bump_an_identical_definition(tmp_path):
    run = _run(tmp_path)
    _review(run, 1, _proposal(version=1))
    assert run.checks == [CheckSpec("tests", "test-runner", "Run the suite.", "role")]
    _review(run, True)
    assert run.checks[0].disposition == "pending"
    _review(run, 1)
    approved = run.checks[0]
    for fields in ({}, {"version": 1}, {"version": 2}):
        register_proposals(run, _proposal(**fields), source="role")
        assert run.checks == [approved] and approved.disposition == "admitted"
    assert "version" in run.handoff_diagnostics[-1].lower()


def test_supplied_method_cannot_be_rewritten_or_suspended(tmp_path):
    run = _run(tmp_path)
    supplied = CheckSpec("tests", "original", "Run the suite.", "supplied", "admitted")
    run.checks = [supplied]
    _review(run, 1, _proposal(version=2), "suspend")
    register_proposals(run, _proposal(), source="role")
    assert run.checks == [supplied] and run.handoff_diagnostics
