# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compatibility shim; implementation lives in ``agent_gateway.enterprise.db``."""

from __future__ import annotations

from typing import Any

from agent_gateway.enterprise.db.database import Database


async def gateway_db_handler(*, log_prefix: str) -> Any:
    """Return the ready Gateway DB handler used by AgentServer processes."""
    return await Database.current().ensure_ready(log_prefix=log_prefix)
