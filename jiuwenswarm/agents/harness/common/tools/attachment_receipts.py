# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Request-scoped receipts for local conversation attachments."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from openjiuwen.core.runner.callback import AbortError

_ACK_WAIT_SECONDS = 2.0


@dataclass
class AttachmentReceipts:
    connection_id: str
    pending: dict[str, asyncio.Event] = field(default_factory=dict)
    deliveries: dict[tuple[str, int, str], str] = field(default_factory=dict)
    attempts: dict[str, int] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def acknowledge(self, connection_id: str, delivery_id: str) -> None:
        if connection_id == self.connection_id and delivery_id in self.pending:
            self.pending[delivery_id].set()

    @staticmethod
    def _version(record: dict) -> tuple[str, int, str]:
        return record["path"], record["mtime_ns"], record["sha256"]

    def confirmed(self, record: dict) -> bool:
        delivery_id = self.deliveries.get(self._version(record))
        return delivery_id is not None and self.pending[delivery_id].is_set()

    async def push(self, send_push, message, records, *, force=False):
        """Retry only unacknowledged entries, reusing each delivery ID."""
        async with self.lock:
            items = {}
            for item, record in zip(message["payload"]["files"], records, strict=True):
                key = self._version(record)
                if force or key not in self.deliveries:
                    self.deliveries[key] = uuid.uuid4().hex
                delivery_id = self.deliveries[key]
                self.pending.setdefault(delivery_id, asyncio.Event())
                items[delivery_id] = {
                    **item,
                    "delivery_id": delivery_id,
                    "sha256": record["sha256"],
                }
            unknown = False
            for attempt in range(2):
                missing = []
                for key, item in items.items():
                    if not self.pending[key].is_set() and self.attempts.get(key, 0) < 2:
                        missing.append(item)
                if not missing:
                    break
                for item in missing:
                    key = item["delivery_id"]
                    self.attempts[key] = self.attempts.get(key, 0) + 1
                payload = {**message["payload"], "files": missing}
                try:
                    async with asyncio.timeout(_ACK_WAIT_SECONDS):
                        if await send_push({**message, "payload": payload}) > 0:
                            unknown = True
                            for item in missing:
                                await self.pending[item["delivery_id"]].wait()
                except AbortError:
                    raise
                except OSError:
                    unknown = True
                if not attempt and any(not self.pending[k].is_set() for k in items):
                    await asyncio.sleep(0.1)
            accepted = []
            for key, item in items.items():
                if self.pending[key].is_set():
                    accepted.append(item["path"])
            return accepted, unknown and len(accepted) < len(items)


_owner: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "attachment_receiver", default=None
)


@contextmanager
def receive_attachment_acks(request, connection_id: str):
    owner = None
    if (getattr(request, "metadata", None) or {}).get("attachment_receipts") == "v1":
        owner = (request.request_id, request.channel_id, connection_id)
    token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(token)


def attachment_receiver(request_id: str | None) -> dict[str, str]:
    owner = _owner.get()
    if owner is None or request_id != owner[0]:
        return {}
    return {"attachment_channel": owner[1], "attachment_connection": owner[2]}


def attachment_receipts(session_id, request_id, channel_id):
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
        active_attachment_writes,
    )

    writes = active_attachment_writes(session_id)
    if (
        writes is None
        or writes.request_id != request_id
        or writes.channel_id != channel_id
    ):
        return None
    return writes.receipts
