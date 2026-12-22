# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real Registry/Ops/EventBus and Runtime coordinator acceptance for session.state."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
import pytest_asyncio
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.common import paths
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError, valid_query_output
from jiuwenswarm.extensions_v2.event_types.session_state import valid_session_state_view
from jiuwenswarm.extensions_v2.query_dispatch import dispatch_session_query
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session import RuntimeSessionCoordinator, SessionWorkKind
from jiuwenswarm.runtime.session.model import TeamExecutionDetails, TeamWaiterKind
from jiuwenswarm.server.runtime.commands.run_command_events import NativeCommandResult, dispatch_server_run_command
from jiuwenswarm.server.runtime.session.query_state import SessionStateReader
from .management.support import write_package

pytestmark = pytest.mark.asyncio

USER_CODE = '''
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError

class Reader:
    def register(self, registrar):
        registrar.register_event_handler("test.state", self.read, {})

    async def read(self, event, ops, next_handler):
        try:
            return await ops.session.state()
        except SessionQueryError as error:
            return {"error": error.code}
        except RuntimeError:
            return {"error": "MISSING_CONTEXT"}

def create_extension():
    return Reader()
'''


def _metadata(session_id: str, *, channel_id="web", user_id="alice") -> Path:
    directory = paths.get_agent_sessions_dir() / session_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "metadata.json"
    path.write_text(json.dumps({
        "session_id": session_id, "channel_id": channel_id, "user_id": user_id,
        "title": "state fixture", "mode": "agent.work.normal", "message_count": 0,
    }), encoding="utf-8")
    return path


@pytest_asyncio.fixture
async def state_host(tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "install-report.yaml")
    coordinator = RuntimeSessionCoordinator()
    initializer = AsyncMock(side_effect=AssertionError("query must not start Runtime dependencies"))
    runtime = AgentRuntime(
        agent_manager=SimpleNamespace(), session_coordinator=coordinator, initializer=initializer,
    )
    server = SimpleNamespace(_runtime=runtime, _agent_manager=runtime.agent_manager,
                             send_push=AsyncMock(return_value=True))
    instance = await assembly.install_extensions(server)
    assert instance is not None

    async def core(event, ops, next_handler):
        return None

    instance.bus.register_event_type("test.state", lambda value, pattern: True, core)
    package = write_package(tmp_path / "source", package_id="state.reader", module_source=USER_CODE)
    assert (await instance.manager.install([package]))[0].status == "SUCCESS"
    path = _metadata("session-a")
    context = SessionContext("session-a", metadata={"channel_id": "web", "user_id": "alice"})
    try:
        yield SimpleNamespace(
            host=instance, runtime=runtime, coordinator=coordinator, context=context,
            path=path, server=server, initializer=initializer,
        )
    finally:
        await assembly.shutdown_extensions()
        await coordinator.close()
        initializer.assert_not_awaited()


async def _read(fixture, context=None):
    return await fixture.host.bus.trigger(Event("test.state", {}), fixture.context if context is None else context)


async def test_registered_ops_read_real_runtime_and_do_not_start_agent(state_host):
    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")
    before = fixture.path.read_bytes()
    result = await _read(fixture)
    assert result == {"session_id": "session-a", "loaded": True, "generation": 1,
                      "state": "ready", "executions": []}
    assert fixture.runtime.get_session_snapshot("session-a").state.value == "ready"
    assert fixture.path.read_bytes() == before
    result["state"] = "closed"
    assert (await _read(fixture))["state"] == "ready"


async def test_unloaded_missing_and_legacy_sessions_are_distinct(state_host):
    fixture = state_host
    assert await _read(fixture) == {"session_id": "session-a", "loaded": False,
                                    "generation": None, "state": None, "executions": []}
    assert fixture.runtime.get_session_snapshot("session-a") is None
    assert await _read(fixture, SessionContext("unknown")) is None
    assert not (paths.get_agent_sessions_dir() / "unknown").exists()
    fixture.path.unlink()
    assert await _read(fixture) == {"error": "STATE_ACCESS_DENIED"}
    assert (await _read(fixture, SessionContext("session-a")))["loaded"] is False
    assert not fixture.path.exists()


async def test_running_waiting_and_completed_work_use_actual_coordinator(state_host):
    fixture = state_host
    coordinator = fixture.coordinator
    await coordinator.register_session("session-a", "web")
    entered, release = asyncio.Event(), asyncio.Event()

    async def work():
        entered.set()
        await release.wait()
        return "done"

    task = asyncio.create_task(coordinator.run_unary("session-a", "request-a", SessionWorkKind.CHAT_UNARY, work))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        view = await _read(fixture)
        assert view["state"] == "active"
        assert [item["state"] for item in view["executions"]] == ["running"]
        execution_id = view["executions"][0]["execution_id"]
        handle = coordinator._registry.get(execution_id)
        coordinator._registry.mark_waiting(handle)
        assert (await _read(fixture))["executions"][0]["state"] == "waiting_for_control"
        handle.team = TeamExecutionDetails(waiter_kind=TeamWaiterKind.PERSISTENT)
        assert coordinator.mark_waiting_for_input(execution_id)
        assert (await _read(fixture))["executions"][0]["state"] == "waiting_for_input"
        release.set()
        assert await task == "done"
        view = await _read(fixture)
        assert view["state"] == "ready"
        assert [item["state"] for item in view["executions"]] == ["succeeded"]
        assert "error" not in view["executions"][0]
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_multiple_executions_and_two_sessions_do_not_mix(state_host):
    fixture = state_host
    coordinator = fixture.coordinator
    await coordinator.register_session("session-a", "web")
    await coordinator.register_session("session-b", "web")
    _metadata("session-b")
    entered, release = asyncio.Event(), asyncio.Event()

    async def work():
        entered.set()
        await release.wait()

    first = asyncio.create_task(coordinator.run_unary("session-a", "r1", SessionWorkKind.CHAT_UNARY, work))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(coordinator.run_unary("session-a", "r2", SessionWorkKind.CHAT_UNARY, work))
        for _ in range(20):
            if len(coordinator.snapshot_session("session-a").executions) == 2:
                break
            await asyncio.sleep(0)
        b_context = SessionContext("session-b", metadata=fixture.context.metadata)
        a, b = await asyncio.gather(_read(fixture), _read(fixture, b_context))
        assert a["state"] == "active" and len(a["executions"]) == 2
        assert {item["state"] for item in a["executions"]} == {"running", "queued"}
        assert b["session_id"] == "session-b" and b["state"] == "ready" and b["executions"] == []
    finally:
        release.set()
        await asyncio.gather(*(task for task in (first, second) if task is not None), return_exceptions=True)


async def test_closed_and_reopened_generation_uses_current_snapshot(state_host):
    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")
    await fixture.coordinator.close_session("session-a")
    view = await _read(fixture)
    assert view["state"] == "closed" and view["generation"] == 1
    await fixture.coordinator.register_session("session-a", "web")
    assert (await _read(fixture))["generation"] == 2


async def test_quiescing_is_not_projected_as_ready(state_host):
    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")
    assert await fixture.coordinator.quiesce_session("session-a") is not None
    assert (await _read(fixture))["state"] == "quiescing"


@pytest.mark.parametrize("marker", [{"deleted": True}, {"operation": {"kind": "archive", "status": "pending"}}])
async def test_lifecycle_hidden_session_is_not_exposed(state_host, marker):
    from jiuwenswarm.server.runtime.session import lifecycle

    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")
    path = lifecycle.resource_path("session", "session-a")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker), encoding="utf-8")
    before = fixture.path.read_bytes()
    assert await _read(fixture) is None
    assert fixture.path.read_bytes() == before


async def test_user_builtin_core_order_and_explicit_denial(state_host, monkeypatch):
    fixture = state_host
    trace = []
    original = fixture.host.state_reader.read

    async def core(context):
        trace.append("core")
        return await original(context)

    async def user(event, ops, next_handler):
        trace.append("user-before")
        value = await next_handler(event)
        trace.append("user-after")
        return value

    async def builtin(event, ops, next_handler):
        trace.append("builtin-before")
        value = await next_handler(event)
        trace.append("builtin-after")
        return value

    monkeypatch.setattr(fixture.host.state_reader, "read", core)
    fixture.host.bus.register_event_handler("session.state", user, {}, HandlerLevel.USER)
    fixture.host.bus.register_event_handler("session.state", builtin, {}, HandlerLevel.BUILTIN)
    assert (await _read(fixture))["loaded"] is False
    assert trace == ["user-before", "builtin-before", "core", "builtin-after", "user-after"]

    async def deny(event, ops, next_handler):
        return {"deny": "STATE_DISABLED"}

    fixture.host.bus.register_event_handler("session.state", deny, {}, HandlerLevel.USER)
    assert await _read(fixture) == {"error": "DENIED"}


async def test_query_handler_uses_next_and_recursive_ops_is_bounded(state_host):
    fixture = state_host

    async def recurse(event, ops, next_handler):
        with pytest.raises(SessionQueryError) as error:
            await ops.session.state()
        assert error.value.code == "QUERY_REENTRANT"
        return await next_handler(event)

    fixture.host.bus.register_event_handler("session.state", recurse, {}, HandlerLevel.USER)
    assert (await _read(fixture))["loaded"] is False
    assert (await _read(fixture))["loaded"] is False


async def test_unavailable_runtime_and_storage_failure_are_not_unloaded(state_host):
    fixture = state_host
    fixture.server._runtime = None
    assert await _read(fixture) == {"error": "STATE_UNAVAILABLE"}
    fixture.server._runtime = fixture.runtime
    fixture.path.write_text("{broken-json", encoding="utf-8")
    assert await _read(fixture) == {"error": "STATE_READ_FAILED"}
    with pytest.raises(SessionQueryError) as error:
        await fixture.host.state_reader.read(fixture.context)
    assert error.value.__cause__ is None
    assert str(fixture.path) not in str(error.value)


async def test_metadata_read_waits_for_atomic_writer(state_host, monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle

    fixture = state_host
    writer_locked, reader_attempted, release_writer = (threading.Event() for _ in range(3))
    original_lock = lifecycle.file_lock
    original_read = Path.read_text
    resource = lifecycle.resource_path("session", "session-a")
    writer_thread = []
    observations = []

    @contextmanager
    def observed_lock(path, *, blocking=True):
        if path == resource and writer_thread and threading.get_ident() != writer_thread[0]:
            reader_attempted.set()
        with original_lock(path, blocking=blocking):
            yield

    def observed_read(path, *args, **kwargs):
        if path == fixture.path:
            assert resource in getattr(lifecycle._HELD_LOCKS, "paths", set())
            observations.append(json.loads(original_read(path, *args, **kwargs))["title"])
        return original_read(path, *args, **kwargs)

    def write():
        writer_thread.append(threading.get_ident())
        with lifecycle.resource_lock("session", "session-a"):
            metadata = json.loads(original_read(fixture.path, encoding="utf-8"))
            writer_locked.set()
            if not release_writer.wait(8):
                raise TimeoutError("test writer was not released")
            lifecycle.atomic_json(fixture.path, {**metadata, "title": "after atomic write"})

    monkeypatch.setattr(lifecycle, "file_lock", observed_lock)
    monkeypatch.setattr(Path, "read_text", observed_read)
    writer = asyncio.create_task(asyncio.to_thread(write))
    query = None
    try:
        assert await asyncio.to_thread(writer_locked.wait, 3)
        query = asyncio.create_task(_read(fixture))
        assert await asyncio.to_thread(reader_attempted.wait, 3)
        assert not query.done() and observations == []
        release_writer.set()
        await writer
        assert (await query)["loaded"] is False
        assert observations == ["after atomic write"]
    finally:
        release_writer.set()
        await asyncio.gather(*(task for task in (writer, query) if task is not None), return_exceptions=True)


async def test_metadata_read_retries_transient_sharing_violation(state_host, monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle

    fixture = state_host
    original_read = Path.read_text
    attempts = []

    def transient_read(path, *args, **kwargs):
        if path == fixture.path:
            assert lifecycle.resource_path("session", "session-a") in lifecycle._HELD_LOCKS.paths
            attempts.append(True)
            if len(attempts) == 1:
                raise PermissionError("controlled Windows sharing violation")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", transient_read)
    assert (await _read(fixture))["loaded"] is False
    assert len(attempts) == 2


async def test_stale_manager_runtime_is_rejected_without_rebuilding(state_host, monkeypatch):
    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")
    previous_getter = Mock(wraps=fixture.runtime.get_session_snapshot)
    monkeypatch.setattr(fixture.runtime, "get_session_snapshot", previous_getter)
    replacement_manager = SimpleNamespace()
    fixture.server._agent_manager = replacement_manager
    rebuild = Mock(side_effect=AssertionError("state queries must not create a Runtime"))
    fixture.server._execution_runtime = rebuild
    assert await _read(fixture) == {"error": "STATE_UNAVAILABLE"}
    assert fixture.server._runtime is fixture.runtime
    previous_getter.assert_not_called()
    rebuild.assert_not_called()

    coordinator = RuntimeSessionCoordinator()
    initializer = AsyncMock(side_effect=AssertionError("state queries must not start dependencies"))
    replacement = AgentRuntime(
        agent_manager=replacement_manager, session_coordinator=coordinator, initializer=initializer,
    )
    fixture.server._runtime = replacement
    try:
        assert (await _read(fixture))["loaded"] is False
        await coordinator.register_session("session-a", "web")
        assert (await _read(fixture))["state"] == "ready"
        previous_getter.assert_not_called()
        initializer.assert_not_awaited()
        rebuild.assert_not_called()
    finally:
        await coordinator.close()


@pytest.mark.parametrize("field", ["channel_id", "user_id"])
@pytest.mark.parametrize("missing", ["context", "metadata", "both"])
async def test_identity_missing_on_only_one_side_is_denied(state_host, field, missing):
    fixture = state_host
    metadata = json.loads(fixture.path.read_text(encoding="utf-8"))
    context = dict(fixture.context.metadata)
    if missing in {"context", "both"}:
        context.pop(field)
    if missing in {"metadata", "both"}:
        metadata.pop(field)
    fixture.path.write_text(json.dumps(metadata), encoding="utf-8")
    result = await _read(fixture, SessionContext("session-a", metadata=context))
    if missing == "both":
        assert result["loaded"] is False
    else:
        assert result == {"error": "STATE_ACCESS_DENIED"}


@pytest.mark.parametrize("field,value", [("user_id", "bob"), ("channel_id", "tui")])
async def test_bound_owner_mismatch_is_rejected(state_host, field, value):
    fixture = state_host
    context = SessionContext("session-a", metadata={**fixture.context.metadata, field: value})
    assert await _read(fixture, context) == {"error": "STATE_ACCESS_DENIED"}


@pytest.mark.parametrize("part", ["session", "channel", "execution_session", "execution_generation"])
async def test_wrong_snapshot_binding_is_rejected(state_host, monkeypatch, part):
    fixture = state_host
    await fixture.coordinator.register_session("session-a", "web")

    async def work():
        return "done"

    await fixture.coordinator.run_unary("session-a", "request-a", SessionWorkKind.CHAT_UNARY, work)
    original = fixture.runtime.get_session_snapshot("session-a")
    if part == "session":
        invalid = replace(original, session_id="other")
    elif part == "channel":
        invalid = replace(original, channel_id="tui")
    else:
        execution = original.executions[0]
        invalid_execution = replace(
            execution, session_id="other" if part == "execution_session" else "session-a",
            generation=99 if part == "execution_generation" else original.generation,
        )
        invalid = replace(original, executions=(invalid_execution,))
    monkeypatch.setattr(fixture.runtime, "get_session_snapshot", lambda sid: invalid)
    assert await _read(fixture) == {"error": "STATE_BINDING_MISMATCH"}


async def test_final_user_view_cannot_redirect_bound_session(state_host):
    fixture = state_host

    async def redirect(event, ops, next_handler):
        return {"value": {"session_id": "other", "loaded": False,
                          "generation": None, "state": None, "executions": []}}

    fixture.host.bus.register_event_handler("session.state", redirect, {}, HandlerLevel.USER)
    assert await _read(fixture) == {"error": "INVALID_QUERY_RESULT"}


async def test_no_context_or_target_arguments_do_not_default_to_a_session(state_host):
    fixture = state_host
    assert await fixture.host.bus.trigger(Event("test.state", {}), None) == {"error": "MISSING_CONTEXT"}
    calls = []

    async def check(event, ops, next_handler):
        with pytest.raises(TypeError):
            await ops.session.state(session_id="other")
        with pytest.raises(TypeError):
            await dispatch_session_query(fixture.host.bus, ops, "session.state", {"session_id": "other"})
        calls.append(True)
        return await next_handler(event)

    async def core(event, ops, next_handler):
        return None

    fixture.host.bus.register_event_type("test.state.arguments", lambda value, pattern: True, core)
    fixture.host.bus.register_event_handler("test.state.arguments", check, {}, HandlerLevel.USER)
    await fixture.host.bus.trigger(Event("test.state.arguments", {}), fixture.context)
    assert calls == [True]


async def test_cancellation_propagates_and_releases_query_frame(state_host, monkeypatch):
    fixture = state_host
    original = fixture.host.state_reader.read
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocked(context):
        entered.set()
        await release.wait()
        return await original(context)

    monkeypatch.setattr(fixture.host.state_reader, "read", blocked)
    task = asyncio.create_task(_read(fixture))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    monkeypatch.setattr(fixture.host.state_reader, "read", original)
    assert (await _read(fixture))["loaded"] is False


async def _install_state_example(fixture, tmp_path):
    directory = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_state"
    archive = tmp_path / "session-state.zip"
    with ZipFile(archive, "w") as package:
        for name in ("manifest.json", "extension.py", "README.md", "README_EN.md"):
            package.write(directory / name, name)
    assert (await fixture.host.manager.install([archive]))[0].status == "SUCCESS"
    await fixture.coordinator.register_session("session-a", "web")


async def test_real_example_zip_and_command_use_host_context(state_host, tmp_path):
    fixture = state_host
    await _install_state_example(fixture, tmp_path)
    execute = AsyncMock(return_value=NativeCommandResult(None))
    record_context = AsyncMock()
    result = await dispatch_server_run_command(
        fixture.host.bus, fixture.context, command="session_state", args="",
        origin=CommandOrigin("composer"), execute=execute, record_context=record_context,
    )
    view = json.loads(result.output.text)
    assert view["session_id"] == "session-a" and view["state"] == "ready"
    execute.assert_not_awaited()
    record_context.assert_not_awaited()
    assert (await fixture.host.manager.uninstall("example.session-state")).status == "SUCCESS"
    assert (await _read(fixture))["state"] == "ready"


@pytest.mark.parametrize("code", ["DENIED", "STATE_UNAVAILABLE"])
async def test_example_command_returns_only_query_error_without_fallback(state_host, tmp_path, code):
    async def deny(event, ops, next_handler):
        return {"deny": "private policy reason"}

    await _install_state_example(state_host, tmp_path)
    if code == "DENIED":
        state_host.host.bus.register_event_handler("session.state", deny, {}, HandlerLevel.USER)
    else:
        state_host.server._runtime = None
    execute = AsyncMock(return_value=NativeCommandResult(None))
    record_context = AsyncMock()
    result = await dispatch_server_run_command(
        state_host.host.bus, state_host.context, command="session_state", args="",
        origin=CommandOrigin("composer"), execute=execute, record_context=record_context,
    )
    execute.assert_not_awaited()
    record_context.assert_not_awaited()
    assert json.loads(result.output.text) == {"error": code}


@pytest.mark.parametrize("entry", ["process_message", "execute_message", "process_message_stream"])
@pytest.mark.parametrize("user_id", ["alice", "bob"])
async def test_native_request_command_builds_its_own_usable_context(state_host, tmp_path, entry, user_id):
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context

    fixture = state_host

    class CommandOnlyFacade(JiuWenSwarm):
        def __init__(self, command_adapter):
            self.command_adapter = command_adapter

        async def _process_message(self, request, *, schedule_session):
            output = await self.command_adapter._handle_slash_command(
                request.params["query"], request.session_id, "agent", request.channel_id,
            )
            return AgentResponse(request.request_id, request.channel_id, payload=output)

        async def _process_message_stream(self, request):
            response = await self._process_message(request, schedule_session=False)
            yield AgentResponseChunk(request.request_id, request.channel_id, payload=response.payload)

    await _install_state_example(fixture, tmp_path)
    adapter = JiuWenSwarmDeepAdapter()
    native = AsyncMock(return_value={"result_type": "text", "output": "native fallback"})
    adapter._handle_native_slash_command = native
    request = AgentRequest(
        request_id="native-state-probe", session_id="session-a", channel_id="web", user_id=user_id,
        params={"query": "/session_state", "user_id": "alice" if user_id == "bob" else "mallory",
                "channel_id": "tui"},
    )
    facade = CommandOnlyFacade(adapter)
    if entry == "process_message_stream":
        chunks = [chunk async for chunk in facade.process_message_stream(request)]
        payload = chunks[-1].payload
    else:
        payload = (await getattr(facade, entry)(request)).payload
    assert payload.get("source") == "extension", payload
    view = json.loads(payload["output"])
    if user_id == "alice":
        assert view == {"session_id": "session-a", "loaded": True, "generation": 1,
                        "state": "ready", "executions": []}
    else:
        assert view == {"error": "STATE_ACCESS_DENIED"}
    native.assert_not_awaited()
    assert bound_history_context("session-a") is None
    (tmp_path / "command-receipt.json").write_text(json.dumps({
        "entry": entry, "request_user": user_id, "request_channel": "web", "payload": payload,
        "native_fallback_calls": native.await_count, "scope_released": True,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.parametrize("scope", ["active", "expired", "other-session"])
async def test_usage_notification_carries_only_the_matching_active_request_identity(state_host, scope):
    from jiuwenswarm.extensions_v2.event_types.context_usage import ContextUsageUpdate, notify_context_usage
    from jiuwenswarm.server.runtime.session.history_context import history_context_scope

    fixture = state_host
    observed = []

    async def on_usage(event, ops, next_handler):
        try:
            observed.append(await ops.session.state())
        except SessionQueryError as error:
            observed.append(error.code)
        return await next_handler(event)

    fixture.host.bus.register_event_handler("context.usage.updated", on_usage, {}, HandlerLevel.USER)
    await fixture.coordinator.register_session("session-a", "web")
    request = AgentRequest("usage-state-probe", session_id="session-a", channel_id="web", user_id="alice")
    if scope == "other-session":
        _metadata("session-b")
    update = ContextUsageUpdate("session-b" if scope == "other-session" else "session-a", "usage-state-probe")
    with history_context_scope("session-a", request_id=request.request_id, request=request):
        task = notify_context_usage(update) if scope != "expired" else None
    if scope == "expired":
        task = notify_context_usage(update)
    assert task is not None
    await task
    if scope == "active":
        assert observed[0]["state"] == "ready" and observed[0]["session_id"] == "session-a"
    else:
        assert observed == ["STATE_ACCESS_DENIED"]


async def test_request_identity_cannot_be_overwritten_by_nested_or_foreign_request(state_host):
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context, history_context_scope

    request = AgentRequest("nested", session_id="session-a", channel_id="web", user_id="alice")
    other = AgentRequest("nested", session_id="session-a", channel_id="web", user_id="bob")
    foreign = AgentRequest("nested", session_id="session-b", channel_id="web", user_id="alice")
    with history_context_scope("session-a", request_id="nested", request=request):
        with pytest.raises(ValueError, match="identity"):
            with history_context_scope("session-a", request_id="nested", request=other):
                pytest.fail("a nested request replaced the owner")
        with pytest.raises(ValueError, match="session"):
            with history_context_scope("session-a", request_id="nested", request=foreign):
                pytest.fail("a foreign request supplied identity")
        assert bound_history_context("session-a").metadata["user_id"] == "alice"
    assert bound_history_context("session-a") is None


@pytest.mark.parametrize("view", [
    {}, {"session_id": "../other", "loaded": False, "generation": None, "state": None, "executions": []},
    {"session_id": "a", "loaded": 1, "generation": 1, "state": "ready", "executions": []},
    {"session_id": "a", "loaded": False, "generation": 1, "state": None, "executions": []},
    {"session_id": "a", "loaded": True, "generation": True, "state": "ready", "executions": []},
    {"session_id": "a", "loaded": True, "generation": 1, "state": "idle", "executions": []},
    {"session_id": "a", "loaded": True, "generation": 1, "state": "ready", "executions": [{"execution_id": "x", "state": "running", "task": "private"}]},
])
async def test_state_output_validator_rejects_invalid_or_private_fields(view):
    assert not valid_session_state_view(view)
    assert not valid_query_output("session.state", {"value": view})
