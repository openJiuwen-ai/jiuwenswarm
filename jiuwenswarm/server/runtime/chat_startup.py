# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Short-lived preparation owned by one OfficeClaw chat, never by the session supervisor."""

import asyncio
import logging
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, copy_context
from pathlib import Path

from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.perf.timing_log import emit_timing

logger = logging.getLogger(__name__)
_cold_start: ContextVar[dict | None] = ContextVar("office_chat_startup", default=None)
mock_checkpoint: ContextVar[InMemoryCheckpointer | None] = ContextVar("mock_checkpoint", default=None)


@contextmanager
def mock_warmup():
    """Only the internal mock query and its child tasks inherit this private store."""
    cp = InMemoryCheckpointer()
    token = mock_checkpoint.set(cp)
    try:
        with CheckpointerFactory.use_checkpointer(cp):
            yield
    finally:
        mock_checkpoint.reset(token)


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
        try:
            # Early return, registration failure or cancelled stream before the normal join.
            await join_todo_commit(request, owner)
        finally:
            owner.clear()
            if rail is not None:
                registered = getattr(adapter, "_external_memory_rail_registered", False)
                if adapter._external_memory_rail is rail and not registered:
                    adapter._external_memory_rail = None
                await rail.discard_prepared_recall(request.request_id)


def warm_plan_pause_path(adapter, request, session_id: str) -> None:
    """Warm metadata during agent construction. Never cache a pause decision or snapshot."""
    owner = _cold_start.get()
    if not owner or owner.get("request") is not request or "tasks" not in owner:
        return
    if owner["checkpointer"] is not getattr(adapter, "_checkpointer", None):
        return
    if session_id != request.session_id or not getattr(adapter, "_workspace_dir", None):
        return
    if not isinstance(request.params, dict) or request.params.get("mode") not in (None, "", "agent", "agent.plan"):
        return
    from openjiuwen.core.session.checkpointer.jsonl.path_security import validate_session_id
    from jiuwenswarm.server.runtime.agent_adapter.plan_pause_helpers import probe_plan_pause_path

    try:
        validate_session_id(session_id)
    except ValueError:
        return  # The normal restore reports invalid IDs before any speculative file access.
    probe = asyncio.get_running_loop().run_in_executor(
        None, copy_context().run, probe_plan_pause_path, Path(adapter._workspace_dir), session_id, request.request_id,
    )
    owner["tasks"].append(probe)


def start_todo_commit(request, commit) -> bool:
    """Overlap the private temporary session's durable write only on the prepared JSONL path."""
    owner = _cold_start.get()
    if not owner or owner.get("request") is not request or "todo" in owner:
        return False
    if "checkpointer" not in owner or owner["checkpointer"] is not CheckpointerFactory.get_checkpointer():
        return False
    owner["todo"] = asyncio.create_task(commit(), name="chat-todo-checkpoint")
    return True


async def join_todo_commit(request, owner=None) -> None:
    """Keep the prepare-hook failure policy and never cancel a write in progress."""
    if owner is None:
        owner = _cold_start.get()
    if not owner or owner.get("request") is not request or "todo" not in owner:
        return
    task = owner["todo"]
    emit_timing("todo_join_start", request_id=request.request_id, session_id=request.session_id)
    try:
        await asyncio.shield(task)
    except Exception:
        logger.warning("Stale todo checkpoint failed for request %s", request.request_id, exc_info=True)
    finally:
        emit_timing("todo_join_end", request_id=request.request_id, session_id=request.session_id)
        if task.done():
            owner.pop("todo", None)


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
