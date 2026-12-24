# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access
"""FlashBashTool._hardened_inputs 的编码注入边界。

SDK bash 工具路径（ShellOperation.execute_cmd → AsyncProcessHandler）父侧
按 ``locale.getpreferredencoding`` (cp936) 解码子进程输出，共享构造器
``_build_subprocess_env`` 不得向该路径单方面注入 PYTHONUTF8/PYTHONIOENCODING，
否则 UTF-8 子进程输出会被 cp936 静默误解且不触发 UTF-8 回退
（B_37 检视决策；issue #8758）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjiuwen.core.sys_operation import OperationMode

from jiuwenswarm.agents.harness.flash.tools.flash_bash_tool import FlashBashTool


@pytest.fixture(autouse=True)
def _clear_utf8_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # 清掉父进程环境里的编码变量（conftest 会 setdefault PYTHONUTF8=1），
    # 否则 dict(os.environ) 的合法透传会掩盖"构造器是否注入"的判定。
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)


def _make_tool() -> FlashBashTool:
    # _hardened_inputs 只读 self._operation.mode，绕过重量级 stock 构造器。
    tool = FlashBashTool.__new__(FlashBashTool)
    tool._operation = SimpleNamespace(mode=OperationMode.LOCAL)
    return tool


def test_hardened_inputs_keeps_utf8_defaults_off_for_sdk_path() -> None:
    """Windows 本地模式：PATH 硬化保留，编码环境默认值不得注入。

    POSIX 上 _hardened_inputs 直接返回原 inputs（无 environment 键），
    断言空字典恒真——本用例的真实约束面是 Windows 宿主。
    """
    tool = _make_tool()
    hardened = tool._hardened_inputs({"command": "python -c \"print('项目周报')\""})
    env = hardened.get("environment") or {}
    assert "PYTHONUTF8" not in env
    assert "PYTHONIOENCODING" not in env


def test_hardened_inputs_preserves_caller_env() -> None:
    """调用方显式传入 env（skill 凭证注入等）时原样透传，不补默认值。"""
    tool = _make_tool()
    explicit = {"command": "echo ok", "environment": {"FOO": "bar"}}
    hardened = tool._hardened_inputs(dict(explicit))
    assert hardened == explicit


def test_hardened_inputs_sandbox_mode_skips_hardening() -> None:
    """沙箱模式短路：宿主 PATH/编码不进沙箱环境（既有契约一并钉住）。"""
    tool = _make_tool()
    tool._operation = SimpleNamespace(mode=OperationMode.SANDBOX)
    inputs = {"command": "python -c \"print('项目周报')\""}
    assert tool._hardened_inputs(dict(inputs)) == inputs
