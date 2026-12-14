# Copyright (c) 2026 Chrys. All rights reserved.

"""After a rejected revision: which draft is delivered, and whether one more turn is worth it.

Every scenario enters through the hosted run-json suite entry with the real
native plugin, Core's WorkRuntime and its check runner (see
``partial_review_support``). The first author turn always writes the same
first draft of the same public task; it is never told what the checks will
ask. Later author turns are scripted authors that read only the feedback they
were handed. Each scenario returns what it observed, so the handoff's recorder
can run the same scenarios on another tree without asserting.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from jiuwenswarm.lh import partial_review_feedback as feedback
from partial_review_support import (
    COMMENTED,
    COMPLETE,
    DRAFT,
    REGRESSED,
    SUFFIX_REPAIRED,
    Script,
    jump_clock,
    run_hosted,
)
from test_partial_review_feedback import (
    ALL_PASSED,
    REGRESSED_AGAIN,
    SUFFIX_CHECK,
    SUFFIX_FAILS,
    assert_review_still_incomplete,
    check_of,
    path_without_a_runtime_tool,
    public_failures,
)

UNCHANGED_CHECK = check_of(2)
# The paragraph a turn that continues from a rejected revision opens with.
FOLLOW_UP = "Your previous revision in this checkout was not delivered."
DRAFTS = {
    DRAFT: "first_draft",
    REGRESSED: "regressed",
    SUFFIX_REPAIRED: "repaired",
    COMPLETE: "complete",
    COMMENTED: "first_draft_behavior",
}


class Responder:
    """``later_drafts`` of a scripted author that reads the feedback of its own turn.

    ``respond(turn, failing, prompt)`` returns the draft the turn writes, or
    ``None`` for no change. ``failing`` names the checks the turn was told
    fail in every run. What each turn was handed, and which draft its checkout
    held before it wrote anything, is kept in ``handed``.
    """

    def __init__(self, respond: Callable[[int, list[str], str], str | None]) -> None:
        self.respond = respond
        self.worker: Any = None
        self.controller: Any = None
        self.checkout: str | None = None
        self.handed: list[dict[str, Any]] = []

    def bind(self, number: int, controller: Any) -> None:
        self.controller = controller
        worker = controller._plugin._worker
        if worker is self.worker:
            return
        self.worker = worker
        author = worker._author

        def read_checkout(kwargs: dict[str, Any], prompt: str, workspace: Any) -> Any:
            draft = Path(workspace) / worker.script.project.draft_path
            self.checkout = draft.read_text() if draft.exists() else None
            return author(kwargs, prompt, workspace)

        worker._author = read_checkout

    def __len__(self) -> int:
        # Any later turn is answered; how many there are is the product's decision.
        return 1_000_000

    def __getitem__(self, index: int) -> str | None:
        prompt = self.worker.author_prompts[-1]
        failing = [row["name"] for row in public_failures(prompt)]
        self.handed.append(
            {
                "turn": index + 2,
                "failing": failing,
                "follow_up": FOLLOW_UP in prompt,
                "names_the_lost_check": UNCHANGED_CHECK in prompt.split("Public failures in every run:")[0],
                "checkout": name_of(self.checkout),
            }
        )
        return self.respond(index + 2, failing, prompt)


def evidence_author(turn: int, failing: list[str], prompt: str) -> str | None:
    """Repairs what it is shown: the suffix first in a way that breaks short text, then both."""
    if UNCHANGED_CHECK in failing:
        # Shown that short text is no longer returned unchanged: keep the suffix repair and fix that.
        return SUFFIX_REPAIRED
    if SUFFIX_CHECK in failing:
        return REGRESSED
    return None


def repeating_author(turn: int, failing: list[str], prompt: str) -> str | None:
    """Proposes the same fix whatever it is shown."""
    return REGRESSED if turn == 2 else REGRESSED_AGAIN


def name_of(words: str | None) -> str | None:
    return DRAFTS.get(words, "other") if words is not None else None


def observe(run: Any, responder: Responder | None = None) -> dict[str, Any]:
    """Who received which evidence, what was decided and which code the caller got."""
    record = run.feedback or {}
    block = run.finished.get("partial_review_feedback") or {}
    keys = ("round", "decision", "reason", "fixed", "lost", "progress", "from_round", "from_tree", "candidate_tree")
    report = run.report
    return {
        "author_turns": len(run.worker.author_prompts),
        "handed": responder.handed if responder is not None else None,
        "rounds": [{key: row.get(key) for key in keys if key in row} for row in record.get("rounds", [])],
        "stop": block.get("stop"),
        "rounds_ran": block.get("rounds"),
        "rounds_selected": block.get("rounds_selected"),
        "selected": block.get("selected"),
        "selected_draft": block.get("selected_draft"),
        "consecutive_stalls": record.get("consecutive_stalls"),
        "first_draft_tree": (record.get("first_draft") or {}).get("candidate_tree"),
        "delivered": name_of(run.delivered_words()),
        "delivered_tree": (report.get("candidate") or {}).get("tree"),
        "core_candidate_tree": (report.get("core_candidate") or {}).get("tree"),
        "export_status": report.get("export_status"),
        "stop_reason": run.finished["outcome"]["stop_reason"],
        "internal_failure": run.finished["outcome"]["internal_failure"],
        "exit_code": run.exit_code,
        "run": run,
    }


async def hosted(tmp_path: Path, script: Script, responder: Responder | None = None, **options) -> dict[str, Any]:
    binders = [responder.bind] if responder is not None else []
    extra = options.pop("before_invocation", None)
    if extra is not None:
        binders.append(extra)

    def before(number: int, controller: Any) -> None:
        for bind in binders:
            bind(number, controller)

    run = await run_hosted(tmp_path, script, before_invocation=before, **options)
    return observe(run, responder)


# -- scenarios: the same task and the same first draft in every one ---------------


async def revised_once(tmp_path: Path) -> dict[str, Any]:
    """The first revision repairs the failure and keeps the rest."""
    responder = Responder(lambda turn, failing, prompt: SUFFIX_REPAIRED if SUFFIX_CHECK in failing else None)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def wrong_then_right(tmp_path: Path) -> dict[str, Any]:
    """The first revision repairs the failure and breaks a passing check; the author is shown that."""
    responder = Responder(evidence_author)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def same_fix_again(tmp_path: Path) -> dict[str, Any]:
    """The author proposes the same fix whatever it is shown."""
    responder = Responder(repeating_author)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def unchanged_after_rejection(tmp_path: Path) -> dict[str, Any]:
    """The turn after the rejected revision leaves that revision as it is."""
    responder = Responder(lambda turn, failing, prompt: REGRESSED if turn == 2 else None)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def back_to_the_first_failure(tmp_path: Path) -> dict[str, Any]:
    """The turn after the rejected revision repairs what it lost and brings back the first draft's failure."""
    responder = Responder(lambda turn, failing, prompt: REGRESSED if turn == 2 else COMMENTED)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def first_draft_correct(tmp_path: Path) -> dict[str, Any]:
    """The same task, a first draft that already passes every reviewed check."""
    responder = Responder(evidence_author)
    return await hosted(tmp_path, Script(first_draft=SUFFIX_REPAIRED, later_drafts=responder), responder)


async def environment_left(tmp_path: Path) -> dict[str, Any] | None:
    """A fourth reviewed check needs a runtime tool this environment does not have.

    Core's check runner records the failed lookup as a missing prerequisite,
    so that check is ``environment`` on every draft. ``None`` when no search
    path here lacks such a tool and keeps git, sh and python3.
    """
    narrowed = path_without_a_runtime_tool()
    if narrowed is None:
        return None
    missing, search_path = narrowed
    saved = os.environ["PATH"]
    os.environ["PATH"] = search_path
    responder = Responder(evidence_author)
    script = Script(
        reviewed=("export", "unchanged", "suffix", "empty"),
        checks={"empty": missing + " --version"},
        later_drafts=responder,
    )
    try:
        seen = await hosted(tmp_path, script, responder)
    finally:
        os.environ["PATH"] = saved
    seen["missing_tool"] = missing
    return seen


async def cancelled_during_follow_up(tmp_path: Path) -> dict[str, Any]:
    """The invocation is stopped while the turn after the rejected revision runs."""

    def respond(turn: int, failing: list[str], prompt: str) -> str | None:
        if turn == 3:
            responder.controller._abort.set()
        return evidence_author(turn, failing, prompt)

    responder = Responder(respond)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def no_time_after_rejection(tmp_path: Path) -> dict[str, Any]:
    """While the first revision is written, the trial clock moves to 40 s before the stage's deadline.

    The revision can still be observed twice before that deadline; a further
    turn could not end early enough for its own draft to be observed.
    """

    def respond(turn: int, failing: list[str], prompt: str) -> str | None:
        if turn == 2:
            controller = responder.controller
            marker = controller._progress(controller._invocation.state)["partial_review_feedback"]
            kept = marker["selected"]["observation"]
            per_run = float(kept["observed_seconds"]) / max(1, len(kept["runs"]))
            deadline = float(marker["rounds"][-1]["deadline_unix"]) + 2 * per_run
            jump_clock(controller, deadline - 40.0 - controller._budget.clock())
        return evidence_author(turn, failing, prompt)

    responder = Responder(respond)
    return await hosted(tmp_path, Script(later_drafts=responder), responder)


async def kept_export_lost(tmp_path: Path) -> dict[str, Any]:
    """The kept draft's sealed export disappears while the first revision is written.

    Before another turn the kept draft must still be exportable from Core's
    own record of that exact checkpoint; otherwise nothing more is attempted.
    """
    removed: list[str] = []

    def respond(turn: int, failing: list[str], prompt: str) -> str | None:
        if turn == 2:
            for export in sorted((tmp_path / "output" / "stages").glob("p0-*/export.json")):
                export.unlink()
                removed.append(str(export))
        return evidence_author(turn, failing, prompt)

    responder = Responder(respond)
    seen = await hosted(tmp_path, Script(later_drafts=responder), responder)
    seen["removed_exports"] = len(removed)
    return seen


async def kept_export_lost_then_stop(tmp_path: Path) -> dict[str, Any]:
    """The kept draft's sealed export disappears during a revision that repairs nothing.

    No further turn follows; the invocation still has to deliver the kept draft.
    """
    removed: list[str] = []

    def respond(turn: int, failing: list[str], prompt: str) -> str | None:
        if turn == 2:
            for export in sorted((tmp_path / "output" / "stages").glob("p0-*/export.json")):
                export.unlink()
                removed.append(str(export))
            return COMMENTED
        return None

    responder = Responder(respond)
    seen = await hosted(tmp_path, Script(later_drafts=responder), responder)
    seen["removed_exports"] = len(removed)
    return seen


async def restarted_after_follow_up(tmp_path: Path) -> dict[str, Any]:
    """A second invocation of the same Work after the stage kept the first draft."""
    responder = Responder(repeating_author)
    return await hosted(tmp_path, Script(later_drafts=responder), responder, invocations=2)


# -- the rule, on its own ----------------------------------------------------------


SCOPE = "scope-of-the-registered-checks"
HOLDS = SimpleNamespace(tree="rejected-tree", checkpoint="rejected-checkpoint")


def rejected_round(
    left: str = "reproduced", observed: dict[str, Any] | None = None, **change: Any,
) -> dict[str, Any]:
    """A finished round: its revision repaired the suffix check, and the check it lost is of class ``left``."""
    observation = {
        "check_scope": SCOPE,
        "candidate_tree": HOLDS.tree,
        "candidate_checkpoint": HOLDS.checkpoint,
        "checks": {
            check_of(1): {"class": "passed"},
            UNCHANGED_CHECK: {"class": left},
            SUFFIX_CHECK: {"class": "passed"},
        },
        **(observed or {}),
    }
    return {
        "round": 1,
        "decision": "previous_draft_kept",
        "reason": "regressed",
        "fixed": [SUFFIX_CHECK],
        "lost": [UNCHANGED_CHECK],
        "progress": [SUFFIX_CHECK],
        "observation": observation,
        **change,
    }


@pytest.mark.parametrize(
    ("record", "holds", "earned"),
    [
        (rejected_round(), HOLDS, True),
        (rejected_round("inconsistent"), HOLDS, True),
        (rejected_round(reason="not_repaired", fixed=[], lost=[]), HOLDS, True),
        # It repaired nothing it was handed.
        (rejected_round(progress=[]), HOLDS, False),
        # What it still fails no turn can act on.
        (rejected_round("unreliable"), HOLDS, False),
        (rejected_round("environment"), HOLDS, False),
        (rejected_round("not_run"), HOLDS, False),
        # Its runs are no complete judgment of it.
        (rejected_round(observed={"unavailable": True}, reason="observation_incomplete"), HOLDS, False),
        (rejected_round(observed={"unavailable": True}), HOLDS, False),
        (rejected_round(observed={"check_scope": "another-scope"}), HOLDS, False),
        (rejected_round(reason="not_comparable"), HOLDS, False),
        (rejected_round(reason="unchanged_draft", observation=None), HOLDS, False),
        # It was selected: the next turn starts from it as the delivered draft.
        (rejected_round(decision="later_draft_selected", reason="repaired", lost=[]), HOLDS, False),
        # Core does not hold exactly that draft.
        (rejected_round(), SimpleNamespace(tree=HOLDS.tree, checkpoint="another-checkpoint"), False),
        (rejected_round(), SimpleNamespace(tree="another-tree", checkpoint=HOLDS.checkpoint), False),
    ],
)
def test_a_rejected_draft_earns_a_further_turn_only_by_its_own_progress(record, holds, earned):
    before = copy.deepcopy(record)
    follow = feedback.follow_up(record, SCOPE, holds)
    assert record == before
    if not earned:
        assert follow is None
        return
    assert follow == {
        "round": 1,
        "observation": record["observation"],
        "progress": record["progress"],
        "lost": record["lost"],
    }


# -- tests --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_revision_that_repairs_and_keeps_is_delivered_after_one_turn(tmp_path):
    seen = await revised_once(tmp_path)
    assert_review_still_incomplete(seen["run"])
    assert seen["author_turns"] == 2
    assert seen["handed"] == [
        {
            "turn": 2,
            "failing": [SUFFIX_CHECK],
            "follow_up": False,
            "names_the_lost_check": False,
            "checkout": "first_draft",
        },
    ]
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("all_reviewed_checks_passed", 1, 1)
    assert seen["delivered"] == "repaired" and seen["selected_draft"] == ALL_PASSED


@pytest.mark.asyncio
async def test_a_rejected_revision_hands_its_regression_back_and_the_second_revision_is_delivered(tmp_path):
    seen = await wrong_then_right(tmp_path)
    assert_review_still_incomplete(seen["run"])
    assert seen["author_turns"] == 3
    # The first revision was told the suffix check fails; the second was told that its own
    # revision, which its checkout holds, no longer returns short text unchanged.
    assert seen["handed"] == [
        {
            "turn": 2,
            "failing": [SUFFIX_CHECK],
            "follow_up": False,
            "names_the_lost_check": False,
            "checkout": "first_draft",
        },
        {
            "turn": 3,
            "failing": [UNCHANGED_CHECK],
            "follow_up": True,
            "names_the_lost_check": True,
            "checkout": "regressed",
        },
    ]
    first, second = seen["rounds"]
    assert (first["decision"], first["reason"], first["fixed"], first["lost"], first["progress"]) == (
        "previous_draft_kept", "regressed", [SUFFIX_CHECK], [UNCHANGED_CHECK], [SUFFIX_CHECK],
    )
    # The second turn starts from the exact rejected revision and is judged against the kept draft.
    assert second["from_round"] == 1 and second["from_tree"] == first["candidate_tree"]
    assert (second["decision"], second["reason"], second["fixed"], second["lost"]) == (
        "later_draft_selected", "repaired", [SUFFIX_CHECK], [],
    )
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("all_reviewed_checks_passed", 2, 1)
    assert seen["consecutive_stalls"] == 0
    assert seen["delivered"] == "repaired" and seen["selected_draft"] == ALL_PASSED
    assert seen["delivered_tree"] == seen["core_candidate_tree"]


@pytest.mark.asyncio
async def test_the_same_fix_again_ends_the_stage_and_the_first_draft_is_delivered(tmp_path):
    seen = await same_fix_again(tmp_path)
    assert_review_still_incomplete(seen["run"])
    # One further turn, earned by the repair the first revision made; it repaired nothing it was shown.
    assert seen["author_turns"] == 3
    assert [row["failing"] for row in seen["handed"]] == [[SUFFIX_CHECK], [UNCHANGED_CHECK]]
    assert [row["checkout"] for row in seen["handed"]] == ["first_draft", "regressed"]
    first, second = seen["rounds"]
    assert first["progress"] == [SUFFIX_CHECK] and second["progress"] == []
    assert (second["decision"], second["reason"], second["lost"]) == (
        "previous_draft_kept",
        "regressed",
        [UNCHANGED_CHECK],
    )
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("regressed", 2, 0)
    assert seen["consecutive_stalls"] == 1
    assert seen["delivered"] == "first_draft" and seen["selected_draft"] == SUFFIX_FAILS
    assert seen["export_status"] == "exported_from_partial_review_feedback"
    assert seen["delivered_tree"] == seen["first_draft_tree"] != seen["core_candidate_tree"]


@pytest.mark.asyncio
async def test_a_further_turn_that_changes_nothing_ends_the_stage(tmp_path):
    seen = await unchanged_after_rejection(tmp_path)
    assert seen["author_turns"] == 3
    assert [row["checkout"] for row in seen["handed"]] == ["first_draft", "regressed"]
    first, second = seen["rounds"]
    # A new checkpoint of the rejected tree is no new evidence: it is not observed or judged again.
    assert (second["decision"], second["reason"], second["from_round"]) == ("previous_draft_kept", "unchanged_draft", 1)
    assert second["candidate_tree"] == second["from_tree"] == first["candidate_tree"]
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("unchanged_draft", 2, 0)
    assert seen["consecutive_stalls"] == 1
    assert seen["delivered"] == "first_draft" and seen["delivered_tree"] == seen["first_draft_tree"]


@pytest.mark.asyncio
async def test_failures_a_turn_was_already_handed_are_not_handed_again(tmp_path):
    seen = await back_to_the_first_failure(tmp_path)
    # The second revision repaired what it was handed and brought back the very failure
    # the first revision had been handed: that task is not handed to a fourth turn.
    assert seen["author_turns"] == 3
    assert [row["failing"] for row in seen["handed"]] == [[SUFFIX_CHECK], [UNCHANGED_CHECK]]
    first, second = seen["rounds"]
    assert (second["decision"], second["reason"], second["progress"]) == (
        "previous_draft_kept",
        "not_repaired",
        [UNCHANGED_CHECK],
    )
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("same_feedback_repeated", 2, 0)
    assert seen["consecutive_stalls"] == 0
    assert seen["delivered"] == "first_draft" and seen["delivered_tree"] == seen["first_draft_tree"]


@pytest.mark.asyncio
async def test_a_correct_first_draft_is_never_handed_back(tmp_path):
    seen = await first_draft_correct(tmp_path)
    assert seen["author_turns"] == 1 and seen["handed"] == []
    assert (seen["stop"], seen["rounds_ran"]) == ("all_reviewed_checks_passed", 0)
    assert seen["delivered"] == "repaired"


@pytest.mark.asyncio
async def test_a_check_this_environment_cannot_run_is_never_handed_on_and_ends_the_turns(tmp_path):
    seen = await environment_left(tmp_path)
    if seen is None:
        pytest.skip("no search path here lacks a runtime tool and keeps git, sh and python3")
    environment_check = check_of(4)
    # The repair path is the same as without that check; the check itself reaches nobody.
    assert seen["author_turns"] == 3
    assert [row["failing"] for row in seen["handed"]] == [[SUFFIX_CHECK], [UNCHANGED_CHECK]]
    assert all(environment_check not in row["failing"] for row in seen["handed"])
    assert seen["rounds"][-1]["decision"] == "later_draft_selected"
    kept = seen["run"].feedback["selected"]["observation"]["checks"]
    assert kept[environment_check]["class"] == "environment"
    assert kept[environment_check]["runs"][0]["method_prerequisite"] == {
        "kind": "tool_lookup", "value": seen["missing_tool"],
    }
    # What is left can only be settled by the environment: no further turn.
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("no_repeated_failure", 2, 1)
    assert seen["selected_draft"] == {**ALL_PASSED, "environment": 1}
    assert seen["delivered"] == "repaired"


@pytest.mark.asyncio
async def test_a_stop_during_the_further_turn_keeps_the_first_draft(tmp_path):
    seen = await cancelled_during_follow_up(tmp_path)
    assert seen["author_turns"] == 3 and seen["handed"][-1]["follow_up"]
    assert seen["handed"][-1]["checkout"] == "regressed"
    second = seen["rounds"][-1]
    # The further draft was saved but could not be judged once the stop arrived.
    assert (second["decision"], second["reason"]) == ("previous_draft_kept", "observation_incomplete")
    assert seen["stop"] == "observation_incomplete"
    assert seen["delivered"] == "first_draft"
    assert seen["export_status"] == "exported_from_partial_review_feedback"
    assert seen["delivered_tree"] == seen["first_draft_tree"]


@pytest.mark.asyncio
async def test_no_further_turn_without_time_for_it(tmp_path):
    seen = await no_time_after_rejection(tmp_path)
    assert seen["author_turns"] == 2
    (first,) = seen["rounds"]
    assert (first["reason"], first["progress"]) == ("regressed", [SUFFIX_CHECK])
    # The further turn was earned, and refused at admission like any turn without time for its own judgment.
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("insufficient_time", 1, 0)
    # The rejected revision repaired what it was handed: no stall is counted for it.
    assert seen["consecutive_stalls"] == 0
    assert seen["delivered"] == "first_draft"
    assert seen["export_status"] == "exported_from_partial_review_feedback"
    assert seen["delivered_tree"] == seen["first_draft_tree"]


@pytest.mark.asyncio
async def test_a_kept_draft_whose_sealed_export_is_gone_is_exported_again_before_another_turn(tmp_path):
    seen = await kept_export_lost(tmp_path)
    assert seen["removed_exports"] == 1
    assert seen["author_turns"] == 3
    assert seen["rounds"][-1]["decision"] == "later_draft_selected"
    assert seen["delivered"] == "repaired"


@pytest.mark.asyncio
async def test_a_kept_draft_whose_sealed_export_is_gone_is_still_delivered(tmp_path):
    seen = await kept_export_lost_then_stop(tmp_path)
    assert seen["removed_exports"] == 1
    assert seen["author_turns"] == 2
    assert (seen["stop"], seen["rounds_ran"]) == ("not_repaired", 1)
    # Exported again from Core's own record of the kept checkpoint, not from the lost seal.
    assert (seen["exit_code"], seen["internal_failure"]) == (0, False)
    assert seen["export_status"] == "exported_from_partial_review_feedback"
    assert seen["delivered_tree"] == seen["first_draft_tree"]
    assert seen["delivered"] == "first_draft"


@pytest.mark.asyncio
async def test_a_restart_after_the_further_turn_delivers_the_kept_draft_and_asks_nobody(tmp_path):
    seen = await restarted_after_follow_up(tmp_path)
    run = seen["run"]
    first, second = run.reports
    assert first["long_horizon"]["partial_review_feedback"]["stop"] == "regressed"
    assert run.dispatches[1] == []
    assert seen["author_turns"] == 3
    assert (seen["stop"], seen["rounds_ran"], seen["rounds_selected"]) == ("previous_draft_retained", 2, 0)
    assert second["export_status"] == "exported_from_partial_review_feedback"
    assert second["candidate"]["tree"] == first["candidate"]["tree"] == seen["first_draft_tree"]
    assert seen["delivered"] == "first_draft"
