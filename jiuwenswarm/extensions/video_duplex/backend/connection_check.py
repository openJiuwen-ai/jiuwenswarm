"""Check the saved provider connection without capturing microphone or video."""

import asyncio

from jiuwenswarm.extensions.video_duplex.backend.settings import settings_payload

from .realtime_gateway import get_provider


async def check_saved_connection():
    """Check realtime session initialization."""
    values = settings_payload(enabled=True)["values"]
    provider = values["video_live_provider"]
    async with asyncio.timeout(15):
        await get_provider(provider).check_connection()
