# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compare committed session readings and publish changes on the host bus."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import logging
from pathlib import Path
from types import MappingProxyType

from openjiuwen.core.events import Event, EventHandlerOps, ExtensionEventBus, SessionContext

from jiuwenswarm.common import paths
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.extensions_v2.event_types.session_measure import (
    SESSION_MEASURE_EVENT, SessionMeasureError, SessionMeasureResult, SessionRequestUsage, UsageUnit,
)
from jiuwenswarm.server.runtime.session.query_views import read_session_query

logger = logging.getLogger(__name__)
SessionKey = tuple[str | None, Path, str]


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


async def read_measurement(context: SessionContext) -> dict:
    """Use the platform readers directly, independent of plugin query policies."""
    usage = await read_session_query("session.usage", {}, context)
    turns = await read_session_query("session.turns", {}, context)
    view = {"context": usage["context"]}
    if turns is not None:
        view["turns"] = turns
    return view


def _changed(previous: Mapping, current: Mapping) -> list[UsageUnit]:
    changes: list[UsageUnit] = []
    if current["context"] and current["context"] != previous.get("context"):
        changes.append("context")
    if "turns" in current and current["turns"] != previous.get("turns"):
        changes.append("turns")
    return changes


def _notification_input(
    view: Mapping, request: SessionRequestUsage | None, changes: list[UsageUnit],
) -> dict:
    """Keep native window readings without changing the shared query snapshot."""
    data = {**view, **(request or {}), "changed": changes}
    window = data.pop("context")
    data["context_tokens"] = window.get("tokens")
    if data.get("context_window_tokens") is None:
        data["context_window_tokens"] = window.get("window")
    if data.get("usage_percent") is None:
        # A percentage computed for another window size would be misleading.
        same_capacity = data["context_window_tokens"] == window.get("window")
        data["usage_percent"] = window.get("percent") if same_capacity else None
    return data


class SessionMeasurementService:
    """Share one comparison baseline between native updates and explicit Ops."""

    def __init__(self, bus: ExtensionEventBus, *, invocation_guard: Callable[[EventHandlerOps], bool]) -> None:
        self._bus = bus
        self._guard = invocation_guard
        self._previous: OrderedDict[SessionKey, dict] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()

    async def measure(self, ops: EventHandlerOps) -> SessionMeasureResult:
        """Check the active plugin's bound session without accepting caller data."""
        if not self._guard(ops):
            raise SessionMeasureError("UNBOUND_INVOCATION")
        if ops.session_context is None:
            raise SessionMeasureError("MISSING_SESSION_CONTEXT")
        return await self._measure(ops.session_context)

    async def _measure(
        self, context: SessionContext, request: SessionRequestUsage | None = None,
    ) -> SessionMeasureResult:
        # Channel and user may be absent on a native update for this same session.
        key = (TenantContext.current_tenant_key(), paths.get_agent_sessions_dir(), context.session_id)
        view = await read_measurement(context)
        changes = _changed(self._previous.get(key, {}), view)
        if changes:
            # Commit before awaiting handlers. Their replies cannot change the baseline.
            self._previous[key] = view
            self._previous.move_to_end(key)
            if len(self._previous) > 256:
                self._previous.popitem(last=False)
            data = _notification_input(view, request, changes)
            event = Event(SESSION_MEASURE_EVENT, _freeze(data))
            async with asyncio.timeout(5):
                await self._bus.trigger(event, context)
        return {"changed": changes}

    def publish(
        self, context: SessionContext, *, request: SessionRequestUsage | None = None,
    ) -> asyncio.Task | None:
        """Keep automatic measurement off the chat response path."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._notify(context, request))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _notify(self, context: SessionContext, request: SessionRequestUsage | None) -> None:
        try:
            await self._measure(context, request)
        except Exception:  # A telemetry failure must not interrupt a completed round.
            logger.warning("[ExtensionsV2] session.measure failed for session=%s", context.session_id, exc_info=True)

    async def close(self) -> None:
        """Stop outstanding native notifications before unloading plugins."""
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._previous.clear()
