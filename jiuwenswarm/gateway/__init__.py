# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Gateway 模块 - 系统枢纽.

包门面 re-export 延迟加载：routing.agent_client 等轻量子模块此前导入即
连带 channel_manager 全量 IM 连接器（含 telegram/discord/slack 等 SDK）。
agentserver 等进程只经 registry/agent_server_client 用 AgentServerClient，
却为 channel_manager 整链买单（[startup] importtime 实测冷启秒级）。
懒导出后各进程按需取名字；`from jiuwenswarm.gateway import X` 语义不变。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, str] = {
    "AgentServerClient": "jiuwenswarm.gateway.routing.agent_client",
    "WebSocketAgentServerClient": "jiuwenswarm.gateway.routing.agent_client",
    "ChannelManager": "jiuwenswarm.gateway.channel_manager",
    "HEARTBEAT_CHANNEL_ID": "jiuwenswarm.gateway.heartbeat",
    "GatewayHeartbeatService": "jiuwenswarm.gateway.heartbeat",
    "HeartbeatConfig": "jiuwenswarm.gateway.heartbeat",
    "IHeartbeat": "jiuwenswarm.gateway.heartbeat",
    "MessageHandler": "jiuwenswarm.gateway.message_handler",
}

__all__ = [
    "AgentServerClient",
    "WebSocketAgentServerClient",
    "ChannelManager",
    "GatewayHeartbeatService",
    "HEARTBEAT_CHANNEL_ID",
    "HeartbeatConfig",
    "IHeartbeat",
    "MessageHandler",
]


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 缓存后后续访问零开销
    return value
