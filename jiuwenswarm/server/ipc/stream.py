# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Async byte stream for one IPC connection.

Resident POSIX uses a Unix domain socket; Front-attached mode uses loopback
TCP on every platform. Windows resident mode uses a named pipe via the stdlib
``multiprocessing.connection`` transport, bridged onto the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import socket
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from jiuwenswarm.server.ipc.io_loop import _get_loop, on_loop
from jiuwenswarm.server.ipc.flow_control import FLOW_CAPABILITY, KIND_FLOW, ReceiveCredits
from jiuwenswarm.server.ipc.send_budget import SendBudget, wire_size
from jiuwenswarm.server.ipc.protocol import (
    HEADER,
    IpcError,
    KIND_HEARTBEAT,
    KIND_HELLO,
    KIND_DELIVERY_ACK,
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_REQUEST_DONE_ACK,
    KIND_SNAPSHOT,
    KIND_WIRE,
    MAX_FRAME_BYTES,
    decode_frame,
    encode_frame,
    is_priority_message,
)

if TYPE_CHECKING:
    from jiuwenswarm.common.process_identity import WindowsProcessIdentity


logger = logging.getLogger(__name__)

_PIPE_AUTHKEY = b"jiuwenswarm-runtime-ipc-v1"
_PIPE_PENDING_MESSAGES = 256
_PIPE_PENDING_BYTES = 2 * MAX_FRAME_BYTES
_STREAM_PENDING_MESSAGES = 256
_STREAM_PENDING_BYTES = 2 * MAX_FRAME_BYTES
# Let an active consumer drain a burst without removing the overload bound.
_RECEIVE_BACKLOG_TIMEOUT = 0.5
# Lost/cancelled requests cannot leave an unbounded correlation table on a long-lived IPC session.
_PROBE_REQUEST_HISTORY = 256
_SEND_PENDING_MESSAGES = 256
_SEND_PENDING_BYTES = 64 * 1024 * 1024
_PRIORITY_SEND_MESSAGES = 8
_PRIORITY_SEND_BYTES = 1024 * 1024


def _uses_reserved_credit(message: dict[str, Any]) -> bool:
    # Snapshots and receipts must reach the pump even when Gateway output stalls.
    return is_priority_message(message) or message.get("kind") == KIND_SNAPSHOT or (
        message.get("kind") == KIND_REQUEST_DONE_ACK and message.get("acknowledged") is True
    )


def endpoint_address(path: str) -> str:
    """Return the OS address for a logical socket path."""
    if os.name != "nt":
        return path
    digest = hashlib.sha1(os.path.abspath(path).encode("utf-8")).hexdigest()[:20]
    return rf"\\.\pipe\jiuwenswarm-{digest}"


@dataclass(frozen=True)
class HeartbeatProbeResult:
    state: str
    received_at: float = 0.0
    frame: dict[str, Any] | None = None


class IpcConnection:
    """One bidirectional IPC session."""

    @property
    def io_loop(self) -> asyncio.AbstractEventLoop:
        """Return the loop that owns this connection's transport state."""
        return self._loop

    async def send_with_write_timeout(self, message: dict[str, Any], timeout: float) -> None:
        """Bound writes while retaining compatibility with simple connection implementations."""
        async with asyncio.timeout(timeout):
            await self.send(message)

    def __init__(self) -> None:
        self._last_tx = self._last_rx = 0.0
        self._send_seconds = self._recv_seconds = self._write_lock_seconds = 0.0
        self._sending_since = self._receiving_since = 0.0
        self._write_waiters: dict[object, float] = {}
        self._stats_lock = threading.Lock()
        self._recent_requests: OrderedDict[tuple[int, str], float] = OrderedDict()
        self._recent_completions: OrderedDict[tuple[int, str], tuple[float, float]] = OrderedDict()
        self._last_delivered_rx = 0.0
        self._probe_lock = asyncio.Lock()
        self._probe_write: asyncio.Task[None] | None = None
        self._native_probe_write: asyncio.Task[None] | None = None
        self._probe_observer: Callable[[dict[str, Any], float | None, float], None] | None = None
        self._delivery_ack_handler: Callable[[dict[str, Any]], None] | None = None
        self._peer_beat: tuple[dict[str, Any], float] | None = None
        self._heartbeat_responder: Callable[[dict[str, Any]], None] | None = None

    def set_heartbeat_responder(
        self, responder: Callable[[dict[str, Any]], None] | None
    ) -> None:
        """Answer heartbeat pings without the event loop where supported.

        Native pipe reads are handed to their owner I/O loop. Both transports
        dispatch responders without entering the Runtime business loop.
        """
        self._heartbeat_responder = responder

    def set_delivery_ack_handler(self, handler: Callable[[dict[str, Any]], None] | None) -> None:
        """Consume delivery receipts on the I/O thread; handlers must be thread-safe."""
        self._delivery_ack_handler = handler

    def liveness_snapshot(self) -> tuple[float, tuple[dict[str, Any], float] | None]:
        """Return transport and business liveness without queueing a main-loop callback."""
        with self._stats_lock:
            return self._last_rx, self._peer_beat

    async def send_heartbeats(self, interval: float) -> None:
        """Run the connection's ping timer on its I/O loop until close or cancellation."""
        await on_loop(self._loop, self._send_heartbeats(interval))

    async def _send_heartbeats(self, interval: float) -> None:
        while not self._closed:
            await asyncio.sleep(interval)
            if self._closed:
                return
            await self._send_control({"kind": KIND_HEARTBEAT})

    def _remember_request(self, message: dict[str, Any], issued_at: float | None) -> None:
        if issued_at is None:
            return
        generation, dispatch_id = message.get("generation"), message.get("dispatch_id")
        if type(generation) is int and isinstance(dispatch_id, str) and 0 < len(dispatch_id) <= 128:
            with self._stats_lock:
                self._recent_completions.pop((generation, dispatch_id), None)
                self._recent_requests.setdefault((generation, dispatch_id), issued_at)
                if len(self._recent_requests) > _PROBE_REQUEST_HISTORY:
                    self._recent_requests.popitem(last=False)

    @property
    def last_received_at(self) -> float:
        """Decode time of the frame returned by the most recent successful recv."""
        return self._last_delivered_rx

    def _record_frame(self, message: dict[str, Any]) -> float:
        received_at = time.monotonic()
        with self._stats_lock:
            self._last_rx = received_at
            kind = message.get("kind")
            age = message.get("loop_beat_age")
            reported = isinstance(age, (int, float)) and age >= 0
            previous = self._peer_beat[0] if self._peer_beat is not None else {}
            previous_age = previous.get("loop_beat_age")
            had_report = isinstance(previous_age, (int, float)) and previous_age >= 0
            legacy_pong = type(message.get("pid")) is int and message["pid"] > 0
            # Queued business output and I/O-generated pings cannot overwrite
            # an authoritative business-loop report. Legacy output still counts
            # until the peer has provided an explicit loop beat.
            refresh_beat = reported
            if not had_report and (kind != KIND_HEARTBEAT or legacy_pong):
                refresh_beat = True
            if kind not in (KIND_FLOW, KIND_DELIVERY_ACK, KIND_REQUEST_DONE_ACK) and refresh_beat:
                beat: dict[str, Any] = {}
                for key in ("kind", "loop_beat_age", "loop_stall"):
                    if key in message:
                        beat[key] = message[key]
                self._peer_beat = (beat, received_at)
        issued_at = None
        if message.get("kind") == KIND_REQUEST_DONE:
            generation, dispatch_id = message.get("generation"), message.get("dispatch_id")
            if type(generation) is int and isinstance(dispatch_id, str):
                with self._stats_lock:
                    issued_at = self._recent_requests.pop((generation, dispatch_id), None)
                    if issued_at is not None:
                        self._recent_completions[(generation, dispatch_id)] = (issued_at, received_at)
                        if len(self._recent_completions) > _PROBE_REQUEST_HISTORY:
                            self._recent_completions.popitem(last=False)
        observer = self._probe_observer
        if observer is not None:
            observer(message, issued_at, received_at)
        return received_at

    def _recent_business_reply(
        self, request_since: float | None, generation: int | None,
    ) -> HeartbeatProbeResult | None:
        if request_since is None or type(generation) is not int:
            return None
        with self._stats_lock:
            for (peer, dispatch_id), (issued_at, received_at) in reversed(self._recent_completions.items()):
                if peer == generation and issued_at >= request_since:
                    # Retain correlation metadata only, never business payloads.
                    return HeartbeatProbeResult("business_reply", received_at, {
                        "kind": KIND_REQUEST_DONE, "generation": peer, "dispatch_id": dispatch_id,
                    })
        return None

    async def probe_heartbeat(
        self, timeout: float, *, correlated: bool,
        request_since: float | None = None, generation: int | None = None, write_grace: float = 0.0,
    ) -> HeartbeatProbeResult:
        """Keep probe locks, timers, observers and write tasks on the connection owner."""
        return await on_loop(self._loop, self._probe_heartbeat(
            timeout, correlated=correlated, request_since=request_since,
            generation=generation, write_grace=write_grace,
        ))

    async def _probe_heartbeat(
        self, timeout: float, *, correlated: bool,
        request_since: float | None = None, generation: int | None = None, write_grace: float = 0.0,
    ) -> HeartbeatProbeResult:
        """Bound a round trip, allowing one extra interval only for an unfinished write."""
        self._start_reader()
        deadline = time.monotonic() + timeout
        try:
            async with asyncio.timeout(timeout):
                await self._probe_lock.acquire()
        except TimeoutError:
            return HeartbeatProbeResult("write_timeout")
        try:
            if time.monotonic() >= deadline:
                return HeartbeatProbeResult("write_timeout")
            return await self._probe_until(deadline, correlated, request_since, generation, write_grace)
        finally:
            self._probe_lock.release()

    async def _probe_until(
        self, deadline: float, correlated: bool, request_since: float | None,
        generation: int | None, write_grace: float,
    ) -> HeartbeatProbeResult:
        """Own the reader observation while writing and confirming this probe."""
        token = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        write_deadline = deadline + max(0.0, write_grace)
        reply = asyncio.Event()
        result: HeartbeatProbeResult | None = None

        def observe(message: dict[str, Any], issued_at: float | None, received_at: float) -> None:
            nonlocal result
            if strong_reply() or not started <= received_at <= write_deadline:
                return
            fresh_request = issued_at is not None and request_since is not None and issued_at >= request_since
            legacy_pong = not correlated and "probe_id" not in message
            if fresh_request and message.get("generation") == generation:
                # Only this connection could have received the freshly issued
                # dispatch ID. Its single matching completion proves both directions.
                state = "business_reply"
            elif message.get("kind") == KIND_HEARTBEAT and (message.get("probe_id") == token or legacy_pong):
                state = "received"
            else:
                return
            result = HeartbeatProbeResult(state, received_at, message)
            loop.call_soon_threadsafe(reply.set)

        def strong_reply() -> bool:
            if result is None or result.frame is None:
                return False
            return result.state == "business_reply" or result.frame.get("probe_id") == token

        def outcome(fallback: str) -> HeartbeatProbeResult:
            if getattr(self, "_closed", False) or getattr(self, "_reader_error", None) is not None:
                return HeartbeatProbeResult("connection_closed")
            if result is not None and result.received_at <= deadline:
                if fallback != "write_timeout" or strong_reply():
                    if result.state == "business_reply" and result.frame is not None:
                        with self._stats_lock:
                            self._recent_completions.pop(
                                (result.frame.get("generation"), result.frame.get("dispatch_id")), None,
                            )
                    return result
            return HeartbeatProbeResult(fallback)

        async def wait_for_write(task: asyncio.Task[None]) -> bool:
            nonlocal deadline
            done, _ = await asyncio.wait({task}, timeout=max(0.0, deadline - time.monotonic()))
            if not done and deadline < write_deadline and outcome("write_timeout").state == "write_timeout":
                # Retain the same write and nonce. Cancelling a native pipe
                # send here would close a healthy connection before it drains.
                deadline = write_deadline
                done, _ = await asyncio.wait({task}, timeout=max(0.0, deadline - time.monotonic()))
            return bool(done)

        sent_at = None

        async def send_probe() -> None:
            nonlocal sent_at
            await self.send({"kind": KIND_HEARTBEAT, "probe_id": token})
            sent_at = time.monotonic()

        self._probe_observer = observe
        send = None
        try:
            # The I/O reader may finish a post-resume request before the Front
            # registers this observer. That verified round trip is still fresh.
            cached = self._recent_business_reply(request_since, generation)
            if cached is not None and not strong_reply():
                result = cached
            if strong_reply():
                return outcome("write_timeout")
            # A confirmed business reply can arrive while a native probe write is
            # blocked. Keep at most one such write alive on this physical connection.
            previous = self._probe_write
            if previous is not None and not previous.done():
                if not await wait_for_write(previous) or time.monotonic() >= deadline:
                    return outcome("write_timeout")
            send = asyncio.create_task(send_probe())
            self._probe_write = send
            send.add_done_callback(self._finish_probe_write)
            if not await wait_for_write(send):
                return outcome("write_timeout")
            if send.cancelled() and getattr(self, "_closed", False):
                return HeartbeatProbeResult("connection_closed")
            await send
            # A write and its timeout may wake the loop in the same turn.
            if sent_at is not None and sent_at > deadline:
                deadline = write_deadline
            if result is None:
                try:
                    async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                        await reply.wait()
                except TimeoutError:
                    pass
            return outcome("reply_timeout")
        except ConnectionError:
            return HeartbeatProbeResult("connection_closed")
        except (OSError, RuntimeError):
            if getattr(self, "_closed", False) or getattr(self, "_reader_error", None) is not None:
                return HeartbeatProbeResult("connection_closed")
            return HeartbeatProbeResult("write_failed")
        finally:
            self._probe_observer = None
            # A socket write or a request still waiting for the async lock can
            # be cancelled. Cancelling an in-flight Win32 write closes its pipe.
            keep_native_write = self._native_probe_write is send and strong_reply()
            if send is not None and not send.done() and not keep_native_write:
                send.cancel()

    def _cancel_probe_on_close(self) -> None:
        task = self._probe_write
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.get_loop().call_soon_threadsafe(task.cancel)

    def _finish_probe_write(self, task: asyncio.Task[None]) -> None:
        if self._probe_write is task:
            self._probe_write = None
        if not task.cancelled():
            task.exception()

    @asynccontextmanager
    async def _locked_write(self):
        started = time.monotonic()
        marker = object()
        with self._stats_lock:
            self._write_waiters[marker] = started
        try:
            async with self._write_lock:
                with self._stats_lock:
                    self._write_waiters.pop(marker)
                    self._write_lock_seconds = time.monotonic() - started
                    if self._closed:
                        raise ConnectionError("ipc connection is closed")
                    self._sending_since = time.monotonic()
                try:
                    yield
                finally:
                    with self._stats_lock:
                        self._send_seconds = time.monotonic() - self._sending_since
                        self._sending_since = 0.0
        finally:
            with self._stats_lock:
                self._write_waiters.pop(marker, None)

    def diagnostics(self) -> dict[str, Any]:
        # Socket writers run on the I/O thread, while Supervisor diagnostics
        # run on its caller loop. Snapshot under the same lock as mutations.
        with self._stats_lock:
            now = time.monotonic()
            waiters = tuple(self._write_waiters.values())
            return {
                "last_tx_age": now - self._last_tx if self._last_tx else None,
                "last_rx_age": now - self._last_rx if self._last_rx else None,
                "send_seconds": now - self._sending_since
                if self._sending_since
                else self._send_seconds,
                "recv_seconds": now - self._receiving_since
                if self._receiving_since
                else self._recv_seconds,
                "write_lock_seconds": now - min(waiters) if waiters else self._write_lock_seconds,
            }

    async def send(self, message: dict[str, Any]) -> None:
        raise NotImplementedError

    async def recv(self) -> dict[str, Any]:
        message, _ = await self.recv_frame()
        return message

    async def recv_frame(self, *, forwarding: bool = False) -> tuple[dict[str, Any], int]:
        """Return the message and any receive credit deferred until forwarding ends."""
        raise NotImplementedError

    def release_credit(self, size: int) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def start_reading(self) -> None:
        """Start persistent receiving after transport authentication completes."""
        raise NotImplementedError


class _BufferedConnection(IpcConnection):
    """Separate transport/control consumption from the bounded business handoff."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__()
        self._loop = loop
        self._closed = False
        self._write_lock = asyncio.Lock()
        self._receive_lock = asyncio.Lock()
        self._pending: deque[tuple[dict[str, Any], int, float]] = deque()
        self._pending_bytes = 0
        self._pending_ready = asyncio.Event()
        self._pending_space = asyncio.Event()
        self._reader_error: Exception | None = None
        self._capacity_failure: str | None = None
        self._write_failure: str | None = None
        self._close_failure: str | None = None
        self._credits = ReceiveCredits(self.send_direct)
        self._send_budget = SendBudget(_SEND_PENDING_MESSAGES, _SEND_PENDING_BYTES)
        self._priority_send_budget = SendBudget(_PRIORITY_SEND_MESSAGES, _PRIORITY_SEND_BYTES)

    def _receive_limits(self) -> tuple[int, int]:
        raise NotImplementedError

    def _start_reader(self) -> None:
        raise NotImplementedError

    async def start_reading(self) -> None:
        """Start authenticated receiving on the transport's owner loop."""
        async def start() -> None:
            self._start_reader()

        await on_loop(self._loop, start())

    async def _send_control(self, message: dict[str, Any]) -> None:
        raise NotImplementedError

    @contextmanager
    def _encoded_send(self, message: dict[str, Any], *, control: bool) -> Iterator[bytes]:
        if control:
            yield encode_frame(message)
            return
        budget = self._priority_send_budget if is_priority_message(message) else self._send_budget
        # Count admission precedes encoding; the byte charge lasts through
        # capacity/lock waits and native writes, including failure/cancellation.
        with budget.reserve() as reservation:
            reservation.charge(HEADER.size + wire_size(message, limit=reservation.available_bytes - HEADER.size))
            frame = encode_frame(message)
            yield frame

    async def _wait_for_send_capacity(self, size: int, *, since: float, priority: bool = False) -> None:
        try:
            await self._credits.wait(size, since=since, priority=priority)
        except TimeoutError as exc:
            self._capacity_failure = self._capacity_failure or str(exc)
            # Retire only this transport. Replayable Runtime output must follow
            # the normal detach path rather than fail the accepted execution.
            # Report through recv on the business loop: synchronous logging can
            # wait on a handler lock held by that same blocked business thread.
            await self._close()
            raise ConnectionError(self._capacity_failure) from None

    async def _retire_failed_write(self, error: BaseException) -> None:
        # A failed/cancelled write may already have reached the peer. Refunding
        # locally could double its later credit grant; retire this credit epoch.
        self._write_failure = self._write_failure or f"ipc native write failed: {type(error).__name__}"
        await self._close()

    async def send_with_write_timeout(self, message: dict[str, Any], timeout: float) -> None:
        """Limit native writing after business capacity and the write lock are acquired."""
        issued_at = time.monotonic() if message.get("kind") == KIND_REQUEST else None
        await on_loop(self._loop, self._send(message, issued_at, write_timeout=timeout))

    def _flow_pending(self) -> tuple[int, int]:
        business = [size for message, size, _ in self._pending if not self._credits.is_control(message)]
        return len(business), sum(business)

    async def enable_flow_control(self) -> None:
        """Negotiate only after the peer advertised support and passed HELLO validation."""
        await on_loop(self._loop, self._enable_flow_control())

    async def _enable_flow_control(self) -> None:
        self._start_reader()
        await self._credits.start(*self._receive_limits())

    async def _accept_frame(self, message: dict[str, Any], size: int) -> None:
        received_at = self._record_frame(message)
        kind = message.get("kind")
        self._credits.observe_peer(message)
        if kind == KIND_HELLO and message.get("ipc_flow_control") == FLOW_CAPABILITY:
            # Capacity negotiation grants no execution authority. Start it
            # before handing HELLO to the Front, whose loop may be stalled.
            self._credits.offer(*self._receive_limits())
        if kind == KIND_FLOW:
            count, byte_count = self._flow_pending()
            limit, byte_limit = self._receive_limits()
            self._credits.handle(message, messages=limit, size=byte_limit,
                                 pending_messages=count, pending_bytes=byte_count)
            return
        if kind == KIND_DELIVERY_ACK:
            handler = self._delivery_ack_handler
            if handler is not None:
                handler(message)
            return
        if kind == KIND_HEARTBEAT:
            responder = self._heartbeat_responder
            if responder is not None:
                responder(message)
                return
            if self._credits.enabled:
                return
        if not self._credits.is_control(message):
            self._credits.received(size)
        limit, byte_limit = self._receive_limits()
        if len(self._pending) >= limit or self._pending_bytes + size > byte_limit:
            if self._credits.enabled:
                raise IpcError("ipc peer exceeded business receive capacity")
            await self._wait_for_receive_space(size, message)
        if self._closed:
            return
        self._pending.append((message, size, received_at))
        self._pending_bytes += size
        self._pending_ready.set()

    def release_credit(self, size: int) -> None:
        self._loop.call_soon_threadsafe(self._return_forward_credit, size)

    def _return_forward_credit(self, size: int) -> None:
        try:
            self._credits.consumed(size)
        except (IpcError, OSError, RuntimeError) as exc:
            self._fail_reader(exc)

    async def _recv(self, *, forwarding: bool) -> tuple[dict[str, Any], int]:
        self._start_reader()
        self._receiving_since = time.monotonic()
        try:
            async with self._receive_lock:
                while True:
                    if self._closed:
                        raise ConnectionError(
                            self._capacity_failure or self._write_failure or "ipc connection is closed"
                        )
                    if self._pending:
                        result, size, received_at = self._pending.popleft()
                        self._pending_bytes -= size
                        self._pending_space.set()
                        self._last_delivered_rx = received_at
                        if forwarding and result.get("kind") in (KIND_WIRE, KIND_REQUEST_DONE):
                            if not self._credits.enabled:
                                raise IpcError("forwarding requires negotiated receive credits")
                            return result, size
                        if not self._credits.is_control(result):
                            self._credits.consumed(size)
                        return result, 0
                    if self._reader_error is not None:
                        raise self._reader_error
                    self._pending_ready.clear()
                    await self._pending_ready.wait()
        finally:
            self._recv_seconds = time.monotonic() - self._receiving_since
            self._receiving_since = 0.0

    async def _wait_for_receive_space(self, size: int, message: dict[str, Any]) -> None:
        limit, byte_limit = self._receive_limits()
        try:
            async with asyncio.timeout(_RECEIVE_BACKLOG_TIMEOUT):
                while not self._closed and (len(self._pending) >= limit
                                            or self._pending_bytes + size > byte_limit):
                    self._pending_space.clear()
                    await self._pending_space.wait()
        except asyncio.TimeoutError:
            logger.warning(
                "[IPC] business receive backlog exceeded; transport=%s "
                "pending_messages=%s pending_bytes=%s incoming_bytes=%s incoming_kind=%s "
                "limit_messages=%s limit_bytes=%s",
                "pipe" if isinstance(self, PipeConnection) else "stream",
                len(self._pending), self._pending_bytes, size, message.get("kind"), limit, byte_limit,
            )
            raise IpcError("ipc business receive backlog exceeded") from None

    def _fail_reader(self, error: Exception) -> None:
        self._reader_error = error
        self._credits.close()
        self._pending_ready.set()

    def _close_buffer(self) -> None:
        self._closed = True
        self._credits.close()
        self._cancel_probe_on_close()
        self._pending.clear()
        self._pending_bytes = 0
        self._pending_ready.set()
        self._pending_space.set()
        self._delivery_ack_handler = None

    def diagnostics(self) -> dict[str, Any]:
        snapshot = super().diagnostics()
        snapshot["receive_pending"] = len(self._pending)
        snapshot["receive_pending_bytes"] = self._pending_bytes
        snapshot["receive_credit_control"] = self._credits.enabled
        snapshot["native_write_failure"] = self._write_failure
        snapshot["native_close_failure"] = self._close_failure
        snapshot["send_pending"] = self._send_budget.messages
        snapshot["send_pending_bytes"] = self._send_budget.bytes
        snapshot["priority_send_pending"] = self._priority_send_budget.messages
        snapshot["priority_send_pending_bytes"] = self._priority_send_budget.bytes
        return snapshot


class StreamConnection(_BufferedConnection):
    """Length-prefixed frames owned entirely by their creating I/O loop."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 *, start_reader: bool = False) -> None:
        super().__init__(asyncio.get_running_loop())
        self._reader = reader
        self._writer = writer
        self._last_frame_bytes = 0
        self._reader_task: asyncio.Task | None = None
        if start_reader:
            self._start_reader()

    def _start_reader(self) -> None:
        # Loopback authentication owns the raw reader until its one-use
        # credential exchange completes. Never run two readers on that stream.
        if self._reader_task is None and not self._closed:
            self._reader_task = asyncio.create_task(self._read_loop(), name="runtime-ipc-stream-read")

    def _receive_limits(self) -> tuple[int, int]:
        return _STREAM_PENDING_MESSAGES, _STREAM_PENDING_BYTES

    async def macos_unix_peer_pid(self) -> int | None:
        """Read the kernel-supplied PID of the connected macOS Unix peer."""
        return await on_loop(self._loop, self._macos_unix_peer_pid())

    async def _macos_unix_peer_pid(self) -> int | None:
        peer = self._writer.get_extra_info("socket")
        if sys.platform != "darwin" or peer is None or peer.family != socket.AF_UNIX:
            return None
        try:
            # Older bundled Python versions omit these Darwin socket constants.
            return peer.getsockopt(getattr(socket, "SOL_LOCAL", 0), getattr(socket, "LOCAL_PEERPID", 2))
        except OSError:
            return None

    async def send(self, message: dict[str, Any]) -> None:
        issued_at = time.monotonic() if message.get("kind") == KIND_REQUEST else None
        await on_loop(self._loop, self._send(message, issued_at))

    async def _send(self, message: dict[str, Any], issued_at: float | None,
                    *, write_timeout: float | None = None) -> None:
        initial_hello = False
        if message.get("kind") == KIND_HELLO:
            self._start_reader()
            if message.get("ipc_flow_control") == FLOW_CAPABILITY:
                initial_hello = self._credits.advertise()
        control = initial_hello or self._credits.is_control(message)
        priority = _uses_reserved_credit(message)
        with self._encoded_send(message, control=control) as frame:
            capacity_since = self._loop.time()
            while True:
                if not control:
                    await self._wait_for_send_capacity(len(frame), since=capacity_since, priority=priority)
                async with self._locked_write():
                    if not control and not self._credits.reserve(len(frame), priority=priority):
                        continue
                    try:
                        async with asyncio.timeout(write_timeout):
                            self._writer.write(frame)
                            self._remember_request(message, issued_at)
                            await self._writer.drain()
                    except BaseException as exc:
                        await self._retire_failed_write(exc)
                        raise
                    self._last_tx = time.monotonic()
                    return

    def send_direct(self, message: dict[str, Any]) -> None:
        """Write one complete pong on the I/O loop, without awaiting Runtime.

        Both normal writes and pongs execute on the same thread and write an
        entire frame before yielding. A business coroutine awaiting drain
        therefore cannot interleave frame bytes with this write.
        """
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("direct stream writes require the owner I/O loop")
        if self._closed:
            raise ConnectionError("ipc connection is closed")
        self._writer.write(encode_frame(message))
        self._last_tx = time.monotonic()

    async def _send_control(self, message: dict[str, Any]) -> None:
        self.send_direct(message)
        await self._writer.drain()

    async def recv_frame(self, *, forwarding: bool = False) -> tuple[dict[str, Any], int]:
        return await on_loop(self._loop, self._recv(forwarding=forwarding))

    async def _read_loop(self) -> None:
        try:
            while not self._closed:
                message = await self._recv_frame()
                await self._accept_frame(message, self._last_frame_bytes)
        except Exception as exc:  # noqa: BLE001 - recv owns transport/protocol errors
            self._fail_reader(exc)
        finally:
            self._pending_ready.set()

    async def _recv_frame(self) -> dict[str, Any]:
        try:
            header = await self._reader.readexactly(HEADER.size)
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError("ipc connection closed") from exc
        (length,) = HEADER.unpack(header)
        if length > MAX_FRAME_BYTES:
            raise IpcError(f"ipc frame is {length} bytes; limit is {MAX_FRAME_BYTES}")
        try:
            body = await self._reader.readexactly(length)
        except asyncio.IncompleteReadError as exc:
            raise ConnectionError("ipc connection closed") from exc
        self._last_frame_bytes = HEADER.size + length
        return decode_frame(body)

    async def close(self) -> None:
        await on_loop(self._loop, self._close())

    async def _close(self) -> None:
        if self._closed:
            return
        self._close_buffer()
        self._writer.close()
        task = self._reader_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            await self._writer.wait_closed()
        except Exception as exc:  # noqa: BLE001 - closing cannot wait on a synchronous log handler
            self._close_failure = type(exc).__name__


class PipeConnection(_BufferedConnection):
    """Named-pipe framing and control dispatch owned by the independent I/O loop."""

    def __init__(self, conn: Any, *, server_identity: WindowsProcessIdentity | None = None) -> None:
        super().__init__(_get_loop())
        self.server_identity = server_identity
        self._conn = conn
        self._send_mutex = threading.Lock()
        self._read_native_lock = threading.Lock()
        self._close_task: asyncio.Task | None = None
        self._reader_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="runtime-ipc-read")
        self._writer_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="runtime-ipc-write")
        self._control_writes: set[asyncio.Future] = set()
        self._reader_started = False

    def _receive_limits(self) -> tuple[int, int]:
        return _PIPE_PENDING_MESSAGES, _PIPE_PENDING_BYTES

    def _start_reader(self) -> None:
        if not self._closed and not self._reader_started:
            self._reader_started = True
            self._reader_pool.submit(self._read_loop)

    async def send(self, message: dict[str, Any]) -> None:
        issued_at = time.monotonic() if message.get("kind") == KIND_REQUEST else None
        task = asyncio.current_task()
        probe = task if task is self._probe_write else None
        await on_loop(self._loop, self._send(message, issued_at, probe))

    async def _send(self, message: dict[str, Any], issued_at: float | None,
                    probe: asyncio.Task | None = None, *, write_timeout: float | None = None) -> None:
        initial_hello = False
        if message.get("kind") == KIND_HELLO:
            self._start_reader()
            if message.get("ipc_flow_control") == FLOW_CAPABILITY:
                initial_hello = self._credits.advertise()
        control = initial_hello or self._credits.is_control(message)
        priority = _uses_reserved_credit(message)
        with self._encoded_send(message, control=control) as frame:
            capacity_since = self._loop.time()
            while True:
                if not control:
                    await self._wait_for_send_capacity(len(frame), since=capacity_since, priority=priority)
                async with self._locked_write():
                    if not control and not self._credits.reserve(len(frame), priority=priority):
                        continue
                    if probe is not None:
                        self._native_probe_write = probe
                    try:
                        async with asyncio.timeout(write_timeout):
                            await self._loop.run_in_executor(
                                self._writer_pool, self._send_bytes_locked, frame, message, issued_at,
                            )
                        self._last_tx = time.monotonic()
                        return
                    except BaseException as exc:
                        await self._retire_failed_write(exc)
                        raise
                    finally:
                        if self._native_probe_write is probe:
                            self._native_probe_write = None

    def _send_bytes_locked(
        self, frame: bytes, message: dict[str, Any] | None = None, issued_at: float | None = None,
    ) -> None:
        with self._send_mutex:
            if self._closed:
                raise ConnectionError("ipc connection is closed")
            if issued_at is not None and message is not None:
                self._remember_request(message, issued_at)
            self._conn.send_bytes(frame)

    def send_direct(self, message: dict[str, Any]) -> None:
        """Queue control writes without parking the native reader or I/O loop."""
        self._queue_control_write(message)

    def _queue_control_write(self, message: dict[str, Any]) -> asyncio.Future:
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("direct pipe writes require the owner I/O loop")
        if self._closed:
            raise ConnectionError("ipc connection is closed")
        limit = 2 * _PIPE_PENDING_MESSAGES + 8
        if len(self._control_writes) >= limit:
            kind = str(message.get("kind") or "")[:48]
            raise IpcError(f"ipc control write backlog exceeded; pending={len(self._control_writes)} "
                           f"limit={limit} kind={kind}")
        future = self._loop.run_in_executor(self._writer_pool, self._send_bytes_locked, encode_frame(message))
        self._control_writes.add(future)
        future.add_done_callback(self._control_written)
        return future

    async def _send_control(self, message: dict[str, Any]) -> None:
        # At most one native timer write is pending. Cancellation of the
        # timer must not abort a healthy pipe while the Front detaches.
        await asyncio.shield(self._queue_control_write(message))

    def diagnostics(self) -> dict[str, Any]:
        snapshot = super().diagnostics()
        snapshot["control_writes_pending"] = len(self._control_writes)
        snapshot["control_write_limit"] = 2 * _PIPE_PENDING_MESSAGES + 8
        return snapshot

    def _control_written(self, future: asyncio.Future) -> None:
        self._control_writes.discard(future)
        if future.cancelled():
            return
        error = future.exception()
        if error is not None and not self._closed:
            self._fail_reader(error)
        elif error is None:
            self._last_tx = time.monotonic()

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                with self._read_native_lock:
                    if self._closed:
                        return
                    if not self._conn.poll(0.1):
                        continue
                    if self._closed:
                        return
                    frame = self._conn.recv_bytes(maxlength=MAX_FRAME_BYTES + HEADER.size)
                message = self._decode_pipe_frame(frame)
                # The independent loop, never the Runtime loop, owns decoding
                # results, receive credits, ACKs and heartbeat responders.
                accepted = asyncio.run_coroutine_threadsafe(self._accept_frame(message, len(frame)), self._loop)
                accepted.result()
        except Exception as exc:  # noqa: BLE001 - recv owns native/protocol errors
            if not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._fail_reader, exc)

    @staticmethod
    def _decode_pipe_frame(frame: bytes) -> dict[str, Any]:
        header_size = HEADER.size
        if len(frame) < header_size:
            raise IpcError("ipc pipe frame is truncated")
        (length,) = HEADER.unpack(frame[:header_size])
        body = frame[header_size:]
        if length != len(body):
            raise IpcError("ipc pipe frame length mismatch")
        return decode_frame(body)

    async def recv_frame(self, *, forwarding: bool = False) -> tuple[dict[str, Any], int]:
        try:
            return await on_loop(self._loop, self._recv(forwarding=forwarding))
        except asyncio.CancelledError:
            await self.close()
            raise
        except (EOFError, OSError) as exc:
            await self.close()
            raise ConnectionError("ipc connection closed") from exc

    async def close(self) -> None:
        await on_loop(self._loop, self._close())

    async def _close(self) -> None:
        if self._close_task is None:
            self._close_buffer()
            self._close_task = asyncio.create_task(self._close_native_pipe())
        await asyncio.shield(self._close_task)

    async def _close_native_pipe(self) -> None:
        try:
            # poll() owns a Windows Overlapped read even on an idle pipe.
            # Let its bounded wait collect completion before CloseHandle.
            # The default executor can be occupied by Runtime tools.
            while not self._read_native_lock.acquire(blocking=False):
                await asyncio.sleep(0.005)
            try:
                close = getattr(self._conn, "close", None)
                if callable(close):
                    close()
            finally:
                self._read_native_lock.release()
        finally:
            self._reader_pool.shutdown(wait=False, cancel_futures=True)
            self._writer_pool.shutdown(wait=False, cancel_futures=True)
