# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Adversarial checks of room, shot and provider inputs, without rendering."""

from copy import deepcopy

import pytest

from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import fixed_description
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import shot_overrides, shot_wardrobe
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import ensure_clip_start_end_states
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks, apply_wan_call_locks

from .test_independent_storyboard import gallery, shots
from .test_shot_prop_delivery import deliver


def exchange():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["scenes"] = [{"id": "gallery", "name": "Gallery", "description": "Marble pillars and two windows."},
                   {"id": "archive", "name": "Archive",
                    "description": "Long white table, green lamp and silver watch, doorway on the right."}]
    a["movable_props"] = [{"id": "watch", "name": "silver watch", "quantity": 1, "aliases": ["腕表"]}]
    a["clips"][0]["state_beats"] = []
    a["clips"][1].update(
        action="Maya passes the silver watch through the doorway to Ada at the table.",
        on_screen=["ada"], offscreen=["maya"], occupancy={"partial": ["maya"]},
        cast_states={"maya": {"position": "Outside the doorway", "visible_parts": "right forearm",
                              "excluded_parts": "head, torso", "wardrobe_override": "blue work jacket"},
                     "ada": {"position": "seated at the table end"}},
        start_state={"seats": {"ada": {"place": "chair"}}, "prop_owners": {"watch": "maya"}},
        state_beats=[
            {"time": "0s", "action": "Ada stays seated.", "prop_owners": {"watch": "maya"}},
            {"time": "2s", "action": "A forearm reaches through the doorway.", "prop_owners": {"watch": "maya"}},
            {"time": "4s", "action": "Ada accepts it, places it on the table and withdraws her hand.",
             "prop_owners": {"watch": "ada"}, "prop_hands": {"watch": "right"},
             "prop_states": {"watch": "placed on the table"}},
            {"time": "6s", "action": "Hold.", "prop_owners": {"watch": "scene"}}],
        end_state={"prop_owners": {"watch": "scene"}, "prop_locations": {"watch": "on the table"}},
    )
    return graph


def room_prompt(graph, sid):
    return apply_image_call_locks("Room", cfg={"pipeline": "scene", "setting_id": sid}, graph=graph)


def test_seated_handoff_room_and_final_prompt_share_one_contact_point():
    graph = exchange()
    reconcile_storyboard_inputs(graph)
    reference = room_prompt(graph, "archive")
    assert "green lamp" in reference and "silver watch" not in reference
    assert "table" in reference and "within arm" in reference and "doorway" in reference
    assert "Ada" not in reference and "Maya" not in reference
    assert "within arm" not in room_prompt(graph, "gallery")
    before = deliver(graph, 2)
    assert "within arm" in before and "seated" in before and "doorway" in before
    assert "Maya" in before and "Ada" in before and "blue work jacket" in before
    assert "contact" in before and "foreground" in before
    assert "within arm" not in deliver(graph, 1)
    shots(graph)[1]["config"]["last_wan_prompt"] = "BAD_PEER"
    reconcile_storyboard_inputs(graph)
    assert before == deliver(graph, 2)
    assert not any(e["source"].startswith("n_clip") and e["target"].startswith("n_clip") for e in graph["edges"])


@pytest.mark.parametrize("state", ["placed on the table", "被伊莉丝放到白色展台台面上", "已放入保险柜内"])
def test_completed_placement_with_pronoun_clears_grip_before_the_final_beat(state):
    graph = exchange()
    a = graph["metadata"]["script_analysis"]
    row = a["clips"][1]
    row["state_beats"][2]["prop_states"]["watch"] = state
    original = deepcopy(row)
    result = ensure_clip_start_end_states([row], movable_props=a["movable_props"])[0]
    beat = result["state_beats"][2]
    assert beat["prop_owners"] == {"watch": "scene"}
    assert not beat.get("prop_hands")
    assert result["state_beats"][1]["prop_owners"]["watch"] == "maya"
    assert row == original


@pytest.mark.parametrize("state", ["not placed on the table yet", "still held above table", "准备放到台面", "未放入保险柜"])
def test_an_intended_placement_does_not_erase_a_live_grip(state):
    a = exchange()["metadata"]["script_analysis"]
    beat = a["clips"][1]["state_beats"][2]
    beat.update(action="Ada waits", prop_states={"watch": state})
    result = ensure_clip_start_end_states(a["clips"], movable_props=a["movable_props"])
    assert result[1]["state_beats"][2]["prop_hands"] == {"watch": "right"}


def test_normalize_actor_keys_and_render_anatomical_labels_once():
    graph = exchange()
    row = graph["metadata"]["script_analysis"]["clips"][1]
    row["start_state"]["prop_hands"] = {"maya": "右手"}
    row["state_beats"][1]["prop_hands"] = {"maya": "右手"}
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[2]["config"]
    assert cfg["start_state"]["prop_hands"] == {"watch": "right"}
    assert cfg["state_beats"][1]["prop_hands"] == {"watch": "right"}
    text = deliver(graph, 2)
    assert "手手" not in text and "maya: 右手" not in text and "right hand hand" not in text


@pytest.mark.parametrize("hands,expected", [
    ({"maya": "both"}, {}),
    ({"maya": "both", "watch": "left"}, {"watch": "left"}),
    ({"watch": "left hand", "letter": "右手"}, {"watch": "left", "letter": "right"}),
])
def test_never_guess_or_duplicate_grips_when_one_actor_holds_multiple_objects(hands, expected):
    shot = {"start_state": {"prop_owners": {"watch": "maya", "letter": "maya"}, "prop_hands": hands},
            "state_beats": [{"time": "1s", "action": "Wait", "prop_hands": hands}]}
    cfg = ensure_clip_start_end_states([shot])[0]
    assert cfg["start_state"].get("prop_hands", {}) == expected
    assert cfg["state_beats"][0]["prop_hands"] == expected


@pytest.mark.parametrize("subject,statement", [
    ("十位证人", "Nobody changes their standing position, clothing, hairstyle or identity across the two shots."),
    ("Maya", "Neither character changes clothes."),
    ("Maya", "Wardrobe and appearance remain identical throughout."),
    ("Maya", "服装和外貌保持不变。"),
    ("unknown", "purple coat"),
])
def test_continuity_is_not_a_new_costume(subject, statement):
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["source_requirements"] = {"facts": [
        dict(subject="Maya", property="wardrobe", value="blue coat", clause="Maya in a blue coat."),
        dict(subject=subject, property="wardrobe", value=statement, clause=statement, first_shot=1, last_shot=1),
    ]}
    cfg = {"clip_index": 1, "on_screen": ["maya"]}
    assert not shot_overrides(a, cfg)
    assert shot_wardrobe("Maya", cfg, graph) == "blue coat"


@pytest.mark.parametrize("source,keep", [
    ("桌上绿色台灯与黑色文件盒，东墙木门", "绿色台灯"),
    ("黑色文件盒和绿色台灯，窗户", "绿色台灯"),
    ("a green lamp and a black box on the desk", "green lamp"),
    ("black box and a brass clock", "brass clock"),
    ("keyboard, black box, lamp", "keyboard"),
    ("green lamp, copper key with a red cord", "green lamp"),
])
def test_remove_only_the_portable_object(source, keep):
    names = {"黑色文件盒", "black box", "key", "copper key"}
    result = fixed_description(source, names)
    assert keep in result
    assert not any(item in result for item in ("黑色文件盒", "black box", "copper key", "red cord"))
    assert fixed_description(result, names) == result


@pytest.mark.parametrize("action", [
    "Ada catches the watch Maya throws through the window.",
    "Maya passes it by sliding it across the table.",
    "Ada picks up the watch after Maya leaves.",
    "Maya does not hand it to Ada.",
    "接住从门口抛来的怀表。",
    "Ada waits. No transfer.",
])
def test_indirect_or_missing_contact_does_not_rearrange_the_room(action):
    graph = exchange()
    graph["metadata"]["script_analysis"]["clips"][1]["state_beats"][2]["action"] = action
    reconcile_storyboard_inputs(graph)
    assert "within arm" not in room_prompt(graph, "archive")
    assert "contact before release" not in deliver(graph, 2)


def test_approach_does_not_move_furniture_or_tie_the_receiver_to_the_opening_seat():
    graph = exchange()
    shot = graph["metadata"]["script_analysis"]["clips"][1]
    shot["state_beats"][1]["action"] = "Ada stands up and walks to the doorway."
    reconcile_storyboard_inputs(graph)
    assert "within arm" not in room_prompt(graph, "archive")
    assert "Keep the seated position" not in deliver(graph, 2)
    assert "contact before release" in deliver(graph, 2)


def test_reverse_direction_window_exchange_and_non_english_receipt():
    graph = exchange()
    a = graph["metadata"]["script_analysis"]
    shot = a["clips"][1]
    shot["start_state"]["prop_owners"] = {"watch": "ada"}
    shot["cast_states"]["maya"]["position"] = "Outside the window"
    shot.update(action="Échange au guichet.", state_beats=[
        {"time": "2s", "action": "Ada lui tend la montre.", "received_by": {"watch": "maya"},
         "prop_owners": {"watch": "maya"}, "prop_hands": {"maya": "right"}}],
        end_state={"prop_owners": {"watch": "maya"}})
    reconcile_storyboard_inputs(graph)
    text = deliver(graph, 2)
    assert "Ada → Maya" in text and "beside the window" in text
    assert "beside the window" in room_prompt(graph, "archive")
    assert "beside the doorway" not in text


def test_full_body_exchange_and_same_set_nonparticipant_do_not_inherit_doorway():
    graph = exchange()
    a = graph["metadata"]["script_analysis"]
    shot = a["clips"][1]
    shot.update(occupancy={}, on_screen=["ada", "maya"], offscreen=[],
                cast_states={"maya": {"position": "walks through the doorway to the table"}})
    reconcile_storyboard_inputs(graph)
    assert "contact before release" in deliver(graph, 2)
    assert "within arm" not in room_prompt(graph, "archive")
    assert "foreground insert" not in deliver(graph, 2)
    assert "contact before release" not in deliver(graph, 3)


def test_group_wardrobe_rule_never_overrides_actual_actor_clothing():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    cfg = dict(clip_index=1, on_screen=["maya"], cast_states={"maya": {"wardrobe_override": "No costume changes."}})
    assert not shot_overrides(a, cfg)
    cfg["cast_states"]["maya"]["wardrobe_override"] = "unchanged blue sweater with brass buttons"
    assert shot_overrides(a, cfg) == {"maya": "unchanged blue sweater with brass buttons"}


def test_explicit_image_and_video_edits_bypass_automatic_geometry():
    graph = exchange()
    reconcile_storyboard_inputs(graph)
    manual = "My chosen framing."
    cfg = {"pipeline": "scene", "setting_id": "archive", "user_edit_prompt": manual}
    assert apply_image_call_locks("fallback", cfg=cfg, graph=graph) == manual
    cfg = {**shots(graph)[2]["config"], "user_edit_prompt": manual}
    result = apply_wan_call_locks("fallback", cfg=cfg, graph=graph, clip_index=2)
    assert result.startswith(manual) and "Look here." in result
    assert "within arm" not in result and "contact before release" not in result


@pytest.mark.parametrize("state", [
    "placed into Ada's hand", "placed in his palm", "placed in a pocket", "placed on her wrist",
    "ready to be placed on the desk", "已放入对方手中", "放到她的掌中", "将要放入保险柜",
])
def test_personal_or_incomplete_placement_does_not_become_a_scene_prop(state):
    shot = {"state_beats": [{"time": "2s", "action": "Wait", "prop_states": {"p": state},
                             "prop_owners": {"p": "ada"}}]}
    assert ensure_clip_start_end_states([shot])[0]["state_beats"][0]["prop_owners"] == {"p": "ada"}


def test_structured_prop_list_and_conjunction_inside_name_preserve_the_furnishings():
    from jiuwenswarm.server.runtime.designer.pipeline.scene_scope import fixed_objects

    objects = ["lamp and black and gold box", "clock", {"name": "window"}]
    assert fixed_objects(objects, {"black and gold box"}) == ["lamp", "clock", {"name": "window"}]


def test_two_grips_remain_distinct_and_no_extra_suffix_is_added():
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import hand_label

    assert hand_label("双手", True) == "双手"
    assert hand_label("left hand", True) == "左手"
    assert hand_label("右手", False) == "right hand"
    assert hand_label("both hands", False) == "both hands"
    assert hand_label("mechanical clamp", True) == "mechanical clamp"


def test_structured_contact_survives_translation_missing_owner_and_second_compilation():
    graph = exchange()
    a = graph["metadata"]["script_analysis"]
    shot = a["clips"][1]
    shot["cast_states"]["maya"]["position"] = "Dehors."
    shot["state_beats"] = [{
        "time": "3s", "action": "Ada prend la montre.", "received_by": {"watch": "ada"},
        "contact_at": {"opening": "window", "surface": "counter", "stance": "standing"},
        "prop_hands": {"ada": "left"},
    }]
    shot["end_state"] = {}
    shot["start_state"].pop("seats")
    shot["cast_states"]["ada"]["position"] = "Au comptoir."
    reconcile_storyboard_inputs(graph)
    cfg = shots(graph)[2]["config"]
    assert cfg["end_state"]["prop_owners"] == {"watch": "ada"}
    assert cfg["end_state"]["prop_hands"] == {"watch": "left"}
    video = deliver(graph, 2)
    reference = room_prompt(graph, "archive")
    assert "counter directly beside the window" in video and "counter directly beside the window" in reference
    assert video.count("contact before release") == 1
    reconcile_storyboard_inputs(graph)
    assert video == deliver(graph, 2) and reference == room_prompt(graph, "archive")


@pytest.mark.parametrize("field", ["received_by", "contact_at"])
def test_partial_storyboard_revision_cannot_silently_erase_contact(field):
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import reviewed_patch

    shot = exchange()["metadata"]["script_analysis"]["clips"][1]
    beat = shot["state_beats"][2]
    beat.update(received_by={"watch": "ada"}, contact_at={"opening": "doorway"})
    fix = deepcopy(shot)
    fix["action"] += " Hold for a second."
    assert reviewed_patch(shot, fix).get("action") == fix["action"]
    del fix["state_beats"][2][field]
    assert not reviewed_patch(shot, fix)


@pytest.mark.parametrize("other", ["scene", "ada", "ghost", None, ["ada"]])
def test_missing_or_hidden_giver_never_creates_a_contact(other):
    from jiuwenswarm.server.runtime.designer.pipeline.handoff_staging import staging_lines

    a = exchange()["metadata"]["script_analysis"]
    row = a["clips"][1]
    row["start_state"]["prop_owners"] = {"watch": other}
    row["state_beats"] = [{"time": "3s", "action": "takes it", "received_by": {"watch": "ada"}}]
    assert not staging_lines(a, row)
    row["start_state"]["prop_owners"] = {"watch": "maya"}
    row["occupancy"] = {}
    assert not staging_lines(a, row)


def test_legacy_combined_transfer_retains_receipt_but_never_restarts_a_grip():
    graph = exchange()
    reconcile_storyboard_inputs(graph)
    beat = shots(graph)[2]["config"]["state_beats"][2]
    assert beat["received_by"] == {"watch": "ada"}
    assert beat["prop_owners"] == {"watch": "scene"} and not beat["prop_hands"]
    assert "Before placement in the 4s beat" in deliver(graph, 2)


@pytest.mark.parametrize("rest", [
    {"prop_states": {"watch": "placed on the table"}},
    {"prop_states": {"watch": "released"}, "prop_locations": {"watch": "oak plinth"}},
])
def test_sparse_timed_deposit_beats_stale_closing_holder_even_without_owner_delta(rest):
    held = {"prop_owners": {"watch": "maya"}, "prop_hands": {"watch": "right"}}
    row = {"start_state": held, "end_state": held, "state_beats": [
        {"time": "2s", "action": "Set it down", **rest}, {"time": "3s", "action": "Wait."}]}
    result = ensure_clip_start_end_states([row])[0]
    for snapshot in (result["state_beats"][0], result["end_state"]):
        assert snapshot["prop_owners"] == {"watch": "scene"} and not snapshot.get("prop_hands")
    assert ensure_clip_start_end_states([result])[0] == result
