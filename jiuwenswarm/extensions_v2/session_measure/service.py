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
from jiuwenswarm.extensions_v2.event_types.context_usage import ContextUsageUpdate
from jiuwenswarm.extensions_v2.event_types.session_measure import (
    SESSION_MEASURE_EVENT, SessionMeasureError, SessionMeasureInput, SessionMeasureResult, UsageUnit,
)
from jiuwenswarm.server.runtime.session.query_views import read_session_query
from jiuwenswarm.server.runtime.session.session_statistics import SESSION_USAGE_INFO_KEY

logger = logging.getLogger(__name__)
SessionKey = tuple[str | None, Path, str]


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
    view: Mapping, changes: list[UsageUnit], context: SessionContext, update: ContextUsageUpdate | None,
) -> SessionMeasureInput:
    """Attach request data only after the window and turn comparison."""
    window = view["context"]
    capacity = update.context_window_tokens if update else None
    percent = update.usage_percent if update else None
    if capacity is None:
        capacity = window.get("window")
    if percent is None and capacity == window.get("window"):
        percent = window.get("percent")
    data = SessionMeasureInput(
        context_tokens=window.get("tokens"), context_window_tokens=capacity,
        usage_percent=percent, changed=tuple(changes),
    )
    if "turns" in view:
        data["turns"] = view["turns"]
    if update is not None:
        turn = context.metadata[SESSION_USAGE_INFO_KEY]["turn"] or {}
        inputs, cached = turn.get("input_tokens"), turn.get("cache_tokens")
        data.update(
            session_id=context.session_id, request_id=update.request_id, model=update.model,
            input_tokens=inputs, output_tokens=turn.get("output_tokens"), total_tokens=turn.get("total_tokens"),
            cache_tokens=cached, cache_hit_rate=f"{cached / inputs:.1%}" if inputs and cached is not None else None,
        )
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
        self, context: SessionContext, update: ContextUsageUpdate | None = None,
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
            payload = MappingProxyType(_notification_input(view, changes, context, update))
            async with asyncio.timeout(5):
                await self._bus.trigger(Event(SESSION_MEASURE_EVENT, payload), context)
        return {"changed": changes}

    def publish(self, context: SessionContext, update: ContextUsageUpdate) -> None:
        """Keep automatic measurement off the chat response path."""
        task = asyncio.create_task(self._notify(context, update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _notify(self, context: SessionContext, update: ContextUsageUpdate) -> None:
        try:
            await self._measure(context, update)
        except Exception:  # A telemetry failure must not interrupt a completed round.
            logger.warning("[ExtensionsV2] session.measure failed for session=%s", context.session_id, exc_info=True)

    async def close(self) -> None:
        """Stop outstanding native notifications before unloading plugins."""
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._previous.clear()
