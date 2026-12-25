# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Own the bundled memory transports independently of Worker preparation."""

import asyncio

from jiuwenswarm.common.memory_config import (
    bundled_memory_enabled,
    save_bundled_memory_enabled,
    uses_personal_memory_service,
)


class BundledMemoryService:
    """Serialize service preparation, plugin toggles and Worker shutdown."""

    def __init__(self) -> None:
        self._preparation = asyncio.Lock()
        self._transition = asyncio.Lock()
        self._stopping = False
        self._closed = False

    async def prepare(self, config: dict) -> dict | None:
        """Prepare the enabled plugin's transport and return any Local routing options."""
        async with self._preparation:
            if self._stopping or self._closed:
                raise ValueError("The bundled memory service is stopping")
            if not await asyncio.to_thread(bundled_memory_enabled):
                raise ValueError("The bundled memory plugin is disabled")
            return await self._start(config)

    async def _start(self, config: dict, *, owned_only: bool = False) -> dict | None:
        if not uses_personal_memory_service():
            return None
        from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import get_jiuwen_builtin_config
        from jiuwenswarm.agents.harness.common.memory.plugin import (
            memory_http_server_options, plugin_uses_local_memory,
        )

        settings = get_jiuwen_builtin_config(config)
        if plugin_uses_local_memory(settings):
            if owned_only and settings.get("managed") is not True:
                return None
            from .memory_local_service import local_memory_service

            return await local_memory_service.prepare(config, settings)

        from .managed_memory_http import managed_memory_http

        if not managed_memory_http.status()["running"]:
            start = asyncio.create_task(asyncio.to_thread(
                managed_memory_http.start, config, memory_http_server_options(config),
            ))
            try:
                await asyncio.shield(start)
            except asyncio.CancelledError:
                # A cancelled waiter must not allow a late listener to outlive stop().
                await asyncio.gather(start, return_exceptions=True)
                raise
        return None

    async def set_enabled(self, enabled: bool) -> None:
        """Apply the application-wide switch and wait for the owned service to follow it."""
        task = asyncio.create_task(self._set_enabled(enabled))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def _set_enabled(self, enabled: bool) -> None:
        async with self._transition:
            if self._closed:
                raise ValueError("The bundled memory service is stopping")
            if not enabled:
                await asyncio.to_thread(save_bundled_memory_enabled, False)
                await self._stop()
                return

            from jiuwenswarm.common.config import get_config

            was_enabled = await asyncio.to_thread(bundled_memory_enabled)
            try:
                async with self._preparation:
                    await self._start(await asyncio.to_thread(get_config), owned_only=True)
                    if not was_enabled:
                        await asyncio.to_thread(save_bundled_memory_enabled, True)
            except Exception:
                if not was_enabled:
                    await self._stop()
                raise

    async def shutdown(self) -> None:
        """Stop resources on Worker shutdown without changing the saved switch."""
        async with self._transition:
            self._closed = True
            await self._stop()

    async def _stop(self) -> None:
        from jiuwenswarm.agents.harness.common.memory.system_plugin import release_system_memory_sessions

        self._stopping = True
        try:
            # Wait for a preparation admitted before disable, then release the lock
            # before draining callbacks that may still be waiting to enter prepare().
            async with self._preparation:
                pass
            try:
                await release_system_memory_sessions()
            finally:
                await self._stop_transports()
        finally:
            self._stopping = False

    async def _stop_transports(self) -> None:
        from .managed_memory_http import managed_memory_http
        from .memory_local_service import local_memory_service
        from .memory_portal import close_memory_portal_services

        try:
            await close_memory_portal_services()
        finally:
            try:
                stop_local = local_memory_service.close if self._closed else local_memory_service.stop
                await stop_local()
            finally:
                await asyncio.to_thread(managed_memory_http.stop)


bundled_memory_service = BundledMemoryService()
