# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_system_prompt
from jiuwenswarm.agents.harness.code.prompt.code_todo_tool_prompts import (
    CODE_TODO_CREATE_DESCRIPTION_EN,
    CODE_TODO_MODIFY_DESCRIPTION_EN,
    CODE_TODO_TOOL_PROMPTS,
    get_code_todo_create_input_params,
)


def test_todo_create_prompt_scales_by_complexity():
    assert "session milestones" in CODE_TODO_CREATE_DESCRIPTION_EN
    assert "system planning rules" in CODE_TODO_CREATE_DESCRIPTION_EN
    prompt = build_code_system_prompt()
    assert "2–3 outcome milestones" in prompt
    assert "4–6 max" in prompt
    assert "Skip quick fixes" in prompt


def test_todo_modify_prompt_avoids_todo_only_rounds():
    assert "Batch milestone changes" in CODE_TODO_MODIFY_DESCRIPTION_EN
    assert "not per-file progress" in CODE_TODO_MODIFY_DESCRIPTION_EN
    assert "cancel/delete: ids" in CODE_TODO_MODIFY_DESCRIPTION_EN
    assert "avoiding todo-only rounds" in build_code_system_prompt()


def test_todo_create_schema_describes_outcome_milestones():
    params = get_code_todo_create_input_params()
    tasks_desc = params["properties"]["todos"]["description"]
    assert "Outcome milestones" in tasks_desc
    assert "id/content/activeForm/description" in tasks_desc


def test_code_system_prompt_has_task_planning_section():
    text = build_code_system_prompt()
    assert "Use todos only for multi-phase work" in text
    assert "2–3 outcome milestones" in text
    assert "4–6 max" in text
    assert "avoiding todo-only rounds" in text
    assert "don't batch" not in text.lower()


def test_exploration_route_remains_in_runtime_subagent_guidance():
    prompt = build_code_system_prompt()
    assert "explore_agent" in prompt
    assert "more than three queries" in prompt
    assert "authorization" in prompt


def test_all_code_todo_tools_registered():
    assert set(CODE_TODO_TOOL_PROMPTS) == {
        "todo_create",
        "todo_list",
        "todo_get",
        "todo_modify",
    }
