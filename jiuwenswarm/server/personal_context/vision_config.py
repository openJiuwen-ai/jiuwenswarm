# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve PCS model references without changing global multimodal settings."""

import asyncio
import base64
from copy import deepcopy
import re
import secrets
import struct
from types import SimpleNamespace
import zlib

import httpx
from portalocker.exceptions import LockException

from openjiuwen.core.common.exception.errors import BaseError
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig, UserMessage
from openjiuwen.harness.image_modality_probe import get_cached_image_support, is_image_modality_rejection

from jiuwenswarm.common.config import config_write_lock, get_configured_read_image_multimodal
from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.common.multimodal_store import MultimodalStore
from jiuwenswarm.common.utils import get_config_file
from jiuwenswarm.server.personal_context.model_config import compile_model_entry
from jiuwenswarm.server.runtime.model_transport import build_runtime_model

VALIDATION_TIMEOUT_SECONDS = 60.0
_MAX_RESPONSE_BYTES = 128 * 1024


def resolve_vision_reference(
    reference: object, *, swarm_config: dict, models: list,
) -> dict[str, object] | None:
    """Resolve a configured model or a legacy multimodal catalogue reference."""
    if reference is None or reference == "":
        return None
    if not isinstance(reference, str):
        raise MultimodalError("vision_model_invalid")
    configured = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        entry_client = entry.get("model_client_config")
        if not isinstance(entry_client, dict):
            continue
        model_id = str(entry.get("model_id") or entry_client.get("model_name") or "").strip()
        if model_id == reference:
            configured.append(entry)
    if configured:
        if len(configured) != 1:
            raise MultimodalError("vision_model_invalid")
        try:
            client_config, request_config = compile_model_entry(configured[0], swarm_config)
            client = client_config.model_dump(mode="json", exclude={"client_id"})
            request = request_config.model_dump(mode="json", by_alias=True)
        except Exception:
            raise MultimodalError("vision_model_invalid") from None
        return {
            "api_key": client.get("api_key", ""), "base_url": client.get("api_base", ""),
            "model": request["model"], "max_retries": 0,
            "model_client": client, "model_request": request,
        }
    try:
        path = get_config_file()
        with config_write_lock(config_path=path, lock_timeout=0.05):
            _, state = MultimodalStore.load_catalogue_locked(path)
    except (MultimodalError, OSError, LockException):
        raise MultimodalError("vision_model_invalid") from None
    model = next((entry for entry in state["models"] if entry["model_id"] == reference), None)
    if model is None:
        raise MultimodalError("vision_model_invalid")
    connection = model.get("connection", {})
    if (
        "vision" not in model.get("capabilities", [])
        or connection.get("protocol") != "openai"
        or any(not connection.get(key) for key in ("api_key", "api_base", "model_name"))
    ):
        raise MultimodalError("vision_model_invalid")
    return {
        "api_key": connection["api_key"],
        "base_url": connection["api_base"],
        "model": connection["model_name"],
        "max_retries": 0,
    }


def native_image_support(client: dict[str, object], request: dict[str, object], config: dict) -> bool | None:
    """Use the same explicit declaration, override and probe cache as the host Agent."""
    declared = client.get("supports_vision")
    if isinstance(declared, bool):
        return declared
    override = get_configured_read_image_multimodal(config)
    if isinstance(override, bool):
        return override
    model = SimpleNamespace(
        model_client_config=SimpleNamespace(api_base=client.get("api_base", "")),
        model_config=SimpleNamespace(model_name=request.get("model", "")),
    )
    return get_cached_image_support(model)


def _image_challenge() -> tuple[str, str]:
    colors = (('RED', b'\xff\x00\x00'), ('GREEN', b'\x00\xff\x00'),
              ('BLUE', b'\x00\x00\xff'), ('YELLOW', b'\xff\xff\x00'))
    bars = [secrets.choice(colors) for _ in range(4)]
    answer = ' '.join(name for name, _ in bars)
    row = b'\x00' + b''.join(pixel * 8 for _, pixel in bars)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))

    image = b'\x89PNG\r\n\x1a\n'
    image += chunk(b'IHDR', struct.pack('!2I5B', 32, 32, 8, 2, 0, 0, 0))
    image += chunk(b'IDAT', zlib.compress(row * 32))
    image += chunk(b'IEND', b'')
    return answer, 'data:image/png;base64,' + base64.b64encode(image).decode('ascii')


async def validate_vision_model(config: dict[str, object]) -> None:
    """Always send a fresh real image request with an independent bounded client."""
    answer, image_url = _image_challenge()
    messages = [UserMessage(content=[
            {"type": "text", "text": "Name the colors of the four equally wide vertical bars from left to right. "
             "Answer with exactly four words separated by spaces, using RED, GREEN, BLUE or YELLOW."},
            {"type": "image_url", "image_url": {"url": image_url}},
    ])]
    try:
        async with asyncio.timeout(VALIDATION_TIMEOUT_SECONDS):
            connection = ModelClientConfig.model_validate(config.get("model_client") or {
                "client_provider": "OpenAI", "api_key": config["api_key"], "api_base": config["base_url"],
            })
            connection = connection.model_copy(deep=True, update={
                "timeout": min(connection.timeout, VALIDATION_TIMEOUT_SECONDS),
                "use_shared_llm_http_client": False, "max_retries": 0,
            })
            request = ModelRequestConfig.model_validate(
                deepcopy(config.get("model_request") or {"model": config["model"]}),
            )
            model = build_runtime_model(model_client_config=connection, model_config=request)
            response = await model.invoke(messages=messages)
            content = response.content
            if not isinstance(content, str) or len(content) > _MAX_RESPONSE_BYTES:
                raise MultimodalError("vision_unconfirmed")
            colors = re.findall(r"\b(?:RED|GREEN|BLUE|YELLOW)\b", content.upper())
            if colors[-4:] != answer.split():
                raise MultimodalError("vision_unconfirmed")
    except (TimeoutError, httpx.TimeoutException):
        raise MultimodalError("vision_timeout") from None
    except (httpx.HTTPStatusError, BaseError) as exc:
        # The shared model client wraps provider failures; retain timeout semantics.
        current = exc
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(current, (TimeoutError, httpx.TimeoutException)):
                raise MultimodalError("vision_timeout") from None
            current = current.__cause__ or current.__context__
        reason = "vision_unsupported" if is_image_modality_rejection(exc) else "vision_connection_failed"
        raise MultimodalError(reason) from None
    except (httpx.HTTPError, OSError):
        raise MultimodalError("vision_connection_failed") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise MultimodalError("vision_unconfirmed") from None
