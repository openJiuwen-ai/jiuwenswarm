# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""端到端场景模拟：复现 BUG20261224447158 形态并对比修复前后行为。

场景：会话线程绑定 ~100 个连接器（deepwiki×17 / microsoft-learn×13 /
codex-gitmcp×5 个重复副本 + 65 个独立连接器），每个连接器发现 ~50ms
（真实观测 ~1.7s 的等比缩小）。

旧行为（PREPARE=0 模拟）：扩展 wrapper 先拿会话 MCP 生命周期锁，锁内串行
发现全部连接器 → 首请求持锁 ~5s+，同会话第二条请求等锁 5s 超时 → busy。
新行为（PREPARE=1）：prep 在锁外去重+并行发现 → 锁内 stash 命中毫秒级 →
第二条请求不被误伤；上游建连次数 = 去重组数而非 100。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import jiuwenswarm.common.mcp_config as mcp_config
from jiuwenswarm.common.mcp_config import drain_request_mcp_connector_discovery
from jiuwenswarm.server.runtime.agent_adapter.deep.adapter_types import _RequestMcpToolBuffers
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

FAKE_DISCOVERY_MS = 50


def _build_thread_connectors() -> dict[str, dict]:
    """复刻事故线程的连接器清单：100 个绑定，其中 35 个为三组重复副本。"""
    servers: dict[str, dict] = {}
    for i in range(17):
        servers[f"deepwiki{i or ''}"] = {"type": "streamable-http", "url": "https://mcp.deepwiki.example/mcp"}
    for i in range(13):
        servers[f"microsoft-learn{i or ''}"] = {"type": "streamable-http", "url": "https://learn.example.com/mcp"}
    for i in range(5):
        servers[f"codex-gitmcp{i or ''}"] = {"type": "streamable-http", "url": "https://codex.example.com/mcp"}
    for i in range(65):
        servers[f"connector-{i}"] = {"type": "streamable-http", "url": f"https://svc{i}.example.com/mcp"}
    return servers


def _install_fake_discovery(calls: list[str]) -> None:
    async def fake_list(server_name: str, config, *, _worker=None):  # noqa: ANN001
        calls.append(server_name)
        await asyncio.sleep(FAKE_DISCOVERY_MS / 1000)
        return (
            [{"name": f"{server_name}_tool", "description": "", "input_params": {}}],
            {"_mcp_client_type": "streamable-http", "server_name": server_name},
        )

    mcp_config.list_request_mcp_server_tools = fake_list
    import jiuwenswarm.server.runtime.agent_adapter.interface_deep as interface_deep

    interface_deep.list_request_mcp_server_tools = fake_list


def _make_adapter() -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = None
    adapter._sessions_awaiting_tool_permission = set()
    adapter._skill_enabled_version = 0
    adapter._session_skill_versions = {}
    adapter._session_skill_refresh_failures = {}
    adapter._session_agent_tasks = {}
    adapter._session_interrupt_epoch = {}
    adapter._prepared_connector_discovery = {}
    adapter._startup_config_base = {}
    return adapter


async def _simulate_old_chat_send(request, servers, session_lock, second: bool, calls: list[str]) -> str:
    """旧行为：扩展 wrapper 先拿锁，锁内串行真实发现全部连接器（持锁到清理）。"""
    try:
        async with session_lock:
            for name in servers:  # 串行真实发现（旧行为：每个连接器一次建连）
                calls.append(name)
                await asyncio.sleep(FAKE_DISCOVERY_MS / 1000)
        return "ok"
    except asyncio.TimeoutError:
        return "busy"


async def _simulate_new_chat_send(request, adapter, servers, session_lock) -> str:
    """新行为：prep 锁外发现 → 扩展 wrapper 拿锁（stash 命中）→ 运行。"""
    ok = await adapter.prepare_request_mcp_connector_discovery(request)
    if not ok:
        return "interrupted"
    async with session_lock:  # 锁内只剩 stash 消费 + 安装（毫秒级）
        buffers = _RequestMcpToolBuffers()
        await adapter._append_request_mcp_server_tools(request, dict(servers), buffers, "")
        await asyncio.sleep(0.05)  # 模拟 runner 运行
    return "ok"


async def run_scenario(*, prepare_enabled: bool) -> dict:
    mcp_config.list_request_mcp_server_tools = None  # 占位，_install 后覆盖
    calls: list[str] = []
    _install_fake_discovery(calls)
    if prepare_enabled:
        import os

        os.environ.pop("OFFICE_CLAW_MCP_CHAT_PREPARE", None)
    else:
        import os

        os.environ["OFFICE_CLAW_MCP_CHAT_PREPARE"] = "0"

    adapter = _make_adapter()
    session_lock = asyncio.Lock()
    servers = _build_thread_connectors()
    # prep 从 request.params 推导连接器集合（与真实 chat.send 载荷一致）
    params = {"request_mcp_servers": {"mcpServers": servers}}
    req_a = SimpleNamespace(request_id="req-A", session_id="sess-1", params=dict(params))
    req_b = SimpleNamespace(request_id="req-B", session_id="sess-1", params=dict(params))

    started = time.monotonic()
    if prepare_enabled:
        first_task = asyncio.create_task(_simulate_new_chat_send(req_a, adapter, servers, session_lock))
        await asyncio.sleep(0.05)
        try:
            second = await asyncio.wait_for(
                _simulate_new_chat_send(req_b, adapter, servers, session_lock), timeout=5,
            )
        except asyncio.TimeoutError:
            second = "busy"
        try:
            first = await asyncio.wait_for(first_task, timeout=30)
        except Exception as exc:  # noqa: BLE001
            first = f"error: {type(exc).__name__}: {exc}"
    else:
        first_task = asyncio.create_task(
            _simulate_old_chat_send(req_a, servers, session_lock, second=False, calls=calls),
        )
        await asyncio.sleep(0.05)
        try:
            second = await asyncio.wait_for(
                _simulate_old_chat_send(req_b, servers, session_lock, second=True, calls=calls),
                timeout=5,
            )
        except asyncio.TimeoutError:
            second = "busy"
        try:
            first = await asyncio.wait_for(first_task, timeout=60)
        except Exception as exc:  # noqa: BLE001
            first = f"error: {type(exc).__name__}: {exc}"
    elapsed = time.monotonic() - started
    return {
        "mode": "NEW(prep)" if prepare_enabled else "OLD(in-lock serial)",
        "first": first,
        "second": second,
        "elapsed_s": round(elapsed, 2),
        "upstream_connects": len(calls),
        "unique_connectors": len(set(_build_thread_connectors()[n]["url"] for n in _build_thread_connectors())),
    }


async def main() -> None:
    old = await run_scenario(prepare_enabled=False)
    new = await run_scenario(prepare_enabled=True)
    print("=" * 72)
    print(f"旧行为: {old}")
    print(f"新行为: {new}")
    print("=" * 72)
    assert old["second"] == "busy", "旧行为应复现 jiuwen_session_busy（等锁 5s 超时）"
    assert new["second"] == "ok", "新行为：第二条请求不应被误伤"
    # 口径：旧行为只有第一条请求被服务（100 次建连）；新行为两条请求都被服务
    # （各发现去重后的组数）。按「成功服务请求的平摊建连次数」比较。
    assert new["upstream_connects"] > 0
    per_request_new = new["upstream_connects"] / 2
    assert per_request_new < old["upstream_connects"], "去重应减少每请求上游建连次数"
    print(f"✅ 场景验证通过：busy 误伤消除；每请求建连 {old['upstream_connects']} → "
          f"{per_request_new:.0f}（{new['upstream_connects']}/2），耗时 {old['elapsed_s']}s → {new['elapsed_s']}s")


if __name__ == "__main__":
    asyncio.run(main())
