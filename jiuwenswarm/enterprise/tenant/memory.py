# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind the cluster's HTTP memory service to the current Swarm tenant."""

import asyncio
import logging

import portalocker

from jiuwenswarm.common.memory_config import external_memory_enabled, external_memory_url
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import get_multi_tenant_user_workspace_dir

logger = logging.getLogger(__name__)


async def seed_tenant_memory_plugin(tenant: str) -> None:
    """HTTP can resolve the manager before binding the request context."""
    if not external_memory_enabled() or not external_memory_url():
        return

    def seed() -> None:
        from jiuwenswarm.agents.harness.common.memory.plugin import ensure_memory_plugin_installed

        with TenantContext.scoped(tenant):
            # All Pods must check the marker and publish the package under the same tenant lock.
            lock_path = get_multi_tenant_user_workspace_dir(tenant) / ".agent-memory-plugin.lock"
            with portalocker.Lock(str(lock_path), mode="a", timeout=5):
                ensure_memory_plugin_installed()

    try:
        await asyncio.to_thread(seed)
    except (OSError, ValueError, portalocker.exceptions.BaseLockException) as exc:
        logger.warning("Tenant memory plugin install skipped: %s", exc)


def tenant_memory_options() -> dict[str, str] | None:
    """Use the authenticated request triple, never a workspace hash or plugin overrides."""
    group, bot, user = TenantContext.current_triple()
    url = external_memory_url()
    if not url or not TenantContext.current_tenant_key():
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
