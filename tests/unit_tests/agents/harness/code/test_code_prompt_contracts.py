# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Normal Code prompts preserve runtime paths, routing and channel constraints."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.harness.prompts.builder import SystemPromptBuilder

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import build_code_system_prompt
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import _input_prompt, _output_prompt
from jiuwenswarm.agents.harness.common.prompt.browser_task_prompt import build_browser_task_prompt


def test_shared_ui_annotation_uses_language_without_mutating_tool_parameters():
    from copy import deepcopy
    from jiuwenswarm.common.tool_display import inject_call_goal_schema

    original = {"type": "object", "properties": {"display_name": {"type": "string"}}}
    english, chinese = deepcopy(original), deepcopy(original)
    inject_call_goal_schema(english, language="en")
    inject_call_goal_schema(chinese, language="cn")
    assert english["properties"]["call_goal"]["description"].startswith("UI purpose")
    assert "当前对话" in chinese["properties"]["call_goal"]["description"]
    assert english["properties"]["display_name"] == original["properties"]["display_name"]
    assert "call_goal" not in original["properties"]


def test_file_delivery_metadata_is_localized_at_tool_construction():
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import SendFileToolkit

    toolkit = SendFileToolkit("request", "session", "tui")
    english = toolkit.get_tools(language="en")[0].card
    chinese = toolkit.get_tools(language="cn")[0].card
    assert english.description.startswith("Deliver files using server-accessible absolute paths")
    assert "member_name" in english.description
    assert english.input_params["required"] == chinese.input_params["required"] == ["abs_file_path_list"]
    assert english.input_params["properties"]["abs_file_path_list"]["type"] == "string"
    assert chinese.description.startswith("【文件发送工具】")


def test_channel_constraints_and_browser_fallback_remain_conditional() -> None:
    assert _input_prompt("cn").render("cn") == _input_prompt("cn").render("cn")
    no_files = _output_prompt("en", send_file_enabled=False).render("en")
    assert "cannot deliver files" in no_files
    assert "complete content inline" in no_files
    plain = build_browser_task_prompt("en")
    fallback = build_browser_task_prompt("en", search_fallback_enabled=True)
    assert "No Search Engine Is Configured" not in plain
    assert "No Search Engine Is Configured" in fallback
    assert "CAPTCHA" in fallback
    assert "checkout/order/payment still require final confirmation" in fallback
    assert "never replay acknowledged actions" in fallback


def test_code_keeps_graph_guidance_conditional() -> None:
    import inspect
    prompt = build_code_system_prompt()
    assert "brief" not in inspect.signature(build_code_system_prompt).parameters
    assert "Code Graph retrieval is enabled" not in prompt
    assert "Code Graph retrieval is enabled" in build_code_system_prompt(code_graph_profile="graph")


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["unbound", "distinct_cwd", "projectless"])
@pytest.mark.parametrize("attachments", [False, True])
async def test_directory_paths_and_boundaries_follow_runtime(tmp_path, monkeypatch, layout, attachments):
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
    from jiuwenswarm.agents.harness.common.rails import runtime_prompt_rail as module

    internal, project, cwd, outputs = [tmp_path / name for name in ("internal", "project", "cwd", "outputs")]
    for path in (internal, project, cwd, outputs):
        path.mkdir()
    monkeypatch.setattr(module, "get_agent_workspace_dir", lambda: internal)
    monkeypatch.setattr(module, "get_user_workspace_dir", lambda: tmp_path)
    rail = module.RuntimePromptRail(language="en", channel="tui")
    builder = SystemPromptBuilder(language="en")
    rail.init(SimpleNamespace(system_prompt_builder=builder))
    if attachments:
        rail.attachment_manager = object()
    rail.set_runtime_paths(
        cwd=str(cwd), project_dir=str(project) if layout == "distinct_cwd" else None,
        task_workspace_root=str(project) if layout == "projectless" else None,
        task_work_dir=str(cwd) if layout == "projectless" else None,
        task_outputs_dir=str(outputs) if layout == "projectless" else None,
    )
    monkeypatch.setattr(rail, "_refresh_dynamic_attachments", AsyncMock(return_value={}))
    await rail.before_model_call(AgentCallbackContext(agent=SimpleNamespace(), inputs=None, session=None))
    prompt = builder.build()
    if attachments:
        assert "see runtime.setting" in prompt
        lines = rail._conversation_directory_lines(cn=False)
        assert str(cwd) in lines
    else:
        assert str(cwd) in prompt
    if layout == "distinct_cwd":
        assert str(project) in (rail._conversation_directory_lines(False) if attachments else prompt)
        assert "do not substitute one for the other" in prompt
    if layout == "projectless":
        assert str(outputs) in (rail._conversation_directory_lines(False) if attachments else prompt)
        assert "finished user deliverables in final outputs" in prompt
    assert str(internal) in prompt
    assert f"skills=`{internal / 'skills' / '{skill_name}'}`" in prompt
    assert "Installed absolute roots" in prompt
    if layout != "projectless":
        assert "When no save location is specified" in prompt
    assert "Do not put ordinary task artifacts in internal/config roots" in prompt
