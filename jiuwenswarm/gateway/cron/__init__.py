# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Gateway cron 包（按需加载）.

本包提供 CronJob 模型与 JSON / Redis 持久化，以及到期前唤醒 Agent 并推送结果的
调度器。顶层导出改为 PEP 562 按需加载：仅使用纯模型（如 ``CronTargetChannel``）
的调用方不会因导入本包而连带加载 scheduler / controller / redis 等实现。
"""

from __future__ import annotations

import importlib
from typing import Any

__all__ = [
    "CronJob",
    "CronTarget",
    "CronTargetChannel",
    "CronJobStore",
    "FileCronJobStore",
    "CronJobStoreBackend",
    "RedisCronJobStore",
    "create_gateway_cron_store",
    "CronSchedulerService",
    "CronController",
    "CronTenantRegistry",
]

_BASE = "jiuwenswarm.gateway.cron"

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "CronJob": (f"{_BASE}.models", "CronJob"),
    "CronTarget": (f"{_BASE}.models", "CronTarget"),
    "CronTargetChannel": (f"{_BASE}.models", "CronTargetChannel"),
    "CronJobStore": (f"{_BASE}.store", "CronJobStore"),
    "FileCronJobStore": (f"{_BASE}.store", "FileCronJobStore"),
    "CronJobStoreBackend": (f"{_BASE}.store_base", "CronJobStoreBackend"),
    "RedisCronJobStore": (f"{_BASE}.redis_store", "RedisCronJobStore"),
    "create_gateway_cron_store": (f"{_BASE}.factory", "create_gateway_cron_store"),
    "CronSchedulerService": (f"{_BASE}.scheduler", "CronSchedulerService"),
    "CronController": (f"{_BASE}.controller", "CronController"),
    "CronTenantRegistry": (f"{_BASE}.tenant_registry", "CronTenantRegistry"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
