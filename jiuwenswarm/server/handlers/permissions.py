# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""权限域 handler

dispatch导入由``_register_permissions_methods()``展开
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.e2a.wire_codec import encode_agent_response_for_wire
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool
from jiuwenswarm.server.handlers._shared import _uses_tenant_pool

logger = logging.getLogger(__name__)

# 后台权限重载任务引用集合,防止 fire-and-forget 任务被 GC 提前回收。
# task 完成后自动从集合移除(Python 官方推荐模式)。
_background_permission_reload_tasks: set[asyncio.Task] = set()

# 权限面板会高频轮询 tools.list，运行时工具目录在短窗口内不会变化。
# 缓存可避免每次轮询都重建全量工具目录；TTL 只影响展示，权限判定的
# 实时性由 tools.get / 实际工具调用保证。容量超限时按插入序淘汰最旧
# 条目而不是整表清空，避免多租户同时失效造成集中重建；空 catalog
# （agent 未就绪窗口）不写缓存，避免负缓存把空列表占满一个 TTL 周期。
_TOOLS_CATALOG_TTL_SECONDS = 2.0
_TOOLS_CATALOG_CACHE_MAX_ENTRIES = 128
_tools_catalog_cache: OrderedDict[tuple[str, ...], tuple[float, dict[str, dict[str, str]]]] = OrderedDict()


def _log_permission_reload_failure(task: asyncio.Task) -> None:
    """后台权限重载任务完成回调: 仅在异常时记 debug(与原同步 try/except 语义一致)。"""
    exc = task.exception()
    if exc is not None:
        logger.debug(
            "[AgentWebSocketServer] post-permissions reload failed (non-critical)",
            exc_info=exc,
        )


async def _collect_runtime_tools_catalog(
        ctx: RequestContext,
        request,
) -> dict[str, dict[str, str]]:
    """Collect the runtime tool catalog without blocking the event loop.

    ``permissions.tools.list`` is polled by the permission UI. The catalog is
    built from cached agent managers, so the lookup must await the async cache
    read: waiting synchronously on that cache from this loop deadlocks both
    sides until the timeout and stalls every streaming session.
    """
    from jiuwenswarm.server.runtime.tool_catalog import (
        collect_tools_catalog_from_swarms,
    )

    if _uses_tenant_pool(request):
        pool = TenantAgentPool.peek_instance()
        if pool is None:
            return {}
        agent_id, service_id, workspace_key = TenantAgentPool.extract_ids(request)
        cache_key: tuple[str, ...] = ("tenant", agent_id, service_id, workspace_key)
        cached = _tools_catalog_cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            return cached[1]
        manager = await pool.get_cached_agent_manager(
            agent_id,
            service_id,
            workspace_key,
        )
        managers = [manager] if manager is not None else []
    else:
        cache_key = ("single",)
        cached = _tools_catalog_cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            return cached[1]
        managers = [ctx.services.agent_manager]

    swarms: list[Any] = []
    for manager in managers:
        iterator = getattr(manager, "iter_jiuwenswarm_instances", None)
        if callable(iterator):
            swarms.extend(iterator())
    catalog = collect_tools_catalog_from_swarms(swarms)
    if not catalog:
        # Agent manager not ready yet: an empty catalog must not occupy a TTL
        # window, or tools.list keeps returning [] right after agent
        # creation / restart instead of picking up the catalog on the next poll.
        return catalog
    # Re-sample the clock after the await above: the stored timestamp bounds
    # the effective cache window, so a slow await must not shorten it.
    now = time.monotonic()
    while len(_tools_catalog_cache) >= _TOOLS_CATALOG_CACHE_MAX_ENTRIES:
        _tools_catalog_cache.popitem(last=False)
    _tools_catalog_cache[cache_key] = (now + _TOOLS_CATALOG_TTL_SECONDS, catalog)
    return catalog


async def handle_permissions_config(ctx: RequestContext) -> None:
    """处理 permissions.* E2A 请求（与 Web ``register_method`` 同名 method）。"""
    request = ctx.request
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import \
        dispatch_permissions_config_request

    catalog: dict[str, dict[str, str]] = {}
    if request.req_method == ReqMethod.PERMISSIONS_TOOLS_LIST:
        catalog = await _collect_runtime_tools_catalog(ctx, request)

    def get_runtime_tools_catalog() -> dict[str, dict[str, str]]:
        return catalog

    resp = dispatch_permissions_config_request(
        request,
        get_runtime_tools_catalog=get_runtime_tools_catalog,
    )

    # After any successful mutation (delete / update / set / create),
    # reload agent config so the PermissionInterruptRail picks up the
    # change immediately instead of waiting for the next tool call's
    # get_permissions_snapshot refresh.
    # 会话授权模式只驻留 Agent 进程内存、每次判定动态合并，设置后无需 reload。
    methods_without_reload = {
        ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_SET,
        ReqMethod.PERMISSIONS_ENABLED_GET,
        ReqMethod.PERMISSIONS_WORKSPACE_ENABLE_GET,
        ReqMethod.PERMISSIONS_WORKSPACE_ACCESS_GET,
        ReqMethod.PERMISSIONS_TOOLS_GET,
        ReqMethod.PERMISSIONS_TOOLS_LIST,
        ReqMethod.PERMISSIONS_RULES_GET,
        ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_GET,
        ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET,
    }
    if resp.ok and request.req_method not in methods_without_reload:
        # 后台异步重载: 不阻塞权限 RPC 回包(避免 reload 慢导致 AgentServer
        # request timed out)。reload_agents_config 内部有 _reload_lock 串行化
        # + fingerprint 去重,fire-and-forget 安全。
        reload_task = asyncio.create_task(
            ctx.services.agent_manager.reload_agents_config(get_config(), None)
        )
        _background_permission_reload_tasks.add(reload_task)
        reload_task.add_done_callback(_background_permission_reload_tasks.discard)
        reload_task.add_done_callback(_log_permission_reload_failure)

    wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
    await ctx.sink.send_wire(wire)


