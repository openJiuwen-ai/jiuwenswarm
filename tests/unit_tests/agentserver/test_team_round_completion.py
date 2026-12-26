# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression coverage for the facts that qualify a Team round for release."""

import asyncio

import pytest

from jiuwenswarm.agents.harness.team.round_completion import TeamRoundCompletion
from jiuwenswarm.agents.harness.team.team_manager import TeamManager


def _status(member: str, status: str) -> dict:
    return {
        "event_type": "team.member",
        "event": {"type": "team.member.status_changed", "member_id": member, "new_status": status},
    }


def _final() -> dict:
    return {"event_type": "chat.final", "role": "leader", "content": "Done"}


@pytest.mark.parametrize("ready_first", [True, False])
def test_final_and_leader_ready_converge_in_either_order(ready_first):
    state = TeamRoundCompletion()
    state.observe(_status("team-leader", "busy"))
    ready = _status("team-leader", "ready")
    state.observe(ready if ready_first else _final())
    assert not state.can_complete()
    assert not state.can_claim_idle()
    state.observe(_final() if ready_first else ready)
    assert state.can_complete()
    assert state.can_claim_idle()


def test_interim_final_with_active_teammate_needs_a_new_result():
    state = TeamRoundCompletion()
    state.observe(_status("researcher", "busy"))
    state.observe(_final())
    state.observe(_status("researcher", "ready"))
    assert not state.can_complete()
    assert not state.can_claim_idle()
    state.observe(_final())
    assert state.can_complete()


def test_new_input_clears_answer_evidence_but_preserves_work():
    state = TeamRoundCompletion()
    state.observe(_status("team-leader", "busy"))
    state.observe(_final())
    for sender, recipient in (("user", "dev"), ("dev", "user")):
        state.observe({
            "event_type": "team.message",
            "event": {"type": "team.message.p2p", "from_member": sender, "to_member": recipient},
        })
    assert state.member_reply_seen
    state.on_new_user_input()
    assert state.active_team_members == {"team-leader"}
    assert not state.addressed_members
    state.observe(_status("team-leader", "ready"))
    assert not state.can_complete()
    assert not state.can_claim_idle()


def test_delegation_invalidates_leader_final_until_post_task_reply():
    state = TeamRoundCompletion()
    state.observe(_status("team-leader", "busy"))
    state.observe(_final())
    state.observe({"event_type": "team.task", "event": {"type": "task.created", "task_id": "t"}})
    state.observe(_status("team-leader", "ready"))
    assert not state.can_claim_idle()
    state.observe({"event_type": "team.task", "event": {"type": "task.completed", "task_id": "t"}})
    assert not state.can_complete()
    assert state.can_claim_idle()


def test_parallel_tools_do_not_settle_on_anonymous_result_or_progress():
    state = TeamRoundCompletion()
    state.observe(_final())
    for key in ("a", "b"):
        state.observe({"event_type": "chat.tool_call", "tool_call": {"id": key}})
    state.observe({"event_type": "chat.tool_update", "tool_update": {"id": "a", "status": "running"}})
    state.observe({"event_type": "chat.tool_result"})
    assert state.open_leader_tool_calls == {"a", "b"}
    state.observe({"event_type": "chat.tool_update", "tool_update": {"id": "a", "status": "completed"}})
    state.observe({"event_type": "chat.tool_result"})
    assert not state.open_leader_tool_calls
    assert not state.can_complete()
    state.observe(_final())
    assert state.can_complete()


def test_workflow_requires_post_completion_leader_result():
    state = TeamRoundCompletion()
    state.observe({"event_type": "workflow.updated", "workflow": {"status": "running"}})
    state.observe(_final())
    state.observe({"event_type": "workflow.updated", "workflow": {"status": "completed"}})
    assert not state.can_complete()
    state.observe(_final())
    assert state.can_complete()


def test_parallel_workflows_require_a_fresh_final_after_the_last_run():
    state = TeamRoundCompletion()
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "greeting", "status": "running"}})
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "slides", "status": "running"}})
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "greeting", "status": "completed"}})
    state.observe(_final())
    assert not state.can_complete()
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "slides", "status": "completed"}})
    assert not state.can_complete()
    state.observe({"event_type": "chat.final", "role": "leader", "content": "Greeting and slides ready."})
    assert state.can_complete()


def test_paused_workflow_mirror_events_do_not_block_the_summary():
    state = TeamRoundCompletion()
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "slides", "status": "running"}})
    state.observe({
        "event_type": "team.task",
        "event": {"type": "team.task.created", "task_id": "phase", "workflow_run_id": "slides"},
    })
    state.observe({
        "event_type": "team.member",
        "event": {
            "type": "team.member.status_changed",
            "member_id": "worker",
            "new_status": "busy",
            "workflow_run_id": "slides",
        },
    })
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "greeting", "status": "completed"}})
    state.observe({"event_type": "workflow.updated", "workflow": {"id": "slides", "status": "paused"}})
    state.observe({"event_type": "chat.final", "role": "leader", "content": "Greeting ready. Slides paused."})
    assert state.can_complete()


@pytest.mark.asyncio
async def test_leader_ready_triggers_actual_grace_release_without_idle():
    manager = TeamManager()
    queue = asyncio.Queue()
    manager.add_waiter("session", "first", queue)
    manager.begin_round("session", "follow", terminal_armed=True)
    await manager.broadcast_event("session", _status("team-leader", "busy"))
    await manager.broadcast_event("session", _final())
    await manager.broadcast_event("session", {
        "event_type": "chat.processing_status", "is_processing": False,
        "is_complete": True, "request_id": "first",
    })
    assert manager.is_round_active("session")
    await manager.broadcast_event("session", _status("team-leader", "ready"))
    task = manager._active_rounds["session"].completion_task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)
    assert not manager.is_round_active("session")
    assert manager.last_terminal_broadcast("session") == "follow"
