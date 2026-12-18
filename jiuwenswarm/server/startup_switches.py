# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebSocket 这扇门开不开。默认开着，和现在的启动方式一样。

关掉时，进程仍会把公共服务拉起来，但不会在 WebSocket 端口上等人来连。
"""

from __future__ import annotations

import os
from typing import Any

from jiuwenswarm.enterprise.edition import is_enterprise


def http_mtls_required() -> bool:
    if os.getenv("JIUWENSWARM_LINK_MTLS_MODE", "").strip() != "enforce":
        return False
    if is_enterprise():
        return True
    if os.getenv("JIUWENSWARM_EDITION", "").strip().lower() == "personal":
        return False
    raise RuntimeError(
        "JIUWENSWARM_LINK_MTLS_MODE=enforce requires an explicit "
        "JIUWENSWARM_EDITION of enterprise or personal"
    )


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    return default


def resolve_rns_enabled() -> bool:
    """Return the Worker deployment opt-in for AgentNS file rollback."""
    return _as_bool(os.getenv("JIUWENSWARM_RNS_ENABLED"), False)


def ws_server_config() -> dict:
    """读 WebSocket 门的配置。读不到就当没写，门保持打开。"""
    try:
        from jiuwenswarm.common.config import get_config, get_config_without_symphony

        section = get_config_without_symphony().get("ws_server")
        if not resolve_websocket_enabled(env={}, config_section=section):
            # The full configuration used to fail open on validation errors.
            # Retain that behavior before a file setting can disable listening.
            section = get_config().get("ws_server")
    except Exception:
        return {}
    return section if isinstance(section, dict) else {}


def resolve_websocket_enabled(
    *,
    env: dict[str, str] | None = None,
    config_section: Any = None,
) -> bool:
    """WebSocket 门是否打开。环境变量优先，都没写时是开的。"""
    source = os.environ if env is None else env
    raw = source.get("AGENT_WS_ENABLED")
    if raw is not None and str(raw).strip() != "":
        return _as_bool(raw, True)
    if isinstance(config_section, dict) and "enabled" in config_section:
        return _as_bool(config_section.get("enabled"), True)
    return True
