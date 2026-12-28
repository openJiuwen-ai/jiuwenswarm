# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request-scoped HTTP reply channel for the same Front router as WebSocket."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.wire_codec import parse_agent_server_wire_chunk, parse_agent_server_wire_unary
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.front.router import MethodRouter
from jiuwenswarm.server.gateway_push.http_hub import get_http_push_hub
from jiuwenswarm.server.gateway_push.wire import is_cron_command
from jiuwenswarm.server.http_chat import is_http_chat_method
from jiuwenswarm.server.transports.http_sink import SSESink, UnaryHTTPSink

if TYPE_CHECKING:
    from starlette.requests import Request


class HTTPReply:
    """Translate E2A frames without taking ownership of session state."""

    def __init__(self, request: AgentRequest, sink: SSESink | UnaryHTTPSink) -> None:
        self.request = request
        self.sink = sink
        self.response: AgentResponse | None = None
        self.headers: dict[str, str] | None = None

    @staticmethod
    def _is_committed_web_status(wire: dict[str, Any], metadata: dict[str, Any]) -> bool:
        if wire.get("channel") != "web" or not wire.get("session_id") or metadata.get("delivery_scope"):
            return False
        body = wire.get("body") or {}
        return (
            body.get("event_type") == "chat.processing_status"
            and type(metadata.get("runtime_state_revision")) is int
        )

    async def send_e2a_frame(self, wire: dict[str, Any]) -> bool:
        metadata = wire.get("metadata") or {}
        if metadata.get(E2A_WIRE_SERVER_PUSH_KEY):
            # Cron commands target Gateway even when they share the live chat's request ID.
            if is_cron_command(wire):
                return get_http_push_hub().publish(wire) > 0
            matches_stream = self.request.is_stream and wire.get("request_id") == self.request.request_id
            if self._is_committed_web_status(wire, metadata):
                # A refreshed page subscribes to session live. Relay only the
                # committed status, leaving the original stream frame intact.
                live = {**wire, "metadata": {**metadata, "delivery_scope": "session_live"}}
                delivered = get_http_push_hub().publish(live)
                if not matches_stream:
                    return delivered > 0
            session_id = wire.get("session_id")
            other_session = session_id and session_id != self.request.session_id
            if not matches_stream or other_session or metadata.get("delivery_scope") == "session_live":
                return get_http_push_hub().publish(wire) > 0
        if not wire.get("is_stream"):
            self.response = parse_agent_server_wire_unary(wire)
            await self.sink.send_response(self.response)
            return True
        chunk = parse_agent_server_wire_chunk(wire)
        return await self.sink.send_chunk(chunk, sequence=int(wire.get("sequence") or 0))


class FrontHTTPServices(AppServices):
    """Adapt the REST contract to Front. Runtime services remain in the Worker."""

    def __init__(self, router: MethodRouter) -> None:
        super().__init__()
        self.router = router
        self.asset_publish = self._publish

    async def _publish(self, request: AgentRequest, transport: Request) -> AgentResponse:
        reply = HTTPReply(request, UnaryHTTPSink())
        # Preserve only the internal header for the supervisor's second check.
        # WebSocket request_headers would also forward the secret over IPC.
        name = "X-Jiuwen-Gateway-Internal"
        values = transport.headers.getlist(name)
        if len(values) == 1:
            reply.headers = {name: values[0]}
        await self.router.dispatch(reply, request, asyncio.Lock())
        if reply.response is None:
            raise RuntimeError("Missing asset publish response")
        return reply.response

    async def dispatch(self, ctx: RequestContext) -> None:
        reply = HTTPReply(ctx.request, ctx.sink)
        if not isinstance(ctx.sink, SSESink):
            await self.router.dispatch(reply, ctx.request, asyncio.Lock())
            return
        if is_http_chat_method(ctx.request.req_method):
            ctx.sink.configure_chat(ctx.request)
        keepalive = ctx.sink.open_stream_keepalive(ctx.request)
        keepalive.start()
        try:
            await self.router.dispatch(reply, ctx.request, asyncio.Lock())
        finally:
            await keepalive.stop()
