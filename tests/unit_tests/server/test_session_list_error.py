"""Response and failure behavior of the legacy session.list handlers."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers import session as session_handler
from jiuwenswarm.server.management import sessions as sessions_management
from jiuwenswarm.server.management.sessions import SessionsManagement


class _RecordingSink:
    def __init__(self) -> None:
        self.responses: list[Any] = []

    async def send_response(self, response: Any) -> None:
        self.responses.append(response)

    async def send_chunk(self, chunk: Any, *, sequence: int) -> bool:
        return True

    def open_stream_keepalive(self, request: Any) -> None:
        return None


def _make_request(channel_id: str) -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id=channel_id,
        req_method=ReqMethod.SESSION_LIST,
        params={"limit": 20, "offset": 0},
    )


def _make_ctx(channel_id: str) -> tuple[RequestContext, _RecordingSink]:
    sink = _RecordingSink()
    return (
        RequestContext(
            request=_make_request(channel_id),
            sink=sink,
            connection_id="c1",
            services=None,
        ),
        sink,
    )


@pytest.mark.parametrize("channel_id", ["web", "wechat", "gateway"])
async def test_session_list_failure_returns_error_for_non_tui(monkeypatch, channel_id):
    def _boom(**_: object) -> None:
        raise RuntimeError("session store unavailable")

    monkeypatch.setattr(session_handler, "get_all_sessions_metadata", _boom)
    ctx, sink = _make_ctx(channel_id)

    await session_handler.handle_session_list(ctx)

    assert len(sink.responses) == 1
    response = sink.responses[0]
    assert response.ok is False
    assert response.payload["code"] == "INTERNAL_ERROR"
    assert "session store unavailable" in response.payload["error"]


async def test_session_list_failure_keeps_empty_success_for_tui(monkeypatch):
    def _boom(**_: object) -> None:
        raise RuntimeError("session store unavailable")

    monkeypatch.setattr(session_handler, "get_all_sessions_metadata", _boom)
    ctx, sink = _make_ctx("tui")

    await session_handler.handle_session_list(ctx)

    response = sink.responses[0]
    assert response.ok is True
    assert response.payload == {"sessions": [], "total": 0, "limit": 20, "offset": 0}


class _RecordingServices:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    def encode_response(self, response: Any, response_id: str) -> Any:
        return response

    async def send(self, ws: Any, wire: Any) -> None:
        self.sent.append(wire)


class _FakeHost:
    def __init__(self) -> None:
        self.services = _RecordingServices()


@pytest.mark.parametrize("route", ["handler", "management"])
async def test_session_list_legacy_routes_preserve_metadata_and_extension_fields(monkeypatch, route):
    items = [
        {
            "session_id": "one",
            "channel_metadata": {"git_branch": "main"},
            "tags": ["Work"],
            "extension_data": {"tags": ["custom"]},
        },
        {"session_id": "two"},
    ]
    target = session_handler if route == "handler" else sessions_management
    monkeypatch.setattr(target, "get_all_sessions_metadata", lambda **_: (items, len(items)))

    if route == "handler":
        ctx, sink = _make_ctx("tui")
        await session_handler.handle_session_list(ctx)
        response = sink.responses[0]
    else:
        host = _FakeHost()
        await SessionsManagement(host)._handle_session_list(None, _make_request("tui"), asyncio.Lock())
        response = host.services.sent[0]

    assert response.ok
    assert response.payload["sessions"] == [items[0], {"session_id": "two", "tags": [], "extension_data": {}}]
    assert items[1] == {"session_id": "two"}


async def test_management_session_list_failure_returns_error_for_web(monkeypatch):
    def _boom(**_: object) -> None:
        raise RuntimeError("session store unavailable")

    monkeypatch.setattr(sessions_management, "get_all_sessions_metadata", _boom)
    host = _FakeHost()

    await SessionsManagement(host)._handle_session_list(
        None, _make_request("web"), asyncio.Lock()
    )

    assert len(host.services.sent) == 1
    response = host.services.sent[0]
    assert response.ok is False
    assert response.payload["code"] == "INTERNAL_ERROR"


@pytest.mark.parametrize("entry", ["handler", "management"])
@pytest.mark.parametrize(
    ("limit", "offset", "expected"),
    [
        ("²", " ７ ", (20, 7)),
        ("１２", "²", (12, 0)),
        (300.0, -1, (200, 0)),
        (True, 10**10, (20, 10**10)),
    ],
)
async def test_session_list_parses_each_page_parameter_independently(
    monkeypatch, entry, limit, offset, expected
):
    calls = []

    def _list(**params):
        calls.append((params["limit"], params["offset"]))
        return [], 0

    ctx, sink = _make_ctx("web")
    ctx.request.params.update(limit=limit, offset=offset)
    if entry == "handler":
        monkeypatch.setattr(session_handler, "get_all_sessions_metadata", _list)
        await session_handler.handle_session_list(ctx)
        response = sink.responses[0]
    else:
        monkeypatch.setattr(sessions_management, "get_all_sessions_metadata", _list)
        host = _FakeHost()
        await SessionsManagement(host)._handle_session_list(
            None, ctx.request, asyncio.Lock()
        )
        response = host.services.sent[0]

    assert calls == [expected]
    assert response.ok is True
    assert (response.payload["limit"], response.payload["offset"]) == expected
