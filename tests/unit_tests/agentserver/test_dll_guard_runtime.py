# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from contextlib import asynccontextmanager
from contextvars import Context
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common import config
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests
from jiuwenswarm.server.worker.execution_services import ProductionHostServices


@pytest.mark.parametrize("mode", ["dll", "internal", "external"])
def test_dll_mode_does_not_use_the_jiuwenbox_endpoint(monkeypatch, mode):
    sandbox = {
        "enabled": True,
        "startup_mode": mode,
        "type": "jiuwenbox",
        "url": "http://127.0.0.1:57483",
    }
    monkeypatch.setattr(config, "get_config", lambda: {"sandbox": sandbox})
    monkeypatch.setattr(config.sys, "platform", "win32")

    assert config.get_sandbox_startup_mode() == mode
    assert config.is_dll_sandbox_enabled() == (mode == "dll")
    assert config.is_internal_jiuwenbox_startup_enabled() == (mode == "internal")
    assert config.get_sandbox_endpoint()["url"] == ("" if mode == "dll" else sandbox["url"])


def test_dll_guard_uses_the_bound_projectless_workspace(monkeypatch, tmp_path):
    pytest.importorskip("openjiuwen.core.foundation.tool.execution_context")
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from jiuwenswarm.server.runtime import runtime_guard

    internal = tmp_path / "internal" / "projects" / "session"
    workspace = tmp_path / "Documents" / "chat-1"
    task_paths = None
    policy = {"enabled": True, "file_guard": {
        "enabled": True,
        "defaults": {"read": "allow", "write": "ask", "exec": "ask"},
        "workspace": {"read": "allow", "write": "allow", "exec": "ask"},
        "paths": [{"path": str(workspace / "protected.txt"), "write": "deny"}],
    }}
    adapter = SimpleNamespace(
        _parent_session_id="owner",
        _permission_workspace_root=internal,
        _enable_auto_permission=False,
        _instance=SimpleNamespace(invoke=AsyncMock(), stream=AsyncMock()),
        get_session_workspace_paths=lambda session_id: task_paths,
    )
    monkeypatch.setattr(runtime_guard, "validate_guard_platform", lambda: None)
    monkeypatch.setattr(runtime_guard, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_guard, "get_config", lambda: {"permissions": policy})

    manager = runtime_guard.assemble_guarded_agent(adapter, str(internal))
    target = workspace / "work" / "test.txt"
    assert manager.engine().check_file_accesses([(target, "write")]).needs_approval

    task_paths = SimpleNamespace(is_projectless=True, runtime_workspace_root=workspace)
    engine = manager.engine()
    assert engine.check_file_accesses([(target, "write")]).is_allowed
    assert engine.check_file_accesses([(workspace.parent / "chat-2" / "test.txt", "write")]).needs_approval
    assert engine.check_file_accesses([(workspace / "protected.txt", "write")]).is_denied


@pytest.mark.asyncio
async def test_guarded_stream_closes_in_a_different_context_without_leaking_binding():
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from openjiuwen.core.foundation.tool.execution_context import tool_execution_context
    from jiuwenswarm.server.runtime.runtime_guard import _bind_agent

    calls = []

    @asynccontextmanager
    async def tool_execution(**kwargs):
        calls.append(kwargs["tool_name"])
        yield

    def tool(name):
        return tool_execution_context(tool_name=name, inputs={}, session=None, tool_call_id="call")

    async def stream():
        try:
            async with tool("stream"):
                pass
            yield "first"
        finally:
            async with tool("cleanup"):
                pass

    agent = SimpleNamespace(invoke=AsyncMock(), stream=stream)
    _bind_agent(agent, SimpleNamespace(tool_execution=tool_execution))
    chunks = agent.stream()
    assert await anext(chunks) == "first"
    async with tool("outside"):
        pass
    await asyncio.create_task(chunks.aclose(), context=Context())
    assert calls == ["stream", "cleanup"]


@pytest.mark.asyncio
async def test_guarded_stream_cancellation_closes_the_source_in_the_consuming_task():
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from openjiuwen.core.foundation.tool.execution_context import tool_execution_context
    from jiuwenswarm.server.runtime.runtime_guard import _bind_agent

    started = asyncio.Event()
    cleaned = []

    @asynccontextmanager
    async def tool_execution(**kwargs):
        try:
            yield
        finally:
            cleaned.append(asyncio.current_task())

    async def stream():
        yield "first"
        async with tool_execution_context(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
            started.set()
            await asyncio.Future()

    agent = SimpleNamespace(invoke=AsyncMock(), stream=stream)
    _bind_agent(agent, SimpleNamespace(tool_execution=tool_execution))
    chunks = agent.stream()

    async def consume():
        async for _ in chunks:
            pass

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 2)
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer
    assert cleaned == [consumer]


@pytest.mark.asyncio
async def test_rebinding_keeps_a_single_guard_layer_on_the_latest_manager():
    """Repeated assembly must re-wrap the original entry, not stack guard layers.

    Re-init closes the old manager first, then assembles a new one; a stacked
    inner binding would route tools into the closed manager's context.
    """
    pytest.importorskip("openjiuwen.core.foundation.tool.execution_context")
    from openjiuwen.core.foundation.tool.execution_context import tool_execution_context
    from jiuwenswarm.server.runtime.runtime_guard import _bind_agent

    seen = []

    def make_tool_execution(tag):
        @asynccontextmanager
        async def tool_execution(**kwargs):
            seen.append(tag)
            yield

        return tool_execution

    async def invoke():
        async with tool_execution_context(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
            pass

    async def stream():
        async with tool_execution_context(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
            yield "chunk"

    agent = SimpleNamespace(invoke=invoke, stream=stream)
    first = SimpleNamespace(tool_execution=make_tool_execution("first"))
    second = SimpleNamespace(tool_execution=make_tool_execution("second"))
    _bind_agent(agent, first)
    _bind_agent(agent, second)

    await agent.invoke()
    assert seen == ["second"]
    seen.clear()
    assert [chunk async for chunk in agent.stream()] == ["chunk"]
    assert seen == ["second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("components", [[], ["host_guard"], ["file_guard"]])
async def test_dll_guard_honors_always_on_components_with_full_permissions_off(tmp_path, components):
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from agent_shield.intercepts.native_call.dll_guard import RuntimePermissionEngine
    from agent_shield.intercepts.native_call.dll_guard.policy import evaluate_resource

    protected = tmp_path / "protected.txt"
    engine = RuntimePermissionEngine({
        "enabled": False,
        "always_on_components": components,
        "host_guard": {"enabled": True},
        "file_guard": {"enabled": True, "paths": [{"path": str(protected), "write": "deny"}]},
        "net_guard": {"enabled": True, "defaults": "deny"},
    }, workspace_root=tmp_path)
    result = await evaluate_resource(engine, {
        "kind": "program",
        "exe": str(tmp_path / "taskkill.exe"),
        "argv": ["/IM", "python.exe", "/F"],
        "cwd": str(tmp_path),
        "root_command_approved": True,
    }, source_tool="powershell", source_shell="powershell")
    assert result.is_denied == ("host_guard" in components)
    assert engine.check_file_accesses([(protected, "write")]).is_denied == ("file_guard" in components)
    assert engine.check_network_access("https://example.com").is_allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled, custom_archive", [(True, False), (True, True), (False, False)])
async def test_dll_guard_soft_delete_uses_the_current_child_environment(
    monkeypatch, tmp_path, enabled, custom_archive,
):
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from openjiuwen.core.sys_operation.local.process_launcher import get_process_launcher
    from jiuwenswarm.server.runtime import runtime_guard

    workspace = tmp_path / "initial-workspace"
    task_root = tmp_path / "chat-1"
    configured_archive = tmp_path / "recovery"
    permissions = {"soft_delete": {
        "enabled": enabled,
        "archive_dir": str(configured_archive) if custom_archive else "",
    }}
    adapter = SimpleNamespace(
        _parent_session_id="owner",
        _permission_workspace_root=workspace,
        _enable_auto_permission=False,
        _instance=SimpleNamespace(invoke=AsyncMock(), stream=AsyncMock()),
        get_session_workspace_paths=lambda session_id: SimpleNamespace(
            is_projectless=True, runtime_workspace_root=task_root,
        ),
    )
    monkeypatch.setattr(runtime_guard, "validate_guard_platform", lambda: None)
    monkeypatch.setattr(runtime_guard, "is_enterprise", lambda: False)
    monkeypatch.setattr(runtime_guard, "get_config", lambda: {"permissions": permissions})
    monkeypatch.setenv("JIUWENBOX_SOFT_DELETE_ARCHIVE", "parent-archive")
    caller_env = {"jiuwenbox_soft_delete": "1", "LOCAL_ONLY": "preserved"}
    manager = runtime_guard.assemble_guarded_agent(adapter, str(workspace))
    launch = AsyncMock()
    factory = AsyncMock()

    with manager.bind_launcher(launch):
        await get_process_launcher()(factory, "command", env=caller_env)

    expected = {"LOCAL_ONLY": "preserved"}
    if enabled:
        expected["JIUWENBOX_SOFT_DELETE"] = "1"
        expected["JIUWENBOX_SOFT_DELETE_ARCHIVE"] = str(
            configured_archive if custom_archive else task_root / ".trash",
        )
    launch.assert_awaited_once_with(factory, "command", env=expected)
    assert caller_env == {"jiuwenbox_soft_delete": "1", "LOCAL_ONLY": "preserved"}
    assert runtime_guard.os.environ["JIUWENBOX_SOFT_DELETE_ARCHIVE"] == "parent-archive"


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "title", "question"), [
    ("zh", "运行中的命令请求权限", "是否允许此操作？"),
    ("en", "Permission requested by a running command", "Allow this operation?"),
])
async def test_runtime_approval_uses_the_configured_ui_language(monkeypatch, language, title, question):
    pytest.importorskip("openjiuwen.core.foundation.tool.execution_context")
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from jiuwenswarm.server.runtime import runtime_guard

    monkeypatch.setattr(config, "get_config", lambda: {"preferred_language": language})
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime_guard, "send_runtime_push", push)

    await runtime_guard._emit_approval({
        "request_id": "dll-runtime:locale-test",
        "tool_call_id": "tool-call",
        "execution_id": "execution",
        "session_id": "owner",
        "resource": {"kind": "file", "accesses": [["example.txt", "read"]]},
        "reason": None,
        "matched_rule": None,
    }, "web")

    card = push.await_args.args[0]["payload"]["questions"][0]
    assert card["header"] == title
    assert card["question"].startswith(question)


@pytest.mark.asyncio
@pytest.mark.parametrize(("choice", "approved"), [("allow_once", True), ("reject", False)])
@pytest.mark.parametrize("method", [ReqMethod.CHAT_SEND, ReqMethod.CHAT_ANSWER])
async def test_worker_resolves_only_the_matching_runtime_approval(monkeypatch, choice, approved, method):
    pytest.importorskip("openjiuwen.core.foundation.tool.execution_context")
    pytest.importorskip("agent_shield.intercepts.native_call.dll_guard")
    from agent_shield.intercepts.native_call.dll_guard.context import RuntimeGuardContext
    from jiuwenswarm.server.runtime import runtime_guard

    monkeypatch.setattr(config, "get_config", lambda: {"sandbox": {"startup_mode": "dll", "enabled": True}})
    outbound = asyncio.Queue()

    async def push(message):
        await outbound.put(message)
        return True

    monkeypatch.setattr(runtime_guard, "send_runtime_push", push)

    ctx = RuntimeGuardContext("owner", "tool-call", "policy")
    approval = asyncio.create_task(runtime_guard._approvals.request(
        ctx, {"kind": "file", "accesses": [("example.txt", "read")]},
        lambda event: runtime_guard._emit_approval(event, "web"), timeout=5,
    ))
    try:
        card = (await asyncio.wait_for(outbound.get(), 5))["payload"]
        request_id = card["request_id"]
        worker = ExecutionRequests()
        worker.services = ProductionHostServices()
        worker._annotate_model_error = lambda *_: None
        connection = AsyncMock()

        async def send_answer(session_id):
            request = AgentRequest(
                request_id="web-reply", session_id=session_id, channel_id="web",
                req_method=method, is_stream=True,
                params={
                    "request_id": request_id,
                    "source": card["source"],
                    "answers": [{"card_id": card["questions"][0]["card_id"], "selected_options": [choice]}],
                },
            )
            await worker.dispatch_parsed_request(connection, request, asyncio.Lock())
            return json.loads(connection.send.await_args.args[0])

        assert "permission_card_expired" in json.dumps(await send_answer("other"))
        assert not approval.done()
        receipt = await send_answer("owner")
        assert receipt["request_id"] == "web-reply"
        accepted = receipt["body"]["result"]
        assert accepted["event_type"] == "runtime.accepted"
        assert accepted["request_id"] == "web-reply"
        assert (await approval).approved is approved
        assert "permission_card_expired" in json.dumps(await send_answer("owner"))
    finally:
        if not approval.done():
            approval.cancel()
            await asyncio.gather(approval, return_exceptions=True)
