# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise fresh fallback and the original-owner pause/recovery boundary."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.agent_teams.runtime.gate import InteractGate
from openjiuwen.agent_teams.spawn.inprocess_handle import InProcessSpawnHandle

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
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
    monkeypatch.setattr("jiuwenswarm.agents.swarm.config.resolve_team_config", AsyncMock(return_value=config))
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
async def test_pause_holds_smart_admitted_while_ordinary_recovery_is_stopping(monkeypatch):
    import threading
    from jiuwenswarm.server.runtime import team_recovery

    sid, team = "late-smart", "late-smart-team"
    manager = TeamManager()
    manager.bind_generation(sid, 1)
    stop_entered, stop_release = threading.Event(), threading.Event()
    pool_entered, pool_release = asyncio.Event(), asyncio.Event()
    stream_release = asyncio.Event()
    followup_entered = asyncio.Event()
    samples = []

    def stop_ordinary(*_args):
        stop_entered.set()
        assert stop_release.wait(2)

    monkeypatch.setattr(team_recovery, "stop", stop_ordinary)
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
        assert await asyncio.to_thread(stop_entered.wait, 2)
        assert not manager.is_request_stop_pending(sid)
        # Same-generation first admission occurs during stop_ordinary's await.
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


class _LockMember:
    """Run native SDK calls through the Team policy and final execution guard."""

    def __init__(self, state, manager, member):
        from openjiuwen.agent_teams.team_workspace.tools import WorkspaceMetaTool
        from openjiuwen.agent_teams.tools.locales import make_translator
        from openjiuwen.core.session.agent import create_agent_session
        from openjiuwen.core.single_agent.ability_manager import AbilityManager

        from jiuwenswarm.agents.harness.team.rails import team_smart_permission_rail as rail

        self.tool = WorkspaceMetaTool(manager, make_translator("cn"))
        self.abilities = AbilityManager(owner_id=f"{state.team_name}-{member}")
        self.abilities.add_ability(self.tool.card, self.tool)
        self.session = create_agent_session(session_id=member, source_metadata={"source_member_name": member})
        backend = SimpleNamespace(team_name=state.team_name, member_name=member, _workspace_manager=manager)
        self.scope = rail._MemberScope(state, member, member, "teammate", backend,
                                       SimpleNamespace(mode="test"), {}, None, None)
        self.scope.agent = SimpleNamespace(react_agent=SimpleNamespace(ability_manager=self.abilities))
        state.members[member] = self.scope

    async def run(self, args, *, rule=None, execute=True, before_execute=None):
        import json
        from openjiuwen.core.foundation.llm import ToolCall
        from openjiuwen.core.single_agent.rail.base import ToolCallInputs

        from jiuwenswarm.agents.harness.common.rails.permissions.auto_decision import terminal_internal_route
        from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
            TOOL_INVOCATION_CONTEXT_ATTRIBUTE,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.tool_decision_facts import build_tool_decision_facts
        from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import ToolInvocationKeyV1
        from jiuwenswarm.agents.harness.team.rails import team_smart_permission_rail as rail

        name = "workspace_meta"
        scope = self.scope
        call = ToolCall(type="function", id="call", name=name, arguments=json.dumps(args))
        inputs = ToolCallInputs(tool_call=call, tool_name=name, tool_args=call.arguments)
        ctx = SimpleNamespace(agent=scope.agent.react_agent, extra={}, inputs=inputs)
        binding = {"target": scope.tool_binding(name), "revision": scope.session.revision, "action": None}
        setattr(ctx, rail._BINDING, binding)
        key = ToolInvocationKeyV1("invocation", "root", "current", "agent", scope.member_id, "call")
        setattr(ctx, TOOL_INVOCATION_CONTEXT_ATTRIBUTE, key)
        if args["action"] in ("lock", "unlock"):
            rail._bind_lock_owner(scope, binding)
        config = {"enabled": True, "schema": "tiered_policy", "defaults": {"*": "ask"},
                  "tools": {name: rule} if rule else {}}
        base_rail = build_permission_rail({"permissions": config}, session_id=f"lock-test-{id(ctx)}")
        evaluator = rail._TeamPolicyEvaluator(base_rail, None, scope=scope)
        token = rail._CURRENT_CALL.set((scope, ctx))
        try:
            decision = await evaluator.evaluate(SimpleNamespace(ctx=ctx, tool_call=call, tool_name=name, tool_args=args))
            facts = build_tool_decision_facts(name, args, workspace_root=None, original_args_were_valid_object=True)
            route = terminal_internal_route(facts, bound_internal_action=decision.bound_internal_action)
            if not execute:
                return decision, route
            assert route is not None and route.reason == "canonical_internal_action_allow", decision
            if before_execute:
                before_execute()
            guard = rail._TeamPermissionFinalRail(scope)
            guard.sys_operation = scope.operation
            await guard.before_tool_call(ctx)
            result, _ = await self.abilities._execute_single_tool_call(call, session=self.session)
            return result
        finally:
            rail._CURRENT_CALL.reset(token)
            base_rail.uninit(ctx.agent)


def _members(tmp_path):
    from openjiuwen.agent_teams.team_workspace.manager import TeamWorkspaceManager
    from openjiuwen.agent_teams.team_workspace.models import TeamWorkspaceConfig
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import RootDecisionContext

    state = TeamSmartPermissionSession("root", 1, context=RootDecisionContext("root", "current", "web", ()),
                                       team_name="lock-team")
    ws = TeamWorkspaceManager(config=TeamWorkspaceConfig(enabled=True), workspace_path=str(tmp_path),
                              team_name=state.team_name)
    return ws, _LockMember(state, ws, "alice"), _LockMember(state, ws, "bob")


@pytest.mark.asyncio
async def test_workspace_lock_owner_and_reentry(tmp_path):
    ws, alice, bob = _members(tmp_path)
    lock = {"action": "lock", "path": "research/item.md"}
    unlock = dict(lock, action="unlock")
    try:
        assert (await alice.run(lock)).success
        bound = alice.tool.invoke
        assert ws.get_lock(lock["path"]).holder_id == "alice"
        assert (await alice.run(lock)).success and alice.tool.invoke is bound
        assert not (await bob.run(lock)).success
        assert (await bob.run(unlock)).data == {"released": False}
        assert ws.get_lock(lock["path"]).holder_id == "alice"
        assert (await alice.run(unlock)).data == {"released": True}
        assert ws.get_lock(lock["path"]) is None
        assert (await alice.run(unlock)).data == {"released": False}
        results = await asyncio.gather(alice.run(lock), bob.run(lock))
        assert sum(item.success for item in results) == 1
    finally:
        alice.abilities.teardown_tools()
        bob.abilities.teardown_tools()


@pytest.mark.asyncio
async def test_workspace_lock_policy_and_binding(tmp_path):
    from openjiuwen.core.runner.callback import AbortError

    ws, alice, bob = _members(tmp_path)
    lock = {"action": "lock", "path": "item.md"}
    try:
        for path in ("", "../a", "./a", "/a", "a//b", "a/", "a\\b", "C:/a", "x\n", None):
            assert (await alice.run(dict(lock, path=path), execute=False))[1] is None
        assert (await alice.run(dict(lock, member_name="bob"), execute=False))[1] is None
        for level in ("ask", "deny"):
            decision, route = await alice.run(lock, rule=level, execute=False)
            assert decision.level == level and route is None
            alice.scope.cap["workspace_meta"] = level
            assert (await alice.run(lock, execute=False))[1] is None
            alice.scope.cap.clear()
        with pytest.raises(AbortError):
            await alice.run(lock, before_execute=lambda: setattr(alice.scope.backend, "_workspace_manager", None))
        assert ws.get_lock(lock["path"]) is None
    finally:
        alice.abilities.teardown_tools()
        bob.abilities.teardown_tools()


@pytest.mark.asyncio
async def test_workspace_lock_exact_absolute_key_and_root_drift(tmp_path):
    from openjiuwen.core.runner.callback import AbortError

    ws, alice, bob = _members(tmp_path)
    # The rail accepts POSIX metadata keys regardless of the host's filesystem.
    root = f"/{tmp_path.name}"
    ws.workspace_path = root
    relative = "artifacts/acceptance-report.md"
    path = f"{root}/{relative}"
    lock = {"action": "lock", "path": path}
    unlock = dict(lock, action="unlock")
    try:
        for invalid in (root, root + "/", root + "-other/a", root + "/../a", root + "/./a",
                        root + "//a", root + "/ a", root + "/C:/a", "/another-team/file"):
            assert (await alice.run(dict(lock, path=invalid), execute=False))[1] is None
        for bad_root in ("", None, "/", root + "/", root + "/..", "relative"):
            ws.workspace_path = bad_root
            assert (await alice.run(lock, execute=False))[1] is None
        ws.workspace_path = root
        assert (await alice.run(lock)).data == {"locked": path}
        assert ws.get_lock(path).holder_id == "alice"
        assert ws.get_lock(relative) is ws.get_lock(path)
        assert not (await bob.run(dict(lock, path=relative))).success
        assert (await bob.run(unlock)).data == {"released": False}
        assert (await alice.run(unlock)).data == {"released": True}
        assert ws.get_lock(relative) is None
        with pytest.raises(AbortError):
            await alice.run(lock, before_execute=lambda: setattr(ws, "workspace_path", root + "-other"))
        ws.workspace_path = root
        assert ws.get_lock(path) is None
    finally:
        alice.abilities.teardown_tools()
        bob.abilities.teardown_tools()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["tool", "manager"])
async def test_workspace_lock_requires_native_implementation(tmp_path, monkeypatch, replacement):
    from openjiuwen.agent_teams.team_workspace import manager, tools

    class OtherTool(tools.WorkspaceMetaTool):
        pass

    class OtherManager(manager.TeamWorkspaceManager):
        pass

    if replacement == "tool":
        monkeypatch.setattr(tools, "WorkspaceMetaTool", OtherTool)
    else:
        monkeypatch.setattr(manager, "TeamWorkspaceManager", OtherManager)
    ws, alice, bob = _members(tmp_path)
    try:
        lock = {"action": "lock", "path": "item.md"}
        decision, route = await alice.run(lock, execute=False)
        assert not decision.bound_internal_action
        assert route is None
        assert ws.get_lock(lock["path"]) is None
    finally:
        alice.abilities.teardown_tools()
        bob.abilities.teardown_tools()
