# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.designer.graph_store import DesignerGraphStore
from jiuwenswarm.server.runtime.designer.user_references import (
    UserReferenceError,
    analysis_prompt_with_references,
    attach_user_references_to_graph,
    image_reference_records,
    materialize_user_references_for_analysis,
    normalize_user_references,
    prompt_slot_roster,
    rebase_creative_intent_paths,
    user_reference_image_paths,
)


def _png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"ref"


@pytest.fixture()
def designer_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DesignerGraphStore:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.graph_store.get_agent_root_dir",
        lambda: tmp_path,
    )
    return DesignerGraphStore()


def test_normalize_keeps_file_already_in_destination(tmp_path: Path) -> None:
    dest = tmp_path / "uploads"
    dest.mkdir()
    source = dest / "face.png"
    source.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(source), "filename": "face.png", "mime_type": "image/png"}],
        dest_dir=dest,
    )
    assert Path(refs[0]["path"]) == source.resolve()
    assert list(dest.iterdir()) == [source]


def test_normalize_copies_path_and_assigns_ordered_slots(tmp_path: Path) -> None:
    source = tmp_path / "face.png"
    source.write_bytes(_png_bytes())
    dest = tmp_path / "refs"
    refs = normalize_user_references(
        [{"kind": "image", "path": str(source), "filename": "face.png", "mime_type": "image/png"}],
        dest_dir=dest,
    )
    assert len(refs) == 1
    assert refs[0]["id"] == "ref_01"
    assert refs[0]["kind"] == "image"
    assert refs[0]["role"] == "reference"
    copied = Path(refs[0]["path"])
    assert copied.is_file()
    assert copied.parent == dest.resolve()
    assert copied.read_bytes() == _png_bytes()
    assert "image 1 = " in prompt_slot_roster(refs)
    assert "face.png" in prompt_slot_roster(refs)
    assert str(copied) not in prompt_slot_roster(refs)


def test_normalize_decodes_base64_and_rejects_over_limit(tmp_path: Path) -> None:
    dest = tmp_path / "refs"
    payload = base64.b64encode(_png_bytes()).decode("ascii")
    refs = normalize_user_references(
        [{"kind": "image", "filename": "shot.png", "base64_data": payload, "mime_type": "image/png"}],
        dest_dir=dest,
    )
    assert Path(refs[0]["path"]).read_bytes() == _png_bytes()
    five = normalize_user_references(
        [
            {"kind": "image", "filename": f"{index}.png", "base64_data": payload}
            for index in range(5)
        ],
        dest_dir=dest,
    )
    assert len(five) == 5
    with pytest.raises(UserReferenceError, match="at most 5 image"):
        normalize_user_references(
            [
                {"kind": "image", "filename": f"{index}.png", "base64_data": payload}
                for index in range(6)
            ],
            dest_dir=dest,
        )


def test_materialize_for_analysis_gives_path_to_base64_only_upload() -> None:
    """Enter must not skip classify because base64 preview left path empty."""
    payload = base64.b64encode(_png_bytes()).decode("ascii")
    preview = normalize_user_references(
        [
            {
                "kind": "image",
                "filename": "xiaoyue.png",
                "base64_data": payload,
                "mime_type": "image/png",
            }
        ],
        dest_dir=None,
    )
    assert preview[0]["path"] == ""

    refs = materialize_user_references_for_analysis(
        [
            {
                "kind": "image",
                "filename": "xiaoyue.png",
                "base64_data": payload,
                "mime_type": "image/png",
            }
        ]
    )
    assert len(image_reference_records(refs)) == 1
    path = Path(refs[0]["path"])
    assert path.is_file()
    assert path.read_bytes() == _png_bytes()


def test_rebase_creative_intent_paths_onto_project_refs(tmp_path: Path) -> None:
    payload = base64.b64encode(_png_bytes()).decode("ascii")
    analysis = {
        "creative_intent": {
            "mode": "reference_led",
            "slots": [
                {
                    "slot": 1,
                    "path": "/tmp/analysis-only/xiaoyue.png",
                    "roles": ["character_identity"],
                    "bindings": {"character_identity": "verbatim"},
                    "node_id": "n_ref_01",
                }
            ],
        }
    }
    project_refs = normalize_user_references(
        [
            {
                "kind": "image",
                "filename": "xiaoyue.png",
                "base64_data": payload,
                "mime_type": "image/png",
            }
        ],
        dest_dir=tmp_path / "refs",
    )
    rebase_creative_intent_paths(analysis, project_refs)
    assert analysis["creative_intent"]["slots"][0]["path"] == project_refs[0]["path"]


def test_attach_rebases_existing_n_ref_path(tmp_path: Path) -> None:
    payload = base64.b64encode(_png_bytes()).decode("ascii")
    project_refs = normalize_user_references(
        [
            {
                "kind": "image",
                "filename": "xiaoyue.png",
                "base64_data": payload,
                "mime_type": "image/png",
            }
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = {
        "nodes": [
            {
                "id": "n_brief",
                "type": "text",
                "config": {"role": "brief", "prompt": "hi"},
            },
            {
                "id": "n_ref_01",
                "type": "image",
                "config": {
                    "role": "image",
                    "user_reference_id": "ref_01",
                    "user_reference_path": "/tmp/stale/xiaoyue.png",
                    "force_handler": True,
                    "skip_llm": True,
                    "immutable_source": True,
                },
                "output_ref": {"kind": "image", "uri": "file:///tmp/stale/xiaoyue.png"},
            },
        ],
        "edges": [],
        "metadata": {},
    }
    attach_user_references_to_graph(graph, project_refs)
    ref = next(n for n in graph["nodes"] if n["id"] == "n_ref_01")
    assert ref["config"]["user_reference_path"] == project_refs[0]["path"]
    assert ref["output_ref"]["uri"].endswith("xiaoyue.png")
    assert "stale" not in ref["config"]["user_reference_path"]


def test_attach_user_references_stays_on_metadata_not_brief_body(tmp_path: Path) -> None:
    source = tmp_path / "look.png"
    source.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(source), "filename": "look.png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = {
        "nodes": [
            {
                "id": "n_brief",
                "type": "text",
                "config": {"role": "brief", "prompt": "火车站短片", "director_task": "Write a brief."},
            }
        ],
        "metadata": {},
    }
    attached = attach_user_references_to_graph(graph, refs)
    stored = attached["metadata"]["user_references"]
    assert stored[0]["path"] == refs[0]["path"]
    brief = attached["nodes"][0]["config"]
    assert brief["prompt"] == "火车站短片"
    assert brief["user_reference_ids"] == ["ref_01"]
    assert "image 1 =" in brief["director_task"]
    assert user_reference_image_paths(attached)[0].is_file()
    assert "火车站短片" in analysis_prompt_with_references("火车站短片", refs)


def test_carry_user_references_survives_graph_rebuild(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        REFERENCE_NODE_PREFIX,
        carry_user_references,
        is_user_reference_node,
    )

    source = tmp_path / "naiwa.jpg"
    source.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(source), "filename": "naiwa.jpg", "mime_type": "image/jpeg"}],
        dest_dir=tmp_path / "refs",
    )
    prior = attach_user_references_to_graph(
        {
            "nodes": [{"id": "n_brief", "type": "text", "config": {"role": "brief"}}],
            "metadata": {},
        },
        refs,
    )
    # Director rebuilds drop metadata and replace the brief node wholesale.
    rebuilt = {
        "nodes": [{"id": "n_brief", "type": "text", "config": {"role": "brief"}}],
        "edges": [],
        "metadata": {"script_analysis": {"source": "llm"}},
    }

    seeded = carry_user_references(prior["metadata"], rebuilt)

    assert seeded == [f"{REFERENCE_NODE_PREFIX}01"]
    stored = rebuilt["metadata"]["user_references"]
    assert [item["filename"] for item in stored] == ["naiwa.jpg"]
    assert user_reference_image_paths(rebuilt)[0].is_file()
    ref_node = next(node for node in rebuilt["nodes"] if node["id"] == f"{REFERENCE_NODE_PREFIX}01")
    assert is_user_reference_node(ref_node)
    assert rebuilt["metadata"]["script_analysis"] == {"source": "llm"}


def test_carry_user_references_is_noop_without_attachments() -> None:
    from jiuwenswarm.server.runtime.designer.user_references import carry_user_references

    rebuilt = {"nodes": [], "metadata": {"scenario": "video"}}
    assert carry_user_references({}, rebuilt) == []
    assert carry_user_references(None, rebuilt) == []
    assert carry_user_references({"user_references": []}, rebuilt) == []
    assert rebuilt["nodes"] == []


def test_user_reference_node_is_immutable_passthrough(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.handlers import resolve_handler_key
    from jiuwenswarm.server.runtime.designer.smart_graph import apply_runtime_delegate
    from jiuwenswarm.server.runtime.designer.user_references import REFERENCE_NODE_PREFIX

    source = tmp_path / "naiwa.jpg"
    source.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(source), "filename": "naiwa.jpg", "mime_type": "image/jpeg"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "schema_version": "designer-execution-graph.v1",
            "graph_id": "graph_refnode01",
            "project_id": "proj_refnode01",
            "nodes": [{"id": "n_brief", "type": "text", "config": {"role": "brief"}}],
            "edges": [],
            "metadata": {},
        },
        refs,
    )
    node_id = f"{REFERENCE_NODE_PREFIX}01"
    assert resolve_handler_key(next(n for n in graph["nodes"] if n["id"] == node_id)) == (
        "user_reference"
    )

    # Even with LLM agents enabled, an upload must never be regenerated.
    applied = apply_runtime_delegate(graph)

    cfg = next(node for node in applied["nodes"] if node["id"] == node_id)["config"]
    assert cfg["delegate"] == "handler"
    assert cfg["force_handler"] is True
    assert cfg["read_only"] is True


def test_workspace_references_land_in_the_project_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime.gateway_adapter import designer_adapter as adapter
    from jiuwenswarm.server.runtime.session.project_store import Project

    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    project = Project(
        project_id="proj_refs01",
        name="Refs",
        project_dir=str(project_dir),
        work_mode="design",
    )
    monkeypatch.setattr(
        adapter.project_store,
        "get_project_by_id",
        lambda project_id, cache_bust=False: project if project_id == project.project_id else None,
    )
    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    graph = {
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "graph_refs",
        "project_id": project.project_id,
        "title": "Refs",
        "nodes": [],
        "edges": [],
        "metadata": {"session_id": "design_refs"},
    }

    attached = adapter._attach_design_references(
        graph,
        [
            {
                "kind": "image",
                "filename": "hero.png",
                "mime_type": "image/png",
                "path": str(image),
            }
        ],
    )

    refs = attached["metadata"]["user_references"]
    assert refs[0]["kind"] == "image"
    stored = Path(refs[0]["path"])
    assert stored.is_file()
    assert stored.parent == (project_dir / ".designer" / "refs").resolve()


def test_user_reference_video_and_audio_paths(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        user_reference_audio_path,
        user_reference_video_path,
    )

    video = tmp_path / "motion.mp4"
    audio = tmp_path / "theme.mp3"
    image = tmp_path / "face.png"
    video.write_bytes(b"fake-mp4")
    audio.write_bytes(b"fake-mp3")
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {"kind": "image", "path": str(image), "filename": "face.png", "mime_type": "image/png"},
            {"kind": "video", "path": str(video), "filename": "motion.mp4", "mime_type": "video/mp4"},
            {"kind": "audio", "path": str(audio), "filename": "theme.mp3", "mime_type": "audio/mpeg"},
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph({"nodes": [], "metadata": {}}, refs)
    assert user_reference_image_paths(graph)[0].is_file()
    assert user_reference_video_path(graph) is not None
    assert user_reference_video_path(graph).suffix == ".mp4"
    assert user_reference_audio_path(graph) is not None
    assert "video 1 = " in prompt_slot_roster(refs)
    assert "audio 1 = " in prompt_slot_roster(refs)


def test_reference_image_becomes_a_canvas_node_feeding_brief_and_cast(
    tmp_path: Path,
) -> None:
    from jiuwenswarm.common.schema.designer_graph import normalize_execution_graph
    from jiuwenswarm.server.runtime.designer.handlers import resolve_handler_key

    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(image), "filename": "hero.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "graph_id": "graph_ref",
            "project_id": "p",
            "title": "t",
            "schema_version": "designer-execution-graph.v1",
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {
                    "id": "n_character",
                    "type": "image",
                    "config": {
                        "role": "character",
                        "character_ids": ["char_1"],
                    },
                },
            ],
            "edges": [],
            "metadata": {
                "script_analysis": {
                    "reference_reads": [
                        {"slot": 1, "subject": "character", "character_id": "char_1"}
                    ]
                }
            },
        },
        refs,
    )
    ref_node = next(n for n in graph["nodes"] if str(n["id"]).startswith("n_ref_"))
    assert ref_node["output_ref"]["uri"].startswith("file:")
    assert ref_node["config"]["interaction_mode"] == "upload"
    wired = {(e["source"], e["target"]) for e in graph["edges"]}
    assert ("n_ref_01", "n_brief") in wired
    assert ("n_ref_01", "n_character") in wired
    cast = next(n for n in graph["nodes"] if n["id"] == "n_character")
    assert cast["config"]["character_source_reference"] == "ref_01"
    # Survives schema validation and dispatches to the passthrough handler.
    saved = normalize_execution_graph(graph)
    kept = next(n for n in saved["nodes"] if n["id"] == "n_ref_01")
    assert kept["output_ref"]["uri"].startswith("file:")
    assert resolve_handler_key(kept) == "user_reference"


def test_reference_images_follow_what_the_agent_saw(tmp_path: Path) -> None:
    person = tmp_path / "person.png"
    place = tmp_path / "place.png"
    prop = tmp_path / "prop.png"
    for path in (person, place, prop):
        path.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {"kind": "image", "path": str(person), "filename": "person.png", "mime_type": "image/png"},
            {"kind": "image", "path": str(place), "filename": "place.png", "mime_type": "image/png"},
            {"kind": "image", "path": str(prop), "filename": "prop.png", "mime_type": "image/png"},
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {
                    "id": "n_character",
                    "type": "image",
                    "config": {"role": "character", "character_ids": ["char_1"]},
                },
                {
                    "id": "n_character_2",
                    "type": "image",
                    "config": {"role": "character", "character_ids": ["char_2"]},
                },
                {
                    "id": "n_scene_1",
                    "type": "image",
                    "config": {"role": "scene", "setting_id": "set_1"},
                },
                {"id": "n_clip_1", "type": "video", "config": {"role": "clip"}},
            ],
            "edges": [],
            "metadata": {
                "script_analysis": {
                    "reference_reads": [
                        {"slot": 1, "subject": "character", "character_id": "char_1"},
                        {"slot": 2, "subject": "scene", "setting_id": "set_1"},
                        {"slot": 3, "subject": "object"},
                    ]
                }
            },
        },
        refs,
    )
    wired = {(e["source"], e["target"]) for e in graph["edges"]}
    assert ("n_ref_01", "n_character") in wired
    assert ("n_ref_01", "n_character_2") not in wired
    assert ("n_ref_01", "n_scene_1") not in wired
    assert ("n_ref_01", "n_clip_1") not in wired
    assert ("n_ref_02", "n_scene_1") in wired
    assert ("n_ref_02", "n_character") not in wired
    assert ("n_ref_02", "n_clip_1") not in wired
    assert ("n_ref_03", "n_clip_1") in wired
    assert ("n_ref_03", "n_character") not in wired
    assert ("n_ref_03", "n_scene_1") not in wired
    unread = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {"id": "n_character", "type": "image", "config": {"role": "character"}},
                {"id": "n_scene_1", "type": "image", "config": {"role": "scene", "setting_id": "set_1"}},
                {"id": "n_clip_1", "type": "video", "config": {"role": "clip"}},
            ],
            "edges": [],
            "metadata": {},
        },
        normalize_user_references(
            [{"kind": "image", "path": str(person), "filename": "person.png", "mime_type": "image/png"}],
            dest_dir=tmp_path / "unread",
        ),
    )
    unread_wired = {(e["source"], e["target"]) for e in unread["edges"]}
    assert ("n_ref_01", "n_brief") in unread_wired
    assert ("n_ref_01", "n_character") not in unread_wired
    assert ("n_ref_01", "n_scene_1") not in unread_wired
    assert ("n_ref_01", "n_clip_1") not in unread_wired


def test_product_reference_stays_on_the_canvas_and_feeds_the_clip(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.smart_graph import prune_non_contributing_nodes

    image = tmp_path / "01_reference.jpg"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(image), "filename": "01_reference.jpg", "mime_type": "image/jpeg"}],
        dest_dir=tmp_path / "refs",
    )
    refs[0]["subject"] = "object"
    graph = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {"id": "n_clip_1", "type": "video", "config": {"role": "clip"}},
                {"id": "n_compose", "type": "video", "config": {"role": "compose"}},
            ],
            "edges": [{"id": "e_clip_compose", "source": "n_clip_1", "target": "n_compose", "kind": "data"}],
            "metadata": {},
        },
        refs,
    )
    wired = {(e["source"], e["target"]) for e in graph["edges"]}
    assert ("n_ref_01", "n_clip_1") in wired
    ref = next(n for n in graph["nodes"] if n["id"] == "n_ref_01")
    assert ref["config"]["user_reference_id"] == "ref_01"
    assert "user_added" not in ref["config"]
    assert ref["output_ref"]["uri"].startswith("file:")
    graph["edges"] = [
        e for e in graph["edges"] if e["source"] != "n_ref_01" and e["target"] != "n_ref_01"
    ]
    prune_non_contributing_nodes(graph)
    assert any(n["id"] == "n_ref_01" for n in graph["nodes"])


@pytest.mark.asyncio
async def test_classify_reference_images_marks_a_product_as_an_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import classify_reference_images

    image = tmp_path / "01_reference.jpg"
    image.write_bytes(_png_bytes())
    seen: dict[str, object] = {}

    async def fake_call_model_tool(**kwargs):
        seen["images"] = kwargs.get("images")
        seen["system"] = kwargs.get("system")
        seen["prompt"] = kwargs.get("prompt")
        return {
            "ok": True,
            "fallback": False,
            "text": '{"reference_reads":[{"slot":1,"subject":"object","character_id":"","setting_id":""}]}',
        }

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.model_tools.call_model_tool",
        fake_call_model_tool,
    )
    reads = await classify_reference_images(
        "给我的产品做30秒中文koc视频",
        [{"kind": "image", "path": str(image), "filename": "01_reference.jpg"}],
        {"characters": [{"id": "char_1", "name": "Lead", "match_terms": ["xiaoyue"]}],
         "scenes": [{"id": "set_1", "name": "Dining"}]},
    )
    assert reads[0]["subject"] == "object"
    assert seen["images"] == [str(image)]
    system = str(seen.get("system") or "")
    assert "suppress_companions" not in system
    assert "solo_subject" not in system
    assert "still_complete" not in system
    body = str(seen.get("prompt") or "")
    assert "char_1" in body
    assert "set_1" in body


@pytest.mark.asyncio
async def test_classify_reference_images_carries_enriched_intent_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import classify_reference_images

    image = tmp_path / "room.png"
    image.write_bytes(_png_bytes())

    async def fake_call_model_tool(**kwargs):
        return {
            "ok": True,
            "fallback": False,
            "text": (
                '{"reference_reads":[{"slot":1,"subject":"scene",'
                '"roles":["scene_source"],"binding":"verbatim","set_lock":true,'
                '"style_authority":true,"medium":"anime","look":"cel-shaded",'
                '"palette":"pastel","rationale":"locked cartoon set"}]}'
            ),
        }

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.model_tools.call_model_tool",
        fake_call_model_tool,
    )
    reads = await classify_reference_images(
        "advertise the dinner setting attached",
        [{"kind": "image", "path": str(image), "filename": "room.png"}],
    )
    assert reads[0]["set_lock"] is True
    assert reads[0]["style_authority"] is True
    assert reads[0]["bindings"]["scene_source"] == "verbatim"
    assert reads[0]["style_read"]["medium"] == "anime"


def test_wiped_product_edge_is_restored_as_a_clip_input(tmp_path: Path) -> None:
    import json

    from jiuwenswarm.server.runtime.designer.handlers.clip import collect_clip_reference_images
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.user_references import reapply_user_reference_routes

    image = tmp_path / "01_reference.jpg"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(image), "filename": "01_reference.jpg", "mime_type": "image/jpeg"}],
        dest_dir=tmp_path / "refs",
    )
    refs[0]["subject"] = "object"
    routed = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {"id": "n_clip_1", "type": "video", "config": {"role": "clip", "clip_index": 1}},
            ],
            "edges": [],
            "metadata": {},
        },
        refs,
    )
    wiped = json.loads(json.dumps(routed))
    wiped["edges"] = [edge for edge in wiped["edges"] if edge["target"] != "n_clip_1"]
    wiped["metadata"]["user_references"][0].pop("subject", None)
    restored = reapply_user_reference_routes(wiped, routed)
    wired = {(edge["source"], edge["target"]) for edge in restored["edges"]}
    assert ("n_ref_01", "n_clip_1") in wired
    clip = next(node for node in restored["nodes"] if node["id"] == "n_clip_1")
    paths = collect_clip_reference_images(
        NodeExecutionContext(graph=restored, run_id="run_product", node_id="n_clip_1", run={}),
        1,
        node=clip,
    )
    assert any(path.name == "01_reference.jpg" for path in paths)


def test_product_label_counts_as_an_object_route() -> None:
    from jiuwenswarm.server.runtime.designer.script_analysis import _reference_reads

    reads = _reference_reads(
        {"reference_reads": [{"slot": 1, "subject": "产品"}]}
    )
    assert reads[0]["slot"] == 1
    assert reads[0]["subject"] == "object"
    assert reads[0]["character_id"] == ""
    assert reads[0]["setting_id"] == ""
    assert "product_hero" in reads[0]["roles"]


@pytest.mark.asyncio
async def test_reference_node_returns_the_uploaded_file(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.handlers.media_nodes import (
        UserReferenceNodeHandler,
    )
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(image), "filename": "hero.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {"nodes": [{"id": "n_brief", "type": "text", "config": {"role": "brief"}}], "metadata": {}},
        refs,
    )
    node = next(n for n in graph["nodes"] if str(n["id"]).startswith("n_ref_"))
    result = await UserReferenceNodeHandler().execute(
        node,
        NodeExecutionContext(graph=graph, run_id="run_ref", node_id=node["id"], run={}),
    )
    assert result.output_ref["uri"] == Path(refs[0]["path"]).resolve().as_uri()


@pytest.mark.asyncio
async def test_character_card_edits_the_reference_instead_of_redesigning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers import image_nodes
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(image), "filename": "hero.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {
                    "id": "n_character",
                    "type": "image",
                    "label": "Character",
                    "config": {
                        "role": "character",
                        "prompt": "a tall knight in red armor",
                    },
                },
            ],
            "edges": [],
            "metadata": {
                "script_analysis": {
                    "reference_reads": [{"slot": 1, "subject": "character"}]
                }
            },
        },
        refs,
    )
    seen: dict[str, object] = {}

    async def fake_image(prompt, size="1K", reference_images=None, max_tries=2, **kwargs):
        seen["prompt"] = prompt
        seen["refs"] = list(reference_images or [])
        out = tmp_path / "out.png"
        out.write_bytes(_png_bytes())
        return {"image_path": str(out)}

    monkeypatch.setattr(image_nodes.handler_io, "generate_designer_image", fake_image)
    node = next(n for n in graph["nodes"] if n["id"] == "n_character")
    await image_nodes.CharacterDesignNodeHandler().execute(
        node,
        NodeExecutionContext(graph=graph, run_id="run_char", node_id="n_character", run={}),
    )
    prompt = str(seen["prompt"])
    assert [Path(p).name for p in seen["refs"]] == [Path(refs[0]["path"]).name]
    assert "hero.png" in prompt
    assert "red armor" in prompt


def test_style_only_reference_does_not_lock_character_identity(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        identity_reference_image_paths,
    )

    image = tmp_path / "palette.png"
    image.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {
                "kind": "image",
                "role": "style",
                "path": str(image),
                "filename": "palette.png",
                "mime_type": "image/png",
            }
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {"nodes": [{"id": "n_brief", "type": "text", "config": {"role": "brief"}}], "metadata": {}},
        refs,
    )
    assert user_reference_image_paths(graph)
    assert identity_reference_image_paths(graph) == []


def test_vision_user_content_keeps_original_image(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.model_tools import vision_user_content

    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    content = vision_user_content(
        "Slots: image 1 = hero.png. Do not summarize the picture.",
        [str(image)],
    )
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "hero.png" in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_analyze_creative_brief_sends_reference_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.server.runtime.designer import script_analysis as analysis

    image = tmp_path / "hero.png"
    image.write_bytes(_png_bytes())
    seen: dict[str, object] = {}

    async def fake_call_model_tool(**kwargs):
        seen["images"] = kwargs.get("images")
        seen["prompt"] = kwargs.get("prompt")
        return {
            "ok": True,
            "fallback": False,
            "text": (
                '{"characters":[{"id":"char_1","name":"Hero","description":"from image 1"}],'
                '"scenes":[{"id":"scene_1","name":"Street","description":"urban"}],'
                '"clips":[{"clip_index":1,"title":"Walk","action":"walks","camera":"medium",'
                '"character_ids":["char_1"],"clip_prompt":"Hero walks","timeline":"0.0-5.0s"}],'
                '"cast_layout":"single","target_clip_count":1,"prefer_combined_cast":false,'
                '"prefer_split_cast":false,'
                '"audio":{"policy":"optional_music","include_speech":false,"include_music":true,"notes":""},'
                '"reference_reads":[{"slot":1,"subject":"character","character_id":"char_1","setting_id":""}],'
                '"summary":"hero walks"}'
            ),
        }

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.model_tools.call_model_tool",
        fake_call_model_tool,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.skills_loader.load_orchestration_skill",
        lambda name: "",
    )
    result = await analysis.analyze_creative_brief(
        "按参考图做一个短片",
        timeout_sec=5.0,
        reference_images=[str(image)],
    )
    assert seen["images"] == [str(image)]
    assert result.get("source") == "llm"
    names = [item.get("name") for item in result.get("characters") or []]
    assert "Hero" in names
    reads = result.get("reference_reads") or []
    assert reads[0]["subject"] == "character"
    assert reads[0]["slot"] == 1


@pytest.mark.asyncio
async def test_clip_passes_user_video_as_file_not_first_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.common.schema.designer_graph import (
        NODE_ROLE_CLIP,
            NODE_TYPE_IMAGE,
        NODE_TYPE_VIDEO,
    )
    from jiuwenswarm.server.runtime.designer.handlers.clip import (
        ClipNodeHandler,
        build_clip_prompt,
    )
    from jiuwenswarm.server.runtime.designer.handlers.common import file_output_ref
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    frame = tmp_path / "clip_image.png"
    video = tmp_path / "ref.mp4"
    out = tmp_path / "clip.mp4"
    frame.write_bytes(_png_bytes())
    video.write_bytes(b"fake-mp4")
    out.write_bytes(b"out-mp4")
    refs = normalize_user_references(
        [{"kind": "video", "path": str(video), "filename": "ref.mp4", "mime_type": "video/mp4"}],
        dest_dir=tmp_path / "refs",
    )
    graph = {
        "nodes": [
            {
                "id": "n_frame",
                "type": NODE_TYPE_IMAGE,
                "label": "frame",
                "config": {"role": NODE_ROLE_CLIP, "clip_index": 1},
            },
            {
                "id": "n_clip",
                "type": NODE_TYPE_VIDEO,
                "label": "clip",
                "config": {"role": NODE_ROLE_CLIP, "clip_index": 1},
            },
        ],
        "metadata": {},
    }
    graph = attach_user_references_to_graph(graph, refs)
    graph["nodes"][-1]["config"]["prompt"] = "Continue the motion from the reference video."
    prompt = build_clip_prompt(graph, graph["nodes"][-1])
    assert prompt  # R2V story-form; user video is a reference_file, not prompt text
    seen: dict[str, object] = {}

    async def fake_generate(
        prompt: str,
        save_dir: str | None = None,
        first_frame: str | None = None,
        reference_images: list[str] | None = None,
        reference_file: str | None = None,
        duration: int = 5,
        audio: bool | None = None,
        **kwargs,
    ) -> dict[str, str]:
        seen["first_frame"] = first_frame
        seen["reference_file"] = reference_file
        seen["force_reference_mode"] = kwargs.get("force_reference_mode")
        return {"video_path": str(out), "revised_prompt": prompt}

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.clip.generate_clip_video",
        fake_generate,
    )
    ctx = NodeExecutionContext(
        graph=graph,
        run_id="run_user_video",
        node_id="n_clip",
        run={
            "node_states": {
                "n_frame": {
                    "status": "completed",
                    "output_ref": file_output_ref(
                        frame, kind=NODE_TYPE_IMAGE, mime_type="image/png"
                    ),
                }
            }
        },
    )
    await ClipNodeHandler().execute(graph["nodes"][-1], ctx)
    assert seen.get("first_frame") in (None, "")
    assert seen.get("force_reference_mode") is True
    assert seen["reference_file"]
    assert Path(str(seen["reference_file"])).suffix == ".mp4"
    assert Path(str(seen["reference_file"])) != frame.resolve()


@pytest.mark.asyncio
async def test_music_handler_copies_user_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_AUDIO
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import MusicNodeHandler
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    audio = tmp_path / "theme.mp3"
    audio.write_bytes(b"user-audio-bytes")
    refs = normalize_user_references(
        [{"kind": "audio", "path": str(audio), "filename": "theme.mp3", "mime_type": "audio/mpeg"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "nodes": [{"id": "n_music", "type": NODE_TYPE_AUDIO, "config": {"role": "music"}}],
            "metadata": {},
        },
        refs,
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.handlers.audio_nodes.graph_workspace_dir",
        lambda _graph: workspace,
    )
    result = await MusicNodeHandler().execute(
        graph["nodes"][0],
        NodeExecutionContext(graph=graph, run_id="run_audio", node_id="n_music", run={}),
    )
    produced = next(path for path in workspace.iterdir() if path.suffix.lower() == ".mp3")
    assert produced.read_bytes() == b"user-audio-bytes"
    assert "user audio" in result.message

    graph["nodes"][0]["label"] = "BGM: 用户曲目"
    labeled = await MusicNodeHandler().execute(
        graph["nodes"][0],
        NodeExecutionContext(graph=graph, run_id="run_audio", node_id="n_music", run={}),
    )
    assert labeled.output_ref is not None
    assert labeled.output_ref["label"] == "BGM: 用户曲目"
    assert "_user_ref" in Path(str(labeled.output_ref["uri"])).name


def test_analysis_prompt_reference_roster_is_not_a_shot() -> None:
    from jiuwenswarm.server.runtime.designer.smart_graph import default_spatial_lock

    prompt = analysis_prompt_with_references(
        "Generate a 10-second video: a troop charges the Demon King's castle.",
        [{"filename": "castle-1.png", "kind": "image"}],
    )
    from jiuwenswarm.server.runtime.designer.script_analysis import _normalize_llm_analysis

    assert "REFERENCE_MEDIA" in prompt
    parsed = {
        "characters": [{"id": "lead", "name": "Captain", "description": "helmet"}],
        "scenes": [{"id": "gate", "name": "Castle gate", "description": "stone walls"}],
        "clips": [{"clip_index": 1, "action": "The troop charges.", "on_screen": ["lead"], "setting_id": "gate"}],
    }
    analysis = _normalize_llm_analysis(parsed, {"user_prompt": prompt})
    assert analysis and len(analysis["clips"]) == 1
    actions = " ".join(str(shot.get("action") or "") for shot in analysis["clips"])
    assert "User attached" not in actions
    assert "REFERENCE_MEDIA" not in actions
    names = " ".join(str(item.get("name") or "") for item in analysis["characters"])
    assert "User attached" not in names
    assert "castle-1" not in names
    scenes = " ".join(str(item.get("name") or "") for item in analysis["scenes"])
    assert "User attached" not in scenes
    assert "castle-1" not in scenes
    lock = default_spatial_lock({"name": "Mountain pass", "description": "dusk ridges"})
    blob = " ".join(lock.values()).lower()
    assert "pulpit" not in blob
    assert "pew" not in blob
    assert "mountain pass" in blob


def _still_graph(nodes: list[dict], refs: list[dict]) -> dict:
    return attach_user_references_to_graph(
        {"nodes": nodes, "edges": [], "metadata": {}}, refs
    )


@pytest.mark.asyncio
async def test_character_card_uses_an_upload_no_model_ever_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upload added on the canvas has no route yet; the cast card must still see it."""
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_IMAGE, NODE_TYPE_TEXT
    from jiuwenswarm.server.runtime.designer.handlers import image_nodes
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    photo = tmp_path / "bride.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(photo), "filename": "bride.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = _still_graph(
        [
            {"id": "n_brief", "type": NODE_TYPE_TEXT, "config": {"role": "brief"}},
            {
                "id": "n_character",
                "type": NODE_TYPE_IMAGE,
                "config": {
                    "role": "character",
                    "character_ids": ["char_1"],
                    "character_name": "Bride",
                    "prompt": "bride",
                },
            },
        ],
        refs,
    )
    assert not [edge for edge in graph["edges"] if edge["target"] == "n_character"]

    seen: dict[str, object] = {}

    async def fake_image(prompt, size="1K", reference_images=None, max_tries=2, **kwargs):
        seen["refs"] = list(reference_images or [])
        out = tmp_path / "out.png"
        out.write_bytes(_png_bytes())
        return {"image_path": str(out)}

    monkeypatch.setattr(image_nodes.handler_io, "generate_designer_image", fake_image)
    node = next(n for n in graph["nodes"] if n["id"] == "n_character")
    await image_nodes.CharacterDesignNodeHandler().execute(
        node,
        NodeExecutionContext(graph=graph, run_id="run_char", node_id="n_character", run={}),
    )
    assert [Path(p).name for p in seen["refs"]] == [Path(refs[0]["path"]).name]


@pytest.mark.asyncio
async def test_scene_card_uses_an_upload_when_the_graph_has_no_cast_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_IMAGE, NODE_TYPE_TEXT
    from jiuwenswarm.server.runtime.designer.handlers import image_nodes
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    venue = tmp_path / "hall.png"
    venue.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(venue), "filename": "hall.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = _still_graph(
        [
            {"id": "n_brief", "type": NODE_TYPE_TEXT, "config": {"role": "brief"}},
            {
                "id": "n_scene",
                "type": NODE_TYPE_IMAGE,
                "config": {"role": "scene", "setting_id": "set_1", "prompt": "hall"},
            },
        ],
        refs,
    )
    seen: dict[str, object] = {}

    async def fake_image(prompt, size="1K", reference_images=None, max_tries=2, **kwargs):
        seen["refs"] = list(reference_images or [])
        out = tmp_path / "out.png"
        out.write_bytes(_png_bytes())
        return {"image_path": str(out)}

    monkeypatch.setattr(image_nodes.handler_io, "generate_designer_image", fake_image)
    node = next(n for n in graph["nodes"] if n["id"] == "n_scene")
    await image_nodes.SceneNodeHandler().execute(
        node,
        NodeExecutionContext(graph=graph, run_id="run_scene", node_id="n_scene", run={}),
    )
    assert [Path(p).name for p in seen["refs"]] == [Path(refs[0]["path"]).name]


@pytest.mark.asyncio
async def test_unclassified_upload_is_never_guessed_across_two_cast_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_IMAGE, NODE_TYPE_TEXT
    from jiuwenswarm.server.runtime.designer.handlers import image_nodes
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext

    photo = tmp_path / "someone.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(photo), "filename": "someone.png", "mime_type": "image/png"}],
        dest_dir=tmp_path / "refs",
    )
    graph = _still_graph(
        [
            {"id": "n_brief", "type": NODE_TYPE_TEXT, "config": {"role": "brief"}},
            {
                "id": "n_character_1",
                "type": NODE_TYPE_IMAGE,
                "config": {"role": "character", "character_ids": ["char_1"], "prompt": "a"},
            },
            {
                "id": "n_character_2",
                "type": NODE_TYPE_IMAGE,
                "config": {"role": "character", "character_ids": ["char_2"], "prompt": "b"},
            },
        ],
        refs,
    )
    seen: dict[str, object] = {}
    notes: list[str] = []

    async def fake_image(prompt, size="1K", reference_images=None, max_tries=2, **kwargs):
        seen["refs"] = list(reference_images or [])
        out = tmp_path / "out.png"
        out.write_bytes(_png_bytes())
        return {"image_path": str(out)}

    def emit(kind, text, tool=""):
        notes.append(str(text))

    monkeypatch.setattr(image_nodes.handler_io, "generate_designer_image", fake_image)
    node = next(n for n in graph["nodes"] if n["id"] == "n_character_1")
    await image_nodes.CharacterDesignNodeHandler().execute(
        node,
        NodeExecutionContext(
            graph=graph,
            run_id="run_char",
            node_id="n_character_1",
            run={},
            emit_activity=emit,
        ),
    )
    assert seen["refs"] == []
    assert any("is not wired" in note for note in notes)


def test_style_only_upload_never_seeds_a_cast_card(tmp_path: Path) -> None:
    from jiuwenswarm.common.schema.designer_graph import NODE_TYPE_IMAGE, NODE_TYPE_TEXT
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.user_references import (
        identity_reference_images_for_node,
    )

    palette = tmp_path / "palette.png"
    palette.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {
                "kind": "image",
                "role": "style",
                "path": str(palette),
                "filename": "palette.png",
                "mime_type": "image/png",
            }
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = _still_graph(
        [
            {"id": "n_brief", "type": NODE_TYPE_TEXT, "config": {"role": "brief"}},
            {
                "id": "n_character",
                "type": NODE_TYPE_IMAGE,
                "config": {"role": "character", "character_ids": ["char_1"]},
            },
        ],
        refs,
    )
    node = next(n for n in graph["nodes"] if n["id"] == "n_character")
    ctx = NodeExecutionContext(graph=graph, run_id="run_style", node_id="n_character", run={})
    assert identity_reference_images_for_node(ctx, node) == []


@pytest.mark.asyncio
async def test_shared_portrait_reaches_only_matched_character_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from jiuwenswarm.common.schema.designer_graph import node_pipeline
    from jiuwenswarm.server.runtime.designer import media_generation
    from jiuwenswarm.server.runtime.designer.handlers.image_nodes import CharacterDesignNodeHandler
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import stamp_creative_intent
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph
    from jiuwenswarm.server.runtime.designer.user_references import carry_user_references, classify_reference_images

    photo = tmp_path / "couple.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references([{"kind": "image", "path": str(photo)}], dest_dir=tmp_path / "refs")
    cast = [
        {"id": "a", "name": "Ada", "description": "the bride"},
        {"id": "b", "name": "Ben", "description": "the groom"},
        {"id": "c", "name": "Chris", "description": "the guest"},
    ]
    analysis = {
        "source": "llm",
        "characters": cast,
        "clips": [{"clip_index": 1, "action": "wedding", "on_screen": ["a", "b", "c"], "setting_id": "hall"}],
        "scenes": [{"id": "hall", "name": "Hall"}],
    }
    matches = {"a": "left, wearing pearls", "b": "right, wearing a crown"}

    async def classify(*, images, system, **kwargs):
        assert images == [refs[0]["path"]]
        assert "character_matches" in system
        return {"ok": True, "text": json.dumps({"reference_reads": [
            {"slot": 1, "subject": "character", "character_matches": matches},
        ]})}

    monkeypatch.setattr("jiuwenswarm.server.runtime.designer.model_tools.call_model_tool", classify)
    reads = await classify_reference_images("wedding", refs, analysis)
    analysis = stamp_creative_intent(analysis, reads, refs)
    graph = build_smart_video_graph(project_id="wedding", prompt="wedding", analysis=analysis)
    attach_user_references_to_graph(graph, refs)
    rebuilt = build_smart_video_graph(project_id="wedding", prompt="wedding", analysis=analysis)
    carry_user_references(graph["metadata"], rebuilt)

    requests = []
    output = tmp_path / "sheet.png"
    output.write_bytes(_png_bytes())

    async def generate(target, prompt, aspect_ratio, save_dir, options):
        requests.append((prompt, options.reference_image_uris))
        return f"Saved to: {output}"

    monkeypatch.setattr(media_generation, "generation_enabled", lambda kind: True)
    monkeypatch.setattr(media_generation, "_target", lambda kind: media_generation.gen_toolkits.GenerationTarget(
        "dashscope", "test", "test", "test",
    ))
    monkeypatch.setattr(media_generation.gen_toolkits, "generate_image", generate)
    cards = {
        node["config"]["character_id"]: node for node in rebuilt["nodes"]
        if node_pipeline(node) == "character"
    }
    assert cards.keys() == {"a", "b", "c"}
    wired = {e["target"] for e in rebuilt["edges"] if e["source"] == "n_ref_01"}
    assert wired == {"n_brief", cards["a"]["id"], cards["b"]["id"]}
    for cid, node in cards.items():
        ctx = NodeExecutionContext(graph=rebuilt, run_id="run", node_id=node["id"], run={})
        await CharacterDesignNodeHandler().execute(node, ctx)
        prompt, uris = requests[-1]
        if cid in matches:
            assert uris == ("data:image/png;base64," + base64.b64encode(photo.read_bytes()).decode("ascii"),)
            assert matches[cid] in prompt
            assert all(other not in prompt for key, other in matches.items() if key != cid)
        else:
            assert uris == ()
    assert len(requests) == 3


def _group_reference_graph(
    tmp_path: Path,
    matches: dict[str, str],
    cast: list[dict],
) -> tuple[dict, Path]:
    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import stamp_creative_intent
    from jiuwenswarm.server.runtime.designer.smart_graph import build_smart_video_graph
    from jiuwenswarm.server.runtime.designer.user_references import (
        attach_user_references_to_graph,
        normalize_user_references,
    )

    photo = tmp_path / "group.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(photo)}], dest_dir=tmp_path / "refs"
    )
    analysis = {
        "source": "llm",
        "characters": cast,
        "clips": [
            {
                "clip_index": 1,
                "action": "the group meets",
                "on_screen": [cast[0]["id"]],
                "setting_id": "hall",
            }
        ],
        "scenes": [{"id": "hall", "name": "Hall"}],
    }
    analysis = stamp_creative_intent(
        analysis,
        [{"slot": 1, "subject": "character", "character_matches": matches}],
        refs,
    )
    graph = build_smart_video_graph(project_id="group", prompt="the group meets", analysis=analysis)
    attach_user_references_to_graph(graph, refs)
    return graph, Path(refs[0]["path"])


def _character_cards(graph: dict) -> dict[str, dict]:
    from jiuwenswarm.common.schema.designer_graph import node_pipeline

    return {
        str(node["config"].get("character_id")): node
        for node in graph["nodes"]
        if node_pipeline(node) == "character"
    }


def test_group_reference_extra_ids_are_ignored(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        identity_reference_image_paths,
    )

    cast = [
        {"id": "a", "name": "Ada", "description": "the bride"},
        {"id": "b", "name": "Ben", "description": "the groom"},
    ]
    graph, photo = _group_reference_graph(
        tmp_path,
        {"a": "left", "b": "right", "z": "unknown extra person"},
        cast,
    )

    cards = _character_cards(graph)
    assert set(cards) == {"a", "b"}
    wired = {edge["target"] for edge in graph["edges"] if edge["source"] == "n_ref_01"}
    assert wired == {"n_brief", cards["a"]["id"], cards["b"]["id"]}
    assert photo.resolve() in identity_reference_image_paths(graph, visible_cast={"a"})
    assert photo.resolve() in identity_reference_image_paths(graph, visible_cast={"b"})


def test_group_reference_with_only_unknown_ids_does_not_seed_a_card(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        identity_reference_image_paths,
    )

    cast = [
        {"id": "a", "name": "Ada", "description": "the bride"},
        {"id": "b", "name": "Ben", "description": "the groom"},
    ]
    graph, photo = _group_reference_graph(
        tmp_path,
        {"z": "left", "y": "right"},
        cast,
    )

    cards = _character_cards(graph)
    assert set(cards) == {"a", "b"}
    wired = {edge["target"] for edge in graph["edges"] if edge["source"] == "n_ref_01"}
    assert wired == {"n_brief"}
    assert photo.resolve() not in identity_reference_image_paths(graph, visible_cast={"a"})


def test_group_reference_matching_one_card_keeps_the_other_text_only(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        identity_reference_image_paths,
    )

    cast = [
        {"id": "a", "name": "Ada", "description": "the bride"},
        {"id": "b", "name": "Ben", "description": "the groom"},
    ]
    graph, photo = _group_reference_graph(tmp_path, {"a": "left"}, cast)

    cards = _character_cards(graph)
    wired = {edge["target"] for edge in graph["edges"] if edge["source"] == "n_ref_01"}
    assert wired == {"n_brief", cards["a"]["id"]}
    assert "n_ref_01" in (cards["a"]["config"].get("inputs") or [])
    assert "n_ref_01" not in (cards["b"]["config"].get("inputs") or [])
    assert photo.resolve() in identity_reference_image_paths(graph, visible_cast={"a"})
    assert photo.resolve() not in identity_reference_image_paths(graph, visible_cast={"b"})


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["Cannot determine file type", "InvalidParameter: content rejected", "181001"])
async def test_image_rejection_reports_error_without_retry(
    error: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers import image_nodes

    photo = tmp_path / "ref.png"
    photo.write_bytes(_png_bytes())
    calls = []

    async def reject(prompt, *, reference_images, **kwargs):
        calls.append(reference_images)
        return {"error": error}

    monkeypatch.setattr(image_nodes.handler_io, "generate_designer_image", reject)
    with pytest.raises(RuntimeError, match=error):
        await image_nodes._require_image(prompt="portrait", stem="bride", reference_images=[str(photo)])
    assert calls == [[str(photo.resolve())]]


def test_remove_user_audio_reference_clears_metadata_node_and_brief_slot(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import (
        remove_user_references,
        user_reference_audio_path,
    )

    song = tmp_path / "bgm-15s.mp3"
    song.write_bytes(b"ID3" + b"\0" * 64)
    refs = normalize_user_references(
        [{"kind": "audio", "path": str(song), "filename": "bgm-15s.mp3", "mime_type": "audio/mpeg"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief", "inputs": []}},
                {
                    "id": "n_music",
                    "type": "audio",
                    "config": {"role": "music", "pipeline": "music", "inputs": ["n_brief"]},
                },
            ],
            "edges": [],
            "metadata": {},
        },
        refs,
    )
    assert user_reference_audio_path(graph) is not None
    assert any(node["id"] == "n_ref_01" for node in graph["nodes"])
    brief = next(node for node in graph["nodes"] if node["id"] == "n_brief")
    assert brief["config"]["user_reference_ids"] == ["ref_01"]
    assert "bgm-15s.mp3" in str(brief["config"]["director_task"])

    removed = remove_user_references(graph, ref_ids={"ref_01"})

    assert removed == ["ref_01"]
    assert graph["metadata"]["user_references"] == []
    assert graph["metadata"]["user_reference_nodes"] == []
    assert not any(str(node["id"]).startswith("n_ref_") for node in graph["nodes"])
    assert "user_reference_ids" not in brief["config"]
    assert "User attached reference media" not in str(brief["config"].get("director_task") or "")
    assert not any(
        "n_ref_01" in [str(item) for item in (node["config"].get("inputs") or [])]
        for node in graph["nodes"]
    )
    assert user_reference_audio_path(graph) is None


def test_removing_first_reference_keeps_surviving_node_and_edges(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.designer.user_references import remove_user_references

    audio = tmp_path / "bgm.mp3"
    audio.write_bytes(b"ID3" + b"\0" * 64)
    photo = tmp_path / "girl.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {"kind": "audio", "path": str(audio), "filename": "bgm.mp3", "mime_type": "audio/mpeg"},
            {"kind": "image", "path": str(photo), "filename": "girl.png", "mime_type": "image/png"},
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief", "inputs": []}},
                {"id": "n_character", "type": "image", "config": {"role": "character", "inputs": []}},
            ],
            "edges": [],
            "metadata": {},
        },
        refs,
    )

    remove_user_references(graph, ref_ids={"ref_01"})

    ref_nodes = [node for node in graph["nodes"] if str(node.get("id") or "").startswith("n_ref_")]
    assert [node["id"] for node in ref_nodes] == ["n_ref_02"]
    assert ref_nodes[0]["config"]["user_reference_id"] == "ref_02"
    assert ref_nodes[0]["label"] == "Reference 2: girl.png"
    assert graph["metadata"]["user_reference_nodes"] == ["n_ref_02"]
    assert [item["id"] for item in graph["metadata"]["user_references"]] == ["ref_02"]
    assert "e_n_ref_02_n_brief" in {edge["id"] for edge in graph["edges"]}
    assert not any(edge["source"] == "n_ref_01" for edge in graph["edges"])
    brief = next(node for node in graph["nodes"] if node["id"] == "n_brief")
    assert brief["config"]["user_reference_ids"] == ["ref_02"]
    assert brief["config"]["inputs"] == ["n_ref_02"]


def test_save_graph_drops_removed_reference_and_does_not_reattach(
    tmp_path: Path, designer_store: DesignerGraphStore
) -> None:
    import json

    from jiuwenswarm.common.schema.designer_graph import SCHEMA_VERSION
    from jiuwenswarm.server.runtime.designer.user_references import user_reference_audio_path

    song = tmp_path / "bgm.mp3"
    song.write_bytes(b"ID3" + b"\0" * 64)
    refs = normalize_user_references(
        [{"kind": "audio", "path": str(song), "filename": "bgm.mp3", "mime_type": "audio/mpeg"}],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "schema_version": SCHEMA_VERSION,
            "graph_id": "graph_ref_remove",
            "project_id": "proj_ref_remove",
            "title": "ref remove",
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief", "inputs": []}},
                {
                    "id": "n_music",
                    "type": "audio",
                    "config": {"role": "music", "pipeline": "music", "inputs": ["n_brief"]},
                },
            ],
            "edges": [],
            "metadata": {},
        },
        refs,
    )
    saved = designer_store.save_graph(graph)
    assert saved["metadata"]["user_reference_nodes"] == ["n_ref_01"]

    incoming = json.loads(json.dumps(saved))
    incoming["nodes"] = [node for node in incoming["nodes"] if node["id"] != "n_ref_01"]
    incoming["edges"] = [edge for edge in incoming["edges"] if edge["source"] != "n_ref_01"]
    incoming["metadata"]["user_references"] = []
    incoming["metadata"]["user_reference_nodes"] = []
    incoming["updated_at"] = int(saved["updated_at"]) + 1
    resaved = designer_store.save_graph(incoming)

    assert resaved["metadata"]["user_references"] == []
    assert resaved["metadata"]["user_reference_nodes"] == []
    assert not any(node["id"] == "n_ref_01" for node in resaved["nodes"])
    assert not any(edge["source"] == "n_ref_01" for edge in resaved["edges"])
    assert user_reference_audio_path(resaved) is None
    brief = next(node for node in resaved["nodes"] if node["id"] == "n_brief")
    assert "user_reference_ids" not in brief["config"]
    assert "n_ref_01" not in (brief["config"].get("inputs") or [])


@pytest.fixture()
def mixed_uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, designer_store: DesignerGraphStore):
    from jiuwenswarm.common.schema.designer_graph import SCHEMA_VERSION
    from jiuwenswarm.server.runtime.gateway_adapter import designer_adapter as adapter

    monkeypatch.setattr(adapter, "_store", designer_store)
    audio = tmp_path / "bgm.mp3"
    audio.write_bytes(b"ID3" + b"\0" * 64)
    photo = tmp_path / "girl.png"
    photo.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [
            {"kind": "audio", "path": str(audio), "filename": "bgm.mp3", "mime_type": "audio/mpeg"},
            {"kind": "image", "path": str(photo), "filename": "girl.png", "mime_type": "image/png"},
        ],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "schema_version": SCHEMA_VERSION,
            "graph_id": "graph_ref_patch_remove",
            "project_id": "proj_ref_patch_remove",
            "title": "ref patch remove",
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief", "inputs": []}},
                {"id": "n_character", "type": "image", "config": {"role": "character", "inputs": []}},
            ],
            "edges": [],
            "metadata": {},
        },
        refs,
    )
    saved = designer_store.save_graph(graph)
    assert [node["id"] for node in saved["nodes"] if str(node["id"]).startswith("n_ref_")] == [
        "n_ref_01",
        "n_ref_02",
    ]

    return saved


@pytest.mark.parametrize("via_agent", [False, True])
@pytest.mark.parametrize("removal", [
    {"remove_node_ids": ["n_ref_01"]},
    {"remove_node_ids": [{"id": "n_ref_01"}]},
    {"remove_nodes": [{"id": "n_ref_01"}]},
])
def test_delete_and_edit_survivor_is_safe_to_retry(mixed_uploads, designer_store, via_agent, removal):
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.design.context import StoreNodeSpawner
    from jiuwenswarm.server.runtime.gateway_adapter import designer_adapter as adapter

    graph_id = mixed_uploads["graph_id"]
    spawner = StoreNodeSpawner(designer_store, graph_id, lambda: SimpleNamespace(is_active=lambda: False))

    def apply(patch):
        if via_agent:
            return spawner.apply_agent_graph_patch(graph_id, patch)
        payload, error, code = adapter._patch_graph({"graph_id": graph_id, "patch": patch})
        assert (error, code) == (None, None)
        return payload["graph"]

    patch = {
        **removal,
        "upsert_nodes": [{"id": "n_ref_02", "layout": {"x": 55, "y": 75}}],
    }
    for graph in (apply(patch), apply(patch), designer_store.get_graph(graph_id)):
        assert [r["id"] for r in graph["metadata"]["user_references"]] == ["ref_02"]
        assert graph["metadata"]["user_reference_nodes"] == ["n_ref_02"]
        survivor = next(n for n in graph["nodes"] if n["id"] == "n_ref_02")
        assert survivor["config"]["user_reference_id"] == "ref_02"
        assert survivor["layout"]["x"] == 55
        assert not any(n["id"] == "n_ref_01" for n in graph["nodes"])
        assert any(e["source"] == "n_ref_02" and e["target"] == "n_brief" for e in graph["edges"])


def test_stale_full_save_cannot_restore_removed_audio(mixed_uploads, designer_store):
    from jiuwenswarm.server.runtime.gateway_adapter import designer_adapter as adapter

    graph_id = mixed_uploads["graph_id"]
    payload, error, _ = adapter._patch_graph(
        {"graph_id": graph_id, "patch": {"remove_node_ids": ["n_ref_01"]}}
    )
    assert error is None
    saved = payload["graph"]
    # An old tab can have a newer wall clock after an unrelated local edit.
    for timestamp in (1, saved["updated_at"] + 1000):
        stale = {**mixed_uploads, "updated_at": timestamp}
        _, error, code = adapter._save_graph({"graph": stale})
        assert code == "BAD_REQUEST" and "Reload" in error
        assert designer_store.get_graph(graph_id)["metadata"]["user_reference_nodes"] == ["n_ref_02"]
    payload, error, _ = adapter._save_graph({"graph": mixed_uploads, "layout_only": True})
    assert error is None
    assert payload["graph"]["metadata"]["user_reference_nodes"] == ["n_ref_02"]
    # A subsequent edit from a fresh graph must still succeed.
    updated, error, _ = adapter._save_graph({"graph": {**saved, "title": "fresh"}})
    assert error is None
    assert updated["graph"]["title"] == "fresh"


@pytest.mark.parametrize("canvas", [True, False])
def test_deleting_portrait_keeps_scene_classification(tmp_path, designer_store, monkeypatch, canvas):
    from jiuwenswarm.common.schema.designer_graph import SCHEMA_VERSION
    from jiuwenswarm.server.runtime.gateway_adapter import designer_adapter as adapter

    monkeypatch.setattr(adapter, "_store", designer_store)
    paths = [tmp_path / "person.png", tmp_path / "place.png"]
    for path in paths:
        path.write_bytes(_png_bytes())
    refs = normalize_user_references(
        [{"kind": "image", "path": str(path), "filename": path.name} for path in paths],
        dest_dir=tmp_path / "refs",
    )
    graph = attach_user_references_to_graph(
        {
            "schema_version": SCHEMA_VERSION, "graph_id": "two_images", "project_id": "p", "title": "Still",
            "nodes": [
                {"id": "n_brief", "type": "text", "config": {"role": "brief"}},
                {"id": "n_character", "type": "image", "config": {"role": "character", "character_ids": ["c"]}},
                {"id": "n_scene", "type": "image", "config": {"role": "scene", "setting_id": "s"}},
            ],
            "edges": [],
            "metadata": {"script_analysis": {
                "reference_reads": [
                    {"slot": 1, "subject": "character", "character_id": "c"},
                    {"slot": 2, "subject": "scene", "setting_id": "s"},
                ],
                "creative_intent": {"mode": "reference_led", "slots": [
                    {"slot": 1, "node_id": "n_ref_01", "path": refs[0]["path"]},
                    {"slot": 2, "node_id": "n_ref_02", "path": refs[1]["path"]},
                ]},
            }},
        }, refs,
    )
    graph["nodes"].append({
        "id": "clip", "type": "video", "config": {
            "reference_call_mode": "i2v",
            "reference_first_frame": Path(refs[0]["path"]).as_uri(),
            "reference_first_frame_node": "n_ref_01",
            "reference_image_plan": [
                {"path": refs[0]["path"]}, {"node_id": "n_ref_01"}, {"node_id": "n_ref_02"},
            ],
        },
    })
    saved = designer_store.save_graph(graph)
    if canvas:
        saved["nodes"] = [n for n in saved["nodes"] if n["id"] != "n_ref_01"]
        saved["edges"] = [e for e in saved["edges"] if e["source"] != "n_ref_01"]
        saved["metadata"]["user_references"] = saved["metadata"]["user_references"][1:]
        saved["metadata"]["user_reference_nodes"] = ["n_ref_02"]
        payload, error, _ = adapter._save_graph({"graph": saved})
    else:
        payload, error, _ = adapter._patch_graph(
            {"graph_id": saved["graph_id"], "patch": {"remove_node_ids": ["n_ref_01"]}}
        )
    assert error is None
    reloaded = designer_store.save_graph(payload["graph"])
    analysis = reloaded["metadata"]["script_analysis"]
    assert analysis["reference_reads"] == [{"slot": 1, "subject": "scene", "setting_id": "s"}]
    assert analysis["creative_intent"]["slots"] == [{"slot": 1, "node_id": "n_ref_02", "path": refs[1]["path"]}]
    assert {e["target"] for e in reloaded["edges"] if e["source"] == "n_ref_02"} == {"n_brief", "n_scene"}
    assert reloaded["metadata"]["user_references"][0]["subject"] == "scene"
    assert "character_source_reference" not in next(n for n in reloaded["nodes"] if n["id"] == "n_character")["config"]


    from jiuwenswarm.server.runtime.designer.pipeline.reference_led import video_generation_overrides

    cfg = next(n for n in reloaded["nodes"] if n["id"] == "clip")["config"]
    assert cfg["reference_image_plan"] == [{"node_id": "n_ref_02"}]
    assert not {"reference_first_frame", "reference_first_frame_node", "reference_call_mode"} & cfg.keys()
    assert not video_generation_overrides(cfg, reloaded, [])["first_frame"]
    overrides = video_generation_overrides({**cfg, "reference_call_mode": "r2v"}, reloaded, [])
    assert len(overrides["reference_images"]) == 1
    assert "place" in overrides["reference_images"][0]


def test_matching_revision_cannot_resurrect_reference(mixed_uploads, designer_store):
    from jiuwenswarm.common.schema.designer_graph import DesignerGraphValidationError
    from jiuwenswarm.server.runtime.designer.user_references import apply_reference_aware_patch

    saved = designer_store.save_graph(apply_reference_aware_patch(mixed_uploads, {"remove_nodes": ["n_ref_01"]}))
    mixed_uploads["metadata"]["user_reference_revision"] = saved["metadata"]["user_reference_revision"]
    with pytest.raises(DesignerGraphValidationError, match="Reload"):
        designer_store.save_graph(mixed_uploads)
    restored = designer_store.save_graph(mixed_uploads, reference_upload=True)
    assert len(restored["metadata"]["user_references"]) == 2


def test_rebuild_preserves_revision_without_duplicate_roster(mixed_uploads):
    from jiuwenswarm.server.runtime.designer.user_references import carry_user_references

    meta = {**mixed_uploads["metadata"], "user_reference_revision": 7}
    for _ in range(2):
        carry_user_references(meta, mixed_uploads)
    assert mixed_uploads["metadata"]["user_reference_revision"] == 7
    brief = next(n for n in mixed_uploads["nodes"] if n["id"] == "n_brief")
    assert brief["config"]["director_task"].count("User attached reference media") == 1


def test_empty_reads_do_not_inherit_previous_classification(mixed_uploads, designer_store):
    meta = mixed_uploads["metadata"]
    meta["script_analysis"] = {"reference_reads": [{"slot": 1, "subject": "character"}]}
    saved = designer_store.save_graph(mixed_uploads)
    saved["metadata"]["script_analysis"] = {"reference_reads": []}
    assert designer_store.save_graph(saved)["metadata"]["script_analysis"]["reference_reads"] == []


@pytest.mark.asyncio
async def test_json_removal_through_agent_tool(mixed_uploads, designer_store):
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.design.context import StoreNodeSpawner
    from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
    from jiuwenswarm.server.runtime.designer.node_agent import DesignerGraphToolkit, build_designer_tools

    spawner = StoreNodeSpawner(designer_store, mixed_uploads["graph_id"], lambda: SimpleNamespace(is_active=lambda: False))
    ctx = NodeExecutionContext(graph=mixed_uploads, run_id="test", node_id="n_brief")
    tools = build_designer_tools(DesignerGraphToolkit(spawner, ctx))
    tool = next(t for t in tools if t.card.name == "designer_graph_patch")
    await tool.invoke({"patch": '{"remove_nodes":[{"id":"n_ref_01"}]}'})
    saved = designer_store.get_graph(mixed_uploads["graph_id"])
    assert saved["metadata"]["user_reference_nodes"] == ["n_ref_02"]


def test_shared_image_path_survives_single_removal(tmp_path):
    from jiuwenswarm.server.runtime.designer.user_references import remove_user_references

    path = str(tmp_path / "shared.png")
    refs = [{"id": f"ref_0{i}", "kind": "image", "path": path} for i in (1, 2)]
    cfg = {"reference_image_plan": [{"path": path}, {"node_id": "n_ref_01", "path": path}]}
    graph = {"metadata": {"user_references": refs}, "nodes": [{"id": "clip", "config": cfg}]}
    remove_user_references(graph, ref_ids={"ref_01"})
    assert cfg["reference_image_plan"] == [{"path": path}]
