"""Concurrent transport requests must not reuse clock-derived queue identities."""

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest

from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.video_duplex.backend import task_adapter


@pytest.mark.asyncio
async def test_concurrent_history_queries_use_unique_transport_ids_with_frozen_clock(monkeypatch):
    monkeypatch.setattr(task_adapter.time, "time_ns", lambda: 1796289340256330300)
    requests = []
    pending = set()
    ready = asyncio.Event()
    count = 32

    async def send_request(envelope):
        request = e2a_to_agent_request(envelope)
        if request.request_id in pending:
            raise RuntimeError("duplicate in-flight request_id")
        pending.add(request.request_id)
        requests.append(request)
        if len(requests) == count:
            ready.set()
        try:
            await ready.wait()
            return SimpleNamespace(ok=True, payload={"persisted": True, "event_id": request.params["event_id"]})
        finally:
            pending.remove(request.request_id)

    client = {"value": SimpleNamespace(send_request=send_request)}
    results = await asyncio.wait_for(asyncio.gather(*[
        task_adapter.task_agent_query(
            client, ReqMethod.VIDEO_CONVERSATION_APPEND,
            {"event_id": "same-event-retried", "content": "hello", "wait_for_persistence": True},
            "same-session", "same-owner",
        ) for _ in range(count)
    ]), timeout=5)
    assert len({request.request_id for request in requests}) == count
    assert all(UUID(request.request_id.removeprefix("task-query-")).version == 4 for request in requests)
    assert all(request.session_id == "same-session" and request.user_id == "same-owner" for request in requests)
    assert all(result == {"persisted": True, "event_id": "same-event-retried"} for result in results)
    assert not pending
