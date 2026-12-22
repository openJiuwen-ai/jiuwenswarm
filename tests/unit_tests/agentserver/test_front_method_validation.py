# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Method validation at the Gateway-facing AgentServer boundary."""

from __future__ import annotations

import asyncio
import json

import pytest
from e2a.wire_codec import (
    parse_agent_server_wire_chunk,
    parse_agent_server_wire_unary,
)

from e2a.gateway_normalize import build_fallback_e2a
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.protocol import parse_raw_message
from jiuwenswarm.server.edition_gate import ENTERPRISE_ONLY_METHODS


@pytest.mark.parametrize("wire_kind", ["e2a", "legacy", "fallback"])
@pytest.mark.parametrize("method", ["future.extension", "", 0, False])
def test_rejects_unknown_method_at_parse_boundary(wire_kind: str, method: object) -> None:
    if wire_kind == "e2a":
        payload = {"request_id": "unknown-1", "channel": "web", "method": method, "is_stream": True}
    else:
        legacy = {"request_id": "unknown-1", "channel_id": "web", "req_method": method}
        payload = build_fallback_e2a(legacy).to_dict() if wire_kind == "fallback" else legacy

    wire = parse_raw_message(json.dumps(payload))
    assert isinstance(wire, dict)
    response = parse_agent_server_wire_unary(wire)
    assert response.request_id == "unknown-1"
    assert response.ok is False
    assert response.payload["code"] == "METHOD_NOT_FOUND"
    if wire_kind == "e2a":
        chunk = parse_agent_server_wire_chunk(wire)
        assert chunk.is_complete is True
        assert chunk.payload["code"] == "METHOD_NOT_FOUND"


@pytest.mark.parametrize("wire_kind", ["e2a", "legacy", "fallback"])
def test_known_method_stays_enum(wire_kind: str) -> None:
    if wire_kind == "e2a":
        payload = {"request_id": "known-1", "channel": "web", "method": "chat.send"}
    else:
        legacy = {"request_id": "known-1", "channel_id": "web", "req_method": "chat.send"}
        payload = build_fallback_e2a(legacy).to_dict() if wire_kind == "fallback" else legacy

    request = parse_raw_message(json.dumps(payload))
    assert isinstance(request, AgentRequest)
    assert request.req_method is ReqMethod.CHAT_SEND


def test_rejects_invalid_req_method_hidden_by_envelope() -> None:
    wire = parse_raw_message(json.dumps({"request_id": "invalid-1", "req_method": False}))
    assert isinstance(wire, dict)
    assert parse_agent_server_wire_unary(wire).payload["code"] == "METHOD_NOT_FOUND"


def test_absent_method_stays_available_for_internal_requests() -> None:
    request = parse_raw_message(json.dumps({"request_id": "internal-1", "channel": "web"}))
    assert isinstance(request, AgentRequest)
    assert request.req_method is None


@pytest.mark.asyncio
async def test_compact_status_request_returns_method_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    send = AsyncMock(return_value=True)
    monkeypatch.setattr("jiuwenswarm.server.agent_ws_server.send_wire_payload", send)
    payload = {"request_id": "compact-status", "channel": "web", "method": "command.compact.status"}
    request = parse_raw_message(json.dumps(payload))
    assert isinstance(request, AgentRequest)

    await AgentWebSocketServer.dispatch_parsed_request(
        object.__new__(AgentWebSocketServer), object(), request, asyncio.Lock()
    )

    send.assert_awaited_once()
    response = parse_agent_server_wire_unary(send.await_args.args[1])
    assert response.request_id == "compact-status"
    assert response.ok is False
    assert response.payload["code"] == "METHOD_NOT_FOUND"


def test_enterprise_only_methods_are_declared_in_the_enum() -> None:
    assert ENTERPRISE_ONLY_METHODS <= {method.value for method in ReqMethod}


@pytest.mark.parametrize("method", sorted(ENTERPRISE_ONLY_METHODS))
def test_personal_edition_rejects_enterprise_team_methods(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    payload = {"request_id": "personal-1", "channel": "web", "method": method}

    wire = parse_raw_message(json.dumps(payload))
    assert isinstance(wire, dict)
    response = parse_agent_server_wire_unary(wire)
    assert response.request_id == "personal-1"
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert method in response.payload["error"]


def test_enterprise_edition_keeps_enterprise_team_methods(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    payload = {"request_id": "enterprise-1", "channel": "web", "method": "team.create"}

    request = parse_raw_message(json.dumps(payload))
    assert isinstance(request, AgentRequest)
    assert request.req_method is ReqMethod.TEAM_CREATE


@pytest.mark.parametrize("method", ["team.list", "team.delete", "team.snapshot"])
def test_personal_edition_keeps_local_team_methods(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    payload = {"request_id": "local-1", "channel": "web", "method": method}

    request = parse_raw_message(json.dumps(payload))
    assert isinstance(request, AgentRequest)
    assert request.req_method is ReqMethod(method)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [ReqMethod.TEAM_CREATE, ReqMethod.TEAM_QUOTA_GET])
async def test_personal_edition_blocks_enterprise_method_before_dispatch(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod,
) -> None:
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.agent_ws_server.send_wire_payload", _send
    )
    request = AgentRequest(
        request_id="personal-dispatch",
        channel_id="web",
        req_method=method,
        params={},
    )

    await AgentWebSocketServer.dispatch_parsed_request(
        object.__new__(AgentWebSocketServer), object(), request, asyncio.Lock()
    )

    assert sent[0]["body"]["details"] == {
        "error": f"method not available in personal edition: {method.value}",
        "code": "FORBIDDEN",
    }
