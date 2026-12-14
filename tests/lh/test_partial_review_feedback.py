# Copyright (c) 2026 Chrys. All rights reserved.

"""Reviewed checks of an incomplete public review reach the author of the saved draft.

The scenario tests enter through the hosted run-json suite entry with the real
native plugin; only the model is scripted (see ``partial_review_support``).
What they assert is what a caller gets: the files in its workspace, the
``lh.finished`` event and the private report.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import replace
from types import SimpleNamespace

import pytest
from jiuwenswarm.pact_core.runtime import RuntimeContractError, RuntimeStateError

from jiuwenswarm.lh import LongHorizonBenchmark
from jiuwenswarm.lh import partial_review_feedback as feedback
from jiuwenswarm.lh.cli import arguments_from_namespace, build_parser
from jiuwenswarm.lh.planning_checkpoint import PlanningCheckpointError
from jiuwenswarm.lh.plugins.native import NativeClarification
from partial_review_support import (
    BENCHMARK_JOB,
    probe,
    COMMENTED,
    COMPLETE,
    DRAFT,
    NOISY_EMPTY_CHECK,
    REGRESSED,
    SUFFIX_REPAIRED,
    Script,
    intermittent_check,
    jump_clock,
    run_hosted,
    two_assertions_check,
    wordtools,
)
from test_public_criterion_lanes import ArtifactRunner, criterion_set, lane_cache
from test_unchanged_draft_retry import plugin as generic_plugin
from test_unchanged_draft_retry import trial

REVIEW_REASON = "public_evidence_unavailable"
ALL_PASSED = {"passed": 3, "reproduced": 0, "inconsistent": 0, "unreliable": 0, "environment": 0, "not_run": 0}
SUFFIX_FAILS = {**ALL_PASSED, "passed": 2, "reproduced": 1}
SUFFIX_CHECK = "suite-ac3-check1"
# The same behavior as REGRESSED in other bytes: a turn that proposes the same fix again.
REGRESSED_AGAIN = "# the same fix once more\n" + REGRESSED


def check_of(ordinal: int) -> str:
    """The published name of the check of the criterion at this position of the contract."""
    return f"suite-ac{ordinal}-check1"


def summary(run) -> dict:
    """The terminal block of the stage: counts and closed labels only."""
    return run.finished["partial_review_feedback"]


def public_failures(prompt: str) -> list[dict]:
    """The failures an author's turn was shown, as its prompt lists them."""
    return json.JSONDecoder().raw_decode(prompt.split("Public failures in every run:\n", 1)[1])[0]


def assert_review_still_incomplete(run, *, reviewed: int = 3) -> None:
    """Feedback changes neither why the invocation ends nor what the review established."""
    assert run.exit_code == 0
    assert run.finished["outcome"]["stop_reason"] == REVIEW_REASON
    assert run.finished["outcome"]["internal_failure"] is False
    review = run.finished["public_review"]
    assert (review["completed_count"], review["required_count"]) == (reviewed, reviewed + 1)
    assert run.report["long_horizon"]["phase"] == "p0_saved"
    assert run.report["internal_accepted"] is False and run.report["delivered"] is False
    # A measurement of the reviewed checks is not the public verification of the candidate.
    assert run.report["public_verification"] is None
    assert run.state.acceptance is None and run.state.delivery is None
    record = run.feedback
    if record is not None:
        assert (record["complete_review"], record["p1_admitted"], record["accepted"], record["delivered"]) == (
            False, False, False, False,
        )
        assert record["review"]["unverified_criteria"] == ["branch"]


# -- from a failing first draft to a patch the caller can collect -------------


@pytest.mark.asyncio
async def test_reproduced_failure_reaches_the_caller_as_a_repaired_patch(tmp_path):
    run = await run_hosted(tmp_path, Script(later_drafts=(SUFFIX_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert run.delivered_words() == SUFFIX_REPAIRED
    assert run.collectable() == ["textkit/__init__.py", "textkit/words.py"]
    assert summary(run) == {
        "schema": "jiuwenswarm/partial-review-feedback/v1",
        "status": "finished",
        "stop": "all_reviewed_checks_passed",
        "reviewed_checks": 3,
        "rounds": 1,
        "rounds_selected": 1,
        "selected": "later_draft",
        "first_draft": SUFFIX_FAILS,
        "selected_draft": ALL_PASSED,
    }
    # The checks are this Work's own reviewed ones, registered like those of a complete review.
    assert [(row["name"], row["source"], row["disposition"]) for row in run.state.checks] == [
        (check_of(1), "derived", "pending"),
        (check_of(2), "derived", "pending"),
        (SUFFIX_CHECK, "derived", "pending"),
    ]
    assert run.feedback["review"]["reviewed_criteria"] == ["export", "suffix", "unchanged"]
    # The author was told what failed, and that the task is larger than the checks.
    assert len(run.worker.author_prompts) == 2
    prompt = run.worker.author_prompts[1]
    (shown,) = public_failures(prompt)
    assert (shown["name"], shown["exit_code"]) == (SUFFIX_CHECK, 1)
    assert shown["observed"] == "the same failure in each of 2 runs"
    assert "custom suffix ignored" in shown["stderr_tail"]
    assert "cover only 3 of 4 criteria" in prompt
    assert "still required and still unverified" in prompt
    assert "textkit has no way to shorten text to a word budget" in prompt
    turn = run.feedback["rounds"][0]
    assert (turn["decision"], turn["reason"], turn["fixed"], turn["lost"]) == (
        "later_draft_selected", "repaired", [SUFFIX_CHECK], [],
    )
    assert run.feedback["consecutive_stalls"] == 0


@pytest.mark.asyncio
async def test_first_draft_that_passes_is_not_handed_back(tmp_path):
    run = await run_hosted(tmp_path, Script(first_draft=SUFFIX_REPAIRED, later_drafts=(COMPLETE,)))

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == SUFFIX_REPAIRED
    assert summary(run)["stop"] == "all_reviewed_checks_passed"
    assert (summary(run)["rounds"], summary(run)["selected"]) == (0, "first_draft")
    assert summary(run)["first_draft"] == ALL_PASSED
    # One passing run is enough when nothing has to be decided.
    assert run.feedback["selected"]["observation"]["runs_required"] == 1


@pytest.mark.asyncio
async def test_draft_that_breaks_a_passing_check_is_not_delivered_now_or_after_a_restart(tmp_path):
    # The rejected draft repaired the suffix, so its regression is handed back once; the author
    # proposes the same fix again and that turn repairs nothing.
    run = await run_hosted(tmp_path, Script(later_drafts=(REGRESSED, REGRESSED_AGAIN)), invocations=2)

    first, second = run.reports
    kept = first["long_horizon"]["partial_review_feedback"]
    assert (first["stop_reason"], kept["stop"]) == (REVIEW_REASON, "regressed")
    turn, again = kept["rounds"]
    assert (turn["decision"], turn["fixed"], turn["lost"]) == ("previous_draft_kept", [SUFFIX_CHECK], [check_of(2)])
    assert (again["decision"], again["from_round"], again["progress"]) == ("previous_draft_kept", 1, [])
    # Core's candidate is the later draft; the export is the sealed first one.
    assert first["export_status"] == "exported_from_partial_review_feedback"
    assert first["core_candidate"]["tree"] != first["candidate"]["tree"] == kept["first_draft"]["candidate_tree"]
    assert first["public_verification"] is None
    # The restarted invocation builds nothing on the draft that was not selected: no review, no author.
    assert run.dispatches[1] == []
    assert len(run.worker.author_prompts) == 3
    assert (run.exit_code, run.finished["outcome"]["stop_reason"]) == (0, REVIEW_REASON)
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["rounds_selected"]) == (
        "previous_draft_retained", 2, 0,
    )
    assert second["export_status"] == "exported_from_partial_review_feedback"
    assert second["candidate"]["tree"] == first["candidate"]["tree"]
    assert run.report["long_horizon"]["phase"] == "p0_saved"
    assert run.delivered_words() == DRAFT


# -- the same result does not buy another turn ---------------------------------


@pytest.mark.asyncio
async def test_same_assertion_after_a_turn_ends_the_stage_whatever_scratch_path_and_runner_time(tmp_path):
    # Every run of this check writes into another scratch directory named in its assertion
    # message, and its runner reports another duration. A third turn would repair the failure;
    # it is never asked for.
    script = Script(
        reviewed=("export", "unchanged", "empty"),
        later_drafts=(COMMENTED, COMPLETE),
        checks={"empty": NOISY_EMPTY_CHECK},
    )
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 2
    assert run.delivered_words() == DRAFT
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["rounds_selected"]) == ("not_repaired", 1, 0)
    assert run.feedback["consecutive_stalls"] == 1
    noisy = run.feedback["selected"]["observation"]["checks"][check_of(3)]
    first, second = noisy["runs"]
    assert noisy["class"] == "reproduced"
    assert first["output_sha256"] != second["output_sha256"]
    assert first["symptom_sha256"] == second["symptom_sha256"]
    # One run speaks for both, in the author's turn and in the record.
    (shown,) = public_failures(run.worker.author_prompts[1])
    assert shown["observed"] == "the same failure in each of 2 runs"
    assert "whitespace-only text was kept" in shown["stderr_tail"]
    assert "stderr_tail" not in first and second["stderr_tail"] == shown["stderr_tail"]


@pytest.mark.asyncio
async def test_same_failures_of_the_same_tree_get_one_turn_even_across_a_restart(tmp_path):
    # The author's later turn changes nothing: a new checkpoint of the same tree.
    run = await run_hosted(tmp_path, Script(), invocations=2)

    first, second = run.reports
    kept = first["long_horizon"]["partial_review_feedback"]
    turn = kept["rounds"][0]
    assert kept["stop"] == "unchanged_draft"
    assert turn["candidate_tree"] == turn["from_tree"] and turn["candidate_checkpoint"] != turn["from_checkpoint"]
    assert turn["observation"] is None
    # The restarted invocation reviews again, finds the same failure of the same tree and asks nobody.
    assert_review_still_incomplete(run)
    assert "benchmark-worker" not in run.dispatches[1] and run.dispatches[1]
    assert len(run.worker.author_prompts) == 2
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["rounds_selected"]) == (
        "same_feedback_repeated", 1, 0,
    )
    assert summary(run)["selected_draft"] == SUFFIX_FAILS
    assert second["candidate"]["tree"] == first["candidate"]["tree"] == kept["first_draft"]["candidate_tree"]
    assert run.delivered_words() == DRAFT


@pytest.mark.asyncio
async def test_two_improvements_in_a_row_are_both_delivered(tmp_path):
    script = Script(reviewed=("export", "unchanged", "suffix", "empty"), later_drafts=(SUFFIX_REPAIRED, COMPLETE))
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run, reviewed=4)
    assert run.delivered_words() == COMPLETE
    assert (summary(run)["rounds"], summary(run)["rounds_selected"], summary(run)["selected"]) == (2, 2, "later_draft")
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 2, "reproduced": 2}
    assert summary(run)["selected_draft"] == {**ALL_PASSED, "passed": 4}
    first, second = run.feedback["rounds"]
    assert first["fixed"] == [SUFFIX_CHECK] and second["fixed"] == [check_of(4)]
    assert first["basis_sha256"] != second["basis_sha256"]
    assert run.feedback["consecutive_stalls"] == 0
    # The second turn is about the failure that is left, not about the repaired one.
    assert len(run.worker.author_prompts) == 3
    assert [row["name"] for row in public_failures(run.worker.author_prompts[1])] == [SUFFIX_CHECK, check_of(4)]
    assert [row["name"] for row in public_failures(run.worker.author_prompts[2])] == [check_of(4)]


# -- what the runs of one check may claim --------------------------------------


@pytest.mark.asyncio
async def test_runs_that_fail_differently_are_quoted_one_by_one(tmp_path):
    script = Script(
        reviewed=("export", "unchanged", "suffix", "empty"),
        later_drafts=(COMPLETE,),
        checks={"suffix": two_assertions_check(tmp_path / "runs.count"), "empty": NOISY_EMPTY_CHECK},
    )
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run, reviewed=4)
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 2, "reproduced": 1, "inconsistent": 1}
    turn = run.feedback["rounds"][0]
    assert turn["feedback_checks"] == {SUFFIX_CHECK: "inconsistent", check_of(4): "reproduced"}
    shown = {row["name"]: row for row in public_failures(run.worker.author_prompts[1])}
    # Two assertions with one exit status: both are shown, neither is called the cause.
    differing = shown[SUFFIX_CHECK]
    assert differing["observed"].startswith("a failure in each of 2 runs, but not the same one")
    assert [(row["exit_code"], row["stderr_tail"].strip().splitlines()[-1]) for row in differing["runs"]] == [
        (1, "AssertionError: length should be four"),
        (1, "AssertionError: order should be stable"),
    ]
    # One assertion whose output differs on every run is one failure, quoted once.
    repeated = shown[check_of(4)]
    assert repeated["observed"] == "the same failure in each of 2 runs" and "runs" not in repeated
    assert "whitespace-only text was kept" in repeated["stderr_tail"]
    # A check that fails on every run can be repaired, whatever its runs said.
    assert turn["decision"] == "later_draft_selected"
    assert sorted(turn["fixed"]) == [SUFFIX_CHECK, check_of(4)]
    assert run.delivered_words() == COMPLETE


def path_without_a_runtime_tool() -> tuple[str, str] | None:
    """A search path on which the commands these runs need resolve and one runtime tool does not."""
    entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    for tool in ("chromium", "cargo", "rustc", "cmake"):
        kept = os.pathsep.join(entry for entry in entries if not os.path.exists(os.path.join(entry, tool)))
        if shutil.which(tool, path=kept) is None and all(
            shutil.which(needed, path=kept) for needed in ("git", "sh", "python3")
        ):
            return tool, kept
    return None


@pytest.mark.asyncio
async def test_intermittent_and_missing_tool_results_never_reach_the_author(tmp_path, monkeypatch):
    # A tool the runtime supplies; the check runner records a lookup that fails before the command starts.
    narrowed = path_without_a_runtime_tool()
    if narrowed is None:
        pytest.skip("no search path here lacks a runtime tool and keeps git, sh and python3")
    missing, search_path = narrowed
    monkeypatch.setenv("PATH", search_path)
    script = Script(
        first_draft=SUFFIX_REPAIRED,
        later_drafts=(COMPLETE,),
        checks={"export": missing + " --version", "unchanged": intermittent_check(tmp_path / "runs.count")},
    )
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == SUFFIX_REPAIRED
    assert summary(run)["stop"] == "no_repeated_failure"
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 1, "unreliable": 1, "environment": 1}
    checks = run.feedback["selected"]["observation"]["checks"]
    assert [entry["result"] for entry in checks[check_of(2)]["runs"]] == ["failed", "passed"]
    assert checks[check_of(1)]["runs"][0]["method_prerequisite"] == {"kind": "tool_lookup", "value": missing}


# -- the original deadline --------------------------------------------------------


@pytest.mark.asyncio
async def test_deadline_reached_when_the_review_closes_leaves_the_draft_alone(tmp_path):
    holder = {}
    script = Script(later_drafts=(SUFFIX_REPAIRED,))
    script.on_review_closing = lambda: jump_clock(holder["controller"], 20_000.0)
    run = await run_hosted(
        tmp_path, script, before_invocation=lambda number, controller: holder.update(controller=controller)
    )

    assert run.exit_code == 0 and run.finished["outcome"]["stop_reason"] == REVIEW_REASON
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == DRAFT
    assert summary(run)["stop"] == "observation_unavailable"
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 0, "not_run": 3}


@pytest.mark.asyncio
async def test_draft_that_cannot_be_judged_before_the_deadline_is_not_delivered(tmp_path):
    holder = {}
    script = Script(later_drafts=(SUFFIX_REPAIRED,))
    script.on_later_turn = lambda turn: jump_clock(holder["controller"], 20_000.0)
    run = await run_hosted(
        tmp_path, script, before_invocation=lambda number, controller: holder.update(controller=controller)
    )

    assert run.exit_code == 0 and run.finished["outcome"]["stop_reason"] == REVIEW_REASON
    assert len(run.worker.author_prompts) == 2
    # The later draft would pass, but nobody could establish that in time.
    assert run.delivered_words() == DRAFT
    assert (summary(run)["stop"], summary(run)["rounds_selected"]) == ("observation_incomplete", 0)


# -- opting out, and the other workflow -----------------------------------------


@pytest.mark.asyncio
async def test_opt_out_leaves_the_draft_as_the_review_left_it(tmp_path):
    run = await run_hosted(tmp_path, Script(later_drafts=(SUFFIX_REPAIRED,)), "--no-partial-review-feedback")

    assert run.exit_code == 0 and run.finished["outcome"]["stop_reason"] == REVIEW_REASON
    assert "partial_review_feedback" not in run.finished
    assert run.feedback is None
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == DRAFT
    assert not run.state.checks and run.state.verification is None
    assert run.report["export_status"] == "exported"


@pytest.mark.asyncio
async def test_benchmark_workflow_has_no_feedback_stage(tmp_path):
    run = await run_hosted(tmp_path, Script(later_drafts=(SUFFIX_REPAIRED,)), job=BENCHMARK_JOB)

    assert run.exit_code == 0
    assert "partial_review_feedback" not in run.finished and run.feedback is None
    assert run.finished.get("public_review") is None
    assert not run.state.checks


# -- an interrupted invocation, and the one that follows it on the same Work --------


@pytest.mark.asyncio
async def test_stop_request_at_a_restart_still_delivers_the_kept_draft(tmp_path):
    def stop_as_the_second_starts(number, controller):
        if number == 2:
            bootstrap = controller._bootstrap

            def stopped(*args, **kwargs):
                controller._abort.set()
                return bootstrap(*args, **kwargs)

            controller._bootstrap = stopped

    run = await run_hosted(
        tmp_path,
        Script(later_drafts=(REGRESSED, REGRESSED_AGAIN)),
        invocations=2,
        before_invocation=stop_as_the_second_starts,
    )

    first, second = run.reports
    assert run.dispatches[1] == [] and len(run.worker.author_prompts) == 3
    # Nothing of the stage ran in the stopped invocation; its record still decides what is delivered.
    assert second["stop_reason"] == "invocation_stopped" and "partial_review_feedback" not in run.finished
    assert second["export_status"] == "exported_from_partial_review_feedback"
    assert second["candidate"]["tree"] == first["candidate"]["tree"] != second["core_candidate"]["tree"]
    assert run.delivered_words() == DRAFT


@pytest.mark.parametrize(
    ("interrupted_call", "refusal"),
    [
        # Before Core started the author's operation: the stage's own admission record refuses.
        ("release_recovered_views", "partial-review feedback turn was admitted but its candidate was not saved"),
        # After it started: Core finds its operation without a result and refuses first.
        ("dependency_scope_for", "not_auto_resumable"),
    ],
)
@pytest.mark.asyncio
async def test_turn_interrupted_before_its_save_is_never_replayed(tmp_path, monkeypatch, interrupted_call, refusal):
    real = getattr(feedback, interrupted_call)
    interrupted = []

    def interrupt_once(*args, **kwargs):
        if not interrupted:
            interrupted.append(True)
            raise RuntimeStateError("scripted interruption after the turn was admitted")
        return real(*args, **kwargs)

    monkeypatch.setattr(feedback, interrupted_call, interrupt_once)
    run = await run_hosted(tmp_path, Script(later_drafts=(SUFFIX_REPAIRED,)), invocations=2)

    first, second = run.reports
    assert interrupted and len(run.worker.author_prompts) == 1
    assert first["long_horizon"]["partial_review_feedback"]["rounds"][-1]["status"] == "admitted"
    assert run.dispatches[1] == []
    assert second["stop_reason"] == "not_auto_resumable"
    assert refusal in second["internal_failure"]["detail"]
    assert run.finished["outcome"]["internal_failure"] is True
    assert run.delivered_words() == DRAFT


@pytest.mark.asyncio
async def test_saved_draft_that_was_never_judged_is_settled_without_another_turn(tmp_path, monkeypatch):
    real = feedback._Stage._observe
    observations = []

    def stop_at_second(self, state, *, confirm_passes):
        observations.append(confirm_passes)
        if len(observations) == 2:
            raise RuntimeStateError("scripted interruption after the draft was saved")
        return real(self, state, confirm_passes=confirm_passes)

    monkeypatch.setattr(feedback._Stage, "_observe", stop_at_second)
    run = await run_hosted(tmp_path, Script(later_drafts=(SUFFIX_REPAIRED, COMPLETE)), invocations=2)

    first, second = run.reports
    unjudged = first["long_horizon"]["partial_review_feedback"]
    # The interrupted invocation delivers the draft it could vouch for.
    assert unjudged["rounds"][-1]["status"] == "saved"
    assert first["export_status"] == "exported_from_partial_review_feedback"
    assert first["candidate"]["tree"] == unjudged["first_draft"]["candidate_tree"]
    # The restarted one judges the saved draft before any review, then goes on as any Work
    # would: the review closes incomplete again and no failure is left to hand to anybody.
    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 2 and "benchmark-worker" not in run.dispatches[1]
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["rounds_selected"]) == (
        "all_reviewed_checks_passed", 1, 1,
    )
    assert second["export_status"] == "exported"
    assert run.delivered_words() == SUFFIX_REPAIRED


# -- the parts that decide, without a run -------------------------------------------


@pytest.mark.asyncio
async def test_only_checkpoints_that_still_prove_themselves_yield_checks(tmp_path):
    base = tmp_path / "review"
    criteria = criterion_set(3)
    # A reviewed criterion is read back only from inside the session of its own Work.
    children = [ArtifactRunner(base / "session" / f"child-{index}", tag=f"r{index}") for index in (1, 2, 3)]
    reviewer = lane_cache(base, children, concurrency=3)
    await reviewer.generate_public_verification("full prompt", acceptance_criteria=criteria)

    rows = reviewer.reviewed_public_checks("full prompt", criteria)
    # Each row names its criterion and the wording the method was reviewed against.
    assert rows == tuple(
        {
            "id": f"ac{index}-check1",
            "command": "python3 -m pytest tests/test_api.py",
            "criterion_index": index,
            "criterion_id": f"ac{index}",
            "criterion_text": f"Criterion {index}",
        }
        for index in (1, 2, 3)
    )
    assert NativeClarification._reviewed_public_checks(reviewer, "full prompt", criteria) == rows
    # Another contract or another prompt is another input: nothing was reviewed for it.
    assert reviewer.reviewed_public_checks("full prompt", criterion_set(4)) == ()
    assert reviewer.reviewed_public_checks("another prompt", criteria) == ()
    # A runner that cannot read reviewed checkpoints carries nothing.
    assert NativeClarification._reviewed_public_checks(SimpleNamespace(), "full prompt", criteria) == ()

    # A receipt changed after the review: the store is not trusted for any criterion.
    (receipt,) = (base / "session" / "child-2").glob("public-stage-public-verification-review-*.json")
    receipt.write_text(receipt.read_text() + " ")
    with pytest.raises(PlanningCheckpointError):
        reviewer.reviewed_public_checks("full prompt", criteria)
    assert NativeClarification._reviewed_public_checks(reviewer, "full prompt", criteria) == ()


def test_only_an_opt_out_changes_the_frozen_input(tmp_path, git_repo_factory):
    args = trial(tmp_path, git_repo_factory)
    default = LongHorizonBenchmark(args, plugin=generic_plugin([]))._frozen_input(b"task", args.output)
    # Default-on: a Work frozen before this option existed resumes with the same input.
    assert "partial_review_feedback" not in default
    opted_out = LongHorizonBenchmark(
        replace(args, partial_review_feedback=False), plugin=generic_plugin([])
    )._frozen_input(b"task", args.output)
    assert opted_out == {**default, "partial_review_feedback": False}
    with pytest.raises(RuntimeContractError, match="partial_review_feedback must be boolean"):
        replace(args, partial_review_feedback="no")


def test_command_line_switch_turns_the_stage_off():
    common = ["--task", "t.md", "--workdir", ".", "--output", "/tmp/output", "--task-id", "a", "--trial-id", "b"]
    assert arguments_from_namespace(build_parser().parse_args(common)).partial_review_feedback is True
    switched = build_parser().parse_args([*common, "--no-partial-review-feedback"])
    assert arguments_from_namespace(switched).partial_review_feedback is False


def failed(text: str, code: int = 1, *, run_id: str = "work-verify-1") -> dict:
    row = {"exit_code": code, "stdout_tail": "", "stderr_tail": text}
    return {"result": "failed", "exit_code": code, "symptom_sha256": feedback.symptom(row, run_id)}


PASSED = {"result": "passed", "exit_code": 0}


@pytest.mark.parametrize(
    ("runs", "required", "expected"),
    [
        ([PASSED, PASSED], 2, "passed"),
        ([PASSED], 1, "passed"),
        ([failed("AssertionError: a"), failed("AssertionError: a")], 2, "reproduced"),
        # One exit status, two assertions: the command fails, the failure is not the same.
        ([failed("AssertionError: length should be four"), failed("AssertionError: order should be stable")], 2,
         "inconsistent"),
        ([failed("AssertionError: a", 1), failed("AssertionError: a", 2)], 2, "inconsistent"),
        ([failed("AssertionError: a"), PASSED], 2, "unreliable"),
        ([PASSED, failed("AssertionError: a")], 2, "unreliable"),
        ([failed("AssertionError: a"), {"result": "environment", "exit_code": 127}], 2, "environment"),
        ([failed("AssertionError: a")], 2, "not_run"),
        ([failed("AssertionError: a"), {"result": "not_run"}], 2, "not_run"),
    ],
)
def test_classification_of_the_runs_of_one_check(runs, required, expected):
    assert feedback._classify(runs, required) == expected


def test_symptom_masks_what_belongs_to_the_run_and_nothing_else():
    def shown(text: str, run_id: str = "work-verify-20261205T010203Z-aaaa1111", code: int = 1) -> str:
        return feedback.symptom({"exit_code": code, "stdout_tail": text, "stderr_tail": ""}, run_id)

    scratch = tempfile.gettempdir()
    first = shown(
        "rootdir: /worktrees/repo/work-verify-20261205T010203Z-aaaa1111/verification-round-01\n"
        f"E   AssertionError: kept 5 of 4 words, see {scratch}/run-a1/observed.txt\n"
        "=== 1 failed in 0.12s ===\n"
    )
    second = shown(
        "rootdir: /worktrees/repo/work-verify-20261205T010207Z-bbbb2222/verification-round-01\n"
        f"E   AssertionError: kept 5 of 4 words, see {scratch}/run-b2/observed.txt\n"
        "=== 1 failed in 1.03s ===\n",
        run_id="work-verify-20261205T010207Z-bbbb2222",
    )
    # The run's checkout, its scratch directories and the runner's elapsed time are the run's.
    assert first == second
    # A number that is not a duration, another message or another exit status is another failure.
    assert first != shown("E   AssertionError: kept 6 of 4 words\n=== 1 failed in 0.12s ===\n")
    assert shown("AssertionError: expected 4, got 5") != shown("AssertionError: expected 4, got 6")
    assert shown("AssertionError: length should be four") != shown("AssertionError: order should be stable")
    assert shown("AssertionError: a") != shown("AssertionError: a", code=2)
    assert shown("retry 3") != shown("retry 4")
    # Whatever a check prints itself cannot be told from what it asserted: an object address,
    # a time of day or a duration outside a runner's report makes two runs two failures.
    assert shown("<Parser object at 0x10ab3c9d0>") != shown("<Parser object at 0x7f00c0ffee10>")
    assert shown("started 2026-12-05T01:02:03.456789") != shown("started 2026-12-05T01:02:07.000001")
    assert shown("took 3 ms") != shown("took 250 ms")


def observation(scope: str = "scope", unavailable: str | None = None, **classes: str) -> dict:
    value = {"check_scope": scope, "checks": {name: {"class": label} for name, label in classes.items()}}
    if unavailable is not None:
        value["unavailable"] = unavailable
    return value


@pytest.mark.parametrize(
    ("before", "after", "selected", "reason"),
    [
        (observation(a="passed", b="reproduced"), observation(a="passed", b="passed"), True, "repaired"),
        (observation(a="passed", b="inconsistent"), observation(a="passed", b="passed"), True, "repaired"),
        (observation(a="passed", b="reproduced"), observation(a="passed", b="reproduced"), False, "not_repaired"),
        (observation(a="passed", b="reproduced"), observation(a="passed", b="inconsistent"), False, "not_repaired"),
        (observation(a="passed", b="reproduced"), observation(a="passed", b="unreliable"), False, "not_repaired"),
        # A repair never pays for a check that used to pass, whatever it does now.
        (observation(a="passed", b="reproduced"), observation(a="reproduced", b="passed"), False, "regressed"),
        (observation(a="passed", b="reproduced"), observation(a="unreliable", b="passed"), False, "regressed"),
        (observation(a="passed", b="reproduced"), observation(a="environment", b="passed"), False, "regressed"),
        # A check that was not reliable before is neither a repair nor a loss.
        (observation(a="unreliable", b="passed"), observation(a="passed", b="passed"), False, "not_repaired"),
        (observation(a="passed", b="reproduced"), observation("other", a="passed", b="passed"), False,
         "not_comparable"),
        (observation(a="passed", b="reproduced"), observation(a="passed"), False, "not_comparable"),
        (observation(a="passed", b="reproduced"), observation(unavailable="cutoff_reached", a="passed", b="passed"),
         False, "observation_incomplete"),
    ],
)
def test_later_draft_is_selected_only_for_a_repair_without_a_loss(before, after, selected, reason):
    decision = feedback.decide(before, after)
    assert (decision["selected"], decision["reason"]) == (selected, reason)


def test_terminal_block_carries_counts_and_closed_labels_only():
    block = {
        "schema": feedback.PROJECTION_SCHEMA,
        "status": "finished",
        "stop": "regressed",
        "reviewed_checks": 3,
        "rounds": 1,
        "rounds_selected": 0,
        "selected": "first_draft",
        "first_draft": SUFFIX_FAILS,
        "selected_draft": SUFFIX_FAILS,
    }
    assert feedback.sanitize_projection(dict(block)) == block
    leaking = {**block, "command": "python3 secret.py", "stop": "see /private/path", "first_draft": {"passed": "3"}}
    assert feedback.sanitize_projection(leaking) == {
        key: value for key, value in block.items() if key != "first_draft"
    } | {"stop": "unknown"}
    for malformed in (None, [], {**block, "schema": "other"}, {**block, "rounds": -1}, {**block, "rounds": True},
                      {**block, "rounds_selected": 2}, {**block, "selected": "newest"}, {**block, "status": "done"}):
        assert feedback.sanitize_projection(malformed) is None


def gate_controller(**changes):
    check = {"id": "ac1-check1", "command": "python3 -c 'assert 1'", "criterion_id": "export", "criterion_index": 1}
    args = {
        "partial_review_feedback": True, "workflow": "suite", "control_profile": "legacy", "hosted_run_json": True,
        "external_live_workdir": None, "verify_command": None,
    }
    review = {"started": True, "reason": REVIEW_REASON, "reviewed_checks": (check,)}
    invocation = {"failure": None, "stop_reason": REVIEW_REASON}
    progress = {"phase": "p0_saved", "p0": {"executed": True, "status": "completed", "stopped": None}}
    plugin = {"requires_complete_public_review": True}
    extra = {"_gate": None, "_rpc_public_check": False, "aborted": False}
    sealed = changes.pop("sealed", "checkpoint")
    for key, value in changes.items():
        next(group for group in (args, review, invocation, progress, plugin, extra) if key in group)[key] = value
    candidate = SimpleNamespace(tree="tree", checkpoint="checkpoint")
    stages = {"p0": {"candidate_tree": "tree", "candidate_checkpoint": sealed}}
    controller = SimpleNamespace(
        _args=SimpleNamespace(**args),
        _gate=extra["_gate"],
        _rpc_public_check=extra["_rpc_public_check"],
        _plugin=SimpleNamespace(**plugin),
        _invocation=SimpleNamespace(public_review=SimpleNamespace(**review), **invocation),
        _abort=SimpleNamespace(is_set=lambda: extra["aborted"]),
        _phase=lambda state: progress["phase"],
        _progress=lambda state: progress,
        _stages=lambda state: stages,
    )
    state = SimpleNamespace(status="active", acceptance=None, delivery=None, candidate=candidate)
    return controller, state, check


def test_stage_applies_to_the_closed_review_of_a_hosted_suite_only():
    controller, state, check = gate_controller()
    assert feedback.reviewed_checks(controller, state) == [check]


@pytest.mark.parametrize(
    "change",
    [
        {"partial_review_feedback": False},
        {"workflow": "benchmark"},
        {"control_profile": "unified"},
        {"hosted_run_json": False},
        {"verify_command": "make test"},
        {"external_live_workdir": "/somewhere"},
        {"_gate": object()},
        {"_rpc_public_check": True},
        {"requires_complete_public_review": False},
        {"aborted": True},
        {"failure": {"reason": "runtime_error"}},
        # The invocation is ending for another reason than the review.
        {"stop_reason": "cutoff_reached"},
        {"started": False},
        {"reason": "storage_capacity"},
        {"phase": "brief_bound"},
        {"p0": {"executed": True, "status": "failed", "stopped": None}},
        {"p0": {"executed": True, "status": "completed", "stopped": "cutoff_reached"}},
        {"sealed": "another checkpoint"},
        {"reviewed_checks": ()},
        # A malformed carriage is not partially trusted.
        {"reviewed_checks": ({"id": "ac1-check1", "command": " ", "criterion_id": "export", "criterion_index": 1},)},
        {"reviewed_checks": ({"id": "../x", "command": "true", "criterion_id": "export", "criterion_index": 1},)},
    ],
)
def test_stage_stays_out_of_every_other_path(change):
    controller, state, _check = gate_controller(**change)
    assert feedback.reviewed_checks(controller, state) is None


def test_measurement_is_the_invocations_public_verification_only_after_a_complete_review():
    marker = {"schema": feedback.SCHEMA, "rounds": []}
    assert feedback.measures_only({"phase": "p0_saved", "partial_review_feedback": marker})
    assert feedback.measures_only({"phase": "p0_started", "partial_review_feedback": marker})
    assert feedback.measures_only({"phase": "clarification_started", "partial_review_feedback": marker})
    # Once the review completed and the brief is bound, Core's verification covers every criterion.
    assert not feedback.measures_only({"phase": "brief_bound", "partial_review_feedback": marker})
    assert not feedback.measures_only({"phase": "p0_saved"})
    assert not feedback.measures_only({"phase": "p0_saved", "partial_review_feedback": {"schema": "other"}})


# -- an npm project whose checks run its own installed test tool ----------------

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="the npm project's tool needs node")


def npm_script(**changes) -> Script:
    from npm_project_support import DRAFT as NPM_DRAFT

    values = {"project": wordtools(), "first_draft": NPM_DRAFT, "reviewed": ("export", "unchanged", "suffix")}
    values.update(changes)
    return Script(**values)


@needs_node
@pytest.mark.asyncio
async def test_npm_draft_fails_at_its_assertion_and_the_repaired_patch_reaches_the_caller(tmp_path):
    from npm_project_support import REPAIRED as NPM_REPAIRED

    run = await run_hosted(tmp_path, npm_script(later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert run.delivered_words() == NPM_REPAIRED
    assert summary(run)["first_draft"] == SUFFIX_FAILS
    assert (summary(run)["stop"], summary(run)["rounds_selected"]) == ("all_reviewed_checks_passed", 1)
    # The project's own tool ran in each verification checkout and reached the assertion.
    first = run.feedback["first_draft"]
    observed = run.feedback["rounds"][0]["observation"]["checks"]
    assert all(
        entry["dependency_handoff"]["status"] == "materialized" for row in observed.values() for entry in row["runs"]
    )
    (shown,) = public_failures(run.worker.author_prompts[1])
    assert shown["name"] == SUFFIX_CHECK and shown["exit_code"] == 1
    assert "Expected values to be strictly equal" in shown["stderr_tail"] and "'one...'" in shown["stderr_tail"]
    assert "not ok - a caller suffix replaces the default" in shown["stdout_tail"]
    assert first["candidate_tree"] != run.report["candidate"]["tree"]
    # Neither the copied tools nor a probe file is part of what the caller collects.
    assert run.collectable() == ["src/words.js"]


@needs_node
@pytest.mark.asyncio
async def test_npm_first_draft_that_passes_is_delivered_as_it_is(tmp_path):
    from npm_project_support import REPAIRED as NPM_REPAIRED

    run = await run_hosted(tmp_path, npm_script(first_draft=NPM_REPAIRED, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == NPM_REPAIRED
    assert (summary(run)["stop"], summary(run)["first_draft"]) == ("all_reviewed_checks_passed", ALL_PASSED)


@needs_node
@pytest.mark.asyncio
async def test_npm_regression_of_a_passing_behavior_is_not_delivered(tmp_path):
    from npm_project_support import DRAFT as NPM_DRAFT, REGRESSED as NPM_REGRESSED

    # The second turn is handed the regression and proposes the same fix again.
    again = "// the same fix once more\n" + NPM_REGRESSED
    run = await run_hosted(tmp_path, npm_script(later_drafts=(NPM_REGRESSED, again)))

    assert_review_still_incomplete(run)
    assert run.delivered_words() == NPM_DRAFT
    turn, repeated = run.feedback["rounds"]
    assert (summary(run)["stop"], turn["fixed"], turn["lost"]) == ("regressed", [SUFFIX_CHECK], [check_of(2)])
    assert (repeated["from_round"], repeated["progress"], repeated["lost"]) == (1, [], [check_of(2)])


@needs_node
@pytest.mark.asyncio
async def test_npm_project_without_its_installed_tool_hands_nothing_to_the_author(tmp_path):
    from dataclasses import replace as replace_field

    from npm_project_support import DRAFT as NPM_DRAFT, REPAIRED as NPM_REPAIRED

    project = replace_field(wordtools(), install=None)
    run = await run_hosted(tmp_path, npm_script(project=project, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == NPM_DRAFT
    assert summary(run)["stop"] == "no_repeated_failure"
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 0, "environment": 3}
    checks = run.feedback["selected"]["observation"]["checks"]
    witness = checks[SUFFIX_CHECK]["runs"][0]["dependency_prerequisite"]
    assert (witness["kind"], witness["value"], witness["handoff"]) == ("project_tool", "tinytest", "not_captured")


@needs_node
@pytest.mark.asyncio
async def test_npm_first_draft_with_only_a_probe_script_is_shown_the_module_it_lacks(tmp_path):
    from npm_project_support import REPAIRED as NPM_REPAIRED

    probe_only = {"scripts/probe.js": "const { slugify } = require('../src/index.js');\nconsole.log(slugify('A b'));\n"}
    run = await run_hosted(tmp_path, npm_script(first_files=probe_only, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    # The candidate itself lacks the module: every check fails on it, as candidate behavior.
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 0, "reproduced": 3}
    shown = public_failures(run.worker.author_prompts[1])
    assert sorted(row["name"] for row in shown) == [check_of(1), check_of(2), check_of(3)]
    assert all("Cannot find module '../src/words.js'" in row["stderr_tail"] for row in shown)
    observed = run.feedback["rounds"][0]["observation"]["checks"]
    assert all(entry["dependency_handoff"]["status"] == "materialized" for row in observed.values()
               for entry in row["runs"])
    assert run.delivered_words() == NPM_REPAIRED
    assert run.collectable() == ["scripts/probe.js", "src/words.js"]


def node_test_check(name: str, counter, body: str) -> str:
    """A check that runs Node's own test runner on a probe; ``count`` is how often it ran before."""
    from npm_project_support import probe as npm_probe

    return npm_probe(
        name,
        "const test = require('node:test');\n"
        "const fs = require('fs');\n"
        f"const counter = {json.dumps(str(counter))};\n"
        "const count = fs.existsSync(counter) ? Number(fs.readFileSync(counter, 'utf8')) : 0;\n"
        "fs.writeFileSync(counter, String(count + 1));\n" + body,
        runner="node --test",
    )


def not_conclusive(prompt: str) -> list[dict]:
    """The checks an author's turn was told it cannot act on, as its prompt lists them."""
    return json.JSONDecoder().raw_decode(prompt.split("Not conclusive in this environment:\n", 1)[1])[0]


@needs_node
@pytest.mark.asyncio
async def test_two_runs_tell_one_failure_from_two_and_from_a_tool_that_is_missing(tmp_path):
    from dataclasses import replace as replace_field

    from npm_project_support import DRAFT as NPM_DRAFT, REPAIRED as NPM_REPAIRED

    # Node's test runner reports another duration for every other run of this check.
    timed = node_test_check(
        "caller",
        tmp_path / "caller.count",
        "test('a caller suffix replaces the default', () => {\n"
        "  const until = Date.now() + (count % 2 ? 40 : 1);\n"
        "  while (Date.now() < until) {}\n"
        "  assert.strictEqual(truncateWords('one two three', 1, ' [more]'), 'one [more]');\n"
        "});\n",
    )
    # Every other run compares the result at another moment; the diff prints it without quotes.
    measured = node_test_check(
        "measured",
        tmp_path / "measured.count",
        "test('a caller suffix replaces the default whenever it is measured', () => {\n"
        "  const at = [new Date('2026-12-05T22:01:30.000Z'), new Date('2026-12-05T11:45:00.000Z')][count % 2];\n"
        "  assert.deepStrictEqual({ at, text: truncateWords('one two three', 1, ' [more]') },\n"
        "    { at, text: 'one [more]' });\n"
        "});\n",
    )
    # The project's own tool is not installed, so the third check never reaches its assertion.
    project = replace_field(wordtools(), install=None)
    script = npm_script(
        project=project,
        reviewed=("export", "caller-suffix", "suffix"),
        checks={"caller-suffix": timed, "suffix": measured},
        later_drafts=(NPM_REPAIRED,),
    )
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run)
    assert summary(run)["first_draft"] == {
        **ALL_PASSED, "passed": 0, "reproduced": 1, "inconsistent": 1, "environment": 1,
    }
    turn = run.feedback["rounds"][0]
    assert turn["feedback_checks"] == {check_of(2): "reproduced", check_of(3): "inconsistent"}
    shown = {row["name"]: row for row in public_failures(run.worker.author_prompts[1])}
    # The runner's durations differ and the failure is one: quoted once.
    repeated = shown[check_of(2)]
    assert repeated["observed"] == "the same failure in each of 2 runs" and "runs" not in repeated
    assert "duration_ms" in repeated["stdout_tail"] and "'one...'" in repeated["stdout_tail"]
    # The compared value differs: every run is quoted, each with its own moment.
    differing = shown[check_of(3)]
    assert differing["observed"].startswith("a failure in each of 2 runs, but not the same one")
    moments = [
        {moment for moment in ("2026-12-05T22:01:30.000Z", "2026-12-05T11:45:00.000Z") if moment in run_["stdout_tail"]}
        for run_ in differing["runs"]
    ]
    assert sorted(len(found) for found in moments) == [1, 1] and moments[0] != moments[1]
    # The missing tool is the environment's, never the author's to repair.
    (inconclusive,) = not_conclusive(run.worker.author_prompts[1])
    assert inconclusive == {"name": check_of(1), "class": "environment", "runs": ["environment", "environment"]}
    # Only checks that passed in every run count: the repair is delivered, the unknown stays unknown.
    later = turn["observation"]["checks"]
    assert {name: row["class"] for name, row in later.items()} == {
        check_of(1): "environment", check_of(2): "passed", check_of(3): "passed",
    }
    assert sorted(turn["fixed"]) == [check_of(2), check_of(3)] and turn["lost"] == []
    assert run.delivered_words() == NPM_REPAIRED != NPM_DRAFT
    assert summary(run)["selected_draft"] == {**ALL_PASSED, "passed": 2, "environment": 1}


@needs_node
@pytest.mark.asyncio
@pytest.mark.parametrize(("moments", "expected"), [(2, "inconsistent"), (1, "reproduced")])
async def test_a_moment_a_diff_prints_without_quotes_tells_two_runs_apart(tmp_path, moments, expected):
    from npm_project_support import REPAIRED as NPM_REPAIRED, probe as npm_probe

    # The project's own tool prints no time of its own. The compared object carries the moment
    # it was measured at, which Node's diff prints without quotes on a line of its own.
    measured = npm_probe(
        "measured",
        "const fs = require('fs');\n"
        f"const counter = {json.dumps(str(tmp_path / 'measured.count'))};\n"
        "const count = fs.existsSync(counter) ? Number(fs.readFileSync(counter, 'utf8')) : 0;\n"
        "fs.writeFileSync(counter, String(count + 1));\n"
        "const moments = [new Date('2026-12-05T22:01:30.000Z'), new Date('2026-12-05T11:45:00.000Z')]"
        f".slice(0, {moments});\n"
        "exports['a caller suffix replaces the default whenever it is measured'] = () => {\n"
        "  const at = moments[count % moments.length];\n"
        "  assert.deepStrictEqual({ at, text: truncateWords('one two three', 1, ' [more]') },\n"
        "    { at, text: 'one [more]' });\n"
        "};\n",
    )
    run = await run_hosted(tmp_path, npm_script(checks={"suffix": measured}, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert run.feedback["rounds"][0]["feedback_checks"] == {SUFFIX_CHECK: expected}
    (shown,) = public_failures(run.worker.author_prompts[1])
    if expected == "inconsistent":
        # Two moments, two failures: each run is quoted with its own.
        assert shown["observed"].startswith("a failure in each of 2 runs, but not the same one")
        seen = [[moment for moment in ("22:01:30.000Z", "11:45:00.000Z") if moment in run_["stderr_tail"]]
                for run_ in shown["runs"]]
        assert sorted(map(len, seen)) == [1, 1] and seen[0] != seen[1]
    else:
        assert shown["observed"] == "the same failure in each of 2 runs" and "22:01:30.000Z" in shown["stderr_tail"]
    # Either way the check failed in every run, and the draft that passes it is delivered.
    assert run.delivered_words() == NPM_REPAIRED
    assert summary(run)["selected_draft"] == ALL_PASSED


@needs_node
@pytest.mark.asyncio
async def test_npm_tool_started_by_its_program_path_without_an_install_hands_nothing_to_the_author(tmp_path):
    from dataclasses import replace as replace_field

    from npm_project_support import DRAFT as NPM_DRAFT, REPAIRED as NPM_REPAIRED, TOOL

    program = f"node_modules/{TOOL}/bin/tinytest.js"
    project = replace_field(wordtools(), install=None)
    checks = {
        name: command.replace(f"./node_modules/.bin/{TOOL} ", f"node {program} ")
        for name, command in project.checks.items()
    }
    assert all(f"node {program} " in command for command in checks.values())
    run = await run_hosted(tmp_path, npm_script(project=project, checks=checks, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == NPM_DRAFT
    assert summary(run)["stop"] == "no_repeated_failure"
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 0, "environment": 3}
    observed = run.feedback["selected"]["observation"]["checks"]
    for row in observed.values():
        witness = row["runs"][0]["dependency_prerequisite"]
        assert (witness["kind"], witness["value"], witness["handoff"]) == ("project_tool", program, "not_captured")


def started_from_the_checkout_directory(project) -> dict[str, str]:
    """The project's checks with the tool started as ``node "$PWD/<its program file>"``."""
    from npm_project_support import TOOL

    program = f"node_modules/{TOOL}/bin/tinytest.js"
    checks = {
        name: command.replace(f"./node_modules/.bin/{TOOL} ", f'node "$PWD/{program}" ')
        for name, command in project.checks.items()
    }
    assert all(f'node "$PWD/{program}" ' in command for command in checks.values())
    return checks


@needs_node
@pytest.mark.asyncio
async def test_npm_tool_started_from_the_checkout_directory_without_an_install_hands_nothing_to_the_author(
    tmp_path,
):
    from dataclasses import replace as replace_field

    from npm_project_support import DRAFT as NPM_DRAFT, REPAIRED as NPM_REPAIRED, TOOL

    project = replace_field(wordtools(), install=None)
    checks = started_from_the_checkout_directory(project)
    run = await run_hosted(tmp_path, npm_script(project=project, checks=checks, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == NPM_DRAFT
    assert summary(run)["stop"] == "no_repeated_failure"
    assert summary(run)["first_draft"] == {**ALL_PASSED, "passed": 0, "environment": 3}
    observed = run.feedback["selected"]["observation"]["checks"]
    for row in observed.values():
        witness = row["runs"][0]["dependency_prerequisite"]
        assert witness == {
            "kind": "project_tool",
            "value": f"node_modules/{TOOL}/bin/tinytest.js",
            "tools": [f"node_modules/{TOOL}/bin/tinytest.js"],
            "handoff": "not_captured",
        }


@needs_node
@pytest.mark.asyncio
async def test_npm_draft_checked_from_the_checkout_directory_reaches_its_assertion_and_is_repaired(tmp_path):
    from npm_project_support import REPAIRED as NPM_REPAIRED

    project = wordtools()
    checks = started_from_the_checkout_directory(project)
    run = await run_hosted(tmp_path, npm_script(project=project, checks=checks, later_drafts=(NPM_REPAIRED,)))

    assert_review_still_incomplete(run)
    assert run.delivered_words() == NPM_REPAIRED
    assert summary(run)["first_draft"] == SUFFIX_FAILS
    assert (summary(run)["stop"], summary(run)["rounds_selected"]) == ("all_reviewed_checks_passed", 1)
    assert len(run.worker.author_prompts) == 2


@needs_node
@pytest.mark.asyncio
async def test_feedback_names_the_requirement_and_draft_wherever_the_contract_places_them(tmp_path):
    from npm_project_support import REPAIRED as NPM_REPAIRED

    # The delivery requirement comes first and the suffix requirement is split in two.
    script = npm_script(
        reviewed=("caller-suffix", "default-suffix", "unchanged", "export"),
        unobservable_at=0,
        later_drafts=(NPM_REPAIRED,),
    )
    run = await run_hosted(tmp_path, script)

    assert_review_still_incomplete(run, reviewed=4)
    assert run.finished["public_review"]["criterion_index"] == 1
    assert run.feedback["review"]["unverified_criteria"] == ["branch"]
    published = {check["criterion_id"]: (check["name"], check["criterion_index"]) for check in run.feedback["checks"]}
    assert published == {
        "caller-suffix": (check_of(2), 2),
        "default-suffix": (check_of(3), 3),
        "unchanged": (check_of(4), 4),
        "export": (check_of(5), 5),
    }
    turn = run.feedback["rounds"][0]
    # What went back to the author is the caller-suffix check, as it failed on the frozen first draft.
    assert turn["feedback_checks"] == {check_of(2): "reproduced"}
    assert turn["from_tree"] == run.feedback["first_draft"]["candidate_tree"]
    (shown,) = public_failures(run.worker.author_prompts[1])
    assert shown["name"] == check_of(2) and "'one [more]'" in shown["stderr_tail"]
    assert (turn["fixed"], turn["lost"]) == ([check_of(2)], [])
    assert run.delivered_words() == NPM_REPAIRED


# -- progress that takes two steps ------------------------------------------------

SUFFIX_ONLY = probe(
    "from textkit import truncate_words\n"
    "assert truncate_words('one two three', 1, suffix=' [more]') == 'one [more]', 'custom suffix ignored'\n"
)
EMPTY_ONLY = probe(
    "from textkit import truncate_words\n"
    "assert truncate_words('   ', 0) == '', 'whitespace-only text must give an empty string'\n"
)
BOTH_IN_ONE = probe(
    "from textkit import truncate_words\n"
    "assert truncate_words('one two three', 1, suffix=' [more]') == 'one [more]', 'custom suffix ignored'\n"
    "assert truncate_words('   ', 0) == '', 'whitespace-only text must give an empty string'\n"
)


@pytest.mark.asyncio
async def test_two_checks_of_one_criterion_record_each_repair_as_progress(tmp_path):
    script = Script(
        reviewed=("export", "unchanged", "boundaries"),
        checks={"boundaries": SUFFIX_ONLY},
        extra_checks={"boundaries": (EMPTY_ONLY,)},
        later_drafts=(SUFFIX_REPAIRED, COMPLETE),
    )
    run = await run_hosted(tmp_path, script)

    assert run.finished["public_review"]["completed_count"] == 3
    assert (summary(run)["rounds"], summary(run)["rounds_selected"]) == (2, 2)
    first, second = run.feedback["rounds"]
    assert (first["fixed"], second["fixed"]) == (["suite-ac3-check1"], ["suite-ac3-check2"])
    assert run.feedback["consecutive_stalls"] == 0
    assert run.delivered_words() == COMPLETE


@pytest.mark.asyncio
async def test_one_command_covering_two_behaviors_proves_no_partial_progress(tmp_path):
    # The later draft repairs the first assertion; the command now fails on the second one.
    script = Script(
        reviewed=("export", "unchanged", "boundaries"),
        checks={"boundaries": BOTH_IN_ONE},
        later_drafts=(SUFFIX_REPAIRED, COMPLETE),
    )
    run = await run_hosted(tmp_path, script)

    turn = run.feedback["rounds"][0]
    after = turn["observation"]["checks"]["suite-ac3-check1"]
    before = run.feedback["selected"]["observation"]["checks"]["suite-ac3-check1"]
    assert before["class"] == after["class"] == "reproduced"
    # Another message from the same command is no evidence that anything was repaired.
    assert before["runs"][0]["symptom_sha256"] != after["runs"][0]["symptom_sha256"]
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["rounds_selected"]) == ("not_repaired", 1, 0)
    assert run.delivered_words() == DRAFT


# -- one generator that fails, and a failure that is not local ----------------------


@pytest.mark.asyncio
async def test_a_generator_that_fails_to_run_leaves_the_other_criteria_their_reviews(tmp_path):
    script = Script(
        reviewed=("export", "unchanged", "suffix", "empty"),
        failing_generators=("unchanged",),
        later_drafts=(SUFFIX_REPAIRED, COMPLETE),
    )
    run = await run_hosted(tmp_path, script)

    review = run.finished["public_review"]
    assert (review["cause"], review["criterion_index"], review["completed_count"]) == ("worker_execution", 2, 3)
    assert run.feedback["review"]["unverified_criteria"] == ["unchanged", "branch"]
    # The failures the other reviewed checks reproduced were repaired in two steps.
    assert (summary(run)["rounds"], summary(run)["rounds_selected"]) == (2, 2)
    assert run.delivered_words() == COMPLETE
    assert run.report["internal_accepted"] is False and run.state.acceptance is None


@pytest.mark.asyncio
async def test_a_second_generator_failure_ends_the_review_like_any_shared_failure(tmp_path):
    script = Script(
        reviewed=("export", "unchanged", "suffix", "empty"),
        failing_generators=("unchanged", "empty"),
        later_drafts=(SUFFIX_REPAIRED,),
    )
    run = await run_hosted(tmp_path, script)

    review = run.finished["public_review"]
    assert review["cause"] == "worker_execution" and review["completed_count"] < 3
    # Both original failures stand: the outcome does not depend on which one failed first.
    assert review["criterion_index"] == 2
    assert run.feedback is None or run.feedback["review"]["reviewed_count"] == review["completed_count"]
    assert run.delivered_words() == DRAFT


def test_only_a_criterions_own_native_call_that_failed_to_run_is_local(tmp_path):
    from jiuwenswarm.long_horizon.worker import (
        WorkerBudgetExhaustedError,
        WorkerConfigurationError,
        WorkerExecutionError,
        WorkerTimeoutError,
    )
    from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner

    lane = SimpleNamespace(output_dir=tmp_path / "public-lane-2")
    own_call = tmp_path / "public-lane-2" / "native-call-1"

    def failed(kind, evidence):
        return kind("native process exited before it answered", code="NATIVE_FAILED", output_dir=evidence)

    def local(exc) -> bool:
        return NativeStageRunner._local_execution_failure(exc, lane)

    assert local(failed(WorkerExecutionError, own_call))
    # The whole review's time or budget, a shared workspace and the worker setup are not one criterion's.
    assert not local(failed(WorkerTimeoutError, own_call))
    assert not local(failed(WorkerBudgetExhaustedError, own_call))
    assert not local(failed(WorkerExecutionError, tmp_path / "workspace"))
    assert not local(failed(WorkerExecutionError, None))
    assert not local(failed(WorkerConfigurationError, own_call))
    assert not local(PlanningCheckpointError("reviewed native origin no longer matches"))
    both = ExceptionGroup("lanes", [failed(WorkerExecutionError, own_call), failed(WorkerExecutionError, own_call)])
    assert not local(both)
    assert local(ExceptionGroup("one lane", [failed(WorkerExecutionError, own_call)]))


# -- what two runs may claim to be the same failure ---------------------------------


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        # A value inside an expectation is what was asserted, also when it looks like a duration or a time.
        ("AssertionError: actual duration 12ms, expected 10ms", "AssertionError: actual duration 2ms, expected 10ms",
         False),
        ("AssertionError: expected color 0x008800, actual 0x000011",
         "AssertionError: expected color 0x008800, actual 0xff2200", False),
        ("AssertionError: actual time 11:45:00", "AssertionError: actual time 22:01:30", False),
        # The runner's elapsed time on its summary line is not.
        ("AssertionError: lost update\n=== 1 failed in 0.12s ===",
         "AssertionError: lost update\n=== 1 failed in 1.03s ===", True),
        ("--- FAIL: TestUpdate (0.00s)\nFAIL\tpkg\t0.012s", "--- FAIL: TestUpdate (0.04s)\nFAIL\tpkg\t0.051s", True),
        # A single line cut at the runner's limit is compared as it is.
        ("x" * 11962 + " AssertionError: missing left operand", "x" * 11962 + " AssertionError: missing right field",
         False),
        # A multi-line assertion diff prints the compared values on lines of their own, quoted.
        ("Expected values to be strictly equal:\n+ actual - expected\n\n+ '12ms'\n- '10ms'\n",
         "Expected values to be strictly equal:\n+ actual - expected\n\n+ '2ms'\n- '10ms'\n", False),
        ("Expected values to be strictly equal:\n+ actual - expected\n\n+ '11:45:00'\n- '12:00:00'\n",
         "Expected values to be strictly equal:\n+ actual - expected\n\n+ '22:01:30'\n- '12:00:00'\n", False),
        ('expect(received).toBe(expected)\n\nExpected: "10ms"\nReceived: "12ms"\n',
         'expect(received).toBe(expected)\n\nExpected: "10ms"\nReceived: "2ms"\n', False),
        # A runner's report of a test and its time: the time is the runner's, the name is compared.
        ("  ✔ 'a caller suffix' (12ms)\n  1 passing (14ms)\n  1 failing\n",
         "  ✔ 'a caller suffix' (2ms)\n  1 passing (3ms)\n  1 failing\n", True),
        ("  ✔ 'a caller suffix' (12ms)\n", "  ✔ 'another suffix' (12ms)\n", False),
        # A numbered line with a time is no report a runner is known to print: compared as it is.
        ("  1) 'a caller suffix' (12ms)\n  1 failing\n", "  1) 'a caller suffix' (2ms)\n  1 failing\n", False),
        # The lines of a multi-line diff, quoted or not, are what was compared (Node, Jest).
        ("+ actual - expected\n\n  {\n+   elapsed: '12ms',\n-   elapsed: '10ms',\n  }\n",
         "+ actual - expected\n\n  {\n+   elapsed: '2ms',\n-   elapsed: '10ms',\n  }\n", False),
        ('-   "elapsed": "10ms",\n+   "elapsed": "12ms",\n', '-   "elapsed": "10ms",\n+   "elapsed": "2ms",\n', False),
        ("  +   color: 0xff2200,\n", "  +   color: 0x000011,\n", False),
        ("  +   value: 22:01:30\n", "  +   value: 11:45:00\n", False),
        ("+   at: 2026-12-05T22:01:30.000Z,\n-   at: 2026-12-05T12:00:00.000Z,\n",
         "+   at: 2026-12-05T11:45:00.000Z,\n-   at: 2026-12-05T12:00:00.000Z,\n", False),
        ("  +   elapsed: '12ms',\n", "  +   elapsed: '12ms',\n", True),
        # The runners' own reports of elapsed time.
        ("not ok 1 - adds\n  ---\n  duration_ms: 3.19625\n  ...\n# fail 1\n# duration_ms 65.270291\n",
         "not ok 1 - adds\n  ---\n  duration_ms: 0.8\n  ...\n# fail 1\n# duration_ms 12.5\n", True),
        ("✖ adds (3.19625ms)\nℹ duration_ms 65.27\n", "✖ adds (0.8ms)\nℹ duration_ms 12.5\n", True),
        ("FAIL: test_x\nRan 1 test in 0.001s\n\nFAILED (failures=1)\n",
         "FAIL: test_x\nRan 1 test in 0.004s\n\nFAILED (failures=1)\n", True),
        ("  ✕ adds (5 ms)\nTests:       1 failed, 1 total\nTime:        0.512 s, estimated 1 s\n",
         "  ✕ adds (12 ms)\nTests:       1 failed, 1 total\nTime:        1.2 s, estimated 1 s\n", True),
        (" ❯ src/a.test.ts (1 test | 1 failed) 5ms\n   × adds 5ms\n   Start at  22:01:30\n"
         "   Duration  312ms (transform 25ms, setup 0ms, collect 12ms, tests 5ms)\n",
         " ❯ src/a.test.ts (1 test | 1 failed) 9ms\n   × adds 7ms\n   Start at  22:05:31\n"
         "   Duration  402ms (transform 21ms, setup 1ms, collect 10ms, tests 7ms)\n", True),
        ("test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s\n",
         "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.20s\n", True),
        ("===== 1 failed, 2 passed in 61.23s (0:01:01) =====\n", "===== 1 failed, 2 passed in 59.91s (0:00:59) =====\n",
         True),
        ("===== 1 failed, 2 passed in 0.12s =====\n", "===== 2 failed, 1 passed in 0.12s =====\n", False),
    ],
)
def test_symptom_keeps_what_an_assertion_asserted(first, second, same):
    def shown(text: str) -> str:
        return feedback.symptom({"exit_code": 1, "stdout_tail": "", "stderr_tail": text[-12000:]}, "work-verify-1")

    assert (shown(first) == shown(second)) is same
