# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Loop-owned, fail-fast admission; waiting for admission never retains data."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from jiuwenswarm.server.ipc.protocol import IpcSendBusy


class SendBudget:
    """Bound both concurrent producers and their retained wire-size weight."""

    def __init__(self, messages: int, size: int) -> None:
        self.limit_messages = messages
        self.limit_bytes = size
        self.messages = 0
        self.bytes = 0

    @contextmanager
    def reserve(self) -> Iterator[_Reservation]:
        if self.messages >= self.limit_messages:
            raise IpcSendBusy("IPC pending send count limit reached")
        self.messages += 1
        reservation = _Reservation(self)
        try:
            yield reservation
        finally:
            self.messages -= 1
            self.bytes -= reservation.size


@dataclass
class _Reservation:
    budget: SendBudget
    size: int = 0

    @property
    def available_bytes(self) -> int:
        return self.budget.limit_bytes - self.budget.bytes

    def charge(self, size: int) -> None:
        if size > self.available_bytes:
            raise IpcSendBusy("IPC pending send byte limit reached")
        self.budget.bytes += size
        self.size += size


def wire_size(message: dict[str, Any], *, limit: int) -> int:
    """Measure without retaining another complete JSON string or byte frame."""
    size = 0
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    for part in encoder.iterencode(message):
        if len(part) > limit - size:
            del part
            raise IpcSendBusy("IPC pending send byte limit reached")
        size += len(part.encode("utf-8"))
        if size > limit:
            del part
            raise IpcSendBusy("IPC pending send byte limit reached")
    return size
