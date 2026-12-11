# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression cases from real crowded, offscreen and nonhuman Designer shots."""
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.designer import orchestration, story_edit
from jiuwenswarm.server.runtime.designer.handlers import clip, compose
from jiuwenswarm.server.runtime.designer.pipeline.director_contract import _explicit_clip_count_from_prompt
from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import source_ordered_slots, prepare_clip_references
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ReferenceSlot, ClipReferenceError
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import source_record
from jiuwenswarm.server.runtime.designer.pipeline.video_call_contract import prepare_video_prompt
from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import prepare_reviewed_video_call


def shot(nid, **cfg):
    return {"id": nid, "type": "video", "config": {"role": "clip", **cfg}}


@pytest.mark.parametrize("description,count", [
    ("One continuous four-second 16:9 clip. Ten people, four views each.", 1),
    ("One continuous 4-second shot inside a hall and a courtyard.", 1),
    ("Two uninterrupted five-second clips. One room per clip.", 2),
    ("Ten people and four views. No prescribed shot count.", 0),
])
def test_count_ignores_people_and_views(description, count):
    assert _explicit_clip_count_from_prompt(description) == count


@pytest.mark.asyncio
async def test_source_action_and_real_toolbar_override_survive_director_patch(monkeypatch):
    clause = "Maya raises the lamp once."
    fact = dict(clause=clause, subject="Maya", property="action", value="raises the lamp once", first_shot=1, last_shot=1)
    graph = {"metadata": {"script_analysis": {"source_requirements": source_record(clause, [fact])}}}
    draft = "Locked camera. 灯在四秒内保持不动。 Ivan holds his book."

    async def review(**kwargs):
        assert clause in kwargs["prompt"] and "Ivan" in kwargs["prompt"]
        return {"remove": ["灯在四秒内保持不动。"]}

    monkeypatch.setattr(orchestration, "_model_json_object", review)
    cfg = {"clip_index": 1}
    text = await prepare_reviewed_video_call(draft, cfg=cfg, graph=graph, clip_index=1, slots=[])
    assert clause in text and "Ivan holds his book." in text and "保持不动" not in text
    assert "user_edit_prompt" not in cfg
    # The exact same agent patch cannot overwrite a user's later contrary action.
    before = {"nodes": [shot("n_clip_1", prompt="Old", user_edit_prompt="Maya deliberately lowers the lamp.")] }
    after = {"nodes": [shot("n_clip_1", prompt=draft, generate={"prompt_origin": "user"})]}
    story_edit.mark_clip_prompt_edits(before, after)
    cfg = after["nodes"][0]["config"]
    text = await prepare_reviewed_video_call(draft, cfg=cfg, graph=graph, clip_index=1, slots=[])
    assert "deliberately lowers" in text and clause not in text


def test_two_orders_competing_with_user_reorder_and_room(tmp_path):
    names = ["Ruby", "Sunny", "Mint", "Cobalt", "Depot"]
    slots = [ReferenceSlot(i, "scene" if n == "Depot" else "character", n, tmp_path/n, n)
             for i, n in enumerate(names, 1)]
    source = "Attach all four sheets in order Ruby, Mint, Cobalt, Sunny, then the empty depot. From left to right: Sunny, Ruby, Mint, Cobalt."
    graph = {"metadata": {"script_analysis": {"source_requirements": {"source": source}}}}
    assert [s.label for s in source_ordered_slots(slots, graph, 1)] == ["Ruby","Mint","Cobalt","Sunny","Depot"]
    cfg = {"attachment_node_order": ["Mint", "Ruby", "Sunny", "Cobalt"]}
    assert [s.label for s in source_ordered_slots(slots, graph, 1, cfg)] == [*cfg["attachment_node_order"], "Depot"]
    cfg["attachment_node_order"][1] = "Mint"
    with pytest.raises(ClipReferenceError):
        source_ordered_slots(slots, graph, 1, cfg)


def test_topology_repair_restores_required_shot_without_adding_upstream_video_to_film():
    end = {"id": "n_compose", "config": {"role": "compose", "required_clip_ids": ["n_clip_1"]}}
    graph = {
        "nodes": [shot("n_clip_1"), shot("n_clip_input"), shot("n_clip_extra"), end],
        "edges": [
            {"source": "n_clip_input", "target": "n_clip_1"},
            {"source": "n_clip_extra", "target": "n_compose"},
        ],
    }
    orchestration.Director.ensure_agents_and_prune(graph)
    orchestration.Director.ensure_agents_and_prune(graph)
    sources = [e["source"] for e in graph["edges"] if e["target"] == "n_compose"]
    assert sources == ["n_clip_extra", "n_clip_1"]
    assert "n_clip_input" in {n["id"] for n in graph["nodes"]}


def test_required_clips_exclude_spare_but_cannot_publish_half_a_film():
    a, b, spare = (shot(n, clip_index=i) for i, n in enumerate(("a","b","spare"), 1))
    end = {"id": "end", "config": {"role":"compose","required_clip_ids":["b","a"]}}
    graph={"nodes":[a,b,spare,end],"edges":[{"source":"a","target":"end"},{"source":"b","target":"end"}]}
    ctx=SimpleNamespace(graph=graph,node_id="end")
    assert compose.composition_clips(ctx)==[b,a]
    graph["edges"].pop()
    with pytest.raises(RuntimeError, match="connected"):
        compose.composition_clips(ctx)
    del end["config"]["required_clip_ids"]
    assert compose.composition_clips(ctx)==[a,b,spare]


def test_unwired_named_card_and_offscreen_speaker(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.designer import media_generation as mg

    monkeypatch.setattr(mg, "slot_settings", lambda _: mg.SlotSettings("", "", "MiniMax-H3", "minimax"))
    graph = {"nodes":[{"id":"card","config":{"character_ids":["maya"]}}],
             "edges":[{"source":"hall","target":"clip"}],
             "metadata":{"script_analysis":{"characters":[{"id":"maya","name":"Maya"}]}}}
    slots=[ReferenceSlot(1,"scene","Hall",tmp_path/"hall","hall")]
    cfg={"on_screen":["maya"],"character_node_ids":["card"]}
    overrides={"first_frame":None,"reference_images":[str(slots[0].path)]}
    with pytest.raises(ClipReferenceError, match="Maya"):
        prepare_clip_references(cfg, graph, slots, overrides)
    cfg["offscreen"]=["maya"]
    assert prepare_clip_references(cfg, graph, slots, overrides)==slots


def test_room_sound_has_no_invented_dialogue_but_next_shot_can_speak():
    graph={"metadata":{"audio_intent":{"policy":"diegetic_only","include_speech":False}}}
    cfg={"speech_by_character":{"Sunny":"Click-click, wind up!"}}
    assert prepare_video_prompt("Mechanical sound only.",cfg=cfg,graph=graph)=="Mechanical sound only."
    cfg["include_speech"]=True
    assert "Click-click" in prepare_video_prompt("Another shot.",cfg=cfg,graph=graph)


@pytest.mark.asyncio
async def test_reuse_saved_take_without_provider_or_replacement_file(monkeypatch,tmp_path):
    from jiuwenswarm.server.runtime.designer import media_generation

    monkeypatch.setattr(clip,"canvas_output_dir",lambda _:tmp_path)
    monkeypatch.setattr(media_generation,"generate_video",lambda *a,**k:pytest.fail("Paid resubmission"))
    path=tmp_path/"original.mp4"
    path.write_bytes(b"existing clip")
    output={"kind":"video","mime_type":"video/mp4","uri":path.as_uri()}
    n=shot("clip",reuse_history_attempt="original",superseded_media={"original":{"output_ref":output,
           "request":{"prompt":"approved take"}}})
    ctx=SimpleNamespace(graph={"nodes":[n]},node_id="clip")
    result=await clip.ClipNodeHandler().execute(n,ctx)
    assert result.output_ref==output and n["config"]["last_wan_prompt"]=="approved take"
    n["config"]["reuse_history_attempt"]="original"
    path.unlink()
    with pytest.raises(ClipReferenceError,match="missing"):
        await clip.ClipNodeHandler().execute(n,ctx)


@pytest.mark.parametrize("index,expected", [(0, ""), (2, "Ivan, Maya"), (3, "Depot"), (8, "")])
def test_rejected_provider_part_identifies_the_whole_sheet(index, expected, tmp_path):
    from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import rejected_reference

    slots = [ReferenceSlot(i, "scene" if i == 3 else "character", name, tmp_path/name, name)
             for i, name in enumerate(("Ada", "Ivan, Maya", "Depot"), 1)]
    error = RuntimeError(f"InputImageSensitiveContentDetected.PrivacyInformation: content[{index}]")
    detail = rejected_reference(error, slots, None)
    assert (expected in detail) if expected else (detail == "")
    assert rejected_reference(error, slots, "opening.png") == ""


@pytest.mark.asyncio
async def test_review_cannot_delete_a_grounded_action(monkeypatch):
    clause = "Maya raises the key once."
    fact = dict(clause=clause, subject="Maya", property="action", value="raises the key once", first_shot=1)
    graph = {"metadata": {"script_analysis": {"source_requirements": source_record(clause, [fact])}}}

    async def bad_review(**kwargs):
        return {"remove": [clause]}

    monkeypatch.setattr(orchestration, "_model_json_object", bad_review)
    with pytest.raises(ValueError, match="required source instruction"):
        await prepare_reviewed_video_call("The camera stays still.", cfg={}, graph=graph, clip_index=1, slots=[])


@pytest.mark.asyncio
async def test_transcript_cannot_certify_speaker_or_scoped_visual_override(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.designer import capabilities
    from jiuwenswarm.server.runtime.designer.pipeline import render_observation

    async def transcript(_):
        return {"transcript": "The key is under the clock.", "speaker_status": "unverified"}

    monkeypatch.setattr(render_observation, "_observe_audio", transcript)
    monkeypatch.setattr(capabilities, "_vision_backend_configured", lambda: {"available": False})
    cfg = {"continuity_requirements": [
        {"property": "speech", "subject": "Maya", "value": "The key is under the clock."},
        {"property": "wardrobe", "subject": "Maya", "value": "blue sleeve"}]}
    result = await render_observation.observe_clip(tmp_path/"shot.mp4", cfg, 4, [])
    assert result["dialogue_checks"][0]["exact_text_present"] is True
    assert result["dialogue_checks"][0]["speaker_status"] == "unverified"
    assert all(v["status"] == "unverified" for v in result["requirements"].values())
