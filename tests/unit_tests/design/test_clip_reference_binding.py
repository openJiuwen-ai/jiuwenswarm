# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.handlers.clip import collect_clip_reference_slots
from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
from jiuwenswarm.server.runtime.designer.pipeline.reference_binding import (
    REFERENCE_BINDING_KEY,
    ClipReferenceError,
    ReferenceSlot,
    append_reference_binding,
    reindex_slots,
)


def _image_ref(path: Path) -> dict[str, str]:
    return {"kind": "image", "uri": path.resolve().as_uri(), "mime_type": "image/png"}


def _wired_clip_graph(character: Path, scene: Path | None) -> dict:
    scene_node: dict = {
        "id": "n_scene_1",
        "type": "image",
        "label": "Scene 1",
        "config": {
            "role": "scene",
            "setting_id": "set_1",
            "scene_specs": {"scene_name": "the old library"},
        },
    }
    if scene is not None:
        scene_node["output_ref"] = _image_ref(scene)
    return {
        "nodes": [
            {
                "id": "n_character_1",
                "type": "image",
                "label": "Character 1",
                "config": {"role": "character", "character_name": "Ada"},
                "output_ref": _image_ref(character),
            },
            scene_node,
            {
                "id": "n_clip_1",
                "type": "video",
                "config": {"role": "clip", "clip_index": 1, "setting_id": "set_1", "on_screen": ["Ada"]},
            },
        ],
        "edges": [
            {"id": "e_char", "source": "n_character_1", "target": "n_clip_1", "kind": "data"},
            {"id": "e_scene", "source": "n_scene_1", "target": "n_clip_1", "kind": "data"},
        ],
    }


def _ctx(graph: dict) -> NodeExecutionContext:
    states = {
        node["id"]: {"status": "completed", "output_ref": node["output_ref"]}
        for node in graph["nodes"]
        if "output_ref" in node
    }
    return NodeExecutionContext(graph=graph, run_id="run_1", node_id="n_clip_1", run={"node_states": states})


def test_slots_follow_attach_order_with_cast_and_scene_labels(tmp_path: Path) -> None:
    character = tmp_path / "ada.png"
    scene = tmp_path / "library.png"
    character.write_bytes(b"img")
    scene.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)

    slots = collect_clip_reference_slots(_ctx(graph), 1, graph["nodes"][2])

    assert [(s.index, s.role, s.label) for s in slots] == [
        (1, "character", "Ada"),
        (2, "scene", "the old library"),
    ]


def test_user_upload_is_an_extra_reference_on_the_text_clip(tmp_path: Path) -> None:
    character = tmp_path / "ada.png"
    scene = tmp_path / "library.png"
    upload = tmp_path / "couple.png"
    for path in (character, scene, upload):
        path.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)
    graph["metadata"] = {
        "user_references": [
            {
                "kind": "image",
                "role": "reference",
                "path": str(upload),
                "filename": "couple.png",
            }
        ]
    }

    slots = collect_clip_reference_slots(_ctx(graph), 1, graph["nodes"][2])

    assert [(slot.role, slot.path.name) for slot in slots] == [
        ("character", "ada.png"),
        ("upload", "couple.png"),
        ("scene", "library.png"),
    ]


def test_wired_scene_without_image_stops_the_clip(tmp_path: Path) -> None:
    character = tmp_path / "ada.png"
    character.write_bytes(b"img")
    graph = _wired_clip_graph(character, None)

    with pytest.raises(ClipReferenceError, match="n_scene_1"):
        collect_clip_reference_slots(_ctx(graph), 1, graph["nodes"][2])


def test_declared_scene_without_image_stops_the_clip(tmp_path: Path) -> None:
    character = tmp_path / "ada.png"
    character.write_bytes(b"img")
    graph = _wired_clip_graph(character, None)
    graph["edges"] = []
    graph["nodes"][2]["config"]["scene_node_id"] = "n_scene_1"

    with pytest.raises(ClipReferenceError, match="n_scene_1"):
        collect_clip_reference_slots(_ctx(graph), 1, graph["nodes"][2])


def test_several_scenes_without_relation_bind_no_scene(tmp_path: Path) -> None:
    character = tmp_path / "ada.png"
    scene = tmp_path / "library.png"
    other = tmp_path / "street.png"
    for path in (character, scene, other):
        path.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)
    graph["edges"] = []
    graph["nodes"][2]["config"].pop("setting_id")
    graph["nodes"].append(
        {
            "id": "n_scene_2",
            "type": "image",
            "config": {"role": "scene", "setting_id": "set_2"},
            "output_ref": _image_ref(other),
        }
    )

    slots = collect_clip_reference_slots(_ctx(graph), 1, graph["nodes"][2])

    assert all(slot.role != "scene" for slot in slots)


def test_binding_is_appended_once_and_replaced_on_resend(tmp_path: Path) -> None:
    cfg: dict = {}
    slots = [
        ReferenceSlot(1, "character", "Ada", tmp_path / "ada.png"),
        ReferenceSlot(2, "scene", "the old library", tmp_path / "library.png"),
    ]
    first = append_reference_binding("Ada reads by the window.", slots, cfg=cfg, family="wan", lang="en")
    assert first.endswith("Image 2 is the scene: the old library.")

    resent = append_reference_binding(first, slots[1:], cfg=cfg, family="wan", lang="en")
    assert resent.count("is the scene") == 1
    assert "identity reference for Ada" not in resent
    assert cfg[REFERENCE_BINDING_KEY] == "Image 2 is the scene: the old library."


def test_reindex_binds_restored_files_as_connected_references(tmp_path: Path) -> None:
    ada = tmp_path / "ada.png"
    extra = tmp_path / "restored.png"
    slots = [ReferenceSlot(1, "character", "Ada", ada)]

    out = reindex_slots(slots, [str(extra), str(ada)])

    assert [(s.index, s.role, s.label) for s in out] == [(1, "other", "restored"), (2, "character", "Ada")]


def test_reindex_matches_file_uri_to_the_known_slot(tmp_path: Path) -> None:
    scene = (tmp_path / "library.png").resolve()
    slots = [ReferenceSlot(1, "scene", "the old library", scene)]

    out = reindex_slots(slots, [scene.as_uri()])

    assert [(slot.index, slot.role, slot.label, slot.path) for slot in out] == [
        (1, "scene", "the old library", scene)
    ]


def test_rewrite_with_slots_numbers_cast_and_never_invents_a_room(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        compose_practice_prompt,
    )

    cfg = {
        "cast_names": ["Ada"],
        "on_screen": ["Ada"],
        "clip_action": "Ada reads by the window.",
        "costume_lock": "Ada: green cardigan",
        "style_lock": {"look": "photoreal cinematic"},
    }
    slots = [
        ReferenceSlot(1, "character", "Ada", tmp_path / "ada.png"),
        ReferenceSlot(2, "scene", "the old library", tmp_path / "library.png"),
    ]

    text = compose_practice_prompt(cfg=cfg, graph={}, action=cfg["clip_action"], slots=slots)

    assert "Ada from Image 1" in text
    assert "in the scene from Image 2" in text
    assert "empty room" not in text.lower()


def test_rewrite_without_scene_slot_does_not_reference_a_scene_image(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        compose_practice_prompt,
    )

    cfg = {"cast_names": ["Ada"], "on_screen": ["Ada"], "clip_action": "Ada waves."}
    slots = [ReferenceSlot(1, "character", "Ada", tmp_path / "ada.png")]

    text = compose_practice_prompt(cfg=cfg, graph={}, action="Ada waves.", slots=slots)

    assert "Image 2" not in text
    assert "empty room" not in text.lower()


def test_call_locks_append_binding_from_attached_slots(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks

    cfg = {"cast_names": ["Ada"], "on_screen": ["Ada"], "clip_action": "Ada reads by the window."}
    slots = [
        ReferenceSlot(1, "character", "Ada", tmp_path / "ada.png"),
        ReferenceSlot(2, "scene", "the old library", tmp_path / "library.png"),
    ]

    text = apply_wan_call_locks("Ada reads by the window.", cfg=cfg, graph={}, clip_index=1, slots=slots)

    assert text.endswith("Image 2 is the scene: the old library.")
    assert cfg["last_wan_prompt"] == text
    again = apply_wan_call_locks(text, cfg=cfg, graph={}, clip_index=1, slots=slots)
    assert again.count("Image 2 is the scene") == 1


def test_reference_led_call_gets_actual_appended_binding(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.wan_call_locks import apply_wan_call_locks

    cfg = {"reference_call_mode": "r2v", "clip_action": "Ada waves."}
    slots = [ReferenceSlot(1, "character", "Ada", tmp_path / "ada.png")]

    text = apply_wan_call_locks("Ada waves.", cfg=cfg, graph={}, clip_index=1, slots=slots)

    assert text.endswith("Image 1 is the identity reference for Ada.")


@pytest.mark.parametrize("name", ["set_2", "scene_2", "Scene 2", "setting-2"])
def test_scene_number_names_are_placeholders(name: str) -> None:
    from jiuwenswarm.server.runtime.designer.script_analysis import _scene_name_is_placeholder

    assert _scene_name_is_placeholder(name, "set_2") is True


def test_shot_brief_names_the_scene_as_plain_text() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.video_prompt_practice import (
        clip_scene_label,
        shot_brief_prompt,
    )

    cfg = {"scene_specs": {"scene_name": "the old library"}}
    text = shot_brief_prompt(1, camera="static", action="Ada reads.", scene=clip_scene_label(cfg), lang="en")

    assert "Scene: the old library." in text
    assert "Image" not in text


def test_analysis_without_named_scenes_is_rejected() -> None:
    from jiuwenswarm.server.runtime.designer.script_analysis import (
        _normalize_llm_analysis,
        heuristic_analysis,
    )

    base = heuristic_analysis("Ada reads in a library.")
    parsed = {
        "characters": [{"id": "char_1", "name": "Ada", "description": "green cardigan"}],
        "clips": [{"clip_index": 1, "action": "Ada reads.", "on_screen": ["char_1"], "setting_id": "set_1"}],
    }
    assert _normalize_llm_analysis(parsed, base) is None

    parsed["scenes"] = [{"id": "set_1", "name": "the old library", "description": "tall shelves"}]
    out = _normalize_llm_analysis(parsed, base)
    assert out is not None
    assert out["scenes"][0]["name"] == "the old library"


def test_scene_plate_without_place_raises() -> None:
    from jiuwenswarm.server.runtime.designer.pipeline.image_prompt_practice import (
        compose_scene_specs_prompt,
    )

    with pytest.raises(ValueError, match="no place"):
        compose_scene_specs_prompt(cfg={"role": "scene"}, seed="")


@pytest.mark.asyncio
async def test_analysis_retry_system_message_shows_the_scenes_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer import model_tools, script_analysis
    from jiuwenswarm.server.runtime.designer.model_tools import DesignerLlmError

    systems: list[str] = []

    async def fake_model_call(**kwargs: object) -> dict[str, object]:
        systems.append(str(kwargs.get("system") or ""))
        return {"ok": True, "text": "not a json object"}

    monkeypatch.setattr(model_tools, "call_model_tool", fake_model_call)

    with pytest.raises(DesignerLlmError):
        await script_analysis.analyze_creative_brief("Ada reads in a library.", timeout_sec=5)

    assert len(systems) == 2
    assert '"scenes"' in systems[1]


def test_graph_build_fails_closed_when_a_setting_has_no_named_scene(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.capabilities.detect_audio_backends",
        lambda: {"can_speech": False, "can_music": False, "can_video_audio": True},
    )
    analysis = {
        "source": "llm",
        "characters": [{"id": "char_1", "name": "Ada"}],
        "scenes": [{"id": "set_1", "name": "the old library"}],
        "clips": [
            {
                "clip_index": 1,
                "action": "Ada reads.",
                "on_screen": ["char_1"],
                "setting_id": "set_1",
            },
            {
                "clip_index": 2,
                "action": "Ada waves goodbye.",
                "on_screen": ["char_1"],
                "setting_id": "set_9",
            },
        ],
    }

    with pytest.raises(ValueError, match="no place"):
        build_smart_video_graph(
            project_id="p",
            prompt="Ada reads, then waves goodbye.",
            analysis=analysis,
        )


@pytest.mark.parametrize("on_screen,offscreen,included", [
    (["ada"], [], True), (["ben"], [], True), (["chris"], [], False), (["ada"], ["ada"], False), ([], [], False),
])
def test_clip_scopes_matched_upload_to_its_visible_cast(
    on_screen: list[str], offscreen: list[str], included: bool, tmp_path: Path,
) -> None:
    character, scene, upload = (tmp_path / name for name in ("ada.png", "library.png", "couple.png"))
    for path in (character, scene, upload):
        path.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)
    graph["metadata"] = {"user_references": [{
        "kind": "image", "path": str(upload), "character_matches": {"ada": "left", "ben": "right"},
    }]}
    clip = graph["nodes"][2]
    clip["config"]["on_screen"] = on_screen
    clip["config"]["offscreen"] = offscreen
    refs = collect_clip_reference_slots(_ctx(graph), 1, clip)
    assert (upload in [s.path for s in refs]) == included


@pytest.mark.parametrize("subject", ["object", "scene"])
def test_non_character_upload_is_not_scoped_by_stray_character_matches(
    subject: str, tmp_path: Path,
) -> None:
    character, scene, upload = (tmp_path / name for name in ("ada.png", "library.png", "product.png"))
    for path in (character, scene, upload):
        path.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)
    graph["metadata"] = {"user_references": [{
        "kind": "image",
        "path": str(upload),
        "subject": subject,
        "character_matches": {"ada": "left"},
    }]}
    clip = graph["nodes"][2]
    clip["config"]["on_screen"] = ["chris"]

    refs = collect_clip_reference_slots(_ctx(graph), 1, clip)

    assert upload in [slot.path for slot in refs]


def test_character_upload_stays_scoped_by_visible_cast(tmp_path: Path) -> None:
    character, scene, upload = (tmp_path / name for name in ("ada.png", "library.png", "couple.png"))
    for path in (character, scene, upload):
        path.write_bytes(b"img")
    graph = _wired_clip_graph(character, scene)
    graph["metadata"] = {"user_references": [{
        "kind": "image",
        "path": str(upload),
        "subject": "character",
        "character_matches": {"ada": "left"},
    }]}
    clip = graph["nodes"][2]
    clip["config"]["on_screen"] = ["chris"]

    refs = collect_clip_reference_slots(_ctx(graph), 1, clip)

    assert upload not in [slot.path for slot in refs]
