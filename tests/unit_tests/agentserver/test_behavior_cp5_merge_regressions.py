"""CP5 retains upstream file identity and request cancellation protections."""

import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.sys_operation.local.process_launcher import create_process
from openjiuwen.harness.security.permission_engine import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
from jiuwenswarm.common.behavior_payload import execution_event
from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR
from jiuwenswarm.server.runtime.runtime_guard_bridge import (
    _PipeRequest, _REPLY, RuntimeApprovalRequests, WindowsGuardExecution,
)
from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution


@pytest.mark.asyncio
@pytest.mark.parametrize("collecting", [False, True])
async def test_legacy_guard_cleanup_does_not_add_cp5_but_active_cp5_keeps_deny(tmp_path, collecting):
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
                               "tools": {"process_kill": "deny"}})
    observed = []

    async def observe(name, arguments, pid, local, permissions):
        observed.append((name, arguments, pid, local))
        return local

    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "unused.dll",
        engine=lambda: engine, emit=AsyncMock(side_effect=AssertionError("No prompt expected")),
        operation_decision=observe if collecting else None)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    request = _PipeRequest(execution)
    request.pid = 123
    request.transport = Mock()
    request.transport.is_closing.return_value = False
    try:
        await request._respond(7, 69, b"456")
        assert _REPLY.unpack(request.transport.write.call_args.args[0]) == (0x44475031, 7, int(not collecting))
        if collecting:
            assert len(observed) == 1 and observed[0][:3] == ("process_kill", "456", 123)
            assert observed[0][3].is_denied
        else:
            assert not observed
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identity applies here")
@pytest.mark.parametrize("entry", ["native", "sdk"])
@pytest.mark.parametrize("decision", ["deny", "ask", "replace_during_approval"])
async def test_cp5_file_write_keeps_alias_policy_and_identity(tmp_path, monkeypatch, entry, decision):
    from jiuwenswarm.server.runtime import runtime_guard_bridge
    from jiuwenswarm.server.runtime.win_file_identity import WindowsFileIdentity

    target, alias = tmp_path / "write.txt", tmp_path / "protected-alias.txt"
    names = tuple(sorted((target.resolve(), alias.resolve())))
    identity = WindowsFileIdentity(1, "original", names)
    monkeypatch.setattr(runtime_guard_bridge, "read_file_identity", lambda _path: identity)
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"write": "allow"},
                       "paths": [{"path": str(alias), "write": "deny" if decision == "deny" else "ask"}]}},
        workspace_root=tmp_path)
    registry, cards, events = RuntimeApprovalRequests(), [], []

    async def emit(card):
        nonlocal identity
        cards.append(card)
        assert card["resource"]["can_remember"] is False
        if decision == "replace_during_approval":
            identity = WindowsFileIdentity(1, "replaced", names)
        assert registry.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    async def observe(name, arguments, pid, local, permissions):
        events.append(execution_event({"sessionId": "s", "tool": {"id": "call", "name": "write_file"}},
                                      name, arguments, pid, local, permissions))
        return local

    options = dict(session_id="s", tool_call_id="call", engine=lambda: engine,
                   emit=emit, approvals=registry, operation_decision=observe)
    if entry == "sdk":
        execution = LocalGuardExecution(**options)
    else:
        execution = WindowsGuardExecution(dll=tmp_path / "unused.dll", **options)
        execution.job = SimpleNamespace(contains=lambda pid: pid == os.getpid(), close=lambda: None)
    try:
        if entry == "sdk":
            allowed = await execution.observe("file_write", str(target))
        else:
            request = _PipeRequest(execution)
            request.pid = os.getpid()
            request.transport = Mock()
            request.transport.is_closing.return_value = False
            await request._respond(7, 65, str(target).encode("utf-8"))
            allowed = bool(_REPLY.unpack(request.transport.write.call_args.args[0])[2])
        assert allowed is (decision == "ask")
        assert len(cards) == (0 if decision == "deny" else 1)
        assert len(events) == 1
        event = events[0]["body"]["events"][0]
        assert event["targets"] == [{"type": "file", "value": str(target), "size": 0}]
        assert event["localResult"] == ("reject" if decision == "deny" else "clarify")
        assert event["scopeMatch"] == 1
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["none", "interrupt", "stream_stop"])
async def test_collection_startup_failure_never_relaunches_cancelled_request(tmp_path, stop):
    from jiuwenswarm.server.request_context import set_current_stream_stop, reset_current_stream_stop
    from jiuwenswarm.server.runtime.runtime_guard_manager import RuntimeGuardManager
    from tests.unit_tests.agentserver.test_runtime_guard_manager import Execution

    entered, release, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class FailingCollector(Execution):
        async def __aenter__(self):
            entered.set()
            await release.wait()
            raise RuntimeError("collector setup failed")

    manager = RuntimeGuardManager(session_id="s", dll=tmp_path / "unused.dll", enabled=lambda: False,
        engine=lambda: PermissionEngine({"enabled": False}), execution_factory=FailingCollector)
    ctx = SimpleNamespace(extra={}, session=None, inputs=SimpleNamespace(
        tool_call=SimpleNamespace(id="call"), tool_name="bash", tool_args={}))
    factory = AsyncMock(return_value="plain-process")

    async def run():
        behavior = ACTIVE_BEHAVIOR.set((Mock(), ctx, asyncio.get_running_loop()))
        stream = set_current_stream_stop(stopped)
        try:
            async with manager.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
                return await create_process(factory)
        finally:
            reset_current_stream_stop(stream)
            ACTIVE_BEHAVIOR.reset(behavior)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if stop == "interrupt":
            await manager.interrupt(manager.interrupt_targets(None))
        elif stop == "stream_stop":
            stopped.set()
        release.set()
        if stop == "none":
            assert await task == "plain-process"
            factory.assert_awaited_once()
        else:
            with pytest.raises(RuntimeError if stop == "interrupt" else asyncio.CancelledError):
                await task
            factory.assert_not_awaited()
        assert not manager.active and not manager._execution_requests
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await manager.close()
