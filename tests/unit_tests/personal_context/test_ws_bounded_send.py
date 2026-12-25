"""Capacity support must preserve existing PCS delivery and shared chat."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.personal_context import ws_handler as module


def config_request(request_id="pcs-config"):
    return AgentRequest(
        request_id=request_id, channel_id="web",
        req_method=ReqMethod.PERSONAL_CONTEXT_RUNTIME_GET_CONFIG, params={},
    )


def config_host():
    return SimpleNamespace(
        error_language="zh",
        get_runtime_config=AsyncMock(return_value={"configured": True, "max_context_size_mb": 75}),
    )


@pytest.mark.asyncio
async def test_cancelled_lock_waiter_keeps_chat_owner_and_does_not_abort():
    lock = asyncio.Lock()
    await lock.acquire()
    send = AsyncMock()
    abort = AsyncMock()
    ws = SimpleNamespace(send=send, transport=SimpleNamespace(abort=abort))
    task = asyncio.create_task(module._send_result(ws, config_request(), lock, {"configured": True}))
    try:
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert lock.locked()
        send.assert_not_awaited()
        abort.assert_not_called()
    finally:
        lock.release()


@pytest.mark.asyncio
async def test_transport_failure_releases_original_send_lock():
    lock = asyncio.Lock()
    send = AsyncMock(side_effect=OSError("test transport closed"))
    with pytest.raises(OSError):
        await module._send_result(SimpleNamespace(send=send), config_request(), lock, {"configured": True})
    assert not lock.locked()


@pytest.mark.asyncio
async def test_internal_connection_error_still_returns_localized_error():
    send = AsyncMock()
    host = config_host()
    host.get_runtime_config.side_effect = ConnectionError("internal backend unavailable")
    await module.handle_personal_context_request(host, SimpleNamespace(send=send), config_request(), asyncio.Lock())
    send.assert_awaited_once()
    response = parse_agent_server_wire_unary(json.loads(send.call_args.args[0]))
    assert not response.ok and response.payload["code"] == "INTERNAL_ERROR"
    assert "internal backend" not in response.payload["error"]
