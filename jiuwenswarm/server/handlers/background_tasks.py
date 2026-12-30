# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unary shell controls. Never create an agent, submit a turn or read chat text."""

import asyncio
import logging
from typing import Any

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.request import resolve_agent_request_mode
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.agent_adapter.background_tasks import request_user, supports_task_panel
from jiuwenswarm.server.runtime.session import background_task_history
from jiuwenswarm.server.runtime.session.session_history import is_valid_session_id
from jiuwenswarm.server.runtime.session.session_metadata import (
    get_session_metadata_async, mode_switch_metadata_matches,
)

logger = logging.getLogger(__name__)


async def _execute(ctx: RequestContext) -> dict[str, Any]:
    request = ctx.request
    params = request.params or {}
    sid = request.session_id or params.get("session_id")
    if request.channel_id != "web" or request.is_stream:
        raise ValueError
    if not isinstance(sid, str) or not is_valid_session_id(sid) or params.get("session_id", sid) != sid:
        raise ValueError
    metadata = await get_session_metadata_async(sid, enable_writeback=False)
    user = request_user(request)
    if not metadata or not supports_task_panel(metadata.get("mode")) or not supports_task_panel(params.get("mode")):
        raise PermissionError
    if not mode_switch_metadata_matches(metadata, channel_id="web", expected_creator=user):
        raise PermissionError

    mode, _, _ = resolve_agent_request_mode(metadata.get("mode") or "agent", work_mode=metadata.get("work_mode"))
    owner = ctx.services.agent_manager.get_agent_for_session_nowait(channel_id="web", session_id=sid, mode=mode)
    adapter = ctx.services.resolve_adapter(owner) if owner else None
    lookup = getattr(adapter, "get_background_task_session", None)
    binding = lookup(sid) if callable(lookup) else None
    if binding is not None and (
        binding.user_id != user or params.get("agent_id", binding.agent_id) != binding.agent_id
    ):
        raise PermissionError
    if request.req_method == ReqMethod.BACKGROUND_TASK_LIST:
        agent_id, history = await asyncio.to_thread(background_task_history.load, sid, user)
        if binding is None:
            if params.get("agent_id", agent_id) != agent_id:
                raise PermissionError
            return {"session_id": sid, "agent_id": agent_id, "run_generation": 0, "tasks": history}
        snapshot = binding.snapshot()
        if agent_id == binding.agent_id:
            rows = {row["task_id"]: row for row in history}
            rows.update((row["task_id"], row) for row in snapshot["tasks"])
            snapshot["tasks"] = list(rows.values())
        return snapshot

    if binding is None:
        if request.req_method != ReqMethod.BACKGROUND_TASK_REMOVE or params.get("run_generation") != 0:
            raise PermissionError
        agent_id = params.get("agent_id")
        if not isinstance(agent_id, str) or not agent_id:
            raise PermissionError
        identity = {"session_id": sid, "agent_id": agent_id, "run_generation": 0}
    elif params.get("agent_id") != binding.agent_id or params.get("run_generation") != binding.generation:
        raise PermissionError
    else:
        identity = binding.identity()

    if request.req_method in (ReqMethod.BACKGROUND_TASK_CANCEL, ReqMethod.BACKGROUND_TASK_REMOVE):
        task_id = params.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError
        if request.req_method == ReqMethod.BACKGROUND_TASK_REMOVE:
            if binding is None:
                removed = await asyncio.to_thread(
                    background_task_history.update, sid, user, identity["agent_id"], remove=task_id,
                )
            else:
                removed = await binding.remove_finished(task_id)
            return {**identity, "removed": removed}
        status = await binding.agent.cancel_background_task(task_id)
        return {**identity, "status": status}
    if request.req_method == ReqMethod.BACKGROUND_TASK_MOVE:
        turn, ids = params.get("turn_id"), params.get("tool_call_ids")
        if not isinstance(turn, str) or not turn:
            raise ValueError
        if not isinstance(ids, list) or not ids or not all(isinstance(key, str) and key for key in ids):
            raise ValueError
        decisions = await binding.agent.move_to_background(turn, ids)
        return {**identity, "results": [
            {"tool_call_id": call_id, "status": status, "task_id": task_id}
            for call_id, (status, task_id) in decisions.items()
        ]}
    raise ValueError


async def handle_background_task(ctx: RequestContext) -> None:
    """Use the tenant-bound manager and return only display data or a stable error code."""
    request = ctx.request
    try:
        payload = await _execute(ctx)
    except PermissionError:
        payload = {"code": "NOT_FOUND", "error": "NOT_FOUND"}
    except ValueError:
        payload = {"code": "BAD_REQUEST", "error": "BAD_REQUEST"}
    except Exception:
        logger.exception("Background task control failed")
        payload = {"code": "BACKGROUND_TASK_FAILED", "error": "BACKGROUND_TASK_FAILED"}
    await ctx.sink.send_response(AgentResponse(
        request_id=request.request_id, channel_id=request.channel_id,
        agent_ref=request.agent_ref, ok="error" not in payload, payload=payload,
    ))
