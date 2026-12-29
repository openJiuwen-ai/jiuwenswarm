# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Periodic idle session-adapter sweep for silent tenant roots.

Request paths already schedule ``_evict_idle_session_adapters`` on the root
that just handled traffic. A root that never receives another request would
otherwise keep its idle session adapters until process exit. This sweeper
walks every cached Manager in the Worker Runtime and reuses the same eviction
path, independent of later requests.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_ENV = "JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC"
SWEEP_BATCH_ENV = "JIUWENSWARM_SESSION_ADAPTER_SWEEP_BATCH_SIZE"
DEFAULT_SWEEP_INTERVAL_SEC = 60
DEFAULT_SWEEP_BATCH_SIZE = 32
_SLOW_SWEEP_WARN_MS = 1000.0
_INTERVAL_WARN_RATIO = 10


def _parse_int_env(name: str, default: int) -> int | None:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        logger.warning(
            "[session-adapter-sweeper] ignoring non-numeric %s=%s, fallback to %s",
            name,
            raw,
            default,
        )
        return default


def resolve_sweep_interval_sec() -> int:
    """Return the sweep interval in seconds. ``<=0`` disables the sweeper."""
    value = _parse_int_env(SWEEP_INTERVAL_ENV, DEFAULT_SWEEP_INTERVAL_SEC)
    if value is None:
        return DEFAULT_SWEEP_INTERVAL_SEC
    return value


def resolve_sweep_batch_size() -> int:
    """Return the per-round eviction cap. Invalid values fall back to 32."""
    value = _parse_int_env(SWEEP_BATCH_ENV, DEFAULT_SWEEP_BATCH_SIZE)
    if value is None or value <= 0:
        if value is not None and value <= 0:
            logger.warning(
                "[session-adapter-sweeper] ignoring non-positive %s=%s, fallback to %s",
                SWEEP_BATCH_ENV,
                value,
                DEFAULT_SWEEP_BATCH_SIZE,
            )
        return DEFAULT_SWEEP_BATCH_SIZE
    return value


def _iter_root_adapters(runtime: Any) -> list[Any]:
    tenant = getattr(runtime, "_tenant", None)
    iter_managers = getattr(tenant, "iter_managers_for_host_event", None)
    if not callable(iter_managers):
        return []

    roots: list[Any] = []
    seen: set[int] = set()
    for manager in iter_managers():
        agents = getattr(manager, "agents", None)
        if not isinstance(agents, dict):
            continue
        for channel_agents in agents.values():
            if not isinstance(channel_agents, dict):
                continue
            for facade in channel_agents.values():
                adapter = getattr(facade, "_adapter", None)
                if adapter is None:
                    continue
                if getattr(adapter, "_is_session_scoped_adapter", False):
                    continue
                evict = getattr(adapter, "evict_idle_session_adapters", None)
                if not callable(evict):
                    continue
                adapter_id = id(adapter)
                if adapter_id in seen:
                    continue
                seen.add(adapter_id)
                roots.append(adapter)
    return roots


def _count_session_adapters(roots: list[Any]) -> int:
    total = 0
    for adapter in roots:
        session_adapters = getattr(adapter, "_session_adapters", None)
        if isinstance(session_adapters, dict):
            total += len(session_adapters)
    return total


class SessionAdapterSweeper:
    """Own the Runtime-scoped periodic sweep task."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._round_running = False

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

    def start(self) -> None:
        interval = resolve_sweep_interval_sec()
        batch_size = resolve_sweep_batch_size()
        if interval <= 0:
            logger.info("[session-adapter-sweeper] disabled")
            return
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(
            self._loop(interval, batch_size),
            name="session-adapter-sweeper",
        )
        logger.info(
            "[session-adapter-sweeper] enabled: interval=%ss batch=%s",
            interval,
            batch_size,
        )

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def sweep_once(self, batch_size: int | None = None) -> dict[str, int]:
        """Run one sweep round and return the counters written to logs."""
        limit = resolve_sweep_batch_size() if batch_size is None else max(1, int(batch_size))
        tenant = getattr(self._runtime, "_tenant", None)
        iter_managers = getattr(tenant, "iter_managers_for_host_event", None)
        managers = list(iter_managers()) if callable(iter_managers) else []
        roots = _iter_root_adapters(self._runtime)
        scanned = _count_session_adapters(roots)
        evicted = 0
        remaining_budget = limit
        for adapter in roots:
            if remaining_budget <= 0:
                break
            try:
                removed = int(
                    await adapter.evict_idle_session_adapters(batch_size=remaining_budget)
                )
            except Exception:
                logger.exception(
                    "[session-adapter-sweeper] root sweep failed",
                )
                continue
            evicted += max(0, removed)
            remaining_budget -= max(0, removed)
        remaining = _count_session_adapters(_iter_root_adapters(self._runtime))
        skipped = max(0, scanned - evicted)
        return {
            "managers": len(managers),
            "roots": len(roots),
            "scanned": scanned,
            "evicted": evicted,
            "skipped": skipped,
            "remaining": remaining,
            "batch": limit,
        }

    async def _loop(self, interval: int, batch_size: int) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            if self._round_running:
                logger.info(
                    "[session-adapter-sweeper] skip overlapping round interval=%ss",
                    interval,
                )
                continue
            self._round_running = True
            started = time.monotonic()
            try:
                stats = await self.sweep_once(batch_size)
            except Exception:
                logger.exception("[session-adapter-sweeper] sweep failed")
                continue
            finally:
                self._round_running = False
            duration_ms = (time.monotonic() - started) * 1000
            logger.info(
                "[session-adapter-sweeper] duration_ms=%.1f managers=%s roots=%s "
                "scanned=%s evicted=%s skipped=%s remaining=%s interval=%ss batch=%s",
                duration_ms,
                stats["managers"],
                stats["roots"],
                stats["scanned"],
                stats["evicted"],
                stats["skipped"],
                stats["remaining"],
                interval,
                stats["batch"],
            )
            if (
                duration_ms > _SLOW_SWEEP_WARN_MS
                or duration_ms * _INTERVAL_WARN_RATIO > interval * 1000
            ):
                logger.warning(
                    "[session-adapter-sweeper] sweep占空比过高: duration_ms=%.1f "
                    "interval=%ss batch=%s",
                    duration_ms,
                    interval,
                    stats["batch"],
                )
