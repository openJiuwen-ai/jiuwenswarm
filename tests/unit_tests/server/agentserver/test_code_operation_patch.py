# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""code_operation_patch: 冻结环境 code 工具 Python 解释器误路由修复。

apply 会真改 openjiuwen CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT 类属性，
涉及该类属性的用例用 try/finally 深拷贝恢复，并重置模块级幂等守卫。
"""

import copy
import sys

import pytest

from jiuwenswarm.server.runtime import code_operation_patch as sut


@pytest.fixture
def reset_guard(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sut, "_PATCH_APPLIED", False)
    return sut


@pytest.fixture
def python_lang_config():
    """保存/恢复 CodeOperation 的 python 语言配置（apply 直接改类属性）。"""
    from openjiuwen.core.sys_operation.local.code_operation import CodeOperation

    original = copy.deepcopy(CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT)
    yield CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT
    CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT.clear()
    CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT.update(original)


def test_resolve_non_frozen_returns_none(reset_guard, monkeypatch: pytest.MonkeyPatch) -> None:
    """非冻结环境 sys.executable 就是真解释器，无需替换。"""
    monkeypatch.delenv("JIUWENSWARM_CODE_PYTHON", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    # 用例所在进程本身可能带 frozen 属性（不会），显式 False 保证语义
    assert reset_guard.resolve_python_executable() is None


def test_resolve_explicit_env_wins(reset_guard, monkeypatch: pytest.MonkeyPatch) -> None:
    """JIUWENSWARM_CODE_PYTHON 有效时优先使用。"""
    monkeypatch.setenv("JIUWENSWARM_CODE_PYTHON", sys.executable)
    assert reset_guard.resolve_python_executable() == sys.executable


def test_resolve_explicit_env_invalid_falls_back(reset_guard, monkeypatch: pytest.MonkeyPatch) -> None:
    """显式路径不可用时回落自动解析（非冻结 → None）。"""
    monkeypatch.setenv("JIUWENSWARM_CODE_PYTHON", "Z:/definitely/missing/python.exe")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert reset_guard.resolve_python_executable() is None


def test_resolve_frozen_uses_path_candidate(reset_guard, monkeypatch: pytest.MonkeyPatch) -> None:
    """冻结环境从 PATH 找 python3/python，跳过 .bat/.cmd shim。"""
    monkeypatch.delenv("JIUWENSWARM_CODE_PYTHON", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.code_operation_patch.shutil.which",
        lambda name: {"python3": None, "python": "C:/rt/python.cmd"}.get(name),
    )
    # 唯一候选是 .cmd shim：跳过 → None
    assert reset_guard.resolve_python_executable() is None

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.code_operation_patch.shutil.which",
        lambda name: {"python3": None, "python": "C:/rt/python.exe"}.get(name),
    )
    assert reset_guard.resolve_python_executable() == "C:/rt/python.exe"


def test_resolve_frozen_without_candidate_warns(
    reset_guard, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """冻结环境找不到候选：保持 sys.executable 并告警（不抛错）。"""
    monkeypatch.delenv("JIUWENSWARM_CODE_PYTHON", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.code_operation_patch.shutil.which", lambda name: None
    )
    with caplog.at_level("WARNING", logger="jiuwenswarm.code_operation_patch"):
        assert reset_guard.resolve_python_executable() is None
    assert any("未在 PATH 找到" in rec.message for rec in caplog.records)


def test_apply_replaces_python_config(
    reset_guard, python_lang_config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """apply 后 python 执行命令替换为解析出的真实解释器。"""
    monkeypatch.delenv("JIUWENSWARM_CODE_PYTHON", raising=False)
    monkeypatch.setattr(
        reset_guard, "resolve_python_executable", lambda: "C:/rt/python3.exe"
    )
    reset_guard.apply_code_operation_patch()

    cli = python_lang_config["python"]["exec_cli"]("print(1)")
    assert cli == ["C:/rt/python3.exe", "-u", "-c", "print(1)"]
    assert python_lang_config["python"]["exec_file"]("a.py") == ["C:/rt/python3.exe", "-u", "a.py"]


def test_apply_noop_when_no_better_candidate(
    reset_guard, python_lang_config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非冻结（resolve 返回 None）：配置保持 stock，幂等守卫仍置位。"""
    from openjiuwen.core.sys_operation.local.code_operation import CodeOperation

    stock_cli = python_lang_config["python"]["exec_cli"]
    monkeypatch.setattr(reset_guard, "resolve_python_executable", lambda: None)
    reset_guard.apply_code_operation_patch()

    assert python_lang_config["python"]["exec_cli"] is stock_cli
    assert reset_guard._PATCH_APPLIED is True


def test_apply_is_idempotent(
    reset_guard, python_lang_config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二次 apply 不重复执行（守卫短路，即使 resolve 返回值变了也不生效）。"""
    monkeypatch.setattr(reset_guard, "resolve_python_executable", lambda: "C:/rt/python3.exe")
    reset_guard.apply_code_operation_patch()
    cli_after_first = python_lang_config["python"]["exec_cli"]("x")

    monkeypatch.setattr(reset_guard, "resolve_python_executable", lambda: "D:/other/python.exe")
    reset_guard.apply_code_operation_patch()
    assert python_lang_config["python"]["exec_cli"]("x") == cli_after_first
