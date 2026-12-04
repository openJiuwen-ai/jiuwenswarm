"""Regression coverage for the web meeting's leader interruption boundary."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.meeting import MeetingCoordinator
from openjiuwen.agent_teams.schema.meeting import MeetingScope, SpeechRequest, SpeechRequestStatus
from openjiuwen.agent_teams.tools.database import DatabaseConfig, TeamDatabase

from jiuwenswarm.extensions.meeting.grant_driver import MeetingGrantDriver
from jiuwenswarm.extensions.meeting import meeting_manager
from jiuwenswarm.extensions.meeting.playback import BrowserPlaybackConsumer
from jiuwenswarm.extensions.meeting.publication import create_meeting_publication_rail


@pytest.mark.asyncio
async def test_active_group_meeting_delivers_private_input_once_without_posting(monkeypatch):
    from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager

    publication = Mock(return_value=object())
    monkeypatch.setattr(meeting_manager, "get_active_publication", publication)
    backend = SimpleNamespace(conversation_mode="group_chat", team_name="team", append_group_message=AsyncMock())
    agent = SimpleNamespace(team_backend=backend, deliver_input=AsyncMock())
    payload = meeting_manager.private_group_leader_input("session", backend, "Could you clarify the last point?")
    result = await TeamRuntimeManager._dispatch_payload(agent, payload)

    assert result.ok
    publication.assert_called_once_with("session", "team")
    agent.deliver_input.assert_awaited_once_with("Could you clarify the last point?", run_context=None)
    backend.append_group_message.assert_not_awaited()

    publication.return_value = None
    with pytest.raises(ValueError, match="active group meeting"):
        meeting_manager.private_group_leader_input("session", backend, "Second question")


@pytest.mark.asyncio
@pytest.mark.parametrize("human", [False, True])
async def test_meeting_interruptions_release_only_after_the_required_receipts(human):
    scope = MeetingScope("session", "team", "meeting")
    db = TeamDatabase(DatabaseConfig(connection_string=":memory:"))
    coordinator = MeetingCoordinator(db, scope)
    pushes = []

    async def emit(payload: dict) -> bool:
        pushes.append(payload)
        if payload["event"] == "meeting.speech.stop":
            state = await coordinator.get_state()
            assert state.interruption_id == payload["stop_id"]
            consumer.confirm_stop(payload["stop_id"])
        return True

    async def publish_granted(
        request_id: str, lease_token: str, playback_ready: bool, _retry: bool,
    ) -> SpeechRequest | None:
        return await coordinator.finish_publication(request_id, lease_token, playback_ready=playback_ready)

    voices = Mock()
    voices.get_voice.return_value = Mock(provider_voice_id="voice", model="model", catalog_version="v1")
    consumer = BrowserPlaybackConsumer(scope, voices, owner_id="owner", route_id="route", config_revision="v1", emit=emit)
    driver = MeetingGrantDriver(coordinator, consumer, is_current=AsyncMock(return_value=True), publish_granted=publish_granted)
    consumer.driver = driver

    try:
        await db.initialize()
        await db.team.create_team(scope.team_name, "Team", "team-leader")
        # Team creation currently leaves the leader's member role at the teammate default.
        await db.member.create_member("team-leader", scope.team_name, "Leader", "{}", "ready")
        await db.member.create_member("alice", scope.team_name, "Alice", "{}", "ready")
        await db.meeting.enable_team_meeting(scope.session_id, scope.team_name, meeting_id=scope.meeting_id)
        request = await coordinator.for_member("alice").request_speech(speech_text="Testing playback")
        await driver._step()
        ready, = pushes

        rail = await create_meeting_publication_rail(
            coordinator, "team-leader", create_send_tool=Mock(),
            on_interrupt=lambda member, token: driver.interrupt(token, leader=member),
        )
        lookup = rail._tools["meeting_get_speaker"]
        token = json.loads(lookup.render_for_llm(await lookup.invoke({})))["lease_token"]
        assert token == ready["lease_token"]

        with pytest.raises(ValueError, match="Only the meeting Leader"):
            await driver.interrupt(token, leader="alice")
        assert await driver.interrupt("stale-token", leader="team-leader") is None
        assert len(pushes) == 1

        if human:
            interruption = await driver.interrupt(token, human=True)
            assert interruption is not None
            interruption_id = interruption.interruption_id
            assert (await coordinator.get_state()).interruption_id == interruption_id
            assert not await driver.resolve_input("different-input")
            assert await coordinator.grant_next() is None
            assert await driver.resolve_input(interruption_id)
            assert await driver.resolve_input(interruption_id)
        else:
            result = await rail._tools["meeting_interrupt_speech"].invoke({"expected_token": token})
            assert result.success, result.error
            interruption_id = result.data["interruption_id"]
        stop = pushes[1]
        assert stop["event"] == "meeting.speech.stop"
        assert stop["playback_id"] == ready["playback_id"]
        assert stop["stop_id"] == interruption_id
        assert (await coordinator.get_request(request.request_id)).status == SpeechRequestStatus.INTERRUPTED
        assert (await coordinator.get_state()).interruption_id is None
    finally:
        await db.close()
