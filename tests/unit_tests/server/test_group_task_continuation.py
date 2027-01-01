"""Private-team background ownership, interaction, continuation and provenance."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.agents.swarm import group_chat as gc, assembly
from jiuwenswarm.agents.swarm.group_execution import GroupTaskPolicyRail
from jiuwenswarm.server.runtime.group_execution import GroupExecutions
from jiuwenswarm.server.runtime import group_service as gs
from tests.unit_tests.server.test_group_service import service, create


@pytest.fixture
async def private_run(service, tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness import team
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.agents.swarm import group_org_bootstrap as bootstrap

    # The group and run IDs repeat across tests, but each test owns a new event loop.
    # Keep session queues and proxy handles local, including during worker teardown.
    for name in ("_execution_workers", "_session_tails", "_private_run_tools", "_private_runs", "_results"):
        monkeypatch.setattr(gc, name, {})
    monkeypatch.setattr(gc, "_waiting_runs", set())
    for name in ("_proxy_backends", "_proxy_tools", "_member_turns"):
        monkeypatch.setattr(bootstrap, name, {})
    manager = TeamManager()
    monkeypatch.setattr(team, "get_team_manager", lambda *args: manager)
    monkeypatch.setattr(assembly, "resolve_team_extension_skill_dirs", AsyncMock(return_value=()))
    monkeypatch.setattr(assembly, "enrich_team_spec_for_swarm", lambda *args, **kwargs: None)
    monkeypatch.setattr(gc.Runner, "pause_agent_team", AsyncMock(return_value=True))
    from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

    pushes = AsyncMock(return_value=True)
    monkeypatch.setattr(WebSocketGatewayPushTransport, "send_push", pushes)
    group = await create(service, members=[{"kind": "agent_group", "id": "group", "member_name": "advisor"}])
    raw = gs.read_group(group["group_id"])
    tool = next(t for t in raw["compiled"]["advisor"]["template"]["tools"] if t["type"] == gc.RUN_TEAM)
    backend = SimpleNamespace(
        member_name="advisor", team_name=group["team_name"], conversation_mode="group_chat",
        group_conversation=AsyncMock(return_value=SimpleNamespace(history_path=tmp_path / "history.jsonl")),
        append_group_message=AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(message_id="result"))),
    )
    context = SimpleNamespace(
        session_id=group["group_id"], channel_id="web", mode="team", user_id="owner",
        trusted_dirs=None, project_dir=None, member_name="advisor",
    )
    store = GroupExecutions(group["group_id"])
    child_spec = dict(tool["params"]["child_spec"])
    child_spec["workspace"] = {"root_path": str(tmp_path / "private-workspace")}
    proxy = gc.RunTeam(backend, context, child_spec)
    value = SimpleNamespace(proxy=proxy, backend=backend, context=context, store=store, manager=manager, pushes=pushes)
    yield value
    workers = set(gc._execution_workers.values())
    for record in store.read().values():
        worker = manager.get_stream_task(record.get("team_session_id"))
        if worker is not None:
            workers.add(worker)
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


def private_session(run, output):
    return run.store.get(output.data["execution_id"])["team_session_id"]


async def wait_worker(run, accepted):
    assert accepted.success, accepted.error
    execution_id = accepted.data["execution_id"]
    # A queued continuation shares a session with its predecessor, not its worker.
    worker = gc._execution_workers.get(execution_id)
    # A fast failure can finish and unregister before the test observes it.
    if worker is not None:
        await asyncio.wait_for(asyncio.shield(worker), 2)
    return run.store.get(execution_id)


def posted_errors(run):
    return [call.args[1] for call in run.backend.append_group_message.await_args_list]


async def submit_private(child, *, task=False):
    key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
    execution_id = gc._private_runs[key]["execution_id"]
    if task:
        started = await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})
        assert started.success
    output = await gc.CompleteTeamRun(key).invoke({"result": "Final", "execution_id": execution_id})
    assert output.success


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_background_proxy_remains_available_and_adjusts_same_execution(private_run, monkeypatch):
    run = private_run
    started = asyncio.Event()
    release = asyncio.Event()

    async def stream(child, inputs, *, session):
        started.set()
        await release.wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    # The release event verifies that acceptance precedes completion without a lock timing assumption.
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    assert accepted.success and accepted.data["accepted"]
    await started.wait()
    key = accepted.data["execution_id"]
    await GroupTaskPolicyRail(run.context).after_invoke(None)
    assert run.store.get(key)["status"] == "running"
    # A subsequent model invocation can use the adjustment tool while the private worker waits.
    delivered = AsyncMock(return_value=SimpleNamespace(ok=True, reason=None))
    monkeypatch.setattr(gc.Runner, "interact_agent_team", delivered)
    adjusted = await run.proxy.invoke({
        "execution_id": key, "action": "update", "content": "Focus on compatibility",
    })
    assert adjusted.success and adjusted.data["instruction_delivered"]
    assert delivered.await_args.kwargs["session_id"] == private_session(run, accepted)
    assert delivered.await_args.args[0].body == "Focus on compatibility"
    repeat = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    assert repeat.data["execution_id"] == key and len(run.store.read()) == 1
    worker = run.manager.get_stream_task(private_session(run, accepted))
    release.set()
    await worker
    assert run.store.get(key)["status"] == "completed"
    assert run.store.get(key)["presentation"] == "message"
    assert key not in gc._private_run_tools


@pytest.mark.asyncio
async def test_continuation_reuses_team_session_but_not_card_or_observation(private_run, monkeypatch):
    run = private_run
    calls = []

    async def stream(child, inputs, *, session):
        calls.append((child.team_name, session, child.workspace.root_path, inputs))
        await submit_private(child, task=len(calls) == 1)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    original = await wait_worker(run, first)
    second = await run.proxy.invoke({
        "run_id": "two", "task": "Answer one follow-up question",
        "continue_from_execution_id": original["execution_id"],
    })
    followup = await wait_worker(run, second)
    assert first.data["execution_id"] != second.data["execution_id"]
    assert calls[0][:3] == calls[1][:3]
    assert calls[1][3]["query"] == "Answer one follow-up question"
    assert original["presentation"] == "card"
    assert followup["presentation"] == "message"
    assert followup["previous_execution_id"] == original["execution_id"]
    assert run.store.get(original["execution_id"])["status"] == "completed"
    assert len(run.store.read()) == 2
    run.backend.append_group_message.assert_awaited()


@pytest.mark.asyncio
async def test_cancel_waits_for_private_stream_cleanup_and_preserves_card(private_run, monkeypatch):
    run = private_run
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def stream(child, inputs, *, session):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    await started.wait()
    result = await run.proxy.invoke({
        "execution_id": accepted.data["execution_id"], "action": "cancel", "reason": "No longer needed",
    })
    assert result.success and result.data["status"] == "cancelled"
    assert stopped.is_set()
    assert run.store.get(accepted.data["execution_id"])["cancellation_reason"] == "No longer needed"
    assert accepted.data["execution_id"] not in gc._private_run_tools
    assert run.manager.get_stream_task(private_session(run, accepted)) is None
    run.backend.append_group_message.assert_not_awaited()
    assert not gc._results and not gc._private_runs


@pytest.mark.asyncio
async def test_adjustment_rejects_delivery_failure_and_wrong_member(private_run, monkeypatch):
    run = private_run
    started = asyncio.Event()

    async def stream(child, inputs, *, session):
        started.set()
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    await started.wait()
    key = accepted.data["execution_id"]
    delivered = AsyncMock(return_value=SimpleNamespace(ok=False, reason="not_active"))
    monkeypatch.setattr(gc.Runner, "interact_agent_team", delivered)
    tool = run.proxy
    result = await tool.invoke({"execution_id": key, "action": "update", "content": "Change"})
    assert not result.success and "not_active" in result.error
    assert not run.store.get(key).get("adjustments")
    outsider = gc.RunTeam(SimpleNamespace(
        member_name="other", conversation_mode="group_chat",
    ), run.context, run.proxy.child_spec)
    denied = await outsider.invoke({"execution_id": key, "action": "cancel"})
    assert not denied.success
    assert run.store.get(key)["status"] == "running"


@pytest.mark.asyncio
async def test_unknown_continuation_does_not_create_orphan_card(private_run):
    run = private_run
    result = await run.proxy.invoke({
        "run_id": "one", "task": "Research", "continue_from_execution_id": "missing",
    })
    assert not result.success and run.store.read() == {}


@pytest.mark.asyncio
async def test_stale_result_cannot_complete_a_followup(private_run, monkeypatch):
    run = private_run
    count = 0
    followup_started = asyncio.Event()
    release = asyncio.Event()

    async def stream(child, inputs, *, session):
        nonlocal count
        count += 1
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        if count == 2:
            followup_started.set()
            await release.wait()
            rejected = await gc.CompleteTeamRun(key).invoke({
                "result": "Stale", "execution_id": first.data["execution_id"],
            })
            assert not rejected.success
            assert not gc._results[key].done()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "First"})
    await wait_worker(run, first)
    second = await run.proxy.invoke({
        "run_id": "two", "task": "Second", "continue_from_execution_id": first.data["execution_id"],
    })
    await asyncio.wait_for(followup_started.wait(), 2)
    repeat = await run.proxy.invoke({
        "run_id": "two", "task": "Second", "continue_from_execution_id": first.data["execution_id"],
    })
    assert repeat.success and repeat.data["execution_id"] == second.data["execution_id"]
    release.set()
    result = await wait_worker(run, second)
    assert result["status"] == "completed" and result["result"] == "Final"


@pytest.mark.asyncio
async def test_background_failure_and_pause_failure_are_not_success(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        yield SimpleNamespace(payload={"event_type": "team.error"})

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "First"})
    assert (await wait_worker(run, accepted))["status"] == "failed"
    # The proxy reports the failure in the group instead of going silent.
    assert posted_errors(run) == ["执行失败：expert-team execution failed"]
    assert run.backend.append_group_message.await_args.kwargs["client_message_id"] == (
        f"execution-error-{accepted.data['execution_id']}"
    )

    async def success(child, inputs, *, session):
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", success)
    monkeypatch.setattr(gc.Runner, "pause_agent_team", AsyncMock(return_value=False))
    second = await run.proxy.invoke({"run_id": "two", "task": "Second"})
    assert (await wait_worker(run, second))["status"] == "failed"
    assert posted_errors(run)[-1] == "执行失败：private team could not be paused"
    assert all(text.startswith("执行失败") for text in posted_errors(run))


@pytest.mark.asyncio
async def test_one_proxy_runs_unrelated_tasks_in_concurrent_private_sessions(private_run, monkeypatch):
    run = private_run
    started, release = {}, {}

    async def stream(child, inputs, *, session):
        started[inputs["query"]].set()
        await release[inputs["query"]].wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    for task in ("First", "Second", "Third"):
        started[task], release[task] = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "First"})
    second = await run.proxy.invoke({"run_id": "two", "task": "Second"})
    third = await run.proxy.invoke({"run_id": "three", "task": "Third"})
    assert first.success and second.success and third.success
    await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started.values())), 2)
    ids = [output.data["execution_id"] for output in (first, second, third)]
    assert len(set(ids)) == 3
    assert len({private_session(run, output) for output in (first, second, third)}) == 3
    assert [record["execution_id"] for record in run.store.background_runs("advisor")] == ids
    assert run.store.active("advisor") is None

    cancelled = await run.proxy.invoke({"execution_id": ids[1], "action": "cancel"})
    assert cancelled.success and cancelled.data["status"] == "cancelled"
    assert run.store.get(ids[0])["status"] == "running"
    assert run.store.get(ids[2])["status"] == "running"

    release["Third"].set()
    assert (await wait_worker(run, third))["status"] == "completed"
    assert run.store.get(ids[0])["status"] == "running"
    release["First"].set()
    assert (await wait_worker(run, first))["status"] == "completed"
    assert run.store.background_runs("advisor") == []


@pytest.mark.asyncio
async def test_continuation_of_a_busy_private_team_queues_on_its_session(private_run, monkeypatch):
    run = private_run
    release = {"Implement": asyncio.Event(), "Test": asyncio.Event()}
    queries, sessions = [], []

    async def stream(child, inputs, *, session):
        queries.append(inputs["query"])
        sessions.append(session)
        task = inputs["query"].split("\n", 1)[0]
        if task in release:
            await release[task].wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "Analyse"})
    await wait_worker(run, first)
    source = first.data["execution_id"]
    follow = await run.proxy.invoke({"action": "continue", "run_id": "two", "content": "Implement", "execution_id": source})
    await asyncio.sleep(0)
    later = await run.proxy.invoke({"action": "continue", "run_id": "three", "content": "Test", "execution_id": source})
    assert follow.success and not follow.data["queued"]
    assert later.success and later.data["queued"]
    assert run.store.get(later.data["execution_id"])["phase"] == "waiting_for_team"
    retry = await run.proxy.invoke({"action": "continue", "run_id": "three", "content": "Test", "execution_id": source})
    assert retry.success and retry.data["queued"]

    # An adjustment to a queued run is delivered with its task once the session is free.
    adjusted = await run.proxy.invoke({
        "action": "update", "execution_id": later.data["execution_id"], "content": "Cover edge cases",
    })
    assert adjusted.success and adjusted.data["queued"] and not adjusted.data["instruction_delivered"]
    assert queries == ["Analyse", "Implement"]

    release["Implement"].set()
    release["Test"].set()
    # Wait for the queued execution while the preceding one still owns the session.
    done = await wait_worker(run, later)
    assert run.store.get(follow.data["execution_id"])["status"] == "completed"
    assert done["status"] == "completed"
    assert queries[2] == "Test\n\nAdditional instructions:\n- Cover edge cases"
    assert len(set(sessions)) == 1
    assert all(item["delivered"] for item in done["adjustments"])


@pytest.mark.asyncio
async def test_cancelling_a_queued_run_leaves_the_running_one(private_run, monkeypatch):
    run = private_run
    release = asyncio.Event()
    queries = []

    async def stream(child, inputs, *, session):
        queries.append(inputs["query"])
        if inputs["query"] != "Analyse":
            await release.wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "Analyse"})
    await wait_worker(run, first)
    source = first.data["execution_id"]
    running = await run.proxy.invoke({"action": "continue", "run_id": "two", "content": "Implement", "execution_id": source})
    queued = await run.proxy.invoke({"action": "continue", "run_id": "three", "content": "Test", "execution_id": source})
    cancelled = await run.proxy.invoke({"action": "cancel", "execution_id": queued.data["execution_id"]})
    assert cancelled.success and cancelled.data["status"] == "cancelled"
    assert run.store.get(running.data["execution_id"])["status"] == "running"
    release.set()
    assert (await wait_worker(run, running))["status"] == "completed"
    assert queries == ["Analyse", "Implement"]


@pytest.mark.asyncio
async def test_proxy_holds_at_most_five_unfinished_private_runs(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = [await run.proxy.invoke({"run_id": f"run-{index}", "task": f"Task {index}"}) for index in range(5)]
    assert all(output.success for output in accepted)
    sixth = await run.proxy.invoke({"run_id": "run-5", "task": "Task 5"})
    assert not sixth.success and "limit" in sixth.error
    assert len(run.store.read()) == 5
    # A retry of an accepted run is not a new task.
    assert (await run.proxy.invoke({"run_id": "run-0", "task": "Task 0"})).success
    await run.proxy.invoke({"action": "cancel", "execution_id": accepted[0].data["execution_id"]})
    assert (await run.proxy.invoke({"run_id": "run-5", "task": "Task 5"})).success


@pytest.mark.asyncio
async def test_outer_delivery_failure_does_not_fail_a_queued_private_run(private_run, monkeypatch):
    run = private_run
    release = asyncio.Event()

    async def stream(child, inputs, *, session):
        if inputs["query"] != "Analyse":
            await release.wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "Analyse"})
    await wait_worker(run, first)
    source = first.data["execution_id"]
    await run.proxy.invoke({"action": "continue", "run_id": "two", "content": "Implement", "execution_id": source})
    queued = await run.proxy.invoke({"action": "continue", "run_id": "three", "content": "Test", "execution_id": source})
    await run.store.fail_pending(list(run.store.read()), "delivery_failed", include_accepted=True)
    assert run.store.get(queued.data["execution_id"])["status"] == "queued"
    await gc.cancel_waiting_runs([queued.data["execution_id"]])
    assert queued.data["execution_id"] not in gc._execution_workers


@pytest.mark.asyncio
async def test_proxy_prompt_lists_every_running_private_run(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "First"})
    second = await run.proxy.invoke({"run_id": "two", "task": "Second"})
    sections = {}
    builder = SimpleNamespace(
        remove_section=lambda name: sections.pop(name, None),
        add_section=lambda section: sections.__setitem__(section.name, section),
    )
    ctx = SimpleNamespace(agent=SimpleNamespace(system_prompt_builder=builder, ability_manager=None))
    await GroupTaskPolicyRail(run.context).before_invoke(ctx)
    content = sections["group_task_policy"].content["en"]
    assert "run concurrently" in content
    assert first.data["execution_id"] in content and second.data["execution_id"] in content
    assert "Assigned execution" not in content


@pytest.mark.asyncio
async def test_run_binds_the_assigned_task_and_runs_other_tasks_beside_it(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    assigned = (await run.store.create(["advisor"], "Assigned work", "client-message", defer_card=True))[0]
    other = await run.proxy.invoke({"run_id": "side", "task": "Unrelated work"})
    assert other.success and other.data["execution_id"] != assigned["execution_id"]
    bound = await run.proxy.invoke({"run_id": "main", "task": "Assigned work"})
    assert bound.success and bound.data["execution_id"] == assigned["execution_id"]
    assert run.store.get(assigned["execution_id"])["background"]
    assert len(run.store.read()) == 2


@pytest.mark.asyncio
async def test_member_removal_releases_failed_run_handle(private_run, service, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        yield SimpleNamespace(payload={"event_type": "team.error"})

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "failed", "task": "Research"})
    record = await wait_worker(run, accepted)
    assert record["status"] == "failed"
    assert record["execution_id"] in gc._private_run_tools
    await service.remove_member(
        run.context.session_id, {"member_name": "advisor", "client_request_id": "remove-advisor"},
        user_id="owner", channel_id="web", request_id="remove",
    )
    assert record["execution_id"] not in gc._private_run_tools


@pytest.mark.asyncio
async def test_group_delete_stops_worker_even_before_run_ticket_is_written(private_run, service, monkeypatch):
    run = private_run

    async def not_started(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(run.proxy, "_run", not_started)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "First"})
    worker = run.manager.get_stream_task(private_session(run, accepted))
    service.manager_factory = lambda _: run.manager
    result = await service.delete(run.context.session_id, user_id="owner", channel_id="web")
    assert result["deleted"]
    assert worker.done()
    assert accepted.data["execution_id"] not in gc._private_run_tools
    assert gs.read_group(run.context.session_id) is None


@pytest.mark.asyncio
async def test_two_proxies_keep_interleaved_task_events_on_their_own_cards(private_run, service, monkeypatch):
    run = private_run
    await service.add_member(
        run.context.session_id,
        {"member": {"kind": "agent_group", "id": "group", "member_name": "other"}},
        user_id="owner", channel_id="web", request_id="add-other",
    )
    other_backend = SimpleNamespace(**{**vars(run.backend), "member_name": "other"})
    other_context = SimpleNamespace(**{**vars(run.context), "member_name": "other"})
    other = gc.RunTeam(other_backend, other_context, run.proxy.child_spec)
    ready = asyncio.Event()
    release = asyncio.Event()
    started = []

    async def stream(child, inputs, *, session):
        started.append(session)
        yield SimpleNamespace(payload={"event_type": "team.task", "event": {
            "task_id": "same-local-id", "title": inputs["query"], "status": "in_progress",
            "team_id": child.team_name,
        }})
        if len(started) == 2:
            ready.set()
        await release.wait()
        await submit_private(child)
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "First task"})
    second = await other.invoke({"run_id": "one", "task": "Second task"})
    workers = [run.manager.get_stream_task(private_session(run, result)) for result in (first, second)]
    try:
        await asyncio.wait_for(ready.wait(), 2)
        assert private_session(run, first) != private_session(run, second)
        records = [run.store.get(result.data["execution_id"]) for result in (first, second)]
        assert records[0]["task_details"]["same-local-id"]["title"] == "First task"
        assert records[1]["task_details"]["same-local-id"]["title"] == "Second task"
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*workers), 2)
    assert all(run.store.get(result.data["execution_id"])["status"] == "completed" for result in (first, second))


@pytest.mark.asyncio
async def test_core_member_execution_counts_participation_without_native_worker_rail(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        yield SimpleNamespace(payload={"event_type": "team.member", "event": {
            "type": "team.member.execution_changed", "member_id": "cli-worker", "new_status": "running",
        }})
        await submit_private(child)
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    result = await wait_worker(run, accepted)
    assert result["presentation"] == "message"

@pytest.mark.asyncio
async def test_pushes_and_queries_hide_internal_fields_without_losing_runtime_state(service, monkeypatch):
    from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

    sender = AsyncMock(return_value=True)
    monkeypatch.setattr(WebSocketGatewayPushTransport, "send_push", sender)
    group = await create(service, members=[{"kind": "agent_group", "id": "group", "member_name": "advisor"}])
    store = GroupExecutions(group["group_id"])
    record = (await store.create(["advisor"], "Research", "one"))[0]
    key = record["execution_id"]
    internal = {
        "participants": ["worker"], "build_team_called": True,
        "previous_execution_id": "old", "team_session_id": "private-session", "background": True,
        "private_team_key": "private-key",
    }
    await store.update(key, **internal)
    snapshot = await service.execution_get(
        group["group_id"], {"execution_id": key}, user_id="owner", channel_id="web",
    )
    page = await service.execution_list(group["group_id"], {}, user_id="owner", channel_id="web")
    assert not internal.keys() & snapshot.keys()
    assert not internal.keys() & page["executions"][0].keys()
    assert "result_source" not in snapshot
    backend = SimpleNamespace(
        member_name="advisor",
        append_group_message=AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(message_id="final"))),
    )
    await store.finish(key, backend, "Done", [])
    for call in sender.await_args_list:
        assert not internal.keys() & call.args[0]["payload"].keys()
    assert store.get(key)["team_session_id"] == "private-session"
    assert store.get(key)["background"] is True
    assert store.get(key)["previous_execution_id"] == "old"


@pytest.mark.asyncio
@pytest.mark.parametrize("substantive", [False, True])
async def test_unified_start_creates_card_only_for_substantive_work(private_run, service, monkeypatch, substantive):
    run = private_run
    entered = asyncio.Event()
    release = asyncio.Event()

    async def stream(child, inputs, *, session):
        entered.set()
        await release.wait()
        await submit_private(child, task=substantive)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"action": "start", "run_id": "one", "content": "Review this"})
    assert accepted.success
    await entered.wait()
    assert run.pushes.await_count == 0
    page = await service.execution_list(
        run.context.session_id, {}, user_id="owner", channel_id="web",
    )
    assert page["total"] == 0
    release.set()
    result = await wait_worker(run, accepted)
    assert result["status"] == "completed"
    events = [call.args[0]["payload"]["event_type"] for call in run.pushes.await_args_list]
    if substantive:
        assert events[0] == "group.execution.created"
        assert events[-1] == "group.execution.updated"
        assert events.count("group.execution.created") == 1
    else:
        assert events == []
    run.backend.append_group_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_unified_continue_reuses_direct_answer_context(private_run, monkeypatch):
    run = private_run
    sessions = []

    async def stream(child, inputs, *, session):
        sessions.append(session)
        await submit_private(child, task=len(sessions) == 2)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"action": "start", "run_id": "one", "content": "Explain"})
    original = await wait_worker(run, first)
    second = await run.proxy.invoke({
        "action": "continue", "run_id": "two", "content": "Implement it",
        "execution_id": original["execution_id"],
    })
    assert second.success
    result = await wait_worker(run, second)
    assert sessions[0] == sessions[1]
    assert original["execution_id"] != result["execution_id"]
    assert original["presentation"] == "message"
    assert result["presentation"] == "card"


@pytest.mark.asyncio
async def test_private_work_gate_and_stale_start(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        execution_id = gc._private_runs[key]["execution_id"]
        policy = gc.PrivateTaskPolicy(None, key)
        bootstrap = SimpleNamespace(
            inputs=SimpleNamespace(tool_name="build_team", tool_call=None), extra={},
        )
        await policy.before_tool_call(bootstrap)
        assert not bootstrap.extra
        ctx = SimpleNamespace(
            inputs=SimpleNamespace(tool_name="create_task", tool_call=None), extra={},
        )
        await policy.before_tool_call(ctx)
        assert ctx.extra["_skip_tool"]
        stale = await gc.BeginTeamTask(key).invoke({"execution_id": "old"})
        assert not stale.success
        started = await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})
        assert started.success
        repeated = await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})
        assert repeated.success
        ctx.extra.clear()
        await policy.before_tool_call(ctx)
        assert not ctx.extra
        await submit_private(child)
        late = await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})
        assert not late.success
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"action": "start", "run_id": "one", "content": "Work"})
    result = await wait_worker(run, accepted)
    assert result["status"] == "completed"
    events = [call.args[0]["payload"]["event_type"] for call in run.pushes.await_args_list]
    assert events.count("group.execution.created") == 1


@pytest.mark.asyncio
async def test_read_group_removes_retired_task_tools(service):
    import json

    group = await create(service, members=[{"kind": "agent_group", "id": "group", "member_name": "advisor"}])
    path = gs.group_path(group["group_id"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["compiled"]["advisor"]["template"]["tools"].extend([
        {"type": "swarm.group_adjust_task"}, {"type": "swarm.group_submit_task"},
    ])
    path.write_text(json.dumps(state), encoding="utf-8")
    loaded = gs.read_group(group["group_id"])
    tools = loaded["compiled"]["advisor"]["template"]["tools"]
    retired = {"swarm.group_adjust_task", "swarm.group_submit_task"}
    assert all(tool["type"] not in retired for tool in tools)
    assert any(tool["type"] == gc.RUN_TEAM for tool in tools)


@pytest.mark.asyncio
async def test_private_leader_question_waits_for_answer_without_ending_execution(private_run, service, monkeypatch):
    import json
    from openjiuwen.core.foundation.llm import ToolCall
    from jiuwenswarm.agents.swarm.group_questions import GroupAskUserRail
    from jiuwenswarm.server.runtime.group_questions import GroupQuestions

    run = private_run
    asked = asyncio.Event()
    resumed = asyncio.Event()

    class Owner:
        async def send(self, query):
            assert query.user_inputs["private-question"]["answers"] == {"Budget?": "Low"}
            resumed.set()

    owner = Owner()

    async def stream(child, inputs, *, session):
        context = SimpleNamespace(session_id=session, member_name="team_leader", language="en")
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        current = gc._private_runs[key]
        rail = GroupAskUserRail(context, {"group_id": run.context.session_id,
                                         "member_name": "advisor", "execution_id": current["execution_id"]})
        ctx = SimpleNamespace(agent=owner)
        await rail.before_invoke(ctx)
        call = ToolCall(id="private-question", type="function", name="ask_user", arguments=json.dumps({
            "questions": [{"question": "Budget?", "options": [{"label": "Low"}, {"label": "High"}]}],
        }))
        await rail.resolve_interrupt(ctx, call, None)
        yield SimpleNamespace(payload={"event_type": "team.idle"})
        asked.set()
        await resumed.wait()
        await submit_private(child, task=True)
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"action": "start", "run_id": "question", "content": "Plan a trip"})
    await asyncio.wait_for(asked.wait(), 2)
    pending = service.get(run.context.session_id, user_id="owner", channel_id="web")["pending_questions"]
    assert len(pending) == 1
    record = run.store.get(accepted.data["execution_id"])
    assert record["status"] == "running" and record["presentation"] == "message"
    await GroupQuestions(run.context.session_id).answer(
        pending[0]["request_id"], [{"question": "Budget?", "selected_options": ["Low"]}],
    )
    result = await wait_worker(run, accepted)
    assert result["status"] == "completed" and result["presentation"] == "card"
    assert GroupQuestions(run.context.session_id).pending() == []
    run.backend.append_group_message.assert_awaited_once()


def _join_live_organization(run, monkeypatch, *, direct_message=None):
    """Put the proxy in a running organization it has already joined."""
    from jiuwenswarm.agents.swarm import group_org_bootstrap as bootstrap

    monkeypatch.setattr(bootstrap, "_accepted_plans", set())

    gid = run.context.session_id
    gs.add_group_organization_plan(gid, {
        "plan_id": "msg-org", "members": ["lead", "advisor"], "owner_member": "lead",
        "organization_id": "org-1", "body": "Joint launch review", "status": "running",
        "created_at": bootstrap._now_ms(),
    })
    bootstrap.claim_organization_plan(gid, "msg-org", "advisor")
    if direct_message is not None:
        gs.add_group_direct_route(gid, {"plan_id": direct_message, "members": ["advisor"]})
    return bootstrap


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [False, True])
async def test_unrelated_task_during_organization_opens_a_private_run(private_run, monkeypatch, direct):
    run = private_run
    bootstrap = _join_live_organization(run, monkeypatch, direct_message="msg-mixed" if direct else None)
    joined = AsyncMock(side_effect=AssertionError("must not join the organization again"))
    monkeypatch.setattr(bootstrap, "run_organization_member", joined)
    bootstrap.bind_member_turn(run.context.session_id, "advisor", "msg-mixed" if direct else "msg-single")

    async def stream(child, inputs, *, session):
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    output = await run.proxy.invoke({"run_id": "side", "task": "Unrelated research"})
    assert output.success and output.data["accepted"]
    record = run.store.get(output.data["execution_id"])
    assert record["background"] and record["task"] == "Unrelated research"
    # The proxy may answer this message in the group while the organization runs.
    assert bootstrap.group_reply_block_reason(
        run.context.session_id, "advisor", message_id="msg-mixed" if direct else "msg-single",
    ) is None
    assert bootstrap.group_reply_block_reason(run.context.session_id, "advisor", message_id="msg-org")


@pytest.mark.asyncio
async def test_related_request_reaches_the_proxys_own_organization_instance(private_run, monkeypatch):
    run = private_run
    bootstrap = _join_live_organization(run, monkeypatch)
    gid = run.context.session_id
    card_id = bootstrap.organization_execution_id(gid, "msg-org")
    records = run.store.read()
    records[card_id] = {
        "execution_id": card_id, "execution_kind": "organization", "member_name": None,
        "owner_member": "lead", "presentation": "card", "task": None, "title": "Joint launch review",
        "status": "running", "phase": "executing", "revision": 1, "created_at": 1.0, "updated_at": 1.0,
    }
    run.store.save(records)
    delivered = AsyncMock(return_value=SimpleNamespace(ok=True, reason=None))
    monkeypatch.setattr(gc.Runner, "interact_agent_team", delivered)

    sections = {}
    builder = SimpleNamespace(
        remove_section=lambda name: sections.pop(name, None),
        add_section=lambda section: sections.__setitem__(section.name, section),
    )
    ctx = SimpleNamespace(agent=SimpleNamespace(system_prompt_builder=builder, ability_manager=None))
    await GroupTaskPolicyRail(run.context).before_invoke(ctx)
    assert card_id in sections["group_task_policy"].content["en"]

    updated = await run.proxy.invoke({"action": "update", "execution_id": card_id, "content": "Add a rollback plan"})
    assert updated.success and updated.data["instruction_delivered"]
    assert delivered.await_args.kwargs == {
        "team_name": bootstrap.instance_team_id(gid, "advisor"), "session_id": gid,
    }
    assert delivered.await_args.args[0].body == "Add a rollback plan"
    cancelled = await run.proxy.invoke({"action": "cancel", "execution_id": card_id})
    assert not cancelled.success
    # A proxy outside that organization cannot steer it.
    bootstrap.release_organization_plan_claim(gid, "msg-org", "advisor")
    rejected = await run.proxy.invoke({"action": "update", "execution_id": card_id, "content": "Hijack"})
    assert not rejected.success and delivered.await_count == 1


def _leader(chunk_type, **payload):
    return SimpleNamespace(type=chunk_type, role=gc.TeamRole.LEADER, payload=payload)


IDLE = SimpleNamespace(type="message", role=gc.TeamRole.LEADER, payload={"event_type": "team.idle"})


@pytest.mark.asyncio
async def test_plain_text_leader_reply_completes_the_task(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        yield _leader("llm_output", content="Let me check. ")
        yield _leader("tool_call", name="read_file")
        yield _leader("tool_result", result="done")
        yield _leader("llm_output", content="Already ")
        yield _leader("llm_output", content="delivered.")
        yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Anything left?"})
    record = await wait_worker(run, accepted)
    assert record["status"] == "completed"
    assert record["result"] == "Already delivered."
    # A direct answer stays an ordinary group message, with no task card.
    assert record["presentation"] == "message"
    assert run.backend.append_group_message.await_args.args[1] == "Already delivered."


@pytest.mark.asyncio
@pytest.mark.parametrize("chunks", [
    [_leader("llm_output", content="Working on it."), _leader("tool_call", name="read_file")],
    [_leader("llm_output", content="\n\n[Retry 1/3] rate limited\n\n", retrying=True)],
    [SimpleNamespace(type="llm_output", role=gc.TeamRole.TEAMMATE, payload={"content": "Teammate note"})],
    [],
])
async def test_idle_without_any_leader_reply_still_fails(private_run, monkeypatch, chunks):
    run = private_run

    async def stream(child, inputs, *, session):
        for chunk in chunks:
            yield chunk
        yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Research"})
    assert (await wait_worker(run, accepted))["status"] == "failed"
    assert posted_errors(run) == ["执行失败：expert team became idle without submitting a result"]



@pytest.mark.asyncio
async def test_update_racing_the_queued_runs_start_is_not_lost(private_run, monkeypatch):
    run = private_run
    release = asyncio.Event()
    queries = []

    async def stream(child, inputs, *, session):
        queries.append(inputs["query"])
        if inputs["query"] == "Implement":
            await release.wait()
        await submit_private(child)
        await asyncio.Event().wait()
        yield None

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    first = await run.proxy.invoke({"run_id": "one", "task": "Analyse"})
    await wait_worker(run, first)
    source = first.data["execution_id"]
    running = await run.proxy.invoke({"action": "continue", "run_id": "two", "content": "Implement", "execution_id": source})
    queued = await run.proxy.invoke({"action": "continue", "run_id": "three", "content": "Test", "execution_id": source})

    # Hold the queued update between its "still waiting" check and its write.
    writing, gate = asyncio.Event(), asyncio.Event()
    original = GroupExecutions.update

    async def slow_update(self, execution_id, **changes):
        if any(not item["delivered"] for item in changes.get("adjustments", [])):
            writing.set()
            await gate.wait()
        return await original(self, execution_id, **changes)

    monkeypatch.setattr(GroupExecutions, "update", slow_update)
    update = asyncio.create_task(run.proxy.invoke({
        "action": "update", "execution_id": queued.data["execution_id"], "content": "Cover edge cases",
    }))
    await asyncio.wait_for(writing.wait(), 2)
    release.set()
    assert (await wait_worker(run, running))["status"] == "completed"
    await asyncio.sleep(0.05)
    gate.set()
    assert (await update).data["queued"]
    for _ in range(100):
        if len(queries) == 3:
            break
        await asyncio.sleep(0.01)
    assert queries[2] == "Test\n\nAdditional instructions:\n- Cover edge cases"


@pytest.mark.asyncio
async def test_started_work_idle_on_an_interim_note_reminds_the_leader_first(private_run, monkeypatch):
    run = private_run
    reminded = asyncio.Event()
    delivered = AsyncMock(side_effect=lambda *a, **k: (reminded.set(), SimpleNamespace(ok=True, reason=None))[1])
    monkeypatch.setattr(gc.Runner, "interact_agent_team", delivered)

    async def stream(child, inputs, *, session):
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        execution_id = gc._private_runs[key]["execution_id"]
        assert (await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})).success
        yield _leader("llm_output", content="Waiting for the last edit.")
        yield IDLE
        await reminded.wait()
        await gc.CompleteTeamRun(key).invoke({"result": "Final report", "execution_id": execution_id})
        yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Write it"})
    record = await wait_worker(run, accepted)

    assert record["status"] == "completed"
    assert record["result"] == "Final report"
    assert delivered.await_count == 1
    assert delivered.await_args.args[0].body == gc.PRIVATE_RESULT_REMINDER


@pytest.mark.asyncio
async def test_idle_after_the_reminder_falls_back_to_the_reply_with_output_files(private_run, monkeypatch, tmp_path):
    run = private_run
    monkeypatch.setattr(gc.Runner, "interact_agent_team", AsyncMock(return_value=SimpleNamespace(ok=True)))

    async def stream(child, inputs, *, session):
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        run_state = gc._private_runs[key]
        execution_id = run_state["execution_id"]
        outputs = tmp_path / "outputs"
        outputs.mkdir()
        run_state["outputs_dir"] = str(outputs)
        note = outputs / "note.md"
        note.write_text("deliverable", encoding="utf-8")
        # Model an output from this run independently of filesystem timestamp resolution.
        written_at = run_state["started_at"] + 1
        os.utime(note, (written_at, written_at))
        assert (await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})).success
        yield _leader("llm_output", content="Interim note.")
        yield IDLE
        yield _leader("llm_output", content="Done, see note.md.")
        yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Write it"})
    record = await wait_worker(run, accepted)

    assert record["status"] == "completed"
    assert record["result"] == "Done, see note.md."
    assert [item["name"] for item in record["attachments"]] == ["note.md"]
    assert gc.Runner.interact_agent_team.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("submission", ["reply", "no_board", "explicit"])
async def test_pausing_private_team_twice_keeps_original_work_until_delivery(
    private_run, monkeypatch, tmp_path, submission,
):
    from jiuwenswarm.agents.swarm.group_task_control import control_execution_task

    run = private_run
    group = gs.read_group(run.context.session_id)
    ready = asyncio.Event()
    ending = asyncio.Event()
    sessions = []
    board = []
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    backend = SimpleNamespace(task_manager=SimpleNamespace(list_tasks=AsyncMock(return_value=board)))

    async def pause(*, team_name, session_id):
        ending.set()
        return True

    async def stream(child, inputs, *, session):
        sessions.append(session)
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        current = gc._private_runs[key]
        current["outputs_dir"] = str(outputs)
        if submission != "no_board":
            current["backend"] = backend
        execution_id = current["execution_id"]
        if len(sessions) == 1:
            assert (await gc.BeginTeamTask(key).invoke({"execution_id": execution_id})).success
            board.append(SimpleNamespace(
                task_id="report", status="in_progress", updated_at=int(current["started_at"] * 1000) + 1,
            ))
            report = outputs / "research.md"
            report.write_text("Research", encoding="utf-8")
            os.utime(report, (current["started_at"] + 0.001,) * 2)
            yield SimpleNamespace(type="message", payload={
                "event_type": "team.task", "event": {"task_id": "report", "status": "in_progress"},
            })
        if len(sessions) == 3:
            tool = gc.CompleteTeamRun(key, backend)
            interim = await tool.invoke({"execution_id": execution_id, "result": "Still editing."})
            assert not interim.success
            board.clear()
            yield SimpleNamespace(type="message", payload={
                "event_type": "team.task", "event": {"task_id": "report", "status": "completed"},
            })
            await submit_private(child)
            return
        yield _leader("llm_output", content="Waiting for the compiler.")
        ready.set()
        await ending.wait()
        if submission == "explicit":
            await submit_private(child)

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    monkeypatch.setattr(gc.Runner, "pause_agent_team", pause)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Write report"})
    eid = accepted.data["execution_id"]
    for _ in range(2):
        await asyncio.wait_for(ready.wait(), 3)
        paused = await control_execution_task(group, execution_id=eid, action="stop")
        assert paused["status"] == "paused" and paused["tasks"] == {"report": "paused"}
        assert run.store.get(eid)["result"] is None
        run.backend.append_group_message.assert_not_awaited()
        duplicate = await run.proxy.invoke({"run_id": "one", "task": "Write report"})
        assert duplicate.data["status"] == "paused"
        assert run.manager.get_stream_task(private_session(run, accepted)) is None
        ready.clear()
        ending.clear()
        resumed = await control_execution_task(group, execution_id=eid, action="resume")
        assert resumed["tasks"] == {"report": "in_progress"}
    record = await wait_worker(run, accepted)
    assert sessions == [record["team_session_id"]] * 3
    assert record["status"] == "completed" and record["tasks"] == {"report": "completed"}
    assert posted_errors(run) == ["Final"]
    assert [item["name"] for item in record["attachments"]] == ["research.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_rejected_team_pause_leaves_retryable_card_after_worker_exits(private_run, monkeypatch, raises):
    from jiuwenswarm.agents.swarm.group_task_control import control_execution_task

    run = private_run
    group = gs.read_group(run.context.session_id)
    ready = asyncio.Event()
    release = asyncio.Event()

    async def stream(child, inputs, *, session):
        if ready.is_set():
            await submit_private(child)
            return
        ready.set()
        await release.wait()
        yield _leader("llm_output", content="Incomplete")

    async def reject_pause(*, team_name, session_id):
        if release.is_set():
            return True
        release.set()
        await asyncio.wait_for(asyncio.shield(run.manager.get_stream_task(session_id)), 3)
        if raises:
            raise RuntimeError("pause unavailable")
        return False

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    monkeypatch.setattr(gc.Runner, "pause_agent_team", reject_pause)
    accepted = await run.proxy.invoke({"run_id": "failed-stop", "task": "Research"})
    eid = accepted.data["execution_id"]
    await asyncio.wait_for(ready.wait(), 3)
    await run.store.update(eid, tasks={"draft": "completed", "review": "in_progress"})
    with pytest.raises(gs.GroupError) as exc:
        await control_execution_task(group, execution_id=eid, action="stop")
    assert exc.value.code == "GROUP_BUSY"
    assert eid not in gc._execution_workers
    assert run.store.get(eid)["status"] == "interrupted"
    assert run.store.get(eid)["tasks"] == {"draft": "completed", "review": "interrupted"}
    run.backend.append_group_message.assert_not_awaited()
    await control_execution_task(group, execution_id=eid, action="retry")
    assert (await wait_worker(run, accepted))["status"] == "completed"
    assert posted_errors(run) == ["Final"]
    assert eid not in gc._private_run_tools


@pytest.mark.asyncio
async def test_resume_waits_for_previous_worker_and_keeps_session_ownership(private_run, monkeypatch):
    from jiuwenswarm.agents.swarm.group_task_control import control_execution_task

    run = private_run
    group = gs.read_group(run.context.session_id)
    started, release, resumed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stream(child, inputs, *, session):
        if not started.is_set():
            started.set()
            await release.wait()
            raise RuntimeError("superseded")
        resumed.set()
        yield _leader("llm_output", content="Final")

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "race-resume", "task": "Research"})
    eid = accepted.data["execution_id"]
    session = private_session(run, accepted)
    await asyncio.wait_for(started.wait(), 3)
    old_worker = run.manager.get_stream_task(session)
    await run.store.reopen(eid, status="paused", phase="paused", pause_subtasks=True)
    await asyncio.wait_for(control_execution_task(group, execution_id=eid, action="resume"), 2)
    new_worker = gc._execution_workers[eid]
    assert gc._session_tails[session] is new_worker
    assert new_worker is not old_worker
    assert run.manager.get_stream_task(session) is old_worker
    assert not resumed.is_set()
    release.set()
    await asyncio.wait_for(new_worker, 3)
    assert resumed.is_set() and old_worker.done()
    assert run.store.get(eid)["status"] == "completed"
    assert posted_errors(run) == ["Final"]
    assert session not in gc._session_tails
    assert eid not in gc._execution_workers
    assert eid not in gc._private_run_tools


@pytest.mark.asyncio
@pytest.mark.parametrize("before_update", [True, False])
async def test_team_pause_during_publication_discards_staged_result(private_run, monkeypatch, before_update):
    from jiuwenswarm.agents.swarm.group_task_control import control_execution_task

    run = private_run
    group = gs.read_group(run.context.session_id)
    publishing = asyncio.Event()
    stopped = asyncio.Event()
    original = GroupExecutions.publish
    replies = iter(["Progress note", "Final report"])

    async def stream(child, inputs, *, session):
        yield _leader("llm_output", content=next(replies))

    async def pause(*, team_name, session_id):
        if before_update and not publishing.is_set():
            publishing.set()
            await stopped.wait()
        elif publishing.is_set():
            stopped.set()
        return True

    async def publish(self, record, action):
        await original(self, record, action)
        if record["phase"] == "publishing" and not publishing.is_set():
            publishing.set()
            await stopped.wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    monkeypatch.setattr(gc.Runner, "pause_agent_team", pause)
    monkeypatch.setattr(GroupExecutions, "publish", publish)
    accepted = await run.proxy.invoke({"run_id": "race", "task": "Write report"})
    eid = accepted.data["execution_id"]
    await asyncio.wait_for(publishing.wait(), 3)
    paused = await control_execution_task(group, execution_id=eid, action="stop")
    assert paused["status"] == "paused"
    assert run.store.get(eid)["result"] is None
    run.backend.append_group_message.assert_not_awaited()
    await control_execution_task(group, execution_id=eid, action="resume")
    assert (await wait_worker(run, accepted))["status"] == "completed"
    assert posted_errors(run) == ["Final report"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_ends", [False, True])
async def test_text_fallback_does_not_complete_unfinished_tasks(private_run, monkeypatch, stream_ends):
    run = private_run
    monkeypatch.setattr(gc.Runner, "interact_agent_team", AsyncMock(return_value=SimpleNamespace(ok=True)))

    async def stream(child, inputs, *, session):
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        current = gc._private_runs[key]
        tasks = [SimpleNamespace(
            task_id="editing", status="in_progress", updated_at=int(current["started_at"] * 1000) + 1,
        )]
        backend = SimpleNamespace(task_manager=SimpleNamespace(list_tasks=AsyncMock(return_value=tasks)))
        current["backend"] = backend
        tool = gc.CompleteTeamRun(key, backend)
        assert (await gc.BeginTeamTask(key).invoke({"execution_id": current["execution_id"]})).success
        yield _leader("llm_output", content="Still editing.")
        yield IDLE
        yield _leader("llm_output", content="Waiting for the editor.")
        if stream_ends:
            return
        yield IDLE
        assert not gc._results[key].done()
        refused = await tool.invoke({"execution_id": current["execution_id"], "result": "An interim note"})
        assert not refused.success
        tasks.clear()
        yield _leader("tool_result", result="Tasks finished")
        yield _leader("llm_output", content="Final report")
        yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Write it"})
    record = await wait_worker(run, accepted)

    if stream_ends:
        assert record["status"] == "failed"
        assert record.get("result") != "Waiting for the editor."
    else:
        assert record["status"] == "completed"
        assert record["result"] == "Final report"


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_replies", [False, True])
async def test_idle_timeout_releases_the_session_for_a_queued_continuation(private_run, monkeypatch, empty_replies):
    run = private_run
    monkeypatch.setattr(gc, "_PRIVATE_IDLE_GRACE_WINDOWS", 0.1)
    run.proxy.child_spec.update(stale_claim_idle_timeout=1, stale_pending_idle_timeout=1)
    monkeypatch.setattr(gc.Runner, "interact_agent_team", AsyncMock(return_value=SimpleNamespace(ok=True)))
    stalled = asyncio.Event()

    async def stream(child, inputs, *, session):
        if inputs["query"] != "Stall":
            await submit_private(child)
            await asyncio.Event().wait()
            return
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        current = gc._private_runs[key]
        tasks = [SimpleNamespace(task_id="stuck", status="in_progress", updated_at=current["started_at"] * 1000)]
        current["backend"] = SimpleNamespace(task_manager=SimpleNamespace(list_tasks=AsyncMock(return_value=tasks)))
        assert (await gc.BeginTeamTask(key).invoke({"execution_id": current["execution_id"]})).success
        yield _leader("llm_output", content="Still working")
        yield IDLE
        stalled.set()
        if empty_replies:
            while True:
                await asyncio.sleep(0.02)
                yield _leader("llm_output", content="Still waiting")
                yield IDLE
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    seed = await run.proxy.invoke({"run_id": "seed", "task": "Seed"})
    await wait_worker(run, seed)
    previous_id = seed.data["execution_id"]
    stuck = await run.proxy.invoke({
        "action": "continue", "run_id": "stuck", "content": "Stall", "execution_id": previous_id,
    })
    await asyncio.wait_for(stalled.wait(), 1)
    queued = await run.proxy.invoke({
        "action": "continue", "run_id": "queued", "content": "Finish", "execution_id": previous_id,
    })
    session = private_session(run, stuck)
    assert private_session(run, queued) == session
    queued_worker = gc._execution_workers[queued.data["execution_id"]]
    await asyncio.wait_for(asyncio.shield(queued_worker), 2)
    failed = run.store.get(stuck.data["execution_id"])
    assert failed["status"] == "failed"
    assert any("remained idle" in text for text in posted_errors(run))
    assert run.store.get(queued.data["execution_id"])["status"] == "completed"
    assert session not in gc._session_tails
    assert run.manager.get_stream_task(session) is None
    assert stuck.data["execution_id"] not in gc._execution_workers
    assert queued.data["execution_id"] not in gc._waiting_runs


@pytest.mark.asyncio
@pytest.mark.parametrize("progress", ["board", "member", "model", "user"])
async def test_idle_guard_does_not_expire_after_progress_or_while_waiting(private_run, monkeypatch, progress):
    run = private_run
    monkeypatch.setattr(gc, "_PRIVATE_IDLE_GRACE_WINDOWS", 0.12)
    run.proxy.child_spec.update(stale_claim_idle_timeout=1, stale_pending_idle_timeout=1)
    monkeypatch.setattr(gc.Runner, "interact_agent_team", AsyncMock(return_value=SimpleNamespace(ok=True)))
    from jiuwenswarm.server.runtime.group_questions import GroupQuestions

    async def stream(child, inputs, *, session):
        key = next(t.params["key"] for t in child.agents["leader"].tools if t.type == gc.COMPLETE_RUN)
        current = gc._private_runs[key]
        tasks = [SimpleNamespace(task_id="editing", status="in_progress", updated_at=current["started_at"] * 1000)]
        current["backend"] = SimpleNamespace(task_manager=SimpleNamespace(list_tasks=AsyncMock(return_value=tasks)))
        assert (await gc.BeginTeamTask(key).invoke({"execution_id": current["execution_id"]})).success
        yield IDLE
        await asyncio.sleep(0.08)
        if progress == "board":
            tasks[0].updated_at += 1
        elif progress == "member":
            yield SimpleNamespace(type="message", payload={
                "event_type": "team.member", "event": {"new_status": "running"},
            })
        elif progress == "model":
            yield _leader("tool_call", name="bash")
        else:
            monkeypatch.setattr(GroupQuestions, "pending", lambda *_: [{"execution_id": current["execution_id"]}])
        await asyncio.sleep(0.1 if progress == "board" else 0.2)
        assert not gc._results[key].done()
        tasks.clear()
        await submit_private(child)
        await asyncio.Event().wait()

    monkeypatch.setattr(gc.Runner, "run_agent_team_streaming", stream)
    accepted = await run.proxy.invoke({"run_id": "one", "task": "Write it"})
    assert (await wait_worker(run, accepted))["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['typed', 'dict', 'sentinel', 'retry_idle', 'stream_error'])
async def test_failed_private_response_never_completes_card(private_run, monkeypatch, failure):
    run = private_run

    async def stream(child, inputs, *, session):
        key = next(t.params['key'] for t in child.agents['leader'].tools if t.type == gc.COMPLETE_RUN)
        await gc.BeginTeamTask(key).invoke({'execution_id': gc._private_runs[key]['execution_id']})
        yield _leader('llm_output', content='About to create the tasks. ')
        if failure == 'typed':
            from openjiuwen.core.stream.schema import CustomSchema
            yield SimpleNamespace(type='custom', role=gc.TeamRole.LEADER,
                                  payload=CustomSchema(type='task_failed', data=[]))
        elif failure == 'dict':
            yield _leader('custom', type='task_failed', data=[])
        elif failure == 'sentinel':
            yield _leader('llm_output', content='[Request interrupted by ')
            yield _leader('llm_output', content='an unexpected error]')
        elif failure == 'retry_idle':
            yield _leader('llm_output', content='Retrying', retrying=True)
        else:
            raise RuntimeError('stream disconnected')
        yield IDLE

    monkeypatch.setattr(gc.Runner, 'run_agent_team_streaming', stream)
    accepted = await run.proxy.invoke({'run_id': 'failed', 'task': 'Research'})
    record = await wait_worker(run, accepted)
    assert record['status'] == 'failed'
    assert record['presentation'] == 'card'
    assert not record.get('result')
    assert all(text.startswith('执行失败：') for text in posted_errors(run))


@pytest.mark.asyncio
async def test_retry_then_success_uses_only_recovered_reply(private_run, monkeypatch):
    run = private_run

    async def stream(child, inputs, *, session):
        yield _leader('llm_output', content='Incomplete failed attempt. ')
        yield _leader('llm_output', content='Retrying', retrying=True)
        yield _leader('llm_output', content='Recovered final answer.')
        yield IDLE

    monkeypatch.setattr(gc.Runner, 'run_agent_team_streaming', stream)
    accepted = await run.proxy.invoke({'run_id': 'recover', 'task': 'Research'})
    record = await wait_worker(run, accepted)
    assert record['status'] == 'completed'
    assert record['result'] == 'Recovered final answer.'


async def _until(condition, timeout: float = 10.0) -> None:
    # group_lock takes a file lock in a worker thread, so poll a condition instead of yielding once.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        assert loop.time() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
@pytest.mark.parametrize("cancelled, batch", [
    (["B"], False),
    (["C"], False),
    # Control case: cancelling the tail releases no one, so it also passes without the fix.
    pytest.param(["D"], False, id="control-cancel-tail"),
    (["B", "C"], True),
    (["C", "B"], True),
])
async def test_cancelling_queued_continuations_keeps_the_rest_behind_the_running_one(
    service, monkeypatch, cancelled, batch,
):
    """A run queued behind a cancelled one must still wait for the run that owns the session."""
    from jiuwenswarm.agents.harness import team
    import jiuwenswarm.server.runtime.group_execution as group_execution

    team_key = "k" * 40
    child_session = f"group-run-{team_key[:32]}"
    records = {}
    gates = {}
    started = []

    class Store:
        def __init__(self, session_id):
            pass

        def read(self):
            return dict(records)

        def get(self, execution_id):
            if execution_id not in records:
                raise ValueError("execution not found")
            return dict(records[execution_id])

        async def update(self, execution_id, **fields):
            records[execution_id].update(fields)
            return dict(records[execution_id])

    class Manager:
        def __init__(self):
            self.streams = {}
            # Workers that consulted or claimed the session owner, observed from inside the worker.
            self.checked = set()

        def register_stream_task(self, session, task):
            self.checked.add(asyncio.current_task())
            self.streams[session] = task

        def get_stream_task(self, session):
            self.checked.add(asyncio.current_task())
            return self.streams.get(session)

        def pop_stream_task(self, session):
            return self.streams.pop(session, None)

        async def stop_session_runtime(self, session, reason=""):
            raise AssertionError("a queued run is cancelled without stopping the session")

    async def run(self, key, task, *, execution=None, query=None):
        started.append(execution["execution_id"])
        await gates[execution["execution_id"]].wait()

    manager = Manager()
    monkeypatch.setattr(group_execution, "GroupExecutions", Store)
    monkeypatch.setattr(gs, "read_group", lambda group_id: {"status": "active"})
    monkeypatch.setattr(team, "get_team_manager", lambda *args: manager)
    monkeypatch.setattr(gc.RunTeam, "_run", run)
    tool = object.__new__(gc.RunTeam)
    tool.context = SimpleNamespace(session_id="queued-cancel-group", channel_id="web")
    tool.backend = SimpleNamespace(member_name="expert")

    # Queue the workers the way RunTeam.invoke does: each waits for the previous tail.
    workers = {}
    predecessor = None
    for execution_id in ("A", "B", "C", "D"):
        records[execution_id] = {
            "execution_id": execution_id, "member_name": "expert", "status": "running",
            "phase": "executing", "team_session_id": child_session, "private_team_key": team_key,
            "execution_kind": "team", "adjustments": [],
        }
        gates[execution_id] = asyncio.Event()
        worker = asyncio.create_task(
            tool._execute_background(execution_id, "task", records[execution_id], manager, after=predecessor),
        )
        gc._execution_workers[execution_id] = worker
        gc._session_tails[child_session] = worker
        if predecessor is None:
            manager.register_stream_task(child_session, worker)
        else:
            gc._waiting_runs.add(execution_id)
            records[execution_id]["phase"] = "waiting_for_team"
        workers[execution_id] = predecessor = worker
    order = ["A", *[execution_id for execution_id in ("B", "C", "D") if execution_id not in cancelled]]
    queue = ["A", "B", "C", "D"]
    # Survivors queued right behind a cancelled run are the ones its exit wakes up.
    woken = [
        workers[queue[index + 1]] for index, execution_id in enumerate(queue[:-1])
        if execution_id in cancelled and queue[index + 1] not in cancelled
    ]
    try:
        await _until(lambda: started == ["A"])
        if batch:
            await gc.cancel_waiting_runs(cancelled)
        else:
            for execution_id in cancelled:
                output = await tool._adjust({"action": "cancel", "execution_id": execution_id})
                assert output.success and output.data["status"] == "cancelled"
        await _until(lambda: all(workers[execution_id].done() for execution_id in cancelled))
        await _until(lambda: all(worker in manager.checked for worker in woken))
        # The cancelled runs leave; the rest stay queued while A still owns the private session.
        assert started == ["A"]
        assert manager.get_stream_task(child_session) is workers["A"]
        assert all(workers[execution_id].cancelled() for execution_id in cancelled)

        # Each finished run hands the session to exactly the next surviving run, in order.
        for index, current in enumerate(order):
            assert started == order[: index + 1]
            assert manager.get_stream_task(child_session) is workers[current]
            gates[current].set()
            await asyncio.wait_for(asyncio.shield(workers[current]), 2)
            if index + 1 < len(order):
                await _until(lambda: started == order[: index + 2])
        assert started == order
        assert manager.get_stream_task(child_session) is None
        assert child_session not in gc._session_tails
    finally:
        for worker in workers.values():
            worker.cancel()
        await asyncio.gather(*workers.values(), return_exceptions=True)
        for execution_id in workers:
            gc._execution_workers.pop(execution_id, None)
            gc._waiting_runs.discard(execution_id)
        gc._session_tails.pop(child_session, None)
