# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用时从 Gateway 库读取集群身份。不在进程内保留结果。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)

_READ_TIMEOUT = 5.0


@dataclass(frozen=True)
class ClusterIdentity:
    """一次读取的集群身份。``loaded`` 为假时字段不能当作认证身份。"""

    cluster_id: str = ""
    cluster_name: str = ""
    cluster_namespace: str = ""
    data: dict | None = None
    loaded: bool = False


async def load_cluster_identity() -> ClusterIdentity:
    """企业版读取 ``cluster_identity`` 唯一一行。每次调用都查库。

    读失败或超时不把空字段标成已加载，避免把读失败当成合法空身份去对接外部服务。
    库里没有行时 ``loaded`` 为真、字段为空。个人版不读库。
    """
    if not is_enterprise():
        return ClusterIdentity()
    try:
        from jiuwenswarm.enterprise.config.effective import db_queries

        rows = await asyncio.wait_for(
            db_queries.list_records("cluster_identity"),
            timeout=_READ_TIMEOUT,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "[enterprise.cluster_identity] read timed out after %.1fs",
            _READ_TIMEOUT,
        )
        return ClusterIdentity()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[enterprise.cluster_identity] read failed: %s", exc)
        return ClusterIdentity()
    row = rows[0] if rows else None
    if not isinstance(row, dict) or not row:
        logger.info("[enterprise.cluster_identity] no row in Gateway DB")
        return ClusterIdentity(loaded=True)
    raw_data = row.get("data")
    identity = ClusterIdentity(
        cluster_id=str(row.get("cluster_id") or "").strip(),
        cluster_name=str(row.get("cluster_name") or "").strip(),
        cluster_namespace=str(row.get("namespace") or "").strip(),
        data=dict(raw_data) if isinstance(raw_data, dict) else None,
        loaded=True,
    )
    logger.debug(
        "[enterprise.cluster_identity] loaded id=%s namespace=%s",
        identity.cluster_id,
        identity.cluster_namespace,
    )
    return identity
