"""Tool permission channel context.

The openjiuwen permission rail uses host callbacks that need to know which
channel is executing (web/acp/tui). We keep this as a ContextVar owned by
jiuwenswarm so request handlers can set/reset it without depending on the
legacy permissions implementation.
"""

from __future__ import annotations

import contextvars

# Per-tool callback attribute, never shared ctx.extra. A restriction, not a grant.
PUBLIC_HTTPS_FETCH_CONTEXT_ATTR = "_jiuwenswarm_public_https_fetch"

# 当前 asyncio Task 的 channel_id（供工具权限/宿主确认判断）；由接口层在 run_agent 前 set、结束后 reset。
TOOL_PERMISSION_CHANNEL_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "jiuwenswarm_tool_permission_channel_id",
    default="",
)

# Host request id for the current asyncio task. Tool call ids are useful for UI
# correlation, but permission provenance must stay scoped to the host request.
TOOL_PERMISSION_REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "jiuwenswarm_tool_permission_request_id",
    default="",
)

# skills.rebuild 静默 follow-up：无 UI 审批，权限轨需自动放行。
SKILLS_REBUILD_SILENT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "jiuwenswarm_skills_rebuild_silent",
    default=False,
)


def is_unattended_cron_turn(session_id: str | None) -> bool:
    """Check the current host turn, not the lifetime of the Web session."""
    from jiuwenswarm.agents.harness.common.a4p.execution_context import (
        AUTHORIZATION_EXECUTION_CONTEXTS,
    )

    request_id = str(TOOL_PERMISSION_REQUEST_ID.get() or "").strip()
    channel = str(TOOL_PERMISSION_CHANNEL_ID.get() or "").strip()
    execution = AUTHORIZATION_EXECUTION_CONTEXTS.get(session_id)
    if execution is None and request_id:
        execution = AUTHORIZATION_EXECUTION_CONTEXTS.get_by_request_id(request_id)
    if execution is not None:
        if isinstance(execution.metadata, dict) and execution.metadata.get("cron"):
            return True
        channel = str(execution.channel_id or channel).strip()
        request_id = str(execution.request_id or request_id).strip()
    return channel == "__cron__" or request_id.startswith("cron-")


def cron_approval_denial(skill_name: str = "") -> str:
    """Tool result when the action requires a person during scheduled execution."""
    from jiuwenswarm.common.i18n import resolved_runtime_language

    if skill_name:
        if resolved_runtime_language() == "cn":
            return f"技能 {skill_name} 需要人工审批，定时任务无法交互，本次未加载该技能。请在普通会话中使用。"
        return f"Skill {skill_name} was not loaded. It requires interactive approval. Use it in a regular chat."
    message = (
        "定时任务不能进行交互审批，已拒绝本次操作。请告知用户原因，不要重试。"
        if resolved_runtime_language() == "cn"
        else "Scheduled tasks cannot request interactive approval. Action denied. Report the reason without retrying."
    )
    return f"[CRON_INTERACTION_UNAVAILABLE] {message}"


__all__ = [
    "cron_approval_denial",
    "is_unattended_cron_turn",
    "SKILLS_REBUILD_SILENT",
    "TOOL_PERMISSION_CHANNEL_ID",
    "TOOL_PERMISSION_REQUEST_ID",
]
