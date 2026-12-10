"""A drawn sheet is the authority; words only fill what the call has no image for.

The composer numbers cast from the reference slots the call actually attaches,
so a character with a sheet needs no wardrobe prose and a character without one
still does. A scene sheet likewise says more than a room description can.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

import jiuwenswarm
from jiuwenswarm.server.runtime.designer.pipeline import (
    video_prompt_practice as practice,
)
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ReferenceSlot

NAMES = {"char_1": "Grandma", "char_2": "Maya"}

_NODE_TOOLS = (
    Path(jiuwenswarm.__file__).parent
    / "resources"
    / "agent"
    / "workspace"
    / "plugins"
    / "agent_groups"
    / "designer"
    / "tools"
    / "node_tools.py"
)


@pytest.fixture(scope="module")
def node_tools() -> ModuleType:
    spec = importlib.util.spec_from_file_location("designer_node_tools_lock_scope", _NODE_TOOLS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def _two_name_graph() -> dict:
    """One character node whose sheet draws Grandma and Maya, as a combined cast does."""
    graph = _graph()
    graph["nodes"] = [
        {
            "id": "n_char_1",
            "label": "Character 1: Grandma",
            "config": {
                "role": "character",
                "character_name": "Grandma",
                "character_names": ["Grandma", "Maya"],
                "character_ids": ["char_1", "char_2"],
            },
        }
    ]
    return graph


def _slot(index: int, role: str, label: str, node_id: str | None = None) -> ReferenceSlot:
    return ReferenceSlot(
        index=index, role=role, label=label, path=Path(f"C:/tmp/{index}.png"), node_id=node_id
    )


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


def test_an_offscreen_speaker_keeps_dialogue_with_or_without_a_sheet() -> None:
    cfg = _cfg(
        on_screen=["char_1"],
        character_ids=["char_1"],
        cast_names=["Grandma"],
        offscreen=["char_2"],
        speech_by_character={"char_2": "Are you there?"},
    )

    plated = _prompt(cfg, [_slot(1, "character", "Grandma"), _slot(2, "character", "Maya")])
    bare = _prompt(cfg, [_slot(1, "character", "Grandma")])

    for prompt in (plated, bare):
        assert prompt.count("Are you there?") == 1
        assert "Maya, heard offscreen" in prompt
        assert "goose-yellow knit dress" not in prompt


@pytest.mark.parametrize("visibility", ["voice", "partial", "overlap", "exited"])
def test_only_the_visible_speaker_gets_their_own_wardrobe(node_tools, visibility):
    graph = _graph()
    graph["metadata"]["production_specs"] = "FILM BIBLE: Maya wears a yellow sleeve in every shot."
    cfg = _cfg(costume_lock="Grandma: red cloak, scarf: silk",
               speech_by_character={"char_2": "Under the clock."})
    cfg["offscreen"] = ["char_2"] if visibility != "partial" else []
    if visibility != "voice":
        cfg["occupancy"] = {"partial": ["Maya"], "background": ["char_2"]}
    if visibility == "exited":
        cfg["exited_ids"] = ["char_2"]
    if visibility == "overlap":
        cfg["wardrobe_lock"] = {"char_2": "blue coat"}
    slots = [_slot(1, "character", "Grandma"), _slot(2, "scene", "Hall")]
    prompt = practice.compose_practice_prompt(cfg=cfg, graph=graph, action="A clock ticks.", slots=slots)
    locks = node_tools._locks(cfg, graph["metadata"], clip_plates=(True, True),
                             covered=node_tools._covered_names(slots, graph), clip_graph=graph)
    for text in (str(locks), prompt):
        assert "red cloak" not in text and "scarf: silk" not in text
        assert ("yellow sleeve" in text) == (visibility == "partial")
        assert ("blue coat" in text) == (visibility == "overlap")
    if visibility != "exited":
        assert prompt.count("Under the clock.") == 1
        assert ("heard offscreen" in prompt) == (visibility == "voice")
    assert prompt.count("partially visible") == int(visibility in {"partial", "overlap"})


@pytest.mark.parametrize("override", [None, "navy blazer"])
def test_unwired_sheet_uses_only_the_missing_persons_outfit(node_tools, tmp_path, override):
    from jiuwenswarm.server.runtime.designer.handlers.clip import collect_clip_reference_slots
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    graph = _graph()
    cast = graph["metadata"]["script_analysis"]["characters"]
    cast.extend({"id": x, "name": x} for x in ("Leo", "Ben", "Zoe", "Absent"))
    names = ["Grandma", "Leo", "Ben", "Zoe", "Maya", "Hall"]
    cfg = _cfg(on_screen=["char_1", "Leo", "Ben", "Zoe", "char_2"], cast_names=names[:5],
               costume_lock="Grandma: stale pink cardigan; Absent: silver spacesuit")
    if override:
        cfg["costume_by_id"] = {"char_2": override}
    graph["metadata"]["production_specs"] = (
        "USER INTENT: Grandma in pink; Absent wears silver\n"
        "CAST IDENTITY LOCKS (one body per id):\n"
        "- char_1=Grandma: [wardrobe=stale pink cardigan]\n"
        "- char_2=Maya: [wardrobe=yellow dress, sex=female]\n"
        "- Absent=Absent: [wardrobe=silver spacesuit]\n"
        "SPATIAL / LIGHTING / CROWD LOCKS:\n- room=Hall: stale chandelier"
    )
    node = {"id": "clip", "type": "video", "config": cfg}
    graph["nodes"].append(node)
    graph["edges"] = []
    run = {"node_states": {}}
    for i, name in enumerate(names):
        cid = {"Grandma": "char_1", "Maya": "char_2"}.get(name, name)
        # The first sheet has been renamed, but the cast ID remains stable.
        label = "Nana" if name == "Grandma" else name
        conf = {"pipeline": "scene"} if name == "Hall" else {
            "pipeline": "character", "character_ids": [cid], "character_name": label}
        graph["nodes"].append({"id": name, "type": "image", "label": label, "config": conf})
        graph["edges"].append({"id": f"e{i}", "source": name, "target": "clip", "kind": "data"})
        path = tmp_path / f"{name}.png"
        path.touch()
        run["node_states"][name] = {"status": "completed", "output_ref": {"kind": "image", "uri": path.as_uri()}}
    ctx = NodeExecutionContext(graph, "r", "clip", run)
    assert [s.node_id for s in collect_clip_reference_slots(ctx, node=node)] == names
    graph["edges"] = [edge for edge in graph["edges"] if edge["source"] != "Maya"]
    slots = collect_clip_reference_slots(ctx, node=node)
    assert [s.node_id for s in slots] == ["Grandma", "Leo", "Ben", "Zoe", "Hall"]
    locks = node_tools._locks(cfg, graph["metadata"], clip_plates=(True, True),
                             covered=node_tools._covered_names(slots, graph), clip_graph=graph)
    prompt = practice.compose_practice_prompt(cfg=cfg, graph=graph, action="Maya waves.", slots=slots)
    for text in (prompt, str(locks)):
        assert (override or "yellow dress") in text
        assert ("yellow dress" in text) == (override is None)
        assert all(s not in text for s in ("pink cardigan", "silver spacesuit", "stale chandelier"))


def test_a_combined_sheet_covers_the_second_person_it_draws() -> None:
    cfg = _cfg(
        on_screen=["char_1", "char_2"],
        character_ids=["char_1", "char_2"],
        cast_names=["Grandma", "Maya"],
        clip_action="Grandma and Maya set the table.",
    )
    graph = _two_name_graph()
    slots = [_slot(1, "character", "Grandma", node_id="n_char_1")]

    prompt = practice.compose_practice_prompt(
        cfg=cfg, graph=graph, action=str(cfg["clip_action"]), camera="", slots=slots
    )

    # One sheet draws both people, so neither wardrobe needs restating.
    assert "burgundy turtleneck" not in prompt
    assert "goose-yellow knit dress" not in prompt


def test_a_sheet_covers_the_name_the_analysis_uses() -> None:
    cfg = _cfg(
        on_screen=["char_2"],
        character_ids=["char_2"],
        cast_names=["Maya"],
        clip_action="Maya looks up.",
    )
    graph = _graph()
    graph["nodes"] = [
        {
            "id": "n_char_2",
            "label": "Maya",
            "config": {
                "role": "character",
                "character_name": "Maya Chen",
                "character_ids": ["char_2"],
            },
        }
    ]
    slots = [_slot(1, "character", "Maya Chen", node_id="n_char_2")]

    prompt = practice.compose_practice_prompt(
        cfg=cfg, graph=graph, action=str(cfg["clip_action"]), camera="", slots=slots
    )

    # The lock and the analysis call her Maya; the sheet knows her as Maya Chen.
    assert "goose-yellow knit dress" not in prompt


def test_the_clip_context_and_the_prompt_agree_on_who_is_drawn(node_tools: ModuleType) -> None:
    graph = _two_name_graph()
    slots = [_slot(1, "character", "Grandma", node_id="n_char_1")]

    assert practice._sheet_names(slots, graph) == node_tools._covered_names(slots, graph)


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
