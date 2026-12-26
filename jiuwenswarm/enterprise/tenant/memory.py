# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind the cluster's HTTP memory service to the current Swarm tenant."""

import os
import re
from pathlib import Path

from jiuwenswarm.common.memory_config import external_memory_connection
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key


def _connection(tenant: str) -> tuple[str, str] | None:
    directory = Path(os.environ.get("JIUWEN_MEMORY_EE_KEY_DIR", ""))
    if not directory.is_absolute() or not re.fullmatch(r"[0-9a-f]{32}", tenant):
        return None
    try:
        key = (directory / tenant).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return external_memory_connection(key)


def tenant_memory_options() -> dict[str, str] | None:
    """Only the deployment can select the endpoint and tenant credential."""
    group, bot, user = TenantContext.current_triple()
    # A colon adjoining the "::" separator can belong to either adjacent field.
    if any(
        not part or part == "default" or "::" in part or part.startswith(":") or part.endswith(":")
        for part in (group, bot, user)
    ):
        return None
    tenant = build_tenant_key(group, bot, user)
    if tenant != TenantContext.current_tenant_key():
        return None
    connection = _connection(tenant)
    if connection is None:
        return None
    url, key = connection
    # The HTTP adapter uses user_id as its stable remote session. Never bind
    # memory to a transient chat ID, Pod path, or model-supplied coordinate.
    return {
        "mode": "http", "base_url": url, "api_key": key,
        "identity_org": group, "identity_user": tenant,
        "scope_id": group, "user_id": tenant, "agent_id": bot,
    }
