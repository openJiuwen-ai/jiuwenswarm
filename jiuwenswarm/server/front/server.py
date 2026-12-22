# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Lightweight AgentServer Front WebSocket listener."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES
from jiuwenswarm.server.front import ws_auth
from jiuwenswarm.server.front.admission import ExecutionAdmission, RuntimeBackend
from jiuwenswarm.server.front.connection import ConnectionHandler, process_handshake
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.front.request_registry import RequestRegistry
from jiuwenswarm.server.front.router import MethodRouter
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState

logger = logging.getLogger(__name__)
_wire_logger = logging.getLogger(f"{__name__}.wire")
_wire_logger.setLevel(logging.INFO)


def _build_legacy_auth_protocol() -> type[Any] | None:
    """Legacy protocol subclass that carries the peer into admission.

    The legacy ``serve`` option callback only receives ``(path, headers)`` and
    cannot see the transport peer, so the subclass overrides the protocol's
    ``process_request`` method to run the shared admission with
    ``self.remote_address`` (the origin check lives inside the same flow).
    Returns ``None`` when the legacy server API is unavailable (websockets >= 16).
    """
    try:
        from websockets.legacy.server import WebSocketServerProtocol
    except ImportError:  # pragma: no cover - websockets >= 16 drops the legacy API
        return None

    class _AuthServerProtocol(WebSocketServerProtocol):
        async def process_request(self, path: str, request_headers: Any) -> Any:
            return await process_handshake(
                path, request_headers, peer_address=self.remote_address
            )

    return _AuthServerProtocol


class AgentServerFront:
    """Owns the Gateway-facing port. Does not construct Agent Runtime."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18092,
        *,
        readiness: Readiness | None = None,
        forwarder: EventForwarder | None = None,
        ping_interval: float | None = 30.0,
        ping_timeout: float | None = 300.0,
    ) -> None:
        self._host = host
        self._port = port
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self.readiness = readiness or Readiness()
        self.registry = RequestRegistry()
        self.forwarder = forwarder if forwarder is not None else EventForwarder()
        self.admission = ExecutionAdmission(
            self.readiness,
            registry=self.registry,
            forwarder=self.forwarder,
        )
        self.router = MethodRouter(
            self.readiness, self.admission, forwarder=self.forwarder
        )
        self.connection = ConnectionHandler(
            self.readiness,
            self.router,
            self.admission,
            forwarder=self.forwarder,
        )
        self._server: Any = None
        self._websocket_shutdown_deadline: float | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    def attach_runtime_backend(self, backend: RuntimeBackend) -> None:
        if self.connection.current_ws is not None and self.connection.current_send_lock is not None:
            backend.attach_gateway_connection(
                self.connection.current_ws,
                self.connection.current_send_lock,
            )
        self.admission.attach_backend(backend)

    async def start(self) -> None:
        if self._server is not None:
            logger.warning("[Front] 服务端已在运行")
            return
        self._websocket_shutdown_deadline = None
        # Invalid security.ws_auth.mode values must refuse startup; a broken
        # credential file is logged here and rejects credential-required
        # handshakes afterwards.
        ws_auth.ensure_startup_auth(self._host, "Front")
        try:
            from websockets.legacy.server import serve as legacy_serve

            serve_kwargs: dict[str, Any] = {}
            protocol_cls = _build_legacy_auth_protocol()
            if protocol_cls is not None:
                serve_kwargs["create_protocol"] = protocol_cls
            self._server = await legacy_serve(
                self.connection,
                self._host,
                self._port,
                logger=_wire_logger,
                process_request=process_handshake,
                ping_interval=self._ping_interval,
                ping_timeout=self._ping_timeout,
                max_size=AGENT_WS_MAX_MESSAGE_BYTES,
                **serve_kwargs,
            )
        except ImportError:
            import websockets

            self._server = await websockets.serve(
                self.connection,
                self._host,
                self._port,
                logger=_wire_logger,
                process_request=process_handshake,
                ping_interval=self._ping_interval,
                ping_timeout=self._ping_timeout,
                max_size=AGENT_WS_MAX_MESSAGE_BYTES,
            )
        self.activate_control()
        logger.info("[Front] 已启动: ws://%s:%s", self._host, self._port)

    def activate_control(self) -> None:
        """Start control queries once the first Gateway transport is bound."""
        # A resident Worker can finish reattachment before Front's import/bind.
        # Only initialize Front state; never erase an already received ready,
        # degraded or capability-progress signal.
        if self.readiness.state in {
            ReadinessState.STARTING, ReadinessState.TRANSPORT_READY, ReadinessState.CONTROL_READY,
        }:
            self.readiness.mark_transport_ready()
            self.readiness.mark_control_ready()
            self.readiness.mark_runtime_warming()
        self.router.start_control_warmup()

    def begin_drain(self) -> None:
        """Reject new execution while keeping transport/control responses."""
        self.readiness.mark_draining()
        from jiuwenswarm.server.worker.websocket_drain import close_for_drain

        if self._server is not None:
            close_for_drain(self._server)

    async def drain(self, *, timeout: float = 5.0) -> None:
        """Keep accepted requests and their reply transport alive until the deadline."""
        self.begin_drain()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(timeout, 0.0)
        if self._websocket_shutdown_deadline is not None:
            deadline = min(deadline, self._websocket_shutdown_deadline)
        self._websocket_shutdown_deadline = deadline
        try:
            while self.registry.snapshot() and loop.time() < deadline:
                await asyncio.sleep(min(0.01, max(deadline - loop.time(), 0.0)))
        finally:
            self.admission.detach_backend()

    async def send_push(self, payload: dict[str, Any]) -> bool:
        """Encode a business push and report whether its original frame was sent."""
        try:
            wire = build_server_push_wire(payload)
            return await self.forwarder.send(wire)
        except Exception:
            logger.exception("[Front] server push failed: request_id=%s", payload.get("request_id"))
            return False

    async def stop(self) -> None:
        from jiuwenswarm.server.agent_http_server import stop_http_server

        deadline = asyncio.get_running_loop().time() + 2.5
        if self._websocket_shutdown_deadline is not None:
            deadline = min(deadline, self._websocket_shutdown_deadline)
        await stop_http_server()
        await self.router.close_control_warmup()
        if self._server is None:
            return
        from jiuwenswarm.server.worker.websocket_drain import drain_server, wait_closed

        await drain_server(self._server, timeout=0.0, deadline=deadline)
        self._server.close()
        await wait_closed(self._server, deadline=deadline)
        self._server = None
        logger.info("[Front] 已停止")
