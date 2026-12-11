# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import pytest
from PIL import Image

from jiuwenswarm.server.runtime.designer.pipeline.director_contract import _explicit_clip_count_from_prompt
from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import allocate, reference_limit
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    ClipReferenceError, ReferenceSlot, covered_names, reindex_slots, render_reference_binding,
)
from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import shot_facts, source_record


@pytest.mark.parametrize(("backend", "model", "limit"), [
    ("dashscope", "wan2.6-r2v-flash", 5), ("dashscope", "wan2.6-i2v", 0),
    ("dashscope", "wan3.0-video-prime", 10), ("modelark", "doubao-seedance-2-0", 9),
    ("modelark", "doubao-seedance-2-5-260628", 30), ("minimax", "MiniMax-H3-Max", 0),
    ("minimax", "MiniMax-H3", 9), ("minimax", "MiniMax-H3-Lite", 9),
    ("vllm-omni", "MiniMax-H3-Ref2VA", 9), ("vllm-omni", "H3-FL2VA", 0),
    ("openrouter", "unknown/model", 0), ("openrouter", "alibaba/wan3.0-video", 10),
    ("dashscope", "wan2.7-r2v", 5), ("openrouter", "alibaba/wan-2.7", 5),
    ("openrouter", "alibaba/happyhorse-1.1", 9), ("openrouter", "x-ai/grok-imagine-video", 7),
    ("openrouter", "minimax/hailuo-3", 9), ("openrouter", "bytedance/seedance-1-5-pro", 0),
    ("openrouter", "google/veo-3.1", 0), ("openrouter", "kwaivgi/kling-video-o1", 0),
    ("openrouter", "openai/sora-2-pro", 0), ("openrouter", "runway/gen-4.5", 0),
    ("openrouter", "black-forest-labs/flux-3-video", 0),
])
def test_reference_modes(backend, model, limit):
    assert reference_limit(model, backend) == limit


@pytest.mark.parametrize(("capacity", "remaining"), [(6, []), (5, ["Ivan", "Maya"]),
                                                     (4, ["Nora", "Ivan", "Maya"])])
def test_binding_follows_real_pixels_through_reorder(tmp_path, capacity, remaining):
    slots = []
    for i, name in enumerate(["Ada", "Leon", "Nora", "Ivan", "Maya", "Gallery"], 1):
        path = tmp_path / f"{name}.png"
        Image.new("RGB", (450, 600), (i * 30, 0, 0)).save(path)
        slots.append(ReferenceSlot(i, "scene" if i == 6 else "character", name, path, name))
    result = allocate(slots, capacity, shared=True, directory=tmp_path)
    assert result[-1].label == "Gallery"
    assert len(result) == capacity
    assert covered_names(result) == frozenset(s.label.lower() for s in slots[:-1])
    if not remaining:
        assert result == slots
        return
    card = result[-2]
    assert [p.label for p in card.panels] == remaining
    with Image.open(card.path) as im:
        for panel in card.panels:
            l, t, r, b = panel.box
            source = next(s for s in slots if s.label == panel.label)
            assert im.getpixel(((l+r)//2, (t+b)//2))[0] == 30 * source.index
    rerouted = reindex_slots(result, [card.path, result[-1].path])
    prompt = render_reference_binding(rerouted, family="minimax", lang="en")
    assert f"{remaining[-1]} is shown in panel {len(remaining)} from the left of <Picture 1>" in prompt
    assert "<Picture 2> is the scene" in prompt
    with pytest.raises(ClipReferenceError):
        allocate(slots, capacity, shared=False, directory=tmp_path)
    assert allocate([slots[4]], 1, shared=True, directory=tmp_path)[0].path == slots[4].path


def test_exact_scope_and_role_survive_reversed_extraction():
    source = "Maya wears yellow. In shot 2 she wears blue. Ada is handed the key by Maya."
    facts = [
        dict(property="wardrobe", subject="Maya", value="blue", clause="In shot 2 she wears blue.", first_shot=2, last_shot=2),
        dict(property="wardrobe", subject="Maya", value="yellow", clause="Maya wears yellow."),
        dict(property="action", value="key", clause="Ada is handed the key by Maya.", giver="Ada", recipient="Maya"),
        dict(property="wardrobe", subject="Maya", value="brown", clause="Maya wears yellow."),
    ]
    record = source_record(source, facts)
    assert len(record["facts"]) == 3
    assert record["facts"][-1]["giver"] == "Maya"
    for i, color in enumerate(["yellow", "blue", "yellow"], 1):
        assert [f["value"] for f in shot_facts(record, i) if f["property"] == "wardrobe"] == [color]
    assert _explicit_clip_count_from_prompt("A photoreal one-shot gallery film") == 1


@pytest.mark.parametrize(("backend", "model", "limit", "family"), [
    ("dashscope", "wan3.0-video", 10, "wan"),
    ("modelark", "doubao-seedance-2-5-260628", 30, "seedance"),
])
@pytest.mark.parametrize("excess", [0, 1, 5])
def test_native_clip_overflow_preserves_source_order_and_room(monkeypatch, tmp_path, backend, model, limit, family, excess):
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers import common
    from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import prepare_clip_references
    from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import image_word

    monkeypatch.delenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", raising=False)
    target = media_generation.SlotSettings("", "", model, backend)
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: target)
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    slots = []
    for i in range(limit + excess):
        role = "scene" if i == 1 else "character"
        path = tmp_path / f"{i}.png"
        Image.new("RGB", (480, 512), (i, 20, 40)).save(path)
        slots.append(ReferenceSlot(i + 1, role, f"subject-{i}", path, f"node-{i}"))
    overrides = {"first_frame": None, "reference_images": [str(s.path) for s in slots]}
    cfg = {}
    result = prepare_clip_references(cfg, {}, slots, overrides)
    assert len(result) == limit
    assert result[1] == slots[1]
    assert overrides["reference_images"] == [str(s.path) for s in result]
    identities = []
    for slot in result:
        if slot.panels:
            with Image.open(slot.path) as pixels:
                for number, panel in enumerate(slot.panels, 1):
                    left, top, right, bottom = panel.box
                    i = int(panel.node_id.split("-")[1])
                    assert pixels.getpixel(((left + right)//2, (top + bottom)//2)) == (i, 20, 40)
                    assert f"{panel.label} is shown in panel {number} from the left of {image_word(slot.index, family)}" in render_reference_binding([slot], family=family, lang="en")
                    identities.append(panel.node_id)
        else:
            identities.append(slot.node_id)
    assert identities == [s.node_id for s in slots]
    assert [len(s.panels) for s in result if s.panels] == {0: [], 1: [2], 5: [3, 4]}[excess]
    assert len(cfg["reference_manifest"]) == limit


def test_operator_still_ceiling_can_only_lower_native_limits(monkeypatch):
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "3")
    assert reference_limit("doubao-seedance-2-5-260628", "modelark") == 3
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "100")
    assert reference_limit("wan3.0-video", "dashscope") == 10
    assert reference_limit("wan2.6-i2v", "dashscope") == 0


@pytest.mark.parametrize(("backend", "model"), [
    ("dashscope", "wan2.6-r2v"), ("dashscope", "wan2.7-r2v"),
    ("openrouter", "alibaba/wan-2.7"),
])
def test_single_subject_routes_require_individual_cards(monkeypatch, tmp_path, backend, model):
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers import common
    from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import prepare_clip_references

    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "1")
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: media_generation.SlotSettings("", "", model, backend))
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    slots = [ReferenceSlot(i, "character", name, tmp_path / name) for i, name in enumerate(("Ada", "Maya"), 1)]
    overrides = {"first_frame": None, "reference_images": [str(s.path) for s in slots]}
    with pytest.raises(ClipReferenceError, match="one character per reference"):
        prepare_clip_references({}, {}, slots, overrides)
    assert overrides["reference_images"] == [str(s.path) for s in slots]


@pytest.mark.parametrize("resolution", ["480P", "720P", "1080P"])
def test_native_overflow_routes_keep_selected_resolution(resolution):
    from jiuwenswarm.agents.harness.common.tools.gen_toolkits import VideoRequest, _dashscope_video_body
    from jiuwenswarm.server.runtime.designer.media_settings import video_settings
    from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import capacity_for_model

    graph = {"metadata": {"video_settings": {"resolution": resolution}}}
    for backend, model in [("dashscope", "wan3.0-video"), ("modelark", "doubao-seedance-2-5-260628")]:
        assert video_settings(graph, capacity_for_model(model, backend)).resolution == resolution
    req = VideoRequest(prompt="Shot", aspect_ratio="16:9", resolution=resolution, duration_seconds=4,
                       reference_image_uris=("https://example.invalid/card.png",))
    assert _dashscope_video_body("wan3.0-video", req, None)["parameters"]["resolution"] == resolution


def test_wan_motion_consumes_one_of_five_references():
    from jiuwenswarm.agents.harness.common.tools.gen_toolkits import VideoRequest, _dashscope_video_body

    req = VideoRequest(prompt="film", aspect_ratio="16:9", resolution="720p", duration_seconds=5,
                       reference_image_uris=("a", "b", "c", "room"), reference_file_path="cut.mp4")
    legacy = _dashscope_video_body("wan2.6-r2v-flash", req, "oss://bucket/cut.mp4")
    assert legacy["input"]["reference_urls"] == ["a", "b", "c", "room", "oss://bucket/cut.mp4"]
    modern = _dashscope_video_body("wan3.0-video", req, "oss://bucket/cut.mp4")
    assert modern["input"]["media"][-1] == {"type": "reference_video", "url": "oss://bucket/cut.mp4"}


async def test_sender_refuses_lost_binding_before_submit(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.designer import media_generation as mg

    target = mg.gen_toolkits.GenerationTarget("dashscope", "test", "https://example.invalid", "wan2.6-r2v")
    monkeypatch.setattr(mg, "_target", lambda *_: target)
    image = tmp_path / "a.png"
    Image.new("RGB", (32, 32)).save(image)
    for images in [(str(image), str(tmp_path / "missing.png")), (str(image), str(image))]:
        req = mg.DesignerVideoRequest("film", "16:9", "720p", reference_images=images)
        assert "image numbers" in (await mg.generate_video(req))["error"]
    req = mg.DesignerVideoRequest("film", "16:9", "720p", reference_images=tuple(f"https://example.invalid/{i}.png" for i in range(5)), reference_file="cut.mp4")
    assert "5 total" in (await mg.generate_video(req))["error"]


def test_replay_uses_original_bytes_and_validates_route(tmp_path):
    import base64
    from pathlib import Path
    from jiuwenswarm.server.runtime.designer.pipeline.request_snapshot import restore, snapshot

    data = b"original image"
    uri = "data:image/png;base64," + base64.b64encode(data).decode()
    evidence = dict(endpoint_id="x", model="MiniMax-H3", backend="minimax", prompt="original prompt",
                    ratio="16:9", resolution="768p", duration=5, generate_audio=False, reference_mode=True)
    key = snapshot(tmp_path, evidence, (uri,), None, None)
    replay = restore(tmp_path, key, "x", "MiniMax-H3", "minimax")
    asset = Path(replay["reference_images"][0])
    assert asset.read_bytes() == data
    assert replay["prompt"] == evidence["prompt"]
    with pytest.raises(ValueError, match="endpoint"):
        restore(tmp_path, key, "other", "MiniMax-H3", "minimax")
    asset.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="changed"):
        restore(tmp_path, key, "x", "MiniMax-H3", "minimax")


def test_shot_revision_ignores_layout_but_detects_replaced_card():
    from jiuwenswarm.server.runtime.designer.pipeline.shot_revision import current_attempt, fingerprint

    card = {"id": "c", "config": {"character_ids": ["maya"]}, "output_ref": {"uri": "first"}}
    clip = {"id": "v", "config": {"clip_index": 1, "on_screen": ["maya"]}}
    graph = {"nodes": [card, clip], "edges": [{"source": "c", "target": "v"}]}
    attempt = {"id": "first", "dependencies": fingerprint(graph, "v")}
    clip["config"]["selected_media_attempt"] = attempt
    card["layout"] = {"x": 900}
    assert current_attempt(graph, "v", attempt)
    card["output_ref"] = {"uri": "second"}
    assert not current_attempt(graph, "v", attempt)


def test_card_edit_with_the_same_length_and_timestamp_invalidates_the_shot(tmp_path):
    import os
    from jiuwenswarm.server.runtime.designer.pipeline.shot_revision import fingerprint

    card = tmp_path/"card.png"
    card.write_bytes(b"old pixels")
    original = card.stat()
    graph = {"nodes": [{"id": "a", "output_ref": {"uri": card.as_uri()}}, {"id": "v"}],
             "edges": [{"source": "a", "target": "v"}]}
    first = fingerprint(graph, "v")
    card.write_bytes(b"new pixels")
    os.utime(card, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert fingerprint(graph, "v") != first


def test_one_slot_all_cast_and_zero_slots_with_required_room(tmp_path):
    slots = []
    for name in ("Ada", "Maya", "Ivan", "Room"):
        file = tmp_path / (name + ".png")
        Image.new("RGB", (500, 500), "white" if name == "Room" else "red").save(file)
        slots.append(ReferenceSlot(len(slots) + 1, "scene" if name == "Room" else "character", name, file, name))
    shared, room = allocate(slots, 2, shared=True, directory=tmp_path)
    assert [p.label for p in shared.panels] == ["Ada", "Maya", "Ivan"]
    assert room.path == slots[-1].path
    with pytest.raises(ClipReferenceError, match="0 cast slots"):
        allocate(slots, 1, shared=True, directory=tmp_path)


def test_overflow_fails_before_dispatch_when_the_last_panels_would_be_illegible(tmp_path):
    cast = [ReferenceSlot(i, "character", str(i), tmp_path / f"{i}.png") for i in range(1, 10)]
    with pytest.raises(ClipReferenceError, match="cannot fit legibly"):
        allocate(cast, 2, shared=True, directory=tmp_path)
    for s in cast[:2]:
        Image.new("RGB", (100, 110)).save(s.path)
    with pytest.raises(ClipReferenceError, match="too small to share"):
        allocate(cast[:2], 1, shared=True, directory=tmp_path)


@pytest.mark.asyncio
async def test_unanchored_inference_cannot_displace_a_valid_user_fact(monkeypatch):
    from jiuwenswarm.server.runtime.designer import orchestration
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import reconcile_source_analysis

    source = "Maya wears yellow."
    valid = dict(property="wardrobe", subject="Maya", value="yellow", clause=source)
    invented = dict(valid, value="brown")
    calls = []

    async def review(**kwargs):
        calls.append(kwargs["phase"])
        return {"source_requirements": [valid, invented], "non_actor_ids": ["coat"]}

    monkeypatch.setattr(orchestration, "_model_json_object", review)
    analysis = {"characters": [{"id": "maya"}, {"id": "coat"}]}
    await reconcile_source_analysis(source, analysis)
    record = analysis["source_requirements"]
    assert len(calls) == 2
    assert [(f["value"], f["message_index"]) for f in record["facts"]] == [("yellow", 0)]
    assert record["unresolved"] == [invented]
    assert record["cast_ids"] == ["maya"]


def test_old_completion_is_kept_in_history_after_new_attempt(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.designer import graph_store
    from jiuwenswarm.server.runtime.designer.pipeline.shot_revision import begin_attempt, finish_attempt
    from .test_clip_handler import _graph

    monkeypatch.setattr(graph_store, "_graphs_dir", lambda: tmp_path)
    store = graph_store.DesignerGraphStore
    graph = store.save_graph(_graph())
    node = graph["nodes"][-1]
    first, second = {}, {}
    begin_attempt(graph, node, first)
    begin_attempt(graph, node, second)
    latest, stale = {"uri": "https://example.invalid/new.mp4", "kind": "video"}, {"uri": "https://example.invalid/old.mp4", "kind": "video"}
    finish_attempt(graph, node, second, latest)
    for _ in range(2):
        with pytest.raises(ValueError, match="history"):
            finish_attempt(graph, node, first, stale)
    stored = store.get_graph(graph["graph_id"])["nodes"][-1]
    assert stored["output_ref"]["uri"] == latest["uri"]
    assert len(stored["config"]["superseded_media"]) == 1


def test_member_cannot_drop_later_beats_of_the_rotunda_shot():
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks

    clause = "Maya holds up a silver disk."
    action = "0–1.5秒 everyone stands still; 1.5–3.5秒 Maya raises the disk; 3.5–5秒 hold."
    cfg = {"role": "clip", "clip_index": 1, "timeline": "0-5s", "clip_action": action}
    fact = {"clause": clause, "value": "holds up a silver disk", "property": "action",
            "subject": "Maya", "first_shot": 1, "last_shot": 1}
    graph = {"metadata": {"script_analysis": {"source_requirements": source_record(clause, [fact])}}}
    prompt = apply_wan_call_locks("0–1.5秒 everyone stands still.", cfg=cfg, graph=graph, clip_index=1)
    assert action in prompt and clause in prompt


def test_literal_attachment_order_beats_cast_creation_and_screen_order(tmp_path):
    from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import source_ordered_slots

    source = "Make the original cards in this order: Ivan bald, June red, Ken orange, Maya yellow. Place Maya on screen left."
    graph = {"metadata": {"script_analysis": {"source_requirements": {"source": source}}}}
    slots = [ReferenceSlot(i, "character", name, tmp_path/name, name)
             for i, name in enumerate(("Ivan", "Ken", "June", "Maya"), 1)]
    slots.append(ReferenceSlot(5, "scene", "Hall", tmp_path/"Hall", "Hall"))
    assert [s.label for s in source_ordered_slots(slots, graph, 1)] == ["Ivan", "June", "Ken", "Maya", "Hall"]


def test_native_wan27_uses_typed_media_for_mixed_references():
    from jiuwenswarm.agents.harness.common.tools.gen_toolkits import VideoRequest, _dashscope_video_body

    request = VideoRequest(prompt="Maya", aspect_ratio="16:9", resolution="720p", duration_seconds=5,
                           reference_image_uris=["actor", "room"], reference_file_path="before.mp4")
    body = _dashscope_video_body("wan2.7-r2v", request, "uploaded-clip")
    assert body["input"]["media"] == [
        {"type": "reference_image", "url": "actor"}, {"type": "reference_image", "url": "room"},
        {"type": "reference_video", "url": "uploaded-clip"}]
    assert body["parameters"]["ratio"] == "16:9"


def test_wan26_single_storyboard_clip_preserves_shot_and_audio_options():
    from jiuwenswarm.agents.harness.common.tools.gen_toolkits import VideoRequest, _dashscope_video_body
    from jiuwenswarm.server.runtime.designer.pipeline.model_capacity import capacity_for_model

    model = "wan2.6-r2v-flash"
    cap = capacity_for_model(model)
    assert (cap.min_sec, cap.max_sec, cap.max_reference_images) == (2, 10, 5)
    req = VideoRequest("One continuous shot", "16:9", "720p", 5, reference_image_uris=("actor",),
                       storyboard_shot=True, generate_audio=True)
    params = _dashscope_video_body(model, req, None)["parameters"]
    assert params["shot_type"] == "single" and params["audio"] is True


@pytest.mark.asyncio
async def test_sampled_vision_cannot_certify_a_voice_or_an_unsampled_time(tmp_path, monkeypatch):
    import json
    from jiuwenswarm.server.runtime.designer import capabilities
    from jiuwenswarm.server.runtime.designer.pipeline import render_observation as observation

    monkeypatch.delenv("DESIGNER_OBSERVE_TRANSCRIPTS", raising=False)
    monkeypatch.setattr(capabilities, "_vision_backend_configured", lambda: {"available": True})
    monkeypatch.setattr(observation, "_sample", lambda *args: (tmp_path/"contact.jpg", [0.15, 2.5, 4.7]))

    async def review(_, question):
        facts = json.loads(question.split("Requirements: ")[1].split("\nStoryboard:")[0])
        return json.dumps({k: {"status": "contradicted", "time": 4.6 if f["property"] == "place" else 2.5,
                               "evidence": "Torso visible by the door."} for k, f in facts.items()})

    monkeypatch.setattr(capabilities, "inspect_image_for_rating", review)
    cfg = {"continuity_requirements": [{"property": p} for p in ("visibility", "place", "speech")]}
    result = await observation.observe_clip(tmp_path/"clip.mp4", cfg, 5, [])
    assert [r["status"] for r in result["requirements"].values()] == ["contradicted", "unverified", "unverified"]
