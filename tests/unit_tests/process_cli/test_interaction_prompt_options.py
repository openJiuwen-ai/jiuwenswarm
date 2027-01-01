# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for interaction prompts without usable options."""

import io

from jiuwenswarm.channels.process_cli.app import (
    _interaction_answers,
    _render_interaction_prompt,
)


def test_null_options_fall_back_to_free_input():
    """payload 里 options 显式为 null 时按自由输入处理，而不是抛 TypeError。"""
    stream = io.StringIO()

    options = _render_interaction_prompt({"question": "请描述问题", "options": None}, stream)

    assert options == []
    output = stream.getvalue()
    assert "请描述问题" in output
    assert "请输入选项或自定义内容" in output


def test_missing_options_key_falls_back_to_free_input():
    stream = io.StringIO()

    options = _render_interaction_prompt({"question": "请描述问题"}, stream)

    assert options == []
    assert "请输入选项或自定义内容" in stream.getvalue()


def test_non_list_options_are_ignored():
    """options 传成非列表（例如对象）时同样退化为自由输入。"""
    stream = io.StringIO()

    options = _render_interaction_prompt({"question": "请描述问题", "options": {"a": 1}}, stream)

    assert options == []
    assert "请输入选项或自定义内容" in stream.getvalue()


def test_options_are_rendered_and_answers_map_to_selected_value():
    stream = io.StringIO()
    payload = {
        "question": "选择处理方式",
        "options": [
            {"label": "允许", "value": "allow", "description": "本次允许"},
            {"label": "拒绝", "value": "reject"},
            "不是字典，应被忽略",
        ],
    }

    options = _render_interaction_prompt(payload, stream)

    assert [option["value"] for option in options] == ["allow", "reject"]
    output = stream.getvalue()
    assert "1. 允许 — 本次允许" in output
    assert "2. 拒绝" in output
    assert _interaction_answers("2", options) == [
        {"selected_options": ["reject"], "custom_input": "2"}
    ]
