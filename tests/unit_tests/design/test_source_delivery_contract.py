# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regressions from the crowded hall and two-shot archive traces, without providers."""
from types import SimpleNamespace

import pytest
from PIL import Image

from jiuwenswarm.server.runtime.designer import orchestration, media_generation
from jiuwenswarm.server.runtime.designer.pipeline import source_requirements as source
from jiuwenswarm.server.runtime.designer.pipeline.clip_policy import compute_setting_ensembles, resolve_shot_cast_roles
from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import prepare_clip_references
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ClipReferenceError, ReferenceSlot
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks, prepare_reviewed_video_call


def test_verified_facts_survive_retry_and_restore_original_text(monkeypatch):
    import asyncio

    first = "Room tone only."
    second = "From the first frame all are visible."
    third = "Maya wears yellow."
    rows = [
        dict(clause=first, value="room tone only", subject="film", property="audio"),
        dict(clause=second, value="visible from the first frame", subject="cast", property="visibility"),
    ]
    invalid = dict(clause=third, value="brown", subject="Maya", property="wardrobe")
    replies = iter([rows + [invalid], [dict(invalid, value="yellow")]])

    async def review(**kwargs):
        return {"source_requirements": next(replies)}

    monkeypatch.setattr(orchestration, "_model_json_object", review)
    analysis = {}
    asyncio.run(source.reconcile_source_analysis(" ".join([first, second, third]), analysis))
    assert [f["value"] for f in analysis["source_requirements"]["facts"]] == ["Room tone only", second, "yellow"]


def archive():
    blue = "A cobalt-blue sleeve on Maya's forearm is visible handing Ada a key."
    detail = "Maya's one-shot sleeve overrides her yellow sweater for this shot only."
    outside = "Maya is outside the doorway."
    members = "Use Ada's card and the blue archive scene plate in shot two."
    def fact(clause, value, prop):
        return dict(clause=clause, value=value, property=prop, subject="Maya", first_shot=2, last_shot=2,
                    garment_slot="top")
    return {"characters": [{"name": name, "id": name.lower()} for name in ("Ada", "Maya", "Ivan")],
            "source_requirements": source.source_record(" ".join([members, blue, detail, outside]), [
                fact(blue, "cobalt-blue sleeve on Maya's forearm", "wardrobe"),
                fact(detail, "one-shot sleeve overrides her yellow sweater for this shot only", "wardrobe"),
                fact(outside, "outside the doorway", "blocking"),
            ])}


def scene_graph(a, names):
    return {"metadata": {"script_analysis": a},
            "nodes": [{"id": name, "config": {"pipeline": "character", "character_ids": [name.lower()]}}
                      for name in names]}


def slots_for(names, tmp_path):
    return [ReferenceSlot(i, "scene" if name == "archive" else "character", name, tmp_path/name, name)
            for i, name in enumerate(names, 1)]


def allocate(cfg, graph, slots):
    return prepare_clip_references(cfg, graph, slots, {"first_frame": None, "reference_images": [str(s.path) for s in slots]})


def test_archive_separates_visibility_from_card_membership(monkeypatch, tmp_path):
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="MiniMax-H3", backend="minimax"))
    analysis = archive()
    assert source.source_cast_contract(analysis, 1) == (None, set())
    assert source.source_cast_contract(analysis, 2) == (["ada"], {"maya"})
    graph = scene_graph(analysis, ["Ada", "Maya"])
    slots = slots_for(["Ada", "Maya", "archive"], tmp_path)
    cfg = {"clip_index": 2, "on_screen": ["ada","maya"]}
    assert "cobalt-blue" in source.shot_wardrobe("Maya", cfg, graph)
    result = allocate(cfg, graph, slots)
    assert [(s.index, s.label) for s in result] == [(1, "Ada"), (2, "archive")]
    with pytest.raises(ClipReferenceError, match="Ada"):
        allocate(cfg, graph, slots[1:])


def test_review_repairs_a_stale_archive_graph_before_submitting(monkeypatch, tmp_path):
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="MiniMax-H3", backend="minimax"))
    analysis = archive()
    analysis["clips"] = [{"clip_index": 2, "on_screen": ["ada", "maya"], "character_ids": ["ada", "maya"],
                          "occupancy": {"must_not_appear": ["maya", "ivan"], "rule": "SCENE COMPOSE: offscreen stay out"}}]
    graph = scene_graph(analysis, ["Ada", "Maya"])
    clip = {"id": "n_clip_2", "config": {"pipeline": "clip", "clip_index": 2,
            "inputs": ["Ada", "Maya", "archive"], "character_ids": ["ada", "maya"],
            "character_node_ids": ["Ada", "Maya"], "on_screen": ["ada", "maya"]}}
    graph["nodes"].append(clip)
    graph["edges"] = [{"id": "e_" + nid + "_n_clip_2", "source": nid, "target": "n_clip_2"}
                      for nid in ["Ada", "Maya", "archive"]]
    for _ in range(2):
        orchestration._cast_focus_alignment_patch(graph)
        orchestration._identity_consistency_patch(graph)
        orchestration._ensure_all_character_specs_precede_clips(graph)
    cfg = clip["config"]
    for row in [cfg, analysis["clips"][0]]:
        assert row["on_screen"] == row["character_ids"] == row["occupancy"]["must_appear"] == ["ada"]
        assert row["occupancy"]["partial"] == row["offscreen"] == ["maya"]
        assert row["occupancy"]["must_not_appear"] == ["ivan"]
        assert "partially visible" in row["occupancy"]["rule"]
    assert cfg["character_node_ids"] == ["Ada"]
    assert cfg["identity_refs"]["character_node_ids"] == ["Ada"]
    assert set(cfg["inputs"]) == {edge["source"] for edge in graph["edges"]} == {"Ada", "archive"}
    assert [s.label for s in allocate(cfg, graph, slots_for(["Ada", "Maya", "archive"], tmp_path))] == ["Ada", "archive"]


@pytest.mark.parametrize("omitted", ["Maya","Ivan","Ada"])
def test_legacy_incomplete_visible_list_cannot_accept_a_missing_lead(omitted, monkeypatch, tmp_path):
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="wan3.0-video", backend="dashscope"))
    names = ["Ada", "Maya", "Ivan"]
    graph = scene_graph(archive(), names)
    cfg = {"on_screen": ["ada"], "character_ids": [n.lower() for n in names],
           "occupancy": {"must_appear": [n.lower() for n in names]}}
    with pytest.raises(ClipReferenceError, match=omitted):
        allocate(cfg, graph, slots_for([n for n in names if n != omitted], tmp_path))


def test_supporting_ensemble_keeps_both_featured_actors():
    shot = {"setting_id": "hall", "on_screen": ["maya","ada","ivan"], "ensemble_cast_ids": ["ada"],
            "featured_cast_ids": ["maya","ivan"]}
    ensemble = compute_setting_ensembles([shot])["hall"]
    assert resolve_shot_cast_roles(shot, setting_ensemble=ensemble, prop_ids=set())["visible"] == shot["on_screen"]
    orchestration._set_visible_cast(shot, ["maya","ivan"])
    assert shot["on_screen"] == shot["character_ids"] == shot["occupancy"]["must_appear"]
    shot.update(visible_cast_ids=["maya", "ivan"], compose_cast_ids=["maya"], on_camera_cast_ids=["ivan"])
    orchestration._set_visible_cast(shot, [])
    assert all(shot[key] == [] for key in ("featured_cast_ids", "visible_cast_ids", "compose_cast_ids", "on_camera_cast_ids"))
    assert resolve_shot_cast_roles(shot, setting_ensemble=ensemble, prop_ids=set())["visible"] == []


@pytest.mark.asyncio
async def test_review_checks_shade_and_material_before_delivery(monkeypatch):
    clause = "Maya wears a canary-yellow sweater."
    wooden = "Exactly 9 distinct adult wooden clockmakers stand together."
    facts = [dict(property="wardrobe", subject="Maya", value="canary-yellow sweater", clause=clause),
             dict(property="blocking", subject="film", value="9 distinct adult wooden clockmakers", clause=wooden)]
    analysis = archive()
    analysis["source_requirements"] = source.source_record(clause + " " + wooden, facts)
    graph = scene_graph(analysis, ["Maya"])
    cfg = {"on_screen": ["maya"], "cast_names": ["Maya"], "character_ids": ["maya"]}
    assert "physical material is wooden" in apply_image_call_locks("Character portrait", cfg=cfg, graph=graph)
    async def compare(**kw):
        assert "canary-yellow" in kw["prompt"] and "hue" in kw["system"]
        return {"remove": ["淡金黄毛衣。"]}
    monkeypatch.setattr(orchestration, "_model_json_object", compare)
    prompt = await prepare_reviewed_video_call("淡金黄毛衣。 Still camera.", cfg=cfg, graph=graph, clip_index=1, slots=[])
    assert "淡金黄" not in prompt and "canary-yellow sweater" in prompt


@pytest.mark.asyncio
async def test_graph_design_preserves_cast_on_sparse_row_and_refreshes_bible(monkeypatch):
    characters = [{"id": "c" + str(i), "name": name, "description": name + " the clockmaker"}
                  for i, name in enumerate(("Ada", "Ivan", "Maya", "Leon"))]
    ids = [ch["id"] for ch in characters]
    scenes = [{"id": "set_1", "name": "Clock hall", "description": "Clock hall interior."}]
    approved = {"clip_index": 1, "setting_id": "set_1", "on_screen": ids, "ensemble_cast_ids": ids[1:],
                "featured_cast_ids": ids[:1], "occupancy": {"must_appear": ids}, "timeline": "0-4s"}
    graph = {"description": "One shot. Four clockmakers raise a lantern.", "nodes": [],
             "metadata": {"production_specs": "obsolete four-shot plan",
                          "script_analysis": {"source": "llm", "characters": characters, "scenes": scenes,
                                              "clips": [approved], "production_specs": "obsolete four-shot plan"}}}

    async def sparse_plan(**kwargs):
        return {"characters": characters, "scenes": scenes,
                "clips": [{"clip_index": 1, "timeline": "0-4s", "action": "Raise the lantern."}]}

    monkeypatch.setattr(orchestration, "_model_json_object", sparse_plan)
    await orchestration.Director().design_execution_graph(graph)
    meta = graph["metadata"]
    node = next(n for n in graph["nodes"] if orchestration._role_key(n) == "clip")
    assert node["config"]["on_screen"] == ids
    assert meta["script_analysis"]["clips"][0]["on_screen"] == ids
    assert meta["production_specs"] == meta["script_analysis"]["production_specs"]
    assert all(name["name"] in meta["production_specs"] for name in characters)
    assert "| 1 |" in meta["production_specs"] and "| 2 |" not in meta["production_specs"]


def test_material_in_the_first_hall_shot_belongs_to_its_cast_sheets():
    record = {"facts": [dict(property="blocking", value="exactly 9 distinct adult wooden clockmakers",
                             first_shot=1, last_shot=1),
                        dict(property="cast_material", subject="Maya", value="glass", first_shot=3, last_shot=3)]}
    assert source.sheet_materials(record, {"maya"}, 1) == ["wooden"]
    assert source.sheet_materials(record, {"ada"}, 2) == []


def test_static_background_drift_and_low_texture():
    import numpy as np
    from jiuwenswarm.server.runtime.designer.pipeline.render_observation import _background_motion
    image = Image.fromarray(np.random.default_rng(42).integers(0, 255, (216,384), dtype=np.uint8))
    assert _background_motion(image, image)["status"] == "stable_samples"
    shifted = image.transform(image.size, Image.Transform.AFFINE, (1, 0, 4, 0, 1, 0))
    assert _background_motion(image, shifted)["status"] == "possible_drift"
    assert _background_motion(Image.new("L", image.size), shifted)["status"] == "unverified"


def test_retime_real_107_frame_take_to_four_seconds(tmp_path):
    from jiuwenswarm.server.runtime.designer.ffmpeg_runner import run_ffmpeg
    from jiuwenswarm.server.runtime.designer.handlers.compose import _find_ffmpeg, _media_duration_seconds
    from jiuwenswarm.server.runtime.designer.pipeline.delivery_duration import fit_shot_duration
    exe = _find_ffmpeg()
    if not exe:
        pytest.skip("ffmpeg unavailable")
    original = tmp_path/"original.mp4"
    result = run_ffmpeg([exe,"-v","error","-f","lavfi","-i","testsrc2=size=96x64:rate=24",
                         "-f","lavfi","-i","sine=frequency=440","-t",str(107/24),"-c:v","libx264",
                         "-c:a","aac",str(original)],timeout=30)
    assert result.returncode == 0
    before = original.read_bytes()
    delivered, timing = fit_shot_duration(original, 4)
    assert original.read_bytes() == before and delivered != original
    assert timing["status"] == "retimed" and abs(_media_duration_seconds(exe, delivered)-4) < 0.045
    assert fit_shot_duration(delivered, 4)[0] == delivered
