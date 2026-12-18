# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compare committed session readings and publish changes on the host bus."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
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


def _session_key(context: SessionContext) -> SessionKey:
    # Native updates may omit the channel and user of the same session.
    return TenantContext.current_tenant_key(), paths.get_agent_sessions_dir(), context.session_id


@dataclass(eq=False, slots=True)
class _Measurement:
    context: SessionContext
    update: ContextUsageUpdate | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    owner: asyncio.Task | None = None


async def read_measurement(context: SessionContext) -> dict:
    """Use the platform readers directly, independent of plugin query policies."""
    usage = await read_session_query("session.usage", {}, context)
    turns = await read_session_query("session.turns", {}, context)
    view = {"context": usage["context"]}
    if turns is not None:
        view["turns"] = turns
    return view


def _effective_window(window: Mapping, update: ContextUsageUpdate | None, previous: Mapping) -> dict:
    """Resolve the window once for both change detection and delivery."""
    result = dict(window)
    if update is not None:
        capacity = update.context_window_tokens
        if capacity is not None and capacity != result.get("window"):
            result["window"] = capacity
            result.pop("percent", None)
        if update.usage_percent is not None:
            result["percent"] = update.usage_percent
            return result

    # A query rounds percentages. Keep the native precision for the same window.
    if "percent" in result and all(result.get(key) == previous.get(key) for key in ("tokens", "window")):
        result["percent"] = previous.get("percent", result["percent"])
    return result


def _changed(previous: Mapping, current: Mapping) -> list[UsageUnit]:
    changes: list[UsageUnit] = []
    prior_window = previous.get("context", {})
    if any(value != prior_window.get(key) for key, value in current["context"].items()):
        changes.append("context")
    if "turns" in current and current["turns"] != previous.get("turns"):
        changes.append("turns")
    return changes


def _notification_input(
    view: Mapping, changes: list[UsageUnit], context: SessionContext, update: ContextUsageUpdate | None,
) -> SessionMeasureInput:
    """Attach request data only after the window and turn comparison."""
    window = view["context"]
    data = SessionMeasureInput(
        context_tokens=window.get("tokens"), context_window_tokens=window.get("window"),
        usage_percent=window.get("percent"), changed=tuple(changes),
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

    def __init__(
        self, bus: ExtensionEventBus, *, invocation_guard: Callable[[EventHandlerOps], bool],
        has_subscribers: Callable[[], bool],
    ) -> None:
        self._bus = bus
        self._guard = invocation_guard
        self._has_subscribers = has_subscribers
        self._previous: OrderedDict[SessionKey, dict] = OrderedDict()
        self._queues: dict[SessionKey, deque[_Measurement]] = {}
        self._tasks: set[asyncio.Task] = set()

    def _enqueue(self, key: SessionKey, item: _Measurement) -> None:
        queue = self._queues.setdefault(key, deque())
        queue.append(item)
        if len(queue) == 1:
            item.ready.set()

    def _finish(self, key: SessionKey, item: _Measurement) -> None:
        queue = self._queues[key]
        queue.remove(item)
        if queue:
            queue[0].ready.set()
        else:
            del self._queues[key]

    async def measure(self, ops: EventHandlerOps) -> SessionMeasureResult:
        """Check the active plugin's bound session without accepting caller data."""
        if not self._guard(ops):
            raise SessionMeasureError("UNBOUND_INVOCATION")
        if ops.session_context is None:
            raise SessionMeasureError("MISSING_SESSION_CONTEXT")
        key = _session_key(ops.session_context)
        queue = self._queues.get(key)
        if queue and queue[0].owner is asyncio.current_task():
            # The notifying handler already observes the committed measurement.
            return {"changed": []}
        item = _Measurement(ops.session_context)
        self._enqueue(key, item)
        try:
            return await self._measure(key, item)
        finally:
            self._finish(key, item)

    async def _measure(self, key: SessionKey, item: _Measurement) -> SessionMeasureResult:
        await item.ready.wait()
        item.owner = asyncio.current_task()
        context, update = item.context, item.update
        view = await read_measurement(context)
        previous = self._previous.get(key, {})
        view["context"] = _effective_window(view["context"], update, previous.get("context", {}))
        changes = _changed(previous, view)
        if changes:
            # A turn-only observation must not discard the last known window.
            previous.update((unit, view[unit]) for unit in changes)
            self._previous[key] = previous
            self._previous.move_to_end(key)
            if len(self._previous) > 256:
                self._previous.popitem(last=False)
            payload = MappingProxyType(_notification_input(view, changes, context, update))
            async with asyncio.timeout(5):
                await self._bus.trigger(Event(SESSION_MEASURE_EVENT, payload), context)
        return {"changed": changes}

    def publish(self, context: SessionContext, update: ContextUsageUpdate) -> None:
        """Keep automatic measurement off the chat response path."""
        if not self._has_subscribers():
            return
        key = _session_key(context)
        queue = self._queues.get(key)
        # Fold a burst into the last waiting native check, never across an explicit call.
        if queue and len(queue) > 1 and queue[-1].update is not None:
            queue[-1].context = context
            queue[-1].update = update
            return
        item = _Measurement(context, update)
        self._enqueue(key, item)
        task = asyncio.create_task(self._notify(key, item))
        self._tasks.add(task)

        def done(completed: asyncio.Task) -> None:
            # Also release a task cancelled before its first coroutine step.
            self._tasks.discard(completed)
            self._finish(key, item)

        task.add_done_callback(done)

    async def _notify(self, key: SessionKey, item: _Measurement) -> None:
        try:
            await self._measure(key, item)
        except Exception:  # A telemetry failure must not interrupt a completed round.
            logger.warning("[ExtensionsV2] session.measure failed for session=%s", item.context.session_id, exc_info=True)

    async def close(self) -> None:
        """Stop outstanding native notifications before unloading plugins."""
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._previous.clear()
