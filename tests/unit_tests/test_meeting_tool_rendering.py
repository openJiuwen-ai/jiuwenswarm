# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model-facing results for meeting controls."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from openjiuwen.agent_teams.meeting import MeetingCoordinator
from openjiuwen.agent_teams.meeting.member import MeetingMemberClient
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent, ModelCallInputs, ToolCallInputs
from openjiuwen.harness.tools.base_tool import ToolOutput
from openjiuwen.agent_teams.tools.tool_message import MAX_CONTENT_CHARS
from openjiuwen.agent_teams.schema.meeting import (
    MeetingScope,
    MeetingState,
    MeetingStatus,
    SpeechInterruption,
    SpeechRequest,
    SpeechRequestStatus,
)

from jiuwenswarm.extensions.meeting.messages import GroupMeetingSendMessageTool, MeetingSendMessageTool, MeetingSpeakTool
from jiuwenswarm.extensions.meeting.publication import (
    MeetingPublicationRail,
    MeetingSetAddressedMembersTool,
    create_meeting_publication_rail,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("language, idle_text", [("en", "No active meeting speaker."), ("cn", "当前没有发言者。")])
async def test_meeting_get_speaker_renders_active_lease_and_idle_state(language, idle_text):
    scope = MeetingScope(session_id="session", team_name="team", meeting_id="meeting")
    request = SpeechRequest(
        scope=scope,
        request_id="speech-1",
        member_name="alice",
        source_message_id="private-message",
        speech_text="Private speech",
        sequence=1,
        status=SpeechRequestStatus.GRANTED,
        lease_token="active-lease",
        created_at=1,
        granted_at=2,
        content="Private message",
    )
    coordinator = Mock(spec=MeetingCoordinator)
    coordinator.for_member.side_effect = lambda name: MeetingMemberClient(coordinator, name)
    coordinator.get_state.return_value = MeetingState(scope, "leader", (), "speech-1", "active-lease", None, 1)
    coordinator.get_speaker.side_effect = [request, None]
    rail = await create_meeting_publication_rail(coordinator, "leader", language=language, create_send_tool=Mock())
    tool = rail._tools["meeting_get_speaker"]

    result = await tool.invoke({})
    assert result.success
    assert result.data["content"] is None
    rendered = tool.render_for_llm(result)
    speaker = json.loads(rendered)
    assert speaker["member_name"] == "alice"
    assert speaker["lease_token"] == "active-lease"
    assert "Private" not in rendered

    idle = await tool.invoke({})
    assert idle.success
    assert tool.render_for_llm(idle) == idle_text


@pytest.mark.asyncio
async def test_scoped_interrupt_validates_token_and_preserves_member_identity():
    scope = MeetingScope("session", "team", "meeting")
    coordinator = Mock(spec=MeetingCoordinator)
    coordinator.for_member.side_effect = lambda name: MeetingMemberClient(coordinator, name)
    coordinator.get_state.return_value = MeetingState(scope, "leader", (), "speech-1", "active-lease", None, 1)
    create_send_tool = Mock()
    without_callback = await create_meeting_publication_rail(coordinator, "leader", create_send_tool=create_send_tool)
    assert "meeting_interrupt_speech" not in without_callback._tools

    interrupt = AsyncMock(return_value=SpeechInterruption("interruption-1", "speech-1", "active-lease"))
    rail = await create_meeting_publication_rail(
        coordinator, "leader", create_send_tool=create_send_tool, on_interrupt=interrupt,
    )
    tool = rail._tools["meeting_interrupt_speech"]
    for inputs in ([], {}, {"expected_token": 0}, {"expected_token": " "}, {"expected_token": "token", "extra": 1}):
        assert not (await tool.invoke(inputs)).success
    interrupt.assert_not_awaited()
    result = await tool.invoke({"expected_token": "active-lease"})
    interrupt.assert_awaited_once_with("leader", "active-lease")
    assert result.success
    assert result.data == {
        "interruption_id": "interruption-1", "request_id": "speech-1", "lease_token": "active-lease",
    }


@pytest.mark.asyncio
async def test_meeting_speak_validates_shape_and_forwards_original_speech():
    send_tool = Mock(spec=MeetingSendMessageTool)
    send_tool.invoke.return_value = ToolOutput(success=True, data={"type": "queued"})
    tool = MeetingSpeakTool(send_tool, language="en")
    for inputs in ([], {}, {"speech_text": 0}, {"speech_text": " "}, {"speech_text": "speech", "extra": 1}):
        assert not (await tool.invoke(inputs)).success
    send_tool.invoke.assert_not_awaited()
    assert (await tool.invoke({"speech_text": " speech "})).success
    send_tool.invoke.assert_awaited_once_with({"to": "user", "content": "", "summary": "", "speech_text": " speech "})


@pytest.mark.asyncio
async def test_meeting_send_preserves_full_message_and_localizes_receipt():
    backend = Mock(is_leader=False, member_name="alice")
    coordinator = Mock()
    coordinator.enqueue_message = AsyncMock(return_value=Mock(request_id="request-1"))
    source = ToolCard(
        id="team.send_message", name="send_message", description="Send",
        input_params={"type": "object", "properties": {
            "to": {"type": "string"}, "content": {"type": "string"},
        }, "required": ["to", "content"]},
    )
    tool = MeetingSendMessageTool(backend, coordinator, source, language="cn")
    args = {"to": "user", "content": "完整消息", "speech_text": "语音摘要"}
    assert "发言队列" in tool.card.description
    result = await tool.invoke(args)
    assert result.success
    coordinator.enqueue_message.assert_awaited_once()
    call = coordinator.enqueue_message.await_args
    assert call.args == ("alice", "完整消息")
    assert call.kwargs["speech_text"] == "语音摘要"
    assert tool.render_for_llm(result) == "消息已加入会议发言队列：request-1"
    rejected = await tool.invoke({**args, "speech_text": ""})
    assert not rejected.success
    assert rejected.error == "speech_text 必须为非空字符串"
    coordinator.enqueue_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_group_meeting_rejects_oversized_content_before_enqueue():
    backend = Mock(conversation_mode="group_chat", member_name="alice")
    backend.group_conversation = AsyncMock(return_value=object())
    coordinator = Mock(enqueue_message=AsyncMock(return_value=Mock(request_id="request-1")))
    source = ToolCard(
        id="team.group_send_message", name="group_send_message", description="Send to group",
        input_params={"type": "object", "properties": {
            "content": {"type": "string"}, "client_message_id": {"type": "string"},
        }, "required": ["content", "client_message_id"]},
    )
    tool = GroupMeetingSendMessageTool(backend, coordinator, source, language="en")
    args = {"content": "a" * (MAX_CONTENT_CHARS + 1), "client_message_id": "request-1", "speech_text": "Summary"}
    rejected = await tool.invoke(args)
    assert not rejected.success
    assert str(MAX_CONTENT_CHARS) in rejected.error
    coordinator.enqueue_message.assert_not_awaited()
    accepted = await tool.invoke({**args, "content": "a" * MAX_CONTENT_CHARS})
    assert accepted.success
    coordinator.enqueue_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("leader", [False, True])
async def test_meeting_rail_filters_tools_and_blocks_hidden_calls(leader):
    rail = MeetingPublicationRail(Mock(), "member", leader=leader, create_send_tool=Mock())
    names = ["send_message", "group_send_message", "meeting_send_message", "meeting_speak", "build_team", "file_read"]
    tools = [SimpleNamespace(name=name) for name in names]
    ctx = AgentCallbackContext(agent=Mock(), inputs=ModelCallInputs(tools=tools), extra={"_streaming": True})
    await rail.before_model_call(ctx)
    expected = ["send_message", "group_send_message", "meeting_send_message", "meeting_speak", "file_read"] if leader else [
        "meeting_send_message", "meeting_speak", "file_read",
    ]
    assert [tool.name for tool in ctx.inputs.tools] == expected
    assert ctx.extra["_streaming"] is leader
    ctx.inputs.response = SimpleNamespace(tool_calls=[object()])
    await rail.after_model_call(ctx)
    assert ctx.extra["_streaming"] is True
    assert not ctx.has_force_finish_request
    assert rail.callback_priority(AgentCallbackEvent.BEFORE_MODEL_CALL) == 0
    assert rail.callback_priority(AgentCallbackEvent.BEFORE_TOOL_CALL) == 0
    assert rail.callback_priority(AgentCallbackEvent.AFTER_MODEL_CALL) == rail.priority

    for name in ("build_team", "send_message", "group_send_message", "meeting_send_message", "file_read"):
        inputs = ToolCallInputs(tool_name=name, tool_call=SimpleNamespace(id=name))
        tool_ctx = AgentCallbackContext(agent=ctx.agent, inputs=inputs, extra={})
        await rail.before_tool_call(tool_ctx)
        blocked = name == "build_team" or (not leader and name in {"send_message", "group_send_message"})
        if blocked:
            assert tool_ctx.extra["_skip_tool_calls"][name]
            assert not inputs.tool_result.success
            assert inputs.tool_msg.content == inputs.tool_result.error
        else:
            assert not tool_ctx.extra.get("_skip_tool_calls")
            assert inputs.tool_result is None

    # Preserve an earlier rail's permission decision instead of replacing it.
    for extra in ({"_skip_tool": True}, {"_skip_tool_calls": {"build_team": True}}):
        prior = ToolOutput(success=False, error="permission denied")
        inputs = ToolCallInputs(tool_name="build_team", tool_call=SimpleNamespace(id="build_team"), tool_result=prior)
        tool_ctx = AgentCallbackContext(agent=ctx.agent, inputs=inputs, extra=extra)
        await rail.before_tool_call(tool_ctx)
        assert inputs.tool_result is prior


@pytest.mark.asyncio
@pytest.mark.parametrize("leader,queued", [(False, False), (False, True), (True, True)])
async def test_meeting_rail_final_text_and_queue_wakeup(leader, queued):
    wake = Mock()
    rail = MeetingPublicationRail(Mock(), "member", leader=leader, create_send_tool=Mock(), on_queued=wake)
    ctx = AgentCallbackContext(agent=Mock(), inputs=ModelCallInputs(), extra={"_streaming": True})
    await rail.before_model_call(ctx)
    if queued:
        ctx.inputs = ToolCallInputs(tool_name="meeting_speak" if leader else "meeting_send_message",
                                    tool_result=ToolOutput(success=True, data={"type": "queued"}))
        await rail.after_tool_call(ctx)
        wake.assert_called_once_with()
    else:
        wake.assert_not_called()
    ctx.inputs = ModelCallInputs(response=SimpleNamespace(tool_calls=[]))
    await rail.after_model_call(ctx)
    assert ctx.extra["_streaming"] is True
    if leader:
        assert not ctx.has_force_finish_request
    else:
        assert ctx.has_force_finish_request
        assert ctx.consume_force_finish().result == {"output": "", "result_type": "answer", "meeting_queued": queued}


@pytest.mark.asyncio
async def test_addressed_members_normalize_names_before_validation_and_update():
    scope = MeetingScope("session", "team", "meeting")
    state = MeetingState(scope, "leader", (), None, None, None, 1)
    coordinator = Mock(spec=MeetingCoordinator)
    coordinator.for_member.side_effect = lambda name: MeetingMemberClient(coordinator, name)
    coordinator.get_state.return_value = state
    coordinator.set_addressed_members.return_value = True
    notify = AsyncMock()
    tool = MeetingSetAddressedMembersTool(coordinator, "leader", notify)

    result = await tool.invoke({"member_names": [" bob ", "alice", " alice "]})
    assert result.success
    assert result.data == {"addressed_members": ["alice", "bob"]}
    assert [call.args[0] for call in coordinator.require_member.await_args_list] == ["leader", "alice", "bob"]
    coordinator.set_addressed_members.assert_awaited_once_with(["alice", "bob"])
    notify.assert_awaited_once_with(["alice", "bob"])

    for invalid in (["   "], [1], ["x" * 256]):
        assert not (await tool.invoke({"member_names": invalid})).success
    coordinator.set_addressed_members.assert_awaited_once()
    notify.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_member", ["missing", "unknown", "wrong-meeting", "disabled"])
async def test_addressed_members_reject_invalid_member_state_without_update(invalid_member):
    scope = MeetingScope("session", "team", "meeting")
    active = MeetingState(scope, "leader", (), None, None, None, 1)
    coordinator = Mock(spec=MeetingCoordinator)
    coordinator.for_member.side_effect = lambda name: MeetingMemberClient(coordinator, name)
    member_state = None
    if invalid_member == "wrong-meeting":
        member_state = MeetingState(MeetingScope("other", "team", "meeting"), "leader", (), None, None, None, 1)
    elif invalid_member == "disabled":
        member_state = MeetingState(scope, "leader", (), None, None, None, 1, status=MeetingStatus.DISABLED)
    elif invalid_member == "unknown":
        coordinator.require_member.side_effect = ["leader", ValueError("Member has departed")]
    coordinator.get_state.side_effect = [active, member_state]
    notify = AsyncMock()
    tool = MeetingSetAddressedMembersTool(coordinator, "leader", notify, language="cn")

    result = await tool.invoke({"member_names": [" alice "]})
    assert not result.success
    assert result.error == "成员 alice 不是当前会议的有效参与者"
    coordinator.set_addressed_members.assert_not_awaited()
    notify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("language, expected_error", [
    ("en", "Could not update the meeting’s speaking priority list."),
    ("cn", "无法更新会议发言优先列表。"),
])
async def test_addressed_members_localize_update_failure_without_notifying(language: str, expected_error: str):
    scope = MeetingScope("session", "team", "meeting")
    coordinator = Mock(spec=MeetingCoordinator)
    coordinator.for_member.side_effect = lambda name: MeetingMemberClient(coordinator, name)
    coordinator.get_state.return_value = MeetingState(scope, "leader", (), None, None, None, 1)
    coordinator.set_addressed_members.side_effect = SQLAlchemyError("simulated database failure")
    notify = AsyncMock()
    tool = MeetingSetAddressedMembersTool(coordinator, "leader", notify, language=language)

    result = await tool.invoke({"member_names": ["alice"]})

    coordinator.set_addressed_members.assert_awaited_once_with(["alice"])
    assert not result.success
    assert result.error == expected_error
    notify.assert_not_awaited()
