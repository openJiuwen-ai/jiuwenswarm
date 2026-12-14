# Copyright (c) 2026 Chrys. All rights reserved.

"""An all-green draft that misses a promised combination reaches its author.

The runs enter through the hosted ``--run-json --lh`` suite entry with the real
native plugin; only the model is scripted (see ``partial_review_support`` and
``roster_project_support``). The task promises the combination of two public
conditions. The registered reviewed checks exercise each condition alone, so
they pass on a draft that is wrong only for their combination and on a correct
one. The first time every reviewed check passes on the draft this invocation
would deliver -- the saved one, or one a feedback turn repaired -- the method
that wrote those checks is asked once to re-check them against the public
contract. A command it proposes is then audited, by a side that did not propose
it, against the original requirement: only bytes that audit stands behind
become a check, and only an executed, registered, grounded and approved
observation may hand a failure to the author. Everything else leaves the
delivered draft and the evidence already observed exactly as they were. What
each run finally delivers is read back by running every public obligation
against the workspace the caller collects.

The reviewed method of a criterion keeps its identity next to such an
observation. The observation is registered under a name no generated method of
that criterion can carry, so a review that carries or publishes one more method
later registers it under its own name with its own command. And a registered
method proposed again is recognized in both of its forms -- as its review
returned it, and as the registration path runs it.
"""

from __future__ import annotations

import json
import os

import pytest
from partial_review_support import Script, run_hosted
from roster_project_support import (
    ALTERNATIVE,
    BRANCH_METHOD,
    COMPLETE,
    EMPTY_IS_A_DASH,
    EVERY_OBLIGATION,
    FILES_WITHOUT_THE_EXPORT,
    IGNORES_TEMPLATE,
    OVERFLOW_COMBINATION,
    OVERFLOW_COMBINATION_BARE,
    OVERFLOW_COMBINATION_INVERTED,
    OVERFLOW_DECLARING_BASH,
    OVERFLOW_SECOND_METHOD,
    PRIVATE_DETAIL,
    caller_results,
    rosterkit,
)

REVIEW_REASON = "public_evidence_unavailable"
REVIEWED = ("export", "joined", "overflow")
EXPORT_CHECK = "suite-ac1-check1"
JOINED_CHECK = "suite-ac2-check1"
OVERFLOW_CHECK = "suite-ac3-check1"
# The first name of the overflow criterion that no generated method can carry.
COUNTEREXAMPLE_CHECK = "suite-ac3-check101"
REGISTERED_CHECKS = [EXPORT_CHECK, JOINED_CHECK, OVERFLOW_CHECK]


def script(**extra) -> Script:
    return Script(project=rosterkit(), first_draft=extra.pop("first_draft", IGNORES_TEMPLATE), reviewed=REVIEWED, **extra)


def summary(run) -> dict:
    return run.finished["partial_review_feedback"]


def coverage(run) -> dict:
    return run.feedback["coverage"]


def registered(run) -> list[str]:
    return [row["name"] for row in run.state.checks]


def observed(run) -> list[str]:
    """The subset this stage measured the delivered draft with."""
    return [row["name"] for row in run.feedback["checks"]]


def public_failures(prompt: str) -> list[dict]:
    return json.JSONDecoder().raw_decode(prompt.split("Public failures in every run:\n", 1)[1])[0]


def asked_commands(run) -> dict[str, list[str]]:
    """The commands the method was shown as registered, per reviewed criterion."""
    (asked,) = run.worker.coverage_prompts
    rows = json.JSONDecoder().raw_decode(
        asked.split("Independently reviewed criteria and their registered commands:\n", 1)[1]
    )[0]
    return {row["criterion_id"]: row["registered_commands"] for row in rows}


def definitions(state) -> dict[str, dict]:
    """Core's registered checks by name: what each name runs, and under which version."""
    return {row["name"]: row for row in state.checks}


def assert_review_still_incomplete(run) -> None:
    assert run.exit_code == 0
    assert run.finished["outcome"]["stop_reason"] == REVIEW_REASON
    assert run.finished["outcome"]["internal_failure"] is False
    assert run.report["long_horizon"]["phase"] == "p0_saved"
    assert run.report["internal_accepted"] is False and run.report["delivered"] is False
    assert run.report["public_verification"] is None
    assert run.feedback["review"]["unverified_criteria"] == ["branch"]


# -- the wrong first draft reaches its author ---------------------------------


@pytest.mark.asyncio
async def test_first_draft_that_misses_the_promised_combination_is_repaired(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(
            later_drafts=(COMPLETE,),
            counterexamples={"overflow": OVERFLOW_COMBINATION},
        ),
    )

    assert_review_still_incomplete(run)
    # What the caller collects is the repaired draft.
    assert run.delivered_words() == COMPLETE
    assert run.collectable() == ["rosterkit/__init__.py", "rosterkit/summary.py"]
    # The observation the method added is a registered check of its own criterion.
    assert registered(run) == ["suite-ac1-check1", "suite-ac2-check1", OVERFLOW_CHECK, COUNTEREXAMPLE_CHECK]
    assert coverage(run)["status"] == "registered"
    assert coverage(run)["registered"] == [COUNTEREXAMPLE_CHECK]
    assert summary(run)["reviewed_checks"] == 4
    assert summary(run)["coverage_checks"] == 1
    # The author was handed that failure, not a claim about coverage.
    assert len(run.worker.author_prompts) == 2
    (shown,) = public_failures(run.worker.author_prompts[1])
    assert (shown["name"], shown["exit_code"]) == (COUNTEREXAMPLE_CHECK, 1)
    assert "caller overflow text ignored" in shown["stderr_tail"]
    assert "more='+{n}'" in shown["command"]
    # The repaired draft passes everything again, and nothing is asked a second time.
    assert len(run.worker.coverage_prompts) == 1
    # The turn is told which check was added after the review, and of that check
    # only what was done to it: the side that wrote the others proposed it, and
    # a side that did not propose it audited exactly this command on its own.
    told = run.worker.author_prompts[1]
    assert f'These of them were added after that review closed: ["{COUNTEREXAMPLE_CHECK}"]' in told
    assert "audited on its own against the original requirement, by a side that did not propose it" in told
    assert "only because that audit returned its command unchanged, byte for byte" in told
    assert "no second independent" not in told
    # ... which is what the record says happened to these bytes.
    (audited,) = coverage(run)["reviews"]
    assert (audited["criterion_id"], audited["status"]) == ("overflow", "approved")
    assert len(run.worker.coverage_review_prompts) == 1
    turn = run.feedback["rounds"][0]
    assert (turn["decision"], turn["fixed"], turn["lost"]) == ("later_draft_selected", [COUNTEREXAMPLE_CHECK], [])
    assert (summary(run)["stop"], summary(run)["selected"]) == ("all_reviewed_checks_passed", "later_draft")


@pytest.mark.asyncio
async def test_a_draft_that_first_passes_after_a_repair_still_reaches_the_missed_combination(tmp_path):
    # The first draft leaves the package export out, so every registered check
    # fails on it; the repaired draft is the first one that passes them all.
    # That is the decision point, even though it comes after a feedback turn.
    run = await run_hosted(
        tmp_path,
        script(
            first_files=FILES_WITHOUT_THE_EXPORT,
            later_drafts=(IGNORES_TEMPLATE, COMPLETE),
            counterexamples={"overflow": OVERFLOW_COMBINATION},
        ),
    )

    assert_review_still_incomplete(run)
    # The caller collects the third draft, and every public obligation holds on it.
    assert caller_results(run.repository) == EVERY_OBLIGATION
    assert run.delivered_words() == COMPLETE
    assert run.collectable() == ["rosterkit/__init__.py", "rosterkit/summary.py"]
    # One repair of the known failures, then one of the combination none of them entered.
    assert len(run.worker.author_prompts) == 3
    assert len(run.worker.coverage_prompts) == 1 and len(run.worker.coverage_review_prompts) == 1
    first, second = run.feedback["rounds"]
    assert (first["decision"], first["fixed"]) == ("later_draft_selected", REGISTERED_CHECKS)
    assert (second["decision"], second["fixed"], second["lost"]) == (
        "later_draft_selected", [COUNTEREXAMPLE_CHECK], [],
    )
    (shown,) = public_failures(run.worker.author_prompts[2])
    assert (shown["name"], shown["exit_code"]) == (COUNTEREXAMPLE_CHECK, 1)
    assert observed(run) == [*REGISTERED_CHECKS, COUNTEREXAMPLE_CHECK]
    assert summary(run)["first_draft"]["reproduced"] == 3
    assert (summary(run)["rounds"], summary(run)["rounds_selected"]) == (2, 2)
    assert (summary(run)["reviewed_checks"], summary(run)["coverage_checks"]) == (4, 1)
    assert (summary(run)["stop"], summary(run)["selected"]) == ("all_reviewed_checks_passed", "later_draft")


@pytest.mark.asyncio
async def test_the_method_is_asked_from_the_public_contract_and_its_own_commands(tmp_path):
    run = await run_hosted(tmp_path, script(counterexamples={"overflow": OVERFLOW_COMBINATION}))

    (asked,) = run.worker.coverage_prompts
    criteria = rosterkit().criteria
    # The reviewed criteria and the commands registered for them.
    assert criteria["overflow"] in asked and criteria["joined"] in asked
    assert "summarize(['ada', 'bo'], 3, more='+{n}')" in asked
    # Not the unreviewed criterion, and not the candidate's own draft.
    assert criteria["branch"] not in asked
    assert IGNORES_TEMPLATE not in asked
    # A method the registration path runs as its review returned it is one command.
    assert asked_commands(run) == {name: [rosterkit().checks[name]] for name in REVIEWED}


@pytest.mark.asyncio
async def test_a_failure_the_subset_already_shows_is_handed_over_before_anything_is_asked(tmp_path):
    # The subset found a failure of its own on the first draft, so that failure
    # is handed over as before and nothing is asked about what the subset does
    # not cover. The question waits for the first draft that passes them all --
    # here the repaired one -- and is asked there, once.
    run = await run_hosted(
        tmp_path,
        script(
            first_draft=EMPTY_IS_A_DASH,
            later_drafts=(COMPLETE,),
            counterexamples={"overflow": OVERFLOW_COMBINATION},
        ),
    )

    assert_review_still_incomplete(run)
    # The one repair turn was handed the subset's own failure and nothing else.
    assert len(run.worker.author_prompts) == 2
    handed = run.worker.author_prompts[1]
    assert [row["name"] for row in public_failures(handed)] == [JOINED_CHECK]
    assert "added after that review" not in handed
    (turn,) = run.feedback["rounds"]
    assert sorted(turn["feedback_checks"]) == [JOINED_CHECK]
    assert (turn["decision"], turn["fixed"], turn["lost"]) == ("later_draft_selected", [JOINED_CHECK], [])
    # Nothing was asked while a check was failing: the one question and its one
    # audit are the only native calls after the author's last turn.
    calls = run.worker.calls
    last_author_turn = max(number for number, stage in enumerate(calls) if stage == "benchmark-worker")
    assert calls[last_author_turn + 1:] == ["benchmark-reviewer", "benchmark-reviewer"]
    assert len(run.worker.coverage_prompts) == 1 and len(run.worker.coverage_review_prompts) == 1
    # The first draft keeps the counts of the subset that answered for it.
    first = summary(run)["first_draft"]
    assert (first["passed"], first["reproduced"]) == (2, 1)
    # The observation added at that first green light passes on the repaired
    # draft, which is what the caller collects.
    assert coverage(run)["registered"] == [COUNTEREXAMPLE_CHECK]
    assert observed(run) == [*REGISTERED_CHECKS, COUNTEREXAMPLE_CHECK]
    assert caller_results(run.repository) == EVERY_OBLIGATION
    assert run.delivered_words() == COMPLETE
    assert (summary(run)["rounds"], summary(run)["rounds_selected"]) == (1, 1)
    assert (summary(run)["stop"], summary(run)["selected"]) == ("all_reviewed_checks_passed", "later_draft")


@pytest.mark.asyncio
async def test_a_criterion_whose_boundary_no_command_enters_is_the_same_case(tmp_path):
    # Another project and another shape: one criterion names an ordinary case
    # and a boundary, and the registered command enters only the ordinary one.
    from partial_review_support import CHECKS, COMPLETE as TEXTKIT_COMPLETE, CRITERIA, SUFFIX_REPAIRED, TEXTKIT

    reviewed = ("export", "unchanged", "boundaries")
    boundary = "whitespace-only text with `limit == 0` gives an empty string"
    run = await run_hosted(
        tmp_path,
        Script(
            project=TEXTKIT,
            first_draft=SUFFIX_REPAIRED,
            later_drafts=(TEXTKIT_COMPLETE,),
            reviewed=reviewed,
            checks={"boundaries": CHECKS["suffix"]},
            counterexamples={"boundaries": CHECKS["empty"]},
            counterexample_quotes={"boundaries": boundary},
        ),
    )

    assert CRITERIA["boundaries"] in run.worker.coverage_prompts[0]
    # The audit was handed the one clause of the criterion the proposal quotes.
    (audited,) = run.worker.coverage_review_prompts
    assert "Obligation the proposal quotes from that criterion:\n" + boundary + "\n" in audited
    assert [row["status"] for row in coverage(run)["reviews"]] == ["approved"]
    assert run.delivered_words() == TEXTKIT_COMPLETE
    assert len(run.worker.author_prompts) == 2
    assert coverage(run)["registered"] == ["suite-ac3-check101"]
    assert (summary(run)["stop"], summary(run)["selected"]) == ("all_reviewed_checks_passed", "later_draft")


# -- the correct first draft is protected -------------------------------------


@pytest.mark.asyncio
async def test_correct_first_draft_survives_the_same_counterexample(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(first_draft=COMPLETE, counterexamples={"overflow": OVERFLOW_COMBINATION}),
    )

    assert_review_still_incomplete(run)
    assert run.delivered_words() == COMPLETE
    assert len(run.worker.author_prompts) == 1
    assert coverage(run)["registered"] == [COUNTEREXAMPLE_CHECK]
    assert (summary(run)["stop"], summary(run)["rounds"], summary(run)["selected"]) == (
        "all_reviewed_checks_passed", 0, "first_draft",
    )


@pytest.mark.asyncio
async def test_another_reasonable_implementation_keeps_its_draft(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(first_draft=ALTERNATIVE, counterexamples={"overflow": OVERFLOW_COMBINATION}),
    )

    assert run.delivered_words() == ALTERNATIVE
    assert len(run.worker.author_prompts) == 1
    assert (summary(run)["stop"], summary(run)["selected"]) == ("all_reviewed_checks_passed", "first_draft")


@pytest.mark.asyncio
async def test_a_method_that_adds_no_observation_leaves_the_first_draft_alone(tmp_path):
    run = await run_hosted(tmp_path, script(later_drafts=(COMPLETE,)))

    assert_review_still_incomplete(run)
    # No new evidence about coverage is no reason to spend a turn or change the draft.
    assert run.delivered_words() == IGNORES_TEMPLATE
    assert len(run.worker.author_prompts) == 1
    assert len(run.worker.coverage_prompts) == 1
    assert coverage(run)["status"] == "sound"
    assert registered(run) == ["suite-ac1-check1", "suite-ac2-check1", OVERFLOW_CHECK]
    assert (summary(run)["stop"], summary(run)["reviewed_checks"]) == ("all_reviewed_checks_passed", 3)
    assert "coverage_checks" not in summary(run)


@pytest.mark.asyncio
async def test_an_observation_that_asserts_an_unpromised_detail_cannot_replace_the_draft(tmp_path):
    # Grounded in the criterion but asserting how the draft is written: it fails
    # on the correct draft, and no turn can both repair it and keep the rest.
    run = await run_hosted(
        tmp_path, script(first_draft=COMPLETE, counterexamples={"overflow": PRIVATE_DETAIL})
    )

    assert run.delivered_words() == COMPLETE
    assert summary(run)["selected"] == "first_draft"
    assert summary(run)["rounds_selected"] == 0


# -- the audit of one proposed command and its one expectation -----------------


@pytest.mark.asyncio
async def test_a_proposal_the_audit_corrects_cannot_take_the_correct_draft_away(tmp_path):
    # The proposal quotes the wording that promises the combination and asserts
    # the opposite of it. It runs, it fails on the correct draft every time, and
    # an implementer following it would return the default overflow text. The
    # audit, by a side that did not write it, stands behind the obligation's own
    # expectation instead, so the proposal never becomes a check.
    run = await run_hosted(
        tmp_path,
        script(
            first_draft=COMPLETE,
            later_drafts=(IGNORES_TEMPLATE,),
            counterexamples={"overflow": OVERFLOW_COMBINATION_INVERTED},
            counterexample_reviews={"overflow": OVERFLOW_COMBINATION},
        ),
    )

    assert_review_still_incomplete(run)
    # The correct draft is what the caller collects, and it still answers every obligation.
    assert caller_results(run.repository) == EVERY_OBLIGATION
    assert run.delivered_words() == COMPLETE
    # Nothing was handed to the author, and no draft was asked for or replaced.
    assert len(run.worker.author_prompts) == 1
    assert run.feedback["rounds"] == []
    # The audit was paid for once, for exactly that one command.
    assert len(run.worker.coverage_review_prompts) == 1
    assert coverage(run)["status"] == "not_approved"
    assert [row["criterion_id"] for row in coverage(run)["reviews"]] == ["overflow"]
    assert [row["status"] for row in coverage(run)["reviews"]] == ["other_command"]
    assert coverage(run)["registered"] == []
    assert observed(run) == REGISTERED_CHECKS
    assert (summary(run)["reviewed_checks"], summary(run)["selected"]) == (3, "first_draft")
    assert summary(run)["stop"] == "all_reviewed_checks_passed"
    assert "coverage_checks" not in summary(run)


@pytest.mark.asyncio
async def test_the_audit_reads_the_requirement_and_the_command_but_not_the_candidate(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(
            counterexamples={"overflow": OVERFLOW_COMBINATION},
            counterexample_reviews={"overflow": OVERFLOW_COMBINATION},
        ),
    )

    (audited,) = run.worker.coverage_review_prompts
    criteria = rosterkit().criteria
    # The command under audit, the wording it quotes and the method already
    # registered for that criterion.
    assert "more='+{n}') == 'ada, bo +1'" in audited
    assert criteria["overflow"] in audited
    assert "summarize(['ada', 'bo'], 3, more='+{n}')" in audited
    # Not the draft being judged, and not a criterion this review never reviewed.
    assert IGNORES_TEMPLATE not in audited
    assert criteria["branch"] not in audited
    # The side that proposed the command did not answer its audit: the two calls
    # ran as separate stages, under separate private roots.
    (asked_root,), (audit_root,) = run.worker.coverage_roots, run.worker.coverage_review_roots
    assert asked_root != audit_root
    assert "public-coverage-counterexample-review" in audit_root
    assert "public-coverage-counterexample-review" not in asked_root


UNAUDITED_REPLY = "Looks fine to me: approved as written."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"counterexample_reviews": {"overflow": PRIVATE_DETAIL}}, "other_command"),
        ({"counterexample_reviews": {"overflow": None}}, "unavailable"),
        ({"counterexample_review_reply": UNAUDITED_REPLY}, "malformed"),
        ({"counterexample_review_reply": "<pact-coverage-counterexample-review>{\"schema\": \"x\"}"
                                         "</pact-coverage-counterexample-review>"}, "malformed"),
    ],
    ids=["another-command", "no-observable-check", "an-approval-sentence", "not-the-review-schema"],
)
async def test_without_an_approval_of_its_own_bytes_a_proposal_is_not_registered(tmp_path, extra, reason):
    run = await run_hosted(
        tmp_path,
        script(
            first_draft=COMPLETE,
            later_drafts=(IGNORES_TEMPLATE,),
            counterexamples={"overflow": OVERFLOW_COMBINATION_INVERTED},
            **extra,
        ),
    )

    assert caller_results(run.repository) == EVERY_OBLIGATION
    assert run.delivered_words() == COMPLETE
    assert len(run.worker.author_prompts) == 1
    assert coverage(run)["status"] == "not_approved"
    assert [row["status"] for row in coverage(run)["reviews"]] == [reason]
    assert observed(run) == REGISTERED_CHECKS


# -- what the method may not establish ----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proposal", "reason"),
    [
        ({"branch": OVERFLOW_COMBINATION}, "unreviewed_criterion"),
        ({"overflow": OVERFLOW_COMBINATION_BARE}, "unusable_command"),
    ],
    ids=["unreviewed-criterion", "command-no-shell-can-read"],
)
async def test_a_refused_observation_leaves_the_first_draft_as_it_was(tmp_path, proposal, reason):
    run = await run_hosted(tmp_path, script(later_drafts=(COMPLETE,), counterexamples=proposal))

    assert run.delivered_words() == IGNORES_TEMPLATE
    assert len(run.worker.author_prompts) == 1
    assert coverage(run)["status"] == "no_usable_proposal"
    assert [row["reason"] for row in coverage(run)["refusals"]] == [reason]
    assert registered(run) == ["suite-ac1-check1", "suite-ac2-check1", OVERFLOW_CHECK]
    assert summary(run)["stop"] == "all_reviewed_checks_passed"


@pytest.mark.asyncio
async def test_an_observation_the_criterion_does_not_say_is_refused(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(
            later_drafts=(COMPLETE,),
            counterexamples={"overflow": OVERFLOW_COMBINATION},
            counterexample_quotes={"overflow": "the overflow text must be shorter than the names"},
        ),
    )

    assert run.delivered_words() == IGNORES_TEMPLATE
    assert [row["reason"] for row in coverage(run)["refusals"]] == ["not_grounded"]
    assert len(run.worker.author_prompts) == 1


@pytest.mark.asyncio
async def test_the_registered_command_proposed_again_is_refused(tmp_path):
    run = await run_hosted(
        tmp_path,
        script(later_drafts=(COMPLETE,), counterexamples={"overflow": rosterkit().checks["overflow"]}),
    )

    assert run.delivered_words() == IGNORES_TEMPLATE
    assert [row["reason"] for row in coverage(run)["refusals"]] == ["duplicate_command"]
    assert registered(run) == ["suite-ac1-check1", "suite-ac2-check1", OVERFLOW_CHECK]


@pytest.mark.skipif(os.name != "posix", reason="the registration path selects Bash for POSIX shells only")
@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["as-its-review-returned-it", "as-it-is-registered"])
async def test_a_registered_method_proposed_again_in_either_of_its_forms_is_refused(tmp_path, form):
    from jiuwenswarm.lh.suite import _suite_shell_command

    # The reviewed method of the criterion declares Bash, so the registration
    # path hands it to /bin/bash: Core holds another command line than the
    # review returned, and both are the same method.
    as_registered = _suite_shell_command(OVERFLOW_DECLARING_BASH)
    assert as_registered != OVERFLOW_DECLARING_BASH
    again = OVERFLOW_DECLARING_BASH if form == "as-its-review-returned-it" else as_registered
    run = await run_hosted(
        tmp_path,
        script(
            later_drafts=(COMPLETE,),
            checks={"overflow": OVERFLOW_DECLARING_BASH},
            counterexamples={"overflow": again},
        ),
    )

    assert definitions(run.state)[OVERFLOW_CHECK]["command"] == as_registered
    # Running a registered method again is no new observation: nothing is
    # audited, registered or handed to the author for it.
    assert coverage(run)["status"] == "no_usable_proposal"
    assert [row["reason"] for row in coverage(run)["refusals"]] == ["duplicate_command"]
    assert run.worker.coverage_review_prompts == [] and coverage(run)["reviews"] == []
    assert registered(run) == REGISTERED_CHECKS
    assert run.delivered_words() == IGNORES_TEMPLATE
    assert len(run.worker.author_prompts) == 1
    assert (summary(run)["stop"], summary(run)["reviewed_checks"]) == ("all_reviewed_checks_passed", 3)
    assert "coverage_checks" not in summary(run)
    # The method was shown its own command in both forms, each once.
    assert asked_commands(run)["overflow"] == [OVERFLOW_DECLARING_BASH, as_registered]


# -- the reviewed method keeps its name and its command -----------------------


def test_the_name_of_an_added_observation_is_one_no_generated_method_can_carry():
    from pydantic import ValidationError

    from jiuwenswarm.lh.partial_review_feedback import MAX_GENERATED_CHECKS_PER_CRITERION, recorded_coverage
    from jiuwenswarm.long_horizon.clarification.verification import PublicVerification

    def generated(count):
        return {
            "schema": "jiuwenswarm/pact-public-verification/v1", "status": "ready", "reason": "r",
            "checks": [
                {"id": f"probe{number}", "command": "c", "target_ac_ids": ["overflow"], "rationale": "r"}
                for number in range(1, count + 1)
            ],
        }

    # The bound is the generation schema's own: a reply of one criterion carries
    # this many checks, and one more is no reply at all.
    carried = PublicVerification.model_validate(generated(MAX_GENERATED_CHECKS_PER_CRITERION)).checks
    assert len(carried) == MAX_GENERATED_CHECKS_PER_CRITERION
    with pytest.raises(ValidationError):
        PublicVerification.model_validate(generated(MAX_GENERATED_CHECKS_PER_CRITERION + 1))
    # So the last name a review can publish for the criterion and the first one
    # an added observation takes are two names ...
    assert COUNTEREXAMPLE_CHECK == f"suite-ac3-check{MAX_GENERATED_CHECKS_PER_CRITERION + 1}"
    # ... and a later invocation that carries the largest method a review can
    # publish still adopts the recorded observation under its own.
    largest = [
        {"id": f"ac3-check{number}", "command": f"registered {number}", "criterion_id": "overflow",
         "criterion_index": 3, "criterion_text": CRITERION}
        for number in range(1, MAX_GENERATED_CHECKS_PER_CRITERION + 1)
    ]
    name = COUNTEREXAMPLE_CHECK.removeprefix("suite-")
    recorded = {"id": name, "command": "c", "criterion_id": "overflow", "criterion_index": 3,
                "criterion_text": CRITERION, "approval": approved()}
    assert [row["id"] for row in recorded_coverage({"coverage": {"checks": [recorded]}}, largest)] == [name]


@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["the-review-closes-incomplete-again", "the-review-completes"])
async def test_a_reviewed_method_that_arrives_later_is_registered_under_its_own_name(tmp_path, later):
    """A later review hands the registration path one more method of the same criterion.

    The first invocation runs as it does everywhere in this file: the stage
    registers the approved observation next to the reviewed checks and the
    correct draft is delivered. What follows is not a second review -- no model
    is asked again. It is what such a review would hand to the product's own
    registration functions, applied to the Work the stage really left, while
    the arena still exists: once as the carriage of a review that closed
    incomplete again (``recorded_coverage`` and ``register_reviewed_checks``,
    which is what the stage does on recovery), and once as the bound
    verification of a review that completed (``register_suite_checks``).
    """
    from jiuwenswarm.lh.partial_review_feedback import recorded_coverage
    from jiuwenswarm.lh.suite import register_reviewed_checks, register_suite_checks

    project = rosterkit()
    # The carriage of the later review: the three reviewed methods as before,
    # and a second reviewed method of the overflow criterion.
    carried = [
        {"id": f"ac{index}-check1", "command": project.checks[name], "criterion_id": name,
         "criterion_index": index, "criterion_text": project.criteria[name]}
        for index, name in enumerate(REVIEWED, 1)
    ]
    carried.append(
        {"id": "ac3-check2", "command": OVERFLOW_SECOND_METHOD, "criterion_id": "overflow",
         "criterion_index": 3, "criterion_text": project.criteria["overflow"]}
    )
    holder: dict = {}
    seen: dict = {}

    def what_a_later_review_registers(runtime, state):
        seen["left"] = definitions(state)
        if later == "the-review-closes-incomplete-again":
            marker = holder["controller"]._progress(state)["partial_review_feedback"]
            adopted = recorded_coverage(marker, carried)
            seen["adopted"] = adopted
            state = register_reviewed_checks(runtime, state, [*carried, *adopted])
        else:
            complete = [{"id": row["id"], "command": row["command"]} for row in carried]
            complete.append({"id": "ac4-check1", "command": BRANCH_METHOD})
            bound = {**state.advisory.get("long_horizon_suite", {}),
                     "public_verification": {"status": "ready", "checks": complete}}
            state = runtime.update_advisory(
                state.work_id, expected_revision=state.revision,
                advisory={**state.advisory, "long_horizon_suite": bound},
            )
            state = register_suite_checks(runtime, state)
            # A resumed invocation revisits that registration and rewrites nothing.
            seen["resumed_revision"] = register_suite_checks(runtime, state, upgrade_registered=True).revision
        seen["revision"] = state.revision
        return state

    run = await run_hosted(
        tmp_path,
        script(first_draft=COMPLETE, counterexamples={"overflow": OVERFLOW_COMBINATION}),
        before_invocation=lambda number, controller: holder.update(controller=controller),
        after_invocations=what_a_later_review_registers,
    )

    after = definitions(run.state)
    # The method that arrived later runs its own command under its own name ...
    assert after["suite-ac3-check2"]["command"] == OVERFLOW_SECOND_METHOD
    # ... the added observation still runs the bytes its audit approved, under its own ...
    assert after[COUNTEREXAMPLE_CHECK]["command"] == OVERFLOW_COMBINATION
    # ... and no definition that was there before was replaced or versioned.
    assert {name: after[name] for name in seen["left"]} == seen["left"]
    # What the stage had left: the reviewed checks and the observation it added.
    assert list(seen["left"]) == [*REGISTERED_CHECKS, COUNTEREXAMPLE_CHECK]
    assert coverage(run)["registered"] == [COUNTEREXAMPLE_CHECK]
    if later == "the-review-closes-incomplete-again":
        assert list(after) == [*REGISTERED_CHECKS, COUNTEREXAMPLE_CHECK, "suite-ac3-check2"]
        (adopted,) = seen["adopted"]
        assert (adopted["id"], adopted["command"]) == ("ac3-check101", OVERFLOW_COMBINATION)
        assert adopted["supplied"] is True and adopted["approval"]["status"] == "approved"
    else:
        assert list(after) == [*REGISTERED_CHECKS, COUNTEREXAMPLE_CHECK, "suite-ac3-check2", "suite-ac4-check1"]
        assert after["suite-ac4-check1"]["command"] == BRANCH_METHOD
        assert seen["resumed_revision"] == seen["revision"]
    # None of it reaches what the caller collects from the first invocation.
    assert run.exit_code == 0
    assert caller_results(run.repository) == EVERY_OBLIGATION
    assert run.delivered_words() == COMPLETE


# -- bounds ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_observation_is_asked_once_and_handed_over_once_across_a_restart(tmp_path):
    # The author's turn changes nothing, so the restarted invocation finds the
    # same registered observation failing on the same tree and asks nobody.
    run = await run_hosted(tmp_path, script(counterexamples={"overflow": OVERFLOW_COMBINATION}), invocations=2)

    assert run.delivered_words() == IGNORES_TEMPLATE
    assert len(run.worker.coverage_prompts) == 1
    # The approval the record carries binds these exact bytes, so the second
    # invocation registers the same observation without auditing it again.
    assert len(run.worker.coverage_review_prompts) == 1
    assert len(run.worker.author_prompts) == 2
    assert "benchmark-worker" not in run.dispatches[1]
    first, second = run.reports
    assert first["long_horizon"]["partial_review_feedback"]["stop"] == "unchanged_draft"
    assert summary(run)["stop"] == "same_feedback_repeated"
    # The observation an earlier invocation added is still part of the subset.
    assert registered(run) == ["suite-ac1-check1", "suite-ac2-check1", OVERFLOW_CHECK, COUNTEREXAMPLE_CHECK]
    assert (summary(run)["reviewed_checks"], summary(run)["coverage_checks"]) == (4, 1)


@pytest.mark.asyncio
async def test_a_deadline_at_the_review_close_asks_nothing_and_keeps_the_draft(tmp_path):
    from partial_review_support import jump_clock

    holder: dict = {}
    scripted = script(later_drafts=(COMPLETE,), counterexamples={"overflow": OVERFLOW_COMBINATION})
    scripted.on_review_closing = lambda: jump_clock(holder["controller"], 20_000.0)
    run = await run_hosted(
        tmp_path, scripted, before_invocation=lambda number, controller: holder.update(controller=controller)
    )

    # Nothing could be observed, so nothing is asked and the saved draft stands.
    assert run.worker.coverage_prompts == []
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == IGNORES_TEMPLATE
    assert run.feedback.get("coverage") is None
    assert summary(run)["stop"] == "observation_unavailable"


@pytest.mark.asyncio
async def test_an_observation_that_cannot_run_here_is_a_method_fault(tmp_path, monkeypatch):
    from test_partial_review_feedback import path_without_a_runtime_tool

    narrowed = path_without_a_runtime_tool()
    if narrowed is None:
        pytest.skip("no search path here lacks a runtime tool and keeps git, sh and python3")
    missing, search_path = narrowed
    monkeypatch.setenv("PATH", search_path)
    run = await run_hosted(
        tmp_path,
        script(later_drafts=(COMPLETE,), counterexamples={"overflow": missing + " --version"}),
    )

    # The command never started, so it says nothing about the candidate and
    # nothing is handed to the author.
    assert len(run.worker.author_prompts) == 1
    assert run.delivered_words() == IGNORES_TEMPLATE
    assert coverage(run)["registered"] == [COUNTEREXAMPLE_CHECK]
    runs = run.feedback["selected"]["observation"]["checks"][COUNTEREXAMPLE_CHECK]["runs"]
    assert runs[0]["method_prerequisite"] == {"kind": "tool_lookup", "value": missing}
    assert summary(run)["stop"] == "no_repeated_failure"


# -- what the parser and the record admit, without a run ----------------------


CRITERION = rosterkit().criteria["overflow"]
CRITERIA = {"overflow": CRITERION}


def block(rows) -> str:
    return "text\n<pact-coverage-counterexample>" + json.dumps(rows) + "</pact-coverage-counterexample>\ntext"


def one(command=OVERFLOW_COMBINATION, criterion="overflow", quote="a caller-supplied `more` is what the overflow"):
    return {"criterion_id": criterion, "command": command, "observation": quote, "rationale": "r"}


@pytest.mark.parametrize(
    ("text", "admitted", "reasons"),
    [
        ("no block at all", 0, []),
        (block([]), 0, []),
        ("<pact-coverage-counterexample>not json</pact-coverage-counterexample>", 0, []),
        (block([one()]), 1, []),
        (block([{"criterion_id": "overflow"}]), 0, ["malformed"]),
        (block(["string"]), 0, ["malformed"]),
        (block([one(quote="   ")]), 0, ["malformed"]),
        (block([one(criterion="branch")]), 0, ["unreviewed_criterion"]),
        (block([one(quote="the overflow text must be short")]), 0, ["not_grounded"]),
        (block([one(command=rosterkit().checks["overflow"])]), 0, ["duplicate_command"]),
        (block([one(command=OVERFLOW_COMBINATION_BARE)]), 0, ["unusable_command"]),
        (block([one(command="true")]), 0, ["unusable_command"]),
        (block([one(command="exit 0 || true")]), 0, ["unusable_command"]),
        (block([one(command="python3 -m pytest tests/test_names.py")]), 0, ["references_public_tests"]),
        (block([one(), one(command=PRIVATE_DETAIL)]), 1, ["repeated_criterion"]),
    ],
    ids=[
        "no-block", "empty-block", "invalid-json", "grounded-new-command", "missing-command", "not-an-object",
        "blank-quote", "unreviewed-criterion", "quote-not-in-criterion", "already-registered", "unreadable-command",
        "no-assertion", "failure-suppressed", "an-existing-project-test", "second-for-the-same-criterion",
    ],
)
def test_only_a_grounded_usable_new_command_is_admitted(text, admitted, reasons):
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    accepted, refusals = counterexample.proposals(
        text, criteria=CRITERIA, commands={"overflow": [rosterkit().checks["overflow"]]}
    )
    assert [row["reason"] for row in refusals] == reasons
    assert len(accepted) == admitted
    assert all(row["criterion_id"] == "overflow" for row in accepted)


def test_an_unknown_status_or_reason_is_not_carried_into_the_record():
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    value = counterexample.record(
        status="invented", reviewed=["overflow"], registered=[], refusals=[{"criterion_id": 7, "reason": "why"}],
        asked=True, reviews=[{"criterion_id": "overflow", "status": "fine", "command_sha256": 9}],
    )
    assert value["status"] == "unavailable"
    assert value["refusals"] == [{"criterion_id": None, "reason": "malformed"}]
    assert value["reviews"] == [{"criterion_id": "overflow", "status": "malformed", "command_sha256": None}]


def audit(rows, status="ready", reason="Audited against the original requirement."):
    payload = {
        "schema": "jiuwenswarm/pact-public-verification/v1", "status": status, "reason": reason,
        "checks": [
            {"id": f"coverage{number}", "command": command, "target_ac_ids": [criterion], "rationale": "r"}
            for number, (criterion, command) in enumerate(rows, 1)
        ],
    }
    return "audited\n<pact-coverage-counterexample-review>" + json.dumps(payload) + "</pact-coverage-counterexample-review>"


@pytest.mark.parametrize(
    ("text", "established"),
    [
        (audit([("overflow", OVERFLOW_COMBINATION)]), "approved"),
        (audit([("overflow", OVERFLOW_COMBINATION), ("overflow", PRIVATE_DETAIL)]), "approved"),
        (audit([("overflow", PRIVATE_DETAIL)]), "other_command"),
        (audit([("overflow", OVERFLOW_COMBINATION.replace("+1'", "+2'"))]), "other_command"),
        (audit([("overflow", "\n" + OVERFLOW_COMBINATION + "\n")]), "approved"),
        (audit([], status="unavailable", reason="No observable public check here."), "unavailable"),
        (audit([("joined", OVERFLOW_COMBINATION)]), "malformed"),
        (audit([("overflow", "true")]), "malformed"),
        (audit([("overflow", OVERFLOW_COMBINATION_BARE)]), "malformed"),
        ("the submitted command is sound, approved", "malformed"),
        ("<pact-coverage-counterexample-review>not json</pact-coverage-counterexample-review>", "malformed"),
        ("<pact-coverage-counterexample-review>[]</pact-coverage-counterexample-review>", "malformed"),
    ],
    ids=["same-bytes", "same-bytes-among-others", "corrected", "another-expected-result",
         "only-surrounding-whitespace-apart", "unobservable", "other-criterion", "no-assertion", "unreadable",
         "no-block", "invalid-json", "not-an-object"],
)
def test_only_the_exact_audited_bytes_are_an_approval(text, established):
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    assert counterexample.approval(text, criterion_id="overflow", command=OVERFLOW_COMBINATION) == established


def test_an_approval_binds_the_command_it_was_made_about():
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    record = counterexample.approval_record("approved", OVERFLOW_COMBINATION)
    assert counterexample.binds(record, OVERFLOW_COMBINATION)
    assert not counterexample.binds(record, OVERFLOW_COMBINATION_INVERTED)
    assert not counterexample.binds({**record, "status": "other_command"}, OVERFLOW_COMBINATION)
    assert not counterexample.binds(counterexample.approval_record("invented", OVERFLOW_COMBINATION), OVERFLOW_COMBINATION)
    assert not counterexample.binds(None, OVERFLOW_COMBINATION)


def test_a_side_call_without_an_execution_binding_is_not_made():
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    assert counterexample.ask(None, None, None, None, None, "question", 0.0) == ("", "not_admitted")


def approved(command="c"):
    from jiuwenswarm.lh import coverage_counterexample as counterexample

    return {"status": "approved", "command_sha256": counterexample.command_digest(command)}


@pytest.mark.parametrize(
    "row",
    [
        {"id": "ac3-check101", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": "other wording", "approval": approved()},
        {"id": "ac3-check1", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": approved()},
        {"id": "ac3-check101", "command": "c", "criterion_id": "gone", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": approved()},
        {"id": "ac3-check101", "command": " ", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": approved(" ")},
        {"id": "no-such-shape", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": approved()},
        {"id": "ac3-check101", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION},
        {"id": "ac3-check101", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": approved("another command")},
        {"id": "ac3-check101", "command": "c", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION, "approval": {**approved(), "status": "other_command"}},
    ],
    ids=["other-wording", "id-already-carried", "criterion-not-carried", "blank-command", "foreign-id",
         "no-approval", "approval-of-other-bytes", "approval-that-refused"],
)
def test_a_recorded_observation_is_adopted_only_under_its_own_identity(row):
    from jiuwenswarm.lh.partial_review_feedback import recorded_coverage

    carried = [
        {"id": "ac3-check1", "command": "registered", "criterion_id": "overflow", "criterion_index": 3,
         "criterion_text": CRITERION},
    ]
    assert recorded_coverage({"coverage": {"checks": [row]}}, carried) == []
    kept = {
        **row, "id": "ac3-check101", "command": "c", "criterion_id": "overflow", "criterion_text": CRITERION,
        "approval": approved(),
    }
    assert len(recorded_coverage({"coverage": {"checks": [kept]}}, carried)) == 1


@pytest.mark.asyncio
async def test_the_benchmark_workflow_never_asks(tmp_path):
    from partial_review_support import BENCHMARK_JOB

    run = await run_hosted(
        tmp_path, script(counterexamples={"overflow": OVERFLOW_COMBINATION}), job=BENCHMARK_JOB
    )

    assert run.worker.coverage_prompts == []
    assert run.finished.get("partial_review_feedback") is None
