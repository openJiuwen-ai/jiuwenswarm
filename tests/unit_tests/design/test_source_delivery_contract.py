# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regressions from the crowded hall and two-shot archive traces, without providers."""
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.designer import orchestration, media_generation
from jiuwenswarm.server.runtime.designer.pipeline import source_requirements as source
from jiuwenswarm.server.runtime.designer.pipeline.clip_policy import compute_setting_ensembles, resolve_shot_cast_roles
from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import prepare_clip_references
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ClipReferenceError, ReferenceSlot
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks, apply_wan_call_locks


def test_initial_analysis_keeps_cited_facts_and_original_text():
    first = "Room tone only."
    second = "From the first frame all are visible."
    third = "Maya wears yellow."
    rows = [
        dict(clause=first, value="room tone only", subject="film", property="audio"),
        dict(clause=second, value="visible from the first frame", subject="cast", property="visibility"),
    ]
    invalid = dict(clause=third, value="brown", subject="Maya", property="wardrobe")
    analysis = {}
    text = " ".join([first, second, third])
    source.initialize_source_record(text, analysis, [*rows, invalid, dict(invalid, property=[]), None,
                                                    dict(invalid, value="yellow")])
    record = analysis["source_requirements"]
    assert [f["value"] for f in record["facts"]] == ["Room tone only", second, "yellow"]
    assert record["messages"] == [text]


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
    # A legacy node may know only the fully visible actor. The brief still owns the sleeve.
    cfg.update(on_screen=["ada"], offscreen=["maya"])
    sent = apply_wan_call_locks("A hand enters the doorway.", cfg=cfg, graph=graph, clip_index=2, slots=result)
    assert "cobalt-blue sleeve" in sent and "yellow sweater" not in sent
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


def test_bound_shade_and_material_reach_the_same_character_at_delivery():
    clause = "Maya wears a canary-yellow sweater."
    wooden = "Exactly 9 distinct adult wooden clockmakers stand together."
    facts = [dict(property="wardrobe", subject="Maya", value="canary-yellow sweater", clause=clause),
             dict(property="blocking", subject="film", value="9 distinct adult wooden clockmakers", clause=wooden)]
    analysis = archive()
    analysis["source_requirements"] = source.source_record(clause + " " + wooden, facts)
    graph = scene_graph(analysis, ["Maya"])
    cfg = {"on_screen": ["maya"], "cast_names": ["Maya"], "character_ids": ["maya"]}
    assert "physical material is wooden" in apply_image_call_locks("Character portrait", cfg=cfg, graph=graph)
    prompt = apply_wan_call_locks("Maya: 淡金黄毛衣。 Still camera.", cfg=cfg, graph=graph, clip_index=1, slots=[])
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


def test_translated_cast_and_stale_graph_edge_use_source_ids(monkeypatch, tmp_path):
    text = "Shot two. Use only Ada's card and the archive plate. Only Maya's forearm enters. Maya wears a cobalt-blue sleeve."
    facts = [
        dict(property="reference_set", members=["Ada"], value="only Ada's card and the archive plate"),
        dict(property="partial_visibility", subject="Maya", value="Only Maya's forearm enters"),
        dict(property="wardrobe", subject="Maya", value="cobalt-blue sleeve"),
    ]
    for row in facts:
        row.update(first_shot=2, last_shot=2)
    analysis = {"characters": [{"id": "cast_1", "name": "艾达"}, {"id": "cast_2", "name": "玛雅"}]}

    for character, name in zip(analysis["characters"], ["Ada", "Maya"]):
        character["aliases"] = [name]
    source.initialize_source_record(text, analysis, facts)
    record = analysis["source_requirements"]
    assert record["facts"][0]["member_ids"] == ["cast_1"]
    assert record["facts"][1]["subject_id"] == "cast_2"
    assert source.source_cast_contract(analysis, 2) == (["cast_1"], {"cast_2"})
    graph = scene_graph(analysis, ["Ada", "Maya"])
    for node, cast in zip(graph["nodes"], analysis["characters"]):
        node["config"]["character_ids"] = [cast["id"]]
    cfg = {"clip_index": 2, "on_screen": ["cast_1"], "character_node_ids": ["Ada"]}
    assert source.shot_wardrobe("玛雅", cfg, graph) == "cobalt-blue sleeve"
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="MiniMax-H3", backend="minimax"))
    assert [s.label for s in allocate(cfg, graph, slots_for(["Ada","Maya","archive"], tmp_path))] == ["Ada","archive"]
    with pytest.raises(ClipReferenceError, match="艾达"):
        allocate(cfg, graph, slots_for(["Maya","archive"], tmp_path))
    # Old projects without reliable aliases must never silently send every connected image.
    record.pop("cast_bindings")
    for character in analysis["characters"]:
        character.pop("aliases")
    for row in record["facts"]:
        row.pop("member_ids", None)
        row.pop("subject_id", None)
    with pytest.raises(ClipReferenceError, match="Unresolved"):
        allocate(cfg, graph, slots_for(["Ada","Maya","archive"], tmp_path))


def test_citation_recovery_requires_unique_original_and_verified_subject():
    row = dict(property="wardrobe", subject="Maya", value="yellow sweater")
    assert not source.source_record("Maya wore a yellow sweater. A yellow sweater lies on the floor.", [row])["facts"]
    assert not source.source_record("Maya never wears a yellow sweater.", [row])["facts"]
    assert not source.source_record("Ada wears a yellow sweater.", [row])["facts"]
    fact, = source.source_record("Maya wears a yellow sweater. Ada waits.", [row])["facts"]
    assert fact["clause"] == "Maya wears a yellow sweater."
    assert not source.source_record("Maya wears a yellow sweater.", [dict(row, subject="May")])["facts"]
    beat = dict(property="action", subject="Maya", value="waits 0.5 seconds")
    assert source.source_record("Maya waits 0.5 seconds. Ada exits.", [beat])["facts"][0]["clause"] == "Maya waits 0.5 seconds."


def test_text_cleanup_respects_other_costumes_and_scoped_camera():
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import _reconcile_framing_and_shades
    a = {"characters": [{"id": "c1", "name": "玛雅"}, {"id": "c2", "name": "艾达"}],
         "source_requirements": {"cast_bindings": {"c1": ["Maya"], "c2": ["Ada"]}}}
    facts = [{"property": "wardrobe", "subject": "Maya", "value": "canary-yellow cardigan"},
             {"property": "visibility", "clause": "Keep her entire figure visible throughout."}]
    text = "固定机位中景。玛雅的芥末黄针织开衫。艾达的芥末黄针织上衣。"
    assert _reconcile_framing_and_shades(text, facts, a) == "固定全身镜头。玛雅的金丝雀黄针织开衫。艾达的芥末黄针织上衣。"
    protected = "Never use a fixed medium shot. Maya carries a mustard sweater. Maya never wears a mustard cardigan."
    assert _reconcile_framing_and_shades(protected, facts, a) == protected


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
    from jiuwenswarm.server.runtime.designer.handlers.compose import _verify_film_decode
    _verify_film_decode(delivered)
    # Break the first media packet while retaining the container and duration header.
    raw = bytearray(delivered.read_bytes())
    start = raw.index(b"mdat") + 4
    raw[start:start + 128] = bytes([255]) * 128
    damaged = tmp_path / "damaged.mp4"
    damaged.write_bytes(raw)
    assert _media_duration_seconds(exe, damaged) > 0
    with pytest.raises(RuntimeError, match="full media decode"):
        _verify_film_decode(damaged)
    from jiuwenswarm.server.runtime.designer.handlers.compose import _verify_scored_film, _probe_has_audio
    for overlay in (False, True):
        damaged.write_bytes(raw)
        _verify_scored_film(exe, delivered, original, damaged, overlay=overlay)
        _verify_film_decode(damaged)
        assert _probe_has_audio(exe, damaged)
        assert abs(_media_duration_seconds(exe, damaged) - 4) < 0.05
    assert original.read_bytes() == before
    damaged.write_bytes(raw)
    with pytest.raises(RuntimeError, match="selected soundtrack"):
        _verify_scored_film(exe, delivered, tmp_path / "missing.m4a", damaged, overlay=False)
    assert damaged.read_bytes() == raw


def test_corrupt_concat_master_is_rebuilt_before_scoring(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.designer.handlers import compose
    from jiuwenswarm.server.runtime.designer.ffmpeg_runner import run_ffmpeg

    exe = compose._find_ffmpeg()
    shots = [tmp_path / f"shot-{i}.mp4" for i in range(2)]
    for index, shot in enumerate(shots):
        result = run_ffmpeg([exe, "-v", "error", "-f", "lavfi", "-i",
                             f"color=c={'red' if index else 'blue'}:size=96x64:rate=24",
                             "-t", "1", "-c:v", "libx264", str(shot)], timeout=30)
        assert result.returncode == 0
    original = [shot.read_bytes() for shot in shots]
    def broken_copy(paths, dest):
        dest.write_bytes(b"corrupted concatenation")
        return dest
    monkeypatch.setattr(compose, "concatenate_clip_videos", broken_copy)
    final = compose._verified_concat(shots, tmp_path / "final.mp4")
    compose._verify_film_decode(final)
    assert abs(compose._media_duration_seconds(exe, final) - 2) < 0.05
    assert [shot.read_bytes() for shot in shots] == original


@pytest.mark.parametrize("keep_rejected", [True, False])
def test_depot_recovers_exact_lists_and_refuses_stale_sheets(monkeypatch, tmp_path, keep_rejected):
    people = ["Ruby", "Mint", "Cobalt", "Sunny"]
    first = "Use the four character cards in attachment order Ruby, Mint, Cobalt, Sunny, followed by the depot plate."
    second = "Use only Mint's card, Cobalt's card and the inspection-bay plate."
    source_text = f"Shot one is a wide shot. {first} Sunny stands at the left. Cut to shot two in the bay. {second}"
    rejected = [dict(property="reference_set", first_shot=i, last_shot=i, clause=clause, value=value)
                for i, (clause, value) in enumerate([(first, "Ruby, Mint, Cobalt, Sunny, depot plate"),
                                                      (second, "Mint, Cobalt, inspection-bay plate")], 1)]
    a = {"characters": [{"id": n.lower(), "name": n} for n in people],
         "source_requirements": {"source": source_text, "facts": [], "unresolved": rejected if keep_rejected else []}}
    graph = scene_graph(a, people)
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="MiniMax-H3", backend="minimax"))
    stale = slots_for(["Sunny", "Cobalt", "Ruby", "Mint", "archive"], tmp_path)
    for shot, labels in [(1, people), (2, ["Mint", "Cobalt"])]:
        cfg = {"clip_index": shot, "on_screen": [n.lower() for n in people]}
        assert [s.label for s in allocate(cfg, graph, stale)] == labels + ["archive"]
        assert [s["label"] for s in cfg["reference_manifest"]] == labels + ["archive"]
    with pytest.raises(ClipReferenceError, match="Mint"):
        allocate({"clip_index": 2}, graph, [s for s in stale if s.label != "Mint"])
    with pytest.raises(ClipReferenceError, match="differ"):
        allocate({"clip_index": 2}, graph, stale + [stale[3]])
    with pytest.raises(ClipReferenceError, match="unbound"):
        allocate({"clip_index": 2}, graph, stale + [ReferenceSlot(6, "other", "old", tmp_path / "old")])


def test_exact_reference_list_with_unknown_or_excluded_actor_is_not_silently_shortened():
    people = {"mint": "c1", "cobalt": "c2"}
    for clause in ("Use only Mint's card, Ghost's card and the depot plate.",
                   "Use Mint's card without Cobalt's card."):
        row = dict(property="reference_set", value=clause, clause=clause, members=["Mint"])
        assert not source.source_record(clause, [row], people=people)["facts"]


def test_scope_and_pronoun_require_literal_evidence():
    clause = "She places the key into Ada's open hand."
    row = dict(property="handoff", giver="Maya", recipient="Ada", subject="key", clause=clause,
               value="places the key into Ada's open hand", first_shot=2, last_shot=2)
    people = {"ada": "c1", "maya": "c2", "nora": "c3"}
    for prior, expected in [("Then only Maya's forearm enters from screen right.", True),
                            ("Maya and Nora wait.", False), ("Nora enters.", False),
                            ("Ada looks at Maya.", False), ("Maya waits.\n\n", False)]:
        facts = source.source_record(prior + " " + clause, [row], people=people)["facts"]
        assert bool(facts) == expected
        if facts:
            assert facts[0]["clause"] == prior + " " + clause
    scene = "In a fixed wide shot, Ada waits."
    place = dict(property="place", value="clock hall", clause=scene, first_shot=1, last_shot=1)
    assert source.source_record("Shot one, clock hall, four seconds. " + scene, [place])["facts"]
    assert not source.source_record("Shot two, clock hall, four seconds. " + scene, [place])["facts"]
    a = {"characters": [], "source_requirements": {"source": clause, "facts": [dict(property="style", value="fixed")],
                                                  "unresolved": [row]}}
    recovered = source.resolved_source_record(a)
    assert recovered["facts"] == [dict(property="style", value="fixed")]
    assert recovered["source"] == clause


def test_legacy_ambiguous_handoff_does_not_block_an_explicit_card_list():
    cards = "Use only Mint's card and the inspection-bay plate."
    transfer = "She places the ring into Cobalt's open hand."
    source_text = f"Shot two in the bay. {cards} Mint and Sunny wait. {transfer}"
    place = dict(property="place", subject="bay", clause="Shot two in the bay.", value="bay", first_shot=2, last_shot=2)
    handoff = dict(property="handoff", subject="ring", giver="Sunny", recipient="Cobalt",
                   clause=transfer, value="places the ring", first_shot=2, last_shot=2)
    proposed = [place, dict(property="reference_set", subject="shot two", clause=cards, value="Mint, bay plate",
                            first_shot=2, last_shot=2), handoff]
    a = {"characters": [{"id": n.lower(), "name": n} for n in ["Mint", "Cobalt", "Sunny"]]}
    a["source_requirements"] = source.source_record(source_text, proposed, people=source.cast_name_index(a),
                                                   track_unresolved=True)

    record = source.resolved_source_record(a)
    assert all(f["property"] != "handoff" for f in record["facts"])
    assert apply_image_call_locks("Make a Mint sheet", cfg={"character_ids": ["mint"]}, graph=scene_graph(a, ["Mint"]))
    assert source.source_cast_contract(a, 2, require_bound=True) == (["mint"], set())
    recovered = next(f for f in a["source_requirements"]["facts"] if f["property"] == "reference_set")
    assert recovered["member_ids"] == ["mint"]


def test_handoff_does_not_corrupt_cast_map_used_by_following_reference_set():
    handoff = "Maya hands Ada the ring."
    cards = "Use only Ada's card and the archive plate."
    a = {"characters": [{"id": "a", "name": "Ada"}, {"id": "m", "name": "Maya"}]}
    rows = [dict(property="handoff", clause=handoff, value="hands Ada the ring", giver="Maya", recipient="Ada"),
            dict(property="reference_set", clause=cards, value=cards, members=["Ada"], first_shot=2, last_shot=2)]
    source.initialize_source_record(handoff + " " + cards, a, rows)
    facts = a["source_requirements"]["facts"]
    assert (facts[0]["giver_id"], facts[0]["recipient_id"]) == ("m", "a")
    assert source.source_cast_contract(a, 2, require_bound=True) == (["a"], set())


def test_cast_identity_reaches_individual_sheet_and_video_without_binding_room_material():
    wooden = "All ten clockmakers are articulated wooden figures."
    grain = "Their faces and hands show carved wood grain."
    room = "The hall has porcelain walls."
    rows = [dict(property="identity", subject=who, value=words) for who, words in
            [("cast", wooden), ("cast", grain), ("hall", room)]]
    a = {"characters": [{"id": "m", "name": "Maya"}],
         "source_requirements": {"source": " ".join([wooden, grain, room]), "unresolved": rows, "facts": []}}
    graph = scene_graph(a, ["Maya"])
    cfg = {"character_ids": ["m"], "on_screen": ["m"]}
    sheet = apply_image_call_locks("Turnaround", cfg=cfg, graph=graph)
    assert wooden in sheet and grain in sheet and room not in sheet
    assert wooden not in apply_image_call_locks("Room plate", cfg={}, graph=graph)
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks
    prompt = apply_wan_call_locks("Wide shot", cfg=cfg, graph=graph, clip_index=1)
    assert wooden in prompt and grain in prompt and room not in prompt

@pytest.mark.asyncio
async def test_graph_authoring_keeps_materialized_analysis_and_uses_each_develop_stage_once(monkeypatch):
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime.design.director_chain import run_director_chain
    from jiuwenswarm.server.runtime.designer import media_intent, script_analysis, smart_graph

    source_text = "All ten figures stand in the hall."
    initial = {"source": "llm", "source_requirements": {"source": source_text, "facts": [],
               "unresolved": [{"property": "identity", "value": "ten living people"}]}}
    final = {**initial, "clips": [{"clip_index": 1, "action": source_text}]}
    from .test_story_edit import _graph

    graph = _graph()
    monkeypatch.setattr(media_intent, "extract_media_intent", AsyncMock(return_value=media_intent.MediaIntent()))
    analyze = AsyncMock(return_value=initial)
    monkeypatch.setattr(script_analysis, "analyze_creative_brief", analyze)
    monkeypatch.setattr(smart_graph, "build_smart_video_graph", lambda **kw: {**graph, "metadata": {"script_analysis": final}})
    monkeypatch.setattr(orchestration, "_model_json_object", lambda **kw: pytest.fail("Unexpected independent review"))
    expected = ["author_creative_brief", "review_brief", "author_storyboard", "review_storyboard",
                "design_execution_graph", "validate_plan"]
    calls = []
    for phase in expected:
        async def stage(self, composed, phase=phase):
            assert composed["metadata"]["script_analysis"]["clips"] == final["clips"]
            calls.append(phase)
        monkeypatch.setattr(orchestration.Director, phase, stage)
    out = await run_director_chain(graph, prompt=source_text)
    assert calls == expected
    analyze.assert_awaited_once()
    assert out["metadata"]["script_analysis"]["source_requirements"]["source"] == source_text

def test_partial_sleeve_without_an_exclusive_list_requires_its_sheet(monkeypatch, tmp_path):
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(model="MiniMax-H3", backend="minimax"))
    analysis = {"characters": [{"id": "maya", "name": "Maya"}, {"id": "ada", "name": "Ada"}]}
    clause = "For this shot Maya wears a cobalt-blue sleeve."
    source.initialize_source_record(clause, analysis, [dict(property="wardrobe", subject="Maya", clause=clause,
                                                           value="cobalt-blue sleeve", first_shot=2, last_shot=2)])
    graph = scene_graph(analysis, ["Maya", "Ada"])
    cfg = {"clip_index": 2, "on_screen": ["ada"], "offscreen": ["maya"],
           "occupancy": {"partial": ["maya"]}, "character_ids": ["ada"]}
    graph["nodes"].append({"id": "shot2", "config": {"pipeline": "clip", **cfg}})
    orchestration._ensure_all_character_specs_precede_clips(graph)
    assert {e["source"] for e in graph["edges"] if e["target"] == "shot2"} == {"Maya", "Ada"}
    with pytest.raises(ClipReferenceError, match="Maya"):
        allocate(cfg, graph, slots_for(["Ada", "archive"], tmp_path))
    assert [slot.label for slot in allocate(cfg, graph, slots_for(["Ada", "Maya", "archive"], tmp_path))] == [
        "Ada", "Maya", "archive"]
    assert cfg["reference_manifest"][1]["wardrobe_override"] == "cobalt-blue sleeve"
    assert source.shot_wardrobe("Maya", {**cfg, "clip_index": 3}, graph) == ""
