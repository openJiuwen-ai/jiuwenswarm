# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Successful Smart retirement closes only its original control over host push."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session.model import SessionWorkKind, TeamExecutionDetails, TeamWaiterKind
from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["success", "rejected", "wrong_generation", "replaced_generation", "blank_channel", "push_failure", "cancel"])
async def test_retired_permission_push_uses_original_verified_owner(monkeypatch, tmp_path, case):
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_sessions_dir", lambda: tmp_path)
    runtime = AgentRuntime(agent_manager=Mock(), initializer=AsyncMock())
    runtime._started = True
    coordinator = runtime._session_coordinator
    await coordinator.register_session("team", "owner-channel")
    lifecycle = TeamSessionLifecycleAdapter(coordinator, Mock())
    runtime._session_runtime_lifecycle = lifecycle
    push = AsyncMock(return_value=True)
    if case == "push_failure":
        push.side_effect = RuntimeError("transport unavailable")
    elif case == "cancel":
        push.side_effect = asyncio.CancelledError()
    monkeypatch.setattr("jiuwenswarm.runtime.team_session_lifecycle.send_runtime_push", push)
    clear = AsyncMock()
    monkeypatch.setattr(runtime, "_clear_pending_interaction", clear)
    release = asyncio.Event()
    control_id = "smart-card-without-prefix"

    async def original(_context):
        yield RuntimeEvent.from_agent_message(
            AgentResponseChunk(request_id="owner", channel_id="owner-channel", payload={
                "event_type": "chat.ask_user_question", "request_id": control_id,
                "source": "permission_interrupt", "questions": [{"card_id": control_id}],
            }), request_id="owner", channel_id="owner-channel", session_id="team",
        )
        await release.wait()

    stream = coordinator.run_team_stream(
        "team", "owner", SessionWorkKind.TEAM_REQUEST, original,
        details=TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT),
        interaction_ids=lambda _event: frozenset({control_id}), channel_id="original-control-channel",
    )
    await anext(stream)
    owner = runtime.get_session_snapshot("team").executions[-1]
    if case == "blank_channel":
        # No fallback to the session's current/selected channel is permitted.
        snapshot = runtime.get_session_snapshot("team")
        monkeypatch.setattr(runtime, "get_session_snapshot", lambda _: replace(
            snapshot, executions=(replace(owner, channel_id=""),),
        ))
    elif case == "rejected":
        monkeypatch.setattr(coordinator, "retire_team_permission_control", lambda *_: False)
    elif case == "replaced_generation":
        read = coordinator.snapshot_session
        async def cleared(*_args):
            snapshot = read("team")
            monkeypatch.setattr(coordinator, "snapshot_session", lambda _: replace(snapshot, generation=2))
        clear.side_effect = cleared
    generation = 2 if case == "wrong_generation" else 1
    try:
        if case == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await runtime.retire_member_permission_card("team", generation, control_id)
        else:
            assert await runtime.retire_member_permission_card("team", generation, control_id) is (case != "rejected")
        notified = case in {"success", "push_failure", "cancel"}
        assert push.await_count == int(notified)
        if notified:
            envelope = push.call_args.args[0]
            assert envelope["session_id"] == "team"
            assert envelope["channel_id"] == owner.channel_id
            assert envelope["payload"] == {
                "event_type": "team.permission.retired", "session_id": "team",
                "source": "permission_interrupt", "team_smart_permission_retired": True,
                "question_request_ids": [control_id],
            }
        if case == "success":
            # Exercise this branch's installed frozen Gateway and E2A codec;
            # host acceptance alone does not prove browser-visible identities.
            from agent_gateway.message_handler.message_handler import MessageHandler
            from agent_gateway.channel_manager.web.web_connect import WebChannel
            from e2a.wire_codec import parse_agent_server_wire_chunk
            from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

            wire = build_server_push_wire(envelope)
            chunk = parse_agent_server_wire_chunk(wire)
            message = MessageHandler._chunk_to_message(chunk, session_id=envelope["session_id"])
            event_name = message.event_type.value if message.event_type is not None else message.payload["event_type"]
            assert event_name == "team.permission.retired"
            browser = WebChannel._build_event_payload(message, event_name)
            assert browser["session_id"] == "team"
            assert browser["source"] == "permission_interrupt"
            assert browser["team_smart_permission_retired"] is True
            assert browser["question_request_ids"] == [control_id]
        if case not in {"wrong_generation", "rejected", "blank_channel", "replaced_generation"}:
            assert not coordinator.has_control_target("team", control_id)
            # Reconnect authority no longer admits the old question, regardless of retained frames.
            assert runtime.recoverable_control("team", control_id, owner.execution_id) is None
        if case == "success":
            assert await runtime.retire_member_permission_card("team", 1, control_id)
            assert push.await_count == 1
    finally:
        release.set()
        await stream.aclose()
