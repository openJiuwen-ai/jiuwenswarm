import copy
from types import SimpleNamespace

import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyToolStreamHandler,
)
from jiuwenswarm.agents.harness.common.tool_progress_context import (
    current_tool_progress,
)
from jiuwenswarm.symphony.agent import AgenticToolResult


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


def test_symphony_tool_stream_handler_matches_only_compose_tool():
    handler = SymphonyToolStreamHandler()

    assert handler.matches(SimpleNamespace(name="symphony_compose_score"))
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
async def test_stream_event_rail_dehydrates_tool_output_images_without_mutating_result(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
        _persist_member_tool_event,
        _truncate_team_tool_result_event,
    )
    from jiuwenswarm.server.runtime.session import session_history

    data_url = "data:image/jpeg;base64," + "A" * 4096
    original = ToolOutput(success=True, data={
        "content": "Image file read: D:/images/a.jpg\nformat: jpeg",
        "multimodal": [
            {
                "type": "image",
                "source_path": "D:/images/a.jpg",
                "mime_type": "image/jpeg",
                "data_url": data_url,
                "width": 799,
                "height": 457,
            },
            {
                "type": "image",
                "mime_type": "image/png",
                "data_url": "data:image/png;base64,AAAA",
            },
        ],
    })
    original_before = copy.deepcopy(original.data)
    session = _StreamSession()
    ctx = _ctx(session, "read_file", tool_result=original)

    await JiuSwarmStreamEventRail().after_tool_call(ctx)

    payload = session.chunks[-1].payload["tool_result"]
    assert payload["result"].startswith("success=True data={'content': 'Image file read:")
    assert "'multimodal': [{'type': 'image_ref'" in payload["result"]
    assert payload["result"].endswith("error=None")
    assert "data_url" not in payload["result"]
    assert data_url not in str(payload)
    assert payload["raw_output"]["multimodal"][0] == {
        "type": "image_ref",
        "path": "D:/images/a.jpg",
        "mime_type": "image/jpeg",
        "bytes": 3072,
        "width": 799,
        "height": 457,
    }
    assert payload["raw_output"]["multimodal"][1]["unavailable_reason"] == "source_path_unavailable"
    assert original.data == original_before

    parsed = JiuWenSwarmDeepAdapter._parse_stream_chunk(session.chunks[-1])
    leader_event = _truncate_team_tool_result_event(parsed)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_history.append_history_record(
        session_id="image-history",
        request_id="read-image",
        channel_id="desktop",
        role="leader",
        content="",
        timestamp=1.0,
        event_type="chat.tool_result",
        extra=leader_event,
        mode="team",
        wait=True,
    )
    member_event = {
        **parsed,
        "member_name": "visual-director",
        "result": "Image loaded: " + "x" * 1024,
    }
    _persist_member_tool_event("desktop", "member-image-history", member_event)
    session_history.flush_history_writes()
    for session_id in ("image-history", "member-image-history"):
        history_text = (tmp_path / session_id / "history.jsonl").read_text(encoding="utf-8")
        assert data_url not in history_text
        assert "base64," not in history_text
        record = session_history.load_history_records(session_id)[-1]
        assert record["raw_output"]["multimodal"][0]["path"] == "D:/images/a.jpg"
    assert session_history.load_history_records("image-history")[-1]["result"].startswith(
        "success=True data={'content': 'Image file read:"
    )
    member_record = session_history.load_history_records("member-image-history")[-1]
    assert len(member_record["content"]) == 513
    assert member_record["member_name"] == "visual-director"


@pytest.mark.asyncio
async def test_stream_event_rail_preserves_plain_tool_result_text():
    for original in (
        ToolOutput(success=True, data={"output": "plain text"}),
        {"success": True, "result": "plain dict result"},
    ):
        session = _StreamSession()
        ctx = _ctx(session, "read_file", tool_result=original)

        await JiuSwarmStreamEventRail().after_tool_call(ctx)

        assert session.chunks[-1].payload["tool_result"]["result"] == str(original)


@pytest.mark.asyncio
async def test_stream_event_rail_dehydrates_real_read_file_image_result(tmp_path):
    import base64
    from types import SimpleNamespace

    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.harness.tools.filesystem import ReadFileTool

    image_path = tmp_path / "pixel.png"
    image_path.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    ))
    tool = ReadFileTool.__new__(ReadFileTool)
    tool.enable_image_multimodal = True
    async def read_image_bytes(*args, **kwargs):
        return SimpleNamespace(
            code=StatusCode.SUCCESS.code,
            data=SimpleNamespace(content=image_path.read_bytes()),
        )

    tool.operation = SimpleNamespace(fs=lambda: SimpleNamespace(
        read_file=read_image_bytes,
    ))
    original = await tool._read_image(str(image_path), "test-model")
    original_before = copy.deepcopy(original)
    session = _StreamSession()
    ctx = _ctx(session, "read_file", tool_result=ToolOutput(success=True, data=original))

    await JiuSwarmStreamEventRail().after_tool_call(ctx)

    payload = session.chunks[-1].payload["tool_result"]
    assert payload["result"].startswith("success=True data={'content': 'Image file read:")
    assert "'type': 'image_ref'" in payload["result"]
    assert "data_url" not in payload["result"]
    assert "base64" not in str(payload)
    assert payload["raw_output"]["multimodal"][0]["path"] == str(image_path)
    assert payload["raw_output"]["multimodal"][0]["source"] == "read_file"
    assert original == original_before


@pytest.mark.asyncio
async def test_stream_event_rail_strips_image_blocks_when_read_image_multimodal_disabled():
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
    ctx = _ctx(session, "symphony_compose_score", tool_call_id="parent-call")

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
    ctx = _ctx(session, "symphony_compose_score", tool_call_id="beam-call")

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
async def test_stream_event_rail_force_finishes_symphony_compose_score_result():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    result = {
        "success": True,
        "direct_display": True,
        "content": "## Symphony plan\n\n```mermaid\nflowchart LR\n  A --> B\n```",
        "score_status": {"success": True, "exists": True, "stale": False},
        "score_build": {"rebuilt": False, "reason": "not_required"},
        "beam_search": {
            "round_index": 2,
            "graph": {
                "nodes": [{"id": "skill-a", "status": "final"}],
                "edges": [],
            },
        },
    }
    ctx = _ctx(session, "symphony_compose_score", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = []
    for chunk in session.chunks:
        tool_result = chunk.payload.get("tool_result")
        if (
            chunk.type == "tool_result"
            and tool_result is not None
            and tool_result.get("tool_name") == "symphony_compose_score"
        ):
            tool_results.append(tool_result)
    assert tool_results[0]["raw_output"] == result
    assert tool_results[0]["score_status"] == result["score_status"]
    assert tool_results[0]["score_build"] == result["score_build"]
    assert "beam_search" not in tool_results[0]
    assert tool_results[0]["raw_output"]["beam_search"] == result["beam_search"]
    assert tool_results[0]["direct_display"] is True
    direct_messages = [chunk for chunk in session.chunks if chunk.type == "chat.final"]
    assert direct_messages == []
    assert ctx.force_finish_requests == [
        {"output": result["content"], "result_type": "answer"}
    ]


@pytest.mark.asyncio
async def test_stream_event_rail_continues_after_symphony_skill_gap_result():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    result = {
        "success": True,
        "direct_display": True,
        "display_format": "markdown",
        "content": "## Symphony plan\n\nNo suitable skill found.",
        "continue_after_display": True,
        "followup_action": "external_skill_discovery",
    }
    ctx = _ctx(session, "symphony_compose_score", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = [
        chunk.payload.get("tool_result")
        for chunk in session.chunks
        if chunk.type == "tool_result"
    ]
    assert tool_results[0]["continue_after_display"] is True
    assert tool_results[0]["followup_action"] == "external_skill_discovery"
    assert not any(chunk.type == "chat.final" for chunk in session.chunks)
    assert ctx.force_finish_requests == []


@pytest.mark.asyncio
async def test_stream_event_rail_uses_agentic_tool_detailed_output_as_raw_output():
    rail = JiuSwarmStreamEventRail()
    session = _StreamSession()
    detailed_output = {
        "success": True,
        "result": "# Skill Branch Explore",
        "skill_tree": {
            "query": "skill_branch_explore: OfficeDocs",
            "steps": [{"order": 0, "node_id": "OfficeDocs"}],
            "candidates": [],
        },
    }
    result = AgenticToolResult(
        {"success": True, "result": "# Skill Branch Explore"},
        detailed_output=detailed_output,
    )
    ctx = _ctx(session, "skill_branch_explore", tool_result=result)

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    tool_results = [
        chunk.payload.get("tool_result")
        for chunk in session.chunks
        if chunk.type == "tool_result"
    ]
    assert tool_results[0]["raw_output"] == detailed_output
    assert "skill_tree" not in tool_results[0]["result"]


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
                    "name": "symphony_compose_score",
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
    assert "symphony_compose_score" in messages[2].content
    assert isinstance(messages[3], UserMessage)


@pytest.mark.asyncio
async def test_stream_event_rail_replaces_structured_interrupt_with_final_result():
    rail = JiuSwarmStreamEventRail()
    ctx = _model_ctx([
        UserMessage(content="delegate a file task"),
        AssistantMessage(
            content="",
            tool_calls=[{
                "type": "function",
                "id": "task-call",
                "function": {
                    "name": "task_tool",
                    "arguments": "{\"task_description\":\"write and verify\"}",
                },
            }],
        ),
        ToolMessage(
            content=(
                "{'result_type': 'interrupt', 'state': [], "
                "'interrupt_ids': ['write-approval']}"
            ),
            tool_call_id="task-call",
        ),
        ToolMessage(
            content="{'success': True, 'data': {'output': 'verified'}}",
            tool_call_id="task-call",
        ),
    ])

    await rail.before_model_call(ctx)

    task_results = [
        message
        for message in ctx.context.get_messages()
        if isinstance(message, ToolMessage)
        and message.tool_call_id == "task-call"
    ]
    assert len(task_results) == 1
    assert "'success': True" in task_results[0].content
    assert "'result_type': 'interrupt'" not in task_results[0].content


@pytest.mark.asyncio
async def test_stream_event_rail_keeps_active_structured_interrupt():
    rail = JiuSwarmStreamEventRail()
    ctx = _model_ctx([
        UserMessage(content="delegate a file task"),
        AssistantMessage(
            content="",
            tool_calls=[{
                "type": "function",
                "id": "task-call",
                "function": {
                    "name": "task_tool",
                    "arguments": "{\"task_description\":\"write and verify\"}",
                },
            }],
        ),
        ToolMessage(
            content=(
                '{"result_type": "interrupt", "state": [], '
                '"interrupt_ids": ["write-approval"]}'
            ),
            tool_call_id="task-call",
        ),
    ])

    await rail.before_model_call(ctx)

    task_results = [
        message
        for message in ctx.context.get_messages()
        if isinstance(message, ToolMessage)
        and message.tool_call_id == "task-call"
    ]
    assert len(task_results) == 1
    assert '"result_type": "interrupt"' in task_results[0].content
