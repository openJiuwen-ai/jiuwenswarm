# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the original queue driver with a real Team coordinator and a test consumer."""

from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.meeting import MeetingCoordinator
from openjiuwen.agent_teams.schema.meeting import MeetingScope, SpeechRequest, SpeechRequestStatus
from openjiuwen.agent_teams.tools.database import DatabaseConfig, TeamDatabase

from jiuwenswarm.extensions.meeting.grant_driver import MeetingGrantDriver
from jiuwenswarm.extensions.meeting.messages import publish_message


@pytest.mark.asyncio
@pytest.mark.parametrize("human", [False, True])
async def test_grant_requires_playback_and_interruption_receipts(human):
    scope = MeetingScope("session", "team", "meeting")
    db = TeamDatabase(DatabaseConfig(connection_string=":memory:"))
    coordinator = MeetingCoordinator(db, scope)
    consumer = Mock()
    consumer.speech_ready = AsyncMock()
    consumer.speech_error = AsyncMock()
    consumer.stop = AsyncMock()

    async def stop_audio(interruption):
        state = await coordinator.get_state()
        assert state.interruption_id == interruption.interruption_id
        assert await coordinator.grant_next() is None

    consumer.interrupt = AsyncMock(side_effect=stop_audio)

    async def publish_granted(
        request_id: str, lease_token: str, playback_ready: bool, retry: bool,
    ) -> SpeechRequest | None:
        return await publish_message(coordinator, None, None, request_id, lease_token, playback_ready, retry)

    driver = MeetingGrantDriver(
        coordinator, consumer, is_current=AsyncMock(return_value=True), publish_granted=publish_granted,
    )
    try:
        await db.initialize()
        await db.team.create_team(scope.team_name, "Team", "team-leader")
        await db.member.create_member("team-leader", scope.team_name, "Leader", "{}", "ready")
        await db.member.create_member("alice", scope.team_name, "Alice", "{}", "ready")
        await db.meeting.enable_team_meeting(scope.session_id, scope.team_name, meeting_id=scope.meeting_id)
        request = await coordinator.for_member("alice").request_speech(speech_text="Testing playback")
        second = await coordinator.for_member("alice").request_speech(speech_text="Next speaker")

        await driver._step()
        ready = consumer.speech_ready.await_args.args[0]
        assert ready.request_id == request.request_id
        assert await driver.playback_is_current(scope, request.request_id, ready.lease_token)
        assert not await driver.complete_playback(scope, request.request_id, "stale-token")
        assert await coordinator.grant_next() is None
        with pytest.raises(ValueError, match="Only the meeting Leader"):
            await driver.interrupt(ready.lease_token, leader="alice")
        assert await driver.interrupt("stale-token", leader="team-leader") is None

        interruption = await driver.interrupt(ready.lease_token, human=human, leader=None if human else "team-leader")
        assert interruption is not None
        if human:
            assert not await driver.resolve_input("different-input")
            assert await coordinator.grant_next() is None
            assert await driver.resolve_input(interruption.interruption_id)
            assert await driver.resolve_input(interruption.interruption_id)
        assert (await coordinator.get_request(request.request_id)).status == SpeechRequestStatus.INTERRUPTED
        assert (await coordinator.get_state()).interruption_id is None

        await driver._step()
        next_grant = consumer.speech_ready.await_args.args[0]
        assert next_grant.request_id == second.request_id
        assert await driver.complete_playback(scope, second.request_id, next_grant.lease_token)
        assert (await coordinator.get_state()).lease_token is None
    finally:
        await db.close()
