# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Human-member membership service (join / leave / materialize / sender guard)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.enterprise.team import membership as svc
from jiuwenswarm.enterprise.team.control_store import (
    MEMBERSHIP_STATUS_ACTIVE,
    MEMBERSHIP_STATUS_LEFT,
    MEMBERSHIP_STATUS_PENDING,
    OwnerIdentity,
    SqliteTeamControlStore,
    set_team_control_store,
)

OWNER = OwnerIdentity(user_id="u-owner", group_id="g1", bot_id="b1")
MEMBER = OwnerIdentity(user_id="u-member", group_id="g1", bot_id="b1")
OTHER = OwnerIdentity(user_id="u-other", group_id="g1", bot_id="b1")
STRANGER = OwnerIdentity(user_id="u-x", group_id="g2", bot_id="b1")


class _FakeBackend:
    def __init__(self, *, fail_reason: str | None = None, fail_once: bool = False,
                 has_delete: bool = False):
        self.spawned: list[tuple[str, str | None]] = []
        self.fail_reason = fail_reason
        self.fail_once = fail_once
        self.deleted: list[str] = []
        if has_delete:
            self.delete_member = self._delete_member

    async def spawn_human_agent(self, *, member_name, display_name=None, desc=None, prompt=None):
        self.spawned.append((member_name, display_name))
        if self.fail_once and len(self.spawned) == 1:
            return SimpleNamespace(ok=False, reason="Member dev-1 already exists in team alpha_sess1")
        if self.fail_reason:
            return SimpleNamespace(ok=False, reason=self.fail_reason)
        return SimpleNamespace(ok=True, reason="")

    async def _delete_member(self, member_name):
        self.deleted.append(member_name)
        return True


@pytest.fixture
def store(tmp_path):
    s = SqliteTeamControlStore(tmp_path / "team_control.db")
    set_team_control_store(s)
    yield s
    set_team_control_store(None)
    s.close()


@pytest.fixture
def entity(store):
    return store.create_entity(
        team_name="alpha", owner=OWNER, team_session_id="sess-1",
        runtime_team_name="alpha_sess1",
    )


@pytest.fixture
def runtime(monkeypatch):
    """Patch the live backend + DB roster lookups."""
    state = {"backend": None, "roles": {}, "broadcasts": []}

    async def _backend(_name):
        return state["backend"]

    async def _roles(_name):
        return dict(state["roles"])

    monkeypatch.setattr(svc, "_active_team_backend", _backend)
    monkeypatch.setattr(svc, "_db_member_roles", _roles)
    monkeypatch.setattr(
        svc, "_broadcast_membership",
        lambda ch, sid, m, action: state["broadcasts"].append((sid, m.member_name, action)),
    )
    return state


# ---------------------------------------------------------------- validation


def test_default_member_name_is_valid_and_stable():
    name = svc.default_member_name("user@example.com")
    assert name == svc.default_member_name("user@example.com")
    assert svc.validate_member_name(name) == name


@pytest.mark.parametrize("bad", ["", "Human", "human_1", "1human", "人类"])
def test_validate_member_name_rejects(bad):
    with pytest.raises(svc.TeamMembershipError):
        svc.validate_member_name(bad)


# ---------------------------------------------------------------- join


@pytest.mark.asyncio
async def test_join_active_runtime_spawns_seat(store, entity, runtime):
    backend = _FakeBackend()
    runtime["backend"] = backend
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", display_name="Bob")
    assert result.seat_ready and not result.reused_seat
    assert result.membership.status == MEMBERSHIP_STATUS_ACTIVE
    assert backend.spawned == [(result.membership.member_name, "Bob")]
    assert runtime["broadcasts"] == [("sess-1", result.membership.member_name, "joined")]


@pytest.mark.asyncio
async def test_join_idle_runtime_is_pending_then_materialized(store, entity, runtime):
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    assert not result.seat_ready
    assert result.membership.status == MEMBERSHIP_STATUS_PENDING

    backend = _FakeBackend()
    runtime["backend"] = backend
    activated = await svc.materialize_pending_memberships(
        runtime_team_name="alpha_sess1", session_id="sess-1",
    )
    assert [m.member_name for m in activated] == ["human-bob"]
    assert backend.spawned == [("human-bob", None)]
    assert store.get_membership(entity.team_id, "u-member").status == MEMBERSHIP_STATUS_ACTIVE


@pytest.mark.asyncio
async def test_join_reuses_existing_human_seat_without_spawn(store, entity, runtime):
    backend = _FakeBackend()
    runtime["backend"] = backend
    runtime["roles"] = {"human-bob": "human_agent"}
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    assert result.seat_ready and result.reused_seat
    assert backend.spawned == []


@pytest.mark.asyncio
async def test_join_rejects_seat_owned_by_ai_member(store, entity, runtime):
    runtime["backend"] = _FakeBackend()
    runtime["roles"] = {"backend-dev": "teammate"}
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="backend-dev")
    assert exc.value.code == "CONFLICT"


@pytest.mark.asyncio
async def test_join_rejects_seat_taken_by_other_user(store, entity, runtime):
    runtime["backend"] = _FakeBackend()
    await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=OTHER, session_id="sess-1", member_name="human-bob")
    assert exc.value.code == "CONFLICT"


@pytest.mark.asyncio
async def test_join_is_idempotent_for_same_user(store, entity, runtime):
    runtime["backend"] = _FakeBackend()
    first = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    again = await svc.join_team(identity=MEMBER, session_id="sess-1")
    assert again.membership.membership_id == first.membership.membership_id
    assert again.membership.member_name == "human-bob"
    with pytest.raises(svc.TeamMembershipError):
        await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-other")


@pytest.mark.asyncio
async def test_join_cross_scope_forbidden(store, entity, runtime):
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=STRANGER, session_id="sess-1")
    assert exc.value.code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_join_unknown_team(store, runtime):
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=MEMBER, session_id="missing")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.asyncio
async def test_join_spawn_failure_surfaces(store, entity, runtime):
    runtime["backend"] = _FakeBackend(fail_reason="HITT capability is disabled")
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=MEMBER, session_id="sess-1")
    assert exc.value.code == "SPAWN_FAILED"


# ---------------------------------------------------------------- departed-seat filter


@pytest.mark.asyncio
async def test_db_member_roles_excludes_departed_human_seat(monkeypatch):
    """A shut_down human_agent seat is excluded so its name can be re-joined."""
    async def _fake_get_members(_team_name):
        return [
            {"member_id": "human-bob", "role": "human_agent", "status": "shut_down"},
            {"member_id": "writer", "role": "teammate", "status": "shut_down"},
            {"member_id": "human-alice", "role": "human_agent", "status": "dormant"},
            {"member_id": "human-eva", "role": "human_agent", "status": "ready"},
        ]

    import jiuwenswarm.agents.harness.team.handlers.team_monitor_handler as handler_mod

    monkeypatch.setattr(
        handler_mod.TeamMonitorHandler, "get_member_list_from_db", _fake_get_members,
    )
    roles = await svc._db_member_roles("alpha_sess1")
    assert "human-bob" not in roles
    assert roles.get("writer") == "teammate"
    assert roles.get("human-alice") == "human_agent"
    assert roles.get("human-eva") == "human_agent"


@pytest.mark.asyncio
async def test_spawn_seat_reuses_on_already_exists_without_delete(store, entity, runtime):
    """Without delete_member, a stale shut_down row degrades to (True, True) reuse."""
    backend = _FakeBackend(
        fail_reason="Member human-bob already exists in team alpha_sess1",
    )
    runtime["backend"] = backend
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    assert result.seat_ready and result.reused_seat
    assert backend.spawned == [("human-bob", None)]
    assert not hasattr(backend, "deleted") or not backend.deleted


@pytest.mark.asyncio
async def test_spawn_seat_clears_and_retries_on_already_exists_with_delete(store, entity, runtime):
    """When delete_member is available, a stale shut_down row is cleared and the spawn retries."""
    backend = _FakeBackend(fail_once=True, has_delete=True)
    runtime["backend"] = backend
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    assert result.seat_ready and not result.reused_seat
    assert backend.deleted == ["human-bob"]
    assert len(backend.spawned) == 2


@pytest.mark.asyncio
async def test_join_departed_ai_seat_still_conflicts(store, entity, runtime):
    """A shut_down non-human seat is kept in roles so _spawn_seat raises CONFLICT."""
    backend = _FakeBackend()
    runtime["backend"] = backend
    runtime["roles"] = {"writer": "teammate"}
    with pytest.raises(svc.TeamMembershipError) as exc:
        await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="writer")
    assert exc.value.code == "CONFLICT"
    assert backend.spawned == []


@pytest.mark.asyncio
async def test_join_dormant_human_seat_reuses_without_spawn(store, entity, runtime):
    """A dormant human seat is not departed, so it is reused without spawn."""
    backend = _FakeBackend()
    runtime["backend"] = backend
    runtime["roles"] = {"human-bob": "human_agent"}
    result = await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    assert result.seat_ready and result.reused_seat
    assert backend.spawned == []


# ---------------------------------------------------------------- leave


@pytest.mark.asyncio
async def test_leave_marks_left_and_blocks_repeat(store, entity, runtime):
    runtime["backend"] = _FakeBackend()
    await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")
    left = await svc.leave_team(identity=MEMBER, session_id="sess-1")
    assert left.status == MEMBERSHIP_STATUS_LEFT
    assert runtime["broadcasts"][-1] == ("sess-1", "human-bob", "left")
    with pytest.raises(svc.TeamMembershipError):
        await svc.leave_team(identity=MEMBER, session_id="sess-1")


# ---------------------------------------------------------------- sender guard


@pytest.mark.asyncio
async def test_resolve_sender_member_name_guard(store, entity, runtime):
    runtime["backend"] = _FakeBackend()
    await svc.join_team(identity=MEMBER, session_id="sess-1", member_name="human-bob")

    # legit seat
    assert svc.resolve_sender_member_name(session_id="sess-1", user_id="u-member") == "human-bob"
    # impersonation attempt → own seat
    assert svc.resolve_sender_member_name(
        session_id="sess-1", user_id="u-member", requested_member_name="human-eve",
    ) == "human-bob"
    # owner without membership → GodView
    assert svc.resolve_sender_member_name(
        session_id="sess-1", user_id="u-owner", requested_member_name="human-bob",
    ) == ""
    # left member → dropped
    await svc.leave_team(identity=MEMBER, session_id="sess-1")
    assert svc.resolve_sender_member_name(session_id="sess-1", user_id="u-member") == ""
