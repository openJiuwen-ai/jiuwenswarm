# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""IM 渠道（xiaoyi 等）按消息携带的权限档位/工作空间应用到 JiuwenSwarm 的工具集。

对齐桌面客户端 src/core/framework/jiuwenswarm/permission-profile.ts 的档位映射：
  - 默认权限(default)：permissions.enabled=true + permission_mode=strict
    + bash/网络工具 ask + file_guard 工作区外读写 ask、执行 allow；chat.send 带 trusted_dirs
    + 注入工作空间约束指令
  - 替我审批(auto_approve)：enabled=true + normal + bash/网络 allow
    + file_guard 工作区外读取/执行 allow、写入 ask
  - 完全访问权限(full_access)：permissions.enabled=false（与 Jiuwen Web full_access 相同）
    + file_guard 三个操作轴 allow

手机端经 A2A data part 的 variables.clientVariables 携带：
  - workspace：工作空间路径（WorkspaceQuery 应答里的 path；兼容 {"name","path"} 对象）
  - permission：档位 id（default / full_access，兼容中文名与替我审批）

小艺消息在请求上下文中应用档位，不持久化上述配置映射。
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import datetime
from typing import Any, Optional

PERMISSION_PROFILE_DEFAULT = "default"
PERMISSION_PROFILE_AUTO_APPROVE = "auto_approve"
PERMISSION_PROFILE_FULL_ACCESS = "full_access"

# clientVariables.permission 取值（id 或中文显示名）→ 档位 id
_PROFILE_ALIASES: dict[str, str] = {
    PERMISSION_PROFILE_DEFAULT: PERMISSION_PROFILE_DEFAULT,
    "默认权限": PERMISSION_PROFILE_DEFAULT,
    "默认": PERMISSION_PROFILE_DEFAULT,
    PERMISSION_PROFILE_AUTO_APPROVE: PERMISSION_PROFILE_AUTO_APPROVE,
    "替我审批": PERMISSION_PROFILE_AUTO_APPROVE,
    "auto": PERMISSION_PROFILE_AUTO_APPROVE,
    PERMISSION_PROFILE_FULL_ACCESS: PERMISSION_PROFILE_FULL_ACCESS,
    "fullaccess": PERMISSION_PROFILE_FULL_ACCESS,
    "full": PERMISSION_PROFILE_FULL_ACCESS,
    "完全访问权限": PERMISSION_PROFILE_FULL_ACCESS,
    "完全访问": PERMISSION_PROFILE_FULL_ACCESS,
    "yolo": PERMISSION_PROFILE_FULL_ACCESS,
}

# 网络类工具（与桌面端 patchPermissionsForProfile 对齐）
_NETWORK_TOOLS = ("mcp_free_search", "mcp_paid_search", "mcp_fetch_webpage")


def current_permission_profile() -> Optional[str]:
    """Prefer the invocation bound in the actual (possibly pre-existing) worker."""
    from jiuwenswarm.common.invocation_context.runtime import get_current_invocation_context
    from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import TOOL_PERMISSION_CONTEXT

    invocation = get_current_invocation_context()
    if invocation is not None:
        profile = invocation.metadata.get("permission_profile")
        if isinstance(profile, str) and profile in {
            PERMISSION_PROFILE_DEFAULT, PERMISSION_PROFILE_AUTO_APPROVE, PERMISSION_PROFILE_FULL_ACCESS,
        }:
            return profile
        if invocation.metadata.get("permission_profile_bound") is True:
            return None
        if invocation.channel_id.strip().lower() in {"xiaoyi", "a2a"}:
            legacy = normalize_permission_profile(invocation.metadata.get("xiaoyi_permission_profile"))
            if legacy is not None:
                return legacy
        context = TOOL_PERMISSION_CONTEXT.get()
        if context is not None and context.channel_id == invocation.channel_id:
            return context.permission_profile
        return None
    return getattr(TOOL_PERMISSION_CONTEXT.get(), "permission_profile", None)


def resolve_permission_profile_rules(permissions: dict[str, Any]) -> dict[str, Any]:
    """Apply request overrides and product actions to a detached snapshot.

    The stored enabled flag distinguishes full access from restricted profiles.
    Keep the input untouched so switching profiles cannot persist a resolved
    action. Invalid overrides retain the rule's base action.
    """
    from jiuwenswarm.common.shell_guard_config import restore_legacy_shell_ask_action

    resolved = deepcopy(permissions)
    rules = resolved.get("rules")
    if isinstance(rules, list):
        for rule in rules:
            if isinstance(rule, dict):
                restore_legacy_shell_ask_action(rule)
    composition = resolved.get("composition")
    if isinstance(composition, dict) and composition.get("resolved_permission_profile") in {
        PERMISSION_PROFILE_DEFAULT, PERMISSION_PROFILE_AUTO_APPROVE, PERMISSION_PROFILE_FULL_ACCESS,
    }:
        return resolved
    patch = permission_profile_config_patch(current_permission_profile())
    if patch is not None:
        resolved["enabled"] = patch["enabled"]
        resolved["permission_mode"] = patch["permission_mode"]
        from jiuwenswarm.common.invocation_context import get_current_invocation_context
        from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import TOOL_PERMISSION_CONTEXT

        invocation = get_current_invocation_context()
        context = TOOL_PERMISSION_CONTEXT.get()
        generic = (
            invocation is not None and "permission_profile" in invocation.metadata
            and invocation.metadata.get("permission_profile_legacy") is not True
        ) or (invocation is None and getattr(context, "permission_profile_generic", False))
        tools = resolved.setdefault("tools", {})
        if generic:
            resolved["tools"] = {**patch["tools"], **tools}
        else:
            tools.update(patch["tools"])
        defaults = resolved.setdefault("file_guard", {}).setdefault("defaults", {})
        defaults.update(
            read=patch["file_guard_read"],
            write=patch["file_guard_write"],
            exec=patch["file_guard_exec"],
        )
    profile = "full_access" if resolved.get("enabled") is False else "default"
    if isinstance(rules, list):
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            actions = rule.pop("profile_actions", None)
            if rule.get("layer") == "builtin" or not isinstance(actions, dict):
                continue
            action = actions.get(profile)
            if isinstance(action, str) and action in {"allow", "ask", "deny"}:
                rule["action"] = action
    return resolved


def normalize_permission_profile(raw: Any) -> Optional[str]:
    """clientVariables.permission → 档位 id；缺省/未识别返回 None（调用方不动全局配置）。"""
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if not key:
        return None
    return _PROFILE_ALIASES.get(key) or _PROFILE_ALIASES.get(key.lower())


def permission_profile_config_patch(profile: Optional[str]) -> Optional[dict[str, Any]]:
    """档位 → config.yaml permissions 段补丁（键与桌面端 patchPermissionsForProfile 对齐）。

    返回 None 表示档位未识别（调用方不应写配置）。
    """
    pid = normalize_permission_profile(profile)
    if pid is None:
        return None
    if pid == PERMISSION_PROFILE_FULL_ACCESS:
        return {
            "enabled": False,
            "permission_mode": "normal",
            "tools": {"bash": "allow", **{t: "allow" for t in _NETWORK_TOOLS}},
            "file_guard_read": "allow",
            "file_guard_write": "allow",
            "file_guard_exec": "allow",
        }
    if pid == PERMISSION_PROFILE_AUTO_APPROVE:
        return {
            "enabled": True,
            "permission_mode": "normal",
            "tools": {"bash": "allow", **{t: "allow" for t in _NETWORK_TOOLS}},
            "file_guard_read": "allow",
            "file_guard_write": "ask",
            "file_guard_exec": "allow",
        }
    return {
        "enabled": True,
        "permission_mode": "strict",
        "tools": {"bash": "ask", **{t: "ask" for t in _NETWORK_TOOLS}},
        "file_guard_read": "ask",
        "file_guard_write": "ask",
        "file_guard_exec": "allow",
    }


def resolve_client_workspace(raw: Any) -> str:
    """clientVariables.workspace → 本机工作空间绝对路径；无效/不存在返回空串。

    兼容两种形态：字符串路径，或 {"name": ..., "path": ...} 对象（WorkspaceQuery
    应答条目的回传）。目录不存在时不强行创建——手机端只能从 WorkspaceQuery 返回的
    既有空间里选择， stale 路径按未携带处理（回退框架默认工作目录），避免误建目录。
    """
    value = raw
    if isinstance(value, dict):
        value = value.get("path") or value.get("name")
    if not isinstance(value, str):
        return ""
    path = os.path.expandvars(os.path.expanduser(value.strip()))
    if not path:
        return ""
    if not os.path.isdir(path):
        return ""
    return os.path.abspath(path)


def resolve_trusted_dirs(profile: Optional[str], workspace: str) -> Optional[list[str]]:
    """chat.send 的 trusted_dirs：受限档只放行当前工作空间；完全访问不传白名单。"""
    if not workspace:
        return None
    if profile == PERMISSION_PROFILE_FULL_ACCESS:
        return None
    return [workspace]


def with_workspace_directive(text: str, workspace: str, profile: Optional[str]) -> str:
    """注入工作空间提示（受限档为约束指令；完全访问档为位置提示）。

    手机端经 clientVariables.workspace 显式选择了工作空间——即便完全访问档，
    模型也必须知道落盘位置：xiaoyi/desktop 渠道没有 RuntimePromptRail 的目录
    上下文段（仅 tui/web 注入），此前 full_access 下零提示，任务全落默认工作目录。
    """
    path = (workspace or "").strip()
    if not path:
        return text
    # timestamp 为本条消息的处理时间（每轮重新生成），供模型感知当前时间
    payload = json.dumps(
        {
            "path": path,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
        ensure_ascii=False,
    )
    if profile == PERMISSION_PROFILE_FULL_ACCESS:
        # 位置提示（非权限约束）：完全访问档不设写入边界，但落盘默认位置要告知
        return (
            f"{text}\n\n"
            f"<claw_workspace>{payload}</claw_workspace>\n"
            f"【工作空间】当前项目目录是 `{path}`。除非用户明确指定其他位置，"
            f"新建与写入文件请落在该目录下（可用相对路径）。"
        )
    return (
        f"{text}\n\n"
        f"<claw_workspace>{payload}</claw_workspace>\n"
        f"【工作空间】当前项目目录是 `{path}`。除非用户明确指定其他位置，否则所有新建与写入文件必须落在该目录下（可用相对路径）。"
    )


def with_time_directive(text: str) -> str:
    """无工作空间时仅注入当前时间提示（与 with_workspace_directive 同构的尾段）。

    手机端未选择工作空间时 xiaoyi 渠道没有任何时间来源（不产生 claw_context，
    也无 with_workspace_directive 的 payload），此函数保证时间感知不因缺工作空间而丢失。
    尾段形态与工作空间指令一致（标签 + 【当前时间】说明行），可被既有剥离链处理
    （billing_client 计费剥离、user_prompt_builder 尾段切分、桌面端 stripWorkspaceDirective）。
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = json.dumps({"timestamp": timestamp}, ensure_ascii=False)
    return (
        f"{text}\n\n"
        f"<claw_time>{payload}</claw_time>\n"
        f"【当前时间】现在是 {timestamp}，回答依赖当前时间的问题时以此为准。"
    )
