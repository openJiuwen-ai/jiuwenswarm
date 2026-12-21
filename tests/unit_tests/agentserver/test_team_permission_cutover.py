# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fence uncertain approval delivery before restoring a Team continuation."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest

from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionQueue,
    RootPermissionQueueError,
)
from jiuwenswarm.agents.harness.team import team_manager as manager_module
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
    TeamSmartPermissionSession,
)
from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.runtime.agent_adapter import (
    team_helpers,
    team_permission_recovery,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_dispatch import (
    RootPermissionDispatch,
)
from tests.unit_tests.agentserver.permissions.test_round_state_persistence import (
    sqlite_checkpoint,  # noqa: F401
)


def _host(role="teammate", *, batch=None, loop_session=None, team_name="cutover-team", db=None, prebuild=False):
    from openjiuwen.core.foundation.llm import ToolCall

    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        RootDecisionContext,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    member_id = "original-member"
    if batch is None:
        sid = "cutover-" + uuid4().hex
        call = ToolCall(id="inert-call", type="function", name="cutover_probe", arguments="{}")
        key = ToolInvocationKeyV1("tiv_" + uuid4().hex, sid, "original", "agent", sid, call.id)
        batch = _smart_batch(member_id, [call], [key])
    entries = list(batch.interrupted_tools.values())
    requests = [entry.interrupt_requests[entry.tool_call.id] for entry in entries]
    keys = tuple(ToolInvocationKeyV1.from_wire(request.metadata["tool_invocation_key"]) for request in requests)
    sid, member_id = keys[0].root_session_id, requests[0].metadata["team_member_id"]
    state = TeamSmartPermissionSession(sid, 1, team_name=team_name)
    if prebuild:
        state.context = RootDecisionContext(sid, keys[0].request_id, "web", ())
    ids = iter(key.invocation_id for key in keys)
    queue = RootPermissionQueue(id_factory=lambda: next(ids))
    for entry, request, key in zip(entries, requests, keys, strict=True):
        card = queue.begin(root_session_id=sid, request_id=key.request_id, execution_session_id=sid,
                           tool_call_id=key.tool_call_id, tool_name=entry.tool_call.name)
        assert card.key == key
        queue.mark_pending(key, request=request, auto_manual=True, root_context=None)
    queue.reconcile({"result_type": "interrupt", "interrupt_ids": [key.tool_call_id for key in keys],
                     "state": [{"id": key.tool_call_id, "value": request}
                               for key, request in zip(keys, requests, strict=True)]}, root_session_id=sid)
    card = queue.get(keys[0])
    loop = loop_session or SimpleNamespace(get_session_id=lambda: sid, get_state=lambda _key: batch,
                                          get_agent_id=lambda: member_id if prebuild else "original-checkpoint-agent")
    scope = SimpleNamespace(
        session=state, member_id=member_id, member_name="leader" if loop_session else "member",
        role=role, queue=queue, dispatch=RootPermissionDispatch(queue), agent=SimpleNamespace(loop_session=loop),
        claimed=asyncio.Event(), wrappers=(), check_card=Mock(), check=Mock(), call_bindings={}, resume_extra=None,
    )
    state.members[member_id] = scope
    leader = scope
    if role != "leader":
        leader_queue = RootPermissionQueue()
        leader = SimpleNamespace(
            member_id="leader", member_name="leader", role="leader", queue=leader_queue,
            dispatch=RootPermissionDispatch(leader_queue), claimed=asyncio.Event(),
            backend=SimpleNamespace(approve_tool=AsyncMock()), call_bindings={}, resume_extra=None,
        )
        state.members[leader.member_id] = leader
    manager = TeamManager()
    manager.bind_generation(sid, 1)
    manager._smart_permission_sessions[sid] = state
    manager.interact = AsyncMock()
    incoming = InteractiveInput()
    incoming.update(card.key.invocation_id, {"approved": True, "auto_confirm": False, "feedback": ""})
    request = AgentRequest(
        session_id=sid, request_id="permission-answer", channel_id="web",
        params={"request_id": card.key.invocation_id, "answers": [{"selected_options": ["allow_once"]}]},
    )
    host = SimpleNamespace(sid=sid, state=state, scope=scope, leader=leader, manager=manager,
                           card=card, incoming=incoming, request=request, keys=keys, interruption=batch,
                           delivery=manager.interact if role == "leader" else leader.backend.approve_tool)
    if prebuild:
        scope.backend = SimpleNamespace(db=db or SimpleNamespace(
            team=SimpleNamespace(get_team=AsyncMock(return_value=None)),
        ))
        host.entry = SimpleNamespace(current_session_id=sid, state="running", agent=SimpleNamespace(
            spawn_manager=SimpleNamespace(spawned_handles={}, _spawning={}, recovery_tasks=(),
                                          _approval_recovery_attempts={}),
        ))
        host.current = AsyncMock(return_value=True)
    return host


async def _resume(h: SimpleNamespace) -> None:
    await team_helpers._resume_team_smart_permission(h.request, h.incoming, h.manager, h.state)


@pytest.fixture
def prebuild_leader(monkeypatch):
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        TEAM_DB_STATE_PENDING_CREATE,
    )
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    h = _host("leader", prebuild=True)
    namespace = {TEAM_DB_STATE_KEY: TEAM_DB_STATE_PENDING_CREATE,
                 "context": {"role": "leader", "member_name": h.scope.member_name},
                 "spec": {"team_name": h.state.team_name, "agents": {"leader": {
                     "card": AgentCard(id=h.scope.member_id, name=h.scope.member_name).model_dump(mode="json"),
                 }}}}
    monkeypatch.setattr(team_permission_recovery, "_read_team_namespace", AsyncMock(return_value=namespace))
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["inactive", "active_card", "resuming", "partial_batch", "handoff", "locked"])
async def test_prebuild_freeze_refuses_unsettled_or_incomplete_batch(prebuild_leader, fault):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.single_agent.interrupt.state import ToolInterruptEntry

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )
    from jiuwenswarm.server.runtime.agent_adapter.permission_dispatch import (
        RootPermissionDispatchHandoff,
    )

    h = prebuild_leader
    key = h.keys[0]
    if fault == "inactive":
        h.state.active = False
    elif fault in {"active_card", "resuming"}:
        h.scope.dispatch.prepare_resume({"query": h.incoming}, root_session_id=h.sid,
                                        loop_session=h.scope.agent.loop_session, client_tool_resume=False,
                                        addressed_card=key)
        if fault == "active_card":
            h.scope.queue.claim_answer_for_call(root_session_id=h.sid, execution_session_id=h.sid,
                                                tool_call_id=key.tool_call_id, tool_name=h.card.tool_name)
    elif fault == "partial_batch":
        other = ToolInvocationKeyV1("unlisted", h.sid, key.request_id, "agent", h.sid, "unlisted-inert-call")
        call = ToolCall(id=other.tool_call_id, type="function", name="cutover_probe", arguments="{}")
        request = InterruptRequest(interrupt_id="unlisted-interrupt", interrupt_kind="permission",
                                   interrupt_owner=team_permission_recovery._OWNER,
                                   metadata={"tool_invocation_key": other.to_wire(),
                                             "team_member_id": h.scope.member_id, "auto_permission_manual": True})
        h.interruption.ai_message.tool_calls.append(call)
        h.interruption.interrupted_tools[call.id] = ToolInterruptEntry(
            tool_call=call, paused_call=call, interrupt_requests={call.id: request},
        )
    elif fault == "handoff":
        h.scope.dispatch.handoff = RootPermissionDispatchHandoff(asyncio.Lock(), h.sid)
    else:
        await h.scope.dispatch.lock.acquire()
    try:
        await team_permission_recovery.freeze_prebuild_leader_approval(h.state, h.entry, current=h.current)
        assert not h.state.cutover_members and h.state.cutover_id is None
        h.scope.queue.raise_if_quarantined(h.sid)
    finally:
        if fault == "locked":
            h.scope.dispatch.lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["scope", "context", "native_arguments", "owner"])
async def test_prebuild_freeze_rechecks_identity_and_batch_after_async_reads(prebuild_leader, changed):
    from dataclasses import replace

    h = prebuild_leader

    async def current():
        if changed == "scope":
            h.state.members[h.scope.member_id] = SimpleNamespace(**vars(h.scope))
        elif changed == "context":
            h.state.context = replace(h.state.context, request_id="replacement-turn")
        elif changed == "native_arguments":
            h.interruption.interrupted_tools[h.keys[0].tool_call_id].tool_call.arguments = '{"changed": true}'
        return changed != "owner"

    await team_permission_recovery.freeze_prebuild_leader_approval(h.state, h.entry, current=current)
    assert not h.state.cutover_members and h.state.cutover_id is None
    h.scope.queue.raise_if_quarantined(h.sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("native_cutover", ["early_explicit"], indirect=True)
async def test_prebuild_freeze_keeps_original_native_checkpoint_whole_and_unanswered(native_cutover):
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    native = native_cutover
    parent = create_agent_team_session(session_id=native.sid)
    await parent.pre_run()
    child = parent.create_agent_session(card=native.leader_card, member_name="leader", share_stream_writer=False)
    await child.pre_run()
    before = await team_permission_recovery._read_member_state(native.sid, native.leader_card.id)
    h = _host("leader", batch=child.get_state(INTERRUPTION_KEY), loop_session=child,
              team_name=native.team, db=native.db, prebuild=True)
    await team_permission_recovery.freeze_prebuild_leader_approval(h.state, h.entry, current=h.current)
    record = h.state.cutover_members[h.scope.member_id]
    assert record.scope is h.scope and record.handoff is None
    assert record.keys == native.keys[native.leader_card.id]
    assert record.checkpoint_agent_id == native.leader_card.id
    assert all(h.scope.queue.get(key).state == "pending" for key in record.keys)
    assert await team_permission_recovery._read_member_state(native.sid, native.leader_card.id) == before
    assert await team_permission_recovery.read_team_permission_cutover(native.sid, native.team) is None
    native.mail.get_messages.assert_not_awaited()
    native.mail.mark_message_read.assert_not_awaited()
    h.current.assert_awaited_once()


@pytest.mark.asyncio
async def test_first_stop_freezes_new_leader_batch_and_still_captures_original_pause(prebuild_leader, monkeypatch):
    from openjiuwen.agent_teams.runtime.gate import InteractGate

    from tests.unit_tests.agentserver.test_team_smart_compatibility import (
        _install_pause_runner,
        _register_pause_producer,
    )

    h = prebuild_leader
    finish, exhausted, commit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    h.entry.interact_gate = InteractGate()
    producer = _register_pause_producer(h.manager, h.state, h.entry, finish, exhausted, commit)

    def check():
        assert h.state.cutover_members[h.scope.member_id].handoff is None
        assert h.state.paused_intent is not None
        assert h.state._pause_completion.producer is producer

    _install_pause_runner(monkeypatch, h.manager, h.entry, finish, check=check)
    assert not h.state.cutover_members and h.state._pause_completion is None
    pause = asyncio.create_task(h.manager.pause_session_runtime(h.sid, reason="user_pause", generation=1))
    try:
        await asyncio.wait_for(exhausted.wait(), 2)
        witness = h.state._pause_completion
        assert witness is not None and witness.entry is h.entry and witness.producer is producer
        assert h.state.paused_intent is not None and h.state.context is None
        assert h.state.cutover_members[h.scope.member_id].scope is h.scope
        assert all(h.scope.queue.get(key).state == "pending" for key in h.keys)
        assert not pause.done()
        commit.set()
        assert (await asyncio.wait_for(pause, 2)).resumable
        assert h.state._pause_completion is witness
    finally:
        finish.set()
        commit.set()
        await asyncio.gather(producer, pause, return_exceptions=True)


def _assert_exact_quarantine(h: SimpleNamespace) -> None:
    record = h.state.cutover_members[h.scope.member_id]
    assert record.scope is h.scope
    assert record.handoff is h.scope.dispatch.handoff
    assert record.handoff.answer.card.key == h.card.key
    assert record.keys == (h.card.key,)
    assert record.checkpoint_agent_id == "original-checkpoint-agent"
    assert h.scope.queue.get(h.card.key).state == "resuming"
    assert not h.scope.dispatch.lock.locked()
    with pytest.raises(RootPermissionQueueError, match="quarantin"):
        h.scope.queue.raise_if_quarantined(h.sid)


@pytest.mark.asyncio
async def test_binding_guard_rejects_quarantine_before_native_interruption_or_claim(monkeypatch):
    from openjiuwen.core.runner.callback import AbortError

    from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
        _TeamPermissionBindingRail,
    )

    h = _host()
    rail = _TeamPermissionBindingRail(h.scope)
    bind = Mock()
    claim = Mock(wraps=h.scope.queue.claim_answer_for_call)
    monkeypatch.setattr(rail, "_bind", bind)
    monkeypatch.setattr(h.scope.queue, "claim_answer_for_call", claim)
    before = h.scope.agent.loop_session.get_state(None)
    assert h.scope.queue.begin_cutover(root_session_id=h.sid)
    with pytest.raises(AbortError, match="queue_quarantined"):
        await rail.before_invoke(SimpleNamespace())
    bind.assert_not_called()
    claim.assert_not_called()
    assert h.scope.agent.loop_session.get_state(None) is before
    assert h.scope.queue.get(h.card.key).state == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["leader", "teammate"])
@pytest.mark.parametrize("fault", ["exception", "claim_timeout"])
async def test_host_delivery_failure_quarantines_exact_original_record(monkeypatch, role, fault):
    h = _host(role)
    if fault == "exception":
        error, message = RuntimeError, "delivery outcome unknown"
        h.delivery.side_effect = error(message)
    else:
        error, message = ValueError, "team_permission_claim_unconfirmed"
        h.delivery.return_value = (True, "") if role == "leader" else True

        async def wait_without_claim(awaitable, timeout):
            assert timeout == 30
            return await asyncio.wait_for(awaitable, timeout=0)

        monkeypatch.setattr(team_helpers, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait_for": wait_without_claim}))
    with pytest.raises(error, match=message):
        await _resume(h)

    _assert_exact_quarantine(h)
    replacement = SimpleNamespace(member_id=h.scope.member_id)
    assert h.state.owns_cutover_scope(h.scope)
    assert not h.state.owns_cutover_scope(replacement)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["leader", "teammate"])
async def test_host_cancel_quarantines_delivery_and_shields_original_teammate_task(role):
    h = _host(role)
    entered, release = asyncio.Event(), asyncio.Event()
    delivery_cancelled = []

    async def deliver(*_args, **_kwargs):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            delivery_cancelled.append(True)
            raise
        return (True, "") if role == "leader" else True

    h.delivery.side_effect = deliver
    outer = asyncio.create_task(_resume(h))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        outer.cancel()
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        _assert_exact_quarantine(h)
        record = h.state.cutover_members[h.scope.member_id]
        if role == "teammate":
            assert record.handoff.delivery_task is not None
            assert not record.handoff.delivery_task.done()
            assert not delivery_cancelled
            release.set()
            assert await asyncio.wait_for(record.handoff.delivery_task, 2) is True
            h.leader.backend.approve_tool.assert_awaited_once_with(
                "member", h.card.key.tool_call_id, True, feedback="", auto_confirm=False,
            )
        else:
            assert record.handoff.delivery_task is None
            assert delivery_cancelled == [True]
    finally:
        release.set()
        if not outer.done():
            outer.cancel()
        await asyncio.gather(outer, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["leader", "teammate"])
async def test_definite_false_delivery_releases_reservation_for_same_card_retry(role):
    h = _host(role)
    h.delivery.return_value = (False, "definite refusal") if role == "leader" else False
    with pytest.raises(ValueError, match="definite refusal|delivery_rejected"):
        await _resume(h)
    assert h.scope.queue.get(h.card.key).state == "pending"
    assert h.scope.dispatch.handoff is None
    assert not h.state.cutover_members and h.state.cutover_id is None
    assert not h.scope.dispatch.lock.locked()

    async def accept(*_args, **_kwargs):
        claim = h.scope.queue.claim_answer_for_call(
            root_session_id=h.sid, execution_session_id=h.sid,
            tool_call_id=h.card.key.tool_call_id, tool_name=h.card.tool_name,
        )
        assert not claim.quarantined
        h.scope.claimed.set()
        h.scope.dispatch.close_claimed(h.card.key)
        return (True, "") if role == "leader" else True

    h.delivery.side_effect = accept
    await _resume(h)
    assert h.scope.queue.get(h.card.key).state == "active"
    assert not h.state.cutover_members


@pytest.fixture
async def manager_cutover(monkeypatch):
    from functools import partial

    h = _host()
    h.calls = []
    h.entered, h.release = asyncio.Event(), asyncio.Event()

    async def delivery(*_args, **_kwargs):
        h.entered.set()
        await h.release.wait()
        h.calls.append("delivery-drained")
        return True

    h.leader.backend.approve_tool.side_effect = delivery
    outer = asyncio.create_task(_resume(h))
    try:
        await asyncio.wait_for(h.entered.wait(), 2)
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
        _assert_exact_quarantine(h)
        h.original_cutover_id = h.state.cutover_id

        async def drained_member():
            return None

        member = asyncio.create_task(drained_member())
        await member
        h.state.pause({"member": InProcessSpawnHandle(_task=member)})
        producer_release = asyncio.Event()

        async def producer():
            await producer_release.wait()
            h.state.observe_stream_exhausted()

        producer_task = asyncio.create_task(producer())
        spawn = SimpleNamespace(
            _spawning={}, recovery_tasks=[], _approval_recovery_attempts={}, spawned_handles={},
        )
        h.entry = SimpleNamespace(
            current_session_id=h.sid, state="running", agent=SimpleNamespace(spawn_manager=spawn),
            interact_gate=SimpleNamespace(closed=True, inflight=0),
        )
        h.state.begin_pause_completion(h.entry, producer_task, 0)
        h.entry.state = "paused"
        producer_release.set()
        await producer_task
        h.stopped = False

        async def get_entry(_team):
            h.calls.append("pool-absent" if h.stopped else "pool-original")
            return None if h.stopped else h.entry

        monkeypatch.setattr(manager_module, "_runner_team_runtime_manager", lambda _: SimpleNamespace(
            pool=SimpleNamespace(get=get_entry),
        ))

        async def stop(*args):
            assert args == (h.sid, h.state.team_name, "permission-cutover")
            assert h.manager._get_lifecycle_lock(h.sid).locked()
            assert h.state.cutover_members[h.scope.member_id].handoff.delivery_task.done()
            h.calls.append("hard-stop")
            h.stopped = True
            return True

        async def commit(**kwargs):
            assert h.stopped
            assert kwargs["cutover_id"] == h.original_cutover_id
            assert kwargs["batches"] == {h.scope.member_id: ("original-checkpoint-agent", (h.card.key,))}
            kwargs["assert_owner"]()
            assert h.scope.queue.get(h.card.key).state == "resuming"
            h.calls.append("checkpoint-and-mail")

        async def retire(*_args):
            assert h.scope.queue.get(h.card.key) is None
            h.calls.append("retire")
            return True

        h.backend = AsyncMock(side_effect=commit)
        monkeypatch.setattr(team_permission_recovery, "complete_team_permission_cutover", h.backend)
        monkeypatch.setattr(h.manager, "_stop_runner_team_runtime", stop)
        monkeypatch.setattr(h.manager, "_stop_runner_team_agent_transport", AsyncMock(
            side_effect=lambda *_: h.calls.append("transport"),
        ))
        monkeypatch.setattr(h.manager, "_cleanup_runtime_locals", AsyncMock(
            side_effect=lambda *_args, **_kwargs: h.calls.append("locals"),
        ))
        h.state.runtime = SimpleNamespace(retire_member_permission_card=AsyncMock(side_effect=retire))
        h.complete = partial(h.manager.complete_smart_permission_cutover, h.state, h.state.team_name, None)
        yield h
    finally:
        h.release.set()
        outer.cancel()
        await asyncio.gather(outer, return_exceptions=True)
        handoff = h.scope.dispatch.handoff
        if handoff is not None and handoff.delivery_task is not None:
            await asyncio.gather(handoff.delivery_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_manager_drains_original_delivery_before_stop_checkpoint_queue_and_cleanup(manager_cutover):
    h = manager_cutover
    task = asyncio.create_task(h.complete())
    try:
        await asyncio.sleep(0)
        assert h.calls == []
        assert h.scope.queue.get(h.card.key).state == "resuming"
        h.release.set()
        await asyncio.wait_for(task, 2)
        assert h.calls == ["delivery-drained", "pool-original", "hard-stop", "pool-absent",
                           "checkpoint-and-mail", "retire", "transport", "locals"]
        assert not h.state.cutover_members and h.state.cutover_id is None
        assert h.scope.queue.get(h.card.key) is None
    finally:
        h.release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_repeated_stop_keeps_original_cutover_pause_completion_identity(manager_cutover, monkeypatch):
    h = manager_cutover
    witness = h.state._pause_completion
    original_members = dict(h.state.cutover_members)
    h.release.set()
    await h.scope.dispatch.handoff.delivery_task
    h.state.active = True  # The successful first pause leaves the admission owner live.
    h.manager._active_team_names[h.sid] = h.state.team_name
    h.manager._runner_team_agents[h.sid] = h.entry.agent
    monkeypatch.setattr(manager_module, "_persist_session_paused_flag", Mock())
    monkeypatch.setattr(h.manager, "_pause_swarmflow_runs", AsyncMock())
    monkeypatch.setattr(h.manager, "_broadcast_running_task_freeze", AsyncMock())
    pause = AsyncMock(return_value=True)
    monkeypatch.setattr(manager_module.Runner, "pause_agent_team", pause)
    monkeypatch.setattr(manager_module.Runner, "list_active_teams", AsyncMock(return_value=[SimpleNamespace(
        current_session_id=h.sid, team_name=h.state.team_name, state=manager_module.RuntimeState.PAUSED,
    )]))
    for outcome in ("parked", "already_paused"):
        result = await h.manager.pause_session_runtime(h.sid, reason="user_pause", generation=1)
        assert result.resumable and result.outcome == outcome
        assert h.state._pause_completion is witness
        assert h.state.cutover_members == original_members
        assert all(h.state.cutover_members[key] is record for key, record in original_members.items())
        assert h.scope.queue.get(h.card.key).state == "resuming"
    pause.assert_awaited_once()
    h.backend.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["state", "generation", "cutover", "delete"])
async def test_manager_refuses_original_cutover_after_authoritative_owner_changes(manager_cutover, changed):
    h = manager_cutover
    task = asyncio.create_task(h.complete())
    try:
        await asyncio.sleep(0)
        if changed == "state":
            h.manager._smart_permission_sessions[h.sid] = TeamSmartPermissionSession(h.sid, 1)
        elif changed == "generation":
            h.manager._session_generations[h.sid] = 2
        elif changed == "cutover":
            h.state.cutover_id = "replacement-cutover"
        else:
            h.manager._terminal_delete_sessions.add(h.sid)
        h.release.set()
        with pytest.raises(ValueError, match="owner_changed"):
            await asyncio.wait_for(task, 2)
        assert h.calls == ["delivery-drained"]
        h.backend.assert_not_awaited()
        assert h.scope.queue.get(h.card.key).state == "resuming"
    finally:
        h.release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_manager_keeps_exact_queue_on_checkpoint_failure_and_retries_after_stop(manager_cutover):
    h = manager_cutover
    commit = h.backend.side_effect

    async def fail_commit(**kwargs):
        await commit(**kwargs)
        raise OSError("checkpoint unavailable")

    h.backend.side_effect = fail_commit
    h.release.set()
    with pytest.raises(OSError, match="checkpoint unavailable"):
        await h.complete()
    assert h.state.cutover_stopped
    assert h.state.cutover_id == h.original_cutover_id
    assert h.scope.queue.get(h.card.key).state == "resuming"
    assert not h.state.cutover_members[h.scope.member_id].queue_released
    assert "retire" not in h.calls and "locals" not in h.calls
    h.backend.side_effect = commit
    await h.complete()
    assert h.calls.count("hard-stop") == 1
    assert h.calls.count("checkpoint-and-mail") == 2
    assert h.calls[-3:] == ["retire", "transport", "locals"]
    assert h.scope.queue.get(h.card.key) is None


def _smart_batch(member_id, calls, keys, *, iteration=0):
    from openjiuwen.core.foundation.llm import AssistantMessage
    from openjiuwen.core.single_agent.interrupt.state import (
        ToolInterruptEntry,
        ToolInterruptionState,
    )

    entries = {}
    for call, key in zip(calls, keys, strict=True):
        request = InterruptRequest(
            interrupt_id="interrupt-" + call.id, interrupt_kind="permission",
            interrupt_owner=team_permission_recovery._OWNER,
            metadata={"tool_invocation_key": key.to_wire(), "team_member_id": member_id,
                      "auto_permission_manual": True},
        )
        entries[call.id] = ToolInterruptEntry(tool_call=call, paused_call=call, interrupt_requests={call.id: request})
    return ToolInterruptionState(ai_message=AssistantMessage(content="", tool_calls=calls),
                                 iteration=iteration, interrupted_tools=entries)


async def _save_native_batch(child, batch):
    from openjiuwen.core.context_engine import ContextEngine
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    engine = ContextEngine()
    for context_id in child.get_state("context") or ("default_context_id",):
        await engine.create_context(session=child, context_id=context_id)
    await engine.get_context(session_id=child.get_session_id()).add_messages(batch.ai_message)
    await engine.save_contexts(child)
    child.update_state({INTERRUPTION_KEY: batch})
    child.begin_agent_steps()
    await child.save_agent_step(iteration=batch.iteration, query="Inert checkpoint fixture")


@pytest.fixture
async def native_cutover(tmp_path, monkeypatch, request, sqlite_checkpoint):  # noqa: F811
    """Persist inert interrupted steps in the real native SQLite provider."""
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        TEAM_DB_STATE_PENDING_CREATE,
        write_team_namespace,
    )
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION
    from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENJIUWEN_HOME", str(tmp_path / "sdk"))
    sid, team = "native-cutover-" + uuid4().hex, "inert-team"
    kind = getattr(request, "param", None)
    early = kind in {"early_explicit", "early_fallback"}
    h = SimpleNamespace(sid=sid, team=team, keys={}, checkpoint_agents={})

    async def fresh():
        return await sqlite_checkpoint(wrap=ContextCheckpointer)

    provider = CheckpointerFactory.get_checkpointer()
    parent = create_agent_team_session(session_id=sid)
    await parent.pre_run()
    leader_id = f"{team}_leader" if kind == "early_fallback" else "leader"
    leader_card = AgentCard(id=leader_id, name="leader")
    leader_spec = {"rails": [{"type": TEAM_PERMISSION, "params": {"team_smart": True}}]}
    if kind != "early_fallback":
        leader_spec["card"] = leader_card.model_dump(mode="json")
    namespace = {"spec": {"team_name": team, "agents": {"leader": leader_spec}}}
    if early:
        namespace.update({TEAM_DB_STATE_KEY: TEAM_DB_STATE_PENDING_CREATE,
                          "context": {"role": "leader", "member_name": "leader"}})
    write_team_namespace(parent, team, namespace)
    await parent.commit()
    roster = [SimpleNamespace(
        role="teammate", member_name="leader",
        agent_card=leader_card.model_dump_json(),
    )]
    for name in (("leader",) if early else ("A", "B")):
        card = leader_card if name == "leader" else AgentCard(id="member-" + name, name=name)
        child = parent.create_agent_session(
            card=card, member_name=name, share_stream_writer=False, _checkpointer=provider,
        )
        await child.pre_run()
        calls = [ToolCall(id=name + "-call-" + str(i), type="function", name="cutover_probe",
                          arguments="{}") for i in range(2)]
        keys = tuple(ToolInvocationKeyV1(
            name + "-invocation-" + str(i), sid, "original", "agent", sid, call.id,
        ) for i, call in enumerate(calls))
        await _save_native_batch(child, _smart_batch(card.id, calls, keys))
        h.keys[card.id] = keys
        h.checkpoint_agents[card.id] = child.get_agent_id()
        if name != "leader":
            roster.append(SimpleNamespace(role="teammate", member_name=name, agent_card=card.model_dump_json()))

    rows = [SimpleNamespace(
        message_id="mail-" + name, team_name=team, from_member_name="leader", to_member_name=name,
        protocol="json", broadcast=False, is_read=False, content=json.dumps({
            "type": "tool_approval_result", "tool_call_id": name + "-call-0",
            "approved": True, "feedback": "", "auto_confirm": False,
        }),
    ) for name in (() if early else ("A", "B"))]
    unrelated = SimpleNamespace(
        message_id="unrelated", team_name=team, from_member_name="leader", to_member_name="A",
        protocol="text", broadcast=False, is_read=False, content="ordinary team message",
    )
    rows.append(unrelated)

    async def get_messages(actual_team, name, *, unread_only, from_member_name):
        assert actual_team == team and unread_only is False and from_member_name == "leader"
        return [row for row in rows if row.to_member_name == name]

    async def mark_read(message_id, name):
        row = next(row for row in rows if row.message_id == message_id)
        assert row.to_member_name == name and row is not unrelated
        row.is_read = True
        return True

    h.mail = SimpleNamespace(
        get_messages=AsyncMock(side_effect=get_messages), mark_message_read=AsyncMock(side_effect=mark_read),
    )
    db = SimpleNamespace(
        initialize=AsyncMock(), message=h.mail,
        team=SimpleNamespace(get_team=AsyncMock(
            return_value=None if early else SimpleNamespace(leader_member_name="leader"),
        )),
        member=SimpleNamespace(get_team_members=AsyncMock(return_value=roster)),
    )
    monkeypatch.setattr(team_permission_recovery, "get_shared_db", lambda _config: db)
    h.rows, h.unrelated, h.fresh = rows, unrelated, fresh
    h.db, h.namespace, h.leader_card = db, namespace, leader_card
    h.kwargs = {"session_id": sid, "team_name": team,
                "team_spec": SimpleNamespace(resolve_db_config=lambda: None),
                "batches": {member_id: (h.checkpoint_agents[member_id], keys) for member_id, keys in h.keys.items()},
                "cutover_id": "original-cutover", "assert_owner": Mock()}
    h.ordinary = SimpleNamespace(resolve_db_config=lambda: None, build_context=SimpleNamespace(
        extras={"swarm.team_ordinary_approval_specs": object()},
    ))
    await fresh()
    return h

@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["second_member", "mail_read"])
async def test_native_capsule_proof_cold_retry_preserves_exact_batch_and_unrelated_mail(
    native_cutover, monkeypatch, boundary,
):
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    from jiuwenswarm.server.runtime.session.context_snapshot import (
        load_checkpoint_snapshot,
    )

    h = native_cutover
    clean = team_permission_recovery._clean_member
    mark_read = h.mail.mark_message_read.side_effect
    failed = False

    async def fail_second(capsule, member, assert_owner):
        nonlocal failed
        if member["member_id"] == "member-B" and not failed:
            failed = True
            raise OSError("second checkpoint unavailable")
        await clean(capsule, member, assert_owner)

    async def fail_mail(message_id, name):
        nonlocal failed
        if not failed:
            failed = True
            return False
        return await mark_read(message_id, name)

    if boundary == "second_member":
        monkeypatch.setattr(team_permission_recovery, "_clean_member", fail_second)
        error, match = OSError, "second checkpoint unavailable"
    else:
        h.mail.mark_message_read.side_effect = fail_mail
        error, match = ValueError, "mail_unconfirmed"
    with pytest.raises(error, match=match):
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)

    await h.fresh()
    prepared = await team_permission_recovery.read_team_permission_cutover(h.sid, h.team)
    assert prepared["phase"] == "prepared"
    for name in ("A", "B"):
        values = await team_permission_recovery._read_member_state(h.sid, h.checkpoint_agents["member-" + name])
        if name == "B" and boundary == "second_member":
            assert values[INTERRUPTION_KEY] is not None
            assert values.get(team_permission_recovery.PROOF_KEY) is None
        else:
            assert values.get(INTERRUPTION_KEY) is None
            assert values[team_permission_recovery.PROOF_KEY]["phase"] == "cleaned"

    completed = await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    assert completed["phase"] == "completed"
    await h.fresh()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == completed
    for name in ("A", "B"):
        values = await team_permission_recovery._read_member_state(h.sid, h.checkpoint_agents["member-" + name])
        assert values.get(INTERRUPTION_KEY) is None
        proof = values[team_permission_recovery.PROOF_KEY]
        snapshot = load_checkpoint_snapshot(h.sid, proof["snapshot"], values["context"])
        assert snapshot is not None
        messages = [message for state in snapshot.contexts.values() for message in state.get("messages", ())]
        counts = Counter(getattr(message, "tool_call_id", None) for message in messages
                         if getattr(message, "role", None) == "tool")
        assert counts == {key.tool_call_id: 1 for key in h.keys["member-" + name]}
    assert all(row.is_read for row in h.rows if row is not h.unrelated)
    assert h.unrelated.is_read is False


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["pre_prepared", "clean", "completed_new_pending"])
async def test_ordinary_start_reads_actual_smart_checkpoint_even_without_prepared_capsule(native_cutover, phase):
    from openjiuwen.core.foundation.llm import ToolCall
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    h = native_cutover
    if phase != "pre_prepared":
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    if phase == "completed_new_pending":
        provider = await h.fresh()
        parent = create_agent_team_session(session_id=h.sid)
        await parent.pre_run()
        child = parent.create_agent_session(
            card=AgentCard(id="member-A", name="A"), member_name="A",
            share_stream_writer=False, _checkpointer=provider,
        )
        await child.pre_run()
        call = ToolCall(id="new-inert-call", type="function", name="cutover_probe", arguments="{}")
        key = ToolInvocationKeyV1("new-invocation", h.sid, "new-request", "agent", h.sid, call.id)
        assert child.get_state("context")
        await _save_native_batch(child, _smart_batch("member-A", [call], [key], iteration=1))

    capsule_before = await team_permission_recovery.read_team_permission_cutover(h.sid, h.team)
    mail_marks = h.mail.mark_message_read.await_count
    if phase == "clean":
        await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    else:
        with pytest.raises(ValueError, match="uncleared_smart_interruption"):
            await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == capsule_before
    assert h.mail.mark_message_read.await_count == mail_marks
    assert h.unrelated.is_read is False


@pytest.mark.asyncio
@pytest.mark.parametrize("native_cutover", ["early_explicit", "early_fallback"], indirect=True)
async def test_prebuild_leader_native_identity_completes_without_roster_or_mail(native_cutover):
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    h = native_cutover
    state = SimpleNamespace(session_id=h.sid, team_name=h.team)
    before = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    await team_permission_recovery.retire_abandoned_teammate_approvals(state, h.ordinary)
    assert await team_permission_recovery._read_member_state(h.sid, h.leader_card.id) == before
    h.db.member.get_team_members.assert_not_awaited()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    with pytest.raises(ValueError, match="uncleared_smart_interruption"):
        await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    assert h.checkpoint_agents == {h.leader_card.id: h.leader_card.id}
    result = await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    assert result["phase"] == "completed"
    await h.fresh()
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) == result
    values = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    assert values.get(INTERRUPTION_KEY) is None
    assert values[team_permission_recovery.PROOF_KEY]["phase"] == "cleaned"
    await team_permission_recovery.assert_no_smart_interruption_for_ordinary_start(h.sid, h.team, h.ordinary)
    h.db.member.get_team_members.assert_not_awaited()
    h.mail.get_messages.assert_not_awaited()
    h.mail.mark_message_read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("native_cutover", ["early_explicit"], indirect=True)
async def test_prebuild_leader_refuses_unknown_member_agent_and_database_state(native_cutover):
    from openjiuwen.agent_teams.runtime.metadata import (
        TEAM_DB_STATE_KEY,
        write_team_namespace,
    )
    from openjiuwen.core.session.agent_team import create_agent_team_session
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import (
        ToolInvocationKeyV1,
    )

    h = native_cutover
    before = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    other = ToolInvocationKeyV1("other-invocation", h.sid, "original", "agent", h.sid, "other-inert-call")
    extra = {**h.kwargs, "batches": {**h.kwargs["batches"], "unknown": ("unknown", (other,))}}
    wrong = {**h.kwargs, "batches": {h.leader_card.id: ("unknown-agent", h.keys[h.leader_card.id])}}
    for kwargs in (extra, wrong):
        with pytest.raises(ValueError, match="checkpoint_identity_missing"):
            await team_permission_recovery.complete_team_permission_cutover(**kwargs)
        assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    parent = create_agent_team_session(session_id=h.sid)
    await parent.pre_run()
    write_team_namespace(parent, h.team, {**h.namespace, TEAM_DB_STATE_KEY: "unknown-state"})
    await parent.commit()
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    state = SimpleNamespace(session_id=h.sid, team_name=h.team)
    spec = h.kwargs["team_spec"]
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
    h.db.team.get_team.return_value = SimpleNamespace(leader_member_name=None)
    with pytest.raises(ValueError, match="team_unavailable"):
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, spec)
    after = await team_permission_recovery._read_member_state(h.sid, h.leader_card.id)
    assert after[INTERRUPTION_KEY] == before[INTERRUPTION_KEY]
    assert after.get(team_permission_recovery.PROOF_KEY) is None
    assert await team_permission_recovery.read_team_permission_cutover(h.sid, h.team) is None
    h.db.member.get_team_members.assert_not_awaited()
    h.mail.get_messages.assert_not_awaited()
    h.mail.mark_message_read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, -1])
async def test_retirement_refuses_entire_roster_before_opening_checkpoints(native_cutover, monkeypatch, index):
    h = native_cutover
    roster = await h.db.member.get_team_members(h.team)
    roster[index].agent_card = None
    open_checkpoint = Mock(side_effect=AssertionError("retirement touched a checkpoint"))
    monkeypatch.setattr(team_permission_recovery, "create_agent_team_session", open_checkpoint)
    state = SimpleNamespace(session_id=h.sid, team_name=h.team)

    with pytest.raises(ValueError, match="checkpoint_identity_missing"):
        await team_permission_recovery.retire_abandoned_teammate_approvals(state, h.ordinary)
    open_checkpoint.assert_not_called()
    h.mail.get_messages.assert_not_awaited()
    h.mail.mark_message_read.assert_not_awaited()


@pytest.mark.asyncio
async def test_retirement_card_check_preserves_empty_and_non_native_rosters(native_cutover):
    h = native_cutover
    roster = await h.db.member.get_team_members(h.team)
    roster.append(SimpleNamespace(role="human", member_name="human", agent_card=None))
    team = await h.db.team.get_team(h.team)
    assert len(await team_permission_recovery._read_roster_cards(h.db, h.team, team, require_cards=True)) == 3
    roster[:] = roster[-1:]
    assert await team_permission_recovery._read_roster_cards(h.db, h.team, team, require_cards=True) == []
    with pytest.raises(ValueError, match="checkpoint_identity_missing"):
        await team_permission_recovery._read_roster_cards(h.db, h.team, team, require_all=True)


@pytest.mark.asyncio
async def test_plan_admission_uses_native_team_checkpoint(native_cutover, monkeypatch):
    from jiuwenswarm.runtime import team_plan_admission

    h = native_cutover
    monkeypatch.setattr(team_plan_admission, "get_existing_team_manager", lambda: None)
    with pytest.raises(team_plan_admission.TeamPlanAdmissionError, match="Smart approvals"):
        await team_plan_admission._check_persisted_approval_mode(h.sid, h.team, True)
    with pytest.raises(team_plan_admission.TeamPlanAdmissionError, match="Smart approvals"):
        await team_plan_admission._check_persisted_approval_mode(h.sid, None, True)
    await team_plan_admission._check_persisted_approval_mode(h.sid + "-new", None, True)
    with pytest.raises(team_plan_admission.TeamPlanAdmissionError, match="specification"):
        await team_plan_admission._check_persisted_approval_mode(h.sid + "-new", h.team, True)



@pytest.mark.asyncio
async def test_plan_cold_ordinary_recovery_opens_existing_roster_read_only(native_cutover, tmp_path, monkeypatch):
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from openjiuwen.agent_teams.tools.database import DatabaseConfig, TeamDatabase

    from jiuwenswarm.runtime import team_plan_admission

    h = native_cutover
    roster_path = tmp_path / "plan-roster.sqlite"
    config = DatabaseConfig(db_type="sqlite", connection_string=str(roster_path))
    db = TeamDatabase(config)
    await db.initialize()
    try:
        assert await db.team.create_team(h.team, h.team, "leader")
        for member in await h.db.member.get_team_members(h.team):
            assert await db.member.create_member(
                member.member_name, h.team, member.member_name, member.agent_card, "stopped",
            )
    finally:
        await db.close()

    monkeypatch.setattr(TeamAgentSpec, "resolve_db_config", lambda self: config)
    initialize = AsyncMock(side_effect=AssertionError("Plan admission initialized the Team database"))
    monkeypatch.setattr(TeamDatabase, "initialize", initialize)
    before = roster_path.read_bytes()

    with pytest.raises(ValueError, match="uncleared_smart_interruption"):
        await team_plan_admission._check_persisted_approval_mode(h.sid, h.team, False)
    await team_permission_recovery.complete_team_permission_cutover(**h.kwargs)
    await h.fresh()
    await team_plan_admission._check_persisted_approval_mode(h.sid, h.team, False)
    assert roster_path.read_bytes() == before
    initialize.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [True, False])
async def test_plan_accepts_ordinary_specs_but_rejects_missing_leader_rails(monkeypatch, complete):
    from jiuwenswarm.runtime import team_plan_admission

    leader = {"rails": []} if complete else {}
    stored = {"teams": {"team": {"spec": {"team_name": "team", "agents": {"leader": leader}}}}}
    monkeypatch.setattr(team_plan_admission, "_read_team_state", AsyncMock(return_value=stored))
    if complete:
        await team_plan_admission._check_persisted_approval_mode("session", "team", True)
    else:
        with pytest.raises(team_plan_admission.TeamPlanAdmissionError, match="approval rails"):
            await team_plan_admission._check_persisted_approval_mode("session", "team", True)
