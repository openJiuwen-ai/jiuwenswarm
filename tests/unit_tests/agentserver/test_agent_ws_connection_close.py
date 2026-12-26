import asyncio
import json
import logging
import weakref

import pytest
from e2a.gateway_normalize import build_fallback_e2a
from e2a.wire_codec import parse_agent_server_wire_unary
from websockets.exceptions import ConnectionClosed as WebSocketConnectionClosed
from websockets.exceptions import ConnectionClosedError

from jiuwenswarm.agents.harness.common.tools.cron import cron_tools
from jiuwenswarm.common.e2a.request_wire import e2a_from_agent_fields
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_ws_server as agent_ws_server_module
from jiuwenswarm.server.agent_ws_server import AdapterRegistry, AgentWebSocketServer


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))


class ClosedFakeWebSocket:
    remote_address = ("127.0.0.1", 1)

    async def send(self, payload: str) -> None:
        raise ConnectionClosedError(None, None)


class _AgentWsTestHarness(AgentWebSocketServer):
    # 测试实例常用 __new__ 绕过 __init__（不会执行 AgentWebSocketServer.__init__
    # 里的注册表初始化）；提供空注册表，保证 _handle_message 的 Phase 1 适配器
    # 注册表查找可用，未被注册的 method 继续走既有 if/elif 链。
    _adapter_registry = AdapterRegistry()

    async def handle_message_for_test(self, ws, raw: str, send_lock: asyncio.Lock) -> None:
        await self._handle_message(ws, raw, send_lock)


class _FakeInterruptAgent:
    async def process_message(self, request):
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"event_type": "chat.interrupt_result", "success": True},
        )


class _CleanupRecordingAgentManager:
    def __init__(self) -> None:
        self.cleaned: list[tuple[str, str]] = []
        self.agent = _FakeInterruptAgent()

    def get_agent_nowait(self, *_args, **_kwargs):
        return self.agent

    async def get_agent(self, **_kwargs):
        return self.agent

    async def cleanup_session_runtime(self, *, channel_id: str, session_id: str) -> bool:
        self.cleaned.append((channel_id, session_id))
        return True


class _NoCreateCleanupAgentManager:
    def __init__(self) -> None:
        self.cleaned: list[tuple[str, str]] = []

    def get_agent_nowait(self, *_args, **_kwargs):
        return None

    async def get_agent(self, **_kwargs):
        raise AssertionError("client disconnect cancel must not create an agent")

    async def cleanup_session_runtime(self, *, channel_id: str, session_id: str) -> bool:
        self.cleaned.append((channel_id, session_id))
        return False


class _BlockingCleanupAgentManager(_CleanupRecordingAgentManager):
    def __init__(self) -> None:
        super().__init__()
        self.cleanup_started = asyncio.Event()
        self.allow_cleanup = asyncio.Event()

    async def cleanup_session_runtime(self, *, channel_id: str, session_id: str) -> bool:
        self.cleanup_started.set()
        await self.allow_cleanup.wait()
        return await super().cleanup_session_runtime(
            channel_id=channel_id,
            session_id=session_id,
        )


class _FailedCleanupAgentManager(_CleanupRecordingAgentManager):
    async def cleanup_session_runtime(self, *, channel_id: str, session_id: str) -> bool:
        raise RuntimeError("cleanup failed")


class _PinRecordingAgentManager:
    def __init__(self) -> None:
        self.pinned: list[object] = []
        self.unpinned: list[object] = []

    def pin_agent(self, agent: object) -> None:
        self.pinned.append(agent)

    def unpin_agent(self, agent: object) -> None:
        self.unpinned.append(agent)


async def _handle_cancel_cleanup_case(env) -> list[tuple[str, str]]:
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _CleanupRecordingAgentManager()
    server._agent_manager = manager
    server._session_stream_tasks = {}

    await server.handle_message_for_test(
        FakeWebSocket(),
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )
    return manager.cleaned


@pytest.mark.asyncio
async def test_handle_message_treats_no_close_frame_as_disconnect(caplog, monkeypatch) -> None:
    target_logger = logging.getLogger("jiuwenswarm.server.agent_ws_server")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=target_logger.name)
    env = e2a_from_agent_fields(
        request_id="req-closed",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.PROJECT_LIST,
        params={},
        is_stream=False,
        timestamp=0.0,
    )
    try:
        async def raise_closed(*_args, **_kwargs) -> bool:
            raise WebSocketConnectionClosed(None, None)

        server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
        # PROJECT_LIST may be claimed by gateway adapter / try_dispatch before
        # _handle_unary; raise on the earliest dispatch hop so the close path runs.
        monkeypatch.setattr(server, "_dispatch_gateway_adapter_request", raise_closed)
        monkeypatch.setattr(server, "_skips_session_lifecycle_guard", lambda _request: True)
        await server.handle_message_for_test(
            FakeWebSocket(),
            json.dumps(env.to_dict(), ensure_ascii=False),
            asyncio.Lock(),
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert "WebSocket 已关闭，放弃请求回包" in caplog.text
    assert "request_id=req-closed" in caplog.text
    assert "no close frame received or sent" in caplog.text


@pytest.mark.asyncio
async def test_handle_message_ignores_json_error_when_peer_is_closed(caplog) -> None:
    target_logger = logging.getLogger("jiuwenswarm.server.agent_ws_server")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=target_logger.name)
    try:
        await _AgentWsTestHarness.__new__(_AgentWsTestHarness).handle_message_for_test(
            ClosedFakeWebSocket(),
            "not-json",
            asyncio.Lock(),
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert "JSON" in caplog.text


@pytest.mark.asyncio
async def test_handle_message_reports_json_error_when_peer_is_open() -> None:
    ws = FakeWebSocket()
    await _AgentWsTestHarness.__new__(_AgentWsTestHarness).handle_message_for_test(
        ws,
        "not-json",
        asyncio.Lock(),
    )

    assert ws.sent[0]["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["[]", "123", '"x"', "null"])
async def test_handle_message_reports_parse_error_for_non_object_frame(raw: str) -> None:
    """顶层非对象的帧必须回单帧解析错误，而不是在旧载荷分支抛 AttributeError。"""
    ws = FakeWebSocket()
    await _AgentWsTestHarness.__new__(_AgentWsTestHarness).handle_message_for_test(
        ws,
        raw,
        asyncio.Lock(),
    )

    assert len(ws.sent) == 1
    assert ws.sent[0]["status"] == "failed"
    assert ws.sent[0]["response_kind"] == "e2a.error"


@pytest.mark.asyncio
async def test_handle_message_ignores_reject_send_error_when_peer_is_closed(caplog) -> None:
    """未知 method 的拒绝帧发送时若连接已关闭，应静默容忍而非抛 ConnectionClosed。"""
    target_logger = logging.getLogger("jiuwenswarm.server.agent_ws_server")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=target_logger.name)
    frame = json.dumps(
        {"method": "__unsupported_method__", "request_id": "r1", "channel_id": "c1"}
    )
    try:
        await _AgentWsTestHarness.__new__(_AgentWsTestHarness).handle_message_for_test(
            ClosedFakeWebSocket(),
            frame,
            asyncio.Lock(),
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert "method" in caplog.text


@pytest.mark.asyncio
async def test_handle_message_dispatches_registered_gateway_adapter() -> None:
    """Migrated project RPCs must not fall through to generic chat handling."""
    class ProjectListAdapter:
        methods = frozenset({ReqMethod.PROJECT_LIST.value})

        async def handle(self, request):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"projects": [{"project_id": "historical-project"}]},
            )

    registry = AdapterRegistry()
    registry.register(ProjectListAdapter())
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    server._adapter_registry = registry
    ws = FakeWebSocket()
    env = e2a_from_agent_fields(
        request_id="req-project-list",
        channel_id="web",
        session_id="startup",
        req_method=ReqMethod.PROJECT_LIST,
        params={"filter": "all"},
        is_stream=False,
        timestamp=0.0,
    )

    await server.handle_message_for_test(
        ws, json.dumps(env.to_dict(), ensure_ascii=False), asyncio.Lock()
    )

    response = parse_agent_server_wire_unary(ws.sent[0])
    assert response.ok is True
    assert response.payload == {"projects": [{"project_id": "historical-project"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "allowed"),
    [(ReqMethod.CONFIG_GET, True), (ReqMethod.CONFIG_SET, False)],
)
async def test_application_config_read_ignores_archived_session(
    monkeypatch, method, allowed
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    handled = []

    class ConfigAdapter:
        methods = frozenset(
            {ReqMethod.CONFIG_GET.value, ReqMethod.CONFIG_SET.value}
        )

        async def handle(self, request):
            handled.append(request)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"schema": []},
            )

    def reject_archived(_session_id, _project_id):
        raise lifecycle.LifecycleError("SESSION_ARCHIVED", "session is archived")

    monkeypatch.setattr(lifecycle, "guard", reject_archived)
    registry = AdapterRegistry()
    registry.register(ConfigAdapter())
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    server._adapter_registry = registry
    monkeypatch.setattr(
        server, "_skips_session_lifecycle_guard", lambda _request: False
    )
    ws = FakeWebSocket()
    env = e2a_from_agent_fields(
        request_id=f"req-{method.value}",
        channel_id="tui",
        session_id="archived-session",
        req_method=method,
        params={"session_id": "archived-session"},
        is_stream=False,
        timestamp=0.0,
    )

    await server.handle_message_for_test(
        ws, json.dumps(env.to_dict(), ensure_ascii=False), asyncio.Lock()
    )

    response = parse_agent_server_wire_unary(ws.sent[0])
    assert response.ok is allowed
    assert len(handled) == int(allowed)
    if not allowed:
        assert response.payload["code"] == "SESSION_ARCHIVED"


@pytest.mark.asyncio
async def test_handle_message_allows_health_check_without_req_method(monkeypatch) -> None:
    """Health checks omit method and must not hit the RSI prefix guard."""
    handled = []

    async def record(_ws, request, _send_lock) -> None:
        handled.append(request)

    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    monkeypatch.setattr(server, "_handle_unary", record)
    env = e2a_from_agent_fields(
        request_id="healthcheck-regression",
        channel_id="__health_check__",
        session_id="health_check_regression",
        params={"health_check": "HEALTH_CHECK"},
        is_stream=False,
        timestamp=0.0,
    )

    await server.handle_message_for_test(
        FakeWebSocket(), json.dumps(env.to_dict(), ensure_ascii=False), asyncio.Lock()
    )

    assert len(handled) == 1
    assert handled[0].req_method is None
    assert handled[0].session_id == "health_check_regression"


@pytest.mark.asyncio
async def test_handle_message_requires_req_method_enum_for_rsi_dispatch(monkeypatch) -> None:
    """An object with a string ``value`` is not a valid ReqMethod."""
    rsi_handled = []
    unary_handled = []

    class FakeMethod:
        value = "rsi.task.list"

    class StrictMethodServer(_AgentWsTestHarness):
        async def _handle_rsi_request(self, ws, request, send_lock) -> None:
            del ws, request, send_lock
            rsi_handled.append(True)

    async def record_unary(_ws, request, _send_lock) -> None:
        unary_handled.append(request)

    monkeypatch.setattr(
        agent_ws_server_module,
        "e2a_to_agent_request",
        lambda _env: AgentRequest(
            request_id="invalid-method-type",
            channel_id="web",
            req_method=FakeMethod(),
        ),
    )
    server = StrictMethodServer.__new__(StrictMethodServer)
    monkeypatch.setattr(server, "_handle_unary", record_unary)
    env = e2a_from_agent_fields(
        request_id="invalid-method-type",
        channel_id="web",
        req_method=None,
        is_stream=False,
        timestamp=0.0,
    )

    await server.handle_message_for_test(
        FakeWebSocket(), json.dumps(env.to_dict(), ensure_ascii=False), asyncio.Lock()
    )

    assert rsi_handled == []
    assert len(unary_handled) == 1


@pytest.mark.asyncio
async def test_handle_message_resolves_gateway_cron_command_ack(monkeypatch) -> None:
    """Cron callbacks must not fall through to an ordinary chat turn."""
    resolved: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        cron_tools,
        "resolve_gateway_cron_command_ack",
        lambda command_id, result: resolved.append((command_id, result)),
    )
    ws = FakeWebSocket()
    env = e2a_from_agent_fields(
        request_id="cron-command-ack-command-1",
        channel_id="web",
        req_method=ReqMethod.CRON_COMMAND_ACK,
        params={"command_id": "command-1", "data": {"job_id": "job-1"}},
        is_stream=False,
        timestamp=0.0,
    )

    await _AgentWsTestHarness.__new__(_AgentWsTestHarness).handle_message_for_test(
        ws, json.dumps(env.to_dict(), ensure_ascii=False), asyncio.Lock()
    )

    assert resolved == [("command-1", {"data": {"job_id": "job-1"}})]
    response = parse_agent_server_wire_unary(ws.sent[0])
    assert response.ok is True
    assert response.payload == {"status": "ok"}


@pytest.mark.asyncio
async def test_send_push_returns_true_after_writing_to_gateway() -> None:
    server = AgentWebSocketServer.__new__(AgentWebSocketServer)
    server._current_ws = FakeWebSocket()
    server._current_send_lock = asyncio.Lock()

    delivered = await server.send_push(
        {"request_id": "cron-request", "channel_id": "web", "response_kind": "cron"}
    )

    assert delivered is True
    assert len(server._current_ws.sent) == 1


@pytest.mark.asyncio
async def test_disconnect_cancel_cleans_session_runtime_after_cancel() -> None:
    session_id = "sess-exit"
    env = e2a_from_agent_fields(
        request_id="req-disconnect-cancel",
        channel_id="tui",
        session_id=session_id,
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "session_id": session_id,
        },
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"
    agent_ws_server_module._plan_exited_sessions.add(session_id)

    try:
        assert await _handle_cancel_cleanup_case(env) == [("tui", session_id)]
        assert session_id not in agent_ws_server_module._plan_exited_sessions
    finally:
        agent_ws_server_module._plan_exited_sessions.discard(session_id)


@pytest.mark.asyncio
async def test_disconnect_cancel_response_waits_for_runtime_cleanup() -> None:
    session_id = "sess-cleanup-order"
    env = e2a_from_agent_fields(
        request_id="req-cleanup-order",
        channel_id="tui",
        session_id=session_id,
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "session_id": session_id},
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _BlockingCleanupAgentManager()
    server._agent_manager = manager
    server._session_stream_tasks = {}
    ws = FakeWebSocket()

    request_task = asyncio.create_task(
        server.handle_message_for_test(
            ws,
            json.dumps(env.to_dict(), ensure_ascii=False),
            asyncio.Lock(),
        )
    )
    await manager.cleanup_started.wait()

    assert ws.sent == []

    manager.allow_cleanup.set()
    await request_task

    assert manager.cleaned == [("tui", session_id)]
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_disconnect_cancel_response_reports_runtime_cleanup_failure() -> None:
    session_id = "sess-cleanup-failed"
    env = e2a_from_agent_fields(
        request_id="req-cleanup-failed",
        channel_id="tui",
        session_id=session_id,
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "session_id": session_id},
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    server._agent_manager = _FailedCleanupAgentManager()
    server._session_stream_tasks = {}
    ws = FakeWebSocket()

    await server.handle_message_for_test(
        ws,
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )

    assert len(ws.sent) == 1
    response = parse_agent_server_wire_unary(ws.sent[0])
    assert response.ok is False
    assert response.payload == {
        "event_type": "chat.interrupt_result",
        "success": False,
        "error": "session runtime cleanup failed",
    }


def test_session_mode_sync_lock_cache_does_not_retain_idle_sessions() -> None:
    session_id = "sess-weak-lock"
    lock = AgentWebSocketServer._session_mode_sync_lock(session_id)
    lock_ref = weakref.ref(lock)

    assert agent_ws_server_module._session_mode_sync_locks.get(session_id) is lock

    del lock

    assert lock_ref() is None
    assert session_id not in agent_ws_server_module._session_mode_sync_locks


def test_scheduler_agent_pin_moves_with_persistent_owner() -> None:
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _PinRecordingAgentManager()
    first = object()
    second = object()
    server._agent_manager = manager
    server._scheduler_agent = None

    server._set_scheduler_agent(first)
    server._set_scheduler_agent(second)
    server._set_scheduler_agent(second)

    assert manager.pinned == [first, second]
    assert manager.unpinned == [first]
    assert server._scheduler_agent is second


@pytest.mark.asyncio
async def test_disconnect_cancel_does_not_create_agent_when_runtime_missing() -> None:
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _NoCreateCleanupAgentManager()
    server._agent_manager = manager
    server._session_stream_tasks = {}
    ws = FakeWebSocket()
    env = e2a_from_agent_fields(
        request_id="req-disconnect-no-agent",
        channel_id="tui",
        session_id="sess-no-agent",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "session_id": "sess-no-agent"},
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"

    await server.handle_message_for_test(
        ws,
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )

    assert manager.cleaned == [("tui", "sess-no-agent")]
    assert len(ws.sent) == 1


@pytest.mark.asyncio
async def test_disconnect_cancel_cleans_session_runtime_when_cancel_reply_send_fails() -> None:
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _CleanupRecordingAgentManager()
    server._agent_manager = manager
    server._session_stream_tasks = {}
    env = e2a_from_agent_fields(
        request_id="req-disconnect-cancel-send-fails",
        channel_id="tui",
        session_id="sess-send-fails",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "session_id": "sess-send-fails"},
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"

    await server.handle_message_for_test(
        ClosedFakeWebSocket(),
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )

    assert manager.cleaned == [("tui", "sess-send-fails")]


@pytest.mark.asyncio
async def test_disconnect_cancel_cleans_session_runtime_when_stream_task_cleanup_fails() -> None:
    async def failing_stream_task() -> None:
        try:
            await asyncio.sleep(60)
        finally:
            raise RuntimeError("stream cleanup failed")

    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    manager = _CleanupRecordingAgentManager()
    server._agent_manager = manager
    stream_task = asyncio.create_task(failing_stream_task())
    server._session_stream_tasks = {"sess-stream-cleanup-fails": {stream_task: asyncio.Event()}}
    env = e2a_from_agent_fields(
        request_id="req-disconnect-stream-cleanup-fails",
        channel_id="tui",
        session_id="sess-stream-cleanup-fails",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "session_id": "sess-stream-cleanup-fails",
        },
        is_stream=False,
        timestamp=0.0,
    )
    env.channel_context["_jiuwenswarm_cancel_source"] = "client_disconnect"

    await server.handle_message_for_test(
        FakeWebSocket(),
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )

    assert manager.cleaned == [("tui", "sess-stream-cleanup-fails")]
    assert stream_task.done() is True


@pytest.mark.asyncio
async def test_cancel_source_param_does_not_trigger_session_runtime_cleanup() -> None:
    env = e2a_from_agent_fields(
        request_id="req-param-source",
        channel_id="tui",
        session_id="sess-param",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "cancel",
            "session_id": "sess-param",
            "cancel_source": "client_disconnect",
        },
        is_stream=False,
        timestamp=0.0,
    )

    assert await _handle_cancel_cleanup_case(env) == []


@pytest.mark.asyncio
async def test_cancel_source_metadata_does_not_trigger_supplement_runtime_cleanup() -> None:
    env = e2a_from_agent_fields(
        request_id="req-metadata-source",
        channel_id="tui",
        session_id="sess-metadata",
        req_method=ReqMethod.CHAT_CANCEL,
        params={
            "intent": "supplement",
            "session_id": "sess-metadata",
        },
        is_stream=False,
        timestamp=0.0,
        metadata={"_jiuwenswarm_cancel_source": "client_disconnect"},
    )

    assert await _handle_cancel_cleanup_case(env) == []


@pytest.mark.asyncio
async def test_legacy_metadata_cancel_source_does_not_trigger_runtime_cleanup() -> None:
    env = build_fallback_e2a(
        {
            "request_id": "req-legacy-metadata-source",
            "channel_id": "tui",
            "session_id": "sess-legacy-metadata",
            "req_method": ReqMethod.CHAT_CANCEL.value,
            "params": {
                "intent": "cancel",
                "session_id": "sess-legacy-metadata",
            },
            "is_stream": False,
            "timestamp": 0.0,
            "metadata": {"_jiuwenswarm_cancel_source": "client_disconnect"},
        }
    )

    assert await _handle_cancel_cleanup_case(env) == []


@pytest.mark.asyncio
async def test_manual_cancel_keeps_session_runtime() -> None:
    env = e2a_from_agent_fields(
        request_id="req-manual-cancel",
        channel_id="tui",
        session_id="sess-keep",
        req_method=ReqMethod.CHAT_CANCEL,
        params={"intent": "cancel", "session_id": "sess-keep"},
        is_stream=False,
        timestamp=0.0,
    )

    assert await _handle_cancel_cleanup_case(env) == []


@pytest.mark.asyncio
async def test_before_chat_hook_runs_before_auto_team_binding_and_only_once(monkeypatch) -> None:
    server = _AgentWsTestHarness.__new__(_AgentWsTestHarness)
    order: list[str] = []

    async def hook(request) -> None:
        order.append("hook")
        request.params["hook_marker"] = "ready"

    async def bind(request) -> None:
        assert request.params["hook_marker"] == "ready"
        order.append("binding")

    async def unary(_ws, _request, _send_lock) -> None:
        order.append("unary")

    server._trigger_before_chat_request_hook = hook
    server._ensure_auto_team_binding_for_chat = bind
    monkeypatch.setattr(server, "_handle_unary", unary)
    monkeypatch.setattr(server, "_skips_session_lifecycle_guard", lambda _request: True)

    class _ChatRuntimeStub:
        def begin_chat_request(self, *_args, **_kwargs) -> None:
            return None

        def end_chat_request(self, *_args, **_kwargs) -> None:
            return None

    monkeypatch.setattr(server, "_execution_runtime", lambda: _ChatRuntimeStub())
    env = e2a_from_agent_fields(
        request_id="hook-order",
        channel_id="tui",
        session_id="session-1",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "hello", "mode": "agent"},
        is_stream=False,
        timestamp=0.0,
    )

    await server.handle_message_for_test(
        FakeWebSocket(),
        json.dumps(env.to_dict(), ensure_ascii=False),
        asyncio.Lock(),
    )

    assert order == ["hook", "binding", "unary"]
