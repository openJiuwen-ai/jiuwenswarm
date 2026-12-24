"""会话对外信息（SessionInfo）投影：会话元数据 → 面向 Web/TUI 消费的字段。

中立门面，Gateway（web handlers）与 AgentServer（E2A handler / 适配器）共用，
避免两侧各自实现一套投影导致字段兜底不一致。

用途：`session.list` / `project.get_sessions` / `project.pinned_sessions` 等
需要把原始 session metadata 投影为对外字段（排除 ``delivery_context`` /
``channel_metadata`` 等内部字段，并为 ``work_mode`` / ``mode`` 提供兜底值）。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from agent_gateway.common.work_mode import DEFAULT_WEB_WORK_MODE

from jiuwenswarm.runtime.app_role import is_npc_session


def session_type_from_metadata(meta: dict[str, Any]) -> str:
    """Keep conversation type independent of the agent/team execution mode."""
    if meta.get("type") == "group_chat":
        return "group_chat"
    if isinstance(meta.get("group_members"), list):
        return "group_chat"
    return "chat"


def to_session_info(meta: dict[str, Any]) -> dict[str, Any]:
    """将会话元数据投影为 SessionInfo（排除内部字段，补齐兜底值）。

    与 Web fallback ``_to_session_info`` 输出完全一致，确保迁移后
    单机模式 ``session.list`` 的外部接口行为不变。
    """
    lum = meta.get("last_user_message_at")
    return {
        "session_id": str(meta.get("session_id", "")),
        "title": str(meta.get("title", "")),
        "created_at": meta.get("created_at", 0),
        "last_message_at": meta.get("last_message_at", 0),
        "message_count": int(meta.get("message_count", 0)),
        "mode": str(meta.get("mode", "unknown")),
        "type": session_type_from_metadata(meta),
        **({"npc_session": True} if is_npc_session(meta) else {}),
        "team_name": str(meta.get("team_name", "")),
        "agent_group_name": str(meta.get("agent_group_name", "")),
        "pinned": bool(meta.get("pinned", False)),
        "pin_order": int(meta.get("pin_order", 0)),
        "project_dir": str(meta.get("project_dir", "")),
        "project_id": str(meta.get("project_id", "")),
        "cron_id": str(meta.get("cron_id", "")),
        "last_user_message_at": (
            lum
            if isinstance(lum, (int, float)) and not isinstance(lum, bool)
            else None
        ),
        "model": str(meta.get("model", "")),
        "model_selection": deepcopy(meta.get("model_selection")),
        **({"model_mode": meta["model_mode"]} if meta.get("model_mode") in ("auto", "manual") else {}),
        "moa_enabled": meta.get("moa_enabled") is True,
        "moa_model_enabled": meta.get("moa_model_enabled") is not False,
        "work_mode": str(meta.get("work_mode") or DEFAULT_WEB_WORK_MODE),
        "history_path": str(meta.get("history_path", "")),
        "lifecycle_operation": meta.get("lifecycle_operation"),
        "execution_blocked": bool(meta.get("execution_blocked", False)),
        "stop_pending": bool(meta.get("stop_pending", False)),
        "last_turn_error": deepcopy(meta.get("last_turn_error")),
        # 损坏 metadata 的会话在列表层被打标（见 get_all_sessions_metadata），
        # 投影必须透传，否则 Web/网关消费方永远拿不到，标记只在后端日志生效。
        "metadata_corrupted": bool(meta.get("metadata_corrupted", False)),
    }


def to_session_list_item(meta: dict[str, Any], *, raw: bool = False) -> dict[str, Any]:
    """Include stored tags in session lists while preserving the TUI's raw fields."""
    item = meta.copy() if raw else to_session_info(meta)
    tags = meta.get("tags")
    item["tags"] = tags.copy() if isinstance(tags, list) and all(isinstance(tag, str) for tag in tags) else []
    return item
