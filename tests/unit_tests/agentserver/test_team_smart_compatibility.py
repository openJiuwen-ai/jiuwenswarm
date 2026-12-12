# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise fresh fallback and the original-owner pause/recovery boundary."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.agent_teams.runtime.gate import InteractGate
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle

from jiuwenswarm.agents.harness.team.team_manager import TeamManager
from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import TeamSmartPermissionSession
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import HOST_USER_ORIGIN_EXTERNAL
from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn
from jiuwenswarm.server.runtime.agent_adapter import team_permission_recovery


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["external_leader", "scheduled", "empty_group", "saved_group", "group_input"])
@pytest.mark.parametrize("bound", [False, True])
async def test_manager_falls_back_only_for_uninstalled_candidate(monkeypatch, shape, bound):
    import jiuwenswarm.agents.harness.team.team_manager as module

    config = {"permissions": {"enabled": True, "mode": "auto"}}
    session_metadata = {"type": "group_chat"} if shape == "saved_group" else {}
    monkeypatch.setattr(module, "get_session_metadata", lambda *_args, **_kw: session_metadata)
    manager = TeamManager()
    manager.bind_generation("compat", 1)
    manager.begin_request("compat", "first", generation=1)
    turn = UserTurn("Start mixed team", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
    state = manager.accept_smart_permission_turn("compat", "first", turn, permissions=config["permissions"])
    state.runtime = object()  # Real admission sets this service before assembly.
    spec = SimpleNamespace(team_name="mixed", leader=SimpleNamespace(goal=None, cli_agent=None),
                           dispatch_mode="autonomous", spawn_mode="inprocess", transport=None,
                           enable_hitt=False, enable_bridge=False, external_cli_agents=[],
                           predefined_members=[], metadata={}, bootstrap_mode="leader",
                           build_context=SimpleNamespace(extras={}))
    request_metadata = {"type": "group_chat"} if shape == "group_input" else None
    if shape == "external_leader":
        spec.leader.cli_agent = "codex"
    if shape == "scheduled":
        spec.dispatch_mode = "scheduled"
    if shape == "empty_group":
        spec.metadata["group_members"] = []

    def enrich(spec, *, request_metadata, **_kwargs):
        spec.build_context.request_metadata = request_metadata

    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    monkeypatch.setattr(manager, "_load_session_team_spec", lambda *_a, **_kw: (spec, bound))
    monkeypatch.setattr(manager, "_apply_session_scoped_team_name", lambda *_a, **_kw: None)
    monkeypatch.setattr("jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm", enrich)
    monkeypatch.setattr("jiuwenswarm.agents.harness.common.memory.team_memory_members.prepare_team_memory", AsyncMock())
    monkeypatch.setattr(module, "_runner_team_runtime_manager",
                        lambda _: SimpleNamespace(pool=SimpleNamespace(get=AsyncMock(return_value=None))))
    async with manager.get_startup_lock("compat"):
        if bound:
            with pytest.raises(ValueError, match="execution_shape_unsupported"):
                await manager.get_swarm_enriched_team_spec(
                    "compat", mode="team", config_base=config, request_metadata=request_metadata,
                )
            assert manager.get_smart_permission_session("compat") is state
        else:
            result = await manager.get_swarm_enriched_team_spec(
                    "compat", mode="team", config_base=config, request_metadata=request_metadata,
                )
            assert result is spec
            assert result.metadata["team_smart_permission_fallback"] is True
            assert manager.get_smart_permission_session("compat") is None
    assert config["permissions"]["mode"] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_class, tool_args", [
    ("SpawnHumanAgentTool", {}),
    ("SpawnPassiveHumanTool", {}),
    ("SpawnBridgeAgentTool", {}),
    ("SpawnTeammateTool", {"cli_agent": " codex "}),
])
async def test_final_smart_rail_stops_non_native_member_registration(tool_class, tool_args):
    from unittest.mock import Mock

    from openjiuwen.agent_teams.tools import tool_member
    from openjiuwen.core.runner.callback import AbortError
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from jiuwenswarm.agents.harness.team.rails import team_smart_permission_rail as rail

    tool = object.__new__(getattr(tool_member, tool_class))
    agent = object()
    scope = SimpleNamespace(agent=SimpleNamespace(react_agent=agent), operation=None,
                            check_binding=Mock(), freeze=Mock())
    name = "spawn"
    call = SimpleNamespace(name=name, arguments=tool_args)
    inputs = ToolCallInputs(tool_call=call, tool_name=name, tool_args=tool_args)
    ctx = SimpleNamespace(agent=agent, extra={}, inputs=inputs)
    setattr(ctx, rail._BINDING, {"action": object(), "target": (object(), tool)})

    with pytest.raises(AbortError, match="non_native_member_unsupported"):
        await rail._TeamPermissionFinalRail(scope).before_tool_call(ctx)
    scope.check_binding.assert_called_once()


@pytest.mark.asyncio
async def test_smart_expert_filters_the_resolved_template_without_changing_other_executors(monkeypatch):
    from openjiuwen.agent_teams.tools.tool_expert import (
        ExpertTemplateResolver,
        ExpertUnavailable,
        SpawnExpertTool,
    )

    from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
        _TeamPermissionFinalRail,
    )

    native = SimpleNamespace(external_cli=None)
    external = SimpleNamespace(external_cli=object())
    resolver = ExpertTemplateResolver(catalog=object(), language="en")
    resolve = AsyncMock(side_effect=lambda expert, _: native if expert == "native" else external)
    monkeypatch.setattr(resolver, "resolve", resolve)
    backend = object()
    smart, ordinary = object.__new__(SpawnExpertTool), object.__new__(SpawnExpertTool)
    for tool in (smart, ordinary):
        tool.team = backend
        tool._resolver = resolver
    rail = _TeamPermissionFinalRail(SimpleNamespace(backend=backend))
    rail._guard_member_spawn(smart, {})
    guarded = smart._resolver
    rail._guard_member_spawn(smart, {})
    assert smart._resolver is guarded
    results = await asyncio.gather(guarded.resolve("native", None), guarded.resolve("external", None),
                                   return_exceptions=True)
    assert results[0] is native
    assert isinstance(results[1], ExpertUnavailable)
    assert resolve.await_count == 2
    assert ordinary._resolver is resolver
    assert await ordinary._resolver.resolve("external", None) is external


def _install_pause_runner(monkeypatch, manager, entry, finish, *, check, get_entry=None):
    from jiuwenswarm.agents.harness.team import team_manager as module

    pool = SimpleNamespace(get=get_entry if get_entry is not None else AsyncMock(return_value=entry))
    monkeypatch.setattr(module, "_runner_team_runtime_manager", lambda _: SimpleNamespace(pool=pool))
    monkeypatch.setattr(module, "_persist_session_paused_flag", lambda *_a, **_kw: None)
    for name in ("_pause_swarmflow_runs", "_broadcast_running_task_freeze", "_cleanup_runtime_locals"):
        monkeypatch.setattr(manager, name, AsyncMock())

    async def pause_runner(**_kw):
        check()
        entry.state = "paused"
        await entry.interact_gate.close_and_drain()
        finish.set()
        return True

    monkeypatch.setattr(module.Runner, "pause_agent_team", pause_runner)


def _register_pause_producer(manager, state, entry, finish, exhausted, commit):
    async def produce():
        await finish.wait()
        state.observe_stream_exhausted()
        exhausted.set()
        await commit.wait()

    task = asyncio.create_task(produce())
    manager.register_stream_task(state.session_id, task, generation=state.generation)
    manager._active_team_names[state.session_id] = state.team_name
    manager._runner_team_agents[state.session_id] = entry.agent
    return task


@pytest.mark.asyncio
async def test_manager_pause_waits_for_original_commit_before_recovery(monkeypatch):
    sid, team = "pause-compat", "pause-team"
    manager = TeamManager()
    manager.bind_generation(sid, 1)
    state = TeamSmartPermissionSession(sid, 1, team_name=team)
    state.members["old"] = SimpleNamespace(member_name="member", role="teammate")
    manager._smart_permission_sessions[sid] = state
    finish, exhausted, commit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    gate = InteractGate()
    agent = SimpleNamespace(spawn_manager=SimpleNamespace(spawned_handles={}, _spawning=set(),
                            recovery_tasks=set(), _approval_recovery_attempts={}), channel_id="web")
    entry = SimpleNamespace(agent=agent, current_session_id=sid, state="running", interact_gate=gate)

    producer = _register_pause_producer(manager, state, entry, finish, exhausted, commit)

    def check():
        assert manager.is_request_stop_pending(sid)

    _install_pause_runner(monkeypatch, manager, entry, finish, check=check)
    pause = asyncio.create_task(manager.pause_session_runtime(sid, generation=1))
    try:
        await asyncio.wait_for(exhausted.wait(), 2)
        assert state.paused_handles == (None,)
        assert manager.is_request_stop_pending(sid)
        assert not pause.done()
        commit.set()
        result = await asyncio.wait_for(pause, 2)
        assert result.resumable
        assert state.paused_handles == ()
        assert not manager.is_request_stop_pending(sid)
        state.request_ids.append("continue")
        checkpoint = AsyncMock()
        monkeypatch.setattr(team_permission_recovery, "retire_abandoned_teammate_approvals", checkpoint)
        assert await team_permission_recovery.prepare_team_permission_recovery(
            manager, sid, team, None, "continue",
        ) is state
        checkpoint.assert_awaited_once()
        assert state._pause_completion is None
    finally:
        finish.set()
        commit.set()
        await asyncio.gather(producer, pause, return_exceptions=True)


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


@pytest.mark.asyncio
async def test_pause_holds_smart_admitted_while_waiting_for_lifecycle_owner(monkeypatch):
    sid, team = "late-smart", "late-smart-team"
    manager = TeamManager()
    manager.bind_generation(sid, 1)
    stop_entered, stop_release = asyncio.Event(), asyncio.Event()
    pool_entered, pool_release = asyncio.Event(), asyncio.Event()
    stream_release = asyncio.Event()
    followup_entered = asyncio.Event()
    samples = []

    lifecycle_lock = manager._get_lifecycle_lock(sid)

    class HeldLifecycle:
        async def __aenter__(self):
            stop_entered.set()
            await stop_release.wait()
            await lifecycle_lock.acquire()

        async def __aexit__(self, *_args):
            lifecycle_lock.release()

    monkeypatch.setattr(manager, "_get_lifecycle_lock", lambda _: HeldLifecycle())
    gate = InteractGate()
    agent = SimpleNamespace(spawn_manager=SimpleNamespace(spawned_handles={}, _spawning=set(),
                            recovery_tasks=set(), _approval_recovery_attempts={}), channel_id="web")
    entry = SimpleNamespace(agent=agent, current_session_id=sid, state="running", interact_gate=gate)

    async def get_entry(_name):
        samples.append(manager.is_request_stop_pending(sid))
        pool_entered.set()
        await pool_release.wait()
        return entry

    def check():
        assert manager.is_request_stop_pending(sid)

    _install_pause_runner(monkeypatch, manager, entry, stream_release, check=check, get_entry=get_entry)
    pause = asyncio.create_task(manager.pause_session_runtime(sid, generation=1))
    producer = followup = None
    try:
        await asyncio.wait_for(stop_entered.wait(), 2)
        assert not manager.is_request_stop_pending(sid)
        # First admission occurs after the wrapper checks, while lifecycle entry awaits.
        manager.begin_request(sid, "first", generation=1)
        turn = UserTurn("Start team", "web", "en", {}, origin_kind=HOST_USER_ORIGIN_EXTERNAL)
        state = manager.accept_smart_permission_turn(
            sid, "first", turn, permissions={"enabled": True, "mode": "auto"},
        )
        state.runtime = object()
        state.team_name = team
        state.members["old"] = SimpleNamespace(member_name="member", role="teammate")
        manager._active_team_names[sid] = team
        manager._runner_team_agents[sid] = agent

        async def original():
            await stream_release.wait()
            state.observe_stream_exhausted()

        producer = asyncio.create_task(original())
        manager.register_stream_task(sid, producer, generation=1)
        stop_release.set()
        await asyncio.wait_for(pool_entered.wait(), 2)
        assert samples == [True]  # Hold precedes the first captured-owner await.

        async def replacement():
            followup_entered.set()
            await manager.wait_for_request_stop(sid)

        followup = asyncio.create_task(replacement())
        await asyncio.wait_for(followup_entered.wait(), 2)
        assert not followup.done()
        pool_release.set()
        result = await asyncio.wait_for(pause, 2)
        await asyncio.wait_for(followup, 2)
        assert result.resumable
        assert samples == [True, True]
        assert not manager.is_request_stop_pending(sid)
        assert state.paused_handles == ()
    finally:
        stop_release.set()
        pool_release.set()
        stream_release.set()
        await asyncio.gather(*(task for task in (pause, producer, followup) if task is not None),
                             return_exceptions=True)
