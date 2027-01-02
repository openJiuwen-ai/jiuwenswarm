# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``session.prepare``: build a new session's Agent before its first message arrives.

The host validates the request and owns the build. An extension handling
``request.method`` decides which callers may use it, so nothing is built
without an installed policy.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.common.mode_matrix import normalize_work_mode
from agent_gateway.common.protocol_ids import is_valid_session_id
from openjiuwen.core.events import SessionContext

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.extensions_v2.event_types.request_method import RequestMethodError
from jiuwenswarm.extensions_v2.request_methods.dispatch import dispatch_request_method
from jiuwenswarm.runtime.request import resolve_request_runtime_mode
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError
from jiuwenswarm.server.runtime.session.work_mode import default_work_mode_for_channel
from jiuwenswarm.server.runtime.session_preparation import require_new_session

logger = logging.getLogger(__name__)

_PREPARABLE_MODES = frozenset({"agent", "flash"})
_ASSEMBLY_WAIT_SECONDS = 0.5
_POLICY_WAIT_SECONDS = 0.5


async def _ready_extension_bus() -> Any | None:
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.extensions_v2.management.readiness import wait_for_ready

    def probe() -> Any | None:
        manager = assembly.get_extension_manager()
        return assembly.get_extension_bus() if getattr(manager, "initialized", False) else None

    # The first message after startup gains the most, so give packages a moment to load.
    return await wait_for_ready(probe, timeout=_ASSEMBLY_WAIT_SECONDS if assembly.assembly_starting() else 0)


async def _is_granted(request: AgentRequest, mode: str) -> bool:
    """Ask the installed policy. Anything but an explicit grant means no."""
    args = {"channel_id": request.channel_id, "session_id": request.session_id, "mode": mode}
    bus = await _ready_extension_bus()
    if bus is None:
        return False
    try:
        async with asyncio.timeout(_POLICY_WAIT_SECONDS):
            decision = await dispatch_request_method(
                bus, "session.prepare", args, session_context=SessionContext(request.session_id),
            )
    except (RequestMethodError, TimeoutError) as exc:
        logger.info(
            "[session.prepare] not granted: channel_id=%s reason=%s", request.channel_id, exc or "policy timeout",
        )
        return False
    return isinstance(decision, dict) and decision.get("allow_prepare") is True


async def _prepare(ctx: RequestContext) -> str:
    request = ctx.request
    params = request.params
    if not is_valid_session_id(request.session_id or ""):
        raise LifecycleError("INVALID_PARAMS", "a valid session_id is required")
    if not isinstance(params, dict) or not isinstance(params.get("mode"), str) or not params["mode"].strip():
        raise LifecycleError("INVALID_PARAMS", "params.mode is required")
    require_new_session(request.session_id)

    # A new session has no saved profile, so these inputs resolve exactly as its first chat will.
    work_mode = normalize_work_mode(params.get("work_mode")) or default_work_mode_for_channel(request.channel_id)
    resolved = resolve_request_runtime_mode(request, work_mode=work_mode)
    if resolved.manager_mode not in _PREPARABLE_MODES:
        return "mode_not_supported"
    if not await _is_granted(request, resolved.canonical_mode):
        return "disabled"
    return ctx.services.agent_manager.prepare_session_in_background(
        request, mode=resolved.manager_mode, sub_mode=resolved.sub_mode,
    )


async def handle_session_prepare(ctx: RequestContext) -> None:
    """Answer at once. The build itself runs in the background."""
    request = ctx.request
    ok = True
    try:
        status = await _prepare(ctx)
        payload = {
            "session_id": request.session_id,
            "accepted": status in {"scheduled", "already_running"},
            "status": status,
        }
    except LifecycleError as exc:
        ok, payload = False, {"code": exc.code, "error": str(exc)}
    except ValueError as exc:
        ok, payload = False, {"code": "INVALID_PARAMS", "error": str(exc)}
    await ctx.sink.send_response(
        AgentResponse(request_id=request.request_id, channel_id=request.channel_id, ok=ok, payload=payload)
    )
