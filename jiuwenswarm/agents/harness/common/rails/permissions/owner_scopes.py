# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Owner-scoped 工具权限（数字分身 / DeepAgent）。

逻辑集中在 ``jiuwenswarm.agents.harness.common.rails.permissions``，与 openjiuwen 工具护栏配合使用。

使用方式：
  1. interface_deep.py 入口处调用 setup_permission_context(request) 设置 ContextVar
  2. AvatarPromptRail 与 PermissionInterruptRail 场景钩子中使用 check_avatar_permission()
  3. finally 中调用 cleanup_permission_context(token)
"""

from __future__ import annotations

import contextvars
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class PermissionContext:
    """数字分身场景下的权限上下文。

    不放入 schema/agent.py，不序列化到 AgentRequest；
    仅从 metadata 构建 → ContextVar → 匹配。
    """
    channel_id: str = ""
    group_digital_avatar: bool = False
    principal_user_id: str = ""
    triggering_user_id: str = ""
    enable_memory: bool = True
    avatar_principal_name: str = ""
    avatar_mode: bool = False  # 用于判断是否为群聊消息，与 React 模式的 is_group_chat 对应

    @property
    def scene(self) -> str:
        if self.group_digital_avatar:
            return "group_digital_avatar"
        if self.channel_id.strip() == "web":
            return "web"
        return "normal_im"

    @property
    def owner_scope_key(self) -> tuple[str, str]:
        """(channel_id, principal_user_id) — 用于 owner_scopes 配置查找."""
        return self.channel_id.strip(), self.principal_user_id.strip()


TOOL_PERMISSION_CONTEXT: contextvars.ContextVar[PermissionContext | None] = contextvars.ContextVar(
    "jiuwenswarm_tool_permission_context",
    default=None,
)


def setup_permission_context(request: Any) -> contextvars.Token | None:
    """从 request.metadata 构造 PermissionContext 并设置 ContextVar。

    metadata 无 avatar_mode 时：
    - 如果存在 principal_user_id，仍需设置上下文（用于 workspace authority）
    - 如果 enable_memory=False，仍需设置上下文（用于禁用记忆）
    - 否则返回 None（原有行为不受影响）
    """
    meta = getattr(request, "metadata", None) or {}
    avatar_mode = bool(meta.get("avatar_mode", False))
    channel_id = getattr(request, "channel_id", "") or ""
    principal_user_id = str(meta.get("principal_user_id", "")).strip()
    triggering_user_id = str(meta.get("triggering_user_id", "")).strip()
    if not avatar_mode:
        if principal_user_id or meta.get("enable_memory") is False:
            perm_ctx = PermissionContext(
                channel_id=channel_id,
                group_digital_avatar=bool(meta.get("group_digital_avatar")),
                principal_user_id=principal_user_id,
                triggering_user_id=triggering_user_id,
                enable_memory=meta.get("enable_memory", True),
                avatar_principal_name=str(meta.get("avatar_principal_name", "")),
                avatar_mode=False,
            )
            return TOOL_PERMISSION_CONTEXT.set(perm_ctx)
        return None
    perm_ctx = PermissionContext(
        channel_id=channel_id,
        group_digital_avatar=bool(meta.get("group_digital_avatar")),
        principal_user_id=principal_user_id,
        triggering_user_id=triggering_user_id,
        enable_memory=meta.get("enable_memory", True),
        avatar_principal_name=str(meta.get("avatar_principal_name", "")),
        avatar_mode=avatar_mode,
    )
    return TOOL_PERMISSION_CONTEXT.set(perm_ctx)


def cleanup_permission_context(token: contextvars.Token | None) -> None:
    if token is not None:
        TOOL_PERMISSION_CONTEXT.reset(token)


def current_permission_owner_scope() -> str:
    """Return a trusted request owner token for workspace provenance, if present."""

    perm_ctx = TOOL_PERMISSION_CONTEXT.get()
    if perm_ctx is None:
        return ""
    channel_id = str(perm_ctx.channel_id or "").strip()
    principal_user_id = str(perm_ctx.principal_user_id or "").strip()
    if not principal_user_id:
        return ""
    return f"principal:{channel_id or 'default'}:{principal_user_id}"


async def check_avatar_permission(
    tool_name: str,
    tool_args: dict,
    channel_id: str,
    session_id: str | None,
    *,
    permission_config: dict,
    use_installed_permissions: bool = False,
    permission_key: str = "",
) -> str:
    """单工具 owner_scopes 权限检查。返回 "allow" 或 "deny"（ASK 自动降级为 DENY）。

    d3 裁决：全局策略判定走 ``manager.evaluate_global_policy_directly``（恒评全部
    组件，等价 develop ``include_external_directory=True``）；已安装形态按 rail 的
    manager key 寻址，非安装形态走一次性 ``config=``（S3 通道，不登记）。

    Args:
        tool_name: 工具名称
        tool_args: 工具参数
        channel_id: 频道 ID
        session_id: 会话 ID

    Returns:
        "allow" 或 "deny"
    """
    from agent_shield.tool_permission import (
        PermissionLevel as OJPermissionLevel,
        get_permission_manager,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
        compose_host_effective_permissions,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
        load_global_permissions,
        load_session_permissions,
        load_user_permissions,
    )
    from jiuwenswarm.common.paths import get_workspace_dir

    perm_ctx = TOOL_PERMISSION_CONTEXT.get()
    if perm_ctx is None or not perm_ctx.principal_user_id:
        logger.info("[check_avatar_permission] perm_ctx is None or no principal_user_id")
        return "deny"

    if use_installed_permissions:
        # Keep owner scopes and path evaluation on the same installed epoch.
        # The rail publishes ``runtime.workspace_root``; the manager key owns it.
        global_perms = permission_config
        if not permission_key:
            return "deny"
        perm_cfg = None
    else:
        global_perms = load_global_permissions()
        perm_cfg = compose_host_effective_permissions(
            global_permissions=global_perms,
            user_permissions=load_user_permissions(),
            session_permissions=load_session_permissions(session_id),
            session_id=session_id,
        )
        runtime = perm_cfg.get("runtime")
        if not isinstance(runtime, dict):
            runtime = {}
            perm_cfg["runtime"] = runtime
        workspace = get_workspace_dir()
        if workspace is not None:
            runtime["workspace_root"] = str(workspace)
    owner_scopes = global_perms.get("owner_scopes")
    logger.info(
        "[check_avatar_permission] tool=%s channel=%s user=%s owner_scopes_type=%s owner_scopes_keys=%s",
        tool_name, perm_ctx.channel_id, perm_ctx.principal_user_id,
        type(owner_scopes).__name__, list(owner_scopes.keys()) if isinstance(owner_scopes, dict) else None
    )
    if not isinstance(owner_scopes, dict) or not owner_scopes:
        logger.info("[check_avatar_permission] owner_scopes is empty or not dict")
        return "allow"

    cid, uid = perm_ctx.channel_id.strip(), perm_ctx.principal_user_id.strip()
    scope_cfg = (owner_scopes.get(cid) or {}).get(uid)
    logger.info(
        "[check_avatar_permission] lookup: cid=%s uid=%s scope_cfg=%s",
        cid, uid, scope_cfg is not None
    )
    level = _resolve_owner_scope_level(scope_cfg, tool_name, tool_args)
    logger.info("[check_avatar_permission] resolved level=%s", level)

    try:
        manager = get_permission_manager()
        if use_installed_permissions:
            global_level, _rule = await manager.evaluate_global_policy_directly(
                tool_name, tool_args, key=permission_key,
            )
        else:
            global_level, _rule = await manager.evaluate_global_policy_directly(
                tool_name, tool_args, config=perm_cfg,
            )
        global_level_value = global_level.value if global_level is not None else None
    except Exception as exc:
        logger.warning("[check_avatar_permission] evaluate_global_policy_directly failed: %s", exc)
        if use_installed_permissions:
            return "deny"
        global_level_value = None

    if level is None:
        if global_level_value == OJPermissionLevel.ALLOW.value:
            return "allow"
        return "deny"

    _severity = {"allow": 0, "ask": 1, "deny": 2}
    final_level = level
    if global_level_value is not None and _severity.get(global_level_value, 2) > _severity.get(level, 2):
        final_level = global_level_value

    if final_level == "allow":
        return "allow"
    return "deny"


def _resolve_owner_scope_level(
    scope_cfg: dict | None,
    tool_name: str,
    tool_args: dict[str, Any],
) -> str | None:
    """在 owner-scope 层按优先级匹配，返回 "allow"/"deny"/"ask" 或 None。

    优先级（匹配到即返回，不再 fallback）：
    1. owner_scopes.<channel>.<user>.tools.<tool>.patterns
    2. owner_scopes.<channel>.<user>.tools.<tool>.* (或直接字符串)
    3. owner_scopes.<channel>.<user>.defaults.*
    """
    if not scope_cfg or not isinstance(scope_cfg, dict):
        return None

    tools_cfg = scope_cfg.get("tools", {})

    if tool_name in tools_cfg:
        tool_entry = tools_cfg[tool_name]
        if isinstance(tool_entry, str):
            return tool_entry
        if isinstance(tool_entry, dict):
            patterns = tool_entry.get("patterns", {})
            if isinstance(patterns, dict):
                for pattern, perm in patterns.items():
                    if _match_args(pattern, tool_args):
                        return perm
            if "*" in tool_entry:
                return tool_entry["*"]

    defaults_cfg = scope_cfg.get("defaults", {})
    if "*" in defaults_cfg:
        return defaults_cfg["*"]

    return None


def _match_url_pattern(pattern: str, value: str) -> bool:
    """URL 匹配：全 URL、hostname、netloc 与 scheme://netloc 候选任一命中。

    develop ``URLMatcher`` 的宿主自持轻量等价（Q1：引擎匹配器不外供）；通配
    语义复用 shield ``match_wildcard``，不重复实现判定管线。
    """
    from urllib.parse import urlparse

    from agent_shield.tool_permission.fileguard.path_matchers import match_wildcard

    if not value:
        return False
    if match_wildcard(value, pattern):
        return True
    try:
        parsed = urlparse(value)
        if match_wildcard(parsed.hostname or "", pattern):
            return True
        if match_wildcard(parsed.netloc, pattern):
            return True
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        if match_wildcard(base_url, pattern):
            return True
        return match_wildcard(base_url + "/*", pattern)
    except Exception:
        return False


def _match_args(pattern: str, tool_args: dict[str, Any]) -> bool:
    """简化的参数模式匹配（owner_scopes 配置匹配，宿主职责）。

    通配与路径匹配复用 shield 的 ``match_wildcard`` / ``match_path``；URL 候选
    展开见 :func:`_match_url_pattern`。
    """
    try:
        from agent_shield.tool_permission.fileguard.path_matchers import (
            match_path,
            match_wildcard,
        )
        for key, value in tool_args.items():
            if not isinstance(value, str):
                continue
            if key in ("command", "cmd") and match_wildcard(value, pattern):
                return True
            if key == "url" and _match_url_pattern(pattern, value):
                return True
            if key in {"path", "file_path"} and match_path(pattern, value):
                return True
            if match_wildcard(value, pattern):
                return True
        return False
    except Exception:
        return False


def persist_to_owner_scope(
    tool_name: str,
    pattern: str,
    channel_id: str,
    user_id: str,
    config: dict,
) -> None:
    """将规则持久化到 config.yaml 的 owner_scopes 节点."""
    try:
        from jiuwenswarm.common.config import update_config

        def _mutate(raw):
            perm_cfg = raw.setdefault("permissions", {})
            # 模板把该键留空（None）以躲开 _deep_merge 的裁剪，
            # setdefault 对已存在的 None 不会替换，需显式判类型。
            scopes = perm_cfg.get("owner_scopes")
            if not isinstance(scopes, dict):
                scopes = {}
                perm_cfg["owner_scopes"] = scopes
            ch = scopes.setdefault(channel_id, {})
            user = ch.setdefault(user_id, {})
            tools = user.setdefault("tools", {})
            existing = tools.get(tool_name)
            if isinstance(existing, dict):
                existing["*"] = pattern
            else:
                tools[tool_name] = pattern
            return raw

        # 读-改-写必须在同一 config_write_lock 事务内完成（update_config 已
        # 保证原子性，无需额外实例锁——持锁期间禁止再调本函数或任何会重新
        # 获取 config_write_lock 的函数，否则 10s 超时后 TimeoutError 会在此
        # 被吞成 warning）：先 get_config_raw() 再 set_config 的旧写法把读
        # 放在锁外，与并发 update_config 写入互相覆盖，且会用
        # recover_multimodal_transaction 之前的旧快照把恢复结果冲掉。
        update_config(_mutate)
    except Exception as e:
        logger.warning("persist_to_owner_scope failed: %s", e)
