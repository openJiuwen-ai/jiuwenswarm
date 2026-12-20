# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Short-lived preparation owned by one OfficeClaw chat, never by the session supervisor."""

from contextlib import asynccontextmanager
from contextvars import ContextVar

from jiuwenswarm.common.schema.agent import AgentRequest

_cold_start: ContextVar[dict | None] = ContextVar("office_chat_startup", default=None)


@asynccontextmanager
async def cold_chat(request: AgentRequest):
    owner = {"request": request}
    token = _cold_start.set(owner)
    try:
        yield owner
    finally:
        _cold_start.reset(token)
        rail = owner.get("rail")
        adapter = owner.get("adapter")
        owner.clear()
        if rail is not None:
            registered = getattr(adapter, "_external_memory_rail_registered", False)
            if adapter._external_memory_rail is rail and not registered:
                adapter._external_memory_rail = None
            await rail.discard_prepared_recall(request.request_id)


def prepared_checkpointer(base, tenant_scope):
    owner = _cold_start.get()
    if not owner or owner.get("base") != base:
        return None
    from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_db import build_checkpointer_conf

    conf = build_checkpointer_conf("jsonl", base, tenant_scope=tenant_scope, create_root=False)
    if owner.get("conf") == conf:
        return owner.get("checkpointer")
    return None


def prepare_cloud_recall(adapter, request: AgentRequest) -> None:
    """Called under the session adapter's tenant bindings, after request hooks."""
    owner = _cold_start.get()
    if not owner or owner.get("request") is not request or "rail" in owner:
        return
    if getattr(adapter, "_parent_session_id", request.session_id) != request.session_id:
        return
    params = request.params or {}
    query = params.get("query") or params.get("content")
    if (
        not isinstance(query, str) or not query.strip() or query.lstrip().startswith("/")
        or request.enable_memory is False or params.get("source") or params.get("answers")
        or params.get("eternal_conversation_enabled") or params.get("team")
    ):
        return
    from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
        get_external_memory_config,
        is_cloud_deployment,
        is_external_memory_enabled,
    )
    from jiuwenswarm.common.config import get_config

    config = get_config()
    if (
        not is_cloud_deployment() or not is_external_memory_enabled(config)
        or get_external_memory_config(config).get("provider") != "officeace_cloud"
    ):
        return
    rail = adapter._build_external_memory_rail()
    if rail is None or not hasattr(rail, "prepare_recall"):
        return
    owner.update(rail=rail, adapter=adapter)
    adapter._external_memory_rail = rail
    rail.prepare_recall(request.request_id, query)
