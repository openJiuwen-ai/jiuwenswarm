# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Connection-level internal token must survive the Front/Worker split (P1 gate).

The oauth_callback gate compares ``X-Jiuwen-Gateway-Internal`` against the
shared secret. In the resident-Worker deployment the dispatch ws is a
``WorkerGatewayBridge`` without ``request_headers``, so the token travels via
the supervisor->Worker IPC envelope (``gateway_internal``) and is re-attached
as a process-local request attribute by trusted Worker code.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.ipc.protocol import KIND_REQUEST, dump_agent_request
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge


def _request(request_id: str = "r-ticket") -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id="gateway",
        session_id=None,
        req_method=ReqMethod.COMMAND_MCP,
        params={"action": "oauth_callback", "query": {"code": "c"}},
    )


class _NoopConn:
    async def send(self, message: dict) -> None:
        _ = message


@pytest.mark.asyncio
async def test_worker_dispatcher_attaches_envelope_token_as_request_attribute() -> None:
    """KIND_REQUEST: the envelope token becomes a process-local request attribute."""
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    seen: list[AgentRequest] = []

    async def _record(request: AgentRequest, generation: int, dispatch_id: str = "") -> None:
        _ = generation, dispatch_id
        seen.append(request)

    dispatcher._run_request = _record

    message = {
        "kind": KIND_REQUEST,
        "generation": bridge.holder.generation,
        "request_id": "r-ticket",
        "dispatch_id": "d-ticket-1",
        "payload": dump_agent_request(_request()),
        "gateway_internal": "secret-ipc",
    }
    assert await dispatcher.handle(message, _NoopConn()) is True
    await asyncio.gather(*dispatcher._tasks)

    assert [getattr(item, "_gateway_internal_ticket", None) for item in seen] == ["secret-ipc"]


@pytest.mark.asyncio
async def test_worker_dispatcher_ignores_forged_payload_ticket_keys(monkeypatch) -> None:
    """Payload-stuffed ticket keys must not survive into the trusted attribute.

    The payload dict is wire-reachable: an external client controls the request
    JSON and can stuff gateway_internal / _gateway_internal_ticket keys into
    it. load_agent_request maps fields explicitly, so those keys must never
    resurface as the trusted process-local attribute (fed from the supervisor
    IPC envelope only), and the management-side gate must keep rejecting the
    request when no envelope token was provided.
    """
    bridge = WorkerGatewayBridge(ConnHolder())
    dispatcher = WorkerDispatcher(bridge)
    seen: list[AgentRequest] = []

    async def _record(request: AgentRequest, generation: int, dispatch_id: str = "") -> None:
        _ = generation, dispatch_id
        seen.append(request)

    dispatcher._run_request = _record

    payload = dump_agent_request(_request())
    # Stuff the exact secret an attacker would need: if the payload key ever
    # leaked into the trusted attribute, the gate below would admit it.
    payload["gateway_internal"] = "secret-1"
    payload["_gateway_internal_ticket"] = "secret-1"
    message = {
        "kind": KIND_REQUEST,
        "generation": bridge.holder.generation,
        "request_id": "r-ticket",
        "dispatch_id": "d-ticket-2",
        "payload": payload,
    }
    assert await dispatcher.handle(message, _NoopConn()) is True
    await asyncio.gather(*dispatcher._tasks)

    # Deserialized request: the forged payload keys did not become the
    # trusted attribute.
    assert [getattr(item, "_gateway_internal_ticket", None) for item in seen] == [""]

    # The gate still rejects: without an envelope ticket the request cannot
    # pass the connection-level check even with matching forged payload keys.
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

    async def _async_twin(query):
        _ = query
        return True

    monkeypatch.setattr(mcp_registry, "complete_oauth_callback_async", _async_twin)
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "secret-1")
    srv = object.__new__(AgentWebSocketServer)
    denied = await srv._command_mcp_oauth_callback(SimpleNamespace(), seen[0])
    assert denied.ok is False and denied.payload["code"] == "PERMISSION"


@pytest.mark.asyncio
async def test_supervisor_envelope_carries_handshake_token(monkeypatch) -> None:
    """The supervisor copies the handshake header into the IPC request envelope."""
    from jiuwenswarm.server.front.event_forwarder import EventForwarder
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())

    async def _revision(request: AgentRequest) -> int:
        _ = request
        return 0

    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", _revision)

    sent: list[dict] = []

    class _Conn:
        async def send(self, message: dict) -> None:
            sent.append(message)

    monkeypatch.setattr(supervisor, "_published_ipc", lambda worker_id: _Conn())

    ws = SimpleNamespace(request_headers={"X-Jiuwen-Gateway-Internal": "secret-1"})
    # Empty request_id skips the completion-future wait, keeping the test off
    # the result-settlement path.
    await supervisor._dispatch_admitted_request(
        ws, _request(request_id=""), asyncio.Lock(), {"request_id": "", "channel_id": "gateway"},
    )

    assert len(sent) == 1
    assert sent[0]["kind"] == KIND_REQUEST
    assert sent[0]["gateway_internal"] == "secret-1"


@pytest.mark.asyncio
async def test_supervisor_envelope_omits_field_without_handshake_token(monkeypatch) -> None:
    """No handshake header on the connection: the envelope carries no token field."""
    from jiuwenswarm.server.front.event_forwarder import EventForwarder
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())

    async def _revision(request: AgentRequest) -> int:
        _ = request
        return 0

    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", _revision)

    sent: list[dict] = []

    class _Conn:
        async def send(self, message: dict) -> None:
            sent.append(message)

    monkeypatch.setattr(supervisor, "_published_ipc", lambda worker_id: _Conn())

    ws = SimpleNamespace(request_headers={})
    await supervisor._dispatch_admitted_request(
        ws, _request(request_id=""), asyncio.Lock(), {"request_id": "", "channel_id": "gateway"},
    )

    assert len(sent) == 1
    assert "gateway_internal" not in sent[0]
