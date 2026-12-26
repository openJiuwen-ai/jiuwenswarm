# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP 入口：默认关闭，路由直调处理函数，不经过 WebSocket 分发。"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

_KV_CACHE_MOD = "openjiuwen.core.kv_cache"
if _KV_CACHE_MOD not in sys.modules:
    try:
        __import__(_KV_CACHE_MOD)
    except ModuleNotFoundError:
        _stub = types.ModuleType(_KV_CACHE_MOD)
        _stub.KVCacheAffinityConfig = type("KVCacheAffinityConfig", (), {})
        sys.modules[_KV_CACHE_MOD] = _stub

import httpx
from fastapi import Request

from jiuwenswarm.common.log_context import NO_SESSION_ID, current_log_session_id
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.agent_http_routes import (
    _context_from_mapping,
    _context_from_runtime,
    _event_frames,
    build_http_app,
)
from jiuwenswarm.server.agent_http_server import resolve_http_server_settings
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.http_chat import handle_http_chat
from jiuwenswarm.server.http_invoke import invoke_stream
from jiuwenswarm.server.transports.http_sink import SSESink, UnaryHTTPSink

_HTTP_DIR = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server"


def test_websocket_door_stays_open_unless_asked() -> None:
    from jiuwenswarm.server.startup_switches import resolve_websocket_enabled

    assert resolve_websocket_enabled(env={}, config_section={}) is True
    assert resolve_websocket_enabled(env={}, config_section={"enabled": False}) is False
    assert (
        resolve_websocket_enabled(
            env={"AGENT_WS_ENABLED": "false"},
            config_section={"enabled": True},
        )
        is False
    )
    assert resolve_websocket_enabled(env={"AGENT_WS_ENABLED": "true"}, config_section={}) is True


@pytest.mark.parametrize(
    ("section", "full_config_error", "env", "expected", "full_config_calls"),
    [
        ({}, False, None, True, 0),
        ({"enabled": "false"}, False, None, False, 1),
        ({"enabled": False}, True, None, True, 1),
        ({"enabled": False}, False, "true", True, None),
    ],
)
def test_websocket_config_preserves_fail_open(
    monkeypatch, section, full_config_error, env, expected, full_config_calls,
) -> None:
    from jiuwenswarm.common import config
    from jiuwenswarm.server.startup_switches import resolve_websocket_enabled, ws_server_config

    monkeypatch.setattr(config, "get_config_without_symphony", lambda: {"ws_server": section})
    full_config = Mock(return_value={"ws_server": section})
    if full_config_error:
        full_config.side_effect = ValueError("Invalid Symphony configuration")
    monkeypatch.setattr(config, "get_config", full_config)
    if env is None:
        monkeypatch.delenv("AGENT_WS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("AGENT_WS_ENABLED", env)

    assert resolve_websocket_enabled(config_section=ws_server_config()) is expected
    if full_config_calls is not None:
        assert full_config.call_count == full_config_calls


def test_websocket_door_off_skips_listen_but_starts_heartbeat() -> None:
    """关 WebSocket 只是不听端口。Runtime/心跳由 Worker 以 bind_transport=False 启动。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    app = (root / "jiuwenswarm/server/app_agentserver.py").read_text(encoding="utf-8")
    worker = (root / "jiuwenswarm/server/worker/lifecycle.py").read_text(encoding="utf-8")
    listen = app.split("if websocket_enabled:", 1)[1].split("else:", 1)[0]
    assert "await front.start()" in listen
    assert "await server.start(bind_transport=False)" in worker
    assert "await start_http_if_enabled(front.router)" in app
    assert "start_http_if_enabled" not in worker
    assert "await ProcessServices(server).start()" not in worker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edition", "mode", "enabled", "should_start", "tls"),
    [
        ("enterprise", "enforce", "false", True, True),
        ("enterprise", "off", "false", False, False),
        ("enterprise", "off", "true", True, False),
        ("personal", "enforce", "true", True, False),
    ],
)
async def test_http_startup_honors_edition_and_mtls(monkeypatch, edition, mode, enabled, should_start, tls):
    from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig
    from jiuwenswarm.server import agent_http_server

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    monkeypatch.setenv("AGENT_HTTP_ENABLED", enabled)
    monkeypatch.setattr(agent_http_server, "_config_section", lambda: {})
    monkeypatch.setattr(agent_http_server, "_running", None)
    link = object()
    load = Mock(return_value=link)
    listener = Mock(return_value=SimpleNamespace(start=AsyncMock()))
    monkeypatch.setattr(LinkMTLSConfig, "from_env", load)
    monkeypatch.setattr(agent_http_server, "AgentHTTPServer", listener)

    app_services = object()
    await agent_http_server.start_http_if_enabled(app_services)
    if should_start:
        assert listener.call_args.args == (app_services,)
        assert listener.call_args.kwargs["link_mtls"] is (link if tls else None)
        listener.return_value.start.assert_awaited_once()
    else:
        listener.assert_not_called()
    if tls:
        load.assert_called_once_with(role="agentserver")
    else:
        load.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("edition", [None, "enterprsie", "enterprise"])
async def test_enforced_http_rejects_bad_edition_or_missing_identity(monkeypatch, tmp_path, edition):
    from jiuwenswarm.common.security.link_mtls import LinkMTLSError
    from jiuwenswarm.server import agent_http_server

    if edition is None:
        monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    else:
        monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_PROFILE", str(tmp_path / "missing.json"))
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "true")
    monkeypatch.setattr(agent_http_server, "_config_section", lambda: {})
    monkeypatch.setattr(agent_http_server, "_running", None)
    listener = Mock()
    monkeypatch.setattr(agent_http_server, "AgentHTTPServer", listener)

    if edition == "enterprise":
        with pytest.raises(LinkMTLSError, match="link identity is not installed"):
            await agent_http_server.start_http_if_enabled(object())
    else:
        with pytest.raises(RuntimeError, match="explicit JIUWENSWARM_EDITION"):
            await agent_http_server.start_http_if_enabled(object())
    listener.assert_not_called()


@pytest.mark.asyncio
async def test_second_door_does_not_start_the_process_again() -> None:
    """进程只启动一次。后调用的那扇门看到已经启动，就不会再拉起运行环境。"""
    from jiuwenswarm.server.process_services import ProcessServices

    ProcessServices.note_stopped()
    ProcessServices._started = True
    try:
        await ProcessServices(object()).start()
        assert ProcessServices.started() is True
    finally:
        ProcessServices.note_stopped()
    assert ProcessServices.started() is False


def test_http_is_off_unless_asked() -> None:
    assert resolve_http_server_settings(env={}, config_section={}) == (
        False,
        "127.0.0.1",
        8766,
    )
    enabled, host, port = resolve_http_server_settings(
        env={"AGENT_HTTP_ENABLED": "true", "AGENT_HTTP_PORT": "9001"},
        config_section={"enabled": False, "host": "0.0.0.0"},
    )
    assert (enabled, host, port) == (True, "0.0.0.0", 9001)


def test_http_modules_do_not_use_the_websocket_dispatch() -> None:
    for name in (
        "agent_http_server.py",
        "agent_http_routes.py",
        "http_chat.py",
        "http_invoke.py",
    ):
        text = (_HTTP_DIR / name).read_text(encoding="utf-8")
        assert "dispatch_parsed_request" not in text
        assert "agent_ws_server" not in text
        if name != "agent_http_routes.py":
            assert "server.dispatch" not in text
    routes_text = (_HTTP_DIR / "agent_http_routes.py").read_text(encoding="utf-8")
    assert "http_rpc" not in routes_text


@pytest.mark.asyncio
async def test_a4p_config_http_round_trip_without_session(monkeypatch, tmp_path) -> None:
    from jiuwenswarm.agents.harness.common.a4p import rpc
    from jiuwenswarm.common import config

    path = tmp_path / "config.yaml"
    path.write_text("a4p:\n  enabled: false\n", encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    # rpc 直接 import get_config；个人版回读/reconfigure 都走 rpc.get_config。
    monkeypatch.setattr(rpc, "get_config", config.get_config_raw)
    monkeypatch.setattr(rpc, "is_enterprise", lambda: False)
    reconfigure = AsyncMock()
    monkeypatch.setattr(rpc, "reconfigure_a4p_runtime", reconfigure)
    transport = httpx.ASGITransport(app=build_http_app(AppServices()))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        route = "/api/v1/a4p/config"
        headers = {"x-channel-id": "web", "x-user-id": "alice"}
        before = await client.get(route, headers=headers)
        update = await client.put(route, headers=headers, json={"enabled": True})
        after = await client.get(route, headers=headers)

    responses = [response.json() for response in (before, update, after)]
    assert all(response["ok"] for response in responses), responses
    assert [response["data"] for response in responses] == [
        {"enabled": False}, {"enabled": True}, {"enabled": True},
    ]
    assert config.get_config_raw()["a4p"]["enabled"] is True
    reconfigure.assert_awaited_once()
    assert "config" in reconfigure.await_args.kwargs


@pytest.mark.asyncio
async def test_agents_list_skips_chat_steps(monkeypatch, caplog) -> None:
    called: list[str] = []

    async def _list(ctx: RequestContext) -> None:
        called.append(current_log_session_id())
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"agents": []},
            )
        )

    def _forbid(*_args, **_kwargs):
        raise AssertionError("列 Agent 不应跑聊天前的步骤")

    monkeypatch.setattr(
        "jiuwenswarm.server.handlers.agents.handle_agents_list",
        _list,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.http_chat.trigger_before_chat_request",
        _forbid,
    )
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with caplog.at_level("INFO"):
            response = await client.post(
                "/api/v1/agents/list",
                headers={"x-session-id": "sess-9"},
                json={"request_id": "req-1", "channel_id": "http", "params": {}},
            )
    assert response.status_code == 200
    assert response.json()["payload"] == {"agents": []}
    # Session binding is asserted via called[]; request-arrived logs may bypass
    # pytest caplog (async handlers / only httpx appears), so do not require them.
    assert called == ["sess-9"]
    assert current_log_session_id() == NO_SESSION_ID


@pytest.mark.asyncio
async def test_chat_route_uses_the_chat_adapter(monkeypatch) -> None:
    seen: list[str] = []

    async def _chat(ctx: RequestContext) -> None:
        seen.append(ctx.request.req_method.value if ctx.request.req_method else "")
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"echo": True},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "request_id": "req-2",
                "session_id": "sess-2",
                "req_method": "chat.send",
                "params": {"query": "你好"},
            },
        )
    assert response.status_code == 200
    assert seen == ["chat.send"]


@pytest.mark.asyncio
async def test_chat_keeps_the_user_id_from_the_body(monkeypatch) -> None:
    """正文里的 user_id 要进请求，和 WebSocket 解析同一条请求时一样。"""
    seen: list[str] = []

    async def _chat(ctx: RequestContext) -> None:
        seen.append(ctx.request.user_id)
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"echo": True},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "request_id": "req-user",
                "session_id": "sess-user",
                "user_id": "  alice  ",
                "params": {"query": "你好"},
            },
        )
    assert response.status_code == 200
    assert seen == ["alice"]


def test_missing_http_request_ids_get_unique_defaults() -> None:
    """带头或正文 id 缺省时，每条请求都要拿到自己的 request_id，不再是常量。"""
    contexts = [
        _context_from_mapping(
            AppServices(),
            {"session_id": "sess-dup", "params": {}},
            req_method=ReqMethod.CHAT_SEND,
            sink=UnaryHTTPSink(),
            is_stream=False,
        )
        for _ in range(2)
    ]
    assert contexts[0].request.channel_id == "http"
    assert contexts[0].request.request_id.startswith("http-")
    assert contexts[1].request.request_id.startswith("http-")
    assert contexts[0].request.request_id != contexts[1].request.request_id

    scopes = [
        _context_from_runtime(
            AppServices(),
            Request({"type": "http", "method": "POST", "headers": []}),
            {},
            req_method=ReqMethod.CHAT_SEND,
            sink=UnaryHTTPSink(),
            is_stream=False,
        )
        for _ in range(2)
    ]
    assert scopes[0].request.request_id.startswith("http-")
    assert scopes[0].request.request_id != scopes[1].request.request_id

    explicit = _context_from_mapping(
        AppServices(),
        {"request_id": "client-1", "params": {}},
        req_method=ReqMethod.CHAT_SEND,
        sink=UnaryHTTPSink(),
        is_stream=False,
    )
    assert explicit.request.request_id == "client-1"


@pytest.mark.asyncio
async def test_overlapping_default_http_chats_register_separate_push_routes(
    monkeypatch,
) -> None:
    """同会话两条不带 id 的并发聊天要能同时在途：请求级 push 路由不再互相撞键。"""
    seen: list[str] = []
    pair = asyncio.Barrier(2)

    async def _inner(ctx: RequestContext) -> None:
        seen.append(ctx.request.request_id)
        # 两条请求都要到达这里才算同时在途；缺省 id 撞键时第二条在登记
        # push 路由那一步就失败，超时让测试快速变红而不是挂死。
        await asyncio.wait_for(pair.wait(), timeout=10)
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"echo": True},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat._handle_http_chat", _inner)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await asyncio.gather(
            client.post(
                "/api/v1/chat",
                json={"session_id": "sess-same", "params": {"query": "a"}},
            ),
            client.post(
                "/api/v1/chat",
                json={"session_id": "sess-same", "params": {"query": "b"}},
            ),
        )
    for response in responses:
        assert response.status_code == 200
        assert response.json()["ok"] is True
    assert len(seen) == 2
    assert seen[0] != seen[1]
    assert all(request_id.startswith("http-") for request_id in seen)


@pytest.mark.asyncio
async def test_archived_session_chat_is_rejected(monkeypatch) -> None:
    """归档中的会话走 HTTP 聊天时，要带回和 WebSocket 相同的拒绝码，并且聊天还没开始。"""
    from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError

    started: list[str] = []

    def _guard(*_args: object, **_kwargs: object) -> None:
        raise LifecycleError("SESSION_ARCHIVED", "session is archived")

    async def _hook(_request: object) -> None:
        started.append("hook")

    monkeypatch.setattr("jiuwenswarm.server.http_chat.guard", _guard)
    monkeypatch.setattr("jiuwenswarm.server.http_chat.trigger_before_chat_request", _hook)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            json={
                "request_id": "req-archived",
                "session_id": "sess-archived",
                "params": {"query": "你好"},
            },
        )
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["payload"]["code"] == "SESSION_ARCHIVED"
    assert started == []


@pytest.mark.asyncio
async def test_oversized_chat_body_is_rejected(monkeypatch) -> None:
    """请求体超过和 WebSocket 相同的上限时，返回 413，聊天不会开始。"""
    monkeypatch.setattr("jiuwenswarm.server.agent_http_routes.AGENT_WS_MAX_MESSAGE_BYTES", 32)
    started: list[str] = []

    async def _chat(_ctx: RequestContext) -> None:
        started.append("chat")

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    body = b'{"request_id":"req-big","params":{"query":"' + (b"x" * 64) + b'"}}'
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/chat",
            content=body,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 413
    assert response.json()["payload"]["code"] == "PAYLOAD_TOO_LARGE"
    assert started == []


@pytest.mark.asyncio
async def test_chunked_body_stops_at_the_limit(monkeypatch) -> None:
    """没有长度头时也按块计数，超过上限就停，不再把剩下的收进来。"""
    from jiuwenswarm.server.agent_http_routes import RequestBodyLimitMiddleware

    monkeypatch.setattr("jiuwenswarm.server.agent_http_routes.AGENT_WS_MAX_MESSAGE_BYTES", 8)
    seen: list[bytes] = []

    async def _app(scope, receive, send) -> None:  # noqa: ANN001
        message = await receive()
        seen.append(message.get("body", b""))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    pending = [
        {"type": "http.request", "body": b"0123", "more_body": True},
        {"type": "http.request", "body": b"456789", "more_body": False},
    ]

    async def _receive():
        return pending.pop(0)

    sent: list[dict] = []

    async def _send(message) -> None:  # noqa: ANN001
        sent.append(message)

    await RequestBodyLimitMiddleware(_app)(
        {"type": "http", "method": "POST", "headers": [], "path": "/api/v1/chat"},
        _receive,
        _send,
    )
    assert seen == []
    assert sent[0]["status"] == 413


@pytest.mark.asyncio
async def test_chat_adapter_runs_prelude_before_the_reply(monkeypatch) -> None:
    order: list[str] = []

    async def _hook(_request) -> None:
        order.append("hook")

    async def _bind(_request) -> None:
        order.append("bind")

    async def _feedback(_request) -> None:
        order.append("feedback")

    async def _unary(ctx: RequestContext) -> None:
        order.append("unary")
        await ctx.sink.send_response(
            AgentResponse(request_id="req-3", channel_id="http", ok=True, payload={})
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.trigger_before_chat_request", _hook)
    monkeypatch.setattr("jiuwenswarm.server.http_chat.ensure_auto_team_binding", _bind)
    monkeypatch.setattr("jiuwenswarm.server.http_chat.try_record_implicit_feedback", _feedback)
    monkeypatch.setattr("jiuwenswarm.server.http_chat.chat_default.handle_unary", _unary)

    class _Runtime:
        def begin_chat_request(self, session_id: str, request_id: str) -> None:
            order.append("begin")

        def end_chat_request(self, session_id: str, request_id: str) -> None:
            order.append("end")

    sink = SSESink()
    ctx = RequestContext(
        request=AgentRequest(
            request_id="req-3",
            channel_id="http",
            session_id="sess-3",
            req_method=ReqMethod.CHAT_SEND,
            params={"query": "你好"},
        ),
        sink=sink,
        connection_id="http",
        services=SimpleNamespace(execution_runtime=lambda: _Runtime()),
    )
    await handle_http_chat(ctx)
    assert order == ["begin", "hook", "bind", "feedback", "unary", "end"]


@pytest.mark.asyncio
async def test_escaped_error_becomes_http_500(monkeypatch) -> None:
    async def _boom(_ctx: RequestContext) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("jiuwenswarm.server.handlers.agents.handle_agents_list", _boom)
    app = build_http_app(AppServices())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/agents/list", json={"request_id": "req-4"})
    assert response.status_code == 500
    assert response.json()["payload"]["code"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_stream_cancel_is_reraised() -> None:
    async def _cancel(_ctx: RequestContext) -> None:
        raise asyncio.CancelledError()

    ctx = RequestContext(
        request=AgentRequest(request_id="req-5", channel_id="http", req_method=ReqMethod.CHAT_SEND),
        sink=SSESink(),
        connection_id="http",
        services=SimpleNamespace(),
    )
    with pytest.raises(asyncio.CancelledError):
        await invoke_stream(ctx, _cancel)


@pytest.mark.asyncio
async def test_disconnect_cancels_the_stream_task() -> None:
    """网页请求被取消时，后台聊天也要停，不能继续跑完这一轮。"""
    from jiuwenswarm.server.agent_http_routes import _stop_background_chat

    child_started = asyncio.Event()
    parent_waiting = asyncio.Event()
    child_cancelled = asyncio.Event()

    async def _child() -> None:
        child_started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            child_cancelled.set()
            raise

    async def _parent() -> None:
        task = asyncio.create_task(_child())
        await child_started.wait()
        try:
            parent_waiting.set()
            await asyncio.sleep(30)
        finally:
            await _stop_background_chat(task)

    parent = asyncio.create_task(_parent())
    await parent_waiting.wait()
    parent.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parent
    assert child_cancelled.is_set()


@pytest.mark.asyncio
async def test_finished_stream_is_not_cancelled() -> None:
    """正常把流读完时，只等后台聊天结束，不把它取消。"""
    from jiuwenswarm.server.agent_http_routes import _stop_background_chat

    async def _child() -> None:
        await asyncio.sleep(0)

    async def _parent() -> None:
        task = asyncio.create_task(_child())
        await _stop_background_chat(task)
        assert task.cancelled() is False

    await _parent()


@pytest.mark.asyncio
async def test_enterprise_sse_keepalive_comment_then_stop(monkeypatch) -> None:
    import jiuwenswarm.server.transports.http_sink as http_sink

    monkeypatch.setattr(http_sink, "is_enterprise", lambda: True)
    monkeypatch.setattr(http_sink, "_SSE_KEEPALIVE_INTERVAL_SECONDS", 0.01)
    sink = SSESink()
    keepalive = sink.open_stream_keepalive(None)
    assert isinstance(keepalive, http_sink._EnterpriseSseKeepalive)
    keepalive.start()
    try:
        frame = await asyncio.wait_for(sink._queue.get(), timeout=1)
        assert frame == ": keepalive\n\n"
        await keepalive.stop()
        while not sink._queue.empty():
            sink._queue.get_nowait()
        await asyncio.sleep(0.05)
        assert sink._queue.empty()
    finally:
        await keepalive.stop()


@pytest.mark.asyncio
async def test_personal_sse_keepalive_stays_quiet(monkeypatch) -> None:
    import jiuwenswarm.server.transports.http_sink as http_sink

    monkeypatch.setattr(http_sink, "is_enterprise", lambda: False)
    monkeypatch.setattr(http_sink, "_SSE_KEEPALIVE_INTERVAL_SECONDS", 0.01)
    sink = SSESink()
    keepalive = sink.open_stream_keepalive(None)
    assert type(keepalive) is http_sink._QuietKeepalive
    keepalive.start()
    await asyncio.sleep(0.05)
    assert sink._queue.empty()


@pytest.mark.asyncio
async def test_sse_keepalive_comment_is_dropped_when_queue_is_full() -> None:
    import jiuwenswarm.server.transports.http_sink as http_sink

    sink = SSESink()
    for _ in range(http_sink._SSE_FRAME_QUEUE_LIMIT):
        sink._queue.put_nowait("data: {}\n\n")
    sink.offer_keepalive()
    assert sink._queue.qsize() == http_sink._SSE_FRAME_QUEUE_LIMIT
    assert sink._queue.get_nowait() == "data: {}\n\n"


@pytest.mark.asyncio
async def test_sse_queue_stops_at_the_limit() -> None:
    sink = SSESink()
    pending = [
        asyncio.create_task(
            sink.send_chunk(
                AgentResponseChunk(
                    request_id="req-bound",
                    channel_id="http",
                    payload={"n": sequence},
                    is_complete=False,
                ),
                sequence=sequence,
            )
        )
        for sequence in range(40)
    ]
    await asyncio.sleep(0)
    assert sink.pending_frame_count() == 32
    assert any(not task.done() for task in pending)
    await sink.close()
    for task in pending:
        if not task.done():
            task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    assert sink.pending_frame_count() <= 32


def _app_client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_http_app(AppServices())),
        base_url="http://test",
    )


@pytest.fixture
def builtin_http_routes(monkeypatch) -> None:
    """Keep built-in route tests independent of the optional Runtime registry."""
    from jiuwenswarm.server import agent_http_routes

    monkeypatch.setattr(agent_http_routes, "_register_declared_routes", lambda app, services: None)


@pytest.mark.asyncio
async def test_health_reports_ok(builtin_http_routes) -> None:
    async with _app_client() as client:
        response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.fixture
def native_http_spans(monkeypatch, builtin_http_routes):
    """Capture real native spans without installing a process-wide provider."""
    import inspect

    from fastapi import FastAPI
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    if "telemetry" not in inspect.signature(FastAPI).parameters:
        pytest.skip("FastAPI version does not provide native telemetry")

    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    try:
        yield exporter
    finally:
        provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/health?probe=ready"])
async def test_health_probes_do_not_export_native_spans(native_http_spans, path, caplog) -> None:
    with caplog.at_level("INFO"):
        async with _app_client() as client:
            for _ in range(3):
                response = await client.get(path)
                assert response.status_code == 200
                assert response.json() == {"ok": True}

    assert native_http_spans.get_finished_spans() == ()
    assert any("path=/api/v1/health" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_failed_health_probe_is_still_excluded(native_http_spans, monkeypatch) -> None:
    async def _failed_health():
        raise RuntimeError("health probe failed")

    app = build_http_app(AppServices())
    health_route = next(route for route in app.routes if route.path == "/api/v1/health")
    monkeypatch.setattr(health_route.dependant, "call", _failed_health)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 500
    assert native_http_spans.get_finished_spans() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/api/v1/healthcheck", 404),
        ("GET", "/api/v1/health/details", 404),
        ("POST", "/api/v1/health", 405),
    ],
)
async def test_health_exclusion_keeps_other_requests_traced(
    native_http_spans, method, path, status,
) -> None:
    from opentelemetry.trace import SpanKind

    async with _app_client() as client:
        response = await client.request(method, path)

    assert response.status_code == status
    server_spans = [s for s in native_http_spans.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(server_spans) == 1
    assert server_spans[0].attributes["url.path"] == path


@pytest.mark.asyncio
async def test_health_exclusion_preserves_chat_trace_context(native_http_spans, monkeypatch) -> None:
    from opentelemetry import trace

    async def _chat(ctx: RequestContext) -> None:
        with trace.get_tracer(__name__).start_as_current_span("test.agent.run"):
            await ctx.sink.send_response(
                AgentResponse(
                    request_id=ctx.request.request_id,
                    channel_id=ctx.request.channel_id,
                    ok=True,
                    payload={"reply": "hello"},
                )
            )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    async with _app_client() as client:
        response = await client.post(
            "/api/v1/chat",
            headers={"traceparent": "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01"},
            json={"request_id": "req-trace", "channel_id": "http", "params": {"query": "hello"}},
        )

    assert response.status_code == 200
    assert response.json()["payload"] == {"reply": "hello"}
    spans = native_http_spans.get_finished_spans()
    server_spans = [s for s in spans if s.kind == trace.SpanKind.SERVER]
    business_spans = [s for s in spans if s.name == "test.agent.run"]
    assert len(server_spans) == len(business_spans) == 1
    assert server_spans[0].parent.span_id == int("1234567890abcdef", 16)
    assert all(s.context.trace_id == int("1234567890abcdef1234567890abcdef", 16) for s in spans)
    assert business_spans[0].parent.span_id in {s.context.span_id for s in spans}


@pytest.mark.asyncio
async def test_chat_completions_reads_headers_and_wraps_data(monkeypatch) -> None:
    seen: dict[str, object] = {}

    async def _chat(ctx: RequestContext) -> None:
        seen["method"] = ctx.request.req_method.value if ctx.request.req_method else ""
        seen["query"] = (ctx.request.params or {}).get("query")
        seen["session"] = ctx.request.session_id
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"echo": True},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    async with _app_client() as client:
        response = await client.post(
            "/api/v1/chat/completions",
            headers={
                "x-request-id": "req-c",
                "x-channel-id": "web",
                "x-session-id": "sess-c",
            },
            json={"query": "你好"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == {"echo": True}
    assert body["request_id"] == "req-c"
    assert "payload" not in body
    assert seen == {"method": "chat.send", "query": "你好", "session": "sess-c"}


@pytest.mark.asyncio
async def test_runtime_headers_rebuild_identity(monkeypatch) -> None:
    """Gateway 经 X-* 头传来的身份，要写回请求里的 user_id 和 metadata。"""
    from jiuwenswarm.common.request_ext import encode_internal_header

    seen: dict[str, object] = {}

    async def _chat(ctx: RequestContext) -> None:
        seen["user_id"] = ctx.request.user_id
        seen["metadata"] = dict(ctx.request.metadata or {})
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    ext_header = encode_internal_header({"trace": "t-1"})
    assert ext_header
    async with _app_client() as client:
        response = await client.post(
            "/api/v1/chat/completions",
            headers={
                "x-request-id": "req-id",
                "x-channel-id": "web",
                "x-session-id": "sess-id",
                "x-user-id": "  alice  ",
                "x-group-id": "g1",
                "x-bot-id": "b1",
                "x-gateway-id": "gw1",
                "x-service-id": "svc-1",
                "x-agent-id": "ag-1",
                "x-workspace-key": "ws-1",
                "x-jiuwenswarm-request-ext": ext_header,
            },
            json={"query": "你好"},
        )
    assert response.status_code == 200
    assert seen["user_id"] == "alice"
    assert seen["metadata"] == {
        "user_id": "alice",
        "routing": {"group_id": "g1", "bot_id": "b1", "gateway_id": "gw1"},
        "service_id": "svc-1",
        "agent_id": "ag-1",
        "workspace_key": "ws-1",
        "ext": {"trace": "t-1"},
    }


@pytest.mark.asyncio
async def test_runtime_headers_without_user_stay_anonymous(monkeypatch) -> None:
    """没有 X-User-Id 时按匿名处理，不能假装成别人。"""
    seen: dict[str, object] = {}

    async def _chat(ctx: RequestContext) -> None:
        seen["user_id"] = ctx.request.user_id
        seen["metadata"] = ctx.request.metadata
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    async with _app_client() as client:
        response = await client.post(
            "/api/v1/chat/completions",
            headers={"x-request-id": "req-anon", "x-session-id": "sess-anon"},
            json={"query": "你好"},
        )
    assert response.status_code == 200
    assert seen["user_id"] == ""
    assert seen["metadata"] is None


@pytest.mark.asyncio
async def test_chat_resume_uses_the_same_adapter(monkeypatch) -> None:
    seen: list[str] = []

    async def _chat(ctx: RequestContext) -> None:
        seen.append(ctx.request.req_method.value if ctx.request.req_method else "")
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={},
            )
        )

    monkeypatch.setattr("jiuwenswarm.server.http_chat.handle_http_chat", _chat)
    async with _app_client() as client:
        response = await client.post(
            "/api/v1/chat/resume",
            headers={"x-request-id": "req-resume"},
            json={"query": "继续"},
        )
    assert response.status_code == 200
    assert response.json()["data"] == {}
    assert seen == ["chat.resume"]


@pytest.mark.asyncio
async def test_events_stream_starts_with_push_ready() -> None:
    from jiuwenswarm.server.agent_http_routes import _event_frames

    frames: list[str] = []
    async for frame in _event_frames(SimpleNamespace()):
        frames.append(frame)
        break
    assert frames == ['data: {"event_type": "gateway.push_ready"}\n\n']


@pytest.mark.asyncio
async def test_events_stream_stays_open_until_the_client_leaves(monkeypatch) -> None:
    from jiuwenswarm.server.agent_http_routes import _event_frames

    state = {"ticks": 0}

    async def _wait(aws, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        _ = timeout, return_when
        state["ticks"] += 1
        return set(), set(aws)

    async def _gone() -> bool:
        return state["ticks"] >= 2

    monkeypatch.setattr(
        "jiuwenswarm.server.agent_http_routes.asyncio.wait",
        _wait,
    )
    request = SimpleNamespace(is_disconnected=_gone)
    frames = [frame async for frame in _event_frames(request)]
    assert "gateway.push_ready" in frames[0]
    # 先等超时发 keepalive，再检查断开；因此至少两轮超时才会离开。
    assert frames[1:] == [": keepalive\n\n", ": keepalive\n\n"]


@pytest.mark.asyncio
async def test_events_stream_forwards_http_hub_server_push() -> None:
    from jiuwenswarm.server.agent_http_routes import _event_frames
    from jiuwenswarm.server.gateway_push.http_hub import get_http_push_hub

    hub = get_http_push_hub()
    # 清掉其它测试可能留下的订阅，避免串扰。
    for leftover in list(getattr(hub, "_subscribers")):
        hub.unsubscribe(leftover)

    seen: list[str] = []

    async def _gone() -> bool:
        return len(seen) >= 2

    async def _consume() -> None:
        request = SimpleNamespace(is_disconnected=_gone)
        async for frame in _event_frames(request):
            seen.append(frame)
            if len(seen) >= 2:
                break

    task = asyncio.create_task(_consume())
    for _ in range(50):
        if hub.subscriber_count() >= 1:
            break
        await asyncio.sleep(0.01)
    assert hub.subscriber_count() >= 1
    assert hub.publish({"metadata": {"x-jiuwen-server-push": True}, "ok": True}) == 1
    await asyncio.wait_for(task, timeout=2)
    assert "gateway.push_ready" in seen[0]
    assert "x-jiuwen-server-push" in seen[1]


@pytest.mark.asyncio
async def test_enterprise_events_stream_forwards_fanout(monkeypatch) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    from jiuwenswarm.server.agent_http_routes import _event_frames
    from jiuwenswarm.enterprise.team.push_fanout import publish, reset

    reset()

    async def _stay() -> bool:
        return False

    request = SimpleNamespace(is_disconnected=_stay)
    gen = _event_frames(request)
    try:
        first = await gen.__anext__()
        assert "gateway.push_ready" in first
        publish({"request_id": "team-session-live:s", "session_id": "s"})
        second = await asyncio.wait_for(gen.__anext__(), timeout=1)
        assert "team-session-live:s" in second
    finally:
        await gen.aclose()
        reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_enterprise_event_stream_cleans_up_waiters_on_exit(monkeypatch, cancel):
    from jiuwenswarm.enterprise.team import push_fanout
    from jiuwenswarm.server.gateway_push.http_hub import get_http_push_hub

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    hub = get_http_push_hub()
    hub_count = hub.subscriber_count()
    team_subscribers = set(push_fanout._subscribers)
    entered_wait = asyncio.Event()
    waiters = []

    async def wait(tasks, **_kwargs):
        waiters.extend(tasks)
        entered_wait.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("failed to wait for events")

    monkeypatch.setattr(asyncio, "wait", wait)
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    stream = _event_frames(request)
    assert "gateway.push_ready" in await anext(stream)
    task = asyncio.create_task(anext(stream))
    try:
        await asyncio.wait_for(entered_wait.wait(), 2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(RuntimeError, match="failed to wait for events"):
                await task
        assert len(waiters) == 2
        assert all(waiter.cancelled() for waiter in waiters)
        assert hub.subscriber_count() == hub_count
        assert push_fanout._subscribers == team_subscribers
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for waiter in waiters:
            waiter.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        await stream.aclose()


@pytest.mark.asyncio
async def test_events_route_is_an_sse_stream(monkeypatch) -> None:
    async def _frames(_request) -> Any:
        yield 'data: {"event_type": "gateway.push_ready"}\n\n'

    monkeypatch.setattr("jiuwenswarm.server.agent_http_routes._event_frames", _frames)
    async with _app_client() as client:
        response = await client.get("/api/v1/events/stream")
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    assert "gateway.push_ready" in response.text


@pytest.mark.asyncio
async def test_rpc_url_is_closed() -> None:
    async with _app_client() as client:
        unknown = await client.post("/api/v1/rpc/not.a.method", json={})
        skills = await client.post("/api/v1/rpc/skills.list", json={})
    assert unknown.status_code == 404
    assert skills.status_code == 404


@pytest.mark.asyncio
async def test_dedicated_session_url_calls_the_same_handler(monkeypatch) -> None:
    seen: list[dict[str, object]] = []

    async def _dispatch(ctx: RequestContext) -> None:
        params = ctx.request.params or {}
        seen.append(
            {
                "method": ctx.request.req_method,
                "session_id": params.get("session_id"),
                "title": params.get("title"),
            }
        )
        await ctx.sink.send_response(
            AgentResponse(
                request_id=ctx.request.request_id,
                channel_id=ctx.request.channel_id,
                ok=True,
                payload={"session_id": "sess-new"},
            )
        )

    from jiuwenswarm.server.dispatch import HANDLERS

    monkeypatch.setitem(HANDLERS, ReqMethod.SESSION_CREATE, _dispatch)
    monkeypatch.setitem(HANDLERS, ReqMethod.SESSION_DELETE, _dispatch)
    async with _app_client() as client:
        created = await client.post(
            "/api/v1/sessions",
            headers={"x-request-id": "req-c"},
            json={"title": "你好"},
        )
        removed = await client.delete(
            "/api/v1/sessions/sess-1",
            headers={"x-request-id": "req-d"},
        )
    assert created.status_code == 200
    assert created.json()["data"]["session_id"] == "sess-new"
    assert removed.status_code == 200
    assert seen[0]["method"] is ReqMethod.SESSION_CREATE
    assert seen[0]["title"] == "你好"
    assert seen[1]["method"] is ReqMethod.SESSION_DELETE
    assert seen[1]["session_id"] == "sess-1"


def test_unhandled_urls_are_not_registered() -> None:
    app = build_http_app(AppServices())
    routes = {
        (method, route.path)
        for route in app.routes
        for method in (getattr(route, "methods", None) or set())
    }
    # Skills now have handlers via pod_rest_map; plugins/channels/updater still do not.
    assert ("GET", "/api/v1/skills") in routes
    assert ("POST", "/api/v1/skills/install") in routes
    assert ("GET", "/api/v1/plugins") not in routes
    assert ("POST", "/api/v1/plugins/install") not in routes
    assert ("GET", "/api/v1/channels/feishu/config") not in routes
    assert ("POST", "/api/v1/updater/actions/check") not in routes
    assert ("GET", "/api/v1/heartbeat/config") not in routes
    assert ("POST", "/api/v1/sessions") in routes
    assert ("POST", "/api/v1/mcp/actions/list") in routes
    assert ("POST", "/api/v1/mcp/actions/sources-providers") in routes
    assert ("POST", "/api/v1/sessions/{session_id}/swarmflow/actions/pause") in routes
    assert ("POST", "/api/v1/proactive/actions/feedback") in routes
    assert ("POST", "/api/v1/rpc/{method}") not in routes


@pytest.mark.asyncio
async def test_background_chat_error_propagates_without_current_task(monkeypatch) -> None:
    from jiuwenswarm.server.agent_http_routes import _stop_background_chat

    async def fail():
        raise RuntimeError("background chat failed")

    task = asyncio.create_task(fail())
    monkeypatch.setattr(asyncio, "current_task", lambda: None)
    with pytest.raises(RuntimeError, match="background chat failed"):
        await _stop_background_chat(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("action", ["list", "get", "create", "update", "toggle", "delete", "preview", "run_now"])
async def test_front_http_cron_command_uses_push_hub_instead_of_chat_stream(monkeypatch, action, legacy):
    from e2a.constants import E2A_RESPONSE_KIND_CRON
    from e2a.wire_codec import parse_agent_server_wire_chunk
    from jiuwenswarm.server.front.http import HTTPReply
    from jiuwenswarm.server.gateway_push.http_hub import HttpPushHub
    from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

    hub = HttpPushHub()
    monkeypatch.setattr("jiuwenswarm.server.front.http.get_http_push_hub", lambda: hub)
    request = AgentRequest(
        request_id="chat-request", channel_id="web", session_id="web_abc", req_method=ReqMethod.CHAT_SEND, is_stream=True,
    )
    sink = SSESink(defer_terminal=True)
    reply = HTTPReply(request, sink)
    command = {"action": action, "command_id": "cmd-1", "data": {"job_id": "job-1"}}
    if legacy:
        fields = {"payload": {"event_type": "cron.response", **command}}
    else:
        fields = {"response_kind": E2A_RESPONSE_KIND_CRON, "body": command}
    wire = build_server_push_wire({
        "request_id": request.request_id, "session_id": request.session_id, "channel_id": request.channel_id,
        "metadata": {"_jiuwenswarm_cron_owner_user_id": "alice"}, **fields,
    })

    assert await reply.send_e2a_frame(wire) is False
    queue = hub.subscribe()
    try:
        assert await reply.send_e2a_frame(wire) is True
        pushed = queue.get_nowait()
        assert queue.empty()
        assert pushed["metadata"]["_jiuwenswarm_cron_owner_user_id"] == "alice"
        payload = parse_agent_server_wire_chunk(pushed).payload
        assert payload["event_type"] == "cron.response"
        assert payload["command_id"] == "cmd-1"
        assert payload["action"] == action
        assert reply.response is None
        await sink.close()
        assert [frame async for frame in sink.frames()] == []
    finally:
        hub.unsubscribe(queue)


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_tenant_plane")
@pytest.mark.parametrize("path", ["/api/v1/chat", "/api/v1/chat/completions"])
async def test_front_http_sends_committed_state_before_deferred_worker_eof(monkeypatch, path: str) -> None:
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.protocol import encode_chunk
    from jiuwenswarm.server.front.server import AgentServerFront
    from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

    live = Mock()
    monkeypatch.setattr("jiuwenswarm.server.front.http.get_http_push_hub", lambda: live)
    front = AgentServerFront()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    async def dispatch(reply, request, lock):
        assert request.req_method == ReqMethod.CHAT_SEND
        for sequence, (terminal, payload) in enumerate((
            (False, {"event_type": "chat.processing_status", "runtime_state_revision": 1, "is_processing": True}),
            (True, {}),
            (False, {"event_type": "chat.processing_status", "runtime_state_revision": 4, "is_processing": False}),
        )):
            chunk = AgentResponseChunk(
                request_id=request.request_id, channel_id="web", payload=payload, is_complete=terminal,
            )
            if terminal:
                wire = encode_chunk(chunk, response_id=request.request_id, sequence=sequence)
            else:
                wire = build_server_push_wire({
                    "request_id": request.request_id, "channel_id": "web", "session_id": request.session_id,
                    "payload": payload, "metadata": {"runtime_state_revision": payload["runtime_state_revision"]},
                })
            assert await front.forwarder.send(wire, ws=reply, send_lock=lock)
            assert "delivery_scope" not in (wire.get("metadata") or {})

    monkeypatch.setattr(front.admission, "dispatch", dispatch)
    app = build_http_app(FrontHTTPServices(front.router))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await asyncio.wait_for(
            client.post(
                path, headers={"accept": "text/event-stream", "x-session-id": "web_abc"},
                json={"session_id": "web_abc", "query": "hello", "is_stream": True},
            ),
            timeout=5,
        )
    frames = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
    updates = [call.args[0] for call in live.publish.call_args_list]
    assert [wire["metadata"]["runtime_state_revision"] for wire in updates] == [1, 4]
    assert all(wire["metadata"]["delivery_scope"] == "session_live" for wire in updates)
    assert all(wire["session_id"] == "web_abc" for wire in updates)
    assert [frame["payload"].get("runtime_state_revision") for frame in frames] == [1, 4, None]
    assert frames[1]["payload"]["is_processing"] is False
    assert frames[-1]["is_complete"] is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_tenant_plane")
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize("failed", [False, True])
async def test_front_http_closes_stream_without_worker_eof(monkeypatch, enterprise: bool, failed: bool) -> None:
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.server import AgentServerFront

    front = AgentServerFront()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if enterprise else "personal")
    dispatch = AsyncMock(side_effect=RuntimeError("dispatch failed") if failed else None)
    monkeypatch.setattr(front.admission, "dispatch", dispatch)
    app = build_http_app(FrontHTTPServices(front.router))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await asyncio.wait_for(
            client.post(
                "/api/v1/chat/completions", headers={"accept": "text/event-stream", "x-session-id": "web_abc"},
                json={"session_id": "web_abc", "query": "hello"},
            ),
            timeout=5,
        )
    dispatch.assert_awaited_once()
    frames = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
    if failed:
        assert len(frames) == 1
        assert frames[0]["payload"]["code"] == "INTERNAL_ERROR"
    else:
        assert frames == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_tenant_plane")
@pytest.mark.parametrize(
    ("edition", "path", "query", "body", "expected"),
    [
        ("enterprise", "projects", "include_hidden=false", None, {"include_hidden": False}),
        ("enterprise", "projects/proj_a", "include_hidden=0", None, {"include_hidden": False}),
        ("enterprise", "projects/proj_a/actions/pin", "pinned=1", {}, {"pinned": True}),
        ("enterprise", "sessions/web_a/actions/pin", "", {"pinned": "false"}, {"pinned": False}),
        ("enterprise", "sessions/web_a/actions/pin", "pinned=true", {"pinned": False}, {"pinned": False}),
        (
            "enterprise", "skills", "with_installed=false&refresh_marketplaces=0", None,
            {"with_installed": False, "refresh_marketplaces": False},
        ),
        (
            "enterprise", "agent-templates", "include_team_compatibility=+TrUe+&query=false", None,
            {"include_team_compatibility": True, "query": "false"},
        ),
        (
            "enterprise", "projects", "include_hidden=unknown&pinned=0", None,
            {"include_hidden": "unknown", "pinned": "0"},
        ),
        ("personal", "projects", "include_hidden=false", None, {"include_hidden": False}),
        ("personal", "sessions/web_a/actions/pin", "pinned=false", {}, {"pinned": False}),
        (
            "personal", "skills", "with_installed=false&refresh_marketplaces=0", None,
            {"with_installed": False, "refresh_marketplaces": False},
        ),
    ],
)
async def test_front_http_boolean_params(monkeypatch, edition, path, query, body, expected) -> None:
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.server import AgentServerFront

    async def echo_params(reply, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        await reply.sink.send_response(AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=True, payload=request.params,
        ))

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    front = AgentServerFront()
    monkeypatch.setattr(front.router, "dispatch", echo_params)
    app = build_http_app(FrontHTTPServices(front.router))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(
            "GET" if body is None else "POST", f"/api/v1/{path}", params=query, json=body,
        )
    assert response.status_code == 200
    params = response.json()["data"]
    for key, value in expected.items():
        if isinstance(value, bool):
            assert params[key] is value
        else:
            assert params[key] == value


@pytest.mark.asyncio
async def test_front_http_history_read_while_worker_is_cold(monkeypatch) -> None:
    from jiuwenswarm.server.front import router
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.server import AgentServerFront

    front = AgentServerFront()
    router._load_history_service()
    read = Mock(return_value={
        "messages": [{"id": "m1", "role": "user", "content": "previous turn"}],
        "next_cursor": None, "has_more": False, "snapshot_id": "snap", "snapshot_end": 1,
    })
    monkeypatch.setattr(router, "_LOAD_HISTORY_QUERY", read)
    monkeypatch.setattr(router, "_LOAD_HISTORY_TODO_SNAPSHOT", lambda _sid: [])
    monkeypatch.setattr(router, "_STREAM_HISTORY_RECORDS", lambda messages, *, use_split: messages)
    app = build_http_app(FrontHTTPServices(front.router))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/sessions/web_abc/history/stream?limit=50")
    assert "previous turn" in response.text
    params = read.call_args.args[0]
    assert params["cursor"] is None
    assert params["limit"] == 50
    assert params["session_id"] == "web_abc"


@pytest.mark.asyncio
async def test_front_http_busy_port_is_optional_only_with_websocket(monkeypatch) -> None:
    from jiuwenswarm.server import agent_http_server
    from jiuwenswarm.server.app_agentserver import _start_front_http
    from jiuwenswarm.server.front.server import AgentServerFront

    monkeypatch.setattr(agent_http_server, "_running", None)
    monkeypatch.setattr(agent_http_server, "_config_section", lambda: {})
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "true")
    monkeypatch.setenv("AGENT_HTTP_HOST", "127.0.0.1")
    front = AgentServerFront()
    activate = Mock()
    monkeypatch.setattr(front, "activate_control", activate)
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        monkeypatch.setenv("AGENT_HTTP_PORT", str(occupied.getsockname()[1]))
        await asyncio.wait_for(_start_front_http(front, websocket_ready=True), timeout=5)
        with pytest.raises(RuntimeError, match="HTTP"):
            await asyncio.wait_for(_start_front_http(front, websocket_ready=False), timeout=5)
    assert agent_http_server._running is None
    activate.assert_not_called()


@pytest.mark.asyncio
async def test_front_mtls_bind_failure_does_not_mark_listener_ready(monkeypatch) -> None:
    from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig
    from jiuwenswarm.server import agent_http_server
    from jiuwenswarm.server.front.server import AgentServerFront

    monkeypatch.setattr(agent_http_server, "http_mtls_required", lambda: True)
    monkeypatch.setattr(agent_http_server, "_config_section", lambda: {})
    monkeypatch.setattr(agent_http_server, "_running", None)
    monkeypatch.setattr(LinkMTLSConfig, "from_env", Mock(return_value=object()))
    start = AsyncMock(side_effect=OSError("cannot bind TLS listener"))
    monkeypatch.setattr(agent_http_server.AgentHTTPServer, "start", start)

    with pytest.raises(OSError, match="cannot bind TLS listener"):
        await agent_http_server.start_http_if_enabled(AgentServerFront().router)
    assert agent_http_server._running is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [None, "off", "observe", "invalid"])
async def test_enterprise_http_refuses_unauthenticated_start(monkeypatch, mode) -> None:
    from jiuwenswarm.server import agent_http_server as http

    monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
    monkeypatch.setattr(http, "_running", None)
    monkeypatch.setattr(http, "_config_section", lambda: {})
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "true")
    monkeypatch.setenv("AGENT_HTTP_HOST", "127.0.0.1")
    if mode is None:
        monkeypatch.delenv("JIUWENSWARM_LINK_MTLS_MODE", raising=False)
    else:
        monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    serve = AsyncMock()
    monkeypatch.setattr(http.AgentHTTPServer, "_serve_bound", serve)
    with pytest.raises(RuntimeError, match="JIUWENSWARM_AGENT_RPC_TOKEN"):
        await http.start_http_if_enabled(Mock())
    serve.assert_not_called()
    assert http._running is None


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["0.0.0.0", "::", "agentserver", "10.0.0.1"])
async def test_nonlocal_http_rejects_observe_profile(monkeypatch, host) -> None:
    from jiuwenswarm.server.agent_http_server import AgentHTTPServer

    monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    server = AgentHTTPServer(Mock(), host=host, link_mtls=SimpleNamespace(enforced=False))
    with pytest.raises(RuntimeError, match="JIUWENSWARM_AGENT_RPC_TOKEN"):
        await server.start()


@pytest.mark.asyncio
async def test_enterprise_http_checks_binding_before_routing(monkeypatch, builtin_http_routes) -> None:
    from jiuwenswarm.server.agent_http_server import AgentHTTPServer

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "ab" * 32)
    profile = Mock(enforced=True)
    profile.uvicorn_ssl_kwargs.return_value = {}
    profile.authorize_request.side_effect = ValueError("untrusted peer")
    listener = AgentHTTPServer(AppServices(), host="0.0.0.0", link_mtls=profile)

    async def capture(server) -> None:
        server.started = True

    monkeypatch.setattr(listener, "_serve_bound", capture)
    await listener.start()
    try:
        transport = httpx.ASGITransport(app=listener._uvicorn.config.app)
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
            denied = await client.get(
                "/api/v1/health", headers={"X-User-Id": "test", "X-Agent-RPC-Token": "ab" * 32},
            )
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "LINK_BINDING_MISMATCH"
            profile.authorize_request.side_effect = None
            assert (await client.get("/api/v1/health")).status_code == 200
    finally:
        await listener.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [True, False])
async def test_enterprise_token_listener(monkeypatch, builtin_http_routes, enterprise) -> None:
    import hashlib
    from jiuwenswarm.server.agent_http_server import AgentHTTPServer
    from jiuwenswarm.extensions.runtime_management_extension.pod_http_client import HttpSseAgentServerClient

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "short")
    listener = AgentHTTPServer(AppServices(), port=0)
    with pytest.raises(RuntimeError, match="JIUWENSWARM_AGENT_RPC_TOKEN"):
        await listener.start()
    def register(app, services) -> None:
        @app.get("/api/v1/sessions")
        async def sessions(request: Request):
            assert "x-agent-rpc-token" not in request.headers
            return {"ok": True}

    monkeypatch.setattr("jiuwenswarm.server.agent_http_routes._register_declared_routes", register)
    token = "ab" * 32
    digest = hashlib.sha256(token.encode()).hexdigest()
    monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", token)
    headers = HttpSseAgentServerClient()._request_headers({"x-agent-rpc-token": "spoof"})
    if enterprise:
        for invalid in (None, "", "a" * 63, "z" * 64, digest):
            if invalid is not None:
                monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN_SHA256", invalid)
            with pytest.raises(RuntimeError, match="JIUWENSWARM_AGENT_RPC_TOKEN"):
                await listener.start()
        monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN")
        monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN_SHA256", "z" * 64)
        with pytest.raises(RuntimeError, match="JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"):
            await listener.start()
        monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN_SHA256", digest)
    else:
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    await listener.start()
    try:
        port = listener._uvicorn.servers[0].sockets[0].getsockname()[1]
        path = "/api/v1/sessions"
        key = "X-Agent-RPC-Token"
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            assert (await client.get("/api/v1/health")).status_code == 200
            for invalid_headers in ({}, {"X-User-Id": "other"}, {key: "wrong"}, {key: digest}, [(key, token), (key, token)]):
                response = await client.get(path, headers=invalid_headers)
                assert response.status_code == 401
                assert token not in response.text
            assert (await client.get("/api/v1/events/stream")).status_code == 401
            assert (await client.post("/api/v1/chat", content=b"bad json")).status_code == 401
            assert headers == {key: token}
            assert (await client.get(path, headers=headers)).status_code == 200
    finally:
        await listener.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["localhost", "LOCALHOST.", "127.0.0.2", "::1"])
async def test_personal_loopback_http_without_token(monkeypatch, builtin_http_routes, host) -> None:
    from jiuwenswarm.server.agent_http_server import AgentHTTPServer

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
    listener = AgentHTTPServer(AppServices(), host=host, port=0)

    async def capture(server) -> None:
        assert server.config.host in {"127.0.0.1", "127.0.0.2", "::1"}
        server.started = True

    monkeypatch.setattr(listener, "_serve_bound", capture)
    await listener.start()
    await listener.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("edition, websocket_ready", [("personal", False), ("enterprise", False), ("enterprise", True)])
async def test_required_http_auth_failure_propagates(monkeypatch, edition, websocket_ready) -> None:
    from jiuwenswarm.server import agent_http_server as http
    from jiuwenswarm.server.app_agentserver import _start_front_http

    monkeypatch.setattr(http, "_running", None)
    monkeypatch.setattr(http, "_config_section", lambda: {})
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "true")
    monkeypatch.setenv("AGENT_HTTP_HOST", "0.0.0.0")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
    with pytest.raises(http.HTTPAuthConfigurationError):
        await _start_front_http(Mock(), websocket_ready=websocket_ready)
    assert http._running is None


@pytest.mark.asyncio
@pytest.mark.parametrize("edition", ["personal", "agentos", ""])
async def test_optional_http_auth_failure_keeps_websocket_only(monkeypatch, edition) -> None:
    from jiuwenswarm.server import agent_http_server as http
    from jiuwenswarm.server.app_agentserver import _start_front_http

    monkeypatch.setattr(http, "_running", None)
    monkeypatch.setattr(http, "_config_section", lambda: {})
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("AGENT_HTTP_ENABLED", "true")
    monkeypatch.setenv("AGENT_HTTP_HOST", "0.0.0.0")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
    serve = AsyncMock()
    monkeypatch.setattr(http.AgentHTTPServer, "_serve_bound", serve)
    front = Mock()
    await _start_front_http(front, websocket_ready=True)
    serve.assert_not_called()
    front.activate_control.assert_not_called()
    assert http._running is None
