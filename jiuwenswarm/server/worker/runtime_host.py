# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The resident Runtime's resource owner, including failed startup cleanup."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from jiuwenswarm.server.worker import telemetry

logger = logging.getLogger(__name__)


@dataclass
class WorkerRuntime:
    """Own the constructed server and every Worker-created preparation task."""

    server: Any
    stop_event: asyncio.Event
    teammate_task: asyncio.Task | None = None
    zen_task: asyncio.Task | None = None
    image_task: asyncio.Task | None = None
    background_tasks: set[asyncio.Task] = field(default_factory=set)
    profile_prewarmer: Any = None
    idle_import: Any = None
    _extensions_shutdown_started: bool = field(default=False, init=False, repr=False)

    def spawn(self, coroutine: Coroutine[Any, Any, Any], *, name: str) -> asyncio.Task:
        """Keep finite background notifications attached to this owner."""
        if self.stop_event.is_set():
            coroutine.close()
            raise RuntimeError("Worker Runtime is stopping")
        task = asyncio.create_task(coroutine, name=name)
        self.background_tasks.add(task)

        def completed(value: asyncio.Task) -> None:
            self.background_tasks.discard(value)
            if not value.cancelled():
                error = value.exception()
                if error is not None:
                    logger.warning("[Worker] background task %s failed: %s", value.get_name(), error)

        task.add_done_callback(completed)
        return task

    async def shutdown(self) -> None:
        """Drain resources within the enclosing Worker service's deadline."""
        try:
            await self._shutdown_owned_resources()
        finally:
            try:
                if not self._extensions_shutdown_started:
                    await self._shutdown_extensions_and_memory()
            finally:
                registry_owner = getattr(self.server, "worker_callback_registry_owner", None)
                if registry_owner is not None:
                    registry_owner.close()
                    await asyncio.shield(registry_owner.aclose())

    async def _shutdown_extensions_and_memory(self) -> None:
        self._extensions_shutdown_started = True
        try:
            from jiuwenswarm.extensions_v2.assembly import shutdown_extensions

            await shutdown_extensions()
        except Exception:
            logger.exception("[Worker] extension shutdown failed; continuing resource cleanup")
        finally:
            from jiuwenswarm.server.runtime.memory_service import bundled_memory_service

            try:
                await bundled_memory_service.shutdown()
            except Exception:
                logger.exception("[Worker] bundled memory shutdown failed; continuing resource cleanup")

    async def _shutdown_owned_resources(self) -> None:
        """Keep registry dispatch available until SDK teardown has settled."""
        self.stop_event.set()
        try:
            from jiuwenswarm.enterprise.capabilities.workspace.usage_reconciler import (
                stop_usage_reconciler,
            )

            await stop_usage_reconciler()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Worker] workspace usage reconciler stop failed: %s", exc)
        if self.profile_prewarmer is not None:
            await self.profile_prewarmer.close()
        import_errors = []
        for prefetch in (self.idle_import,):
            if prefetch is not None:
                try:
                    await prefetch.close()
                except TimeoutError as error:
                    import_errors.append(error)
        owned = (self.image_task, self.teammate_task, self.zen_task, *self.background_tasks)
        tasks = list(dict.fromkeys(task for task in owned if task is not None))
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning("[Worker] optional preparation stop failed: %s", result)
        await telemetry.unbind_runtime_observability()
        stop = getattr(self.server, "stop", None)
        try:
            if callable(stop):
                await stop()
        finally:
            await self._shutdown_extensions_and_memory()
        # A stopped server can still have queued persistence writes. Join both
        # stores before closing application owners or reporting shutdown done.
        from jiuwenswarm.server.runtime.session.session_history import flush_pending_writes as flush_history
        from jiuwenswarm.server.runtime.session.session_metadata import flush_pending_writes as flush_metadata

        flushed = await asyncio.gather(
            asyncio.to_thread(flush_history, 10.0), asyncio.to_thread(flush_metadata, 10.0),
        )
        if not all(flushed):
            raise RuntimeError("Worker shutdown persistence barrier did not complete")
        from jiuwenswarm.server.runtime.agent_adapter.request_completion import drain_completion_announcements

        await drain_completion_announcements()
        from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_owner import (
            get_kv_cache_application_owner,
        )

        await get_kv_cache_application_owner().close()
        telemetry.shutdown_runtime_observability()
        from jiuwenswarm.runtime.kernel import process_kernel

        await process_kernel().close()
        from jiuwenswarm.agents.harness.team.a2x.a2x_registry_runtime import clear_blank_registration_cache

        clear_blank_registration_cache()
        if import_errors:
            raise RuntimeError("Worker optional imports still running after resource cleanup") from import_errors[0]
