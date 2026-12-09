"""Check the saved provider connection without capturing microphone or video."""

import asyncio
import json

import websockets

from jiuwenswarm.extensions.video_duplex.backend.settings import settings_payload

from .realtime_gateway import get_provider, realtime_upstream_error


async def check_saved_connection():
    """Check realtime session initialization."""
    values = settings_payload(enabled=True)["values"]
    provider = values["video_live_provider"]
    async with asyncio.timeout(15):
        if provider == "vllm_omni_ws":
            await get_provider(provider).check_connection()
        elif provider in {"qwen_omni", "doubao"}:
            connection = get_provider(provider).connection_settings()
            key, url, headers = connection["key"], connection["url"], connection["headers"]
            initialize, ready_event = connection["initialize"], connection["ready_event"]
            async with websockets.connect(
                url,
                additional_headers=headers,
                open_timeout=10,
                close_timeout=1,
            ) as socket:
                await socket.send(json.dumps(initialize))
                while True:
                    event = json.loads(await socket.recv())
                    error = realtime_upstream_error(event, key)
                    if error:
                        raise ValueError(f"The provider rejected the session: {error[1]}")
                    if event.get("type") == ready_event:
                        return
