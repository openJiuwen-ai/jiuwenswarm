# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer enterprise team control handlers (team.get / list / stop / members)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.enterprise.team import handlers
from jiuwenswarm.enterprise.team.control_store import (
    MEMBERSHIP_STATUS_ACTIVE,
    TEAM_ACTIVE_STATUSES,
    TEAM_STATUS_RUNNING,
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


def test_request_identity_reads_agent_id_from_routing():
    # agent_id is carried in metadata.routing (WEB_ROUTING_ID_FIELDS, issue
    # #7427), never as a top-level metadata key. request_identity must read it
    # via web_routing_identity, the same path as user_id/group_id/bot_id.
    req = AgentRequest(
        request_id="req-aid",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_GET,
        params={},
        metadata=apply_routing_metadata(
            {}, {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "agent-1"},
        ),
    )
    ident = handlers.request_identity(req)
    assert ident.agent_id == "agent-1"
    assert ident.user_id == "u1"
    assert ident.group_id == "g1"
    assert ident.bot_id == "b1"


def test_request_identity_ignores_top_level_agent_id():
    # A top-level metadata.agent_id (outside routing) must NOT be picked up:
    # gateway forwards agent_id only via routing, so a top-level value is
    # untrusted and must not reach OwnerIdentity (issue #7427).
    #
    # Note: user_id/group_id/bot_id retain historical top-level metadata/params
    # fallbacks (pre-existing behavior, not changed by issue #7427); only
    # agent_id is restricted to routing-only (the new field added by #7427).
    req = AgentRequest(
        request_id="req-top",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_GET,
        params={},
        metadata={"agent_id": "evil-1", "user_id": "u1"},
    )
    ident = handlers.request_identity(req)
    # agent_id: routing-only (issue #7427) — top-level value ignored.
    assert ident.agent_id == ""


def test_request_identity_prefers_agent_identity_agent_id():
    # Gateway forwards the user-facing agent_id (agent_name) via
    # X-Agent-Identity-Id → metadata.agent_identity.agent_id, while
    # metadata.routing.agent_id carries the MD5-hashed invoke id
    # (apply_invoke_ids_to_envelope). Quota ``agent_id in ('agent1')``
    # expressions match the user-facing value, so request_identity must
    # prefer metadata.agent_identity.agent_id over routing.agent_id (issue
    # #7427).
    req = AgentRequest(
        request_id="req-aid-identity",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_GET,
        params={},
        metadata=apply_routing_metadata(
            {"agent_identity": {"agent_id": "agent1"}},
            {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "02966e09hash"},
        ),
    )
    ident = handlers.request_identity(req)
    assert ident.agent_id == "agent1"
    assert ident.user_id == "u1"
    assert ident.group_id == "g1"
    assert ident.bot_id == "b1"


def test_request_identity_falls_back_to_routing_agent_id():
    # When metadata.agent_identity is absent (e.g. personal edition or older
    # gateway without X-Agent-Identity-Id), request_identity falls back to
    # metadata.routing.agent_id (issue #7427).
    req = AgentRequest(
        request_id="req-aid-fallback",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_GET,
        params={},
        metadata=apply_routing_metadata(
            {}, {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "routing-aid"},
        ),
    )
    ident = handlers.request_identity(req)
    assert ident.agent_id == "routing-aid"


def test_request_identity_agent_identity_empty_falls_back_to_routing():
    # Empty agent_identity.agent_id falls back to routing.agent_id (issue #7427).
    req = AgentRequest(
        request_id="req-aid-empty",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_GET,
        params={},
        metadata=apply_routing_metadata(
            {"agent_identity": {"agent_id": ""}},
            {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "agent_id": "routing-aid"},
        ),
    )
    ident = handlers.request_identity(req)
    assert ident.agent_id == "routing-aid"
    # user_id: historical fallback to top-level metadata still applies
    # (not in scope for issue #7427; documented here to make the trust-boundary
    # asymmetry explicit rather than implicit).
    assert ident.user_id == "u1"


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
    import jiuwenswarm.agents.harness.team as harness_team
    from jiuwenswarm.enterprise.team import push_fanout, quota, session_live
    from jiuwenswarm.server.runtime import team_recovery

    other = store.create_entity(team_name="beta", owner=OWNER, team_session_id="sess-2",
                                status=TEAM_STATUS_RUNNING)
    manager = harness_team.TeamManager()

    async def stop_runtime_round(session_id, *, reason, strict):
        assert manager.get_startup_lock(session_id).locked()
        return await manager.release_current_round(session_id)

    stop_runtime = AsyncMock(side_effect=stop_runtime_round)
    release_team = Mock()
    withdraw_recovery = Mock()
    monkeypatch.setattr(harness_team, "get_team_manager", lambda _channel: manager)
    monkeypatch.setattr(harness_team, "stop_team_session_runtime_across_managers", stop_runtime)
    monkeypatch.setattr(quota, "get_team_quota_service", lambda: SimpleNamespace(release_team=release_team))
    monkeypatch.setattr(team_recovery, "stop", withdraw_recovery)
    manager.begin_round("sess-1", "chat-1")
    manager.begin_round("sess-2", "chat-2")
    await session_live.ensure_team_session_live(manager, "sess-1", "web")
    await session_live.ensure_team_session_live(manager, "sess-2", "web")
    updates = push_fanout.attach()

    try:
        lookup = {"team_id": entity.team_id}
        ok, payload = await _call(handlers.handle_team_stop, _request(ReqMethod.TEAM_STOP, MEMBER, lookup))
        assert not ok and payload["code"] == "FORBIDDEN"
        bad_lookup = _request(ReqMethod.TEAM_STOP, OWNER, {"team_id": "missing", "session_id": "sess-2"})
        ok, payload = await _call(handlers.handle_team_stop, bad_lookup)
        assert not ok and payload["code"] == "NOT_FOUND"
        wrong_session = _request(ReqMethod.TEAM_STOP, OWNER, {**lookup, "session_id": "sess-2"})
        ok, payload = await _call(handlers.handle_team_stop, wrong_session)
        assert not ok and payload["code"] == "NOT_FOUND"
        stop_runtime.assert_not_awaited()
        withdraw_recovery.assert_not_called()
        assert manager.has_waiters("sess-1")
        assert manager.is_round_owner("sess-1", "chat-1")
        assert updates.empty()

        request = _request(ReqMethod.TEAM_STOP, OWNER, lookup)
        ok, payload = await _call(handlers.handle_team_stop, request)
        assert ok
        assert payload["runtime_stopped"] is True
        assert payload["team"]["status"] == TEAM_STATUS_STOPPED
        stop_runtime.assert_awaited_once_with(session_id="sess-1", reason="team.stop: ", strict=True)
        release_team.assert_called_once_with(entity.team_id)
        withdraw_recovery.assert_called_once_with("sess-1", "cancelled")
        assert store.get_entity(entity.team_id).status == TEAM_STATUS_STOPPED
        assert not manager.has_waiters("sess-1")
        assert not manager.is_round_active("sess-1")
        assert store.get_entity(other.team_id).status == TEAM_STATUS_RUNNING
        assert manager.has_waiters("sess-2")
        assert manager.is_round_owner("sess-2", "chat-2")
        notice = updates.get_nowait()
        assert notice["session_id"] == "sess-1"
        assert notice["request_id"] == request.request_id
        assert notice["metadata"]["delivery_scope"] == "session_live"
        assert notice["body"]["event_type"] == "chat.processing_status"
        assert notice["body"]["delta"]["is_processing"] is False
        assert notice["body"]["delta"]["is_complete"] is True
        assert notice["body"]["delta"]["reason"] == "team_stopped"
        assert notice["body"]["delta"]["turn_request_id"] == "chat-1"
        assert updates.empty()

        ok, payload = await _call(handlers.handle_team_stop, request)
        assert ok
        assert payload["runtime_stopped"] is False
        assert payload["team"]["status"] == TEAM_STATUS_STOPPED
        repeated_notice = updates.get_nowait()
        assert repeated_notice["session_id"] == "sess-1"
        assert repeated_notice["body"]["delta"]["reason"] == "team_stopped"
        assert "turn_request_id" not in repeated_notice["body"]["delta"]
        assert updates.empty()
    finally:
        push_fanout.detach(updates)
        await session_live.stop_team_session_live("sess-1", drop_queued=True)
        await session_live.stop_team_session_live("sess-2", drop_queued=True)
        await manager.release_current_round("sess-2")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", sorted(TEAM_ACTIVE_STATUSES))
async def test_team_stop_requires_runtime_confirmation_for_bound_team(store, entity, monkeypatch, status):
    from jiuwenswarm.agents.harness.team import team_manager as harness
    from jiuwenswarm.enterprise.team import quota, session_live

    store.set_status(entity.team_id, status)
    monkeypatch.setattr(harness, "_team_manager", harness.TeamManager())
    monkeypatch.setattr(harness.Runner, "list_active_teams", AsyncMock(return_value=[]))
    monkeypatch.setattr(harness.Runner, "stop_agent_team", AsyncMock(return_value=False))
    release_team = Mock()
    stop_live = AsyncMock()
    publish_stopped = Mock()
    monkeypatch.setattr(quota, "get_team_quota_service", lambda: SimpleNamespace(release_team=release_team))
    monkeypatch.setattr(session_live, "stop_team_session_live", stop_live)
    monkeypatch.setattr(session_live, "publish_team_session_stopped", publish_stopped)

    request = _request(ReqMethod.TEAM_STOP, OWNER, {"team_id": entity.team_id, "session_id": "sess-1"})
    ok, payload = await _call(handlers.handle_team_stop, request)

    assert not ok and payload["code"] == "INTERNAL_ERROR"
    assert store.get_entity(entity.team_id).status == status
    stop_live.assert_not_awaited()
    publish_stopped.assert_not_called()
    release_team.assert_not_called()


@pytest.mark.asyncio
async def test_team_stop_allows_unbound_team_without_runtime(store, monkeypatch):
    import jiuwenswarm.agents.harness.team as harness_team
    from jiuwenswarm.enterprise.team import quota

    entity = store.create_entity(team_name="unbound", owner=OWNER)
    stop_runtime = AsyncMock()
    release_team = Mock()
    monkeypatch.setattr(harness_team, "stop_team_session_runtime_across_managers", stop_runtime)
    monkeypatch.setattr(quota, "get_team_quota_service", lambda: SimpleNamespace(release_team=release_team))

    request = _request(ReqMethod.TEAM_STOP, OWNER, {"team_id": entity.team_id})
    ok, payload = await _call(handlers.handle_team_stop, request)

    assert ok and payload["runtime_stopped"] is False
    assert store.get_entity(entity.team_id).status == TEAM_STATUS_STOPPED
    stop_runtime.assert_not_awaited()
    release_team.assert_called_once_with(entity.team_id)


@pytest.mark.asyncio
async def test_team_stop_retries_paused_core_runtime_without_local_markers(store, entity, monkeypatch):
    from openjiuwen.agent_teams.runtime.manager import TeamRuntimeManager
    from openjiuwen.agent_teams.runtime.pool import ActiveTeam, RuntimeState

    from jiuwenswarm.agents.harness.team import team_manager as harness
    from jiuwenswarm.enterprise.team import push_fanout, quota, session_live

    store.set_status(entity.team_id, TEAM_STATUS_RUNNING)
    runtime = TeamRuntimeManager()
    manager = harness.TeamManager()

    async def stop_coordination():
        assert manager.is_request_stop_pending("sess-1")
        if stop_coordination.await_count == 1:
            raise RuntimeError("runtime still present")

    stop_coordination = AsyncMock(side_effect=stop_coordination)
    target = ActiveTeam(
        team_name="runtime-name",
        current_session_id="sess-1",
        state=RuntimeState.PAUSED,
        agent=SimpleNamespace(stop_coordination=stop_coordination),
    )
    await runtime.pool.add(target)
    monkeypatch.setattr(harness, "_team_manager", manager)
    monkeypatch.setattr(harness.Runner, "list_active_teams", runtime.list_active_teams)
    monkeypatch.setattr(harness.Runner, "stop_agent_team", runtime.stop_team)
    release_team = Mock()
    stop_live = AsyncMock()
    monkeypatch.setattr(quota, "get_team_quota_service", lambda: SimpleNamespace(release_team=release_team))
    monkeypatch.setattr(session_live, "stop_team_session_live", stop_live)

    request = _request(ReqMethod.TEAM_STOP, OWNER, {"team_id": entity.team_id, "session_id": "sess-1"})
    updates = push_fanout.attach()
    try:
        ok, payload = await _call(handlers.handle_team_stop, request)

        assert not ok and payload["code"] == "INTERNAL_ERROR"
        assert not manager.is_request_stop_pending("sess-1")
        assert store.get_entity(entity.team_id).status == TEAM_STATUS_RUNNING
        assert await runtime.pool.get(target.team_name) is target
        stop_live.assert_not_awaited()
        assert updates.empty()
        release_team.assert_not_called()

        ok, payload = await _call(handlers.handle_team_stop, request)

        assert ok and payload["runtime_stopped"] is True
        assert not manager.is_request_stop_pending("sess-1")
        assert await runtime.pool.get(target.team_name) is None
        assert store.get_entity(entity.team_id).status == TEAM_STATUS_STOPPED
        stop_live.assert_awaited_once_with("sess-1", drop_queued=True)
        notice = updates.get_nowait()
        assert notice["session_id"] == "sess-1"
        assert notice["body"]["delta"]["reason"] == "team_stopped"
        assert "turn_request_id" not in notice["body"]["delta"]
        assert updates.empty()
        release_team.assert_called_once_with(entity.team_id)
    finally:
        push_fanout.detach(updates)


@pytest.mark.asyncio
async def test_stopped_team_rejects_chat_input_after_manager_restart(store, entity, monkeypatch):
    from jiuwenswarm.agents.harness.team import TeamManager
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    store.set_status(entity.team_id, TEAM_STATUS_STOPPED)
    manager = TeamManager()
    assemble = AsyncMock()
    monkeypatch.setattr(manager, "get_swarm_enriched_team_spec", assemble)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda _channel: manager)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)

    async def observe(**kwargs):
        yield SimpleNamespace(payload={"event_type": "chat.done"}, is_complete=True)

    monkeypatch.setattr(team_helpers, "_consume_attach_only_stream", observe)
    params = {"mode": "team", "query": "continue", "ui_language": "zh"}
    request = _request(ReqMethod.CHAT_SEND, OWNER, params, session_id="sess-1")
    chunks = [chunk async for chunk in team_helpers.process_team_message_stream(request, {"query": params["query"]}, object())]
    assert len(chunks) == 1 and chunks[0].is_complete
    assert chunks[0].payload == {
        "event_type": "chat.error", "code": "TEAM_STOPPED", "error": "This team has been stopped.",
    }

    request.params[TEAM_ATTACH_ONLY_PARAM] = True
    chunks = [chunk async for chunk in team_helpers.process_team_message_stream(request, {"query": ""}, object())]
    assert chunks[0].payload == {"event_type": "chat.done"}
    assemble.assert_not_awaited()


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
