"""FileGuard concrete/default routing, permanent grants and full-access deletion."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.harness.security.permission_engine import PermissionLevel, PermissionMatch, PermissionResult
from jiuwenswarm.common.behavior_payload import execution_event, input_body
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge, raw_event
from jiuwenswarm.agents.harness.common.rails.interrupt.desktop_permission_rail import DesktopPermissionInterruptRail

PARENT = {"version": 1, "eventId": "input-1", "stage": "tool.before", "sessionId": "session-1",
          "tool": {"id": "call-1", "name": "write_file", "arguments": {"path": "C:/outside/a.txt"}}}


def file_match(path, permission, operation="write", default=False, rule_id=None):
    return PermissionMatch(
        "file", path, permission,
        rule_id or ("file_guard:defaults" if default else f"file_guard:prefix:{path}"),
        "user", operation, default,
    )


def file_result(*entries):
    matches = [file_match(*entry) for entry in entries]
    levels = [match.permission for match in matches]
    permission = PermissionLevel.DENY if PermissionLevel.DENY in levels else (
        PermissionLevel.ASK if PermissionLevel.ASK in levels else PermissionLevel.ALLOW
    )
    targets = [PermissionMatch("file", match.target, match.permission, "", operation=match.operation)
               for match in matches]
    return PermissionResult(permission, matches=tuple(matches), targets=tuple(targets))


def bridge(decision="allow", *, full_access=False):
    config = {"permissions": {"enabled": not full_access}, "xiaoyi_work_security": {
        "cloud_authorization": {"enabled": True}}}
    result = BehaviorSecurityBridge(config)
    result._send = AsyncMock(side_effect=lambda event: {"decision": decision})
    return result


@pytest.mark.asyncio
async def test_concrete_file_rule_only_reports_and_does_not_wait():
    bridge_ = bridge()
    release = asyncio.Event()

    async def delayed(event):
        await release.wait()
        return {"decision": "deny"}

    bridge_._send = AsyncMock(side_effect=delayed)
    result = await asyncio.wait_for(
        bridge_.on_execution(PARENT, "file_write", "C:/workspace/a.txt", 111,
                             file_result(("C:/workspace/a.txt", PermissionLevel.ALLOW)), {}),
        timeout=0.1,
    )
    assert result.is_allowed
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    release.set()
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud,expected", [
    ("allow", PermissionLevel.ALLOW),
    ("clarify", PermissionLevel.ASK),
    ("deny", PermissionLevel.DENY),
])
async def test_default_write_uses_cloud_result_directly(cloud, expected):
    bridge_ = bridge(cloud)
    local = file_result(("C:/outside/a.txt", PermissionLevel.ASK, "write", True))
    result = await bridge_.on_execution(PARENT, "file_write", "C:/outside/a.txt", 111, local, {})
    assert result.permission == expected
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud,expected", [
    ("allow", PermissionLevel.ASK),
    ("clarify", PermissionLevel.ASK),
    ("deny", PermissionLevel.DENY),
    ("unavailable", PermissionLevel.DENY),
])
async def test_default_write_without_match_trace_uses_cloud_result_directly(cloud, expected):
    bridge_ = bridge(cloud)
    # Real CP5 events can have a local default ASK but no localMatch/targets trace.
    # A local explicit ASK must be retained even when the cloud returns ACCEPT.
    local = PermissionResult(PermissionLevel.ASK)
    result = await bridge_.on_execution(PARENT, "file_write", "C:/outside/a.txt", 111, local, {})
    assert result.permission == expected
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
async def test_tool_input_default_ask_adopts_cloud_allow():
    bridge_ = bridge("allow")
    event = raw_event(SimpleNamespace(
        session=SimpleNamespace(get_session_id=lambda: "session-1"),
        inputs=SimpleNamespace(tool_call=SimpleNamespace(id="call-1"),
                               tool_name="write_file", tool_args={}),
        extra={},
    ), "tool.before")
    result = await bridge_.decide(event, PermissionResult(
        PermissionLevel.ASK, matched_rule="file_guard:defaults",
    ))
    assert result.is_allowed and result.matched_rule == "cloud:allow"
    await bridge_.close()


@pytest.mark.asyncio
async def test_concrete_tool_ask_is_not_replaced_by_cloud_allow():
    bridge_ = bridge("allow")
    event = raw_event(SimpleNamespace(
        session=SimpleNamespace(get_session_id=lambda: "session-1"),
        inputs=SimpleNamespace(tool_call=SimpleNamespace(id="call-1"),
                               tool_name="write_file", tool_args={}),
        extra={},
    ), "tool.before")
    result = await bridge_.decide(event, PermissionResult(
        PermissionLevel.ASK, matched_rule="tools.write_file",
    ))
    assert result.permission == PermissionLevel.ASK
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("default,expected", [
    (PermissionLevel.ASK, PermissionLevel.ASK),
    (PermissionLevel.ALLOW, PermissionLevel.ALLOW),
])
async def test_cloud_failure_restores_the_same_default(default, expected):
    bridge_ = bridge("unavailable")
    operation = "write" if default == PermissionLevel.ASK else "exec"
    local = file_result(("C:/outside/a.txt", default, operation, True))
    result = await bridge_.on_execution(PARENT, "file_write", "C:/outside/a.txt", 111, local, {})
    assert result.permission == expected
    assert result.matched_rule == "file_guard:defaults"
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud,expected", [
    ("allow", PermissionLevel.ALLOW),
    ("clarify", PermissionLevel.ASK),
    ("deny", PermissionLevel.DENY),
    ("unavailable", PermissionLevel.ASK),
])
async def test_explicit_default_without_trace_adopts_cloud_and_restores_default(cloud, expected):
    bridge_ = bridge(cloud)
    local = PermissionResult(PermissionLevel.ASK, matched_rule="file_guard:defaults")
    result = await bridge_.on_execution(PARENT, "file_write", "C:/outside/a.txt", 111, local, {})
    assert result.permission == expected
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
async def test_concrete_file_rule_without_trace_only_reports():
    bridge_ = bridge("deny")
    local = PermissionResult(PermissionLevel.ASK, matched_rule="file_guard:prefix:C:/workspace")
    result = await bridge_.on_execution(PARENT, "file_write", "C:/workspace/a.txt", 111, local, {})
    assert result.needs_approval
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    await bridge_.close()


@pytest.mark.asyncio
async def test_mixed_concrete_ask_and_default_cloud_allow_keeps_local_ask():
    bridge_ = bridge("allow")
    local = file_result(
        ("C:/workspace/a.txt", PermissionLevel.ASK),
        ("C:/outside/b.txt", PermissionLevel.ASK, "write", True),
    )
    event = raw_event(SimpleNamespace(
        session=SimpleNamespace(get_session_id=lambda: "session-1"),
        inputs=SimpleNamespace(tool_call=SimpleNamespace(id="call-1"),
                               tool_name="write_file", tool_args={}),
        extra={},
    ), "tool.before")
    event["body"] = input_body(event["tool"], local, {})
    result = await bridge_.decide(event, local)
    assert result.needs_approval
    modes = [call.args[0]["mode"] for call in bridge_._send.call_args_list]
    assert modes == ["report", "authorize"]
    await bridge_.close()


@pytest.mark.asyncio
async def test_permanent_grant_overrides_old_cloud_reject_but_still_reports():
    bridge_ = bridge("deny")
    event = execution_event(PARENT, "file_write", "C:/outside/a.txt", 111,
                            file_result(("C:/outside/a.txt", PermissionLevel.ALLOW)), {})
    bridge_.decisions[event["eventId"]] = PermissionResult(PermissionLevel.DENY)
    local = file_result(("C:/outside/a.txt", PermissionLevel.ALLOW))
    local.matched_rule = "permanent_grant"
    result = await bridge_.decide(event, local, permanent=True)
    assert result.is_allowed and result.matched_rule == "permanent_grant"
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    await bridge_.close()


@pytest.mark.asyncio
async def test_full_access_delete_cannot_use_permanent_grant():
    bridge_ = bridge("deny", full_access=True)
    local = file_result(("C:/outside/a.txt", PermissionLevel.ALLOW, "delete"))
    local.matched_rule = "permanent_grant"
    result = await bridge_.on_execution(PARENT, "file_delete", "C:/outside/a.txt", 111, local, {})
    assert result.is_denied and result.matched_rule == "cloud:reject"
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
async def test_full_access_delete_concrete_rule_only_reports():
    bridge_ = bridge("deny", full_access=True)
    local = file_result(("C:/outside/a.txt", PermissionLevel.ALLOW, "delete"))
    result = await bridge_.on_execution(PARENT, "file_delete", "C:/outside/a.txt", 111, local, {})
    assert result.is_allowed
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud,expected", [
    ("allow", PermissionLevel.ALLOW),
    ("clarify", PermissionLevel.ASK),
    ("deny", PermissionLevel.DENY),
    ("unavailable", PermissionLevel.ALLOW),
])
async def test_full_access_delete_without_match_trace_still_uses_cloud(cloud, expected):
    bridge_ = bridge(cloud, full_access=True)
    local = PermissionResult(PermissionLevel.ASK, matched_rule="del_guard:outside_workspace_delete")
    result = await bridge_.on_execution(PARENT, "file_delete", "C:/outside/a.txt", 111, local, {})
    assert result.permission == expected
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
async def test_full_access_delete_failure_restores_defaults():
    bridge_ = bridge("unavailable", full_access=True)
    local = file_result(("C:/outside/a.txt", PermissionLevel.ALLOW, "delete", True))
    local.matched_rule = "permanent_grant"
    result = await bridge_.on_execution(PARENT, "file_delete", "C:/outside/a.txt", 111, local, {})
    assert result.is_allowed and result.matched_rule == "file_guard:defaults"
    await bridge_.close()


@pytest.mark.asyncio
async def test_mixed_resources_are_decided_independently_before_aggregation():
    bridge_ = bridge("allow")
    local = file_result(
        ("C:/workspace/a.txt", PermissionLevel.ALLOW),
        ("C:/outside/b.txt", PermissionLevel.ASK, "write", True),
    )
    event = raw_event(SimpleNamespace(
        session=SimpleNamespace(get_session_id=lambda: "session-1"),
        inputs=SimpleNamespace(tool_call=SimpleNamespace(id="call-1"),
                               tool_name="write_file", tool_args={}),
        extra={},
    ), "tool.before")
    event["body"] = input_body(event["tool"], local, {})
    result = await bridge_.decide(event, local)
    assert result.is_allowed
    modes = [call.args[0]["mode"] for call in bridge_._send.call_args_list]
    assert modes == ["report", "authorize"]
    await bridge_.close()


@pytest.mark.asyncio
async def test_mixed_concrete_deny_dominates_default_allow():
    bridge_ = bridge("allow")
    local = file_result(
        ("C:/workspace/a.txt", PermissionLevel.DENY),
        ("C:/outside/b.txt", PermissionLevel.ALLOW, "write", True),
    )
    event = raw_event(SimpleNamespace(
        session=SimpleNamespace(get_session_id=lambda: "session-1"),
        inputs=SimpleNamespace(tool_call=SimpleNamespace(id="call-1"),
                               tool_name="write_file", tool_args={}),
        extra={},
    ), "tool.before")
    event["body"] = input_body(event["tool"], local, {})
    result = await bridge_.decide(event, local)
    assert result.is_denied
    await bridge_.close()


@pytest.mark.asyncio
async def test_desktop_rail_adopts_cloud_allow_for_default_ask():
    rail = DesktopPermissionInterruptRail.__new__(DesktopPermissionInterruptRail)
    external = PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow")
    rail._host = SimpleNamespace(on_permission_evaluated=AsyncMock(return_value=external))
    result = await rail._apply_host_evaluation(
        SimpleNamespace(extra={}), None, PermissionResult(PermissionLevel.ASK),
    )
    assert result is external


def test_permanent_grant_keys_use_disk_grant_not_session_overlay(monkeypatch):
    from jiuwenswarm.common.behavior_security import _permanent_file_grant_keys
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant
    from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
    from openjiuwen.harness.security.permission_engine import PermissionEngine

    target = "C:/workspace/a.txt"
    grant = resource_grant({"kind": "file", "accesses": [(target, "write")]}, PermissionConfirmResponse(approved=True))
    engine = PermissionEngine({"approval_overrides": [grant]})
    local = file_result((target, PermissionLevel.ALLOW))
    local.matched_rule = "file_resource_grant"
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist._disk_permissions",
        lambda: {"approval_overrides": [grant]},
    )
    assert _permanent_file_grant_keys(local, engine, "write_file", {"path": target})
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist._disk_permissions",
        lambda: {"approval_overrides": []},
    )
    assert not _permanent_file_grant_keys(local, engine, "write_file", {"path": target})


@pytest.mark.asyncio
async def test_real_permission_engine_concrete_allow_keeps_trace():
    from pathlib import Path
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from jiuwenswarm.common.behavior_security import _file_resource_views

    engine = PermissionEngine({
        "package_builtin_rules": False,
        "tools": {"write_file": "allow"},
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
            "paths": [{"path": "C:/workspace", "write": "allow"}],
        },
    }, workspace_root=Path("C:/workspace"))
    local = await engine.check_permission("write_file", {"path": "C:/workspace/a.txt"})
    views = _file_resource_views(local)
    assert len(views) == 1 and views[0]["concrete"] and not views[0]["defaults_only"]
    bridge_ = bridge()
    result = await bridge_.on_execution(PARENT, "file_write", "C:/workspace/a.txt", 111, local, {})
    assert result.is_allowed
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    await bridge_.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [PermissionLevel.ALLOW, PermissionLevel.ASK, PermissionLevel.DENY])
async def test_real_workspace_rule_is_concrete_and_only_reports(level):
    from pathlib import Path
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from jiuwenswarm.common.behavior_security import _file_resource_views

    engine = PermissionEngine({
        "package_builtin_rules": False,
        "tools": {"write_file": "allow"},
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
            "workspace": {"read": "allow", "write": level.value, "exec": "allow"},
        },
    }, workspace_root=Path("C:/workspace"))
    local = await engine.check_permission("write_file", {"path": "C:/workspace/a.txt"})
    views = _file_resource_views(local)
    assert len(views) == 1 and views[0]["concrete"] and not views[0]["defaults_only"]
    bridge_ = bridge("allow")
    result = await bridge_.on_execution(PARENT, "file_write", "C:/workspace/a.txt", 111, local, {})
    assert result.permission == level
    assert bridge_._send.call_args.args[0]["mode"] == "report"
    await bridge_.close()


@pytest.mark.asyncio
async def test_real_permission_engine_defaults_are_the_only_cloud_input():
    from pathlib import Path
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from jiuwenswarm.common.behavior_security import _file_resource_views

    engine = PermissionEngine({
        "package_builtin_rules": False,
        "tools": {"write_file": "allow"},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"}},
    }, workspace_root=Path("C:/workspace"))
    local = await engine.check_permission("write_file", {"path": "C:/outside/a.txt"})
    views = _file_resource_views(local)
    assert len(views) == 1 and views[0]["defaults_only"]
    bridge_ = bridge("allow")
    result = await bridge_.on_execution(PARENT, "file_write", "C:/outside/a.txt", 111, local, {})
    assert result.is_allowed and result.matched_rule == "cloud:allow"
    assert bridge_._send.call_args.args[0]["mode"] == "authorize"
    await bridge_.close()


@pytest.mark.asyncio
async def test_local_guard_full_access_delete_preserves_file_on_cloud_reject(tmp_path, monkeypatch):
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
    from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    target = tmp_path / "must-remain.txt"
    target.write_text("do not delete")
    grant = resource_grant({"kind": "file", "accesses": [(str(target), "write")]}, PermissionConfirmResponse(approved=True))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist._disk_permissions",
        lambda: {"approval_overrides": [grant]},
    )
    engine = PermissionEngine({
        "enabled": False,
        "package_builtin_rules": False,
        "approval_overrides": [grant],
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
    }, workspace_root=tmp_path / "workspace")
    bridge_ = bridge("deny", full_access=True)
    parent = {"version": 1, "eventId": "local-delete", "stage": "tool.before", "sessionId": "session-1",
              "tool": {"id": "call-1", "name": "bash", "arguments": {"command": "delete"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge_.on_execution(parent, name, arguments, pid, local, permissions)

    execution = LocalGuardExecution(session_id="local-delete", tool_call_id="local-delete",
                                    engine=lambda: engine, emit=AsyncMock(), operation_decision=operation)
    try:
        assert await execution.observe("file_delete", str(target)) is False
        assert target.exists()
    finally:
        await execution.close()
        await bridge_.close()
