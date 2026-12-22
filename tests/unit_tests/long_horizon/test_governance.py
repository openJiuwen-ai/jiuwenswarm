# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Review governance rules: decisions, gaps, fuses, progress, time admission, audit reports."""

from __future__ import annotations

import pytest

from jiuwenswarm.long_horizon.flow.audit_report import parse_audit_report
from jiuwenswarm.long_horizon.flow.governance import (
    ACCEPTANCE_LIMIT,
    ProgressGuard,
    ReviewAdmissions,
    Timings,
    acceptance_reserve,
    parse_check_decisions,
    parse_review_decision,
    review_gap_ids,
    time_admission,
)
from jiuwenswarm.long_horizon.flow.loop import _checks_improved, reviewer_timeout
from jiuwenswarm.long_horizon.host.checks import CheckResult, Verification


def test_review_decision_reads_only_the_final_decision():
    assert parse_review_decision('All good.\n{"verdict": "complete", "reason": "ok"}').verdict == "complete"
    fenced = parse_review_decision('Done.\n```json\n{"verdict": "continue"}\n```')
    assert (fenced.verdict, fenced.source) == ("continue", "json")
    assert parse_review_decision('Done.\n```\n{"verdict": "failed"}\n```').verdict == "failed"
    nested = parse_review_decision('{"verdict": "complete", "evidence": {"checks": {"a": 1}}}')
    assert (nested.verdict, nested.source) == ("complete", "json")
    assert parse_review_decision("Looks right.\nPACT_COMPLETE").source == "marker"
    both = parse_review_decision('{"verdict": "complete"}\nPACT_COMPLETE')
    assert (both.verdict, both.source) == ("complete", "json")
    example_first = parse_review_decision('Format: {"verdict": "complete"}\n\nGaps remain.\n{"verdict": "continue"}')
    assert example_first.verdict == "continue"
    assert parse_review_decision("prose only").source == "missing"


@pytest.mark.parametrize("reply", [
    '{"verdict":"continue"}\nPACT_COMPLETE',
    '{"verdict":"failed"}\nPACT_COMPLETE',
    '{"verdict": "complete"}\nPACT_FAILED',
    '```json\n{"verdict": "complete"}\n```\nPACT_FAILED',
    'Example:\n```json\n{"verdict": "complete"}\n```\nBut tests still fail.',
    '{"verdict": "done"}',
    'Snippet:\n```python\nx = {"verdict": "complete"}\n```',
    'Snippet:\n```json\nresult = {"verdict": "complete"}\n```',
])
def test_contradictory_or_non_final_decisions_need_a_repair(reply):
    decision = parse_review_decision(reply)
    assert (decision.verdict, decision.source) == ("continue", "missing")


def test_gap_ids_prefer_the_structured_block():
    structured = review_gap_ids('- prose item\n<pact-gaps>\n["Missing docs.", "missing docs"]\n</pact-gaps>')
    assert len(structured) == 1
    assert review_gap_ids("<pact-gaps>\n[]\n</pact-gaps>") == []
    assert len(review_gap_ids("- first\n- second\n")) == 2


def test_check_decisions_need_name_version_action_and_reason():
    rows, diagnostics = parse_check_decisions(
        '<pact-check-decisions>[{"name":"a","version":1,"action":"admit","reason":"sound"},'
        '{"name":"b","version":1,"action":"drop","reason":"x"}]</pact-check-decisions>'
    )
    assert [row["name"] for row in rows] == ["a"]
    assert diagnostics


def test_admissions_limit_the_same_input_and_reopen_on_progress():
    admissions = ReviewAdmissions()
    assert admissions.admit("feedback", "k") is None
    assert admissions.admit("diagnostic", "k") is None
    assert admissions.admit("feedback", "k") == "review_limit_reached"
    assert admissions.admit("acceptance", "k") is None  # its own category
    admissions.progressed()
    assert admissions.admit("feedback", "k") is None


def test_acceptance_fuse_counts_consecutive_reviews_since_progress():
    admissions = ReviewAdmissions()
    for index in range(ACCEPTANCE_LIMIT):
        assert admissions.admit("acceptance", f"k{index}") is None
    assert admissions.admit("acceptance", "fresh") == "review_fuse_reached"
    admissions.progressed()
    assert admissions.admit("acceptance", "fresh") is None


def test_progress_guard_stops_on_repeated_gaps_and_recovers_on_measured_progress():
    guard = ProgressGuard()
    for tree in ("t1", "t1", "t1", "t1"):
        guard.observe(purpose="feedback", gaps=["gap:a"], failures=1, tree=tree)
    assert guard.stop == "review_no_progress_same_gap"
    guard.recover()
    assert guard.stop is None
    assert guard.observe(purpose="feedback", gaps=[], failures=0, tree="t2") is True


def test_diagnostic_reviews_pause_instead_of_stopping():
    guard = ProgressGuard()
    for _ in range(3):
        guard.observe(purpose="diagnostic", gaps=["gap:a"], failures=1, tree="t1")
    assert guard.diagnosis_paused and guard.stop is None


def test_time_admission_keeps_the_acceptance_reserve():
    timings = Timings(worker=[100.0], checks=[20.0], acceptance=[200.0])
    roomy = time_admission(10_000.0, 3600.0, timings, now=0.0)
    assert roomy.worker_allowed and roomy.acceptance_allowed
    tight = time_admission(600.0, 3600.0, timings, now=0.0)
    assert not tight.worker_allowed and tight.acceptance_allowed
    assert not time_admission(599.0, 3600.0, timings, now=0.0).acceptance_allowed
    assert not time_admission(720.0, 3600.0, timings, now=0.0).worker_allowed


def test_acceptance_cold_start_needs_three_comparable_distinct_trees():
    timings = Timings()
    total = 8 * 3600.0
    assert acceptance_reserve(total, timings) == 1440
    for scope, tree, seconds in [
        ("a", "t1", 800), ("a", "t1", 100), ("a", "t2", 200),
        ("b", "t3", 300), ("a", "t3", 0), ("a", "t3", float("nan")),
    ]:
        timings.record_acceptance(scope, tree, seconds)
    assert acceptance_reserve(total, timings, scope="a") == 1440
    timings.record_acceptance("a", "t3", 300)
    assert acceptance_reserve(total, timings, scope="a") == 1000  # slowest repeat of t1
    assert acceptance_reserve(total, timings, scope="b") == 1440
    timings.record_acceptance("a", "t4", 400)
    assert acceptance_reserve(total, timings, scope="a") == 600  # t1 aged out
    timings.reviewer.append(1600)
    assert acceptance_reserve(total, timings, scope="a") == 2000


def test_reviewer_timeout_is_half_the_remaining_time_within_bounds():
    assert reviewer_timeout(0) == 0.0
    assert reviewer_timeout(4000) == 2000
    assert reviewer_timeout(700) == 600  # the 600 s floor
    assert reviewer_timeout(620) == 560  # capped by the 60 s margin
    assert reviewer_timeout(100_000) == 21600


def _verification(*statuses: str) -> Verification:
    results = [CheckResult(name=f"c{index}", command="true", fingerprint="f", status=status,
                           exit_code=0 if status == "passed" else 1, stdout_tail="", stderr_tail="",
                           duration_seconds=0.0)
               for index, status in enumerate(statuses)]
    passed = all(status == "passed" for status in statuses)
    return Verification(candidate="x", candidate_tree="t", checks_digest="d",
                        status="passed" if passed else "failed", results=results)


def test_fewer_failing_checks_count_as_progress():
    assert _checks_improved(_verification("failed", "failed"), _verification("passed", "failed"))
    assert not _checks_improved(_verification("passed", "failed"), _verification("failed", "passed"))
    assert not _checks_improved(None, _verification("passed"))


def test_audit_report_clean_needs_a_verified_checked_list():
    clean = parse_audit_report('<pact-coverage-audit>{"verdict":"clean","official_client_available":false,'
                               '"checked":[{"requirement":"prints ok","verified":true,'
                               '"input":"novel-input-tested","evidence":"ran it"}],"gaps":[]}</pact-coverage-audit>')
    assert clean.clean
    empty = parse_audit_report('<pact-coverage-audit>{"verdict":"clean","checked":[],"gaps":[]}</pact-coverage-audit>')
    assert not empty.clean and empty.gaps
    gaps = parse_audit_report('{"verdict":"gaps","gaps":["no usage note"]}')
    assert gaps.usable and gaps.gaps == ("no usage note",)
    assert not parse_audit_report("everything is fine").clean
