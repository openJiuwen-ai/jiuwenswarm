# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Retire abandoned native teammate approvals before the SDK starts them."""

from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
import json
import logging
from types import SimpleNamespace
from typing import Any

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.spawn.shared_resources import get_shared_db
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.session.agent_team import create_agent_team_session
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.schema.agent_card import AgentCard

from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import TOOL_PERMISSION_CONTEXT
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
    TeamSmartPermissionSession, _TeamPermissionBase,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_continuation import (
    discard_restored_permission_batch,
    unanswered_permission_batch,
)
from jiuwenswarm.server.runtime.session.context_snapshot import (
    SNAPSHOT_KEY,
    bind_recovery_boundary,
    load_checkpoint_snapshot,
    save_context_snapshot,
)

logger = logging.getLogger(__name__)
_OWNER = f"{_TeamPermissionBase.__module__}.{_TeamPermissionBase.__qualname__}"


async def prepare_team_permission_recovery(
    manager, session_id: str, team_name: str, team_spec, request_id: str,
) -> TeamSmartPermissionSession | None:
    """Run inside startup ownership before registering a replacement stream."""
    get_session = getattr(manager, "get_smart_permission_session", None)
    state = get_session(session_id) if callable(get_session) else None
    if not isinstance(state, TeamSmartPermissionSession) or state.team_name != team_name:
        return None
    if request_id not in state.request_ids or (state.paused_intent is None and not state.recover_checkpoints):
        return None
    if any(handle is None or handle.is_alive for handle in state.paused_handles):
        raise ValueError("team_permission_recovery_waiting_for_previous_member")
    state.invalidate_pause_completion()
    await retire_abandoned_teammate_approvals(state, team_spec)
    if get_session(session_id) is not state:
        raise ValueError("team_permission_recovery_session_changed")
    if state.paused_intent is None:
        state.recover_checkpoints = False
        return None
    state.activate_paused_intent(request_id, deepcopy(TOOL_PERMISSION_CONTEXT.get()))
    return state


def _is_retirable_batch(interruption: Any, member_id: str) -> bool:
    entries = getattr(interruption, "interrupted_tools", {})
    for call_id, entry in entries.items():
        request = entry.interrupt_requests.get(call_id)
        if request is None or len(entry.interrupt_requests) != 1:
            return False
        if request.interrupt_owner != _OWNER or request.interrupt_kind != "permission":
            return False
        if entry.is_sub_agent or entry.carried_answers or entry.paused_call != entry.tool_call:
            return False
        metadata = request.metadata
        if not metadata or metadata.get("team_member_id") != member_id:
            return False
        if not metadata.get("auto_permission_manual") or not metadata.get("tool_invocation_key"):
            return False
    return not getattr(interruption, "deferred_tool_images", ()) and bool(entries)


async def _delivered_answers(db, team_name: str, member_name: str, leader_name: str) -> set[str]:
    delivered = set()
    for mail in await db.message.get_messages(
        team_name, member_name, unread_only=False, from_member_name=leader_name,
    ):
        if mail.protocol != "json":
            continue
        try:
            payload = json.loads(mail.content)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("type") == "tool_approval_result":
            call_id = payload.get("tool_call_id")
            if isinstance(call_id, str):
                delivered.add(call_id)
    return delivered


async def retire_abandoned_teammate_approvals(state, team_spec) -> None:
    """Use the same member checkpoint and context boundary as SDK startup."""
    session_id, team_name = state.session_id, state.team_name
    token = set_session_id(session_id)
    try:
        db = get_shared_db(team_spec.resolve_db_config())
        await db.initialize()
        team = await db.team.get_team(team_name)
        if team is None or not team.leader_member_name:
            raise ValueError("team_permission_recovery_team_unavailable")
        roster = await db.member.get_team_members(team_name)
        cards = [(member, AgentCard.model_validate_json(member.agent_card))
                 for member in roster if member.role in (TeamRole.LEADER, TeamRole.TEAMMATE) and member.agent_card]
        counts = Counter(card.id for _, card in cards)
        parent = create_agent_team_session(session_id=session_id)
        await parent.pre_run()
        for member, card in cards:
            # SDK stores the leader's roster row as a teammate in autonomous Teams.
            if member.role != TeamRole.TEAMMATE or member.member_name == team.leader_member_name:
                continue
            child = parent.create_agent_session(card=card, member_name=member.member_name, share_stream_writer=False)
            await child.pre_run()
            interruption = child.get_state(INTERRUPTION_KEY)
            if interruption is None or not interruption.interrupted_tools:
                continue
            smart_calls = set()
            for entry in interruption.interrupted_tools.values():
                for call_id, request in entry.interrupt_requests.items():
                    if request.interrupt_owner == _OWNER:
                        smart_calls.add(call_id)
            if not smart_calls:
                continue
            scope = state.members.get(card.id)
            live_calls = set()
            if scope is not None and state.paused_intent is None:
                live_calls = {key.tool_call_id for key in scope.queue.snapshot_scope(root_session_id=session_id)}
            delivered = await _delivered_answers(db, team_name, member.member_name, team.leader_member_name)
            answerable = live_calls | delivered
            if smart_calls <= answerable:
                continue
            if counts[card.id] != 1 or not _is_retirable_batch(interruption, card.id) or smart_calls & answerable:
                raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
            await _retire_checkpoint(child, session_id)
    finally:
        reset_session_id(token)


async def _retire_checkpoint(child, session_id: str) -> None:
    engine = ContextEngine()
    for context_id in child.get_state("context") or ():
        await engine.create_context(session=child, context_id=context_id)
    context = engine.get_context(session_id=session_id)
    if context is None:
        raise ValueError("team_permission_recovery_context_unavailable")
    wrapper = SimpleNamespace(loop_session=child, _loop_session=child,
                              react_agent=SimpleNamespace(context_engine=engine))
    if unanswered_permission_batch(wrapper, session_id, session_id) is None or any(
        getattr(message, "tool_call_id", None) in child.get_state(INTERRUPTION_KEY).interrupted_tools
        for message in context.get_messages() or ()
    ):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    reference = child.get_state(SNAPSHOT_KEY)
    if reference:
        snapshot = await asyncio.to_thread(load_checkpoint_snapshot, session_id, reference)
        if snapshot is None:
            raise ValueError("team_permission_recovery_context_unavailable")
        bind_recovery_boundary(context, snapshot.cursor, snapshot.covered_requests)
    await discard_restored_permission_batch(wrapper, session_id, session_id)
    if not await save_context_snapshot(context_engine=engine, session=child):
        raise ValueError("team_permission_recovery_checkpoint_unavailable")
    logger.info("Retired abandoned Team member Smart approval batch")
