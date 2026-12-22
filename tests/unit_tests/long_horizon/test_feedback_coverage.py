# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A passing subset may be extended only with independently approved evidence."""

from __future__ import annotations

import asyncio
import json
import subprocess
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jiuwenswarm.long_horizon.errors import LongHorizonHostError
from jiuwenswarm.long_horizon.flow import feedback_coverage as coverage
from jiuwenswarm.long_horizon.flow.feedback_policy import observe
from jiuwenswarm.long_horizon.flow.feedback_routing import _inputs
from jiuwenswarm.long_horizon.host.checks import CheckResult, CheckSpec, Verification, checks_digest
from jiuwenswarm.long_horizon.host.scope import POLICY_READ_ONLY

_TAG = "pact-coverage-counterexample"
_NEW = {"criterion_id": "overflow", "command": "test -f overflow.py", "observation": "Handle long rows."}


def _block(data, *, review=False):
    tag = _TAG + ("-review" if review else "")
    return f"<{tag}>{json.dumps(data)}</{tag}>"


def _approve(proposal):
    return _block(coverage._verifier(proposal["criterion_id"], proposal["command"].strip()), review=True)


@pytest.fixture
def run(tmp_path):
    check = CheckSpec("suite-ac1-check1", "test -f feature.py", requirement="Export rows")
    criteria = [
        {"id": "export", "text": "Export every row."},
        {"id": "overflow", "text": "Handle long rows."},
        {"id": "duration", "text": "Total work stays within the 120-minute local smoke constraint."},
        {"id": "offline", "text": "All work is performed offline."},
    ]
    return SimpleNamespace(
        latest=SimpleNamespace(commit="commit", tree="tree"),
        contract={"goal": check.requirement, "acceptance_criteria": criteria},
        public_review={
            "complete": False,
            "criteria": {
                "export": {"status": "reviewed", "reason": "", "checks": [
                    {"id": "ac1-check1", "command": check.command, "target_ac_ids": ["export"], "rationale": "rows"},
                ]},
                "overflow": {"status": "failed", "reason": "missing a method", "checks": []},
                "duration": {"status": "failed", "reason": "No timing evidence", "checks": []},
                "offline": {"status": "unverified", "reason": "no_task_network_policy", "checks": []},
            },
            "evidence_plan": [{"id": "offline", "kind": "process", "code_text": ""}],
        },
        checks=[check], ctx=object(), ws=SimpleNamespace(s0_view=lambda: tmp_path),
        windows=SimpleNamespace(soft_remaining=lambda: 600), language="en",
        task=" ".join(c["text"] for c in criteria),
    )


def _observation(run):
    rows = [
        CheckResult(c.name, c.command, c.fingerprint(), "passed", 0, "", "", 1.0)
        for c in run.checks if c.disposition != "suspended"
    ]
    batch = Verification("p0", "tree", checks_digest(run.checks), "passed", rows, started_at=1.0,
                         duration_seconds=5.0, candidate_commit="commit")
    return observe([batch])


def _script(monkeypatch, *replies):
    calls = []

    async def agent(ctx, **kwargs):
        calls.append(kwargs)
        reply = replies[len(calls) - 1]
        if isinstance(reply, BaseException):
            raise reply
        return reply, None

    monkeypatch.setattr(coverage, "scoped_agent", agent)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_a_new_check_stays_pending_and_never_changes_public_review(run, language, monkeypatch):
    run.language = language
    run.checks.append(CheckSpec("suite-ac2-check101", "test -f retired.py", disposition="suspended"))
    original = deepcopy(run.public_review)
    marker = {}
    measured = _observation(run)
    calls = _script(monkeypatch, _block([_NEW]), _approve(_NEW))

    assert await coverage.extend_coverage(run, measured, marker)
    assert run.public_review == original
    assert [c["stage"] for c in calls] == ["public-coverage-counterexample", "public-coverage-counterexample-review"]
    assert all(c["root"] == run.ws.s0_view() and c["policy"] == POLICY_READ_ONLY for c in calls)
    assert all(0 < c["timeout"] <= 590 for c in calls)
    assert ("核对" if language == "cn" else "Look for") in calls[0]["prompt"]
    added = run.checks[-1]
    assert (added.name, added.command, added.disposition) == ("suite-ac2-check102", _NEW["command"], "pending")
    assert marker["coverage"]["registered"] == [added.name]
    assert marker["coverage"]["reviews"][0]["status"] == "approved"
    assert _inputs(run, marker)[added.name]["criterion_id"] == "overflow"
    assert checks_digest(run.checks) != measured["check_scope"]
    assert not await coverage.extend_coverage(run, _observation(run), marker)
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    _block({"status": "ready"}, review=True),
    _block({"schema": "jiuwenswarm/pact-public-verification/v1", "status": "unavailable",
            "reason": "not observable", "checks": []}, review=True),
    _approve({**_NEW, "command": "test -f other.py"}),
    _approve({**_NEW, "criterion_id": "export"}),
    _approve(_NEW) * 2,
    None,
    ValueError("optional call failed"),
])
async def test_no_authority_without_an_independent_byte_matching_approval(run, reply, monkeypatch):
    marker = {}
    calls = _script(monkeypatch, _block([_NEW]), reply)
    assert not await coverage.extend_coverage(run, _observation(run), marker)
    assert len(calls) == 2 and len(run.checks) == 1
    assert marker["coverage"]["status"] == "not_approved"
    assert "overflow" in marker["coverage"]["uncovered_criteria"]
    assert not marker["coverage"]["criteria"]


@pytest.mark.asyncio
async def test_proposals_are_filtered_before_review(run, monkeypatch):
    proposals = [
        {**_NEW, "criterion_id": "duration", "observation": run.contract["acceptance_criteria"][2]["text"]},
        {**_NEW, "criterion_id": "offline", "observation": "All work is performed offline."},
        {**_NEW, "observation": "long rows"},
        {**_NEW, "uses_criterion_ids": ["export"]},
        {**_NEW, "command": "test -f feature.py"},
        {**_NEW, "command": "pytest tests/test_large.py"},
        {**_NEW, "command": "true"},
        {**_NEW, "command": "test -f a || true"},
        {**_NEW, "command": "test -f '"},
        None,
    ]
    marker = {}
    calls = _script(monkeypatch, _block(proposals))
    assert not await coverage.extend_coverage(run, _observation(run), marker)
    assert len(calls) == 1 and len(run.checks) == 1
    refusals = marker["coverage"]["refusals"]
    assert len(refusals) == len(proposals)
    assert {"not_grounded", "duplicate_command", "references_public_tests"} <= {r["reason"] for r in refusals}


@pytest.mark.asyncio
async def test_reviewed_criterion_can_gain_one_independent_observation_without_execution(run, monkeypatch, tmp_path):
    invoked = []
    execute = subprocess.run

    def parse_only(argv, **kwargs):
        invoked.append(argv)
        return execute(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", parse_only)
    artifact = tmp_path / "must-not-exist"
    row = {"criterion_id": "export", "observation": "Export every row",
           "command": f"  set -o pipefail\ntest -f {artifact}  "}
    calls = _script(monkeypatch, _block([row, {**row, "command": "test -f row.py"}]), _approve(row))
    marker = {}
    assert await coverage.extend_coverage(run, _observation(run), marker)
    assert len(calls) == 2 and len(run.checks) == 2
    assert run.checks[-1].command == coverage.suite_shell_command(row["command"].strip())
    assert marker["coverage"]["refusals"][0]["reason"] == "repeated_criterion"
    assert _inputs(run, marker)[run.checks[-1].name]["criterion_id"] == "export"
    assert all(command[1:3] == ["-n", "-c"] for command in invoked)
    assert not artifact.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["complete", "drift", "command", "incomplete", "failed", "deadline", "asked"])
async def test_ineligible_or_exhausted_calls_do_not_ask(run, case, monkeypatch):
    marker = {}
    observation = _observation(run)
    if case == "complete":
        run.public_review["complete"] = True
    if case == "drift":
        run.latest.commit = "new"
    if case == "command":
        run.checks[0] = replace(run.checks[0], command="test -f new.py")
    if case == "incomplete":
        observation["runs"] = []
    if case == "failed":
        observation["checks"][run.checks[0].name]["class"] = "not_run"
    if case == "deadline":
        run.windows.soft_remaining = lambda: 3.0
    if case == "asked":
        marker["coverage"] = {"status": "sound"}
    calls = _script(monkeypatch)
    assert not await coverage.extend_coverage(run, observation, marker)
    assert not calls and len(run.checks) == 1
    if case == "deadline":
        assert marker["coverage"]["status"] == "not_admitted"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [asyncio.CancelledError(), LongHorizonHostError("project moved", code="drift")])
async def test_coverage_propagates_cancellation_and_integrity_failures(run, monkeypatch, error):
    _script(monkeypatch, _block([_NEW]), error)
    with pytest.raises(type(error)):
        await coverage.extend_coverage(run, _observation(run), {})
    assert len(run.checks) == 1


@pytest.mark.asyncio
async def test_budget_spent_in_the_audit_does_not_expand_the_check_scope(run, monkeypatch):
    remaining = iter([600.0, 500.0, 3.0])
    run.windows.soft_remaining = lambda: next(remaining)
    calls = _script(monkeypatch, _block([_NEW]), _approve(_NEW))
    marker = {}
    assert not await coverage.extend_coverage(run, _observation(run), marker)
    assert len(calls) == 2 and len(run.checks) == 1
    assert marker["coverage"]["status"] == "not_admitted"
    assert not marker["coverage"]["registered"] and not marker["coverage"]["criteria"]


@pytest.mark.asyncio
async def test_interrupt_during_second_audit_cannot_publish_an_unregistered_first_check(run, monkeypatch):
    second = {"criterion_id": "export", "observation": "Export every row", "command": "test -f other.py"}
    _script(monkeypatch, _block([_NEW, second]), _approve(_NEW), asyncio.CancelledError())
    marker = {}
    with pytest.raises(asyncio.CancelledError):
        await coverage.extend_coverage(run, _observation(run), marker)
    assert not marker["coverage"]["registered"] and not marker["coverage"]["criteria"]
    assert len(run.checks) == 1
