"""CP4 allow-once receipts cover SDK and native I/O only in the approved call."""

import asyncio
from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
from openjiuwen.core.sys_operation.local._rw_lock_manager import ReadWriteLockManager
from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
from openjiuwen.core.sys_operation.local.operation_observer import before_operation
from openjiuwen.core.sys_operation.local.process_launcher import create_process
from openjiuwen.harness.rails.interrupt.interrupt_base import ApproveResult, InterruptResult
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.host import ToolPermissionHost
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
from jiuwenswarm.agents.harness.common.channel_runtime_context import CURRENT_CHANNEL_ID
from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR, BehaviorSecurityBridge
from jiuwenswarm.server.runtime import runtime_guard_manager as manager_module
from jiuwenswarm.server.runtime.runtime_guard_bridge import APPROVALS, WindowsGuardExecution


@pytest_asyncio.fixture
async def approved_call(tmp_path, monkeypatch):
    target = tmp_path / "approved.txt"
    target.write_text("APPROVED_CONTENT", encoding="utf-8")
    args = {"path": str(target)}
    config = {"enabled": True, "package_builtin_rules": False, "tools": {"read_file": "allow"},
              "file_guard": {"enabled": True, "defaults": {"read": "ask", "write": "ask"}}}
    rail = PermissionInterruptRail(config=config, host=ToolPermissionHost(resolve_workspace_dir=lambda: tmp_path))
    state = {}
    session = SimpleNamespace(get_session_id=lambda: "approved-session", get_state=state.get, update_state=state.update)
    ctx = SimpleNamespace(session=session)
    call = ToolCall(id="approved-call", type="function", name="read_file", arguments=json.dumps(args))
    assert isinstance(await rail.resolve_interrupt(ctx, call, None), InterruptResult)
    assert isinstance(await rail.resolve_interrupt(ctx, call, {
        "approved": True, "auto_confirm": False, "authorization_mode": "allow",
    }), ApproveResult)

    case = SimpleNamespace(target=target, args=args, rail=rail, session=session, cards=[], reports=[], desktop_status=200)

    async def push(message):
        case.cards.append(message)
        assert APPROVALS.resolve(message["session_id"], message["request_id"], PermissionConfirmResponse(approved=False))

    def desktop(request):
        event = json.loads(request.content)
        case.reports.append(event)
        local_default_ask = any(
            item.get("localResult") == "clarify"
            for item in (event.get("body") or {}).get("events", [])
        )
        decision = "clarify" if event["mode"] == "authorize" and local_default_ask else "allow"
        return httpx.Response(case.desktop_status, json={
            "decision": decision if event["mode"] == "authorize" else "accepted"})

    live = {"xiaoyi_work_security": {"cloud_authorization": {"enabled": True, "tool_exec_wait_enabled": False}}}
    bridge = BehaviorSecurityBridge(live, transport=httpx.MockTransport(desktop))
    monkeypatch.setattr(manager_module._guard_config_cache, "config", lambda: live)
    monkeypatch.setattr(ReadWriteLockManager, "_lock_dir", tmp_path / "locks")
    manager = manager_module.RuntimeGuardManager(session_id="approved-session", dll=tmp_path / "unused.dll",
        engine=lambda: rail.runtime_engine(manager.session_id), enabled=lambda: False, push=push)
    manager.take_approval = Mock(side_effect=lambda cid, name, inputs: rail.take_runtime_approval(
        manager.session_id, cid, name, inputs, include_operation=True))
    case.manager = manager
    case.scope = lambda **kwargs: manager.tool_execution(
        **{"tool_name": "read_file", "inputs": args, "session": session, "tool_call_id": "approved-call", **kwargs})
    case.fs = FsOperation("approval-handoff", OperationMode.LOCAL, "test",
                          LocalWorkConfig(sandbox_root=[str(tmp_path)], restrict_to_sandbox=True))
    context = SimpleNamespace(extra={}, session=session, inputs=SimpleNamespace(
        tool_call=call, tool_name="read_file", tool_args=args))
    active = ACTIVE_BEHAVIOR.set((bridge, context, asyncio.get_running_loop()))
    channel = CURRENT_CHANNEL_ID.set("desktop")
    try:
        yield case
    finally:
        ACTIVE_BEHAVIOR.reset(active)
        CURRENT_CHANNEL_ID.reset(channel)
        await manager.close(permanent=True)
        await bridge.close()
        await ReadWriteLockManager.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("desktop_status", [200])
@pytest.mark.parametrize("strict_guard", [False, True])
async def test_cp4_allow_once_reads_sdk_file_without_second_prompt(approved_call, desktop_status, strict_guard):
    case = approved_call
    case.desktop_status = desktop_status
    case.manager.enabled = lambda: strict_guard
    async with case.scope():
        result = await case.fs.read_file(str(case.target), only_read=True)
    assert result.code == 0 and "APPROVED_CONTENT" in str(result.data)
    assert case.cards == []
    case.manager.take_approval.assert_called_once_with("approved-call", "read_file", case.args)
    bridge = ACTIVE_BEHAVIOR.get()[0]
    if bridge.tasks:
        await asyncio.gather(*list(bridge.tasks))
    assert len(case.reports) == 1
    report = case.reports[0]
    assert report["stage"] == "tool.exec" and report["mode"] == "report"
    event = report["body"]["events"][0]
    assert (event["name"], event["callerId"], event["localResult"], event["scopeMatch"]) == (
        "file_read", "approved-call", "accept", 0), event


@pytest.mark.asyncio
async def test_cp5_unavailable_preserves_current_grant_without_fresh_confirmation(approved_call):
    case = approved_call
    case.desktop_status = 400
    # Put the target outside the workspace so the operation is defaults-only;
    # otherwise the concrete workspace grant correctly produces report-only audit.
    case.rail.runtime_engine(case.manager.session_id).update_workspace_root(case.target.parent / "workspace")
    async with case.scope():
        await before_operation("file_read", str(case.target))
    assert case.cards == []
    assert len(case.reports) == 1 and case.reports[0]["mode"] == "report"
    assert case.reports[0]["body"]["events"][0]["localResult"] == "accept"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["path", "action", "next_call", "same_id_again", "session"])
async def test_sdk_allow_once_does_not_expand_approval(approved_call, tmp_path, boundary):
    case = approved_call
    async with case.scope():
        await before_operation("file_read", str(case.target))
        if boundary in {"path", "action"}:
            name = "file_write" if boundary == "action" else "file_read"
            target = case.target if boundary == "action" else tmp_path / "unapproved.txt"
            with pytest.raises(PermissionError):
                await before_operation(name, str(target))
    if boundary in {"next_call", "same_id_again", "session"}:
        if boundary == "session":
            case.manager.session_id = "other-session"
        async with case.scope(tool_call_id="next-call" if boundary == "next_call" else "approved-call"):
            with pytest.raises(PermissionError):
                await before_operation("file_read", str(case.target))
    assert len(case.cards) == 1
    assert case.target.read_text(encoding="utf-8") == "APPROVED_CONTENT"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["inputs", "tool", "call", "session", "policy_before", "policy_after", "deny"])
async def test_sdk_rejects_mismatched_or_stale_cp4_receipt(approved_call, boundary):
    case = approved_call
    options = {}
    if boundary == "inputs":
        options["inputs"] = {**case.args, "head": 1}
    elif boundary == "tool":
        options["tool_name"] = "other_tool"
    elif boundary == "call":
        options["tool_call_id"] = "other-call"
    elif boundary == "session":
        case.manager.session_id = "other-session"

    def change_policy():
        config = deepcopy(case.rail.runtime_engine(case.manager.session_id).config)
        config["file_guard"]["defaults"]["read"] = "deny" if boundary == "deny" else "ask"
        config["file_guard"]["defaults"]["write"] = "deny"
        case.rail.update_config(config)

    if boundary == "policy_before":
        change_policy()
    async with case.scope(**options):
        if boundary in {"policy_after", "deny"}:
            change_policy()
        with pytest.raises(PermissionError):
            await before_operation("file_read", str(case.target))
    assert len(case.cards) == (0 if boundary == "deny" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["sdk", "native"])
@pytest.mark.parametrize("changed_policy", [False, True])
async def test_sdk_and_delayed_native_launch_share_only_current_cp4_receipt(approved_call, first, changed_policy):
    case = approved_call

    class NativeExecution(WindowsGuardExecution):
        async def __aenter__(self):
            # Native setup yields; a rule change here must invalidate the receipt
            # already consumed by the SDK observer at tool entry.
            await asyncio.sleep(0)
            if changed_policy:
                config = deepcopy(case.rail.runtime_engine(case.manager.session_id).config)
                config["file_guard"]["defaults"]["write"] = "deny"
                case.rail.update_config(config)
            self.job = SimpleNamespace(contains=lambda pid: pid == os.getpid(), active_processes=lambda: 0,
                                       close=lambda: None)
            return self

        async def launch(self, factory, *args, **kwargs):
            allowed = await self.check_file_batch(os.getpid(), [(str(case.target), 1)])
            return await factory(*args, **kwargs) if allowed else "denied"

    case.manager.execution_factory = NativeExecution
    factory = AsyncMock(return_value="process")
    async with case.scope():
        if first == "sdk":
            await before_operation("file_read", str(case.target))
        assert await create_process(factory) == ("denied" if changed_policy else "process")
        if first == "native":
            if changed_policy:
                with pytest.raises(PermissionError):
                    await before_operation("file_read", str(case.target))
            else:
                await before_operation("file_read", str(case.target))
    case.manager.take_approval.assert_called_once()
    if changed_policy:
        factory.assert_not_awaited()
        assert len(case.cards) == (2 if first == "native" else 1)
    else:
        factory.assert_awaited_once()
        assert case.cards == []
