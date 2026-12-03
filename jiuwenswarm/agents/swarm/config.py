# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve team configuration at asynchronous, tenant-bound entry points."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any


def resolve_team_equipment(session_id: str, request: Any = None) -> dict[str, Any]:
    """Restore omitted equipment without changing the caller's request.

    Pass only equipment fields: the chat helper deliberately skips live Team
    follow-ups, whereas this helper runs when a Team/worker spec is assembled.
    Explicit empty selections still clear the persisted selection. The global
    default MCP set is not seeded here (SDD-0030 §2.5).
    """
    from jiuwenswarm.server.runtime.agent_adapter.interface import (
        restore_chat_send_equipment_params_sync,
    )

    params = getattr(request, "params", None)
    params = params if isinstance(params, dict) else {}
    equipment = {
        key: list(params[key]) if isinstance(params[key], list) else params[key]
        for key in ("agent_template_name", "plugin_names", "mcp") if key in params
    }
    if len(equipment) < 3:
        equipment = restore_chat_send_equipment_params_sync(
            session_id, equipment, seed_defaults=False
        )
    equipment.setdefault("agent_template_name", "")
    equipment.setdefault("plugin_names", [])
    equipment.setdefault("mcp", [])
    return equipment


async def resolve_team_config(
    session_id: str,
    *,
    config_base: dict[str, Any] | None = None,
    request: Any = None,
    request_metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Load routed policy and selected MCPs without a parent single Agent.

    Live requests own both routing and equipment. Background builds recover
    the session's identity/equipment within the already-bound tenant scope;
    group creation can use that scope before session metadata exists. Never
    combine identity fields from different owners or persist resolved secrets.
    Personal callers retain the existing local YAML/state assembly behavior.
    """
    from jiuwenswarm.enterprise.config.config_provider import (
        ConfigSource, resolve_agent_config, resolve_config_source,
    )

    if resolve_config_source() != ConfigSource.ENTERPRISE:
        return config_base

    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.common.mcp_config import merge_selected_mcp_servers
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata,
    )

    restored_equipment: dict[str, Any] | None = None
    if request is None:
        from jiuwenswarm.common.request_identity import web_routing_identity
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        metadata = dict(request_metadata or {})
        if not any(web_routing_identity(metadata).values()):
            saved = await asyncio.to_thread(get_session_metadata, session_id) or {}
            channel_metadata = saved.get("channel_metadata")
            if isinstance(channel_metadata, dict):
                metadata = {**channel_metadata, **metadata}
            if not any(web_routing_identity(metadata).values()):
                group_id, bot_id, user_id = TenantContext.current_triple()
                metadata["routing"] = {
                    "group_id": group_id, "bot_id": bot_id, "user_id": user_id,
                }
        restored_equipment = await asyncio.to_thread(resolve_team_equipment, session_id)
        request = SimpleNamespace(
            session_id=session_id,
            metadata=metadata,
            params=restored_equipment,
        )

    if config_base is None:
        # Policy failure must not silently grant local models, tools or permissions.
        # Callers with a valid resolved snapshot reuse it without another lookup.
        config_base = (await resolve_agent_config(
            await asyncio.to_thread(get_config), request=request,
        )).config

    from jiuwenswarm.server.runtime.agent_adapter.interface import compute_chat_send_mcp_needed

    def merge_equipment():
        equipment = (
            restored_equipment if restored_equipment is not None
            else resolve_team_equipment(session_id, request)
        )
        selected = compute_chat_send_mcp_needed(equipment)
        return merge_selected_mcp_servers(config_base, selected)

    return await asyncio.to_thread(merge_equipment)
