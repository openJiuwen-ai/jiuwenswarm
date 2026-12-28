# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
import asyncio
import base64
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

import requests
from openjiuwen.core.foundation.tool.base import Tool, ToolCard

from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    resolve_multimodal_connection,
)
from jiuwenswarm.agents.harness.common.tools.ssl_config import get_requests_verify


logger = logging.getLogger(__name__)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
_REQUEST_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Content-Type": "application/json",
}

_SUPPORTED_VIDEO_MODEL_ALIASES = {
    "video_understanding",
    "video_tools.py",
    "jiuwenswarm/agentserver/tools/video_tools.py",
}


def _normalize_video_model_selection(value: str) -> str:
    value = (value or "").strip()
    if value.startswith("@"):
        value = value[1:]
    value = value.replace("\\", "/")
    return value.lower()


def _is_video_model_supported(selection: str) -> bool:
    normalized = _normalize_video_model_selection(selection)
    if not normalized:
        return True
    if normalized in _SUPPORTED_VIDEO_MODEL_ALIASES:
        return True
    return any(normalized.endswith(alias) for alias in _SUPPORTED_VIDEO_MODEL_ALIASES)


@dataclass(frozen=True)
class VideoUnderstandingRequest:
    query: str
    video_path: str
    model: str = "glm-4.6v"
    timeout_seconds: int = 120
    max_tokens: int = 2048
    temperature: float = 0.2
    thinking_enabled: bool = False


@dataclass(frozen=True)
class VideoUnderstandingRuntimeConfig:
    api_key: str
    api_base: str
    model: str


def _http_post(url: str, **kwargs) -> requests.Response:
    kwargs.setdefault("verify", get_requests_verify())
    try:
        return requests.post(url, **kwargs)
    except requests.exceptions.ProxyError:
        with requests.Session() as session:
            session.trust_env = False
            return session.post(url, **kwargs)


def _guess_video_mime(path: str) -> str:
    mime, _ = mimetypes.guess_type(path)
    if mime and mime.startswith("video/"):
        return mime
    ext = Path(path).suffix.lower()
    mapping = {
        ".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska", ".webm": "video/webm", ".mpeg": "video/mpeg",
        ".mpg": "video/mpeg", ".m4v": "video/x-m4v",
    }
    return mapping.get(ext, "video/mp4")


def _video_path_to_url(video_path: str) -> str:
    value = (video_path or "").strip()
    if not value:
        raise ValueError("video_path cannot be empty")
    if value.startswith(("http://", "https://")):
        return value
    path = Path(value).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"video file does not exist: {path}")
    if not path.is_file():
        raise ValueError(f"video_path is not a file: {path}")
    mime = _guess_video_mime(str(path))
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("utf-8")
    return f"data:{mime};base64,{encoded}"


def _extract_answer(data: dict[str, Any]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message", {})
    if not isinstance(message, dict):
        return ""
    content = message.get("content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        texts = [str(item.get("text")) for item in content if isinstance(item, dict) and item.get("text")]
        return "\n".join(texts).strip()
    return str(content).strip()


def resolve_video_runtime_config(
    config_base: dict[str, Any] | None,
) -> VideoUnderstandingRuntimeConfig | None:
    resolved = resolve_multimodal_connection(config_base, "video")
    if not (resolved["api_key"] and resolved["api_base"] and resolved["model_name"]):
        return None
    return VideoUnderstandingRuntimeConfig(
        api_key=resolved["api_key"],
        api_base=resolved["api_base"],
        model=resolved["model_name"],
    )


def _normalize_request(
    inputs: dict[str, Any],
    *,
    session_model: str | None = None,
) -> VideoUnderstandingRequest:
    query = str(inputs.get("query", "") or "").strip()
    video_path = str(inputs.get("video_path", "") or "").strip()
    default_model = (session_model or "glm-4.6v").strip() or "glm-4.6v"
    model = str(inputs.get("model", default_model) or default_model).strip()
    timeout_seconds = max(10, min(int(inputs.get("timeout_seconds", 120)), 600))
    max_tokens = max(128, min(int(inputs.get("max_tokens", 2048)), 8192))
    temperature = max(0.0, min(float(inputs.get("temperature", 0.2)), 2.0))
    thinking_enabled = bool(inputs.get("thinking_enabled", False))
    
    if not query:
        raise ValueError("query cannot be empty.")
    if not video_path:
        raise ValueError("video_path cannot be empty.")
    
    return VideoUnderstandingRequest(
        query=query, video_path=video_path, model=model,
        timeout_seconds=timeout_seconds, max_tokens=max_tokens,
        temperature=temperature, thinking_enabled=thinking_enabled,
    )


def _resolve_chat_completions_url(base: str) -> str:
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    return b if b.endswith("/chat/completions") else f"{b}/chat/completions"


def _glm_video_understanding_sync(
    req: VideoUnderstandingRequest,
    runtime_config: VideoUnderstandingRuntimeConfig,
) -> str:
    api_key = runtime_config.api_key.strip()
    api_url = _resolve_chat_completions_url(runtime_config.api_base)
    if not api_key or not api_url:
        raise ValueError("Video model config is missing api_key or api_base.")
    
    video_url = _video_path_to_url(req.video_path)
    
    payload = {
        "model": req.model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "video_url", "video_url": {"url": video_url}},
                {"type": "text", "text": req.query},
            ],
        }],
        "stream": False,
        "max_tokens": req.max_tokens,
        "temperature": req.temperature,
    }
    
    if req.thinking_enabled:
        payload["thinking"] = {"type": "enabled"}
    
    headers = {**_REQUEST_HEADERS, "Authorization": f"Bearer {api_key}"}
    response = _http_post(api_url, headers=headers, json=payload, timeout=req.timeout_seconds)
    
    if not response.ok:
        try:
            error_data = response.json()
            error_msg = error_data.get("error", {}).get("message", response.text[:200])
        except Exception:
            error_msg = response.text[:200]
        raise ValueError(f"API error {response.status_code}: {error_msg}")
    
    answer = _extract_answer(response.json())
    return answer if answer else "[ERROR]: GLM returned empty answer."


_VIDEO_UNDERSTANDING_DESCRIPTION = (
    "Analyze and understand video content. "
    "Use this tool when the user provides a video file path (e.g., .mp4, .mov, .avi) "
    "or video URL and asks questions about the video content, such as describing "
    "scenes, actions, people, or objects in the video. "
    "Input: query (question about the video) and video_path (local file path or HTTP/HTTPS URL)."
)
_VIDEO_UNDERSTANDING_INPUT_PARAMS = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Question about the video.",
        },
        "video_path": {
            "type": "string",
            "description": "Local video file path or HTTP/HTTPS URL.",
        },
        "model": {
            "type": "string",
            "description": "Optional model name override. Defaults to the session video model.",
        },
        "timeout_seconds": {
            "type": "integer",
            "description": "Request timeout in seconds.",
            "default": 120,
        },
        "max_tokens": {
            "type": "integer",
            "description": "Maximum tokens in the model response.",
            "default": 2048,
        },
        "temperature": {
            "type": "number",
            "description": "Sampling temperature.",
            "default": 0.2,
        },
        "thinking_enabled": {
            "type": "boolean",
            "description": "Whether to enable model thinking.",
            "default": False,
        },
    },
    "additionalProperties": False,
    "title": "video understanding",
    "required": ["query", "video_path"],
}


def _owned_video_understanding_card(agent_id: str | None) -> ToolCard:
    card = ToolCard(
        name="video_understanding",
        description=_VIDEO_UNDERSTANDING_DESCRIPTION,
        input_params=_VIDEO_UNDERSTANDING_INPUT_PARAMS,
        stateless=False,
    )
    if agent_id:
        card.id = f"{card.name}_{agent_id}"
    return card


class VideoUnderstandingTool(Tool):
    """Session-owned video understanding tool with baked model credentials."""

    def __init__(
        self,
        video_model_config: VideoUnderstandingRuntimeConfig | None = None,
        agent_id: str | None = None,
    ):
        super().__init__(_owned_video_understanding_card(agent_id))
        self.video_model_config = video_model_config

    async def invoke(self, inputs: dict[str, Any], **kwargs) -> str:
        _ = kwargs
        try:
            runtime_config = self.video_model_config
            if runtime_config is None:
                raise ValueError("Video model config is not set for this session.")
            req = _normalize_request(inputs or {}, session_model=runtime_config.model)
            logger.info(
                "[video_understanding] using model: %s (api_base: %s)",
                req.model,
                runtime_config.api_base,
            )
            return await asyncio.to_thread(
                _glm_video_understanding_sync, req, runtime_config
            )
        except Exception as exc:
            return f"[ERROR]: glm video understanding failed: {exc}"

    async def stream(self, inputs: dict[str, Any], **kwargs) -> AsyncIterator[Any]:
        yield await self.invoke(inputs, **kwargs)


def create_video_understanding_tool(
    video_model_config: VideoUnderstandingRuntimeConfig | None,
    agent_id: str | None = None,
) -> VideoUnderstandingTool:
    return VideoUnderstandingTool(
        video_model_config,
        agent_id=agent_id,
    )
