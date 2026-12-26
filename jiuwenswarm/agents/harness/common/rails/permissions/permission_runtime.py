# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Sole swarm entry point for publishing permission configs to a live rail.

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
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "update_permission_config",
    "install_meta_tool_expanders",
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
