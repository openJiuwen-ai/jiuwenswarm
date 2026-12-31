# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the scene, wardrobe and prop inputs together at the delivery boundary."""

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ReferencePanel, ReferenceSlot
from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import scene_records
from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import compose_practice_prompt
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks, apply_wan_call_locks


@pytest.mark.parametrize("people", [
    "十位证人按固定顺序站成一排", "five guests sit together", "Maya and Elise wait behind the rail",
    "一群学生围着桌子", "the family sits together", "ten witnesses standing in a row",
])
def test_empty_room_with_no_movable_props(people):
    analysis = {"characters": [{"id": "m", "name": "Maya"}],
                "scenes": [{"id": "room", "name": "Hall",
                            "fixed_features": ["Three windows", "East door", "Brass clock", "desk"],
                            "description": f"Three windows, {people}. East door. Brass clock."}]}
    cfg = {"pipeline": "scene", "setting_id": "room", "scene_specs": {"objects": ["desk", people]}}
    text = apply_image_call_locks("A crowd in the hall.", cfg=cfg, graph={"metadata": {"script_analysis": analysis}})
    assert people not in scene_records(analysis)["room"]["description"]
    assert people not in text and "crowd" not in text
    assert all(item in text for item in ("Three windows", "East door", "Brass clock", "desk"))


def cast():
    actors = [
        {"id": "a", "name": "Ada", "description": "silver hair", "clothing_parts": {"top": "burgundy knit"}},
        {"id": "e", "name": "Elise", "description": "platinum hair", "clothing_parts": {"outerwear": "red jacket"}},
        {"id": "m", "name": "Maya", "description": "dark braids",
         "clothing_parts": {"top": "canary-yellow sweater", "bottom": "navy jeans", "footwear": "pink boots"}},
    ]
    analysis = {"characters": actors, "movable_props": [{"id": "p1", "name": "white envelope", "quantity": 1},
                                                         {"id": "p2", "name": "brass key", "quantity": 1}]}
    graph = {"metadata": {"script_analysis": analysis}, "nodes": []}
    cfg = {"discovered_reference_model": "wan3.0-video", "clip_index": 1, "on_screen": ["a", "e", "m"], "cast_names": ["Ada", "Elise", "Maya"],
           "cast_actions": {"a": "stands still", "e": "raises the envelope", "m": "lifts the key"},
           "costume_lock": "Elise: blue suit; Maya: pink robe",
           "start_state": {"prop_owners": {"p1": "e", "p2": "m"}, "prop_hands": {"p1": "left", "p2": "right"}},
           "state_beats": [{"time": "2s", "action": "The key changes hands.", "prop_owners": {"p2": "e"}}],
           "end_state": {"prop_owners": {"p2": "scene"}, "prop_locations": {"p2": "railing"}}}
    slots = [ReferenceSlot(1, "character", "Ada", Path("1.png")),
             ReferenceSlot(2, "character", "Elise, Maya", Path("2.png"), panels=(
                 ReferencePanel("e", "Elise", "abc", (0, 0, 10, 10)),
                 ReferencePanel("m", "Maya", "def", (10, 0, 20, 10))))]
    return graph, cfg, slots


def deliver(graph, cfg, slots):
    prompt = compose_practice_prompt(cfg=cfg, graph=graph, action="In a row.", slots=slots)
    return apply_wan_call_locks(prompt, graph=graph, cfg=cfg, slots=slots, clip_index=1, from_storyboard=True)


def test_packed_actors_keep_individual_looks_and_timed_ownership(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice.current_content_language",
                        lambda: "en")
    graph, cfg, slots = cast()
    text = deliver(graph, cfg, slots)
    for cue in ("platinum hair", "red jacket", "dark braids", "canary-yellow sweater"):
        assert text.count(cue) == 1
    assert "pink robe" not in text and "blue suit" not in text
    opening = text.split("Opening prop holders")[1].split("2s")[0]
    assert "Elise" in opening.split("brass key")[0] and "panel 1" in opening.split("brass key")[0]
    assert "panel 2" in opening.split("brass key")[1] and "right hand" in opening
    transfer = text.split("2s")[1].split("Closing prop holders")[0]
    assert "brass key" in transfer and "Elise" in transfer and "panel 1" in transfer
    assert "right hand" not in transfer
    assert deliver(graph, cfg, slots) == text


@pytest.mark.parametrize("part,expected,visible", [("right forearm", "canary-yellow sweater", ["top"]),
                                            ("左脚", "pink boots", ["footwear"]), ("right hand", "", [])])
def test_partial_actor_never_inherits_full_identity(part, expected, visible):
    graph, cfg, slots = cast()
    analysis = graph["metadata"]["script_analysis"]
    analysis["source_requirements"] = {"facts": [{"property": "identity", "subject": "Maya",
        "value": "dark braids", "clause": "Maya has dark braids and a purple dress."}]}
    cfg.update(on_screen=["a", "e"], cast_names=["Ada", "Elise"], occupancy={"partial": ["m"]},
               cast_states={"m": {"visible_parts": part, "visible_slots": visible}}, offscreen=["m"])
    text = deliver(graph, cfg, slots)
    assert part in text
    for cue in ("canary-yellow sweater", "pink boots", "navy jeans", "purple dress", "dark braids"):
        assert (cue in text) == (cue == expected)
    cfg["cast_states"]["m"].update(visible_parts="right forearm", visible_slots=["outerwear"], wardrobe_override="cobalt jacket")
    changed = deliver(graph, cfg, slots)
    assert "cobalt jacket" in changed
    assert all(x not in changed for x in ("purple dress", "canary-yellow", "pink boots", "dark braids"))


def test_partial_cast_wins_over_stale_cast_names_and_does_not_expose_underlayers():
    graph, cfg, slots = cast()
    actor = graph["metadata"]["script_analysis"]["characters"][-1]
    actor["clothing_parts"]["outerwear"] = "cobalt jacket with silver cuffs"
    actor["clothing_parts"]["top"] = "striped shirt"
    cfg.update(occupancy={"partial": ["m"]}, offscreen=["m"],
               cast_states={"m": {"visible_parts": "right forearm", "excluded_parts": "torso", "visible_slots": ["outerwear"]}})
    text = deliver(graph, cfg, slots)
    assert "cobalt jacket with silver cuffs" in text
    assert all(cue not in text for cue in ("striped shirt", "yellow sweater", "dark braids", "navy jeans"))
    actor["clothing_parts"]["outerwear"] = "黄色针织开衫，袖口为黄色罗纹"
    actor["clothing_parts"]["top"] = "白色衬衫"
    text = deliver(graph, cfg, slots)
    assert "黄色罗纹" in text and "白色衬衫" not in text


def test_binding_does_not_invent_a_person_or_reassign_a_hidden_prop():
    graph, cfg, slots = cast()
    cfg.update(on_screen=["a", "e"], cast_names=["Ada", "Elise"], offscreen=["m"],
               cast_actions={"a": "watches Madam turn", "e": "stays still"},
               state_beats=[{"time": "2s", "prop_owners": {"p2": "m"}, "prop_hands": {"p2": "left"}}],
               end_state={})
    text = deliver(graph, cfg, slots[:1])
    assert "Ada watches Madam turn" in text
    assert "Elise" in text and "red jacket" in text
    assert "Maya" not in text and "brass key" not in text and "panel" not in text


def test_legacy_scene_keeps_furniture_and_distinct_places():
    analysis = {"characters": [{"id": "a", "name": "Alice", "aliases": ["阿丽"]}],
                "scenes": [{"id": "one", "name": "Family room",
                            "description": "A witness stand, three standing lamps, 阿丽走向窗户。Family room."},
                           {"id": "two", "name": "Hall", "description": "A large gallery."}]}
    room = scene_records(analysis)["one"]["description"]
    assert "阿丽" not in room and "gallery" not in room
    assert all(cue in room for cue in ("A witness stand", "standing lamps", "Family room"))


@pytest.mark.parametrize("region,feature", [
    ("palm", "freckled skin"), ("wing tip", "iridescent feather edges"), ("rotor", "anodized copper"),
])
@pytest.mark.parametrize("packed", [True, False])
def test_visible_identity_bare_region_is_independent_of_reference_budget(region, feature, packed):
    graph, cfg, slots = cast()
    actor = graph["metadata"]["script_analysis"]["characters"][-1]
    actor["identity_attrs"] = {"surface": feature, "hair": "HIDDEN", "wardrobe": "INVALID"}
    cfg.update(on_screen=["a", "e"], offscreen=["m"], occupancy={"partial": ["m"]},
               cast_states={"m": {"visible_parts": region, "excluded_parts": "torso", "visible_slots": [],
                                  "visible_identity_attributes": ["surface", "wardrobe", "missing", "surface"],
                                  "wardrobe_override": "INVISIBLE"}})
    text = deliver(graph, cfg, slots if packed else slots[:1])
    assert region in text and text.count(feature) == 1
    assert all(x not in text for x in ("INVALID", "HIDDEN", "INVISIBLE", "dark braids", "navy jeans"))
    assert ("panel 2" in text) == packed
    del actor["identity_attrs"]
    old = deliver(graph, cfg, slots)
    assert region in old and feature not in old and "dark braids" not in old


def test_explicit_crop_keeps_face_and_filters_lower_layers():
    graph, cfg, slots = cast()
    actor = graph["metadata"]["script_analysis"]["characters"][-1]
    actor["identity_attrs"] = {"face": "asymmetric eyebrows", "legs": "scar on ankle"}
    cfg["cast_states"] = {"m": {"visible_parts": "face and shoulders", "excluded_parts": "lower body",
                                "visible_slots": ["top"], "visible_identity_attributes": ["face"]}}
    text = deliver(graph, cfg, slots)
    assert "asymmetric eyebrows" in text and "yellow sweater" in text
    assert not any(term in text for term in ("scar on ankle", "navy jeans", "pink boots", "partially visible"))
