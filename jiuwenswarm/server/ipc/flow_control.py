# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Connection-local receive credits, owned by the IPC event loop.

Control frames never spend business receive credits. Negotiation uses an
ordered barrier so frames already in flight remain accounted for, including
when connecting to a Worker that started publishing before HELLO validation.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from jiuwenswarm.server.ipc.protocol import IpcError, KIND_DELIVERY_ACK, KIND_HEARTBEAT

KIND_FLOW = "ipc.flow"
FLOW_CAPABILITY = "receive-credits-v1"
_CONTROL_KINDS = frozenset({KIND_FLOW, KIND_HEARTBEAT, KIND_DELIVERY_ACK})
# Match the existing grace for a stalled business loop; brief overload is not EOF.
_CREDIT_STALL_TIMEOUT = 180.0
_CREDIT_WAIT_TIMEOUT = 600.0
_PRIORITY_RESERVE_MESSAGES = 8
_PRIORITY_RESERVE_BYTES = 1024 * 1024


class ReceiveCredits:
    """Bound business frames without parking the reader behind their consumer."""

    def __init__(self, send_control: Callable[[dict[str, Any]], None]) -> None:
        self._send_control = send_control
        self._changed = asyncio.Event()
        self._ready = asyncio.Event()
        self._state = "legacy"
        self._closed = False
        self._last_progress = 0.0
        self._tx_messages = self._tx_bytes = 0
        self._tx_limit_messages = self._tx_limit_bytes = 0
        self._rx_messages = self._rx_bytes = 0
        self._rx_limit_messages = self._rx_limit_bytes = 0

    @property
    def enabled(self) -> bool:
        return self._state in {"opening", "active"}

    def advertise(self) -> bool:
        """Fence new Worker output until the Front chooses credits or legacy IPC."""
        if self._state != "legacy":
            return False
        self._state = "offered"
        return True

    def observe_peer(self, message: dict[str, Any]) -> None:
        if self._state == "offered" and message.get("kind") != KIND_FLOW:
            # Old Fronts choose legacy mode with their first attach, startup
            # acceptance, request or heartbeat. No timeout can race a new peer.
            self._state = "legacy"
            self._changed.set()

    @staticmethod
    def is_control(message: dict[str, Any]) -> bool:
        kind = message.get("kind")
        return isinstance(kind, str) and kind in _CONTROL_KINDS

    async def start(self, messages: int, size: int) -> None:
        self.offer(messages, size)
        if self._state == "opening":
            await self._ready.wait()
        self._check_open()

    def offer(self, messages: int, size: int) -> None:
        """Start from the reader without awaiting the peer's ordered barrier."""
        self._check_open()
        if self._state != "legacy":
            return
        self._state = "opening"
        self._rx_limit_messages, self._rx_limit_bytes = messages, size
        self._send_control({"kind": KIND_FLOW, "phase": "open", "messages": messages, "bytes": size})

    def handle(self, frame: dict[str, Any], *, messages: int, size: int,
               pending_messages: int, pending_bytes: int) -> None:
        phase = frame.get("phase")
        if not isinstance(phase, str):
            raise IpcError("invalid ipc receive credit phase")
        if phase in {"open", "ready"}:
            peer_messages = self._integer(frame, "messages", positive=True)
            peer_bytes = self._integer(frame, "bytes", positive=True)
            if peer_messages > 256 or peer_bytes > 64 * 1024 * 1024:
                raise IpcError("ipc receive credit window exceeds transport bounds")
            if phase == "open" and self._state in {"legacy", "offered"}:
                self._state = "active"
                self._rx_limit_messages, self._rx_limit_bytes = messages, size
                self._tx_limit_messages, self._tx_limit_bytes = peer_messages, peer_bytes
                self._begin_receive(pending_messages, pending_bytes)
                # The marker precedes all newly credit-controlled business writes.
                self._send_control({"kind": KIND_FLOW, "phase": "ready", "messages": messages, "bytes": size})
                self._grant(max(0, self._rx_messages), max(0, self._rx_bytes))
            elif phase == "ready" and self._state == "opening":
                self._state = "active"
                self._tx_limit_messages, self._tx_limit_bytes = peer_messages, peer_bytes
                self._begin_receive(pending_messages, pending_bytes)
                self._grant(max(0, self._rx_messages), max(0, self._rx_bytes))
                self._ready.set()
            else:
                raise IpcError("unexpected ipc receive credit negotiation")
        elif phase == "credit" and self._state == "active":
            count = self._integer(frame, "messages")
            byte_count = self._integer(frame, "bytes")
            if (count + self._tx_messages > self._tx_limit_messages
                    or byte_count + self._tx_bytes > self._tx_limit_bytes):
                raise IpcError("ipc peer granted excess receive credits")
            self._tx_messages += count
            self._tx_bytes += byte_count
            if count or byte_count:
                self._last_progress = asyncio.get_running_loop().time()
            self._changed.set()
        else:
            raise IpcError("unexpected ipc receive credit frame")

    def _begin_receive(self, pending_messages: int, pending_bytes: int) -> None:
        self._rx_messages = self._rx_limit_messages - pending_messages
        self._rx_bytes = self._rx_limit_bytes - pending_bytes

    @staticmethod
    def _integer(frame: dict[str, Any], key: str, *, positive: bool = False) -> int:
        value = frame.get(key)
        if type(value) is not int or value < int(positive):
            raise IpcError("invalid ipc receive credit field")
        return value

    def _check_open(self) -> None:
        if self._closed:
            raise ConnectionError("ipc connection is closed")

    def _available(self, size: int, priority: bool) -> bool:
        reserve_messages = 0 if priority else min(_PRIORITY_RESERVE_MESSAGES, self._tx_limit_messages // 2)
        reserve_bytes = 0 if priority else min(_PRIORITY_RESERVE_BYTES, self._tx_limit_bytes // 4)
        return (self._tx_messages > reserve_messages
                and self._tx_bytes >= size + reserve_bytes)

    async def wait(self, size: int, *, since: float, priority: bool = False) -> None:
        loop = asyncio.get_running_loop()
        blocked_at = loop.time()
        while True:
            self._check_open()
            if self._state == "legacy":
                return
            reserve_bytes = 0 if priority else min(_PRIORITY_RESERVE_BYTES, self._tx_limit_bytes // 4)
            if self._state == "active" and size + reserve_bytes > self._tx_limit_bytes:
                raise IpcError("ipc frame exceeds peer receive window")
            if self._available(size, priority):
                return
            now = loop.time()
            progress_deadline = max(blocked_at, self._last_progress) + _CREDIT_STALL_TIMEOUT
            budget_deadline = since + _CREDIT_WAIT_TIMEOUT
            if now >= budget_deadline:
                raise TimeoutError("ipc business receive capacity wait exceeded its send budget")
            if now >= progress_deadline:
                raise TimeoutError("ipc peer stopped consuming business frames")
            self._changed.clear()
            try:
                async with asyncio.timeout_at(min(progress_deadline, budget_deadline)):
                    await self._changed.wait()
            except TimeoutError:
                # Recheck close, capacity and progress before committing a timeout.
                continue

    def reserve(self, size: int, *, priority: bool = False) -> bool:
        """Recheck under the writer lock, including a concurrent negotiation."""
        self._check_open()
        if self._state == "legacy":
            return True
        if not self._available(size, priority):
            return False
        self._tx_messages -= 1
        self._tx_bytes -= size
        return True

    def received(self, size: int) -> None:
        if self._state != "active":
            return
        if self._rx_messages <= 0 or self._rx_bytes < size:
            raise IpcError("ipc peer exceeded receive credits")
        self._rx_messages -= 1
        self._rx_bytes -= size

    def consumed(self, size: int) -> None:
        if self._state != "active" or self._closed:
            return
        count = max(0, self._rx_messages + 1) - max(0, self._rx_messages)
        byte_count = max(0, self._rx_bytes + size) - max(0, self._rx_bytes)
        self._rx_messages += 1
        self._rx_bytes += size
        self._grant(count, byte_count)

    def _grant(self, count: int, size: int) -> None:
        if count or size:
            self._send_control({"kind": KIND_FLOW, "phase": "credit", "messages": count, "bytes": size})

    def close(self) -> None:
        self._closed = True
        self._changed.set()
        self._ready.set()
