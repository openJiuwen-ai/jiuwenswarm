# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-side stream timeout defaults for model_client_config assembly.

Single-agent construction historically applied ``stream_idle_timeout=180`` inside
``_build_model_from_entry``. Team pack / model_pool / routing fallback builders
copied raw MCC and fell through to the SDK defaults (idle 60s / first_chunk 300s).
This module is the shared setdefault so every assembly path stays consistent
without mutating the caller's shared config tree.

``stream_first_chunk_timeout`` defaults to 180s so a no-first-token hang raises
``LLM stream timeout`` and enters ``LLMRetryRail`` before the relay team stall
watchdog (default 300s) cancels the round with non-retryable ``CancelledError``.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, MutableMapping

logger = logging.getLogger(__name__)

# Align with jiuwenswarm/resources/config.yaml models.defaults template.
# Relay-delivered entries omit these fields; without host defaults the SDK uses
# idle=60 / first_chunk=300.
DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 180.0
DEFAULT_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS = 180.0

# 旧模板 / SDK 的首包超时默认值。等于它的显式值几乎都来自旧模板而非用户定制：
# dev-stable 的模型配置界面不暴露该字段，只能手改 config.yaml 才会写出别的值。
LEGACY_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS = 300.0

_STREAM_IDLE_TIMEOUT_KEY = "stream_idle_timeout"
_STREAM_FIRST_CHUNK_TIMEOUT_KEY = "stream_first_chunk_timeout"

# 每个模型名只记一次归一日志：helper 在每次模型装配时都会调用。
_legacy_first_chunk_logged: set[str] = set()


def _needs_host_default(value: Any) -> bool:
    """True when the field is missing-equivalent (absent key or explicit null)."""
    return value is None


def _is_legacy_first_chunk_default(value: Any) -> bool:
    """True when *value* equals the legacy 300s default (int / float / numeric str)."""
    if isinstance(value, bool):
        return False
    try:
        return float(value) == LEGACY_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        return False


def _log_legacy_first_chunk_once(
    model_client_config: Mapping[str, Any], model_name: str | None = None
) -> None:
    model_name = str(model_name or model_client_config.get("model_name") or "-")
    if model_name in _legacy_first_chunk_logged:
        return
    _legacy_first_chunk_logged.add(model_name)
    logger.info(
        "[StreamTimeoutDefaults] legacy stream_first_chunk_timeout=%s normalized to %s "
        "(model=%s); old template default would race the relay 300s stall watchdog",
        model_client_config.get(_STREAM_FIRST_CHUNK_TIMEOUT_KEY),
        DEFAULT_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS,
        model_name,
    )


def apply_stream_timeout_defaults(
    model_client_config: Mapping[str, Any] | MutableMapping[str, Any] | None,
    *,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Return a shallow copy of *model_client_config* with host stream defaults.

    Fills ``stream_idle_timeout`` / ``stream_first_chunk_timeout`` when the key
    is absent **or** the value is ``None`` (YAML/JSON null / relay empty).
    A ``stream_first_chunk_timeout`` equal to the legacy 300s default is
    normalized to the current default (B_14). Other explicit numeric values
    are preserved.

    *model_name* only labels the normalization log; pass it when the caller has
    already stripped ``model_name`` out of the client config.
    """
    out = dict(model_client_config or {})
    if _needs_host_default(out.get(_STREAM_IDLE_TIMEOUT_KEY)):
        out[_STREAM_IDLE_TIMEOUT_KEY] = DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
    first_chunk = out.get(_STREAM_FIRST_CHUNK_TIMEOUT_KEY)
    if _needs_host_default(first_chunk):
        out[_STREAM_FIRST_CHUNK_TIMEOUT_KEY] = DEFAULT_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS
    elif _is_legacy_first_chunk_default(first_chunk):
        _log_legacy_first_chunk_once(out, model_name)
        out[_STREAM_FIRST_CHUNK_TIMEOUT_KEY] = DEFAULT_STREAM_FIRST_CHUNK_TIMEOUT_SECONDS
    return out
