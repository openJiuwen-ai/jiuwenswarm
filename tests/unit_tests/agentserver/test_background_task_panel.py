# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway -> IPC -> scoped handler and state pushes use the same native Web session."""

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agent_gateway.channel_manager.web.web_connect import WebChannel
from agent_gateway.extensions.loader import ExtensionLoader
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.message_handler.message_handler import MessageHandler
from e2a.wire_codec import parse_agent_server_wire_chunk

from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
from jiuwenswarm.common.schema.message import BACKGROUND_TASK_METHODS, ReqMethod
from jiuwenswarm import __file__ as swarm_path
from jiuwenswarm.server.dispatch import HANDLERS
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.handlers import background_tasks as handlers
from jiuwenswarm.server.ipc.protocol import dump_agent_request, load_agent_request
from jiuwenswarm.server.runtime.agent_adapter import background_tasks as tasks
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.worker.event_store import DispatchRecord


@pytest.mark.asyncio
async def test_gateway_keeps_browser_identity_and_roundtrips_all_methods():
    registered = {}
    channel = SimpleNamespace(
        channel_id="web", register_method=lambda key, method, **_: registered.setdefault(key, method),
        connection_user_id=lambda _: "alice", send_response=AsyncMock(),
    )
    client = SimpleNamespace(send_request=AsyncMock(return_value=SimpleNamespace(ok=True, payload={})))
    registry = ExtensionRegistry(None, {}, logging.getLogger(__name__), callback_framework_factory=lambda: None)
    loader = ExtensionLoader(registry)
    loader.add_search_path(Path(swarm_path).resolve().parent / "extensions")
    root = next(path for path in loader.discover_extension_roots() if path.name == "background_tasks")
    await loader.load_extension(root)
    registry.bind_application_plugins(channel, agent_client=client)
    assert set(registered) == {method.value for method in BACKGROUND_TASK_METHODS}
    for key, call in registered.items():
        await call(object(), "r", {"user_id": "bob", "session_id": "s"}, "s")
        envelope = client.send_request.await_args.args[0]
        assert envelope.user_id == "alice" and "user_id" not in envelope.params
        assert envelope.method == key and envelope.session_id == "s"
        request = e2a_to_agent_request(envelope)
        assert request.req_method == ReqMethod(key) and request.channel_id == "web" and request.session_id == "s"
        decoded = load_agent_request(dump_agent_request(request))
        assert HANDLERS[decoded.req_method] is handlers.handle_background_task
        assert not DispatchRecord("d", decoded, ()).has_pending_execution


@pytest.fixture
def panel(monkeypatch, tmp_path):
    sessions = tmp_path / "sessions"
    (sessions / "session-1").mkdir(parents=True)
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    request = AgentRequest("r", session_id="session-1", user_id="alice", channel_id="web",
                           agent_ref=AgentRef("agent", "native"), req_method=ReqMethod.BACKGROUND_TASK_LIST)
    metadata = {"channel_id": "web", "user_id": "alice", "mode": "agent.work.normal"}
    monkeypatch.setattr(handlers, "get_session_metadata_async", AsyncMock(return_value=metadata))
    pushes = asyncio.Queue()
    monkeypatch.setattr(tasks, "send_runtime_push", pushes.put)
    job = SimpleNamespace(
        task_id="bg_123", tool_name="bash", tool_call_id="tool", origin_turn_id="turn",
        label="API_KEY=privatekey", command="curl --token secret123 https://bob:pass@host/path /tmp/private",
        started_at=1000, elapsed_ms=4000, status="failed", error="failed D:\\private\\file",
        exit_code=3, output_excerpt="Bearer privatebearer", truncated=True, handle=object(),
    )
    state = SimpleNamespace(tasks=[job], candidates=[])
    agent = SimpleNamespace(
        set_background_task_state_callback=Mock(), list_background_tasks=lambda: state,
        cancel_background_task=AsyncMock(return_value="cancelled"),
        remove_background_task=Mock(return_value=True),
        move_to_background=AsyncMock(return_value={"tool": ("backgrounded", job.task_id)}),
    )
    binding = tasks.BackgroundTaskSession(agent, request)
    manager = SimpleNamespace(get_agent_for_session_nowait=Mock(return_value=object()))
    adapter = SimpleNamespace(get_background_task_session=Mock(return_value=binding))
    services = SimpleNamespace(agent_manager=manager, resolve_adapter=lambda _: adapter)
    ctx = SimpleNamespace(request=request, services=services, sink=SimpleNamespace(send_response=AsyncMock()))
    return SimpleNamespace(ctx=ctx, agent=agent, binding=binding, metadata=metadata, job=job,
                           adapter=adapter, pushes=pushes, manager=manager)


async def _send(panel):
    await handlers.handle_background_task(panel.ctx)
    return panel.ctx.sink.send_response.await_args.args[0]


@pytest.mark.asyncio
async def test_read_and_push_are_redacted_and_dont_expose_handles(panel):
    response = await _send(panel)
    assert response.ok, response.payload
    assert set(response.payload) == {"session_id", "agent_id", "run_generation", "tasks"}
    [task] = response.payload["tasks"]
    assert set(task) == {
        "task_id", "tool_name", "label", "command", "status", "started_at", "finished_at",
        "elapsed_ms", "exit_code", "error", "output_excerpt", "truncated",
    }
    assert task["exit_code"] == 3 and task["truncated"] and task["status"] == "failed"
    assert task["finished_at"] == 5000
    for private in ("handle", "privatekey", "secret123", "bob:pass", "privatebearer", "/tmp/", "D:\\"):
        assert private not in str(task)
    callback = panel.agent.set_background_task_state_callback.call_args.args[0]
    for kind in ("candidate", "withdrawn", "task", "removed"):
        callback(SimpleNamespace(kind=kind))
        push = await asyncio.wait_for(panel.pushes.get(), 1)
        assert push["session_id"] == "session-1" and push["metadata"]["user_id"] == "alice"
        wire = build_server_push_wire(push)
        message = MessageHandler._chunk_to_message(parse_agent_server_wire_chunk(wire), wire["session_id"])
        name = message.event_type.value if message.event_type else message.payload["event_type"]
        payload = WebChannel._build_event_payload(message, name)
        if kind in {"candidate", "withdrawn"}:
            assert name == "chat.tool_update"
            assert payload["can_move_to_background"] == (kind == "candidate") and "command" not in payload
        else:
            assert name == "background_task.changed"
            payload = json.loads(payload["content"])
            assert payload == panel.binding.identity()
        assert all(payload.get(k) == v for k, v in panel.binding.identity().items())
        assert not ({"turn_id", "tool_call_id", "task", "task_id", "command", "output_excerpt"} & payload.keys())
        assert "privatekey" not in str(wire) and panel.job.task_id not in str(wire)
    await panel.binding.close()
    panel.agent.set_background_task_state_callback.assert_called_with(None)


@pytest.mark.asyncio
async def test_foreground_candidates_restore_the_shortcut_but_never_become_rows(panel, monkeypatch):
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time_ns=lambda: 31_000_000_000))
    panel.job.background_hint_after_ms = 5_000
    panel.agent.list_background_tasks = lambda: SimpleNamespace(tasks=[], candidates=[panel.job])
    snapshot = (await _send(panel)).payload
    assert snapshot == {
        **panel.binding.identity(), "tasks": [],
        "candidates": [{
            "turn_id": "turn", "tool_call_id": "tool", "tool_name": "bash",
            "elapsed_ms": 30_000, "background_hint_after_ms": 5_000,
        }],
    }


@pytest.mark.asyncio
async def test_quoted_paths_and_credentials_are_filtered_before_clipping(panel):
    panel.job.command = r'''python "C:\Users\Some User\private.py" --token "demo-secret"'''
    panel.job.label = panel.job.command[:60]
    panel.job.output_excerpt = """secret = 'demo value' and "/home/admin/test data" """
    snapshot = panel.binding.snapshot()
    for private in ("Some User", "private.py", "demo-secret", "demo value", "/home/", "test data"):
        assert private not in str(snapshot)


@pytest.mark.asyncio
async def test_shell_credential_flags_and_authorization_schemes_are_hidden(panel):
    panel.job.command = 'curl -H "Authorization: Bearer sample-one" -u alice:sample-two https://test.invalid'
    panel.job.label = panel.job.command[:60]
    panel.job.output_excerpt = 'Invoke-RestMethod -Token sample-three -ApiKey sample-four'
    panel.job.error = 'Authorization: Basic sample-five'
    data = panel.binding.snapshot()
    assert "sample-" not in str(data)
    assert "https://test.invalid" in data["tasks"][0]["command"]


@pytest.mark.asyncio
async def test_controls_operate_on_only_the_bound_instance(panel):
    request = panel.ctx.request
    request.params = {**panel.binding.identity(), "task_id": "bg_123"}
    request.req_method = ReqMethod.BACKGROUND_TASK_CANCEL
    assert (await _send(panel)).payload["status"] == "cancelled"
    panel.agent.cancel_background_task.assert_awaited_once_with("bg_123")
    request.req_method = ReqMethod.BACKGROUND_TASK_MOVE
    request.params.update(turn_id="turn", tool_call_ids=["tool"])
    assert (await _send(panel)).payload["results"][0]["task_id"] == "bg_123"
    panel.agent.move_to_background.assert_awaited_once_with("turn", ["tool"])
    request.req_method = ReqMethod.BACKGROUND_TASK_REMOVE
    assert (await _send(panel)).payload == {**panel.binding.identity(), "removed": True}
    panel.agent.remove_background_task.assert_called_once_with("bg_123")


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{}, {"task_id": ""}, {"task_id": " "}, {"task_id": ["bg_123"]}])
async def test_remove_requires_one_task_id(panel, params):
    panel.ctx.request.req_method = ReqMethod.BACKGROUND_TASK_REMOVE
    panel.ctx.request.params = {**panel.binding.identity(), **params}
    response = await _send(panel)
    assert not response.ok and response.payload["code"] == "BAD_REQUEST"
    panel.agent.remove_background_task.assert_not_called()
    panel.agent.cancel_background_task.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["team", "ptc", "auto_harness", "session", "agent", "user", "generation", "channel", "owner"])
@pytest.mark.parametrize("method", [ReqMethod.BACKGROUND_TASK_CANCEL, ReqMethod.BACKGROUND_TASK_REMOVE])
async def test_refuse_foreign_or_stale_control_without_state_leak(panel, mismatch, method):
    request = panel.ctx.request
    request.req_method = method
    request.params = {**panel.binding.identity(), "task_id": "bg_123"}
    if mismatch == "team":
        panel.metadata["mode"] = "team.code.plan"
    elif mismatch in {"ptc", "auto_harness"}:
        panel.metadata["mode"] = mismatch
    elif mismatch == "session":
        request.params["session_id"] = "other"
    elif mismatch == "agent":
        request.params["agent_id"] = "other"
    elif mismatch == "user":
        request.user_id = "bob"
    elif mismatch == "owner":
        panel.binding.user_id = "bob"
    elif mismatch == "generation":
        request.params["run_generation"] -= 1
    else:
        request.channel_id = "tui"
    response = await _send(panel)
    assert not response.ok and set(response.payload) == {"error", "code"}
    panel.agent.cancel_background_task.assert_not_awaited()
    panel.agent.remove_background_task.assert_not_called()
    if mismatch in {"team", "session", "channel", "user"}:
        panel.manager.get_agent_for_session_nowait.assert_not_called()


@pytest.mark.asyncio
async def test_cold_list_has_no_side_effects(panel):
    panel.manager.get_agent_for_session_nowait.return_value = None
    assert (await _send(panel)).payload["tasks"] == []
    panel.adapter.get_background_task_session.assert_not_called()


@pytest.mark.asyncio
async def test_restart_restores_only_finished_and_cold_delete_survives_reopen(panel):
    running = SimpleNamespace(**{**vars(panel.job), "task_id": "running", "status": "running"})
    panel.agent.list_background_tasks().tasks.append(running)
    panel.agent.set_background_task_state_callback.call_args.args[0](SimpleNamespace(kind="task"))
    await panel.binding.close()
    panel.manager.get_agent_for_session_nowait.return_value = None
    panel.agent.list_background_tasks().tasks.clear()
    snapshot = (await _send(panel)).payload
    [row] = snapshot["tasks"]
    assert row["task_id"] == "bg_123" and row["status"] == "failed" and row["exit_code"] == 3
    assert "secret123" not in str(row) and "privatebearer" not in str(row)
    assert snapshot["run_generation"] == 0 and snapshot["agent_id"] == panel.binding.agent_id
    request = panel.ctx.request
    request.req_method = ReqMethod.BACKGROUND_TASK_REMOVE
    request.params = {"agent_id": "foreign", "run_generation": 0, "task_id": "bg_123"}
    assert (await _send(panel)).payload["code"] == "NOT_FOUND"
    request.params["agent_id"] = snapshot["agent_id"]
    assert (await _send(panel)).payload["removed"]
    request.req_method = ReqMethod.BACKGROUND_TASK_LIST
    request.params = {}
    assert (await _send(panel)).payload["tasks"] == []
    panel.adapter.get_background_task_session.assert_not_called()


@pytest.mark.asyncio
async def test_delete_during_pending_save_cannot_be_undone_by_next_completion(panel):
    callback = panel.agent.set_background_task_state_callback.call_args.args[0]
    jobs = panel.agent.list_background_tasks().tasks
    panel.agent.remove_background_task.side_effect = lambda task_id: jobs.pop().task_id == task_id
    callback(SimpleNamespace(kind="task"))
    request = panel.ctx.request
    request.req_method = ReqMethod.BACKGROUND_TASK_REMOVE
    request.params = {**panel.binding.identity(), "task_id": panel.job.task_id}
    assert (await _send(panel)).payload["removed"]
    jobs.append(SimpleNamespace(**{**vars(panel.job), "task_id": "second", "status": "cancelled"}))
    callback(SimpleNamespace(kind="task"))
    await panel.binding.close()
    panel.manager.get_agent_for_session_nowait.return_value = None
    request.req_method = ReqMethod.BACKGROUND_TASK_LIST
    request.params = {}
    assert [t["task_id"] for t in (await _send(panel)).payload["tasks"]] == ["second"]


@pytest.mark.asyncio
async def test_rebuilt_agent_merges_saved_and_live_tasks_and_removes_history_only_row(panel):
    panel.agent.set_background_task_state_callback.call_args.args[0](SimpleNamespace(kind="task"))
    await panel.binding.close()
    jobs = panel.agent.list_background_tasks().tasks
    jobs[:] = [SimpleNamespace(**{**vars(panel.job), "task_id": "new", "status": "completed"})]
    binding = tasks.BackgroundTaskSession(panel.agent, panel.ctx.request)
    panel.adapter.get_background_task_session.return_value = binding
    panel.agent.set_background_task_state_callback.call_args.args[0](SimpleNamespace(kind="task"))
    await asyncio.wait_for(panel.pushes.get(), 1)
    assert sorted(t["task_id"] for t in (await _send(panel)).payload["tasks"]) == ["bg_123", "new"]
    request = panel.ctx.request
    request.req_method = ReqMethod.BACKGROUND_TASK_REMOVE
    request.params = {**binding.identity(), "task_id": "bg_123"}
    panel.agent.remove_background_task.return_value = False
    assert (await _send(panel)).payload["removed"]
    await binding.close()
    panel.manager.get_agent_for_session_nowait.return_value = None
    request.req_method = ReqMethod.BACKGROUND_TASK_LIST
    request.params = {}
    assert [t["task_id"] for t in (await _send(panel)).payload["tasks"]] == ["new"]
