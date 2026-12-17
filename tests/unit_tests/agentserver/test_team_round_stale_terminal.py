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


async def test_broadcast_reattributes_closeup_of_hitl_plan_approval_round():
    """Issue #7920: follow-up plan revision settles on chat.ask_user_question + team.idle.

    Round 1 records last_terminal_broadcast="rid-plan-1". Round 2 (plan
    revision) calls exit_plan_mode, emits a second chat.ask_user_question
    without chat.final or team.task, and relies on team.idle as its only
    terminal. The close-up carries last_terminal_broadcast ("rid-plan-1")
    and must be re-attributed to "rid-plan-2" instead of dropped.
    """
    import asyncio

    manager = TeamManager()
    waiter_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    manager.add_waiter(SESSION, "rid-plan-1", waiter_queue)

    # Round 1: initial plan approval card settles via team.idle.
    manager.begin_round(SESSION, "rid-plan-1", terminal_armed=True)
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.tool_call", "tool_call_id": "call-plan-1", "role": "leader"},
    )
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question", "request_id": "intr-1", "role": "leader"},
    )
    round1_closeup = _quiet_round_status_payload(
        SESSION, 1, request_id=manager.last_terminal_broadcast(SESSION),
    )
    assert await manager.broadcast_event(SESSION, round1_closeup) is True
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-plan-1"

    while not waiter_queue.empty():
        waiter_queue.get_nowait()

    # Round 2: user submits revision feedback; leader calls exit_plan_mode again.
    manager.begin_round(SESSION, "rid-plan-2", terminal_armed=False)
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.tool_call", "tool_call_id": "call-edit-1", "role": "leader"},
    )
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.tool_result", "tool_call_id": "call-edit-1", "role": "leader"},
    )
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.tool_call", "tool_call_id": "call-plan-2", "role": "leader"},
    )
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question", "request_id": "intr-2", "role": "leader"},
    )
    round2_closeup = _quiet_round_status_payload(
        SESSION, 1, request_id=manager.last_terminal_broadcast(SESSION),
    )
    assert round2_closeup["request_id"] == "rid-plan-1"

    delivered = await manager.broadcast_event(SESSION, round2_closeup)
    assert delivered is True
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-plan-2"

    received: list[dict[str, Any]] = []
    while not waiter_queue.empty():
        received.append(waiter_queue.get_nowait())
    terminals = [
        frame for frame in received
        if frame.get("event_type") == "chat.processing_status"
        and frame.get("is_processing") is False
        and frame.get("is_complete") is True
    ]
    assert len(terminals) == 1
    assert terminals[0]["request_id"] == "rid-plan-2"
    test_logger.info("second plan approval close-up re-attributed and delivered")


async def test_broadcast_drops_stale_closeup_after_leader_resumes_past_hitl(monkeypatch):
    """Once the leader resumes past a HITL card, awaiting_user_input clears."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question", "request_id": "intr-1", "role": "leader"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is True

    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.delta", "content": "continuing work", "role": "leader"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is False

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("stale close-up still dropped once leader resumed past HITL")


async def test_broadcast_drops_mismatched_closeup_when_teammate_interrupt_has_open_tasks(
    monkeypatch,
):
    """Open team tasks keep the round running even if a teammate raises a permission card.

    A mismatched terminal frame from a previous round must still be dropped
    while ``open_team_tasks`` is non-empty so in-flight teammate work is not
    cut short (review on #7920).
    """
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-current")
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(
        SESSION,
        {
            "event_type": "team.task",
            "event": {"type": "team.task.created", "task_id": "task-1", "status": "in_progress"},
        },
    )
    await manager.broadcast_event(
        SESSION,
        {
            "event_type": "chat.ask_user_question",
            "source": "permission_interrupt",
            "request_id": "perm-1",
            "role": "teammate",
        },
    )
    # Trailing teammate output must not clear the pending approval latch.
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.delta", "content": "waiting", "role": "teammate"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is True

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    assert manager.last_terminal_broadcast(SESSION) is None
    test_logger.info("mismatched close-up dropped while open_team_tasks remain")


async def test_broadcast_reattributes_closeup_of_permission_interrupt_without_open_tasks(
    monkeypatch,
):
    """A permission interrupt with no open team tasks still settles at team.idle."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-current")
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(
        SESSION,
        {
            "event_type": "chat.ask_user_question",
            "source": "permission_interrupt",
            "request_id": "perm-1",
            "role": "leader",
        },
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is True

    delivered = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert delivered is False  # no waiter registered: pushed, not enqueued
    push_mock.assert_awaited_once()
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-current"
    test_logger.info("permission interrupt close-up released idle round without open tasks")


async def test_broadcast_keeps_deferred_round_dropping_closeup_after_ask_user(monkeypatch):
    """Bounded rounds skip _observe_interactive_round_event, so their guard stays unchanged."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-bounded", defer_terminal_release=True)
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question", "request_id": "intr-1", "role": "leader"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is False

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("deferred round close-up remained dropped")


async def test_broadcast_ignores_retired_permission_and_resets_on_expired_question(monkeypatch):
    """Only chat.ask_user_question arms awaiting_user_input; expired clears it."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    push_mock = await _drop_push(monkeypatch, manager)

    # A permission retirement event must never be treated as awaiting user input.
    await manager.broadcast_event(
        SESSION,
        {"event_type": "team.permission.retired", "session_id": SESSION},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is False

    # A real question arms the latch, and expiration clears it again.
    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question", "request_id": "intr-exp", "role": "leader"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is True

    await manager.broadcast_event(
        SESSION,
        {"event_type": "chat.ask_user_question_expired", "request_id": "intr-exp"},
    )
    assert manager._active_rounds[SESSION].awaiting_user_input is False

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("retired permission ignored and expired question cleared latch")


# ---------------------------------------------------------------------------
# Direct @member rounds (issue #8510)
#
# The user may address a member directly: the leader never speaks and no task
# is created, so the round's only work evidence is the member's reply to the
# user and its only terminal is the team.idle close-up attributed to the
# previous round's record. The reply evidence must release that close-up
# without reopening the #7303/#8455 stale-attribution hole.
# ---------------------------------------------------------------------------


def _p2p_event(from_member: str, to_member: str, message_id: str) -> dict[str, Any]:
    # The monitor handler's real broadcast shape: the outer event_type is the
    # ``team.message`` category; the p2p subtype, sender and recipient ride in
    # the inner ``event`` payload (TeamMonitorHandler._convert_event_to_dict).
    return {
        "event_type": "team.message",
        "session_id": SESSION,
        "event": {
            "type": "team.message.p2p",
            "team_id": "jiuwen_team_test",
            "message_id": message_id,
            "from_member": from_member,
            "to_member": to_member,
        },
    }


async def test_broadcast_reattributes_closeup_of_member_reply_round(monkeypatch):
    """@member, the member replies to the user, then team.idle arrives.

    The close-up carries the previous round's record and must be
    re-attributed to the active member-reply round instead of dropped."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-member")
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-1"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "user", "m-2"),
    )
    assert manager._active_rounds[SESSION].completion_state["member_reply_seen"] is True

    delivered = await manager.broadcast_event(SESSION, _terminal_event("rid-previous"))
    assert delivered is False  # no waiter registered: pushed, not enqueued
    push_mock.assert_awaited_once()
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-member"
    manager.begin_round(SESSION, "rid-next")
    test_logger.info("member-reply close-up re-attributed and released the round")


async def test_broadcast_drops_closeup_while_member_reply_pending(monkeypatch):
    """The round routed the user's message but no reply arrived yet."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-member")
    manager._active_rounds[SESSION].terminal_armed = True
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-1"))
    assert manager._active_rounds[SESSION].completion_state.get("member_reply_seen") is None

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("previous idle dropped while the member has not replied yet")


async def test_broadcast_drops_closeup_of_member_reply_round_with_open_tasks(monkeypatch):
    """A member reply does not end a round whose tasks are still in flight."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-member")
    manager._active_rounds[SESSION].terminal_armed = True
    state = manager._active_rounds[SESSION].completion_state
    state["tasks_ever_created"] = True
    state["open_team_tasks"] = {"task-1": True}
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-1"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "user", "m-2"),
    )
    assert state["member_reply_seen"] is True

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("member reply did not end a round with open tasks")


async def test_late_member_reply_from_previous_round_does_not_arm_new_round(monkeypatch):
    """A previous round's late reply must not re-arm a stale attribution.

    The reply arrives before the new round routed the user's message, so it
    is not this round's work evidence; the stale close-up stays dropped. The
    round's own routing plus reply still release its own close-up."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-new")
    manager._active_rounds[SESSION].terminal_armed = True
    push_mock = await _drop_push(monkeypatch, manager)

    # Previous round's reply lands after the new round was admitted.
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "user", "m-late"),
    )
    state = manager._active_rounds[SESSION].completion_state
    assert state.get("member_reply_seen") is None

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None

    # The round's own interaction still counts once its routing was observed.
    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-1"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "user", "m-2"),
    )
    assert state["member_reply_seen"] is True
    delivered = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert delivered is False
    push_mock.assert_awaited_once()
    assert manager._active_rounds.get(SESSION) is None
    assert manager.last_terminal_broadcast(SESSION) == "rid-new"
    test_logger.info("late previous reply ignored; the round's own reply released it")


async def test_member_to_member_messages_do_not_arm_closeup(monkeypatch):
    """Members talking among themselves are not a reply to the user."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-member")
    manager._active_rounds[SESSION].terminal_armed = True
    push_mock = await _drop_push(monkeypatch, manager)

    await manager.broadcast_event(SESSION, _p2p_event("reviewer", "solution-architect", "m-1"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "reviewer", "m-2"),
    )
    # Even a user routing followed by member-to-member chatter stays workless.
    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-3"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "reviewer", "m-4"),
    )
    # A member's broadcast to the whole team is not a direct reply to the user
    # either: only the p2p subtype counts.
    await manager.broadcast_event(SESSION, {
        "event_type": "team.message",
        "session_id": SESSION,
        "event": {
            "type": "team.message.broadcast",
            "team_id": "jiuwen_team_test",
            "message_id": "m-5",
            "from_member": "solution-architect",
        },
    })
    assert manager._active_rounds[SESSION].completion_state.get("member_reply_seen") is None

    dropped = await manager.broadcast_event(SESSION, _terminal_event("rid-old"))
    assert dropped is False
    push_mock.assert_not_called()
    assert manager._active_rounds.get(SESSION) is not None
    test_logger.info("member-to-member chatter never counts as the user's reply")


async def test_member_reply_alone_does_not_end_the_round():
    """Without a terminal the round keeps running: no grace finisher, no release."""
    manager = TeamManager()
    manager.begin_round(SESSION, "rid-member")

    await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", "m-1"))
    await manager.broadcast_event(
        SESSION, _p2p_event("solution-architect", "user", "m-2"),
    )
    current = manager._active_rounds.get(SESSION)
    assert current is not None
    assert current.request_id == "rid-member"
    assert current.completion_task is None
    test_logger.info("member reply recorded but the round stays open without idle")


async def test_consecutive_member_reply_rounds_release_each_closeup():
    """Repeated @member rounds each recover and settle on their own close-up."""
    import asyncio

    manager = TeamManager()
    waiter_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    manager.add_waiter(SESSION, "rid-1", waiter_queue)
    # The record of a finalized earlier round owns every following close-up.
    manager._last_terminal_broadcast[SESSION] = "rid-0"

    terminals: list[str] = []
    for index, request_id in enumerate(("rid-1", "rid-2"), start=1):
        manager.begin_round(SESSION, request_id)
        await manager.broadcast_event(SESSION, _p2p_event("user", "solution-architect", f"m-{index}a"))
        await manager.broadcast_event(
            SESSION, _p2p_event("solution-architect", "user", f"m-{index}b"),
        )
        closeup = _quiet_round_status_payload(
            SESSION, index, request_id=manager.last_terminal_broadcast(SESSION),
        )
        assert await manager.broadcast_event(SESSION, closeup) is True
        assert manager._active_rounds.get(SESSION) is None
        assert manager.last_terminal_broadcast(SESSION) == request_id

    while not waiter_queue.empty():
        frame = waiter_queue.get_nowait()
        if (
            frame.get("event_type") == "chat.processing_status"
            and frame.get("is_processing") is False
            and frame.get("is_complete") is True
        ):
            terminals.append(frame["request_id"])
    assert terminals == ["rid-1", "rid-2"]
    test_logger.info("consecutive member-reply rounds each settled on their own close-up")
