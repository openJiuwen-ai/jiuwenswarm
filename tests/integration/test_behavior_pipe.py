"""Exercise the actual Windows HTTP-over-named-pipe transport without Desktop."""

import asyncio
import json
import sys
import uuid

import pytest

from openjiuwen.harness.security.permission_engine import PermissionLevel, PermissionResult
from jiuwenswarm.common.behavior_payload import input_body
from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge
from jiuwenswarm.common.np_transport import NamedPipeTransport

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipe")


@pytest.mark.asyncio
async def test_real_pipe_preserves_large_body_ids_types_and_returns():
    requests = []
    class Desktop(asyncio.Protocol):
        def connection_made(self, transport):
            self.transport, self.data = transport, bytearray()

        def data_received(self, data):
            self.data.extend(data)
            header, separator, body = bytes(self.data).partition(b"\r\n\r\n")
            if not separator:
                return
            length = int(next(line.split(b":", 1)[1] for line in header.split(b"\r\n")
                              if line.lower().startswith(b"content-length:")))
            if len(body) < length:
                return
            event = json.loads(body[:length])
            requests.append(event)
            decision = "deny" if event["mode"] == "authorize" else "accepted"
            reply = json.dumps({"decision": decision, "reason": "mock", "labels": []}).encode()
            self.transport.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                 + str(len(reply)).encode() + b"\r\nConnection: close\r\n\r\n" + reply)
            self.transport.close()
    pipe = "\\\\.\\pipe\\cp5-test-" + uuid.uuid4().hex
    servers = await asyncio.get_running_loop().start_serving_pipe(Desktop, pipe)
    bridge = BehaviorSecurityBridge({"xiaoyi_work_security": {"cloud_authorization": {
        "enabled": True, "tool_exec_wait_enabled": True}}}, transport=NamedPipeTransport(pipe))
    parent = {"version": 1, "eventId": "input", "stage": "tool.before", "sessionId": "session",
              "tool": {"id": "call", "name": "bash", "arguments": {"command": "echo test"}}}
    try:
        local = PermissionResult(PermissionLevel.UNDETERMINED)
        parent["body"] = input_body(parent["tool"], local, {})
        assert (await bridge.decide(parent, local)).is_denied
        assert (await bridge.on_execution(parent, "network_send", {"url": "https://example.com", "data": "中" * 5000},
                                          123, local, {})).is_denied
        assert len(requests) == 2
        first, second = requests
        assert first["body"]["autonomyLevel"] == 3 and first["body"]["scopeMatch"] == 0
        assert second["body"]["autonomyLevel"] == "3" and second["eventId"] != first["eventId"]
        event = second["body"]["events"][0]
        assert event["callerId"] == "call" and event["pid"] == 123
        assert 8189 <= len(event["arguments"]["data"].encode("utf-8")) <= 8192
        assert len(json.dumps(second).encode()) > 8192
    finally:
        await bridge.close()
        for server in servers:
            server.close()
