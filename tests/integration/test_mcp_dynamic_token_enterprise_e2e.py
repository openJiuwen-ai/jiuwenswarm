"""Exercise real HTTP/SSE MCP connections with user-only authorization."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import socket
import subprocess
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openjiuwen.core.foundation.tool import McpServerConfig
from openjiuwen.core.foundation.tool.auth import auth_callback

from jiuwenswarm.enterprise.config import config_provider
from jiuwenswarm.common import mcp_dynamic_token_patch as dt
from jiuwenswarm.common.mcp_config import (
    build_mcp_server_config,
)
from jiuwenswarm.common.request_ext import lift_from_metadata, reset_ext


# ---------------------------------------------------------------------------
# 隔离：SDK registry 槽位 + 动态 token 模块态
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_dynamic_token_state():
    saved = dict(auth_callback.AuthStrategyRegistry._strategies)
    yield
    auth_callback.AuthStrategyRegistry._strategies.clear()
    auth_callback.AuthStrategyRegistry._strategies.update(saved)
    dt._reset_dynamic_token_state_for_tests()


@contextlib.contextmanager
def _turn_ext(ext: dict[str, Any] | None):
    """模拟 AgentServer 入口：metadata['ext'] → 请求级 ContextVar。"""
    token = lift_from_metadata({"ext": dict(ext)} if ext else None)
    try:
        yield
    finally:
        reset_ext(token)


async def _capture_body(receive):
    """读完 POST body 并返回可重放的 receive。"""
    messages: list[dict[str, Any]] = []
    body = b""
    while True:
        message = await receive()
        messages.append(message)
        if message.get("type") != "http.request":
            break
        body += message.get("body", b"") or b""
        if not message.get("more_body", False):
            break

    async def replay():
        if messages:
            return messages.pop(0)
        return await receive()

    return body, replay


async def _respond(
    send,
    status: int,
    body: bytes,
    content_type: str = "application/json",
) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type.encode()),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


@contextlib.asynccontextmanager
async def _unused_token_endpoint():
    calls = []

    async def reject(scope, receive, send):
        if scope["type"] == "http":
            calls.append(scope["path"])
            await _respond(send, 400, b"{}")

    async with _serve(reject) as issuer:
        yield issuer
    assert not calls, "MCP must not request an Agent Token"


_GATEWAY_IDENTITY: contextvars.ContextVar[str] = contextvars.ContextVar(
    "e2e_gateway_identity", default="anonymous"
)


def _headers(scope) -> dict[str, str]:
    return {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}


def _jsonrpc_method(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return "POST"
    if isinstance(payload, dict):
        return str(payload.get("method") or "response")
    return "POST"


def _identity_from_authorization(value: str) -> str:
    if value.startswith("Bearer "):
        return value[len("Bearer ") :]
    return value or "anonymous"


def _current_request_identity() -> str:
    """工具执行期读取**本条 JSON-RPC 消息**对应的 HTTP 请求头。

    streamable-http 的会话处理跑在长生命周期任务里，外层 ASGI 包装写入的
    ContextVar 不会传播到工具任务；mcp 低层 server 在每条消息处理前设置
    ``request_ctx``（携带当前 ASGI request），这才是真实调用方身份。
    """
    try:
        from mcp.server.lowlevel.server import request_ctx

        request = getattr(request_ctx.get(), "request", None)
        headers = getattr(request, "headers", None)
        if headers is not None:
            return _identity_from_authorization(headers.get("authorization", ""))
    except Exception:  # noqa: BLE001 - 测试网关：读不到回退包装层身份
        pass
    return _GATEWAY_IDENTITY.get()


class GatewayState:
    def __init__(
        self,
        name: str,
        *,
        accepted_users: set[str] | None = None,
    ) -> None:
        self.name = name
        self.accepted_users = accepted_users or {
            "Bearer user-A",
            "Bearer user-B",
            "Bearer static",
        }
        self.records: list[dict[str, Any]] = []
        self.rejections: list[dict[str, Any]] = []

    def authorize(self, headers: dict[str, str]) -> tuple[bool, str, str]:
        authorization = headers.get("authorization") or ""
        actor = headers.get("x-actor-token")
        if authorization not in self.accepted_users:
            return False, f"user auth rejected: {authorization!r}", ""
        if actor is not None:
            return False, "unexpected X-Actor-Token header", ""
        return True, "", _identity_from_authorization(authorization)


def _record_gateway_request(
    state: GatewayState,
    *,
    scope,
    headers: dict[str, str],
    body: bytes,
    authorized: bool,
    reason: str,
    response_headers: dict[str, str],
) -> dict[str, Any]:
    record = {
        "gateway": state.name,
        "method": scope.get("method"),
        "path": scope.get("path"),
        "jsonrpc_method": _jsonrpc_method(body) if body else scope.get("method"),
        "authorization": headers.get("authorization"),
        "actor": headers.get("x-actor-token"),
        "session": headers.get("mcp-session-id", ""),
        "response_session": response_headers.get("mcp-session-id", ""),
        "authorized": authorized,
        "reason": reason,
    }
    state.records.append(record)
    if not authorized:
        state.rejections.append(record)
    return record


def build_streamable_gateway(state: GatewayState):
    """真实 FastMCP streamable-http 网关，外层做逐请求鉴权。"""
    from mcp.server.fastmcp import FastMCP

    gateway = FastMCP(state.name)

    @gateway.tool()
    def whoami() -> str:
        """返回网关从本次请求 Authorization 解析出的用户身份。"""
        return _current_request_identity()

    @gateway.tool()
    def add(a: int, b: int) -> int:
        return a + b

    inner = gateway.streamable_http_app()

    async def app(scope, receive, send):
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return
        headers = _headers(scope)
        body = b""
        replay = receive
        if scope.get("method") == "POST":
            body, replay = await _capture_body(receive)
        authorized, reason, identity = state.authorize(headers)
        response_headers: dict[str, str] = {}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                response_headers.update(
                    {
                        k.decode().lower(): v.decode()
                        for k, v in message.get("headers", [])
                    }
                )
            await send(message)

        record = _record_gateway_request(
            state,
            scope=scope,
            headers=headers,
            body=body,
            authorized=authorized,
            reason=reason,
            response_headers=response_headers,
        )
        if not authorized:
            await _respond(
                send,
                401,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32001, "message": reason},
                    }
                ).encode(),
            )
            return
        token = _GATEWAY_IDENTITY.set(identity)
        try:
            await inner(scope, replay, send_wrapper)
        finally:
            _GATEWAY_IDENTITY.reset(token)
        record["response_session"] = response_headers.get("mcp-session-id", "")

    return app


def build_sse_gateway(state: GatewayState):
    """真实低层 SSE MCP 网关，外层做逐请求鉴权。"""
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.sse import SseServerTransport

    sse = SseServerTransport("/messages/")
    server = Server(state.name)

    @server.list_tools()
    async def list_tools():
        return [
            types.Tool(
                name="whoami",
                description="return caller identity",
                inputSchema={"type": "object", "properties": {}},
            )
        ]

    @server.call_tool()
    async def call_tool(name, arguments):
        return [types.TextContent(type="text", text=_current_request_identity())]

    async def handle_sse(scope, receive, send):
        async with sse.connect_sse(scope, receive, send) as (read, write):
            await server.run(read, write, server.create_initialization_options())

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        headers = _headers(scope)
        path = scope.get("path", "")
        body = b""
        replay = receive
        if scope.get("method") == "POST":
            body, replay = await _capture_body(receive)
        authorized, reason, identity = state.authorize(headers)
        _record_gateway_request(
            state,
            scope=scope,
            headers=headers,
            body=body,
            authorized=authorized,
            reason=reason,
            response_headers={},
        )
        if not authorized:
            await _respond(send, 401, b'{"error": "unauthorized"}')
            return
        token = _GATEWAY_IDENTITY.set(identity)
        try:
            if path == "/sse":
                await handle_sse(scope, replay, send)
                return
            if path.startswith("/messages"):
                await sse.handle_post_message(scope, replay, send)
                return
            await _respond(send, 404, b"not found", "text/plain")
        finally:
            _GATEWAY_IDENTITY.reset(token)

    return app


# ---------------------------------------------------------------------------
# 服务器/客户端辅助
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.asynccontextmanager
async def _serve(app: Any):
    import uvicorn

    port = _free_port()
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", lifespan="on"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(1000):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started, "uvicorn test server failed to start"
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=10)
        except Exception:  # noqa: BLE001 - 关停失败不影响断言
            task.cancel()


def _entry(
    *,
    name: str,
    url: str,
    transport: str,
    dynamic_token_url: str | None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "server_id": name,
        "transport": transport,
        "url": url,
        "headers": headers or {"Authorization": "Bearer static"},
    }
    if dynamic_token_url:
        entry["dynamic_token_url"] = dynamic_token_url
    return entry


def _cfg(entry: dict[str, Any]) -> McpServerConfig:
    cfg = build_mcp_server_config(entry, server_id_scope="jiuwenswarm")
    assert cfg is not None, entry
    return cfg


@contextlib.contextmanager
def _turn(token: str | None):
    with _turn_ext({"X-User-Token": token} if token else None):
        yield


def _ok_result() -> SimpleNamespace:
    return SimpleNamespace(is_ok=lambda: True)


def _bare_adapter():
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )

    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = SimpleNamespace(ability_manager=SimpleNamespace(add=lambda _c: None))
    adapter._registered_mcp_server_ids = set()
    adapter._registered_mcp_servers = {}
    adapter._session_selected_mcp = set()
    return adapter


def _last_tool_call(state: GatewayState) -> dict[str, Any]:
    calls = [
        record
        for record in state.records
        if record["jsonrpc_method"] == "tools/call" and record["authorized"]
    ]
    assert calls, "no authorized tools/call record"
    return calls[-1]


# ---------------------------------------------------------------------------
# 1. 企业配置 → 适配器注册 → 真实工具调用 → 注销
# ---------------------------------------------------------------------------


async def _scenario_full_chain():
    """Load a managed connector, inspect its tools and call it with two users."""
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )
    from openjiuwen.core.runner import Runner

    from jiuwenswarm.server.runtime.mcp.marketplace import _attach_preset_connector_tools

    state = GatewayState(
        "e2e-stream",
        accepted_users={"Bearer user-A", "Bearer user-B"},
    )
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_streamable_gateway(state)
    ) as gateway_url:
        entry = _entry(
            name="e2e-stream",
            url=gateway_url + "/mcp",
            transport="streamable-http",
            dynamic_token_url=keycloak_url + "/token/aud-1",
        )
        from starlette.requests import Request
        from jiuwenswarm.enterprise.config.effective import loader
        from jiuwenswarm.server.agent_http_routes import _rebuild_identity_from_headers

        custom = [{"client_id": "ordinary", "client_secret": "ordinary-data"}]
        clients = {
            "e2e-agent": {
                "client_id": "e2e-agent", "client_secret": "e2e-secret", "runtime_template_id": "runtime",
            },
            "another-agent": {
                "client_id": "another-agent", "client_secret": "other-secret", "runtime_template_id": "another-runtime",
            },
        }
        row = {
            "template_id": "config",
            "template_ref": {"mcp": ["mcp"]},
            "data": {"custom_config": custom, "managed_agent_clients": clients},
        }

        async def list_records(table, *, filters):
            if table == "instance_agent_resource":
                return [{"resource_id": "bot", "ref_template_id": "config"}]
            if table == "advanced_config":
                return []
            assert table == "agent_template"
            return [row]

        async def entities(slot, template_ids):
            return [{"template_id": "mcp", "mcp_entry": entry}]

        http_request = Request({"type": "http", "headers": [
            (b"x-user-id", b"user-A"), (b"x-bot-id", b"bot"), (b"x-agent-id", b"routing-agent"),
            (b"x-agent-identity-id", b"e2e-agent"), (b"x-agent-template-id", b"config"),
            (b"x-runtime-template-id", b"runtime"),
        ]})
        _, metadata = _rebuild_identity_from_headers(http_request)
        with pytest.MonkeyPatch.context() as patches:
            patches.setattr(loader, "is_enterprise", lambda: True)
            patches.setattr(config_provider, "is_enterprise", lambda: True)
            patches.setattr(loader.db_queries, "list_records", list_records)
            patches.setattr(loader, "_fetch_slot_entities", entities)
            loader.invalidate_enterprise_config_caches()
            try:
                loaded = await loader.load_effective_enterprise_config(
                    SimpleNamespace(metadata=metadata, params={}), [loader.TemplateRefSlot.MCP],
                )
                merged = config_provider._apply_enterprise_policy({}, loaded)
            finally:
                loader.invalidate_enterprise_config_caches()
        assert loaded.agent_template["data"] == {"custom_config": custom}
        card = {}
        with _turn("Bearer user-A"):
            await _attach_preset_connector_tools(card, loaded.mcp[0])
        assert "whoami" in [tool["name"] for tool in card["tools"]]
        for method in ("initialize", "tools/list"):
            observed = [r for r in state.records if r["jsonrpc_method"] == method]
            assert observed and all(r["authorization"] == "Bearer user-A" for r in observed)
        dt.apply_mcp_dynamic_token_patch()
        cfg = _cfg(merged["mcp"]["servers"][0])
        adapter = _bare_adapter()
        marker = entry["dynamic_token_url"]
        assert not adapter._managed_user_gateway(cfg, marker)
        adapter._enterprise_config = loaded
        assert adapter._managed_user_gateway(cfg, marker)
        other = cfg.model_copy(update={"server_path": "https://other.invalid/mcp"})
        assert not adapter._managed_user_gateway(other, marker)

        added: list[Any] = []

        async def fake_add(server_cfg, *, tag=None):
            added.append(server_cfg)
            return _ok_result()

        async def fake_remove(server_id):
            return None

        mp = pytest.MonkeyPatch()
        mp.setattr(Runner.resource_mgr, "add_mcp_server", fake_add)
        mp.setattr(Runner.resource_mgr, "remove_mcp_server", fake_remove)

        with _turn("Bearer user-A"):
            registered = await adapter._register_mcp_server(
                cfg,
                tag="agent.main",
                dynamic_token_url=entry["dynamic_token_url"],
            )
        assert registered is True
        assert added and added[0] is cfg
        assert dt.is_dynamic_token_server("e2e-stream")
        assert dt._registry_token_url("e2e-stream") == entry["dynamic_token_url"]
        preflight = [r for r in state.records if r["jsonrpc_method"] == "initialize"]
        assert preflight and preflight[0]["authorization"] == "Bearer user-A"

        client = StreamableHttpClient(cfg)
        try:
            with _turn("Bearer user-A"):
                assert await client.connect(timeout=10) is True
            with _turn("Bearer user-A"):
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
            with _turn("Bearer user-B"):
                # 逐轮覆盖必须把 B 发出去，且不得沿用 A
                assert await client.call_tool("whoami", {}, timeout=10) == "user-B"
            with _turn("Bearer user-A"):
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
        finally:
            await client.disconnect(timeout=5)

        assert not state.rejections
        assert all(r["actor"] is None for r in state.records)

        await adapter._unregister_mcp_server("e2e-stream")
        assert not dt.is_dynamic_token_server("e2e-stream")
        assert all(provider.server_id != "e2e-stream" for provider in dt._ACTIVE_PROVIDERS)
        mp.undo()


# ---------------------------------------------------------------------------
# 2. 多轮用户切换 + 无令牌轮次
# ---------------------------------------------------------------------------


async def _scenario_team_rounds(transport: str, *, url_path: str | None = None):
    from openjiuwen.agent_teams.schema.blueprint import LeaderSpec, TeamAgentSpec
    from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.harness import DeepAgent
    from openjiuwen.harness.schema.config import DeepAgentConfig

    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.agents.swarm.assembly import preflight_team_mcps
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers
    from jiuwenswarm.common.team_mcp_auth import team_mcp_turn_from_config, team_mcp_worker

    state = GatewayState("team-gateway", accepted_users={"Bearer user-A", "Bearer user-B"})
    serve_gateway = build_sse_gateway if transport == "sse" else build_streamable_gateway
    async with _unused_token_endpoint() as issuer, _serve(serve_gateway(state)) as gateway:
        path = "/sse" if transport == "sse" else "/mcp"
        entry = _entry(
            name="team-gateway", transport=transport, url=gateway + (url_path or path),
            dynamic_token_url=issuer + "/token/team",
        )
        from jiuwenswarm.common.mcp_config import build_enabled_mcp_server_configs

        sid = "mcp-session"
        cfg, = build_enabled_mcp_server_configs(
            {"mcp": {"servers": [entry]}}, server_id_scope="team:mcp-team",
            use_config_snapshot=True, team_session_id=sid, resolve_credentials=True,
        )
        assert cfg.server_path == gateway + path
        spec = TeamAgentSpec(team_name="mcp-team", leader=LeaderSpec(member_name="leader"),
                             agents={role: DeepAgentSpec(mcps=[cfg]) for role in ("leader", "teammate")})
        manager = TeamManager()

        def admit(label):
            policy = SimpleNamespace()
            policy.mcp = [{"mcp_entry": entry}]
            from jiuwenswarm.enterprise.config.effective.apply_mcp import apply_enterprise_mcp_to_config

            merged, _ = apply_enterprise_mcp_to_config({}, policy)
            resolved = config_provider.AgentConfigResult(config=merged, policy=policy)
            turn = team_mcp_turn_from_config(
                resolved, {"ext": {"X-User-Token": "Bearer user-" + label}}, tenant_key=None,
            )
            with team_mcp_worker(lambda: turn):
                manager.begin_round(sid, label, generation=1)

        commands = asyncio.Queue()
        async def serve_members(*args, **kwargs):
            while True:
                action, done = await commands.get()
                try:
                    done.set_result(await action())
                except Exception as exc:
                    done.set_exception(exc)

        async def submit(action):
            done = asyncio.get_running_loop().create_future()
            await commands.put((action, done))
            return await done

        async def register_members():
            for role, member in spec.agents.items():
                card = AgentCard(id=role, name=role, description=role)
                agent = DeepAgent(card).configure(DeepAgentConfig(card=card, mcps=member.mcps))
                await agent._register_pending_mcps()

        async def call(role):
            tool, = await Runner.resource_mgr.get_mcp_tool(name="whoami", server_id=cfg.server_id, tag=role)
            result = await tool.invoke({}, timeout=5)
            return result["result"]

        with team_mcp_worker(lambda: manager.round_mcp_turn(sid, 1, None)):
            admit("A")
            assert await preflight_team_mcps(spec) == []
            assert state.records[-1]["authorized"]
            # Keep the production task/round boundary, substituting deterministic
            # tool actions for model decisions in the persistent stream producer.
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(team_helpers, "_consume_stream_with_query", serve_members)
                await team_helpers._start_team_stream_round(
                    channel_id="web", session_id=sid, request_id="A", team_manager=manager,
                    team_name=spec.team_name, team_spec=spec, query="whoami", hide_dm=False,
                    debug=False, generation=1, attach_waiter=False,
                )
            worker = manager.get_stream_task(sid)
            assert worker is not None
            try:
                await submit(register_members)
                for role in spec.agents:
                    assert await submit(lambda: call(role)) == "user-A"

                await manager.release_round(sid, "A")
                admit("B")
                for role in spec.agents:
                    assert await submit(lambda: call(role)) == "user-B"
                client = Runner.resource_mgr._get_mcp_client(cfg.server_id)
                assert await submit(lambda: client.reconnect(timeout=10))
                assert await submit(lambda: call("teammate")) == "user-B"
                calls = [r for r in state.records if r["jsonrpc_method"] == "tools/call"]
                assert [r["authorization"] for r in calls] == ["Bearer user-A"] * 2 + ["Bearer user-B"] * 3
                assert all(r["actor"] is None for r in state.records)
                assert not state.rejections
                assert {r["authorization"] for r in state.records if r["jsonrpc_method"] == "initialize"} == {
                    "Bearer user-A", "Bearer user-B",
                }

                await manager.release_round(sid, "B")
                # Observe the outgoing headers even when the caller has no live round.
                state.accepted_users.add("Bearer static")
                await submit(lambda: call("leader"))
                final_call = _last_tool_call(state)
                assert not final_call["actor"]
                assert final_call["authorization"] == "Bearer static"

                # Reconnecting a quiet Team must not freeze it in static mode.
                assert await submit(lambda: client.reconnect(timeout=10))
                if transport == "streamable-http":
                    closed = [r for r in state.records if r["method"] == "DELETE"][-1]
                    assert closed["authorization"] == "Bearer user-B"
                    assert closed["actor"] is None
                admit("A")
                assert await submit(lambda: call("leader")) == "user-A"
                resumed = _last_tool_call(state)
                assert resumed["actor"] is None
                await manager.release_round(sid, "A")
            finally:
                await Runner.resource_mgr.remove_mcp_server(cfg.server_id)
                worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker


async def _scenario_team_placeholder(transport: str):
    from jiuwenswarm.server.runtime.mcp.credential import CredentialStore

    path = "sse" if transport == "sse" else "mcp"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(CredentialStore, "get_all", lambda self, name: {"MCP_ROUTE": path})
        await _scenario_team_rounds(transport, url_path="/${MCP_ROUTE}")


async def _scenario_multiturn():
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    state = GatewayState("gw-switch")
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_streamable_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-switch",
            url=gateway_url + "/mcp",
            transport="streamable-http",
            dynamic_token_url=keycloak_url + "/token/aud-switch",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-switch", entry["dynamic_token_url"])

        client = StreamableHttpClient(cfg)
        try:
            with _turn("Bearer user-A"):
                assert await client.connect(timeout=10) is True
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
            with _turn("Bearer user-B"):
                assert await client.call_tool("whoami", {}, timeout=10) == "user-B"
            # 无令牌轮次：回退条目静态 Authorization，绝不沿用 B
            with _turn(None):
                assert await client.call_tool("whoami", {}, timeout=10) == "static"
            with _turn("Bearer user-A"):
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
        finally:
            await client.disconnect(timeout=5)

        tool_auths = [
            record["authorization"]
            for record in state.records
            if record["jsonrpc_method"] == "tools/call" and record["authorized"]
        ]
        assert tool_auths == [
            "Bearer user-A",
            "Bearer user-B",
            "Bearer static",
            "Bearer user-A",
        ]


# ---------------------------------------------------------------------------
# 3. 并发会话隔离（同网关、同 server_id、不同用户）
# ---------------------------------------------------------------------------


async def _scenario_concurrent():
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    state = GatewayState("gw-concurrent")
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_streamable_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-concurrent",
            url=gateway_url + "/mcp",
            transport="streamable-http",
            dynamic_token_url=keycloak_url + "/token/aud-c",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-concurrent", entry["dynamic_token_url"])

        client_a = StreamableHttpClient(cfg)
        client_b = StreamableHttpClient(cfg)

        # 每个会话由独立任务持有完整生命周期（connect/call/disconnect 同任务，
        # 与真实 AgentServer 的会话执行模型一致）；两个会话并发交替执行。
        results: dict[str, list[str]] = {"user-A": [], "user-B": []}

        ready = asyncio.Barrier(2)

        async def session(client, label: str, user: str) -> None:
            await ready.wait()
            with _turn(user):
                assert await client.connect(timeout=10) is True
            try:
                for _ in range(10):
                    # 尽量让两个会话的调用交错重叠
                    await asyncio.sleep(0)
                    with _turn(user):
                        results[label].append(
                            await client.call_tool("whoami", {}, timeout=10)
                        )
            finally:
                await client.disconnect(timeout=5)

        await asyncio.gather(
            session(client_a, "user-A", "Bearer user-A"),
            session(client_b, "user-B", "Bearer user-B"),
        )

        assert results["user-A"] == ["user-A"] * 10
        assert results["user-B"] == ["user-B"] * 10

        # 按 MCP 会话归集：每个会话的 Authorization 唯一且不串
        by_session: dict[str, set[str]] = {}
        for record in state.records:
            if not record["authorized"] or record["jsonrpc_method"] != "tools/call":
                continue
            assert record["actor"] is None
            session = record["session"]
            by_session.setdefault(session, set()).add(record["authorization"])
        assert len(by_session) == 2
        assert all(len(values) == 1 for values in by_session.values())
        assert {next(iter(v)) for v in by_session.values()} == {
            "Bearer user-A",
            "Bearer user-B",
        }


async def _scenario_sse():
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient

    state = GatewayState("gw-sse")
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_sse_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-sse",
            url=gateway_url + "/sse",
            transport="sse",
            dynamic_token_url=keycloak_url + "/token/aud-sse",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-sse", entry["dynamic_token_url"])

        client = SseClient(cfg)
        try:
            with _turn("Bearer user-A"):
                assert await client.connect(timeout=10) is True
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
            with _turn("Bearer user-B"):
                assert await client.reconnect(timeout=10) is True
                assert await client.call_tool("whoami", {}, timeout=10) == "user-B"
            with _turn(None):
                # 无令牌重连必须回退静态头，不能残留 B（owner task 冻结回归）
                assert await client.reconnect(timeout=10) is True
                assert await client.call_tool("whoami", {}, timeout=10) == "static"
        finally:
            await client.disconnect(timeout=5)

        get_sse = [r for r in state.records if r["path"] == "/sse"]
        assert [r["authorization"] for r in get_sse] == [
            "Bearer user-A",
            "Bearer user-B",
            "Bearer static",
        ]
        initialize = [
            r for r in state.records if r["jsonrpc_method"] == "initialize"
        ]
        assert [r["authorization"] for r in initialize] == [
            "Bearer user-A",
            "Bearer user-B",
            "Bearer static",
        ]
        assert all(r["actor"] is None for r in state.records)


# ---------------------------------------------------------------------------
# 8. 注入防御：非法用户令牌不得进入请求头
# ---------------------------------------------------------------------------


async def _scenario_injection():
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    state = GatewayState("gw-inject")
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_streamable_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-inject",
            url=gateway_url + "/mcp",
            transport="streamable-http",
            dynamic_token_url=keycloak_url + "/token/aud-inj",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-inject", entry["dynamic_token_url"])

        client = StreamableHttpClient(cfg)
        try:
            with _turn("Bearer user-A"):
                assert await client.connect(timeout=10) is True
            with _turn("Bearer user-A\r\nX-Evil: 1"):
                assert await client.call_tool("whoami", {}, timeout=10) == "static"
        finally:
            await client.disconnect(timeout=5)

        tool_calls = [
            r for r in state.records if r["jsonrpc_method"] == "tools/call"
        ]
        assert tool_calls[-1]["authorization"] == "Bearer static"
        assert all("x-evil" not in r for r in state.records)


async def _scenario_unregister():
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    state = GatewayState(
        "gw-evict",
        accepted_users={"Bearer user-A", "Bearer static"},
        # 注销后该网关按普通 MCP 服务工作（无 actor token）
    )
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_streamable_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-evict",
            url=gateway_url + "/mcp",
            transport="streamable-http",
            dynamic_token_url=keycloak_url + "/token/aud-ev",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-evict", entry["dynamic_token_url"])

        client = StreamableHttpClient(cfg)
        with _turn("Bearer user-A"):
            assert await client.connect(timeout=10) is True
            assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
        assert any(p._server_id == "gw-evict" for p in dt._ACTIVE_PROVIDERS)

        # 与生产注销顺序一致：先关闭 MCP 客户端，再 unmark 逐出 provider
        await client.disconnect(timeout=5)
        dt.unmark_dynamic_token_server("gw-evict")
        assert not dt.is_dynamic_token_server("gw-evict")
        assert not any(p._server_id == "gw-evict" for p in dt._ACTIVE_PROVIDERS)
        assert all(provider.server_id != "gw-evict" for provider in dt._ACTIVE_PROVIDERS)

        # 注销后重新连接：无 actor token、保留静态 Authorization（普通 MCP 语义）
        client_static = StreamableHttpClient(cfg)
        try:
            with _turn("Bearer user-A"):
                assert await client_static.connect(timeout=10) is True
                # 普通 MCP 语义：请求级用户令牌不覆盖静态凭据
                assert await client_static.call_tool("whoami", {}, timeout=10) == "static"
        finally:
            await client_static.disconnect(timeout=5)
        last = _last_tool_call(state)
        assert last["authorization"] == "Bearer static"
        assert last["actor"] is None


# ---------------------------------------------------------------------------
# 11. 并发 SSE 重连：发起者凭据不得被等待者覆盖
# ---------------------------------------------------------------------------


async def _scenario_sse_concurrent_reconnect():
    """C 发起重连、D 随后加入等待：本次重连必须使用 C 的令牌。

    回归：捕获值原先写在 SseClient 共享实例属性上，D 会覆盖 C；模拟网关
    只允许 C 时，两条重连都会用 D 而被 401。修复后 C 的令牌随本次 _submit
    命令进入 owner task，D 只等待同一 future，不提交新命令。
    """
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient

    state = GatewayState(
        "gw-sse-concurrent",
        accepted_users={"Bearer user-C"},
    )
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_sse_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-sse-concurrent",
            url=gateway_url + "/sse",
            transport="sse",
            dynamic_token_url=keycloak_url + "/token/aud-sse-c",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server(
            "gw-sse-concurrent", entry["dynamic_token_url"]
        )
        client = SseClient(cfg)
        try:
            with _turn("Bearer user-C"):
                assert await client.connect(timeout=10) is True

            state.records.clear()

            async def reconnect_as(user: str) -> bool:
                with _turn(user):
                    return await client.reconnect(timeout=10)

            first = asyncio.create_task(reconnect_as("Bearer user-C"))
            # C 已进入 reconnect（future 已建立并提交命令）后再让 D 加入等待
            for _ in range(200):
                if getattr(client, "_reconnect_future", None) is not None:
                    break
                await asyncio.sleep(0)
            second = asyncio.create_task(reconnect_as("Bearer user-D"))
            results = await asyncio.gather(first, second)

            # D 等待同一次重连，两条都观察到 C 的成功结果
            assert results == [True, True]
            with _turn("Bearer user-C"):
                assert await client.call_tool("whoami", {}, timeout=10) == "user-C"
        finally:
            await client.disconnect(timeout=5)

        assert state.rejections == []
        get_sse = [r for r in state.records if r["path"] == "/sse"]
        assert get_sse and all(
            r["authorization"] == "Bearer user-C" for r in get_sse
        )
        initialize = [r for r in state.records if r["jsonrpc_method"] == "initialize"]
        assert initialize and all(
            r["authorization"] == "Bearer user-C" for r in initialize
        )


# ---------------------------------------------------------------------------
# 12. 连接级回收：断开后 provider / token HTTP 客户端不再滞留
# ---------------------------------------------------------------------------


async def _scenario_provider_lifecycle():
    """连接 + 两次重连 + 断开：每个旧 provider 随会话关闭即回收。"""
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient

    state = GatewayState("gw-lifecycle")
    async with _unused_token_endpoint() as keycloak_url, _serve(
        build_sse_gateway(state)
    ) as gateway_url:
        dt.apply_mcp_dynamic_token_patch()
        entry = _entry(
            name="gw-lifecycle",
            url=gateway_url + "/sse",
            transport="sse",
            dynamic_token_url=keycloak_url + "/token/aud-life",
        )
        cfg = _cfg(entry)
        assert dt.mark_dynamic_token_server("gw-lifecycle", entry["dynamic_token_url"])

        client = SseClient(cfg)
        providers = []
        try:
            with _turn("Bearer user-A"):
                assert await client.connect(timeout=10) is True
                assert await client.call_tool("whoami", {}, timeout=10) == "user-A"
                providers.append(client._session._write_stream._provider)
                for _ in range(2):
                    assert await client.reconnect(timeout=10) is True
                    providers.append(client._session._write_stream._provider)
                # 重连时旧会话关闭 → 旧 provider 已回收，只保留当前连接
                live = [
                    p for p in dt._ACTIVE_PROVIDERS if p._server_id == "gw-lifecycle"
                ]
                assert len(live) == 1
                assert len({id(p) for p in providers}) == 3
                for old in providers[:-1]:
                    assert not old._pending_turn_tokens
        finally:
            await client.disconnect(timeout=5)

        assert not [
            p for p in dt._ACTIVE_PROVIDERS if p._server_id == "gw-lifecycle"
        ]
        assert all(provider.server_id != "gw-lifecycle" for provider in dt._ACTIVE_PROVIDERS)
        for provider in providers:
            assert not provider._pending_turn_tokens


# ---------------------------------------------------------------------------
# 进程隔离运行器
#
# 为什么每个场景单独起子进程：当前环境（Windows + Python 3.12 + 该版本 mcp
# SDK）下，一个 streamable-http 会话在**保持连接期间真实等待**后再关闭，
# 会让同进程内下一个 MCP 会话在建连 initialize 时挂死（不加载本补丁、仅用
# 裸 mcp.ClientSession 也可复现，属 SDK/运行时问题）。E2E 每个场景都会
# 起真实 uvicorn + MCP 服务，互相之间没有共享状态需求，因此用子进程隔离
# 保证套件可稳定整体运行；场景内的断言仍然覆盖完整真实链路。
# ---------------------------------------------------------------------------

_E2E_CHILD_ENV = "JIUWENSWARM_MCP_E2E_CHILD"
_E2E_FILE = str(Path(__file__).resolve())
_E2E_ROOT = str(Path(__file__).resolve().parents[2])

SCENARIOS: dict[str, tuple[Any, bool]] = {
    "full_chain_registration": (_scenario_full_chain, True),
    "team_rounds_http": (partial(_scenario_team_rounds, "streamable-http"), True),
    "team_rounds_sse": (partial(_scenario_team_rounds, "sse"), True),
    "team_placeholder_http": (partial(_scenario_team_placeholder, "streamable-http"), True),
    "team_placeholder_sse": (partial(_scenario_team_placeholder, "sse"), True),
    "multiturn_user_switch": (_scenario_multiturn, True),
    "concurrent_sessions": (_scenario_concurrent, True),
    "sse_reconnect": (_scenario_sse, True),
    "user_token_injection": (_scenario_injection, True),
    "unregister_eviction": (_scenario_unregister, True),
    "sse_concurrent_reconnect": (_scenario_sse_concurrent_reconnect, True),
    "provider_lifecycle": (_scenario_provider_lifecycle, True),
}


@pytest.mark.parametrize("scenario_name", list(SCENARIOS))
def test_enterprise_e2e_scenario(scenario_name: str) -> None:
    scenario, is_async = SCENARIOS[scenario_name]
    if os.environ.get(_E2E_CHILD_ENV) == "1":
        if is_async:
            asyncio.run(scenario())
        else:
            scenario()
        return

    node_id = f"{_E2E_FILE}::test_enterprise_e2e_scenario[{scenario_name}]"
    env = dict(os.environ)
    env[_E2E_CHILD_ENV] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            node_id,
            "-o",
            "addopts=",
            "-q",
            "-W",
            "ignore::SyntaxWarning",
        ],
        cwd=_E2E_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    assert proc.returncode == 0, (
        f"E2E scenario {scenario_name!r} failed (exit={proc.returncode})\n"
        f"--- stdout ---\n{proc.stdout[-6000:]}\n"
        f"--- stderr ---\n{proc.stderr[-4000:]}"
    )
