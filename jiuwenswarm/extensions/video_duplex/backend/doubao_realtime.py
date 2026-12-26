"""Volcengine Seed-Realtime connection settings."""

import os
import sys

from .settings import FIELD_DEFAULTS
from .realtime_gateway import check_realtime_connection, close_stateless_provider as close, serve_realtime_websocket

DOUBAO_PROXY_PATH = "/ws/video/doubao"
DOUBAO_UPSTREAM_URL = FIELD_DEFAULTS["doubao_realtime_url"]
DOUBAO_MODEL = FIELD_DEFAULTS["doubao_model"]
DOUBAO_VOICE = FIELD_DEFAULTS["doubao_voice"]
PROXY_PATH = DOUBAO_PROXY_PATH
ERROR_PREFIX = "doubao"
LABEL = "Doubao Seed-Realtime"



def api_key() -> str:
    key = os.environ.get("DOUBAO_REALTIME_API_KEY", "").strip()
    if not key:
        raise ValueError("请配置 DOUBAO_REALTIME_API_KEY")
    return key


def session_create() -> dict:
    """Minimal session for checking credentials and model access."""
    return {
        "type": "session.create",
        "session": {
            "model": model(),
            "audio": {
                "input": {"format": {"type": "pcm", "rate": 16000}},
                "output": {"format": {"type": "pcm_s16le", "rate": 24000}, "voice": voice()},
            },
        },
    }


def upstream_url() -> str:
    return os.environ.get("DOUBAO_REALTIME_URL", "").strip() or DOUBAO_UPSTREAM_URL


def model() -> str:
    return os.environ.get("DOUBAO_REALTIME_MODEL", "").strip() or DOUBAO_MODEL


def voice() -> str:
    return os.environ.get("DOUBAO_REALTIME_VOICE", "").strip() or DOUBAO_VOICE


def connection_settings():
    key = api_key()
    return {
        "url": upstream_url(), "key": key, "headers": {"X-Api-Key": key},
        "model": model(), "voice": voice(), "initialize": session_create(),
        "ready_event": "session.created",
    }


async def check_connection() -> None:
    await check_realtime_connection(connection_settings())


async def serve_websocket(websocket):
    await serve_realtime_websocket(websocket, sys.modules[__name__])
