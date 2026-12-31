# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The chat leader sees the same reusable products as a resumed full run."""

from unittest.mock import Mock

import pytest

from jiuwenswarm.common.schema.designer_graph import normalize_execution_graph
from jiuwenswarm.server.runtime.design.context import StoreNodeSpawner
from jiuwenswarm.server.runtime.design.graph_compiler import GraphScriptCompiler


@pytest.mark.parametrize("completed", range(7))
def test_chat_progress_matches_resume_after_interruption(completed):
    stages = ["brief", "storyboard", "character", "scene", "clip", "compose"]
    kinds = ["text", "text", "image", "image", "video", "video"]
    graph = normalize_execution_graph({
        "schema_version": "designer-execution-graph.v1",
        "graph_id": "g_resume",
        "project_id": "p_resume",
        "metadata": {"team_design_run_id": "run_saved"},
        "nodes": [
            {"id": name, "type": kind, "config": {"pipeline": name, "prompt": name}}
            for name, kind in zip(stages, kinds)
        ],
        "edges": [],
    })
    states = {
        name: {
            "status": "completed",
            "text": "private product body",
            "output_ref": {"kind": kind, "uri": f"workspace://{name}"},
            "history": [{"text": "older output"}],
        }
        for name, kind in zip(stages[:completed], kinds)
    }
    if completed < len(stages):
        states[stages[completed]] = {"status": "failed"}
    store = Mock()
    store.get_graph.return_value = graph
    store.get_run.return_value = {"node_states": states}
    spawner = StoreNodeSpawner(store, "g_resume", Mock())
    snapshot = spawner.load_graph_snapshot("g_resume", "")

    store.get_run.assert_called_once_with("run_saved")
    progress = spawner.resume_progress()
    assert sum(row["reusable"] for row in progress.values()) == completed
    assert sum(row["remaining"] for row in progress.values()) == len(stages) - completed
    assert "private product body" not in str(progress)
    script = GraphScriptCompiler().compile(graph, states)
    for i, node in enumerate(snapshot["nodes"]):
        name = node["id"]
        assert node["reusable"] is (i < completed)
        assert (f'label="{name}"' in script) is (i >= completed)
        assert node["run_status"] == states.get(name, {}).get("status", "pending")
        assert node.get("output_ref") == states.get(name, {}).get("output_ref")
        assert "reusable" not in graph["nodes"][i]
        assert not graph["nodes"][i].get("output_ref")
    assert "private product body" not in str(snapshot)
    assert "older output" not in str(snapshot)
    store.save_graph.assert_not_called()


def test_unlinked_graph_does_not_inherit_an_unrelated_run():
    store = Mock()
    store.get_graph.return_value = {
        "graph_id": "g_new",
        "nodes": [{"id": "brief", "type": "text", "config": {"pipeline": "brief"}}],
    }
    snapshot = StoreNodeSpawner(store, "g_new", Mock()).load_graph_snapshot("g_new", "other")
    store.get_run.assert_not_called()
    assert snapshot["nodes"][0]["reusable"] is False
    assert snapshot["nodes"][0]["run_status"] == "pending"


async def test_leader_receives_fresh_stage_counts_without_loading_a_large_tool_result():
    from jiuwenswarm.agents.harness.design.rails.designer_execution_rail import DesignerExecutionRail

    rail = DesignerExecutionRail(session_id="s_resume")
    rail.system_prompt_builder = Mock()
    rail._spawner = Mock()
    rail._spawner.resume_progress.side_effect = [
        {"character": {"reusable": 2, "remaining": 1}},
        {"character": {"reusable": 3, "remaining": 0}},
    ]
    for remaining in (1, 0):
        await rail.before_model_call(None)
        section = rail.system_prompt_builder.add_section.call_args.args[0]
        for language in ("en", "cn"):
            assert f'"remaining": {remaining}' in section.content[language]
