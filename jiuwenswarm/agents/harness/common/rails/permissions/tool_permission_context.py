"""Tool permission channel context.

The openjiuwen permission rail uses host callbacks that need to know which
channel is executing (web/acp/tui). We keep this as a ContextVar owned by
jiuwenswarm so request handlers can set/reset it without depending on the
legacy permissions implementation.
"""

from __future__ import annotations

from contextvars import ContextVar

from jiuwenswarm.agents.harness.common.channel_runtime_context import (
    CURRENT_CHANNEL_ID,
    CURRENT_SESSION_ID,
)

# 当前 asyncio Task 的 channel_id（供工具权限/宿主确认判断）；由接口层在 run_agent 前 set、结束后 reset。
TOOL_PERMISSION_CHANNEL_ID = CURRENT_CHANNEL_ID
TOOL_PERMISSION_SESSION_ID = CURRENT_SESSION_ID

# 本次请求是否支持用户交互（无人值守=False）：由接口层在 run_agent 前 set、结束后 reset。
# cron 等无人值守回合声明 supports_user_interaction=False；权限 ASK 回调据此分支——
# 非交互回合不挂起等一张没人会点的确认卡，而是结构化拒绝（拒绝理由回给模型，
# 模型可改用无需该操作的方式继续），避免"任务中断还被包装成成功"。
TOOL_PERMISSION_SUPPORTS_INTERACTION: ContextVar[bool] = ContextVar(
    "tool_permission_supports_interaction", default=True
)


__all__ = [
    "TOOL_PERMISSION_CHANNEL_ID",
    "TOOL_PERMISSION_SESSION_ID",
    "TOOL_PERMISSION_SUPPORTS_INTERACTION",
]
