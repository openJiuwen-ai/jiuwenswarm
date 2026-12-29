# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker team.list / team.quota.get / team control-plane dispatch and guard boundaries."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
from jiuwenswarm.server.management import teams as teams_owner
from jiuwenswarm.server.management.teams import TeamsManagement
from jiuwenswarm.server.runtime.session import lifecycle

_AFFINITY_SESSION = "shared_user_demo"
_REAL_SESSION = "web_real"
_CONTROL_METHODS = [
    ReqMethod.TEAM_CREATE,
    ReqMethod.TEAM_GET,
    ReqMethod.TEAM_STOP,
    ReqMethod.TEAM_MEMBER_JOIN,
    ReqMethod.TEAM_MEMBER_LEAVE,
    ReqMethod.TEAM_MEMBERS_LIST,
]
# All control-plane methods ignore a dead gateway affinity envelope: six
# dispatch-table methods via try_dispatch, the rest via local worker handlers.
_CONTROL_PLANE_ROUTES = [
    *((method, "") for method in _CONTROL_METHODS),
    (ReqMethod.TEAM_DELETE, "_handle_team_delete"),
    (ReqMethod.TEAM_SESSION_BIND, "_handle_team_session_bind"),
    (ReqMethod.TEAM_SNAPSHOT, "_handle_team_snapshot"),
    (ReqMethod.TEAM_MEMBERS_GET, "_handle_team_members_get"),
    (ReqMethod.TEAM_TEMPLATES_LIST, "_handle_team_templates_list"),
    (ReqMethod.TEAM_BINDINGS_LIST, "_handle_team_bindings_list"),
    (ReqMethod.TEAM_BINDING_CREATE, "_handle_team_binding_create"),
    (ReqMethod.TEAM_BINDING_GENERATE, "_handle_team_binding_generate"),
]
# Methods whose handlers fall back to request.session_id: the guard must
# validate a real (non-affinity) envelope session.
_ENVELOPE_GUARD_METHODS = [
    *_CONTROL_METHODS,
    ReqMethod.TEAM_SESSION_BIND,
    ReqMethod.TEAM_SNAPSHOT,
    ReqMethod.TEAM_MEMBERS_GET,
]
# Params-only representatives: delete is the recovery path that must stay
# reachable with a dead envelope; templates.list stands in for the catalog
# four (one shared guard branch, no per-method logic).
_PARAMS_ONLY_HANDLERS = [
    (ReqMethod.TEAM_DELETE, "_handle_team_delete"),
    (ReqMethod.TEAM_TEMPLATES_LIST, "_handle_team_templates_list"),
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


def _patch_deleted_real_envelope_guard(monkeypatch) -> None:
    def _guard(session_id: str, project_id: str = "") -> None:
        if session_id == _REAL_SESSION:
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
    # These methods live in dispatch.HANDLERS only, never in the chat tail.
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


@pytest.mark.parametrize(("method", "local_handler"), _CONTROL_PLANE_ROUTES)
@pytest.mark.asyncio
async def test_team_control_plane_ignores_deleted_envelope_session(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod, local_handler: str
) -> None:
    # The gateway affinity envelope may be a permanently deleted session;
    # every control-plane method must still reach its real handler.
    server, services = _setup_server(monkeypatch)
    _patch_deleted_envelope_guard(monkeypatch)
    handler = AsyncMock()
    if local_handler:
        monkeypatch.setattr(server, local_handler, handler)
    unary = AsyncMock()
    monkeypatch.setattr(server, "_handle_unary", unary)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        method, params={"team_id": "team-1", "user_id": "demo-user"}
    )
    await _dispatch(server, request)

    assert services.sent == []
    unary.assert_not_awaited()
    if local_handler:
        handler.assert_awaited_once()
        try_dispatch.assert_not_awaited()
    else:
        try_dispatch.assert_awaited_once_with(sentinel)


@pytest.mark.parametrize(
    ("params", "envelope", "expected"),
    [
        ({}, "", ""),
        ({}, "webhttp_abcdef123456", ""),
        ({}, _REAL_SESSION, _REAL_SESSION),
        ({"session_id": " web_explicit "}, _REAL_SESSION, "web_explicit"),
        ({"session_id": _AFFINITY_SESSION}, _REAL_SESSION, _AFFINITY_SESSION),
    ],
)
def test_team_control_plane_guard_session_selection(
    params: dict, envelope: str, expected: str
) -> None:
    request = _make_request(
        ReqMethod.TEAM_GET, params=params, session_id=envelope
    )

    assert (
        AgentWebSocketServer._team_control_plane_guard_session_id(request)
        == expected
    )


@pytest.mark.parametrize("method", _ENVELOPE_GUARD_METHODS)
@pytest.mark.asyncio
async def test_team_control_plane_blocks_deleted_real_envelope_session(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod
) -> None:
    # Envelope-fallback handlers resolve the target via params.session_id
    # or request.session_id: a real deleted envelope session must be blocked.
    guard = Mock(
        side_effect=lifecycle.LifecycleError(
            "NOT_FOUND", "session was permanently deleted"
        )
    )
    server, services = _setup_server(monkeypatch, guard)
    try_dispatch, _ = _patch_dispatch(monkeypatch)

    request = _make_request(
        method,
        params={"team_id": "team-1", "user_id": "demo-user"},
        session_id=_REAL_SESSION,
    )
    await _dispatch(server, request)

    guard.assert_called_once_with(_REAL_SESSION, "")
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["code"] == "NOT_FOUND"
    try_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_team_control_plane_real_envelope_session_passes_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = Mock()
    server, services = _setup_server(monkeypatch, guard)
    try_dispatch, sentinel = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_GET,
        params={"team_id": "team-1", "user_id": "demo-user"},
        session_id=_REAL_SESSION,
    )
    await _dispatch(server, request)

    guard.assert_called_once_with(_REAL_SESSION, "")
    assert services.sent == []
    try_dispatch.assert_awaited_once_with(sentinel)


@pytest.mark.asyncio
async def test_team_control_plane_explicit_deleted_session_takes_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = Mock(
        side_effect=lifecycle.LifecycleError(
            "NOT_FOUND", "session was permanently deleted"
        )
    )
    server, services = _setup_server(monkeypatch, guard)
    try_dispatch, _ = _patch_dispatch(monkeypatch)

    request = _make_request(
        ReqMethod.TEAM_GET,
        params={"session_id": "web_explicit", "team_id": "team-1"},
        session_id=_REAL_SESSION,
    )
    await _dispatch(server, request)

    guard.assert_called_once_with("web_explicit", "")
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["code"] == "NOT_FOUND"
    try_dispatch.assert_not_awaited()


@pytest.mark.parametrize(("method", "handler_name"), _PARAMS_ONLY_HANDLERS)
@pytest.mark.asyncio
async def test_team_params_only_methods_ignore_deleted_real_envelope_session(
    monkeypatch: pytest.MonkeyPatch, method: ReqMethod, handler_name: str
) -> None:
    # Params-only handlers never read the envelope session: a dead envelope
    # must not block team.delete, the recovery path for leftover rows.
    server, services = _setup_server(monkeypatch)
    _patch_deleted_real_envelope_guard(monkeypatch)
    handler, unary = AsyncMock(), AsyncMock()
    monkeypatch.setattr(server, handler_name, handler)
    monkeypatch.setattr(server, "_handle_unary", unary)
    try_dispatch, _ = _patch_dispatch(monkeypatch)

    request = _make_request(
        method,
        params={"team_id": "team-1", "user_id": "demo-user"},
        session_id=_REAL_SESSION,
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


class _FakeDeleteRuntime:
    def __init__(self, result) -> None:
        self._result = result
        self.calls: list[tuple[str, str]] = []

    async def delete_team(self, *, team_name: str, channel_id: str = ""):
        self.calls.append((team_name, channel_id))
        return self._result


class _FakeControlStore:
    def __init__(self, entity) -> None:
        self._entity = entity

    def get_entity_by_name(self, team_name: str):
        return self._entity


class _FakeControlEntity:
    team_id = "tid-control-1"
    status = "creating"
    owner = SimpleNamespace(user_id="demo-user")


def _patch_team_delete_db(
    monkeypatch: pytest.MonkeyPatch, entity
) -> list[tuple[object, tuple, dict]]:
    calls: list[tuple[object, tuple, dict]] = []

    async def _fake_run_team_store(fn, /, *args, **kwargs):
        calls.append((fn, args, kwargs))
        return fn(*args, **kwargs)

    monkeypatch.setattr(
        "jiuwenswarm.infrastructure.db.team_store_actor.run_team_store",
        _fake_run_team_store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.control_store.get_team_control_store",
        lambda: _FakeControlStore(entity),
    )
    purge_mock = Mock(return_value=None)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.session_cleanup."
        "purge_team_for_deleted_session",
        purge_mock,
    )
    return calls


@pytest.mark.asyncio
async def test_team_delete_falls_back_to_control_plane_when_runtime_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A team with no runtime resources (creation in flight or already swept)
    # still has its control-plane row: the row is the existence authority,
    # so a runtime NOT_FOUND gets overridden by purging it.
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult

    calls = _patch_team_delete_db(monkeypatch, _FakeControlEntity())
    services = _FakeServices()
    host = _FakeTeamHost(services)
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=False,
            team_name="team_creating",
            error_code="NOT_FOUND",
            error_message="team not found",
        )
    )
    host._execution_runtime = lambda: runtime
    manager = TeamsManagement(host)
    request = AgentRequest(
        request_id="req-del-fallback",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params={
            "mode": "team",
            "team_name": "team_creating",
            "user_id": "demo-user",
        },
    )
    await manager._handle_team_delete(object(), request, asyncio.Lock())

    assert runtime.calls == [("team_creating", "web")]
    assert calls[0][0].__name__ == "get_entity_by_name"
    assert calls[0][1] == ("team_creating",)
    assert len(calls) == 2
    assert calls[1][1] == ()
    assert calls[1][2] == {
        "session_id": "",
        "team_name": "team_creating",
        "owner_user_id": "demo-user",
        "require_owner": True,
        "session_only": False,
    }
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is True
    assert response.payload["deleted"] is True
    assert response.payload["team_name"] == "team_creating"


@pytest.mark.parametrize("user_id", ["", "other-user"])
@pytest.mark.asyncio
async def test_team_delete_control_plane_fallback_requires_owner_match(
    monkeypatch: pytest.MonkeyPatch, user_id: str
) -> None:
    # A live row owned by someone else, or a caller without identity, keeps
    # the NOT_FOUND result: the fallback only sweeps the caller's own row.
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult

    calls = _patch_team_delete_db(monkeypatch, _FakeControlEntity())
    services = _FakeServices()
    host = _FakeTeamHost(services)
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=False,
            team_name="team_foreign",
            error_code="NOT_FOUND",
            error_message="team not found",
        )
    )
    host._execution_runtime = lambda: runtime
    manager = TeamsManagement(host)
    params: dict = {"mode": "team", "team_name": "team_foreign"}
    if user_id:
        params["user_id"] = user_id
    request = AgentRequest(
        request_id="req-del-foreign",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params=params,
    )
    await manager._handle_team_delete(object(), request, asyncio.Lock())

    assert [c[0].__name__ for c in calls] == ["get_entity_by_name"]
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["code"] == "NOT_FOUND"


@pytest.mark.parametrize("row_state", ["missing", "already-deleted"])
@pytest.mark.asyncio
async def test_team_delete_keeps_not_found_without_live_control_row(
    monkeypatch: pytest.MonkeyPatch, row_state: str
) -> None:
    # Only a live row overrides NOT_FOUND: no row or an already-deleted row
    # keeps the result (the background sweep owns such rows).
    from jiuwenswarm.enterprise.team.control_store import TEAM_STATUS_DELETED
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult

    if row_state == "already-deleted":
        entity = _FakeControlEntity()
        entity.status = TEAM_STATUS_DELETED
    else:
        entity = None
    calls = _patch_team_delete_db(monkeypatch, entity)
    services = _FakeServices()
    host = _FakeTeamHost(services)
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=False,
            team_name="team_ghost",
            error_code="NOT_FOUND",
            error_message="team not found",
        )
    )
    host._execution_runtime = lambda: runtime
    manager = TeamsManagement(host)
    request = AgentRequest(
        request_id="req-del-ghost",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params={"mode": "team", "team_name": "team_ghost"},
    )
    await manager._handle_team_delete(object(), request, asyncio.Lock())

    assert [c[0].__name__ for c in calls] == ["get_entity_by_name"]
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_team_delete_purges_control_plane_after_runtime_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A successful runtime delete purges the control-plane row immediately.
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult

    calls = _patch_team_delete_db(monkeypatch, _FakeControlEntity())
    services = _FakeServices()
    host = _FakeTeamHost(services)
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=True,
            team_name="team_live",
            session_ids=("web_live_1", "web_live_2"),
            deleted=True,
        )
    )
    host._execution_runtime = lambda: runtime
    manager = TeamsManagement(host)
    request = AgentRequest(
        request_id="req-del-live",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params={"mode": "team", "team_name": "team_live", "user_id": "demo-user"},
    )
    await manager._handle_team_delete(object(), request, asyncio.Lock())

    assert len(calls) == 2
    assert calls[0][1] == ()
    assert calls[0][2]["session_id"] == "web_live_1"
    assert calls[0][2]["owner_user_id"] == "demo-user"
    assert calls[0][2]["require_owner"] is True
    assert calls[0][2]["session_only"] is False
    assert calls[1][2]["session_id"] == "web_live_2"
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is True
    assert response.payload["deleted"] is True


@pytest.mark.asyncio
async def test_team_delete_partial_failure_purges_only_removed_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A partial delete keeps the team entity: only removed sessions' rows
    # are purged, with session_only=True so survivors keep their leases.
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult

    calls = _patch_team_delete_db(monkeypatch, _FakeControlEntity())
    services = _FakeServices()
    host = _FakeTeamHost(services)
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=False,
            team_name="team_partial",
            session_ids=("web_removed_1",),
            failed_session_ids=("web_stuck_2",),
            deleted=False,
        )
    )
    host._execution_runtime = lambda: runtime
    manager = TeamsManagement(host)
    request = AgentRequest(
        request_id="req-del-partial",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params={
            "mode": "team",
            "team_name": "team_partial",
            "user_id": "demo-user",
        },
    )
    await manager._handle_team_delete(object(), request, asyncio.Lock())

    assert len(calls) == 1
    assert calls[0][1] == ()
    assert calls[0][2] == {
        "session_id": "web_removed_1",
        "team_name": "",
        "owner_user_id": "demo-user",
        "require_owner": True,
        "session_only": True,
    }
    assert len(services.sent) == 1
    response = services.sent[0]["response"]
    assert response.ok is False
    assert response.payload["deleted"] is False
    assert response.payload["session_ids"] == ["web_removed_1"]
    assert response.payload["failed_session_ids"] == ["web_stuck_2"]


@pytest.mark.asyncio
async def test_team_delete_http_dispatch_path_uses_control_plane_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gateway also reaches handle_team_delete via the HTTP dispatch
    # table, not the WS loop: the fallback and immediate purge must apply
    # there too, or leftover rows could never be deleted from that route.
    from jiuwenswarm.runtime.session_delete import TeamDeleteResult
    from jiuwenswarm.server.dispatch import try_dispatch

    calls = _patch_team_delete_db(monkeypatch, _FakeControlEntity())
    runtime = _FakeDeleteRuntime(
        TeamDeleteResult(
            ok=False,
            team_name="team_http_creating",
            error_code="NOT_FOUND",
            error_message="team not found",
        )
    )

    @asynccontextmanager
    async def _bind_tenant(ctx):
        yield ctx

    monkeypatch.setattr(
        "jiuwenswarm.server.context.bind_request_tenant", _bind_tenant
    )

    sent: list = []

    async def _send_response(resp) -> None:
        sent.append(resp)

    ctx = SimpleNamespace(
        request=_make_request(
            ReqMethod.TEAM_DELETE,
            params={
                "mode": "team",
                "team_name": "team_http_creating",
                "user_id": "demo-user",
            },
        ),
        services=SimpleNamespace(execution_runtime=lambda: runtime),
        sink=SimpleNamespace(send_response=_send_response),
        connection_id="http-1",
    )
    assert await try_dispatch(ctx) is True

    assert runtime.calls == [("team_http_creating", "web")]
    assert len(calls) == 2
    assert calls[0][1] == ("team_http_creating",)
    assert calls[1][1] == ()
    assert calls[1][2] == {
        "session_id": "",
        "team_name": "team_http_creating",
        "owner_user_id": "demo-user",
        "require_owner": True,
        "session_only": False,
    }
    assert len(sent) == 1
    response = sent[0]
    assert response.ok is True
    assert response.payload["deleted"] is True
    assert response.payload["team_name"] == "team_http_creating"
