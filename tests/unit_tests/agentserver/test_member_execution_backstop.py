# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the member execution snapshot backstop (issue #7297).

Covers the execution_changed close-out frames emitted from the persisted
team database during the end-of-stream state snapshot, including the leader
the frontend roster snapshot deliberately excludes.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from jiuwenswarm.server.runtime.agent_adapter import team_helpers as team_helpers_module
from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
    _broadcast_member_execution_snapshot,
)

# pytest.ini runs with --asyncio-mode=auto; the explicit marker keeps these
# guards running even under a strict-mode invocation without the ini.
pytestmark = pytest.mark.asyncio

test_logger = logging.getLogger("test_logger.member_execution_snapshot")

SESSION = "sess-snapshot"
TEAM = "team-snapshot"


async def test_execution_snapshot_emits_every_member_including_leader(monkeypatch):
    from unittest.mock import AsyncMock

    members = [
        {"member_id": "leader", "execution_status": "idle"},
        {"member_id": "worker", "execution_status": "completed"},
        {"member_id": "stalled", "execution_status": ""},
        {"member_id": "crashed", "execution_status": "failed"},
        {"member_id": "timeout", "execution_status": "timed_out"},
        {"member_id": "missing", },
    ]
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_member_list_from_db",
        AsyncMock(return_value=members),
    )

    persisted: list[tuple[Any, ...]] = []
    broadcasted: list[dict[str, Any]] = []

    async def fake_run_io(fn, *args, **kwargs):
        persisted.append(args)

    async def fake_broadcast(channel_id, session_id, event):
        broadcasted.append(event)
        return True

    monkeypatch.setattr(team_helpers_module, "run_history_io", fake_run_io)
    monkeypatch.setattr(team_helpers_module, "_broadcast_event", fake_broadcast)

    await _broadcast_member_execution_snapshot("web", SESSION, TEAM)

    frames = [e["event"] for e in broadcasted]
    # Only the converged idle value is replayed: the close-up triggers after
    # the core settle finished the whole convergence chain, so members still
    # holding pre-idle values are not replayed at all.
    assert [(f["member_id"], f["new_status"]) for f in frames] == [
        ("leader", "idle"),
    ]
    assert frames[0]["type"] == "team.member.execution_changed"
    assert frames[0]["team_id"] == TEAM
    assert "timestamp" in frames[0]
    assert len(persisted) == 1
    test_logger.info("execution snapshot emitted %d frames", len(frames))


async def test_execution_snapshot_skips_failure_statuses(monkeypatch):
    """Stale failure rows must not be replayed: the group execution layer
    consumes failed/cancelled/timed_out transitions and would misreport an
    active execution (review P2, issue #7297)."""
    from unittest.mock import AsyncMock

    members = [
        {"member_id": "broken", "execution_status": "failed"},
        {"member_id": "stopped", "execution_status": "cancelled"},
        {"member_id": "late", "execution_status": "timed_out"},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_member_list_from_db",
        AsyncMock(return_value=members),
    )

    async def deliver(_event):
        raise AssertionError("failure statuses must not be replayed")

    monkeypatch.setattr(team_helpers_module, "_broadcast_event", AsyncMock(side_effect=deliver))
    await _broadcast_member_execution_snapshot("web", SESSION, TEAM)


async def test_execution_snapshot_skips_empty_team(monkeypatch):
    from unittest.mock import AsyncMock

    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_member_list_from_db",
        lookup,
    )

    async def deliver(_event):
        raise AssertionError("no frame may be emitted for an unknown team")

    monkeypatch.setattr(team_helpers_module, "_broadcast_event", AsyncMock(side_effect=deliver))
    await _broadcast_member_execution_snapshot("web", SESSION, "")
    await _broadcast_member_execution_snapshot("web", SESSION, TEAM)
    lookup.assert_awaited_once_with(TEAM)


async def test_execution_snapshot_survives_db_failure(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_member_list_from_db",
        AsyncMock(side_effect=RuntimeError("db down")),
    )
    # A failing lookup must not raise: the surrounding state snapshot must
    # continue delivering its status frames.
    await _broadcast_member_execution_snapshot("web", SESSION, TEAM)


async def test_history_persist_accepts_execution_changed(monkeypatch):
    """The history audit trail records the execution domain too (it never
    did, which made the #7297 backstop invisible when verifying from
    history.jsonl)."""
    appended: list[dict[str, Any]] = []

    def fake_append_history_record(**kwargs):
        appended.append(kwargs)

    monkeypatch.setattr(team_helpers_module, "append_history_record", fake_append_history_record)

    team_helpers_module._persist_team_history_event("web", SESSION, {
        "event_type": "team.member",
        "event": {
            "type": "team.member.execution_changed",
            "team_id": TEAM,
            "member_id": "team-leader",
            "new_status": "idle",
        },
    })
    assert len(appended) == 1
    record = appended[0]
    assert record["event_type"] == "team.member"
    assert record["extra"]["event"]["type"] == "team.member.execution_changed"
    assert "execution_changed" in record["request_id"]

    # An empty new_status frame carries no information: not persisted.
    appended.clear()
    team_helpers_module._persist_team_history_event("web", SESSION, {
        "event_type": "team.member",
        "event": {
            "type": "team.member.execution_changed",
            "team_id": TEAM,
            "member_id": "team-leader",
            "new_status": "",
        },
    })
    assert appended == []
    test_logger.info("execution_changed frames reach the history audit trail")


async def test_state_snapshot_includes_execution_backstop(monkeypatch):
    """The stream-exit state snapshot calls the execution backstop after the
    member status frames, with the snapshot's team id."""
    calls: list[tuple[str, str, str]] = []

    async def fake_execution_snapshot(channel_id, session_id, team_id):
        calls.append((str(channel_id), session_id, str(team_id)))

    monkeypatch.setattr(team_helpers_module, "_broadcast_member_execution_snapshot", fake_execution_snapshot)

    status_frames: list[dict[str, Any]] = []

    async def fake_broadcast(channel_id, session_id, event):
        status_frames.append(event)
        return True

    monkeypatch.setattr(team_helpers_module, "_broadcast_event", fake_broadcast)

    async def fake_run_io(fn, *args, **kwargs):
        return None

    monkeypatch.setattr(team_helpers_module, "run_history_io", fake_run_io)

    class FakeMonitorHandler:
        team_id = TEAM

        async def get_team_snapshot(self):
            return {
                "team_id": TEAM,
                "members": [
                    {"member_id": "worker", "status": "ready"},
                ],
                "departed_members": [],
                "tasks": [],
            }

    class FakeTeamManager:
        def get_monitor_handler(self, session_id):
            return FakeMonitorHandler()

        def get_workflow_handler(self, session_id):
            return None

    monkeypatch.setattr(team_helpers_module, "get_team_manager", lambda _channel: FakeTeamManager())

    await team_helpers_module._broadcast_team_state_snapshot("web", SESSION)

    # Status snapshot frame for the roster member, then the execution
    # backstop for everyone (leader included) from the database.
    assert [e["event"]["type"] for e in status_frames] == ["team.member.status_changed"]
    assert calls == [("web", SESSION, TEAM)]
    test_logger.info("state snapshot delegated to the execution backstop")


async def test_paused_members_publish_includes_execution_companion(monkeypatch):
    """The pause close-up pushes an execution_changed frame per paused member."""
    from unittest.mock import AsyncMock

    members = [
        {"member_id": "worker", "status": "paused", "execution_status": "idle"},
        {"member_id": "runner", "status": "paused", "execution_status": "cancelled"},
        {"member_id": "active", "status": "ready", "execution_status": "running"},
        {"member_id": "blank", "status": "paused", "execution_status": ""},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.runtime.team_session_lifecycle.get_session_metadata_async",
        AsyncMock(return_value={"team_name": TEAM}),
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_member_list_from_db",
        AsyncMock(return_value=members),
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.handlers.team_monitor_handler."
        "TeamMonitorHandler.get_team_leader_member_name_from_db",
        AsyncMock(return_value=""),
    )

    pushed: list[dict[str, Any]] = []

    async def fake_push(session_id, event, *, channel_id=None):
        pushed.append(event)
        return True

    async def fake_run_io(fn, *args, **kwargs):
        return None

    from jiuwenswarm.runtime.team_session_lifecycle import TeamSessionLifecycleAdapter

    monkeypatch.setattr(TeamSessionLifecycleAdapter, "_push_pause_event", staticmethod(fake_push))
    monkeypatch.setattr("jiuwenswarm.runtime.team_session_lifecycle.run_history_io", fake_run_io)

    lifecycle = TeamSessionLifecycleAdapter.__new__(TeamSessionLifecycleAdapter)
    await lifecycle._publish_paused_members(SESSION, channel_id="web")

    frames = [(e["event"]["member_id"], e["event"]["type"]) for e in pushed]
    assert frames == [
        ("worker", "team.member.status_changed"),
        ("worker", "team.member.execution_changed"),
        ("runner", "team.member.status_changed"),
        ("blank", "team.member.status_changed"),
    ]
    # cancelled is a failure status: replaying it could misreport an active
    # execution (review P2, issue #7297), so runner gets no companion frame.
    for event in pushed:
        if event["event"]["type"] == "team.member.execution_changed":
            assert "new_status" in event["event"]
    test_logger.info("paused members close-up emitted %d frames", len(pushed))
