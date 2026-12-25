# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker team.list / team.quota.get / team control-plane dispatch and guard boundaries."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
from jiuwenswarm.server.management import teams as teams_owner
from jiuwenswarm.server.management.teams import TeamsManagement
from jiuwenswarm.server.runtime.session import lifecycle

_AFFINITY_SESSION = "shared_user_demo"
_CONTROL_METHODS = [
    ReqMethod.TEAM_CREATE,
    ReqMethod.TEAM_GET,
    ReqMethod.TEAM_STOP,
    ReqMethod.TEAM_MEMBER_JOIN,
    ReqMethod.TEAM_MEMBER_LEAVE,
    ReqMethod.TEAM_MEMBERS_LIST,
]
_PANEL_HANDLERS = [
    (ReqMethod.TEAM_TEMPLATES_LIST, "_handle_team_templates_list"),
    (ReqMethod.TEAM_BINDINGS_LIST, "_handle_team_bindings_list"),
    (ReqMethod.TEAM_BINDING_CREATE, "_handle_team_binding_create"),
    (ReqMethod.TEAM_BINDING_GENERATE, "_handle_team_binding_generate"),
    (ReqMethod.TEAM_SESSION_BIND, "_handle_team_session_bind"),
]


class _FakeServices:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def encode_response(self, response, *, response_id: str, sequence: int = 0) -> dict:
        return {"response": response, "response_id": response_id}

    async def send(self, ws, payload: dict) -> bool:
        self.sent.append(payload)
        return True

    def error_payload(self, request, error: str, code: str | None = None) -> dict:
        return {"error": error, "code": code}

    async def before_chat(self, request) -> None:
        return None


def _make_server(monkeypatch) -> tuple[AgentWebSocketServer, _FakeServices]:
    server = object.__new__(AgentWebSocketServer)
    services = _FakeServices()
    server._host_services = services
    monkeypatch.setattr(server, "_handle_gateway_cron_callback", AsyncMock(return_value=False))
    monkeypatch.setattr(server, "_handle_lifecycle_request", AsyncMock(return_value=False))
    monkeypatch.setattr(server, "_dispatch_gateway_adapter_request", AsyncMock(return_value=False))
    monkeypatch.setattr(server, "_trigger_before_chat_request_hook", AsyncMock())
    return server, services


def _setup_server(
    monkeypatch, guard=None, *, edition: str = "enterprise"
) -> tuple[AgentWebSocketServer, _FakeServices]:
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    server, services = _make_server(monkeypatch)
    monkeypatch.setattr(lifecycle, "guard", guard if guard is not None else Mock())
    return server, services


def _patch_dispatch(monkeypatch, *, hit: bool = True) -> tuple[AsyncMock, object]:
    sentinel = object()
    try_dispatch = AsyncMock(return_value=hit)
    monkeypatch.setattr("jiuwenswarm.server.dispatch.try_dispatch", try_dispatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.context.build_ws_request_context",
        lambda *args, **kwargs: sentinel,
    )
    return try_dispatch, sentinel


def _make_request(
    method: ReqMethod, *, params: dict | None = None,
    session_id: str = _AFFINITY_SESSION,
) -> AgentRequest:
    return AgentRequest(
        request_id="req-team", channel_id="web", session_id=session_id,
        req_method=method, params=params if params is not None else {},
    )


async def _dispatch(server, request: AgentRequest) -> None:
    await server.dispatch_parsed_request(object(), request, asyncio.Lock())


def _patch_deleted_envelope_guard(monkeypatch) -> None:
    def _guard(session_id: str, project_id: str = "") -> None:
        if session_id == _AFFINITY_SESSION:
            raise lifecycle.LifecycleError("NOT_FOUND", "session was permanently deleted")

    monkeypatch.setattr(lifecycle, "guard", _guard)


@pytest.mark.asyncio
async def test_team_quota_get_dispatches_and_skips_session_guard(monkeypatch) -> None:
    guard = Mock(side_effect=AssertionError("quota read must not hit session guard"))
    server, services = _setup_server(monkeypatch, guard)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_QUOTA_GET,
        params={"user_id": "demo-user", "group_id": "demo-group"},
    )
    await _dispatch(server, request)

    guard.assert_not_called()
    try_dispatch.assert_awaited_once_with(sentinel)
    assert services.sent == []


@pytest.mark.parametrize(
    "affinity", [_AFFINITY_SESSION, "webhttp_abcdef123456"]
)
@pytest.mark.asyncio
async def test_team_list_catalog_ignores_affinity_session_in_guard(
    monkeypatch, affinity: str
) -> None:
    guard = Mock()
    server, services = _setup_server(monkeypatch, guard)
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_LIST,
        params={"user_id": "demo-user", "group_id": "demo-group"},
        session_id=affinity,
    )
    await _dispatch(server, request)

    guard.assert_called_once_with("", "")
    try_dispatch.assert_awaited_once_with(sentinel)
    legacy.assert_not_awaited()
    assert services.sent == []


@pytest.mark.asyncio
async def test_team_list_enterprise_empty_envelope_takes_catalog(monkeypatch) -> None:
    guard = Mock()
    server, services = _setup_server(monkeypatch, guard)
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_LIST,
        params={"user_id": "demo-user", "group_id": "demo-group"},
        session_id="",
    )
    await _dispatch(server, request)

    guard.assert_called_once_with("", "")
    try_dispatch.assert_awaited_once_with(sentinel)
    legacy.assert_not_awaited()
    assert services.sent == []


@pytest.mark.asyncio
async def test_team_list_enterprise_envelope_session_keeps_legacy(
    monkeypatch,
) -> None:
    guard = Mock()
    server, _ = _setup_server(monkeypatch, guard)
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, _ = _patch_dispatch(monkeypatch)
    send_lock = asyncio.Lock()

    request = _make_request(
        ReqMethod.TEAM_LIST,
        params={"user_id": "demo-user", "group_id": "demo-group"},
        session_id="web_real",
    )
    ws = object()
    await server.dispatch_parsed_request(ws, request, send_lock)

    guard.assert_called_once_with("web_real", "")
    legacy.assert_awaited_once_with(ws, request, send_lock)
    try_dispatch.assert_not_awaited()


@pytest.mark.parametrize("envelope", ["web_real", ""])
@pytest.mark.asyncio
async def test_team_list_personal_edition_keeps_legacy_handler(
    monkeypatch, envelope: str
) -> None:
    guard = Mock()
    server, _ = _setup_server(monkeypatch, guard, edition="personal")
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, _ = _patch_dispatch(monkeypatch)
    send_lock = asyncio.Lock()

    request = _make_request(
        ReqMethod.TEAM_LIST,
        params={"user_id": "demo-user"},
        session_id=envelope,
    )
    ws = object()
    await server.dispatch_parsed_request(ws, request, send_lock)

    guard.assert_called_once_with(envelope, "")
    legacy.assert_awaited_once_with(ws, request, send_lock)
    try_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_team_list_explicit_session_keeps_legacy_handler(monkeypatch) -> None:
    guard = Mock()
    server, _ = _setup_server(monkeypatch, guard)
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, _ = _patch_dispatch(monkeypatch)
    send_lock = asyncio.Lock()

    request = _make_request(ReqMethod.TEAM_LIST, params={"session_id": "web_abc"})
    ws = object()
    await server.dispatch_parsed_request(ws, request, send_lock)

    guard.assert_called_once_with("web_abc", "")
    legacy.assert_awaited_once_with(ws, request, send_lock)
    try_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_team_list_explicit_deleted_session_still_blocked(monkeypatch) -> None:
    guard = Mock(
        side_effect=lifecycle.LifecycleError(
            "NOT_FOUND", "session was permanently deleted"
        )
    )
    server, services = _setup_server(monkeypatch, guard)
    legacy = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_list", legacy)
    try_dispatch, _ = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_LIST, params={"session_id": _AFFINITY_SESSION}
    )
    await _dispatch(server, request)

    guard.assert_called_once_with(_AFFINITY_SESSION, "")
    legacy.assert_not_awaited()
    try_dispatch.assert_not_awaited()
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "method",
    [
        ReqMethod.TEAM_LIST,
        ReqMethod.TEAM_QUOTA_GET,
        ReqMethod.ORG_EXPERT_TEAMS_ADD,
        ReqMethod.TEAM_STOP,
    ],
)
@pytest.mark.asyncio
async def test_team_dispatch_miss_returns_method_not_found(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod
) -> None:
    server, services = _setup_server(monkeypatch)
    unary = AsyncMock()
    monkeypatch.setattr(server, "_handle_unary", unary)
    try_dispatch, _ = _patch_dispatch(monkeypatch, hit=False)

    request = _make_request(method)
    await _dispatch(server, request)

    try_dispatch.assert_awaited_once()
    unary.assert_not_awaited()
    assert len(services.sent) == 1
    wire = services.sent[0]
    assert wire["code"] == "METHOD_NOT_FOUND"
    assert method.value in wire["error"]


@pytest.mark.parametrize("method", _CONTROL_METHODS)
@pytest.mark.asyncio
async def test_team_control_plane_methods_dispatch_via_table(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod
) -> None:
    # These control-plane methods are registered in dispatch.HANDLERS only,
    # so they must go through try_dispatch instead of the chat tail.
    server, services = _setup_server(monkeypatch)
    unary, stream = AsyncMock(), AsyncMock()
    monkeypatch.setattr(server, "_handle_unary", unary)
    monkeypatch.setattr(server, "_handle_stream", stream)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        method, params={"team_id": "team-1", "user_id": "demo-user"}
    )
    await _dispatch(server, request)

    try_dispatch.assert_awaited_once_with(sentinel)
    unary.assert_not_awaited()
    stream.assert_not_awaited()
    assert services.sent == []


@pytest.mark.parametrize("method", [*_CONTROL_METHODS, ReqMethod.TEAM_DELETE])
@pytest.mark.asyncio
async def test_team_control_plane_ignores_deleted_envelope_session(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod
) -> None:
    # The Gateway attaches the shared GodView session as the envelope
    # affinity session, which may already be permanently deleted.
    server, services = _setup_server(monkeypatch)
    _patch_deleted_envelope_guard(monkeypatch)
    legacy_delete = AsyncMock()
    monkeypatch.setattr(server, "_handle_team_delete", legacy_delete)
    unary = AsyncMock()
    monkeypatch.setattr(server, "_handle_unary", unary)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        method, params={"team_id": "team-1", "user_id": "demo-user"}
    )
    await _dispatch(server, request)

    assert services.sent == []
    unary.assert_not_awaited()
    if method == ReqMethod.TEAM_DELETE:
        legacy_delete.assert_awaited_once()
        try_dispatch.assert_not_awaited()
    else:
        try_dispatch.assert_awaited_once_with(sentinel)
        legacy_delete.assert_not_awaited()


@pytest.mark.parametrize(("method", "handler_name"), _PANEL_HANDLERS)
@pytest.mark.asyncio
async def test_team_panel_catalog_methods_ignore_deleted_envelope_session(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod, handler_name: str
) -> None:
    server, services = _setup_server(monkeypatch)
    _patch_deleted_envelope_guard(monkeypatch)
    handler, unary = AsyncMock(), AsyncMock()
    monkeypatch.setattr(server, handler_name, handler)
    monkeypatch.setattr(server, "_handle_unary", unary)
    try_dispatch, _ = _patch_dispatch(monkeypatch)

    request = _make_request(
        method, params={"team_id": "team-1", "user_id": "demo-user"}
    )
    await _dispatch(server, request)

    assert services.sent == []
    unary.assert_not_awaited()
    handler.assert_awaited_once()
    try_dispatch.assert_not_awaited()


class _FakeTeamHost:
    def __init__(self, services: _FakeServices) -> None:
        self.services = services
        self._team_list_entries = AsyncMock(return_value=[])
        self._expert_request_snapshot = Mock(return_value=[])
        self._organization_request_snapshot = Mock(return_value=[])


@pytest.mark.asyncio
async def test_legacy_team_list_empty_session_skips_metadata(monkeypatch) -> None:
    services = _FakeServices()
    metadata = Mock(
        side_effect=lifecycle.LifecycleError("BAD_REQUEST", "invalid resource ID")
    )
    monkeypatch.setattr(teams_owner, "get_session_metadata", metadata)
    manager = TeamsManagement(_FakeTeamHost(services))
    request = _make_request(ReqMethod.TEAM_LIST, session_id="")
    await manager._handle_team_list(object(), request, asyncio.Lock())

    metadata.assert_not_called()
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is True
    assert response.payload["organization_owner_stopped"] is False


@pytest.mark.asyncio
async def test_legacy_team_list_session_keeps_owner_stopped(monkeypatch) -> None:
    services = _FakeServices()
    monkeypatch.setattr(
        teams_owner, "get_session_metadata",
        lambda session_id: {"organization_owner_stopped": True},
    )
    manager = TeamsManagement(_FakeTeamHost(services))
    request = _make_request(
        ReqMethod.TEAM_LIST, params={"session_id": "web_abc"}, session_id="web_abc"
    )
    await manager._handle_team_list(object(), request, asyncio.Lock())

    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is True
    assert response.payload["organization_owner_stopped"] is True
