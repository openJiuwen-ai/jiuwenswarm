"""Check the saved provider connection without capturing microphone or video."""

import asyncio
import json

import websockets

from jiuwenswarm.extensions.video_duplex.backend.qwen_omni_gateway import QwenOmniRealtimeConfig, qwen_upstream_error
from jiuwenswarm.extensions.video_duplex.backend.settings import settings_payload


async def check_saved_connection():
    """Check Qwen session initialization or a minimal JoyAI completion."""
    values = settings_payload(enabled=True)["values"]
    async with asyncio.timeout(15):
        if values["video_live_provider"] == "qwen_omni":
            config = QwenOmniRealtimeConfig.from_environment()
            async with websockets.connect(
                config.upstream_with_model(),
                additional_headers={"Authorization": f"Bearer {config.api_key}"},
                open_timeout=10,
                close_timeout=1,
            ) as socket:
                await socket.send(json.dumps({
                    "type": "session.update",
                    "session": {"modalities": ["audio", "text"], "voice": config.voice},
                }))
                while True:
                    event = json.loads(await socket.recv())
                    error = qwen_upstream_error(event, config.api_key)
                    if error:
                        raise ValueError(f"The provider rejected the session: {error[1]}")
                    if event.get("type") == "session.updated":
                        return
