# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.front.router import (
    CONTROL_METHODS,
    MethodRouter,
    is_control_method,
)
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState


def _request(method: ReqMethod, **kwargs) -> AgentRequest:
    return AgentRequest(
        request_id="r1",
        channel_id=kwargs.pop("channel_id", "web"),
        req_method=method,
        params={},
        **kwargs,
    )


def test_control_methods_include_queries_not_session_create() -> None:
    assert ReqMethod.SESSION_LIST.value in CONTROL_METHODS
    assert ReqMethod.SESSION_GET_METADATA.value in CONTROL_METHODS
    assert ReqMethod.PROJECT_LIST.value in CONTROL_METHODS
    assert ReqMethod.CONFIG_GET.value in CONTROL_METHODS
    assert ReqMethod.HISTORY_GET.value in CONTROL_METHODS
    assert ReqMethod.HEALTH_CHECK_GET_CONF.value in CONTROL_METHODS
    # Phase 1 exception to proposal §6.1: create/switch/delete stay on execution.
    assert ReqMethod.SESSION_CREATE.value not in CONTROL_METHODS
    assert ReqMethod.SESSION_SWITCH.value not in CONTROL_METHODS
    assert ReqMethod.SESSION_DELETE.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_CREATE.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_RENAME.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_PIN.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_GIT_COMMIT.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_GIT_PUSH.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_GIT_INIT.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_GIT_STATUS.value not in CONTROL_METHODS
    assert ReqMethod.PROJECT_GIT_DIFF_STATUS.value not in CONTROL_METHODS
    assert ReqMethod.CHAT_SEND.value not in CONTROL_METHODS
    assert ReqMethod.CONFIG_VALIDATE_MODEL.value not in CONTROL_METHODS
    assert ReqMethod.COMMAND_MODEL.value not in CONTROL_METHODS
    assert ReqMethod.SESSION_PLAN_STATUS.value not in CONTROL_METHODS


@pytest.mark.parametrize(
    "method, expected",
    [
        (ReqMethod.SESSION_LIST, True),
        (ReqMethod.CONFIG_GET, True),
        (ReqMethod.HISTORY_GET, True),
        (ReqMethod.HEALTH_CHECK_GET_CONF, True),
        (ReqMethod.SESSION_CREATE, False),
        (ReqMethod.PROJECT_CREATE, False),
        (ReqMethod.PROJECT_GIT_COMMIT, False),
        (ReqMethod.PROJECT_GIT_STATUS, False),
        (ReqMethod.CHAT_SEND, False),
    ],
)
def test_is_control_method(method: ReqMethod, expected: bool) -> None:
    assert is_control_method(_request(method)) is expected


def test_readiness_advances_in_order() -> None:
    readiness = Readiness()
    assert readiness.state is ReadinessState.STARTING
    readiness.mark_transport_ready()
    assert readiness.snapshot()["transport_ready"] is True
    readiness.mark_control_ready()
    assert readiness.snapshot()["control_ready"] is True
    readiness.mark_runtime_warming()
    readiness.mark_agent_ready()
    assert readiness.snapshot()["agent_ready"] is True
    assert ReadinessState.TRANSPORT_READY.value == "TRANSPORT_READY"


@pytest.mark.asyncio
async def test_router_sends_session_create_to_admission() -> None:
    recorded: list[ReqMethod | None] = []

    class _FakeAdmission:
        async def dispatch(self, ws, request, send_lock) -> None:
            _ = ws, send_lock
            recorded.append(request.req_method)

    router = MethodRouter(Readiness(), _FakeAdmission())  # type: ignore[arg-type]
    await router.dispatch(object(), _request(ReqMethod.SESSION_CREATE), object())
    assert recorded == [ReqMethod.SESSION_CREATE]


@pytest.mark.asyncio
async def test_router_sends_project_create_to_admission() -> None:
    recorded: list[ReqMethod | None] = []

    class _FakeAdmission:
        async def dispatch(self, ws, request, send_lock) -> None:
            _ = ws, send_lock
            recorded.append(request.req_method)

    router = MethodRouter(Readiness(), _FakeAdmission())  # type: ignore[arg-type]
    await router.dispatch(object(), _request(ReqMethod.PROJECT_CREATE), object())
    assert recorded == [ReqMethod.PROJECT_CREATE]


@pytest.mark.asyncio
async def test_router_sends_project_git_status_to_admission() -> None:
    recorded: list[ReqMethod | None] = []

    class _FakeAdmission:
        async def dispatch(self, ws, request, send_lock) -> None:
            _ = ws, send_lock
            recorded.append(request.req_method)

    router = MethodRouter(Readiness(), _FakeAdmission())  # type: ignore[arg-type]
    await router.dispatch(object(), _request(ReqMethod.PROJECT_GIT_STATUS), object())
    assert recorded == [ReqMethod.PROJECT_GIT_STATUS]


@pytest.mark.asyncio
async def test_router_sends_tui_config_get_to_admission() -> None:
    recorded: list[tuple[str | None, ReqMethod | None]] = []

    class _FakeAdmission:
        async def dispatch(self, ws, request, send_lock) -> None:
            _ = ws, send_lock
            recorded.append((request.channel_id, request.req_method))

    router = MethodRouter(Readiness(), _FakeAdmission())  # type: ignore[arg-type]
    await router.dispatch(object(), _request(ReqMethod.CONFIG_GET, channel_id="tui"), object())
    assert recorded == [("tui", ReqMethod.CONFIG_GET)]


@pytest.mark.parametrize(
    "channel_id, method",
    [
        ("web", ReqMethod.CONFIG_GET),
        ("tui", ReqMethod.SESSION_LIST),
        ("tui", ReqMethod.LOCALE_GET_CONF),
    ],
)
@pytest.mark.asyncio
async def test_router_keeps_other_config_reads_on_control_plane(
    channel_id: str, method: ReqMethod
) -> None:
    assert is_control_method(_request(method, channel_id=channel_id)) is True


@pytest.mark.asyncio
async def test_tui_config_get_response_carries_tui_contract() -> None:
    """The TUI masks secrets through payload.schema; the Web panel payload has none."""
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    responses: list[object] = []

    class _ExecutionPlaneAdmission:
        async def dispatch(self, ws, request, send_lock) -> None:
            _ = ws, send_lock
            responses.append(await ConfigAdapter().handle(request))

    router = MethodRouter(Readiness(), _ExecutionPlaneAdmission())  # type: ignore[arg-type]
    await router.dispatch(object(), _request(ReqMethod.CONFIG_GET, channel_id="tui"), object())
    assert len(responses) == 1
    response = responses[0]
    assert response.ok is True
    schema = {item["key"]: item for item in response.payload["schema"]}
    assert schema["api_key"]["sensitive"] is True
    assert "auto_recap_enabled" in response.payload


@pytest.mark.asyncio
async def test_admission_rejects_when_runtime_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.01)
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload",
        _send,
    )
    readiness.mark_failed("boot failed")
    await admission.dispatch(object(), _request(ReqMethod.CHAT_SEND), asyncio.Lock())
    assert sent
    assert "RUNTIME_FAILED" in str(sent[0])


@pytest.mark.asyncio
async def test_queue_overflow_reject_does_not_hold_admission_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    send_started = asyncio.Event()
    send_release = asyncio.Event()

    async def _send(ws, payload) -> bool:
        _ = ws
        if payload.get("response_kind") == "e2a.error":
            send_started.set()
            await send_release.wait()
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload",
        _send,
    )

    class _FakeBackend:
        dispatched = 0

        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock
            self.dispatched += 1

        def attach_gateway_connection(self, ws, send_lock) -> None:
            return None

        async def on_gateway_disconnect(self, ws, remote) -> None:
            return None

    readiness = Readiness()
    admission = ExecutionAdmission(readiness, queue_limit=1, wait_seconds=5.0)
    backend = _FakeBackend()
    req = _request(ReqMethod.CHAT_SEND, session_id="queue-overflow-session")

    waiter = asyncio.create_task(admission.dispatch(object(), req, asyncio.Lock()))
    for _ in range(50):
        if admission._waiting == 1:
            break
        await asyncio.sleep(0)
    assert admission._waiting == 1

    rejecter = asyncio.create_task(admission.dispatch(object(), req, asyncio.Lock()))
    await asyncio.wait_for(send_started.wait(), 1.0)

    admission.attach_backend(backend)
    readiness.mark_agent_ready()
    await asyncio.wait_for(waiter, 1.0)
    assert backend.dispatched == 1
    assert admission._waiting == 0

    send_release.set()
    await asyncio.wait_for(rejecter, 1.0)


@pytest.mark.asyncio
async def test_worker_kill_without_execution_facts_settles_admission_interrupted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """无事实强杀窗口：kill 落在受理提交与 runtime 注册之间（实测 ~50ms）时
    worker-owned 事实不存在，清算只能由 Front dispatch finally 完成——受理
    必须结算为 interrupted(execution_not_started) 并推版本化 idle 帧。"""
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", _send)

    class _DeadWorkerBackend:
        # Supervisor EOF 清算把 dispatch future 以 WORKER_CLOSED 结算后，
        # dispatch_parsed_request 正常返回（错误帧已由 Supervisor 发出）。
        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock
            return None

        def attach_gateway_connection(self, ws, send_lock) -> None:
            return None

        async def on_gateway_disconnect(self, ws, remote) -> None:
            return None

    readiness = Readiness()
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(_DeadWorkerBackend())
    readiness.mark_agent_ready()
    sid = "kill-window-session"

    await admission.dispatch(object(), _request(ReqMethod.CHAT_SEND, session_id=sid), asyncio.Lock())

    store = SessionExecutionStateStore()
    projection = store.get(sid)
    assert projection is not None
    assert (projection.state, projection.reason) == ("interrupted", "execution_not_started")
    assert projection.is_processing is False and projection.has_unfinished is False

    status_frames = [w for w in sent if w.get("body", {}).get("event_type") == "chat.processing_status"]
    # 受理 busy 帧 + 结算 idle 帧 + finally 里 committed_projection_publish
    # 对同 revision 的幂等重发（客户端单调门下无害）。
    assert len(status_frames) == 3
    assert status_frames[0]["body"]["delta"]["is_processing"] is True
    final = status_frames[-1]
    assert final["body"]["delta"]["is_processing"] is False
    assert final["body"]["delta"]["runtime_state_revision"] == projection.revision
    assert final["session_id"] == sid
    # 帧都在回放窗口：即使投递失败，恢复查询也能补发
    replayed = admission._state_replay.replay(sid)
    assert [w["body"]["delta"]["runtime_state_revision"] for w in replayed] == [1, projection.revision, projection.revision]


def test_front_module_import_does_not_load_runtime() -> None:
    """Importing Front in a clean interpreter must not load OpenJiuwen or AgentWS."""
    import subprocess

    script = r"""
import os
import sys
os.environ["JIUWENSWARM_RUNTIME_WORKSPACE_READY"] = "1"
forbidden = (
    "openjiuwen",
    "jiuwenswarm.server.agent_ws_server",
    "agent_gateway.channel_manager.web.app_web_handlers",
    "jiuwenswarm.agents.harness",
    "jiuwenswarm.common.config",
    "jiuwenswarm.server.runtime.gateway_adapter",
    "jiuwenswarm.server.runtime.a2ui",
)
import jiuwenswarm.server.app_agentserver  # noqa: F401
hits = [
    name for name in sys.modules
    if name in forbidden or any(
        name == prefix or name.startswith(prefix + ".") for prefix in forbidden
    )
]
if hits:
    raise SystemExit("unexpected modules after app_agentserver: " + ",".join(sorted(hits)[:20]))
import jiuwenswarm.server.front.server  # noqa: F401
hits = [
    name for name in sys.modules
    if name in forbidden or any(
        name == prefix or name.startswith(prefix + ".") for prefix in forbidden
    )
]
if hits:
    raise SystemExit("unexpected modules after front.server: " + ",".join(sorted(hits)[:20]))
import jiuwenswarm.server.control.config_service  # noqa: F401
import jiuwenswarm.server.control.session_service  # noqa: F401
import jiuwenswarm.server.control.project_service  # noqa: F401
hits = [
    name for name in sys.modules
    if name in forbidden or any(
        name == prefix or name.startswith(prefix + ".") for prefix in forbidden
    )
]
if hits:
    raise SystemExit("unexpected modules after control services: " + ",".join(sorted(hits)[:20]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


class _HoldCloseWs:
    def __init__(self, name: str, close_gate: asyncio.Event) -> None:
        self.remote_address = name
        self._close_gate = close_gate
        self._started = False

    def __aiter__(self) -> "_HoldCloseWs":
        return self

    async def __anext__(self) -> str:
        if not self._started:
            self._started = True
            await self._close_gate.wait()
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_stale_disconnect_does_not_clear_newer_gateway_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _send(ws, payload) -> bool:
        _ = ws, payload
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.connection.send_wire_payload",
        _send,
    )
    from jiuwenswarm.server.front.admission import ExecutionAdmission
    from jiuwenswarm.server.front.connection import ConnectionHandler
    from jiuwenswarm.server.front.router import MethodRouter

    class _FakeBackend:
        def __init__(self) -> None:
            self.disconnected: list[object] = []

        def attach_gateway_connection(self, ws: object, send_lock: asyncio.Lock) -> None:
            _ = send_lock
            return None

        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock

        async def on_gateway_disconnect(self, ws: object, remote: object) -> None:
            _ = remote
            self.disconnected.append(ws)

    readiness = Readiness()
    admission = ExecutionAdmission(readiness)
    backend = _FakeBackend()
    admission.attach_backend(backend)
    handler = ConnectionHandler(
        readiness,
        MethodRouter(readiness, admission),
        admission,
    )
    close_a = asyncio.Event()
    close_b = asyncio.Event()
    ws_a = _HoldCloseWs("A", close_a)
    ws_b = _HoldCloseWs("B", close_b)

    async def _wait_current(expected: object) -> None:
        for _ in range(50):
            if handler.current_ws is expected:
                return
            await asyncio.sleep(0)
        raise AssertionError(f"current_ws is {handler.current_ws!r}, expected {expected!r}")

    task_a = asyncio.create_task(handler(ws_a))
    await _wait_current(ws_a)

    task_b = asyncio.create_task(handler(ws_b))
    await _wait_current(ws_b)

    close_a.set()
    await task_a
    assert handler.current_ws is ws_b
    assert handler.current_send_lock is not None
    assert backend.disconnected == []

    close_b.set()
    await task_b
    assert handler.current_ws is None
    assert backend.disconnected == [ws_b]


class _RecordingPushBackend:
    def __init__(self) -> None:
        self.attached: list[object] = []
        self.disconnected: list[object] = []

    def attach_gateway_connection(self, ws: object, send_lock: asyncio.Lock) -> None:
        _ = send_lock
        self.attached.append(ws)

    async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
        _ = ws, request, send_lock

    async def on_gateway_disconnect(self, ws: object, remote: object) -> None:
        _ = remote
        self.disconnected.append(ws)


def _push_handler(monkeypatch: pytest.MonkeyPatch, backend: _RecordingPushBackend):
    async def _send(ws, payload) -> bool:
        _ = ws, payload
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.connection.send_wire_payload",
        _send,
    )
    from jiuwenswarm.server.front.connection import ConnectionHandler
    from jiuwenswarm.server.front.event_forwarder import EventForwarder

    readiness = Readiness()
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(backend)
    forwarder = EventForwarder()
    handler = ConnectionHandler(
        readiness,
        MethodRouter(readiness, admission),
        admission,
        forwarder=forwarder,
    )
    return handler, forwarder


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_rpc_connection_never_takes_or_clears_push_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.front.protocol import (
        CONNECTION_ROLE_HEADER,
        CONNECTION_ROLE_RPC,
    )

    backend = _RecordingPushBackend()
    handler, forwarder = _push_handler(monkeypatch, backend)
    close_gw = asyncio.Event()
    close_rpc = asyncio.Event()
    gateway = _HoldCloseWs("gateway", close_gw)
    rpc = _HoldCloseWs("rpc", close_rpc)
    rpc.request_headers = {CONNECTION_ROLE_HEADER: CONNECTION_ROLE_RPC}

    task_gw = asyncio.create_task(handler(gateway))
    await _settle()
    task_rpc = asyncio.create_task(handler(rpc))
    await _settle()
    assert handler.current_ws is gateway
    assert forwarder.current_ws is gateway

    close_rpc.set()
    await task_rpc
    assert handler.current_ws is gateway
    assert forwarder.current_ws is gateway
    assert backend.attached == [gateway]
    assert backend.disconnected == []

    close_gw.set()
    await task_gw
    assert backend.disconnected == [gateway]


@pytest.mark.asyncio
async def test_short_connection_close_hands_push_slot_back_to_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _RecordingPushBackend()
    handler, forwarder = _push_handler(monkeypatch, backend)
    close_gw = asyncio.Event()
    close_short = asyncio.Event()
    gateway = _HoldCloseWs("gateway", close_gw)
    short = _HoldCloseWs("short", close_short)

    task_gw = asyncio.create_task(handler(gateway))
    await _settle()
    task_short = asyncio.create_task(handler(short))
    await _settle()
    assert handler.current_ws is short

    close_short.set()
    await task_short
    assert handler.current_ws is gateway
    assert forwarder.current_ws is gateway
    assert backend.attached == [gateway, short, gateway]
    assert backend.disconnected == []

    close_gw.set()
    await task_gw
    assert handler.current_ws is None
    assert forwarder.current_ws is None
    assert backend.disconnected == [gateway]


def test_connection_role_reads_legacy_and_new_handshake_headers() -> None:
    from types import SimpleNamespace

    from jiuwenswarm.server.front.connection import connection_role
    from jiuwenswarm.server.front.protocol import CONNECTION_ROLE_HEADER

    legacy = SimpleNamespace(request_headers={CONNECTION_ROLE_HEADER: " RPC "})
    modern = SimpleNamespace(
        request=SimpleNamespace(headers={CONNECTION_ROLE_HEADER: "rpc"}),
    )
    assert connection_role(legacy) == "rpc"
    assert connection_role(modern) == "rpc"
    assert connection_role(SimpleNamespace()) == ""


@pytest.mark.asyncio
async def test_skill_rpc_client_declares_rpc_connection_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    import websockets.legacy.client as legacy_client

    from jiuwenswarm.server.front.protocol import (
        CONNECTION_ROLE_HEADER,
        CONNECTION_ROLE_RPC,
    )
    from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
        _AgentServerSkillWsClient,
    )

    captured: dict[str, object] = {}

    class _AckWs:
        async def recv(self) -> str:
            return json.dumps({"type": "event", "event": "connection.ack"})

        async def close(self) -> None:
            return None

    async def _connect(uri: str, **kwargs: object) -> _AckWs:
        captured["uri"] = uri
        captured.update(kwargs)
        return _AckWs()

    monkeypatch.setattr(legacy_client, "connect", _connect)
    client = _AgentServerSkillWsClient()
    await client.connect("ws://127.0.0.1:18092")
    await client.disconnect()

    assert (CONNECTION_ROLE_HEADER, CONNECTION_ROLE_RPC) in list(captured["extra_headers"])


def _history_stream_request(**params) -> AgentRequest:
    return AgentRequest(
        request_id="req-hist",
        channel_id="web",
        req_method=ReqMethod.HISTORY_GET,
        params=params,
        is_stream=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    {"cursor": None, "limit": 1},
    {"page_idx": 1},
    {"cursor": None, "limit": 1, "subagent_id": "child"},
])
async def test_front_history_restores_durable_usage_without_usage_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    query: dict,
) -> None:
    from e2a.wire_codec import parse_agent_server_wire_chunk
    from jiuwenswarm.server.front import router as router_module
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.server.runtime.session.session_token_usage import SessionTokenUsageLedger

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    session_id = "history-usage-restore"
    session_dir = tmp_path / session_id
    session_dir.mkdir()
    (session_dir / "history.jsonl").write_text(
        json.dumps({"id": "m1", "role": "user", "content": "hello"}) + "\n",
        encoding="utf-8",
    )
    ledger = SessionTokenUsageLedger(session_dir, session_id)
    ledger.record("main-call", "main", 1234, 500)
    ledger.record("child-call", "others", 200, 50)

    router_module._load_history_service()
    monkeypatch.setattr(router_module, "_LOAD_HISTORY_TODO_SNAPSHOT", lambda _session_id: [])
    payloads: list[dict] = []

    async def send(raw: str) -> None:
        payloads.append(parse_agent_server_wire_chunk(json.loads(raw)).payload)

    router = MethodRouter(Readiness(), ExecutionAdmission(Readiness()))
    await router.dispatch(
        SimpleNamespace(send=send),
        _history_stream_request(session_id=session_id, **query),
        asyncio.Lock(),
    )

    done = payloads[-1]
    assert done["event_type"] == "history.message"
    assert done["status"] == "done"
    if query.get("subagent_id"):
        assert "session_usage" not in done
    else:
        assert done["session_usage"] == {
            "schema_version": 1,
            "revision": 2,
            "session_id": session_id,
            "main": {
                "input_tokens": 1234, "output_tokens": 500,
                "input_calls": 1, "output_calls": 1, "calls_total": 1,
            },
            "others": {
                "input_tokens": 200, "output_tokens": 50,
                "input_calls": 1, "output_calls": 1, "calls_total": 1,
            },
        }


@pytest.mark.asyncio
async def test_history_stream_accepts_web_cursor_protocol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_chunk",
        lambda chunk, *, response_id, sequence: {
            "response_id": response_id,
            "sequence": sequence,
            "payload": chunk.payload,
            "is_complete": chunk.is_complete,
        },
    )
    from jiuwenswarm.server.front.router import MethodRouter, _load_control_services

    _load_control_services()
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router._LOAD_HISTORY_QUERY",
        lambda _params: {
            "messages": [{"id": "m1", "role": "user", "content": "hi"}],
            "next_cursor": None,
            "has_more": False,
            "snapshot_id": "snap-1",
            "snapshot_end": 42,
        },
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router._LOAD_HISTORY_TODO_SNAPSHOT",
        lambda _session_id: [{"id": "t1", "content": "todo", "activeForm": "todo", "status": "pending"}],
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router._STREAM_HISTORY_RECORDS",
        lambda messages, *, use_split: messages,
    )

    router = MethodRouter(Readiness(), ExecutionAdmission(Readiness()))
    await router.dispatch(
        object(),
        _history_stream_request(session_id="web_abc", cursor=None, limit=50),
        asyncio.Lock(),
    )

    payloads = [item["payload"] for item in sent]
    event_types = [payload.get("event_type") for payload in payloads]
    assert "chat.error" not in event_types
    assert payloads[0]["event_type"] == "history.message"
    assert payloads[0]["message"]["content"] == "hi"
    assert payloads[0]["cursor"] is None
    assert payloads[0]["has_more"] is False
    assert payloads[0]["snapshot_id"] == "snap-1"
    assert "todo.updated" in event_types
    assert payloads[-1]["status"] == "done"
    assert payloads[-1]["event_type"] == "history.message"


@pytest.mark.asyncio
async def test_history_stream_treats_empty_cursor_as_first_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.control.history_service import InvalidHistoryCursor

    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_chunk",
        lambda chunk, *, response_id, sequence: {
            "response_id": response_id,
            "sequence": sequence,
            "payload": chunk.payload,
            "is_complete": chunk.is_complete,
        },
    )
    from jiuwenswarm.server.front.router import MethodRouter, _load_control_services

    _load_control_services()

    def _load(params):
        if params.get("cursor") == "":
            raise InvalidHistoryCursor("history cursor must be a non-empty string")
        return {
            "messages": [{"id": "m1", "role": "user", "content": "hi"}],
            "next_cursor": None,
            "has_more": False,
            "snapshot_id": "snap-1",
            "snapshot_end": 42,
        }

    monkeypatch.setattr("jiuwenswarm.server.front.router._LOAD_HISTORY_QUERY", _load)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router._STREAM_HISTORY_RECORDS",
        lambda messages, *, use_split: messages,
    )

    router = MethodRouter(Readiness(), ExecutionAdmission(Readiness()))
    await router.dispatch(
        object(),
        _history_stream_request(session_id="web_abc", cursor="", limit=50),
        asyncio.Lock(),
    )

    payloads = [item["payload"] for item in sent]
    assert "chat.error" not in [payload.get("event_type") for payload in payloads]
    assert payloads[0]["event_type"] == "history.message"
    assert payloads[0]["message"]["content"] == "hi"


@pytest.mark.asyncio
async def test_history_stream_treats_limit_only_as_first_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_chunk",
        lambda chunk, *, response_id, sequence: {
            "response_id": response_id,
            "sequence": sequence,
            "payload": chunk.payload,
            "is_complete": chunk.is_complete,
        },
    )
    from jiuwenswarm.server.front.router import MethodRouter, _load_control_services

    _load_control_services()

    def _load(params):
        assert params.get("cursor", "missing") is None
        return {
            "messages": [{"id": "m1", "role": "user", "content": "hi"}],
            "next_cursor": None,
            "has_more": False,
            "snapshot_id": "snap-1",
            "snapshot_end": 42,
        }

    monkeypatch.setattr("jiuwenswarm.server.front.router._LOAD_HISTORY_QUERY", _load)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router._STREAM_HISTORY_RECORDS",
        lambda messages, *, use_split: messages,
    )

    router = MethodRouter(Readiness(), ExecutionAdmission(Readiness()))
    await router.dispatch(
        object(),
        _history_stream_request(session_id="web_abc", limit=50),
        asyncio.Lock(),
    )

    payloads = [item["payload"] for item in sent]
    assert "chat.error" not in [payload.get("event_type") for payload in payloads]
    assert payloads[0]["event_type"] == "history.message"
    assert payloads[0]["message"]["content"] == "hi"
    assert payloads[0]["cursor"] is None


@pytest.mark.asyncio
async def test_history_stream_reports_invalid_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.control.history_service import InvalidHistoryCursor
    from jiuwenswarm.server.front.router import MethodRouter, _load_control_services

    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_chunk",
        lambda chunk, *, response_id, sequence: {
            "response_id": response_id,
            "sequence": sequence,
            "payload": chunk.payload,
            "is_complete": chunk.is_complete,
        },
    )
    _load_control_services()

    def _raise(_params):
        raise InvalidHistoryCursor("history cursor must be null or a string")

    monkeypatch.setattr("jiuwenswarm.server.front.router._LOAD_HISTORY_QUERY", _raise)
    router = MethodRouter(Readiness(), ExecutionAdmission(Readiness()))
    await router.dispatch(
        object(),
        _history_stream_request(session_id="web_abc", cursor=123, limit=50),
        asyncio.Lock(),
    )

    assert len(sent) == 1
    assert sent[0]["payload"]["event_type"] == "history.message"
    assert sent[0]["payload"]["status"] == "error"
    assert sent[0]["payload"]["code"] == "INVALID_HISTORY_CURSOR"


class _EmptyWs:
    remote_address = "test"

    def __aiter__(self) -> "_EmptyWs":
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_handshake_ack_completes_while_runtime_thread_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    sent: list[tuple[float, dict]] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append((time.monotonic(), payload))
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.connection.send_wire_payload", _send)
    from jiuwenswarm.server.front.connection import ConnectionHandler

    readiness = Readiness()
    readiness.mark_transport_ready()
    readiness.mark_control_ready()
    readiness.mark_runtime_warming()
    handler = ConnectionHandler(
        readiness,
        MethodRouter(readiness, ExecutionAdmission(readiness)),
        ExecutionAdmission(readiness),
    )

    async def _block() -> None:
        await asyncio.to_thread(time.sleep, 1.0)

    t0 = time.monotonic()
    await asyncio.gather(handler(_EmptyWs()), _block())
    assert sent
    ack = sent[0][1]
    assert ack["event"] == "connection.ack"
    assert ack["payload"]["status"] == "ready"
    assert ack["payload"]["readiness"] == "RUNTIME_WARMING"
    assert sent[0][0] - t0 < 0.3


@pytest.mark.asyncio
async def test_health_returns_warming_without_runtime_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_response",
        lambda response, *, response_id: {
            "response_id": response_id,
            "payload": response.payload,
            "ok": response.ok,
        },
    )
    readiness = Readiness()
    readiness.mark_transport_ready()
    readiness.mark_control_ready()
    readiness.mark_runtime_warming()
    router = MethodRouter(readiness, ExecutionAdmission(readiness))
    await router.dispatch(
        object(),
        _request(ReqMethod.HEALTH_CHECK_GET_CONF),
        asyncio.Lock(),
    )
    assert sent
    payload = sent[0]["payload"]
    assert payload["state"] == "RUNTIME_WARMING"
    assert payload["ok"] is True
    assert payload["agent_ready"] is False
    assert payload["control_ready"] is True
    assert payload["capabilities"]["execution"] is False


@pytest.mark.asyncio
async def test_health_returns_failed_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_response",
        lambda response, *, response_id: {
            "response_id": response_id,
            "payload": response.payload,
            "ok": response.ok,
        },
    )
    readiness = Readiness()
    readiness.mark_failed("openjiuwen import failed")
    router = MethodRouter(readiness, ExecutionAdmission(readiness))
    await router.dispatch(
        object(),
        _request(ReqMethod.HEALTH_CHECK_GET_CONF),
        asyncio.Lock(),
    )
    payload = sent[0]["payload"]
    assert payload["state"] == "FAILED"
    assert payload["failed"] is True
    assert payload["failed_reason"] == "openjiuwen import failed"
    assert payload["last_error"] == "openjiuwen import failed"
    assert payload["retrying"] is False
    assert payload["agent_ready"] is False


def test_warmup_retry_stays_warming_not_failed() -> None:
    readiness = Readiness()
    readiness.mark_runtime_warming()
    readiness.note_warmup_retry("checkpointer down")
    snap = readiness.snapshot()
    assert snap["state"] == "RUNTIME_WARMING"
    assert snap["failed"] is False
    assert snap["failed_reason"] is None
    assert snap["retrying"] is True
    assert snap["last_error"] == "checkpointer down"
    assert snap["agent_ready"] is False
    assert snap["control_ready"] is True


@pytest.mark.asyncio
async def test_warmup_retry_does_not_release_wait_agent_ready() -> None:
    readiness = Readiness()
    readiness.mark_runtime_warming()
    readiness.note_warmup_retry("boom")
    assert await readiness.wait_agent_ready(timeout=0.05) is False
    readiness.mark_agent_ready()
    assert await readiness.wait_agent_ready(timeout=0.05) is True
    snap = readiness.snapshot()
    assert snap["retrying"] is False
    assert snap["last_error"] is None
    assert snap["state"] == "AGENT_READY"


@pytest.mark.asyncio
async def test_health_returns_warmup_retry_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.router.send_wire_payload", _send)
    monkeypatch.setattr(
        "jiuwenswarm.server.front.router.encode_response",
        lambda response, *, response_id: {
            "response_id": response_id,
            "payload": response.payload,
            "ok": response.ok,
        },
    )
    readiness = Readiness()
    readiness.mark_transport_ready()
    readiness.mark_control_ready()
    readiness.mark_runtime_warming()
    readiness.note_warmup_retry("openjiuwen import failed")
    router = MethodRouter(readiness, ExecutionAdmission(readiness))
    await router.dispatch(
        object(),
        _request(ReqMethod.HEALTH_CHECK_GET_CONF),
        asyncio.Lock(),
    )
    payload = sent[0]["payload"]
    assert payload["state"] == "RUNTIME_WARMING"
    assert payload["failed"] is False
    assert payload["retrying"] is True
    assert payload["last_error"] == "openjiuwen import failed"
    assert payload["control_ready"] is True
    assert payload["agent_ready"] is False


def test_attach_backend_does_not_mark_agent_ready() -> None:
    class _FakeBackend:
        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock

        def attach_gateway_connection(self, ws, send_lock) -> None:
            return None

        async def on_gateway_disconnect(self, ws, remote) -> None:
            return None

    readiness = Readiness()
    readiness.mark_runtime_warming()
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(_FakeBackend())
    assert readiness.state is ReadinessState.RUNTIME_WARMING
    assert readiness.snapshot()["agent_ready"] is False


@pytest.mark.asyncio
async def test_backend_rejects_before_runtime_claim_settles_admission(monkeypatch, tmp_path) -> None:
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore
    from jiuwenswarm.server.runtime.session import lifecycle

    class _RejectingBackend:
        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock

    sent = []

    async def capture(ws, wire):
        _ = ws
        sent.append(wire)
        return True

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", capture)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    readiness.mark_agent_ready()
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(_RejectingBackend())
    request = _request(ReqMethod.CHAT_SEND)
    request.session_id = "sess-1"

    await admission.dispatch(object(), request, asyncio.Lock())

    projection = SessionExecutionStateStore().get("sess-1")
    assert projection is not None
    assert projection.state == "interrupted"
    assert projection.is_processing is False
    assert sent[0]["body"]["delta"]["is_processing"] is True
    assert sent[0]["metadata"]["runtime_state_revision"] < projection.revision
    assert sent[-1]["metadata"]["runtime_state_revision"] == projection.revision
    assert sent[-1]["body"]["delta"]["is_processing"] is False


@pytest.mark.asyncio
async def test_admission_retries_transient_windows_replace_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    class _AcceptingBackend:
        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            _ = ws, request, send_lock

    sent: list[object] = []

    async def capture(ws, wire):
        _ = ws
        sent.append(wire)
        return True

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", capture)
    with lifecycle.resource_lock("session", "replace-session"):
        lifecycle.save_locked("session", "replace-session", {"execution_state": {"executions": {}}})

    target = lifecycle.resource_path("session", "replace-session")
    original_replace = lifecycle.os.replace
    attempts = 0

    def flaky_replace(source, destination):
        nonlocal attempts
        if Path(destination) == target and attempts == 0:
            attempts += 1
            error = PermissionError(13, "Access is denied", str(destination))
            error.winerror = 5
            raise error
        return original_replace(source, destination)

    # Simulate Windows only inside lifecycle; pathlib must keep the host OS.
    from unittest.mock import Mock

    windows_os = Mock(wraps=lifecycle.os)
    windows_os.name = "nt"
    windows_os.replace = flaky_replace
    monkeypatch.setattr(lifecycle, "os", windows_os)
    readiness = Readiness()
    readiness.mark_agent_ready()
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(_AcceptingBackend())
    request = _request(ReqMethod.CHAT_SEND, session_id="replace-session")

    await admission.dispatch(object(), request, asyncio.Lock())

    assert attempts == 1
    assert "STATE_UNAVAILABLE" not in " ".join(map(str, sent))


@pytest.mark.asyncio
async def test_drain_rejects_new_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", _send)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    admission = ExecutionAdmission(readiness)
    readiness.mark_draining()
    await admission.dispatch(object(), _request(ReqMethod.CHAT_SEND), asyncio.Lock())
    assert "RUNTIME_DRAINING" in str(sent[0])


def test_connection_ack_failed_is_not_status_ready() -> None:
    from jiuwenswarm.server.front.protocol import connection_ack_frame

    frame = connection_ack_frame(readiness_state="FAILED")
    assert frame["payload"]["status"] == "failed"
    assert frame["payload"]["readiness"] == "FAILED"


def test_readiness_order_does_not_skip_warming() -> None:
    readiness = Readiness()
    readiness.mark_transport_ready()
    readiness.mark_control_ready()
    readiness.mark_runtime_warming()
    assert readiness.state is ReadinessState.RUNTIME_WARMING
    readiness.mark_agent_ready()
    assert readiness.state is ReadinessState.AGENT_READY


def test_runtime_start_defaults_to_no_transport_bind() -> None:
    import inspect
    from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost

    # Runtime bootstrap constructs this execution owner; the legacy WebSocket
    # adapter has its own transport override and is not the Worker entrypoint.
    signature = inspect.signature(WorkerExecutionHost.start)
    assert signature.parameters["bind_transport"].default is False


@pytest.mark.asyncio
async def test_runtime_construct_is_off_front_process(
    monkeypatch, worker_callback_framework, clean_extension_registry,
) -> None:
    import threading
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.server.worker import execution_host, runtime_backend, runtime_bootstrap
    from jiuwenswarm.server.worker.telemetry import StartupTelemetry

    root = Path(__file__).resolve().parents[3]
    front = (root / "jiuwenswarm/server/app_agentserver.py").read_text(encoding="utf-8")
    assert "AgentWebSocketServer" not in front
    event_loop_thread = threading.get_ident()
    calls = []
    server = SimpleNamespace()

    def construct(**kwargs):
        calls.append((threading.get_ident(), kwargs))
        return server

    monkeypatch.setattr(execution_host, "WorkerExecutionHost", construct)
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", AsyncMock())
    monkeypatch.setattr(runtime_backend, "preload_shared_execution_code", lambda: None)
    owned = AsyncMock()
    result = await runtime_bootstrap.construct_runtime_server(
        "127.0.0.1", 18000, on_constructed=owned, telemetry=StartupTelemetry(),
    )
    assert result is server
    assert calls == [(calls[0][0], {"host": "127.0.0.1", "port": 18000})]
    assert calls[0][0] != event_loop_thread
    owned.assert_awaited_once_with(server)


@pytest.mark.asyncio
async def test_front_listen_marks_control_ready_within_budget() -> None:
    import socket
    import time

    from jiuwenswarm.server.front.server import AgentServerFront

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    front = AgentServerFront(host="127.0.0.1", port=port)
    t0 = time.monotonic()
    await front.start()
    elapsed = time.monotonic() - t0
    try:
        snapshot = front.readiness.snapshot()
        assert elapsed < 0.3
        assert snapshot["transport_ready"] is True
        assert snapshot["control_ready"] is True
        assert snapshot["agent_ready"] is False
    finally:
        await front.stop()


@pytest.mark.asyncio
async def test_chat_cancel_drops_queued_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", _send)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    admission = ExecutionAdmission(readiness, wait_seconds=5.0)
    chat = _request(ReqMethod.CHAT_SEND)
    chat.session_id = "sess-1"
    waiter = asyncio.create_task(admission.dispatch(object(), chat, asyncio.Lock()))
    for _ in range(50):
        if admission._waiting == 1:
            break
        await asyncio.sleep(0)
    assert admission._waiting == 1
    cancel = _request(ReqMethod.CHAT_CANCEL)
    cancel.session_id = "sess-1"
    await admission.dispatch(object(), cancel, asyncio.Lock())
    await asyncio.wait_for(waiter, 1.0)
    joined = " ".join(str(item) for item in sent)
    assert "REQUEST_CANCELLED" in joined
    assert "chat.interrupt_result" in joined
    projection = SessionExecutionStateStore().get("sess-1")
    assert projection is not None and projection.is_processing is False
    assert projection.state == "cancelled"
    assert any(
        isinstance(frame, dict)
        and frame.get("metadata", {}).get("runtime_state_revision") == projection.revision
        and frame.get("body", {}).get("delta", {}).get("is_processing") is False
        for frame in sent
    )


@pytest.mark.asyncio
async def test_queued_stream_emits_runtime_warming(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", _send)
    readiness = Readiness()
    readiness.mark_runtime_warming()
    admission = ExecutionAdmission(readiness, wait_seconds=5.0)
    chat = _request(ReqMethod.CHAT_SEND, is_stream=True)
    chat.session_id = "sess-warm"
    waiter = asyncio.create_task(admission.dispatch(object(), chat, asyncio.Lock()))
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0)
    cancel = _request(ReqMethod.CHAT_CANCEL)
    cancel.session_id = "sess-warm"
    await admission.dispatch(object(), cancel, asyncio.Lock())
    await asyncio.wait_for(waiter, 1.0)
    assert any("runtime.warming" in str(item) for item in sent)


class _RecoveryBackend:
    """Backend stub whose ``recover_from_failed`` mimics RuntimeSupervisor."""

    _MAX_AUTO_ATTEMPTS = 2

    def __init__(self, readiness: Readiness, recovered: bool) -> None:
        self._readiness = readiness
        self._recovered = recovered
        self.recover_calls = 0
        self.auto_recover_calls = 0
        self.dispatched: list[ReqMethod] = []

    @property
    def recovery_budget_exhausted(self) -> bool:
        return self.auto_recover_calls >= self._MAX_AUTO_ATTEMPTS

    async def recover_from_failed(
        self, timeout: float = 90.0, operator_initiated: bool = True
    ) -> bool:
        if not operator_initiated:
            if self.recovery_budget_exhausted:
                return False
            self.auto_recover_calls += 1
        self.recover_calls += 1
        if not self._recovered:
            return False
        self._readiness.mark_recovering("reload requested after runtime failure")
        self._readiness.mark_agent_ready()
        return True

    async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
        _ = ws, send_lock
        self.dispatched.append(request.req_method)


@pytest.mark.asyncio
async def test_admission_reload_recovers_failed_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.05)
    backend = _RecoveryBackend(readiness, recovered=True)
    admission.attach_backend(backend)

    async def _send(ws, payload) -> bool:
        _ = ws
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload", _send
    )
    readiness.mark_failed("boot failed")
    await admission.dispatch(
        object(), _request(ReqMethod.AGENT_RELOAD_CONFIG), asyncio.Lock()
    )
    assert backend.recover_calls == 1
    assert backend.dispatched == [ReqMethod.AGENT_RELOAD_CONFIG]
    assert readiness.state is ReadinessState.AGENT_READY


@pytest.mark.asyncio
async def test_admission_reload_failed_recovery_still_rejects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.05)
    backend = _RecoveryBackend(readiness, recovered=False)
    admission.attach_backend(backend)
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload", _send
    )
    readiness.mark_failed("boot failed")
    await admission.dispatch(
        object(), _request(ReqMethod.AGENT_RELOAD_CONFIG), asyncio.Lock()
    )
    assert backend.recover_calls == 1
    assert sent
    assert "RUNTIME_FAILED" in str(sent[0])
    assert readiness.state is ReadinessState.FAILED


@pytest.mark.asyncio
async def test_admission_work_request_auto_recovers_failed_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-185: a work request must drive the FAILED runtime restart, not just reload."""
    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.05)
    backend = _RecoveryBackend(readiness, recovered=True)
    admission.attach_backend(backend)

    async def _send(ws, payload) -> bool:
        _ = ws
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload", _send
    )
    readiness.mark_failed("worker killed under load")
    chat = _request(ReqMethod.CHAT_SEND)
    chat.session_id = "sess-r185"
    await admission.dispatch(object(), chat, asyncio.Lock())
    assert backend.auto_recover_calls == 1
    assert readiness.state is ReadinessState.AGENT_READY
    assert backend.dispatched == [ReqMethod.CHAT_SEND]


@pytest.mark.asyncio
async def test_admission_auto_recovery_budget_exhausted_rejects_with_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After the per-episode budget, work requests fail fast with a recoverable error."""
    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.05)
    backend = _RecoveryBackend(readiness, recovered=False)
    admission.attach_backend(backend)
    sent: list[object] = []

    async def _send(ws, payload) -> bool:
        _ = ws
        sent.append(payload)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.server.front.admission.send_wire_payload", _send
    )
    readiness.mark_failed("worker keeps crashing")
    for _ in range(2):
        chat = _request(ReqMethod.CHAT_SEND)
        chat.session_id = "sess-r185"
        sent.clear()
        await admission.dispatch(object(), chat, asyncio.Lock())
    assert backend.auto_recover_calls == 2
    assert readiness.state is ReadinessState.FAILED

    # 预算耗尽后的第三次请求：不再调用恢复，快速失败并带恢复指引。
    chat = _request(ReqMethod.CHAT_SEND)
    chat.session_id = "sess-r185"
    sent.clear()
    await admission.dispatch(object(), chat, asyncio.Lock())
    assert backend.auto_recover_calls == 2
    assert "RUNTIME_FAILED" in str(sent[0])
    assert "config reload" in str(sent[0])

    # 运维显式重载不受预算限制，仍可恢复。
    backend._recovered = True
    await admission.dispatch(
        object(), _request(ReqMethod.AGENT_RELOAD_CONFIG), asyncio.Lock()
    )
    assert readiness.state is ReadinessState.AGENT_READY


@pytest.mark.asyncio
async def test_committed_admission_survives_push_failure_and_recovery_reads_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A lost self-produced state frame must not lose the committed state."""
    import json

    from jiuwenswarm.server.execution_state import SessionExecutionStateStore
    from jiuwenswarm.server.runtime.session import lifecycle

    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: tmp_path / "sessions")

    async def _send(ws, payload) -> bool:
        _ = ws
        wire = payload if isinstance(payload, dict) else json.loads(payload)
        if (wire.get("metadata") or {}).get("runtime_state_revision") is not None:
            raise OSError("push window closed")
        delivered.append(wire)
        return True

    monkeypatch.setattr("jiuwenswarm.server.front.admission.send_wire_payload", _send)

    class _FakeBackend:
        async def dispatch_parsed_request(self, ws, request, send_lock) -> None:
            return None

        def attach_gateway_connection(self, ws, send_lock) -> None:
            return None

        async def on_gateway_disconnect(self, ws, remote) -> None:
            return None

    readiness = Readiness()
    admission = ExecutionAdmission(readiness, wait_seconds=0.05)
    admission.attach_backend(_FakeBackend())
    readiness.mark_agent_ready()
    req = _request(ReqMethod.CHAT_SEND, session_id="push-loss-session")
    await admission.dispatch(object(), req, asyncio.Lock())

    projection = SessionExecutionStateStore().get("push-loss-session")
    assert projection is not None and projection.revision >= 2
    assert projection.state == "interrupted" and projection.is_processing is False
    # Both self-produced pushes were lost; the durable projection is what a
    # reconnecting client recovers from the authoritative snapshot.
