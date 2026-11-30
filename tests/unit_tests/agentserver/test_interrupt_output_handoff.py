# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real Core lease ordering with a deterministic, model-free input producer."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.harness.schema.interaction import (
    InteractionOutputStream,
    OutputLeaseManager,
)

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionQueue,
    RootPermissionQueueError,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_dispatch import (
    ROOT_PERMISSION_ANSWER_KEY,
    RootPermissionDispatch,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.output_handoff import OutputHandoff


class LeaseCore:
    """Use installed Core's actual output implementation, not mocked EOFs."""

    def __init__(self):
        self.output = OutputLeaseManager()
        self.sent = []

    async def attach_output(self):
        lease = await self.output.attach()
        return None if lease is None else InteractionOutputStream(self, lease)

    async def next_output(self, lease):
        return await self.output.next_item(lease)

    async def detach_output(self, token, *, abort_active_round):
        await self.output.detach(token)

    async def send_input(self, request):
        self.sent.append(request)
        if len(self.sent) > 1:
            await self.output.emit("continued exactly once")
            await self.output.finish_current()


def _request(source="", channel_id="process_cli"):
    return AgentRequest(
        request_id="answer" if source else "root",
        channel_id=channel_id,
        session_id="session",
        params={"source": source, "request_id": "card", "answers": [{"selected_options": ["allow_once"]}]},
    )


def _adapter(core):
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = core
    adapter._enable_auto_permission = False
    adapter._permission_dispatch = SimpleNamespace(release=Mock())
    adapter._goal_record_is_active = lambda: False
    return adapter


@pytest.mark.asyncio
async def test_core_finishing_lease_reproduces_lost_output_without_barrier():
    core = LeaseCore()
    old = await core.attach_output()
    await core.send_input("root")
    await core.output.finish_current()
    assert await core.attach_output() is None
    await core.send_input("answer")
    assert len(core.sent) == 2  # Accepted, but emit() discards finishing-lease output.
    assert [item async for item in old] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["process_cli", "tui", "web"])
@pytest.mark.parametrize(
    "source", ["", "ask_user_interrupt", "confirm_interrupt", "permission_interrupt"]
)
async def test_next_turn_waits_for_old_owner_and_sends_once(channel_id, source):
    core = LeaseCore()
    adapter = _adapter(core)
    old, _ = await adapter._attach_and_send_inputs(
        _request(channel_id=channel_id), {"query": "start"}, send_without_output=False
    )
    await core.output.finish_current()
    task = asyncio.create_task(
        adapter._attach_and_send_inputs(
            _request(source, channel_id), {"query": "answer"}, send_without_output=bool(source)
        )
    )
    try:
        await asyncio.sleep(0)
        assert not task.done()
        assert len(core.sent) == 1
        assert [item async for item in old] == []
        assert not task.done()  # EOF alone does not release the host's cleanup barrier.
        await old.close(abort_active_round=False)
        async with asyncio.timeout(1):
            resumed, dispatched = await task
            assert [item async for item in resumed] == ["continued exactly once"]
            await resumed.close(abort_active_round=False)
        assert dispatched is False
        assert len(core.sent) == 2
        assert not core.output.has_consumer()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await core.output.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_permission", [False, True])
async def test_new_turn_rejects_an_output_lease_it_cannot_claim(auto_permission):
    core = LeaseCore()
    adapter = _adapter(core)
    adapter._enable_auto_permission = auto_permission
    dispatch = RootPermissionDispatch(RootPermissionQueue())
    adapter._permission_dispatch = dispatch
    inputs = {"query": "next"}
    if auto_permission:
        handoff = await dispatch.acquire("session")
        inputs = dispatch.prepare(inputs, handoff)
    owner = await core.attach_output()
    try:
        stream, dispatched = await adapter._attach_and_send_inputs(
            _request(channel_id="web"), inputs, send_without_output=False
        )
        assert stream is None and not dispatched
        assert not core.sent
        assert not dispatch.lock.locked()
        if auto_permission:
            assert handoff.closed
        async with asyncio.timeout(1):
            retry = await dispatch.acquire("session")
        dispatch.release(dispatch.prepare({}, retry))
    finally:
        await owner.close(abort_active_round=False)


@pytest.mark.asyncio
async def test_cancel_during_handoff_never_delivers_answer_or_closes_other_owner():
    core = LeaseCore()
    adapter = _adapter(core)
    old, _ = await adapter._attach_and_send_inputs(
        _request(), {}, send_without_output=False
    )
    task = asyncio.create_task(
        adapter._attach_and_send_inputs(
            _request("ask_user_interrupt"), {}, send_without_output=True
        )
    )
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(core.sent) == 1
    assert core.output.has_consumer()
    await old.close(abort_active_round=False)


@pytest.mark.asyncio
async def test_close_failure_rejects_handoff():
    stream = AsyncMock()
    stream.close.side_effect = RuntimeError("close failed")
    holder = OutputHandoff(object(), stream)
    with pytest.raises(RuntimeError, match="close failed"):
        await holder.close()
    with pytest.raises(RuntimeError, match="Previous output owner"):
        await holder.wait()


@pytest.mark.asyncio
async def test_active_goal_keeps_ack_only_injection():
    core = LeaseCore()
    adapter = _adapter(core)
    old, _ = await adapter._attach_and_send_inputs(
        _request(), {}, send_without_output=False
    )
    adapter._goal_record_is_active = lambda: True
    async with asyncio.timeout(1):
        stream, _ = await adapter._attach_and_send_inputs(
            _request("ask_user_interrupt"), {}, send_without_output=True
        )
    assert stream is None
    assert [item async for item in old] == ["continued exactly once"]
    await old.close(abort_active_round=False)


async def _smart_handoff():
    core = LeaseCore()
    adapter = _adapter(core)
    old, _ = await adapter._attach_and_send_inputs(
        _request(), {}, send_without_output=False
    )
    queue = RootPermissionQueue()
    card = queue.begin(root_session_id="session", request_id="root",
                       execution_session_id="session", tool_call_id="card", tool_name="bash")
    card = queue.mark_pending(card.key, request=InterruptRequest(
        message="Approve bash", metadata={"tool_invocation_key": card.key.to_wire()},
    ),
                              auto_manual=True, root_context={"request_id": "root"})
    queue.reconcile({"result_type": "interrupt", "interrupt_ids": ["card"],
                     "state": [{"id": "card", "value": card.request}]}, root_session_id="session")
    adapter._enable_auto_permission = True
    adapter._permission_dispatch = RootPermissionDispatch(queue)
    return SimpleNamespace(core=core, adapter=adapter, old=old, queue=queue, card=card)


async def _reserve_smart(h):
    incoming = InteractiveInput()
    incoming.update("card", {"approved": True, "auto_confirm": False, "feedback": ""})
    handoff = await h.adapter._permission_dispatch.acquire("session")
    answer = h.queue.reserve_answer("session", incoming)
    return h.adapter._permission_dispatch.prepare(
        {"query": answer.interactive_input, ROOT_PERMISSION_ANSWER_KEY: answer}, handoff,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("finishing", [False, True])
@pytest.mark.parametrize("channel_id", ["web", "tui", "process_cli"])
async def test_smart_answer_waits_for_old_reader_and_dispatches_once(finishing, channel_id):
    h = await _smart_handoff()
    if finishing:
        await h.core.output.finish_current()
    inputs = await _reserve_smart(h)
    task = asyncio.create_task(h.adapter._attach_and_send_inputs(
        _request("permission_interrupt", channel_id), inputs, send_without_output=True,
    ))
    try:
        await asyncio.sleep(0)
        assert not task.done() and len(h.core.sent) == 1
        assert h.adapter._permission_dispatch.lock.locked()
        assert h.queue.get(h.card.key).state == "resuming"
        assert h.core.output.has_consumer()
        if not finishing:
            await h.core.output.finish_current()
        assert [item async for item in h.old] == []
        assert not task.done()
        await h.old.close(abort_active_round=False)
        async with asyncio.timeout(1):
            resumed, dispatched = await task
            assert [item async for item in resumed] == ["continued exactly once"]
            await resumed.close(abort_active_round=False)
        assert dispatched is True and len(h.core.sent) == 2
        assert isinstance(h.core.sent[-1].inputs["query"], InteractiveInput)
        assert not h.adapter._permission_dispatch.lock.locked()
        assert not h.core.output.has_consumer()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await h.core.output.shutdown()


@pytest.mark.asyncio
async def test_smart_wait_cancellation_releases_reservation_and_allows_normal_retry():
    h = await _smart_handoff()
    inputs = await _reserve_smart(h)
    task = asyncio.create_task(h.adapter._attach_and_send_inputs(
        _request("permission_interrupt"), inputs, send_without_output=True,
    ))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.queue.get(h.card.key).state == "pending"
    assert not h.adapter._permission_dispatch.lock.locked()
    assert len(h.core.sent) == 1 and h.core.output.has_consumer()
    await h.core.output.finish_current()
    assert [item async for item in h.old] == []
    await h.old.close(abort_active_round=False)
    resumed, dispatched = await h.adapter._attach_and_send_inputs(
        _request("permission_interrupt"), await _reserve_smart(h), send_without_output=True,
    )
    assert dispatched is True and len(h.core.sent) == 2
    assert [item async for item in resumed] == ["continued exactly once"]
    await resumed.close(abort_active_round=False)


@pytest.mark.asyncio
async def test_smart_close_failure_keeps_answer_pending_and_fails_closed(monkeypatch):
    h = await _smart_handoff()
    task = asyncio.create_task(h.adapter._attach_and_send_inputs(
        _request("permission_interrupt"), await _reserve_smart(h), send_without_output=True,
    ))
    await asyncio.sleep(0)
    assert not task.done() and h.adapter._permission_dispatch.lock.locked()
    monkeypatch.setattr(h.old.stream, "close", AsyncMock(side_effect=OSError("close failed")))
    with pytest.raises(OSError, match="close failed"):
        await h.old.close(abort_active_round=False)
    with pytest.raises(RuntimeError, match="Previous output owner failed"):
        await task
    assert h.queue.get(h.card.key).state == "pending"
    assert not h.adapter._permission_dispatch.lock.locked()
    with pytest.raises(RuntimeError, match="Previous output owner failed"):
        await h.adapter._attach_and_send_inputs(
            _request("permission_interrupt"), await _reserve_smart(h), send_without_output=True,
        )
    assert h.queue.get(h.card.key).state == "pending"
    assert not h.adapter._permission_dispatch.lock.locked()
    assert len(h.core.sent) == 1
    await h.core.output.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["missing", "foreign", "goal", "shutdown", "other_consumer"])
async def test_smart_answer_without_eligible_reader_keeps_output_unavailable(owner):
    h = await _smart_handoff()
    if owner == "missing":
        h.adapter._interaction_output_handoff = None
    elif owner == "foreign":
        h.old.owner = object()
    elif owner == "goal":
        h.adapter._goal_record_is_active = lambda: True
    elif owner == "shutdown":
        await h.old.close(abort_active_round=False)
        await h.core.output.shutdown()
    else:
        await h.old.close(abort_active_round=False)
        assert await h.core.attach_output() is not None
    async with asyncio.timeout(1):
        with pytest.raises(RootPermissionQueueError, match="output_unavailable"):
            await h.adapter._attach_and_send_inputs(
                _request("permission_interrupt"),
                await _reserve_smart(h),
                send_without_output=True,
            )
    assert h.queue.get(h.card.key).state == "pending"
    assert not h.adapter._permission_dispatch.lock.locked()
    assert len(h.core.sent) == 1
    await h.core.output.shutdown()




@pytest.mark.asyncio
async def test_send_failure_releases_new_output_and_preserves_error():
    core = LeaseCore()
    core.send_input = AsyncMock(side_effect=ValueError("dispatch failed"))
    adapter = _adapter(core)
    with pytest.raises(ValueError, match="dispatch failed"):
        await adapter._attach_and_send_inputs(_request(), {}, send_without_output=False)
    assert not core.output.has_consumer()
    assert adapter._interaction_output_handoff.drained.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_id,session_id,round_active,expected_refresh",
    [
        ("web", "__cron__session", False, True),
        ("web", "ordinary-session", False, False),
        ("__cron__", "__cron__session", False, False),
        ("web", "__cron__session", True, False),
    ],
)
async def test_cron_context_refresh_only_on_first_idle_web_followup(
    monkeypatch, channel_id, session_id, round_active, expected_refresh,
):
    from jiuwenswarm.agents.harness.common import session_ops_service
    from jiuwenswarm.server.runtime.session import session_metadata

    warmup = AsyncMock(return_value=True)
    monkeypatch.setattr(session_ops_service, "warmup_session_context", warmup)
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *_args, **_kwargs: {})
    core = LeaseCore()
    core.active_round = object() if round_active else None
    adapter = _adapter(core)
    adapter._active_session_ids = {session_id: 2}
    adapter._session_agent_tasks = {session_id: {asyncio.current_task()}}
    adapter._resolve_interrupt_session_id = lambda sid: sid
    adapter._is_deep_agent_executing_for_session = lambda _sid: False
    request = _request(channel_id=channel_id)
    request.session_id = session_id

    for _ in range(2):
        stream = None
        try:
            stream, _ = await adapter._attach_and_send_inputs(request, {}, send_without_output=False)
        finally:
            if stream is not None:
                await stream.close(abort_active_round=False)

    if expected_refresh:
        warmup.assert_awaited_once_with(
            deep_agent=core,
            session_id=session_id,
            history_before_request_id=request.request_id,
            refresh_existing=True,
        )
    else:
        warmup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, RuntimeError("refresh failed")])
async def test_cron_refresh_failure_blocks_dispatch_and_allows_retry(monkeypatch, failure):
    from jiuwenswarm.agents.harness.common import session_ops_service

    warmup = AsyncMock(side_effect=[failure, True])
    monkeypatch.setattr(session_ops_service, "warmup_session_context", warmup)
    core = LeaseCore()
    core.active_round = None
    adapter = _adapter(core)
    adapter._is_deep_agent_executing_for_session = lambda _sid: False
    request = _request(channel_id="web")
    request.session_id = "__cron__session"

    with pytest.raises(RuntimeError):
        await adapter._attach_and_send_inputs(request, {}, send_without_output=False)
    assert not core.sent
    assert not core.output.has_consumer()
    assert not getattr(adapter, "_cron_web_context_refreshed", False)

    stream = None
    try:
        stream, _ = await adapter._attach_and_send_inputs(request, {}, send_without_output=False)
        assert len(core.sent) == 1
        assert adapter._cron_web_context_refreshed
        assert warmup.await_count == 2
    finally:
        if stream is not None:
            await stream.close(abort_active_round=False)


@pytest.mark.parametrize("pending", [False, True])
def test_runtime_outcome_comes_from_interruption_state_not_text(pending):
    adapter = _adapter(
        SimpleNamespace(
            loop_session=SimpleNamespace(
                get_state=lambda _: SimpleNamespace(
                    interrupted_tools={"card": object()} if pending else {}
                )
            )
        )
    )
    state = adapter._stream_completion_state(had_interaction=True)
    assert state == ("suspended" if pending else "completed")
    chunk = AgentResponseChunk(
        "request",
        "process_cli",
        payload={"event_type": "chat.final", "content": ""},
        runtime_completion=state,
    )
    event = RuntimeEvent.from_agent_message(
        chunk, request_id="request", channel_id="process_cli", session_id="session"
    )
    assert event.runtime_completion == state
    assert "runtime_completion" not in event.to_dict()
    assert event.payload == chunk.payload
    assert event.metadata == {}


@pytest.mark.parametrize("fallback", [False, True])
def test_internal_completion_never_enters_wire(monkeypatch, fallback):
    # 实现已迁 e2a.wire_codec（common/e2a 为转发别名），
    # monkeypatch 需指向真实实现模块才能生效。
    from e2a import wire_codec as protocol_wire_codec
    from e2a import wire_codec

    if fallback:
        monkeypatch.setattr(
            protocol_wire_codec,
            "e2a_response_from_agent_chunk",
            Mock(side_effect=ValueError("encode failed")),
        )
    chunk = AgentResponseChunk(
        "request",
        "tui",
        payload={"event_type": "chat.final", "content": ""},
        runtime_completion="suspended",
    )
    wire = wire_codec.encode_agent_chunk_for_wire(
        chunk, response_id="request", sequence=1
    )
    assert "runtime_completion" not in json.dumps(wire)
    if not fallback:
        decoded = wire_codec.parse_agent_server_wire_chunk(wire)
        assert decoded.payload == chunk.payload
        assert decoded.is_complete == chunk.is_complete
