# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer enterprise team control handlers (team.get / list / stop / members)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.enterprise.team import handlers
from jiuwenswarm.enterprise.team.control_store import (
    MEMBERSHIP_STATUS_ACTIVE,
    TEAM_STATUS_STOPPED,
    OwnerIdentity,
    SqliteTeamControlStore,
    set_team_control_store,
)
from jiuwenswarm.server.transports.ws_sink import WSSink


OWNER = OwnerIdentity(user_id="u-owner", group_id="grp", bot_id="bot")
MEMBER = OwnerIdentity(user_id="u-member", group_id="grp", bot_id="bot")


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


def _request(method: ReqMethod, identity: OwnerIdentity, params: dict, session_id: str | None = None):
    return AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=session_id,
        req_method=method,
        params=dict(params),
        metadata=apply_routing_metadata(
            {},
            {"user_id": identity.user_id, "group_id": identity.group_id, "bot_id": identity.bot_id},
        ),
    )


async def _call(handler, request):
    ws = _FakeWS()
    ctx = RequestContext(request=request, sink=WSSink(ws, asyncio.Lock()), connection_id="c", services=None)
    await handler(ctx)
    assert ws.sent, "handler must reply"
    resp = parse_agent_server_wire_unary(json.loads(ws.sent[-1]))
    return resp.ok, resp.payload or {}


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = SqliteTeamControlStore(tmp_path / "team_control.db")
    set_team_control_store(s)
    # no live runtimes in unit tests
    monkeypatch.setattr(handlers, "_runtime_state", lambda entity: {"runtime_active": False, "runtime_pending": False})
    yield s
    set_team_control_store(None)
    s.close()


@pytest.fixture
def entity(store):
    return store.create_entity(
        team_name="alpha", owner=OWNER, template_id="jiuwen_team",
        team_session_id="sess-1", runtime_team_name="alpha_sess1",
    )


def test_request_identity_reads_routing_triple():
    req = _request(ReqMethod.TEAM_GET, OWNER, {})
    assert handlers.request_identity(req) == OWNER


@pytest.mark.asyncio
async def test_team_get_by_session_for_owner(store, entity):
    ok, payload = await _call(handlers.handle_team_get, _request(ReqMethod.TEAM_GET, OWNER, {}, session_id="sess-1"))
    assert ok
    assert payload["team"]["team_id"] == entity.team_id
    assert payload["team"]["owner_user_id"] == "u-owner"
    assert payload["team"]["memberships"] == []


@pytest.mark.asyncio
async def test_team_get_forbidden_for_non_member(store, entity):
    ok, payload = await _call(handlers.handle_team_get, _request(ReqMethod.TEAM_GET, MEMBER, {"team_id": entity.team_id}))
    assert not ok and payload["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_team_get_not_found(store):
    ok, payload = await _call(handlers.handle_team_get, _request(ReqMethod.TEAM_GET, OWNER, {"team_id": "nope"}))
    assert not ok and payload["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_team_list_includes_owned_and_joined(store, entity):
    other = store.create_entity(team_name="beta", owner=MEMBER, team_session_id="sess-2")
    store.upsert_membership(team_id=other.team_id, identity=OWNER, member_name="human-o",
                            status=MEMBERSHIP_STATUS_ACTIVE)
    store.create_entity(team_name="gamma", owner=OwnerIdentity("u-z", "grp", "bot"))

    ok, payload = await _call(handlers.handle_team_list, _request(ReqMethod.TEAM_LIST, OWNER, {}))
    assert ok
    assert {t["team_name"] for t in payload["teams"]} == {"alpha", "beta"}
    assert payload["count"] == 2


@pytest.mark.asyncio
async def test_team_stop_owner_only(store, entity, monkeypatch):
    calls = []

    async def _stop(*, session_id, reason):
        calls.append(session_id)
        return True

    import jiuwenswarm.agents.harness.team as harness_team

    monkeypatch.setattr(harness_team, "stop_team_session_runtime_across_managers", _stop)

    ok, payload = await _call(handlers.handle_team_stop, _request(ReqMethod.TEAM_STOP, MEMBER, {"team_id": entity.team_id}))
    assert not ok and payload["code"] == "FORBIDDEN"

    ok, payload = await _call(handlers.handle_team_stop, _request(ReqMethod.TEAM_STOP, OWNER, {"team_id": entity.team_id}))
    assert ok
    assert payload["runtime_stopped"] is True
    assert payload["team"]["status"] == TEAM_STATUS_STOPPED
    assert calls == ["sess-1"]


@pytest.mark.asyncio
async def test_members_list_shows_my_membership(store, entity):
    store.upsert_membership(team_id=entity.team_id, identity=MEMBER, member_name="human-m",
                            status=MEMBERSHIP_STATUS_ACTIVE)
    ok, payload = await _call(
        handlers.handle_team_members_list,
        _request(ReqMethod.TEAM_MEMBERS_LIST, MEMBER, {"session_id": "sess-1"}),
    )
    assert ok
    assert payload["my_membership"]["member_name"] == "human-m"
    assert payload["is_owner"] is False
    assert [m["member_name"] for m in payload["memberships"]] == ["human-m"]


@pytest.mark.asyncio
async def test_member_join_requires_identity(store, entity):
    req = AgentRequest(request_id="r", channel_id="web", session_id="sess-1",
                       req_method=ReqMethod.TEAM_MEMBER_JOIN, params={})
    ok, payload = await _call(handlers.handle_team_member_join, req)
    assert not ok and payload["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_member_join_and_leave_via_handlers(store, entity, monkeypatch):
    from jiuwenswarm.enterprise.team import membership as svc

    async def _no_backend(_name):
        return None

    async def _no_roles(_name):
        return {}

    monkeypatch.setattr(svc, "_active_team_backend", _no_backend)
    monkeypatch.setattr(svc, "_db_member_roles", _no_roles)
    monkeypatch.setattr(svc, "_broadcast_membership", lambda *a, **k: None)

    ok, payload = await _call(
        handlers.handle_team_member_join,
        _request(ReqMethod.TEAM_MEMBER_JOIN, MEMBER, {"session_id": "sess-1", "member_name": "human-bob"}),
    )
    assert ok
    assert payload["membership"]["status"] == "pending"
    assert payload["seat_ready"] is False
    assert payload["session_id"] == "sess-1"

    ok, payload = await _call(
        handlers.handle_team_member_leave,
        _request(ReqMethod.TEAM_MEMBER_LEAVE, MEMBER, {"team_id": entity.team_id}),
    )
    assert ok and payload["membership"]["status"] == "left"


@pytest.mark.asyncio
@pytest.mark.parametrize("method_name,handler_name", [
    ("TEAM_GET", "handle_team_get"),
    ("TEAM_LIST", "handle_team_list"),
    ("TEAM_STOP", "handle_team_stop"),
    ("TEAM_MEMBERS_LIST", "handle_team_members_list"),
])
@pytest.mark.parametrize("user_id", ["", "   "])
async def test_team_control_rejects_missing_identity_before_access(
    monkeypatch, method_name, handler_name, user_id,
):
    def unexpected_access(*args, **kwargs):
        pytest.fail("anonymous request must be rejected before accessing team state")

    monkeypatch.setattr(handlers, "resolve_entity", unexpected_access)
    monkeypatch.setattr(handlers, "get_team_control_store", unexpected_access)
    monkeypatch.setattr(handlers, "_wait_for_startup_sweep", unexpected_access)
    request = _request(
        getattr(ReqMethod, method_name), OwnerIdentity(user_id, "grp", "bot"),
        {"team_id": "other-users-team"},
    )
    ok, payload = await _call(getattr(handlers, handler_name), request)
    assert not ok
    assert payload["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_worker_dispatches_team_quota_for_requesting_user(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from jiuwenswarm.enterprise.team import quota
    from jiuwenswarm.server import dispatch
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(dispatch, "HANDLERS", dispatch.HANDLERS.copy())
    dispatch._register_enterprise_team_handlers()
    service = quota.TeamQuotaService(sqlite_path=tmp_path / "team_quota.db")
    lease = service.reserve_team_create(MEMBER, "member-session")
    service.commit_lease(lease, team_id="member-team")
    monkeypatch.setattr(quota, "get_team_quota_service", lambda: service)

    async def run_in_test_store(fn, *args):
        return fn(*args)

    monkeypatch.setattr("jiuwenswarm.infrastructure.db.team_store_actor.run_team_store", run_in_test_store)

    server = object.__new__(AgentWebSocketServer)
    runtime = SimpleNamespace(resolve_manager=AsyncMock(return_value=object()))
    server._execution_runtime = lambda: runtime
    server._handle_unary = AsyncMock()
    ws = _FakeWS()
    request = _request(ReqMethod.TEAM_QUOTA_GET, MEMBER, {})

    await server.dispatch_parsed_request(ws, request, asyncio.Lock())

    server._handle_unary.assert_not_awaited()
    assert len(ws.sent) == 1
    response = parse_agent_server_wire_unary(json.loads(ws.sent[0]))
    assert response.request_id == request.request_id
    assert response.ok
    assert response.payload["teams"]["used"] == 1
    assert response.payload["teams"]["occupying_ids"] == ["member-team"]
