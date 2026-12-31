# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Normal Code prompts preserve runtime paths, routing and channel constraints."""

from types import SimpleNamespace
import pytest
from openjiuwen.harness.prompts.builder import SystemPromptBuilder
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentManager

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
    assert "in English" in english["properties"]["call_goal"]["description"]
    assert "请用中文写" in chinese["properties"]["call_goal"]["description"]
    assert english["properties"]["display_name"] == original["properties"]["display_name"]
    assert "call_goal" not in original["properties"]


def test_file_delivery_metadata_is_localized_at_tool_construction():
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import SendFileToolkit

    toolkit = SendFileToolkit("request", "session", "tui")
    english = toolkit.get_tools(language="en")[0].card
    chinese = toolkit.get_tools(language="cn")[0].card
    assert english.description.startswith("Deliver files using server-accessible absolute paths")
    assert "member_name" in english.input_params["properties"]["target_channels"]["description"]
    assert english.input_params["required"] == chinese.input_params["required"] == ["abs_file_path_list"]
    english_path_field = english.input_params["properties"]["abs_file_path_list"]
    chinese_path_field = chinese.input_params["properties"]["abs_file_path_list"]
    assert english_path_field["type"] == ["string", "array"]
    assert english_path_field["items"] == {"type": "string"}
    assert "array of absolute paths" in english_path_field["description"]
    assert "多个绝对路径组成的数组" in chinese_path_field["description"]
    assert "JSON 数组字符串" in chinese_path_field["description"]
    assert "target_channels" in chinese.description


def test_channel_constraints_and_browser_fallback_remain_conditional() -> None:
    assert _input_prompt("cn").render("cn") == _input_prompt("cn").render("cn")
    no_files = _output_prompt("en", send_file_enabled=False).render("en")
    assert "Attachments are unavailable" in no_files
    assert "complete content or copyable source in the final reply" in no_files
    plain = build_browser_task_prompt("en")
    fallback = build_browser_task_prompt("en", search_fallback_enabled=True)
    assert "Browser Agent Search Fallback" not in plain
    assert "## Browser Agent Search Fallback (No Search Engine Configured)" in fallback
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
    monkeypatch.setattr(module, "get_runtime_state_path", lambda _session_id: tmp_path / "absent.yaml")
    rail = module.RuntimePromptRail(language="en", channel="tui")
    builder = SystemPromptBuilder(language="en")
    manager = PromptAttachmentManager() if attachments else None
    agent = SimpleNamespace(system_prompt_builder=builder, prompt_attachment_manager=manager)
    rail.init(agent)
    rail.set_runtime_paths(
        cwd=str(cwd), project_dir=str(project) if layout == "distinct_cwd" else None,
        task_workspace_root=str(project) if layout == "projectless" else None,
        task_work_dir=str(cwd) if layout == "projectless" else None,
        task_outputs_dir=str(outputs) if layout == "projectless" else None,
    )
    session = SimpleNamespace(get_session_id=lambda: "code-path-contract")
    await rail.before_model_call(AgentCallbackContext(agent=agent, inputs=None, session=session))
    prompt = builder.build()
    assert all(str(path) not in prompt for path in (internal, project, cwd, outputs))
    assert "Resolve relative paths from the cwd in runtime.paths" in prompt
    assert "Keep ordinary outputs out of internal data and startup configuration directories" in prompt
    if layout == "projectless":
        assert "Put intermediate files in work. Save final deliverables in outputs" in prompt
    if manager is None:
        return

    sections = await manager.collect_for_session("code-path-contract")
    paths = next(section.content for section in sections if section.section == "runtime.paths")
    assert str(cwd) in paths
    assert str(internal) in paths
    assert "skills/{skill_name}" in paths
    if layout == "distinct_cwd":
        assert f"project_root: `{project}`" in paths
    elif layout == "projectless":
        assert f"task_root: `{project}`" in paths
        assert f"outputs: `{outputs}`" in paths
    else:
        assert "project_root:" not in paths

@pytest.mark.asyncio
async def test_send_file_to_user_accepts_native_path_array(tmp_path):
    import json
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import SendFileToolkit

    tool = SendFileToolkit("request", "session", "web").get_tools(language="en")[0]
    first, second = tmp_path / "a.md", tmp_path / "b.md"
    native_array = await tool.invoke({
        "abs_file_path_list": [str(first), str(second)],
        "target_channels": ["web"],
    })
    assert isinstance(native_array, str)
    assert str(first) in native_array and str(second) in native_array
    single = await tool.invoke({"abs_file_path_list": str(first), "target_channels": ["web"]})
    assert str(first) in single
    as_json = await tool.invoke({
        "abs_file_path_list": json.dumps([str(first), str(second)]),
        "target_channels": ["web"],
    })
    assert str(second) in as_json
