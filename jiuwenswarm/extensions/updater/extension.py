from __future__ import annotations

from typing import Any

from jiuwenswarm.extensions.sdk import (
    ApplicationPluginExtension,
    ApplicationPluginServices,
)


class UpdaterApplicationPlugin(ApplicationPluginExtension):
    """Expose WorkSwarm updater RPCs through the Web channel."""

    plugin_id = "updater"

    async def initialize(self, config: Any) -> None:
        del config

    async def shutdown(self) -> None:
        return None

    def bind_web_channel(
        self,
        channel: Any,
        services: ApplicationPluginServices,
    ) -> None:
        del services
        from jiuwenswarm.gateway.channel_manager.web.updater_handlers import (
            register_updater_handlers,
        )

        register_updater_handlers(channel)


async def register_extensions(registry: Any) -> list[UpdaterApplicationPlugin]:
    extension = UpdaterApplicationPlugin()
    registry.register_application_plugin(extension)
    return [extension]
