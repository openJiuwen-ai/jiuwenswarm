# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Parsing and one-pass storyboard compilation."""

from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.designer import orchestration
from jiuwenswarm.server.runtime.designer.model_tools import DesignerLlmError
from jiuwenswarm.server.runtime.designer.script_analysis import _extract_json_object

def test_extract_json_object_accepts_raw_newlines_in_strings() -> None:
    text = '{"ok":true,"patched_brief_markdown":"# Title\n- shot 1","notes":"n"}'

    assert _extract_json_object(text) == {
        "ok": True,
        "patched_brief_markdown": "# Title\n- shot 1",
        "notes": "n",
    }


def test_extract_json_object_skips_reasoning_block() -> None:
    text = '<think>Plan {ok, patched_brief_markdown} first.</think>\n{"ok":true,"notes":"n"}'

    assert _extract_json_object(text) == {"ok": True, "notes": "n"}


def test_extract_json_object_skips_reasoning_without_opening_tag() -> None:
    assert _extract_json_object('Plan {draft}.</think>{"ok":true}') == {"ok": True}


def test_extract_json_object_keeps_fences_inside_string_values() -> None:
    text = '```json\n{"ok":true,"patched_brief_markdown":"see ```code``` here"}\n```'

    assert _extract_json_object(text) == {
        "ok": True,
        "patched_brief_markdown": "see ```code``` here",
    }


def test_extract_json_object_rejects_truncated_reply() -> None:
    assert _extract_json_object('{"ok":true,"patched_brief_markdown":"# cut') is None


@pytest.mark.parametrize("reply", ["", "not JSON", '{"clips":[]}', '{"clips":[null]}',
                                   '{"clips":[{"clip_index":1,"action":"Open"},{"clip_index":1,"action":"Close"}]}'])
@pytest.mark.asyncio
async def test_invalid_board_is_not_retried_or_replaced_with_analysis(monkeypatch, reply):
    from unittest.mock import AsyncMock

    model = AsyncMock(return_value={"ok": True, "text": reply})
    monkeypatch.setattr(orchestration, "call_model_tool", model)
    graph = {"metadata": {"approved_brief": "An arrival.",
                          "script_analysis": {"clips": [{"action": "draft"}]}}}
    with pytest.raises(DesignerLlmError):
        await orchestration.Director().author_storyboard(graph)
    model.assert_awaited_once()
    assert "approved_storyboard" not in graph["metadata"]


@pytest.mark.parametrize("shots", [[], [None], [{"setting_id": "unknown", "action": "Walk"}]])
def test_invalid_graph_fails_without_a_second_model_request(monkeypatch, shots):
    monkeypatch.setattr(orchestration, "call_model_tool", lambda **kw: pytest.fail("Unexpected model call"))
    graph = {"metadata": {"script_analysis": {"clips": shots, "scenes": [{"id": "room", "name": "Hall"}]}}}
    with pytest.raises(DesignerLlmError):
        orchestration.Director().build_execution_graph(graph)
    assert "nodes" not in graph


def test_descriptive_place_ids_are_names_but_generated_ids_are_not():
    from jiuwenswarm.server.runtime.designer.script_analysis import _scene_name_is_placeholder

    assert not _scene_name_is_placeholder("Gallery", "gallery")
    assert not _scene_name_is_placeholder("档案室", "档案室")
    assert _scene_name_is_placeholder("set_2", "set_2")
    assert _scene_name_is_placeholder("31", "31")
