# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter import interface
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk


def make_ctx():
    counter = Obj(count=len, count_messages=lambda msgs: sum(len(msg.content) for msg in msgs),
                  count_tools=lambda tools: sum(len(tool) for tool in tools))
    section = Obj(render=lambda lang: "catalog")
    builder = Obj(language="cn", get_section=lambda key: section if key == "skills" else None)
    return Obj(
        agent=Obj(prompt_builder=builder, prompt_attachment_manager=Obj(
            list_by_filter=AsyncMock(return_value=[Obj(content="dynamic")]))),
        context=Obj(token_counter=lambda: counter, _context_window_tokens=1000),
        session=Obj(write_stream=AsyncMock(), get_session_id=lambda: "s"),
        inputs=Obj(
            response=Obj(usage_metadata={"input_tokens": 80, "total_tokens": 115, "model_name": "model"}),
            messages=[
                Obj(role="system", content="rules catalog"),
                Obj(role="user", content="dynamic!", metadata={"_openjiuwen_prompt_attachment_history": True}),
                Obj(role="user", content="catalog"),
                Obj(role="assistant", content="call", tool_calls=[Obj(id="t1", name="skill_tool")]),
                Obj(role="tool", content="body", tool_call_id="t1"),
                Obj(role="tool", content="result", tool_call_id="t2"),
            ], tools=["skill_tool", "test"],
        ),
    )


@pytest.mark.asyncio
async def test_usage_tracks_sent_window_and_both_stream_parsers():
    ctx = make_ctx()
    rail = JiuSwarmStreamEventRail()
    await rail.after_model_call(ctx)
    output = ctx.session.write_stream.await_args.args[0]
    event = parse_stream_chunk(output)
    assert event == JiuWenSwarmDeepAdapter._parse_stream_chunk(output)
    assert event["tokens_used"] == 80 and event["rate"] == 8
    assert event["system_prompt_tokens"] == 7
    assert event["messages_tokens"] == 17
    assert event["skills_tokens"] == 18
    assert event["tools_tokens"] == 14
    ctx.inputs.messages = [Obj(role="user", content="catalog")]
    ctx.inputs.tools = []
    await rail.after_model_call(ctx)
    payload = ctx.session.write_stream.await_args.args[0].payload
    assert payload["skills_tokens"] == payload["tools_tokens"] == payload["system_prompt_tokens"] == 0
    assert payload["messages_tokens"] == 7


@pytest.mark.asyncio
async def test_usage_retry_missing_stats_and_subagent_cannot_overwrite_ring():
    ctx = make_ctx()
    rail = JiuSwarmStreamEventRail()
    await rail.clone_for_subagent().after_model_call(ctx)
    ctx.exception = RuntimeError()
    await rail.after_model_call(ctx)
    ctx.exception = None
    ctx.inputs.response = None
    await rail.after_model_call(ctx)
    ctx.inputs.response = Obj(usage_metadata={"total_tokens": 44})
    await rail.after_model_call(ctx)
    ctx.session.write_stream.assert_not_awaited()


@pytest.mark.asyncio
async def test_estimation_failure_still_delivers_measured_total():
    ctx = make_ctx()
    ctx.context.token_counter = lambda: 1 / 0
    await JiuSwarmStreamEventRail().after_model_call(ctx)
    payload = ctx.session.write_stream.await_args.args[0].payload
    assert payload["tokens_used"] == 80 and "skills_tokens" not in payload


@pytest.mark.asyncio
async def test_stream_writes_last_main_usage_once_without_delaying_final(monkeypatch):
    records = []
    main = {"event_type": "context.usage", "tokens_used": 20, "context_max": 100, "skills_tokens": 3,
            "model": "model", "sampled_at_ms": 1234, "ignored": "private"}

    class Adapter:
        async def process_message_stream_impl(self, *_args, **_kwargs):
            yield main
            yield AgentResponseChunk(request_id="rid", channel_id="web", payload={**main, "tokens_used": 21})
            yield {**main, "member_name": "worker", "tokens_used": 99}
            yield {**main, "tokens_used": 0}
            yield {"event_type": "chat.final", "content": "answer"}
            yield AgentResponseChunk(request_id="rid", channel_id="web",
                                     payload={"event_type": "chat.done"}, is_complete=True)

    class SessionManager:
        @staticmethod
        def get_session_id(session_id=None):
            return session_id

        @staticmethod
        async def submit_task(_sid, factory):
            await factory()

    monkeypatch.setattr(interface, "SessionManager", SessionManager)
    monkeypatch.setattr(interface, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface, "get_memory_mode", lambda config: "disabled")
    monkeypatch.setattr(interface.JiuWenSwarm, "_ensure_adapter", lambda self, mode="agent": Adapter())
    monkeypatch.setattr(interface, "append_history_record", lambda **kwargs: records.append(kwargs))
    monkeypatch.setattr("jiuwenswarm.server.runtime.session.session_metadata.set_context_snapshot_tail", lambda *_: None)
    request = AgentRequest(request_id="rid", channel_id="web", session_id="usage-test",
                           params={"query": "hi", "mode": "agent"}, is_stream=True)
    chunks = [chunk async for chunk in interface.JiuWenSwarm().process_message_stream(request)]
    first_terminal = next(i for i, chunk in enumerate(chunks) if chunk.is_complete)
    assert chunks[first_terminal - 1].payload["event_type"] == "chat.final"
    assert chunks[first_terminal - 1].payload["content"] == "answer"
    assert chunks[-1].is_complete
    snapshots = [rec for rec in records if rec.get("event_type") == "context.usage_snapshot"]
    assert len(snapshots) == 1
    assert snapshots[0]["extra"] == {
        "context_tokens_used": 21, "context_window_tokens": 100, "usage_percent": 21,
        "skills_tokens": 3, "sampled_at_ms": 1234, "model": "model",
    }


@pytest.mark.asyncio
async def test_real_agent_messages_use_named_prompt_sections_and_linked_skill_results():
    from openjiuwen.core.foundation.llm.schema.message import AssistantMessage, SystemMessage, ToolMessage, UserMessage
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
    from openjiuwen.core.single_agent.prompts.builder import PromptSection, SystemPromptBuilder

    builder = SystemPromptBuilder()
    builder.add_section(PromptSection("rules", {"cn": "system"}))
    builder.add_section(PromptSection("skill_retrieval", {"cn": "tree"}))
    ctx = make_ctx()
    ctx.agent = Obj(prompt_builder=builder)
    ctx.inputs.messages = [
        SystemMessage(content=builder.build()),
        UserMessage(content="tree"),
        AssistantMessage(content="", tool_calls=[
            ToolCall(type="function", name="read_file", arguments='{"path":"skills/docs/SKILL.md"}', id="load"),
        ]),
        ToolMessage(content="instructions", tool_call_id="load"),
    ]
    await JiuSwarmStreamEventRail().after_model_call(ctx)
    payload = ctx.session.write_stream.await_args.args[0].payload
    assert payload["skills_tokens"] == len("treeinstructions")
    assert payload["messages_tokens"] == len("tree")
    assert payload["system_prompt_tokens"] == len(builder.build()) - len("tree")


@pytest.mark.asyncio
async def test_old_checkpoint_distinguishes_last_input_from_total():
    assistant = Obj(role="assistant", usage_metadata=Obj(input_tokens=42, model_name="resolved"))
    context = Obj(get_messages=lambda: [assistant], token_counter=lambda: Obj(count=len, count_messages=lambda _: 20))
    instance = Obj(react_agent=Obj(context_engine=Obj(get_context=lambda **_: context)),
                   get_context_usage=lambda **_: {"total_tokens": 51, "context_window_tokens": 1000})
    adapter = Obj(_instance=instance, _is_session_scoped_adapter=True,
                  _get_agent_system_prompt=lambda: "instructions", _resolve_model_name=lambda: "default")
    detail = await JiuWenSwarmDeepAdapter.get_context_usage(adapter, "history")
    assert detail["last_input_tokens"] == 42 and detail["total_tokens"] == 51
    assert detail["model"] == "resolved"
    assistant.usage_metadata = None
    detail = await JiuWenSwarmDeepAdapter.get_context_usage(adapter, "history")
    assert detail["last_input_tokens"] is None


def test_usage_round_trip_through_history_and_one_record_cursor(tmp_path, monkeypatch):
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.session import session_history, session_metadata

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    updates = []
    monkeypatch.setattr(session_metadata, "update_session_metadata", lambda **kw: updates.append(kw))
    kwargs = dict(session_id="usage-round-trip", request_id="r", channel_id="desktop",
                  role="assistant", wait=True)
    assert session_history.append_history_record(**kwargs, event_type="chat.final", content="ok", timestamp=1)
    assert session_history.append_history_record(
        **kwargs, event_type="context.usage_snapshot", content="", timestamp=2,
        extra={"context_window_tokens": 200000, "context_tokens_used": 20556, "skills_tokens": 250},
    )
    assert len(updates) == 1
    first = AgentWebSocketServer.get_conversation_history_cursor("usage-round-trip", None, limit=1)
    assert first["messages"][0]["event_type"] == "context.usage_snapshot"
    assert first["messages"][0]["skills_tokens"] == 250
    second = AgentWebSocketServer.get_conversation_history_cursor(
        "usage-round-trip", first["next_cursor"], limit=1,
    )
    assert [msg["content"] for msg in second["messages"]] == ["ok"]
