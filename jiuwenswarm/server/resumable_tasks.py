# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process-local OfficeAce stream ownership and bounded WS replay."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass, replace

from websockets.exceptions import ConnectionClosed, ConnectionClosedOK

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.identity_provider import IdentityStore
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.transports.sink import E2AResponseSink, WSSink
from jiuwenswarm.server.ws_send import SendBudgetStatus, enforce_send_budget

RETENTION_SECONDS = 300
STREAM_BYTES = 8 * 1024 * 1024
TOTAL_BYTES = 64 * 1024 * 1024
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StreamOwner:
    principal: tuple[str | None, str | None, str | None] | None
    channel_id: str
    session_id: str | None
    service_id: str | None
    agent_id: str | None
    workspace_key: str | None
    user_id: str | None


def _owner(ctx: RequestContext) -> StreamOwner:
    identity = IdentityStore.get_identity()
    principal = (identity.domain_id, identity.app_id, identity.user_id) if identity else None
    req = ctx.request
    return StreamOwner(
        principal=principal,
        channel_id=req.channel_id,
        session_id=req.session_id,
        service_id=req.service_id,
        agent_id=req.agent_id,
        workspace_key=req.workspace_key,
        user_id=(req.metadata or {}).get("user_id"),
    )


class RecoverableStream(E2AResponseSink):
    """Only the subscriber owns a socket."""

    def __init__(self, registry: StreamRegistry, ctx: RequestContext):
        self.registry = registry
        self.request_id = ctx.request_id
        self.owner = _owner(ctx)
        self.digest = ctx.recovery_digest
        self.subscriber = ctx.sink
        self.connection_id = ctx.connection_id
        self.lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.status = "running"
        self.terminal = None
        self.sequence = 0
        self.frames: OrderedDict[int, tuple[str, int]] = OrderedDict()
        self.size = 0

    def detach(self, connection_id: str) -> None:
        if self.connection_id != connection_id:
            return
        self.subscriber = self.connection_id = None
        if self.task and not self.task.done():
            self.timer = asyncio.get_running_loop().call_later(RETENTION_SECONDS, self.task.cancel)

    def finish(self, task: asyncio.Task) -> None:
        if self.timer:
            self.timer.cancel()
        if task.cancelled():
            self.status = "cancelled"
        elif task.exception() or not self.terminal:
            self.status = "failed"
            if task.exception():
                logger.error("Stream failed request_id=%s", self.request_id, exc_info=task.exception())
        else:
            self.status = self.terminal
        self.task = self.subscriber = self.connection_id = None
        if self.digest is None:
            self.registry.remove(self)
        else:
            self.timer = asyncio.get_running_loop().call_later(RETENTION_SECONDS, self.registry.remove, self)

    def evict(self) -> None:
        seq, (_, size) = self.frames.popitem(last=False)
        self.size -= size
        self.registry.total -= size
        del self.registry.order[self, seq]

    async def _send_unbuffered(self, data, *, raw: bool = False) -> bool:
        subscriber = self.subscriber
        if subscriber is None:
            return True
        try:
            if raw:
                return await subscriber.send_raw(data)
            return await subscriber.send_wire(data)
        except ConnectionClosedOK:
            raise asyncio.CancelledError from None
        except (ConnectionClosed, OSError):
            if self.subscriber is subscriber:
                self.detach(self.connection_id)
            # Keep draining the agent even though this client cannot reattach.
            return True

    async def send_wire(self, wire: dict) -> bool:
        async with self.lock:
            if self.digest is None:
                if wire.get("is_final"):
                    self.terminal = "failed" if wire.get("status") == "failed" else "completed"
                return await self._send_unbuffered(wire)
            # Application sequence also covers special values such as -1. Keep it intact.
            seq = self.sequence + 1
            payload, budget = enforce_send_budget({**wire, "recovery_seq": seq})
            failed = budget is SendBudgetStatus.TERMINAL_ERROR
            if failed:
                payload = json.dumps({**json.loads(payload), "recovery_seq": seq}, ensure_ascii=False)
            if failed or wire.get("is_final"):
                self.terminal = "failed" if failed or wire.get("status") == "failed" else "completed"
            self.sequence = seq
            size = len(payload.encode("utf-8"))
            self.frames[seq] = payload, size
            self.registry.order[self, seq] = None
            self.size += size
            self.registry.total += size
            while self.size > STREAM_BYTES:
                self.evict()
            while self.registry.total > TOTAL_BYTES:
                oldest, _ = next(iter(self.registry.order))
                oldest.evict()
            if self.subscriber:
                try:
                    await self.subscriber.send_encoded(payload)
                except (ConnectionClosed, OSError):
                    if self.subscriber:
                        self.detach(self.connection_id)
            return not failed

    async def send_raw(self, data) -> bool:
        # Extension-owned raw frames have no E2A identity or terminal semantics.
        # Preserve their protocol and refuse incomplete replay.
        async with self.lock:
            if self.digest is None:
                return await self._send_unbuffered(data, raw=True)
            self.sequence += 1
            while self.frames:
                self.evict()
            subscriber = self.subscriber
            if subscriber is None:
                return True
            try:
                return await subscriber.send_raw(data)
            except (ConnectionClosed, OSError):
                if self.subscriber is subscriber:
                    self.detach(self.connection_id)
                return True

    def matches(self, ctx: RequestContext) -> bool:
        return (self.digest is not None and isinstance(ctx.sink, WSSink)
                and hmac.compare_digest(self.digest, ctx.recovery_digest)
                and self.owner == _owner(ctx))

    async def control(self, ctx: RequestContext) -> None:
        async with self.lock:
            cursor = ctx.params.get("last_sequence")
            earliest = next(iter(self.frames), self.sequence + 1)
            attach = ctx.request.req_method == ReqMethod.CHAT_REATTACH
            if attach and (type(cursor) is not int or not 0 <= cursor <= self.sequence):
                await ctx.sink.send_error(ctx.request_id, "Invalid recovery cursor", code="INVALID_CURSOR")
                return
            if attach and cursor < earliest - 1:
                await ctx.sink.send_error(ctx.request_id, "Replay window expired", code="REPLAY_GAP")
                return
            response = AgentResponse(ctx.request_id, ctx.request.channel_id, payload={
                "original_request_id": self.request_id, "status": self.status,
                "last_sequence": self.sequence, "earliest_sequence": earliest,
                "attached": self.subscriber is not None or (attach and self.status == "running"),
            })
            # Global eviction by another request can happen while the ack is in flight.
            replay = [p for n, (p, _) in self.frames.items() if n > cursor] if attach else ()
            if not attach:
                await ctx.sink.send_unary(response)
                return
            if self.task:
                if self.timer:
                    self.timer.cancel()
                    self.timer = None
                self.connection_id = ctx.connection_id
                self.subscriber = ctx.sink
            try:
                if not await ctx.sink.send_unary(response):
                    self.detach(ctx.connection_id)
                    return
                for payload in replay:
                    await ctx.sink.send_encoded(payload)
            except (ConnectionClosed, OSError, asyncio.CancelledError):
                self.detach(ctx.connection_id)
                raise


class StreamRegistry:
    def __init__(self):
        self.streams: dict[str, RecoverableStream] = {}
        self.order: OrderedDict[tuple[RecoverableStream, int], None] = OrderedDict()
        self.total = 0

    async def start(self, ctx: RequestContext) -> None:
        from jiuwenswarm.server.pipeline import dispatch_parsed_request

        invalid_request_id = not isinstance(ctx.request_id, str) or not ctx.request_id
        invalid_recovery = ctx.recovery_digest == b"" or (ctx.recovery_digest is not None and not ctx.session_id)
        if invalid_recovery or invalid_request_id:
            await ctx.sink.send_error(ctx.request_id, "Missing stream identity", code="INVALID_RECOVERY")
            return
        if ctx.request_id in self.streams:
            await ctx.sink.send_error(ctx.request_id, "Request already registered", code="DUPLICATE_REQUEST")
            return
        stream = RecoverableStream(self, ctx)
        self.streams[ctx.request_id] = stream
        # This task belongs to the server, outside the connection's cancellation group.
        stream.task = asyncio.create_task(dispatch_parsed_request(replace(ctx, sink=stream), ctx.request))
        stream.task.add_done_callback(stream.finish)

    def disconnect(self, connection_id: str, *, normal_close: bool = False) -> None:
        for stream in self.streams.values():
            if normal_close and stream.digest is None and stream.connection_id == connection_id:
                stream.task.cancel()
            else:
                stream.detach(connection_id)

    def remove(self, stream: RecoverableStream) -> None:
        if stream.timer:
            stream.timer.cancel()
        while stream.frames:
            stream.evict()
        del self.streams[stream.request_id]

    async def shutdown(self) -> None:
        tasks = [s.task for s in self.streams.values() if s.task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for stream in list(self.streams.values()):
            self.remove(stream)
