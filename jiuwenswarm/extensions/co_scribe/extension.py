# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway side of co-scribe: run the comment watchers beside the web channel.

The watchers need the AgentServer client, which the Gateway hands to application
plugins when it binds them to the web channel; that is where they start. They stop
in ``shutdown``, which the Gateway runs before it disconnects the client, so a turn
still in flight is cancelled on the AgentServer rather than left running. The
plugin registers no methods and no page: documents and keys come from the
``clouddoc`` section of the configuration, and nothing starts while
``clouddoc.enabled`` is off.

Binding only schedules the start: the configuration is read in a worker thread, so
the Gateway's start never waits on it, and while co-scribe is off that read is the
plugin's only work. Nothing the plugin does raises into the Gateway.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from jiuwenswarm.clouddoc.host.gateway import CloudDocService, switched_on, watchers_enabled
from jiuwenswarm.extensions.sdk import (
    ApplicationPluginExtension,
    ApplicationPluginServices,
)

logger = logging.getLogger(__name__)


class CoScribeApplicationPlugin(ApplicationPluginExtension):
    """Start the configured watchers once the AgentServer client is available."""

    plugin_id = "co-scribe"

    def __init__(self) -> None:
        self._service: CloudDocService | None = None
        self._starting: asyncio.Task | None = None
        self._enabled = False

    def is_enabled(self) -> bool:
        # The answer the start found; asked on every manifest request, so never a read.
        return self._enabled

    async def initialize(self, config: Any) -> None:
        del config

    def bind_web_channel(self, channel: Any, services: ApplicationPluginServices) -> None:
        del channel
        if self._starting is not None:
            return
        try:
            self._starting = asyncio.get_running_loop().create_task(
                self._start(services.agent_client), name="clouddoc-start",
            )
        except Exception:  # noqa: BLE001 - a plugin must not take the Gateway's start down
            logger.exception("[clouddoc] co-scribe did not start")

    async def _start(self, agent_client: Any) -> None:
        try:
            enabled = await asyncio.to_thread(switched_on) and await asyncio.to_thread(watchers_enabled)
            if not enabled:
                logger.info("[clouddoc] co-scribe watchers are off")
                return
            if agent_client is None:
                logger.error("[clouddoc] no AgentServer client; co-scribe not started")
                return
            self._service = CloudDocService(agent_client)
            await self._service.build()
            self._service.start()
            self._enabled = True
        except Exception:  # noqa: BLE001 - a failed start must not take the Gateway down
            logger.exception("[clouddoc] co-scribe did not start")

    async def shutdown(self) -> None:
        starting = self._starting
        if starting is not None and not starting.done():
            starting.cancel()
            await asyncio.wait([starting])
        if self._service is not None:
            await self._service.stop()
        self._service = None
        self._starting = None
        self._enabled = False


async def register_extensions(registry: Any) -> list[CoScribeApplicationPlugin]:
    extension = CoScribeApplicationPlugin()
    registry.register_application_plugin(extension)
    return [extension]
