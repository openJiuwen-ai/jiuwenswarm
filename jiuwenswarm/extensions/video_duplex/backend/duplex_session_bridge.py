"""Authenticated vLLM media bridge; business tools use the shared task RPC."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

import websockets
from starlette.websockets import WebSocket, WebSocketDisconnect

from jiuwenswarm.runtime.tool_calls import (
    ToolCall,
    ToolCallCoordinator,
    ToolExecutionContext,
    ToolResult,
)

from .realtime_gateway import realtime_upstream_error
from .realtime_tools import qwen_omni_tools
from .tool_adapters.vllm_omni import VllmOmniConfig, VllmOmniToolAdapter

if TYPE_CHECKING:
    from .task_adapter import VideoSearchManager

logger = logging.getLogger(__name__)
VLLM_OMNI_PROXY_PATH = "/ws/video/vllm-omni"
PROXY_PATH = VLLM_OMNI_PROXY_PATH
_MEDIA_FIELDS = ("type", "audio", "video_frames", "format", "sample_rate_hz", "is_speech")


def connection_settings() -> dict:
    config = VllmOmniConfig.from_environment()
    config.endpoint()
    return {"model": config.model, "voice": ""}


async def issue_url(manager, ws, scope: str, instructions: str) -> str:
    registry = getattr(manager, "duplex_bridges", None)
    if registry is None:
        registry = manager.duplex_bridges = DuplexBridgeRegistry(manager)
    return await registry.issue(ws, scope, instructions)


def bind_websocket(plugin):
    async def serve(websocket):
        manager = getattr(plugin, "_task_manager", None)
        registry = getattr(manager, "duplex_bridges", None)
        if registry is None or not plugin.is_enabled():
            await websocket.close(code=1008)
            return
        await registry.serve(websocket)
    return serve


async def check_connection() -> None:
    await check_connection_for(VllmOmniConfig.from_environment())


async def check_connection_for(config: VllmOmniConfig) -> None:
    """Probe the duplex handshake for an explicit connection (no media data)."""
    headers = {"Authorization": "Bearer " + config.api_key} if config.api_key else {}
    async with websockets.connect(config.endpoint(), additional_headers=headers, close_timeout=1) as socket:
        async def send(event: dict) -> None:
            await socket.send(json.dumps(event))
        adapter = VllmOmniToolAdapter(send)
        await adapter.configure(tools(), config)
        async for raw in socket:
            event = json.loads(raw)
            error = realtime_upstream_error(event, config.api_key)
            if error:
                raise ValueError(f"The provider rejected the session: {error[1]}")
            if event.get("type") in {"session.created", "session.updated"}:
                adapter.adopt(event.get("session") or {}, tool_count=len(tools()))
                await send({"type": "session.close"})
                return
        raise ValueError("The upstream closed before confirming the duplex session")


async def close(manager) -> None:
    """Release this provider's tickets and await active bridge shutdown."""
    registry = getattr(manager, "duplex_bridges", None)
    if registry is not None:
        del manager.duplex_bridges
        await registry.close()


def tools() -> tuple[dict, ...]:
    return tuple({"type": "function", **item["function"]}
                 for item in qwen_omni_tools(queue_manager=True))


class ForwardedToolExecution:
    """Wait for a browser RPC receipt without owning its durable business task."""

    def __init__(self, future: asyncio.Future, remove_pending: Callable[[], None]) -> None:
        self.future, self.remove_pending = future, remove_pending

    async def wait(self) -> ToolResult:
        return await self.future

    async def cancel(self, _reason: str) -> None:
        self.remove_pending()
        if not self.future.done():
            self.future.cancel()


class ForwardedToolExecutor:
    def __init__(self) -> None:
        self.pending: dict[str, asyncio.Future] = {}

    def expect(self, call: ToolCall) -> None:
        if call.call_id not in self.pending:
            self.pending[call.call_id] = asyncio.get_running_loop().create_future()

    async def start(self, call: ToolCall, _context: ToolExecutionContext) -> ForwardedToolExecution:
        return ForwardedToolExecution(
            self.pending[call.call_id], lambda: self.pending.pop(call.call_id, None),
        )

    def resolve(self, call_id: str, output: str) -> None:
        future = self.pending.get(call_id)
        if future is not None and not future.done():
            future.set_result(ToolResult(True, output))

    def close(self) -> None:
        for future in self.pending.values():
            if not future.done():
                future.cancel()
        self.pending.clear()


class DuplexBridgeRegistry:
    """Single-use tickets minted only by the authenticated config RPC."""

    def __init__(self, manager: VideoSearchManager) -> None:
        self.manager = manager
        self.tickets: dict = {}
        self.active: set[asyncio.Task] = set()

    async def issue(self, ws: WebSocket, scope: str, instructions: str = "") -> str:
        owner, scope = await self.manager.scope(ws, {"search_session_id": scope})
        now = time.monotonic()
        self.tickets = {key: value for key, value in self.tickets.items() if value[0] > now}
        if len(self.tickets) >= 128:
            raise ValueError("Too many pending duplex sessions")
        token = uuid.uuid4().hex

        self.tickets[token] = (now + 30, owner, scope, instructions)
        return VLLM_OMNI_PROXY_PATH + "?ticket=" + token

    async def serve(self, websocket: WebSocket) -> None:
        await websocket.accept()
        ticket = self.tickets.pop(websocket.query_params.get("ticket", ""), None)
        if ticket is None or ticket[0] <= time.monotonic():
            await websocket.close(code=1008, reason="Invalid or expired duplex ticket")
            return
        task = asyncio.current_task()
        self.active.add(task)
        try:
            await serve_session(
                websocket, self.manager, ToolExecutionContext(ticket[1], ticket[2]), ticket[3],
            )
        except (websockets.InvalidStatus, OSError) as error:
            if isinstance(error, websockets.InvalidStatus):
                status = error.response.status_code
                logger.warning("vLLM rejected the upstream WebSocket handshake: HTTP %s", status)
                detail = {"code": status, "message": f"vLLM WebSocket handshake rejected (HTTP {status})"}
            elif isinstance(error, TimeoutError):
                detail = {"code": "timeout", "message": "vLLM WebSocket connection timed out"}
            else:
                detail = {"code": "connection_error", "message": "Could not connect to vLLM WebSocket"}
                logger.warning("vLLM WebSocket setup failed: %s (errno=%s)", type(error).__name__, error.errno)
            try:
                async with asyncio.timeout(5):
                    await websocket.send_text(json.dumps({"type": "error", "error": detail}))
            except (TimeoutError, RuntimeError, WebSocketDisconnect):
                logger.debug("Browser unavailable for vLLM setup error")
            await self._close_failed_setup(websocket)
        except Exception:
            logger.exception("Could not establish managed duplex session")
            await self._close_failed_setup(websocket)
        finally:
            self.active.discard(task)

    @staticmethod
    async def _close_failed_setup(websocket: WebSocket) -> None:
        try:
            await websocket.close(code=1011, reason="Duplex backend connection failed")
        except (RuntimeError, WebSocketDisconnect):
            logger.debug("Browser disconnected during setup")

    async def close(self) -> None:
        self.tickets.clear()
        tasks = tuple(self.active)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve_session(
    websocket: WebSocket,
    manager: VideoSearchManager,
    context: ToolExecutionContext,
    instructions: str = "",
) -> None:
    config = VllmOmniConfig.from_environment()
    endpoint = config.endpoint()
    headers = {"Authorization": "Bearer " + config.api_key} if config.api_key else {}
    async with websockets.connect(
        endpoint, additional_headers=headers, open_timeout=15, close_timeout=3, max_size=8 << 20,
    ) as upstream:
        lock = asyncio.Lock()

        async def send(event: dict) -> None:
            async with lock:
                async with asyncio.timeout(5):
                    await upstream.send(json.dumps(event, allow_nan=False))

        adapter = VllmOmniToolAdapter(send)
        # Only protocol waits live here. Durable tasks belong to the normal RPC.
        executor = ForwardedToolExecutor()
        coordinator = ToolCallCoordinator(adapter, executor, context, timeout_s=None)
        ready = asyncio.Event()
        outgoing = asyncio.Queue(maxsize=128)

        async def browser_writer() -> None:
            while True:
                event = await outgoing.get()
                try:
                    async with asyncio.timeout(5):
                        await websocket.send_text(json.dumps(event))
                finally:
                    outgoing.task_done()

        async def upstream_reader() -> None:
            configured = False
            async for raw in upstream:
                event = json.loads(raw)
                kind = event.get("type")
                if kind in {"session.created", "session.updated"}:
                    if not configured:
                        adapter.adopt(event.get("session") or {}, tool_count=len(tools()))
                        adapter.ready = configured = True
                        ready.set()
                        await outgoing.put({"type": "duplex.ready", "session": {
                            "capabilities": adapter.capabilities, "generation": adapter.generation,
                        }})
                elif kind in {"session.closed", "session.expired", "session.resync_required"}:
                    reason = event.get("reason")
                    if not isinstance(reason, str) or not reason:
                        reason = kind
                    if config.api_key:
                        reason = reason.replace(config.api_key, "[redacted]")
                    await outgoing.put({"type": "session.closed", "reason": reason[:1500]})
                    await outgoing.join()
                    return
                elif kind == "error" and not configured:
                    error = event.get("error")
                    error = error if isinstance(error, dict) else {"message": error}
                    detail: dict[str, str | int] = {"message": "Backend rejected duplex configuration"}
                    for key in ("message", "code", "type", "status"):
                        value = error.get(key)
                        if isinstance(value, str) and value:
                            if config.api_key:
                                value = value.replace(config.api_key, "[redacted]")
                            detail[key] = value[:1500]
                        elif isinstance(value, int):
                            detail[key] = value
                    await outgoing.put({"type": "error", "error": detail})
                    await outgoing.join()
                    return
                forward_call = False
                for normalized in adapter.normalize(event):
                    new_call = (normalized.kind == "call" and normalized.call is not None
                                and normalized.call_id not in coordinator.entries
                                and normalized.call_id not in coordinator.retired)
                    if new_call:
                        executor.expect(normalized.call)
                    await coordinator.handle(normalized)
                    if new_call:
                        entry = coordinator.entries[normalized.call_id]
                        forward_call = entry.task is not None
                        if not forward_call:
                            executor.pending.pop(normalized.call_id, None)
                    if normalized.kind in {"response_done", "playback_done", "settled"}:
                        await adapter.flush_continuations()
                # The shared browser session forwards business calls through authenticated task RPC.
                is_call = (kind == "response.output_item.done"
                           and event.get("item", {}).get("type") == "function_call")
                if not configured or kind in {"session.created", "session.updated"}:
                    continue
                if not is_call or forward_call:
                    await outgoing.put(event)

        async def browser_reader() -> None:
            async with asyncio.timeout(30):
                await ready.wait()
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                raw = message.get("text", "")
                if len(raw) > 8 << 20:
                    raise ValueError("Browser frame exceeds limit")
                event = json.loads(raw)
                kind = event.get("type")
                if kind == "duplex.stop":
                    return
                if kind == "duplex.user_text":
                    if not adapter.capabilities.get("supports_text_only_turn"):
                        raise ValueError("The model does not accept text turns")
                    text = event.get("text")
                    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 16000:
                        raise ValueError("Invalid user text")
                    for command in adapter.media_commands({
                        "type": "input_audio_buffer.append", "audio": "",
                        "video_frames": event.get("video_frames", []),
                    }):
                        if command["type"] != "input_audio_buffer.append" or command.get("video_frames"):
                            await send(command)
                    await send({"type": "conversation.item.create", "item": {
                        "type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": text.strip()}],
                    }})
                    continue
                if kind == "duplex.tool_output":
                    output = event.get("output")
                    if not isinstance(output, str) or len(output) > 1 << 20:
                        raise ValueError("Invalid tool receipt")
                    executor.resolve(str(event.get("call_id") or ""), output)
                    continue
                if kind in {"duplex.context", "duplex.configure"}:
                    text = event.get("text" if kind == "duplex.context" else "instructions")
                    if not isinstance(text, str) or len(text) > 256000:
                        raise ValueError("Invalid conversation context")
                    if kind == "duplex.configure":
                        await send({"type": "session.update", "session": {"instructions": text}})
                    else:
                        await send({"type": "conversation.item.create", "item": {
                            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}],
                        }})
                    continue
                if kind == "duplex.response":
                    # Tool-result continuation is already owned by the wire adapter.
                    if not event.get("operation"):
                        await adapter.request_response()
                    continue
                if kind == "response.cancel" and adapter.capabilities.get("supports_barge_in"):
                    await send({"type": "response.cancel"})
                    continue
                if kind not in {"input_audio_buffer.append", "input_audio_buffer.commit", "playback.ack"}:
                    raise ValueError("Browser command is not allowed on a managed duplex session")
                if kind == "input_audio_buffer.append":
                    # Only media fields are accepted; client text never grants execution authority.
                    event = {key: event[key] for key in _MEDIA_FIELDS if key in event}
                elif kind == "input_audio_buffer.commit":
                    event = {"type": kind, "final": True, "create_response": True}
                for command in adapter.media_commands(event):
                    await send(command)

        await adapter.configure(tools(), config, instructions)
        operations = (
            browser_writer(), upstream_reader(), browser_reader(),
            adapter.monitor_playback(config.timeout_s),
        )
        tasks = [asyncio.create_task(operation) for operation in operations]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, websockets.ConnectionClosed):
            logger.debug("Duplex peer disconnected")
        except Exception:
            logger.exception("Managed duplex session failed")
            try:
                async with asyncio.timeout(5):
                    await websocket.send_text(json.dumps({
                        "type": "error", "error": {"code": "DUPLEX_SESSION_FAILED",
                        "message": "Duplex session failed. Check server configuration and diagnostics."},
                    }))
            except (TimeoutError, RuntimeError, WebSocketDisconnect):
                logger.debug("Browser unavailable for duplex failure notification")
        finally:
            await adapter.close()
            try:
                await send({"type": "session.close"})
            except (websockets.ConnectionClosed, OSError) as exc:
                logger.debug("Could not send upstream session.close: %s", type(exc).__name__)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await coordinator.close()
                executor.close()
                try:
                    await websocket.close(code=1000)
                except (RuntimeError, WebSocketDisconnect):
                    logger.debug("Browser socket already closed")
