"""Unit tests for SwarmChat card-level execution control (stop / resume / retry)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.agent_teams.context import get_session_id
from openjiuwen.agent_teams.schema.team import MemberOpResult
from jiuwenswarm.agents.swarm import group_chat as gc
from jiuwenswarm.agents.swarm import group_task_control as gtc
from jiuwenswarm.agents.swarm import group_turn
from jiuwenswarm.agents.swarm.group_execution import GroupMessageTool, GroupTaskPolicyRail, GroupTaskTool
from jiuwenswarm.server.runtime import group_execution as ge
from jiuwenswarm.server.runtime import group_service as gs
from tests.unit_tests.server.test_group_service import create, service


@pytest.fixture(autouse=True)
def no_push(monkeypatch):
    monkeypatch.setattr(ge.GroupExecutions, "publish", AsyncMock())


async def _make_group(service, *, kind="agent_template"):
    return await create(service, members=[{"kind": kind, "id": "one", "member_name": "advisor"}])


@pytest.mark.asyncio
async def test_group_update_rejects_mixed_fields_and_task_id(service):
    group = await _make_group(service)
    with pytest.raises(gs.GroupError) as exc:
        await service.update(
            group["group_id"],
            {
                "name": "Renamed",
                "execution_control": {"execution_id": "e1", "action": "stop"},
            },
            user_id="owner",
            channel_id="web",
        )
    assert exc.value.code == "BAD_REQUEST"

    # Card-level control rejects subtask task_id parameter.
    with pytest.raises(gs.GroupError) as task_err:
        await service.update(
            group["group_id"],
            {"execution_control": {"execution_id": "e1", "task_id": "t1", "action": "stop"}},
            user_id="owner",
            channel_id="web",
        )
    assert task_err.value.code == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_single_expert_stop_resume_and_retry_via_group_update(service, monkeypatch):
    group = await _make_group(service, kind="agent_template")
    store = ge.GroupExecutions(group["group_id"])
    record = (await store.create(["advisor"], "Draft summary", "req-agent"))[0]
    await store.update(record["execution_id"], status="running", phase="executing")

    observed_sessions: list[str] = []

    async def _pause_member(member_name: str, *, reason: str = "user_paused"):
        observed_sessions.append(get_session_id())
        return MemberOpResult.success()

    async def _resume_member(member_name: str, *, query: str | None = None):
        observed_sessions.append(get_session_id())
        return MemberOpResult.success()

    backend = SimpleNamespace(
        pause_member=AsyncMock(side_effect=_pause_member),
        resume_member=AsyncMock(side_effect=_resume_member),
    )
    monkeypatch.setattr(gtc, "resolve_group_backend", AsyncMock(return_value=backend))

    # Stop -> paused.
    stopped = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": record["execution_id"], "action": "stop"}},
        user_id="owner",
        channel_id="web",
    )
    assert stopped["execution"]["status"] == "paused"
    backend.pause_member.assert_awaited_once_with("advisor", reason="user_paused")

    # Duplicate stop is idempotent.
    stopped_again = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": record["execution_id"], "action": "stop"}},
        user_id="owner",
        channel_id="web",
    )
    assert stopped_again["execution"]["status"] == "paused"
    assert backend.pause_member.await_count == 1

    # Cannot retry while paused.
    with pytest.raises(gs.GroupError) as exc:
        await service.update(
            group["group_id"],
            {"execution_control": {"execution_id": record["execution_id"], "action": "retry"}},
            user_id="owner",
            channel_id="web",
        )
    assert exc.value.code == "CONFLICT"

    # Resume -> running.
    resumed = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": record["execution_id"], "action": "resume"}},
        user_id="owner",
        channel_id="web",
    )
    assert resumed["execution"]["status"] == "running"
    backend.resume_member.assert_awaited_once()

    # Mark failed -> retry reopens card and delivers retry prompt.
    await store.update(record["execution_id"], status="failed", phase="failed")
    retried = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": record["execution_id"], "action": "retry"}},
        user_id="owner",
        channel_id="web",
    )
    assert retried["execution"]["status"] == "running"
    assert backend.resume_member.await_count == 2
    retry_query = backend.resume_member.await_args.kwargs["query"]
    assert record["execution_id"] in retry_query and "Draft summary" in retry_query
    assert observed_sessions == [group["group_id"], group["group_id"], group["group_id"]]

    # Completed execution rejects all actions.
    await store.update(record["execution_id"], status="completed", phase="completed")
    for action in ("stop", "resume", "retry"):
        with pytest.raises(gs.GroupError) as err:
            await service.update(
                group["group_id"],
                {"execution_control": {"execution_id": record["execution_id"], "action": action}},
                user_id="owner",
                channel_id="web",
            )
        assert err.value.code == "CONFLICT"


@pytest.fixture
async def single_expert(service, monkeypatch):
    group = await _make_group(service)
    group_id = group["group_id"]
    store = ge.GroupExecutions(group_id)
    context = SimpleNamespace(session_id=group_id, member_name="advisor")
    rail = GroupTaskPolicyRail(context)
    ctx = SimpleNamespace(agent=SimpleNamespace(system_prompt_builder=Mock()), extra={})
    await rail.before_invoke(ctx)
    backend = SimpleNamespace(
        member_name="advisor",
        pause_member=AsyncMock(return_value=MemberOpResult.success()),
        resume_member=AsyncMock(return_value=MemberOpResult.success()),
    )
    monkeypatch.setattr(gtc, "resolve_group_backend", AsyncMock(return_value=backend))
    started = await GroupTaskTool(backend, context).invoke({"run_id": "single", "task": "Review"})
    assert started.success
    execution_id = started.data["execution_id"]

    async def control(action):
        response = await service.update(
            group_id,
            {"execution_control": {"execution_id": execution_id, "action": action}},
            user_id="owner",
            channel_id="web",
        )
        return response["execution"]

    async def member_event(status, *, timestamp=None):
        await ge.project_group_stream_event(group_id, {
            "event_type": "team.member",
            "event": {
                "type": "team.member.execution_changed", "member_id": "advisor", "new_status": status,
                "timestamp": timestamp,
            },
        })

    return SimpleNamespace(
        rail=rail, ctx=ctx, backend=backend, store=store, control=control, member_event=member_event,
        read=lambda: store.get(execution_id),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("close_at", ["during_stop", "after_stop", "after_resume"])
async def test_single_expert_pause_cleanup_preserves_resumable_card(single_expert, close_at):
    run = single_expert

    async def close_round():
        await run.rail.after_invoke(run.ctx)
        await run.member_event("cancelled", timestamp=old_event_time)

    async def pause(member_name, *, reason):
        if close_at == "during_stop":
            await close_round()
        return MemberOpResult.success()

    run.backend.pause_member.side_effect = pause
    old_event_time = int(run.read()["updated_at"] * 1000) - 1
    stopped = await run.control("stop")
    assert stopped["status"] == "paused"
    assert "pause_cancel_pending" not in stopped
    if close_at == "after_stop":
        await close_round()
    assert run.read()["status"] == "paused"
    resumed = await run.control("resume")
    assert resumed["execution_id"] == stopped["execution_id"]
    assert resumed["status"] == "running"
    assert "pause_cancel_pending" not in resumed
    assert "member_round_started_ms" not in resumed
    run.backend.resume_member.assert_awaited_once()
    if close_at == "after_resume":
        await close_round()
    assert run.read()["status"] == "running"
    await run.member_event("starting")
    await run.member_event("cancelled")
    assert run.read()["status"] == "cancelled"


@pytest.mark.asyncio
async def test_resumed_expert_can_deliver_after_failed_resume_and_late_cleanup(single_expert):
    run = single_expert
    stopped = await run.control("stop")
    run.backend.resume_member.side_effect = RuntimeError("resume unavailable")
    with pytest.raises(RuntimeError, match="resume unavailable"):
        await run.control("resume")
    assert run.read()["status"] == "paused"
    run.backend.resume_member.side_effect = None
    old_event_time = int(run.read()["updated_at"] * 1000) - 1
    await run.control("resume")
    await run.rail.after_invoke(run.ctx)
    await run.member_event("cancelled", timestamp=old_event_time)
    await run.member_event("running")
    backend = SimpleNamespace(
        member_name="advisor",
        append_group_message=AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(message_id="done"))),
    )
    await run.store.finish(stopped["execution_id"], backend, "Review complete", [])
    assert run.read()["status"] == "completed"
    assert run.read()["message_id"] == "done"
    backend.append_group_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_event", ["running", "cancelled", "undated"])
async def test_resumed_expert_can_be_cancelled_when_pause_emitted_no_cancellation(single_expert, first_event):
    run = single_expert
    await run.control("stop")
    await run.control("resume")
    if first_event == "running":
        await run.member_event("running")
    timestamp = None if first_event == "undated" else int(run.read()["updated_at"] * 1000) + 1
    await run.member_event("cancelled", timestamp=timestamp)
    assert run.read()["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pausing", "paused"])
async def test_finish_without_epoch_rejects_paused_execution(single_expert, status):
    run = single_expert
    eid = run.read()["execution_id"]
    await run.store.reopen(eid, status=status, phase=status)
    run.backend.append_group_message = AsyncMock()
    with pytest.raises(gs.GroupError) as error:
        await run.store.finish(eid, run.backend, "Partial", [])
    assert error.value.code == "CONFLICT"
    assert run.read()["status"] == status
    assert run.read()["result"] is None
    run.backend.append_group_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_finish_without_epoch_cannot_publish_across_stop_and_resume(single_expert, monkeypatch):
    run = single_expert
    eid = run.read()["execution_id"]
    run.backend.append_group_message = AsyncMock()

    async def pause_during_publish(record, action):
        if record["phase"] == "publishing":
            await run.control("stop")
            await run.control("resume")

    monkeypatch.setattr(run.store, "publish", pause_during_publish)
    with pytest.raises(gs.GroupError) as error:
        await run.store.finish(eid, run.backend, "Partial", [{"name": "draft"}])
    assert error.value.code == "CONFLICT"
    assert run.read()["status"] == "running"
    assert run.read()["result"] is None
    assert run.read()["attachments"] == []
    run.backend.append_group_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_pause_restores_staged_publication(single_expert, monkeypatch):
    run = single_expert
    eid = run.read()["execution_id"]
    run.backend.pause_member.return_value = MemberOpResult.fail("pause rejected")
    run.backend.append_group_message = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(message_id="ok")))

    async def reject_during_publish(record, action):
        if record["phase"] == "publishing":
            with pytest.raises(gs.GroupError, match="pause rejected"):
                await run.control("stop")

    monkeypatch.setattr(run.store, "publish", reject_during_publish)
    await run.store.finish(eid, run.backend, "Final", [{"name": "report"}])
    assert run.read()["status"] == "completed"
    assert run.read()["result"] == "Final"
    assert run.read()["attachments"] == [{"name": "report"}]
    run.backend.append_group_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_old_single_expert_turn_cannot_deliver_after_resume(single_expert):
    run = single_expert
    eid = run.read()["execution_id"]
    await run.control("stop")
    await run.control("resume")
    run.ctx.inputs = SimpleNamespace(
        tool_name="group_send_message", tool_call=SimpleNamespace(id="late", arguments={"execution_id": eid}),
    )
    await run.rail.before_tool_call(run.ctx)
    assert run.ctx.extra["_skip_tool"]
    assert "another round" in run.ctx.inputs.tool_result["error"]
    assert run.read()["status"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["resume", "retry"])
async def test_inner_tool_delivers_current_round_only(single_expert, action):
    run = single_expert
    eid = run.read()["execution_id"]
    if action == "resume":
        await run.control("stop")
    else:
        await run.store.update(eid, status="interrupted", phase="owner_lost", owner={"pid": -1})
    await run.control(action)
    await run.store.reconcile()
    assert run.read()["owner"] == ge.lifecycle.current_runtime_owner()
    outer = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_invoke(outer)
    # DeepAgent and its inner ReActAgent use distinct callback contexts.
    args = {"execution_id": eid, "content": "Done", "attachments": [{"name": "report.md"}]}
    inputs = SimpleNamespace(tool_name="group_send_message", tool_call=SimpleNamespace(id="result", arguments=args))
    model = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_model_call(model)
    inner = SimpleNamespace(inputs=inputs, extra=model.extra.copy())
    await run.rail.before_tool_call(inner)
    assert not inner.extra.get("_skip_tool")
    posted = SimpleNamespace(message=SimpleNamespace(message_id="done"))
    run.backend.append_group_message = AsyncMock(return_value=posted)
    tool = GroupMessageTool(run.backend, run.rail.context, "Post")
    result = await tool.invoke(args)
    assert result.success
    await run.rail.after_tool_call(inner)
    await run.rail.after_invoke(outer)
    assert run.read()["status"] == "completed"
    assert run.read()["attachments"] == args["attachments"]
    run.backend.append_group_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_inner_tool_rechecks_round_when_resumed_again_before_publish(single_expert):
    run = single_expert
    await run.control("stop")
    await run.control("resume")
    outer = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_invoke(outer)
    args = {"execution_id": run.read()["execution_id"], "content": "Stale"}
    inputs = SimpleNamespace(tool_name="group_send_message", tool_call=SimpleNamespace(id="late", arguments=args))
    model = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_model_call(model)
    inner = SimpleNamespace(inputs=inputs, extra=model.extra.copy())
    await run.rail.before_tool_call(inner)
    assert not inner.extra.get("_skip_tool")
    await run.control("stop")
    await run.control("resume")
    run.backend.append_group_message = AsyncMock()
    result = await GroupMessageTool(run.backend, run.rail.context, "Post").invoke(args)
    assert not result.success
    run.backend.append_group_message.assert_not_awaited()
    await run.rail.after_tool_call(inner)
    await run.rail.after_invoke(outer)
    assert run.read()["status"] == "running"


@pytest.mark.asyncio
async def test_resumed_expert_still_requires_a_result(single_expert):
    run = single_expert
    await run.control("stop")
    await run.control("resume")
    await run.member_event("running")
    ctx = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_invoke(ctx)
    await run.rail.after_invoke(ctx)
    assert run.read()["phase"] == "result_not_submitted"
    with pytest.raises(gs.GroupError, match="interrupted"):
        await run.control("resume")


@pytest.mark.asyncio
async def test_single_expert_requires_resume_support_before_pausing(single_expert):
    run = single_expert
    del run.backend.resume_member
    original = run.read()
    with pytest.raises(gs.GroupError) as error:
        await run.control("stop")
    assert error.value.code == "UNSUPPORTED_RUNTIME"
    assert run.read() == original
    run.backend.pause_member.assert_not_awaited()


@pytest.mark.asyncio
async def test_single_expert_failed_pause_preserves_current_turn(single_expert):
    run = single_expert
    run.backend.pause_member.return_value = MemberOpResult.fail("pause rejected")
    with pytest.raises(gs.GroupError, match="pause rejected"):
        await run.control("stop")
    assert run.read()["status"] == "running"
    assert run.read()["phase"] == "executing"
    await run.rail.after_invoke(run.ctx)
    assert run.read()["status"] == "interrupted"


@pytest.mark.asyncio
async def test_team_card_stop_resume_and_retry_with_subtasks(service, monkeypatch):
    from jiuwenswarm.agents.harness.team import TeamManager

    group = await _make_group(service, kind="agent_group")
    store = ge.GroupExecutions(group["group_id"])
    record = (await store.create(["advisor"], "Original checklist task", "req-team"))[0]
    eid = record["execution_id"]
    await store.update(
        eid,
        execution_kind="team",
        status="running",
        phase="executing",
        team_id="group-expert-abc",
        team_session_id="group-run-abc",
        run_key="run-key-abc",
        private_team_key="run-key-abc",
        tasks={"t1": "completed", "t2": "in_progress", "t3": "blocked"},
        task_details={
            "t1": {"task_id": "t1", "title": "Draft", "member_id": "dev-1", "status": "completed"},
            "t2": {"task_id": "t2", "title": "Polish", "member_id": "dev-2", "status": "in_progress"},
            "t3": {"task_id": "t3", "title": "Merge", "member_id": "dev-3", "status": "blocked"},
        },
    )

    events: list[str] = []

    async def _pause_team(*, team_name: str, session_id: str):
        cur = store.get(eid)
        events.append(f"pause:{team_name}:{session_id}:{cur['status']}:epoch={cur.get('control_epoch')}")
        return True

    monkeypatch.setattr("openjiuwen.core.runner.Runner.pause_agent_team", _pause_team)
    interact = AsyncMock(return_value=SimpleNamespace(ok=True))
    monkeypatch.setattr("openjiuwen.core.runner.Runner.interact_agent_team", interact)

    # Stop card -> transitions to 'pausing' before pause_agent_team, awaits exiting worker, then settles to 'paused'.
    exiting_worker_done = False

    async def _dying_worker():
        nonlocal exiting_worker_done
        import asyncio
        await asyncio.sleep(0.01)
        exiting_worker_done = True

    import asyncio
    monkeypatch.setitem(gc._execution_workers, eid, asyncio.create_task(_dying_worker()))

    stopped = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": eid, "action": "stop"}},
        user_id="owner",
        channel_id="web",
    )
    assert exiting_worker_done is True
    assert stopped["execution"]["status"] == "paused"
    assert stopped["execution"]["tasks"] == {"t1": "completed", "t2": "paused", "t3": "blocked"}
    assert "paused_task_statuses" not in stopped["execution"]
    assert events == ["pause:group-expert-abc:group-run-abc:pausing:epoch=1"]

    # Stray late task_event while paused is ignored.
    await store.task_event(eid, {
        "event_type": "team.task",
        "event": {"type": "team.task.started", "task_id": "t2"},
    })
    assert store.get(eid)["tasks"]["t2"] == "paused"

    # Resume card -> restores paused subtask snapshot and spawns fresh worker with original task + resume query.
    manager = TeamManager()
    # A fast worker can unregister before the control request returns.
    register = Mock(wraps=manager.register_stream_task)
    monkeypatch.setattr(manager, "register_stream_task", register)
    tool = gc.RunTeam(SimpleNamespace(member_name="advisor"), SimpleNamespace(session_id=group["group_id"]), {})
    execute = AsyncMock()
    monkeypatch.setattr(gc.RunTeam, "_run", execute)
    monkeypatch.setitem(gc._private_run_tools, eid, tool)
    monkeypatch.setattr("jiuwenswarm.agents.harness.team.get_team_manager", lambda _ch: manager)

    resumed = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": eid, "action": "resume"}},
        user_id="owner",
        channel_id="web",
    )
    assert resumed["execution"]["status"] == "running"
    assert resumed["execution"]["tasks"] == {"t1": "completed", "t2": "in_progress", "t3": "blocked"}
    register.assert_called_once()
    session, worker = register.call_args.args
    assert session == "group-run-abc"
    await worker
    assert manager.get_stream_task(session) is None
    execute.assert_awaited_once()
    assert execute.await_args.args == ("run-key-abc", "Original checklist task")
    assert "resumed" in execute.await_args.kwargs["query"]
    interact.assert_not_awaited()

    # Mark failed -> retry reopens card, resets failed subtask to pending, and restarts worker cleanly.
    await store.update(
        eid,
        status="failed",
        phase="failed",
        tasks={"t1": "completed", "t2": "failed", "t3": "blocked"},
    )
    retried = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": eid, "action": "retry"}},
        user_id="owner",
        channel_id="web",
    )
    assert retried["execution"]["status"] == "running"
    assert retried["execution"]["tasks"] == {"t1": "completed", "t2": "pending", "t3": "blocked"}
    assert register.call_count == 2
    retry_session, worker2 = register.call_args.args
    assert retry_session == session
    assert worker2 is not worker
    await worker2
    assert manager.get_stream_task(session) is None
    assert execute.await_count == 2
    assert execute.await_args.args == ("run-key-abc", "Original checklist task")
    assert "retry" in execute.await_args.kwargs["query"]


@pytest.mark.asyncio
async def test_organization_and_owner_lost_team_cards_rejected(service, monkeypatch):
    group = await _make_group(service, kind="agent_group")
    store = ge.GroupExecutions(group["group_id"])

    # Organization card rejected in Phase 1 and marked controllable=False.
    await store.upsert_organization_card(
        "org-exec-1",
        title="Org work",
        task="Org work",
        organization_id="gorg-1",
        owner_member="advisor",
        team_id="org-expert-1",
        root_task_id="groot-1",
        tasks={"ot1": "in_progress"},
        task_details={"ot1": {"task_id": "ot1", "title": "Part 1", "member_id": "advisor"}},
        status="running",
        phase="executing",
        organization_plan_id="plan-1",
    )
    pub_org = await service.execution_get(
        group["group_id"], {"execution_id": "org-exec-1"}, user_id="owner", channel_id="web",
    )
    assert pub_org["controllable"] is False
    with pytest.raises(gs.GroupError) as org_err:
        await service.update(
            group["group_id"],
            {"execution_control": {"execution_id": "org-exec-1", "action": "stop"}},
            user_id="owner",
            channel_id="web",
        )
    assert org_err.value.code == "UNSUPPORTED_RUNTIME"

    # Reconciled post-restart owner_lost team card interrupts active subtasks and disables controls.
    record = (await store.create(["advisor"], "Team work", "req-reconcile"))[0]
    eid = record["execution_id"]
    await store.update(
        eid,
        execution_kind="team",
        team_id="group-expert-lost",
        team_session_id="group-run-lost",
        status="running",
        phase="executing",
        tasks={"t_done": "completed", "t_run": "in_progress", "t_block": "blocked"},
        task_details={
            "t_done": {"task_id": "t_done", "title": "Done", "status": "completed"},
            "t_run": {"task_id": "t_run", "title": "Running", "status": "in_progress"},
            "t_block": {"task_id": "t_block", "title": "Blocked", "status": "blocked"},
        },
    )
    monkeypatch.setattr(gs.lifecycle, "runtime_owner_alive", lambda _owner: False)
    await store.reconcile()

    pub = await service.execution_get(group["group_id"], {"execution_id": eid}, user_id="owner", channel_id="web")
    assert pub["controllable"] is False
    assert pub["tasks"] == {"t_done": "completed", "t_run": "interrupted", "t_block": "blocked"}
    with pytest.raises(gs.GroupError) as lost_err:
        await service.update(
            group["group_id"],
            {"execution_control": {"execution_id": eid, "action": "retry"}},
            user_id="owner",
            channel_id="web",
        )
    assert lost_err.value.code == "GROUP_BUSY"


@pytest.mark.asyncio
async def test_team_card_slow_stop_returns_pausing_then_settles_to_paused(service, monkeypatch):
    import asyncio

    group = await _make_group(service, kind="agent_group")
    store = ge.GroupExecutions(group["group_id"])
    record = (await store.create(["advisor"], "Long shell task", "req-slow-stop"))[0]
    eid = record["execution_id"]
    await store.update(
        eid,
        execution_kind="team",
        status="running",
        phase="executing",
        team_id="group-expert-slow",
        team_session_id="group-run-slow",
        run_key="run-key-slow",
        private_team_key="run-key-slow",
        tasks={"t1": "in_progress"},
        task_details={"t1": {"task_id": "t1", "title": "Build", "member_id": "dev-1", "status": "in_progress"}},
    )

    release_pause = asyncio.Event()

    async def _slow_pause_team(*, team_name: str, session_id: str):
        await release_pause.wait()
        return True

    monkeypatch.setattr(gtc, "_STOP_RPC_WAIT_SECONDS", 0.02)
    monkeypatch.setattr("openjiuwen.core.runner.Runner.pause_agent_team", _slow_pause_team)

    # RPC returns 'pausing' promptly instead of hitting the 30s frontend timeout.
    resp = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": eid, "action": "stop"}},
        user_id="owner",
        channel_id="web",
    )
    assert resp["execution"]["status"] == "pausing"

    # Duplicate stop while pausing is idempotent; resume is rejected until settled.
    dup = await service.update(
        group["group_id"],
        {"execution_control": {"execution_id": eid, "action": "stop"}},
        user_id="owner",
        channel_id="web",
    )
    assert dup["execution"]["status"] == "pausing"

    with pytest.raises(gs.GroupError) as resume_err:
        await service.update(
            group["group_id"],
            {"execution_control": {"execution_id": eid, "action": "resume"}},
            user_id="owner",
            channel_id="web",
        )
    assert resume_err.value.code == "CONFLICT"

    # Once background pause completes, card settles to 'paused'.
    stop_task = gtc._PENDING_STOP_TASKS.get(eid)
    assert stop_task is not None
    release_pause.set()
    await stop_task
    assert store.get(eid)["status"] == "paused"
    assert store.get(eid)["tasks"] == {"t1": "paused"}


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", ["after_tool_call", "on_tool_exception"])
async def test_cross_task_cleanup_revokes_turn_and_round(single_expert, callback):
    run = single_expert
    await run.control("stop")
    await run.control("resume")
    await run.rail.before_invoke(run.ctx)
    model = SimpleNamespace(agent=run.ctx.agent, extra={})
    await run.rail.before_model_call(model)
    args = {"execution_id": run.read()["execution_id"], "content": "Late"}
    inputs = SimpleNamespace(tool_name="group_send_message", tool_call=SimpleNamespace(id="late", arguments=args))
    turn = group_turn.GroupTurn(run.store.group_id, "advisor", "test", "direct")
    inner = SimpleNamespace(inputs=inputs, extra={**model.extra, group_turn.TURN_KEY: turn})
    await run.rail.before_tool_call(inner)
    assert not inner.extra.get("_skip_tool")
    assert group_turn.current_group_turn(run.store.group_id, "advisor") == turn
    await asyncio.create_task(getattr(run.rail, callback)(inner))
    assert group_turn.current_group_turn(run.store.group_id, "advisor") is None
    run.backend.append_group_message = AsyncMock()
    result = await GroupMessageTool(run.backend, run.rail.context, "Post").invoke(args)
    assert not result.success
    run.backend.append_group_message.assert_not_awaited()
    assert run.read()["status"] == "running"


@pytest.mark.asyncio
async def test_parallel_group_turn_cleanup_preserves_sibling():
    first_closed = asyncio.Event()
    second_bound = asyncio.Event()

    async def worker(name):
        turn = group_turn.GroupTurn("group", "advisor", name, "direct")
        binding = group_turn.bind_group_turn(turn)
        if name == "second":
            second_bound.set()
            await first_closed.wait()
        else:
            await second_bound.wait()
        try:
            assert group_turn.current_group_turn("group", "advisor") == turn
        finally:
            group_turn.reset_group_turn(binding)
            first_closed.set()

    await asyncio.gather(worker("first"), worker("second"))


@pytest.mark.asyncio
async def test_retry_legacy_mailbox_only_when_native_missing(single_expert):
    run = single_expert
    eid = run.read()["execution_id"]
    await run.store.update(eid, status="failed", phase="failed", error_code="TASK_NOT_DELIVERED")
    send = AsyncMock(return_value=True)
    run.backend.message_manager = SimpleNamespace(send_message=send)
    run.backend.resume_member.side_effect = RuntimeError("native failure")
    with pytest.raises(RuntimeError, match="native failure"):
        await run.control("retry")
    send.assert_not_awaited()
    assert run.read()["status"] == "failed"
    del run.backend.resume_member
    await run.control("retry")
    send.assert_awaited_once()
    assert send.await_args.kwargs["to_member_name"] == "advisor"
    assert eid in send.await_args.kwargs["content"]
    assert run.read()["status"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "rejected", "exception"])
async def test_legacy_retry_failure_keeps_original_card(single_expert, failure):
    run = single_expert
    eid = run.read()["execution_id"]
    owner = {"pid": -1}
    await run.store.update(
        eid, status="interrupted", phase="owner_lost", owner=owner, error_code="EXECUTION_OWNER_LOST",
    )
    del run.backend.resume_member
    if failure != "missing":
        send = AsyncMock(return_value=False)
        if failure == "exception":
            send.side_effect = RuntimeError("offline")
        run.backend.message_manager = SimpleNamespace(send_message=send)
    with pytest.raises(gs.GroupError) as error:
        await run.control("retry")
    assert error.value.code == ("UNSUPPORTED_RUNTIME" if failure == "missing" else "GROUP_BUSY")
    record = run.read()
    assert record["status"] == "interrupted"
    assert record["phase"] == "owner_lost"
    assert record["owner"] == owner
    assert record["error_code"] == "EXECUTION_OWNER_LOST"
