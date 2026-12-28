# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Clip numbering after shots are inserted, and the video length notice."""

from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.common.schema.designer_graph import clip_order_problems
from jiuwenswarm.server.runtime.designer.handlers.clip import note_video_duration
from jiuwenswarm.server.runtime.designer.handlers.types import NodeExecutionContext
from jiuwenswarm.server.runtime.designer.node_agent import _graph_patch_summary


def _clip(node_id: str, index: int | None, previous: str | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {"pipeline": "clip", "inputs": [previous] if previous else []}
    if index is not None:
        config["clip_index"] = index
    return {"id": node_id, "type": "video", "config": config}


def _graph(*clips: dict[str, Any]) -> dict[str, Any]:
    return {"graph_id": "g_clips", "nodes": list(clips), "edges": []}


@pytest.mark.parametrize(("language", "rule"), [("cn", "禁止在镜头之间新增连线"), ("en", "Never link clips")])
def test_leader_keeps_numbering_separate_from_clip_links(
    monkeypatch: pytest.MonkeyPatch, language: str, rule: str,
) -> None:
    from jiuwenswarm.agents.swarm.assembly import _design_leader_system_prompt

    monkeypatch.setattr("jiuwenswarm.common.i18n.resolved_runtime_language", lambda: language)
    prompt = _design_leader_system_prompt()
    assert "config.clip_index" in prompt and "clip_order_warning" in prompt
    assert rule in prompt
    assert "上一镜→下一镜" not in prompt


def test_built_clip_chain_has_no_problems() -> None:
    graph = _graph(
        _clip("n_clip_1", 1),
        _clip("n_clip_2", 2, "n_clip_1"),
        _clip("n_clip_3", 3, "n_clip_2"),
    )

    assert clip_order_problems(graph) == []
    assert "clip_order_warning" not in _graph_patch_summary(graph)


@pytest.mark.parametrize(("language", "guidance"), [("cn", "保留镜头 ID 和连线"), ("en", "edges unchanged")])
def test_inserted_shot_without_renumbering_is_reported(
    monkeypatch: pytest.MonkeyPatch, language: str, guidance: str,
) -> None:
    monkeypatch.setattr("jiuwenswarm.common.i18n.resolved_runtime_language", lambda: language)
    graph = _graph(
        _clip("n_clip_1", 1),
        _clip("n_clip_beans", None, "n_clip_1"),
        _clip("n_clip_2", 2, "n_clip_beans"),
        _clip("n_clip_3", 3, "n_clip_2"),
    )

    problems = clip_order_problems(graph)

    assert "clip_index 1 is shared by n_clip_1, n_clip_beans" in problems
    assert "clip_index skips 4 (expected 1..4)" in problems
    assert len(problems) == 2
    summary = _graph_patch_summary(graph)
    assert guidance in summary["clip_order_warning"]
    assert summary["nodes"] == ["n_clip_1", "n_clip_beans", "n_clip_2", "n_clip_3"]
    assert "clip_index 1 is shared by n_clip_1, n_clip_beans" in summary["clip_order_warning"]
    assert "wire each clip after" not in summary["clip_order_warning"]


def test_explicit_video_reference_does_not_set_playback_order() -> None:
    graph = _graph(
        _clip("n_clip_1", None),
        _clip("n_clip_4", None, "n_clip_1"),
        _clip("n_clip_2", None, "n_clip_4"),
        _clip("n_clip_3", None, "n_clip_2"),
    )

    assert clip_order_problems(graph) == []
    assert "clip_order_warning" not in _graph_patch_summary(graph)


def test_same_setting_handoff_keeps_clips_independent_when_editing_music() -> None:
    from jiuwenswarm.common.schema.designer_graph import apply_graph_patch
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import isolate_generated_clips

    graph = _graph(*[_clip(f"n_clip_{i}", i) for i in range(1, 6)])
    graph.update(schema_version="designer-execution-graph.v1", project_id="proj_test")
    for node in graph["nodes"]:
        node["label"] = node["id"]
        node["config"].update(setting_id="lawn", scene_prompt_handoff_from="n_clip_1",
                              identity_refs={"scene_master_node_id": "n_clip_1"})
    graph["nodes"].append({"id": "n_music", "type": "audio", "label": "BGM", "config": {"pipeline": "music"}})

    isolate_generated_clips(graph)
    updated = apply_graph_patch(graph, {"upsert_nodes": [{"id": "n_music", "config": {"prompt": "upbeat"}}]})

    assert "clip_order_warning" not in _graph_patch_summary(updated)
    assert updated["edges"] == []
    for node in updated["nodes"][1:5]:
        assert "scene_prompt_handoff_from" not in node["config"]
        assert "scene_master_node_id" not in node["config"]["identity_refs"]
        assert node["config"]["inputs"] == []


def test_scene_master_inputs_do_not_define_shot_order() -> None:
    graph = _graph(_clip("n_clip_1", 1), *[
        _clip(f"n_clip_{i}", i, "n_clip_1") for i in range(2, 6)
    ])

    assert clip_order_problems(graph) == []


def test_nonadjacent_video_reference_does_not_define_shot_order() -> None:
    graph = _graph(_clip("n_clip_1", 1), _clip("n_clip_2", 2), _clip("n_clip_3", 3))
    graph["edges"] = [{"source": "n_clip_1", "target": "n_clip_3", "kind": "data"}]

    assert clip_order_problems(graph) == []


def test_clip_index_beyond_the_clip_count_is_named() -> None:
    graph = _graph(
        _clip("n_clip_1", 1),
        _clip("n_clip_2", 2),
        _clip("n_clip_x", 10),
    )

    assert clip_order_problems(graph) == [
        "clip_index skips 3 (expected 1..3)",
        "n_clip_x has clip_index 10 outside 1..3",
    ]


def test_renumbered_insert_has_no_problems() -> None:
    graph = _graph(
        _clip("n_clip_1", 1),
        _clip("n_clip_4", 2, "n_clip_1"),
        _clip("n_clip_2", 3, "n_clip_4"),
        _clip("n_clip_3", 4, "n_clip_2"),
    )

    assert clip_order_problems(graph) == []


def _ctx(node: dict[str, Any], lines: list[str]) -> NodeExecutionContext:
    graph = {"metadata": {}, "nodes": [node], "edges": []}
    return NodeExecutionContext(
        graph=graph,
        run_id="r",
        node_id=node["id"],
        run={},
        emit_activity=lambda kind, text, tool="": lines.append(text),
    )


@pytest.mark.parametrize(
    ("model", "requested", "generated", "expected"),
    [
        (
            "MiniMax-H3-Max",
            3,
            5,
            ["MiniMax-H3-Max makes 5-15s clips: generating 5s instead of the requested 3s"],
        ),
        ("wan3.0-video", 3, 3, []),
    ],
)
def test_video_length_notice_only_when_the_model_changes_it(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    requested: int,
    generated: int,
    expected: list[str],
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.designer.pipeline.model_capacity.configured_video_model_id",
        lambda: model,
    )
    node = {"id": "v1", "type": "video", "config": {"duration_sec": requested}}
    lines: list[str] = []

    note_video_duration(_ctx(node, lines), node, generated)

    assert lines == expected


def test_no_length_notice_without_a_requested_length() -> None:
    node = {"id": "v1", "type": "video", "config": {}}
    lines: list[str] = []

    note_video_duration(_ctx(node, lines), node, 6)

    assert lines == []
