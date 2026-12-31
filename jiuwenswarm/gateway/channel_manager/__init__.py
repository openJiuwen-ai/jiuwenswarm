# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Channel 模块 - 客户端连接抽象.

顶层导出改为 PEP 562 按需加载：首次访问符号时才导入对应实现，
避免仅需基础类型（``BaseChannel``/``ChannelMetadata`` 等）的调用方在启动期
连带加载 telegram / discord / slack 等渠道 SDK。
"""

from __future__ import annotations

import importlib
from typing import Any

__all__ = [
    "BaseChannel",
    "ChannelManager",
    "ChannelMetadata",
    "WebChannel",
    "XiaoyiChannel",
    "XiaoyiChannelConfig",
    "TelegramChannel",
    "TelegramChannelConfig",
    "DiscordChannel",
    "DiscordChannelConfig",
    "SlackChannel",
    "SlackChannelConfig",
    "DingTalkChannel",
    "DingTalkConfig",
    "WhatsAppChannel",
    "WhatsAppChannelConfig",
    "WecomChannel",
    "WecomConfig",
    "WechatChannel",
    "WechatConfig",
    "AcpChannel",
    "AcpChannelConfig",
]

_BASE = "jiuwenswarm.gateway.channel_manager"

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "BaseChannel": (f"{_BASE}.base", "BaseChannel"),
    "ChannelMetadata": (f"{_BASE}.base", "ChannelMetadata"),
    "ChannelManager": (f"{_BASE}.channel_manager", "ChannelManager"),
    "WebChannel": (f"{_BASE}.web.web_connect", "WebChannel"),
    "XiaoyiChannel": (
        f"{_BASE}.im_platforms.xiaoyi.xiaoyi_connect",
        "XiaoyiChannel",
    ),
    "XiaoyiChannelConfig": (
        f"{_BASE}.im_platforms.xiaoyi.xiaoyi_connect",
        "XiaoyiChannelConfig",
    ),
    "TelegramChannel": (
        f"{_BASE}.im_platforms.telegram.telegram_connect",
        "TelegramChannel",
    ),
    "TelegramChannelConfig": (
        f"{_BASE}.im_platforms.telegram.telegram_connect",
        "TelegramChannelConfig",
    ),
    "DiscordChannel": (
        f"{_BASE}.im_platforms.discord.discord_connect",
        "DiscordChannel",
    ),
    "DiscordChannelConfig": (
        f"{_BASE}.im_platforms.discord.discord_connect",
        "DiscordChannelConfig",
    ),
    "SlackChannel": (f"{_BASE}.im_platforms.slack.slack_connect", "SlackChannel"),
    "SlackChannelConfig": (
        f"{_BASE}.im_platforms.slack.slack_connect",
        "SlackChannelConfig",
    ),
    "DingTalkChannel": (
        f"{_BASE}.im_platforms.dingtalk.dingtalk_connect",
        "DingTalkChannel",
    ),
    "DingTalkConfig": (
        f"{_BASE}.im_platforms.dingtalk.dingtalk_connect",
        "DingTalkConfig",
    ),
    "WhatsAppChannel": (
        f"{_BASE}.im_platforms.whatsapp.whatsapp_connect",
        "WhatsAppChannel",
    ),
    "WhatsAppChannelConfig": (
        f"{_BASE}.im_platforms.whatsapp.whatsapp_connect",
        "WhatsAppChannelConfig",
    ),
    "WecomChannel": (
        f"{_BASE}.im_platforms.wecom.wecom_connect",
        "WecomChannel",
    ),
    "WecomConfig": (f"{_BASE}.im_platforms.wecom.wecom_connect", "WecomConfig"),
    "WechatChannel": (
        f"{_BASE}.im_platforms.wechat.wechat_connect",
        "WechatChannel",
    ),
    "WechatConfig": (f"{_BASE}.im_platforms.wechat.wechat_connect", "WechatConfig"),
    "AcpChannel": (f"{_BASE}.protocol.acp.acp_connect", "AcpChannel"),
    "AcpChannelConfig": (
        f"{_BASE}.protocol.acp.acp_connect",
        "AcpChannelConfig",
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
