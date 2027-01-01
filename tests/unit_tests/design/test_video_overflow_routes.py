# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise cast overflow through Designer and the actual provider request serializers, offline."""
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from jiuwenswarm.agents.harness.common.tools import gen_toolkits as toolkit, vllm_omni_gen
from jiuwenswarm.server.runtime.designer.pipeline.video_limits import OPENROUTER, video_limits
from jiuwenswarm.server.runtime.designer import media_generation
from jiuwenswarm.server.runtime.designer.handlers import common
from jiuwenswarm.server.runtime.designer.pipeline.reference_allocation import prepare_clip_references
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    ClipReferenceError, ReferenceSlot, image_word, render_reference_binding,
)
from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import active_video_family
from jiuwenswarm.server.runtime.designer.pipeline import video_prompt_practice


# Expectations are independent of the capability being tested.
ROUTER_PACKED = {
    "bytedance/seedance-2.0", "bytedance/seedance-2.0-mini", "bytedance/seedance-2.0-fast",
    "bytedance/seedance-2.5", "alibaba/wan-3.0", "alibaba/happyhorse-1.0", "alibaba/happyhorse-1.1",
    "minimax/hailuo-3", "x-ai/grok-imagine-video",
}
ROUTES = [
    ("openrouter", model, "pack" if model in ROUTER_PACKED else "single" if model == "alibaba/wan-2.7" else "none")
    for model in sorted(OPENROUTER)
]
ROUTES += [
    ("minimax", model, "pack") for model in ("MiniMax-H3", "MiniMax-H3-Lite", "MiniMax-H3-Highspeed")
] + [
    ("modelark", model, "pack") for model in (
        "doubao-seedance-2-5-260628", "dreamina-seedance-2-5-260628", "doubao-seedance-2-5-flash-261115",
        "doubao-seedance-2-0", "doubao-seedance-2-0-fast", "doubao-seedance-2-0-mini",
    )
] + [
    ("dashscope", model, "single") for model in ("wan2.6-r2v", "wan2.6-r2v-flash", "wan2.7-r2v")
] + [
    ("dashscope", f"wan{version}-{mode}", "none") for version in ("2.1", "2.2", "2.5", "2.6", "2.7")
    for mode in ("t2v", "i2v")
] + [
    ("minimax", "MiniMax-H3-Max", "none"), ("minimax", "MiniMax-Hailuo-2.3", "none"),
    ("modelark", "doubao-seedance-1-5-pro", "none"),
    ("dashscope", "wan3.0-video", "pack"), ("dashscope", "wan3.0-video-prime", "pack"),
    ("vllm-omni", "MiniMaxAI/MiniMax-H3", "pack"), ("vllm-omni", "MiniMax-H3-Ref2VA", "pack"),
    ("vllm-omni", "MiniMax-H3-Max", "none"), ("vllm-omni", "MiniMax-H3/FL2VA", "none"),
    ("vllm-omni", "MiniMax-H3/T2VA", "none"), ("vllm-omni", "unknown", "none"),
    ("openrouter", "unknown/model", "none"),
]


def test_image_slots_alone_do_not_enable_multi_subject_packing():
    from dataclasses import replace
    from jiuwenswarm.server.runtime.designer.pipeline.video_limits import VideoLimits

    route = VideoLimits((5,), 4, 0, 2000)
    assert not route.supports_character_panels
    packed = replace(route, shared_subject_images=True)
    assert packed.supports_character_panels
    assert not replace(packed, single_subject_images=True).supports_character_panels
    assert not replace(packed, images=0).supports_character_panels


def test_every_static_picker_route_has_an_overflow_case():
    source = Path("jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/generationModels.ts").read_text(
        encoding="utf-8"
    )
    covered = {(backend, model) for backend, model, _ in ROUTES}
    for backend in ("openrouter", "minimax", "modelark", "dashscope", "vllm-omni"):
        section = source.split(f"const {backend.upper().replace('-', '_')}_MODELS:", 1)[1]
        menu = section.split("video_gen: [", 1)[1].split("]", 1)[0]
        models = menu.split("'")[1::2]
        assert models and {(backend, model) for model in models} <= covered


class RecordedSubmission(Exception):
    """Stop at the mocked HTTP boundary before any task creation or polling."""


@pytest.mark.parametrize("configured", ["", "local-production"])
def test_self_hosted_discovery_precedes_binding(monkeypatch, tmp_path, configured):
    settings = media_generation.SlotSettings("", "http://localhost/v1", configured, "vllm-omni")
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: settings)
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "1")
    monkeypatch.setattr(vllm_omni_gen, "fetch_served_model_id", lambda *_: "MiniMaxAI/MiniMax-H3")
    slots = []
    for i, name in enumerate(("Ivan", "Maya"), 1):
        path = tmp_path / (name + ".png")
        Image.new("RGB", (480, 480), (i, 2, 3)).save(path)
        slots.append(ReferenceSlot(i, "character", name, path, name))
    cfg = {"on_screen": ["Ivan", "Maya"]}
    overrides = {"reference_images": [str(s.path) for s in slots], "first_frame": None}
    result = prepare_clip_references(cfg, {}, slots, overrides)
    assert overrides["model"] == "MiniMaxAI/MiniMax-H3"
    assert [p.label for p in result[0].panels] == ["Ivan", "Maya"]
    draft = video_prompt_practice.compose_practice_prompt(cfg=cfg, graph={}, action="Maya moves.", slots=result)
    assert "<Picture 1>" in draft


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_turnaround_instructions_bind_each_panel_and_preserve_group_plate(tmp_path, monkeypatch, lang):
    settings = media_generation.SlotSettings("", "", "wan3.0-video", "dashscope")
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: settings)
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    monkeypatch.setattr(video_prompt_practice, "current_content_language", lambda: lang)
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", "3")
    names = ["Crowd", "Ivan", "Maya", "Hall"]
    slots = []
    nodes = []
    for i, name in enumerate(names, 1):
        role = "scene" if name == "Hall" else "character"
        path = tmp_path / (name + ".png")
        Image.new("RGB", (480, 480), (i, 8, 24)).save(path)
        slots.append(ReferenceSlot(i, role, name, path, name))
        nodes.append({"id": name, "type": "image", "config": {"role": role, "character_name": name,
                      "character_ids": [name], "cast_form": "group" if name == "Crowd" else "single"}})
    graph = {"nodes": nodes}
    resolved = prepare_clip_references({}, graph, slots, {"first_frame": None, "reference_images": [str(s.path) for s in slots]})
    assert resolved[0] == slots[0] and resolved[-1].path == slots[-1].path
    assert [p.label for p in resolved[1].panels] == ["Ivan", "Maya"]
    draft = video_prompt_practice.compose_practice_prompt(cfg={"on_screen": ["Ivan", "Maya"]}, graph=graph,
                                                         action="Maya raises the lantern.", model=settings.model, slots=resolved)
    marker = "各格内的不同视图" if lang == "zh" else "each identifies one subject"
    turnaround_line = next(line for line in draft.splitlines() if marker in line)
    for number in (1, 2):
        word = f"Image 2从左到右第{number}格" if lang == "zh" else f"panel {number} from the left of Image 2"
        assert word in turnaround_line


@pytest.mark.asyncio
@pytest.mark.parametrize(("backend", "model", "behavior"), ROUTES)
async def test_overflow_to_wire(monkeypatch, tmp_path, backend, model, behavior):
    monkeypatch.delenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", raising=False)
    limits = video_limits(model, backend)
    target = toolkit.GenerationTarget(backend, "test", "https://ark.cn-beijing.volces.com/api/v3", model)
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: media_generation.SlotSettings(
        target.api_key, target.api_base, model, backend))
    monkeypatch.setattr(media_generation, "_target", lambda *_: target)
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    wire = []

    async def send(_client, request, **kwargs):
        assert request.method == "POST"
        wire.append(json.loads(request.content))
        raise RecordedSubmission

    def multipart(method, url, **kwargs):
        assert method == "POST"
        wire.append(kwargs)
        raise RecordedSubmission

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(vllm_omni_gen, "fetch_served_model_id", lambda *_: model)
    monkeypatch.setattr(vllm_omni_gen, "_http_request", multipart)
    # A late pair plus a separate room must share the last available cast slot.
    originals = []
    for i in range(limits.images + 1):
        path = tmp_path / f"{i}.png"
        Image.new("RGB", (450, 450), (i, 12, 34)).save(path)
        role = "scene" if i == limits.images and i > 0 else "character"
        originals.append(ReferenceSlot(i + 1, role, f"Actor-{i}" if role == "character" else "Hall", path, f"node-{i}"))
    paths = [str(s.path) for s in originals]
    overrides = {"reference_images": paths, "first_frame": None}
    cfg = {}
    if behavior != "pack":
        message = "one character per reference" if behavior == "single" else "No ordinary still-reference capacity"
        with pytest.raises(ClipReferenceError) as error:
            prepare_clip_references(cfg, {}, originals, overrides)
        assert message in str(error.value)
        assert overrides["reference_images"] == paths and "reference_manifest" not in cfg
        assert wire == []
        if behavior == "none":
            request = media_generation.DesignerVideoRequest("shot", "16:9", "720p", limits.durations[0],
                                                           reference_images=(str(originals[0].path),))
            assert "No ordinary still-reference capacity" in (await media_generation.generate_video(request))["error"]
            assert wire == []
            return
        # Single-subject modes must still dispatch individual cards at their limit.
        originals.pop(-2)
        overrides["reference_images"] = [str(s.path) for s in originals]
    slots = prepare_clip_references(cfg, {}, originals, overrides)
    assert len(slots) == limits.images
    assert [str(s.path) for s in slots] == overrides["reference_images"]
    assert slots[-1].role == "scene" and slots[-1].path == originals[-1].path
    family = active_video_family(model)
    prompt = render_reference_binding(slots, family=family, lang="en")
    if behavior == "pack":
        shared = slots[-2]
        assert [p.node_id for p in shared.panels] == [s.node_id for s in originals[-3:-1]]
        assert "same individual" in prompt
        for i, source in enumerate(originals[-3:-1], 1):
            assert f"{source.label} is shown in panel {i} from the left of {image_word(shared.index, family)}" in prompt
    else:
        assert all(not s.panels for s in slots)
    refs = tuple(media_generation.image_uri(s.path) for s in slots)
    request = media_generation.DesignerVideoRequest(prompt, "16:9", "720p", limits.durations[0],
                                                   reference_images=tuple(overrides["reference_images"]),
                                                   reference_mode=True, capture_request=True)
    with pytest.raises(RecordedSubmission):
        await media_generation.generate_video(request)
    body, = wire
    if backend == "vllm-omni":
        assert body["data"]["prompt"] == prompt
        assert [part[1][1] for part in body["files"]] == [s.path.read_bytes() for s in slots]
    elif backend == "openrouter":
        assert body["prompt"] == prompt
        assert [r["image_url"]["url"] for r in body["input_references"]] == list(refs)
    elif backend == "dashscope":
        inputs = body["input"]
        assert inputs["prompt"] == prompt
        if model.startswith("wan3."):
            assert body["parameters"]["prompt_extend"] is False
        else:
            assert "prompt_extend" not in body["parameters"]
        urls = inputs.get("reference_urls") or [r["url"] for r in inputs["media"] if r["type"] == "reference_image"]
        assert urls == list(refs)
    else:
        assert body["content"][0]["text"] == prompt
        assert [r["image_url"]["url"] for r in body["content"] if r.get("role") == "reference_image"] == list(refs)


@pytest.mark.parametrize("size, partial, action", [
    (5, False, "turns toward the coast"),
    (7, True, "waves to the pilot"),
    (10, False, "rings the bell"),
    (10, True, "passes a parcel"),
])
def test_featured_pair_keeps_independent_slots_and_visible_count(monkeypatch, tmp_path, size, partial, action):
    settings = media_generation.SlotSettings("", "", "wan3.0-video", "dashscope")
    monkeypatch.setattr(media_generation, "slot_settings", lambda _: settings)
    monkeypatch.setattr(common, "canvas_output_dir", lambda _: tmp_path)
    monkeypatch.setattr(video_prompt_practice, "current_content_language", lambda: "en")
    monkeypatch.setenv("VIDEO_GEN_MAX_REFERENCE_IMAGES", str(size))
    ids = [f"actor_{i}" for i in range(size)]
    names = [f"Performer {i + 1}" for i in range(size)]
    lead, partner = ids[-2:]
    people = [{"id": cid, "name": name} for cid, name in zip(ids, names)]
    nodes = [{"id": cid, "config": {"character_ids": [cid]}} for cid in ids]
    graph = {"metadata": {"script_analysis": {"characters": people}}, "nodes": nodes}
    states = {cid: {"mark_index": i} for i, cid in enumerate(ids, 1)}
    shown = ids[:-1] if partial else ids
    cfg = {"clip_index": 1, "on_screen": shown, "character_ids": shown, "cast_states": states,
           "occupancy": {"must_appear": shown, "featured": [lead] if partial else [lead, partner]},
           "start_state": {"prop_owners": {"dial": lead}, "prop_hands": {"dial": f"{lead} right hand"},
                           "prop_states": {"dial": "face toward camera"}},
           "cast_actions": {lead: action}}
    if partial:
        cfg["occupancy"]["partial"] = [partner]
        states[partner] = {"presence": "partial", "visible_parts": "left hand",
                           "wardrobe_override": "wool glove", "excluded_parts": "head, torso"}
    slots = []
    for i, name in enumerate(names + ["Room"]):
        path = tmp_path / f"{i}.png"
        dimensions = (1536, 384) if size == 5 else (1400, 800)
        Image.new("RGB", dimensions, (i, 5, 7)).save(path)
        slots.append(ReferenceSlot(i + 1, "character" if i < size else "scene", name, path,
                                   ids[i] if i < size else "room"))
    delivery = {"reference_images": [str(s.path) for s in slots], "first_frame": None}
    result = prepare_clip_references(cfg, graph, slots, delivery)
    assert len(result) == size and cfg["submitted_character_node_order"] == ids
    assert [s.label for s in result[-3:]] == names[-2:] + ["Room"]
    assert [p.label for p in result[-4].panels] == names[-4:-2]
    left, right = result[-4].panels
    assert left.box[2] <= right.box[0]
    with Image.open(result[-4].path) as card:
        if size == 5:
            assert left.box[3] - left.box[1] == 192
        else:
            assert left.box[2] < right.box[0]
            assert card.getpixel((card.width // 2, card.height // 2)) == (128, 128, 128)
        for i, panel in enumerate([left, right], size - 4):
            x, y, end_x, end_y = panel.box
            assert card.getpixel(((x + end_x) // 2, (y + end_y) // 2)) == (i, 5, 7)
    assert delivery["reference_images"][-3:] == [str(s.path) for s in slots[-3:]]
    prompt = video_prompt_practice.compose_practice_prompt(cfg=cfg, graph=graph, action="Stay in place.", slots=result)
    assert f"exactly {len(shown)} distinct people" in prompt
    assert f"dial (face toward camera): {names[-2]} Image {size - 2} right hand" in prompt
    assert lead not in prompt
    assert f"Image {size - 3} shows 2 different people together" in prompt
    assert f"{names[-2]} (Image {size - 2}) {action}" in prompt
    if partial:
        assert f"{names[-1]} (Image {size - 1}) stays outside" in prompt
        assert "left hand. Visible wardrobe: wool glove" in prompt
        assert "Keep these out of view throughout: head, torso" in prompt
    else:
        assert f"{size}. {names[-1]} (Image {size - 1}" in prompt


@pytest.mark.parametrize("model,token", [("wan3.0-video", "Image 2"), ("doubao-seedance-2-5-260628", "@Image 2")])
@pytest.mark.parametrize("selection", [[], ["marking"]])
def test_numbered_shot_leads_with_camera_and_retains_partial_identity(monkeypatch, model, token, selection):
    monkeypatch.setattr(video_prompt_practice, "current_content_language", lambda: "en")
    people = [{"id": "a", "name": "Ari"}, {"id": "b", "name": "Jo", "identity_attrs": {
        "complexion": "olive tone", "marking": "star tattoo", "hair": "silver curls", "wardrobe": "old uniform"}}]
    graph = {"metadata": {"script_analysis": {"characters": people}}}
    slots = [ReferenceSlot(i, "character", person["name"], Path(person["id"]), person["id"])
             for i, person in enumerate(people, 1)]
    pose = "Arms overhead"
    cfg = {"clip_index": 2, "on_screen": ["a"], "offscreen": ["b"], "occupancy": {"partial": ["b"]},
           "cast_states": {"a": {"mark_index": 1}, "b": {"presence": "partial", "visible_parts": "wrist",
                           "visible_identity_attributes": selection, "excluded_parts": "head"}},
           "start_state": {"pose": pose, "prop_owners": {"badge": "a"}},
           "pose_holds": [f"Opening hold: {pose}."],
           "state_beats": [{"time": "0s", "prop_owners": {"badge": "a"}},
                           {"time": "2s", "prop_owners": {"badge": "b"}}]}
    text = video_prompt_practice.compose_practice_prompt(
        cfg=cfg, graph=graph, action="Pass the badge.", slots=slots, model=model, camera="Tracked profile.")
    assert text.index("Tracked profile") < text.index(pose) < text.index("badge: Ari") < text.index("Pass the badge")
    assert text.count(pose) == text.count("badge: Ari") == 1
    assert "badge: Jo" in text and f"Jo in {token}" in text and "olive tone" in text
    assert ("star tattoo" in text) == bool(selection)
    assert "silver curls" not in text and "old uniform" not in text
