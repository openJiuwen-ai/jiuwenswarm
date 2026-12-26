"""Colleague availability, incremental mention recovery and additive group stop."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.agent_teams.schema.conversation import ConversationMessage
from openjiuwen.agent_teams.schema.team import TeamMemberSpec, TeamRole


def _message(message_id: str, timestamp: int, *, sender: str = "user", mentions=("researcher",)):
    return ConversationMessage(
        message_id=message_id, team_name="team", session_id="b-good", client_message_id=message_id,
        sender=sender, sender_name=sender, content=f"text {message_id}", timestamp=timestamp,
        mentions=list(mentions), attachments=[],
    )


def _group(group_id: str) -> dict:
    return {
        "group_id": group_id, "session_id": group_id, "team_name": "team", "user_id": "owner",
        "channel_id": "web", "status": "ready", "created_at": 0,
        "members": [{"kind": "colleague", "id": "mate", "member_name": "researcher"}],
        "compiled": {"researcher": {"joined_at": 0}},
    }


def _forbid_colleague_lookup(monkeypatch):
    from jiuwenswarm.server.jiuwenmate.service import PersistentAgentService

    def lookup(cls):
        raise AssertionError("colleague availability must not be checked while building the group")

    monkeypatch.setattr(PersistentAgentService, "create_default", classmethod(lookup))


def test_saved_colleague_builds_without_checking_availability(monkeypatch):
    from openjiuwen.agent_teams.schema.blueprint import LeaderSpec, TeamAgentSpec
    from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec
    from jiuwenswarm.agents.swarm import group_chat

    _forbid_colleague_lookup(monkeypatch)
    monkeypatch.setattr(group_chat, "declare_group_cli_kinds", lambda spec: None)
    spec = TeamAgentSpec(agents={"leader": DeepAgentSpec()}, team_name="team", leader=LeaderSpec(member_name="leader"))
    group_chat.assemble_group_members(spec, [{
        "kind": "colleague", "id": "deleted-mate", "member_name": "researcher", "display_name": "Researcher",
    }])
    member = spec.predefined_members[-1]
    assert member.role_type == TeamRole.HOST_MANAGED
    assert member.display_name == "Researcher"
    assert "researcher" not in spec.agents


async def test_compile_keeps_joined_colleague_and_rejects_new_unavailable_one(monkeypatch):
    from jiuwenswarm.agents.swarm import group_chat
    from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError
    from jiuwenswarm.server.jiuwenmate.service import PersistentAgentService
    from jiuwenswarm.server.runtime.group_service import GroupError, GroupService

    monkeypatch.setattr(group_chat, "enabled_group_cli_kinds", lambda: set())
    host = TeamMemberSpec(member_name="researcher", display_name="Researcher", desc="", prompt="",
                          role_type=TeamRole.HOST_MANAGED)
    manager = SimpleNamespace(get_swarm_enriched_team_spec=AsyncMock(
        return_value=SimpleNamespace(predefined_members=[host], agents={}),
    ))
    service = GroupService(None, manager_factory=lambda channel: manager)
    members = [{"kind": "colleague", "id": "mate", "member_name": "researcher", "display_name": "Researcher"}]
    joined = {"member": host.model_dump(mode="json"), "template": None, "joined_at": 1.0}
    state = {"session_id": "g", "mode": "team", "user_id": "owner", "channel_id": "web",
             "compiled": {"researcher": joined}}

    _forbid_colleague_lookup(monkeypatch)
    _, compiled = await service._compile(state, members)
    assert compiled["researcher"] is joined

    state["compiled"] = {}
    monkeypatch.setattr(PersistentAgentService, "create_default", classmethod(lambda cls: SimpleNamespace(
        get_colleague=lambda *args: SimpleNamespace(enabled=False),
    )))
    with pytest.raises(GroupError) as disabled:
        await service._compile(state, [dict(members[0])])
    assert disabled.value.code == "BAD_REQUEST"

    def missing(*args):
        raise PersistentAgentError("colleague not found", code="NOT_FOUND")

    monkeypatch.setattr(PersistentAgentService, "create_default",
                        classmethod(lambda cls: SimpleNamespace(get_colleague=missing)))
    with pytest.raises(GroupError) as deleted:
        await service._compile(state, [dict(members[0])])
    assert deleted.value.code == "BAD_REQUEST"


async def test_colleague_history_read_does_not_rewrite_the_projection(monkeypatch):
    from openjiuwen.agent_teams.group_chat import handler
    from jiuwenswarm.server.runtime import group_service

    rows = [_message("m2", 1_700_000_002_000), _message("m1", 1_700_000_000_000)]
    backend = SimpleNamespace(team_name="team", db=SimpleNamespace(
        initialize=AsyncMock(), message=SimpleNamespace(get_team_messages=AsyncMock(return_value=rows)),
    ))

    async def rewrite(*args):
        raise AssertionError("history.jsonl must not be rewritten by colleague reads")

    monkeypatch.setattr(group_service, "sync_history", rewrite)
    monkeypatch.setattr(handler, "group_metadata", lambda row: {"type": "group_chat"})
    monkeypatch.setattr(handler, "conversation_message", lambda row, session_id: row)
    state = dict(_group("b-good"), history_cleared_at=1_700_000_001.0)
    monkeypatch.setattr(group_service.GroupService, "owned", lambda self, *args: state)
    service = group_service.GroupService(None, backend_resolver=AsyncMock(return_value=backend))
    messages = await service.public_messages("b-good", user_id="owner", channel_id="web")
    assert [item.message_id for item in messages] == ["m2"]


def _bridge(module, tmp_path, monkeypatch, groups: dict, backends: dict, history: list):
    sessions = tmp_path / "sessions"
    for group_id in groups:
        (sessions / group_id).mkdir(parents=True)
        (sessions / group_id / "group.json").write_text("{}")
    monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(module, "read_group", lambda group_id: groups[group_id])
    monkeypatch.setattr(module, "resolve_group_backend", AsyncMock(side_effect=lambda group: backends[group["group_id"]]))
    reads = AsyncMock(return_value=history)
    monkeypatch.setattr(module.GroupService, "public_messages", reads)
    manager = SimpleNamespace(db_path=tmp_path / "agents.sqlite3",
                              accept_swarmchat_message=AsyncMock(), reconcile_swarmchat_requests=AsyncMock())
    return module.ColleagueGroupBridge(manager), manager, reads


async def test_scan_isolates_broken_groups_and_skips_handled_mentions(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    good = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    broken = SimpleNamespace(register_host_managed_inbound=AsyncMock(side_effect=KeyError("researcher")))
    history = [_message("m1", 1), _message("m2", 2, mentions=())]
    bridge, manager, _ = _bridge(module, tmp_path, monkeypatch,
                                 {"a-broken": _group("a-broken"), "b-good": _group("b-good")},
                                 {"a-broken": broken, "b-good": good}, history)
    try:
        await bridge.catch_up()
        assert manager.accept_swarmchat_message.await_count == 1
        good.register_host_managed_inbound.assert_awaited_once()

        submit = AsyncMock(return_value=True)
        monkeypatch.setattr(bridge, "submit", submit)
        await bridge.catch_up()
        submit.assert_not_awaited()
        assert good.register_host_managed_inbound.await_count == 1
    finally:
        await bridge.aclose()


async def test_callback_returns_at_once_and_scan_waits_for_it(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    message = _message("m1", 1)
    bridge, manager, _ = _bridge(module, tmp_path, monkeypatch, {"b-good": _group("b-good")},
                                 {"b-good": backend}, [message])
    release = asyncio.Event()

    async def slow_accept(*args):
        await release.wait()

    manager.accept_swarmchat_message.side_effect = slow_accept
    try:
        await bridge._receive("b-good", "researcher")(message)
        await asyncio.sleep(0)
        await bridge.catch_up()
        assert bridge._consumption.watermark("b-good", "researcher") is None

        release.set()
        await asyncio.gather(*bridge._pending)
        await bridge.catch_up()
        assert manager.accept_swarmchat_message.await_count == 1
        assert bridge._consumption.watermark("b-good", "researcher") == (1, "m1")
    finally:
        await bridge.aclose()


async def test_scan_recovers_auto_replies_without_colleagues_or_a_child_backend(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module
    from jiuwenswarm.server.runtime import group_auto_reply

    expert_group = dict(_group("experts"), members=[{"kind": "agent_template", "member_name": "writer"}])
    states = {"experts": expert_group, "offline": _group("offline")}
    bridge, manager, reads = _bridge(module, tmp_path, monkeypatch, states, {"offline": None}, [])
    recover = AsyncMock()
    monkeypatch.setattr(group_auto_reply, "recover_group", recover)
    try:
        await bridge.catch_up()
        assert {call.args[0] for call in recover.await_args_list} == {"experts", "offline"}
        module.resolve_group_backend.assert_awaited_once_with(states["offline"])
        manager.accept_swarmchat_message.assert_not_awaited()
        reads.assert_not_awaited()
    finally:
        await bridge.aclose()


async def test_group_stop_continues_when_colleague_stop_fails(monkeypatch):
    from jiuwenswarm.server import agent_ws_server
    from jiuwenswarm.server.runtime import group_service

    monkeypatch.setattr(group_service, "read_group", lambda group_id: _group(group_id))
    expected = SimpleNamespace(ok=True, payload={})
    server = SimpleNamespace(
        _jiuwenmate_web=SimpleNamespace(stop_swarmchat_group=AsyncMock(side_effect=RuntimeError("down"))),
        _cancel_organization=AsyncMock(return_value=expected),
    )
    request = SimpleNamespace(params={"organization_stop": True}, session_id="b-good",
                              channel_id="web", user_id="", request_id="request")
    response = await agent_ws_server.AgentWebSocketServer._handle_cancel(
        server, None, request, asyncio.Lock(), send_response=False,
    )
    assert response is expected
    server._jiuwenmate_web.stop_swarmchat_group.assert_awaited_once()
    server._cancel_organization.assert_awaited_once_with(request)

    server._jiuwenmate_web.stop_swarmchat_group.reset_mock()
    corrupt = Mock(side_effect=group_service.GroupError("GROUP_CORRUPT", "invalid persisted group"))
    monkeypatch.setattr(group_service, "read_group", corrupt)
    response = await agent_ws_server.AgentWebSocketServer._handle_cancel(
        server, None, request, asyncio.Lock(), send_response=False,
    )
    assert response is expected
    assert server._cancel_organization.await_count == 2
    server._jiuwenmate_web.stop_swarmchat_group.assert_not_awaited()

    monkeypatch.setattr(group_service, "read_group", lambda group_id: dict(_group(group_id), members=[]))
    server._jiuwenmate_web.stop_swarmchat_group.reset_mock()
    await agent_ws_server.AgentWebSocketServer._handle_cancel(server, None, request, asyncio.Lock(),
                                                              send_response=False)
    server._jiuwenmate_web.stop_swarmchat_group.assert_not_awaited()


async def test_notification_reaches_colleague_once_without_a_mention(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module
    from jiuwenswarm.server.runtime import group_auto_reply

    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    message = _message("m1", 1, mentions=())
    bridge, manager, _ = _bridge(module, tmp_path, monkeypatch, {"b-good": _group("b-good")},
                                 {"b-good": backend}, [message])
    try:
        # Without a notification an unmentioned message never starts the colleague.
        assert await bridge.submit("b-good", "researcher", message)
        manager.accept_swarmchat_message.assert_not_awaited()

        await bridge.start()
        assert group_auto_reply._colleague_notifier == bridge.notify
        assert await group_auto_reply._colleague_notifier("b-good", "researcher", message)
        assert await bridge.notify("b-good", "researcher", message)
        assert manager.accept_swarmchat_message.await_count == 1
        assert manager.accept_swarmchat_message.await_args.args[1]["member_name"] == "researcher"

        own = _message("m2", 2, sender="researcher", mentions=())
        await bridge.notify("b-good", "researcher", own)
        assert manager.accept_swarmchat_message.await_count == 1
    finally:
        await bridge.aclose()
    assert group_auto_reply._colleague_notifier is None


async def test_whole_group_stop_withdraws_auto_replies_and_survives_their_failure(monkeypatch):
    from jiuwenswarm.server import agent_ws_server
    from jiuwenswarm.server.runtime import group_auto_reply, group_service

    monkeypatch.setattr(group_service, "read_group", lambda group_id: dict(_group(group_id), members=[]))
    stop = AsyncMock(side_effect=RuntimeError("down"))
    monkeypatch.setattr(group_auto_reply, "stop", stop)
    expected = SimpleNamespace(ok=True, payload={})
    runtime = SimpleNamespace(cancel_request=AsyncMock(return_value=expected))
    server = SimpleNamespace(
        _jiuwenmate_web=SimpleNamespace(stop_swarmchat_group=AsyncMock()),
        _cancel_organization=AsyncMock(return_value=expected),
        _cancel_targeted_expert=AsyncMock(return_value=expected),
        _is_targeted_expert_cancel_request=lambda request: request.params.get("target_team_id") == "expert",
        _is_client_disconnect_cancel_request=agent_ws_server.AgentWebSocketServer._is_client_disconnect_cancel_request,
        _execution_runtime=lambda: runtime,
    )
    request = SimpleNamespace(
        params={}, metadata={}, session_id="b-good", channel_id="web", user_id="", request_id="request",
    )
    monkeypatch.setattr("jiuwenswarm.server.runtime.organization_execution.owner_is_stopped", lambda _: False)

    response = await agent_ws_server.AgentWebSocketServer._handle_cancel(
        server, None, request, asyncio.Lock(), send_response=False,
    )
    assert response is expected
    stop.assert_awaited_once()
    runtime.cancel_request.assert_awaited_once()

    # Scoped cancellations must leave the group's other judgements alone.
    stop.reset_mock()
    for params in (
        {"organization_stop": True}, {"organization_owner_stop": True}, {"target_team_id": "expert"},
        {"target_request_id": "one-request"},
    ):
        request.params = params
        await agent_ws_server.AgentWebSocketServer._handle_cancel(
            server, None, request, asyncio.Lock(), send_response=False,
        )
    request.params = {}
    request.metadata = {
        agent_ws_server.E2A_INTERNAL_CANCEL_SOURCE_KEY: agent_ws_server.E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    }
    await agent_ws_server.AgentWebSocketServer._handle_cancel(
        server, None, request, asyncio.Lock(), send_response=False,
    )
    stop.assert_not_awaited()


async def test_notified_colleague_receives_the_message_as_addressed_to_it(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    message = _message("m1", 1, mentions=())
    bridge, manager, _ = _bridge(module, tmp_path, monkeypatch, {"b-good": _group("b-good")},
                                 {"b-good": backend}, [message])
    try:
        assert await bridge.notify("b-good", "researcher", message)
        source = manager.accept_swarmchat_message.await_args.args[2]
        # The colleague's participation check sees itself addressed; the group message is unchanged.
        assert source.mention_ids == ("mate",)
        assert message.mentions == []
        other = _message("m2", 2, mentions=("researcher",))
        await bridge.submit("b-good", "researcher", other)
        assert manager.accept_swarmchat_message.await_args.args[2].mention_ids == ("mate",)
    finally:
        await bridge.aclose()


async def test_catch_up_discovery_runs_off_event_loop_with_single_flight_timeout(tmp_path, monkeypatch):
    import threading
    import time

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    bridge, _, history_reads = _bridge(module, tmp_path, monkeypatch, {"b-good": _group("b-good")},
                                       {"b-good": backend}, [])
    entered = threading.Event()
    release = threading.Event()
    worker_thread: threading.Thread | None = None
    calls = 0

    def slow_discover(sessions_dir, cached_mtime_ns, cached_group_ids, force_refresh):
        nonlocal calls, worker_thread
        calls += 1
        worker_thread = threading.current_thread()
        entered.set()
        release.wait(timeout=5.0)
        return 123, ("b-good",), True

    monkeypatch.setattr(module, "_discover_group_ids", slow_discover)
    monkeypatch.setattr(module, "SCAN_DISCOVERY_TIMEOUT_SECONDS", 0.05)

    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(3):
            await asyncio.sleep(0.01)
            ticks += 1

    try:
        started = time.monotonic()
        catch_up_task = asyncio.create_task(bridge.catch_up())
        await ticker()
        ticker_elapsed = time.monotonic() - started
        await catch_up_task
        total_elapsed = time.monotonic() - started
        # Discovery ran in a worker thread while the event loop stayed responsive well below the 5s block.
        assert entered.is_set()
        assert worker_thread is not None and worker_thread is not threading.main_thread()
        assert not release.is_set()
        assert ticks == 3
        assert ticker_elapsed < 1.0
        assert total_elapsed < 1.0
        assert calls == 1

        # Second pass while discovery is still in flight must reuse it, not stack another thread.
        await bridge.catch_up()
        assert calls == 1

        release.set()
        await bridge.catch_up()
        assert calls == 1
        backend.register_host_managed_inbound.assert_awaited_once()

        release.clear()
        history_reads.reset_mock()
        await bridge.catch_up()
        assert calls == 2
        history_reads.assert_awaited_once()
    finally:
        release.set()
        await bridge.aclose()


async def test_catch_up_reuses_cached_groups_when_sessions_dir_mtime_unchanged(tmp_path, monkeypatch):
    import os

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, {"g1": _group("g1")}, {"g1": backend}, [])
    sessions_dir = tmp_path / "sessions"
    real_scandir = os.scandir
    scandir_calls = 0

    def counting_scandir(path):
        nonlocal scandir_calls
        scandir_calls += 1
        return real_scandir(path)

    monkeypatch.setattr(module.os, "scandir", counting_scandir)
    try:
        await bridge.catch_up()
        assert scandir_calls == 1

        # Unchanged sessions directory mtime must skip full scandir.
        await bridge.catch_up()
        assert scandir_calls == 1

        # Creating a new group directory changes mtime and triggers a rescan.
        new_group_dir = sessions_dir / "g2"
        new_group_dir.mkdir()
        (new_group_dir / "group.json").write_text("{}")
        cur_stat = os.stat(sessions_dir)
        os.utime(sessions_dir, ns=(cur_stat.st_atime_ns, cur_stat.st_mtime_ns + 1_000_000))
        seen: list[str] = []
        monkeypatch.setattr(bridge, "_catch_up_group", AsyncMock(side_effect=lambda gid: seen.append(gid)))

        await bridge.catch_up()
        assert scandir_calls == 2
        assert seen == ["g1", "g2"]
    finally:
        await bridge.aclose()


async def test_catch_up_bounds_groups_per_pass_and_resumes_from_cursor(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    groups = {f"g{i}": _group(f"g{i}") for i in range(5)}
    backends = {gid: SimpleNamespace(register_host_managed_inbound=AsyncMock()) for gid in groups}
    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, groups, backends, [])
    monkeypatch.setattr(module, "SCAN_MAX_GROUPS_PER_PASS", 2)
    batches: list[list[str]] = []

    async def record(gid: str) -> None:
        batches[-1].append(gid)

    monkeypatch.setattr(bridge, "_catch_up_group", record)
    try:
        for _ in range(3):
            batches.append([])
            await bridge.catch_up()
        assert batches == [["g0", "g1"], ["g2", "g3"], ["g4", "g0"]]
    finally:
        await bridge.aclose()


async def test_catch_up_stops_pass_when_time_budget_exceeded(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    groups = {f"g{i}": _group(f"g{i}") for i in range(4)}
    backends = {gid: SimpleNamespace(register_host_managed_inbound=AsyncMock()) for gid in groups}
    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, groups, backends, [])
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.02)

    seen_first: list[str] = []
    seen_second: list[str] = []
    active = seen_first

    async def slow_group(gid: str) -> None:
        active.append(gid)
        await asyncio.sleep(0.03)

    monkeypatch.setattr(bridge, "_catch_up_group", slow_group)
    try:
        await bridge.catch_up()
        assert seen_first == ["g0"]

        active = seen_second
        await bridge.catch_up()
        assert seen_second == ["g1"]
    finally:
        await bridge.aclose()


async def test_catch_up_hung_group_times_out_and_advances_cursor_to_other_groups(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    hung_backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    good_backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    history = [_message("m1", 1)]
    bridge, manager, _ = _bridge(
        module,
        tmp_path,
        monkeypatch,
        {"a-hung": _group("a-hung"), "b-good": _group("b-good")},
        {"a-hung": hung_backend, "b-good": good_backend},
        history,
    )
    never = asyncio.Event()

    async def resolve_backend(group):
        if group["group_id"] == "a-hung":
            await never.wait()
        return good_backend

    monkeypatch.setattr(module, "resolve_group_backend", resolve_backend)
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.05)
    try:
        await asyncio.wait_for(bridge.catch_up(), timeout=10.0)
        assert manager.accept_swarmchat_message.await_count == 0

        # Cursor must advance past the hung group so other groups still recover on the next pass.
        # Give the healthy group a realistic budget: a loaded CI host cannot finish its group read
        # and watermark write within the 50 ms the hung group needs for a fast timeout.
        monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 2.0)
        await asyncio.wait_for(bridge.catch_up(), timeout=10.0)
        good_backend.register_host_managed_inbound.assert_awaited_once()
        assert manager.accept_swarmchat_message.await_count == 1
    finally:
        await bridge.aclose()


async def test_group_with_partial_budget_gets_first_turn_next_pass(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, {"a": _group("a"), "b": _group("b")}, {}, [])
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.2)
    finished = []

    async def recover(group_id):
        await asyncio.sleep(0.15 if group_id == "a" else 0.1)
        finished.append(group_id)

    monkeypatch.setattr(bridge, "_catch_up_group", recover)
    try:
        await bridge.catch_up()
        assert finished == ["a"]
        await bridge.catch_up()
        assert finished == ["a", "b"]
    finally:
        await bridge.aclose()


async def test_timed_out_group_reads_are_reused_without_delaying_other_groups(tmp_path, monkeypatch):
    import threading

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    good = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    groups = {group_id: _group(group_id) for group_id in ("a", "b", "c")}
    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, groups, {"c": good}, [])
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.1)
    release = threading.Event()
    reads = []

    def read(group_id):
        reads.append(group_id)
        if group_id != "c":
            release.wait(timeout=5)
            return None
        return groups[group_id]

    monkeypatch.setattr(module, "read_group", read)
    try:
        for _ in range(5):
            await bridge.catch_up()
        good.register_host_managed_inbound.assert_awaited_once()
        assert reads[:3] == ["a", "b", "c"]
        assert reads.count("a") == reads.count("b") == 1
    finally:
        release.set()
        await bridge.aclose()


async def test_scan_timeout_lets_started_accept_finish_and_deduplicates_retry(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module
    from jiuwenswarm.server.jiuwenmate.swarmchat.consumption import SwarmChatConsumption

    group_id, name = "b-good", "researcher"
    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    message = _message("m1", 1)
    bridge, manager, _ = _bridge(
        module, tmp_path, monkeypatch, {group_id: _group(group_id)}, {group_id: backend}, [message],
    )
    consumption = SwarmChatConsumption(manager.db_path)
    started = asyncio.Event()
    release = asyncio.Event()

    async def accept(*args):
        started.set()
        await release.wait()

    manager.accept_swarmchat_message.side_effect = accept
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.2)
    try:
        await bridge.catch_up()
        assert started.is_set()
        assert not await bridge.submit(group_id, name, message)
        assert consumption.watermark(group_id, name) is None
    finally:
        release.set()
        await bridge.aclose()
    manager.accept_swarmchat_message.assert_awaited_once()
    assert consumption.reserve(group_id, message.message_id, name, message.message_id, False) == "accepted"


async def test_scan_deadline_does_not_wait_for_locked_watermark_write(tmp_path, monkeypatch):
    import sqlite3
    import threading
    from contextlib import closing

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module
    from jiuwenswarm.server.jiuwenmate.swarmchat.consumption import SwarmChatConsumption

    group_id, name = "b-good", "researcher"
    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    bridge, manager, _ = _bridge(
        module, tmp_path, monkeypatch, {group_id: _group(group_id)}, {group_id: backend},
        [_message("m1", 1, mentions=())],
    )
    consumption = SwarmChatConsumption(manager.db_path)
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 0.2)
    locked, release, unlocked = threading.Event(), threading.Event(), threading.Event()

    def hold_write_lock():
        with closing(sqlite3.connect(manager.db_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            locked.set()
            release.wait(timeout=2)
            connection.rollback()
        unlocked.set()

    lock_task = asyncio.create_task(asyncio.to_thread(hold_write_lock))
    try:
        assert await asyncio.to_thread(locked.wait, 1)
        await bridge.catch_up()
        backend.register_host_managed_inbound.assert_awaited_once()
        assert not unlocked.is_set()
        assert consumption.watermark(group_id, name) is None
    finally:
        release.set()
        await lock_task
        await bridge.aclose()


async def test_aclose_does_not_hang_on_stuck_discovery_and_guards_read_group(tmp_path, monkeypatch):
    import threading

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    bridge, _, _ = _bridge(module, tmp_path, monkeypatch, {"g1": _group("g1")}, {}, [])
    entered = threading.Event()
    release = threading.Event()

    def stuck_discover(*args):
        entered.set()
        release.wait(timeout=5.0)
        return 1, ("g1",), True

    monkeypatch.setattr(module, "_discover_group_ids", stuck_discover)
    monkeypatch.setattr(module, "SCAN_DISCOVERY_TIMEOUT_SECONDS", 0.05)
    try:
        await bridge.catch_up()
        assert entered.is_set()
        await asyncio.wait_for(bridge.aclose(), timeout=0.5)
        assert await bridge._read_group("g1") is None
    finally:
        release.set()


async def test_aclose_times_out_stuck_accepting_task(tmp_path, monkeypatch):
    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge as module

    group_id = "b-good"
    backend = SimpleNamespace(register_host_managed_inbound=AsyncMock())
    message = _message("m1", 1)
    bridge, manager, _ = _bridge(
        module, tmp_path, monkeypatch, {group_id: _group(group_id)}, {group_id: backend}, [message],
    )
    started = asyncio.Event()
    never = asyncio.Event()

    async def stuck_accept(*args):
        started.set()
        await never.wait()

    manager.accept_swarmchat_message.side_effect = stuck_accept
    # 只把关闭前的排空窗口压短，扫描预算给足。两者都压到 50ms 时，机器一忙
    # 扫描会在走到 accept 之前就超时，started 永远等不到，用例红的原因与 aclose 无关。
    monkeypatch.setattr(module, "SCAN_TIME_BUDGET_SECONDS", 30.0)
    monkeypatch.setattr(module, "CLOSE_DRAIN_TIMEOUT_SECONDS", 0.05)

    scan = asyncio.create_task(bridge.catch_up())
    try:
        await asyncio.wait_for(started.wait(), timeout=10.0)
        # aclose 在 catch_up 仍在跑、accept 卡住不返回时也不能 hang。
        await asyncio.wait_for(bridge.aclose(), timeout=0.5)
    finally:
        scan.cancel()
        # 收尾只做清理：扫描侧在已关闭的桥上可能抛非 CancelledError，
        # 不能让这类异常盖掉 aclose 的断言结论（否则又是一条与 aclose 无关的偶发红）。
        await asyncio.gather(scan, return_exceptions=True)
