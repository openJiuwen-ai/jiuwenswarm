"""Register shared microphone streaming with Gateway."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_gateway.extensions.sdk import (
    ApplicationPluginExtension,
    ApplicationPluginServices,
)

from jiuwenswarm.common.voice.input_stream import (
    close_voice_input,
    control_voice_input,
    start_voice_input,
)


class SharedVoiceApplicationPlugin(ApplicationPluginExtension):
    plugin_id = "shared-voice"

    def __init__(self) -> None:
        self._connections: set[Any] = set()

    async def initialize(self, config: Any) -> None:
        pass

    async def shutdown(self) -> None:
        await asyncio.gather(*(close_voice_input(ws) for ws in self._connections))
        self._connections.clear()

    def bind_web_channel(self, channel: Any, services: ApplicationPluginServices) -> None:
        async def start_input(ws: Any, req_id: Any, params: Any, session_id: Any) -> None:
            self._connections.add(ws)
            try:
                await start_voice_input(channel, ws, req_id, params, session_id)
            finally:
                stream = getattr(ws, "_voice_input_stream", None)
                if stream is None or stream.closed:
                    self._connections.discard(ws)

        def control_input(operation: str):
            async def handler(ws: Any, req_id: Any, params: Any, session_id: Any) -> None:
                await control_voice_input(channel, ws, req_id, params, session_id, operation=operation)
                stream = getattr(ws, "_voice_input_stream", None)
                if stream is None or stream.closed:
                    self._connections.discard(ws)
            return handler

        async def disconnect(ws: Any, session_ids: Any) -> None:
            await close_voice_input(ws, session_ids)
            self._connections.discard(ws)

        channel.register_method("voice.input.start", start_input, local_only=True)
        for operation in ("append", "pause", "resume", "stop"):
            channel.register_method(f"voice.input.{operation}", control_input(operation), local_only=True)
        channel.on_disconnect(disconnect)


async def register_extensions(registry: Any) -> list[SharedVoiceApplicationPlugin]:
    extension = SharedVoiceApplicationPlugin()
    registry.register_application_plugin(extension)
    return [extension]
