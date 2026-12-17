# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosedError

from jiuwenswarm.common.e2a.wire_codec import parse_agent_server_wire_unary
from jiuwenswarm.common.schema.agent import AgentResponse, AgentResponseChunk
from jiuwenswarm.server import agent_ws_server, pipeline, resumable_tasks
from jiuwenswarm.server.handlers import _default


def message(method="chat.send", *, cursor=0, **overrides):
    start = method == "chat.send"
    raw = dict(request_id="run" if start else "control", req_method=method,
               session_id="session", channel_id="officeclaw", agent_id="office",
               is_stream=start, stream_recovery_token="a" * 64,
               params={"query": "draw"} if start else {"original_request_id": "run", "last_sequence": cursor})
    raw.update(overrides)
    if raw["stream_recovery_token"] is None:
        del raw["stream_recovery_token"]
    return json.dumps(raw)


class Socket:
    def __init__(self):
        self.frames = []

    async def send(self, payload):
        self.frames.append(json.loads(payload))

    async def request(self, server, *args, **kwargs):
        await server._handle_message(self, message(*args, **kwargs), asyncio.Lock())
        return parse_agent_server_wire_unary(self.frames[0])


@pytest_asyncio.fixture
async def scenario(monkeypatch, tmp_path):
    server = agent_ws_server.AgentWebSocketServer.__new__(agent_ws_server.AgentWebSocketServer)
    server._trigger_agent_server_started_hook = AsyncMock()
    server._agent_manager = SimpleNamespace()
    server._acp_client_capabilities_by_ws = {}
    server._session_stream_tasks = {}
    server._server = None
    server._ping_interval, server._ping_timeout = 30, 300
    progress = SimpleNamespace(calls=0, artifact=tmp_path / "architecture.md",
                               proceed=asyncio.Event(), waiting=asyncio.Event(),
                               finish=asyncio.Event(), started=asyncio.Event())

    async def produce(request):
        progress.calls += 1
        yield AgentResponseChunk("run", "officeclaw", {"event_type": "chat.delta", "content": "first"})
        progress.started.set()
        await progress.proceed.wait()
        if request.params.get("fail"):
            raise RuntimeError("agent error")
        yield AgentResponseChunk("run", "officeclaw", {"event_type": "chat.delta", "content": "second"})
        progress.waiting.set()
        await progress.finish.wait()
        progress.artifact.write_text("done", encoding="utf-8")
        yield AgentResponseChunk("run", "officeclaw", {"event_type": "chat.final", "content": "done"}, True)

    agent = SimpleNamespace(process_message_stream=produce, process_message=AsyncMock(
        return_value=AgentResponse("control", "officeclaw", payload={"success": True})))
    server._agent_manager.get_agent_nowait = lambda *a, **kw: agent
    monkeypatch.setattr(agent_ws_server, "ensure_interface_deep_and_checkpointer", AsyncMock())
    monkeypatch.setattr(pipeline, "_ensure_auto_team_binding_for_chat", AsyncMock())
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    monkeypatch.setattr(_default, "_prepare_code_mode_chat_turn", AsyncMock(return_value=("agent", None, agent)))
    monkeypatch.setattr(_default, "_ensure_code_mode_state", AsyncMock(return_value=False))
    monkeypatch.setattr(_default, "_check_post_process_plan_exit", AsyncMock())
    monkeypatch.setattr(_default, "_deep_stream_should_coalesce", lambda req: False)
    monkeypatch.setattr(_default, "_uses_tenant_pool", lambda req: False)
    try:
        yield server, server._recoverable_streams, progress
    finally:
        await server._recoverable_streams.shutdown()


@pytest.mark.asyncio
async def test_heartbeat_stops_when_final_send_yields(scenario, monkeypatch):
    server, registry, progress = scenario
    monkeypatch.setattr(_default, "_STREAM_HEARTBEAT_INTERVAL_SECONDS", 0.05)
    keepalive = asyncio.Event()

    class YieldingSocket(Socket):
        async def send(self, payload):
            await super().send(payload)
            frame = self.frames[-1]
            if frame["body"].get("event_type") == "keepalive":
                keepalive.set()
            if frame["is_final"]:
                # 让心跳等待者收到终帧通知，紧接着由流收尾取消心跳。
                await asyncio.sleep(0)

    socket = YieldingSocket()
    progress.proceed.set()
    await server._handle_message(socket, message(), asyncio.Lock())
    task = registry.streams["run"].task
    await asyncio.wait_for(keepalive.wait(), 2)
    progress.finish.set()
    done, _ = await asyncio.wait([task], timeout=2)
    assert task in done
    task.result()
    assert socket.frames[-1]["is_final"]
    assert not server._session_stream_tasks


@pytest.mark.asyncio
async def test_real_ws_disconnect_replay_then_live(scenario):
    server, registry, progress = scenario
    async with asyncio.timeout(12), serve(server._connection_handler, "127.0.0.1", 0) as listener:
        url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
        async with connect(url) as first:
            assert json.loads(await first.recv())["payload"]["stream_recovery"] == 1
            await first.send(message())
            assert json.loads(await asyncio.wait_for(first.recv(), 4))["recovery_seq"] == 1
            first.transport.abort()
        stream = registry.streams["run"]
        async with asyncio.timeout(3):
            while stream.subscriber:
                await asyncio.sleep(0.01)
        progress.proceed.set()
        await asyncio.wait_for(progress.waiting.wait(), 2)
        async with connect(url) as second:
            await second.recv()
            await second.send(message("chat.status", params={"original_request_id": "run"}))
            state = parse_agent_server_wire_unary(json.loads(await second.recv())).payload
            assert state["status"] == "running" and not state["attached"]
            await second.send(message("chat.reattach", cursor=1))
            ack = parse_agent_server_wire_unary(json.loads(await second.recv()))
            assert ack.payload["attached"]
            task = stream.task
            assert task is not None
            finished = asyncio.Event()
            task.add_done_callback(lambda _: finished.set())
            progress.finish.set()
            frames = [json.loads(await asyncio.wait_for(second.recv(), 2)) for _ in range(2)]
            assert [f["recovery_seq"] for f in frames] == [2, 3]
            assert frames[0]["body"]["delta"] == "second"
            assert all(f["request_id"] == "run" for f in frames)
            assert frames[-1]["is_final"]
            await asyncio.wait_for(finished.wait(), timeout=5)
    assert progress.calls == 1
    assert stream.status == "completed"


@pytest.mark.asyncio
async def test_finished_replay_and_authorization(scenario, caplog):
    server, registry, progress = scenario
    progress.proceed.set()
    progress.finish.set()
    await server._handle_message(Socket(), message(), asyncio.Lock())
    stream = registry.streams["run"]
    await stream.task
    await asyncio.sleep(0)
    for override in ({"session_id": "other"}, {"stream_recovery_token": "b"*64},
                     {"channel_id": "other"}, {"agent_id": "other"}, {"metadata": {"user_id": "other"}}):
        out = Socket()
        denied = await out.request(server, "chat.reattach", **override)
        assert not denied.ok and len(out.frames) == 1
    out = Socket()
    result = await out.request(server, "chat.reattach", cursor=1)
    assert result.payload["status"] == "completed"
    assert [frame["recovery_seq"] for frame in out.frames[1:]] == [2, 3]
    assert not (await Socket().request(server, "chat.reattach", cursor=4)).ok
    assert not (await Socket().request(server, "chat.reattach", params={"original_request_id": "run"})).ok
    assert not (await Socket().request(server)).ok
    assert "a"*64 not in caplog.text
    assert progress.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "a" * 64])
async def test_cancel_detached_via_existing_interrupt(scenario, token):
    server, registry, progress = scenario
    first = Socket()
    await server._handle_message(first, message(stream_recovery_token=token), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    stream = registry.streams["run"]
    registry.disconnect(str(id(first)))
    await Socket().request(server, "chat.interrupt", params={"intent": "cancel", "request_id": "run"})
    await asyncio.sleep(0)
    assert stream.status == "cancelled"
    assert not server._session_stream_tasks


@pytest.mark.asyncio
async def test_retention_and_gap(scenario, monkeypatch):
    server, registry, progress = scenario
    monkeypatch.setattr(resumable_tasks, "TOTAL_BYTES", 1)
    monkeypatch.setattr(resumable_tasks, "RETENTION_SECONDS", 0.02)
    first = Socket()
    await server._handle_message(first, message(), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    assert registry.total == 0
    gap = await Socket().request(server, "chat.reattach")
    assert not gap.ok and gap.payload["code"] == "REPLAY_GAP"
    stream = registry.streams["run"]
    registry.disconnect(str(id(first)))
    await asyncio.sleep(0.12)
    assert stream.status == "cancelled"
    assert not registry.streams and not registry.order


@pytest.mark.asyncio
async def test_repeated_takeover_and_late_disconnect(scenario):
    server, registry, progress = scenario
    first, second, third = Socket(), Socket(), Socket()
    await server._handle_message(first, message(), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    assert (await second.request(server, "chat.reattach", cursor=1)).ok
    registry.disconnect(str(id(first)))
    progress.proceed.set()
    await asyncio.wait_for(progress.waiting.wait(), 2)
    assert second.frames[-1]["recovery_seq"] == 2
    registry.disconnect(str(id(second)))
    assert (await third.request(server, "chat.reattach", cursor=1)).ok
    progress.finish.set()
    await registry.streams["run"].task
    assert [f["recovery_seq"] for f in third.frames[1:]] == [2, 3]
    assert progress.calls == 1 and len(first.frames) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionClosedError(None, None), ConnectionResetError()])
async def test_raw_extension_disconnect_keeps_agent_running(scenario, monkeypatch, error):
    server, registry, progress = scenario

    def map_frame(wire, ctx):
        if wire["body"].get("delta") == "second":
            return [{"type": "raw", "data": {"text": "second"}}]
        return [wire]

    extension = SimpleNamespace(map_frame=map_frame, on_open=lambda ctx: None, on_close=lambda ctx: None)
    monkeypatch.setattr(pipeline, "resolve_outbound_stream", lambda req: extension if req.is_stream else None)
    socket = Socket()
    await server._handle_message(socket, message(), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    stream = registry.streams["run"]
    task = stream.task
    socket.send = AsyncMock(side_effect=error)
    progress.proceed.set()
    await asyncio.wait_for(progress.waiting.wait(), 2)
    assert stream.subscriber is None and not task.done()
    progress.finish.set()
    await asyncio.wait_for(task, 5)
    socket.send.assert_awaited_once()
    assert json.loads(socket.send.await_args.args[0]) == {"text": "second"}
    assert progress.artifact.read_text(encoding="utf-8") == "done"
    assert progress.calls == 1 and stream.status == "completed"
    gap = await Socket().request(server, "chat.reattach", cursor=1)
    assert not gap.ok and gap.payload["code"] == "REPLAY_GAP"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.status", "chat.reattach"])
async def test_control_requires_original_workspace_and_user(scenario, method):
    server, _, progress = scenario
    identity = {"workspace_key": "workspace", "metadata": {"user_id": "user"}}
    await server._handle_message(Socket(), message(**identity), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    for missing in identity:
        partial = identity.copy()
        del partial[missing]
        denied = await Socket().request(server, method, **partial)
        assert not denied.ok and denied.payload["code"] == "NOT_FOUND"
    result = await Socket().request(server, method, workspace_key="workspace", user_id="user")
    assert result.ok and result.payload["status"] == "running"


@pytest.mark.asyncio
async def test_send_failure_and_detached_agent_error(scenario):
    server, registry, progress = scenario
    broken = Socket()
    broken.send = AsyncMock(side_effect=ConnectionResetError())
    await server._handle_message(broken, message(params={"fail": True}), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    stream = registry.streams["run"]
    assert stream.subscriber is None
    progress.proceed.set()
    await stream.task
    await asyncio.sleep(0)
    out = Socket()
    result = await out.request(server, "chat.reattach")
    assert result.payload["status"] == "failed"
    assert out.frames[-1]["status"] == "failed"
    assert [f["recovery_seq"] for f in out.frames[1:]] == [1, 2]


@pytest.mark.asyncio
async def test_uncredentialed_wire_unchanged_and_invalid_token_rejected(scenario):
    server, registry, progress = scenario
    assert not (await Socket().request(server, stream_recovery_token="invalid")).ok
    progress.proceed.set()
    progress.finish.set()
    out = Socket()
    await server._handle_message(out, message(stream_recovery_token=None), asyncio.Lock())
    await registry.streams["run"].task
    assert progress.calls == 1 and not registry.streams
    assert len(out.frames) == 3 and all("recovery_seq" not in f for f in out.frames)


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "a" * 64])
async def test_shutdown_cancels_and_evicts(scenario, token):
    server, registry, progress = scenario
    await server._handle_message(Socket(), message(stream_recovery_token=token), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    task = registry.streams["run"].task
    await registry.shutdown()
    assert task.cancelled() and not server._session_stream_tasks
    assert not registry.streams and not registry.order and registry.total == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [None, 1011, 1000, 1001])
async def test_uncredentialed_ws_lifetime(scenario, code):
    server, registry, progress = scenario
    async with asyncio.timeout(8), serve(server._connection_handler, "127.0.0.1", 0) as listener:
        url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
        async with connect(url) as ws:
            await ws.recv()
            await ws.send(message(stream_recovery_token=None))
            assert "recovery_seq" not in json.loads(await ws.recv())
            stream = registry.streams["run"]
            task = stream.task
            if code is None:
                ws.transport.abort()
            else:
                await ws.close(code, "keepalive ping timeout" if code == 1011 else "")
        while stream.subscriber:
            await asyncio.sleep(0.01)
        if code in (None, 1011):
            for method in ("chat.status", "chat.reattach"):
                assert (await Socket().request(server, method)).payload["code"] == "NOT_FOUND"
            progress.proceed.set()
            await progress.waiting.wait()
            assert not stream.frames and not registry.order and registry.total == 0
            progress.finish.set()
            await task
            assert stream.status == "completed"
            assert progress.artifact.read_text(encoding="utf-8") == "done"
        else:
            assert task.cancelled()
            assert not progress.artifact.exists()
        assert progress.calls == 1 and not registry.streams and not server._session_stream_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [False, True])
async def test_uncredentialed_write_failure(scenario, monkeypatch, expire):
    server, registry, progress = scenario
    if expire:
        monkeypatch.setattr(resumable_tasks, "RETENTION_SECONDS", 0.05)
    out = Socket()
    out.send = AsyncMock(side_effect=ConnectionResetError())
    await server._handle_message(out, message(stream_recovery_token=None), asyncio.Lock())
    stream = registry.streams["run"]
    task = stream.task
    async with asyncio.timeout(3):
        await progress.started.wait()
        assert stream.subscriber is None
        if expire:
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled()
        else:
            progress.proceed.set()
            progress.finish.set()
            await task
            assert stream.status == "completed"
    out.send.assert_awaited_once()
    assert not registry.streams and not stream.frames and not server._session_stream_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [{"channel_id": "web"}, {"is_stream": False}])
async def test_other_requests_stay_connection_scoped(scenario, monkeypatch, override):
    server, registry, _ = scenario
    dispatch = AsyncMock()
    monkeypatch.setattr(agent_ws_server, "dispatch_parsed_request", dispatch)
    await server._handle_message(Socket(), message(stream_recovery_token=None, **override), asyncio.Lock())
    dispatch.assert_awaited_once()
    assert not registry.streams


@pytest.mark.asyncio
async def test_partial_window_and_missing_request(scenario, monkeypatch):
    server, registry, progress = scenario
    missing = await Socket().request(server, "chat.status")
    assert missing.payload["code"] == "NOT_FOUND"
    first = Socket()
    await server._handle_message(first, message(), asyncio.Lock())
    await asyncio.wait_for(progress.started.wait(), 2)
    stream = registry.streams["run"]
    monkeypatch.setattr(resumable_tasks, "STREAM_BYTES", stream.size + 10)
    progress.proceed.set()
    await asyncio.wait_for(progress.waiting.wait(), 2)
    state = await Socket().request(server, "chat.status")
    assert state.payload["earliest_sequence"] == 2
    assert (await Socket().request(server, "chat.reattach")).payload["code"] == "REPLAY_GAP"
    out = Socket()
    assert (await out.request(server, "chat.reattach", cursor=1)).ok
    assert out.frames[1] == first.frames[1]
