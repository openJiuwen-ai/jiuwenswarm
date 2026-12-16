# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""复现 Code 问答恢复后只有开工文案的情况。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from openjiuwen.core.common.constants.constant import INTERACTION
from openjiuwen.core.foundation.llm import ToolCall, ToolMessage
from openjiuwen.core.foundation.llm.model import Model
from openjiuwen.core.foundation.llm.schema.config import ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.tool import Tool, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
from openjiuwen.harness import DeepAgent, DeepAgentConfig
from openjiuwen.harness.schema.interaction import SendInputRequest
from openjiuwen.harness.workspace.workspace import Workspace

from jiuwenswarm.agents.harness.code.tools.code_todo_tools import CodeTodoModifyTool
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import TODO_CLOSE_NUDGE_ID_PREFIX
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_code import JiuwenSwarmCodeAdapter


class WriteSkill(Tool):
    def __init__(self, skill_file):
        super().__init__(ToolCard(
            id="code_resume_test_write_skill",
            name="write_skill",
            description="Write the skill.",
            input_params={"type": "object", "properties": {}},
        ))
        self.skill_file = skill_file

    async def invoke(self, inputs=None, **kwargs):
        self.skill_file.write_text("# Code reading", encoding="utf-8")
        return "Written."

    async def stream(self, inputs=None, **kwargs):
        yield await self.invoke(inputs, **kwargs)


def _call(name, call_id, arguments):
    return AssistantMessageChunk(tool_calls=[
        ToolCall(id=call_id, name=name, type="function", arguments=json.dumps(arguments)),
    ])


async def _interaction_chunks(agent, inputs, request_id, terminal_type):
    stream = await agent.attach_output()
    assert stream is not None
    try:
        await agent.send_input(SendInputRequest(request_id=request_id, inputs=inputs))
        chunks = []
        async with asyncio.timeout(15):
            async for chunk in stream:
                chunks.append(chunk)
                assert chunk.type != "execution.error", chunk.payload
                if chunk.type == terminal_type:
                    return chunks
        pytest.fail(f"Missing terminal chunk {terminal_type}")
    finally:
        await stream.close(abort_active_round=False)


@pytest.mark.parametrize(
    "status, max_iterations, plan_mode, native_interaction, with_permission_rail, expected_to_resume",
    [
        pytest.param("skipped", 10, False, False, True, True, id="skipped"),
        pytest.param("skipped", 10, False, True, True, True, id="native-interaction"),
        pytest.param("skipped", 10, False, True, False, True, id="without-permission-rail"),
        pytest.param("answered", 10, False, False, True, False, id="answered"),
        pytest.param("skipped", 4, False, False, True, False, id="insufficient-iterations"),
        pytest.param("skipped", 10, True, False, True, False, id="plan-mode"),
    ],
)
async def test_code_ask_resume_executes_after_premature_text(
    tmp_path, monkeypatch, caplog,
    status, max_iterations, plan_mode, native_interaction, with_permission_rail, expected_to_resume,
):
    skill_file = tmp_path / "SKILL.md"
    sys_operation = SysOperation(SysOperationCard(
        id=f"code-ask-fs-{status}", work_config=LocalWorkConfig(sandbox_root=[str(tmp_path)]),
    ))
    agent = DeepAgent(AgentCard(id=f"code-ask-{status}", name="Code"))
    agent.configure(DeepAgentConfig(
        model=Model(
            model_client_config=ModelClientConfig(
                client_provider="OpenAI", api_key="test-key", api_base="https://example.invalid/v1",
            ),
            model_config=ModelRequestConfig(model="test-model"),
        ),
        workspace=Workspace(root_path=tmp_path),
        sys_operation=sys_operation,
        enable_task_loop=native_interaction,
        enable_plan_mode=True,
        max_iterations=max_iterations,
    ))
    adapter = object.__new__(JiuwenSwarmCodeAdapter)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "cn")
    nudge_permission_decisions = []
    if with_permission_rail:
        permission_rail = build_permission_rail({})
        permission_hook = permission_rail._host.permission_scene_hook

        async def track_permission_hook(inp):
            decision = await permission_hook(inp)
            if inp.tool_call is not None and inp.tool_call.id.startswith(TODO_CLOSE_NUDGE_ID_PREFIX):
                nudge_permission_decisions.append(decision)
            return decision

        monkeypatch.setattr(permission_rail._host, "permission_scene_hook", track_permission_hook)
        agent.add_rail(permission_rail)
    agent.add_rail(adapter._build_agent_mode_rail())
    agent.add_rail(adapter._build_plan_approval_rail())
    agent.add_rail(adapter._build_structured_ask_user_rail())
    planning_rail = adapter._build_code_task_planning_rail()
    agent.add_rail(planning_rail)

    todo = {
        "id": "create", "content": "Create skill", "activeForm": "Creating skill",
        "description": "Write the skill document.",
    }
    first_replies = [_call("todo_create", "create-plan", {"plan_action": "new", "todos": [todo]})]
    if plan_mode:
        first_replies.append(_call("switch_mode", "switch-to-plan", {"mode": "plan"}))
    first_replies.append(
        _call("ask_user", "ask-skill-path", {
            "query": "Choose the install directory.",
            "questions": [{
                "question": "Use the default directory?",
                "options": [{"label": "Yes"}, {"label": "No"}],
            }],
        }),
    )
    replies = iter([
        *first_replies,
        AssistantMessageChunk(content="开始创建技能。"),
        _call("write_skill", "write", {}),
        _call("todo_modify", "finish-todo", {"action": "update", "todos": [
            {"id": "create", "status": "completed"},
        ]}),
        AssistantMessageChunk(content="技能已创建。"),
    ])
    prompts = []
    tool_sets = []
    todo_modify_inputs = []
    real_todo_modify = CodeTodoModifyTool.invoke

    async def track_todo_modify(self, inputs, **kwargs):
        todo_modify_inputs.append(inputs)
        return await real_todo_modify(self, inputs, **kwargs)

    async def scripted_stream(self, messages, **kwargs):
        prompts.append(messages)
        tool_sets.append({tool.name for tool in kwargs.get("tools") or []})
        yield next(replies)

    monkeypatch.setattr(Model, "stream", scripted_stream)
    monkeypatch.setattr(CodeTodoModifyTool, "invoke", track_todo_modify)
    await Runner.start()
    try:
        tool = WriteSkill(skill_file)
        agent.ability_manager.add_ability(tool.card, tool)
        session_id = f"code-ask-session-{status}"
        first_inputs = {"query": "Create a code reading skill", "conversation_id": session_id}
        if native_interaction:
            await agent.ensure_initialized()
            session = create_agent_session(session_id=session_id, card=agent.card)
            await session.pre_run(inputs={})
            await agent.start(session=session)
            first_chunks = await _interaction_chunks(agent, first_inputs, "create-skill", INTERACTION)
        else:
            first_chunks = [chunk async for chunk in Runner.run_agent_streaming(agent, first_inputs)]
        assert len(prompts) == len(first_replies)
        assert any(chunk.type == INTERACTION for chunk in first_chunks)
        todos = await planning_rail._load_fresh_todos(session_id)
        assert [todo.status.value for todo in todos] == ["in_progress"]

        request = SimpleNamespace(
            channel_id="officeclaw", session_id=session_id, metadata={},
            params={
                "mode": "code.plan" if plan_mode else "code.normal",
                "query": "", "source": "ask_user_interrupt",
                "request_id": "ask-skill-path", "status": status,
                "answers": [{"question": "Use the default directory?", "selected_options": (
                    [] if status == "skipped" else ["Yes"]
                )}],
            },
        )
        inputs, _, _ = object.__new__(JiuWenSwarm)._build_inputs(request)
        if native_interaction:
            resumed = await _interaction_chunks(agent, inputs, "resume-skill", "answer")
        else:
            resumed = [chunk async for chunk in Runner.run_agent_streaming(agent, inputs)]
        final_todos = await planning_rail._load_fresh_todos(session_id)
    finally:
        if native_interaction:
            await agent.stop()
        await Runner.stop()

    controls = [chunk.type for chunk in resumed if chunk.type.startswith("todo_close_")]
    assert not any(
        "after_tool_call" in record.message and "load_state" in record.message for record in caplog.records
    )
    first_resume = len(first_replies)
    if status == "skipped":
        assert any("使用当前模式允许的工具继续原任务" in str(message.content) for message in prompts[first_resume])
    if plan_mode:
        assert "exit_plan_mode" in tool_sets[first_resume]
        assert "todo_modify" not in tool_sets[first_resume]
    if not expected_to_resume:
        assert len(prompts) == first_resume + 1
        assert controls == []
        assert not skill_file.exists()
        assert [todo.status.value for todo in final_todos] == ["in_progress"]
        return

    assert len(prompts) == first_resume + 4
    assert controls == ["todo_close_hold", "todo_close_drop"]
    assert not any(chunk.type == INTERACTION for chunk in resumed)
    feedback = {
        str(message.content) for message in prompts[first_resume + 1]
        if isinstance(message, ToolMessage) and message.tool_call_id.startswith(TODO_CLOSE_NUDGE_ID_PREFIX)
    }
    assert any("[TODO_CLOSE_REQUIRED]" in content for content in feedback)
    assert any("do not use a default" in content for content in feedback)
    assert all("use a safe default" not in content for content in feedback)
    if with_permission_rail:
        (decision, permission_feedback), = nudge_permission_decisions
        assert decision == "reject"
        assert permission_feedback in feedback
    else:
        assert nudge_permission_decisions == []
    assert todo_modify_inputs == [{"action": "update", "todos": [{"id": "create", "status": "completed"}]}]
    assert skill_file.read_text(encoding="utf-8") == "# Code reading"
    assert [todo.status.value for todo in final_todos] == ["completed"]
    assert any("技能已创建。" in str(chunk.payload) for chunk in resumed)
