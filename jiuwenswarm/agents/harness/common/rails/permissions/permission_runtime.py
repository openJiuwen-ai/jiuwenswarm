# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Permission runtime: rail publish entry and enterprise host-side ASK decisions.

发布口收敛（P3-6 / 硬约束 7）：配置发布只有一条机制——写盘成功方 →
``update_permission_config`` → ``rail.update_config`` → ``manager.update_config(cfg, key)``。

- ``interface_deep._update_permission_rail`` 的原地更新路径与本文件是同一入口；
- ``build_permission_rail`` 的**首次**发布走 rail 构造（同一
  ``rail.update_config`` 机制），属"新建"而非"热更新"；
- ``permissions_persist`` 的 4 个 persist 函数只负责写盘，成功后由调用方触发的
  ``schedule_permissions_reload → reload_permissions_config → _update_permission_rail``
  统一链路落回本入口发布，保证"写盘成功方才发布"。

本文件同时是 swarm 转发类 meta-tool 展开契约的唯一注册入口：
``install_meta_tool_expanders`` 把 ``invoke_tool`` 的展开契约注册进 agent_shield
（rail 装配期调用，幂等；详见函数 docstring）。

Host-side permission runtime decisions for enterprise full_access / cron sessions
are also housed here. Division of labour with the composition layer
(``permission_compose`` / ``session_authorization``): the composition layer only
builds the effective permissions from the real administrator configuration and
appends the session-level supplementary rule; it **never rewrites** ``tools`` /
``defaults`` / ``approval_overrides`` / guards. Once the engine returns ASK, the
host confirmation hook tells the "routine tool baseline" apart from a "red line"
by the actual ``matched_rule``: the former is granted once per call, the latter
keeps the confirmation (unattended cron rejects it non-interactively).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from jiuwenswarm.agents.harness.common.rails.permissions.session_authorization import (
    _FULL_ACCESS_PRESERVE_ASK_TOOLS,
)

# Fallback ASK source returned by the engine when there is no configuration at all; like tools.*,
# it belongs to the routine baseline.
_SHELL_FALLBACK_RULE = "tiered_policy:fallback(no_config)"
# Source prefix the engine assembles for compound commands (&& / ; / | etc.) after evaluating
# every sub-command.
_SHELL_SUBCOMMANDS_PREFIX = "tiered_policy:shell_subcommands:"

__all__ = [
    "update_permission_config",
    "install_meta_tool_expanders",
    "is_routine_session_ask",
    "reject_unattended_ask",
]


def update_permission_config(
    rail: Any,
    config: Mapping[str, Any],
    tool_names: Any = None,
) -> None:
    """Hot-update published permissions on an existing rail.

    This is the only place business code should refresh a rail after
    ``build_permission_rail``.  The rail publishes to the Manager key it owns
    (``rail.update_config`` → ``get_permission_manager().update_config``).
    Callers must persist to disk first; a failed write must not reach here.

    Args:
        rail: Live permission rail (base rail or auto-permission wrapper).
        config: Effective permission policy to publish.
        tool_names: Optional display-only tool labels forwarded to the rail.
    """
    if tool_names is None:
        rail.update_config(config)
    else:
        rail.update_config(config, tool_names)


def install_meta_tool_expanders() -> None:
    """Register jiuwenswarm's forwarder expansion contracts with agent_shield.

    invoke_tool 把目标调用包在 ``{"tool_name": T, "arguments": A}`` 里。权限
    引擎只看外层时对内层命令失明：外层名不在 ``tools`` 配置走 ``defaults``
    放行，转发即可绕过命令级判定（issue #6499 的 PowerShell 绕过路径）。
    这里把展开契约注册进 agent_shield——引擎对注册过的转发器按内层
    ``(T, A)`` 递归判定并与外层合并取最严。

    rail 装配期（``build_permission_rail``）调用；同名重复注册原地替换，
    幂等。注册表为进程级固定键契约（extractor 无状态、不绑定会话），随
    进程生命周期回收；卸载仅用于测试恢复全局状态（agent_shield 契约）。
    """

    def _extract_invoke_tool(
        tool_args: Mapping[str, Any],
    ) -> tuple[str, Mapping[str, Any]] | None:
        inner_name = tool_args.get("tool_name")
        inner_args = tool_args.get("arguments")
        if not isinstance(inner_name, str) or not inner_name.strip():
            return None
        if not isinstance(inner_args, Mapping):
            return None
        # 与非空判据同一口径：返回 strip 后的名字。空白填充的内层名若原样
        # 透传，引擎按精确键匹配 tools 配置（tiered._tools.get）必然失配，
        # 落回 defaults 放行——判据与返回值不一致会重新漏开一条旁路。
        return inner_name.strip(), inner_args

    from agent_shield.tool_permission import register_meta_tool

    register_meta_tool("invoke_tool", _extract_invoke_tool)


def _is_routine_rule(rule: str) -> bool:
    """Whether a single ``matched_rule`` belongs to the routine tool baseline."""
    return rule == "default" or rule.startswith("tools.") or rule == _SHELL_FALLBACK_RULE


def is_routine_session_ask(result: Any, tool_name: str) -> bool:
    """Whether a routine tool baseline ASK may be granted once by the host; no risk signal may be lost.

    - ``tools.*`` / ``default`` / ``tiered_policy:fallback(no_config)``: routine baseline;
    - the ``tiered_policy:shell_subcommands:`` source of a compound command, only when every
      sub-command hits the routine baseline;
    - explicit ``rules`` / builtin / ``defaults.*`` / ``shell_guard`` / ``shell_ast`` / unknown
      sources: keep the confirmation;
    - merged same-level ASK (``tools.x|guard``), non-empty ``external_paths``, sensitive path
      guards (``ask_accesses``) and high risk (``risk_level``): keep the confirmation;
    - ``undetermined`` / ``manual_approval_required`` from the undetermined-shell guard: keep
      the confirmation even when ``matched_rule`` stays on the routine ``tools.*`` baseline;
    - tools that can execute arbitrary commands or drive an external Agent: keep the confirmation.
    """
    if tool_name in _FULL_ACCESS_PRESERVE_ASK_TOOLS:
        return False
    matched_rule = str(getattr(result, "matched_rule", "") or "").strip()
    if not matched_rule or "|" in matched_rule:
        return False
    if getattr(result, "external_paths", None):
        return False
    if getattr(result, "ask_accesses", None):
        return False
    if str(getattr(result, "risk_level", "") or "").lower() == "high":
        return False
    if getattr(result, "undetermined", False) or getattr(result, "manual_approval_required", False):
        return False
    if matched_rule.startswith(_SHELL_SUBCOMMANDS_PREFIX):
        tail = matched_rule[len(_SHELL_SUBCOMMANDS_PREFIX):].strip()
        if not tail or tail.endswith(":fallback") or tail == "fallback":
            return False
        segments = [seg.strip() for seg in tail.split("+") if seg.strip()]
        if not segments:
            return False
        for segment in segments:
            # Shaped like ``<cmd>=><rule>``; the command text may itself contain ``=``, so only the
            # first ``=>`` is the separator.
            _, sep, rule = segment.partition("=>")
            if not sep or not _is_routine_rule(rule.strip()):
                return False
        return True
    return _is_routine_rule(matched_rule)


def reject_unattended_ask(
    *,
    session_id: str,
    tool_name: str,
    tool_args: Any,
    result: Any,
    audit_logger: Any,
) -> None:
    """Reject red-line ASK for unattended cron and audit the actual blocked call."""
    try:
        args_summary = (
            json.dumps(tool_args, ensure_ascii=False)[:200]
            if tool_args is not None else ""
        )
    except Exception:  # noqa: BLE001
        args_summary = "<unserializable>"
    audit_logger.warning(
        "[permission.unattended.reject] session_id=%s tool=%s "
        "matched_rule=%s reason=%s args=%s",
        session_id,
        tool_name,
        str(getattr(result, "matched_rule", "") or "").strip() or None,
        getattr(result, "reason", None),
        args_summary,
    )
