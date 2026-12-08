# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
from jiuwenswarm.runtime.session.model import SessionWorkKind
from jiuwenswarm.server.runtime.session import session_history
from jiuwenswarm.server.worker import execution_requests


@pytest.mark.asyncio
async def test_background_output_waits_for_user_and_retries_same_request(monkeypatch):
    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("background-web", "web")
    user_started, user_done = asyncio.Event(), asyncio.Event()

    async def active_user():
        user_started.set()
        await user_done.wait()

    busy = asyncio.create_task(
        coordinator.run_unary("background-web", "user-a", SessionWorkKind.CHAT_STREAM, active_user),
    )
    await user_started.wait()

    host = execution_requests.ExecutionRequests()
    host._execution_runtime = lambda: SimpleNamespace(_session_coordinator=coordinator)
    host.send_push = AsyncMock(return_value=True)
    monkeypatch.setattr(execution_requests, "build_server_push_message", lambda **kwargs: kwargs)
    records, boundaries = [], []
    monkeypatch.setattr(session_history, "append_history_record", lambda **row: records.append(row))
    monkeypatch.setattr(
        session_history, "enqueue_history_request_completion",
        lambda *args, **kwargs: boundaries.append((args, kwargs)),
    )

    pending = True
    attempts = []
    reader_released = asyncio.Event()
    instance = SimpleNamespace(interaction_started=True, has_pending_background_notices=lambda: pending)

    class Driver:
        background_owner = object()

        async def wait_background_output_released(self, _instance):
            await reader_released.wait()

        @staticmethod
        def parse_background_output(chunk):
            return chunk

        @asynccontextmanager
        async def background_output(self, _instance, request):
            nonlocal pending
            attempts.append(request.request_id)
            assert request.params["source"] == "system" and "query" not in request.params
            if len(attempts) == 1:
                yield None
                return

            async def output():
                nonlocal pending
                pending = False
                yield {"event_type": "chat.delta", "content": "job done"}

            yield output()

    original = AgentRequest(
        request_id="user-a", channel_id="web", session_id="background-web",
        req_method=ReqMethod.CHAT_SEND, params={"query": "user text", "mode": "agent"}, is_stream=True,
    )
    delivery = asyncio.create_task(host.execute_internal_background_notification(Driver(), instance, original))
    try:
        await asyncio.sleep(0)
        assert not attempts
        user_done.set()
        await busy
        assert not attempts
        reader_released.set()
        await asyncio.wait_for(delivery, 5)
        assert len(attempts) == 2 and attempts[0] == attempts[1] != original.request_id
        rid = attempts[0]
        [record] = records
        assert (record["role"], record["content"], record["request_id"]) == ("assistant", "job done", rid)
        assert boundaries == [(("background-web", rid), {"terminal_status": "success"})]
        events = [call.args[0]["payload"] for call in host.send_push.await_args_list]
        assert [event["event_type"] for event in events] == [
            "chat.processing_status", "chat.delta", "chat.final", "chat.processing_status",
        ]
        assert all(event["turn_request_id"] == rid and event["source"] == "system" for event in events)
    finally:
        user_done.set()
        reader_released.set()
        await asyncio.gather(busy, delivery, return_exceptions=True)
        await coordinator.close()
