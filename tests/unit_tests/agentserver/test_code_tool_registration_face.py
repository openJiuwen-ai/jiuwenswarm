# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""code 工具注册面守卫（Trace 回流修复①）。

背景：出厂工作区模板/技能提示词跨 profile 全局共享，而注册面按 profile
分叉（deep / flash / code / team 各装配不同的 SysOperationRail 变体）。
提示词宣传 ``code`` 而某面未注册时，模型仍会尝试调用，形成
missing_called_tools 回流污染。本文件守卫两层：

1. 行为层：``with_code_tool=True`` 时 SysOperationRail 家族（stock /
   FlashBash / Slim / Accel）必须把 ``code`` 注册进 ability_manager；
   默认构造不注册（负控制，证明断言非恒真）。
2. 源码层：jiuwenswarm 包内所有 ``*SysOperationRail(...)`` 构造点必须
   显式传 ``with_code_tool=True``，防止后续新增构造点漂移回默认关闭。

agent-core（openjiuwen）侧的 stock 构造点（factory 子代理 fallback、
fork_build、plan/research/verification 子代理等）刻意保持默认关闭：
explore 类子代理是 read_only（本就不注册 code），gp 子代理经 rail
继承获得开启后的 rail 实例。它们不在本守卫范围。
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjiuwen.harness.rails.sys_operation_rail import SysOperationRail

from jiuwenswarm.agents.harness.flash.rails.slim_sys_operation_rail import (
    SlimSysOperationRail,
)
from jiuwenswarm.agents.harness.flash.tools.flash_bash_tool import (
    FlashBashSysOperationRail,
)
from jiuwenswarm.agents.harness.team.accel.accel_sys_operation_rail import (
    AccelSysOperationRail,
)


class _FakeAbilityManager:
    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def add_ability(self, card, tool) -> None:
        self.tools[getattr(card, "name", str(id(tool)))] = tool

    def remove_ability(self, name: str) -> None:
        self.tools.pop(name, None)


def _fake_agent() -> SimpleNamespace:
    return SimpleNamespace(
        system_prompt_builder=SimpleNamespace(language="cn"),
        card=SimpleNamespace(id="agent-code-face-test"),
        ability_manager=_FakeAbilityManager(),
        deep_config=SimpleNamespace(enable_read_image_multimodal=False),
    )


def _registered_names(rail) -> set[str]:
    agent = _fake_agent()
    rail.sys_operation = SimpleNamespace()
    rail.init(agent)
    return set(agent.ability_manager.tools)


# ---------------------------------------------------------------------------
# 行为层：with_code_tool=True → 注册 code；默认构造 → 不注册
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rail_factory",
    [
        pytest.param(lambda: SysOperationRail(with_code_tool=True), id="stock"),
        pytest.param(
            lambda: FlashBashSysOperationRail(with_code_tool=True), id="flash-bash-deep"
        ),
        pytest.param(lambda: SlimSysOperationRail(with_code_tool=True), id="slim-flash"),
        pytest.param(lambda: AccelSysOperationRail(with_code_tool=True), id="accel-team"),
    ],
)
def test_code_tool_registered_when_enabled(rail_factory) -> None:
    names = _registered_names(rail_factory())
    assert "code" in names, f"code 未注册，实际注册面: {sorted(names)}"


@pytest.mark.parametrize(
    "rail_factory",
    [
        pytest.param(SysOperationRail, id="stock-default"),
        pytest.param(SlimSysOperationRail, id="slim-default"),
    ],
)
def test_code_tool_absent_by_default(rail_factory) -> None:
    names = _registered_names(rail_factory())
    assert "code" not in names
    # init 确实跑过（read_file 在所有变体上都注册，名字保持不变）
    assert "read_file" in names


# ---------------------------------------------------------------------------
# 源码层：包内全部 *SysOperationRail(...) 构造点必须显式 with_code_tool=True
# ---------------------------------------------------------------------------

RAIL_CONSTRUCTION_NAMES = frozenset(
    {
        "SysOperationRail",
        "FlashBashSysOperationRail",
        "SlimSysOperationRail",
        "AccelSysOperationRail",
        "ConcurrentSafeSysOperationRail",
    }
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PACKAGE_ROOT = _REPO_ROOT / "jiuwenswarm"


def _iter_rail_construction_sites(package_root: Path):
    for path in sorted(package_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            else:
                continue
            if name in RAIL_CONSTRUCTION_NAMES:
                yield path, node, name


def _has_true_code_kwarg(node: ast.Call) -> bool:
    for kw in node.keywords:
        if kw.arg == "with_code_tool":
            return isinstance(kw.value, ast.Constant) and kw.value.value is True
    return False


def test_all_rail_construction_sites_enable_code_tool() -> None:
    violations: list[str] = []
    found = 0
    for path, node, name in _iter_rail_construction_sites(_PACKAGE_ROOT):
        found += 1
        if not _has_true_code_kwarg(node):
            violations.append(
                f"{path.relative_to(_REPO_ROOT)}:{node.lineno} "
                f"{name}(...) 未传 with_code_tool=True"
            )

    assert found > 0, "未扫描到任何 rail 构造点，扫描路径可能失效"
    assert not violations, "以下构造点未开启 code 工具:\n" + "\n".join(violations)
