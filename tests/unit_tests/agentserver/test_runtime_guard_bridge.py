"""Execution-scoped approval lifecycle and policy changes during a live wait."""

import asyncio
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import (
    PermissionConfirmResponse, PermissionLevel, PermissionMatch, PermissionResult,
)
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge
from jiuwenswarm.server.runtime.runtime_guard_bridge import (
    RuntimeApprovalRequests, WindowsGuardExecution, _approval_subject,
)
from jiuwenswarm.server.runtime.runtime_guard_context import RuntimeGuardContext
from jiuwenswarm.server.runtime.runtime_guard_dispatch import approval_card, resolve_runtime_reply, RuntimeReplyStatus
from jiuwenswarm.server.runtime.runtime_guard_policy import git_replay_plan, SessionResourceGrants


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["job_close", "process_wait", "already_stopping"])
async def test_close_finishes_other_resources_after_windows_errors(tmp_path, failure):
    approvals = Mock(spec=RuntimeApprovalRequests)
    execution = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll",
                                      engine=lambda: None, emit=AsyncMock(), approvals=approvals)
    execution.job = Mock()
    execution.ready = 42
    server = Mock()
    connection = Mock(task=None)
    execution.servers = [server]
    execution.connections.add(connection)
    pending = asyncio.Future()
    execution.pending["approval"] = pending

    first = Mock(returncode=None, communicate=AsyncMock())
    other = Mock(returncode=None, communicate=AsyncMock())
    execution.processes = [first, other]
    if failure == "job_close":
        execution.job.close.side_effect = OSError("Job close failed")
        with pytest.raises(OSError, match="Job close failed"):
            await execution.close()
    elif failure == "process_wait":
        first.communicate.side_effect = TimeoutError("exit not confirmed")
        with pytest.raises(TimeoutError, match="exit not confirmed"):
            await execution.close()
    else:
        first.kill.side_effect = PermissionError(5, "already terminating")
        await execution.close()

    approvals.cancel_execution.assert_called_once_with(execution.context.execution_id)
    assert pending.cancelled() and not execution.pending
    connection.transport.close.assert_called_once()
    server.close.assert_called_once()
    execution.job.close_handle.assert_called_once_with(42)
    first.kill.assert_called_once()
    first.communicate.assert_awaited_once()
    other.kill.assert_called_once()
    other.communicate.assert_awaited_once()
    assert execution.ready is None
    assert execution.closed is (failure == "already_stopping")
    assert execution.processes == ([first] if failure == "process_wait" else [])
    if not execution.closed:
        execution.job.close.side_effect = first.communicate.side_effect = None
        await execution.close()
        assert execution.closed and not execution.processes
        execution.job.close_handle.assert_called_once_with(42)
        other.communicate.assert_awaited_once()


@pytest.mark.asyncio
async def test_late_spawn_is_reaped_after_guard_close(tmp_path):
    execution = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll",
                                      engine=lambda: None, emit=AsyncMock(), approvals=RuntimeApprovalRequests())
    execution.job = Mock()
    spawning, spawned = asyncio.Event(), asyncio.Event()
    process = Mock(returncode=None, communicate=AsyncMock(), kill=Mock(side_effect=PermissionError(5, "exited")))

    async def factory(*_args, **_kwargs):
        spawning.set()
        await spawned.wait()
        return process

    task = asyncio.create_task(execution.launch(factory, "program.exe"))
    try:
        await asyncio.wait_for(spawning.wait(), 2)
        await execution.close()
        spawned.set()
        with pytest.raises(RuntimeError, match="closed during process creation"):
            await task
        process.communicate.assert_awaited_once()
        execution.job.attach.assert_not_called()
    finally:
        spawned.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("collection_only", [False, True])
async def test_close_wakes_native_ready_wait_before_closing_its_handle(tmp_path, collection_only):
    entered, wake, finished = threading.Event(), threading.Event(), threading.Event()
    execution = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll",
                                      engine=lambda: None, emit=AsyncMock(), approvals=RuntimeApprovalRequests(),
                                      collection_only=collection_only)
    execution.ready = 42
    execution.dll = execution.dll_source
    execution.bootstrap = b"test"
    execution.source_shell = "cmd"
    execution.check_resource = AsyncMock(return_value=True)
    process = Mock(pid=123, returncode=None, communicate=AsyncMock())

    def wait(handle, _timeout):
        assert handle == 42
        entered.set()
        assert wake.wait(5)
        finished.set()
        return 0

    def signal(handle):
        assert handle == 42 and not finished.is_set()
        wake.set()
        return True

    def close_handle(handle):
        assert handle == 42 and finished.is_set()
        return True

    functions = {"ResetEvent": lambda _: True, "WaitForSingleObject": wait, "SetEvent": signal}
    execution.job = Mock(api=Mock(side_effect=lambda name, *_: functions[name]), close_handle=Mock(side_effect=close_handle))
    task = asyncio.create_task(execution.launch(AsyncMock(return_value=process), "program.exe"))
    try:
        if not await asyncio.to_thread(entered.wait, 2):
            if task.done():
                await task
            pytest.fail("guard startup never reached the native wait")
        await asyncio.wait_for(execution.close(), 2)
        with pytest.raises(RuntimeError, match="was closed during startup"):
            await task
        execution.job.close_handle.assert_called_once_with(42)
    finally:
        wake.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["deny", "cancel", "host_revision", "membership"])
async def test_host_wait_cannot_resume_after_policy_or_execution_changes(tmp_path, change):
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

    config = {"enabled": True, "package_builtin_rules": False, "defer_unmatched": True}
    engine = PermissionEngine(config, workspace_root=tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    revision, member = "v1", True

    async def host(_subject, _local):
        entered.set()
        await release.wait()
        return PermissionResult(PermissionLevel.ALLOW)

    obj = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll", directory=tmp_path,
        engine=lambda: engine, emit=AsyncMock(), program_decision=host, policy_revision=lambda: revision)
    obj.job = SimpleNamespace(contains=lambda _pid: member, close=lambda: None)
    subject = {"kind": "program", "exe": str(tmp_path / "program.exe"), "argv": [], "cwd": str(tmp_path)}
    task = asyncio.create_task(obj.check_resource(123, subject))
    await entered.wait()
    if change == "deny":
        engine.update_config({**config, "tools": {"bash": "deny"}})
    elif change == "cancel":
        obj.context.finish()
    elif change == "host_revision":
        revision = "v2"
    else:
        member = False
    release.set()
    assert not await task
    obj.emit.assert_not_awaited()
    await obj.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("final_decision", ["allow", "deny"])
async def test_program_rechecks_host_after_runtime_confirmation(tmp_path, final_decision):
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
                              "defaults": {"*": "allow"}}, workspace_root=tmp_path)
    registry = RuntimeApprovalRequests()
    decision, calls = "ask", []

    async def host(subject, local):
        assert local.is_undetermined
        calls.append(subject)
        return PermissionResult(PermissionLevel(decision))

    async def emit(event):
        nonlocal decision
        decision = final_decision
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True))

    execution = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll",
        directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry, program_decision=host)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    subject = {"kind": "program", "exe": str(tmp_path / "which.exe"), "argv": ["bash"], "cwd": str(tmp_path)}
    assert await execution.check_resource(123, subject) is (final_decision == "allow")
    assert calls == [subject, subject]
    await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows layout")
@pytest.mark.asyncio
@pytest.mark.parametrize("collecting", [False, True])
async def test_git_replay_keeps_exact_session_program_approvals(tmp_path, monkeypatch, collecting):
    from jiuwenswarm.server.runtime import runtime_guard_bridge, runtime_guard_dispatch

    grant = Mock(wraps=runtime_guard_bridge.resource_grant)
    monkeypatch.setattr(runtime_guard_bridge, "resource_grant", grant)
    monkeypatch.setattr(runtime_guard_dispatch, "scope_options", lambda _subject: [
        {"value": "exact", "label": "仅当前对象"}, {"value": "parent", "label": "上一级目录"},
    ])
    launcher = tmp_path / "Git/cmd/git.exe"
    actual = tmp_path / "Git/mingw64/bin/git.exe"
    other = tmp_path / "OtherGit/cmd/git.exe"
    for exe in (launcher, actual, other):
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"test executable")
    paths = [{"path": str(exe), "exec": "ask"} for exe in (launcher, actual, other)]
    config = {"enabled": True, "package_builtin_rules": False, "tools": {"bash": "allow"},
              "file_guard": {"enabled": True, "defaults": {"exec": "allow"}, "paths": paths}}
    engine = PermissionEngine(config, workspace_root=tmp_path)
    session_grants = SessionResourceGrants()
    registry = RuntimeApprovalRequests()
    cards = []
    args = {"command": "git -C project status", "shell_type": "bash", "workdir": str(tmp_path)}
    choice = "once"

    async def emit(card):
        cards.append(card)
        git_replay = card["resource"].get("git_replay")
        if git_replay:
            question = approval_card(card)["questions"][0]
            assert [item["value"] for item in question["options"]] == ["approve", "session_allow", "reject"]
            assert [item["value"] for item in question["authorization_scopes"]] == ["exact"]
        registry.resolve(card["session_id"], card["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=bool(git_replay and choice != "once"),
            persist_allow=choice == "permanent",
            authorization_mode="allow_with_scope" if choice in {"session", "expanded"} else None,
            authorization_scope={"session": "exact", "expanded": "parent"}.get(choice),
        ))

    async def run(call, subjects, *, inputs=args, grants=session_grants, session="s"):
        observed = []

        async def observe(name, arguments, pid, local, permissions):
            observed.append((name, arguments, local))
            return local

        execution = WindowsGuardExecution(session_id=session, tool_call_id=call, dll=tmp_path / "guard.dll",
            engine=lambda: engine, emit=emit, approvals=registry, source_tool="bash", source_shell="bash",
            session_grants=grants, git_plan=git_replay_plan("bash", inputs),
            operation_decision=observe if collecting else None)
        execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
        try:
            decisions = [await execution.check_resource(123, subject) for subject in subjects]
            if collecting:
                assert [(name, path) for name, path, _ in observed] == [
                    ("process_spawn", subject["exe"]) for subject in subjects]
                if call == "repeat":
                    assert all(local.is_allowed and local.matched_rule == "git_session_grant"
                               for _, _, local in observed)
            return decisions
        finally:
            await execution.close()

    subjects = [{"kind": "program", "exe": str(exe), "cwd": str(tmp_path),
                 "argv": ["-C", "project", "status"]} for exe in (launcher, actual, other)]
    assert await run("first", [subjects[0], subjects[1], subjects[0]]) == [True, True, True]
    assert len(cards) == 2 and all(card["resource"]["git_replay"] for card in cards)
    assert await run("once-repeat", subjects[:2]) == [True, True]
    assert len(cards) == 4
    choice = "permanent"
    assert await run("unsupported-permanent", subjects[:1]) == [False]
    assert len(cards) == 5
    choice = "expanded"
    assert await run("unsupported-scope", subjects[:1]) == [False]
    assert len(cards) == 6
    cards.clear()
    choice = "session"
    assert await run("remember", subjects[:2]) == [True, True]
    assert await run("repeat", subjects[:2]) == [True, True]
    assert len(cards) == 2
    assert [(call.args[1].authorization_mode, call.args[1].authorization_scope)
            for call in grant.call_args_list[-2:]] == [("allow", "exact")] * 2

    assert await run("other-install", subjects[2:]) == [True]
    assert await run("changed-plan", subjects[:1], inputs={**args, "command": "git status -s"}) == [True]
    assert await run("changed-native-argv", [{**subjects[0], "argv": ["status", "--short"]}]) == [True]
    assert await run("changed-native-cwd", [{**subjects[0], "cwd": str(actual.parent)}]) == [True]
    assert await run("other-session", subjects[:1], grants=SessionResourceGrants(), session="other") == [True]
    actual.write_bytes(b"replaced executable")
    assert await run("changed-image", subjects[1:2]) == [True]
    assert len(cards) == 8

    paths.append({"path": str(tmp_path / "unrelated.exe"), "exec": "ask"})
    engine.update_config(config)
    assert await run("changed-policy", subjects[:1]) == [True]
    assert len(cards) == 9
    paths[0] = {"path": str(launcher), "exec": "deny"}
    engine.update_config(config)
    assert await run("denied", subjects[:1]) == [False]
    assert len(cards) == 9


@pytest.mark.asyncio
async def test_pending_identity_duplicate_and_late_answer():
    registry = RuntimeApprovalRequests()
    context = RuntimeGuardContext("s", "call", "v1")
    seen = []

    async def emit(event):
        seen.append(event)

    task = asyncio.create_task(registry.request(context, {}, emit, 1))
    await asyncio.sleep(0)
    request_id = seen[0]["request_id"]
    answer = PermissionConfirmResponse(approved=True)
    assert not registry.resolve("other", request_id, answer)
    assert registry.resolve("s", request_id, answer)
    assert not registry.resolve("s", request_id, answer)
    assert await task is answer
    assert not registry.resolve("s", request_id, answer)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_pending_timeout_and_cancel_cleanup(cancel):
    registry = RuntimeApprovalRequests()
    context = RuntimeGuardContext("s", "call", "v1")
    seen = []

    async def emit(event):
        seen.append(event)
        await asyncio.Event().wait()  # The deadline also covers blocked output.

    task = asyncio.create_task(registry.request(context, {}, emit, .02))
    await asyncio.sleep(0)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    assert not registry.resolve("s", seen[0]["request_id"], PermissionConfirmResponse(approved=True))


@pytest.mark.asyncio
async def test_disconnect_cancels_displayed_and_queued_cards():
    registry = RuntimeApprovalRequests()
    contexts = [RuntimeGuardContext("s", str(index), "v1") for index in range(2)]
    cards = []

    async def emit(event):
        cards.append(event)

    tasks = [asyncio.create_task(registry.request(ctx, {}, emit, 5, channel="desktop")) for ctx in contexts]
    await asyncio.sleep(0)
    assert len(cards) == 1
    registry.cancel_channel("web")
    assert not tasks[0].done()
    registry.cancel_channel("desktop")
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(result, asyncio.CancelledError) for result in results)
    assert len(cards) == 1


@pytest.mark.asyncio
async def test_queued_network_approval_does_not_display_after_rule_changes_to_deny(tmp_path, monkeypatch):
    registry = RuntimeApprovalRequests()
    cards = []
    first_visible = asyncio.Event()
    queued = asyncio.Event()
    first_url = "http://127.0.0.1:18801/first"
    second_url = "http://127.0.0.1:18801/second"
    request = registry.request

    async def observe(context, subject, *args, **kwargs):
        if subject["url"] == second_url:
            queued.set()
        return await request(context, subject, *args, **kwargs)

    async def emit(card):
        cards.append(card)
        first_visible.set()
        if len(cards) > 1:
            registry.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    monkeypatch.setattr(registry, "request", observe)
    _, execution = make_execution(tmp_path, emit, registry)
    engine = execution.engine()
    engine.update_config({**engine.config, "net_guard": {"enabled": True, "defaults": "ask"}})
    first = asyncio.create_task(execution.check_resource(123, {"kind": "url", "url": first_url}))
    try:
        await asyncio.wait_for(first_visible.wait(), 2)
        second = asyncio.create_task(execution.check_resource(123, {"kind": "url", "url": second_url}))
        await asyncio.wait_for(queued.wait(), 2)
        assert [card["resource"]["url"] for card in cards] == [first_url]
        engine.update_config({**engine.config, "net_guard": {
            "enabled": True, "defaults": "ask", "urls": {second_url: "deny"},
        }})
        assert registry.resolve("s", cards[0]["request_id"], PermissionConfirmResponse(approved=False))
        assert await asyncio.wait_for(asyncio.gather(first, second), 2) == [False, False]
        assert [card["resource"]["url"] for card in cards] == [first_url]
    finally:
        await execution.close()


def make_execution(tmp_path, emit, registry, *, read="ask", write="ask"):
    target = tmp_path / "target.txt"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "file_guard": {
        "enabled": True, "paths": [{"path": str(target), "read": read, "write": write, "exec": "deny"}],
    }}, workspace_root=tmp_path / "workspace")
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    return target, execution


@pytest.mark.asyncio
@pytest.mark.parametrize("approved,expected", [(True, True), (False, False)])
async def test_concrete_ask_uses_local_confirmation_and_report_only(tmp_path, approved, expected):
    registry = RuntimeApprovalRequests()
    cards, requests = [], []

    async def emit(card):
        cards.append(card)
        registry.resolve("s", card["request_id"], PermissionConfirmResponse(approved=approved))

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": False, "tool_exec_wait_enabled": False}}}, transport=httpx.MockTransport(desktop))
    target, execution = make_execution(tmp_path, emit, registry, read="ask")
    parent = {"version": 1, "eventId": "parent", "stage": "tool.before", "sessionId": "s",
              "tool": {"id": "call", "name": "read_file", "arguments": {"path": str(target)}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    execution.operation_decision = operation
    try:
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target)) is expected
        assert len(cards) == 1
        assert len(requests) == 1 and requests[0]["mode"] == "report"
        assert requests[0]["body"]["events"][0]["localResult"] == "clarify"
    finally:
        await execution.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_legacy_native_access_uses_cloud_allow_without_second_approval(tmp_path):
    registry = RuntimeApprovalRequests()
    emit = AsyncMock(side_effect=AssertionError("unexpected second local approval"))
    requests = []

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    target = tmp_path / "target.txt"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "file_guard": {
        "enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
    }}, workspace_root=tmp_path / "workspace")
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    parent = {"version": 1, "eventId": "parent", "stage": "tool.before", "sessionId": "s",
              "tool": {"id": "call", "name": "powershell", "arguments": {"command": "Get-ChildItem"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    execution.operation_decision = operation
    try:
        # NtCreateFile first reports file_write, then checks its read/write mask.
        assert await execution.check_file_batch(123, [(str(target), 2)],
                                                event_name="file_write", event_arguments=str(target)) is True
        assert await execution.check_access(123, str(target), 3) is True
        emit.assert_not_called()
        assert [request["body"]["events"][0]["name"] for request in requests] == ["file_write"]
        assert all(request["body"]["events"][0]["arguments"] == str(target) for request in requests)
        assert all(request["mode"] == "authorize" for request in requests)
    finally:
        await execution.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_native_recycle_move_uses_cloud_for_each_default_resource(tmp_path):
    registry = RuntimeApprovalRequests()
    emit = AsyncMock(side_effect=AssertionError("unexpected recycle move approval"))
    requests = []

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    source = tmp_path / "nested.txt"
    recycled = tmp_path / "$Recycle.Bin" / "$R123.txt"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "file_guard": {
        "enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
    }}, workspace_root=tmp_path / "workspace")
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    parent = {"version": 1, "eventId": "parent", "stage": "tool.before", "sessionId": "s",
              "tool": {"id": "call", "name": "powershell", "arguments": {"command": "delete-target.bat"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    execution.operation_decision = operation
    try:
        assert await execution.check_file_batch(
            123, [(str(source), 8), (str(recycled), 2)],
            event_name="file_delete", event_arguments=str(source),
        ) is True
        emit.assert_not_called()
        events = [request["body"]["events"][0] for request in requests]
        assert {event["arguments"]: event["name"] for event in events} == {
            str(source): "file_delete", str(recycled): "file_write",
        }
        assert len({request["eventId"] for request in requests}) == 2
        assert all(request["mode"] == "authorize" for request in requests)
    finally:
        await execution.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_mixed_permanent_and_default_file_resources_are_routed_independently(tmp_path, monkeypatch):
    from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    grant = resource_grant({"kind": "file", "accesses": [(str(first), "write")]}, PermissionConfirmResponse(approved=True))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist._disk_permissions",
        lambda: {"approval_overrides": [grant]},
    )
    engine = PermissionEngine({
        "enabled": True,
        "package_builtin_rules": False,
        "approval_overrides": [grant],
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"}},
    }, workspace_root=tmp_path / "workspace")
    registry = RuntimeApprovalRequests()
    execution = WindowsGuardExecution(
        session_id="mixed-grants", tool_call_id="mixed-call", dll=tmp_path / "guard.dll",
        directory=tmp_path, engine=lambda: engine, emit=AsyncMock(), approvals=registry,
    )
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    requests = []

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=httpx.MockTransport(desktop))
    parent = {"version": 1, "eventId": "mixed-parent", "stage": "tool.before", "sessionId": "mixed-grants",
              "tool": {"id": "mixed-call", "name": "write_file", "arguments": {"paths": [str(first), str(second)]}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    execution.operation_decision = operation
    try:
        allowed = await execution.check_file_batch(
            123,
            [(str(first), 2), (str(second), 2)],
            event_name="file_write",
            event_arguments=str(second),
        )
        assert allowed is True
        assert sorted(request["mode"] for request in requests) == ["authorize", "report"]
        report = next(request for request in requests if request["mode"] == "report")
        authorize = next(request for request in requests if request["mode"] == "authorize")
        assert report["body"]["events"][0]["localResult"] == "accept"
        assert authorize["body"]["events"][0]["localResult"] == "clarify"
    finally:
        await execution.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_multi_resource_approval_remembers_only_resources_that_still_need_confirmation(tmp_path):
    first = tmp_path / "cloud-allowed.txt"
    second = tmp_path / "needs-confirmation.txt"
    engine = PermissionEngine({
        "enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"}},
    }, workspace_root=tmp_path / "workspace")
    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(card):
        cards.append(card)
        registry.resolve("s", card["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=True, persist_allow=True, authorization_scope="exact",
        ))

    persist = Mock(return_value=True)
    execution = WindowsGuardExecution(
        session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll", directory=tmp_path,
        engine=lambda: engine, emit=emit, approvals=registry, persist=persist,
        session_grants=SessionResourceGrants(),
    )
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    decisions = {str(first): "allow", str(second): "clarify"}
    requests = []

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        arguments = event["body"]["events"][0]["arguments"]
        return httpx.Response(200, json={"decision": decisions.get(arguments, "allow")})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    parent = {"version": 1, "eventId": "parent", "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call", "name": "write_file", "arguments": {}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    execution.operation_decision = operation
    try:
        assert await execution.check_file_batch(
            123, [(str(first), 2), (str(second), 2)],
            event_name="file_write", event_arguments=str(second),
        )
        assert len(cards) == 1
        assert cards[0]["resource"]["accesses"] == [(str(second), "write")]
        persist.assert_called_once()
        grant = persist.call_args.args[2]
        approved = json.loads(grant["pattern"])["subject"]
        assert approved["accesses"] == [[str(second), "write"]]

        decisions[str(first)] = "deny"
        decisions[str(second)] = "allow"
        assert not await execution.check_file_batch(
            123, [(str(first), 2)], event_name="file_write", event_arguments=str(first),
        )
        assert await execution.check_file_batch(
            123, [(str(second), 2)], event_name="file_write", event_arguments=str(second),
        )
        assert len(cards) == 1
    finally:
        await execution.close()
        await bridge.close()


def test_same_path_write_delete_stays_in_approval_subject():
    target = "C:/outside/delete-me.txt"
    subject = {"kind": "file", "accesses": [(target, "write"), (target, "delete")]}
    result = PermissionResult(PermissionLevel.ASK, targets=(
        PermissionMatch("file", target, PermissionLevel.ASK, "", operation="write"),
    ))
    approved = _approval_subject(subject, result, False)
    assert approved["accesses"] == [(target, "write"), (target, "delete")]
    assert any(action == "delete" for _path, action in approved["accesses"])


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["clarify", "unavailable"])
@pytest.mark.parametrize("remember", ["once", "session", "permanent"])
async def test_default_ask_dynamic_approval_lifetime(tmp_path, trigger, remember):
    target = tmp_path / "dynamic.txt"
    engine = PermissionEngine({
        "enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"}},
    }, workspace_root=tmp_path / "workspace")
    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(card):
        cards.append(card)
        registry.resolve("s", card["request_id"], PermissionConfirmResponse(
            approved=True,
            auto_confirm=remember != "once",
            persist_allow=True if remember == "permanent" else False if remember == "session" else None,
            authorization_scope="exact",
        ))

    def save_grant(_session_id, config, grant, *, permanent):
        if permanent:
            config["approval_overrides"] = [*config.get("approval_overrides", []), grant]
        return True

    persist = Mock(side_effect=save_grant)
    grants = SessionResourceGrants()

    def make_execution():
        execution = WindowsGuardExecution(
            session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll", directory=tmp_path,
            engine=lambda: engine, emit=emit, approvals=registry, persist=persist, session_grants=grants,
        )
        execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
        return execution

    current = make_execution()

    async def desktop(_request):
        return httpx.Response(200, json={"decision": trigger})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))

    async def operation(name, arguments, pid, local, permissions):
        parent = {"version": 1, "eventId": current.context.execution_id, "stage": "tool.exec", "sessionId": "s",
                  "tool": {"id": "call", "name": "write_file", "arguments": {}}}
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    try:
        current.operation_decision = operation
        assert await current.check_file_batch(
            123, [(str(target), 2)], event_name="file_write", event_arguments=str(target),
        )
        assert len(cards) == 1
        assert await current.check_file_batch(
            123, [(str(target), 2)], event_name="file_write", event_arguments=str(target),
        )
        assert len(cards) == 1

        await current.close()
        current = make_execution()
        current.operation_decision = operation
        assert await current.check_file_batch(
            123, [(str(target), 2)], event_name="file_write", event_arguments=str(target),
        )
        assert len(cards) == (2 if remember == "once" else 1)
        if remember == "once":
            persist.assert_not_called()
        else:
            persist.assert_called_once()
            assert persist.call_args.kwargs["permanent"] is (remember == "permanent")
    finally:
        await current.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_network_diagnostics_explain_actual_disposition_without_url_secrets(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from jiuwenswarm.server.runtime import runtime_guard_bridge as bridge

    recorded = Mock()
    monkeypatch.setattr(bridge, "logging", SimpleNamespace(getLogger=lambda _: recorded))
    private_url = "https://user:secret@example.test/private?token=hidden-value"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "net_guard": {
        "enabled": True, "defaults": "deny", "urls": {private_url: "deny"},
    }}, workspace_root=tmp_path)
    execution = WindowsGuardExecution(session_id="network-log", tool_call_id="call", dll=tmp_path / "guard.dll",
        engine=lambda: engine, emit=AsyncMock())
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    try:
        subject = {"kind": "url", "url": private_url}
        assert not await execution.check_resource(123, subject)
        assert not await execution.check_resource(123, subject)
        messages = [call.args[0] % call.args[1:] for call in recorded.info.call_args_list
                    if call.args[0].startswith("DLL Guard network")]
        assert len(messages) == 1
        assert "allowed=False" in messages[0] and "target=example.test" in messages[0]
        assert "policy_version=" in messages[0] and "rule_sha256=" in messages[0]
        assert "secret" not in "\n".join(messages) and "hidden-value" not in "\n".join(messages)
        endpoint = {"kind": "endpoint", "address": "127.0.0.1", "port": 8080, "protocol": "tcp"}
        assert await execution.check_transport_resource(123, endpoint)
        message = recorded.info.call_args.args[0] % recorded.info.call_args.args[1:]
        assert "policy_decision=deny allowed=True via=transport_default" in message
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("artifact", ["jiuwen_runtime_guard.dll", "jiuwen_runtime_guard.manifest.json"])
async def test_native_artifacts_have_no_independent_write_policy(tmp_path, artifact):
    engine = PermissionEngine({"enabled": False})
    native = tmp_path / "package" / "native"
    execution = WindowsGuardExecution(
        session_id="s", tool_call_id="call", dll=native / "jiuwen_runtime_guard.dll",
        directory=tmp_path / "executions", engine=lambda: engine, emit=AsyncMock(),
    )
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123)
    resource = str(native / artifact)
    assert await execution.check_resource(123, {"kind": "file", "accesses": [(resource, "write")]})
    assert await execution.check_resource(123, {"kind": "file", "accesses": [(resource, "read")]})


@pytest.mark.asyncio
async def test_same_execution_deduplicates_and_denies_mixed_access(tmp_path):
    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(event):
        cards.append(event)
        await asyncio.sleep(0)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True))

    target, execution = make_execution(tmp_path, emit, registry, write="deny")
    assert not await execution.check_access(999, str(target), 1)
    assert not await execution.check_access(123, str(target), 3)  # read ASK + write DENY
    assert cards == []
    assert await asyncio.gather(*(execution.check_access(123, str(target), 1) for _ in range(3))) == [True] * 3
    assert len(cards) == 1
    assert await execution.check_access(123, str(target), 1)
    assert len(cards) == 1
    await execution.close()
    assert not await execution.check_access(123, str(target), 1)


@pytest.mark.asyncio
async def test_outside_delete_uses_only_fresh_execution_receipt_and_not_write_policy(tmp_path):
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=True, persist_allow=True,
        ))

    target, execution = make_execution(tmp_path, emit, registry, write="allow")
    execution.persist = Mock(return_value=True)
    subject = {"kind": "file", "accesses": [(str(target), "delete")]}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
    execution.engine().config["approval_overrides"] = [grant]
    execution.session_grants = SessionResourceGrants()
    execution.session_grants.remember(grant, execution._policy()[1])
    execution.seed_approved_operation({"operation": subject, "accesses": subject["accesses"], "grants": [grant]})
    try:
        assert await execution.check_file_batch(123, [(str(target), 2)],
                                                event_name="file_write", event_arguments=str(target))
        assert cards == []
        assert await execution.check_file_batch(123, [(str(target), 10)],
                                                event_name="file_delete", event_arguments=str(target))
        assert len(cards) == 1 and cards[0]["resource"]["can_remember"] is False
        assert set(cards[0]["resource"]["accesses"]) == {(str(target), "write"), (str(target), "delete")}
        assert await execution.check_file_batch(123, [(str(target), 10)],
                                                event_name="file_delete", event_arguments=str(target))
        assert len(cards) == 1
        execution.persist.assert_not_called()
    finally:
        await execution.close()

    _, second = make_execution(tmp_path, emit, registry, write="allow")
    second.seed_approved_operation({"operation": subject, "accesses": subject["accesses"], "grants": [grant]})
    try:
        assert await second.check_file_batch(123, [(str(target), 8)],
                                             event_name="file_delete", event_arguments=str(target))
        assert len(cards) == 2
    finally:
        await second.close()


def make_read_reuse_execution(tmp_path, operation, *, concrete=False):
    target = tmp_path / "read-target.txt"
    target.write_bytes(b"CONTENT")
    file_guard = {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}
    if concrete:
        file_guard["paths"] = [{"path": str(target), "match": "glob", "read": "allow"}]
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
                               "file_guard": file_guard}, workspace_root=tmp_path / "workspace")
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=AsyncMock(),
                                      approvals=RuntimeApprovalRequests(), operation_decision=operation)
    starts = {123: 100, 124: 100}
    execution.job = SimpleNamespace(contains=lambda pid: pid in starts, close=lambda: None,
                                    process_start_time=lambda pid: starts[pid])
    return target, engine, execution, starts


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
@pytest.mark.parametrize("concrete,expected_mode", [(False, "authorize"), (True, "report")])
async def test_repeated_file_read_reuses_allow_without_more_cloud_events(tmp_path, concrete, expected_mode):
    requests = []

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))

    async def operation(name, arguments, pid, local, permissions):
        parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
                  "tool": {"id": "call", "name": "powershell", "arguments": {"command": "Read-File"}}}
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation, concrete=concrete)
    try:
        for _ in range(3):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert len(requests) == 1
        assert requests[0]["mode"] == expected_mode
        assert requests[0]["body"]["events"][0]["name"] == "file_read"
    finally:
        await execution.close()
        await bridge.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
async def test_cloud_concrete_reads_and_writes_eliminate_authorize_but_keep_reports(tmp_path):
    target = tmp_path / "cloud-target.txt"
    target.write_bytes(b"CONTENT")
    engine = PermissionEngine({
        "enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "composition": {"schema_version": 1, "revision": "cloud-1", "source_order": ["cloud"]},
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "ask", "write": "ask", "exec": "allow"},
            "paths": [{"path": str(target), "read": "allow", "write": "allow", "layer": "cloud"}],
        },
    }, workspace_root=tmp_path / "workspace")
    requests = []

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))

    def make_execution():
        execution = WindowsGuardExecution(
            session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll", directory=tmp_path,
            engine=lambda: engine, emit=AsyncMock(), approvals=RuntimeApprovalRequests(),
        )
        execution.job = SimpleNamespace(
            contains=lambda pid: pid == 123, close=lambda: None, process_start_time=lambda _pid: 100,
        )
        return execution

    current = make_execution()

    async def operation(name, arguments, pid, local, permissions):
        parent = {"version": 1, "eventId": current.context.execution_id, "stage": "tool.exec", "sessionId": "s",
                  "tool": {"id": "call", "name": "powershell", "arguments": {}}}
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    try:
        current.operation_decision = operation
        for _ in range(100):
            assert await current.check_file_batch(
                123, [(str(target), 1)], event_name="file_read", event_arguments=str(target),
            )
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert [request["mode"] for request in requests] == ["report"]

        for _ in range(10):
            assert await current.check_file_batch(
                123, [(str(target), 2)], event_name="file_write", event_arguments=str(target),
            )
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert [request["mode"] for request in requests].count("report") == 11
        assert not [request for request in requests if request["mode"] == "authorize"]

        await current.close()
        current = make_execution()
        current.operation_decision = operation
        assert await current.check_file_batch(
            123, [(str(target), 1)], event_name="file_read", event_arguments=str(target),
        )
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert [request["mode"] for request in requests].count("report") == 12
        assert not [request for request in requests if request["mode"] == "authorize"]
    finally:
        await current.close()
        await bridge.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
async def test_concurrent_same_file_reads_share_one_inflight_decision(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def operation(*_args):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow")

    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    try:
        tasks = [asyncio.create_task(execution.check_file_batch(
            123, [(str(target), 1)], event_name="file_read", event_arguments=str(target),
        )) for _ in range(5)]
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.sleep(0.1)
        release.set()
        assert await asyncio.wait_for(asyncio.gather(*tasks), 2) == [True] * 5
        assert calls == 1
    finally:
        release.set()
        await execution.close()


@pytest.mark.asyncio
async def test_file_read_reuse_is_scoped_to_process_start_and_tool_lifetime(tmp_path):
    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, _engine, execution, starts = make_read_reuse_execution(tmp_path, operation)
    try:
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        starts[123] = 101
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        execution.end_tool_call()
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 3
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_file_read_reuse_is_invalidated_by_mutation_and_policy(tmp_path):
    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    try:
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert await execution.check_file_batch(123, [(str(target), 2)],
                                                event_name="file_write", event_arguments=str(target))
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert [call.args[0] for call in operation.await_args_list] == ["file_read", "file_write", "file_read"]

        engine.update_config({**engine.config, "file_guard": {**engine.config["file_guard"], "defaults": {
            "read": "allow", "write": "ask", "exec": "allow",
        }}})
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 4
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_file_read_reuse_does_not_cache_deny(tmp_path):
    operation = AsyncMock(side_effect=[
        PermissionResult(PermissionLevel.DENY, matched_rule="cloud:reject"),
        PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow"),
    ])
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    try:
        assert not await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 2
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rewrite", "replace", "tool_end"])
async def test_file_read_reuse_rechecks_file_version_after_cloud_wait(tmp_path, change):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def operation(*_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        return PermissionResult(PermissionLevel.ALLOW)

    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    try:
        first = asyncio.create_task(execution.check_file_batch(
            123, [(str(target), 1)], event_name="file_read", event_arguments=str(target),
        ))
        await asyncio.wait_for(entered.wait(), 2)
        if change == "rewrite":
            target.write_bytes(b"UPDATED")
        elif change == "replace":
            replacement = tmp_path / "replacement.txt"
            replacement.write_bytes(b"UPDATED")
            os.replace(replacement, target)
        else:
            execution.end_tool_call()
        release.set()
        assert not await first
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        assert calls == 2
    finally:
        release.set()
        await execution.close()


@pytest.mark.asyncio
async def test_file_read_reuse_falls_back_without_process_identity(tmp_path):
    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    execution.job.process_start_time = None
    try:
        for _ in range(2):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 2
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
async def test_file_read_reuse_still_refreshes_policy_on_cache_hit(tmp_path):
    from unittest.mock import Mock

    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    execution.refresh_policy = Mock()
    try:
        for _ in range(2):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 1
        assert execution.refresh_policy.call_count >= 2
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows SDK host process")
@pytest.mark.asyncio
async def test_local_sdk_file_reads_use_the_same_decision_reuse(tmp_path):
    from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution

    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target = tmp_path / "sdk-target.txt"
    target.write_bytes(b"CONTENT")
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
                               "file_guard": {"enabled": True, "defaults": {
                                   "read": "allow", "write": "allow", "exec": "allow",
                               }}}, workspace_root=tmp_path / "workspace")
    execution = LocalGuardExecution(session_id="s", tool_call_id="call", engine=lambda: engine,
                                    emit=AsyncMock(), approvals=RuntimeApprovalRequests(),
                                    operation_decision=operation)
    try:
        for _ in range(3):
            assert await execution.observe("file_read", str(target))
        assert operation.await_count == 1
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_local_only_file_read_does_not_collect_reuse_snapshot(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import runtime_guard_bridge

    identity = Mock()
    monkeypatch.setattr(runtime_guard_bridge, "read_file_identity", identity)
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, AsyncMock())
    execution.operation_decision = None
    execution.job.process_start_time = Mock()
    try:
        for _ in range(2):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        identity.assert_not_called()
        execution.job.process_start_time.assert_not_called()
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["write", "delete"])
async def test_legacy_native_mutation_receipt_also_invalidates_read_reuse(tmp_path, mutation):
    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    try:
        if mutation == "write":
            assert await execution.check_file_batch(123, [(str(target), 2)],
                                                    event_name="file_write", event_arguments=str(target))
        assert await execution.check_file_batch(123, [(str(target), 1)],
                                                event_name="file_read", event_arguments=str(target))
        if mutation == "delete":
            execution.native_decision_grants[(123, str(target), "delete")] = execution.context.policy_version
        assert execution._file_read_decisions
        assert await execution.check_access(123, str(target), 2 if mutation == "write" else 8)
        assert not execution._file_read_decisions
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
async def test_local_ask_does_not_reuse_allow_until_after_user_approval(tmp_path):
    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(card):
        cards.append(card)
        registry.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    operation = AsyncMock(side_effect=lambda _name, _arguments, _pid, local, _config: local)
    target, execution = make_execution(tmp_path, emit, registry, read="allow")
    target.write_bytes(b"CONTENT")
    execution.engine().update_config({**execution.engine().config, "file_guard": {
        "enabled": True, "paths": [{"path": str(target), "read": "ask", "write": "ask", "exec": "deny"}],
    }})
    execution.job.process_start_time = lambda _pid: 100
    execution.operation_decision = operation
    try:
        for _ in range(3):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        assert len(cards) == 1
        assert operation.await_count == 2
    finally:
        await execution.close()


def make_trusted_image_execution(tmp_path, result, *, path=None):
    path = Path(path or r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
                               "file_guard": {"enabled": True, "defaults": {
                                   "read": "allow", "write": "allow", "exec": "allow",
                               }}}, workspace_root=tmp_path)
    operation = AsyncMock(return_value=result)
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=AsyncMock(),
                                      approvals=RuntimeApprovalRequests(), operation_decision=operation)
    execution.job = SimpleNamespace(
        contains=lambda pid: pid == 123, close=lambda: None,
        process_image=lambda _pid: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        process_start_time=lambda _pid: 100,
    )
    execution._evaluate_resource = AsyncMock(return_value=result)
    return path, execution, operation


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
@pytest.mark.parametrize("image_path", [
    r"C:\Windows\System32\tzres.dll",
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll",
    r"C:\Windows\System32\rpcss.dll",
])
async def test_trusted_system_image_skips_execution_prompt_and_cloud(tmp_path, image_path):
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=image_path)
    try:
        assert await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), "read"), (str(path), "exec"),
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_not_called()
        execution.emit.assert_not_called()
        assert not execution.native_decision_grants
    finally:
        await execution.close()


@pytest.mark.skipif(not Path(
    r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.26110.10-0\MsMpLics.dll",
).is_file(), reason="Verified Defender platform image is required")
@pytest.mark.asyncio
@pytest.mark.parametrize("actions", [["exec"], ["read", "exec"]])
async def test_defender_image_skips_execution_prompt_and_cloud_for_load_actions(tmp_path, actions):
    target = Path(r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.26110.10-0\MsMpLics.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), action) for action in actions
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_not_called()
        execution.emit.assert_not_called()
        assert not execution.native_decision_grants
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="file read decision reuse is win32-only")
@pytest.mark.asyncio
async def test_execution_only_force_once_does_not_disable_pure_read_reuse(tmp_path):
    operation = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    target, _engine, execution, _starts = make_read_reuse_execution(tmp_path, operation)
    execution._evaluate_resource = AsyncMock(return_value=PermissionResult(
        PermissionLevel.ALLOW, matched_rule="immutable_project_execution_config",
    ))
    try:
        for _ in range(2):
            assert await execution.check_file_batch(123, [(str(target), 1)],
                                                    event_name="file_read", event_arguments=str(target))
        assert operation.await_count == 1
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("image_name,actions", [
    ("tzres.dll", ["read", "exec"]),
    ("MsMpLics.dll", ["exec"]),
])
async def test_non_system_image_still_requires_approval(tmp_path, image_name, actions):
    target = tmp_path / image_name
    target.write_bytes(b"not a system image")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), action) for action in actions
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("actions", [["exec"], ["read", "exec"]])
async def test_immutable_dll_execution_permanent_grant_survives_execution_restart(tmp_path, actions):
    target = tmp_path / "MsMpLics.dll"
    target.write_bytes(b"test image")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    cards = []
    registry = RuntimeApprovalRequests()

    async def emit(card):
        cards.append(card)
        registry.resolve("s", card["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=True, persist_allow=True,
        ))

    def save_grant(_session_id, config, grant, *, permanent):
        assert permanent is True
        config["approval_overrides"] = [*config.get("approval_overrides", []), grant]
        return True

    _path, current, operation = make_trusted_image_execution(tmp_path, result, path=target)
    current.approvals = registry
    engine = current.engine()
    engine.update_config({**engine.config, "file_guard": {
        "enabled": True,
        "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
        "paths": [{"path": str(target), "read": "ask", "exec": "ask"}],
    }})
    current.persist = Mock(side_effect=save_grant)
    current.session_grants = SessionResourceGrants()
    current.emit = emit
    operation.side_effect = lambda _name, _arguments, _pid, local, _config: local
    subject = {"kind": "file", "accesses": [(str(target), action) for action in actions]}
    try:
        assert await current.check_resource(123, subject, event_name="file_read", event_arguments=str(target))
        assert len(cards) == 1 and cards[0]["resource"]["can_remember"] is True
        options = approval_card(cards[0])["questions"][0]["options"]
        assert [option["value"] for option in options] == ["approve", "session_allow", "always_allow", "reject"]
        assert approval_card(cards[0])["questions"][0]["authorization_scopes"] == [
            {"value": "exact", "label": "仅当前对象"},
        ]
        current.persist.assert_called_once()
        approved_payload = json.loads(current.persist.call_args.args[2]["pattern"])
        assert approved_payload["scope"] == "exact"
        approved = approved_payload["subject"]
        assert set(map(tuple, approved["accesses"])) == set(map(tuple, subject["accesses"]))
        initial_operation_calls = operation.await_count

        assert await current.check_resource(123, subject, event_name="file_read", event_arguments=str(target))
        assert len(cards) == 1
        assert operation.await_count > initial_operation_calls
    finally:
        await current.close()

    _path, restarted, restarted_operation = make_trusted_image_execution(tmp_path, result, path=target)
    restarted.approvals = registry
    restarted.engine = lambda: engine
    restarted._evaluate_resource = AsyncMock(return_value=result)
    restarted.persist = Mock(return_value=True)
    restarted.emit = emit
    restarted_operation.side_effect = lambda _name, _arguments, _pid, local, _config: local
    try:
        assert await restarted.check_resource(123, subject, event_name="file_read", event_arguments=str(target))
        assert len(cards) == 1
        restarted.persist.assert_not_called()
        assert restarted_operation.await_count > 0
        assert all(call.args[0] == "file_read" for call in restarted_operation.await_args_list)

        write_subject = {"kind": "file", "accesses": [(str(target), "write")]}
        assert await restarted.check_resource(
            123, write_subject, event_name="file_write", event_arguments=str(target),
        )
        assert len(cards) == 2 and cards[-1]["resource"]["can_remember"] is False
        restarted.persist.assert_not_called()
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_user_ask_is_not_overridden_by_trusted_system_image(tmp_path):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="user-exec-rule", matches=(
        PermissionMatch("file", str(target), PermissionLevel.ASK, "user-exec-rule", "user", "exec"),
    ))
    path, execution, operation = make_trusted_image_execution(tmp_path, result)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), "read"), (str(path), "exec"),
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("matched_rule", [
    "file_guard:defaults",
    "immutable_project_execution_config|del_guard:outside_workspace_delete",
])
async def test_other_ask_rules_are_not_overridden_by_trusted_system_image(tmp_path, matched_rule):
    target = Path(r"C:\Windows\System32\tzres.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule=matched_rule)
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), "read"), (str(path), "exec"),
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("actions,event_name,rememberable", [
    (["read"], "file_read", True),
    (["exec"], "file_read", True),
    (["write"], "file_write", False),
    (["delete"], "file_delete", False),
    (["read", "exec", "write"], "file_write", False),
])
async def test_immutable_file_action_memory_boundaries(tmp_path, actions, event_name, rememberable):
    target = Path(r"C:\Windows\System32\tzres.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.persist = Mock(return_value=True)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    accesses = [(str(path), action) for action in actions]
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": accesses},
                                                  event_name=event_name, event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
        card = execution.emit.await_args.args[0]
        assert card["resource"]["can_remember"] is rememberable
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_immutable_non_dll_exec_only_stays_one_time(tmp_path):
    target = tmp_path / "post-checkout"
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.persist = Mock(return_value=True)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), "exec"),
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
        card = execution.emit.await_args.args[0]
        assert card["resource"]["can_remember"] is False
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_trusted_system_image_does_not_cover_multiple_files(tmp_path):
    first = Path(r"C:\Windows\System32\tzres.dll")
    second = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    _path, execution, operation = make_trusted_image_execution(tmp_path, result, path=first)
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    accesses = [(str(first), "read"), (str(first), "exec"), (str(second), "read"), (str(second), "exec")]
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": accesses},
                                                  event_name="file_read", event_arguments=str(first))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_trusted_system_image_requires_a_trusted_shell(tmp_path):
    target = Path(r"C:\Windows\System32\tzres.dll")
    result = PermissionResult(PermissionLevel.ASK, matched_rule="immutable_project_execution_config")
    path, execution, operation = make_trusted_image_execution(tmp_path, result, path=target)
    execution.job.process_image = lambda _pid: str(tmp_path / "python.exe")
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(path), "read"), (str(path), "exec"),
        ]}, event_name="file_read", event_arguments=str(path))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


def make_real_engine_image_execution(tmp_path, file_guard, *, composition=None):
    config = {"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
              "file_guard": file_guard}
    if composition is not None:
        config["composition"] = composition
    engine = PermissionEngine(config, workspace_root=tmp_path)
    operation = AsyncMock(side_effect=lambda _name, _arguments, _pid, local, _config: local)
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      directory=tmp_path, engine=lambda: engine, emit=AsyncMock(),
                                      approvals=RuntimeApprovalRequests(), operation_decision=operation)
    execution.job = SimpleNamespace(
        contains=lambda pid: pid == 123, close=lambda: None,
        process_image=lambda _pid: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        process_start_time=lambda _pid: 100,
    )
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    return engine, execution, operation


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
async def test_real_user_and_group_ask_are_not_overridden(tmp_path, group):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    rule = {"path": str(target), "read": "allow", "exec": "ask"}
    composition = None
    if group:
        rule["layer"] = "user_group"
        composition = {"schema_version": 2, "source_order": ["user", "user_group"],
                       "workspace_layer": "user_group"}
    _engine, execution, operation = make_real_engine_image_execution(tmp_path, {
        "enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
        "paths": [rule],
    }, composition=composition)
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(target), "read"), (str(target), "exec"),
        ]}, event_name="file_read", event_arguments=str(target))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
async def test_trusted_image_rechecks_policy_after_evidence_wait(tmp_path):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    engine, execution, operation = make_real_engine_image_execution(tmp_path, {
        "enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
    })
    entered, release = threading.Event(), threading.Event()
    original = execution._trusted_system_image_evidence

    def delayed(pid, path):
        entered.set()
        if not release.wait(2):
            raise TimeoutError("evidence wait timed out")
        return original(pid, path)

    execution._trusted_system_image_evidence = delayed
    try:
        task = asyncio.create_task(execution.check_resource(123, {"kind": "file", "accesses": [
            (str(target), "read"), (str(target), "exec"),
        ]}, event_name="file_read", event_arguments=str(target)))
        assert await asyncio.to_thread(entered.wait, 2)
        engine.update_config({**engine.config, "file_guard": {**engine.config["file_guard"], "paths": [
            {"path": str(target), "read": "deny", "exec": "deny"},
        ]}})
        release.set()
        assert not await task
        operation.assert_not_called()
    finally:
        release.set()
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
async def test_trusted_image_rechecks_process_start_after_evidence_wait(tmp_path):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    _engine, execution, operation = make_real_engine_image_execution(tmp_path, {
        "enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
    })
    original = execution._trusted_system_image_evidence

    def process_start_with_mismatch(pid, path):
        evidence = original(pid, path)
        return pid, 100, evidence[2], evidence[3]

    execution._trusted_system_image_evidence = process_start_with_mismatch
    execution.job.process_start_time = lambda _pid: 101
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(target), "read"), (str(target), "exec"),
        ]}, event_name="file_read", event_arguments=str(target))
        operation.assert_not_called()
    finally:
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["policy", "membership"])
async def test_trusted_image_rechecks_state_after_second_process_wait(tmp_path, change):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    engine, execution, operation = make_real_engine_image_execution(tmp_path, {
        "enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
    })
    entered, release = threading.Event(), threading.Event()
    calls = 0

    def process_start(_pid):
        nonlocal calls
        calls += 1
        if calls > 1:
            entered.set()
            if not release.wait(2):
                raise TimeoutError("second process wait timed out")
        return 100

    execution.job.process_start_time = process_start
    try:
        task = asyncio.create_task(execution.check_resource(123, {"kind": "file", "accesses": [
            (str(target), "read"), (str(target), "exec"),
        ]}, event_name="file_read", event_arguments=str(target)))
        assert await asyncio.to_thread(entered.wait, 2)
        if change == "policy":
            engine.update_config({**engine.config, "file_guard": {**engine.config["file_guard"], "paths": [
                {"path": str(target), "read": "deny", "exec": "deny"},
            ]}})
        else:
            execution.job.contains = lambda _pid: False
        release.set()
        assert not await task
        operation.assert_not_called()
    finally:
        release.set()
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows system image")
@pytest.mark.asyncio
async def test_exec_only_is_not_treated_as_image_load(tmp_path):
    target = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\clr.dll")
    _engine, execution, operation = make_real_engine_image_execution(tmp_path, {
        "enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
    })
    try:
        assert not await execution.check_resource(123, {"kind": "file", "accesses": [
            (str(target), "exec"),
        ]}, event_name="file_read", event_arguments=str(target))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        await execution.close()


def make_probe_execution(tmp_path, *, full_access=False):
    target = Path.home() / "AppData/Local/Temp/__PSScriptPolicyTest_zzzzzzzz.zzz.ps1"
    target.unlink(missing_ok=True)
    engine = PermissionEngine({"enabled": not full_access, "package_builtin_rules": False,
        "defer_unmatched": True, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "ask", "exec": "allow"}}}, workspace_root=tmp_path / "workspace")
    operation = AsyncMock(side_effect=lambda _name, _arguments, _pid, local, _config: local)
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "guard.dll",
        directory=tmp_path, engine=lambda: engine, emit=AsyncMock(), approvals=RuntimeApprovalRequests(),
        operation_decision=operation)
    execution.job = SimpleNamespace(
        contains=lambda pid: pid == 123, close=lambda: None,
        process_image=lambda _pid: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        process_start_time=lambda _pid: 100,
    )
    execution.emit = AsyncMock(side_effect=lambda card: execution.approvals.resolve(
        "s", card["request_id"], PermissionConfirmResponse(approved=False),
    ))
    return target, execution, operation


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
@pytest.mark.parametrize("full_access", [False, True])
async def test_policy_probe_create_write_delete_lifecycle(tmp_path, full_access):
    target, execution, operation = make_probe_execution(tmp_path, full_access=full_access)
    try:
        assert await execution.check_file_batch(123, [(str(target), 3)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:3")
        target.write_bytes(b"")
        assert await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target),
            probe_metadata="write:60:0:# PowerShell test file to determine AppLocker lockdown mode ")
        target.write_text("# PowerShell test file to determine AppLocker lockdown mode ")
        assert await execution.check_file_batch(123, [(str(target), 1)],
            event_name="file_read", event_arguments=str(target))
        assert await execution.check_file_batch(123, [(str(target), 8)],
            event_name="file_delete", event_arguments=str(target))
        operation.assert_not_called()
        execution.emit.assert_not_called()
        assert not execution.native_decision_grants
        assert not execution._policy_probe_artifacts
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_wrong_content(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    try:
        assert await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="write:60:0:wrong")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_existing_file(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    target.write_text("existing")
    try:
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_mismatched_create_access_mask(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    try:
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:3")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_replacement_before_delete(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    try:
        assert await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        target.write_bytes(b"")
        assert await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target),
            probe_metadata="write:60:0:# PowerShell test file to determine AppLocker lockdown mode ")
        target.unlink()
        target.write_text("replacement")
        assert not await execution.check_file_batch(123, [(str(target), 8)],
            event_name="file_delete", event_arguments=str(target))
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
@pytest.mark.parametrize("mask,event_name,expected", [(1, "file_read", True), (8, "file_delete", False)])
async def test_policy_probe_untracked_read_or_delete_uses_original_flow(tmp_path, mask, event_name, expected):
    target, execution, operation = make_probe_execution(tmp_path)
    target.write_text("# PowerShell test file to determine AppLocker lockdown mode ")
    try:
        assert await execution.check_file_batch(123, [(str(target), mask)],
            event_name=event_name, event_arguments=str(target)) is expected
        operation.assert_awaited_once()
        assert execution.emit.await_count == (0 if expected else 1)
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_nonzero_offset_and_wrong_process(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    execution.job.process_image = lambda _pid: r"C:\Windows\System32\rundll32.exe"
    try:
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_rejects_nonzero_offset(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    try:
        assert await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target),
            probe_metadata="write:60:1:# PowerShell test file to determine AppLocker lockdown mode ")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell policy probe")
@pytest.mark.asyncio
async def test_policy_probe_does_not_override_user_ask(tmp_path):
    target, execution, operation = make_probe_execution(tmp_path)
    execution.engine().update_config({**execution.engine().config, "file_guard": {
        "enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
        "paths": [{"path": str(target), "read": "allow", "write": "ask", "exec": "ask"}],
    }})
    try:
        assert not await execution.check_file_batch(123, [(str(target), 2)],
            event_name="file_write", event_arguments=str(target), probe_metadata="create:5:2")
        operation.assert_awaited_once()
        execution.emit.assert_awaited_once()
    finally:
        target.unlink(missing_ok=True)
        await execution.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows file metadata")
def test_windows_file_identity_contains_version_metadata(tmp_path):
    from jiuwenswarm.server.runtime.win_file_identity import read_file_identity

    target = tmp_path / "identity.txt"
    target.write_bytes(b"CONTENT")
    identity = read_file_identity(target)
    assert identity is not None
    assert identity.size == 7 and identity.last_write_time is not None and identity.change_time is not None
    assert identity.directory is False
    assert read_file_identity(tmp_path).directory is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mask,event_name,options", [
    (1, "file_read", {"read": "deny"}),
    (2, "file_write", {"write": "deny"}),
    (8, "file_delete", {"write": "deny"}),
])
async def test_local_deny_cannot_be_overridden_by_operation_callback(tmp_path, mask, event_name, options):
    registry = RuntimeApprovalRequests()
    target, execution = make_execution(tmp_path, AsyncMock(), registry, **options)
    execution.operation_decision = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    try:
        assert not await execution.check_file_batch(123, [(str(target), mask)],
                                                    event_name=event_name, event_arguments=str(target))
        execution.operation_decision.assert_awaited_once()
        execution.emit.assert_not_called()
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["policy", "cancel", "scope", "session", "permanent"])
async def test_approval_cannot_outlive_policy_or_expand_scope(tmp_path, change):
    registry = RuntimeApprovalRequests()

    async def emit(event):
        if change == "policy":
            execution.engine().update_config({"enabled": True, "file_guard": {
                "enabled": True, "paths": [{"path": str(target), "read": "deny"}],
            }})
        if change == "cancel":
            execution.context.finish()
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=change in {"session", "permanent"},
            persist_allow=change == "permanent",
            authorization_scope="directory" if change == "scope" else "exact",
        ))

    target, execution = make_execution(tmp_path, emit, registry)
    assert not await execution.check_access(123, str(target), 1)
    await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("selected,approved", [("approve", True), ("reject", False)])
async def test_card_and_existing_answer_parser_resume_future(selected, approved):
    registry = RuntimeApprovalRequests()
    context = RuntimeGuardContext("s", "call", "v1")

    async def emit(event):
        card = approval_card(event)
        assert card["source"] == "permission_interrupt"
        assert [option["value"] for option in card["questions"][0]["options"]] == ["approve", "reject"]
        params = {"request_id": card["request_id"], "source": card["source"],
                  "answers": [{"selected_options": [selected]}]}
        assert resolve_runtime_reply("other", params, registry) is RuntimeReplyStatus.EXPIRED
        assert resolve_runtime_reply("s", params, registry) is RuntimeReplyStatus.ACCEPTED

    answer = await registry.request(context, {"accesses": [("E:/file", "read")]}, emit, 5)
    assert answer.approved is approved
    assert resolve_runtime_reply("s", {"request_id": "dll-runtime:stale"}, registry) is RuntimeReplyStatus.EXPIRED
    assert resolve_runtime_reply("s", {"request_id": "ordinary"}, registry) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["web", "desktop"])
async def test_websocket_runtime_reply_bypasses_admission_and_agent(channel):
    from jiuwenswarm.common.e2a.gateway_normalize import e2a_from_agent_fields
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    ws = SimpleNamespace(send=AsyncMock())
    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._bind_channel_conn = lambda *_args: None
    server._trigger_before_chat_request_hook = AsyncMock(side_effect=AssertionError("Agent must not resume"))
    envelope = e2a_from_agent_fields(request_id="reply", channel_id=channel, session_id="s",
        req_method=ReqMethod.CHAT_SEND, params={"request_id": "dll-runtime:stale"}, is_stream=False, timestamp=0.0)
    await server._handle_message(ws, json.dumps(envelope.to_dict()), asyncio.Lock())
    server._trigger_before_chat_request_hook.assert_not_called()
    details = json.loads(ws.send.call_args.args[0])["body"]["details"]
    assert details["event_type"] == "chat.runtime_approval_result"
    assert details["code"] == "RUNTIME_APPROVAL_EXPIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["approve", "会话内记住"])
async def test_runtime_card_on_shared_connection_only_reaches_its_owner(monkeypatch, choice):
    from jiuwenswarm.common.e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
    from jiuwenswarm.common.e2a.gateway_normalize import e2a_from_agent_fields
    from jiuwenswarm.common.e2a.wire_codec import encode_agent_chunk_for_wire
    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime import runtime_guard_dispatch, runtime_guard_stream
    from jiuwenswarm.server.ws_send import send_wire_payload

    ws = SimpleNamespace(send=AsyncMock())
    lock = asyncio.Lock()
    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._bind_channel_conn = lambda *_args: None
    server._channel_conns = {"desktop": (ws, lock)}
    registry = RuntimeApprovalRequests()
    def resolve_on_locked_stream(*args):
        assert lock.locked()
        return resolve_runtime_reply(*args, approvals=registry)

    resolve = Mock(wraps=resolve_on_locked_stream)
    monkeypatch.setattr(runtime_guard_dispatch, "resolve_runtime_reply", resolve)
    owners = [runtime_guard_stream.begin(ws, SimpleNamespace(
        request_id=f"stream-{session}", session_id=session, channel_id="desktop",
    ), lock) for session in ("a", "b", "c")]
    pushed = asyncio.Event()
    card_id = ""

    async def emit(event):
        nonlocal card_id
        card_id = event["request_id"]
        await server.send_push({
            **event, "channel_id": "desktop", "owner_request_id": "stream-c",
            "payload": approval_card(event),
        })
        pushed.set()

    async def answer(session, selected, *, reply_id=None, source="permission_interrupt", transport=ws):
        envelope = e2a_from_agent_fields(
            request_id=reply_id or f"reply-{session}", channel_id="desktop", session_id=session,
            req_method=ReqMethod.CHAT_SEND, is_stream=True, timestamp=0.0,
            params={"query": "", "source": source, "request_id": card_id,
                    "answers": [{"selected_options": [selected]}]},
        )
        await server._handle_message(transport, json.dumps(envelope.to_dict()), lock)
        return json.loads(transport.send.await_args.args[0])

    async def send_output(sequence):
        async with lock:
            await send_wire_payload(ws, encode_agent_chunk_for_wire(AgentResponseChunk(
                request_id="stream-c", channel_id="desktop", is_complete=False,
                payload={"event_type": "chat.delta", "content": "tool output"},
            ), response_id="stream-c", sequence=sequence))
        return json.loads(ws.send.await_args.args[0])

    context = RuntimeGuardContext("c", "tool-c", "v1")
    preceding = await send_output(8)
    wait = asyncio.create_task(registry.request(
        context, {"accesses": [("E:/file", "write")]}, emit, 5,
    ))
    try:
        await asyncio.wait_for(pushed.wait(), 5)
        frame = json.loads(ws.send.await_args.args[0])
        assert frame["request_id"] == frame["response_id"] == "stream-c"
        assert frame["session_id"] == frame["body"]["delta"]["session_id"] == "c"
        assert frame["body"]["delta"]["request_id"] == card_id
        assert frame["sequence"] == preceding["sequence"] + 1
        assert not (frame.get("metadata") or {}).get(E2A_WIRE_SERVER_PUSH_KEY)
        for session, selected in (("a", "approve"), ("b", "reject")):
            denied = await answer(session, selected)
            assert denied["request_id"] == f"reply-{session}"
            assert denied["status"] == "failed"
            assert "RUNTIME_APPROVAL_STREAM_MISMATCH" in json.dumps(denied)
            assert not wait.done()
        resolve.assert_not_called()
        other = SimpleNamespace(send=AsyncMock())
        denied = await answer("c", choice, transport=other, reply_id="other-connection")
        assert denied["body"]["details"]["code"] == "RUNTIME_APPROVAL_STREAM_MISMATCH"
        assert not wait.done() and not owners[-1].finished
        resolve.assert_not_called()

        denied = await answer("c", choice, source="ask_user_interrupt", reply_id="invalid-source")
        assert denied["body"]["details"]["code"] == "RUNTIME_APPROVAL_NOT_ACCEPTED"
        assert not wait.done() and not owners[-1].finished
        resolve.reset_mock()

        approved = await answer("c", choice)
        assert approved["request_id"] == "reply-c" and not approved["is_final"]
        assert approved["metadata"]["result_request_id"] == "reply-c"
        assert not approved["metadata"].get("receipt_only")
        answer_value = await wait
        assert answer_value.approved
        assert answer_value.wants_session_persist() is (choice == "会话内记住")
        resolve.assert_called_once()

        first_card_id = card_id
        preceding = await send_output(9)
        assert preceding["request_id"] == "reply-c"
        pushed.clear()
        wait = asyncio.create_task(registry.request(
            context, {"accesses": [("E:/other-file", "write")]}, emit, 5,
        ))
        await asyncio.wait_for(pushed.wait(), 5)
        frame = json.loads(ws.send.await_args.args[0])
        assert frame["request_id"] == frame["response_id"] == "reply-c"
        assert frame["sequence"] == preceding["sequence"] + 1
        assert frame["body"]["delta"]["request_id"] == card_id != first_card_id
        await answer("c", "approve", reply_id="reply-c-again")
        assert (await wait).approved
        assert (await send_output(10))["request_id"] == "reply-c-again"
    finally:
        wait.cancel()
        await asyncio.gather(wait, return_exceptions=True)
        for owner in owners:
            runtime_guard_stream.close(owner)
