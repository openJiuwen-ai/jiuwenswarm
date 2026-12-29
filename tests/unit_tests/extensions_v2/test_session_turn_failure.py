# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""session.turn_failed: contract, publication and the request-layer trigger."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types import session_turn_failure
from jiuwenswarm.extensions_v2.event_types.session_turn_failure import (
    DEFAULT_ERROR,
    SESSION_TURN_FAILED_EVENT,
    SessionTurnFailure,
    SessionTurnFailureOutput,
    build_turn_failure,
    notify_turn_failure,
    register_session_turn_failure_event,
)
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.worker import execution_requests as execution_requests_module
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests


def _failure(**overrides) -> SessionTurnFailure:
    fields = {
        "session_id": "sess-1",
        "request_id": "req-1",
        "error": "Model call failed",
        "code": "MODEL_TIMEOUT",
    }
    fields.update(overrides)
    return SessionTurnFailure(**fields)


def _bus() -> tuple[ExtensionEventBus, list[tuple[SessionTurnFailure, dict]]]:
    """A built event bus whose published failures are recorded by a plugin-like handler."""

    bus = ExtensionEventBus()
    register_session_turn_failure_event(bus)
    observed: list[tuple[SessionTurnFailure, dict]] = []

    async def observe(event, ops, next_handler):
        observed.append((event.event_input, dict(ops.session_context.metadata)))
        return await next_handler(event)

    bus.register_event_handler(SESSION_TURN_FAILED_EVENT, observe, {}, HandlerLevel.USER)
    return bus, observed


async def _wait_published() -> None:
    """Let every notification scheduled so far reach the plugin handlers."""

    await asyncio.gather(*list(session_turn_failure._PENDING))


def _request(**overrides) -> AgentRequest:
    fields = {
        "request_id": "req-1",
        "channel_id": "web",
        "session_id": "sess-1",
        "req_method": ReqMethod.CHAT_SEND,
        "is_stream": True,
        "params": {"request_id": "q-1", "prompt": "hello"},
    }
    fields.update(overrides)
    return AgentRequest(**fields)


def _event(payload: dict, *, ok: bool = True, is_complete: bool = False) -> RuntimeEvent:
    return RuntimeEvent(
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        payload=payload,
        is_complete=is_complete,
        ok=ok,
    )


@pytest.mark.asyncio
async def test_core_handler_accepts_a_turn_failure() -> None:
    bus = ExtensionEventBus()
    register_session_turn_failure_event(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    output = await bus.trigger(Event(SESSION_TURN_FAILED_EVENT, _failure()))

    assert output == SessionTurnFailureOutput(accepted=True, request_id="req-1")


@pytest.mark.asyncio
async def test_core_handler_rejects_other_input_and_registration_is_single() -> None:
    bus = ExtensionEventBus()
    register_session_turn_failure_event(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    with pytest.raises(TypeError):
        await bus.trigger(Event(SESSION_TURN_FAILED_EVENT, {"error": "not the contract"}))
    with pytest.raises(Exception, match="already registered"):
        register_session_turn_failure_event(bus)


def test_build_turn_failure_reads_terminal_errors_only() -> None:
    common = {"session_id": "sess-1", "request_id": "req-1", "channel_id": "web"}

    failed = build_turn_failure(
        event_type="chat.error", ok=True, payload={"error": " boom ", "code": "E1", "reason": "upstream 504"},
        **common,
    )
    assert failed == SessionTurnFailure(
        session_id="sess-1", request_id="req-1", error="boom", code="E1", raw_error="upstream 504",
        channel_id="web", source_event="chat.error",
    )
    # A failed event of another type is reported with the default error text.
    crashed = build_turn_failure(event_type="runtime.error", ok=False, payload=None, **common)
    assert crashed is not None and crashed.error == DEFAULT_ERROR and crashed.source_event == "runtime.error"
    team = build_turn_failure(event_type="team.interact.failed", ok=True, payload={"error": "member failed"}, **common)
    assert team is not None and team.error == "member failed"
    # execution.error reports its text in ``message``; it becomes the error itself.
    execution = build_turn_failure(
        event_type="execution.error", ok=True, payload={"message": " tool crashed ", "code": "execution_error"},
        **common,
    )
    assert execution == SessionTurnFailure(
        session_id="sess-1", request_id="req-1", error="tool crashed", code="execution_error", raw_error="",
        channel_id="web", source_event="execution.error",
    )
    # With an ``error`` text as well, the message stays as the upstream detail.
    both = build_turn_failure(
        event_type="execution.error", ok=True, payload={"error": "failed", "message": "upstream detail", "code": "C"},
        **common,
    )
    assert both is not None and both.error == "failed" and both.raw_error == "upstream detail"
    # Successful events and errors of non-terminal types are not failures.
    assert build_turn_failure(event_type="chat.final", ok=True, payload={"content": "done"}, **common) is None
    assert build_turn_failure(event_type="chat.delta", ok=True, payload={"error": "ignored"}, **common) is None
    long_error = build_turn_failure(event_type="chat.error", ok=True, payload={"error": "x" * 5000}, **common)
    assert long_error is not None and len(long_error.error) == 2000


@pytest.mark.asyncio
async def test_notification_carries_the_failure_and_context_to_plugins(monkeypatch) -> None:
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)

    task = notify_turn_failure(_failure(), metadata={"channel_id": "web", "ws_id": "ws-1"})

    assert task is not None
    await task
    assert [(item.request_id, item.code) for item, _ in observed] == [("req-1", "MODEL_TIMEOUT")]
    assert observed[0][1] == {"channel_id": "web", "ws_id": "ws-1"}


@pytest.mark.asyncio
async def test_notification_is_skipped_without_a_bus_or_a_session(monkeypatch) -> None:
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: None)
    assert notify_turn_failure(_failure()) is None
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: ExtensionEventBus())
    assert notify_turn_failure(_failure(session_id="")) is None


def test_notification_outside_a_running_loop_is_skipped(monkeypatch) -> None:
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: ExtensionEventBus())
    assert notify_turn_failure(_failure()) is None


@pytest.mark.asyncio
async def test_a_failing_plugin_does_not_break_the_notification(monkeypatch) -> None:
    bus = ExtensionEventBus()
    register_session_turn_failure_event(bus)

    async def broken(event, ops, next_handler):
        raise RuntimeError("plugin crashed")

    bus.register_event_handler(SESSION_TURN_FAILED_EVENT, broken, {}, HandlerLevel.USER)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)

    task = notify_turn_failure(_failure())

    assert task is not None
    await task  # The failure is logged by the publisher, not raised to the request.


def test_request_helpers_recognise_heartbeat_and_connection() -> None:
    heartbeat = _request(params={"automation": {"kind": "heartbeat", "job_id": "j", "run_id": "r"}})
    assert ExecutionRequests._is_heartbeat_request(heartbeat) is True
    assert ExecutionRequests._is_heartbeat_request(_request()) is False
    request = _request(metadata={"ws_id": " ws-9 "})
    assert ExecutionRequests._turn_failure_metadata(request) == {"channel_id": "web", "ws_id": "ws-9"}
    assert ExecutionRequests._turn_failure_metadata(_request(params={})) == {"channel_id": "web"}


@pytest.mark.asyncio
async def test_report_turn_failure_publishes_once_the_client_was_told(monkeypatch) -> None:
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(ExecutionRequests, "_annotate_model_error", staticmethod(lambda payload, session_id: None))
    server = ExecutionRequests.__new__(ExecutionRequests)
    error = _event({"event_type": "chat.error", "error": "Model call failed", "code": "MODEL_TIMEOUT"}, is_complete=True)

    # An error that is the first frame never started a turn and is not reported.
    assert server._report_turn_failure(_request(), error, started=False, streaming=True) is False
    # Heartbeat runs are not reported.
    scheduled = server._report_turn_failure(
        _request(params={"automation": {"kind": "heartbeat"}}), error, started=True, streaming=True
    )
    assert scheduled is False
    # A successful event is not a failure.
    assert server._report_turn_failure(_request(), _event({"event_type": "chat.final"}), started=True, streaming=True) is False
    await _wait_published()
    assert observed == []

    assert server._report_turn_failure(
        _request(metadata={"ws_id": "ws-1"}), error, started=True, streaming=True
    ) is True
    await _wait_published()
    assert observed == [
        (
            SessionTurnFailure(
                session_id="sess-1", request_id="req-1", error="Model call failed", code="MODEL_TIMEOUT",
                channel_id="web", source_event="chat.error",
            ),
            {"channel_id": "web", "ws_id": "ws-1"},
        )
    ]


@pytest.mark.asyncio
async def test_report_turn_failure_uses_the_payload_the_client_receives(monkeypatch) -> None:
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)

    def classify(payload: dict, session_id) -> None:
        payload["error"] = "Please sign in to keep using this model"
        payload["code"] = "login_required"

    monkeypatch.setattr(ExecutionRequests, "_annotate_model_error", staticmethod(classify))
    server = ExecutionRequests.__new__(ExecutionRequests)
    sent: list[dict] = []
    lock = asyncio.Lock()

    async def deliver(_sink, wire):
        sent.append(wire)
        return True

    server.services = SimpleNamespace(
        encode_response=lambda message, response_id: {
            "request_id": response_id, "ok": message.ok, "payload": dict(message.payload),
        },
        encode_chunk=lambda message, response_id, sequence: {
            "request_id": response_id, "sequence": sequence, "payload": dict(message.payload),
        },
        send=deliver,
    )

    async def report_like_the_sender(event: RuntimeEvent, *, streaming: bool) -> SessionTurnFailure | None:
        """Send the event the way the request layer does, then report it."""
        await server._send_runtime_event(None, event, lock, streaming=streaming, sequence=1)
        before = len(observed)
        server._report_turn_failure(_request(), event, started=True, streaming=streaming)
        await _wait_published()
        return observed[before][0] if len(observed) > before else None

    # Each path gives the client a different payload; the report follows the path taken.
    cases = [
        ("a streamed chat.error", True, _event({"event_type": "chat.error", "error": "raw model error"}, is_complete=True)),
        ("a failed event on the stream path", True, _event({"event_type": "tool_result", "error": "tool broke"}, ok=False)),
        ("a unary chat.error", False, _event({"event_type": "chat.error", "error": "raw model error"}, is_complete=True)),
        ("a failed event on the unary path", False, _event({"event_type": "tool_result", "error": "tool broke"}, ok=False)),
        ("a runtime error", True, _event({"event_type": "runtime.error", "error": "boom", "code": "E_RUN", "detail": "hidden"}, ok=False)),
        ("a runtime error on the unary path", False, _event({"event_type": "runtime.error", "error": "boom", "code": "E_RUN", "detail": "hidden"}, ok=False)),
    ]
    for index, (name, streaming, event) in enumerate(cases):
        failure = await report_like_the_sender(event, streaming=streaming)
        received = sent[index]["payload"]
        assert failure is not None, name
        assert (failure.error, failure.code) == (received["error"], received.get("code", "")), name
        # Only a failure on the stream path that is not a runtime error is sent as
        # chat.error and classified; a runtime error and every other path are not.
        classified = streaming and event.event_type != "runtime.error"
        assert (failure.code == "login_required") is classified, name
        # A runtime error reaches the client as error, code and mcp_names only.
        if event.event_type == "runtime.error":
            assert failure.raw_error == "" and "detail" not in received, name


def _stream_server(events: list[RuntimeEvent]):
    """The smallest server the stream handler runs on; only the transport is replaced."""

    class _Runtime:
        def stream(self, request, **kwargs):
            async def generate():
                for item in events:
                    yield item

            return generate()

    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._session_message_service = None
    server._session_stream_tasks = {}
    server._execution_runtime = lambda: _Runtime()

    async def sent(*_args, **_kwargs) -> bool:
        return True

    server._send_runtime_event = sent
    return server


async def _run_stream(monkeypatch, events: list[RuntimeEvent], request: AgentRequest) -> list[SessionTurnFailure]:
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(ExecutionRequests, "_annotate_model_error", staticmethod(lambda payload, session_id: None))
    monkeypatch.setattr(execution_requests_module, "enqueue_history_request_completion", lambda *a, **k: None)
    server = _stream_server(events)

    await server._handle_stream_impl(object(), request, asyncio.Lock())
    await asyncio.gather(*list(session_turn_failure._PENDING))
    return [item for item, _ in observed]


_STARTED = _event({"event_type": "chat.processing_status", "is_processing": True})
_FAILED = _event({"event_type": "chat.error", "error": "Model call failed", "code": "MODEL_TIMEOUT"}, is_complete=True)


@pytest.mark.asyncio
async def test_stream_reports_a_failed_turn_once_after_the_error_frame(monkeypatch) -> None:
    failures = await _run_stream(monkeypatch, [_STARTED, _FAILED, _FAILED], _request())

    assert failures == [
        SessionTurnFailure(
            session_id="sess-1", request_id="req-1", error="Model call failed", code="MODEL_TIMEOUT",
            channel_id="web", source_event="chat.error",
        )
    ]


@pytest.mark.asyncio
async def test_stream_reports_a_crash_and_a_team_failure(monkeypatch) -> None:
    crashed = _event({"event_type": "runtime.error", "error": "Runtime execution failed"}, ok=False, is_complete=True)
    assert (await _run_stream(monkeypatch, [_STARTED, crashed], _request()))[0].source_event == "runtime.error"
    team = _event({"event_type": "team.error", "error": "leader failed"}, is_complete=True)
    assert (await _run_stream(monkeypatch, [_STARTED, team], _request()))[0].source_event == "team.error"
    interaction = _event({"event_type": "team.interact.failed", "error": "ask failed"}, is_complete=True)
    assert (await _run_stream(monkeypatch, [_STARTED, interaction], _request()))[0].error == "ask failed"


@pytest.mark.asyncio
async def test_stream_does_not_report_refusals_heartbeats_or_success(monkeypatch) -> None:
    # The error is the first frame: the turn never started.
    assert await _run_stream(monkeypatch, [_FAILED], _request()) == []
    heartbeat = _request(params={"automation": {"kind": "heartbeat", "job_id": "j", "run_id": "r"}})
    assert await _run_stream(monkeypatch, [_STARTED, _FAILED], heartbeat) == []
    done = _event({"event_type": "chat.final", "content": "ok"}, is_complete=True)
    assert await _run_stream(monkeypatch, [_STARTED, done], _request()) == []


@pytest.mark.asyncio
async def test_unary_request_reports_a_crash_after_the_turn_started(monkeypatch) -> None:
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(ExecutionRequests, "_annotate_model_error", staticmethod(lambda payload, session_id: None))

    class _Runtime:
        async def invoke(self, request, **kwargs):
            return [
                _event({"event_type": "runtime.accepted"}),
                _event({"event_type": "runtime.error", "error": "Runtime execution failed"}, ok=False, is_complete=True),
            ]

    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._session_message_service = None
    server._execution_runtime = lambda: _Runtime()

    async def sent(*_args, **_kwargs) -> bool:
        return True

    server._send_runtime_event = sent

    await server._handle_unary_impl(object(), _request(is_stream=False), asyncio.Lock())
    await asyncio.gather(*list(session_turn_failure._PENDING))

    assert [item.error for item, _ in observed] == ["Runtime execution failed"]


@pytest.mark.asyncio
async def test_unary_request_does_not_report_an_error_frame_replaced_by_a_size_fallback(monkeypatch) -> None:
    # An oversized frame is replaced by a short fallback, so the client never
    # sees this error; the stream path already skips reporting in that case.
    bus, observed = _bus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: bus)
    monkeypatch.setattr(ExecutionRequests, "_annotate_model_error", staticmethod(lambda payload, session_id: None))

    class _Runtime:
        async def invoke(self, request, **kwargs):
            return [
                _event({"event_type": "runtime.accepted"}),
                _event({"event_type": "runtime.error", "error": "Runtime execution failed"}, ok=False, is_complete=True),
            ]

    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._session_message_service = None
    server._execution_runtime = lambda: _Runtime()

    async def replaced_by_fallback(*_args, **_kwargs) -> bool:
        return False

    server._send_runtime_event = replaced_by_fallback

    await server._handle_unary_impl(object(), _request(is_stream=False), asyncio.Lock())
    await asyncio.gather(*list(session_turn_failure._PENDING))

    assert observed == []
