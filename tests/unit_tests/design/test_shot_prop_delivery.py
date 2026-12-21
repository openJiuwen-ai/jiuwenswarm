# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regressions for shot-local inputs and the final video submission text."""

from copy import deepcopy

import pytest

from jiuwenswarm.server.runtime.designer.handlers.clip import approved_source_shot_prompt
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import initialize_source_record
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import ensure_clip_start_end_states
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks

from .test_independent_storyboard import gallery, shots


def deliver(graph, number):
    cfg = shots(graph)[number]["config"]
    draft = approved_source_shot_prompt(graph, cfg, [])
    return apply_wan_call_locks(draft, graph=graph, cfg=cfg, slots=[], clip_index=number, from_storyboard=True)


@pytest.mark.parametrize("location,state,grip", [
    ("保险柜内", "锁入保险柜", {}),
    ("白色展台台面", "完整，平放于展台", {}),
    ("栏杆上，钥匙旁", "放在栏杆上", {"book": "left"}),
    ("on the rail", "resting", {"book": "both"}),
    ("inside the safe", "locked inside", {}),
])
def test_release_beats_stale_closing_grip_without_losing_second_prop(location, state, grip):
    row = {"start_state": {"prop_owners": {"book": "ada", "pen": "maya"},
                           "prop_hands": {"book": "left", "pen": "right"}},
           "state_beats": [{"time": "0s", "prop_owners": {"book": "ada"}, "prop_hands": {"book": "left"}},
                           {"time": "5s", "action": "Done", "prop_owners": {"book": "ada"}, "prop_hands": grip}],
           "end_state": {"prop_owners": {"book": "ada"}, "prop_hands": grip,
                         "prop_states": {"book": state}, "prop_locations": {"book": location}}}
    original = deepcopy(row)
    first, second = ensure_clip_start_end_states([row, {}])
    assert first["end_state"]["prop_hands"] == {"pen": "right"}
    assert first["end_state"]["prop_owners"]["book"] != "ada"
    assert "book" not in first["state_beats"][-1]["prop_hands"]
    assert first["start_state"]["prop_hands"]["book"] == "left"
    assert second["start_state"]["prop_hands"] == {"pen": "right"}
    assert original == row
    assert ensure_clip_start_end_states([first])[0]["end_state"] == first["end_state"]


@pytest.mark.parametrize("location", ["Ada左手", "Nora胸前", "in Maya's right hand", "held above the table"])
def test_empty_delta_is_not_an_unconditional_release(location):
    row = {"start_state": {"prop_owners": {"watch": "maya"}, "prop_hands": {"watch": "right"}},
           "state_beats": [{"action": "Turn around", "prop_hands": {}}],
           "end_state": {"prop_locations": {"watch": location}}}
    assert ensure_clip_start_end_states([row])[0]["end_state"]["prop_hands"] == {"watch": "right"}


def test_room_cut_filters_default_wardrobe_and_blocking_but_keeps_partial_override():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["clips"][0]["setting_id"] = a["clips"][2]["setting_id"] = "reading"
    a["clips"][1]["on_screen"] = ["ada"]
    a["clips"][1]["occupancy"] = {"partial": ["maya"]}
    a["characters"].append({"id": "leon", "name": "Leon"})
    a["clips"][2]["on_screen"].append("leon")
    clauses = [
        ("blocking", "Leon", "Leon occupies the green armchair.", 1, 3),
        ("blocking", "Ada", "Ada occupies the reading chair.", 1, 3),
        ("wardrobe", "Leon", "Leon wears a tweed suit.", 1, 3),
        ("wardrobe", "Ada", "Ada wears a burgundy cardigan.", 1, 3),
        ("wardrobe", "Maya", "Maya wears a cobalt-blue jacket.", 2, 2),
    ]
    initialize_source_record(" ".join(c[2] for c in clauses), a, [
        dict(property=k, subject=name, clause=s, value=s.split(" wears ")[-1], first_shot=x, last_shot=y)
        for k, name, s, x, y in clauses])
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[2]["config"]
    text = deliver(graph, 2)
    assert all(token not in text for token in ("Leon", "armchair", "reading chair", "tweed", "Ada now wears"))
    assert "cobalt-blue" in text and "burgundy cardigan" in text
    assert set(cfg["wardrobe_overrides"]) == {"maya"}
    assert "green armchair" in deliver(graph, 3)
    assert "cobalt-blue" not in deliver(graph, 3)


def test_stable_ids_keep_descriptions_and_literal_count_without_other_room_inventory():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["movable_props"] = [
        {"id": "box", "name": "黑色文件盒", "aliases": ["black document box"], "quantity": 1,
         "description": "black metal document box with brass latch"},
        {"id": "ledger", "name": "红色账本", "aliases": ["red leather ledger"], "quantity": 1},
        {"id": "spare", "name": "unrelated umbrella", "quantity": 3}]
    clause = "There is exactly one red leather ledger with a gold clasp."
    initialize_source_record(clause, a, [dict(property="topology", subject="red leather ledger", clause=clause,
                                              value=clause[9:-1], first_shot=1, last_shot=3)])
    a["clips"][0]["start_state"] = {"prop_owners": {"box": "scene", "ledger": "maya"}}
    a["clips"][1].update(state_beats=[], on_screen=["ada"], action="Ada waits.")
    reconcile_storyboard_inputs(graph)
    from jiuwenswarm.server.runtime.designer.pipeline.production_specs import leaf_lock_packet

    first_packet = leaf_lock_packet(role="clip", analysis=a, clip_index=1)["production_specs_excerpt"]
    second_packet = leaf_lock_packet(role="clip", analysis=a, clip_index=2)["production_specs_excerpt"]
    assert "brass latch" in first_packet and "gold clasp" in first_packet
    assert "brass latch" not in second_packet and "gold clasp" not in second_packet
    second = deliver(graph, 2)
    assert "gold clasp" not in second and "brass latch" not in second
    first = deliver(graph, 1)
    assert "black metal document box with brass latch" in first
    assert first.count("exactly one red leather ledger with a gold clasp") == 1
    assert "unrelated umbrella" not in first


def test_timed_deposits_are_per_object_preserving_opening_and_unrelated_grip():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["movable_props"] = [{"id": "key", "name": "黄铜钥匙", "quantity": 1},
                          {"id": "letter", "name": "白色信封", "quantity": 1}]
    snapshot = {"prop_owners": {"key": "maya", "letter": "ada"}, "prop_hands": {"key": "right", "letter": "left"}}
    row = a["clips"][0]
    row["state_beats"] = [
        {**snapshot, "time": "0s", "action": "Both raised."},
        {**snapshot, "time": "2s", "action": "Maya准备将黄铜钥匙放到栏杆上。"},
        {**snapshot, "time": "3s", "action": "Maya将黄铜钥匙放到栏杆上，Ada继续举着白色信封。"},
        {**snapshot, "time": "6s", "action": "Ada把白色信封放在栏杆上。"},
    ]
    row["end_state"] = {**snapshot, "prop_locations": {"key": "栏杆上", "letter": "栏杆上，钥匙旁"}}
    reconcile_storyboard_inputs(graph)
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[1]["config"]
    assert [b["prop_hands"] for b in cfg["state_beats"]] == [
        snapshot["prop_hands"], snapshot["prop_hands"], {"letter": "left"}, {}]
    assert cfg["start_state"]["prop_hands"] == snapshot["prop_hands"]
    assert not cfg["end_state"].get("prop_hands")
    sent = deliver(graph, 1)
    assert "Maya right" not in sent.split("3s Maya")[1]
    assert "Ada left" in sent.split("3s Maya")[1].split("6s Ada")[0]
    assert "Ada left" not in sent.split("6s Ada")[1]


def test_single_time_zero_beat_does_not_take_closing_grip_and_can_be_picked_up_again():
    start = {"time": "0s", "prop_owners": {"key": "ada"}, "prop_hands": {"key": "right"}}
    rows = ensure_clip_start_end_states([
        {"setting_id": "room", "state_beats": [start], "end_state": {"prop_locations": {"key": "on the desk"}}},
        {"setting_id": "garden"},
        {"setting_id": "room", "state_beats": [{"time": "1s", "prop_owners": {"key": "maya"},
                                                 "prop_hands": {"key": "left"}}]},
    ])
    assert rows[0]["state_beats"][0] == start
    assert not rows[0]["end_state"].get("prop_hands")
    assert not rows[1]["start_state"].get("prop_owners")
    assert rows[2]["start_state"]["prop_owners"]["key"] == "scene"
    assert rows[2]["end_state"]["prop_hands"] == {"key": "left"}


def test_scene_specific_exceptions_do_not_override_defaults_in_another_room():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    facts = [
        dict(property="blocking", subject="Ada", value="Ada beside the piano", setting_id="gallery"),
        dict(property="wardrobe", subject="Ada", value="burgundy top", garment_slot="top"),
        dict(property="wardrobe", subject="Ada", value="orange tunic", garment_slot="top",
             first_shot=1, last_shot=3, setting_id="gallery"),
    ]
    initialize_source_record(". ".join(f["value"] for f in facts), a, [dict(f, clause=f["value"]) for f in facts])
    reconcile_storyboard_inputs(graph)
    archive = deliver(graph, 2)
    assert "orange tunic" not in archive and "piano" not in archive
    assert "burgundy top" in archive
    for number in (1, 3):
        text = deliver(graph, number)
        assert "orange tunic" in text and "piano" in text
        assert "burgundy top" not in text


def test_hidden_inventory_and_explicit_user_text_are_preserved():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["movable_props"] = [{"id": "key", "name": "brass key", "quantity": 1},
                          {"id": "keyboard", "name": "keyboard", "quantity": 2}]
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[1]["config"]
    text = deliver(graph, 1)
    assert "quantity=1" in text and "keyboard" not in text
    assert apply_wan_call_locks(text, graph=graph, cfg=cfg, clip_index=1, slots=[]).count("quantity=1") == 1
    cfg.update(prompt_origin="user", user_edit_prompt="Keep my own text.")
    edited = apply_wan_call_locks("Draft", graph=graph, cfg=cfg, clip_index=1)
    assert edited.startswith("Keep my own text.") and "Look here." in edited
    assert "brass key" not in edited and "quantity=" not in edited


def test_stored_object_uses_container_id_and_an_unrelated_edit_does_not_stale_shot():
    from jiuwenswarm.server.runtime.designer.pipeline.shot_revision import fingerprint

    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["movable_props"] = [{"id": "box", "name": "black box"}, {"id": "key", "name": "brass key"},
                          {"id": "umbrella", "name": "green umbrella"}]
    a["clips"][0]["state_beats"].append({"time": "4s", "action": "Lock it away.",
                                         "prop_owners": {"key": "box"}, "prop_hands": {"key": "right"}})
    a["clips"][0]["end_state"] = {"prop_owners": {"box": "scene", "key": "box"},
                                  "prop_locations": {"key": "inside the box"}}
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[1]["config"]
    assert cfg["end_state"]["prop_owners"]["key"] == "box"
    assert "key" not in cfg["state_beats"][-1]["prop_hands"]
    before = fingerprint(graph, "n_clip_1")
    a["movable_props"][2]["name"] = "red umbrella"
    assert before == fingerprint(graph, "n_clip_1")
    a["movable_props"][1]["name"] = "copper key"
    assert before != fingerprint(graph, "n_clip_1")


@pytest.mark.parametrize("place", ["in front of Ada", "in the archive", "in motion", "on Maya's palm"])
def test_nearby_location_does_not_mean_released(place):
    row = {"start_state": {"prop_owners": {"key": "maya"}, "prop_hands": {"key": "right"}},
           "end_state": {"prop_locations": {"key": place}}}
    assert ensure_clip_start_end_states([row])[0]["end_state"]["prop_hands"]["key"] == "right"
