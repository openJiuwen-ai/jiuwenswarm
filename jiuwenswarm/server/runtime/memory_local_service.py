# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Local memory ownership belongs to the resident Worker, across plugin reloads."""

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from jiuwenswarm.server.memory_shutdown import force_stop_local

if TYPE_CHECKING:
    from jiuwen_memory_entry.local.home import MemoryHome
    from jiuwen_memory_entry.local.swarm import SwarmLocalService

logger = logging.getLogger(__name__)


def _load_local_service() -> type["SwarmLocalService"]:
    from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
        LOCAL_MEMORY_DEPENDENCY_ERROR, supports_local_memory,
    )

    if not supports_local_memory():
        raise ValueError(LOCAL_MEMORY_DEPENDENCY_ERROR)
    from jiuwen_memory_entry.local.swarm import SwarmLocalService

    return SwarmLocalService


def resolve_local_memory_home(settings: Mapping[str, object]) -> "MemoryHome":
    """Resolve the same home for Worker startup and the Local Portal."""
    from jiuwen_memory_entry.local.home import MemoryHome, resolve_home

    path = settings.get("local_home") or settings.get("home")
    if isinstance(path, (str, Path)) and path:
        return MemoryHome(Path(path).expanduser().resolve())
    if settings.get("managed") is True:
        from jiuwenswarm.common.paths import get_user_workspace_dir

        return MemoryHome((get_user_workspace_dir() / "memory" / "agent-memory").resolve())
    return resolve_home()


class LocalMemoryServiceOwner:
    def __init__(self) -> None:
        self._owner = None
        self._lock = asyncio.Lock()
        self._closing = False
        self._starting: asyncio.Task | None = None

    async def prepare(self, config: dict, settings: dict) -> dict:
        from jiuwenswarm.agents.harness.common.memory.local_connection import (
            _initialize_local_memory_service_home, ensure_local_memory_connection,
        )

        async with self._lock:
            if self._closing:
                raise RuntimeError("Worker memory is stopping")
            if self._starting is not None:
                # Finish a cancelled threaded start before accepting another one.
                await self.stop()
            managed = settings.get("managed") is True
            if "managed" in settings and not isinstance(settings["managed"], bool):
                raise ValueError("Local memory managed must be a boolean")
            service_type = _load_local_service()
            home = resolve_local_memory_home(settings)
            if managed:
                if self._owner is not None and self._owner.home.canonical != home.canonical:
                    raise RuntimeError("Worker already owns a different memory home")
                if self._owner is None:
                    if not home.service_config.exists():
                        if home.root.exists() and (not home.root.is_dir() or any(home.root.iterdir())):
                            raise ValueError("Local memory directory is not empty but service.yaml is missing")
                        await asyncio.to_thread(_initialize_local_memory_service_home, home, managed=True)
                    if self._closing:
                        raise RuntimeError("Worker memory is stopping")
                    self._owner = service_type(home)
                # Cancellation must not discard a successful threaded start's ownership.
                owner = self._owner
                start = asyncio.create_task(asyncio.to_thread(owner.start))
                self._starting = start
                try:
                    await asyncio.shield(start)
                except asyncio.CancelledError:
                    owner.request_stop()
                    # The start thread retains the owner; it cannot adopt an external process.
                    start.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
                    raise
                except Exception:
                    self._starting = None
                    raise
                self._starting = None
            if self._closing or (managed and self._owner is not owner):
                raise RuntimeError("Worker memory is stopping")
            options = await asyncio.to_thread(ensure_local_memory_connection, config, settings, home=home)
            from jiuwenswarm.agents.harness.common.memory.local_connection import sync_local_memory_default_model

            try:
                await asyncio.to_thread(sync_local_memory_default_model, config, options["install_id"], home=home)
            except Exception as error:
                logger.warning("Local memory model defaults unavailable (%s)", type(error).__name__)
            return {**options, "mode": "local", "local_home": str(home.root)}

    def force_stop(self) -> None:
        """The Worker may run out of time before server.end is dispatched."""
        self._closing = True
        owner = self._owner
        if owner is not None:
            owner.request_stop()
            result = force_stop_local(owner, "worker_forced_exit")
            self._owner = None
            logger.warning("Worker deadline reached, Local memory state=%s", result["state"])

    async def close(self, *, timeout: float = 30.0) -> None:
        self._closing = True
        await self.stop(timeout=timeout)

    async def stop(self, *, timeout: float = 30.0) -> None:
        """Release the current child while allowing a later plugin enable."""
        owner = self._owner
        if owner is not None:
            owner.request_stop()
            try:
                async with asyncio.timeout(timeout):
                    if self._starting is not None:
                        try:
                            await asyncio.shield(self._starting)
                        except Exception:
                            # Startup failures do not rule out an already spawned child.
                            pass
                        self._starting = None
                    while await asyncio.to_thread(owner.closed_status) is None:
                        await asyncio.sleep(0.05)
            except (TimeoutError, asyncio.CancelledError) as error:
                # The outer Worker budget can expire before the Local grace period.
                reason = "shutdown_cancelled" if isinstance(error, asyncio.CancelledError) else "local_shutdown_timeout"
                result = await asyncio.shield(asyncio.to_thread(force_stop_local, owner, reason))
                logger.warning("Local memory shutdown interrupted, state=%s", result["state"])
                if isinstance(error, asyncio.CancelledError) or result["state"] != "killed":
                    raise
            finally:
                self._owner = None
                self._starting = None


local_memory_service = LocalMemoryServiceOwner()
