# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolve ``execution_guard.circuit_breaker`` for Work rail assembly."""

from __future__ import annotations

import logging
from typing import Any, Callable

from jiuwenswarm.enterprise.config.config_provider import (
    ConfigSource,
    resolve_config_source,
)

from .execution_guard_body import DEFAULT_EXECUTION_GUARD_BODY

logger = logging.getLogger(__name__)


def resolve_circuit_breaker_cfg(
    config_base: dict[str, Any] | None = None,
    *,
    config_cache: dict[str, Any] | None = None,
    get_config_fn: Callable[[], dict[str, Any] | None] | None = None,
    resolve_source_fn: Callable[[], ConfigSource] | None = None,
) -> dict[str, Any]:
    """Prefer session snapshot; enterprise never falls back to ``config.yaml``.

    Order:
    1. ``config_base`` / ``config_cache`` → ``execution_guard.circuit_breaker``
    2. Enterprise, no usable section → ``DEFAULT_EXECUTION_GUARD_BODY``
    3. Personal / yaml source → ``get_config()``
    """
    from jiuwenswarm.common.config import get_config

    resolve_source = resolve_source_fn or resolve_config_source
    read_config = get_config_fn or get_config
    enterprise = resolve_source() is ConfigSource.ENTERPRISE
    code_default_cb = DEFAULT_EXECUTION_GUARD_BODY["circuit_breaker"]

    snapshot: dict[str, Any] | None = None
    if isinstance(config_base, dict):
        snapshot = config_base
    elif isinstance(config_cache, dict):
        snapshot = config_cache

    if snapshot is not None:
        guard_cfg = snapshot.get("execution_guard")
        if isinstance(guard_cfg, dict):
            cb_cfg = guard_cfg.get("circuit_breaker")
            if isinstance(cb_cfg, dict):
                return cb_cfg
        if enterprise:
            return dict(code_default_cb)
        guard_cfg = (read_config() or {}).get("execution_guard") or {}
        cb_cfg = guard_cfg.get("circuit_breaker")
        return cb_cfg if isinstance(cb_cfg, dict) else {}

    if enterprise:
        logger.info(
            "[circuit_breaker_config] using code defaults "
            "(enterprise, no session config snapshot)"
        )
        return dict(code_default_cb)

    guard_cfg = (read_config() or {}).get("execution_guard") or {}
    cb_cfg = guard_cfg.get("circuit_breaker")
    return cb_cfg if isinstance(cb_cfg, dict) else {}


__all__ = ("resolve_circuit_breaker_cfg",)
