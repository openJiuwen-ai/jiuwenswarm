# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Extension loader entry point for the AgentArts Cloud Browser provider.

Registration is strictly side-effect free: it only registers the ``"agentarts"``
provider in ``SessionRuntimeResourceRegistry`` and returns a lifecycle handle.
No config validation, network requests, or temp directories occur here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.runtime_resource import (
    SessionRuntimeResourceRegistry,
)

from .config import (
    EXTENSION_ID,
    EXTENSION_NAME,
    EXTENSION_VERSION,
    PROVIDER_NAME,
)
from .manager import AgentArtsSessionManager


@dataclass(frozen=True)
class AgentArtsBrowserExtensionMetadata:
    """Metadata exposed to ``ExtensionManager.list_extensions()``."""

    id: str = EXTENSION_ID
    name: str = EXTENSION_NAME
    version: str = EXTENSION_VERSION


class AgentArtsBrowserExtension:
    """Lifecycle handle returned by ``register_extensions``."""

    def __init__(self, manager: AgentArtsSessionManager) -> None:
        self.metadata = AgentArtsBrowserExtensionMetadata()
        self._manager = manager
        self._extension_dir: Path | None = None

    @property
    def manager(self) -> AgentArtsSessionManager:
        return self._manager

    @property
    def extension_dir(self) -> Path | None:
        return self._extension_dir

    def set_extension_dir(self, root: Path) -> None:
        self._extension_dir = Path(root)

    async def shutdown(self) -> None:
        await self._manager.shutdown()


async def register_extensions(registry: Any = None) -> AgentArtsBrowserExtension:
    """Register the lazy ``"agentarts"`` runtime resource provider."""
    del registry
    manager = AgentArtsSessionManager()
    SessionRuntimeResourceRegistry.register(PROVIDER_NAME, manager, overwrite=True)
    return AgentArtsBrowserExtension(manager)


__all__ = [
    "AgentArtsBrowserExtension",
    "AgentArtsBrowserExtensionMetadata",
    "PROVIDER_NAME",
    "register_extensions",
]
