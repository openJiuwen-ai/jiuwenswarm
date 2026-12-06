"""A drawn sheet is the authority; words only fill what the call has no image for.

The composer numbers cast from the reference slots the call actually attaches,
so a character with a sheet needs no wardrobe prose and a character without one
still does. A scene sheet likewise says more than a room description can.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.pipeline import (
    video_prompt_practice as practice,
)
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ReferenceSlot

NAMES = {"char_1": "Grandma", "char_2": "Maya"}


@pytest.fixture(autouse=True)
def _english(monkeypatch):
    monkeypatch.setattr(practice, "current_content_language", lambda: "en")


def _graph() -> dict:
    return {
        "nodes": [],
        "metadata": {
            "script_analysis": {
                "characters": [
                    {"id": "char_1", "name": "Grandma"},
                    {"id": "char_2", "name": "Maya"},
                ]
            }
        },
    }


def _cfg(**overrides) -> dict:
    cfg = {
        "pipeline": "clip",
        "setting_id": "set_1",
        "on_screen": ["char_1"],
        "character_ids": ["char_1"],
        "cast_names": ["Grandma"],
        "costume_lock": "Grandma: burgundy turtleneck; Maya: goose-yellow knit dress",
        "clip_action": "Grandma lifts her glass.",
        "camera": "fixed medium shot",
    }
    cfg.update(overrides)
    return cfg


def _slot(index: int, role: str, label: str) -> ReferenceSlot:
    return ReferenceSlot(index=index, role=role, label=label, path=Path(f"C:/tmp/{index}.png"))


def _prompt(cfg: dict, slots: list[ReferenceSlot] | None) -> str:
    return practice.compose_practice_prompt(
        cfg=cfg,
        graph=_graph(),
        action=str(cfg.get("clip_action") or ""),
        camera=str(cfg.get("camera") or ""),
        slots=slots,
    )


def test_a_character_sheet_replaces_wardrobe_prose() -> None:
    plated = _prompt(_cfg(), [_slot(1, "character", "Grandma")])

    assert "Grandma" in plated
    assert "burgundy turtleneck" not in plated


def test_a_character_without_a_sheet_keeps_the_wardrobe() -> None:
    bare = _prompt(_cfg(), [])

    assert "burgundy turtleneck" in bare


def test_a_scene_sheet_replaces_the_room_description() -> None:
    cfg = _cfg(
        scene_node_id="n_scene",
        scene_specs={
            "lighting": "warm lamp key light from the ceiling",
            "objects": ["long table", "sideboard"],
        },
    )

    plated = _prompt(cfg, [_slot(1, "character", "Grandma"), _slot(2, "scene", "living room")])
    bare = _prompt(cfg, [])

    assert "warm lamp key light" not in plated
    assert "long table" not in plated
    assert "warm lamp key light" in bare


def test_a_partial_character_with_a_sheet_gets_no_wardrobe_prose() -> None:
    cfg = _cfg(
        on_screen=["char_1"],
        character_ids=["char_1"],
        cast_names=["Grandma"],
        occupancy={"partial": ["Maya"]},
    )

    plated = _prompt(cfg, [_slot(1, "character", "Grandma"), _slot(2, "character", "Maya")])
    bare = _prompt(cfg, [_slot(1, "character", "Grandma")])

    # A sheet attached for the person already draws the look; without one the
    # words are all the model has.
    assert "goose-yellow knit dress" not in plated
    assert "goose-yellow knit dress" in bare


def test_an_offscreen_speaker_with_a_sheet_gets_no_wardrobe_prose() -> None:
    cfg = _cfg(
        on_screen=["char_1"],
        character_ids=["char_1"],
        cast_names=["Grandma"],
        offscreen=["char_2"],
        speech_by_character={"char_2": "Are you there?"},
    )

    plated = _prompt(cfg, [_slot(1, "character", "Grandma"), _slot(2, "character", "Maya")])
    bare = _prompt(cfg, [_slot(1, "character", "Grandma")])

    assert "Are you there?" in plated
    assert "goose-yellow knit dress" not in plated
    assert "goose-yellow knit dress" in bare


def test_a_wardrobe_delta_reads_once_as_now_wearing() -> None:
    cfg = _cfg(wardrobe_delta={"char_1": "now wearing Grandma's wool shawl"})

    prompt = _prompt(cfg, [_slot(1, "character", "Grandma")])

    assert "now wearing Grandma's wool shawl" in prompt
    assert "wearing now wearing" not in prompt
    assert "burgundy turtleneck" not in prompt


def test_a_wardrobe_delta_without_a_lead_reads_as_now_wearing() -> None:
    cfg = _cfg(wardrobe_delta={"char_1": "Grandma's wool shawl"})

    prompt = _prompt(cfg, [_slot(1, "character", "Grandma")])

    assert "now wearing Grandma's wool shawl" in prompt


def test_garment_clause_drops_the_lead() -> None:
    assert practice.garment_clause("now wearing a red poncho") == "a red poncho"
    assert practice.garment_clause("a red poncho") == "a red poncho"


_SUPERVISOR = {
    "id": "char_1",
    "name": "女主管",
    "identity_attrs": {
        "wardrobe": "top=浅灰衬衫; bottom=深灰西裤; outerwear=灰色西装外套; footwear=深色低跟皮鞋"
    },
}


def test_trimming_cuts_whole_sentences_and_reports_them() -> None:
    text = "First sentence stays. Second sentence stays. Third sentence goes."

    fitted, dropped = practice.fit_prompt_to_budget(
        text, len("First sentence stays. Second sentence stays.") + 1
    )

    assert fitted == "First sentence stays. Second sentence stays."
    assert dropped == ["Third sentence goes."]


def test_trimming_stops_at_the_first_sentence_that_does_not_fit() -> None:
    text = "First stays. This middle sentence is much too long to fit. End."

    fitted, dropped = practice.fit_prompt_to_budget(text, len("First stays. End.") + 1)

    # A short tail must not survive an action sentence that was cut.
    assert fitted == "First stays."
    assert dropped == ["This middle sentence is much too long to fit.", "End."]


def test_story_coverage_never_exceeds_the_budget() -> None:
    verbose = " ".join(f"Sentence {n} about the dinner." for n in range(600))

    fitted, notes = practice.ensure_story_lock_coverage(verbose, _cfg(), graph=_graph())

    assert len(fitted) <= practice.resolve_clip_prompt_budget()
    assert any(str(note).startswith("dropped_tail:") for note in notes)


def test_a_composed_prompt_never_exceeds_the_budget() -> None:
    verbose = " ".join(f"Sentence {n} about the dinner." for n in range(600))
    cfg = _cfg(clip_action=verbose)

    prompt = practice.compose_practice_prompt(
        cfg=cfg, graph=_graph(), action=verbose, camera="", slots=[]
    )

    assert len(prompt) <= practice.resolve_clip_prompt_budget()
