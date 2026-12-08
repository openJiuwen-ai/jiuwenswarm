"""Actual injected process + temporary files/loopback HTTP + mock Desktop."""

import asyncio
import json
import os
import shutil
from pathlib import Path
import sys

import httpx
import pytest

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
        assert len([event for event in events if event["name"] == "file_read" and event["arguments"] == str(source)]) == 3
        assert received == [b"TEST_PRIVATE"] and not target.exists()
        sent = next(event for event in events if event["name"] == "network_send"
                    and event["arguments"]["data"] == "TEST_PRIVATE")
        assert sent["localMatch"]["content"] == ["private_key"]
        kills = [event for event in events if event["name"] == "process_kill"]
        assert len(kills) == 1  # Normal process exit must not become a second authorization.
        kill = kills[0]
        assert kill["pid"] == process.pid and int(kill["arguments"]) != process.pid
        assert kill["localResult"] == "accept" and kill["scopeMatch"] == 2
    finally:
        await bridge.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,approved,returncode,target_exists", [
    ("allow", True, 0, False),
    ("allow", False, 7, True),
    ("deny", None, 7, True),
    ("clarify", True, 0, False),
    ("clarify", False, 7, True),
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

    cfg = {"xiaoyi_work_security": {"cloud_authorization": {"enabled": False, "tool_exec_wait_enabled": False}}}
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
        assert len(cards) == int(reply in {"allow", "clarify"})
        if returncode == 7:
            assert received == []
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
@pytest.mark.parametrize("excluded", [True, False])
async def test_collection_exclusion_or_injector_failure_resumes_once(tmp_path, monkeypatch, excluded):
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
        emit=emit, root_command_approved=True, collection_only=True) as execution:
        process = await execution.launch(asyncio.create_subprocess_exec, str(image), "--exit",
                                         stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        await asyncio.wait_for(process.communicate(), 5)
        assert process.returncode == 0
        assert len(execution.processes) == 1
    assert calls == ([] if excluded else ["attempt"])
