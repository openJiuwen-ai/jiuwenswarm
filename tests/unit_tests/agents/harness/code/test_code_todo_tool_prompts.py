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


def test_code_todo_protocol_is_described_on_tool_card():
    from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_system_prompt
    from openjiuwen.harness.prompts.tools.todo import TodoWriteMetadataProvider

    tool = TodoWriteMetadataProvider()
    assert "Skip simple single-step tasks" in tool.get_description("en")
    assert "verification" in tool.get_description("en")
    assert "todo_snapshot" in tool.get_input_params("en")["properties"]["revision"]["description"]
    text = build_code_system_prompt()
    for moved in ("todo_write", "todo_snapshot", "todo_create", "todo_list", "todo_get", "todo_modify"):
        assert moved not in text
    reminder = CodeTaskPlanningRail._build_task_reminder_content()
    for current in ("todo_write", "todo_snapshot", "revision"):
        assert current in reminder
    for retired in ("todo_create", "todo_list", "todo_get", "todo_modify"):
        assert retired not in reminder
