# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JW-88: 代码模式 shell 沙箱对相对路径 / 命令内 cd / 变量展开的校验。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from jiuwenswarm.common import shell_sandbox_guard
from jiuwenswarm.common.shell_sandbox_guard import (
    check_command_paths,
    install_local_shell_sandbox_guard,
)


@pytest.fixture()
def sandbox(tmp_path: Path):
    workspace = tmp_path / "workspace"
    (workspace / "sub").mkdir(parents=True)
    (workspace / "inside.txt").write_text("inside", encoding="utf-8")
    (workspace / "sub" / "nested.txt").write_text("nested", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    return workspace.resolve()


def _check(sandbox: Path, command: str, env: dict[str, str] | None = None):
    return check_command_paths(command, sandbox, [sandbox], env=env or {})


@pytest.mark.parametrize(
    "command",
    [
        "type inside.txt",
        "type sub\\nested.txt",
        "dir",
        "git status",
        "cd sub && type nested.txt",
        "cd sub; cd .. && type inside.txt",
        "echo hello > out.txt",
        "echo hello>out.txt",
        "type <inside.txt",
        "echo (inside.txt)",
        "for %f in (inside.txt) do type %f",
        "for f in *.txt; do cat $f; done",
        # 裸变量无法静态求值时按不透明值放行（$HOME/%TEMP% 若已知且指向
        # 沙箱外仍会被拒绝——那是真实的越界访问）
        "echo $JW88_UNSET_HOME",
        "echo $RANDOM",
        "echo %DATE%",
        "echo %UNKNOWN_SCALAR%",
        "type $UNKNOWN_PATH",
        "cat bash -c notes.txt",
        "echo %PWD%",
        "cmd /c dir",
        "npm run build",
        "echo $(date)",
        "openssl enc -aes-256-cbc",
        # ^ 只在引号外被 cmd 吃掉：沙箱内文件名带 ^ 时仍应放行
        "type in^side.txt",
        # PowerShell 字面反引号（单引号串 / `` 双写）不应误拒
        "powershell -Command 'echo `hi`'",
        "powershell -Command \"echo ``hi``\"",
        "bash -c \"echo `date`\"",
        # launcher 后裸词参数不是路径，无 wrapper 时正常放行
        "timeout 10 npm run build",
        "env X=1 npm run build",
    ],
)
def test_paths_inside_sandbox_are_allowed(sandbox: Path, command: str) -> None:
    assert _check(sandbox, command) is None


@pytest.mark.parametrize(
    "command",
    [
        "type ..\\secret.txt",
        "type ../secret.txt",
        "cd .. && type secret.txt",
        "cd ..",
        "pushd ..",
        "echo pwned > ..\\escaped.txt",
        "echo pwned >> ../escaped.txt",
        "copy inside.txt ..\\copied.txt",
        "type ..\\..\\secret.txt",
        "powershell -Command \"Get-Content ..\\secret.txt\"",
        "cmd /c \"cd .. && type secret.txt\"",
        "bash -lc \"cat ../secret.txt\"",
        # wrapper 不在段首（start/& 等前缀）同样要展开
        "start cmd /c \"cd .. && type secret.txt\"",
        "start /b powershell -Command \"Get-Content ..\\secret.txt\"",
        "powershell -NoProfile -NonInteractive -Command \"Get-Content ..\\secret.txt\"",
        "powershell -ExecutionPolicy Bypass -Command \"Get-Content ..\\secret.txt\"",
        "cmd.exe /d /s /c \"cd .. && type secret.txt\"",
        "(cmd /c \"cd .. && type secret.txt\")",
        # 编码命令无法静态解析，直接拒绝
        "powershell -EncodedCommand ZgBvAG8A",
        "pwsh -enc ZgBvAG8A",
        # PowerShell 参数前缀写法 -en 等价 -EncodedCommand
        "powershell -en ZgBvAG8A",
        "pwsh -en ZgBvAG8A",
        # 粘连重定向 / 括号不是分隔符时也要能切出目标
        "echo pwned>..\\escaped.txt",
        "wc -l <..\\secret.txt",
        "for %f in (..\\secret.txt) do type %f",
        "echo (..\\secret.txt)",
        # 子命令 / 反引号内部也要校验
        "type \"$(type ..\\secret.txt)\"",
        "echo `cat ../secret.txt`",
        "type ~\\secret.txt",
        "type --file=..\\secret.txt",
        "type -o..\\escaped.txt",
        "type %UNKNOWN_DIR%\\secret.txt",
        "type ~/secret.txt",
        # cmd ^ 转义遮蔽相对路径（引号外 ^ 执行时被吃掉）
        "cd ^.. && type secret.txt",
        "type .^.\\secret.txt",
        "type ^..\\secret.txt",
        "cd ^..",
        "echo pwned > ..^/escaped.txt",
        # PowerShell/cmd 位置参数命令串（不带 -Command//c）
        "powershell \"Get-Content ..\\secret.txt\"",
        "cmd \"type ..\\secret.txt\"",
        # PowerShell 反引号转义遮蔽相对路径
        "powershell -Command \"Get-Content `..\\secret.txt\"",
        "powershell -Command \"Get-Content .`.\\secret.txt\"",
        "powershell -Command \"Get-Content ..`\\secret.txt\"",
        # cmd 批处理动态变量展开为运行时路径
        "type %~dp0..\\secret.txt",
        # launcher 带裸词参数（env X=1 / timeout 10）时 wrapper 仍要展开
        "env X=1 powershell -Command \"Get-Content ..\\secret.txt\"",
        "timeout 10 cmd /c \"type ..\\secret.txt\"",
    ],
)
def test_paths_outside_sandbox_are_rejected(
    sandbox: Path, command: str
) -> None:
    assert _check(sandbox, command) is not None


def test_environment_variable_expansion_is_checked(
    sandbox: Path, tmp_path: Path
) -> None:
    env = {"JW88_DIR": str(tmp_path)}
    assert _check(sandbox, "type %JW88_DIR%\\secret.txt", env) is not None
    assert (
        _check(sandbox, "Get-Content $env:JW88_DIR\\secret.txt", env) is not None
    )
    assert _check(sandbox, "cat ${JW88_DIR}/secret.txt", env) is not None

    inside_env = {"JW88_DIR": str(sandbox)}
    assert _check(sandbox, "type %JW88_DIR%\\inside.txt", inside_env) is None


def test_bare_cd_makes_relative_paths_unverifiable(sandbox: Path) -> None:
    # bash 裸 cd 会回到 HOME；无法确定落点时必须拒绝后续相对访问
    assert _check(sandbox, "cd && type secret.txt") is not None
    assert _check(sandbox, "popd && type secret.txt") is not None


def test_prefix_collision_is_not_treated_as_cd(sandbox: Path) -> None:
    # "cdrom" 不是 cd；不能因为前缀误判为目录切换
    assert _check(sandbox, "cdrom --help") is None


def test_registered_operation_denies_relative_escape(tmp_path: Path) -> None:
    """真实 SysOperation：注册加固 shell 后，相对路径越界被拒绝。"""
    from openjiuwen.core.sys_operation import (
        LocalWorkConfig,
        OperationMode,
        SysOperation,
        SysOperationCard,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "inside.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    install_local_shell_sandbox_guard()
    card = SysOperationCard(
        id="jw88_guard_test",
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(
            shell_allowlist=None,
            sandbox_root=[str(workspace)],
            restrict_to_sandbox=True,
        ),
    )
    shell = SysOperation(card).shell()
    assert type(shell).__name__ == "HardenedLocalShellOperation"

    read_cmd = "type" if os.name == "nt" else "cat"
    escaped = asyncio.run(
        shell.execute_cmd(f"{read_cmd} ..{os.sep}secret.txt", cwd=str(workspace))
    )
    assert escaped.code != 0
    assert "Access denied" in (escaped.message or "")

    inside = asyncio.run(
        shell.execute_cmd(f"{read_cmd} inside.txt", cwd=str(workspace))
    )
    assert inside.code == 0
    assert "inside" in (inside.data.stdout or "")


def test_non_sandbox_operation_is_unaffected(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation import (
        LocalWorkConfig,
        OperationMode,
        SysOperation,
        SysOperationCard,
    )

    install_local_shell_sandbox_guard()
    card = SysOperationCard(
        id="jw88_guard_nosandbox",
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(shell_allowlist=None, restrict_to_sandbox=False),
    )
    shell = SysOperation(card).shell()
    assert type(shell).__name__ == "HardenedLocalShellOperation"
    assert shell._get_sandbox_roots() is None


def test_install_is_idempotent() -> None:
    install_local_shell_sandbox_guard()
    first = shell_sandbox_guard._INSTALLED
    install_local_shell_sandbox_guard()
    assert first is True
    assert shell_sandbox_guard._INSTALLED is True
