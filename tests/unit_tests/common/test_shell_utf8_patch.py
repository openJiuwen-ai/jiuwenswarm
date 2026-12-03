# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""shell_utf8_patch: bash/sh 强制双端 UTF-8（中文 Windows LANG=C.GBK 乱码修复）。

补丁直接改 openjiuwen ShellOperation 类属性。测试用「先把 stock 方法替换成
spy 再 apply」的方式让包装闭包捕获 spy，从而断言注入行为；monkeypatch
teardown 自动把类属性恢复为 stock，不污染同进程其他用例。
"""

import locale
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import shell_utf8_patch as sut

from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation


def _fake_os(name: str) -> SimpleNamespace:
    """只模拟补丁模块读到的 os.name，不动全局 os（pathlib 等按真实平台工作）。"""
    return SimpleNamespace(name=name)


@pytest.fixture
def patched_module(monkeypatch: pytest.MonkeyPatch):
    """重置幂等守卫，让每个用例都能重新 apply；类属性由 monkeypatch 恢复。"""
    monkeypatch.setattr(sut, "_PATCHED", False)
    monkeypatch.setattr(
        ShellOperation, sut._DETECT_ATTR, getattr(ShellOperation, sut._DETECT_ATTR)
    )
    return sut


def test_apply_is_idempotent(patched_module) -> None:
    patched_module.apply_shell_utf8_patch()
    wrapped = ShellOperation.execute_cmd
    patched_module.apply_shell_utf8_patch()
    assert ShellOperation.execute_cmd is wrapped


def test_detect_encoding_honors_force_flag(patched_module) -> None:
    """force flag 置位时 _detect_shell_encoding 返回 utf-8，复位后回落系统编码。"""
    patched_module.apply_shell_utf8_patch()
    detect = getattr(ShellOperation, sut._DETECT_ATTR)
    token = patched_module._FORCE_UTF8.set(True)
    try:
        assert detect() == "utf-8"
    finally:
        patched_module._FORCE_UTF8.reset(token)
    assert detect() == (locale.getpreferredencoding(False) or "utf-8")


def test_is_bash_or_sh_detection(patched_module) -> None:
    """注入决策面：bash/sh/auto+posix 命中，cmd/powershell 不命中。"""
    assert patched_module._is_bash_or_sh("cat <<'EOF'\n中文\nEOF", "bash") is True
    assert patched_module._is_bash_or_sh("cat <<'EOF'\n中文\nEOF", "sh") is True
    assert patched_module._is_bash_or_sh("for i in 1 2 3; do echo $i; done", "auto") is True
    assert patched_module._is_bash_or_sh("echo hello", "cmd") is False
    assert patched_module._is_bash_or_sh("Get-ChildItem", "powershell") is False


async def test_execute_cmd_bash_injects_utf8(patched_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """bash 调用被注入 LANG=C.UTF-8 + encoding=utf-8，stock 调用期间 flag 置位。"""
    monkeypatch.setattr(sut, "os", _fake_os("nt"))
    captured: dict = {}

    async def spy(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        captured["environment"] = environment
        captured["options"] = options
        captured["force_flag"] = patched_module._FORCE_UTF8.get()
        return None

    monkeypatch.setattr(ShellOperation, "execute_cmd", spy)
    patched_module.apply_shell_utf8_patch()

    await ShellOperation.execute_cmd(None, "cat <<'EOF'\n中文\nEOF", shell_type="bash")
    assert captured["environment"] == {"LANG": "C.UTF-8"}
    assert captured["options"]["encoding"] == "utf-8"
    assert captured["force_flag"] is True


async def test_execute_cmd_cmd_keeps_stock(patched_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """cmd 调用保持 stock 行为：不注入 LANG、不改 encoding、flag 不置位，且调用方 environment 原样透传。"""
    monkeypatch.setattr(sut, "os", _fake_os("nt"))
    captured: dict = {}

    async def spy(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        captured["environment"] = environment
        captured["options"] = options
        captured["force_flag"] = patched_module._FORCE_UTF8.get()
        return None

    monkeypatch.setattr(ShellOperation, "execute_cmd", spy)
    patched_module.apply_shell_utf8_patch()

    await ShellOperation.execute_cmd(
        None, "echo hello", shell_type="cmd", environment={"MY_VAR": "1"}
    )
    assert captured["environment"] == {"MY_VAR": "1"}
    assert captured["options"] is None
    assert captured["force_flag"] is False


async def test_non_nt_passes_caller_args_through(patched_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """非注入路径必须原样透传调用方 environment/options。

    回归守护（CI 实锤）：jiuwenmate bash_runtime 两条用例在流水线上红——
    旧包装器在非注入路径返回 None，把调用方经 environment 传入的
    JIUWENMATE_OUTPUT_DIR 静默丢掉，子进程 KeyError。
    """
    monkeypatch.setattr(sut, "os", _fake_os("posix"))
    captured: dict = {}

    async def spy(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        captured["environment"] = environment
        captured["options"] = options
        captured["force_flag"] = patched_module._FORCE_UTF8.get()
        return None

    monkeypatch.setattr(ShellOperation, "execute_cmd", spy)
    patched_module.apply_shell_utf8_patch()

    await ShellOperation.execute_cmd(
        None, "echo hi", shell_type="bash",
        environment={"MY_VAR": "1"}, options={"encoding": "gbk"},
    )
    assert captured["environment"] == {"MY_VAR": "1"}
    assert captured["options"] == {"encoding": "gbk"}
    assert captured["force_flag"] is False


async def test_execute_cmd_stream_bash_injects_utf8(patched_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """stream 版同样注入（async generator 透传）。"""
    monkeypatch.setattr(sut, "os", _fake_os("nt"))
    captured: dict = {}

    async def spy(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        captured["environment"] = environment
        captured["options"] = options
        captured["force_flag"] = patched_module._FORCE_UTF8.get()
        yield "chunk"

    monkeypatch.setattr(ShellOperation, "execute_cmd_stream", spy)
    patched_module.apply_shell_utf8_patch()

    chunks = [chunk async for chunk in ShellOperation.execute_cmd_stream(None, "ls", shell_type="bash")]
    assert chunks == ["chunk"]
    assert captured["environment"] == {"LANG": "C.UTF-8"}
    assert captured["options"]["encoding"] == "utf-8"
    assert captured["force_flag"] is True


async def test_execute_cmd_existing_env_preserved(patched_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """调用方自带 environment 时合并而非覆盖（LANG 追加写入）。"""
    monkeypatch.setattr(sut, "os", _fake_os("nt"))
    captured: dict = {}

    async def spy(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        captured["environment"] = environment
        return None

    monkeypatch.setattr(ShellOperation, "execute_cmd", spy)
    patched_module.apply_shell_utf8_patch()

    await ShellOperation.execute_cmd(
        None, "ls", shell_type="bash", environment={"MY_VAR": "1"}
    )
    assert captured["environment"] == {"MY_VAR": "1", "LANG": "C.UTF-8"}
