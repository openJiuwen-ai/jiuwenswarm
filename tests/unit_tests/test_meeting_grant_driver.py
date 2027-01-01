# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the original queue driver with a real Team coordinator and a test consumer."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.group_chat.conversation import GroupConversationLog
from openjiuwen.agent_teams.meeting import MeetingCoordinator, MeetingRoute
from openjiuwen.agent_teams.paths import reset_task_openjiuwen_home, set_task_openjiuwen_home
from openjiuwen.agent_teams.schema.meeting import MeetingScope, SpeechRequest, SpeechRequestStatus
from openjiuwen.agent_teams.tools.database import DatabaseConfig, TeamDatabase
from openjiuwen.agent_teams.tools.message_manager import TeamMessageManager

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
        await driver.aclose()
        await db.close()


@pytest_asyncio.fixture
async def publication_runtime(tmp_path):
    scope = MeetingScope("publication-session", "publication-team", "meeting")
    home_token = set_task_openjiuwen_home(tmp_path / "home")
    session_token = set_session_id(scope.session_id)
    db = TeamDatabase(DatabaseConfig(connection_string=":memory:"))
    try:
        await db.initialize()
        db.message._file_store = None
        await db.team.create_team(scope.team_name, "Team", "team-leader")
        for name in ("team-leader", "alice", "bob", "charlie"):
            await db.member.create_member(name, scope.team_name, name, "{}", "ready")
        await db.create_cur_session_tables()
        await db.meeting.enable_team_meeting(scope.session_id, scope.team_name, meeting_id=scope.meeting_id)
        coordinator = MeetingCoordinator(db, scope)
        manager = TeamMessageManager(scope.team_name, "alice", db, AsyncMock())
        conversation = GroupConversationLog(scope.team_name, scope.session_id)
        yield SimpleNamespace(scope=scope, db=db, coordinator=coordinator, manager=manager, conversation=conversation)
    finally:
        await db.close()
        reset_session_id(session_token)
        reset_task_openjiuwen_home(home_token)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [
    MeetingRoute("direct", ("bob",)),
    MeetingRoute("multicast", ("bob", "charlie")),
    MeetingRoute("broadcast"),
    MeetingRoute("group_chat"),
], ids=["direct", "multicast", "broadcast", "group-chat"])
async def test_publication_retry_reuses_persisted_messages(publication_runtime, monkeypatch, route):
    runtime = publication_runtime
    coordinator = runtime.coordinator
    mentions = ("bob",) if route.kind == "group_chat" else ()
    queued = await coordinator.enqueue_message(
        "alice", "Full meeting message", speech_text="Spoken summary", route=route, mentions=mentions,
        request_id="request-1",
    )
    consumer = Mock(speech_ready=AsyncMock(), speech_error=AsyncMock(), stop=AsyncMock(), interrupt=AsyncMock())
    ready = asyncio.Event()
    consumer.speech_ready.side_effect = lambda request: ready.set()
    finish = coordinator.finish_publication
    attempts = []

    async def fail_first_finish(request_id, lease_token, **kwargs):
        attempts.append(kwargs["source_message_ids"])
        if len(attempts) == 1:
            raise RuntimeError("Injected failure after text was committed")
        return await finish(request_id, lease_token, **kwargs)

    monkeypatch.setattr(coordinator, "finish_publication", fail_first_finish)

    async def publish(request_id, lease_token, playback_ready, retry):
        return await publish_message(
            coordinator, runtime.manager, runtime.conversation, request_id, lease_token, playback_ready, retry,
        )

    driver = MeetingGrantDriver(coordinator, consumer, is_current=AsyncMock(return_value=True), publish_granted=publish)
    try:
        await driver._step()
        assert driver.state.phase == "publication_failed"
        assert driver.state.request.delivery_error == "Injected failure after text was committed"
        consumer.speech_ready.assert_not_awaited()
        first_ids, = attempts
        assert len(first_ids) == (len(route.recipients) or 1)
        for message_id in first_ids:
            row = await runtime.db.message.get_message(message_id)
            assert row.content == "Full meeting message"
            assert row.from_member_name == "alice"
        assert await coordinator.grant_next() is None
        lease = driver.state.request.lease_token
        assert await driver.retry_publication(runtime.scope, queued.request_id, lease)
        await asyncio.wait_for(ready.wait(), timeout=5)
        assert attempts == [first_ids, first_ids]
        granted = consumer.speech_ready.await_args.args[0]
        assert granted.source_message_ids == first_ids
        assert granted.speech_text == "Spoken summary"
        if route.recipients:
            for recipient, message_id in zip(route.recipients, first_ids):
                rows = await runtime.db.message.get_messages(runtime.scope.team_name, recipient)
                assert [row.message_id for row in rows] == [message_id]
        else:
            rows = await runtime.db.message.get_broadcast_messages(runtime.scope.team_name, "bob")
            assert [row.message_id for row in rows] == list(first_ids)
        if route.kind == "group_chat":
            items = [json.loads(line) for line in runtime.conversation.history_path.read_text(encoding="utf-8").splitlines()]
            assert len(items) == 1
            assert items[0]["message_id"] == first_ids[0]
            assert items[0]["mentions"] == ["bob"]
        assert await driver.complete_playback(runtime.scope, queued.request_id, lease)
    finally:
        await driver.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_lost", [False, True], ids=["failed-audio", "lost-transport"])
async def test_failed_or_abandoned_audio_releases_claim(publication_runtime, transport_lost):
    runtime = publication_runtime
    coordinator = runtime.coordinator
    request = await coordinator.for_member("alice").request_speech(speech_text="First speech")
    consumer = Mock(speech_ready=AsyncMock(), speech_error=AsyncMock(), stop=AsyncMock(), interrupt=AsyncMock())

    async def publish(request_id, lease_token, playback_ready, retry):
        return await publish_message(coordinator, None, None, request_id, lease_token, playback_ready, retry)

    driver = MeetingGrantDriver(coordinator, consumer, is_current=AsyncMock(return_value=True), publish_granted=publish)
    try:
        await driver._step()
        lease = driver.state.request.lease_token
        if transport_lost:
            driver.abandon_transport(consumer)
            consumer.abandon_transport.assert_called_once_with()
            await driver.detach_consumer()
            consumer.stop.assert_awaited_once()
            assert driver.consumer is None
        else:
            assert await driver.fail_playback(runtime.scope, request.request_id, lease, advance=True)
        assert (await coordinator.get_request(request.request_id)).status == SpeechRequestStatus.INTERRUPTED
        assert (await coordinator.get_state()).lease_token is None
        assert not await driver.complete_playback(runtime.scope, request.request_id, lease)
    finally:
        await driver.aclose()


@pytest.mark.asyncio
async def test_playback_consumer_must_support_transport_abandonment():
    coordinator = Mock()
    consumer = SimpleNamespace(speech_ready=AsyncMock(), speech_error=AsyncMock(), stop=AsyncMock(), interrupt=AsyncMock())
    kwargs = {"is_current": AsyncMock(return_value=True), "publish_granted": AsyncMock()}
    with pytest.raises(ValueError, match="abandon"):
        MeetingGrantDriver(coordinator, consumer, **kwargs)
    driver = MeetingGrantDriver(coordinator, **kwargs)
    with pytest.raises(ValueError, match="abandon"):
        await driver.attach_consumer(consumer)
    assert driver.consumer is None
