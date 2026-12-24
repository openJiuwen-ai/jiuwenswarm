# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extensions V2 管理请求的传输无关 handler。"""

from __future__ import annotations

import logging

from jiuwenswarm.common.e2a.wire_codec import encode_agent_response_for_wire
from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.server.context import RequestContext

logger = logging.getLogger(__name__)


async def _send_response(ctx: RequestContext, response: AgentResponse) -> None:
    wire = encode_agent_response_for_wire(response, response_id=ctx.request.request_id)
    await ctx.sink.send_wire(wire)


async def handle_extensions_v2_management(ctx: RequestContext) -> None:
    """处理 extensions.v2.* 包管理请求。"""
    request = ctx.request
    try:
        from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

        response = await PackageManagementAdapter().handle(request)
    except Exception as exc:  # noqa: BLE001 - keep failures at request boundary
        logger.exception("[ExtensionsV2] management request failed: %s", exc)
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            metadata=request.metadata,
        )
    await _send_response(ctx, response)
