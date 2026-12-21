# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Observe and compare drafts against one immutable subset of public checks.

The verification facts and the selection policy are separate. A feedback
draft may improve the delivered code, but cannot complete a public review.
The evidence classes, timing normalization and decision rules follow LH
c7a6938 (partial_review_feedback.py).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from typing import Any

from jiuwenswarm.long_horizon.flow import verification_diagnosis as diagnosis
from jiuwenswarm.long_horizon.host.checks import CheckResult, Verification

OBSERVATION_RUNS = 2
# Failing checks quoted with their output in one feedback turn; the rest are named.
MAX_QUOTED_FAILURES = 6
OUTPUT_TAIL_CHARS = 3000

# What the runs of one check on one candidate showed:
#   passed        every run passed with executable assertion evidence
#   reproduced    every run failed, and failed the same way
#   inconsistent  every run failed, but not the same way
#   unreliable    passing and failing runs of the same candidate
#   environment   a prerequisite of the command was missing, or it never started
#   unknown       the run left no evidence that a test or an assertion executed
#   method_pending the command fails every run and asserts more than the
#                  requirement states: the method is what has to change
#   not_run       the observation ended before the check had its runs
CHECK_CLASSES = (
    "passed", "reproduced", "inconsistent", "unreliable", "environment", "unknown", "method_pending", "not_run",
)
# The command fails on this candidate every time: the two classes an author's turn can act on.
REPEATED_FAILURES = ("reproduced", "inconsistent")
# No draft can be called verified while one of these remains.
UNVERIFIED_CLASSES = ("environment", "unknown", "method_pending", "not_run", "unreliable")
# A draft that passes most of its reviewed checks, has no failure a turn can act
# on and leaves only a few checks without test evidence gets one self-check turn
# per Work. Its draft is taken only when it passes a check the kept draft could
# not verify and loses no check that passes.
SELF_CHECK = "self_check"
SELF_CHECK_MIN_PASSED_SHARE = 0.75
SELF_CHECK_MAX_UNVERIFIED = 4
SELF_CHECK_CLASSES = ("environment", "unknown")


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode()
    ).hexdigest()


# The host check runner keeps this many trailing characters of each stream.
_RUNNER_TAIL_CHARS = 12000
# How long something took, in the units test runners print.
_DURATION = r"\d+(?:[.,]\d+)?\s?(?:ns|\u00b5s|\u03bcs|us|ms|s|secs?|seconds?|m|mins?|minutes?)"
# Whole lines in which a test runner reports how long a run or a test took.
# Only the named times of such a line are masked, and nothing else is: the
# product cannot tell other text that differs between two runs from what a
# check asserted (a duration, a time of day or a hexadecimal value in a line
# of a diff, quoted or not). Two runs that differ there are two different
# failures, and the author is shown both.
_RUNNER_TIMING = tuple(
    re.compile(pattern)
    for pattern in (
        # pytest: "==== 1 failed, 2 passed in 0.12s (0:00:00) ====", also without the rules (-q)
        rf"=* ?(?:\d+ [a-z]+(?:, )?)+ in (?P<t1>{_DURATION})(?: \((?P<t2>\d+:\d\d:\d\d)\))? ?=*",
        # pytest --durations: "0.01s call     tests/test_a.py::test_b"
        rf"(?P<t1>{_DURATION}) +(?:setup|call|teardown) +\S+",
        # unittest: "Ran 3 tests in 0.002s"
        rf"Ran \d+ tests? in (?P<t1>{_DURATION})",
        # node:test: "# duration_ms 65.2" (TAP), "ℹ duration_ms 65.2" (spec), "duration_ms: 3.19" (one test)
        r"(?:[#\u2139] )?duration_ms:? (?P<t1>\d+(?:\.\d+)?)",
        # Jest: "Time:        1.234 s, estimated 2 s"
        rf"Time: +(?P<t1>{_DURATION})(?:, estimated (?P<t2>{_DURATION}))?",
        # Vitest: "Duration  312ms (transform 25ms, setup 0ms, ...)" and "Start at  22:01:30"
        rf"Duration +(?P<t1>{_DURATION})(?P<t2> \((?:[a-z]+ {_DURATION}(?:, )?)+\))?",
        r"Start at +(?P<t1>\d{1,2}:\d\d:\d\d)",
        # A status mark, the test or file it names and how long it took: "✓ adds (3 ms)",
        # "FAIL src/a.test.js (5.1 s)", "--- FAIL: TestX (0.00s)", "2 passing (12ms)"
        rf"(?:[\u2713\u2714\u2715\u2716\u00d7\u221a] |(?:PASS|FAIL) |--- (?:PASS|FAIL|SKIP): "
        rf"|\d+ (?:passing|failing|pending) ).*\((?P<t1>{_DURATION})\)",
        # Vitest: "× adds 5ms", "❯ src/a.test.ts (1 test | 1 failed) 5ms"
        rf"[\u2713\u00d7\u276f\u2193] .* (?P<t1>{_DURATION})",
        # go test: "ok  \texample.com/pkg\t0.012s", "FAIL\texample.com/pkg\t0.012s"
        rf"(?:ok|FAIL)\s+\S+\s+(?P<t1>{_DURATION})(?:\s+coverage: .*)?",
        # cargo test: "test result: FAILED. 1 passed; 1 failed; ...; finished in 0.01s"
        rf"test result: .*; finished in (?P<t1>{_DURATION})",
        # TAP time directive: "ok 1 - adds # time=1.23ms"
        rf"(?:not )?ok \d+ .*# time=(?P<t1>{_DURATION})",
    )
)


def _temporary_paths() -> re.Pattern[str]:
    roots = {"/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp"}
    base = tempfile.gettempdir()
    roots.update((base, os.path.realpath(base)))
    ordered = sorted((root for root in roots if len(root) > 3), key=len, reverse=True)
    return re.compile(
        "(?:" + "|".join(re.escape(root) for root in ordered) + r")(?![\w.-])((?:[/\\][^\s'\"`:;,()\[\]{}<>|]*)?)"
    )


def _temporary_name(match: re.Match[str]) -> str:
    # Directories below a temporary root are named per run; a file in them keeps its name.
    parts = [part for part in re.split(r"[/\\]", match.group(1)) if part]
    return "<temp>/" + parts[-1] if len(parts) > 1 else "<temp>"


def _stable(text: object, run_id: str) -> str:
    """One output stream without the text that is known to differ between runs of one failure."""
    value = text if isinstance(text, str) else ""
    if len(value) >= _RUNNER_TAIL_CHARS and "\n" in value:
        # A cut tail starts in the middle of a line, at a place that moves between
        # runs; the complete lines after it are compared. A cut single line is
        # compared as it is: dropping it would leave nothing to tell runs apart.
        value = value.partition("\n")[2]
    if run_id:
        # Every verification has its own checkout, named after its operation.
        value = value.replace(run_id, "<run>")
    # Directories below a temporary root are created for each run.
    value = _temporary_paths().sub(_temporary_name, value)
    return "\n".join(_runner_time(line) for line in value.split("\n"))


def _runner_time(line: str) -> str:
    """The line with the times masked that a test runner reports in it, or the line as it is."""
    text = line.strip()
    for pattern in _RUNNER_TIMING:
        match = pattern.fullmatch(text)
        if match is None:
            continue
        offset = len(line) - len(line.lstrip())
        spans = sorted((match.span(name) for name in match.groupdict() if match.group(name)), reverse=True)
        for start, end in spans:
            line = line[: offset + start] + "<runner-time>" + line[offset + end:]
        return line
    return line


def symptom(row: dict[str, Any], run_id: str) -> str:
    """Identify what one failed run showed, so that two runs can be told apart or not.

    Raw output is no identity: the same assertion runs in another checkout,
    in other temporary directories, and its runner reports another elapsed
    time on every run. The exit code and both streams are compared after
    exactly that text is masked: the name of the run's checkout, directory
    names below a temporary root, and the times in a line that, as a whole,
    is a test runner's report of how long a run or a test took. Everything
    else is compared as it is, quoted or not: text the product cannot
    attribute to the runner may be what was asserted, so two runs that
    differ there are reported as failing differently, each run shown.
    """
    return _digest(
        [row.get("exit_code"), _stable(row.get("stdout_tail"), run_id), _stable(row.get("stderr_tail"), run_id)]
    )


def _classify(runs: list[dict[str, Any]], required: int) -> str:
    results = [run["result"] for run in runs]
    if any(result == "environment" for result in results):
        return "environment"
    if any(result == "unknown" for result in results):
        return "unknown"
    if len(results) < required or any(result == "not_run" for result in results):
        return "not_run"
    if all(result == "passed" for result in results):
        return "passed"
    if all(result == "failed" for result in results):
        # The command fails every time. Only an identical symptom is the same
        # failure seen again; an equal exit code alone says nothing about it.
        return "reproduced" if len({run.get("symptom_sha256") for run in runs}) == 1 else "inconsistent"
    # Passing and failing runs of the same candidate.
    return "unreliable"


def counts(observation: dict[str, Any] | None) -> dict[str, int]:
    """Count the current evidence classes, including any post-observation routing."""
    value = dict.fromkeys(CHECK_CLASSES, 0)
    checks = observation.get("checks") if isinstance(observation, dict) else None
    if isinstance(checks, dict):
        for row in checks.values():
            label = row.get("class") if isinstance(row, dict) else None
            if label in value:
                value[label] += 1
    return value


def _manifest(verification: Verification) -> dict[str, tuple[str, str]]:
    """Reject partial batches and verify the same digest used by host.checks."""
    manifest = {}
    for row in verification.results:
        if not row.name or row.name in manifest or not row.fingerprint or not row.command.strip():
            return {}
        if type(row.exit_code) is not int or row.status != ("passed" if row.exit_code == 0 else "failed"):
            return {}
        manifest[row.name] = (row.fingerprint, row.command)
    fingerprints = sorted(fingerprint for fingerprint, _ in manifest.values())
    if hashlib.sha256(json.dumps(fingerprints).encode()).hexdigest() != verification.checks_digest:
        return {}
    passed = all(row.status == "passed" for row in verification.results)
    return manifest if verification.status == ("passed" if passed else "failed") else {}


def _entry(row: CheckResult, number: int) -> dict[str, Any]:
    raw = asdict(row)
    if row.exit_code in (126, 127) and re.search(
        r"command not found|: not found\b|cannot execute|permission denied", row.stderr_tail, re.IGNORECASE,
    ):
        raw["method_prerequisite"] = {"kind": "tool_lookup"}
    facts = diagnosis.evidence(raw, row.command)
    result = diagnosis.result_for(raw, facts)
    entry = {
        "run": number,
        "result": result,
        "observed_result": result,
        "exit_code": row.exit_code,
        "output_sha256": _digest([row.stdout_tail, row.stderr_tail]),
        "duration_seconds": round(row.duration_seconds, 3),
        "evidence": facts,
    }
    if "method_prerequisite" in raw:
        entry["method_prerequisite"] = raw["method_prerequisite"]
    if result == "failed":
        entry["symptom_sha256"] = symptom(raw, "")
    return entry


def observe(runs: list[Verification], *, confirm_passes: bool = False) -> dict[str, Any]:
    """Measure one draft before feedback or confirm a feedback draft.

    A first observation requests a second independent execution unless every
    check is demonstrably green. A repaired candidate always needs two runs.
    Truncated, stale or mismatched batches can never substantiate a repair.
    """
    first = runs[0] if runs else None
    observation = {
        "candidate_tree": first.candidate_tree if first else "",
        "candidate_checkpoint": first.candidate_commit if first else "",
        "check_scope": first.checks_digest if first else "",
        "runs_required": OBSERVATION_RUNS,
        "runs": [],
        "checks": {},
        "observed_seconds": 0.0,
        "unavailable": "observation_unavailable",
    }
    if not first or not first.candidate_tree or not first.candidate_commit or len(runs) > OBSERVATION_RUNS:
        return observation
    manifest = _manifest(first)
    if not manifest:
        return observation
    batches = []
    for number, batch in enumerate(runs, 1):
        if (not batch.bound_to(first.candidate_tree, first.checks_digest, commit=first.candidate_commit)
                or batch.candidate != first.candidate or _manifest(batch) != manifest):
            return observation
        if number > 1 and (batch is first or (batch.started_at and batch.started_at == first.started_at)):
            return observation
        batches.append({row.name: row for row in batch.results})
        observation["runs"].append({
            "run": number, "status": batch.status, "duration_seconds": batch.duration_seconds,
        })
    observation["unavailable"] = None
    observation["observed_seconds"] = round(sum(batch.duration_seconds for batch in runs), 3)
    entries = {
        name: [_entry(batch[name], number) for number, batch in enumerate(batches, 1)]
        for name in manifest
    }
    if not confirm_passes and len(runs) == 1 and all(rows[0]["result"] == "passed" for rows in entries.values()):
        observation["runs_required"] = 1
    quoted = unverified = 0
    for name, rows in entries.items():
        label = _classify(rows, observation["runs_required"])
        observation["checks"][name] = {"class": label, "observed_class": label, "runs": rows}
        if label in REPEATED_FAILURES and quoted < MAX_QUOTED_FAILURES:
            quoted += 1
            kept = rows if label == "inconsistent" else rows[-1:]
        elif label in SELF_CHECK_CLASSES and unverified < SELF_CHECK_MAX_UNVERIFIED:
            unverified += 1
            kept = rows[-1:]
        else:
            continue
        for entry in kept:
            row = batches[entry["run"] - 1][name]
            entry["stdout_tail"] = diagnosis.redact(row.stdout_tail)[-OUTPUT_TAIL_CHARS:]
            entry["stderr_tail"] = diagnosis.redact(row.stderr_tail)[-OUTPUT_TAIL_CHARS:]
    return observation


def _decision(before: dict[str, Any], after: dict[str, Any], *, self_check: bool) -> dict[str, Any]:
    earlier, later = before.get("checks", {}), after.get("checks", {})
    if not earlier or not before.get("check_scope") or before["check_scope"] != after.get("check_scope") or (
        set(earlier) != set(later)
    ):
        return {"selected": False, "reason": "not_comparable", "fixed": [], "lost": []}
    eligible = SELF_CHECK_CLASSES if self_check else REPEATED_FAILURES
    fixed = sorted(
        name for name, row in earlier.items()
        if row["class"] in eligible and later[name]["class"] == "passed"
    )
    lost = sorted(
        name for name, row in earlier.items()
        if row["class"] == "passed" and later[name]["class"] != "passed"
    )
    if (before.get("unavailable") or after.get("unavailable")
            or len(before.get("runs", [])) < before.get("runs_required", 0)
            or ("runs" in after and len(after["runs"]) != OBSERVATION_RUNS)):
        return {"selected": False, "reason": "observation_incomplete", "fixed": fixed, "lost": lost}
    if not lost:
        # A new repeated failure weighs more than an unrelated repair. A
        # routing verdict that parks the failure cannot conceal a regression.
        lost = sorted(
            name for name, row in later.items()
            if (row["class"] in REPEATED_FAILURES or row.get("observed_class") in REPEATED_FAILURES)
            and (self_check or (earlier[name]["class"] not in REPEATED_FAILURES
                                and earlier[name].get("observed_class") not in REPEATED_FAILURES))
        )
    if lost:
        return {"selected": False, "reason": "regressed", "fixed": fixed, "lost": lost}
    if not fixed:
        reason = "not_resolved" if self_check else "not_repaired"
        return {"selected": False, "reason": reason, "fixed": fixed, "lost": []}
    return {"selected": True, "reason": "resolved" if self_check else "repaired", "fixed": fixed, "lost": []}


def decide(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Select a confirmed repair of a repeated failure without any regressions."""
    return _decision(before, after, self_check=False)


def decide_self_check(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Select a self-check draft only when an unanswered check became demonstrably green."""
    return _decision(before, after, self_check=True)


def unattributed_failure(row: object) -> bool:
    """A check whose own runs failed and that no reading could place.

    Its runs executed and failed, but the reading asked where the failure
    belongs returned no route, so the stage left it ``unknown``. A failure a
    reading did place keeps that answer and is not one of these.
    """
    if not isinstance(row, dict) or row.get("class") != "unknown":
        return False
    failed = row.get("observed_class") in REPEATED_FAILURES or any(
        isinstance(run, dict) and run.get("observed_result") == "failed" for run in row.get("runs", ())
    )
    routing = row.get("routing")
    return failed and isinstance(routing, dict) and routing.get("route") is None


def self_check_refusal(marker: dict[str, Any], observation: dict[str, Any], names: list[str]) -> str | None:
    """Why a draft blocked only by a few unverified checks does not earn its one self-check turn, or None."""
    if any(isinstance(row, dict) and row.get("kind") == SELF_CHECK for row in marker.get("rounds", ())):
        return "already_used"
    if observation.get("unavailable") or not names or set(names) != set(observation.get("checks", {})):
        return "observation_unavailable"
    tally = counts(observation)
    if any(tally[label] for label in REPEATED_FAILURES):
        return "repeated_failure"
    if any(tally[label] for label in UNVERIFIED_CLASSES if label not in SELF_CHECK_CLASSES):
        return "other_unverified"
    unverified = sum(tally[label] for label in SELF_CHECK_CLASSES)
    if not 0 < unverified <= SELF_CHECK_MAX_UNVERIFIED:
        return "over_limit"
    if tally["passed"] < SELF_CHECK_MIN_PASSED_SHARE * len(names):
        return "below_share"
    rows = [row for row in observation.get("checks", {}).values() if isinstance(row, dict)]
    if any(
        row.get("class") in SELF_CHECK_CLASSES
        and not unattributed_failure(row)
        and (
            row.get("observed_class") in REPEATED_FAILURES
            or any(isinstance(run, dict) and run.get("observed_result") == "failed" for run in row.get("runs", ()))
        )
        for row in rows
    ):
        # A failure a reading placed keeps that answer; a self-check turn is
        # not a second way to hand it on.
        return "routed_failure"
    # A command whose tool this environment lacks says nothing a draft can change.
    actionable = [
        row for row in rows
        if row.get("class") in SELF_CHECK_CLASSES
        and not any(
            isinstance(run, dict)
            and (isinstance(run.get("method_prerequisite"), dict) or isinstance(run.get("dependency_prerequisite"), dict))
            for run in row.get("runs", ())
        )
    ]
    if not actionable:
        return "environment_only"
    return None
