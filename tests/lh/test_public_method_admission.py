# Copyright (c) 2026 Chrys. All rights reserved.

"""A public check is used for repair and selection only when its shell can read it.

The runs go through the hosted ``--run-json --lh`` entry with a scripted model. A check
written as a script for another runtime and handed to the shell as it is stops before
any assertion on every candidate. Its generator gets the shell's own diagnostic and
repairs it; a method that reaches execution anyway is a method fault, never work for
the author, and never decides which draft is delivered.
"""

from __future__ import annotations

import json

import pytest
from partial_review_support import CHECKS, DRAFT, SUFFIX_REPAIRED, Script, probe, run_hosted

from jiuwenswarm.long_horizon.clarification.verification import PublicVerification

SUFFIX_CHECK = "suite-ac3-check1"
# The reviewed suffix check, written as a bare Python script instead of a command that runs one.
BARE_SUFFIX = CHECKS["suffix"].split("<<'VERIFY'\n", 1)[1].rsplit("VERIFY", 1)[0]
READ_REFUSAL = "is not a command line a shell can read"


def public_failures(prompt: str) -> list[dict]:
    return json.JSONDecoder().raw_decode(prompt.split("Public failures in every run:\n", 1)[1])[0]


def stage(run) -> dict:
    return run.finished["partial_review_feedback"]


def suffix_runs(run) -> list[dict]:
    return run.feedback["selected"]["observation"]["checks"][SUFFIX_CHECK]["runs"]


@pytest.mark.asyncio
async def test_the_generator_repairs_an_unreadable_check_and_the_correct_first_draft_stays(tmp_path):
    script = Script(
        first_draft=SUFFIX_REPAIRED, checks={"suffix": BARE_SUFFIX}, repaired_checks={"suffix": CHECKS["suffix"]}
    )
    run = await run_hosted(tmp_path, script)

    assert run.finished["outcome"]["stop_reason"] == "public_evidence_unavailable"
    repairs = [prompt for _, prompt in run.worker.repair_prompts]
    assert len(repairs) == 1 and READ_REFUSAL in repairs[0]
    # The registered method is the repaired one; the first draft passes it and nobody else is called.
    definitions = {row["name"]: row["command"] for row in run.state.checks}
    assert definitions[SUFFIX_CHECK] == CHECKS["suffix"]
    assert len(run.worker.author_prompts) == 1
    assert stage(run)["stop"] == "all_reviewed_checks_passed"
    assert run.delivered_words() == SUFFIX_REPAIRED


@pytest.mark.asyncio
async def test_after_the_repair_the_bad_first_draft_gets_the_real_assertion_and_the_revision_is_delivered(tmp_path):
    script = Script(
        first_draft=DRAFT, later_drafts=(SUFFIX_REPAIRED,), checks={"suffix": BARE_SUFFIX},
        repaired_checks={"suffix": CHECKS["suffix"]},
    )
    run = await run_hosted(tmp_path, script)

    assert len(run.worker.author_prompts) == 2
    handed = public_failures(run.worker.author_prompts[1])
    assert [row["name"] for row in handed] == [SUFFIX_CHECK]
    # Input, expectation and what the draft returned reach the author.
    assert "suffix=' [more]') == 'one [more]'" in handed[0]["command"]
    assert "custom suffix ignored" in handed[0]["stderr_tail"] and handed[0]["exit_code"] == 1
    assert run.feedback["rounds"][0]["decision"] == "later_draft_selected"
    assert run.delivered_words() == SUFFIX_REPAIRED


@pytest.mark.asyncio
async def test_a_check_its_generator_cannot_repair_is_left_unverified_and_never_reaches_the_author(tmp_path):
    script = Script(first_draft=DRAFT, later_drafts=(SUFFIX_REPAIRED,), checks={"suffix": BARE_SUFFIX})
    run = await run_hosted(tmp_path, script)

    # Every repair turn got the refusal; the criterion has no method, and the others keep theirs.
    assert len(run.worker.repair_prompts) == 5 and all(READ_REFUSAL in p for _, p in run.worker.repair_prompts)
    assert run.finished["outcome"]["stop_reason"] == "native_repair_exhausted"
    assert run.feedback["review"]["unverified_criteria"] == ["suffix", "branch"]
    assert SUFFIX_CHECK not in {row["name"] for row in run.state.checks}
    assert len(run.worker.author_prompts) == 1
    assert stage(run)["stop"] == "all_reviewed_checks_passed"
    assert run.delivered_words() == DRAFT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "later"), [(SUFFIX_REPAIRED, ()), (DRAFT, (SUFFIX_REPAIRED,))],
    ids=["correct-first-draft", "bad-first-draft"],
)
async def test_an_unreadable_method_that_reaches_execution_is_a_method_fault(tmp_path, monkeypatch, first, later):
    # As a method registered before the generator read its commands, or by another path.
    monkeypatch.setattr(PublicVerification, "validate_shell_reading", lambda self: None)
    script = Script(first_draft=first, later_drafts=later, checks={"suffix": BARE_SUFFIX})
    run = await run_hosted(tmp_path, script)

    runs = suffix_runs(run)
    assert run.feedback["selected"]["observation"]["checks"][SUFFIX_CHECK]["class"] == "environment"
    assert {entry["method_prerequisite"]["kind"] for entry in runs} == {"shell_syntax"}
    # No turn is spent on it, and it does not decide which draft is delivered.
    assert len(run.worker.author_prompts) == 1
    assert stage(run)["stop"] == "no_repeated_failure"
    assert run.delivered_words() == first


SUFFIX_EXITS_TWO = probe(
    "import sys\n"
    "from textkit import truncate_words\n"
    "if truncate_words('one two three', 1, suffix=' [more]') != 'one [more]':\n"
    "    print('custom suffix ignored', file=sys.stderr)\n"
    "    sys.exit(2)\n"
)
SUFFIX_IN_SHELL = (
    "test \"$(python3 -c \"from textkit import truncate_words; "
    "print(truncate_words('one two three', 1, suffix=' [more]'))\")\" = 'one [more]'"
)
# The draft with a definition its own language cannot parse.
BROKEN = DRAFT.replace('suffix="..."):', "suffix=:", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "checks"),
    [
        # The assertion process ends itself with the status a shell gives a syntax error.
        (DRAFT, {"suffix": SUFFIX_EXITS_TWO}),
        # An ordinary shell command compares the public result.
        (DRAFT, {"suffix": SUFFIX_IN_SHELL}),
        # The draft's own code does not parse.
        (BROKEN, {}),
    ],
    ids=["assertion-exits-two", "shell-command", "draft-syntax-error"],
)
async def test_failures_of_commands_the_shell_reads_stay_the_authors(tmp_path, first, checks):
    assert BROKEN != DRAFT
    script = Script(first_draft=first, later_drafts=(SUFFIX_REPAIRED,), checks=checks)
    run = await run_hosted(tmp_path, script)

    observation = run.feedback["selected"]["observation"]["checks"]
    assert not any("method_prerequisite" in entry for row in observation.values() for entry in row["runs"])
    assert len(run.worker.author_prompts) == 2
    assert SUFFIX_CHECK in {row["name"] for row in public_failures(run.worker.author_prompts[1])}
    assert run.feedback["rounds"][0]["decision"] == "later_draft_selected"
    assert run.delivered_words() == SUFFIX_REPAIRED
