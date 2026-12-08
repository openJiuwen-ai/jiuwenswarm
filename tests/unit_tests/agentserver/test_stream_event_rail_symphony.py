import asyncio
from types import SimpleNamespace

import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage
from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.symphony.discovery import SkillDCICommandResult

from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionQueue,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
    TOOL_INVOCATION_CONTEXT_ATTRIBUTE,
    mark_permission_interrupt_request,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyToolStreamHandler,
)
from jiuwenswarm.agents.harness.common.tool_progress_context import (
    current_tool_progress,
)


class _StreamSession:
    def __init__(self):
        self.chunks = []

    async def write_stream(self, chunk):
        self.chunks.append(chunk)


class _ModelContext:
    def __init__(self, messages):
        self.messages = list(messages)

    def get_messages(self):
        return list(self.messages)

    def pop_messages(self, size):
        popped = self.messages[:size]
        self.messages = self.messages[size:]
        return popped

    async def add_messages(self, message):
        self.messages.append(message)


def _minimal_planned_graph(status="ready"):
    nodes = (
        {}
        if status == "no_plan"
        else {
            "writer": {"label": "Writer", "metadata": {"type": "skill"}},
            "reviewer": {"label": "Reviewer", "metadata": {"type": "skill"}},
        }
    )
    return {
        "graph": {
            "id": "plan-1",
            "type": "planned_graph",
            "directed": True,
            "metadata": {"status": status},
            "nodes": nodes,
            "edges": (
                []
                if status == "no_plan"
                else [
                    {
                        "source": "writer",
                        "target": "reviewer",
                        "relation": "can_feed",
                    }
                ]
            ),
        }
    }


def test_symphony_tool_stream_handler_matches_only_compose_tool():
    handler = SymphonyToolStreamHandler()

    assert handler.matches(SimpleNamespace(name="symphony_compose_graph"))
    assert not handler.matches(SimpleNamespace(name="todo_list"))


def _ctx(
    session,
    tool_name: str,
    tool_call_id: str = "call-1",
    tool_result=None,
):
    tool_call = SimpleNamespace(id=tool_call_id, name=tool_name, arguments={})
    force_finish_requests = []
    return SimpleNamespace(
        session=session,
        inputs=ToolCallInputs(
            tool_call=tool_call,
            tool_name=tool_name,
            tool_args={},
            tool_result=tool_result if tool_result is not None else {"success": True},
        ),
        extra={},
        exception=None,
        request_force_finish=force_finish_requests.append,
        force_finish_requests=force_finish_requests,
    )


def _model_ctx(messages):
    return SimpleNamespace(
        context=_ModelContext(messages),
        inputs=SimpleNamespace(tools=[]),
        session=None,
        extra={},
    )


@pytest.mark.asyncio
async def test_stream_event_rail_strips_image_blocks_when_read_image_multimodal_disabled(
    monkeypatch,
):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.stream_event_rail."
        "should_enable_read_image_multimodal",
        lambda _agent: True,
    )
    rail = JiuSwarmStreamEventRail()
    message = UserMessage(
        content=[
            {"type": "text", "text": "Image loaded from read_file: C:/tmp/blog.png"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ],
    )
    ctx = SimpleNamespace(
        session=None,
        inputs=SimpleNamespace(tools=[]),
        context=_ModelContext([message]),
        extra={},
    )

    await rail.before_model_call(ctx)

    assert message.content == "Image loaded from read_file: C:/tmp/blog.png"


@pytest.mark.asyncio
async def test_stream_event_rail_keeps_image_blocks_when_read_image_multimodal_enabled():
    rail = JiuSwarmStreamEventRail()
    rail.init(
        SimpleNamespace(
            deep_config=SimpleNamespace(enable_read_image_multimodal=True),
        )
    )
    content = [
        {"type": "text", "text": "Image loaded from read_file: C:/tmp/blog.png"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,abc"},
        },
    ]
    message = UserMessage(content=list(content))
    ctx = SimpleNamespace(
        session=None,
        inputs=SimpleNamespace(tools=[]),
        context=_ModelContext([message]),
        extra={},
    )

    await rail.before_model_call(ctx)

    assert message.content == content


@pytest.mark.asyncio
async def test_stream_event_rail_does_not_enable_symphony_status_events_for_plan_tool():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    ctx = _ctx(session, "symphony_compose_graph", tool_call_id="parent-call")

    await rail.before_tool_call(ctx)

    status_events = [
        chunk
        for chunk in session.chunks
        if chunk.type == "chat.symphony_status"
    ]
    assert status_events == []

    await rail.after_tool_call(ctx)
    assert not any(chunk.type == "chat.symphony_status" for chunk in session.chunks)


@pytest.mark.asyncio
async def test_stream_event_rail_emits_beam_progress_as_tool_update():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    ctx = _ctx(session, "symphony_compose_graph", tool_call_id="beam-call")

    await rail.before_tool_call(ctx)
    callback = current_tool_progress()
    assert callback is not None
    await callback({
        "event": "started",
        "language": "cn",
        "round_index": 0,
        "graph": {
            "nodes": [{"id": "seed", "label": "Seed", "status": "seed"}],
            "edges": [],
        },
    })

    updates = [chunk for chunk in session.chunks if chunk.type == "tool_update"]
    assert updates[-1].payload["tool_update"]["tool_call_id"] == "beam-call"
    assert updates[-1].payload["tool_update"]["beam_search_event"]["event"] == "started"

    await rail.after_tool_call(ctx)
    assert current_tool_progress() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "success", "expected_round"),
    [
        (("started", "completed"), True, 1),
        (("completed", "route_reconsidered", "started", "completed"), True, 3),
        (("completed", "route_reconsidered"), True, None),
        (("started",), True, None),
        (("started",), False, None),
        (("completed",), False, None),
        ((), True, None),
    ],
)
async def test_cluster_compose_result_projects_only_accepted_beam_snapshot(
    events, success, expected_round,
):
    rail = JiuSwarmStreamEventRail(role="leader")
    session = _StreamSession()
    result = {"success": True, "planned_graph": _minimal_planned_graph()} if success else {
        "success": False, "detail": "Planning failed",
    }
    ctx = _ctx(session, "symphony_compose_graph", tool_call_id="beam-call", tool_result=result)
    nodes = [
        {"id": "writer", "label": "Writer", "status": "seed", "seed": True},
        {"id": "reviewer", "label": "Reviewer", "status": "final", "seed": False},
    ]
    edges = [{"source": "writer", "target": "reviewer", "status": "final"}]

    await rail.before_tool_call(ctx)
    callback = current_tool_progress()
    assert callback is not None
    for round_index, event in enumerate(events):
        if event == "route_reconsidered":
            await callback({"event": event, "reason": "Retry"})
        else:
            await callback({
                "event": event,
                "language": "cn",
                "round_index": round_index,
                "graph": {
                    "nodes": [{**node, "internal": "omit"} for node in nodes],
                    "edges": [{**edge, "internal": "omit"} for edge in edges],
                },
            })
    await rail.after_tool_call(ctx)

    terminal = next(chunk.payload["tool_result"] for chunk in session.chunks if chunk.type == "tool_result")
    assert terminal["tool_call_id"] == "beam-call"
    assert terminal["result"] == str(result)
    assert terminal["success"] is success
    if expected_round is None:
        assert terminal["raw_output"] == result
    else:
        snapshot = {"language": "cn", "round_index": expected_round, "graph": {"nodes": nodes, "edges": edges}}
        assert terminal["raw_output"] == {**result, "beam_search": snapshot}
    assert "beam_search" not in result
    assert current_tool_progress() is None

    next_ctx = _ctx(session, "symphony_compose_graph", tool_call_id="next-call", tool_result=result)
    await rail.before_tool_call(next_ctx)
    await rail.after_tool_call(next_ctx)
    assert session.chunks[-1].payload["tool_result"]["raw_output"] == result


@pytest.mark.asyncio
async def test_cancelled_compose_releases_beam_progress():
    rail = JiuSwarmStreamEventRail(role="leader")
    session = _StreamSession()
    ctx = _ctx(session, "symphony_compose_graph")
    await rail.before_tool_call(ctx)
    callback = current_tool_progress()
    completed = {"event": "completed", "graph": {"nodes": [], "edges": []}}
    await callback(completed)

    ctx.inputs.tool_result = None
    ctx.exception = asyncio.CancelledError()
    await rail.after_tool_call(ctx)

    assert current_tool_progress() is None
    assert ctx.extra == {}
    emitted = len(session.chunks)
    await callback(completed)
    assert len(session.chunks) == emitted
    assert ctx.extra == {}


@pytest.mark.asyncio
async def test_team_expert_guidance_reaches_leader_without_publishing_text(monkeypatch):
    from jiuwenswarm.agents.swarm.providers.tools import build_symphony_toolkit

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.symphony_toolkits.resolve_preferred_language",
        lambda: "en",
    )
    context = SimpleNamespace(role="leader", config={"symphony": {"orchestration": {"enabled": True}}})
    compose = next(tool for tool in build_symphony_toolkit({}, context)
                   if tool.card.name == "symphony_compose_graph")
    result = await compose.invoke({"query": "Divide the work", "type": "expert"})
    session = _StreamSession()
    ctx = _ctx(session, compose.card.name, tool_result=result)
    ctx.inputs.tool_msg = ToolMessage(content=compose.render_for_llm(result), tool_call_id="call-1")

    await JiuSwarmStreamEventRail(role="leader").after_tool_call(ctx)

    assert "swarm skill" in ctx.inputs.tool_msg.content
    assert ctx.inputs.tool_result == result
    assert ctx.force_finish_requests == []
    event, = session.chunks
    assert event.type == "tool_result"
    assert event.payload["tool_result"] == {
        "tool_name": compose.card.name,
        "tool_call_id": "call-1",
        "result": "",
    }


@pytest.mark.asyncio
async def test_stream_event_rail_does_not_force_finish_normal_compose_result():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    result = {
        "success": True,
        "planned_graph": _minimal_planned_graph(),
        "graph_status": {"success": True, "exists": True, "stale": False},
    }
    ctx = _ctx(session, "symphony_compose_graph", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = []
    for chunk in session.chunks:
        tool_result = chunk.payload.get("tool_result")
        if (
            chunk.type == "tool_result"
            and tool_result is not None
            and tool_result.get("tool_name") == "symphony_compose_graph"
        ):
            tool_results.append(tool_result)
    assert tool_results[0]["raw_output"] == result
    assert tool_results[0]["graph_status"] == result["graph_status"]
    assert "direct_display" not in tool_results[0]
    assert "followup_action" not in tool_results[0]
    direct_messages = [chunk for chunk in session.chunks if chunk.type == "chat.final"]
    assert direct_messages == []
    assert ctx.force_finish_requests == []


@pytest.mark.asyncio
async def test_stream_event_rail_does_not_add_skill_gap_followup_to_compose_result():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    result = {
        "success": True,
        "planned_graph": _minimal_planned_graph("no_plan"),
    }
    ctx = _ctx(session, "symphony_compose_graph", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = [
        chunk.payload.get("tool_result")
        for chunk in session.chunks
        if chunk.type == "tool_result"
    ]
    assert "continue_after_display" not in tool_results[0]
    assert "followup_action" not in tool_results[0]
    assert not any(chunk.type == "chat.final" for chunk in session.chunks)
    assert ctx.force_finish_requests == []


@pytest.mark.asyncio
async def test_stream_event_rail_emits_skill_discovery_result_as_raw_output():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    diagnostics = {
        "operation": "search",
        "output": "## Skills\n\n- [skill] documents  desc: Document Writer",
        "observed_skill_ids": ["documents"],
        "candidate_count": 1,
        "error": False,
        "truncated": False,
        "runtime": "Symphony.CapabilitySearch",
    }
    result = SkillDCICommandResult(
        diagnostics["output"],
        detailed_output=diagnostics,
    )
    ctx = _ctx(session, "capability_search", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = [
        chunk.payload.get("tool_result")
        for chunk in session.chunks
        if chunk.type == "tool_result"
    ]
    assert tool_results[0]["result"] == str(result)
    assert tool_results[0]["raw_output"] == diagnostics
    assert tool_results[0]["raw_output"]["observed_skill_ids"] == ["documents"]


@pytest.mark.asyncio
async def test_stream_event_rail_does_not_enable_symphony_status_events_for_other_tools():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    ctx = _ctx(session, "todo_list")

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert not any(chunk.type == "chat.symphony_status" for chunk in session.chunks)
    assert ctx.force_finish_requests == []


@pytest.mark.asyncio
async def test_terminal_projection_does_not_require_live_permission_card():
    queue = RootPermissionQueue(id_factory=lambda: "invocation-1")
    card = queue.begin(
        root_session_id="root-session",
        request_id="root-request",
        execution_session_id="root-session",
        tool_call_id="call-1",
        tool_name="todo_list",
    )
    rail = JiuSwarmStreamEventRail(root_permission_queue=queue)
    session = _StreamSession()
    ctx = _ctx(session, "todo_list")
    setattr(ctx, TOOL_INVOCATION_CONTEXT_ATTRIBUTE, card.key)

    await rail.before_tool_call(ctx)
    assert queue.finish(card.key) is True
    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)

    results = [chunk for chunk in session.chunks if chunk.type == "tool_result"]
    assert len(results) == 1
    assert rail._inflight_tool_calls == {}


@pytest.mark.asyncio
async def test_permission_interrupt_stays_inflight_until_stop_collection():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    ctx = _ctx(session, "todo_list")
    request = InterruptRequest(message="approve")
    mark_permission_interrupt_request(ctx, request)
    ctx.exception = ToolInterruptException(
        request=request,
        tool_call=ctx.inputs.tool_call,
    )

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert not any(chunk.type == "tool_result" for chunk in session.chunks)
    assert set(rail._inflight_tool_calls) == {("default", "call-1")}

    rail.collect_cancelled_tool_updates()

    assert rail._inflight_tool_calls == {}
    assert rail.get_cancelled_tool_results()[0]["tool_call_id"] == "call-1"


@pytest.mark.asyncio
async def test_stream_event_rail_removes_orphan_tool_messages_before_model_call():
    rail = JiuSwarmStreamEventRail()
    ctx = _model_ctx([
        UserMessage(content="first request"),
        ToolMessage(content="cancelled build result", tool_call_id="orphan-call"),
        UserMessage(content="retry request"),
    ])

    await rail.before_model_call(ctx)

    messages = ctx.context.get_messages()
    assert [type(message) for message in messages] == [UserMessage, UserMessage]
    assert all(not isinstance(message, ToolMessage) for message in messages)


@pytest.mark.asyncio
async def test_stream_event_rail_inserts_missing_tool_result_after_cancelled_call():
    rail = JiuSwarmStreamEventRail()
    ctx = _model_ctx([
        UserMessage(content="compose a skill plan"),
        AssistantMessage(
            content="",
            tool_calls=[{
                "type": "function",
                "id": "compose-call",
                "function": {
                    "name": "symphony_compose_graph",
                    "arguments": "{\"query\":\"compose\"}",
                },
            }],
        ),
        UserMessage(content="retry request"),
    ])

    await rail.before_model_call(ctx)

    messages = ctx.context.get_messages()
    assert isinstance(messages[1], AssistantMessage)
    assert isinstance(messages[2], ToolMessage)
    assert messages[2].tool_call_id == "compose-call"
    assert "symphony_compose_graph" in messages[2].content
    assert isinstance(messages[3], UserMessage)
