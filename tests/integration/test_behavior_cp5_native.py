"""Actual injected process + temporary files/loopback HTTP + mock Desktop."""

import asyncio
import json
import os
import shutil
from pathlib import Path
import sys

import httpx
import pytest

from jiuwenbox.supervisor import win_recycle_broker as recycle
from openjiuwen.harness.security.permission_engine import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge
from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution

ROOT = Path(__file__).resolve().parents[2]
DLL = Path(os.environ.get("CP5_TEST_DLL", ROOT / "jiuwenbox/src/jiuwenbox/native/jiuwen_runtime_guard.dll"))
CLIENT = Path(os.environ.get("CP5_TEST_CLIENT", DLL.parent / "dll_guard/build/cp5_client.exe"))
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not DLL.is_file() or not CLIENT.is_file(),
                                reason="Build CP5 DLL and client first")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,returncode", [("allow", 0), ("deny", 10)])
async def test_seven_events_and_kill_cloud_decision(tmp_path, reply, returncode):
    source, target = tmp_path / "source.txt", tmp_path / "target.txt"
    source.write_text("CONTENT")
    requests, received = [], []
    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        name = event["body"]["events"][0]["name"]
        decision = reply if event["mode"] == "authorize" and name == "process_kill" else "allow"
        return httpx.Response(200, json={"decision": decision if event["mode"] == "authorize" else "accepted"})
    cfg = {"xiaoyi_work_security": {"cloud_authorization": {"enabled": True, "tool_exec_wait_enabled": True}}}
    bridge = BehaviorSecurityBridge(cfg, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "behavior_rules": {"schema_version": 1, "content": [
            {"id": "test-only", "pattern": "TEST_PRIVATE", "label": "private_key"}]},
        "tools": {"bash": "allow", "process_kill": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path)
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-test", "name": "bash", "arguments": {"command": "cp5_client"}}}
    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)
    async def emit(card):
        raise AssertionError(f"Unexpected local confirmation: {card}")
    async def http(reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        size = int(next(line.split(b":", 1)[1] for line in headers.split(b"\r\n")
                        if line.lower().startswith(b"content-length:")))
        received.append(await reader.readexactly(size))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        await writer.drain()
        writer.close()
    try:
        async with await asyncio.start_server(http, "127.0.0.1", 0) as server:
            async with WindowsGuardExecution(session_id="s", tool_call_id="call-test", dll=DLL,
                engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
                process = await execution.launch(asyncio.create_subprocess_exec, str(CLIENT), str(source), str(target),
                    str(server.sockets[0].getsockname()[1]), "test", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                output = await asyncio.wait_for(process.communicate(), 20)
                assert process.returncode == returncode, output
            if bridge.tasks:
                await asyncio.gather(*list(bridge.tasks))
        events = [request["body"]["events"][0] for request in requests]
        assert {event["name"] for event in events} == {"file_read", "file_write", "file_delete", "network_send",
                                                        "network_fetch", "process_spawn", "process_kill"}
        assert len({request["eventId"] for request in requests}) == len(requests)
        assert all(event["callerId"] == "call-test" and event["pid"] > 0 for event in events)
        # The native client still performs three ReadFile calls. Only the first
        # unchanged read needs a cloud decision; later reads reuse it locally.
        source_reads = [event for event in events if event["name"] == "file_read"
                        and event["arguments"] == str(source)]
        assert len(source_reads) == 1, [
            (event["name"], Path(event["arguments"]).name, event["localResult"]) for event in events
            if event["name"].startswith("file_")
        ]
        assert received == [b"TEST_PRIVATE"] and not target.exists()
        sent = next(event for event in events if event["name"] == "network_send"
                    and event["arguments"]["data"] == "TEST_PRIVATE")
        assert sent["localMatch"]["content"] == ["private_key"]
        kills = [event for event in events if event["name"] == "process_kill"]
        assert len(kills) == 1  # Normal process exit must not become a second authorization.
        kill = kills[0]
        assert kill["pid"] == process.pid and int(kill["arguments"]) != process.pid
        assert kill["localResult"] == "accept" and kill["scopeMatch"] == 0
    finally:
        await bridge.close()


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell is required")
@pytest.mark.asyncio
async def test_powershell_repeated_reads_share_one_cloud_decision(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("CONTENT")
    requests = []

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "tools": {"powershell": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path)
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-powershell", "name": "powershell", "arguments": {"command": "repeat-read"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        # DLL execution prompts are a separate policy concern. Approve them here
        # so this case only measures repeated file_read decisions.
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    command = f"$p='{source}'; 1..3 | ForEach-Object {{ [IO.File]::ReadAllText($p) | Out-Null }}"
    try:
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-powershell", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, shutil.which("powershell.exe"),
                "-NoProfile", "-NonInteractive", "-Command", command,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        reads = [request for request in requests if request["body"]["events"][0]["name"] == "file_read"
                 and request["body"]["events"][0]["arguments"] == str(source)]
        assert len(reads) == 1
    finally:
        await bridge.close()


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell is required")
@pytest.mark.asyncio
async def test_powershell_trusted_system_images_skip_execution_prompts(tmp_path):
    requests, cards = [], []
    trusted_names = {"clr.dll", "kernel.appcore.dll", "version.dll", "rpcss.dll", "mscoreei.dll", "cryptsp.dll",
                     "tzres.dll"}

    async def desktop(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "tools": {"powershell": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path)
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-images", "name": "powershell", "arguments": {"command": "Get-Date"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        accesses = card.get("resource", {}).get("accesses", [])
        cards.extend(path for path, _action in accesses)
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    try:
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-images", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, shutil.which("powershell.exe"),
                "-NoProfile", "-NonInteractive", "-Command", "Get-Date",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        events = [request["body"]["events"][0] for request in requests]
        assert not [event for event in events if event["name"] == "file_read"
                    and event["arguments"].rsplit("\\", 1)[-1] in trusted_names]
        assert not [event for event in events if "__PSScriptPolicyTest_" in event["arguments"]]
        assert not [path for path in cards if Path(path).name in trusted_names]
        assert not [path for path in cards if "__PSScriptPolicyTest_" in path]
    finally:
        await bridge.close()


@pytest.mark.skipif(shutil.which("powershell.exe") is None or not Path(
    r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.26110.10-0\MsMpLics.dll",
).is_file(), reason="Windows PowerShell and the verified Defender image are required")
@pytest.mark.asyncio
async def test_powershell_defender_image_load_skips_execution_prompt(tmp_path):
    source = Path(r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.26110.10-0\MsMpLics.dll")
    cards = []

    async def desktop(request):
        return httpx.Response(200, json={"decision": "allow"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "tools": {"powershell": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path)
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-defender-image", "name": "powershell", "arguments": {"command": "Get-Date"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        cards.extend(card.get("resource", {}).get("accesses", []))
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    definition = (
        '[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] '
        'public static extern IntPtr LoadLibrary(string fileName); '
        '[DllImport("kernel32.dll")] public static extern bool FreeLibrary(IntPtr module);'
    )
    helper = tmp_path / "guard_native_loader.dll"
    compile_command = (
        f"Add-Type -Namespace GuardTest -Name NativeLoader -MemberDefinition '{definition}' "
        f"-OutputAssembly '{helper}'"
    )
    compiler = await asyncio.create_subprocess_exec(shutil.which("powershell.exe"),
        "-NoProfile", "-NonInteractive", "-Command", compile_command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    compiler_output = await asyncio.wait_for(compiler.communicate(), 30)
    assert compiler.returncode == 0, compiler_output
    command = (
        f"Add-Type -Path '{helper}'; "
        f"$module = [GuardTest.NativeLoader]::LoadLibrary('{source}'); "
        "if ($module -eq [IntPtr]::Zero) { exit 50 }; "
        "[GuardTest.NativeLoader]::FreeLibrary($module)"
    )
    try:
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-defender-image", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, shutil.which("powershell.exe"),
                "-NoProfile", "-NonInteractive", "-Command", command,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        assert not [path for path, action in cards if Path(path) == source and action == "exec"]
    finally:
        await bridge.close()


@pytest.mark.skipif(not (Path(os.environ.get("SystemRoot", r"C:\Windows")) /
                        "System32/tzres.dll").is_file(), reason="Windows timezone resource image is required")
@pytest.mark.asyncio
async def test_native_immutable_image_load_permanent_grant_skips_repeat_prompt(tmp_path):
    source = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/tzres.dll"
    target = tmp_path / ".git" / "hooks" / "MsMpLics.dll"
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "tools": {"bash": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}}, workspace_root=tmp_path)
    cards, permanent_grants = [], []
    execution = None

    async def emit(card):
        accesses = card.get("resource", {}).get("accesses", [])
        target_approval = any(path == str(target) and action == "exec" for path, action in accesses)
        if target_approval:
            cards.append(card)
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=target_approval, persist_allow=target_approval,
            authorization_scope="exact",
        ))

    def persist(_session_id, config, grant, *, permanent):
        if permanent:
            permanent_grants.append(grant)
            config["approval_overrides"] = [*config.get("approval_overrides", []), grant]
        return True

    async def run_load():
        nonlocal execution
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-image-load", dll=DLL,
            engine=lambda: engine, emit=emit, root_command_approved=True, persist=persist) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, str(CLIENT), "--load", str(target),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output

    await run_load()
    assert len(cards) == 1 and cards[0]["resource"]["can_remember"] is True
    assert len(permanent_grants) == 1
    approved = json.loads(permanent_grants[0]["pattern"])["subject"]
    assert set(map(tuple, approved["accesses"])) == {(str(target), "read"), (str(target), "exec")}

    await run_load()
    assert len(cards) == 1
    assert len(permanent_grants) == 1


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="Windows PowerShell is required")
@pytest.mark.asyncio
async def test_powershell_policy_probe_does_not_exempt_regular_file_writes_or_deletes(tmp_path):
    target = tmp_path / "ordinary.txt"
    requests, cards = [], []

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        item = event["body"]["events"][0]
        decision = "clarify" if item["arguments"] == str(target) and item["name"] in {
            "file_write", "file_delete",
        } else "allow"
        return httpx.Response(200, json={"decision": decision})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True}}}, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "defer_unmatched": True,
        "tools": {"powershell": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "ask", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path)
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-probe-boundary", "name": "powershell", "arguments": {"command": "ordinary-file"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        cards.extend(card.get("resource", {}).get("accesses", []))
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    command = (f"$p='{target}'; [IO.File]::WriteAllText($p,'ordinary'); "
               "[IO.File]::ReadAllText($p) | Out-Null; [IO.File]::Delete($p)")
    try:
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-probe-boundary", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, shutil.which("powershell.exe"),
                "-NoProfile", "-NonInteractive", "-Command", command,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output
        if bridge.tasks:
            await asyncio.gather(*list(bridge.tasks))
        events = [request["body"]["events"][0] for request in requests]
        assert not [event for event in events if "__PSScriptPolicyTest_" in event["arguments"]]
        assert not [path for path, _action in cards if "__PSScriptPolicyTest_" in path]
        target_events = {event["name"] for event in events if event["arguments"] == str(target)}
        assert {"file_write", "file_read", "file_delete"} <= target_events
        assert any(path == str(target) and action == "write" for path, action in cards)
        assert any(path == str(target) and action == "delete" for path, action in cards)
        assert not target.exists()
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,approved,returncode,target_exists", [
    ("allow", True, 0, False),
    ("allow", False, 0, False),
    ("deny", None, 7, True),
    ("clarify", True, 0, False),
    ("clarify", False, 7, True),
    ("unavailable", None, 0, False),
])
async def test_file_delete_cloud_decision_controls_native_side_effect(tmp_path, reply, approved, returncode, target_exists):
    source, target = tmp_path / "source.txt", tmp_path / "target.txt"
    source.write_text("CONTENT")
    requests, cards, received = [], [], []

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        name = event["body"]["events"][0]["name"]
        decision = reply if event["mode"] == "authorize" and name == "file_delete" else "allow"
        return httpx.Response(200, json={"decision": decision if event["mode"] == "authorize" else "accepted"})

    cfg = {"permissions": {"enabled": False},
           "xiaoyi_work_security": {"cloud_authorization": {"enabled": False, "tool_exec_wait_enabled": False}}}
    bridge = BehaviorSecurityBridge(cfg, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": False, "package_builtin_rules": False, "defer_unmatched": True,
        "behavior_rules": {"schema_version": 1, "content": []},
        "tools": {"bash": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path / "workspace")
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-delete", "name": "bash", "arguments": {"command": "cp5_client"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        cards.append(card)
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=bool(approved)))

    async def http(reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        size = int(next(line.split(b":", 1)[1] for line in headers.split(b"\r\n")
                        if line.lower().startswith(b"content-length")))
        received.append(await reader.readexactly(size))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
        await writer.drain()
        writer.close()

    try:
        async with await asyncio.start_server(http, "127.0.0.1", 0) as server:
            async with WindowsGuardExecution(session_id="s", tool_call_id="call-delete", dll=DLL,
                engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
                process = await execution.launch(asyncio.create_subprocess_exec, str(CLIENT), str(source), str(target),
                    str(server.sockets[0].getsockname()[1]), "test", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                output = await asyncio.wait_for(process.communicate(), 30)
                assert process.returncode == returncode, output
            if bridge.tasks:
                await asyncio.gather(*list(bridge.tasks))
        deletes = [request for request in requests
                   if request["body"]["events"][0]["name"] == "file_delete"]
        assert len(deletes) == 1 and deletes[0]["mode"] == "authorize"
        assert deletes[0]["body"]["events"][0]["localResult"] == "clarify"
        assert target.exists() is target_exists
        # This case owns the target deletion decision. Other system DLL prompts
        # are independent policy scenarios and must not obscure its outcome.
        target_cards = [card for card in cards if any(
            path == str(target) for path, _action in card.get("resource", {}).get("accesses", [])
        )]
        assert len(target_cards) == int(reply == "clarify")
        if returncode == 7:
            assert received == []
    finally:
        await bridge.close()


@pytest.mark.asyncio
async def test_full_access_delete_requires_cloud_allow_even_with_permanent_grant(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    source, target = tmp_path / "source.txt", tmp_path / "target.txt"
    source.write_text("CONTENT")
    grant = resource_grant({"kind": "file", "accesses": [(str(target), "write")]}, PermissionConfirmResponse(approved=True))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist._disk_permissions",
        lambda: {"approval_overrides": [grant]},
    )
    requests = []

    async def desktop(request):
        event = json.loads(request.content)
        requests.append(event)
        name = event["body"]["events"][0]["name"]
        decision = "allow" if name in {"process_spawn", "file_read", "file_write"} else "deny"
        return httpx.Response(200, json={"decision": decision if event["mode"] == "authorize" else "accepted"})

    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=httpx.MockTransport(desktop))
    engine = PermissionEngine({"enabled": False, "package_builtin_rules": False, "defer_unmatched": True,
        "approval_overrides": [grant],
        "behavior_rules": {"schema_version": 1, "content": []},
        "tools": {"bash": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "allow"}}, workspace_root=tmp_path / "workspace")
    parent = {"version": 1, "stage": "tool.exec", "sessionId": "s",
              "tool": {"id": "call-delete-permanent", "name": "bash", "arguments": {"command": "cp5_client"}}}

    async def operation(name, arguments, pid, local, permissions):
        return await bridge.on_execution(parent, name, arguments, pid, local, permissions)

    async def emit(card):
        accesses = card.get("resource", {}).get("accesses", [])
        if any(path == str(target) for path, _action in accesses):
            raise AssertionError(f"Full-access delete must not use a remembered grant instead of cloud authorization: {card}")
        execution.approvals.resolve("s", card["request_id"], PermissionConfirmResponse(approved=True))

    try:
        async with WindowsGuardExecution(session_id="s", tool_call_id="call-delete-permanent", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation, root_command_approved=True) as execution:
            process = await execution.launch(asyncio.create_subprocess_exec, str(CLIENT), str(source), str(target),
                "127.0.0.1", "test", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 7, output
        deletes = [request for request in requests if request["body"]["events"][0]["name"] == "file_delete"]
        assert len(deletes) == 1 and deletes[0]["mode"] == "authorize"
        assert target.exists()
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("collection_only", [False, True])
async def test_internal_wakeup_is_not_reported_or_blocked_as_network_traffic(tmp_path, collection_only):
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "tools": {"bash": "allow"}, "file_guard": {"enabled": True,
            "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
        "net_guard": {"enabled": True, "defaults": "deny"}})
    observed = []

    async def observe(name, arguments, pid, local, permissions):
        observed.append(name)
        return local

    async def emit(card):
        pytest.fail(f"Unexpected prompt: {card}")

    async with WindowsGuardExecution(session_id="s", tool_call_id="wakeup", dll=DLL, engine=lambda: engine,
        emit=emit, root_command_approved=True, operation_decision=observe, collection_only=collection_only) as execution:
        process = await execution.launch(asyncio.create_subprocess_exec, str(CLIENT), "--wakeup",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        output = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, output
    assert "process_spawn" in observed
    assert not any(name.startswith("network_") for name in observed)


@pytest.mark.asyncio
@pytest.mark.parametrize("collection_only,excluded,expected", [
    (True, True, "resume"),
    (True, False, "error"),
    (False, True, "error"),
])
async def test_collection_exclusion_resume_only_in_collect_mode(tmp_path, monkeypatch, collection_only, excluded, expected):
    from jiuwenswarm.server.runtime.win_guard import WindowsJob

    image = tmp_path / "probe.exe"
    shutil.copyfile(CLIENT, image)
    if excluded:
        (tmp_path / "libwinpthread-1.dll").touch()
    calls = []
    def failed_inject(*_args):
        calls.append("attempt")
        raise OSError("test injection failure before any image modification")
    monkeypatch.setattr(WindowsJob, "_inject_import", failed_inject)
    engine = PermissionEngine({"enabled": False})
    async def emit(_):
        pytest.fail("Unexpected prompt")
    async with WindowsGuardExecution(session_id="s", tool_call_id="c", dll=DLL, engine=lambda: engine,
        emit=emit, root_command_approved=True, collection_only=collection_only) as execution:
        if expected == "resume":
            process = await execution.launch(asyncio.create_subprocess_exec, str(image), "--exit",
                                              stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 0, output
        else:
            with pytest.raises((RuntimeError, OSError)):
                await execution.launch(asyncio.create_subprocess_exec, str(image), "--exit",
                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            assert execution.closed
    assert calls == ([] if excluded and expected == "resume" else ["attempt"])


@pytest.mark.asyncio
async def test_git_bash_bat_runs_without_native_injection_in_collect_mode(tmp_path):
    from jiuwenswarm.server.runtime.win_guard import skip_behavior_injection

    supplied = os.environ.get("CP5_TEST_BASH")
    bash = Path(supplied) if supplied else Path(shutil.which("bash") or "")
    if not bash.is_file() or not skip_behavior_injection(bash):
        pytest.skip("requires a Git Bash image covered by the CP5 exclusion")
    root = tmp_path / "git-bash-root"
    target = root / "target"
    target.mkdir(parents=True)
    (target / "nested.txt").write_text("temporary test file", encoding="utf-8")
    forbidden = root / "forbidden.txt"
    forbidden.write_text("temporary test file", encoding="utf-8")
    bat = root / "delete-isolated.bat"
    bat.write_text(f'@echo off\r\ncmd /c "rmdir /s /q ""{target}"""\r\ncmd /c "del /q ""{forbidden}"""\r\nexit /b 0\r\n',
                   encoding="utf-8")
    engine = PermissionEngine({"enabled": False})
    async def emit(_):
        pytest.fail("Unexpected prompt")
    async with WindowsGuardExecution(session_id="s", tool_call_id="git-bash", dll=DLL, engine=lambda: engine,
        emit=emit, root_command_approved=True, collection_only=True) as execution:
        process = await execution.launch(
            asyncio.create_subprocess_exec, str(bash), "-lc",
            'MSYS_NO_PATHCONV=1 cmd.exe /d /c "delete-isolated.bat"', cwd=root,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        output = await asyncio.wait_for(process.communicate(), 30)
        assert process.returncode == 0, output
    assert not target.exists()
    assert not forbidden.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["softdelete", "cp5", "manager"])
async def test_cmd_bat_delete_with_softdelete(tmp_path, monkeypatch, mode):
    softdelete = DLL.parent / "jiuwen_softdelete.dll"
    if not softdelete.is_file():
        pytest.skip("Build SoftDelete DLL first")
    root = tmp_path / "cp5-softdelete"
    target = root / "case2"
    target.mkdir(parents=True)
    (target / "nested.txt").write_text("isolated deletion", encoding="utf-8")
    forbidden = root / "forbidden.txt"
    forbidden.write_text("must remain", encoding="utf-8")
    bat = root / "delete_case2.bat"
    bat.write_text(f'@echo off\r\nset JIUWEN_GUARD_PIPE=\r\ncmd /c "rmdir /s /q ""{target}"""\r\ncmd /c "del /q ""{forbidden}"""\r\nexit /b 0\r\n', encoding="utf-8")
    helper = root / "repro.py"
    helper.write_text('''\
import asyncio
import os
from pathlib import Path
import sys

PROJECT = Path(os.environ["CP5_REPRO_PROJECT"])
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "jiuwenbox" / "src"))

from openjiuwen.core.sys_operation.local.process_launcher import create_process
from openjiuwen.core.sys_operation.local.win_softdelete import install_win_soft_delete
from openjiuwen.harness.security.permission_engine import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult
from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution
from jiuwenswarm.server.runtime.runtime_guard_manager import RuntimeGuardManager

ROOT = Path(os.environ["CP5_REPRO_ROOT"])
DLL = Path(os.environ["CP5_REPRO_DLL"])
BAT = ROOT / "delete_case2.bat"
MODE = os.environ["CP5_REPRO_MODE"]
TARGET = ROOT / "case2"
FORBIDDEN = ROOT / "forbidden.txt"


async def main():
    archive = ROOT / "archive"
    archive.mkdir()
    install_win_soft_delete(str(archive))
    engine = PermissionEngine({
        "enabled": True,
        "package_builtin_rules": False,
        "defer_unmatched": True,
        "tools": {"bash": "allow"},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
                       "paths": [{"path": str(ROOT / "forbidden.txt"), "write": "deny"}] if MODE == "manager" else []},
        "net_guard": {"enabled": True, "defaults": "allow"},
    }, workspace_root=ROOT if MODE == "manager" else ROOT / "workspace")
    observed = []

    async def operation(name, arguments, pid, local, permissions):
        print(f"EVENT {name}: {arguments}", flush=True)
        observed.append((name, arguments, pid))
        return PermissionResult(PermissionLevel.ALLOW)

    async def emit(card):
        raise AssertionError(f"Unexpected approval: {card}")

    if MODE == "manager":
        owner = RuntimeGuardManager(
            session_id="s", engine=lambda: engine, dll=DLL, directory=ROOT,
            enabled=lambda: True, soft_delete_archive=lambda _config: str(archive),
        )
        try:
            async with owner.tool_execution(
                tool_name="bash", inputs={"command": str(BAT)}, session=None, tool_call_id="bat-manager",
            ):
                process = await create_process(
                    asyncio.create_subprocess_shell, f'"{BAT}" < nul', env={"FOO": "bar"},
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                if os.environ.get("JIUWEN_GUARD_PIPE"):
                    raise RuntimeError("CP5 marker leaked into the host environment")
                stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
        finally:
            await owner.close(permanent=True)
    elif MODE == "cp5":
        async with WindowsGuardExecution(
            session_id="s", tool_call_id="bat-softdelete", dll=DLL,
            engine=lambda: engine, emit=emit, operation_decision=operation,
            root_command_approved=True, collection_only=True,
        ) as execution:
            process = await execution.launch(
                asyncio.create_subprocess_shell, f'"{BAT}" < nul', env={"FOO": "bar"},
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            if os.environ.get("JIUWEN_GUARD_PIPE"):
                raise RuntimeError("CP5 marker leaked into the host environment")
            stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
    else:
        process = await asyncio.create_subprocess_shell(
            f'"{BAT}" < nul', stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=0x08000000,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
    print(f"BAT_RETURN={process.returncode}", flush=True)
    if stdout:
        print(stdout.decode("mbcs", errors="replace"), flush=True)
    if stderr:
        print(stderr.decode("mbcs", errors="replace"), flush=True)
    if process.returncode != 0:
        raise RuntimeError("BAT deletion failed")
    if MODE == "cp5":
        deletes = [(args, event_pid) for name, args, event_pid in observed if name == "file_delete"]
        if not any(args == str(TARGET) for args, _ in deletes):
            raise RuntimeError("CP5 did not collect the BAT directory deletion")
        if not any(args == str(FORBIDDEN) for args, _ in deletes):
            raise RuntimeError("CP5 did not collect the nested file deletion")
        for deleted_path in (TARGET, FORBIDDEN):
            matches = [args for args, _ in deletes if args == str(deleted_path)]
            if len(matches) != 1:
                raise RuntimeError(f"Expected exactly one file_delete decision for {deleted_path}, got {len(matches)}: {deletes}")
        if any(event_pid == process.pid for _, event_pid in deletes):
            raise RuntimeError("Nested BAT deletions must be reported by the injected descendant, not the host root")


asyncio.run(main())
''', encoding="utf-8")
    archive = root / "archive"
    requests = []

    def archive_request(path):
        requests.append(path)
        return recycle._move_to_archive(path)

    monkeypatch.setenv(recycle.ENV_ARCHIVE, str(archive))
    server = recycle.RecycleBroker(archive_request)
    server.start()
    token = server.register([str(root)])
    env = os.environ.copy()
    env.pop("JIUWEN_GUARD_PIPE", None)
    env.update({"JIUWENBOX_SOFT_DELETE_DLL": str(softdelete), "CP5_REPRO_PROJECT": str(ROOT),
                "CP5_REPRO_DLL": str(DLL), "CP5_REPRO_ROOT": str(root), "CP5_REPRO_MODE": mode,
                recycle.ENV_RECYCLE_PORT: str(server.port), recycle.ENV_RECYCLE_TOKEN: token})
    try:
        process = await asyncio.create_subprocess_exec(sys.executable, str(helper), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(process.communicate(), 40)
    finally:
        server.stop()
    output = (stdout + stderr).decode("utf-8", errors="replace")
    for failure in ("CP5 process runs without injection", "CP5 hook initialization failed", "_BoundCommandTool"):
        assert failure not in output, output
    assert process.returncode == 0, output
    assert "BAT_RETURN=0" in output, output
    assert ("EVENT file_delete:" in output) is (mode == "cp5"), output
    assert not target.exists()
    if mode == "manager":
        assert forbidden.read_text() == "must remain"
    else:
        assert not forbidden.exists()
    assert str(target) in requests
    archived_directories = list(archive.glob("case2_*"))
    assert len(archived_directories) == 1
    preserved = list(archive.glob("nested.txt_*"))
    preserved += [path / "nested.txt" for path in archived_directories if (path / "nested.txt").is_file()]
    assert any(path.read_text() == "isolated deletion" for path in preserved)
