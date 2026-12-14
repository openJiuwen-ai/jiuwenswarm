# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression cases for the four films, using no provider calls."""
from copy import deepcopy
from types import SimpleNamespace
import re
import subprocess

import pytest
from PIL import Image

from jiuwenswarm.server.runtime.design.run_coordinator import _refresh_blocked_nodes
from jiuwenswarm.server.runtime.designer import audio_locks, media_generation, orchestration
from jiuwenswarm.server.runtime.designer.handlers import compose
from jiuwenswarm.server.runtime.designer.handlers.clip import approved_source_shot_prompt
from jiuwenswarm.server.runtime.designer.pipeline import source_requirements
from jiuwenswarm.server.runtime.designer.pipeline.axis_locks import project_shot_axis
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import rejected_reference
from jiuwenswarm.server.runtime.designer.pipeline.render_observation import observe_composition
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import (
    ensure_clip_start_end_states, reviewed_patch,
)
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks, apply_wan_call_locks

from .test_independent_storyboard import gallery
from .test_source_delivery_contract import allocate, scene_graph, slots_for


@pytest.mark.parametrize("fragment", [
    {}, {"state_beats": []}, {"start_state": {}, "end_state": {}, "state_beats": [None]},
    {"state_beats": [{"time": "0s", "action": "Raise both again"}],
     "start_state": {"pose": "neutral"}, "end_state": {"pose": "neutral"}},
])
def test_reviewer_must_not_erase_the_raised_pose_or_transfer(fragment):
    row = {"action": "Lower the key.", "start_state": {"prop_owners": {"key": "maya"}},
           "state_beats": [{"time": "0s", "action": "Key already up", "prop_owners": {"key": "maya"}}]}
    old = deepcopy(row)
    assert not reviewed_patch(row, {"action": "Lower it slowly", **fragment})
    assert row == old


def test_complete_revision_and_incomplete_camera_change_are_separate():
    row = {"action": "Lower", "camera": "North", "blocking": {"positions": [{"world_side": "west"}]},
           "start_state": {"pose": "High"}}
    patch = {"action": "Hold", "camera": "South", "start_state": {"pose": "High"},
             "end_state": {"pose": "High"}, "state_beats": [{"time": "0s", "action": "Hold it up"}]}
    result = reviewed_patch(row, patch)
    assert result["action"] == "Hold" and "camera" not in result


def test_hand_reset_transfer_flashback_and_recompilation():
    rows = [
        {"start_state": {"prop_owners": {"key": "maya"}, "prop_hands": {"key": "right"}}},
        {"state_beats": [{"prop_owners": {"key": "ada"}, "prop_hands": {"key": "left"}}]},
        {"story_thread": "memory", "start_state": {"prop_owners": {"key": "tom"}}},
        {"state_beats": [{"prop_owners": {"key": "box"}}]},
        {},
    ]
    states = ensure_clip_start_end_states(rows)
    assert states[3]["start_state"]["prop_hands"] == {"key": "left"}
    assert "prop_hands" not in states[2]["start_state"]
    assert "prop_hands" not in states[4]["start_state"]
    states[1]["state_beats"][0]["prop_hands"]["key"] = "right"
    assert ensure_clip_start_end_states(states)[3]["start_state"]["prop_hands"]["key"] == "right"


def test_reversing_camera_changes_screen_projection_not_physical_seat():
    row = {"blocking": {"camera_facing": "north", "positions": [
        {"character_id": "ada", "zone": "right", "world_side": "west"},
        {"character_id": "leon", "world_side": "east"}]}}
    project_shot_axis(row)
    assert row["screen_axis"] == {"ada": "screen_left", "leon": "screen_right"}
    row["blocking"]["camera_facing"] = "south"
    project_shot_axis(row)
    assert row["screen_axis"] == {"ada": "screen_right", "leon": "screen_left"}
    assert row["blocking"]["positions"][0]["world_side"] == "west"


def test_missing_source_array_preserves_literal_shot_scope():
    source = ("SHOT 1 — Maya never changes into a grey suit.\n"
              "SHOT 2: Maya has changed into a cobalt-blue jacket with silver buttons. "
              "Maya's head and torso never enter the frame.\nSHOT 3: Maya returns.")
    a = {"characters": [{"id": "c1", "name": "Maya"}]}
    source_requirements.initialize_source_record(source, a, None)
    assert source_requirements.shot_overrides(a, {"clip_index": 1}) == {}
    assert "cobalt-blue" in source_requirements.shot_overrides(a, {"clip_index": 2})["c1"]
    assert source_requirements.shot_overrides(a, {"clip_index": 3}) == {}
    assert all(f["clause"] in source for f in a["source_requirements"]["facts"])


def test_poisoned_two_room_scene_agent_cannot_add_held_watch_or_import_chairs():
    archive = {"id": "archive", "name": "Archive",
               "description": "Blue racks, white desk, black safe. A silver pocket watch."}
    a = {"scenes": [{"id": "reading", "name": "Library", "description": "red chairs"}, archive],
         "movable_props": [{"id": "watch", "name": "pocket watch", "aliases": ["怀表"]}]}
    cfg = {"pipeline": "scene", "role": "image", "setting_id": "archive",
           "scene_specs": {"objects": ["wall clock", "怀表"]}}
    graph = {"metadata": {"script_analysis": a, "spatial_lock": {"layout": "red chairs in both rooms"}},
             "nodes": [{"id": "n_scene_2", "type": "image", "config": cfg}]}
    orchestration._spatial_geography_lock_patch(graph)
    cfg = graph["nodes"][0]["config"]
    assert "red chairs" not in str(cfg["spatial_lock"])
    text = apply_image_call_locks("Oak table, red chairs, 怀表 on table.", cfg=cfg, graph=graph)
    assert "Blue racks" in text and "black safe" in text and "wall clock" in text
    assert all(s not in text for s in ("red chairs", "怀表", "pocket watch", "Oak table"))


@pytest.mark.parametrize("model,backend", [("MiniMax-H3", "minimax"), ("wan3.0-video", "dashscope"),
                                          ("doubao-seedance-2-5-260628", "modelark")])
def test_packed_shot_exception_binds_exact_panel_even_without_facts(monkeypatch, tmp_path, model, backend):
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "3")
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model=model, backend=backend))
    monkeypatch.setattr(compose.handler_io, "canvas_output_dir", lambda _: tmp_path)
    names = ["Ada", "Leon", "Maya"]
    a = {"characters": [{"id": n.lower(), "name": n} for n in names]}
    graph = scene_graph(a, names)
    slots = slots_for(names + ["archive"], tmp_path)
    for i, slot in enumerate(slots):
        Image.new("RGB", (512 + i, 480), (90, 34, i)).save(slot.path, format="PNG")
    cfg = {"clip_index": 2, "on_screen": ["ada", "leon"], "occupancy": {"partial": ["maya"]},
           "cast_states": {"maya": {"wardrobe_override": "cobalt-blue jacket", "visible_parts": "right forearm",
                                    "excluded_parts": "head, face and torso"}}}
    refs = allocate(cfg, graph, slots)
    assert [p.wardrobe_override for p in refs[1].panels] == ["", "cobalt-blue jacket"]
    assert refs[2].role == "scene"
    error = ValueError("InputImageSensitiveContentDetected.PrivacyInformation: content[2]")
    assert "Leon, Maya" in rejected_reference(error, refs, None)
    prompt = apply_wan_call_locks("A hand extends.", cfg=cfg, graph=graph, clip_index=2, slots=refs)
    assert "cobalt-blue" in prompt
    assert all("wardrobe_override" not in c for c in a["characters"])


def test_metadata_survives_reconciliation_and_reordered_clip_submission():
    graph = gallery()
    a = graph["metadata"]["script_analysis"]
    a["audio"] = {"policy": "silent"}
    a["clips"][1]["state_beats"][-1]["prop_hands"] = {"key": "left"}
    a["clips"][1]["cast_states"] = {"maya": {"visible_parts": "right forearm", "excluded_parts": "head and torso"}}
    reconcile_storyboard_inputs(graph)
    for n in graph["nodes"]:
        if n["id"] == "n_clip_1":
            n["config"]["last_wan_prompt"] = "INJECTED_PEER"
    reconcile_storyboard_inputs(graph)
    cfgs = {n["id"]: n["config"] for n in graph["nodes"]}
    third = approved_source_shot_prompt(graph, cfgs["n_clip_3"], [])
    second = approved_source_shot_prompt(graph, cfgs["n_clip_2"], [])
    assert "left" in third and "INJECTED_PEER" not in second + third
    assert "right forearm" in second and "head and torso" in second
    assert not cfgs["n_clip_2"]["speech_line"] and "Look here" not in second
    assert not any(e["source"].startswith("n_clip") and e["target"].startswith("n_clip") for e in graph["edges"])


@pytest.mark.parametrize("prompt,speech,music", [
    ("No music, narration, subtitles or dialogue.", False, False),
    ("No background music, narration or subtitles. Ada says hello.", True, False),
    ("No dialogue or background music.", False, False),
    ("No dialogue. Add music.", False, True),
    ("No narration. Include dialogue and music.", True, True),
    ("Silent apart from room sound.", False, False),
])
def test_audio_negative_lists(prompt, speech, music):
    a = audio_locks.ensure_audio_locks_on_analysis({"audio": {"include_music": True}}, prompt)["audio"]
    assert (a["include_speech"], a["include_music"]) == (speech, music)


def test_stale_gate_message_after_partial_recovery():
    states = {"c1": {"status": "failed", "error": "privacy"}, "c2": {"status": "completed"},
              "film": {"status": "failed", "error": "upstream node failed: c1, c2"}}
    graph = {"edges": [{"source": cid, "target": "film"} for cid in ("c1", "c2")]}
    _refresh_blocked_nodes(graph, {"node_states": states}, set())
    assert "c2" not in states["film"]["error"] and "c1" in states["film"]["error"]
    assert states["c1"]["error"] == "privacy"
    states["c1"]["status"] = "completed"
    _refresh_blocked_nodes(graph, {"node_states": states}, set())
    assert states["film"] == {"status": "pending"}


def test_aac_cut_timestamps_and_forced_silence_preserve_original(tmp_path, monkeypatch):
    exe = compose._find_ffmpeg()
    original = tmp_path / "tone.mp4"
    subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", "color=size=96x64:rate=24:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=450:sample_rate=32000:duration=1",
                    "-c:v", "libx264", "-c:a", "aac", str(original)], check=True)
    dest = compose.concatenate_clip_videos([original] * 3, tmp_path / "joined.mp4")
    probe = observe_composition(dest, [original] * 3)
    assert probe["resolution"] == "96x64" and probe["has_audio_stream"]
    assert abs(probe["duration"] - 3) < 0.05
    report = subprocess.run([exe, "-i", str(dest), "-vn", "-af", "ashowinfo", "-f", "null", "-"],
                            capture_output=True, check=True).stderr.decode(errors="ignore")
    stamps = [(int(t), int(n)) for t, n in re.findall(r"pts:(\d+).*?nb_samples:(\d+)", report)]
    assert len(stamps) > 80
    assert all(t + n == nxt for (t, n), (nxt, _) in zip(stamps, stamps[1:]))
    silent = compose.silent_copy(dest)
    assert not compose._probe_has_audio(exe, silent)
    assert compose._probe_has_audio(exe, original) and compose._probe_has_audio(exe, dest)
    monkeypatch.setattr(compose, "_collect_role_audio_paths", lambda *_: [])
    monkeypatch.setattr(compose, "_render_cinematic_bgm", lambda *_: pytest.fail("Unrequested score"))
    ctx = SimpleNamespace(graph={"metadata": {"audio_intent": {"include_music": False}}})
    assert compose.mix_compose_soundtrack(silent, tmp_path / "scored.mp4", ctx=ctx) == silent


async def test_full_director_review_keeps_detailed_row_on_sparse_rewrite(monkeypatch):
    from unittest.mock import AsyncMock

    graph = gallery()
    graph["description"] = "No music, narration, subtitles or dialogue."
    graph["metadata"]["script_analysis"]["clips"][1]["start_state"] = {"pose": "Already raised"}
    review = AsyncMock(return_value={"ok": True, "shot_fixes": [
        {"clip_index": 2, "action": "They repeat the handoff.", "cast_actions": {}, "blocking": {"positions": []}}
    ]})
    monkeypatch.setattr(orchestration, "_model_json_object", review)
    await orchestration.Director().review_storyboard_once(graph, node_states={})
    review.assert_awaited_once()
    assert '"state_beats"' in review.call_args.kwargs["system"]
    row = graph["metadata"]["script_analysis"]["clips"][1]
    assert row["start_state"]["pose"] == "Already raised"
    assert row["state_beats"][-1]["prop_owners"] == {"key": "ada"}
    assert "repeat the handoff" not in graph["metadata"]["approved_storyboard"]


def test_partial_rewrite_cannot_erase_one_of_two_props_or_swap_camera_without_positions():
    old = {"action": "Wait", "start_state": {"prop_owners": {"key": "Ada", "note": "Maya"}},
           "blocking": {"positions": [{"character_id": "Ada", "world_side": "west"}]}}
    suggestion = {"action": "Stand still", "camera": "reverse", "blocking": {"positions": []},
                  "start_state": {"prop_owners": {"key": "Ada"}}, "end_state": {"pose": "waiting"},
                  "state_beats": [{"time": "0s", "action": "Both are still."}]}
    assert reviewed_patch(old, suggestion) == {}


def test_old_gallery_inventory_and_long_room_details():
    a = {"scenes": [{"id": "gallery", "name": "Gallery",
                     "description": "明亮的画廊。白色长桌，黑色挂钟，右侧敞开的门。全片唯一道具为一只银色怀表。"}]}
    cfg = {"pipeline": "scene", "setting_id": "gallery"}
    result = apply_image_call_locks("银色怀表在桌面左侧。", cfg=cfg, graph={"metadata": {"script_analysis": a}})
    assert "怀表" not in result
    assert all(detail in result for detail in ("挂钟", "长桌", "敞开的门"))


def test_no_peer_direction_in_delivered_prose_preserves_actual_quoted_dialogue():
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import _local_staging

    assert "第1镜" not in _local_staging("Ada保持第1镜结束姿态，姿态与第1镜结束帧一致。")
    assert _local_staging('Ada says "same pose as shot 1".') == 'Ada says "same pose as shot 1".'


def test_legacy_no_music_policy_overrides_a_stale_score():
    g = gallery()
    a = g["metadata"]["script_analysis"]
    a.update(audio={"policy": "speech_and_music", "include_music": True},
             source_requirements={"source": "No background music. Ada speaks."})
    reconcile_storyboard_inputs(g)
    assert g["metadata"]["audio_intent"]["policy"] == "speech"
    assert all(not n["config"].get("include_music") for n in g["nodes"] if n["id"].startswith("n_clip"))


def test_special_uri_characters_do_not_hide_the_generated_asset(tmp_path):
    from jiuwenswarm.server.runtime.designer.node_agent import _ref_media_family

    p = tmp_path / "set #5 %23"
    p.mkdir()
    file = p / "final.mp4"
    file.write_bytes(b"asset" * 150)
    assert _ref_media_family({"uri": file.as_uri()}) == "video"


def test_empty_opening_snapshot_uses_time_zero_owner_and_anatomical_hand():
    rows = ensure_clip_start_end_states([{"state_beats": [
        {"time": "0s", "action": "Hold high", "prop_owners": {"key": "maya"}, "prop_hands": {"key": "right"}},
        {"time": "2s", "action": "Lower", "prop_owners": {"key": "rail"}},
    ]}])
    assert rows[0]["start_state"]["prop_hands"] == {"key": "right"}
    assert rows[0]["start_state"]["prop_owners"] == {"key": "maya"}
    assert rows[0]["end_state"]["prop_owners"] == {"key": "rail"}
    assert "prop_hands" not in rows[0]["end_state"]


def test_owned_prop_in_another_room_does_not_summon_the_absent_owner():
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import compose_practice_prompt

    graph = gallery()
    cfg = {"on_screen": ["ada"], "character_ids": ["ada"], "clip_action": "Ada sits down.",
           "start_state": {"prop_owners": {"ledger": "maya"}, "prop_locations": {"ledger": "other room"}}}
    prompt = compose_practice_prompt(cfg=cfg, graph=graph, slots=[])
    assert "ledger" not in prompt and "Maya" not in prompt and "Ada" in prompt


def test_english_landmarks_survive_multiple_sentences():
    a = {"scenes": [{"id": "room", "name": "Hall", "description": "Oak floor. Tall windows. Black safe."},
                    {"id": "kitchen", "name": "Kitchen", "description": "Red cabinets."}]}
    cfg = {"pipeline": "scene", "setting_id": "room"}
    sent = apply_image_call_locks("Red cabinets.", cfg=cfg, graph={"metadata": {"script_analysis": a}})
    assert all(item in sent for item in ("Oak floor", "Tall windows", "Black safe"))
    assert "Red cabinets" not in sent
