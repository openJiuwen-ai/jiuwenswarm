# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind the cluster's HTTP memory service to the current Swarm tenant."""

from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


def tenant_memory_options(url: str) -> dict[str, str] | None:
    """Bind a deployment-authenticated endpoint to the current request identity."""
    if not url:
        return None
    group, bot, user = TenantContext.current_triple()
    if not TenantContext.current_tenant_key():
        return None
    if any(
        not part or part == "default" or not part.isprintable() or not part.isascii()
        or part.strip() != part or len(part) > 256 for part in (group, bot, user)
    ):
        return None
    return {
        "mode": "http", "base_url": url,
        "identity_org": group, "identity_user": user,
        "scope_id": group, "space": bot, "user_id": user, "agent_id": "main_agent",
    }
