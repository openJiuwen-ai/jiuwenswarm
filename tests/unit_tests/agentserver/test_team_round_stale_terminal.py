# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for terminal ownership guards (issue #7303).

Covers the ownership-based terminal comparison in broadcast_event (active
round mismatch and inter-round duplicates) and the close-up frame
request_id attribution.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
    _quiet_round_status_payload,
)

# pytest.ini runs with --asyncio-mode=auto; the explicit marker keeps these
# guards running even under a strict-mode invocation without the ini.
pytestmark = pytest.mark.asyncio

test_logger = logging.getLogger("test_logger.team_round_stale_terminal")

SESSION = "sess-closeup"


def _terminal_event(request_id: str) -> dict[str, Any]:
    return {
        "event_type": "chat.processing_status",
        "session_id": SESSION,
        "request_id": request_id,
        "is_processing": False,
        "is_complete": True,
    }


async def _drop_push(monkeypatch, manager: TeamManager) -> Any:
    from unittest.mock import AsyncMock

    push_mock = AsyncMock()
    monkeypatch.setattr(manager, "_push_event_without_waiter", push_mock)
    return push_mock


async def test_broadcast_drops_duplicate_terminal_in_inter_round_window(monkeypatch):
    manager = TeamManager()
    # No active round: the inter-round window where the unarmed guard is
    # blind (issue #7303, variant 1).
    manager._last_terminal_broadcast[SESSION] = "rid-final"
    push_mock = await _drop_push(monkeypatch, manager)

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-final"))
    assert dropped is False
    push_mock.assert_not_called()

    # A different request id keeps the legacy behavior (mailbox-only terminal).
    allowed = await manager.broadcast_event(SESSION, _terminal_event("rid-other"))
    assert allowed is False
    push_mock.assert_awaited_once()
    test_logger.info("duplicate terminal dropped, foreign terminal pushed")


async def test_broadcast_drops_terminal_attributed_to_released_round(monkeypatch):
    """Variant 2: the close-up lands after a new round was admitted."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    # The real flow arms the round on the first stream event it consumes.
    manager._active_rounds[SESSION].terminal_armed = True
    push_mock = await _drop_push(monkeypatch, manager)

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    # The new round has not produced any work yet (no final seen, no task
    # created), so the frame is treated as the previous round's quiescence
    # arriving late and the round stays active (it has its own closing chain
    # ahead).
    assert manager._active_rounds.get(SESSION) is not None

    # The active round's own terminal still passes (pushed without waiters
    # because no waiter is registered for the session).
    allowed = await manager.broadcast_event(SESSION, _terminal_event("rid-new"))
    assert allowed is False
    push_mock.assert_awaited_once()
    test_logger.info("stale attribution dropped, own terminal delivered")


async def test_broadcast_reattributes_closeup_of_round_with_work(monkeypatch):
    """CR-11585-001: the round dispatched tasks after an interim final.

    A task.created resets the completion latch (the shared completion state
    clears ``leader_final_seen`` so cron waits for the post-delegation
    final), and a leader that does not speak again leaves the close-up as
    the round's ONLY terminal. Dropping it on attribution mismatch would
    hang the round with no self-healing path."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-current")
    manager._active_rounds[SESSION].terminal_armed = True
    state = manager._active_rounds[SESSION].completion_state
    # Interim final was seen, then a task was dispatched: the latch reset.
    state["leader_final_seen"] = False
    state["tasks_ever_created"] = True
    state["open_team_tasks"] = {}
    push_mock = await _drop_push(monkeypatch, manager)

    delivered = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert delivered is False  # no waiter registered: pushed, not enqueued
    push_mock.assert_awaited_once()
    # The frame was accepted, re-attributed to the active round, and the
    # round released — no "team round already active" on the next begin.
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-current"
    manager.begin_round(SESSION, "rid-next")
    test_logger.info("close-up of the round that dispatched tasks released it")


async def test_broadcast_drops_closeup_of_deferred_round(monkeypatch):
    """A bounded round (defer_terminal_release) never feeds the completion
    state — the observer skips deferred rounds — so the latch-based signals
    are unusable: with work in flight they would mis-attribute the previous
    round's late quiescence to the bounded round and cut it short. The
    close-up is dropped instead; bounded rounds own a separate completion
    chain (the grace finisher emits their terminal), so the cost is a short
    delay, not a truncated round (issue #7303 review)."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-bounded", defer_terminal_release=True)
    manager._active_rounds[SESSION].terminal_armed = True
    push_mock = await _drop_push(monkeypatch, manager)

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert dropped is False
    push_mock.assert_not_called()
    # The bounded round stays active — its release and terminal belong to its
    # own completion chain (defer_terminal_release).
    assert manager._active_rounds.get(SESSION) is not None
    assert manager.last_terminal_broadcast(SESSION) is None
    test_logger.info("close-up of the bounded round dropped; its chain owns the terminal")


async def test_broadcast_drops_terminal_of_previous_round_while_tasks_open(monkeypatch):
    """Review: the previous round's late quiescence must not be delivered as
    the active round's terminal while the active round still has tasks in
    flight — "has work" alone is not proof the quiescence is the round's
    own; a round with open tasks is running, so the frame cannot be its."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    manager._active_rounds[SESSION].terminal_armed = True
    state = manager._active_rounds[SESSION].completion_state
    state["tasks_ever_created"] = True
    state["open_team_tasks"] = {"task-1": True}
    push_mock = await _drop_push(monkeypatch, manager)

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("late quiescence dropped while the round's tasks are open")


async def test_release_round_refreshes_last_ended_without_terminal(monkeypatch):
    """Review: a round released without a terminal (interrupt / abort) must
    become the recorded last-ended round — a stale earlier record would make
    the inter-round duplicate check drop this round's own late close-up."""
    manager = TeamManager()
    manager._last_terminal_broadcast[SESSION] = "rid-ancient"
    manager.begin_round(SESSION, "rid-interrupted")
    # Interrupted: released without ever broadcasting a terminal.
    released = await manager.release_round(SESSION, "rid-interrupted")
    assert released is True
    assert manager.last_terminal_broadcast(SESSION) == "rid-interrupted"

    # The interrupted round's own late close-up is still a duplicate of the
    # ended round: dropped by the inter-round guard (the interrupt itself is
    # that round's terminal surface).
    push_mock = await _drop_push(monkeypatch, manager)
    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-interrupted"))
    assert dropped is False
    push_mock.assert_not_called()
    test_logger.info("interrupted round refreshes the record; its close-up is a duplicate")


async def test_broadcast_reattributes_closeup_of_round_with_final(monkeypatch):
    """A close-up attributed to the previous round's record but belonging to
    the active round (that round already reported its final and is at rest)
    must not be dropped: it is often the round's only terminal frame, and
    dropping it would leave the round un-released and suppress the finally
    fallback (review P2, issue #7303)."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-current")
    manager._active_rounds[SESSION].terminal_armed = True
    manager._active_rounds[SESSION].completion_state["leader_final_seen"] = True
    push_mock = await _drop_push(monkeypatch, manager)

    delivered = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert delivered is False  # no waiter registered: pushed, not enqueued
    push_mock.assert_awaited_once()
    # The frame was accepted, re-attributed to the active round, and the
    # round released exactly like the legacy close-up did.
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-current"
    test_logger.info("close-up re-attributed to the finalized round and released it")


async def test_terminal_without_request_id_bypasses_ownership_guard(monkeypatch):
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    manager._active_rounds[SESSION].terminal_armed = True
    manager._last_terminal_broadcast[SESSION] = "rid-final"
    push_mock = await _drop_push(monkeypatch, manager)

    # Unattributed frames (mailbox rounds' only terminal) keep legacy behavior.
    await manager.broadcast_event(SESSION, _terminal_event(""))
    push_mock.assert_awaited_once()


async def test_unattributed_terminal_not_recorded_as_owner(monkeypatch):
    """An ownerless terminal must not overwrite a known finalized round."""
    manager = TeamManager()
    manager._last_terminal_broadcast[SESSION] = "rid-final"
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(SESSION, _terminal_event(""))
    push_mock.assert_awaited_once()
    assert manager.last_terminal_broadcast(SESSION) == "rid-final"


async def test_last_terminal_broadcast_records_owner():
    manager = TeamManager()
    assert manager.last_terminal_broadcast(SESSION) is None
    manager._last_terminal_broadcast[SESSION] = "rid-final"
    assert manager.last_terminal_broadcast(SESSION) == "rid-final"


async def test_quiet_round_status_payload_request_id_attribution():
    payload = _quiet_round_status_payload(SESSION, 1, request_id="rid-final")
    assert payload["request_id"] == "rid-final"
    assert payload["rid"] == 1
    assert payload["is_complete"] is True

    plain = _quiet_round_status_payload(SESSION, 1)
    assert "request_id" not in plain
