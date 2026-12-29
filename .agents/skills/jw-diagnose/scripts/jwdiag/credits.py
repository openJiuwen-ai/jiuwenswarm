# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Observe exact JiuwenSwarm credit operations during a controlled IPC reproduction."""

import sys
import weakref
from collections import Counter


class CreditMonitor:
    def __init__(self) -> None:
        self.rows = weakref.WeakKeyDictionary()
        self.installed = []

    def sample(self) -> list[dict]:
        module = sys.modules.get("jiuwenswarm.server.ipc.flow_control")
        cls = getattr(module, "ReceiveCredits", None)
        if not cls:
            return []
        if not self.installed:
            self.install(cls)
        return [
            dict(counts, channel=id(credit), state=credit._state, tx=credit._tx_messages,
                 rx=credit._rx_messages, tx_bytes=credit._tx_bytes, rx_bytes=credit._rx_bytes)
            for credit, counts in list(self.rows.items())[:32] if not credit._closed
        ]

    def install(self, cls: type) -> None:
        original_receive = cls.received
        original_consume = cls.consumed
        original_reserve = cls.reserve

        def received(credit: object, size: int) -> None:
            original_receive(credit, size)
            self.rows.setdefault(credit, Counter())["received"] += 1

        def consumed(credit: object, size: int) -> None:
            original_consume(credit, size)
            self.rows.setdefault(credit, Counter())["consumed"] += 1

        def reserve(credit: object, size: int, *, priority: bool = False) -> bool:
            ok = original_reserve(credit, size, priority=priority)
            self.rows.setdefault(credit, Counter())["reserved" if ok else "denied"] += 1
            return ok

        for wrapper in (received, consumed, reserve):
            name = wrapper.__name__
            self.installed.append((cls, name, getattr(cls, name), wrapper))
            setattr(cls, name, wrapper)

    def restore(self) -> None:
        for cls, name, original, wrapper in self.installed:
            if getattr(cls, name) is wrapper:
                setattr(cls, name, original)
        self.installed.clear()
        self.rows.clear()
