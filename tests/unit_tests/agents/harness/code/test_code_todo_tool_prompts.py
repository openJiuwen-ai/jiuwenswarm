# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from openjiuwen.harness.prompts.tools import get_tool_input_params
from openjiuwen.harness.rails.task_planning_rail import TaskPlanningRail

from jiuwenswarm.agents.harness.code.rails.code_task_planning_rail import CodeTaskPlanningRail


def test_code_and_work_share_todo_registration():
    assert CodeTaskPlanningRail.init is TaskPlanningRail.init

    en = get_tool_input_params("todo_write", "en")
    cn = get_tool_input_params("todo_write", "cn")
    assert set(en["properties"]) == set(cn["properties"]) == {"todos", "revision"}
    item = en["properties"]["todos"]["items"]
    assert set(item["required"]) == {"id", "content", "status"}
    assert "selected_model_id" in item["properties"]


def test_code_guidance_uses_the_shared_todo_protocol():
    from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_system_prompt

    text = build_code_system_prompt() + CodeTaskPlanningRail._build_task_reminder_content()
    assert "todo_write" in text
    assert "todo_snapshot" in text
    assert "revision" in text
    for retired in ("todo_create", "todo_list", "todo_get", "todo_modify"):
        assert retired not in text
