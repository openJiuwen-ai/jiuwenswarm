# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 HTTP：把 ``recommendation.job`` 接到与 WS 相同的 RecommendationHost。"""

from __future__ import annotations

import logging

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.server.context import RequestContext

logger = logging.getLogger(__name__)


async def handle_recommendation(ctx: RequestContext) -> None:
    """南向 POST /sessions/{session_id}/recommendation。"""
    request = ctx.request
    params = dict(request.params) if isinstance(request.params, dict) else {}
    action = str(params.get("action") or "")
    recommendation_turn = None
    host = None
    result = None
    try:
        try:
            from jiuwenswarm.enterprise.config.preferred_language import (
                bind_preferred_language,
            )

            # Welcome-page cards follow the caller's UI language, which
            # enterprise resolves from the request memo rather than yaml.
            async with bind_preferred_language(request):
                from jiuwenswarm.enterprise import is_enterprise

                if is_enterprise():
                    from jiuwenswarm.common.config import get_config
                    from jiuwenswarm.common.recommendation_config_source import (
                        begin_recommendation_snapshot,
                    )
                    from jiuwenswarm.enterprise.config.config_provider import (
                        resolve_agent_config,
                    )

                    resolved = await resolve_agent_config(
                        get_config() or {}, request=request
                    )
                    recommendation_turn = begin_recommendation_snapshot(
                        resolved.config if isinstance(resolved.config, dict) else None
                    )
                from jiuwenswarm.server.runtime.recommendation_host import (
                    active_recommendation_host,
                )

                host = active_recommendation_host()
                if host is None:
                    await ctx.sink.send_response(
                        AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={
                                "error": "recommendation host is not active",
                                "code": "SERVICE_UNAVAILABLE",
                            },
                            metadata=request.metadata,
                        )
                    )
                    return
                result = await host.handle(
                    action=action,
                    params=params,
                    session_id=str(
                        request.session_id or params.get("session_id") or ""
                    ),
                    request_id=str(request.request_id or ""),
                )
        except Exception as exc:
            logger.exception("[AgentHTTPServer] recommendation request failed")
            await ctx.sink.send_response(
                AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "error": str(exc) or "recommendation failed",
                        "code": "RECOMMENDATION_FAILED",
                    },
                    metadata=request.metadata,
                )
            )
            return
    finally:
        if recommendation_turn is not None:
            from jiuwenswarm.common.recommendation_config_source import (
                end_recommendation_snapshot,
            )

            end_recommendation_snapshot(recommendation_turn)
    if result is None:
        return
    if result.ok:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=dict(result.payload or {}),
            metadata=request.metadata,
        )
    else:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={
                "error": result.error or "recommendation failed",
                "code": result.code or "BAD_REQUEST",
            },
            metadata=request.metadata,
        )
    await ctx.sink.send_response(resp)
    emit = getattr(host, "emit", None)
    if callable(emit):
        for event_type, event_payload in result.events:
            await emit(event_type, event_payload)
