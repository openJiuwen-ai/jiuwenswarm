# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise fresh fallback and the original-owner pause/recovery boundary."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.runtime.gate import InteractGate
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle

from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
    TeamSmartPermissionSession,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none", "gate", "spawning", "recovery", "approval", "entry", "generation", "scope", "no_exhaustion", "cancel"])
async def test_pause_proof_never_releases_an_unfinished_or_different_owner(fault):
    state = TeamSmartPermissionSession("proof", 1)
    scope = SimpleNamespace(member_name="member", role="teammate")
    state.members["member"] = scope
    gate = InteractGate()
    spawn = SimpleNamespace(spawned_handles={}, _spawning=set(), recovery_tasks=set(),
                            _approval_recovery_attempts={})
    entry = SimpleNamespace(agent=SimpleNamespace(spawn_manager=spawn), current_session_id="proof",
                            state="running", interact_gate=gate)
    release, entered = asyncio.Event(), asyncio.Event()

    async def original():
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass  # A suppressed cancellation must not certify normal completion.
        if fault != "no_exhaustion":
            state.observe_stream_exhausted()

    producer = asyncio.create_task(original())
    state.pause({})
    state.begin_pause_completion(entry, producer, 0)
    await entered.wait()
    if fault == "cancel":
        producer.cancel()
    release.set()
    await producer
    entry.state = "paused"
    if fault != "gate":
        await gate.close_and_drain()
    pending = asyncio.create_task(asyncio.Event().wait())
    try:
        if fault == "spawning":
            spawn._spawning.add("late")
        elif fault == "recovery":
            spawn.recovery_tasks.add(pending)
        elif fault == "approval":
            spawn._approval_recovery_attempts["late"] = pending
        elif fault == "generation":
            state.generation = 2
        elif fault == "scope":
            state.members["new"] = SimpleNamespace(member_name="new", role="teammate")
        checked = SimpleNamespace(**vars(entry)) if fault == "entry" else entry
        assert state.complete_pause(checked, runner_paused=True) is (fault == "none")
        assert state.paused_handles == (() if fault == "none" else (None,))
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_pause_proof_preserves_historical_unknowns_and_late_live_handles():
    state = TeamSmartPermissionSession("history", 1)
    state.paused_handles = (None,)  # Unknown from an older pause cannot be certified now.
    state.members["member"] = SimpleNamespace(member_name="member", role="teammate")
    spawn = SimpleNamespace(spawned_handles={}, _spawning=set(), recovery_tasks=set(),
                            _approval_recovery_attempts={})
    gate = InteractGate()
    entry = SimpleNamespace(agent=SimpleNamespace(spawn_manager=spawn), current_session_id="history",
                            state="running", interact_gate=gate)
    release = asyncio.Event()
    async def original():
        await release.wait()
        state.observe_stream_exhausted()
    producer = asyncio.create_task(original())
    state.pause({})
    state.begin_pause_completion(entry, producer, 1)
    release.set()
    await producer
    await gate.close_and_drain()
    entry.state = "paused"
    live = asyncio.create_task(asyncio.Event().wait())
    handle = InProcessSpawnHandle(_task=live)
    spawn.spawned_handles["member"] = handle
    try:
        assert state.complete_pause(entry, runner_paused=True)
        assert state.paused_handles == (None, handle)
        state.pause({"member": handle})
        state.pause({})
        assert any(item is handle for item in state.paused_handles)
        assert handle.is_alive
        state.activate_paused_intent("new", None)
        assert state._pause_completion is None
    finally:
        live.cancel()
        await asyncio.gather(live, return_exceptions=True)
