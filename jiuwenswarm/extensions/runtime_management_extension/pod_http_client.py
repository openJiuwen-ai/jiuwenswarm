# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""扩展包内部的 HTTP/SSE 发送。只给 runtime 客户端调用，不是单独可选的客户端。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from agent_gateway.routing.agent_client import (
    AGENT_REQUEST_TIMEOUT_SECONDS,
    AgentServerClient,
)

from e2a.constants import (
    E2A_RESPONSE_KIND_ACP_OUTPUT_REQUEST,
    E2A_WIRE_SERVER_PUSH_KEY,
)
from e2a.models import E2AEnvelope
from e2a.wire_codec import parse_agent_server_wire_chunk
from jiuwenswarm.common.schema.agent import AgentResponse, AgentResponseChunk
from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig
from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
    HttpMethodNotHandled,
    RestAssemblyError,
    assemble_rest_request,
    normalize_agent_http_base,
)

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    """读进程级环境变量并转 int；非数字/≤0 时回退默认值。"""
    try:
        value = int(float(os.getenv(name, "").strip()))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


_CONNECT_TIMEOUT_SECONDS = 10.0
# 流式响应读超时（秒）：连续该时长无字节视为半开/卡死连接，主动断开，避免
# AgentServer 无响应时网关协程与连接无限期挂起（原 read=None 即无超时）。
_STREAM_READ_TIMEOUT = 600.0
_PUSH_RETRY_SECONDS = 3.0
# 企业按 Pod 订阅：连续 TCP 失败才停，避免活 Pod 闪断被立刻 drop。
_PUSH_MAX_CONNECT_FAILURES = _env_int("PUSH_MAX_CONNECT_FAILURES", 3)
# 与 WebSocketAgentServerClient._delayed_cleanup_cancelled_request_id 对齐。
_CANCELLED_RID_TTL_SECONDS = 2.0
# 合成的"推送循环已终止"事件的 event_type。Gateway 识别此值后向前端 SSE
# 发一条连接断开提示，让前端能感知并重建 SSE，而不是无限挂等（issue #115
# 现象 1：events/stream 失败 3 次后直接丢弃客户端，前端无感知）。
_PUSH_TERMINATED_EVENT_TYPE = "gateway.push_terminated"


async def _assemble_with_expert_packages(envelope: E2AEnvelope, api_root: str):
    """企业版按这只 bot 的模板槽组头。个人版直接组请求。"""
    from agent_gateway.enterprise.edition import is_enterprise

    if not is_enterprise():
        return assemble_rest_request(envelope, base_url=api_root)
    from agent_gateway.enterprise.capabilities.experts.allowlist import bind_outbound_allowlist
    from agent_gateway.enterprise.capabilities.experts.bound_packages import packages_for_bot
    from jiuwenswarm.common.request_identity import web_routing_identity

    bot_id = web_routing_identity(envelope.channel_context).get("bot_id", "")
    packages = await packages_for_bot(bot_id)
    with bind_outbound_allowlist(packages):
        return assemble_rest_request(envelope, base_url=api_root)


def _http_method_not_handled(envelope: E2AEnvelope, message: str) -> AgentResponse:
    """没有专用网址时直接回给调用方，不再发往 Agent。"""
    return AgentResponse(
        request_id=str(envelope.request_id or ""),
        channel_id=str(envelope.channel or "web"),
        ok=False,
        payload={"error": message, "code": "HTTP_METHOD_NOT_HANDLED"},
    )


def _http_method_not_handled_chunk(
    envelope: E2AEnvelope, message: str
) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=str(envelope.request_id or ""),
        channel_id=str(envelope.channel or "web"),
        payload={"error": message, "code": "HTTP_METHOD_NOT_HANDLED"},
        is_complete=True,
    )


def _rest_assembly_bad_request(envelope: E2AEnvelope, message: str) -> AgentResponse:
    """路径占位符缺失等入参错误：返回 BAD_REQUEST，由 Web HTTP 映射为 400。"""
    return AgentResponse(
        request_id=str(envelope.request_id or ""),
        channel_id=str(envelope.channel or "web"),
        ok=False,
        payload={"error": message, "code": "BAD_REQUEST"},
    )


def _rest_assembly_bad_request_chunk(
    envelope: E2AEnvelope, message: str
) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=str(envelope.request_id or ""),
        channel_id=str(envelope.channel or "web"),
        payload={"error": message, "code": "BAD_REQUEST"},
        is_complete=True,
    )


def http_unary_to_agent_response(
    payload: dict[str, Any],
    *,
    channel_id: str,
    request_id: str,
) -> AgentResponse:
    """拆 Agent HTTP ``{ok, data, error}``，不要喂给 ``parse_agent_server_wire_unary``。"""
    rid = str(payload.get("request_id") or request_id)
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    ok = bool(payload.get("ok", False))
    if ok:
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            pl: dict[str, Any] = dict(data["result"])
        elif isinstance(data, dict):
            pl = dict(data)
        elif data is None:
            pl = {}
        else:
            pl = {"content": data}
        return AgentResponse(
            request_id=rid,
            channel_id=channel_id,
            ok=True,
            payload=pl,
            metadata=meta or None,
        )

    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    code = err.get("code")
    if not code and isinstance(details, dict):
        code = details.get("code")
    pl = {"error": err.get("message"), "code": code}
    if isinstance(details, dict):
        for key, value in details.items():
            pl.setdefault(key, value)
    return AgentResponse(
        request_id=rid,
        channel_id=channel_id,
        ok=False,
        payload=pl,
        metadata=meta or None,
    )


async def iter_sse_data_frames(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """解析 SSE：丢掉 ``: keepalive``，产出 ``data:`` JSON 对象。"""
    data_lines: list[str] = []

    def _flush() -> dict[str, Any] | None:
        nonlocal data_lines
        if not data_lines:
            return None
        raw = "\n".join(data_lines)
        data_lines = []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[HttpSseAgentServerClient] SSE data 非 JSON，已丢弃")
            return None
        return parsed if isinstance(parsed, dict) else None

    async for line in response.aiter_lines():
        text = line.rstrip("\r")
        if text == "":
            frame = _flush()
            if frame is not None:
                yield frame
            continue
        if text.startswith(":"):
            continue
        if text.startswith("event:"):
            continue
        if text.startswith("data:"):
            data_lines.append(text[5:].lstrip())
            continue
    frame = _flush()
    if frame is not None:
        yield frame


class HttpSseAgentServerClient(AgentServerClient):
    """按 REST 表发 HTTP；流式读 SSE；打断走另一条 POST，不与 SSE 共用锁。"""

    def __init__(
        self,
        *,
        timeout_s: float = AGENT_REQUEST_TIMEOUT_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        link_mtls_config: LinkMTLSConfig | None = None,
        retry_push_connect: bool = True,
    ) -> None:
        self._timeout_s = float(timeout_s)
        self._http = http_client
        self._owns_http = http_client is None
        self._base_url: str | None = None
        self._api_root: str | None = None
        self._server_ready = False
        self._running = False
        self._on_server_push: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._push_task: asyncio.Task[None] | None = None
        self._push_ready = asyncio.Event()
        self._push_handlers: set[asyncio.Task[None]] = set()
        self._stream_lock = asyncio.Lock()
        # Only tracks streams that have finished or been explicitly abandoned so
        # late residual SSE frames of *that* request_id can be dropped. A new
        # stream must never cancel another in-flight stream: steer/supplemental
        # chat.send shares the parent session and delivers chat.input_received
        # on the parent SSE (personal-edition WS multiplexes the same way).
        self._cancelled_request_ids: set[str] = set()
        self._link_mtls = link_mtls_config
        # False：连续 TCP 失败后停（企业按 Pod IP）。True：继续重连（开源固定 URL）。
        self._retry_push_connect = retry_push_connect
        self._push_connect_failures = 0

    def _link_config(self) -> LinkMTLSConfig:
        if self._link_mtls is None:
            self._link_mtls = LinkMTLSConfig.from_env()
        return self._link_mtls

    def _request_headers(self, headers: dict[str, str] | None = None) -> dict[str, str]:
        merged = dict(headers or {})
        merged.update(self._link_config().binding_headers())
        # Never forward a caller-supplied service credential.
        merged = {k: v for k, v in merged.items() if k.lower() != "x-agent-rpc-token"}
        if not self._link_config().enforced:
            token = os.getenv("JIUWENSWARM_AGENT_RPC_TOKEN", "").strip()
            if token:
                merged["X-Agent-RPC-Token"] = token
        return merged

    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        return None

    def set_server_push_handler(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]] | None
    ) -> None:
        self._on_server_push = handler
        self._start_push_loop()

    def add_push_done_callback(
        self, callback: Callable[[asyncio.Task[None]], None]
    ) -> None:
        """Observe push-loop exit without poking ``_push_task``."""
        task = self._push_task
        if isinstance(task, asyncio.Task):
            task.add_done_callback(callback)

    def _start_push_loop(self) -> None:
        task = self._push_task
        if task is not None and task.done():
            self._push_task = None
        if self._on_server_push is not None and self._running and self._push_task is None:
            self._push_task = asyncio.create_task(self._push_loop(), name="agent-http-push")

    @property
    def server_ready(self) -> bool:
        return self._server_ready

    async def wait_push_ready(self) -> None:
        """Wait for server-side subscriber registration, not just HTTP headers."""
        await asyncio.wait_for(self._push_ready.wait(), timeout=_CONNECT_TIMEOUT_SECONDS)

    async def _handle_push(
        self,
        handler: Callable[[dict[str, Any]], Awaitable[None]],
        frame: dict[str, Any],
    ) -> None:
        try:
            await handler(frame)
        except Exception:
            logger.exception("[HttpSseAgentServerClient] server_push 处理失败")

    def _ensure_http(self) -> httpx.AsyncClient:
        if self._http is None:
            link_mtls = self._link_config()
            max_conns = _env_int("GATEWAY_AGENT_HTTP_MAX_CONNECTIONS", 200)
            max_keepalive = _env_int("GATEWAY_AGENT_HTTP_MAX_KEEPALIVE", 20)
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout_s, connect=_CONNECT_TIMEOUT_SECONDS),
                limits=httpx.Limits(max_connections=max_conns, max_keepalive_connections=max_keepalive),
                follow_redirects=False,
                trust_env=False,
                **link_mtls.client_kwargs(role="agentserver"),
            )
            self._owns_http = True
        return self._http

    def _resolve_api_root(self, base_url: str | None) -> str:
        if base_url:
            # 企业路由可能直接给某个 Pod 的地址，不先走 connect。
            # 强制模式时这里同样改地址，避免用明文 HTTP 绕过。
            base_url = self._link_config().resolve_endpoint(base_url, role="agentserver")
            return normalize_agent_http_base(base_url)
        if not self._running or not self._api_root:
            raise RuntimeError("未连接 AgentServer HTTP，请先调用 connect(uri)")
        return self._api_root

    async def connect(self, uri: str) -> None:
        uri = self._link_config().resolve_endpoint(uri, role="agentserver")
        if self._running:
            await self.disconnect()
        scheme = (urlsplit(uri).scheme or "").lower()
        if scheme not in {"http", "https"}:
            raise RuntimeError(
                "gateway.agent_client.type=http 需要 AGENT_SERVER_URL 为 http(s)://… "
                f"（当前 {uri!r}）。不要打 WS 口。Agent 须已开 http_server。"
            )
        self._base_url = uri.rstrip("/")
        self._api_root = normalize_agent_http_base(uri)
        self._link_config().require_secure_url(uri, label="AgentServer URL")
        self._ensure_http()
        health_url = f"{self._api_root}/health"
        logger.info("[HttpSseAgentServerClient] 正在连接: %s", health_url)
        response = await self._http.get(
            health_url,
            headers=self._request_headers({"Accept": "application/json"}),
        )
        payload: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:  # noqa: BLE001
            payload = {}
        if response.status_code >= 400 or not payload.get("ok", False):
            raise RuntimeError(
                f"AgentServer HTTP health 失败: status={response.status_code} url={health_url} "
                "确认 Agent 已开 http_server.enabled / AGENT_HTTP_ENABLED"
            )
        self._server_ready = True
        self._running = True
        self._push_connect_failures = 0
        logger.info("[HttpSseAgentServerClient] health ok: %s", health_url)
        self._start_push_loop()

    async def disconnect(self) -> None:
        self._running = False
        self._server_ready = False
        self._push_ready.clear()
        task = self._push_task
        self._push_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        handlers = list(self._push_handlers)
        for handler_task in handlers:
            handler_task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        self._push_handlers.clear()
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None
        self._base_url = None
        self._api_root = None
        self._cancelled_request_ids.clear()
        logger.info("[HttpSseAgentServerClient] 已断开")

    async def send_request(
        self, envelope: E2AEnvelope, *, base_url: str | None = None
    ) -> AgentResponse:
        api_root = self._resolve_api_root(base_url)
        envelope.is_stream = False
        try:
            assembled = await _assemble_with_expert_packages(envelope, api_root)
        except HttpMethodNotHandled as exc:
            logger.info(
                "[E2A][out][http][unary] request_id=%s method=%s 没有 HTTP 处理",
                envelope.request_id,
                envelope.method,
            )
            return _http_method_not_handled(envelope, str(exc))
        except RestAssemblyError as exc:
            logger.info(
                "[E2A][out][http][unary] request_id=%s method=%s REST 组装失败: %s",
                envelope.request_id,
                envelope.method,
                exc,
            )
            return _rest_assembly_bad_request(envelope, str(exc))
        http = self._ensure_http()
        channel_id = str(envelope.channel or "web")
        rid = str(envelope.request_id or "")
        logger.info(
            "[E2A][out][http][unary] request_id=%s method=%s %s %s rpc=%s",
            rid,
            envelope.method,
            assembled.verb,
            assembled.url,
            assembled.used_rpc_fallback,
        )
        response = await http.request(
            assembled.verb,
            assembled.url,
            headers=self._request_headers(assembled.headers),
            json=assembled.json_body,
            params=assembled.query,
        )
        _raise_for_pod_http_error(response, base_url=base_url)
        payload = _response_json(response, request_id=rid)
        return http_unary_to_agent_response(
            payload, channel_id=channel_id, request_id=rid
        )

    def _is_stream_cancelled(self, rid: str) -> bool:
        return bool(rid) and rid in self._cancelled_request_ids

    async def _mark_stream_cancelled(self, rid: str) -> None:
        """Mark one finished stream so only *its* late residual frames are dropped."""
        if not rid:
            return
        async with self._stream_lock:
            already = rid in self._cancelled_request_ids
            self._cancelled_request_ids.add(rid)
        if not already:
            asyncio.create_task(self._delayed_cleanup_cancelled_request_id(rid))

    async def _delayed_cleanup_cancelled_request_id(self, rid: str) -> None:
        try:
            await asyncio.sleep(_CANCELLED_RID_TTL_SECONDS)
            async with self._stream_lock:
                self._cancelled_request_ids.discard(rid)
        except Exception:
            logger.exception(
                "[HttpSseAgentServerClient] 清理已取消标记失败: request_id=%s",
                rid,
            )

    def _should_drop_stream_chunk(self, *, envelope_rid: str, chunk_rid: str) -> bool:
        if self._is_stream_cancelled(envelope_rid) or self._is_stream_cancelled(chunk_rid):
            return True
        return False

    async def send_request_stream(
        self, envelope: E2AEnvelope, *, base_url: str | None = None
    ) -> AsyncIterator[AgentResponseChunk]:
        api_root = self._resolve_api_root(base_url)
        envelope.is_stream = True
        try:
            assembled = await _assemble_with_expert_packages(envelope, api_root)
        except HttpMethodNotHandled as exc:
            logger.info(
                "[E2A][out][http][stream] request_id=%s method=%s 没有 HTTP 处理",
                envelope.request_id,
                envelope.method,
            )
            yield _http_method_not_handled_chunk(envelope, str(exc))
            return
        except RestAssemblyError as exc:
            logger.info(
                "[E2A][out][http][stream] request_id=%s method=%s REST 组装失败: %s",
                envelope.request_id,
                envelope.method,
                exc,
            )
            yield _rest_assembly_bad_request_chunk(envelope, str(exc))
            return
        http = self._ensure_http()
        channel_id = str(envelope.channel or "web")
        rid = str(envelope.request_id or "")
        logger.info(
            "[E2A][out][http][stream] request_id=%s method=%s %s %s rpc=%s",
            rid,
            envelope.method,
            assembled.verb,
            assembled.url,
            assembled.used_rpc_fallback,
        )
        # Concurrent streams for the same session must coexist (parent chat +
        # steer short receipt). Never cancel a peer stream when opening another.
        timeout = httpx.Timeout(_STREAM_READ_TIMEOUT, connect=_CONNECT_TIMEOUT_SECONDS)
        try:
            async with http.stream(
                assembled.verb,
                assembled.url,
                headers=self._request_headers(assembled.headers),
                json=assembled.json_body,
                params=assembled.query,
                timeout=timeout,
            ) as response:
                _raise_for_pod_http_error(response, base_url=base_url)
                if response.status_code >= 400:
                    body = await response.aread()
                    payload = _bytes_json(body, request_id=rid)
                    err = http_unary_to_agent_response(
                        payload, channel_id=channel_id, request_id=rid
                    )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=err.payload or {"error": "stream http error"},
                        is_complete=True,
                        metadata=err.metadata or {},
                    )
                    return
                async for frame in iter_sse_data_frames(response):
                    try:
                        chunk = parse_agent_server_wire_chunk(frame)
                    except Exception:
                        logger.exception(
                            "[HttpSseAgentServerClient] SSE 帧无法按 E2A chunk 解析 request_id=%s",
                            rid,
                        )
                        continue
                    if not chunk.channel_id:
                        chunk.channel_id = channel_id
                    chunk_rid = str(chunk.request_id or rid)
                    if self._should_drop_stream_chunk(
                        envelope_rid=rid, chunk_rid=chunk_rid
                    ):
                        logger.debug(
                            "[HttpSseAgentServerClient] 丢弃已取消流的残余 chunk: "
                            "request_id=%s chunk_request_id=%s",
                            rid,
                            chunk_rid,
                        )
                        continue
                    yield chunk
        except asyncio.CancelledError:
            logger.info("[HttpSseAgentServerClient] 流式接收被取消: request_id=%s", rid)
            raise
        finally:
            await self._mark_stream_cancelled(rid)

    async def _emit_push_terminated(self, reason: str) -> None:
        """Notify the upstream push handler that the push loop has terminated.

        Without this, the frontend SSE stays attached to a gateway that no
        longer has any source to push, so the user must manually refresh to
        rebuild the SSE (issue #115 现象 1). The synthesised wire frame uses
        the legacy chunk shape (``request_id``/``channel_id``/``payload``/
        ``is_complete``) so ``parse_agent_server_wire_chunk`` accepts it,
        and carries ``event_type=gateway.push_terminated`` for the gateway
        to detect and forward as a session-live notice.
        """
        handler = self._on_server_push
        if handler is None:
            return
        api_root = self._api_root or ""
        wire = {
            "request_id": f"push_terminated:{api_root}",
            "channel_id": "web",
            "is_complete": False,
            "payload": {
                "event_type": _PUSH_TERMINATED_EVENT_TYPE,
                "reason": reason,
                "api_root": api_root,
                "failures": self._push_connect_failures,
            },
        }
        try:
            await handler(wire)
        except Exception:
            logger.exception(
                "[HttpSseAgentServerClient] push_terminated 事件发送失败"
            )

    async def _push_loop(self) -> None:
        while self._running and self._on_server_push is not None:
            api_root = self._api_root
            if not api_root:
                logger.warning(
                    "[HttpSseAgentServerClient] events/stream 缺少 API 根路径，停止推送循环"
                )
                await self._emit_push_terminated("missing_api_root")
                return
            url = f"{api_root}/events/stream"
            try:
                http = self._ensure_http()
                timeout = httpx.Timeout(_STREAM_READ_TIMEOUT, connect=_CONNECT_TIMEOUT_SECONDS)
                async with http.stream(
                    "GET",
                    url,
                    headers=self._request_headers(
                        {"X-Jiuwen-Push-Consumer": "gateway"}
                    ),
                    timeout=timeout,
                ) as response:
                    self._push_connect_failures = 0
                    response.raise_for_status()
                    async for frame in iter_sse_data_frames(response):
                        if frame.get("event_type") == "gateway.push_ready":
                            self._push_ready.set()
                            continue
                        meta = frame.get("metadata")
                        if not (isinstance(meta, dict) and meta.get(E2A_WIRE_SERVER_PUSH_KEY)):
                            continue
                        frame_rid = str(frame.get("request_id") or "")
                        if self._is_stream_cancelled(frame_rid):
                            logger.debug(
                                "[HttpSseAgentServerClient] 丢弃已取消 rid 的 server_push: "
                                "request_id=%s",
                                frame_rid,
                            )
                            continue
                        handler = self._on_server_push
                        if handler is None:
                            continue
                        if frame.get("response_kind") != E2A_RESPONSE_KIND_ACP_OUTPUT_REQUEST:
                            await self._handle_push(handler, frame)
                            continue
                        # Keep reading cancellation RPCs while a sync dispatch runs.
                        task = asyncio.create_task(self._handle_push(handler, frame))
                        self._push_handlers.add(task)
                        task.add_done_callback(self._push_handlers.discard)
            except Exception as exc:  # noqa: BLE001
                if not self._running:
                    return
                if not self._retry_push_connect and isinstance(
                    exc, (httpx.ConnectError, httpx.ConnectTimeout)
                ):
                    self._push_connect_failures += 1
                    if self._push_connect_failures >= _PUSH_MAX_CONNECT_FAILURES:
                        logger.warning(
                            "[HttpSseAgentServerClient] events/stream 目标不可达，停止推送循环: "
                            "%s url=%s failures=%s",
                            exc,
                            url,
                            self._push_connect_failures,
                        )
                        await self._emit_push_terminated("connect_failures_exceeded")
                        self._running = False
                        self._server_ready = False
                        return
                logger.warning(
                    "[HttpSseAgentServerClient] events/stream 断开，%.0fs 后重连: %s",
                    _PUSH_RETRY_SECONDS,
                    exc,
                )
            else:
                if not self._running:
                    return
                logger.info(
                    "[HttpSseAgentServerClient] events/stream 结束，%.0fs 后重连",
                    _PUSH_RETRY_SECONDS,
                )
            finally:
                self._push_ready.clear()
            await asyncio.sleep(_PUSH_RETRY_SECONDS)


def _raise_for_pod_http_error(
    response: httpx.Response, *, base_url: str | None
) -> None:
    """企业按次指定 Pod 时，5xx/429 抛给编排换 Pod；开源钉死那台仍转成 ok=False。

    业务上的「找不到」保持 HTTP 200。HTTP 404 不换机：它也可能是资源不存在，
    旧进程缺网址靠重启 AgentServer，不靠把 404 解释成这台 Pod 坏了。
    """
    if not base_url:
        return
    if response.status_code >= 500 or response.status_code == 429:
        response.raise_for_status()


def _response_json(response: httpx.Response, *, request_id: str) -> dict[str, Any]:
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            return parsed
    except Exception:  # noqa: BLE001
        pass
    return {
        "request_id": request_id,
        "ok": False,
        "error": {
            "code": "HTTP_ERROR",
            "message": f"status={response.status_code} non-json body",
            "details": {},
        },
    }


def _bytes_json(body: bytes, *, request_id: str) -> dict[str, Any]:
    try:
        parsed = json.loads(body.decode("utf-8") or "{}")
        if isinstance(parsed, dict):
            return parsed
    except Exception:  # noqa: BLE001
        pass
    return {
        "request_id": request_id,
        "ok": False,
        "error": {"code": "HTTP_ERROR", "message": "stream open failed", "details": {}},
    }
