# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.session.rns_control import handle_rns_control


async def handle_rns_request(ctx: RequestContext) -> None:
    runtime = ctx.services.execution_runtime()
    response = await handle_rns_control(ctx.request, is_busy=runtime.is_session_running)
    await ctx.sink.send_response(response)
