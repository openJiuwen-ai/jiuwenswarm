"""Compatibility checks for the Core shell path interface.

P3-2 起证据通道直连 ``openjiuwen.harness.security.shell_path_context``（core
rail 的 ``_native_access_binding`` 只消费该 ContextVar），桥接不再有旧 SDK
（``permission_engine.shell_path_context``）回退分支；本文件锁定新契约：
core 模块缺失/依赖损坏必须显式失败，core 入口缺失不可静默降级。
"""

import builtins
import runpy
from contextlib import nullcontext

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions import shell_path_context as bridge

_CORE_MODULE = "openjiuwen.harness.security.shell_path_context"


@pytest.mark.parametrize("missing_module", [_CORE_MODULE, "missing_internal_dependency"])
def test_bridge_import_fails_loudly_without_core(monkeypatch, missing_module):
    """core 模块缺失或其内部依赖损坏时，桥接必须失败而不是产出空证据。"""
    real_import = builtins.__import__

    def import_module(name, *args, **kwargs):
        if name == _CORE_MODULE:
            raise ModuleNotFoundError(name=missing_module)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_module)
    with pytest.raises(ModuleNotFoundError) as error:
        runpy.run_path(bridge.__file__)
    assert error.value.name == missing_module


def test_bridge_binds_the_core_entry_points():
    """桥接两个入口必须来自 core 同一实现，不允许宿主另起判定管线。"""
    from openjiuwen.harness.security import shell_path_context as core

    assert bridge._core_shell_path_call is core.shell_path_call
    assert bridge._core_current_shell_paths is core.current_shell_path_analysis


def test_present_core_cannot_yield_an_empty_scope(monkeypatch):
    monkeypatch.setattr(bridge, "_core_shell_path_call", nullcontext)
    with pytest.raises(RuntimeError, match="does not provide bind"):
        with bridge.shell_path_call():
            pytest.fail("broken scope was accepted")
