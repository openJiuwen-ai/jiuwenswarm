# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Invocation-local, read-only S0 evidence for public verification lanes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Investigation:
    """A serialized observation, never a proposed check or a verdict."""

    session_id: str
    evidence: str
    source: str


@dataclass
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    evidence: Investigation | None = None


@dataclass
class _Batch:
    admission: asyncio.Event | None
    share: bool
    slots: dict[str, _Slot] = field(default_factory=dict)


_group: ContextVar[_Batch | None] = ContextVar("lh_public_investigations", default=None)


@contextmanager
def shared_public_investigations(
    admission: asyncio.Event | None = None, *, share: bool = True,
) -> Iterator[None]:
    """Give only tasks created in this batch access to its admission and read-only observations."""
    token = _group.set(_Batch(admission, share))
    try:
        yield
    finally:
        _group.reset(token)


async def wait_for_public_admission() -> None:
    """While waiting for a first receipt, only already admitted calls may finish."""
    group = _group.get()
    if group is not None and group.admission is not None:
        await group.admission.wait()


async def investigate_once(
    binding: str, investigate: Callable[[bool], Awaitable[Investigation]],
) -> tuple[Investigation, bool]:
    """Use the first successful read for this exact snapshot, role and input.

    The producer runs in the owning lane, so cancellation still drains its native
    worker. Neither a failed call nor an interrupted one publishes evidence.
    """
    group = _group.get()
    if group is None or not group.share or not binding:
        return await investigate(False), False
    slot = group.slots.setdefault(binding, _Slot())
    async with slot.lock:
        if slot.evidence is not None:
            return slot.evidence, True
        observation = await investigate(True)
        slot.evidence = observation
        return observation, False
