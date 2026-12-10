# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Out-of-turn Flash task controls on an existing authenticated session."""

from __future__ import annotations

from jiuwenswarm.common.schema.agent import AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.background_tools import binding_id
from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool
from jiuwenswarm.server.transports.push_registry import get_push_registry


async def _owners(ctx, sid):
    pool = ctx.services.tenant_pool()
    aid, service, workspace = TenantAgentPool.extract_ids(ctx.request)
    aid, service = pool.resolve_control_rpc_tenant(ctx.request, aid, service)
    manager = await pool.get_cached_agent_manager(aid, service, workspace)
    if manager is not None:
        for owner in manager.iter_jiuwenswarm_instances():
            lookup = getattr(owner, "background_host_for_session", None)
            host = lookup(sid) if callable(lookup) else None
            if host is not None:
                yield owner, host


async def terminate_background_owner(ctx, sid, sessions_root) -> None:
    # Deletion already resolved the target tenant directory; the caller can be on another channel.
    async for owner, host in _owners(ctx, sid):
        if host.sessions_root.resolve() == sessions_root.resolve():
            await host.adapter.stop_interaction()
            await owner.cleanup_session_runtime(sid)


async def handle_background_tools(ctx) -> None:
    request, params = ctx.request, ctx.params
    sid = request.session_id
    owner, host = None, None
    valid_scope = bool(sid and request.channel_id == "officeclaw" and params.get("session_id", sid) == sid)
    found_host = False
    if valid_scope:
        async for candidate, candidate_host in _owners(ctx, sid):
            found_host = True
            if candidate_host.matches(request) and params.get("host_id") in (
                None,
                candidate_host.epoch,
            ):
                owner, host = candidate, candidate_host
                break
    result, ok = {"code": "background_host_unavailable"}, False
    if valid_scope and not found_host and binding_id(request):
        # A mismatched binding/epoch is never proof of absence.
        if request.req_method == ReqMethod.BACKGROUND_SESSION_END:
            result, ok = {"terminated": True}, True
        elif request.req_method == ReqMethod.BACKGROUND_TASK_LIST:
            result["absent"] = True
    if host is not None and host.matches(request):
        method = request.req_method
        if method == ReqMethod.BACKGROUND_TASK_LIST:
            sender = get_push_registry().sender_for_connection(ctx.connection_id)
            if sender is not None:
                host.sender = sender
            result, ok = host.snapshot(), True
        elif params.get("host_id") != host.epoch:
            result = {"code": "stale_background_host"}
        elif method == ReqMethod.BACKGROUND_TURN_ATTACH and request.is_stream:
            sequence = 0

            async def send(payload, complete):
                nonlocal sequence
                chunk = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=payload,
                    is_complete=complete,
                    agent_ref=request.agent_ref,
                )
                sequence += 1
                try:
                    return await ctx.sink.send_chunk(chunk, sequence=sequence - 1, response_id=request.request_id)
                except (OSError, RuntimeError):
                    return False

            await host.attach(owner, request, send)
            return
        elif method == ReqMethod.BACKGROUND_TASK_CANCEL and isinstance(params.get("task_id"), str):
            status = await host.sdk.cancel_background_task(params["task_id"])
            result, ok = {**host.snapshot(), "status": status}, True
        elif method == ReqMethod.BACKGROUND_TURN_ACK:
            rid = params.get("turn_request_id")
            ack = (
                host.acknowledge_in_turn(rid, params["background_task_ids"])
                if "background_task_ids" in params
                else host.acknowledge(rid)
            )
            result, ok = {"acknowledged": ack}, True
        elif method == ReqMethod.BACKGROUND_TURN_CANCEL:
            rid = params.get("turn_request_id")
            if rid and rid == host.candidate == host.attached_id and not host.completed:
                request.params = {
                    "mode": "flash",
                    "intent": "cancel",
                    "request_id": rid,
                }
                await host.adapter.process_interrupt(request)
            result, ok = (
                {"cancelled": bool(host.completed and host.completed.get("cancelled"))},
                True,
            )
        elif method == ReqMethod.BACKGROUND_SESSION_END:
            await host.adapter.stop_interaction()
            await owner.cleanup_session_runtime(sid)
            result, ok = {"terminated": True}, True
    await ctx.sink.send_unary(
        AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=result,
            ok=ok,
            metadata=request.metadata,
            agent_ref=request.agent_ref,
        ),
        response_id=request.request_id,
    )
