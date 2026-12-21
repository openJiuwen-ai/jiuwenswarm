# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model-facing results for meeting controls."""

import json
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.meeting import MeetingCoordinator
from openjiuwen.agent_teams.meeting.member import MeetingMemberClient
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.agent_teams.schema.meeting import (
    MeetingScope,
    MeetingState,
    SpeechRequest,
    SpeechRequestStatus,
)

from jiuwenswarm.extensions.meeting.messages import MeetingSendMessageTool
from jiuwenswarm.extensions.meeting.publication import create_meeting_publication_rail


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
