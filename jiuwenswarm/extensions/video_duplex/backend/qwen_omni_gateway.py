"""Optional Qwen Omni connection adapter."""

from __future__ import annotations

from dataclasses import dataclass
import os
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .settings import FIELD_DEFAULTS
from .realtime_gateway import check_realtime_connection, close_stateless_provider as close, serve_realtime_websocket

QWEN_OMNI_PROXY_PATH = "/ws/video/qwen-omni"
PROXY_PATH = QWEN_OMNI_PROXY_PATH
ERROR_PREFIX = "qwen"
LABEL = "Qwen-Omni Realtime"


@dataclass(frozen=True)
class QwenOmniRealtimeConfig:
    upstream_url: str
    api_key: str
    model: str
    voice: str

    @classmethod
    def from_environment(cls) -> QwenOmniRealtimeConfig:
        return cls(
            upstream_url=(
                os.environ.get("QWEN_OMNI_REALTIME_URL", "").strip()
                or FIELD_DEFAULTS["qwen_omni_realtime_url"]
            ),
            api_key=os.environ.get("QWEN_OMNI_API_KEY", "").strip(),
            model=os.environ.get("QWEN_OMNI_MODEL_NAME", "").strip() or FIELD_DEFAULTS["qwen_omni_model"],
            voice=os.environ.get("QWEN_OMNI_VOICE", "").strip() or FIELD_DEFAULTS["qwen_omni_voice"],
        )

    def validate(self) -> None:
        if not self.upstream_url:
            raise ValueError("请配置 QWEN_OMNI_REALTIME_URL")
        parsed = urlsplit(self.upstream_url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.netloc:
            raise ValueError("QWEN_OMNI_REALTIME_URL 必须是有效的 ws:// 或 wss:// 地址")
        if parsed.username or parsed.password:
            raise ValueError("QWEN_OMNI_REALTIME_URL 不得包含用户名或密码")
        if not self.api_key:
            raise ValueError("请配置 QWEN_OMNI_API_KEY")
        if not self.model:
            raise ValueError("请配置 QWEN_OMNI_MODEL_NAME")

    def upstream_with_model(self) -> str:
        self.validate()
        parsed = urlsplit(self.upstream_url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["model"] = self.model
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def connection_settings():
    config = QwenOmniRealtimeConfig.from_environment()
    return {
        "url": config.upstream_with_model(), "key": config.api_key,
        "headers": {"Authorization": f"Bearer {config.api_key}"},
        "model": config.model, "voice": config.voice,
        "initialize": {"type": "session.update", "session": {
            "modalities": ["audio", "text"], "voice": config.voice,
        }},
        "ready_event": "session.updated",
    }


async def check_connection() -> None:
    await check_realtime_connection(connection_settings())


async def serve_websocket(websocket):
    await serve_realtime_websocket(websocket, sys.modules[__name__])


serve_qwen_omni_websocket = serve_websocket
