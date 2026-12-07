# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reference classification, unified workflow creation and saved clip execution."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.designer_graph import node_pipeline
from jiuwenswarm.server.runtime.designer import orchestration
from jiuwenswarm.server.runtime.designer.pipeline.reference_led import (
    ReferenceIntentError,
    ROLE_CHARACTER,
    ROLE_SCENE,
    VIDEO_MULTI_REF,
    stamp_creative_intent,
    video_generation_overrides,
)
from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph
from jiuwenswarm.server.runtime.designer.user_references import attach_user_references_to_graph


def test_text_call_shape_is_unchanged_without_a_mode() -> None:
    overrides = video_generation_overrides({}, {}, ["a.png"])
    assert overrides == {
        "first_frame": None,
        "reference_images": ["a.png"],
        "force_reference_mode": True,
    }


def test_enriched_classify_fields_persist_into_slots() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import (
        absorb_reference_read,
    )

    item = {
        "slot": 1,
        "subject": "scene",
        "roles": [ROLE_SCENE],
        "binding": "verbatim",
        "set_lock": True,
        "style_authority": True,
        "medium": "anime",
        "look": "cel-shaded",
        "palette": "pastel",
        "rationale": "locked cartoon set",
    }
    read = absorb_reference_read(item, 1, "scene")
    assert read["set_lock"] is True
    assert read["style_authority"] is True
    assert "still_complete" not in read
    assert "solo_subject" not in read
    assert "suppress_companions" not in read
    assert read["style_read"] == {"medium": "anime", "look": "cel-shaded", "palette": "pastel"}

    analysis = stamp_creative_intent(
        {"style_lock": {}}, [read], [{"path": "/refs/room.png"}]
    )
    slot = analysis["creative_intent"]["slots"][0]
    assert slot["set_lock"] is True
    assert slot["style_authority"] is True
    assert slot["style_read"]["medium"] == "anime"
    assert slot["bindings"][ROLE_SCENE] == "verbatim"
    assert "still_complete" not in analysis["creative_intent"]


def test_stamp_persists_video_binding_default_multi_ref() -> None:
    analysis = stamp_creative_intent(
        {"characters": [], "scenes": []},
        [
            {
                "slot": 1,
                "subject": "character",
                "roles": [ROLE_CHARACTER],
                "binding": "verbatim",
                "video_binding": VIDEO_MULTI_REF,
            }
        ],
        [{"path": "/refs/a.png"}],
    )
    assert analysis["creative_intent"]["video_binding"] == VIDEO_MULTI_REF


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["multi_ref_story", "animate_image"])
@pytest.mark.parametrize("subject,role,has_setting", [
    ("object", "product_hero", True), ("object", "product_hero", False), ("scene", "scene_source", False),
])
async def test_cast_free_upload_survives_director_rebuild(
    binding: str, subject: str, role: str, has_setting: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers import clip as clip_handler
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.script_analysis import _normalize_llm_analysis

    photo = tmp_path / "product.png"
    photo.write_bytes(b"image")
    shots = [{"clip_index": 1, "action": "turn slowly", "setting_id": "set_1"}]
    scenes = [{"id": "set_1", "name": "Display shelf"}] if has_setting else []
    reply = {"characters": [], "clips": shots, "scenes": scenes}
    analysis = _normalize_llm_analysis(reply, {}, allow_empty_cast=True)
    assert analysis is not None
    refs = [{"kind": "image", "id": "ref_01", "path": str(photo)}]
    reads = [{"slot": 1, "subject": subject, "roles": [role], "video_binding": binding}]
    analysis = stamp_creative_intent(analysis, reads, refs)

    replies = iter([reply, {"ok": True, "issues": [], "shot_fixes": []}])

    async def model(**kwargs):
        return {"ok": True, "text": json.dumps(next(replies))}

    monkeypatch.setattr(orchestration, "call_model_tool", model)
    graph = build_smart_video_graph(project_id="product", prompt="Show this product", analysis=analysis)
    attach_user_references_to_graph(graph, refs)
    monkeypatch.setattr(orchestration, "list_configured_models", lambda: ["test-model"])
    director = orchestration.Director()
    await director.design_execution_graph(graph)
    graph["metadata"]["modality_plan"] = {"global_rating_modality": "text"}
    assert (await director.validate_plan(graph))["ok"]
    assert not any(node_pipeline(n) == "character" for n in graph["nodes"])
    assert any(node_pipeline(n) == "scene" for n in graph["nodes"]) == has_setting
    clip = next(n for n in graph["nodes"] if node_pipeline(n) == "clip")
    assert any(e["source"] == "n_ref_01" and e["target"] == clip["id"] for e in graph["edges"])
    scene_image = tmp_path / "shelf.png"
    scene_image.write_bytes(b"scene")
    for node in graph["nodes"]:
        if node_pipeline(node) == "scene":
            node["output_ref"] = {"kind": "image", "uri": scene_image.as_uri(), "mime_type": "image/png"}
    states = {
        n["id"]: {"status": "completed", "output_ref": n["output_ref"]}
        for n in graph["nodes"] if n.get("output_ref")
    }
    ctx = NodeExecutionContext(graph=graph, run={"node_states": states}, node_id=clip["id"], run_id="cast_free")
    sent = []
    out = tmp_path / "clip.mp4"
    out.write_bytes(b"video")

    async def generate(prompt, **kwargs):
        sent.append(kwargs)
        return {"video_path": str(out)}

    monkeypatch.setattr(clip_handler, "generate_clip_video", generate)
    await clip_handler.ClipNodeHandler().execute(clip, ctx)
    request, = sent
    if binding == "animate_image":
        assert request["first_frame"] == str(photo)
        assert request["reference_images"] is None
        assert not request["force_reference_mode"]
    else:
        assert request["first_frame"] is None
        assert request["reference_images"] == ([str(photo), str(scene_image)] if has_setting else [str(photo)])
        assert request["force_reference_mode"]


def test_animation_uses_the_project_image_slot_only_for_the_opening_clip() -> None:
    refs = [{"kind": "audio", "path": "music.mp3"}, {"kind": "image", "path": "style.png"},
            {"kind": "image", "path": "subject.png"}]
    slots = [{"slot": 1, "roles": ["style_source"]}, {"slot": 2, "roles": ["motion_source"]}]
    intent = {"mode": "reference_led", "video_binding": "animate_image", "slots": slots}
    graph = {"metadata": {"script_analysis": {"creative_intent": intent}, "user_references": refs}}

    def request(index):
        return video_generation_overrides({"clip_index": index}, graph, ["style.png", "subject.png"])

    assert request(1)["first_frame"] == "subject.png"
    assert request(2)["reference_images"] == ["style.png", "subject.png"]
    intent["video_binding"] = "multi_ref_story"
    assert request(1)["first_frame"] is None
    intent["video_binding"] = "animate_image"
    slots[1]["roles"] = ["product_hero"]
    assert request(1)["first_frame"] == "subject.png"
    refs.pop()
    with pytest.raises(ReferenceIntentError, match="opening image"):
        request(1)


def test_saved_clip_keeps_its_reference_plan() -> None:
    cfg = {
        "reference_call_mode": "r2v",
        "reference_image_plan": [{"node_id": "n_character_1"}],
    }
    graph = {"nodes": [{"id": "n_character_1", "output_ref": {"uri": "file:///cast.png"}}]}
    request = video_generation_overrides(cfg, graph, ["/scene.png"])
    assert request["reference_images"] == ["file:///cast.png", "/scene.png"]
    assert request["force_reference_mode"]


def test_saved_clip_keeps_its_first_frame() -> None:
    cfg = {"reference_call_mode": "i2v", "reference_first_frame": "/opening.png"}
    request = video_generation_overrides(cfg, {}, ["/opening.png"])
    assert request == {"first_frame": "/opening.png", "reference_images": None, "force_reference_mode": False}
