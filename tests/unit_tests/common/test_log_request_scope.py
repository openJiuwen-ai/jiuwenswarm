# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Lines written outside the task of a request carry the ids of the request they belong to.

Several logs of a request are written by long-lived tasks that receive the request's data
(frames to send, pushes, completions, delivery acknowledgements) instead of running inside
the request's own task. They bind the ids they have at hand for the time they write.
"""

import asyncio
import logging
import sys
import types
from typing import Any

import pytest

import jiuwenswarm.common.utils  # noqa: F401 - installs the log record factory
from jiuwenswarm.common.log_context import correlation_keys, log_request_scope
from jiuwenswarm.server.front import event_forwarder
from jiuwenswarm.server.supervisor import runtime_supervisor
from jiuwenswarm.server.worker import gateway_bridge


class _Capture(logging.Handler):
    """Keep the records written through one logger."""

    def __init__(self, logger: logging.Logger) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []
        self.logger = logger
        self.previous_level = logger.level
        logger.addHandler(self)
        logger.setLevel(logging.INFO)

    def close(self) -> None:
        self.logger.removeHandler(self)
        self.logger.setLevel(self.previous_level)
        super().close()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def correlation(self) -> list[str]:
        """Return the correlation column of the captured lines."""
        return [record.jiuwen_context for record in self.records]


def test_scope_binds_the_ids_of_the_request_at_hand():
    logger = logging.getLogger("jiuwenswarm.test_log_request_scope")
    capture = _Capture(logger)
    try:
        assert correlation_keys() == ""
        with log_request_scope("session-1", "request-1"):
            logger.info("sending a frame of the request")
        logger.info("no request at hand")
    finally:
        capture.close()

    assert capture.correlation() == ["session_id=session-1 request_id=request-1", ""]


def test_scope_binds_only_the_ids_it_is_given():
    with log_request_scope(None, "request-2"):
        assert correlation_keys() == "request_id=request-2"
    with log_request_scope("session-3"):
        assert correlation_keys() == "session_id=session-3"
    assert correlation_keys() == ""


def test_scope_ends_with_the_block_also_when_it_raises():
    with pytest.raises(RuntimeError):
        with log_request_scope("session-4", "request-4"):
            raise RuntimeError("the frame could not be sent")

    assert correlation_keys() == ""


def test_inner_scope_restores_the_ids_of_the_outer_one():
    with log_request_scope("session-5", "request-5"):
        with log_request_scope("session-6", "request-6"):
            assert correlation_keys() == "session_id=session-6 request_id=request-6"
        assert correlation_keys() == "session_id=session-5 request_id=request-5"
    assert correlation_keys() == ""


async def test_frame_sent_by_the_forwarder_names_its_request(monkeypatch):
    sent: list[dict[str, Any]] = []

    async def send_wire_payload(ws: Any, payload: dict[str, Any]) -> bool:
        sent.append(payload)
        return True

    monkeypatch.setattr(event_forwarder, "send_wire_payload", send_wire_payload)
    forwarder = event_forwarder.EventForwarder()
    capture = _Capture(event_forwarder.logger)
    try:
        delivered = await forwarder.send(
            {"request_id": "request-7", "session_id": "session-7", "is_complete": True},
            ws=object(),
            send_lock=asyncio.Lock(),
        )
    finally:
        capture.close()

    assert delivered is True and len(sent) == 1
    assert capture.correlation() == ["session_id=session-7 request_id=request-7"]
    assert correlation_keys() == ""


def test_completion_logs_name_the_finished_request():
    supervisor = types.SimpleNamespace(_pending={}, _streams={})
    finish = runtime_supervisor.RuntimeSupervisor._finish_tracked_request
    supervisor._finish_tracked_request = lambda message: finish(supervisor, message)
    capture = _Capture(runtime_supervisor.logger)
    try:
        runtime_supervisor.RuntimeSupervisor._finish_request(
            supervisor,
            {"dispatch_id": "dispatch-8", "request_id": "request-8", "ok": True},
        )
    finally:
        capture.close()

    assert capture.correlation() == ["request_id=request-8", "request_id=request-8"]


def test_delivery_acknowledgement_names_the_frame_it_confirms():
    bridge = gateway_bridge.WorkerGatewayBridge(gateway_bridge.ConnHolder())
    capture = _Capture(gateway_bridge.logger)
    try:
        bridge._ack_diagnostics.append((
            logging.INFO, "[Worker] delivery_ack_received wire_id=%s", ("wire-9",), ("session-9", "request-9"),
        ))
        bridge._ack_diagnostics.append((
            logging.INFO, "[Worker] delivery_ack_ignored wire_id=%s", ("wire-10",), None,
        ))
        bridge._flush_ack_diagnostics()
    finally:
        capture.close()

    assert capture.correlation() == ["session_id=session-9 request_id=request-9", ""]


async def test_delivery_acknowledgement_binds_the_ids_kept_for_the_frame():
    class _Loop:
        @staticmethod
        def is_closed() -> bool:
            return False

        @staticmethod
        def call_soon_threadsafe(callback: Any) -> None:
            callback()

    bridge = gateway_bridge.WorkerGatewayBridge(gateway_bridge.ConnHolder())
    bridge._diagnostic_loop = _Loop()
    bridge._acks["wire-11"] = (
        asyncio.get_running_loop().create_future(), None, 1, ("session-11", "request-11"),
    )
    capture = _Capture(gateway_bridge.logger)
    try:
        bridge.acknowledge({"wire_id": "wire-11", "generation": 1, "delivered": True})
    finally:
        capture.close()

    assert capture.correlation() == ["session_id=session-11 request_id=request-11"]


async def test_detaching_the_waiters_of_a_generation_still_resolves_them():
    bridge = gateway_bridge.WorkerGatewayBridge(gateway_bridge.ConnHolder())
    future = asyncio.get_running_loop().create_future()
    bridge._acks["wire-12"] = (future, None, 7, ("session-12", "request-12"))
    kept = asyncio.get_running_loop().create_future()
    bridge._acks["wire-13"] = (kept, None, 8, ("session-13", "request-13"))

    bridge.detach(7)
    await asyncio.sleep(0)  # the result reaches the future on the next turn of the loop

    assert not bridge._acks["wire-13"][0].done() and list(bridge._acks) == ["wire-13"]
    assert future.done() and future.result() is False


def test_lines_of_the_gateway_package_name_the_message_it_handles(monkeypatch):
    """The gateway package keeps the ids of the message it handles; the correlation column reads them."""
    gateway_context = types.ModuleType("agent_gateway.common.log_context")
    gateway_context.current_log_ids = lambda: ("session-14", "request-14")
    monkeypatch.setitem(sys.modules, "agent_gateway.common.log_context", gateway_context)

    assert correlation_keys() == "session_id=session-14 request_id=request-14"
    with log_request_scope("session-15", "request-15"):
        assert correlation_keys() == "session_id=session-15 request_id=request-15"
    monkeypatch.setattr(gateway_context, "current_log_ids", lambda: ("", ""))
    assert correlation_keys() == ""
