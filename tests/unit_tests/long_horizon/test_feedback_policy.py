# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Partial-review evidence is stricter than shell success and never confers acceptance."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from jiuwenswarm.long_horizon.flow.feedback_policy import (
    counts,
    decide,
    decide_self_check,
    observe,
    self_check_refusal,
)
from jiuwenswarm.long_horizon.host.checks import CheckResult, CheckSpec, Verification, checks_digest, run_checks
from tests.unit_tests.long_horizon.check_host import check_leader


def _batch(*rows: tuple[str, int, str], candidate: str = "p0", started: float = 10.0) -> Verification:
    checks = [CheckSpec(f"c{i}", row[0]) for i, row in enumerate(rows)]
    results = [
        CheckResult(spec.name, command, spec.fingerprint(), "failed" if code else "passed",
                    code, output, "", 0.25)
        for spec, (command, code, output) in zip(checks, rows)
    ]
    return Verification(candidate, f"tree-{candidate}", checks_digest(checks),
                        "failed" if any(row.exit_code for row in results) else "passed",
                        results, started_at=started, duration_seconds=0.25 * len(rows),
                        candidate_commit=f"commit-{candidate}")


def _pair(*rows: tuple[str, int, str], candidate: str = "p0") -> dict:
    return observe([_batch(*rows, candidate=candidate), _batch(*rows, candidate=candidate, started=12.0)])


_PASS = ("test -f feature.py", 0, "")
_FAIL = ("test -f feature.py", 1, "")
_UNKNOWN = ("pytest -q", 0, "no tests ran in 0.1s")
_REPAIRED = ("pytest -q", 0, "1 passed in 0.1s")


@pytest.mark.asyncio
@pytest.mark.usefixtures("check_permissions")
async def test_real_host_checks_require_independent_confirmation_on_feedback(tmp_path):
    spec = CheckSpec("exists", """python3 -c 'from pathlib import Path; assert Path("feature.py").is_file()'""")

    async def measure(candidate: str) -> Verification:
        return await run_checks([spec], cwd=tmp_path, candidate=candidate, candidate_tree=f"tree-{candidate}",
                                candidate_commit=f"commit-{candidate}", deadline_unix=None, leader=check_leader())

    first = await measure("p0")
    draft = observe([first])
    assert draft["runs_required"] == 2
    assert counts(draft)["not_run"] == 1
    original = observe([first, await measure("p0")])
    assert counts(original)["reproduced"] == 1
    assert original["candidate_tree"] == "tree-p0" and original["candidate_checkpoint"] == "commit-p0"
    (tmp_path / "feature.py").write_text("changed")
    repaired = await measure("f1")
    assert observe([repaired])["runs_required"] == 1
    assert observe([repaired], confirm_passes=True)["runs_required"] == 2
    assert decide(original, observe([repaired]))["reason"] == "observation_incomplete"
    confirmed = observe([repaired, await measure("f1")], confirm_passes=True)
    assert decide(original, confirmed) == {"selected": True, "reason": "repaired", "fixed": ["exists"], "lost": []}


@pytest.mark.parametrize("row", [
    _UNKNOWN,
    ("pytest -q", 0, "5 skipped in 0.01s"),
    ("python3 -m unittest", 0, "Ran 0 tests in 0.01s\nOK"),
    ("python3 -c 'print(1)'", 0, "1"),
    ("python3 -c 'def unused(): assert False'", 0, ""),
    ("true", 0, ""),
    ("false", 1, ""),
])
def test_shell_status_without_executed_assertion_is_not_a_verdict(row):
    assert observe([_batch(row)])["runs_required"] == 2
    assert counts(_pair(row))["unknown"] == 1


def test_runner_summary_outranks_a_wrapper_that_swallowed_the_failure():
    observed = _pair(("pytest -q || true", 0, "1 failed, 2 passed in 0.05s"))
    assert counts(observed)["reproduced"] == 1


def test_repeated_failures_mask_runner_timing_but_preserve_actual_differences(monkeypatch):
    monkeypatch.setenv("TEST_SECRET", "not-for-evidence")

    def failure(result: int, elapsed: float, directory: str) -> tuple[str, int, str]:
        output = (f"AssertionError: /tmp/{directory}/test_x.py expected 2 got {result} not-for-evidence\n"
                  f"1 failed in {elapsed}s")
        return ("pytest -q", 1, output)

    first = _batch(failure(7, 0.12, "left"))
    repeated = observe([first, _batch(failure(7, 0.45, "right"), started=11.0)])
    assert counts(repeated)["reproduced"] == 1
    assert "not-for-evidence" not in json.dumps(repeated)
    inconsistent = observe([first, _batch(failure(8, 0.45, "right"), started=11.0)])
    assert counts(inconsistent)["inconsistent"] == 1
    assert all("stdout_tail" in row for row in inconsistent["checks"]["c0"]["runs"])
    flaky = observe([first, _batch(_REPAIRED, started=11.0)])
    assert counts(flaky)["unreliable"] == 1
    assert not decide(flaky, _pair(_REPAIRED, candidate="f1"))["selected"]


@pytest.mark.parametrize("field", ["checks_digest", "candidate_tree", "candidate_commit", "runtime_contract",
                                   "candidate", "command", "fingerprint", "exit_code", "status", "missing",
                                   "duplicate", "cached"])
def test_rejects_stale_or_incomplete_verification(field):
    original = _batch(_FAIL, _PASS)
    second = _batch(_FAIL, _PASS, started=12.0)
    if field == "missing":
        second.results.pop()
    elif field == "duplicate":
        second.results[1].name = second.results[0].name
    elif field == "cached":
        second = deepcopy(original)
    elif field == "exit_code":
        second.results[0].exit_code = None
    elif field in ("fingerprint", "command"):
        setattr(second.results[0], field, "different")
    else:
        setattr(second, field, "different")
    observed = observe([original, second])
    assert observed["unavailable"]
    assert not decide(_pair(_FAIL, _PASS), observed)["selected"]
    assert not decide(observed, _pair(_PASS, _PASS))["selected"]


def test_lost_pass_or_new_repeated_failure_beats_improvement():
    original = _pair(_FAIL, _PASS)
    assert decide(original, _pair(_FAIL, _PASS, candidate="f1"))["reason"] == "not_repaired"
    regression = decide(original, _pair(_PASS, _FAIL, candidate="f1"))
    assert regression == {"selected": False, "reason": "regressed", "fixed": ["c0"], "lost": ["c1"]}
    changed = _pair(_PASS, ("test -d other", 0, ""), candidate="f1")
    assert decide(original, changed)["reason"] == "not_comparable"
    formerly_unknown = _pair(_FAIL, _UNKNOWN)
    after = _pair(_PASS, ("pytest -q", 1, "1 failed in 0.1s"), candidate="f1")
    after["checks"]["c1"]["class"] = "method_pending"
    assert decide(formerly_unknown, after)["reason"] == "regressed"


def test_self_check_is_once_only_above_the_threshold_and_requires_a_confirmed_resolution():
    original = _pair(_PASS, _PASS, _PASS, _UNKNOWN)
    names = list(original["checks"])
    assert self_check_refusal({}, original, names) is None
    assert self_check_refusal({"rounds": [{"kind": "self_check"}]}, original, names) == "already_used"
    assert self_check_refusal({}, _pair(_PASS, _PASS, _UNKNOWN, _UNKNOWN), names) == "below_share"
    assert self_check_refusal({}, _pair(_PASS, _PASS, _FAIL, _UNKNOWN), names) == "repeated_failure"
    assert decide_self_check(original, original)["reason"] == "not_resolved"
    assert decide_self_check(original, _pair(_PASS, _PASS, _PASS, _REPAIRED, candidate="f1"))["selected"]
    assert not decide_self_check(original, _pair(_PASS, _PASS, _FAIL, _REPAIRED, candidate="f1"))["selected"]


def test_missing_runtime_is_not_a_repair_target():
    failed = ("missing_tool", 127, "")
    left, right = _batch(_PASS, _PASS, _PASS, failed), _batch(_PASS, _PASS, _PASS, failed, started=12.0)
    for batch in [left, right]:
        batch.results[3].stderr_tail = "bash: missing_tool: command not found"
    observed = observe([left, right])
    assert counts(observed)["environment"] == 1
    assert self_check_refusal({}, observed, list(observed["checks"])) == "environment_only"
