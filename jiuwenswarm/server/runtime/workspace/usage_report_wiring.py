# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer 侧装配 workspace_quota_usage 写侧仓储。

后台用量统计任务完成后经 ``upsert_usage_cache`` 落库，但其仓储注册表
此前仅在网关进程装配——AgentServer 进程内该调用静默跳过，库内用量
只能靠 Web 前端查询驱动刷新（BFF 集成客户则从不刷新）。本模块在
AgentServer 启动时为该单表补装配写侧仓储：连接复用进程共享的
``Database`` 单例（与企业配置读取同源），后端复用网关通用 DB 后端。
"""

from __future__ import annotations

import logging
from typing import Any

from jiuwenswarm.edition import is_enterprise

logger = logging.getLogger(__name__)

USAGE_STORE_NAME = "workspace_quota_usage"


class _SharedDatabaseConnection:
    """``PersistentDbConnection`` 协议适配：复用进程共享的 Database 单例。"""

    async def ensure_ready(self) -> Any:
        from jiuwenswarm.infrastructure.db.database import Database

        return await Database.current().ensure_ready(
            log_prefix="workspace_usage_report"
        )

    async def close(self) -> None:
        # 共享单例由进程生命周期统一管理，这里不关闭。
        return None


def wire_workspace_usage_repository() -> bool:
    """装配并注入 ``workspace_quota_usage`` 写侧仓储；幂等，失败仅告警。

    非企业版或装配失败时返回 False：用量落库维持现状（静默跳过），
    不影响进程启动与其余功能。
    """
    if not is_enterprise():
        return False
    try:
        from jiuwenswarm.gateway.config.enterprise.access import (
            get_enterprise_record_repository,
            set_enterprise_record_repository,
        )
        from jiuwenswarm.gateway.config.enterprise.repository import (
            EnterpriseRecordRepository,
        )
        from jiuwenswarm.gateway.storage.backends.db.persistent_store import (
            DbPersistentBackend,
        )
        from jiuwenswarm.gateway.storage.registry.store_registry import (
            DbLayout,
            StoreLayout,
            StoreRegistry,
        )

        if get_enterprise_record_repository(USAGE_STORE_NAME) is not None:
            return True

        registry = StoreRegistry()
        registry.register_many(
            {USAGE_STORE_NAME: StoreLayout(db=DbLayout(table=USAGE_STORE_NAME))}
        )
        repo = EnterpriseRecordRepository(
            DbPersistentBackend(_SharedDatabaseConnection(), registry),
            USAGE_STORE_NAME,
        )
        set_enterprise_record_repository(USAGE_STORE_NAME, repo)
        logger.info("[AgentServer] workspace_quota_usage report repository wired")
        return True
    except Exception:  # noqa: BLE001
        logger.warning(
            "[AgentServer] workspace_quota_usage report repository wiring failed",
            exc_info=True,
        )
        return False


def unwire_workspace_usage_repository() -> None:
    """清掉本模块注入的仓储（进程退出时调用，幂等）。"""
    try:
        from jiuwenswarm.gateway.config.enterprise.access import (
            set_enterprise_record_repository,
        )

        set_enterprise_record_repository(USAGE_STORE_NAME, None)
    except Exception:  # noqa: BLE001
        logger.debug(
            "[AgentServer] workspace_quota_usage report repository unwire failed",
            exc_info=True,
        )
