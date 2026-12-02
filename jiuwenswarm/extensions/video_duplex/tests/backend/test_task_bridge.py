"""Task ownership across Gateway and AgentServer transport/data boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


from agent_gateway.extensions.video_duplex.backend.tasks.bridge import GatewayTaskEndpoint
from agent_gateway.message_handler.message_handler import MessageHandler

from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.video_duplex.backend import task_adapter
from jiuwenswarm.extensions.video_duplex.backend.tasks import TaskService, TaskStore
from jiuwenswarm.extensions.video_duplex.backend.tasks.checkpoint import TaskCheckpoint
from jiuwenswarm.server.runtime.video_task import bridge
from jiuwenswarm.server.runtime.video_task.execution import bind_task_execution
from jiuwenswarm.server.runtime.video_task.server_adapter import VoiceTaskServerAdapter
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.extensions.video_duplex.tests.backend.task_bridge_support import until


@pytest.mark.parametrize("finished_before_cancel", [False, True])
async def test_list_refresh_and_cancel_use_separate_front_runtime_paths(tmp_path, monkeypatch, finished_before_cancel):
    """Read through the real Front router; cancel through Runtime's exact-request path."""
    from dataclasses import asdict
    from enum import Enum
    from e2a.wire_codec import parse_agent_server_wire_unary
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.runtime.session import RuntimeSessionCoordinator, SessionPersistencePolicy, SessionWorkKind
    from jiuwenswarm.server.control.repositories import session_repository
    from jiuwenswarm.server.front.admission import ExecutionAdmission
    from jiuwenswarm.server.front.protocol import encode_response
    from jiuwenswarm.server.front.router import MethodRouter
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.runtime.session import lifecycle

    store = TaskStore(tmp_path / "readonly.sqlite")
    service = TaskService(store, None)
    service.started = True
    service.kick = Mock()
    task = service.submit("alice", "task-duplex:chat", "create", "Add two jokes")
    task = store.update(task["id"], lambda t: t.update(status="running", execution_bound=True))
    coordinator = RuntimeSessionCoordinator()
    await coordinator.register_session("chat", "web", SessionPersistencePolicy.PERSISTENT)
    release = asyncio.Event()
    target_release = asyncio.Event()
    native = asyncio.create_task(coordinator.run_unary(
        "chat", task["request_id"], SessionWorkKind.GOAL_CONTROL, target_release.wait,
    ))
    sibling = asyncio.create_task(coordinator.run_unary(
        "chat", "unrelated-request", SessionWorkKind.GOAL_CONTROL, release.wait,
    ))
    await until(lambda: len(coordinator.snapshot_session("chat").executions) == 2)
    runtime = AgentRuntime(session_coordinator=coordinator)
    readiness = Readiness()
    admission = ExecutionAdmission(readiness)
    methods = []

    async def snapshot(request):
        return {"executions": json.loads(json.dumps(
            [asdict(e) for e in coordinator.snapshot_session("chat").executions],
            default=lambda value: value.value if isinstance(value, Enum) else list(value),
        ))}

    async def dispatch(ws, request, lock):
        response = await runtime.cancel_request(request)
        await ws.send(json.dumps(encode_response(response, response_id=request.request_id)))

    admission.attach_backend(SimpleNamespace(get_runtime_snapshot=snapshot, dispatch_parsed_request=dispatch))
    router = MethodRouter(readiness, admission)
    monkeypatch.setattr(lifecycle, "guard", Mock())
    metadata = Mock(return_value={"user_id": "alice", "channel_id": "web"})
    monkeypatch.setattr(session_repository, "get_session_metadata", metadata)

    async def send(env):
        request = e2a_to_agent_request(env)
        methods.append(request.req_method)
        ws = SimpleNamespace(send=AsyncMock())
        await router.dispatch(ws, request, asyncio.Lock())
        wire = ws.send.call_args.args[0]
        return parse_agent_server_wire_unary(json.loads(wire) if isinstance(wire, str) else wire)

    executor = task_adapter.AgentTaskExecutor(SimpleNamespace(send_request=send), store, None)
    service.executor = executor
    service.active_scopes.add(("alice", task["session"]))
    service.workers[task["id"]] = native
    try:
        for _ in range(3):
            await service.refresh("alice", task["session"])
            service.list("alice", task["session"])
        assert methods == [ReqMethod.SESSION_GET_METADATA] * 3
        assert not native.done() and not sibling.done()
        assert not store.read(task["id"])["execution_settled"]
        assert metadata.call_args.kwargs["enable_writeback"] is False
        if finished_before_cancel:
            target_release.set()
            await native
            task = store.update(task["id"], lambda t: t.update(
                status="cancelling", observed_result={"answer": "Two jokes"},
            ))
        await executor.cancel(task)
        assert ReqMethod.CHAT_CANCEL in methods
        assert native.cancelled() is not finished_before_cancel
        assert not sibling.done()
        current = store.read(task["id"])
        assert current["execution_cancelled"] is not finished_before_cancel
        if finished_before_cancel:
            assert current["status"] == "completed" and current["result"] == {"answer": "Two jokes"}
    finally:
        release.set()
        target_release.set()
        await asyncio.gather(native, sibling, return_exceptions=True)
        service.workers.clear()
        await service.close()
        await coordinator.close()


@pytest.fixture(name="routed_task")
def routed_task_fixture(tmp_path, monkeypatch):
    store = TaskStore(tmp_path / "gateway" / "tasks.sqlite")
    service = TaskService(store, None)
    service.started = True
    service.kick = Mock()
    task = service.submit("alice", "voice", "create", "Plan a meeting")
    task = store.update(task["id"], lambda t: t.update(status="running", checkpoint_open=True))
    endpoint = GatewayTaskEndpoint(store)
    request = SimpleNamespace(
        channel_id="video_tool", session_id=task["core_session_id"],
        request_id=task["request_id"], user_id="alice",
        params={"managed_task_binding": endpoint.binding(task)},
    )
    frames, acks = [], []

    async def acknowledge(env):
        acks.append(env)
        return await VoiceTaskServerAdapter().handle(e2a_to_agent_request(env))

    handler = SimpleNamespace(
        agent_client=SimpleNamespace(send_request=acknowledge), _stream_sessions={},
        _handle_login_credential_refresh_push=AsyncMock(return_value=False),
        publish_robot_messages=AsyncMock(),
    )
    # The production push boundary now delegates ordering to a separate method.

    async def ordered(wire):
        await MessageHandler._handle_agent_server_push_ordered(handler, wire)  # pylint: disable=protected-access

    handler._handle_agent_server_push_ordered = ordered  # pylint: disable=protected-access

    async def push(message):
        frames.append(message)
        # Exercise the installed Gateway push boundary, including its internal-frame interception.
        await MessageHandler._handle_agent_server_push(  # pylint: disable=protected-access
            handler, build_server_push_wire(message)
        )
        return True

    monkeypatch.setattr(bridge, "send_runtime_push", push)
    server_root = tmp_path / "agent-server"
    server_root.mkdir()
    from jiuwenswarm.common import utils
    monkeypatch.setattr(utils, "get_agent_root_dir", lambda tenant_key=None: server_root)
    yield SimpleNamespace(
        store=store, task=task, endpoint=endpoint, request=request, frames=frames,
        acks=acks, handler=handler, push=push, server_root=server_root,
    )
    endpoint.close()


async def test_checkpoint_changes_and_settlement_roundtrip_without_shared_data(routed_task):
    r = routed_task
    r.store.update(r.task["id"], lambda t: t.update(changes=[{
        "id": "change", "instruction": "Use a budget of 100", "state": "pending",
    }]))
    root = object()
    rail = SimpleNamespace(managed_tasks={})
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True,
        task_execution_binding=(SimpleNamespace(_react_agent=root), rail),
    )
    inputs, messages = {}, []
    async with bind_task_execution(r.request, adapter, inputs):
        checkpoint = rail.managed_tasks[r.request.session_id]
        ctx = SimpleNamespace(
            extra={"run_context": inputs["run"]["context"]},
            context=SimpleNamespace(add_messages=AsyncMock(side_effect=messages.append)),
            inputs=SimpleNamespace(messages=messages),
        )
        await checkpoint.before_model(ctx)
        await checkpoint.before_model(ctx)
        assert len(messages) == 1
        assert r.store.read(r.task["id"])["changes"][0]["state"] == "context_written"
        await checkpoint.after_model(ctx)
    await until(lambda: r.store.read(r.task["id"])["execution_settled"])
    current = r.store.read(r.task["id"])
    assert current["changes"][0]["state"] == "model_input_observed"
    assert current["execution_settled"] and not current["execution_cancelled"]
    assert not current["checkpoint_open"]
    assert not list(r.server_root.rglob("*.sqlite*"))
    assert r.acks and all(e.user_id == "alice" for e in r.acks)
    r.handler.publish_robot_messages.assert_not_called()


async def test_cancel_settlement_closes_and_settles_in_one_checkpoint(routed_task):
    r = routed_task
    remote = bridge.RemoteTaskEndpoint(r.request)
    await remote.call("bind")
    await remote.call("settle", cancelled=True)
    current = r.store.read(r.task["id"])
    assert not current["checkpoint_open"]
    assert current["execution_settled"]
    assert current["execution_cancelled"]


async def test_receipt_delivery_does_not_hold_native_execution(routed_task, monkeypatch):
    from jiuwenswarm.server.runtime.video_task import execution

    r = routed_task
    rail = SimpleNamespace(managed_tasks={})
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True,
        task_execution_binding=(SimpleNamespace(_react_agent=object()), rail),
    )
    r.request.params["managed_task_request"] = r.request.request_id
    closing, release = asyncio.Event(), asyncio.Event()
    original_call = bridge.RemoteTaskEndpoint.call

    async def delayed_close(endpoint, action, **data):
        if action == "close":
            closing.set()
            await release.wait()
        return await original_call(endpoint, action, **data)

    monkeypatch.setattr(bridge.RemoteTaskEndpoint, "call", delayed_close)

    async def consume():
        async with bind_task_execution(r.request, adapter, {}):
            # The last model callback can run in the output consumer itself.
            rail.managed_tasks[r.request.session_id].native_executions.add(asyncio.current_task())

    consumer = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(closing.wait(), 1)
        await asyncio.wait_for(consumer, 1)
        assert not r.store.read(r.task["id"])["execution_settled"]
        assert execution.managed_request_detached(rail, r.request)
        release.set()
        async with asyncio.timeout(1):
            while not r.store.read(r.task["id"])["execution_settled"]:
                await asyncio.sleep(0.005)
        assert not r.store.read(r.task["id"])["execution_cancelled"]
        await asyncio.sleep(0)
        assert execution.managed_request_detached(rail, r.request)
    finally:
        release.set()
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)


@pytest.mark.parametrize("key,value", [
    ("owner", "mallory"), ("session_id", "managed-task-other"), ("request_id", "stale"),
])
async def test_foreign_or_stale_execution_cannot_read_or_mutate_checkpoint(routed_task, key, value):
    r = routed_task
    remote = bridge.RemoteTaskEndpoint(r.request)
    remote.identity[key] = value
    before = r.store.read(r.task["id"])
    for action in (
        "status",
        "bind",
        "claim",
        "context_written",
        "observed",
        "close",
        "settle",
    ):
        with pytest.raises(RuntimeError, match="STALE"):
            await remote.call(action)
        assert r.store.read(r.task["id"]) == before


@pytest.mark.parametrize("cancel", [False, True])
async def test_lost_claim_ack_does_not_write_or_replay_change(routed_task, monkeypatch, cancel):
    r = routed_task
    remote = bridge.RemoteTaskEndpoint(r.request)
    await remote.call("bind")
    r.store.update(r.task["id"], lambda t: t.update(changes=[{
        "id": "change", "instruction": "French", "state": "pending",
    }]))
    saved = []
    retried = asyncio.Event()

    async def lose_claim_ack(message):
        if message["payload"]["action"] == "claim":
            command = message["payload"]
            saved.append((command, r.endpoint.execute(command)))
            if len(saved) >= 2:
                retried.set()
            return True
        return await r.push(message)

    monkeypatch.setattr(bridge, "ACK_TIMEOUT", 0.02)
    monkeypatch.setattr(bridge, "send_runtime_push", lose_claim_ack)
    checkpoint = TaskCheckpoint(remote, r.task, None)
    write = AsyncMock()
    ctx = SimpleNamespace(
        extra={"run_context": {"extra": {"managed_task_request": r.task["request_id"]}}},
        context=SimpleNamespace(add_messages=write),
    )
    pending = asyncio.create_task(checkpoint.before_model(ctx))
    try:
        await asyncio.wait_for(retried.wait(), 2)
        assert not pending.done(), "lost ACKs cannot impose a business deadline"
        write.assert_not_called()
        assert r.store.read(r.task["id"])["changes"][0]["state"] == "claimed"
        assert len({command["command_id"] for command, _ in saved}) == 1
        if cancel:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            write.assert_not_called()
        else:
            monkeypatch.setattr(bridge, "send_runtime_push", r.push)
            await asyncio.wait_for(pending, 2)
            await checkpoint.before_model(ctx)
            assert write.await_count == 1, "retries must not duplicate the context mutation"
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def test_wrong_ack_cannot_release_waiting_execution(routed_task, monkeypatch):
    r = routed_task
    captured = asyncio.Queue()

    async def capture(message):
        await captured.put(message["payload"])
        return True

    monkeypatch.setattr(bridge, "send_runtime_push", capture)
    remote = bridge.RemoteTaskEndpoint(r.request)
    pending = asyncio.create_task(remote.call("status"))
    command = await captured.get()
    ack = SimpleNamespace(
        user_id="mallory", session_id=r.request.session_id,
        params={"command_id": command["command_id"], "execution_request_id": r.request.request_id,
                "result": {"status": "running"}},
    )
    try:
        with pytest.raises(ValueError, match="identity mismatch"):
            bridge.resolve_checkpoint_ack(ack)
        assert not pending.done()
        ack.user_id = "alice"
        bridge.resolve_checkpoint_ack(ack)
        assert await pending == {"status": "running"}
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def test_unavailable_gateway_never_uses_an_agentserver_database(routed_task, monkeypatch):
    r = routed_task
    push = AsyncMock(return_value=False)
    monkeypatch.setattr(bridge, "send_runtime_push", push)
    monkeypatch.setattr(bridge, "ACK_TIMEOUT", 0.02)
    pending = asyncio.create_task(bridge.RemoteTaskEndpoint(r.request).call("bind"))
    try:
        await until(lambda: push.await_count >= 2)
        assert not pending.done()
        assert not r.store.read(r.task["id"])["execution_bound"]
        assert not list(r.server_root.iterdir())
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize("owner", ["alice", "", "mallory"])
async def test_saved_scope_queries_routed_metadata_and_checks_owner(monkeypatch, owner):
    calls = []

    async def send(env):
        calls.append(env)
        return SimpleNamespace(ok=True, payload={"user_id": "alice"})

    manager = task_adapter.VideoSearchManager(
        None, SimpleNamespace(send_request=send), log_event=lambda _: None, qwen_active=lambda: True,
    )
    ws = SimpleNamespace(_web_connection_user_id=owner)
    if owner == "alice":
        assert await manager.scope(ws, {"search_session_id": "task-duplex:saved"}) == (
            "alice", "task-duplex:saved"
        )
    else:
        with pytest.raises(ValueError, match="unavailable"):
            await manager.scope(ws, {"search_session_id": "task-duplex:saved"})
        assert not manager.subscribers
    assert calls[0].method == ReqMethod.SESSION_GET_METADATA.value
    assert calls[0].session_id == "saved" and calls[0].user_id == (owner or None)


async def test_agent_file_query_rejects_other_owner_before_reading_history(monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle, session_metadata, session_history
    monkeypatch.setattr(lifecycle, "guard", lambda *_: None)
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *a, **k: {"user_id": "alice"})
    read = Mock()
    monkeypatch.setattr(session_history, "load_history_records", read)
    request = e2a_to_agent_request(e2a_from_agent_fields(
        request_id="files", user_id="mallory", session_id="managed-task-" + "a" * 32,
        req_method=ReqMethod.VOICE_TASK_FILES, params={"execution_request_id": "run"},
    ))
    with pytest.raises(ValueError, match="unavailable"):
        await VoiceTaskServerAdapter().handle(request)
    read.assert_not_called()


async def test_failed_remote_query_does_not_fall_back_to_gateway_session_files(monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata
    local_read = Mock(side_effect=AssertionError("Gateway must not read AgentServer data"))
    monkeypatch.setattr(session_metadata, "get_session_metadata", local_read)
    client = SimpleNamespace(send_request=AsyncMock(side_effect=ConnectionError("offline")))
    with pytest.raises(ConnectionError, match="offline"):
        await task_adapter.task_agent_query(
            client, ReqMethod.SESSION_GET_METADATA, {"session_id": "saved"}, "saved", "alice"
        )
    local_read.assert_not_called()


async def test_checkpoint_ack_can_finish_while_session_is_closing(routed_task, monkeypatch):
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.gateway_adapter.base import AdapterRegistry
    from jiuwenswarm.server.runtime.session import lifecycle
    from e2a.wire_codec import parse_agent_server_wire_unary

    r = routed_task
    server = object.__new__(AgentWebSocketServer)
    server._adapter_registry = AdapterRegistry()  # pylint: disable=protected-access
    server._adapter_registry.register(VoiceTaskServerAdapter())  # pylint: disable=protected-access
    server._handle_gateway_cron_callback = AsyncMock(return_value=False)  # pylint: disable=protected-access
    server._handle_lifecycle_request = AsyncMock(return_value=False)  # pylint: disable=protected-access
    guard = Mock(side_effect=lifecycle.LifecycleError("CLOSING", "Session is closing"))
    monkeypatch.setattr(lifecycle, "guard", guard)

    async def acknowledge(env):
        ws = SimpleNamespace(send=AsyncMock())
        await server._handle_message(ws, json.dumps(env.to_dict()), asyncio.Lock())  # pylint: disable=protected-access
        return parse_agent_server_wire_unary(json.loads(ws.send.call_args.args[0]))

    r.handler.agent_client.send_request = acknowledge
    remote = bridge.RemoteTaskEndpoint(r.request)
    await remote.call("bind")
    r.store.update(r.task["id"], lambda t: t.update(status="cancelling"))
    await remote.call("close")
    await remote.call("settle", cancelled=True)
    assert r.store.read(r.task["id"])["execution_cancelled"]
    guard.assert_not_called()


async def test_checkpoint_roundtrip_over_websocket_without_shared_task_database(routed_task, monkeypatch):
    """Use the production client/dispatcher; only server startup and model work are omitted."""
    from websockets.legacy.server import serve
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.runtime.gateway_adapter.base import AdapterRegistry

    r = routed_task
    server = object.__new__(AgentWebSocketServer)
    server._adapter_registry = AdapterRegistry()  # pylint: disable=protected-access
    server._adapter_registry.register(VoiceTaskServerAdapter())  # pylint: disable=protected-access
    server._handle_gateway_cron_callback = AsyncMock(return_value=False)  # pylint: disable=protected-access
    server._handle_lifecycle_request = AsyncMock(return_value=False)  # pylint: disable=protected-access
    connected = asyncio.get_running_loop().create_future()
    send_lock = asyncio.Lock()

    async def connection(ws):
        await ws.send(json.dumps({"type": "event", "event": "connection.ack"}))
        connected.set_result(ws)
        async for raw in ws:
            await server._handle_message(ws, raw, send_lock)  # pylint: disable=protected-access

    client = WebSocketAgentServerClient()
    r.handler.agent_client = client

    async def on_push(wire):
        await MessageHandler._handle_agent_server_push(r.handler, wire)  # pylint: disable=protected-access

    client.set_server_push_handler(on_push)

    async def push(message):
        ws = await connected
        async with send_lock:
            await ws.send(json.dumps(build_server_push_wire(message)))
        return True

    monkeypatch.setattr(bridge, "send_runtime_push", push)
    async with serve(connection, "127.0.0.1", 0) as listener:
        try:
            await client.connect(f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}")
            async with asyncio.timeout(5):
                remote = bridge.RemoteTaskEndpoint(r.request)
                await remote.call("bind")
                r.store.update(r.task["id"], lambda t: t.update(changes=[{
                    "id": "budget", "instruction": "Budget is 100", "state": "pending",
                }]))
                receipt = await remote.call("claim")
                assert receipt["changes"][0]["instruction"] == "Budget is 100"
                await remote.call("context_written", change_ids=["budget"])
                await remote.call("observed", change_ids=["budget"])
                await remote.call("close")
                await remote.call("settle", cancelled=False)
            record = r.store.read(r.task["id"])
            assert record["execution_settled"] and not record["checkpoint_open"]
            assert record["changes"][0]["state"] == "model_input_observed"
            assert not list(r.server_root.rglob("*.sqlite*"))
            r.handler.publish_robot_messages.assert_not_called()
        finally:
            await client.disconnect()


async def test_form_answer_request_does_not_rebind_running_task(routed_task):
    r = routed_task
    rail = SimpleNamespace(managed_tasks={})
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True,
        task_execution_binding=(SimpleNamespace(_react_agent=object()), rail),
    )
    answer = SimpleNamespace(
        channel_id="video_tool", session_id=r.request.session_id,
        request_id="answer-op", user_id="alice", req_method=ReqMethod.CHAT_ANSWER,
        params=dict(r.request.params),
    )
    async with bind_task_execution(r.request, adapter, {}):
        checkpoint = rail.managed_tasks[r.request.session_id]
        async with bind_task_execution(answer, adapter, {}):
            assert rail.managed_tasks[r.request.session_id] is checkpoint


@pytest.mark.parametrize("state", ["missing", "recovering", "waiting_control", "live_child"])
async def test_snapshot_requires_exact_settled_execution(routed_task, state):
    r = routed_task
    root = {"execution_id": "root", "request_id": r.task["request_id"], "state": "succeeded"}
    records = [root]
    if state == "missing":
        root["request_id"] = "another-request"
    elif state == "waiting_control":
        root["state"] = "waiting_control"
    elif state == "live_child":
        records.append({"execution_id": "child", "parent_execution_id": "root", "state": "running"})
    payload = {"user_id": "alice", "runtime": {
        "executions": records, "recovery_pending": state == "recovering",
    }}
    client = SimpleNamespace(send_request=AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload)))
    executor = task_adapter.AgentTaskExecutor(client, r.store, None)
    if state in {"missing", "recovering"}:
        with pytest.raises(RuntimeError, match="not confirmed"):
            await executor.refresh_execution(r.task)
    else:
        await executor.refresh_execution(r.task)
    assert not r.store.read(r.task["id"])["execution_settled"]
    assert all(
        call.args[0].method == ReqMethod.SESSION_GET_METADATA.value
        for call in client.send_request.call_args_list
    )


async def test_bound_task_worker_loss_preserves_unknown_stop_error(routed_task):
    r = routed_task
    await bridge.RemoteTaskEndpoint(r.request).call("bind")
    r.store.update(r.task["id"], lambda t: t.update(status="cancelling"))
    client = SimpleNamespace(send_request=AsyncMock(return_value=SimpleNamespace(
        ok=False, payload={"code": "WORKER_CLOSED", "error": "runtime worker closed"},
    )))
    executor = task_adapter.AgentTaskExecutor(client, r.store, None)
    with pytest.raises(RuntimeError, match="WORKER_CLOSED"):
        await executor.cancel(r.task)
    current = r.store.read(r.task["id"])
    assert not current["execution_settled"] and not current["execution_cancelled"]


async def test_cancel_ack_waits_for_execution_receipt_and_keeps_target(routed_task):
    r = routed_task
    remote = bridge.RemoteTaskEndpoint(r.request)
    await remote.call("bind")
    r.store.update(r.task["id"], lambda t: t.update(status="cancelling"))
    received = asyncio.Event()
    requests = []

    async def cancel_request(env):
        requests.append(env)
        received.set()
        return SimpleNamespace(ok=True, payload={"success": True})

    executor = task_adapter.AgentTaskExecutor(
        SimpleNamespace(send_request=cancel_request), r.store, None
    )
    pending = asyncio.create_task(executor.cancel(r.task))
    try:
        await asyncio.wait_for(received.wait(), 1)
        assert not pending.done()
        assert not r.store.read(r.task["id"])["execution_settled"]
        await remote.call("close")
        await remote.call("settle", cancelled=True)
        await asyncio.wait_for(pending, 1)
        await executor.cancel(r.task)
        assert len(requests) == 1
        for env in requests:
            assert env.method == ReqMethod.CHAT_CANCEL.value
            assert env.session_id == r.task["core_session_id"]
            assert env.channel == "web"
            assert env.params["target_request_id"] == r.task["request_id"]
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def test_cancel_during_dispatch_finishes_and_releases_waiting_task(routed_task):
    r = routed_task
    r.store.update(r.task["id"], lambda t: t.update(status="queued"))
    client = SimpleNamespace(send_request=AsyncMock())
    executor = task_adapter.AgentTaskExecutor(client, r.store, None)
    started = asyncio.Queue()

    async def run(task, progress):
        await started.put(task["id"])
        await asyncio.Event().wait()

    executor.run = run
    service = TaskService(r.store, executor, concurrency=1)
    service.started = True
    service.active_scopes.add((r.task["owner"], r.task["session"]))
    try:
        service.kick()
        assert await asyncio.wait_for(started.get(), 1) == r.task["id"]
        waiting = service.submit("alice", "voice", "next", "Next task")
        await service.cancel("alice", "voice", r.task["id"], "stop-starting")
        assert await asyncio.wait_for(started.get(), 1) == waiting["id"]
        stopped = r.store.read(r.task["id"])
        assert stopped["status"] == "cancelled"
        assert stopped["execution_settled"] and stopped["output_closed"]
        assert await bridge.RemoteTaskEndpoint(r.request).call("bind") == {"cancelled": True}
        client.send_request.assert_not_called()
    finally:
        await service.close()


async def test_missing_cancel_receipt_waits_without_claiming_stop(routed_task):
    r = routed_task
    client = SimpleNamespace(send_request=AsyncMock(
        return_value=SimpleNamespace(ok=True, payload={"success": True})
    ))
    executor = task_adapter.AgentTaskExecutor(client, r.store, None)
    pending = asyncio.create_task(executor.cancel(r.task))
    try:
        await asyncio.sleep(0.04)
        assert not pending.done()
        assert not r.store.read(r.task["id"])["execution_settled"]
        assert not r.store.read(r.task["id"])["execution_cancelled"]
        r.store.update(r.task["id"], lambda t: t.update(execution_settled=True))
        await asyncio.wait_for(pending, 1)
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize("bind_first", [False, True])
async def test_starting_task_cancel_revokes_admission_without_scheduler_cancel(routed_task, bind_first):
    r = routed_task
    remote = bridge.RemoteTaskEndpoint(r.request)
    r.store.update(r.task["id"], lambda t: t.update(status="cancelling"))
    client = SimpleNamespace(send_request=AsyncMock())
    executor = task_adapter.AgentTaskExecutor(client, r.store, None)
    if bind_first:
        assert await remote.call("bind") == {"cancelled": True}
    await executor.cancel(r.task)
    if not bind_first:
        assert await remote.call("bind") == {"cancelled": True}
    current = r.store.read(r.task["id"])
    assert not current["execution_bound"]
    assert current["execution_cancelled"] and current["execution_settled"]
    assert current["output_closed"] and not current["checkpoint_open"]
    client.send_request.assert_not_called()

    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True,
        task_execution_binding=(SimpleNamespace(_react_agent=object()), SimpleNamespace(managed_tasks={})),
    )
    with pytest.raises(RuntimeError, match="TASK_CANCELLED_BEFORE_EXECUTION"):
        async with bind_task_execution(r.request, adapter, {}):
            pytest.fail("A cancelled admission must never start Core")


@pytest.mark.parametrize("lazy", [False, True])
async def test_transcript_append_routes_to_history_without_starting_agent(monkeypatch, lazy):
    # Exercise the internal dispatch boundary; production exposes it through WebSocket messages.
    # pylint: disable=protected-access
    from e2a.wire_codec import parse_agent_server_wire_unary
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
    from jiuwenswarm.server.handlers import video_conversation
    from jiuwenswarm.server.runtime.gateway_adapter.base import AdapterRegistry
    from jiuwenswarm.server.runtime.session import lifecycle
    from jiuwenswarm.server.worker.management_adapters import LazyAdapterRegistry

    server = object.__new__(AgentWebSocketServer)
    if lazy:
        server._adapter_registry = LazyAdapterRegistry(
            SimpleNamespace(
                _agent_manager=SimpleNamespace(session_has_pending_interrupt=Mock(return_value=False)),
                _execution_runtime=None,
            )
        )
    else:
        server._adapter_registry = AdapterRegistry()
        server._adapter_registry.register(VoiceTaskServerAdapter())
    server._handle_gateway_cron_callback = AsyncMock(return_value=False)
    server._handle_lifecycle_request = AsyncMock(return_value=False)
    server._trigger_before_chat_request_hook = AsyncMock(side_effect=AssertionError("History must not start chat"))
    monkeypatch.setattr(lifecycle, "guard", Mock())
    append = Mock(return_value={"updated_title": "voice title"})
    monkeypatch.setattr(video_conversation, "append_video_conversation", append)
    ws = SimpleNamespace(send=AsyncMock())
    envelope = e2a_from_agent_fields(
        request_id="transcript", req_method=ReqMethod.VIDEO_CONVERSATION_APPEND,
        session_id="saved", channel_id="video_tool", user_id="alice",
        params={"role": "user", "content": "Read the desktop file", "event_id": "voice-1"},
    )
    await server._handle_message(ws, json.dumps(envelope.to_dict()), asyncio.Lock())
    response = parse_agent_server_wire_unary(json.loads(ws.send.call_args.args[0]))
    assert response.ok
    assert response.payload == {"updated_title": "voice title"}
    append.assert_called_once()
    assert append.call_args.args[0].params["content"] == "Read the desktop file"
    server._trigger_before_chat_request_hook.assert_not_awaited()
