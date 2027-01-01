# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Correlate request handoffs and explain delivery decisions without payloads."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.front.connection import ConnectionHandler
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.front.router import MethodRouter
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import (
    ConnHolder,
    WorkerGatewayBridge,
    begin_request_dispatch,
    end_request_dispatch,
)


def _request(is_stream: bool = False) -> AgentRequest:
    return AgentRequest(
        request_id="delivery-request", session_id="delivery-session", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params={"query": "private-request-body"}, is_stream=is_stream,
    )


@pytest.mark.asyncio
async def test_request_handoffs_and_ack_are_correlated_without_payloads(monkeypatch, caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    readiness = Readiness()
    readiness.mark_agent_ready()
    forwarder = EventForwarder()
    supervisor = RuntimeSupervisor(readiness, forwarder=forwarder)
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    frames = []

    async def gateway_send(raw):
        frames.append(json.loads(raw))

    async def runtime_dispatch(socket, request, lock):
        await socket.send(json.dumps({
            "request_id": request.request_id, "session_id": request.session_id,
            "body": {"content": "private-response-body"},
        }))

    async def to_supervisor(frame):
        await supervisor._handle(frame)

    async def to_worker(frame):
        await dispatcher.handle(frame, worker_connection)

    worker_connection = SimpleNamespace(send=to_supervisor)
    supervisor_connection = SimpleNamespace(send=to_worker)
    holder.open_session(worker_connection)
    supervisor._conn = supervisor_connection
    supervisor._peer_generation = 1
    monkeypatch.setattr(supervisor, "_published_ipc", lambda _: supervisor_connection)
    monkeypatch.setattr("jiuwenswarm.server.worker.dispatcher.activate_external_cli_runtime_paths", lambda: None)
    dispatcher._runtime = SimpleNamespace(dispatch_parsed_request=runtime_dispatch)
    dispatcher._ready = True
    admission = ExecutionAdmission(readiness, forwarder=forwarder)
    admission.attach_backend(supervisor)
    router = MethodRouter(readiness, admission, forwarder=forwarder)
    await asyncio.wait_for(router.dispatch(SimpleNamespace(send=gateway_send), _request(), asyncio.Lock()), 2)
    await asyncio.gather(*list(dispatcher._tasks))

    # The turn's own delivery is exactly one raw response frame; the committed
    # projection adds versioned state pushes on the same connection (S_01 §4):
    # admission busy (rev 1), settle idle (rev 2; repeated until the client's
    # monotonic revision gate dedupes it). State frames never carry payloads.
    pushes = [frame for frame in frames
              if frame.get("metadata", {}).get("_jiuwenswarm_server_push") is True]
    assert [frame["metadata"]["runtime_state_revision"] for frame in pushes] == [1, 2, 2]
    assert all(frame["body"]["event_type"] == "chat.processing_status" for frame in pushes)
    assert pushes[0]["body"]["delta"]["is_processing"] is True
    assert all(frame["body"]["delta"]["is_processing"] is False for frame in pushes[1:])
    response_frames = [frame for frame in frames
                       if isinstance(frame.get("body"), dict) and "content" in frame["body"]]
    assert response_frames == [{"request_id": "delivery-request", "session_id": "delivery-session",
                                "body": {"content": "private-response-body"}}]
    for event in (
        "[Front] request_routed", "[Front] request_forwarding", "[Supervisor] request_received",
        "[Supervisor] request_sent", "[Worker] request_received", "[Worker] runtime_dispatch_started",
        "[Supervisor] wire_delivered", "[Worker] delivery_ack_received", "[Worker] completion_sent",
        "[Supervisor] completed", "[Front] request_returned",
    ):
        assert event in caplog.text
    sent = next(record.getMessage() for record in caplog.records
                if "[Supervisor] request_sending" in record.getMessage())
    dispatch_id = sent.split("dispatch_id=", 1)[1].split()[0]
    assert any("[Worker] request_received" in record.getMessage()
               and f"dispatch_id={dispatch_id}" in record.getMessage()
               for record in caplog.records)
    assert "private-request-body" not in caplog.text
    assert "private-response-body" not in caplog.text
    assert "private-request-body" not in json.dumps(frames)
    assert sum('private-response-body' in json.dumps(frame) for frame in frames) == 1


@pytest.mark.asyncio
async def test_admission_rejection_logs_code_and_failed_delivery(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    admission = ExecutionAdmission(Readiness(), queue_limit=0, forwarder=EventForwarder())
    await admission.dispatch(None, _request(), None)
    assert "admission_rejected request_id=delivery-request" in caplog.text
    assert "code=RUNTIME_QUEUE_FULL" in caplog.text
    assert "response_not_sent reason=no_gateway" in caplog.text
    assert "private-request-body" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["no_ipc", "delivery_generation_changed"])
async def test_worker_retains_terminal_output_with_explicit_reason(reason, caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    record = bridge.events.register(_request(is_stream=True), "retained-dispatch")
    holder.begin_session(generation=1)
    record.delivery_generation = 1 if reason == "no_ipc" else 2
    token = begin_request_dispatch(record.dispatch_id)
    try:
        await bridge.send(json.dumps({
            "request_id": "delivery-request", "is_stream": True, "is_complete": True,
            "body": {"event_type": "chat.final", "content": "private-response-body"},
        }))
    finally:
        end_request_dispatch(token)
    assert f"wire_retained reason={reason}" in caplog.text
    assert "dispatch_id=retained-dispatch" in caplog.text
    assert "private-response-body" not in caplog.text
    assert bridge.events.replay(_request(is_stream=True), after=0)


@pytest.mark.asyncio
async def test_front_logs_send_failure_without_changing_exception(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    failure = ConnectionError("private-exception-detail")

    async def send(raw):
        raise failure

    with pytest.raises(ConnectionError) as raised:
        await EventForwarder().send({"request_id": "delivery-request"},
                                    ws=SimpleNamespace(send=send), send_lock=asyncio.Lock())
    assert raised.value is failure
    assert "reason=send_failed request_id=delivery-request" in caplog.text
    assert "error_type=ConnectionError" in caplog.text
    assert "close_initiator=unknown" in caplog.text
    assert "private-exception-detail" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("received_first,source", [(True, "Gateway"), (False, "AgentServer")])
async def test_front_reports_close_direction_without_reason_text(caplog, received_first, source):
    failure = ConnectionClosedError(Close(1011, "private-detail"), Close(1011, ""), received_first)

    async def send(raw):
        raise failure

    with pytest.raises(ConnectionClosedError) as raised:
        await EventForwarder().send({}, ws=SimpleNamespace(send=send), send_lock=asyncio.Lock())
    assert raised.value is failure
    assert f"close_initiator={source} peer_close_code=1011" in caplog.text
    assert "private-detail" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("acquired,stage", [(2.0, "front_send_lock"), (1.0, "front_wire_send")])
async def test_front_slow_stage_uses_existing_timings(monkeypatch, caplog, acquired, stage):
    ticks = iter((1.0, acquired, 2.0))
    monkeypatch.setattr("jiuwenswarm.server.front.event_forwarder.time", SimpleNamespace(monotonic=ticks.__next__))

    async def send(raw):
        pass

    assert await EventForwarder().send({}, ws=SimpleNamespace(send=send), send_lock=asyncio.Lock())
    assert f"slow_forward path=AgentServer->Gateway dominant_stage={stage}" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["invalid_payload", "retired_stream"])
async def test_supervisor_wire_filters_explain_decision(reason, caplog):
    caplog.set_level("DEBUG", logger="jiuwenswarm.server.supervisor")
    supervisor = RuntimeSupervisor(Readiness())
    if reason == "retired_stream":
        supervisor._retired_streams["retired-dispatch"] = None
    message = {
        "request_id": "delivery-request", "dispatch_id": "retired-dispatch",
        "payload": None if reason == "invalid_payload" else {"content": "private-response-body"},
    }
    assert supervisor._wire_route(message) is None
    assert f"reason={reason}" in caplog.text
    assert "dispatch_id=retired-dispatch" in caplog.text
    assert "private-response-body" not in caplog.text


@pytest.mark.asyncio
async def test_front_does_not_log_each_stream_delta(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    sent = []

    async def send(raw):
        sent.append(raw)

    forwarder = EventForwarder()
    socket = SimpleNamespace(send=send)
    for index in range(20):
        assert await forwarder.send({
            "request_id": "delivery-request", "is_complete": False,
            "sequence": index, "body": {"content": "private-response-body"},
        }, ws=socket, send_lock=asyncio.Lock())
    assert len(sent) == 20
    assert "response_sent" not in caplog.text
    assert "private-response-body" not in caplog.text


@pytest.mark.asyncio
async def test_replay_logs_filtered_counts_without_changing_frames(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    record = bridge.events.register(_request(is_stream=True), "replay-dispatch")
    frames = []
    for index in range(3):
        frames.append(bridge.events.append({
            "request_id": "delivery-request", "is_stream": True,
            "body": {"event_type": "chat.delta", "content": "private-response-body"},
        }, record.dispatch_id))
    sent = []

    async def send(frame):
        sent.append(frame)

    generation = holder.open_session(SimpleNamespace(send=send))
    await bridge.replay(frames, generation, include=lambda frame: frame["sequence"] != 2)
    assert [frame["sequence"] for frame in sent] == [1, 3]
    assert "replay_finished generation=1" in caplog.text
    assert "sent=2 filtered=1" in caplog.text
    assert "private-response-body" not in caplog.text


@pytest.mark.asyncio
async def test_worker_queue_and_completion_retention_are_logged(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")
    holder = ConnHolder()
    holder.begin_session(generation=1)
    bridge = WorkerGatewayBridge(holder)
    dispatcher = WorkerDispatcher(bridge)
    request = _request(is_stream=True)
    record = bridge.events.register(request, "queued-dispatch")
    await dispatcher._dispatch_request(request, 1, record.dispatch_id)
    assert len(dispatcher._queued) == 1
    assert "request_queued request_id=delivery-request" in caplog.text
    await dispatcher.mark_failed("private-runtime-error")
    assert record.completion["ok"] is False
    assert "completion_retained request_id=delivery-request" in caplog.text
    assert "reason=no_ipc" in caplog.text
    assert "private-runtime-error" not in caplog.text


@pytest.mark.asyncio
async def test_front_records_cancellation_and_preserves_it(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")

    async def dispatch(socket, request, lock):
        raise asyncio.CancelledError()

    router = MethodRouter(Readiness(), SimpleNamespace(dispatch=dispatch))
    with pytest.raises(asyncio.CancelledError):
        await router.dispatch(None, _request(), None)
    assert "request_returned request_id=delivery-request" in caplog.text
    assert "outcome=cancelled" in caplog.text


@pytest.mark.asyncio
async def test_front_observes_request_task_failure_without_payload(caplog):
    caplog.set_level("INFO", logger="jiuwenswarm.server")

    async def fail():
        raise ValueError("private-exception-detail")

    task = asyncio.create_task(fail())
    await asyncio.sleep(0)
    tasks = {task}
    socket = object()
    ConnectionHandler._request_done(tasks, task, socket)
    assert not tasks
    assert f"request_task_failed connection_id={id(socket)} error_type=ValueError" in caplog.text
    assert "private-exception-detail" not in caplog.text
