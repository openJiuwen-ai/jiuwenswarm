# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reload workspace quota policy and grant caches from the Gateway database."""

from __future__ import annotations

import logging
import time
from typing import Any

from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.enterprise.capabilities.workspace.quota import (
    db_policies_loaded,
    db_policy_cache_loaded_at,
    get_db_grant_cache,
    get_db_policy_cache,
    set_db_policy_cache,
)

logger = logging.getLogger(__name__)

# Fallback refresh interval when notify is missed. Gateway grant/policy writes
# force a reload and skip this TTL.
_DB_TTL_SECONDS = 60.0


def _db_policy_cache_fresh(*, force: bool) -> bool:
    if force or not db_policies_loaded():
        return False
    loaded_at = db_policy_cache_loaded_at()
    if loaded_at is None:
        return False
    return (time.monotonic() - loaded_at) < _DB_TTL_SECONDS


def _enabled_rows(rows: list[Any]) -> list[dict[str, Any]]:
    return [
        row for row in rows if isinstance(row, dict) and bool(row.get("enabled", True))
    ]


def _refresh_cache_after_reload_failure(
    policy_rows: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """Keep serving quota caches and refresh TTL after a Gateway DB read failure.

    When policy rows were already read, apply them and keep the last grants so
    admin policy changes still take effect while the grant table is unavailable.
    """
    policies = (
        get_db_policy_cache() if policy_rows is None else _enabled_rows(policy_rows)
    )
    set_db_policy_cache(policies, get_db_grant_cache())
    return get_db_policy_cache()


async def reload_quota_policies_from_gateway_db(
    *,
    force: bool = False,
    raise_on_error: bool = False,
) -> list[dict[str, Any]]:
    if not is_enterprise():
        return get_db_policy_cache()
    if _db_policy_cache_fresh(force=force):
        return get_db_policy_cache()
    try:
        # After enterprise extraction, DB reads go through the Gateway facade.
        from agent_gateway.enterprise.config.effective import db_queries

        policy_rows = await db_queries.list_records(
            "workspace_quota_policy",
            filters={"enabled": True},
            order_by="priority",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[workspace.quota] read workspace_quota_policy failed: %s", exc)
        if raise_on_error:
            raise
        return _refresh_cache_after_reload_failure()
    try:
        grant_rows = await db_queries.list_records(
            "workspace_quota_grant",
            filters={"enabled": True},
            order_by="grant_id",
        )
    except Exception as grant_exc:  # noqa: BLE001
        logger.warning("[workspace.quota] read workspace_quota_grant failed: %s", grant_exc)
        if raise_on_error:
            raise
        return _refresh_cache_after_reload_failure(policy_rows)
    set_db_policy_cache(_enabled_rows(policy_rows), _enabled_rows(grant_rows))
    return get_db_policy_cache()
