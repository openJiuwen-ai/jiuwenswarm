# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Retire abandoned native teammate approvals before the SDK starts them."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.spawn.shared_resources import get_shared_db
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.agent_team import create_agent_team_session
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
from openjiuwen.core.session.checkpointer.step_delta import build_step_snapshot, restore_full_state
from openjiuwen.core.session.internal.agent_team import AgentTeamSession as NativeTeamSession
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from sqlalchemy.exc import SQLAlchemyError

from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import TOOL_PERMISSION_CONTEXT
from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import ToolInvocationKeyV1
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
    TeamSmartPermissionSession, _TeamPermissionBase,
    team_spawn_tasks_drained,
)
from jiuwenswarm.common.tool_display import extract_call_goal
from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer
from jiuwenswarm.server.runtime.agent_adapter.permission_continuation import (
    _SUPERSEDED, _permission_entries, _same_restored_tool_calls,
    discard_pending_permission_interrupt_for_target, discard_restored_permission_batch,
    unanswered_permission_batch,
)
from jiuwenswarm.server.runtime.session.context_snapshot import (
    SNAPSHOT_KEY,
    bind_checkpoint_boundary,
    load_checkpoint_snapshot,
    commit_context,
)

logger = logging.getLogger(__name__)
_OWNER = f"{_TeamPermissionBase.__module__}.{_TeamPermissionBase.__qualname__}"
CUTOVER_KEY = "jiuwenswarm_team_permission_cutover_v1"
PROOF_KEY = "jiuwenswarm_team_permission_cutover_proof_v1"

MemberBatches = Mapping[str, tuple[str, Sequence[ToolInvocationKeyV1]]]


@dataclass(frozen=True)
class _ColdFinalStep:
    member_name: str
    key: tuple[str, str]
    generation: int | None
    writer: Any
    track: Any
    baseline: dict
    sequence: int
    last_kind: str | None
    prepared: dict
    pending: frozenset[str]

    def writer_is_unchanged(self) -> bool:
        track = self.writer._step_storage._tracks.get(self.key)  # pylint: disable=protected-access
        if track is not self.track:
            return False
        return track.baseline is self.baseline and track.next_seq == self.sequence and track.last_kind == self.last_kind


def _member_writer(child):
    checkpointer = child._inner.checkpointer()  # pylint: disable=protected-access
    return checkpointer.delegate if isinstance(checkpointer, ContextCheckpointer) else checkpointer


async def prepare_team_permission_recovery(
    manager, session_id: str, team_name: str, team_spec, request_id: str,
) -> TeamSmartPermissionSession | None:
    """Run inside startup ownership before registering a replacement stream."""
    get_session = getattr(manager, "get_smart_permission_session", None)
    get_paused = getattr(manager, "get_paused_smart_permission_session", None)

    def current_state() -> Any:
        live = get_session(session_id) if callable(get_session) else None
        return get_paused(session_id) if live is None and callable(get_paused) else live

    state = current_state()
    has_cutover = isinstance(state, TeamSmartPermissionSession) and bool(state.cutover_members)
    cold_complete = getattr(manager, "complete_cold_smart_permission_cutover", None)
    if not has_cutover and callable(cold_complete):
        manifest = await read_team_permission_cutover(session_id, team_name)
        if manifest is not None and manifest["phase"] == "prepared":
            await cold_complete(session_id, team_name, team_spec, manifest)
    if not isinstance(state, TeamSmartPermissionSession) or state.team_name != team_name:
        return None
    if has_cutover:
        await manager.complete_smart_permission_cutover(state, team_name, team_spec)
        if current_state() is not state:
            raise ValueError("team_permission_recovery_session_changed")
        extras = getattr(getattr(team_spec, "build_context", None), "extras", {}) or {}
        if (extras.get("swarm.team_smart_permission_session") is not state
                and extras.get("swarm.team_ordinary_approval_specs") is not None):
            state.close()
            return None
    if request_id not in state.request_ids or (state.paused_intent is None and not state.recover_checkpoints):
        return None
    if any(handle is None or handle.is_alive for handle in state.paused_handles):
        raise ValueError("team_permission_recovery_waiting_for_previous_member")
    if not has_cutover:
        if state.recover_checkpoints and state.paused_intent is None:
            def assert_cold_owner() -> None:
                if current_state() is not state or state.paused_intent is not None:
                    raise ValueError("team_permission_recovery_session_changed")
                if not state.recover_checkpoints or request_id not in state.request_ids or state.team_name != team_name:
                    raise ValueError("team_permission_recovery_session_changed")

            await retire_abandoned_teammate_approvals(state, team_spec, assert_cold_owner=assert_cold_owner)
        else:
            await retire_abandoned_teammate_approvals(state, team_spec)
    if current_state() is not state:
        raise ValueError("team_permission_recovery_session_changed")
    # Keep the original pause witness throughout all persistence checks.
    state.invalidate_pause_completion()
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


async def _read_roster_cards(db, team_name, team, *, require_all=False, require_cards=False, assert_owner=None):
    if not team.leader_member_name:
        raise ValueError("team_permission_recovery_team_unavailable")
    roster = await db.member.get_team_members(team_name)
    if assert_owner is not None:
        assert_owner()
    native = [member for member in roster if member.role in (TeamRole.LEADER, TeamRole.TEAMMATE)]
    if require_all and not native:
        raise ValueError("team_permission_recovery_checkpoint_identity_missing")
    if (require_all or require_cards) and any(not member.agent_card for member in native):
        raise ValueError("team_permission_recovery_checkpoint_identity_missing")
    return [(member, AgentCard.model_validate_json(member.agent_card)) for member in native if member.agent_card]


async def retire_abandoned_teammate_approvals(state, team_spec, *,
                                             assert_cold_owner: Callable[[], None] | None = None) -> None:
    """Use the same member checkpoint and context boundary as SDK startup."""
    session_id, team_name = state.session_id, state.team_name
    witness = getattr(state, "cold_final_step", None)
    token = set_session_id(session_id)
    try:
        db = get_shared_db(team_spec.resolve_db_config())
        await db.initialize()
        team = await db.team.get_team(team_name)
        if team is None:
            if witness is not None:
                raise ValueError("team_permission_recovery_checkpoint_changed")
            # Core can stop a Leader before BuildTeam creates any teammate rows.
            _pending_create_leader(await _read_team_namespace(session_id, team_name), team_name)
            return
        cards = await _read_roster_cards(db, team_name, team, require_cards=True)
        counts = Counter(card.id for _, card in cards)
        parent = create_agent_team_session(session_id=session_id)
        await parent.pre_run()
        reconciled = None
        if witness is not None:
            if assert_cold_owner is None or witness.generation != state.generation:
                raise ValueError("team_permission_recovery_session_changed")
            reconciled = await _reconcile_final_step(state, witness, cards, counts, parent, db,
                                                    team.leader_member_name, assert_cold_owner)
        for member, card in cards:
            # SDK stores the leader's roster row as a teammate in autonomous Teams.
            if member.role != TeamRole.TEAMMATE or member.member_name == team.leader_member_name:
                continue
            if (member.member_name, card.id) == reconciled:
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
            await _discard_checkpoint(child, session_id, assert_cold_owner=assert_cold_owner,
                                      cold_state=state, member_name=member.member_name)
            logger.info("Retired abandoned Team member Smart approval batch")
    finally:
        reset_session_id(token)


async def _discard_checkpoint(child, session_id: str, *, assert_owner=None, prepare_commit=None,
                              assert_cold_owner: Callable[[], None] | None = None,
                              cold_state: TeamSmartPermissionSession | None = None, member_name: str = "") -> None:
    engine = ContextEngine()
    for context_id in child.get_state("context") or ():
        await engine.create_context(session=child, context_id=context_id)
        if assert_owner is not None:
            assert_owner()
    context = engine.get_context(session_id=session_id)
    if context is None:
        raise ValueError("team_permission_recovery_context_unavailable")
    wrapper = SimpleNamespace(loop_session=child, _loop_session=child,
                              react_agent=SimpleNamespace(context_engine=engine))
    partial = False
    if prepare_commit is None:
        partial = unanswered_permission_batch(wrapper, session_id, session_id) is None
        if (partial and assert_cold_owner is None) or any(
            getattr(message, "tool_call_id", None) in child.get_state(INTERRUPTION_KEY).interrupted_tools
            for message in context.get_messages() or ()
        ):
            raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    reference = child.get_state(SNAPSHOT_KEY)
    if reference:
        snapshot = await asyncio.to_thread(load_checkpoint_snapshot, session_id, reference, child.get_state("context"))
        if assert_owner is not None:
            assert_owner()
        if snapshot is None:
            raise ValueError("team_permission_recovery_context_unavailable")
        bind_checkpoint_boundary(context, snapshot, snapshot.cursor)
    if partial:
        await _retire_partially_completed_batch(
            wrapper, context, session_id, assert_cold_owner, cold_state, member_name,
        )
        return
    await discard_restored_permission_batch(wrapper, session_id, session_id)
    if prepare_commit is None:
        saved = await commit_context(context_engine=engine, session=child)
    else:
        assert_owner()
        saved = await commit_context(context_engine=engine, session=child,
                                            finish_agent_steps=True, prepare_commit=prepare_commit)
        assert_owner()
    if not saved:
        raise ValueError("team_permission_recovery_checkpoint_unavailable")


def _completed_batch_tail(interruption, messages: list, session_id: str) -> list:
    """Prove that every sibling outside the pending subset already has a result."""
    calls = list(interruption.ai_message.tool_calls or ())
    by_id = {call.id: call for call in calls}
    pending = set(interruption.interrupted_tools)
    if not pending or not pending < by_id.keys():
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    if len(by_id) != len(calls) or any(not call_id for call_id in by_id):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    try:
        for call, key in _permission_entries(interruption):
            original = by_id[call.id]
            if (key.tool_call_id != call.id or key.root_session_id != session_id
                    or key.execution_session_id != session_id):
                raise ValueError("permission_continuation_identity_mismatch")
            if (call.name != original.name
                    or extract_call_goal(call.arguments)[1] != extract_call_goal(original.arguments)[1]):
                raise ValueError("permission_continuation_identity_mismatch")
    except ValueError as exc:
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch") from exc

    matching = []
    for index, message in enumerate(messages):
        tool_calls = getattr(message, "tool_calls", ()) or ()
        if any(call.id in by_id for call in tool_calls):
            matching.append(index)
    if len(matching) != 1:
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    index = matching[0]
    assistant, *results = messages[index:]
    completed = by_id.keys() - pending
    if (assistant.role != "assistant" or not _same_restored_tool_calls(calls, assistant.tool_calls)
            or len(results) != len(completed)):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    if (not all(isinstance(result, ToolMessage) for result in results)
            or {result.tool_call_id for result in results} != completed
            or any(getattr(message, "tool_call_id", None) in by_id for message in messages[:index])):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    return messages[index:]


async def _retire_partially_completed_batch(wrapper, context, session_id: str,
                                            assert_owner: Callable[[], None], cold_state: TeamSmartPermissionSession,
                                            member_name: str) -> None:
    child = wrapper.loop_session
    interruption = child.get_state(INTERRUPTION_KEY)
    preserved = _completed_batch_tail(interruption, list(context.get_messages() or ()), session_id)
    pending = set(interruption.interrupted_tools)
    agent_id = child.get_agent_id()

    # A writer can retain an earlier step baseline after an uncertain save.
    # Compare with the persistent checkpoint before mutating the restored Session.
    durable = await _read_member_state(session_id, agent_id)
    assert_owner()
    if _boundary(durable) != _boundary(_state_values(child)):
        raise ValueError("team_permission_recovery_checkpoint_changed")
    if not await discard_pending_permission_interrupt_for_target(wrapper, session_id, session_id):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")

    witness = None

    def prepare_commit() -> None:
        nonlocal witness
        assert_owner()
        messages = child.get_state("context")[context.context_id()]["messages"]
        tail = messages[-(len(preserved) + len(pending)):]
        cancelled = tail[len(preserved):]
        if (tail[:len(preserved)] != preserved or len(cancelled) != len(pending)
                or {m.tool_call_id for m in cancelled
                    if isinstance(m, ToolMessage) and m.content == _SUPERSEDED} != pending):
            raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
        if witness is None:
            writer = _member_writer(child)
            if isinstance(writer, PersistenceCheckpointer):
                key = (session_id, agent_id)
                track = writer._step_storage._tracks.get(key)  # pylint: disable=protected-access
                if track is not None and track.baseline is not None and track.last_kind != "final":
                    prepared = build_step_snapshot(child._inner.state().get_state())  # pylint: disable=protected-access
                    witness = _ColdFinalStep(member_name, key, cold_state.generation, writer, track, track.baseline,
                                             track.next_seq, track.last_kind, prepared, frozenset(pending))

    try:
        saved = await commit_context(context_engine=wrapper.react_agent.context_engine, session=child,
                                            finish_agent_steps=True, prepare_commit=prepare_commit)
    except BaseException:
        if witness is not None and cold_state.recover_checkpoints and witness.writer_is_unchanged():
            cold_state.cold_final_step = witness
        raise
    if not saved:
        raise ValueError("team_permission_recovery_checkpoint_unavailable")
    durable = await _read_member_state(session_id, agent_id)
    assert_owner()
    if durable.get(INTERRUPTION_KEY) is not None or _boundary(durable) != _boundary(_state_values(child)):
        raise ValueError("team_permission_recovery_checkpoint_unconfirmed")


def _digest(value: Any) -> str:
    def encode(item: Any) -> Any:
        dump = getattr(item, "model_dump", None)
        if callable(dump):
            return dump(mode="json")
        raise TypeError("unsupported permission checkpoint value")

    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=encode)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _checkpoint_reader(*, allow_memory: bool = False, readonly: bool = False):
    """Read the effective store with fresh native storage/step readers."""
    writer = CheckpointerFactory.get_checkpointer()
    delegate = writer.delegate if isinstance(writer, ContextCheckpointer) else writer
    if isinstance(delegate, PersistenceCheckpointer):
        # A new checkpointer has no writer _tracks baseline. KV reads create
        # fresh SQL sessions against the exact effective backend, not a guessed
        # path. Reusing the store avoids new engines, registration and DDL.
        store = delegate._kv_store  # pylint: disable=protected-access
        if readonly:
            # SDK step recovery may truncate malformed records. Give preflight
            # only the read operations so it cannot repair or delete state.
            store = SimpleNamespace(
                pipeline=store.pipeline, get_by_prefix=store.get_by_prefix, mget=store.mget,
            )
        return PersistenceCheckpointer(store)
    if allow_memory and isinstance(delegate, InMemoryCheckpointer):
        # Ordinary startup may prove absence in its actual in-memory Team
        # store. Cutover writes still require independent persistent readback.
        return delegate
    raise ValueError("team_permission_recovery_persistent_reader_required")


async def _read_member_state(session_id: str, agent_id: str, *, allow_memory: bool = False,
                             readonly: bool = False) -> dict[str, Any]:
    reader = _checkpoint_reader(allow_memory=allow_memory, readonly=readonly)
    native = await _replay_member(reader, session_id, agent_id, readonly=readonly)
    return deepcopy(native.state().get_global(None))


async def _replay_member(reader, session_id: str, agent_id: str, *, readonly: bool = False):
    from openjiuwen.core.session import Config
    from openjiuwen.core.session.internal.agent import AgentSession

    native = AgentSession(session_id=session_id, config=Config(), checkpointer=reader,
                          card=AgentCard(id=agent_id, name=agent_id))
    if readonly and isinstance(reader, PersistenceCheckpointer):
        storage = reader._agent_storage  # pylint: disable=protected-access
        keys = storage._build_state_keys(session_id, agent_id)  # pylint: disable=protected-access
        dump_type, blob = await reader._kv_store.mget(list(keys))  # pylint: disable=protected-access
        if (dump_type is not None or blob is not None) and not isinstance(
            storage._deserialize_state(dump_type, blob), Mapping,  # pylint: disable=protected-access
        ):
            raise ValueError("team_permission_recovery_member_checkpoint_invalid")
    await reader.pre_agent_execute(native, None)
    return native


async def _reconcile_final_step(state, witness, cards, counts, parent, db, leader_name,
                                assert_owner) -> tuple[str, str] | None:
    session_id, agent_id = witness.key
    changed = "team_permission_recovery_checkpoint_changed"
    matches = [(member, card) for member, card in cards if member.member_name == witness.member_name]
    if len(matches) != 1 or session_id != state.session_id or counts[agent_id] != 1:
        raise ValueError(changed)
    member, card = matches[0]
    if card.id != agent_id or member.role != TeamRole.TEAMMATE or member.member_name == leader_name:
        raise ValueError(changed)
    child = parent.create_agent_session(card=card, member_name=member.member_name, share_stream_writer=False)
    assert_owner()
    if _member_writer(child) is not witness.writer or not witness.writer_is_unchanged():
        raise ValueError(changed)
    reader = _checkpoint_reader(readonly=True)
    native = await _replay_member(reader, session_id, agent_id, readonly=True)
    track = reader._step_storage._tracks.get(witness.key)  # pylint: disable=protected-access
    assert_owner()
    if track is None or not witness.writer_is_unchanged():
        raise ValueError(changed)
    replayed = restore_full_state(track.baseline)
    if track.next_seq == witness.sequence and track.last_kind == witness.last_kind:
        if replayed != restore_full_state(witness.baseline):
            raise ValueError(changed)
        state.cold_final_step = None
        return None
    if track.next_seq != witness.sequence + 1 or track.last_kind != "final" or track.status != "idle":
        raise ValueError(changed)
    persisted = native.state().get_global(None)
    if track.resume is not None or persisted.get(INTERRUPTION_KEY) is not None:
        raise ValueError(changed)
    if replayed != restore_full_state(witness.prepared):
        raise ValueError(changed)
    snapshot = await asyncio.to_thread(
        load_checkpoint_snapshot, session_id, persisted.get(SNAPSHOT_KEY), persisted.get("context"),
    )
    delivered = await _delivered_answers(db, state.team_name, member.member_name, leader_name)
    scope = state.members.get(card.id)
    live = scope.queue.snapshot_scope(root_session_id=session_id) if scope is not None else ()
    assert_owner()
    if snapshot is None or not witness.writer_is_unchanged() or witness.pending & delivered:
        raise ValueError(changed)
    if any(key.tool_call_id in witness.pending for key in live):
        raise ValueError(changed)
    witness.writer._step_storage._tracks[witness.key] = track  # pylint: disable=protected-access
    state.cold_final_step = None
    return member.member_name, agent_id


async def _read_team_state(session_id: str, *, readonly: bool = False) -> dict[str, Any]:
    from openjiuwen.core.session import Config

    reader = _checkpoint_reader(allow_memory=True, readonly=readonly)
    native = NativeTeamSession(session_id=session_id, team_id="agent_team", config=Config(), checkpointer=reader)
    await reader.pre_agent_team_execute(native, None)
    return deepcopy(native.state().get_global(None))


def _pending_create_leader(namespace: Mapping[str, Any], team_name: str) -> tuple[str, AgentCard]:
    """Resolve only Core's persisted, not-yet-built leader checkpoint."""
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        TEAM_DB_STATE_PENDING_CREATE,
    )

    context = namespace.get("context") or {}
    spec = namespace.get("spec") or {}
    member_name = context.get("member_name")
    if (namespace.get(TEAM_DB_STATE_KEY) != TEAM_DB_STATE_PENDING_CREATE
            or context.get("role") != TeamRole.LEADER.value
            or spec.get("team_name") != team_name):
        raise ValueError("team_permission_recovery_team_unavailable")
    if not isinstance(member_name, str) or not member_name:
        raise ValueError("team_permission_recovery_team_unavailable")
    # Match recover_from_session: the persisted role spec's card wins, then
    # the Team/member fallback. Configurator uses this card for the native.
    leader_spec = (spec.get("agents") or {}).get("leader")
    if not isinstance(leader_spec, dict):
        raise ValueError(  # noqa: TRY004 - Invalid persisted checkpoint.
            "team_permission_recovery_checkpoint_identity_missing",
        )
    card = (AgentCard.model_validate(leader_spec["card"]) if leader_spec.get("card")
            else AgentCard(id=f"{team_name}_{member_name}", name=member_name))
    return member_name, card


async def _read_team_namespace(session_id: str, team_name: str, *, readonly: bool = False) -> dict[str, Any]:
    from openjiuwen.agent_teams.runtime.metadata import read_team_namespace

    values = await _read_team_state(session_id, readonly=True) if readonly else await _read_team_state(session_id)
    return read_team_namespace(SimpleNamespace(get_state=lambda key: values.get(key)), team_name) or {}


async def read_team_permission_cutover(session_id: str, team_name: str) -> dict[str, Any] | None:
    """Return a durable capsule for startup gating; never release quarantine."""
    capsule = (await _read_team_state(session_id)).get(CUTOVER_KEY)
    return _validate_cutover_capsule(capsule, session_id, team_name)


def _validate_cutover_capsule(capsule: Any, session_id: str, team_name: str) -> dict[str, Any] | None:
    if capsule is None:
        return None
    if (not isinstance(capsule, dict) or capsule.get("version") != 1
            or capsule.get("session_id") != session_id):
        raise ValueError("team_permission_recovery_manifest_invalid")
    if capsule.get("team_name") != team_name:
        if capsule.get("phase") == "completed":
            return None
        raise ValueError("team_permission_recovery_manifest_invalid")
    if not all(isinstance(capsule.get(key), str) and capsule[key] for key in ("cutover_id", "leader_name")):
        raise ValueError("team_permission_recovery_manifest_invalid")
    members = capsule.get("members")
    if not isinstance(members, list) or not members or capsule.get("phase") not in {"prepared", "completed"}:
        raise ValueError("team_permission_recovery_manifest_invalid")
    for member in members:
        if (not isinstance(member, dict) or not all(isinstance(member.get(key), str) and member[key]
                for key in ("member_id", "member_name", "checkpoint_agent_id", "before_digest"))):
            raise ValueError("team_permission_recovery_manifest_invalid")
        if not isinstance(member.get("keys"), list) or not member["keys"] or not isinstance(member.get("mail"), list):
            raise ValueError("team_permission_recovery_manifest_invalid")
        for key in member["keys"]:
            ToolInvocationKeyV1.from_wire(key)
        if any(not isinstance(row, dict) or not all(isinstance(row.get(key), str) and row[key]
                   for key in ("row_id", "digest")) for row in member["mail"]):
            raise ValueError("team_permission_recovery_manifest_invalid")
    if len({member["member_id"] for member in members}) != len(members):
        raise ValueError("team_permission_recovery_manifest_invalid")
    return capsule


def _boundary(values: Mapping[str, Any]) -> str:
    return _digest({"interruption": values.get(INTERRUPTION_KEY), "context": values.get("context"),
                    "snapshot": values.get(SNAPSHOT_KEY)})


def _state_values(child: Any) -> dict[str, Any]:
    return {key: child.get_state(key) for key in (INTERRUPTION_KEY, "context", SNAPSHOT_KEY, PROOF_KEY)}


def _validate_batch(values: Mapping[str, Any], session_id: str, member_id: str,
                    keys: Sequence[ToolInvocationKeyV1]) -> None:
    interruption = values.get(INTERRUPTION_KEY)
    if not _is_retirable_batch(interruption, member_id):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
    actual = []
    for call_id, entry in interruption.interrupted_tools.items():
        request = entry.interrupt_requests[call_id]
        key = ToolInvocationKeyV1.from_wire(request.metadata["tool_invocation_key"])
        if key.root_session_id != session_id or key.execution_session_id != session_id or key.tool_call_id != call_id:
            raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")
        actual.append(key)
    wrapper = SimpleNamespace(_loop_session=SimpleNamespace(get_state=lambda key: values.get(key)))
    if (unanswered_permission_batch(wrapper, session_id, session_id) is None
            or len(actual) != len(keys) or set(actual) != set(keys)):
        raise ValueError("team_permission_recovery_mixed_or_unmatched_batch")


def _pending_prebuild_leader_batch(
    state: TeamSmartPermissionSession, entry: Any,
) -> tuple[Any, tuple[ToolInvocationKeyV1, ...], str] | None:
    if not state.active or state.cutover_members or state.context is None:
        return None
    roster_ready = not state.paused_handles and len(state.members) == 1
    if not roster_ready or entry.current_session_id != state.session_id or entry.state != "running":
        return None
    scope = next(iter(state.members.values()))
    spawn = entry.agent.spawn_manager
    leader_available = scope.role == "leader" and not scope.dispatch.lock.locked() and scope.dispatch.handoff is None
    if not leader_available or spawn.spawned_handles or not team_spawn_tasks_drained(spawn):
        return None
    keys = scope.queue.snapshot_scope(root_session_id=state.session_id)
    cards = (
        scope.queue.get(key) if key.request_id == state.context.request_id else None
        for key in keys
    )
    if not keys or any(card is None or card.state != "pending" for card in cards):
        return None
    loop_session = scope.agent.loop_session
    if loop_session.get_session_id() != state.session_id:
        return None
    interruption = loop_session.get_state(INTERRUPTION_KEY)
    _validate_batch({INTERRUPTION_KEY: interruption}, state.session_id, scope.member_id, keys)
    return scope, keys, _digest(interruption)


async def freeze_prebuild_leader_approval(
    state: TeamSmartPermissionSession, entry: Any, *, current: Callable[[], Awaitable[bool]],
) -> None:
    """Freeze a wholly unanswered Leader batch while the original Stop still owns it."""
    try:
        initial = _pending_prebuild_leader_batch(state, entry)
        if initial is None:
            return
        scope, keys, digest = initial
        token = set_session_id(state.session_id)
        try:
            if await scope.backend.db.team.get_team(state.team_name) is not None:
                return
            namespace = await _read_team_namespace(state.session_id, state.team_name)
            member_name, card = _pending_create_leader(namespace, state.team_name)
        finally:
            reset_session_id(token)
        if not await current():
            return
        latest = _pending_prebuild_leader_batch(state, entry)
        if latest is None or latest[0] is not scope or latest[1:] != (keys, digest):
            return
        if (scope.member_id != card.id or scope.member_name != member_name
                or scope.agent.loop_session.get_agent_id() != card.id):
            return
    except (AttributeError, KeyError, OSError, RuntimeError, SQLAlchemyError, TypeError, ValueError):
        # An unverified boundary must not turn a normal Stop into retirement.
        logger.debug("Could not verify the unanswered pre-build Leader batch", exc_info=True)
        return
    state.freeze_cutover_member(scope)


def _mail_digest(mail: Any) -> str:
    return _digest({"team_name": mail.team_name, "from": mail.from_member_name,
                    "to": mail.to_member_name, "protocol": mail.protocol,
                    "broadcast": mail.broadcast, "content": mail.content})


async def _batch_mail(db: Any, team_name: str, member_name: str,
                      leader_name: str, keys: Sequence[ToolInvocationKeyV1]) -> list[Any]:
    from openjiuwen.agent_teams.tools.message_manager import (
        parse_approval_message,
        validate_approval_payload,
    )

    call_ids = {key.tool_call_id for key in keys}
    rows = await db.message.get_messages(team_name, member_name, unread_only=False, from_member_name=leader_name)
    matches = []
    for row in rows:
        payload = parse_approval_message(row)
        approval = validate_approval_payload(payload) if payload is not None else None
        if approval is None or approval["tool_call_id"] not in call_ids or row.team_name != team_name:
            continue
        if row.to_member_name != member_name or row.from_member_name != leader_name or row.broadcast:
            continue
        matches.append(row)
    return matches


async def _save_capsule(capsule: dict[str, Any], assert_owner: Callable[[], None]) -> None:
    parent = create_agent_team_session(session_id=capsule["session_id"])
    await parent.pre_run()
    assert_owner()
    current = parent.get_state(CUTOVER_KEY)
    if current is not None:
        if (not isinstance(current, dict)
                or (current.get("cutover_id") != capsule["cutover_id"] and current.get("phase") != "completed")):
            raise ValueError("team_permission_recovery_owner_changed")
    # Native state updates merge mappings; replace this finite capsule outright.
    parent.update_state({CUTOVER_KEY: None})
    parent.update_state({CUTOVER_KEY: deepcopy(capsule)})
    await parent.commit()
    assert_owner()
    saved = await read_team_permission_cutover(capsule["session_id"], capsule["team_name"])
    assert_owner()
    if saved != capsule:
        raise ValueError("team_permission_recovery_manifest_unconfirmed")


async def _freeze_cutover(session_id: str, team_name: str, team_spec: Any,
                          batches: MemberBatches, cutover_id: str,
                          assert_owner: Callable[[], None]) -> dict[str, Any]:
    db = get_shared_db(team_spec.resolve_db_config())
    await db.initialize()
    assert_owner()
    team = await db.team.get_team(team_name)
    assert_owner()
    if team is None:
        namespace = await _read_team_namespace(session_id, team_name)
        assert_owner()
        leader_name, leader_card = _pending_create_leader(namespace, team_name)
        if set(batches) != {leader_card.id} or batches[leader_card.id][0] != leader_card.id:
            raise ValueError("team_permission_recovery_checkpoint_identity_missing")
        names = {leader_card.id: leader_name}
    else:
        leader_name = team.leader_member_name
        cards = await _read_roster_cards(db, team_name, team, assert_owner=assert_owner)
        if len({card.id for _, card in cards}) != len(cards):
            raise ValueError("team_permission_recovery_member_unavailable")
        names = {card.id: member.member_name for member, card in cards}
    members = []
    for member_id, (agent_id, keys) in batches.items():
        member_name = names.get(member_id)
        if not member_name:
            raise ValueError("team_permission_recovery_member_unavailable")
        values = await _read_member_state(session_id, agent_id)
        assert_owner()
        _validate_batch(values, session_id, member_id, keys)
        rows = []
        if member_name != leader_name:
            rows = await _batch_mail(db, team_name, member_name, leader_name, keys)
            assert_owner()
        members.append({"member_id": member_id, "member_name": member_name,
                        "checkpoint_agent_id": agent_id, "keys": [key.to_wire() for key in keys],
                        "before_digest": _boundary(values),
                        "mail": [{"row_id": row.message_id, "digest": _mail_digest(row)} for row in rows]})
    capsule = {"version": 1, "cutover_id": cutover_id, "session_id": session_id, "team_name": team_name,
               "leader_name": leader_name, "phase": "prepared", "members": members}
    if len(json.dumps(capsule).encode()) > 16 * 1024 * 1024:
        raise ValueError("team_permission_recovery_manifest_too_large")
    await _save_capsule(capsule, assert_owner)
    return capsule


async def _verify_cleaned(capsule: Mapping[str, Any], member: Mapping[str, Any],
                           values: Mapping[str, Any]) -> bool:
    proof = values.get(PROOF_KEY)
    if proof is None:
        return False
    expected = {"version": 1, "cutover_id": capsule["cutover_id"], "session_id": capsule["session_id"],
                "team_name": capsule["team_name"], "member_digest": _digest(member), "phase": "cleaned"}
    if not isinstance(proof, dict) or any(proof.get(key) != value for key, value in expected.items()):
        # A completed earlier operation is harmless only while the exact new
        # interruption still exists; the caller must verify its frozen boundary.
        return False
    if (values.get(INTERRUPTION_KEY) is not None
            or proof.get("context_digest") != _digest(values.get("context"))
            or proof.get("snapshot") != values.get(SNAPSHOT_KEY)):
        raise ValueError("team_permission_recovery_proof_invalid")
    snapshot = await asyncio.to_thread(
        load_checkpoint_snapshot, capsule["session_id"], proof["snapshot"], values.get("context"),
    )
    if snapshot is None or _digest(snapshot.contexts) != proof["context_digest"]:
        raise ValueError("team_permission_recovery_proof_invalid")
    # Validate the terminal assistant/tool tail independently, including the
    # actual synthetic result. Historical reuse of a call id is not a receipt.
    call_ids = {key["tool_call_id"] for key in member["keys"]}
    for state in snapshot.contexts.values():
        tail = state.get("messages", ())[-(len(call_ids) + 1):]
        if len(tail) != len(call_ids) + 1:
            continue
        assistant, *results = tail
        calls = getattr(assistant, "tool_calls", None) or ()
        if len(calls) != len(call_ids) or {call.id for call in calls} != call_ids:
            continue
        if {getattr(result, "tool_call_id", None) for result in results
                if getattr(result, "role", None) == "tool" and result.content == _SUPERSEDED} == call_ids:
            return True
    raise ValueError("team_permission_recovery_proof_invalid")


async def _clean_member(capsule: dict[str, Any], member: dict[str, Any], assert_owner: Callable[[], None]) -> None:
    session_id, agent_id = capsule["session_id"], member["checkpoint_agent_id"]
    values = await _read_member_state(session_id, agent_id)
    assert_owner()
    if await _verify_cleaned(capsule, member, values):
        assert_owner()
        return
    assert_owner()
    if _boundary(values) != member["before_digest"]:
        raise ValueError("team_permission_recovery_checkpoint_changed")
    keys = tuple(ToolInvocationKeyV1.from_wire(key) for key in member["keys"])
    _validate_batch(values, session_id, member["member_id"], keys)
    child = create_agent_session(session_id=session_id, card=AgentCard(id=agent_id, name=agent_id))
    await child.pre_run()
    assert_owner()
    if _boundary(_state_values(child)) != member["before_digest"]:
        raise ValueError("team_permission_recovery_checkpoint_changed")

    def prepare_commit() -> None:
        assert_owner()
        proof = {
            "version": 1, "cutover_id": capsule["cutover_id"], "session_id": session_id,
            "team_name": capsule["team_name"], "member_digest": _digest(member), "phase": "cleaned",
            "context_digest": _digest(child.get_state("context")),
            "snapshot": deepcopy(child.get_state(SNAPSHOT_KEY)),
        }
        child.update_state({PROOF_KEY: None})
        child.update_state({PROOF_KEY: proof})

    await _discard_checkpoint(child, session_id, assert_owner=assert_owner, prepare_commit=prepare_commit)
    values = await _read_member_state(session_id, agent_id)
    assert_owner()
    if not await _verify_cleaned(capsule, member, values):
        raise ValueError("team_permission_recovery_checkpoint_unconfirmed")
    assert_owner()


def _validate_cutover_batches(session_id: str, cutover_id: str, batches: MemberBatches) -> None:
    agents = [agent_id for agent_id, _ in batches.values()]
    if any(not isinstance(agent_id, str) or not agent_id for agent_id in agents):
        raise ValueError("team_permission_recovery_checkpoint_identity_missing")
    if not cutover_id or not batches or len(set(agents)) != len(agents):
        raise ValueError("team_permission_recovery_manifest_invalid")
    all_keys = [key for _, keys in batches.values() for key in keys]
    if any(not isinstance(key, ToolInvocationKeyV1) for key in all_keys):
        raise ValueError("team_permission_recovery_manifest_invalid")
    if any(not keys for _, keys in batches.values()) or len(set(all_keys)) != len(all_keys):
        raise ValueError("team_permission_recovery_manifest_invalid")
    if (any(key.root_session_id != session_id or key.execution_session_id != session_id for key in all_keys)
            or len({key.invocation_id for key in all_keys}) != len(all_keys)):
        raise ValueError("team_permission_recovery_manifest_invalid")


async def complete_team_permission_cutover(*, session_id: str, team_name: str, team_spec: Any,
                                           batches: MemberBatches, cutover_id: str,
                                           assert_owner: Callable[[], None]) -> dict[str, Any]:
    """Persist exact stopped-batch retirement; caller owns teardown and queues.

    The caller holds startup/lifecycle ownership and has drained the original
    protected delivery tasks, producer, consumers, and captured member handles.
    Cold callers must separately prove there is no live original runtime.
    """
    assert_owner()
    _validate_cutover_batches(session_id, cutover_id, batches)
    token = set_session_id(session_id)
    try:
        capsule = await read_team_permission_cutover(session_id, team_name)
        assert_owner()
        if capsule is None or (capsule["cutover_id"] != cutover_id and capsule["phase"] == "completed"):
            capsule = await _freeze_cutover(session_id, team_name, team_spec, batches, cutover_id, assert_owner)
        expected = {member_id: (agent_id, set(keys)) for member_id, (agent_id, keys) in batches.items()}
        actual = {member["member_id"]: (member["checkpoint_agent_id"],
                                      {ToolInvocationKeyV1.from_wire(key) for key in member["keys"]})
                  for member in capsule["members"]}
        if capsule["cutover_id"] != cutover_id or actual != expected:
            raise ValueError("team_permission_recovery_owner_changed")
        for member in capsule["members"]:
            await _clean_member(capsule, member, assert_owner)
            assert_owner()
        db = get_shared_db(team_spec.resolve_db_config())
        await db.initialize()
        assert_owner()
        for member in capsule["members"]:
            if member["member_name"] == capsule["leader_name"]:
                if member["mail"]:
                    raise ValueError("team_permission_recovery_manifest_invalid")
                continue
            keys = tuple(ToolInvocationKeyV1.from_wire(key) for key in member["keys"])
            rows = await _batch_mail(db, team_name, member["member_name"], capsule["leader_name"], keys)
            assert_owner()
            frozen = {item["row_id"]: item["digest"] for item in member["mail"]}
            if {row.message_id: _mail_digest(row) for row in rows} != frozen:
                raise ValueError("team_permission_recovery_mail_changed")
            for row in rows:
                if not row.is_read:
                    marked = await db.message.mark_message_read(row.message_id, member["member_name"])
                    assert_owner()
                    if not marked:
                        raise ValueError("team_permission_recovery_mail_unconfirmed")
            rows = await _batch_mail(db, team_name, member["member_name"], capsule["leader_name"], keys)
            assert_owner()
            if ({row.message_id: _mail_digest(row) for row in rows} != frozen
                    or any(not row.is_read for row in rows)):
                raise ValueError("team_permission_recovery_mail_unconfirmed")
        if capsule["phase"] != "completed":
            capsule = {**capsule, "phase": "completed"}
            await _save_capsule(capsule, assert_owner)
        return capsule
    finally:
        reset_session_id(token)


async def assert_no_smart_interruption_for_ordinary_start(session_id: str, team_name: str, team_spec: Any) -> None:
    """Do not drop Smart guards over a pre-manifest or newer old interruption.

    This read-only gate is restricted to ordinary recovery of a persisted Smart
    Team. It never creates cleanup ownership or upgrades a historical answer.
    """
    extras = getattr(getattr(team_spec, "build_context", None), "extras", {}) or {}
    if (extras.get("swarm.team_smart_permission_session") is not None
            or "swarm.team_ordinary_approval_specs" not in extras):
        return
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION

    namespace = await _read_team_namespace(session_id, team_name)
    stored_spec = namespace.get("spec") or {}
    stored_agents = stored_spec.get("agents") or {}
    leader_spec = stored_agents.get("leader") or {}
    if not any(rail.get("type") == TEAM_PERMISSION and (rail.get("params") or {}).get("team_smart") is True
               for rail in leader_spec.get("rails") or ()):
        return
    token = set_session_id(session_id)
    try:
        db = get_shared_db(team_spec.resolve_db_config())
        await db.initialize()
        await _assert_ordinary_roster_clear(db, session_id, team_name, namespace, leader_spec)
    finally:
        reset_session_id(token)


async def _assert_ordinary_roster_clear(
    db, session_id: str, team_name: str, namespace, leader_spec, *, readonly: bool = False,
) -> None:
    """Verify the original roster and current member interruptions without retiring anything."""
    team = await db.team.get_team(team_name) if db is not None else None
    if team is None:
        _, leader_card = _pending_create_leader(namespace, team_name)
        cards = [leader_card]
    else:
        roster_cards = await _read_roster_cards(db, team_name, team, require_all=True)
        if len({card.id for _, card in roster_cards}) != len(roster_cards):
            raise ValueError("team_permission_recovery_checkpoint_identity_missing")
        leaders = [card for member, card in roster_cards if member.member_name == team.leader_member_name]
        leader_card = leader_spec.get("card")
        expected_leader_id = (AgentCard.model_validate(leader_card).id if leader_card
                              else f"{team_name}_{team.leader_member_name}")
        if len(leaders) != 1 or leaders[0].id != expected_leader_id:
            raise ValueError("team_permission_recovery_checkpoint_identity_missing")
        cards = [card for _, card in roster_cards]
    for card in cards:
        state = await _read_member_state(session_id, card.id, allow_memory=True, readonly=readonly)
        interruption = state.get(INTERRUPTION_KEY)
        if interruption is None:
            continue
        entries = getattr(interruption, "interrupted_tools", None)
        if not isinstance(entries, Mapping):
            raise ValueError(  # noqa: TRY004 - Invalid persisted checkpoint.
                "team_permission_recovery_checkpoint_identity_missing",
            )
        for entry in entries.values():
            requests = getattr(entry, "interrupt_requests", None)
            if not isinstance(requests, Mapping):
                raise ValueError(  # noqa: TRY004 - Invalid persisted checkpoint.
                    "team_permission_recovery_checkpoint_identity_missing",
                )
            if any(getattr(request, "interrupt_owner", None) == _OWNER for request in requests.values()):
                raise ValueError("team_permission_recovery_uncleared_smart_interruption")
