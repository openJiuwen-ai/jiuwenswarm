"""Feed the reviewed checks of an incomplete public review back to the draft author.

A mandatory full public review is all-or-nothing: when one criterion cannot be
reviewed, the Work returns to ``p0_saved`` and the saved draft is what the
invocation delivers. The criteria reviewed before that point already left
executable checks. This stage runs exactly those checks on the saved draft
and, when one fails in every run, gives the author a bounded turn to repair it.

What it uses, and what it leaves alone:

* only this Work's own reviewed criterion checkpoints, registered and executed
  through Core exactly like the checks of a completed review;
* the ordinary implementation admission, deadline and candidate save;
* nothing of the review itself: it stays incomplete, an unreviewed criterion
  stays unverified, and binding, P1, acceptance and delivery do not start.

A reviewed criterion can name two conditions and promise what holds when they
meet. A command that enters the interface with one of them unsatisfied asserts
a real obligation and still passes on a draft that is wrong exactly there, so
every check of the subset passing is not the same as the criterion being met.
The first time that is what an observation of the draft this invocation would
deliver shows -- the saved draft, or the one a feedback turn repaired -- the
side that wrote those commands is asked once, from the public contract and the
frozen baseline, for an observation they do not make (see
``coverage_counterexample``). Quoting the requirement is not what admits such a
command: a command can cite a real obligation and assert the opposite of what
it promises, failing on every correct draft. So a side that did not propose it
audits exactly those bytes and that expected result against the original public
requirement, and only an approved command is registered. It is registered
under a name no generated method of its criterion can carry, so the method a
review publishes when it completes later keeps every name and command of its
own. It is then run like every other check of the subset: it hands a failure to
the author only by failing in every run, and it decides nothing by being
proposed. A proposal nobody approved leaves the draft and the evidence already
observed as they were. Everything else about the review is unchanged -- it
stays incomplete, an unreviewed criterion stays unverified, and no criterion of
this task gains or loses a requirement.

A later draft replaces the saved one only when a check that failed in every
run now passes and every check that passed keeps passing. In every other case
the earlier draft is what the invocation exports. The measurements are kept in
their own record; they are not a public pass and do not rename why the
invocation ends.

Which draft is delivered and whether another turn is worth it are two
decisions. A rejected draft that repaired a check its turn was handed, and
whose own runs show checks failing in every run that no turn was handed
before, gets one more turn: from that exact draft, with that record of its
runs, while the selected draft stays what is delivered. A turn that repairs
nothing it was handed, the same failures again, a draft whose checks cannot be
judged or whose remaining failures no turn can act on, and a stop, a deadline
or a refused admission end the stage as before.

Core has no operation that makes an earlier draft the current candidate again.
A draft that was saved and not selected therefore stays Core's candidate, and
this stage's record in the Work says which draft is delivered. A later
invocation of the same Work reads that record before it starts a review (see
``resume``), so nothing is ever bound to, or built on, the unselected draft.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from jiuwenswarm.pact_core.adapters.base import TurnRequest
from jiuwenswarm.pact_core.artifacts import write_json_atomic
from jiuwenswarm.pact_core.prompts import build_runtime_handoff_instructions
from jiuwenswarm.pact_core.runtime import RuntimeContractError, RuntimeStateError
from jiuwenswarm.pact_core.runtime.export import verify_export
from jiuwenswarm.pact_core.runtime.types import CandidateRef

from .budget_boundary import BudgetedAdapter
from .dependency_environment import DependencyIntegrityError, dependency_scope_for
from .method_routing import method_diagnosis
from .reviewer_execution import NonDegradableIntegrityError, release_recovered_views
from .worker_evidence import worker_evidence_guidance

SCHEMA = "long-horizon/partial-review-feedback/v1"
PROJECTION_SCHEMA = "jiuwenswarm/partial-review-feedback/v1"
ARTIFACT = "partial-review-feedback.json"
# A failure is acted on only when a second run of the same checks on the same
# candidate fails again, and a repair counts only when both runs pass.
OBSERVATION_RUNS = 2
# Failing checks quoted with their output in one feedback turn; the rest are named.
MAX_QUOTED_FAILURES = 6
OUTPUT_TAIL_CHARS = 3000

# What the runs of one check on one candidate showed:
#   passed        every run passed
#   reproduced    every run failed, and failed the same way
#   inconsistent  every run failed, but not the same way
#   unreliable    passing and failing runs of the same candidate
#   environment   a prerequisite of the command was missing, or it never started
#   not_run       the observation ended before the check had its runs
CHECK_CLASSES = ("passed", "reproduced", "inconsistent", "unreliable", "environment", "not_run")
# The command fails on this candidate every time: the two classes an author's turn can act on.
REPEATED_FAILURES = ("reproduced", "inconsistent")
STOPS = frozenset(
    {
        "all_reviewed_checks_passed",
        "no_repeated_failure",
        "observation_unavailable",
        "registration_unavailable",
        "not_repaired",
        "regressed",
        "unchanged_draft",
        "observation_incomplete",
        "not_comparable",
        "same_feedback_repeated",
        "previous_draft_retained",
        "insufficient_time",
        "cutoff_reached",
        "invocation_stopped",
        "window_budget_exhausted",
        "trial_budget_exhausted",
        "role_budget_exhausted",
        "review_reserved",
        "candidate_reserved",
        "turn_window_spent",
        "round_not_started",
        "stage_error",
        "unknown",
    }
)
_CHECK_ID = re.compile(r"ac[1-9][0-9]{0,4}-check[1-9][0-9]{0,2}\Z")
_CRITERION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_MAX_COUNT = 1_000_000
# The Goal Contract bounds one criterion's text; a carriage may not exceed it.
_MAX_CRITERION_CHARS = 2000
# Checks one generated criterion reply may carry, so the ids a complete review
# publishes for a criterion are ``check1`` .. ``check100``.
MAX_GENERATED_CHECKS_PER_CRITERION = 100


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode()
    ).hexdigest()


def reviewed_checks(controller: Any, state: Any) -> list[dict[str, Any]] | None:
    """Return this invocation's reviewed checks when the stage applies, else ``None``.

    The stage is limited to the path that otherwise stops with a saved draft
    and unused time: a hosted run-json, legacy suite whose native plugin
    requires the complete review, right after that review closed incomplete in
    this invocation. Everything else keeps its behavior.
    """
    args = controller._args
    if not getattr(args, "partial_review_feedback", True):
        return None
    if args.workflow != "suite" or args.control_profile != "legacy" or not args.hosted_run_json:
        return None
    if args.external_live_workdir is not None or args.verify_command is not None:
        return None
    if controller._gate is not None or controller._rpc_public_check:
        return None
    if not bool(getattr(controller._plugin, "requires_complete_public_review", False)):
        return None
    invocation = controller._invocation
    if controller._abort.is_set() or invocation.failure is not None:
        return None
    if state.status != "active" or state.acceptance is not None or state.delivery is not None:
        return None
    if controller._phase(state) != "p0_saved":
        return None
    review = invocation.public_review
    if review is None or not review.started or review.reason in (None, "storage_capacity"):
        return None
    if invocation.stop_reason != review.reason:
        # The invocation is ending for another reason (for example a stop
        # request); the closed review is not what left the time unused.
        return None
    progress = controller._progress(state)
    p0 = progress.get("p0")
    if not isinstance(p0, dict) or p0.get("executed") is not True:
        return None
    if p0.get("status") != "completed" or p0.get("stopped") is not None:
        return None
    sealed = controller._stages(state).get("p0")
    candidate = state.candidate
    if (
        not isinstance(sealed, dict)
        or sealed.get("candidate_tree") != candidate.tree
        or sealed.get("candidate_checkpoint") != candidate.checkpoint
    ):
        return None
    checks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in getattr(review, "reviewed_checks", ()) or ():
        if not isinstance(row, dict):
            return None
        name, command = row.get("id"), row.get("command")
        criterion, index = row.get("criterion_id"), row.get("criterion_index")
        # The wording the check was reviewed against. A carriage written before
        # it was carried simply states no obligation of its own.
        text = row.get("criterion_text")
        if (
            type(name) is not str
            or _CHECK_ID.fullmatch(name) is None
            or name in seen
            or type(command) is not str
            or not command.strip()
            or type(criterion) is not str
            or _CRITERION_ID.fullmatch(criterion) is None
            or type(index) is not int
            or (text is not None and (type(text) is not str or not text.strip() or len(text) > _MAX_CRITERION_CHARS))
        ):
            # A malformed carriage is not partially trusted.
            return None
        seen.add(name)
        checks.append(
            {
                "id": name,
                "command": command,
                "criterion_id": criterion,
                "criterion_index": index,
                **({"criterion_text": text} if type(text) is str else {}),
            }
        )
    return checks or None


def recorded_coverage(marker: dict[str, Any], checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Observations an earlier observation of this Work added, in carriage shape.

    Only a well-formed row of a criterion that still carries a reviewed check,
    under an id no carried check uses, and carrying an approval of exactly its
    own command bytes, is adopted. The command is registered and run again like
    every other check of the subset; nothing is trusted because it was
    recorded, and a row whose audit no longer binds its command is simply not
    part of the subset.
    """
    from . import coverage_counterexample as counterexample

    record = marker.get("coverage")
    rows = record.get("checks") if isinstance(record, dict) else None
    if not isinstance(rows, list):
        return []
    index_of = {check["criterion_id"]: check["criterion_index"] for check in checks}
    texts = {check["criterion_id"]: check.get("criterion_text") for check in checks}
    taken = {check["id"] for check in checks}
    adopted: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, command = row.get("id"), row.get("command")
        criterion = row.get("criterion_id")
        if (
            type(name) is not str
            or _CHECK_ID.fullmatch(name) is None
            or name in taken
            or type(command) is not str
            or not command.strip()
            or type(criterion) is not str
            or index_of.get(criterion) != row.get("criterion_index")
            # The criterion must still be carried with the same wording the
            # observation was grounded in.
            or type(texts.get(criterion)) is not str
            or texts[criterion] != row.get("criterion_text")
            # And the audit that admitted it must bind these exact bytes.
            or not counterexample.binds(row.get("approval"), command)
        ):
            continue
        taken.add(name)
        adopted.append(
            {
                "id": name,
                "command": command,
                "criterion_id": criterion,
                "criterion_index": index_of[criterion],
                "criterion_text": texts[criterion],
                "approval": dict(row["approval"]),
                "supplied": True,
            }
        )
    return adopted


def interrupted_round(progress: dict[str, Any]) -> bool:
    """Whether a feedback turn was admitted and its candidate never saved."""
    marker = progress.get("partial_review_feedback")
    rounds = marker.get("rounds") if isinstance(marker, dict) else None
    return bool(isinstance(rounds, list) and rounds and isinstance(rounds[-1], dict)
                and rounds[-1].get("status") == "admitted")


# Core's check runner keeps this many trailing characters of each stream.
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


def _run_result(row: dict[str, Any] | None, witnessed: bool) -> str:
    if row is None:
        return "not_run"
    code = row.get("exit_code")
    if (
        witnessed
        or isinstance(row.get("dependency_prerequisite"), dict)
        or code is None
        or isinstance(code, bool)
        or not isinstance(code, int)
    ):
        # A recorded prerequisite failure (a runtime tool, a shell option, a
        # temporary directory, a command its shell cannot read, a project tool
        # missing from the checkout), or an error before the shell started.
        return "environment"
    if row.get("status") == "passed" and code == 0:
        return "passed"
    if row.get("status") == "failed" and code != 0:
        return "failed"
    return "environment"


def _classify(runs: list[dict[str, Any]], required: int) -> str:
    results = [run["result"] for run in runs]
    if any(result == "environment" for result in results):
        return "environment"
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
    value = dict.fromkeys(CHECK_CLASSES, 0)
    checks = observation.get("checks") if isinstance(observation, dict) else None
    if isinstance(checks, dict):
        for row in checks.values():
            label = row.get("class") if isinstance(row, dict) else None
            if label in value:
                value[label] += 1
    return value


def decide(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare two observations of the same registered checks.

    The later draft is chosen only when a check that failed in every run before
    now passes in every run and no check that passed before does anything else.
    """
    earlier, later = before.get("checks", {}), after.get("checks", {})
    if before.get("check_scope") != after.get("check_scope") or set(earlier) != set(later):
        return {"selected": False, "reason": "not_comparable", "fixed": [], "lost": []}
    lost = sorted(
        name for name, row in earlier.items() if row.get("class") == "passed" and later[name].get("class") != "passed"
    )
    fixed = sorted(
        name
        for name, row in earlier.items()
        if row.get("class") in REPEATED_FAILURES and later[name].get("class") == "passed"
    )
    if after.get("unavailable"):
        return {"selected": False, "reason": "observation_incomplete", "fixed": fixed, "lost": lost}
    if lost:
        return {"selected": False, "reason": "regressed", "fixed": fixed, "lost": lost}
    if not fixed:
        return {"selected": False, "reason": "not_repaired", "fixed": fixed, "lost": lost}
    return {"selected": True, "reason": "repaired", "fixed": fixed, "lost": lost}


def follow_up(record: dict[str, Any], scope: str, candidate: Any) -> dict[str, Any] | None:
    """The rejected draft of a finished turn, when it has earned one more turn from there.

    It has when its own repeated runs show that it repaired a check its turn
    was handed, still fail in a way a turn can act on, and are a complete
    observation of exactly the draft Core holds now. Whether those failures
    were handed before, and whether there is time and a restorable kept draft,
    is decided like for any turn.
    """
    observation = record.get("observation")
    if (
        record.get("decision") != "previous_draft_kept"
        or record.get("reason") not in ("regressed", "not_repaired")
        or not record.get("progress")
        or not isinstance(observation, dict)
        or observation.get("unavailable")
        or observation.get("check_scope") != scope
        or observation.get("candidate_tree") != candidate.tree
        or observation.get("candidate_checkpoint") != candidate.checkpoint
        # A draft whose remaining failures no turn can act on ends the stage as before.
        or not any(counts(observation)[label] for label in REPEATED_FAILURES)
    ):
        return None
    return {
        "round": record["round"],
        "observation": observation,
        "progress": list(record["progress"]),
        "lost": list(record.get("lost") or ()),
    }


def _tail(value: object) -> str:
    text = value if isinstance(value, str) else ""
    return text[-OUTPUT_TAIL_CHARS:]


def feedback_prompt(
    state: Any, marker: dict[str, Any], observation: dict[str, Any], follow: dict[str, Any] | None = None,
) -> str:
    """The author's turn: the original task, the reviewed checks and what every run of them recorded.

    ``follow`` is the rejected revision a further turn continues from: what it
    repaired, and which checks that pass on the delivered draft do not pass on it.
    """
    review = marker.get("review", {})
    checks = observation.get("checks", {})
    definitions = {row["name"]: row for row in state.checks}

    def named(name: str) -> dict[str, Any]:
        return {"name": name, "command": definitions.get(name, {}).get("command")}

    failing = [name for name, row in checks.items() if row.get("class") in REPEATED_FAILURES]
    passed = [name for name, row in checks.items() if row.get("class") == "passed"]
    inconclusive = [name for name in checks if name not in failing and name not in passed]
    quoted, unquoted = [], []
    for name in failing:
        runs = checks[name].get("runs", [])
        shown = [
            {key: run.get(key) for key in ("run", "exit_code", "stdout_tail", "stderr_tail")}
            for run in runs
            if "stdout_tail" in run
        ]
        if not shown:
            unquoted.append(named(name))
        elif checks[name].get("class") == "reproduced":
            # The runs agree, so one of them speaks for all.
            quoted.append(
                {
                    **named(name),
                    "observed": f"the same failure in each of {len(runs)} runs",
                    **{key: shown[-1][key] for key in ("exit_code", "stdout_tail", "stderr_tail")},
                }
            )
        else:
            quoted.append(
                {
                    **named(name),
                    "observed": f"a failure in each of {len(runs)} runs, but not the same one: every run is "
                    "quoted and none of them is known to be the cause",
                    "runs": shown,
                }
            )
    lines = [
        "Continue the fixed benchmark task in this isolated checkout. Preserve the useful work of your saved draft.",
        "The public review of this task closed before every acceptance criterion had been reviewed, so the "
        f"registered checks below cover only {review.get('reviewed_count')} of {review.get('required_count')} "
        "criteria. They were generated from the unmodified baseline and independently reviewed, and each ran "
        f"{observation.get('runs_required')} times on your saved draft.",
        "Repair every public failure listed below and rerun its command in this checkout until it passes on "
        "repeated runs. Keep every check that passes passing. Where the runs of one command did not fail the "
        "same way, all of them are quoted: do not take one of them for the cause, and establish what the command "
        "does in this checkout before you change behavior for it. A check listed as not conclusive passed in one "
        "run and failed in another, or could not be executed here: investigate it, and do not change behavior on "
        "its account alone.",
        "The original requirement below stays authoritative and complete. Criteria without a registered check "
        "are still required and still unverified: do not narrow the implementation to these checks, do not "
        "edit or remove a check, and do not weaken the task. Behavior that is already correct needs no change. "
        "No interactive user is available. Keep all changes in this checkout.",
        "",
        f"Original requirement:\n{json.dumps(state.contract, ensure_ascii=False, indent=2)}",
        f"Explicit constraints:\n{json.dumps(list(state.constraints), ensure_ascii=False)}",
        f"Public failures in every run:\n{json.dumps(quoted, ensure_ascii=False, indent=2)}",
    ]
    coverage = marker.get("coverage") if isinstance(marker.get("coverage"), dict) else {}
    added = [name for name in (coverage.get("registered") or ()) if name in checks]
    if added:
        # The subset is not all one kind of check any more; say which is which,
        # and say of the added ones only what was actually done to them.
        lines[2:2] = [
            f"These of them were added after that review closed: {json.dumps(sorted(added), ensure_ascii=False)}. "
            "The side that wrote the others proposed each of them from the original requirement and the unmodified "
            "baseline, as entering an obligation of an already reviewed criterion that its earlier commands do not "
            "enter. Each was then audited on its own against the original requirement, by a side that did not "
            "propose it and cannot see your draft, and is registered only because that audit returned its command "
            "unchanged, byte for byte. Judge such a check against the original requirement below like every other "
            "one, and say so if it asserts something the requirement does not state instead of changing working "
            "behavior for it.",
        ]
    if follow is not None:
        lines[1:1] = [
            "Your previous revision in this checkout was not delivered. In repeated runs on it, these checks "
            f"that failed before passed: {json.dumps(follow.get('progress') or [])}. These checks pass in every "
            "run on the draft that is delivered and did not pass in every run on your revision: "
            f"{json.dumps(follow.get('lost') or [])}. The delivered draft has not changed. This checkout holds "
            "your previous revision: keep what it repaired, and make the failures listed below pass without "
            "breaking a check that passes.",
        ]
    if unquoted:
        lines.append(
            "More public failures in every run (run the registered command to see the output):\n"
            + json.dumps(unquoted, ensure_ascii=False)
        )
    lines.extend(
        [
            "Registered checks that passed in every run:\n"
            + json.dumps([named(name) for name in passed], ensure_ascii=False),
            "Not conclusive in this environment:\n"
            + json.dumps(
                [{"name": name, "class": checks[name].get("class"),
                  "runs": [run.get("result") for run in checks[name].get("runs", [])]} for name in inconclusive],
                ensure_ascii=False,
            ),
            "",
            build_runtime_handoff_instructions(),
        ]
    )
    return "\n".join(lines) + worker_evidence_guidance()


class _Stage:
    def __init__(
        self, controller: Any, runtime: Any, output: Path, turn_root: Path, budget: Any, window: Any,
        checks: list[dict[str, Any]], resolved: Any = None,
    ) -> None:
        self.controller, self.runtime, self.output, self.turn_root = controller, runtime, output, turn_root
        self.budget, self.window, self.checks = budget, window, checks
        # The execution binding a side call to the check-method side needs; the
        # stage asks nothing without it.
        self.resolved = resolved
        self.names: list[str] = []
        self.scope = ""
        self.marker: dict[str, Any] | None = None

    # -- records -------------------------------------------------------

    def _marker(self, state: Any) -> dict[str, Any]:
        saved = self.controller._progress(state).get("partial_review_feedback")
        if isinstance(saved, dict) and saved.get("schema") == SCHEMA and isinstance(saved.get("rounds"), list):
            return saved
        return {"schema": SCHEMA, "status": "observing", "rounds": [], "consecutive_stalls": 0}

    def _persist(self, state: Any, marker: dict[str, Any]) -> Any:
        return self.controller._advance(
            self.runtime, state, self.controller._phase(state), partial_review_feedback=marker
        )

    def _describe(self, state: Any, marker: dict[str, Any]) -> None:
        review = self.controller._invocation.public_review
        reviewed = sorted({check["criterion_id"] for check in self.checks})
        required = [value for value in review.required_criteria if isinstance(value, str)]
        marker["review"] = {
            "reason": review.reason,
            "reviewed_count": len(reviewed),
            "required_count": len(required) or review.required_count,
            "criterion_index": review.criterion_index,
            "reviewed_criteria": reviewed,
            # Still required by the task and still unverified.
            "unverified_criteria": [value for value in required if value not in reviewed],
        }
        marker.update(complete_review=False, p1_admitted=False, accepted=False, delivered=False)
        definitions = {row["name"]: row for row in state.checks}
        marker["checks"] = [
            {
                "name": "suite-" + check["id"],
                "criterion_id": check["criterion_id"],
                "criterion_index": check["criterion_index"],
                "version": definitions["suite-" + check["id"]].get("version"),
                "fingerprint": definitions["suite-" + check["id"]].get("fingerprint"),
            }
            for check in self.checks
            if "suite-" + check["id"] in self.names
        ]

    # -- registration and observation ----------------------------------

    def _register(self, state: Any) -> Any:
        from .suite import register_reviewed_checks

        state = register_reviewed_checks(self.runtime, state, self.checks)
        self.controller._invocation.state = state
        definitions = {row["name"]: row for row in state.checks}
        self.names = [
            "suite-" + check["id"]
            for check in self.checks
            if definitions.get("suite-" + check["id"], {}).get("disposition") in ("pending", "admitted")
        ]
        # The comparison is valid only between observations of the same contract and definitions.
        self.scope = _digest(
            [state.contract_revision, [[name, definitions[name].get("fingerprint")] for name in self.names]]
        )
        return state

    def _deadline(self) -> float:
        deadline = float(self.budget.purpose_deadline(self.window, "implementation"))
        soft = self.controller._soft_deadline
        return deadline if soft is None else min(deadline, float(soft))

    @staticmethod
    def _rows(state: Any) -> dict[str, dict]:
        """Results of the current candidate's last run, bound to the registered definitions."""
        verification = state.verification
        if verification is None or verification.candidate != state.candidate:
            return {}
        definitions = {row["name"]: row for row in state.checks}
        rows: dict[str, dict] = {}
        for row in verification.check_results or ():
            definition = definitions.get(row.get("name"))
            if (
                definition is not None
                and row.get("source") == "derived"
                and row.get("fingerprint") == definition.get("fingerprint")
                and row.get("command") == definition.get("command")
            ):
                rows[row["name"]] = row
        return rows

    def _observe(self, state: Any, *, confirm_passes: bool) -> tuple[Any, dict[str, Any]]:
        """Run the registered reviewed checks on the current candidate with Core's verifier.

        The first run decides whether a second is needed, except after a
        feedback turn, where a pass also has to be seen twice.
        """
        controller, budget = self.controller, self.budget
        per_check: dict[str, list[dict[str, Any]]] = {name: [] for name in self.names}
        runs: list[dict[str, Any]] = []
        required = 1
        unavailable: str | None = None
        number = 0
        while number < required:
            number += 1
            deadline = self._deadline()
            stop = "invocation_stopped" if controller._abort.is_set() else budget.stop_reason(deadline)
            if stop is not None and stop != "role_budget_exhausted":
                unavailable = stop
                break
            started = budget.clock()
            state = self.runtime.verify_candidate(state.work_id, expected_revision=state.revision, deadline=deadline)
            controller._invocation.state = state
            finished = budget.clock()
            verification = state.verification
            if verification is None or verification.candidate != state.candidate:
                unavailable = "observation_unavailable"
                break
            methods, _ = method_diagnosis(state)
            rows = self._rows(state)
            run_id = Path(str(verification.artifact)).parent.name
            runs.append(
                {
                    "run": number,
                    "status": verification.status,
                    "verification": str(verification.artifact),
                    "duration_seconds": round(max(0.0, finished - started), 3),
                }
            )
            for name in self.names:
                row = rows.get(name)
                entry: dict[str, Any] = {"run": number, "result": _run_result(row, name in methods)}
                if row is not None:
                    entry["exit_code"] = row.get("exit_code")
                    entry["output_sha256"] = _digest([row.get("stdout_tail"), row.get("stderr_tail")])
                    if entry["result"] == "failed":
                        entry["symptom_sha256"] = symptom(row, run_id)
                        entry["stdout_tail"] = _tail(row.get("stdout_tail"))
                        entry["stderr_tail"] = _tail(row.get("stderr_tail"))
                    if isinstance(row.get("duration_seconds"), (int, float)):
                        entry["duration_seconds"] = round(float(row["duration_seconds"]), 3)
                if name in methods:
                    entry["method_prerequisite"] = methods[name]
                if row is not None and isinstance(row.get("dependency_prerequisite"), dict):
                    entry["dependency_prerequisite"] = row["dependency_prerequisite"]
                if row is not None and isinstance(row.get("dependency_handoff"), dict):
                    entry["dependency_handoff"] = {
                        key: row["dependency_handoff"].get(key) for key in ("status", "reason", "roots")
                    }
                per_check[name].append(entry)
            if verification.status not in ("passed", "failed"):
                # A run that was cut short says nothing a second run could confirm.
                unavailable = "observation_unavailable"
                break
            first_run_all_passed = all(entries[0]["result"] == "passed" for entries in per_check.values())
            if number == 1 and (confirm_passes or not first_run_all_passed):
                required = OBSERVATION_RUNS
        checks = {}
        quoted = 0
        for name in self.names:
            entries = per_check[name]
            label = _classify(entries, required)
            # The record keeps the output an author's turn may quote: one run
            # of a failure that repeated itself, every run of one that did not.
            kept: list[dict[str, Any]] = []
            if label in REPEATED_FAILURES and quoted < MAX_QUOTED_FAILURES:
                quoted += 1
                kept = entries[-1:] if label == "reproduced" else entries
            for entry in entries:
                if not any(entry is row for row in kept):
                    entry.pop("stdout_tail", None)
                    entry.pop("stderr_tail", None)
            checks[name] = {"class": label, "runs": entries}
        observation = {
            "candidate_tree": state.candidate.tree,
            "candidate_checkpoint": state.candidate.checkpoint,
            "check_scope": self.scope,
            "runs_required": required,
            "runs": runs,
            "checks": checks,
            "observed_seconds": round(sum(run["duration_seconds"] for run in runs), 3),
        }
        if unavailable is not None:
            observation["unavailable"] = unavailable
        return state, observation

    # -- one question to the side that wrote the checks ---------------------

    def _coverage_admission(self, observation: dict[str, Any]) -> tuple[str | None, float]:
        """The remaining admission of one read-only side call, not of an author turn.

        The question is worth asking only while the draft can still be observed
        again afterwards: a registered observation nobody can run would turn a
        finished subset into an unavailable one.
        """
        controller, budget, args = self.controller, self.budget, self.controller._args
        deadline = self._deadline()
        if controller._abort.is_set():
            return "invocation_stopped", deadline
        if controller._model_window_closed():
            return "window_budget_exhausted", deadline
        if args.cutoff_at_unix is not None and budget.clock() >= args.cutoff_at_unix:
            return "cutoff_reached", deadline
        stop = budget.stop_reason(deadline)
        if stop is not None:
            return stop, deadline
        observed = float(observation.get("observed_seconds") or 0.0)
        per_run = observed / max(1, len(observation.get("runs") or ()))
        if deadline - budget.clock() < OBSERVATION_RUNS * per_run:
            return "insufficient_time", deadline
        return None, deadline

    def _coverage_inputs(self, state: Any, observation: dict[str, Any]) -> tuple[dict, dict, dict]:
        """The reviewed criteria, their registered commands and their passing runs.

        Only a criterion whose wording the carriage states can be re-checked:
        the obligation has to come from the contract the method was reviewed
        against, never from this stage. An observation this stage itself added
        is not one of the commands the method wrote. A command the registration
        path hands to another shell is listed as its review returned it and as
        it is registered, so repeating it in either form is no new observation.
        """
        definitions = {row["name"]: row for row in state.checks}
        criteria: dict[str, str] = {}
        commands: dict[str, list[str]] = {}
        passes: dict[str, int] = {}
        for check in self.checks:
            name = "suite-" + check["id"]
            criterion, text = check["criterion_id"], check.get("criterion_text")
            if name not in self.names or check.get("supplied") or type(text) is not str or not text.strip():
                continue
            criteria[criterion] = text
            known = commands.setdefault(criterion, [])
            # Both forms of the same method: what the review returned, and what
            # Core actually runs after the registration path chose its shell.
            for form in (check["command"], definitions[name]["command"]):
                if form not in known:
                    known.append(form)
            runs = observation["checks"].get(name, {}).get("runs", ())
            passes[criterion] = passes.get(criterion, 0) + sum(1 for run in runs if run.get("result") == "passed")
        return criteria, commands, passes

    def _audit(self, state: Any, observation: dict[str, Any], row: dict[str, Any]) -> str:
        """What a side that did not propose this command established about it.

        A command this stage asked for is not the independently reviewed method
        of its criterion: the side whose own coverage was in question wrote it,
        quoting the requirement proves nothing about what it asserts, and a
        failure of it would reach the implementer as a defect of the product.
        So exactly these bytes and this expected result are audited against the
        original public requirement, from the frozen baseline and without the
        candidate, before the command can enter the subset.
        """
        from . import coverage_counterexample as counterexample

        refusal, deadline = self._coverage_admission(observation)
        if refusal is not None:
            return "not_admitted"
        definitions = {definition["name"]: definition for definition in state.checks}
        registered = [
            definitions["suite-" + check["id"]]["command"]
            for check in self.checks
            if check["criterion_id"] == row["criterion_id"]
            and not check.get("supplied")
            and "suite-" + check["id"] in self.names
        ]
        text, failure = counterexample.ask(
            self.controller, self.output, self.budget, state, self.resolved, counterexample.review_prompt(
                state.contract,
                state.constraints,
                row["criterion_id"],
                row["criterion_text"],
                registered,
                row["command"],
                row["observation"],
            ), deadline, stage=counterexample.REVIEW_STAGE,
        )
        if failure is not None:
            return failure
        return counterexample.approval(text, criterion_id=row["criterion_id"], command=row["command"])

    def _coverage(self, state: Any, marker: dict[str, Any], observation: dict[str, Any]) -> tuple[Any, bool]:
        """Ask once for an observation the registered commands of a criterion do not make.

        Returns the state and whether a new check was registered. Every other
        outcome -- nothing to ask about, no admission left, a failed call, an
        answer that proposes nothing usable, a proposal no independent audit
        approved, a registration that does not take -- is recorded and leaves
        the registered subset, the draft and the evidence already observed
        exactly as they were. The reply is never believed twice: a proposal
        becomes a Core check only once an audit independent of its proposer
        stood behind exactly its bytes, and only running it says anything
        about the candidate.
        """
        from . import coverage_counterexample as counterexample

        criteria, commands, passes = self._coverage_inputs(state, observation)
        reviewed = sorted(criteria)

        def recorded(
            status: str, registered: list[str], refusals: list[dict[str, Any]], asked: bool,
            reviews: list[dict[str, Any]] | None = None,
        ) -> Any:
            marker["coverage"] = counterexample.record(
                status=status, reviewed=reviewed, registered=registered, refusals=refusals, asked=asked,
                reviews=reviews,
            )
            return self._persist(state, marker)

        if not criteria:
            # No carried criterion states the wording a method could be held to.
            return recorded("unavailable", [], [], False), False
        refusal, deadline = self._coverage_admission(observation)
        if refusal is not None:
            return recorded("not_admitted", [], [], False), False
        text, failure = counterexample.ask(
            self.controller, self.output, self.budget, state, self.resolved, counterexample.prompt(
                state.contract, state.constraints, criteria, commands, passes
            ), deadline,
        )
        if failure is not None:
            return recorded(failure, [], [], failure == "call_failed"), False
        accepted, refusals = counterexample.proposals(text, criteria=criteria, commands=commands)
        if not accepted:
            status = "no_usable_proposal" if refusals else "sound"
            return recorded(status, [], refusals, True), False
        taken = {check["id"] for check in self.checks}
        index_of = {check["criterion_id"]: check["criterion_index"] for check in self.checks}
        added: list[dict[str, Any]] = []
        reviews: list[dict[str, Any]] = []
        for row in accepted:
            ordinal = index_of[row["criterion_id"]]
            # Above every number a generated criterion reply can carry, so a
            # review that completes later still registers its own checks under
            # their own names.
            number = MAX_GENERATED_CHECKS_PER_CRITERION + 1
            while f"ac{ordinal}-check{number}" in taken:
                number += 1
            identity = f"ac{ordinal}-check{number}"
            taken.add(identity)
            candidate = {
                "id": identity,
                "command": row["command"],
                "criterion_id": row["criterion_id"],
                "criterion_index": ordinal,
                "criterion_text": criteria[row["criterion_id"]],
                "observation": row["observation"],
            }
            approval = counterexample.approval_record(self._audit(state, observation, candidate), row["command"])
            reviews.append({"criterion_id": row["criterion_id"], **approval})
            if approval["status"] == "approved":
                added.append({**candidate, "approval": approval, "supplied": True})
        if not added:
            # The proposals were wrong, ambiguous, or got no usable audit. The
            # draft and the evidence that were already there are what stands.
            return recorded("not_approved", [], refusals, True, reviews), False
        before = list(self.checks)
        self.checks = [*before, *added]
        try:
            state = self._register(state)
        except (RuntimeContractError, RuntimeStateError, KeyError, TypeError, ValueError):
            self.checks = before
            state = self._register(state)
            return recorded("registration_failed", [], refusals, True, reviews), False
        registered = [name for name in self.names if name in {"suite-" + row["id"] for row in added}]
        if not registered:
            # Nothing was registered; keep the subset that was observed.
            self.checks = before
            state = self._register(state)
            return recorded("registration_failed", [], refusals, True, reviews), False
        marker["coverage"] = {
            **counterexample.record(
                status="registered", reviewed=reviewed, registered=registered, refusals=refusals, asked=True,
                reviews=reviews,
            ),
            "checks": [row for row in added if "suite-" + row["id"] in registered],
        }
        self._describe(state, marker)
        return self._persist(state, marker), True

    def _refresh_first(self, marker: dict[str, Any], state: Any, observation: dict[str, Any]) -> None:
        """Keep the first draft's counts over the subset that answered for it.

        An observation registered while Core still holds the first draft runs
        on that same draft, so its result belongs to those counts. One
        registered after a later draft was selected never ran on the first
        draft, and its counts stay what they were. So does a run of the grown
        subset that could not be completed: it measured nothing.
        """
        first = marker.get("first_draft")
        if (
            isinstance(first, dict)
            and not observation.get("unavailable")
            and first.get("candidate_tree") == state.candidate.tree
        ):
            first["counts"] = counts(observation)

    # -- the publishable draft -------------------------------------------

    def _selected(self, state: Any, observation: dict[str, Any]) -> dict[str, Any]:
        sealed = self.controller._stages(state).get("p0")
        sealed = sealed if isinstance(sealed, dict) else {}
        candidate = state.candidate
        value: dict[str, Any] = {
            "candidate_tree": candidate.tree,
            "candidate_checkpoint": candidate.checkpoint,
            "candidate_artifact": str(candidate.artifact),
            "observation": observation,
        }
        if (
            sealed.get("candidate_checkpoint") == candidate.checkpoint
            and sealed.get("candidate_tree") == candidate.tree
            and sealed.get("export_root") == "output"
            and isinstance(sealed.get("export"), str)
            and isinstance(sealed.get("export_sha256"), str)
        ):
            # The sealed stage export is the receipt this draft is delivered from.
            value.update(export=sealed["export"], export_sha256=sealed["export_sha256"])
        return value

    def _sealed_receipt(self, selected: dict[str, Any]) -> Any | None:
        from .harbor_unified.delivery import receipt_from_artifact

        export, expected = selected.get("export"), selected.get("export_sha256")
        if not isinstance(export, str) or not isinstance(expected, str):
            return None
        try:
            artifact = (self.output / export).resolve(strict=True)
            if not artifact.is_relative_to(self.output.resolve()):
                return None
            receipt = receipt_from_artifact(artifact)
            if (
                receipt.artifact_sha256 != expected
                or receipt.candidate.tree != selected.get("candidate_tree")
                or receipt.candidate.checkpoint != selected.get("candidate_checkpoint")
            ):
                return None
            verify_export(receipt)
        except NonDegradableIntegrityError:
            raise
        except (OSError, KeyError, TypeError, ValueError, RuntimeContractError, RuntimeStateError):
            return None
        return receipt

    def _retain(self, state: Any, selected: dict[str, Any]) -> bool:
        """Make the selected draft's sealed export the delivery authority of this invocation.

        The sealed stage export is preferred; when it is not usable the same
        Core candidate is exported again, as the review-quota repair does.
        """
        receipt = self._sealed_receipt(selected)
        if receipt is None:
            artifact = selected.get("candidate_artifact")
            if not isinstance(artifact, str) or not artifact:
                return False
            try:
                receipt = self.runtime.export_candidate(
                    CandidateRef(
                        state.work_id,
                        Path(artifact),
                        str(selected.get("candidate_checkpoint")),
                        str(selected.get("candidate_tree")),
                    ),
                    self.output / "exports" / f"partial-review-feedback-{uuid.uuid4().hex}",
                )
            except NonDegradableIntegrityError:
                raise
            except (OSError, KeyError, TypeError, ValueError, RuntimeContractError, RuntimeStateError):
                return False
        self.controller._partial_review_receipt = receipt
        return True

    # -- one feedback turn -------------------------------------------------

    def _admission(self, observation: dict[str, Any]) -> tuple[str | None, float]:
        from .suite import MIN_RECOVERY_TURN_SECONDS

        controller, budget, args = self.controller, self.budget, self.controller._args
        deadline = self._deadline()
        if controller._abort.is_set():
            return "invocation_stopped", deadline
        if controller._model_window_closed():
            return "window_budget_exhausted", deadline
        if args.cutoff_at_unix is not None and budget.clock() >= args.cutoff_at_unix:
            return "cutoff_reached", deadline
        stop = budget.stop_reason(deadline, purpose="implementation")
        if stop is not None:
            return stop, deadline
        # The author's turn ends early enough for its draft to be observed twice
        # before the same deadline; a draft nobody can judge is never selected.
        minimum = min(MIN_RECOVERY_TURN_SECONDS, max(1.0, float(args.turn_timeout_seconds)))
        observed = float(observation.get("observed_seconds") or 0.0)
        per_run = observed / max(1, len(observation.get("runs") or ()))
        turn_deadline = deadline - OBSERVATION_RUNS * per_run
        if turn_deadline - budget.clock() < minimum:
            return "insufficient_time", deadline
        return None, turn_deadline

    def _round(
        self, state: Any, marker: dict[str, Any], basis: str, observation: dict[str, Any], deadline: float,
        *, evidence: str, follow: dict[str, Any] | None = None,
    ) -> tuple[Any, bool, str | None]:
        controller, runtime, budget = self.controller, self.runtime, self.budget
        prompt = feedback_prompt(state, marker, observation, follow)
        record: dict[str, Any] = {
            "round": len(marker["rounds"]) + 1,
            "admission_id": uuid.uuid4().hex,
            "admitted_at": budget.clock(),
            "status": "admitted",
            "basis_sha256": basis,
            # The failures handed to this turn, whatever draft showed them.
            "evidence_sha256": evidence,
            # The rejected draft this turn continues from (None: the selected draft).
            "from_round": None if follow is None else follow["round"],
            "from_tree": state.candidate.tree,
            "from_checkpoint": state.candidate.checkpoint,
            "feedback_checks": {
                name: row.get("class")
                for name, row in sorted(observation["checks"].items())
                if row.get("class") in REPEATED_FAILURES
            },
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "deadline_unix": deadline,
        }
        marker["rounds"].append(record)
        marker["status"] = "admitted"
        # Persist the admission before the external call. A crash after this
        # point resumes fail-closed through the existing p0_started path.
        state = controller._advance(runtime, state, "p0_started", partial_review_feedback=marker)
        release_recovered_views((runtime.workspace,))
        handle = runtime.begin_execution(state.work_id, expected_revision=state.revision, context=prompt, draft=True)
        author = controller._adapters[0]
        # The adapter keeps a failure once it has one; only what this turn adds is this turn's.
        latched = {name: getattr(author, name, None) for name in ("budget_failure", "configuration_failure")}
        wrapped = BudgetedAdapter(author, budget, purpose="implementation", deadline=deadline)
        try:
            dependency = dependency_scope_for(
                controller, runtime, handle, role="P0", deadline=deadline, clock=budget.clock
            )
            try:
                with dependency:
                    result = wrapped.run_turn(
                        TurnRequest(
                            role="worker",
                            prompt=prompt,
                            workdir=handle.workdir,
                            timeout_seconds=controller._args.turn_timeout_seconds,
                            artifact_dir=handle.artifact_dir,
                        )
                    )
            except DependencyIntegrityError as exc:
                controller._reset_dependency_failure(runtime, state, handle, role="P0", exc=exc)
                raise
            dependency_report = dependency.report()
            if dependency_report is not None:
                record["dependency_environment"] = dependency_report
            refusal = wrapped.stopped
            if refusal is None and author.budget_failure == "TurnBudgetExhausted":
                refusal = "turn_window_spent"
            if refusal is not None:
                # No native turn ran. Release the staged handle and close the
                # unstarted Core operation; never save it over the saved draft.
                handle.close()
                try:
                    state = runtime.reset_operation(
                        state.work_id,
                        expected_revision=state.revision,
                        reason=f"partial-review feedback refused before native invocation: {refusal}",
                        executor_stopped=True,
                    )
                except (RuntimeContractError, RuntimeStateError) as exc:
                    raise RuntimeStateError(
                        f"not_auto_resumable: refused partial-review feedback turn could not be closed: {exc}"
                    ) from exc
                record.update(status="refused", ran=False, refused_reason=refusal, finished_at=budget.clock())
                state = controller._advance(runtime, state, "p0_saved", partial_review_feedback=marker)
                return state, False, refusal
            bench = dict(state.advisory["benchmark"])
            bench.update(
                worker_turns=int(bench.get("worker_turns", 0)) + len(wrapped.results),
                ready=result.status == "completed"
                and re.search(r"(?im)^\s*PACT_REVIEW_READY\s*$", result.final_text) is not None,
                milestone_ready=result.status == "completed"
                and re.search(r"(?im)^\s*PACT_MILESTONE_READY\s*$", result.final_text) is not None,
                last_worker_status=result.status,
            )
            progress = controller._progress(state)
            # The new draft is sealed right after the save. A crash in between
            # must not leave the active stage pointing at its predecessor.
            progress["stages"] = {key: row for key, row in controller._stages(state).items() if key != "p0"}
            progress["phase"] = "p0_saved"
            record.update(status="saved", ran=True, saved_at=budget.clock(), worker_status=result.status)
            marker["status"] = "saved"
            progress["partial_review_feedback"] = marker
            summary = result.final_text or result.stderr_tail or f"Worker {result.status}; partial files retained."
            state = runtime.save_candidate(
                handle,
                summary=summary,
                advisory={**state.advisory, "benchmark": bench, controller._plugin.spec.progress_key: progress},
            )
        finally:
            handle.close()
        controller._invocation.state = state
        # A turn that timed out is judged like any other draft: its failure is
        # recorded with the turn and does not rename why the invocation ends.
        failures = {
            name: str(getattr(author, name))[:200]
            for name, earlier in latched.items()
            if getattr(author, name, None) and getattr(author, name) != earlier
        }
        if failures:
            record["worker_failure"] = failures
        if "configuration_failure" in failures:
            # A drifted worker configuration is named by the result record of
            # every invocation; the outcome says the same, as after any turn.
            controller._note_role_failures()
        return state, True, None

    def _settle(self, state: Any, marker: dict[str, Any]) -> tuple[Any, bool]:
        """Seal, observe and judge the draft of the last saved turn; never call the author again."""
        controller, budget = self.controller, self.budget
        record = marker["rounds"][-1]
        selected = marker["selected"]
        if "p0" not in controller._stages(state):
            state = controller._seal_p0(self.runtime, self.output, self.turn_root, state)
        record.update(candidate_tree=state.candidate.tree, candidate_checkpoint=state.candidate.checkpoint)
        before = selected["observation"]
        unchanged = state.candidate.tree == selected["candidate_tree"]
        if unchanged or state.candidate.tree == record.get("from_tree"):
            # A new checkpoint of the same tree is no new evidence.
            decision = {"selected": False, "reason": "unchanged_draft", "fixed": [], "lost": []}
            observation = None
        else:
            state, observation = self._observe(state, confirm_passes=True)
            decision = decide(before, observation)
        # The delivery is judged against the selected draft. Progress is a check
        # this turn was handed, failing in every run of the draft it started
        # from, that passes in every run now.
        handed = record.get("feedback_checks")
        after = observation.get("checks") if observation and decision["reason"] != "not_comparable" else None
        progress = sorted(
            name
            for name in (handed if isinstance(handed, dict) else ())
            if isinstance(after, dict) and isinstance(after.get(name), dict) and after[name].get("class") == "passed"
        )
        record.update(
            status="finished",
            finished_at=budget.clock(),
            decision="later_draft_selected" if decision["selected"] else "previous_draft_kept",
            reason=decision["reason"],
            fixed=decision["fixed"],
            lost=decision["lost"],
            progress=progress,
            observation=observation,
        )
        if decision["selected"]:
            marker["selected"] = self._selected(state, observation)
            marker["consecutive_stalls"] = 0
            # The current Core candidate is the selected draft again.
            controller._partial_review_receipt = None
        else:
            # A rejected draft that still repaired what its turn was handed
            # resumes progress; only a turn that repaired nothing is a stall.
            marker["consecutive_stalls"] = 0 if progress else int(marker.get("consecutive_stalls", 0)) + 1
            if unchanged:
                # Core's candidate is the kept tree under another checkpoint. It
                # stands for the draft it repeats, with the observation that tree
                # already has, so the Work is not left on an unselected draft.
                marker["selected"] = self._selected(state, before)
                controller._partial_review_receipt = None
        marker["status"] = "observing"
        return self._persist(state, marker), bool(decision["selected"])

    # -- the stage ---------------------------------------------------------

    def run(self, state: Any) -> tuple[Any, int]:
        controller, budget = self.controller, self.budget
        marker = self.marker = self._marker(state)
        turns = 0
        # An observation an earlier invocation of this Work added belongs to the
        # subset as much as the carried reviewed checks do.
        self.checks = [*self.checks, *recorded_coverage(marker, self.checks)]
        if interrupted_round({"partial_review_feedback": marker}):
            raise RuntimeStateError(
                "not_auto_resumable: partial-review feedback turn was admitted but its candidate was not saved"
            )
        try:
            state = self._register(state)
        except (RuntimeContractError, RuntimeStateError, KeyError, TypeError, ValueError) as exc:
            marker["registration_error"] = f"{type(exc).__name__}: {exc}"[:500]
            return self._finish(state, marker, "registration_unavailable"), turns
        if not self.names:
            return self._finish(state, marker, "registration_unavailable"), turns
        self._describe(state, marker)
        selected = marker.get("selected")
        selected = selected if isinstance(selected, dict) and isinstance(selected.get("observation"), dict) else None
        if _unsettled(marker, state):
            # ``resume`` settles an earlier invocation before a review can start.
            # Reaching this point with one unsettled is no state to act on.
            raise RuntimeStateError(
                "not_auto_resumable: partial-review feedback of an earlier invocation was not settled"
            )
        if (
            selected is None
            or selected["observation"].get("check_scope") != self.scope
            # An observation that could not be made earlier is made now; it never had a turn.
            or selected["observation"].get("unavailable")
        ):
            state, observation = self._observe(state, confirm_passes=False)
            marker["selected"] = self._selected(state, observation)
            if "first_draft" not in marker:
                marker["first_draft"] = {
                    "candidate_tree": state.candidate.tree,
                    "candidate_checkpoint": state.candidate.checkpoint,
                    "counts": counts(observation),
                }
            state = self._persist(state, marker)
        # The rejected draft a further turn continues from, when one has earned it.
        follow: dict[str, Any] | None = None
        while True:
            selected = marker["selected"]
            observation = selected["observation"] if follow is None else follow["observation"]
            if observation.get("unavailable"):
                return self._finish(state, marker, "observation_unavailable"), turns
            tally = counts(observation)
            if not any(tally[label] for label in REPEATED_FAILURES):
                if follow is None and marker.get("coverage") is None and tally["passed"] == len(self.names):
                    # Every check of this subset passes on the draft this
                    # invocation would deliver. That is the decision point,
                    # whether it is the saved draft or one a feedback turn
                    # repaired: before the subset reports that it found
                    # nothing, the side that wrote those commands re-checks
                    # them against the public contract once, and an approved
                    # observation of its own is then run on this draft like
                    # any other check. It is asked once per Work, so a
                    # recorded answer, a repeated recovery and an exhausted
                    # admission all come back here and stop.
                    state, added = self._coverage(state, marker, observation)
                    if added:
                        state, observation = self._observe(state, confirm_passes=False)
                        marker["selected"] = self._selected(state, observation)
                        self._refresh_first(marker, state, observation)
                        state = self._persist(state, marker)
                    continue
                stop = "all_reviewed_checks_passed" if tally["passed"] == len(self.names) else "no_repeated_failure"
                return self._finish(state, marker, stop), turns
            failures = sorted(
                # A failure that repeats itself is identified by what it
                # showed; one that does not, by the check alone.
                [
                    name,
                    row["class"],
                    row["runs"][0].get("symptom_sha256") if row["class"] == "reproduced" else "",
                ]
                for name, row in observation["checks"].items()
                if row.get("class") in REPEATED_FAILURES
            )
            tree = selected["candidate_tree"] if follow is None else observation["candidate_tree"]
            basis = _digest([state.work_id, tree, self.scope, failures])
            evidence = _digest([self.scope, failures])
            if any(row.get("basis_sha256") == basis and row.get("ran") is True for row in marker["rounds"]) or (
                follow is not None
                and any(row.get("evidence_sha256") == evidence and row.get("ran") is True for row in marker["rounds"])
            ):
                # The same failures of the same draft already had their turn. A
                # further turn needs failures that no turn was handed before.
                return self._finish(state, marker, "same_feedback_repeated"), turns
            refusal, deadline = self._admission(observation)
            if refusal is not None:
                return self._finish(state, marker, refusal), turns
            if not self._retain(state, selected):
                # Without a sealed receipt of the current draft a later draft could not be undone.
                return self._finish(state, marker, "round_not_started"), turns
            state, ran, refusal = self._round(
                state, marker, basis, observation, deadline, evidence=evidence, follow=follow
            )
            if not ran:
                return self._finish(state, marker, refusal or "round_not_started"), turns
            turns += 1
            state, chosen = self._settle(state, marker)
            follow = None if chosen else follow_up(marker["rounds"][-1], self.scope, state.candidate)
            if not chosen and follow is None:
                return self._finish(state, marker, marker["rounds"][-1].get("reason", "unknown")), turns

    def resume(self, state: Any) -> tuple[Any, bool]:
        """Settle what an earlier invocation left; no review and no author is needed for it."""
        marker = self.marker
        selected = marker.get("selected")
        if (
            not isinstance(selected, dict)
            or not isinstance(selected.get("observation"), dict)
            or not self._retain(state, selected)
        ):
            raise RuntimeStateError(
                "not_auto_resumable: the draft kept by partial-review feedback can no longer be exported"
            )
        rounds = marker["rounds"]
        if rounds and isinstance(rounds[-1], dict) and rounds[-1].get("status") == "saved":
            # A saved turn whose draft was never judged. Its checks are the
            # registered ones the record names, as long as their definitions stand.
            definitions = {row["name"]: row for row in state.checks}
            self.names = [
                row["name"]
                for row in marker.get("checks", ())
                if isinstance(row, dict)
                and row.get("name") in definitions
                and definitions[row["name"]].get("fingerprint") == row.get("fingerprint")
                and definitions[row["name"]].get("disposition") in ("pending", "admitted")
            ]
            self.scope = _digest(
                [state.contract_revision, [[name, definitions[name].get("fingerprint")] for name in self.names]]
            )
            state, chosen = self._settle(state, marker)
            if chosen:
                # The saved draft is the selected one now: the Work continues like any other.
                return state, False
            return self._finish(state, marker, rounds[-1].get("reason", "unknown")), True
        # An earlier invocation kept the draft before the current one. The
        # current candidate is not judged again and nothing is built on it.
        return self._finish(state, marker, "previous_draft_retained"), True

    def _finish(self, state: Any, marker: dict[str, Any], stop: str) -> Any:
        marker["status"] = "finished"
        marker["stop"] = stop if stop in STOPS else "unknown"
        if self.controller._progress(state).get("partial_review_feedback") != marker:
            # A resumed invocation that finds nothing new to do records nothing new.
            marker["finished_at"] = self.budget.clock()
            state = self._persist(state, marker)
        self.controller._invocation.partial_review_feedback = projection(marker)
        try:
            write_json_atomic(
                self.output / ARTIFACT, json.loads(json.dumps(marker, ensure_ascii=True, default=str, sort_keys=True))
            )
        except OSError:
            pass  # The Work advisory keeps the same record.
        return state


def _record(progress: dict[str, Any]) -> dict[str, Any] | None:
    marker = progress.get("partial_review_feedback")
    if isinstance(marker, dict) and marker.get("schema") == SCHEMA and isinstance(marker.get("rounds"), list):
        return marker
    return None


def _unsettled(marker: dict[str, Any], state: Any) -> bool:
    """Whether Core's current candidate is a draft this stage saved and did not select."""
    rounds = [row for row in marker["rounds"] if isinstance(row, dict)]
    if rounds and rounds[-1].get("status") in ("admitted", "saved"):
        return True
    selected = marker.get("selected")
    return isinstance(selected, dict) and selected.get("candidate_checkpoint") != state.candidate.checkpoint


def measures_only(progress: dict[str, Any]) -> bool:
    """Whether the Work's registered checks are still only the reviewed part of an incomplete review.

    Core's verification of them is then a measurement of this stage. It is not
    the public verification of the invocation: only a complete review registers
    the checks that one is made of. The phases are the ones before a review
    completes and binds; the stage's record decides nothing after them.
    """
    return _record(progress) is not None and progress.get("phase") in (
        "p0_started",
        "p0_saved",
        "clarification_started",
    )


def _verified(receipt: Any) -> bool:
    try:
        verify_export(receipt)
    except NonDegradableIntegrityError:
        raise
    except (OSError, KeyError, TypeError, ValueError, RuntimeContractError, RuntimeStateError):
        return False
    return True


def kept_draft(controller: Any, runtime: Any, output: Path, state: Any) -> Any | None:
    """The receipt to deliver while Core's current candidate is a draft this stage did not select.

    The record decides, not the process that wrote it: an invocation that
    resumes the Work and stops before the stage runs again still delivers the
    selected draft. ``None`` means the current candidate is the one to export.
    """
    progress = controller._progress(state)
    marker = _record(progress)
    if marker is None or not measures_only(progress):
        return None
    selected = marker.get("selected")
    if not isinstance(selected, dict) or selected.get("candidate_checkpoint") == state.candidate.checkpoint:
        return None
    receipt = controller._partial_review_receipt
    if (
        receipt is None
        or receipt.candidate.checkpoint != selected.get("candidate_checkpoint")
        # A receipt taken before a later turn is delivered only while its export still verifies.
        or not _verified(receipt)
    ):
        if not _Stage(controller, runtime, output, output, None, None, [])._retain(state, selected):
            raise RuntimeStateError(
                "not_auto_resumable: the draft kept by partial-review feedback can no longer be exported"
            )
        receipt = controller._partial_review_receipt
    return receipt


def projection(marker: dict[str, Any] | None) -> dict[str, Any] | None:
    """Counts and closed labels only: no ids, commands, paths, output or model text."""
    if not isinstance(marker, dict) or marker.get("schema") != SCHEMA:
        return None
    rounds = [row for row in marker.get("rounds", []) if isinstance(row, dict)]
    ran = [row for row in rounds if row.get("ran") is True]
    chosen = [row for row in ran if row.get("decision") == "later_draft_selected"]
    selected = marker.get("selected") if isinstance(marker.get("selected"), dict) else {}
    first = marker.get("first_draft") if isinstance(marker.get("first_draft"), dict) else {}
    checks = marker.get("checks")
    coverage = marker.get("coverage") if isinstance(marker.get("coverage"), dict) else {}
    added = coverage.get("registered")
    return {
        "schema": PROJECTION_SCHEMA,
        "status": marker.get("status"),
        "stop": marker.get("stop"),
        "reviewed_checks": len(checks) if isinstance(checks, list) else 0,
        "first_draft": first.get("counts"),
        "selected_draft": counts(selected.get("observation")),
        "rounds": len(ran),
        "rounds_selected": len(chosen),
        "selected": "later_draft" if chosen else "first_draft",
        # Only a question that actually added an observation is reported.
        **({"coverage_checks": len(added)} if isinstance(added, list) and added else {}),
    }


def sanitize_projection(value: Any) -> dict[str, Any] | None:
    """Whitelist the terminal block; anything malformed is dropped as a whole."""
    if type(value) is not dict or value.get("schema") != PROJECTION_SCHEMA:
        return None

    def count(raw: Any) -> int | None:
        return raw if type(raw) is int and 0 <= raw <= _MAX_COUNT else None

    def tally(raw: Any) -> dict[str, int] | None:
        if type(raw) is not dict:
            return None
        result = {}
        for label in CHECK_CLASSES:
            number = count(raw.get(label))
            if number is None:
                return None
            result[label] = number
        return result

    status, stop, selected = value.get("status"), value.get("stop"), value.get("selected")
    if type(status) is not str or status not in ("finished", "observing", "admitted", "saved"):
        return None
    if type(selected) is not str or selected not in ("first_draft", "later_draft"):
        return None
    reviewed, rounds, chosen = count(value.get("reviewed_checks")), count(value.get("rounds")), count(
        value.get("rounds_selected")
    )
    if reviewed is None or rounds is None or chosen is None or chosen > rounds:
        return None
    result: dict[str, Any] = {
        "schema": PROJECTION_SCHEMA,
        "status": status,
        "stop": stop if type(stop) is str and stop in STOPS else "unknown",
        "reviewed_checks": reviewed,
        "rounds": rounds,
        "rounds_selected": chosen,
        "selected": selected,
    }
    for key in ("first_draft", "selected_draft"):
        numbers = tally(value.get(key))
        if numbers is not None:
            result[key] = numbers
    added = count(value.get("coverage_checks"))
    if added:
        result["coverage_checks"] = added
    return result


def _stage_fault(controller: Any, runtime: Any, output: Path, stage: _Stage, state: Any, exc: Exception) -> Any:
    """Record a fault of the optional stage; the draft its record names is still what is delivered."""
    summary = projection(stage.marker) or {
        "schema": PROJECTION_SCHEMA,
        "reviewed_checks": len(stage.names),
        "rounds": 0,
        "rounds_selected": 0,
        "selected": "first_draft",
    }
    controller._invocation.partial_review_feedback = {**summary, "status": "observing", "stop": "stage_error"}
    try:
        write_json_atomic(
            output / ARTIFACT,
            {"schema": SCHEMA, "status": "stage_error", "error": f"{type(exc).__name__}: {exc}"[:2000]},
        )
    except OSError:
        pass
    current = runtime.read_work(state.work_id)
    controller._invocation.state = current
    return current


def resume(
    controller: Any, runtime: Any, output: Path, turn_root: Path, budget: Any, window: Any, state: Any
) -> tuple[Any, bool]:
    """Settle the stage of an earlier invocation of this Work before a review can start.

    Returns the state and whether the invocation ends here. Core has no
    operation that makes an earlier draft the current candidate again, so a
    draft this stage saved and did not select stays Core's candidate. A review
    must not bind that draft and no later stage may build on it: a saved draft
    that was never judged is judged now, without another author turn, and a
    Work whose earlier draft was kept delivers that draft and goes no further.
    """
    marker = _record(controller._progress(state))
    if marker is None or state.status != "active" or state.acceptance is not None or state.delivery is not None:
        return state, False
    if interrupted_round({"partial_review_feedback": marker}):
        raise RuntimeStateError(
            "not_auto_resumable: partial-review feedback turn was admitted but its candidate was not saved"
        )
    if not _unsettled(marker, state):
        return state, False
    stage = _Stage(controller, runtime, output, turn_root, budget, window, [])
    stage.marker = marker
    review = marker.get("review")
    reason = review.get("reason") if isinstance(review, dict) else None
    try:
        state, ended = stage.resume(state)
    except (NonDegradableIntegrityError, RuntimeStateError):
        raise
    except (RuntimeContractError, OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        state, ended = _stage_fault(controller, runtime, output, stage, state, exc), True
    if ended and controller._invocation.stop_reason == "not_started" and type(reason) is str and reason:
        # The Work stops where its review stopped; this invocation started nothing new.
        controller._invocation.stop_reason = reason
    return state, ended


def run(
    controller: Any, runtime: Any, output: Path, turn_root: Path, budget: Any, window: Any, state: Any,
    resolved: Any = None,
):
    """Entry from the bootstrap: returns the state and the number of author turns that ran.

    ``resolved`` is the execution binding of this invocation. Without it the
    stage asks the check-method side nothing and behaves exactly as before.
    """
    checks = reviewed_checks(controller, state)
    if checks is None:
        return state, 0
    stage = _Stage(controller, runtime, output, turn_root, budget, window, checks, resolved)
    try:
        return stage.run(state)
    except (NonDegradableIntegrityError, RuntimeStateError):
        # Integrity and ownership failures stay failures of the invocation.
        raise
    except (RuntimeContractError, OSError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        # The stage is optional. A fault in it must not turn a saved draft into
        # an internal failure; the draft retained at admission is still delivered.
        return _stage_fault(controller, runtime, output, stage, state, exc), 0


__all__ = [
    "ARTIFACT",
    "OBSERVATION_RUNS",
    "PROJECTION_SCHEMA",
    "SCHEMA",
    "REPEATED_FAILURES",
    "decide",
    "feedback_prompt",
    "follow_up",
    "interrupted_round",
    "kept_draft",
    "measures_only",
    "projection",
    "recorded_coverage",
    "resume",
    "reviewed_checks",
    "run",
    "sanitize_projection",
    "symptom",
]
