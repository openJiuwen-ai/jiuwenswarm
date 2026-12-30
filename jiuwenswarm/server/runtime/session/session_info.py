"""会话对外信息（SessionInfo）投影：会话元数据 → 面向 Web/TUI 消费的字段。

中立门面，Gateway（web handlers）与 AgentServer（E2A handler / 适配器）共用，
避免两侧各自实现一套投影导致字段兜底不一致。

用途：`session.list` / `project.get_sessions` / `project.pinned_sessions` 等
需要把原始 session metadata 投影为对外字段（排除 ``delivery_context`` /
``channel_metadata`` 等内部字段，并为 ``work_mode`` / ``mode`` 提供兜底值）。
"""

from __future__ import annotations

from copy import deepcopy
from math import isfinite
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


def _int_or_zero(value: Any) -> int:
    """Return zero for unconvertible fields whose missing-value default is zero."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def session_pin_order(meta: dict[str, Any]) -> int:
    """Use the same order for pinned session sorting and Web projection."""
    return _int_or_zero(meta.get("pin_order", 0))


def _agent_template_name_from_metadata(meta: dict[str, Any]) -> str:
    """Return the saved expert template name for list display, if any."""
    equipment = meta.get("session_equipment")
    if not isinstance(equipment, dict):
        return ""
    name = equipment.get("agent_template_name")
    return name.strip() if isinstance(name, str) else ""


def _utf8_text(text: str) -> str:
    if not isinstance(text, str):
        raise TypeError("Expected a JSON string")
    if not text.isascii():
        text.encode("utf-8")
    return text


def _copy_json_value(value: Any) -> Any:
    """Copy containers and reject unpaired surrogates and non-finite numbers in stored JSON."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        return _utf8_text(value)
    if isinstance(value, dict):
        return {_utf8_text(key): _copy_json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_json_value(item) for item in value]
    if isinstance(value, float) and isfinite(value):
        return value
    raise ValueError("Invalid JSON value")


def _copy_extension_data(value: object) -> dict[str, Any]:
    """Copy stored JSON without letting one invalid object break the whole page."""
    if not isinstance(value, dict) or not value:
        return {}
    try:
        return _copy_json_value(value)
    except (TypeError, ValueError, RecursionError):
        return {}


def to_session_info(meta: dict[str, Any], *, for_tui: bool = False) -> dict[str, Any]:
    """Return public session fields, retaining the original metadata fields for TUI."""
    info = dict(meta) if for_tui else base_session_info(meta)
    stored_tags = meta.get("tags")
    tags = []
    if isinstance(stored_tags, list) and stored_tags:
        # Avoid loading the extension event types for untagged sessions.
        from jiuwenswarm.extensions_v2.event_types.session_tags import valid_tags

        if valid_tags(stored_tags):
            tags = stored_tags.copy()
    info["tags"] = tags
    info["extension_data"] = _copy_extension_data(meta.get("extension_data"))
    return info


def base_session_info(meta: dict[str, Any]) -> dict[str, Any]:
    """Project shared fields before list and plugin queries apply their own extension rules."""
    lum = meta.get("last_user_message_at")
    agent_template_name = _agent_template_name_from_metadata(meta)
    return {
        "session_id": str(meta.get("session_id", "")),
        "title": str(meta.get("title", "")),
        "created_at": meta.get("created_at", 0),
        "last_message_at": meta.get("last_message_at", 0),
        "message_count": _int_or_zero(meta.get("message_count", 0)),
        "mode": str(meta.get("mode", "unknown")),
        "type": session_type_from_metadata(meta),
        **({"npc_session": True} if is_npc_session(meta) else {}),
        "team_name": str(meta.get("team_name", "")),
        "agent_group_name": str(meta.get("agent_group_name", "")),
        "pinned": bool(meta.get("pinned", False)),
        "pin_order": session_pin_order(meta),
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
        **(
            {"session_equipment": {"agent_template_name": agent_template_name}}
            if agent_template_name
            else {}
        ),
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
