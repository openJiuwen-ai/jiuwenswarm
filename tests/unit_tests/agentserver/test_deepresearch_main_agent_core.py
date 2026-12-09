"""Real AgentCore loop: research completion returns control to the Main Agent."""
from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig, ToolCall
from openjiuwen.core.foundation.llm.schema.message import AssistantMessage
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.tool import Tool, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmInterruptRail
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.agents.harness.common.rails.deepresearch_execution_rail import DeepResearchExecutionRail
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization import file_store
from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import ProgressiveToolRail
from jiuwenswarm.agents.harness.common.rails.skill_active_state import SkillActiveStateRail, get_session_active_skill
from jiuwenswarm.agents.harness.common.tools.deepresearch import execution as de
from jiuwenswarm.agents.harness.common.tools.deepresearch import tools as dt
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.perf.context import clear_request_context, set_request_context


@pytest.mark.asyncio
@pytest.mark.parametrize("with_outline_review", [False, True])
async def test_real_core_continues_to_document_skill_after_research(tmp_path, monkeypatch, with_outline_review):
    report = tmp_path / "report.md"
    report.write_text("# 红果 App 研究\n\n研究结论。[来源](https://example.com/source)\n", encoding="utf-8")
    files = [{"path": str(report), "name": report.name, "mime_type": "text/markdown"}]
    completed = {"status": "completed", "report_delivered": True, "report_files": files}
    interrupted = {"status": "interrupted", "conversation_id": "C1", "node_id": "outline_interaction",
                   "marker": {"outline": "# 红果 App\n### P1: 市场分析"}}
    stream = AsyncMock(side_effect=[interrupted, completed] if with_outline_review else [completed])
    monkeypatch.setattr(de, "_call_deepresearch_stream_impl", stream)
    monkeypatch.setattr(de, "_scan_resumable_checkpoint_by_query", lambda query: None)
    events = []

    class SkillTool(Tool):
        def __init__(self):
            super().__init__(ToolCard(name="skill_tool", description="Load a skill", input_params={
                "type": "object", "properties": {"skill_name": {"type": "string"}},
                "required": ["skill_name"],
            }))

        async def invoke(self, inputs, **kwargs):
            assert inputs["skill_name"] == "docx-craft"
            events.append(inputs["skill_name"])
            return "已有研究报告转 Word：复用正文，继续文档生成，不重新研究。"

        async def stream(self, inputs, **kwargs):
            yield await self.invoke(inputs, **kwargs)

    class Model:
        model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="fake", api_base="https://fake.invalid",
        )
        model_config = ModelRequestConfig(model_name="fake")

        def __init__(self):
            self.calls = 0

        def response(self, messages):
            self.calls += 1
            if self.calls == 1:
                name, args = "deepresearch_execute", {"query": "研究红果 App，输出 Word", "task_mode": "main_agent"}
            elif self.calls == 2:
                outputs = [m.content for m in messages if getattr(m, "role", "") == "tool"]
                result = next(json.loads(content) for content in outputs if '"report_files"' in str(content))
                assert result["status"] == "completed"
                assert result["report_files"] == files
                assert "state" not in result
                assert report.read_text(encoding="utf-8").startswith("# 红果")
                name, args = "skill_tool", {"skill_name": "docx-craft"}
            else:
                return AssistantMessage(content="已接续文档技能，Word 尚待生成与交付。")
            return AssistantMessage(content="", tool_calls=[ToolCall(
                id=f"call-{self.calls}", type="function", name=name, arguments=json.dumps(args),
            )])

        async def invoke(self, messages, **kwargs):
            return self.response(messages)

        async def stream(self, messages, **kwargs):
            result = self.response(messages)
            yield AssistantMessageChunk(content=result.content, tool_calls=result.tool_calls)

    model = Model()
    await Runner.start()
    core = create_deep_agent(
        model=model, tools=[de.deepresearch_execute, SkillTool()],
        rails=[DeepResearchExecutionRail(model_provider=lambda: model), JiuSwarmStreamEventRail()],
        system_prompt="Test research continuation", max_iterations=5, workspace=str(tmp_path),
        enable_sys_operation=False, enable_read_image_multimodal=False,
        enable_security_rail=False, enable_llm_retry_rail=False, agent_ras=False,
    )
    session = Session(session_id="research-plan-" + uuid.uuid4().hex)
    try:
        result = await asyncio.wait_for(core.invoke(
            {"query": "研究红果 App，输出 Word"},
            session=session,
        ), timeout=60)
        if with_outline_review:
            assert model.calls == 1
            assert events == []
            interrupt_state = session.get_state(INTERRUPTION_KEY)
            assert interrupt_state is not None
            interactive = InteractiveInput()
            for key in interrupt_state.interrupted_tools:
                interactive.update(key, {"status": "skipped", "answers": []})
            result = await asyncio.wait_for(core.invoke(interactive, session=session), timeout=60)
        assert model.calls == 3
        assert events == ["docx-craft"]
        assert stream.await_count == (2 if with_outline_review else 1)
        assert "Word 尚待生成" in str(result)
    finally:
        await core.stop()
        await Runner.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "source_id", "initial_count", "load_ok", "requires_approval", "expected_error", "route_matches"),
    [
        ("upgrade_latest_brief", "brief-1", 5, True, False, None, True),
        ("upgrade_latest_brief", "brief-1", 4, True, False, None, True),
        ("upgrade_latest_brief", "brief-1", 5, True, True, None, True),
        ("upgrade_latest_brief", "brief-old", 5, True, False, "brief_upgrade_target_changed", True),
        ("upgrade_latest_brief", "brief-1", 5, False, False, "brief_upgrade_skill_unavailable", True),
        (None, "brief-1", 5, True, False, None, True),
        (None, "brief-1", 5, True, False, None, False),
    ],
)
async def test_brief_upgrade_restores_expired_skill_before_first_model_call(
    tmp_path, monkeypatch, action, source_id, initial_count, load_ok, requires_approval, expected_error, route_matches,
):
    session_id = f"officeclaw_{uuid.uuid4().hex}"
    sessions = tmp_path / "sessions"
    (sessions / session_id).mkdir(parents=True)
    monkeypatch.setattr(file_store, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(file_store, "get_user_workspace_dir", lambda: tmp_path)
    store = file_store.FileSkillGrantStore()
    store.update_active_skill_state(
        session_id, lambda _: {"active_skill": "deepresearch", "invokes_since_skill_tool": initial_count},
    )
    sdk = AsyncMock(return_value={"status": "completed", "report_delivered": True})
    monkeypatch.setattr(de, "_call_deepresearch_stream_impl", sdk)
    loads = []

    class SkillTool(Tool):
        def __init__(self):
            super().__init__(ToolCard(name="skill_tool", description="Load a skill", input_params={
                "type": "object",
                "properties": {"skill_name": {"type": "string"}, "relative_file_path": {"type": "string"}},
            }))

        async def invoke(self, inputs, **kwargs):
            loads.append(inputs)
            if not load_ok:
                return ToolOutput(success=False, error="Skill not found: deepresearch")
            return ToolOutput(success=True, data={"content": "DeepResearch instructions"})

        async def stream(self, inputs, **kwargs):
            yield await self.invoke(inputs, **kwargs)

    class Model:
        model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="fake", api_base="https://fake.invalid",
        )
        model_config = ModelRequestConfig(model_name="fake")

        def __init__(self):
            self.calls = []

        async def invoke(self, messages, tools=None, **kwargs):
            names = [tool.name for tool in tools or []]
            self.calls.append(names)
            if len(self.calls) == 1 and action and "deepresearch_execute" in names:
                return AssistantMessage(content="", tool_calls=[ToolCall(
                    id="call-report", type="function", name="deepresearch_execute",
                    arguments=json.dumps({"query": "升级报告", "task_mode": "main_agent"}),
                )])
            return AssistantMessage(content="本轮结束")

    class SkillApproval(ConfirmInterruptRail, DeepAgentRail):
        pass

    request_id = str(uuid.uuid4())
    session = Session(session_id=session_id)
    route_token = dt.push_deepresearch_route(request_id, "officeclaw", session_id, agent_id="office")
    route = dt._get_route()
    dt._register_brief_upgrade_record(
        route, report_id="brief-1", original_query="研究主题", original_file_name="brief.md",
        metadata={"brief_outline": {"sections": [{"title": "研究大纲"}]}},
    )
    latest_followup = {"v": 1, "action": action, "source_report_id": source_id} if action else None
    if not route_matches:
        route = {**route, "request_id": "overlapping-request"}
        latest_followup = {"v": 1, "action": "upgrade_latest_brief", "source_report_id": source_id}
    run = {"context": {"extra": {"request_id": request_id}}}
    # A warmed Flash worker can retain the preceding request's ContextVars.
    stale_request_id = "previous-request"
    stale_route_token = dt.push_deepresearch_route(stale_request_id, "officeclaw", session_id, agent_id="office")
    set_request_context(
        session_id=session_id, request_id=stale_request_id, channel_id="officeclaw", mode="flash",
        deepresearch_followup=None if action else {
            "v": 1, "action": "upgrade_latest_brief", "source_report_id": "brief-1",
        },
    )
    model = Model()
    await Runner.start()
    bridge = DeepResearchExecutionRail(
        model_provider=lambda: model,
        request_route_provider=lambda: {**route, "deepresearch_followup": latest_followup},
    )
    core = create_deep_agent(
        model=model, tools=[de.deepresearch_execute, SkillTool()],
        rails=[
            bridge,
            SkillActiveStateRail(sessions_root=sessions),
            ProgressiveToolRail(
                active_skill_provider=lambda: get_session_active_skill(session_id),
                eager_tools=["skill_tool"],
            ),
            *([SkillApproval(tool_names=["skill_tool"])] if requires_approval else []),
        ],
        system_prompt="Test brief upgrade", max_iterations=4, workspace=str(tmp_path),
        enable_sys_operation=False, enable_read_image_multimodal=False,
        enable_security_rail=False, enable_llm_retry_rail=False, agent_ras=False,
    )
    try:
        result = await asyncio.wait_for(
            core.invoke({"query": "生成完整报告", "run": run}, session=session), timeout=30,
        )
        if requires_approval:
            assert result["result_type"] == "interrupt"
            assert not model.calls and not loads
            sdk.assert_not_awaited()
            resume = InteractiveInput()
            resume.update(result["interrupt_ids"][0], {"approved": True})
            result = await asyncio.wait_for(
                core.invoke({"query": resume, "run": run}, session=session), timeout=30,
            )
        if expected_error:
            assert result["result_type"] == "error"
            assert result["error_code"] == expected_error
            assert not model.calls
            assert get_session_active_skill(session_id) is None
            assert len(loads) == (0 if source_id == "brief-old" else 1)
            sdk.assert_not_awaited()
        elif action:
            assert "deepresearch_execute" in model.calls[0]
            assert loads == (
                [{"skill_name": "deepresearch", "relative_file_path": "SKILL.md"}] if initial_count == 5 else []
            )
            assert sdk.await_count == 1
            assert sdk.await_args.kwargs["report_type"] == "professional"
        else:
            assert "deepresearch_execute" not in model.calls[0]
            assert get_session_active_skill(session_id) is None
            assert not loads
            sdk.assert_not_awaited()
    finally:
        await core.stop()
        await Runner.stop()
        clear_request_context(session_id=session_id, request_id=stale_request_id)
        dt.reset_deepresearch_route(stale_route_token)
        dt.reset_deepresearch_route(route_token)


@pytest.mark.asyncio
@pytest.mark.parametrize("permission_first", [True, False])
async def test_real_core_two_pending_cards_keep_answers_separate(tmp_path, monkeypatch, permission_first):
    """真实 handler 整批重放：任意答题顺序均只消费对应卡片。"""
    interrupted = {"status": "interrupted", "conversation_id": "C1", "node_id": "outline_interaction",
                   "marker": {"outline": "# 研究大纲\n### P1: 市场分析"}}
    completed = {"status": "completed", "conversation_id": "C1", "report_delivered": True}
    sdk = AsyncMock(side_effect=[interrupted, completed])
    monkeypatch.setattr(de, "_call_deepresearch_stream_impl", sdk)
    monkeypatch.setattr(de, "_scan_resumable_checkpoint_by_query", lambda query: None)
    executed = []

    class TodoTool(Tool):
        def __init__(self):
            super().__init__(ToolCard(name="todo_update", description="Update the plan", input_params={
                "type": "object", "properties": {},
            }))

        async def invoke(self, inputs, **kwargs):
            executed.append("todo_update")
            return "计划已更新"

        async def stream(self, inputs, **kwargs):
            yield await self.invoke(inputs, **kwargs)

    class TodoApproval(ConfirmInterruptRail, DeepAgentRail):
        pass

    class Model:
        model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="fake", api_base="https://fake.invalid",
        )
        model_config = ModelRequestConfig(model_name="fake")

        def __init__(self):
            self.calls = 0

        async def invoke(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return AssistantMessage(content="", tool_calls=[
                    ToolCall(id="todo-call", type="function", name="todo_update", arguments="{}"),
                    ToolCall(id="research-call", type="function", name="deepresearch_execute",
                             arguments=json.dumps({"query": "生成正式研究报告", "task_mode": "main_agent"})),
                ])
            return AssistantMessage(content="研究已完成，计划已更新。")

        async def stream(self, messages, **kwargs):
            result = await self.invoke(messages, **kwargs)
            yield AssistantMessageChunk(content=result.content, tool_calls=result.tool_calls)

    model = Model()
    await Runner.start()
    core = create_deep_agent(
        model=model, tools=[TodoTool(), de.deepresearch_execute],
        rails=[TodoApproval(tool_names=["todo_update"]),
               DeepResearchExecutionRail(model_provider=lambda: model)],
        system_prompt="Test independent pending cards", max_iterations=5, workspace=str(tmp_path),
        enable_sys_operation=False, enable_read_image_multimodal=False,
        enable_security_rail=False, enable_llm_retry_rail=False, agent_ras=False,
    )
    session = Session(session_id="research-two-cards-" + uuid.uuid4().hex)
    try:
        initial = await asyncio.wait_for(core.invoke({"query": "生成正式研究报告"}, session=session), timeout=30)
        assert initial["result_type"] == "interrupt"
        pending = session.get_state(INTERRUPTION_KEY)
        assert set(pending.interrupted_tools) == {"todo-call", next(
            key for key in pending.interrupted_tools if key.startswith("research-call_interaction_"))}
        research_id = next(key for key in pending.interrupted_tools if key != "todo-call")
        answers = {"todo-call": {"approved": True}, research_id: {
            "status": "answered", "answers": [{"selected_options": ["确认大纲，继续研究"]}]}}
        first_id, second_id = (("todo-call", research_id) if permission_first else (research_id, "todo-call"))
        first = InteractiveInput()
        first.update(first_id, answers[first_id])
        waiting = await asyncio.wait_for(core.invoke(first, session=session), timeout=30)
        assert waiting["result_type"] == "interrupt"
        assert set(session.get_state(INTERRUPTION_KEY).interrupted_tools) == {second_id}
        assert model.calls == 1
        assert sdk.await_count == (1 if permission_first else 2)
        assert executed == (["todo_update"] if permission_first else [])
        second = InteractiveInput()
        second.update(second_id, answers[second_id])
        result = await asyncio.wait_for(core.invoke(second, session=session), timeout=30)
        assert result["result_type"] != "interrupt"
        assert executed == ["todo_update"]
        assert sdk.await_count == 2
        assert sdk.await_args.kwargs["action"] == "resume"
        assert sdk.await_args.kwargs["node"] == "outline_interaction"
        assert sdk.await_args.kwargs["conversation_id"] == "C1"
        assert model.calls == 2
    finally:
        await core.stop()
        await Runner.stop()
