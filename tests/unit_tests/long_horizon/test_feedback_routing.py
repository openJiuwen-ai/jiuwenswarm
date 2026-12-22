# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The partial-review reader can attribute a recorded failure but cannot change its facts."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.long_horizon.clarification.budget import SideCallIntegrityError
from jiuwenswarm.long_horizon.flow import feedback_routing as routing
from jiuwenswarm.long_horizon.flow.feedback_policy import observe
from jiuwenswarm.long_horizon.host.checks import CheckResult, CheckSpec, Verification, checks_digest
from jiuwenswarm.long_horizon.host.scope import POLICY_NONE

_CHECK = "suite-ac1-check1"
_TASK = "The result must be less than nine."
_DERIVED = "The result must be eight."
_OUTPUT = "AssertionError: expected less than nine, got 12"


def _case(count: int = 1):
    raw = [{"id": f"ac1-check{i}", "command": f"python -c 'assert {i} == 0'", "target_ac_ids": ["speed"]}
           for i in range(1, count + 1)]
    run = SimpleNamespace(
        ctx=object(), language="en", task=_TASK, windows=SimpleNamespace(soft_remaining=lambda: 320),
        ws=SimpleNamespace(s0_view=lambda: Path("frozen")),
        contract={"acceptance_criteria": [{"id": "speed", "text": _DERIVED}]},
        public_review={"complete": False, "criteria": {"speed": {"status": "reviewed", "checks": raw}}},
        checks=[CheckSpec("suite-" + item["id"], item["command"]) for item in raw],
    )
    results = [
        CheckResult(check.name, check.command, check.fingerprint(), "failed", 1, "",
                    _OUTPUT if i == 0 else f"AssertionError: failure {i + 1}", 0.1)
        for i, check in enumerate(run.checks)
    ]
    measurements = [
        Verification("p0", "tree", checks_digest(run.checks), "failed", results,
                     started_at=start, duration_seconds=10, candidate_commit="checkpoint")
        for start in (1.0, 12.0)
    ]
    return run, observe(measurements)


def _answer(rows: list[dict]) -> str:
    return "<pact-public-failure-routing>" + json.dumps(rows) + "</pact-public-failure-routing>"


def _row() -> dict:
    return {
        "check": _CHECK, "route": "author_defect", "requirement": _TASK,
        "observation": _OUTPUT, "suggestion": "Reduce the result.", "rationale": "12 exceeds the limit.",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("language,fragment", [("en", "original task"), ("cn", "原始任务")])
async def test_grounded_routing_uses_s0_no_tools_and_never_reasks_the_same_question(monkeypatch, language, fragment):
    run, observation = _case()
    run.language = language
    marker = {}
    original = deepcopy(observation)
    agent = AsyncMock(return_value=(_answer([_row()]), None))
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, marker)
    await routing.route_failures(run, deepcopy(original), marker)
    agent.assert_awaited_once()
    args = agent.await_args.kwargs
    assert args["policy"] == POLICY_NONE and args["root"] == Path("frozen")
    assert args["stage"] == "public-failure-routing" and args["phase"] == "Public checks"
    assert args["timeout"] == 300 and fragment in args["prompt"] and _OUTPUT in args["prompt"]
    assert len(marker["routing"]) == 1
    check = observation["checks"][_CHECK]
    assert check["class"] == "reproduced" and check["routing"]["route"] == "author_defect"
    assert check["runs"] == original["checks"][_CHECK]["runs"]
    assert not run.public_review["complete"]
    original["candidate_tree"] = "new-tree"
    await routing.route_failures(run, original, marker)
    assert agent.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch,expected",
    [
        ({"route": "check_beyond_requirement"}, "method_pending"),
        ({"route": "not_observed"}, "unknown"),
        ({"route": "insufficient_evidence"}, "unknown"),
        ({"route": "passed"}, "unknown"),
        ({"route": []}, "unknown"),
        ({"requirement": "less than nine"}, "unknown"),
        ({"requirement": _DERIVED}, "unknown"),
        ({"observation": "got 12"}, "unknown"),
        ({"check": "unknown"}, "unknown"),
        ({"rationale": ""}, "unknown"),
        ({"suggestion": ""}, "unknown"),
    ],
)
async def test_unproven_failure_is_never_sent_to_author(monkeypatch, patch, expected):
    run, observation = _case()
    agent = AsyncMock(return_value=(_answer([{**_row(), **patch}]), None))
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, {})
    check = observation["checks"][_CHECK]
    assert check["class"] == expected and check["observed_class"] == "reproduced"
    assert all(row["result"] == "failed" for row in check["runs"])


@pytest.mark.asyncio
async def test_routing_bounds_batch_and_cannot_borrow_another_checks_output(monkeypatch):
    run, observation = _case(7)
    reply = _answer([_row(), {**_row(), "check": "suite-ac1-check2"}])
    monkeypatch.setattr(routing, "scoped_agent", AsyncMock(return_value=(reply, None)))
    marker = {}
    await routing.route_failures(run, observation, marker)
    record = marker["routing"][0]
    assert len(record["asked"]) == 6 and record["deferred"] == ["suite-ac1-check7"]
    assert record["refusals"] == [{"check": "suite-ac1-check2", "reason": "observation_not_grounded"}]
    assert observation["checks"][_CHECK]["class"] == "reproduced"
    assert observation["checks"]["suite-ac1-check2"]["class"] == "unknown"
    assert observation["checks"]["suite-ac1-check7"]["class"] == "unknown"


@pytest.mark.asyncio
async def test_only_reviewed_byte_matched_commands_are_eligible_including_coverage(monkeypatch):
    run, observation = _case(3)
    marker = {"coverage": {"criteria": run.public_review.pop("criteria")}}
    marker["coverage"]["criteria"]["speed"]["checks"][1]["command"] = "changed"
    observation["checks"]["suite-ac1-check3"]["runs"][1]["evidence"]["assertion_executed"] = False
    agent = AsyncMock(return_value=(_answer([_row()]), None))
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, marker)
    assert [r["check"] for r in marker["routing"][0]["asked"]] == [_CHECK]
    assert observation["checks"][_CHECK]["class"] == "reproduced"
    assert observation["checks"]["suite-ac1-check2"]["class"] == "unknown"
    assert observation["checks"]["suite-ac1-check3"]["class"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("exception", [TimeoutError, RuntimeError])
async def test_routing_failure_is_cached_without_raw_exception_or_secret(monkeypatch, exception):
    run, observation = _case()
    secret = "private-credential-for-routing"
    monkeypatch.setenv("MY_PRIVATE_KEY", secret)
    run.task += " " + secret
    agent = AsyncMock(side_effect=exception(secret))
    monkeypatch.setattr(routing, "scoped_agent", agent)
    marker = {}
    for _ in range(2):
        await routing.route_failures(run, observation, marker)
    agent.assert_awaited_once()
    assert secret not in agent.await_args.kwargs["prompt"] and secret not in json.dumps(marker)
    assert marker["routing"][0]["status"] == "call_failed"
    assert observation["checks"][_CHECK]["class"] == "unknown"


@pytest.mark.asyncio
async def test_no_time_for_two_fresh_checks_does_not_admit_reader(monkeypatch):
    run, observation = _case()
    run.windows.soft_remaining = lambda: 20
    agent = AsyncMock()
    monkeypatch.setattr(routing, "scoped_agent", agent)
    marker = {}
    await routing.route_failures(run, observation, marker)
    agent.assert_not_awaited()
    assert marker["routing"][0]["status"] == "not_admitted"
    assert observation["checks"][_CHECK]["class"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("exception", [asyncio.CancelledError, SideCallIntegrityError])
async def test_routing_cannot_swallow_an_interrupt_or_integrity_failure(monkeypatch, exception):
    run, observation = _case()
    monkeypatch.setattr(routing, "scoped_agent", AsyncMock(side_effect=exception("stop")))
    with pytest.raises(exception):
        await routing.route_failures(run, observation, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("comparable,expected", [(True, "reproduced"), (False, "unknown")])
async def test_a_derived_obligation_also_needs_a_witnessed_behavior_change(monkeypatch, comparable, expected):
    run, observation = _case()
    observation["checks"][_CHECK]["baseline"] = {
        "result": "passed", "tree": "base", "comparable": comparable, "attribution": "candidate_assertion",
    }
    reply = _answer([{**_row(), "requirement": _DERIVED}])
    monkeypatch.setattr(routing, "scoped_agent", AsyncMock(return_value=(reply, None)))
    await routing.route_failures(run, observation, {})
    check = observation["checks"][_CHECK]
    assert check["class"] == expected
    assert check["routing"]["requirement_source"] == "derived_criterion"


@pytest.mark.asyncio
@pytest.mark.parametrize("result,expected", [("passed", "reproduced"), ("failed", "unknown")])
async def test_only_repeated_witnessed_startup_regression_bypasses_reader(monkeypatch, result, expected):
    run, observation = _case()
    check = observation["checks"][_CHECK]
    check["baseline"] = {
        "result": result, "tree": "base", "comparable": True, "attribution": "candidate_startup",
    }
    for row in check["runs"]:
        row["evidence"] = {"assertion_executed": False, "startup_evidence": True}
    agent = AsyncMock()
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, {})
    agent.assert_not_awaited()
    assert check["class"] == expected


@pytest.mark.asyncio
async def test_changed_definitions_invalidate_attribution_even_if_check_id_matches(monkeypatch):
    run, observation = _case()
    observation["check_scope"] = "stale"
    agent = AsyncMock()
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, {})
    agent.assert_not_awaited()
    assert observation["checks"][_CHECK]["class"] == "unknown"


def test_whole_clause_citation_respects_paths_versions_and_bilingual_punctuation():
    source = "Use Python 3.10. Edit only kernel.py. 保留接口。"
    assert routing._cites("Use Python 3.10.", source)
    assert routing._cites("Edit only kernel.py", source)
    assert routing._cites("保留接口。", source)
    assert not routing._cites("Use Python 3", source)
    assert not routing._cites("py", source)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [None, "{}", _answer([_row()]) * 2, "<pact-public-failure-routing>[]"])
async def test_missing_or_ambiguous_reply_leaves_failure_unattributed(monkeypatch, reply):
    run, observation = _case()
    monkeypatch.setattr(routing, "scoped_agent", AsyncMock(return_value=(reply, None)))
    marker = {}
    await routing.route_failures(run, observation, marker)
    assert observation["checks"][_CHECK]["class"] == "unknown"
    assert marker["routing"][0]["status"] == "no_usable_answer"


@pytest.mark.asyncio
async def test_an_intermittent_failure_is_never_presented_as_a_defect(monkeypatch):
    run, observation = _case()
    check = observation["checks"][_CHECK]
    check["class"] = check["observed_class"] = "unreliable"
    check["runs"][0]["result"] = check["runs"][0]["observed_result"] = "passed"
    agent = AsyncMock()
    monkeypatch.setattr(routing, "scoped_agent", agent)
    await routing.route_failures(run, observation, {})
    agent.assert_not_awaited()
    assert check["class"] == "unreliable"
