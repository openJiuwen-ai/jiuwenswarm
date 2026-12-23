# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AgentServer WebSocket 对非对象 JSON 帧的协议边界回归测试。

修复前，数组/标量/null 等非对象帧会落入旧载荷分支 `_payload_to_request`，
抛出未捕获的 AttributeError 且不回发任何错误帧。
"""

import asyncio
import json
import logging

import pytest

from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.front.protocol import parse_raw_message


@pytest.fixture(autouse=True)
def _silence_ws_lifecycle_logs():
    # 仅在本文件的用例期间静音连接生命周期日志；模块级 logging.disable 会
    # 污染进程级日志开关，导致同批运行的其他 caplog 断言用例捕获空记录。
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.root.manager.disable = previous


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)


@pytest.fixture()
def server() -> agent_ws_server.AgentWebSocketServer:
    return agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["[]", "123", '"x"', "null", "true"])
async def test_non_object_frame_replies_parse_error(
    server: agent_ws_server.AgentWebSocketServer, raw: str
) -> None:
    ws = _FakeWebSocket()

    await server._handle_message(ws, raw, asyncio.Lock())

    assert len(ws.sent) == 1
    wire = json.loads(ws.sent[0])
    assert wire["is_final"] is True
    assert wire["response_kind"] == "e2a.error"
    assert wire["body"]["code"] == "E2A.INVALID_JSON"
    assert "not an object" in wire["body"]["message"]


@pytest.mark.asyncio
async def test_non_object_frame_when_socket_closed_does_not_raise(
    server: agent_ws_server.AgentWebSocketServer,
) -> None:
    class _ClosedWebSocket(_FakeWebSocket):
        async def send(self, data: str) -> None:
            raise agent_ws_server.WebSocketConnectionClosed(None, None)

    ws = _ClosedWebSocket()

    await server._handle_message(ws, "[]", asyncio.Lock())

    assert ws.sent == []


@pytest.mark.parametrize("raw", ["[]", "123", '"x"', "null", "true"])
def test_front_parse_raw_message_non_object_frame_replies_parse_error(raw: str) -> None:
    wire = parse_raw_message(raw)

    assert wire["is_final"] is True
    assert wire["response_kind"] == "e2a.error"
    assert wire["body"]["code"] == "E2A.INVALID_JSON"
    assert "not an object" in wire["body"]["message"]
