# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Offline request and graph regressions for independent storyboard shots."""
from copy import deepcopy
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.handlers.clip import approved_source_shot_prompt
from jiuwenswarm.server.runtime.designer.handlers.text_nodes import render_storyboard_table
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import ReferenceSlot
from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs


def gallery():
    people = [{"id": "ada", "name": "Ada"}, {"id": "maya", "name": "Maya"}]
    shots = [
        {"clip_index": 1, "setting_id": "gallery", "camera": "Wide from door", "on_screen": ["ada", "maya"],
         "action": "Maya picks up the key.", "speech_line": "Look here.",
         "blocking": {"positions": [{"character_id": "ada", "zone": "right", "landmark": "door"}]},
         "state_beats": [{"time": "2s", "action": "Lift the key.", "prop_owners": {"key": "maya"}}]},
        {"clip_index": 2, "setting_id": "archive", "on_screen": ["ada"], "camera": "Doorway insert",
         "action": "Ada waits. Maya reaches in and hands her the key.", "speech_line": "Look here.",
         "end_state": {"pose": "Ada still waits."},
         "state_beats": [{"time": "0s", "action": "Ada waits alone."},
                         {"time": "2s", "action": "Maya gives Ada the key.", "visible_parts": {"maya": "blue sleeve"},
                          "prop_owners": {"key": "ada"}, "pose": "Ada closes her hand on the key."}]},
        {"clip_index": 3, "setting_id": "gallery", "camera": "Reverse three-quarter", "on_screen": ["ada", "maya"],
         "action": "Ada unlocks the clock.", "speech_line": "",
         "blocking": {"positions": [{"character_id": "ada", "zone": "left", "landmark": "door"}]}},
    ]
    graph = {"metadata": {"script_analysis": {"characters": people, "clips": shots},
                          "approved_storyboard": render_storyboard_table(shots, people)},
             "nodes": [{"id": "n_brief", "type": "text", "config": {"pipeline": "brief"}},
                       {"id": "n_storyboard", "type": "table", "config": {"pipeline": "storyboard"}},
                       {"id": "ada_card", "type": "image", "config": {"pipeline": "character", "character_ids": ["ada"]}},
                       {"id": "bridge", "type": "text", "config": {}},
                       {"id": "uploaded", "type": "video", "config": {"interaction_mode": "upload"}},
                       {"id": "n_compose", "type": "video", "config": {"pipeline": "compose"}}],
             "edges": []}
    for i in range(1, 4):
        graph["nodes"].append({"id": f"n_clip_{i}", "type": "video",
                               "config": {"pipeline": "clip", "clip_index": i, "character_node_ids": ["ada_card"]}})
        graph["edges"].append({"source": f"n_clip_{i}", "target": "n_compose"})
    graph["edges"].extend([{"source": "n_clip_1", "target": "bridge"}, {"source": "bridge", "target": "n_clip_2"},
                           {"source": "n_clip_1", "target": "n_clip_3"}, {"source": "uploaded", "target": "n_clip_3"}])
    graph["nodes"][-1]["config"].update(previous_clip_prompt="Poison", inputs=["n_clip_1", "bridge"],
                                          scene_master_node_id="n_clip_1", previous_clip_speech="Look here.")
    return graph


def shots(graph):
    return {n["config"]["clip_index"]: n for n in graph["nodes"] if n.get("config", {}).get("pipeline") == "clip"}


def test_saved_graph_repairs_missing_sheet_edges_and_hidden_paths_idempotently():
    graph = gallery()
    reconcile_storyboard_inputs(graph)
    clips = shots(graph)
    edges = {(e["source"], e["target"]) for e in graph["edges"]}
    assert ("uploaded", "n_clip_3") in edges
    assert all((f"n_clip_{i}", "n_compose") in edges for i in range(1, 4))
    assert ("bridge", "n_clip_2") not in edges and ("n_clip_1", "n_clip_3") not in edges
    assert "previous_clip_speech" not in clips[3]["config"]
    maya = next(n for n in graph["nodes"] if n["config"].get("character_id") == "maya")
    assert ("n_brief", maya["id"]) in edges
    for clip in clips.values():
        assert {("ada_card", clip["id"]), (maya["id"], clip["id"])} <= edges
    assert clips[2]["config"]["speech_line"] == clips[1]["config"]["speech_line"] == "Look here."
    assert clips[2]["config"]["end_state"]["pose"] == "Ada closes her hand on the key."
    assert clips[2]["config"]["start_state"]["prop_owners"] == {"key": "maya"}
    assert clips[3]["config"]["start_state"]["prop_owners"] == {"key": "ada"}
    assert clips[1]["config"]["screen_axis"] == {"ada": "screen_right"}
    assert clips[3]["config"]["screen_axis"] == {"ada": "screen_left"}
    first = deepcopy(graph)
    reconcile_storyboard_inputs(graph)
    assert first == graph
    graph["edges"] = [e for e in graph["edges"] if (e["source"], e["target"]) != (maya["id"], "n_clip_3")]
    reconcile_storyboard_inputs(graph)
    assert first == graph


def test_shot_requests_ignore_completed_clips_and_keep_reference_order():
    def run(order):
        graph = gallery()
        reconcile_storyboard_inputs(graph)
        clips = shots(graph)
        requests = {}
        for i in order:
            cfg = clips[i]["config"]
            slots = [ReferenceSlot(j, "character", name, Path(f"{nid}.png"), nid)
                     for j, (nid, name) in enumerate(zip(cfg["character_node_ids"], ["Ada", "Maya"]), 1)]
            prompt = approved_source_shot_prompt(graph, cfg, slots)
            requests[i] = (prompt, [s.node_id for s in slots])
            clips[i]["output_ref"] = {"uri": f"file:///private/take{i}.mp4"}
            cfg["last_wan_prompt"] = "RED HERRING FROM RENDER"
            cfg["submitted_request"] = {"prompt": cfg["last_wan_prompt"]}
            reconcile_storyboard_inputs(graph)
        return requests
    chronological = run([1, 2, 3])
    assert chronological == run([3, 1, 2])
    assert "blue sleeve" in chronological[2][0] and "Ada unlocks" in chronological[3][0]
    assert all("RED HERRING" not in p and "private/take" not in p for p, _ in chronological.values())


def test_storyboard_edit_recomputes_prop_carry_and_separates_flashbacks():
    graph = gallery()
    reconcile_storyboard_inputs(graph)
    rows = graph["metadata"]["script_analysis"]["clips"]
    rows[1]["state_beats"][-1]["prop_owners"] = {"key": "maya"}
    reconcile_storyboard_inputs(graph)
    assert shots(graph)[3]["config"]["start_state"]["prop_owners"] == {"key": "maya"}
    graph["metadata"]["script_analysis"]["clips"][2]["story_thread"] = "flashback"
    reconcile_storyboard_inputs(graph)
    assert not shots(graph)[3]["config"]["start_state"].get("prop_owners")


def test_current_row_can_reset_ownership_and_clear_stale_speech():
    graph = gallery()
    row = graph["metadata"]["script_analysis"]["clips"][2]
    row["opening_prop_owners"] = {"key": "maya"}
    cfg = shots(graph)[3]["config"]
    cfg.update(speech_by_character={"ada": "Unscripted speech"}, wardrobe_changes=["A red jacket"])
    reconcile_storyboard_inputs(graph)
    assert cfg["start_state"]["prop_owners"] == {"key": "maya"}
    assert not cfg.get("speech_by_character") and not cfg.get("wardrobe_changes")


def test_open_old_canvas_uses_approved_edit_and_original_reference_exception():
    from jiuwenswarm.server.runtime.designer.graph_store import _production_graph

    graph = gallery()
    text = "Maya withdraws her arm. Ada closes her hand on the key."
    meta = graph["metadata"]
    row = meta["script_analysis"]["clips"][1]
    row["action"] = "Ada waits alone."
    row["irreversible"] = "Ada keeps waiting."
    row.pop("state_beats")
    meta["approved_storyboard"] = meta["approved_storyboard"].replace(
        "Ada waits. Maya reaches in and hands her the key.", text)
    source = text + " Use only Ada's card in shot two."
    meta["script_analysis"]["source_requirements"] = {
        "source": source, "facts": [
            {"property": "action", "value": value, "clause": text, "first_shot": 2, "last_shot": 2}
            for value in ["Ada closes her hand on the key", "Maya withdraws her arm"]
        ] + [{"property": "reference_set", "value": "only Ada", "clause": source, "members": ["Ada"],
              "first_shot": 2, "last_shot": 2},
             {"property": "partial_visibility", "subject": "Maya", "value": "her arm", "clause": text,
              "first_shot": 2, "last_shot": 2}]}
    graph.update(schema_version="designer-execution-graph.v1", graph_id="old_gallery", project_id="gallery")
    for e in graph["edges"]:
        e["id"] = f"e_{e['source']}_{e['target']}"
    migrated = _production_graph(graph)
    cfg = shots(migrated)[2]["config"]
    assert cfg["character_node_ids"] == ["ada_card"]
    assert cfg["occupancy"]["partial"] == ["maya"]
    assert "keeps waiting" not in str(cfg.get("end_state"))
    assert cfg["clip_action"] == text
    assert _production_graph(migrated) == migrated


@pytest.mark.asyncio
async def test_handler_dispatch_is_identical_in_two_orders(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers import clip
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(backend="dashscope", model="wan3.0-video"))
    monkeypatch.setattr(clip, "canvas_output_dir", lambda graph: tmp_path)
    monkeypatch.setenv("DESIGNER_OBSERVE_TRANSCRIPTS", "1")
    monkeypatch.setattr("jiuwenswarm.common.speech.transcribe_audio", lambda *args: pytest.fail("Unexpected ASR"))
    monkeypatch.setattr("jiuwenswarm.server.runtime.designer.capabilities.inspect_image_for_rating",
                        lambda *args: pytest.fail("Unexpected visual review"))
    out = tmp_path / "render.mp4"
    out.write_bytes(b"offline provider")
    captured = {}
    async def provider(prompt, **body):
        captured[body.pop("node_label")] = (prompt, body)
        return {"video_path": str(out)}
    monkeypatch.setattr(clip, "generate_clip_video", provider)

    async def run(order):
        graph = gallery()
        reconcile_storyboard_inputs(graph)
        enabled = shots(graph)
        for n in graph["nodes"]:
            if n["config"].get("pipeline") == "character":
                path = tmp_path / (n["id"] + ".png")
                path.write_bytes(n["id"].encode())
                n["output_ref"] = {"kind": "image", "uri": path.as_uri()}
        for idx in order:
            node = enabled[idx]
            node["config"].update(user_edit_prompt="Discarded alternative action",
                                  agent_draft_prompt="Obsolete agent draft")
            ctx = NodeExecutionContext(graph=graph, run_id="offline", node_id=node["id"], run={})
            node["output_ref"] = (await clip.ClipNodeHandler().execute(node, ctx)).output_ref
        requests = deepcopy(captured)
        captured.clear()
        return requests
    first = await run([1, 2, 3])
    assert first == await run([3, 1, 2])
    assert all("Discarded alternative action" not in prompt and "Obsolete agent draft" not in prompt
               for prompt, _ in first.values())
    assert any("Ada unlocks" in prompt for prompt, _ in first.values())
    assert len(first) == 3
    assert all(body["reference_file"] is None and len(body["reference_images"]) == 2 for _, body in first.values())

def test_finishing_one_take_cannot_write_the_prompt_to_a_peer_with_the_same_index():
    from jiuwenswarm.server.runtime.designer.pipeline.clip_prompt_handoff import stamp_wan_prompt_handoff

    graph = gallery()
    peers = shots(graph)
    peers[2]["config"]["clip_index"] = 1
    before = deepcopy(peers[2])
    stamp_wan_prompt_handoff(graph, clip_index=1, prompt="Only for take one", node_id="n_clip_1")
    assert peers[1]["config"]["last_wan_prompt"] == "Only for take one"
    assert peers[2] == before


def test_same_name_characters_keep_distinct_cards_and_removed_transfer_is_detected():
    from jiuwenswarm.server.runtime.designer.handlers.text_nodes import sync_shot_nodes_from_storyboard_markdown
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_clip_state import validate_storyboard_state_chain

    graph = gallery()
    analysis = graph["metadata"]["script_analysis"]
    for person in analysis["characters"]:
        person["name"] = "Alex"
    text = render_storyboard_table(analysis["clips"], analysis["characters"])
    sync_shot_nodes_from_storyboard_markdown(graph, text)
    assert shots(graph)[1]["config"]["on_screen"] == ["ada", "maya"]
    assert len(shots(graph)[1]["config"]["character_node_ids"]) == 2
    rows = deepcopy(analysis["clips"])
    rows[1]["end_state"] = {"pose": "Still waiting", "prop_owners": {"key": "maya"}}
    findings = validate_storyboard_state_chain(rows)
    assert "shot2:closing_pose_differs_from_last_beat" in findings
    assert "shot2:closing_prop_owner:key" in findings

def test_legacy_edge_free_reference_plan_cannot_reuse_clip_derived_still(tmp_path):
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import isolate_generated_clips

    graph = gallery()
    image = tmp_path / "prior-frame.png"
    bridge = next(n for n in graph["nodes"] if n["id"] == "bridge")
    bridge.update(type="image", output_ref={"uri": image.as_uri(), "kind": "image"})
    cfg = shots(graph)[3]["config"]
    cfg.update(reference_first_frame=str(image), reference_image_plan=[{"path": str(image)}])
    isolate_generated_clips(graph)
    assert "reference_first_frame" not in cfg and cfg["reference_image_plan"] == []


@pytest.mark.asyncio
async def test_real_chain_uses_two_author_calls_and_ignores_stale_presentation(monkeypatch):
    import json
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.runtime.design.director_chain import run_director_chain
    from jiuwenswarm.server.runtime.designer import media_intent, orchestration, script_analysis
    from jiuwenswarm.server.runtime.designer.graph_store import _production_graph
    from jiuwenswarm.server.runtime.designer.handlers import clip, text_nodes
    from tests.unit_tests.design.test_story_edit import _graph

    draft = gallery()["metadata"]["script_analysis"]
    draft.update(source="llm", scenes=[{"id": "gallery", "name": "Gallery"}])
    board = deepcopy(draft)
    board["scenes"].append({"id": "archive", "name": "Archive", "description": "Blue metal shelving."})
    board["clips"][1].update(offscreen=["maya"], cast_states={
        "maya": {"visible_parts": "forearm", "excluded_parts": "face, torso", "wardrobe_override": "blue jacket"}})
    board["clips"][2]["action"] += " " + "The dial rotates. " * 48 + "The clock stops."
    draft["clips"] = draft["clips"][:1]
    brief = "# Gallery film\nMaya picks up a key. Only her blue sleeve enters the archive. Ada returns to the gallery."
    model = AsyncMock(side_effect=[{"ok": True, "text": brief}, {"ok": True, "text": json.dumps(board)}])
    monkeypatch.setattr(media_intent, "extract_media_intent", AsyncMock(return_value=media_intent.MediaIntent()))
    monkeypatch.setattr(script_analysis, "analyze_creative_brief", AsyncMock(return_value=draft))
    monkeypatch.setattr(orchestration, "call_model_tool", model)
    graph = await run_director_chain(_graph(brief="", storyboard=""), prompt="Make three shots with Ada and Maya.")
    meta = graph["metadata"]
    assert model.await_count == 2
    assert json.loads(model.await_args_list[1].kwargs["prompt"])["approved_brief"] == meta["approved_brief"]
    assert meta["structured_storyboard"]
    assert meta["script_analysis"]["clips"][2]["action"].endswith("The clock stops.")
    assert {sc["id"] for sc in meta["script_analysis"]["scenes"]} == {"gallery", "archive"}
    old = deepcopy(meta["script_analysis"]["clips"])
    meta["approved_storyboard"] = meta["approved_storyboard"].replace("Ada waits.", "Ada is missing.")
    graph["edges"].append({"id": "manual", "source": "n_clip_3", "target": "n_clip_2", "kind": "data"})
    second = shots(graph)[2]["config"]
    second.update(scene_prompt_handoff_from="n_clip_3", previous_clip_speech="Poison", character_node_ids=[])
    graph["edges"] = [e for e in graph["edges"] if e["target"] != "n_clip_2" or "character" not in e["source"]]
    for module in (text_nodes, clip):
        monkeypatch.setattr(module, "parse_storyboard_shots", lambda *a: pytest.fail("Unexpected table parse"))
    loaded = _production_graph(json.loads(json.dumps(graph)))
    assert loaded["metadata"]["script_analysis"]["clips"] == old
    assert _production_graph(deepcopy(loaded)) == loaded
    second = shots(loaded)[2]
    cfg = second["config"]
    assert "scene_prompt_handoff_from" not in cfg and "previous_clip_speech" not in cfg
    assert len(cfg["character_node_ids"]) == 2
    parents = {e["source"] for e in loaded["edges"] if e["target"] == second["id"]}
    assert set(cfg["character_node_ids"]) <= parents and "n_clip_3" not in parents
    assert cfg["occupancy"]["partial"] == ["maya"]
    for index in (1, 2):
        spoken = shots(loaded)[index]["config"]
        assert spoken["speech_by_character"] == {"ada": "Look here."}
        assert spoken["speech_line"] == "ada: Look here."
    assert clip._shot_for_node(loaded, second, None)[1]["character_action"] == old[1]["action"]
    assert "Ada is missing" not in approved_source_shot_prompt(loaded, cfg, [])


def test_empty_frame_does_not_promote_an_offscreen_speaker_from_stale_cast_fields():
    from jiuwenswarm.server.runtime.designer.pipeline.clip_policy import resolve_shot_cast_roles

    row = {"on_screen": [], "offscreen": ["maya"], "featured_cast_ids": ["maya"],
           "visible_cast_ids": ["maya"], "character_ids": ["maya"]}
    result = resolve_shot_cast_roles(row, setting_ensemble=["maya"], prop_ids=set())
    assert result["visible"] == result["featured"] == []
    assert result["offscreen"] == ["maya"]


@pytest.mark.parametrize("replacement", [{}, {"on_screen": []}, {"character_ids": []}, {"offscreen": ["ada"]}])
def test_revised_shot_drops_obsolete_cast_from_the_request(replacement, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers.clip import clip_reference_request
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(backend="dashscope", model="wan3.0-video"))
    graph = gallery()
    analysis = graph["metadata"]["script_analysis"]
    analysis["clips"][0] = {"clip_index": 1, "on_screen": ["ada"]}
    card = next(n for n in graph["nodes"] if n["id"] == "ada_card")
    image = tmp_path / "ada.png"
    image.write_bytes(b"offline")
    card["output_ref"] = {"kind": "image", "uri": image.as_uri()}
    reconcile_storyboard_inputs(graph)
    node = shots(graph)[1]
    cfg = node["config"]
    ctx = NodeExecutionContext(graph=graph, run_id="offline", node_id=node["id"], run={})
    assert [s.node_id for s in clip_reference_request(ctx, node)[0]] == ["ada_card"]
    cfg["reference_image_plan"] = [{"node_id": "ada_card", "path": str(image)}]
    analysis["clips"][0] = {"clip_index": 1, "action": "An empty street.", **replacement}
    reconcile_storyboard_inputs(graph)
    assert cfg["on_screen"] == cfg["character_ids"] == cfg["character_node_ids"] == []
    assert cfg["identity_refs"]["character_node_ids"] == []
    assert "ada_card" not in cfg["inputs"]
    assert not any(e["source"] == "ada_card" and e["target"] == node["id"] for e in graph["edges"])
    assert not clip_reference_request(ctx, node)[1]["reference_images"]


def test_missing_cast_keeps_a_manual_reference_without_a_prior_storyboard_binding():
    graph = gallery()
    graph["metadata"]["script_analysis"]["clips"][0] = {"clip_index": 1, "action": "Hold."}
    graph["edges"].append({"source": "ada_card", "target": "n_clip_1", "kind": "data"})
    cfg = shots(graph)[1]["config"]
    cfg["inputs"] = ["ada_card"]
    reconcile_storyboard_inputs(graph)
    assert "ada_card" in cfg["inputs"]
    assert any(e["source"] == "ada_card" and e["target"] == "n_clip_1" for e in graph["edges"])


def test_generated_sheet_keeps_structured_identity_once_without_repeating_the_layout(monkeypatch):
    from jiuwenswarm.server.runtime.designer.handlers.image_nodes import _character_prompt
    from jiuwenswarm.server.runtime.designer.pipeline import image_prompt_practice as images
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_image_call_locks

    monkeypatch.setattr(images, "current_content_language", lambda: "en")
    cfg = {"character_name": "Pilot", "character_ids": ["lead"]}
    people = [{"id": "lead", "name": "Pilot", "identity_attrs": {"hair": "silver curls"}},
              {"id": "other", "name": "Visitor", "identity_attrs": {"hair": "black bob"}}]
    graph = {"metadata": {"script_analysis": {"characters": people}}}
    source = images.compose_character_sheet_prompt(cfg=cfg)
    prompt = apply_image_call_locks(_character_prompt("Pilot\n" + source), cfg=cfg, graph=graph)
    assert prompt.count("four views") == prompt.count("silver curls") == 1
    assert "black bob" not in prompt


def test_unnumbered_portrait_keeps_the_subject_when_the_camera_crops_the_body():
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import source_cast_contract

    shot = {"on_screen": ["actor"], "cast_states": {
        "actor": {"presence": "on_screen", "visible_parts": "head and shoulders",
                  "excluded_parts": "legs", "visible_identity_attributes": []},
    }}
    _, partial = source_cast_contract({"characters": [{"id": "actor", "name": "Host"}]}, 1, shot_config=shot)
    assert not partial


def test_visible_forearm_does_not_add_a_full_person_or_keep_stale_names():
    graph = gallery()
    graph["metadata"]["structured_storyboard"] = True
    graph["metadata"]["script_analysis"]["clips"][0] = {
        "clip_index": 1, "action": "A visitor reaches through the door.",
        "on_screen": ["ada", "maya"],
        "occupancy": {"must_appear": ["ada", "maya"], "featured": ["ada", "maya"]},
        "cast_states": {
            "ada": {"presence": "on_screen", "mark_index": 1, "visible_parts": "full body"},
            "maya": {"presence": "on_screen", "visible_parts": "right hand and forearm",
                     "excluded_parts": "face, head and torso", "visible_identity_attributes": []},
        },
    }
    cfg = shots(graph)[1]["config"]
    cfg["cast_names"] = ["Ada", "Maya"]
    reconcile_storyboard_inputs(graph)
    assert cfg["cast_names"] == ["Ada"]
    assert cfg["cast_states"]["maya"]["presence"] == "partial"
    assert cfg["on_screen"] == cfg["occupancy"]["must_appear"] == ["ada"]
    assert cfg["occupancy"]["partial"] == ["maya"]
    assert cfg["identity_refs"]["character_ids"] == ["ada", "maya"]


@pytest.mark.asyncio
async def test_parallel_submissions_and_previews_never_clean_the_shared_graph(monkeypatch):
    import asyncio
    from threading import Barrier
    from types import SimpleNamespace
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers import clip
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.pipeline import storyboard_inputs

    monkeypatch.setattr(media_generation, "slot_settings", lambda _: SimpleNamespace(backend="dashscope", model="wan3.0-video"))
    graph = gallery()
    graph["metadata"]["setting_seat_map"] = {"legacy": "left"}
    original = deepcopy(graph)
    nodes = [shots(graph)[i] for i in (2, 3)]
    contexts = [NodeExecutionContext(graph=graph, run_id="offline", node_id=n["id"], run={}) for n in nodes]
    clip.clip_reference_request(contexts[0], nodes[0])
    assert graph == original
    gate = Barrier(2, timeout=10)
    isolate = storyboard_inputs.isolate_generated_clips

    def overlap(snapshot, run):
        assert snapshot is not graph
        gate.wait()
        isolate(snapshot, run)

    monkeypatch.setattr(storyboard_inputs, "isolate_generated_clips", overlap)
    await asyncio.gather(*(clip.prepare_clip_submission(ctx, node) for ctx, node in zip(contexts, nodes)))
    for node in nodes:
        for field in ("reference_manifest", "submitted_character_node_order", "wardrobe_overrides"):
            node["config"].pop(field)
    assert graph == original
