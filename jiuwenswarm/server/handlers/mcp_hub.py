# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""市场里的 MCP 细操作：浏览、安装、连接、断开、保存凭证。

和 /mcp 命令不是同一套入口。/mcp 改的是配置文件里的服务；
这里管的是市场目录里的安装和连接。

企业版与 skills 相同：薄转发 ``AgentManager.process_message``。
单机版在本文件分发到 runtime marketplace_ops / connection_ops。
"""

from __future__ import annotations

import logging

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.mcp.ops_dispatch import (
    MCP_PLAZA_METHODS,
    execute_mcp_method,
)

logger = logging.getLogger(__name__)


async def handle_mcp_request(ctx: RequestContext) -> None:
    """统一 mcp.* 入口：企业走门面，单机走 runtime ops。"""
    request = ctx.request
    if is_enterprise():
        manager = ctx.services.agent_manager
        if manager is None:
            await ctx.sink.send_response(
                AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "code": "HTTP_METHOD_NOT_HANDLED",
                        "error": (
                            "这个方法还没有 HTTP 处理: "
                            f"{getattr(request.req_method, 'value', 'mcp')}"
                        ),
                    },
                    metadata=request.metadata,
                )
            )
            return
        try:
            response = await manager.process_message(request)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentHTTPServer] enterprise mcp request failed")
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_INTERNAL"},
                metadata=request.metadata,
            )
        await ctx.sink.send_response(response)
        return

    if request.req_method not in MCP_PLAZA_METHODS:
        await ctx.sink.send_response(
            AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "type": "bad_request",
                    "error": f"unsupported mcp method: {request.req_method}",
                    "code": "MCP_BAD_REQUEST",
                },
                metadata=request.metadata,
            )
        )
        return

    params = request.params if isinstance(request.params, dict) else {}
    metadata = request.metadata if isinstance(request.metadata, dict) else None
    ok, payload = await execute_mcp_method(
        request.req_method,
        services=ctx.services,
        params=params,
        metadata=metadata,
        request=request,
    )
    await ctx.sink.send_response(
        AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
    )
