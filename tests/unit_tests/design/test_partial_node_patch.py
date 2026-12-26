# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Partial edits preserve a node's generation configuration and position."""

from copy import deepcopy

import pytest

from jiuwenswarm.common.schema.designer_graph import (
    DesignerGraphValidationError, apply_graph_patch, normalize_execution_graph,
    node_agent_template, node_pipeline, node_role,
)


def _graph():
    return normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_patch", "project_id": "p_patch", "title": "patch",
        "nodes": [{"id": "n_image", "type": "image", "label": "Still",
                   "config": {"interaction_mode": "generate", "prompt": "old",
                              "generate": {"prompt": "old", "model": "image01", "seed": 7}},
                   "layout": {"x": 330, "y": 220},
                   "output_ref": {"kind": "image", "uri": "file:///old.png"}}],
        "edges": [],
    })


def test_partial_config_keeps_nested_settings_layout_and_output():
    graph = _graph()
    before = deepcopy(graph)
    result = apply_graph_patch(graph, {"upsert_nodes": [{
        "id": "n_image", "type": "image", "config": {"generate": {"prompt": "new"}},
    }]})
    node = result["nodes"][0]
    assert node["config"]["generate"] == {"prompt": "new", "model": "image01", "seed": 7}
    assert node["config"]["interaction_mode"] == "generate"
    assert node["layout"] == before["nodes"][0]["layout"]
    assert node["output_ref"] == before["nodes"][0]["output_ref"]
    assert graph == before


def test_existing_node_can_be_renamed_without_repeating_type_or_config():
    result = apply_graph_patch(_graph(), {"upsert_nodes": [{"id": "n_image", "label": "New still"}]})
    assert result["nodes"][0]["label"] == "New still"
    assert result["nodes"][0]["type"] == "image"


def test_explicit_output_clear_and_empty_list_replace_existing_values():
    graph = _graph()
    graph["nodes"][0]["config"]["materials"] = [{"uri": "file:///ref.png"}]
    result = apply_graph_patch(graph, {"upsert_nodes": [{
        "id": "n_image", "output_ref": None, "config": {"materials": []}, "layout": {"x": 440},
    }]})
    assert result["nodes"][0]["output_ref"] is None
    assert result["nodes"][0]["config"]["materials"] == []
    assert result["nodes"][0]["layout"] == {"x": 440, "y": 220}


def test_new_node_still_requires_a_type():
    with pytest.raises(DesignerGraphValidationError, match="node.type"):
        apply_graph_patch(_graph(), {"upsert_nodes": [{"id": "new"}]})


def _two_node_graph():
    return normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_dup", "project_id": "p_dup", "title": "dup",
        "nodes": [
            {"id": "n_a", "type": "image", "label": "Character 1: fox"},
            {"id": "n_b", "type": "image", "label": "Image 2"},
        ],
        "edges": [],
    })


def test_rename_blocked_when_it_duplicates_another_nodes_label():
    """A rename via the generic graph patch (chat tool or canvas-UI edit) must not
    let one node silently take another's name — the @ mention list and assets
    panel both read nodes by this label, so a collision reads as the same
    thing twice everywhere, not just inside the character list."""
    with pytest.raises(DesignerGraphValidationError, match="Character 1: fox"):
        apply_graph_patch(_two_node_graph(), {
            "upsert_nodes": [{"id": "n_b", "type": "image", "label": "Character 1: fox"}],
        })


def test_rename_blocked_when_two_upserts_in_one_patch_collide():
    with pytest.raises(DesignerGraphValidationError, match="dog"):
        apply_graph_patch(_two_node_graph(), {
            "upsert_nodes": [
                {"id": "n_b", "type": "image", "label": "dog"},
                {"id": "n_c", "type": "image", "label": "dog"},
            ],
        })


def test_rename_to_a_unique_label_still_works():
    result = apply_graph_patch(_two_node_graph(), {
        "upsert_nodes": [{"id": "n_b", "type": "image", "label": "building.png"}],
    })
    labels = [node["label"] for node in result["nodes"]]
    assert labels == ["Character 1: fox", "building.png"]


def test_pre_existing_duplicate_labels_do_not_block_an_unrelated_edit():
    """A graph that already had two nodes sharing a label (older data) must
    still accept an edit that doesn't touch either of them."""
    graph = _two_node_graph()
    graph["nodes"][1]["label"] = "Character 1: fox"
    result = apply_graph_patch(graph, {"upsert_nodes": [{"id": "n_a", "config": {"prompt": "x"}}]})
    assert [node["label"] for node in result["nodes"]] == ["Character 1: fox", "Character 1: fox"]


def test_rename_blocked_when_a_third_node_joins_an_already_duplicate_label():
    """A graph that already has two same-named nodes (e.g. from an earlier
    unconstrained write path) must still block a THIRD node renaming onto
    that same label -- the pre-existing pair must not make that label key
    look "already duplicated" and let a new collision through unnoticed."""
    graph = normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_triple", "project_id": "p_triple", "title": "triple",
        "nodes": [
            {"id": "n_a", "type": "image", "label": "x"},
            {"id": "n_b", "type": "image", "label": "x"},
            {"id": "n_c", "type": "image", "label": "Image 3"},
        ],
        "edges": [],
    })
    with pytest.raises(DesignerGraphValidationError, match="x"):
        apply_graph_patch(graph, {"upsert_nodes": [{"id": "n_c", "type": "image", "label": "x"}]})


def test_removing_the_colliding_node_in_the_same_patch_is_allowed():
    result = apply_graph_patch(_two_node_graph(), {
        "upsert_nodes": [{"id": "n_b", "type": "image", "label": "Character 1: fox"}],
        "remove_node_ids": ["n_a"],
    })
    assert [node["label"] for node in result["nodes"]] == ["Character 1: fox"]


@pytest.mark.parametrize(
    ("node_id", "old_type", "new_type", "new_template"),
    [
        ("n_image", "image", "video", "clip"),
        ("n_character", "image", "video", "clip"),
        ("n_clip_1", "video", "image", "character"),
    ],
)
def test_type_change_replaces_old_execution_config_and_dispatch(
    node_id: str, old_type: str, new_type: str, new_template: str,
) -> None:
    from jiuwenswarm.server.runtime.designer.handlers import resolve_handler_key

    graph = _graph()
    old = graph["nodes"][0]
    old["id"] = node_id
    old["type"] = old_type
    old["config"]["role"] = old_type
    old["config"]["agent_template"] = "old-custom-template"
    graph = normalize_execution_graph(graph)
    before = deepcopy(graph)

    result = apply_graph_patch(graph, {"upsert_nodes": [{"id": node_id, "type": new_type}]})
    node = result["nodes"][0]
    assert node["type"] == new_type
    assert node_role(node) == new_type
    assert node_pipeline(node) == ""
    assert node_agent_template(node) == new_template
    assert resolve_handler_key(node) == new_type
    assert node["config"] == {"role": new_type}
    assert node["layout"] == {}
    assert node.get("output_ref") is None
    assert graph == before


def test_type_change_uses_explicit_replacement_config() -> None:
    from jiuwenswarm.server.runtime.designer.handlers import resolve_handler_key

    patch = {
        "id": "n_image", "type": "video", "label": "New clip",
        "config": {"pipeline": "clip", "agent_template": "custom-video",
                   "generate": {"model": "video01", "prompt": "new clip"}},
        "layout": {"x": 500, "y": 100},
    }
    node = apply_graph_patch(_graph(), {"upsert_nodes": [patch]})["nodes"][0]
    assert node_role(node) == "video"
    assert node_pipeline(node) == "clip"
    assert node_agent_template(node) == "custom-video"
    assert resolve_handler_key(node) == "clip"
    assert node["config"]["generate"] == patch["config"]["generate"]
    assert node["label"] == "New clip"
    assert node["layout"] == patch["layout"]
    assert node.get("output_ref") is None


def test_same_type_with_whitespace_keeps_partial_update_semantics() -> None:
    graph = _graph()
    node = apply_graph_patch(graph, {"upsert_nodes": [{
        "id": "n_image", "type": " image ", "label": "Renamed",
    }]})["nodes"][0]
    assert node["type"] == "image"
    assert node["config"] == graph["nodes"][0]["config"]
    assert node["layout"] == graph["nodes"][0]["layout"]


def test_empty_object_patch_keeps_existing_config_and_layout() -> None:
    graph = _graph()
    node = apply_graph_patch(graph, {"upsert_nodes": [{
        "id": "n_image", "config": {}, "layout": {},
    }]})["nodes"][0]
    assert node == graph["nodes"][0]


@pytest.mark.parametrize("node_type", [None, "", "unknown", 42])
def test_existing_node_rejects_invalid_explicit_type(node_type: object) -> None:
    with pytest.raises(DesignerGraphValidationError, match="node.type|node type"):
        apply_graph_patch(_graph(), {"upsert_nodes": [{"id": "n_image", "type": node_type}]})


def _upload_graph():
    return normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_upload", "project_id": "p_upload", "title": "upload",
        "nodes": [{
            "id": "n_b", "type": "image", "label": "building.png",
            "config": {
                "interaction_mode": "upload",
                "upload": {"filename": "building.png", "asset_id": "a1", "mime_type": "image/png"},
            },
            "output_ref": {
                "kind": "image", "uri": "file:///building.png",
                "mime_type": "image/png", "label": "building.png",
            },
        }],
        "edges": [],
    })


def test_renaming_an_upload_node_also_renames_its_output_ref_and_upload_filename():
    """A chat-driven rename (a label-only patch, as designer_graph_patch sends)
    must not leave the assets panel -- which reads output_ref.label/
    config.upload.filename, not label -- still showing the pre-rename name."""
    node = apply_graph_patch(_upload_graph(), {
        "upsert_nodes": [{"id": "n_b", "type": "image", "label": "dog"}],
    })["nodes"][0]
    assert node["label"] == "dog"
    assert node["output_ref"]["label"] == "dog"
    assert node["config"]["upload"]["filename"] == "dog"


def test_renaming_a_generated_node_does_not_touch_its_output_filename():
    """A generated node's label is a semantic name, not a file identity --
    renaming "Character 1: fox" must not rename its output file to match."""
    graph = normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_char", "project_id": "p_char", "title": "char",
        "nodes": [{
            "id": "n_char", "type": "image", "label": "Character 1: fox",
            "config": {"interaction_mode": "generate"},
            "output_ref": {"kind": "image", "uri": "file:///char1.png", "mime_type": "image/png", "label": "char1.png"},
        }],
        "edges": [],
    })
    node = apply_graph_patch(graph, {
        "upsert_nodes": [{"id": "n_char", "type": "image", "label": "Character 1: wolf"}],
    })["nodes"][0]
    assert node["label"] == "Character 1: wolf"
    assert node["output_ref"]["label"] == "char1.png"


def test_renaming_an_upload_node_respects_an_explicit_output_ref_in_the_same_patch():
    """A caller that patches both label and output_ref in one call knows what
    it wants; the auto-sync must not override that explicit value."""
    node = apply_graph_patch(_upload_graph(), {
        "upsert_nodes": [{
            "id": "n_b", "type": "image", "label": "dog",
            "output_ref": {"kind": "image", "uri": "file:///building.png", "mime_type": "image/png", "label": "custom-label"},
        }],
    })["nodes"][0]
    assert node["output_ref"]["label"] == "custom-label"
