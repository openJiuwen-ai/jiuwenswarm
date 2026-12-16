# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web stream cleanup must not manufacture another end-of-turn signal."""

from types import SimpleNamespace

import pytest
from agent_gateway.message_handler.message_handler import MessageHandler
from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.message import ReqMethod

from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.mark.asyncio
async def test_committed_web_idle_is_not_followed_by_a_synthetic_idle(monkeypatch):
    async def stream(env):
        yield AgentResponseChunk(
            request_id=env.request_id, channel_id="web",
            payload={"event_type": "chat.final", "content": "first answer"},
        )
        await handler._handle_agent_server_push(build_server_push_wire({
            "request_id": env.request_id, "session_id": env.session_id, "channel_id": "web",
            "payload": {
                "event_type": "chat.processing_status", "request_id": env.request_id,
                "is_processing": False, "runtime_state_revision": 4, "is_complete": True,
            },
        }))

    monkeypatch.setattr(MessageHandler, "_instance", None)
    handler = MessageHandler(
        SimpleNamespace(send_request_stream=stream),
        session_login_bindings=NullSessionLoginBindings(),
    )
    metadata = {"method": "chat.send"}
    env = e2a_from_agent_fields(
        request_id="first", channel_id="web", session_id="session-1",
        req_method=ReqMethod.CHAT_SEND, is_stream=True, params={}, metadata=metadata,
    )
    await handler.process_stream(env, env.session_id, metadata)
    events = []
    while handler.robot_messages_size:
        message = await handler.consume_robot_messages(timeout=0)
        if message.payload.get("event_type") in {"chat.final", "chat.processing_status"}:
            events.append((message.payload["event_type"], message.payload.get("runtime_state_revision")))
    assert events == [("chat.final", None), ("chat.processing_status", 4)]
