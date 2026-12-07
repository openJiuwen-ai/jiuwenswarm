# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""宿主侧锁 invoke_tool 转发展开契约的注册行为（issue #6499）。

dev-stable S_17 装配点契约：``build_permission_rail`` 装配期经
``permission_runtime.install_meta_tool_expanders`` 把 ``invoke_tool`` 的展开
契约注册进 agent_shield，引擎对内层 ``(tool_name, arguments)`` 递归判定并与
外层合并取最严，堵外层 ``defaults`` 放行携带内层命令穿透的绕过路径。

展开判定的引擎语义由 agent_shield tests 锁定（``test_permission_tiered_direct.py``）；
本文件锁宿主注册接线：注册幂等、外层参数展开到内层真实调用、rail 装配点生效。
"""

from __future__ import annotations

import pytest

from agent_shield.tool_permission import (
    registered_meta_tools,
    resolve_meta_tool_expansion,
    unregister_meta_tool,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
    install_meta_tool_expanders,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    yield
    unregister_meta_tool("invoke_tool")


def test_install_registers_invoke_tool_idempotently():
    install_meta_tool_expanders()
    assert "invoke_tool" in registered_meta_tools()
    # 重复装配（每次 rail 构建都会调用）原地替换，不报错不重复累积。
    install_meta_tool_expanders()
    assert registered_meta_tools().count("invoke_tool") == 1


def test_forwarded_envelope_expands_to_inner_call():
    """外层判定展开到内层：extractor 返回 strip 后内层名与原始 arguments。"""
    install_meta_tool_expanders()
    expansion = resolve_meta_tool_expansion(
        "invoke_tool",
        {"tool_name": "  bash  ", "arguments": {"command": "echo hi"}},
    )
    assert expansion is not None
    inner_name, inner_args = expansion
    assert inner_name == "bash"
    assert inner_args == {"command": "echo hi"}


def test_non_forward_shape_abstains():
    """非转发形态（缺 tool_name / arguments 或类型不符）弃权，等价仅外层判定。"""
    install_meta_tool_expanders()
    assert resolve_meta_tool_expansion("invoke_tool", {}) is None
    assert resolve_meta_tool_expansion("invoke_tool", {"tool_name": "bash"}) is None
    assert resolve_meta_tool_expansion("invoke_tool", {"tool_name": "   ", "arguments": {}}) is None
    assert (
        resolve_meta_tool_expansion("invoke_tool", {"tool_name": "bash", "arguments": "not-a-mapping"})
        is None
    )


def test_build_permission_rail_registers_expander():
    """rail 装配点接线：build_permission_rail 必须已注册展开契约。

    注册在 enabled 判定之前（disabled 也注册），因此经 disabled 短路路径
    即可锁装配点接线，无需构造完整 rail。
    """
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        build_permission_rail,
    )

    unregister_meta_tool("invoke_tool")
    rail = build_permission_rail({"permissions": {"enabled": False}})
    assert rail is None
    assert "invoke_tool" in registered_meta_tools()
