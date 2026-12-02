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


def test_request_identity_falls_back_to_metadata_top_level():
    """group_id/bot_id fall back to metadata top level when routing is absent (issue #110).

    Without this fallback the org-team quota check is silently skipped because
    ``identity.group_id`` is empty, so a team-create over the org cap surfaces
    as a user-cap rejection (``kind=team_create``) instead of
    ``kind=org_team_create``.
    """
    req = AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_CREATE,
        params={},
        metadata={"user_id": "u-owner", "group_id": "grp", "bot_id": "bot"},
    )
    identity = handlers.request_identity(req)
    assert identity.user_id == "u-owner"
    assert identity.group_id == "grp"
    assert identity.bot_id == "bot"


def test_owner_from_metadata_falls_back_to_top_level():
    """Session-metadata owner reconstruction honors top-level routing fields (issue #110).

    ``member_limits`` and ``team_helpers`` rebuild the owner from session
    metadata via ``owner_from_metadata``; this mirrors the fallback that
    ``request_identity`` uses so the org-team quota check is not silently
    skipped when ``channel_metadata.routing`` is absent.
    """
    identity = handlers.owner_from_metadata(
        {"user_id": "u-owner", "group_id": "grp", "bot_id": "bot"},
        {},
    )
    assert identity.user_id == "u-owner"
    assert identity.group_id == "grp"
    assert identity.bot_id == "bot"


def test_owner_from_metadata_user_id_override_wins_over_channel_metadata():
    """Session metadata top-level user_id wins when channel_metadata lacks it (CR-11166-01).

    The session rebuild paths pass the session metadata top-level ``user_id``
    explicitly; on sessions whose ``channel_metadata`` carries no ``user_id``
    (e.g. TUI-created sessions) the owner is still resolved instead of being
    silently dropped, keeping the dual-level fallback in sync with
    ``interface_deep`` cron owner lookup.
    """
    # channel_metadata has cwd/project_dir but no user_id, mirroring the TUI path.
    channel_metadata = {"cwd": "/tmp", "group_id": "grp", "bot_id": "bot"}
    identity = handlers.owner_from_metadata(
        channel_metadata,
        {},
        user_id="u-session-owner",
    )
    assert identity.user_id == "u-session-owner"
    assert identity.group_id == "grp"
    assert identity.bot_id == "bot"

    # Explicit user_id takes priority over channel_metadata.user_id too.
    identity = handlers.owner_from_metadata(
        {"user_id": "u-channel"},
        {},
        user_id="u-session-owner",
    )
    assert identity.user_id == "u-session-owner"


def test_owner_from_metadata_normalizes_list_typed_routing_fields():
    """List-typed routing fields take their first element (tenant identity contract).

    Without ``normalize_routing_identity`` a list-typed ``group_id`` would stringify
    to ``"['g1']"`` and split the owner scope from the tenant key; this mirrors the
    contract used by ``tenant_identity.extract_triple``.
    """
    identity = handlers.owner_from_metadata(
        {"group_id": ["g1", "g2"], "bot_id": ["b1"]},
        {},
    )
    assert identity.group_id == "g1"
    assert identity.bot_id == "b1"


def test_owner_from_metadata_falls_back_to_metadata_query_bag():
    """Routing fields carried in ``metadata['query']`` are recovered (issue #110).

    The Web HTTP entry puts X-Group/Bot/User into the query bag; when E2A drops
    ``metadata.routing`` the org-team quota check must still resolve the group
    scope from the query bag, matching ``tenant_identity.extract_triple``.
    """
    identity = handlers.owner_from_metadata(
        {"query": {"user_id": "u-owner", "group_id": "grp", "bot_id": "bot"}},
        {},
    )
    assert identity.user_id == "u-owner"
    assert identity.group_id == "grp"
    assert identity.bot_id == "bot"


def test_request_identity_reads_query_bag_when_routing_absent():
    """``request_identity`` recovers the group scope from ``metadata['query']`` (issue #110).

    When ``metadata.routing`` is absent but the Web HTTP entry left the routing
    fields in the query bag, the org-team quota check must not be silently
    skipped because ``group_id`` resolved empty.
    """
    req = AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=None,
        req_method=ReqMethod.TEAM_CREATE,
        params={},
        metadata={"user_id": "u-owner", "query": {"group_id": "grp", "bot_id": "bot"}},
    )
    identity = handlers.request_identity(req)
    assert identity.user_id == "u-owner"
    assert identity.group_id == "grp"
    assert identity.bot_id == "bot"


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
