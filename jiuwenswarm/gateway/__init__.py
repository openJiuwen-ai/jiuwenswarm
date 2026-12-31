# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Gateway 模块 - 系统枢纽.

顶层导出改为 PEP 562 按需加载：首次访问符号时才导入对应子模块，
避免仅需要 ``AgentServerClient`` 等轻量符号的调用方在导入期连带加载
渠道 SDK / 心跳 / 消息处理器。
"""

from __future__ import annotations

import importlib
from typing import Any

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

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "AgentServerClient": (
        "jiuwenswarm.gateway.routing.agent_client",
        "AgentServerClient",
    ),
    "WebSocketAgentServerClient": (
        "jiuwenswarm.gateway.routing.agent_client",
        "WebSocketAgentServerClient",
    ),
    "ChannelManager": (
        "jiuwenswarm.gateway.channel_manager.channel_manager",
        "ChannelManager",
    ),
    "GatewayHeartbeatService": (
        "jiuwenswarm.gateway.heartbeat",
        "GatewayHeartbeatService",
    ),
    "HEARTBEAT_CHANNEL_ID": (
        "jiuwenswarm.gateway.heartbeat",
        "HEARTBEAT_CHANNEL_ID",
    ),
    "HeartbeatConfig": (
        "jiuwenswarm.gateway.heartbeat",
        "HeartbeatConfig",
    ),
    "IHeartbeat": (
        "jiuwenswarm.gateway.heartbeat",
        "IHeartbeat",
    ),
    "MessageHandler": (
        "jiuwenswarm.gateway.message_handler",
        "MessageHandler",
    ),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
