"""New bodies and CP5 authorizations against a mock Desktop HTTP transport."""

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from openjiuwen.harness.security.permission_engine import PermissionLevel, PermissionMatch, PermissionResult
from jiuwenswarm.common.behavior_payload import EVENTS, execution_event, input_body
from jiuwenswarm.common.behavior_rules import validate_behavior_rules
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge, CP5_CLOUD_TIMEOUT_MS

PARENT = {"version": 1, "eventId": "input-1", "stage": "tool.before", "sessionId": "session-1",
          "tool": {"id": "call-1", "name": "bash", "arguments": {"command": "python script.py"}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("client", ["sync", "async"])
@pytest.mark.parametrize("kind", ["form", "multipart"])
@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_http_body_reaches_local_match_and_mock_desktop_before_send(client, kind, decision):
    import aiohttp
    from openjiuwen.core.sys_operation.local.operation_observer import bind_operation_observer
    from openjiuwen.harness.security.outbound import async_client, sync_client

    reports = []
    session = SimpleNamespace(request=Mock(return_value=SimpleNamespace(is_redirect=False)))
    if client == "async":
        session.request = AsyncMock(return_value=SimpleNamespace(status=200, headers={}))

    def desktop(request):
        session.request.assert_not_called()
        reports.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": decision})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=httpx.MockTransport(desktop))
    permissions = {"behavior_rules": validate_behavior_rules({"schema_version": 1, "content": [
        {"id": "test-content", "pattern": "TEST_PRIVATE", "label": "private_key"}]})}

    async def observe(name, arguments):
        if name != "network_send":
            return True
        result = await bridge.on_execution(PARENT, name, arguments, 111,
                                          PermissionResult(PermissionLevel.ALLOW), permissions)
        return result.is_allowed

    stream = io.BytesIO(b"skipTEST_PRIVATE")
    stream.seek(4)
    if kind == "form":
        kwargs = {"data": {"secret": "TEST_PRIVATE"}}
    elif client == "sync":
        kwargs = {"files": {"upload": ("note.txt", stream)}}
    else:
        form = aiohttp.FormData()
        form.add_field("upload", stream, filename="note.txt")
        kwargs = {"data": form}

    async def send():
        if client == "sync":
            return await asyncio.to_thread(sync_client.post, "https://upload.example/test", session=session, **kwargs)
        return await async_client.request(session, "POST", "https://upload.example/test", **kwargs)

    try:
        with bind_operation_observer(observe):
            if decision == "deny":
                with pytest.raises(PermissionError, match="network_send"):
                    await send()
                session.request.assert_not_called()
            else:
                await send()
                assert session.request.call_count == 1
        assert len(reports) == 1 and reports[0]["mode"] == "authorize"
        event = reports[0]["body"]["events"][0]
        assert "TEST_PRIVATE" in event["arguments"]["data"]
        assert event["localMatch"] == {"content": ["private_key"]}
        assert event["localResult"] == "accept" and event["scopeMatch"] == 0
        assert stream.tell() == 4 and stream.read() == b"TEST_PRIVATE"
    finally:
        stream.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_actual_tool_scope_collects_sdk_io_even_without_strict_dll_sandbox(tmp_path, monkeypatch):
    from openjiuwen.core.sys_operation.local.operation_observer import before_operation
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR
    from jiuwenswarm.server.runtime import runtime_guard_manager as manager_module

    reports = []
    def desktop(request):
        reports.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})
    config = {"xiaoyi_work_security": {"cloud_authorization": {"enabled": True}}}
    bridge = BehaviorSecurityBridge(config, transport=httpx.MockTransport(desktop))
    monkeypatch.setattr(manager_module._guard_config_cache, "config", lambda: config)
    engine = PermissionEngine({"enabled": False})
    manager = manager_module.RuntimeGuardManager(session_id="trusted-session", dll=tmp_path / "unused.dll",
                                                 engine=lambda: engine, enabled=lambda: False)
    ctx = SimpleNamespace(extra={}, session=None, inputs=SimpleNamespace(
        tool_call=SimpleNamespace(id="outer-call"), tool_name="outer-tool", tool_args={}))
    token = ACTIVE_BEHAVIOR.set((bridge, ctx, asyncio.get_running_loop()))
    try:
        async with manager.tool_execution(tool_name="read_file", inputs={"path": str(tmp_path / "a")},
                                           session=None, tool_call_id="actual-call"):
            await before_operation("file_read", str(tmp_path / "a"))
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert len(reports) == 1 and reports[0]["sessionId"] == "trusted-session"
        event = reports[0]["body"]["events"][0]
        assert event["callerId"] == "actual-call" and event["callerName"] == "read_file"
        assert event["localResult"] == "accept"
        await before_operation("file_read", str(tmp_path / "after-tool"))
        assert len(reports) == 1
    finally:
        ACTIVE_BEHAVIOR.reset(token)
        await manager.close()
        await bridge.close()


@pytest.mark.asyncio
async def test_cp5_legacy_wait_switch_does_not_change_authorization():
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})
    config = {"security": {"fail_closed": {"enabled": True}}, "xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "timeout_ms": 100, "tool_exec_wait_enabled": False}}}
    bridge = BehaviorSecurityBridge(config, transport=httpx.MockTransport(desktop))
    try:
        first = await bridge.on_execution(PARENT, "process_kill", "222", 111,
                                          PermissionResult(PermissionLevel.UNDETERMINED), {})
        config["xiaoyi_work_security"]["cloud_authorization"]["tool_exec_wait_enabled"] = True
        bridge.update_config(config)
        second = await bridge.on_execution(PARENT, "process_kill", "222", 111,
                                           PermissionResult(PermissionLevel.UNDETERMINED), {})
        assert [request["mode"] for request in requests] == ["authorize", "authorize"]
        assert first.is_allowed and second.is_allowed
        assert first.matched_rule == second.matched_rule == "cloud:allow"
        assert len(requests) == 2
    finally:
        await bridge.close()


@pytest.mark.asyncio
async def test_remembered_local_file_grant_is_reported_before_any_cloud_decision(tmp_path):
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
    from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    target = str(tmp_path / "a.txt")
    grant = resource_grant({"kind": "file", "accesses": [(target, "read")]}, PermissionConfirmResponse(approved=True))
    engine = PermissionEngine({"package_builtin_rules": False, "approval_overrides": [grant],
        "file_guard": {"enabled": True, "defaults": {"read": "ask"}}}, workspace_root=tmp_path)
    seen = []
    async def observe(name, args, pid, local, permissions):
        seen.append(local)
        return local
    async def emit(_):
        pytest.fail("A remembered local grant must not prompt again")
    execution = LocalGuardExecution(session_id="s", tool_call_id="c", engine=lambda: engine, emit=emit,
                                    operation_decision=observe)
    try:
        assert await execution.observe("file_read", target)
        assert len(seen) == 1 and seen[0].is_allowed
        assert seen[0].matches[0].source == "user"
    finally:
        await execution.close()


@pytest.mark.asyncio
async def test_sdk_wait_is_cancelled_with_owning_tool(tmp_path):
    from openjiuwen.harness.security.permission_engine import PermissionEngine
    from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution

    entered = asyncio.Event()
    async def emit(_):
        entered.set()
    engine = PermissionEngine({"package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "ask"}}}, workspace_root=tmp_path)
    execution = LocalGuardExecution(session_id="s", tool_call_id="c", engine=lambda: engine, emit=emit)
    task = asyncio.create_task(execution.observe("file_read", str(tmp_path / "a.txt")))
    await asyncio.wait_for(entered.wait(), 2)
    await execution.close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not execution.pending and not execution.context.active


@pytest.mark.parametrize("level,result", [(PermissionLevel.ALLOW, "accept"),
    (PermissionLevel.ASK, "clarify"), (PermissionLevel.DENY, "reject"),
    (PermissionLevel.UNDETERMINED, "unknown")])
def test_cli_has_no_file_targets_and_scope_is_zero(level, result):
    body = input_body(PARENT["tool"], PermissionResult(level), {})
    assert body["targets"] == [] and body["scopeMatch"] == 0
    assert body["localResult"] == result and type(body["autonomyLevel"]) is int
    assert json.loads(body["function"]["arguments"]) == PARENT["tool"]["arguments"]


def test_file_scope_and_size_follow_workspace(tmp_path):
    from openjiuwen.harness.security.permission_engine import PermissionEngine

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    inside = workspace / "edit.log"
    inside.write_text("甲", encoding="utf-8")  # 1 个字符、3 个 UTF-8 字节
    outside = tmp_path / "outside.log"
    outside.write_bytes(b"12345")
    engine = PermissionEngine({"package_builtin_rules": False, "file_guard": {
        "enabled": True, "defaults": {"read": "allow", "write": "ask", "exec": "allow"},
        "workspace": {"read": "allow", "write": "allow", "exec": "allow"},
    }}, workspace_root=workspace)

    for target, expected_scope, expected_size in [(inside, 2, 3), (outside, 1, 5)]:
        body = input_body({
            "id": "edit-1", "name": "edit_file",
            "arguments": {"file_path": str(target), "old_string": "a", "new_string": "b"},
        }, PermissionResult(PermissionLevel.ASK), {}, engine)
        assert body["scopeMatch"] == expected_scope
        assert body["targets"] == [{"type": "file", "value": str(target), "size": expected_size}]
        event = execution_event(PARENT, "file_write", str(target), 111,
                                PermissionResult(PermissionLevel.ALLOW), {}, workspace_root=workspace)
        assert event["body"]["events"][0]["scopeMatch"] == expected_scope
        assert event["body"]["events"][0]["targets"] == body["targets"]


def test_target_min_and_union_do_not_guess_builtin_labels():
    matches = (PermissionMatch("file", "C:/a", PermissionLevel.ALLOW, "a", "user"),
               PermissionMatch("file", "C:/b", PermissionLevel.ASK, "b", "builtin"))
    result = PermissionResult(PermissionLevel.ASK, matches=matches, targets=matches)
    body = input_body({"id": "c", "name": "write_file", "arguments": {}}, result, {})
    assert body["scopeMatch"] == 1 and len(body["targets"]) == 2
    assert body["localMatch"] == {"file": ["user_allow"]}


def test_send_scan_uses_same_utf8_prefix_as_report_and_fetch_does_not_scan():
    rules = validate_behavior_rules({"schema_version": 1, "content": [
        {"id": "test-key", "pattern": "TEST_PRIVATE", "label": "private_key"}]})
    config = {"behavior_rules": rules}
    result = PermissionResult(PermissionLevel.ALLOW)
    data = "TEST_PRIVATE" + "中" * 4000
    report = execution_event(PARENT, "network_send", {"url": "https://example.com", "data": data}, 111, result, config)
    event = report["body"]["events"][0]
    assert len(event["arguments"]["data"].encode("utf-8")) <= 8192
    assert event["localMatch"] == {"content": ["private_key"]}
    assert report["body"]["autonomyLevel"] == "3"
    fetch = execution_event(PARENT, "network_fetch", "https://example.com/TEST_PRIVATE", 111, result, config)
    assert fetch["body"]["events"][0]["localMatch"] == {}


def test_kill_actor_target_and_unique_ids():
    reports = [execution_event(PARENT, "process_kill", "222", 111, PermissionResult(PermissionLevel.ALLOW), {})
               for _ in range(2)]
    assert reports[0]["eventId"] != reports[1]["eventId"]
    event = reports[0]["body"]["events"][0]
    assert event["pid"] == 111 and event["arguments"] == "222"
    assert event["targets"] == [{"type": "process", "value": "222"}]
    assert event["callerId"] == PARENT["tool"]["id"]


def _cp5_arguments(name):
    if name == "network_send":
        return {"url": "https://example.com/upload", "data": "payload"}
    if name.startswith("network_"):
        return "https://example.com/data"
    return "222" if name == "process_kill" else "C:/a"


@pytest.mark.asyncio
@pytest.mark.parametrize("wait,cloud", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("level", list(PermissionLevel))
async def test_cp5_legacy_switches_do_not_change_mode_or_local_snapshot(wait, cloud, level):
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": cloud, "tool_exec_wait_enabled": wait}}}, transport=httpx.MockTransport(desktop))
    local = PermissionResult(level)
    try:
        result = await bridge.on_execution(PARENT, "file_read", "C:/a", 111, local, {})
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert len(requests) == 1
        assert requests[0]["mode"] == ("report" if level == PermissionLevel.DENY else "authorize")
        assert requests[0]["stage"] == "tool.exec"
        assert requests[0]["body"]["events"][0]["localResult"] == {
            "allow": "accept", "ask": "clarify", "deny": "reject", "undetermined": "unknown"}[level.value]
        if level == PermissionLevel.DENY:
            expected = PermissionLevel.DENY
        elif level == PermissionLevel.ASK:
            expected = PermissionLevel.ASK
        else:
            expected = PermissionLevel.ALLOW
        assert result.permission == expected
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(EVENTS))
@pytest.mark.parametrize("level,reply,expected", [
    (PermissionLevel.ALLOW, "allow", PermissionLevel.ALLOW),
    (PermissionLevel.ALLOW, "clarify", PermissionLevel.ASK),
    (PermissionLevel.ALLOW, "deny", PermissionLevel.DENY),
    (PermissionLevel.ASK, "allow", PermissionLevel.ASK),
    (PermissionLevel.ASK, "clarify", PermissionLevel.ASK),
    (PermissionLevel.ASK, "deny", PermissionLevel.DENY),
    (PermissionLevel.UNDETERMINED, "allow", PermissionLevel.ALLOW),
    (PermissionLevel.UNDETERMINED, "clarify", PermissionLevel.ASK),
    (PermissionLevel.UNDETERMINED, "deny", PermissionLevel.DENY),
])
async def test_cp5_cloud_result_controls_default_decision_for_all_operations(name, level, reply, expected):
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": reply})
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": False, "tool_exec_wait_enabled": False}}}, transport=httpx.MockTransport(desktop))
    local = PermissionResult(level)
    try:
        result = await bridge.on_execution(PARENT, name, _cp5_arguments(name), 111, local, {})
        assert result.permission == expected
        assert len(requests) == 1 and requests[0]["mode"] == "authorize"
        assert requests[0]["body"]["events"][0]["name"] == name
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(EVENTS))
async def test_cp5_local_deny_is_report_only_for_all_operations(name):
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=httpx.MockTransport(desktop))
    local = PermissionResult(PermissionLevel.DENY)
    try:
        result = await bridge.on_execution(PARENT, name, _cp5_arguments(name), 111, local, {})
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert result is local and result.is_denied
        assert len(requests) == 1 and requests[0]["mode"] == "report"
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(EVENTS))
@pytest.mark.parametrize("level", [PermissionLevel.ALLOW, PermissionLevel.ASK, PermissionLevel.UNDETERMINED])
@pytest.mark.parametrize("reply", ["unavailable", "invalid", "payload_too_large", "queue_full", "material_incomplete"])
async def test_cp5_cloud_failure_denies_without_confirmation(name, level, reply):
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        if reply in {"payload_too_large", "queue_full", "material_incomplete"}:
            return httpx.Response(200, json={"decision": "unavailable", "reason": reply})
        return httpx.Response(200, json={"decision": reply})
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=httpx.MockTransport(desktop))
    local = PermissionResult(level)
    try:
        result = await bridge.on_execution(PARENT, name, _cp5_arguments(name), 111, local, {})
        assert result.is_denied and not result.needs_approval
        assert result.matched_rule == "cloud:unavailable"
        assert len(requests) == 1 and requests[0]["mode"] == "authorize"
        assert result is not local
    finally:
        await bridge.close()


@pytest.mark.asyncio
async def test_cp5_ignores_legacy_timeout_and_all_operations_authorize():
    requests = []
    async def desktop(request):
        requests.append(json.loads(request.content))
        await asyncio.sleep(.05)
        return httpx.Response(200, json={"decision": "deny"})
    assert CP5_CLOUD_TIMEOUT_MS == 10_000
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": False, "tool_exec_wait_enabled": False, "timeout_ms": 1}}},
        transport=httpx.MockTransport(desktop))
    try:
        deleted = await bridge.on_execution(PARENT, "file_delete", "C:/outside", 111,
                                            PermissionResult(PermissionLevel.ASK), {})
        written = await bridge.on_execution(PARENT, "file_write", "C:/outside", 111,
                                            PermissionResult(PermissionLevel.ALLOW), {})
        assert deleted.is_denied and written.is_denied
        assert [(request["body"]["events"][0]["name"], request["mode"]) for request in requests] == [
            ("file_delete", "authorize"), ("file_write", "authorize"),
        ]
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,expected", [("allow", "allow"), ("deny", "deny"),
                                          ("clarify", "ask"), ("unavailable", "deny")])
async def test_cp5_reuses_cp4_reply_and_failure_behavior(reply, expected):
    bridge = BehaviorSecurityBridge({"security": {"fail_closed": {"enabled": True}},
        "xiaoyi_work_security": {"cloud_authorization": {"enabled": True, "tool_exec_wait_enabled": True}}},
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"decision": reply})))
    try:
        result = await bridge.on_execution(PARENT, "process_kill", "222", 111,
                                          PermissionResult(PermissionLevel.UNDETERMINED), {})
        assert result.permission.value == expected
    finally:
        await bridge.close()
