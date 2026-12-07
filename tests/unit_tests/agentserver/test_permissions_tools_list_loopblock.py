# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""permissions.* 控制面不得在事件循环线程上同步等待自身循环的 future。

回归背景（2026-12-04）：`permissions.tools.list` 的 runtime_catalog 走
`TenantAgentPool.get_agent_manager_nowait()`，该方法在循环线程上
`run_coroutine_threadsafe(...).result(timeout=1)`，等的是正在被自己堵住的
同一个循环 → 永远等到 1s 超时并返回 None。权限轮询密集时主循环被连续占满，
业务帧发不出去，relay 300s 看门狗把任务取消（OA.05000030）。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import config
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
from jiuwenswarm.server.context import AgentServerServices, RequestContext
from jiuwenswarm.server.handlers import permissions as permissions_handlers
from jiuwenswarm.server.runtime import tool_catalog
from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool
from jiuwenswarm.server.transports.sink import WSSink

# 正常路径应该是毫秒级；1s 是自锁超时。留足 CI 抖动余量。
_NO_BLOCK_BUDGET_S = 0.5


def _patch_permissions_config(monkeypatch: pytest.MonkeyPatch) -> None:
    permissions = {"defaults": "ask", "tools": {}}
    monkeypatch.setattr(config, "get_config", lambda: {"permissions": permissions})
    monkeypatch.setattr(config, "_effective_permissions", lambda: permissions)


def _make_ctx(request: AgentRequest, sent: list[dict]) -> RequestContext:
    server = object.__new__(AgentWebSocketServer)
    server._agent_manager = SimpleNamespace()

    class _FakeWS:
        async def send(self, payload) -> None:
            sent.append(payload)

    return RequestContext(
        request=request,
        sink=WSSink(_FakeWS(), asyncio.Lock()),
        services=AgentServerServices(server),
        connection_id="test",
    )


@pytest.mark.anyio
async def test_tools_list_reads_cached_manager_without_blocking_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """handle_permissions_config 必须异步取出缓存 manager，不能卡满 1s 超时。"""
    swarm = object()
    manager = SimpleNamespace(iter_jiuwenswarm_instances=lambda: [swarm])
    pool = TenantAgentPool()
    await pool._agent_wrappers.put(
        pool._build_cache_key("agent-1", "service-1", "workspace-1"),
        manager,
    )
    monkeypatch.setattr(TenantAgentPool, "peek_instance", staticmethod(lambda: pool))
    _patch_permissions_config(monkeypatch)

    catalog_calls: list[list[object]] = []

    def collect_catalog(swarms):
        catalog_calls.append(list(swarms))
        return {
            "bash": {
                "name": "bash",
                "description": "Run shell commands.",
                "short_description": "Run shell commands.",
            }
        }

    monkeypatch.setattr(tool_catalog, "collect_tools_catalog_from_swarms", collect_catalog)

    sent: list[dict] = []
    request = AgentRequest(
        request_id="list-tenant-1",
        channel_id="officeclaw",
        session_id=None,
        agent_id="agent-1",
        service_id="service-1",
        workspace_key="workspace-1",
        req_method=ReqMethod.PERMISSIONS_TOOLS_LIST,
        params={},
    )

    started = time.perf_counter()
    await permissions_handlers.handle_permissions_config(_make_ctx(request, sent))
    elapsed = time.perf_counter() - started

    assert catalog_calls == [[swarm]], "tools.list 必须拿到缓存 manager 的真实运行时目录"
    assert elapsed < _NO_BLOCK_BUDGET_S, f"tools.list 在循环上阻塞了 {elapsed:.2f}s"
    assert sent
