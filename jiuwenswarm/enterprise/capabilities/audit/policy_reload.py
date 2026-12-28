# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""从 Gateway 库冷加载 audit_log_config，应用到本 AgentServer 进程。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)

# 启动早期一次尽力读库。DB 抖动不能把 front 监听和 worker 启动挂住。
_AUDIT_CONFIG_READ_TIMEOUT = 5.0
_AUDIT_LOG_CONFIG_TABLE = "audit_log_config"
_AGENTSERVER_SERVICE = "agentserver"


def _disable_audit_emit() -> dict[str, Any] | None:
    """无托管配置时关闭写出。导入或 apply 失败只告警。"""
    try:
        from agent_gateway.config.audit.access import apply_audit_log_config_payload

        return apply_audit_log_config_payload(None, service=_AGENTSERVER_SERVICE)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[enterprise.audit] disable audit emit failed: %s", exc)
        return None


async def reload_audit_log_config_from_gateway_db() -> dict[str, Any] | None:
    """Pod 拉起或重建时从 Gateway DB 读 ``audit_log_config``。

    只在本进程以 ``service=agentserver`` 应用。Gateway 自己的冷加载留在
    ``agent_gateway.storage_assembly``。无行、非企业版、读库失败或超时都关闭写出，
    不阻断启动。
    """
    if not is_enterprise():
        _disable_audit_emit()
        return None
    try:
        from jiuwenswarm.enterprise.config.effective import db_queries

        rows = await asyncio.wait_for(
            db_queries.list_records(_AUDIT_LOG_CONFIG_TABLE),
            timeout=_AUDIT_CONFIG_READ_TIMEOUT,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "[enterprise.audit] read audit_log_config timed out after %.1fs; "
            "audit emit disabled",
            _AUDIT_CONFIG_READ_TIMEOUT,
        )
        return _disable_audit_emit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[enterprise.audit] read audit_log_config failed: %s", exc)
        return _disable_audit_emit()

    row = rows[0] if rows else None
    if not isinstance(row, dict):
        row = None
    try:
        from agent_gateway.config.audit.access import apply_audit_log_config_row

        result = apply_audit_log_config_row(row, service=_AGENTSERVER_SERVICE)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[enterprise.audit] apply audit_log_config failed: %s", exc)
        return _disable_audit_emit()
    logger.info(
        "[enterprise.audit] audit_log_config loaded from Gateway DB "
        "source=%s service=%s",
        result.get("source"),
        result.get("service"),
    )
    return result
