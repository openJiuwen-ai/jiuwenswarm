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
        # PowerShell `sl` 是 Set-Location 别名：沙箱内切换后相对路径仍应放行
        "sl sub; type ../inside.txt",
        # POSIX 虚拟路径（与 SDK 基类豁免一致）不承载用户数据
        "echo hi > /dev/null",
        "cmd 2>/dev/null",
        "cat /proc/cpuinfo",
        "head -c 16 /dev/urandom > key.bin",
        # 值 flag + 沙箱内命令串
        "powershell -NoProfile -Command \"Get-Content inside.txt\"",
        "powershell -EP Bypass -Command \"Get-Content inside.txt\"",
        # 尾随 token 但引号参数无越界路径
        "bash -c \"cat inside.txt\" sh",
        # 参数位置的 cd 不是目录切换（检视 SF-11234-05：echo cd / man cd
        # 曾被误判为 cd 命令而拒绝）
        "echo cd",
        "which cd",
        "man cd",
        "type cd",
        "grep cd Makefile",
        # 解释器 -c 内嵌代码不含父级组件时不误拒
        "python -c \"print(1)\"",
        "python -c \"sys.path.append('..')\"",
        # 启动器 / find -exec / awk 的正常写法不误拒
        "nice -n 5 cat inside.txt",
        "find . -name '*.txt' -exec cat {} +",
        "awk '{print $1}' inside.txt",
        # sl.py 只是普通可执行名，不是 cd；无路径参数时正常放行
        "sl.py --help",
        # 普通换行是命令分隔符，不是续行；引号里的文案不是待执行命令
        "echo a\necho b",
        "echo 'see ../docs for details'",
        "git commit -m 'fix ../docs link'",
        "grep -r 'cd ../' docs",
        # 续行拼接后仍在沙箱内
        "cat sub\\\n/nested.txt",
        # echo 的引号文本以 --- 开头且含 /，不是粘连选项的路径值
        'echo "--- sub/output.txt ---"',
    ],
)
def test_paths_inside_sandbox_are_allowed(sandbox: Path, command: str) -> None:
    assert _check(sandbox, command) is None


@pytest.mark.parametrize(
    "command",
    [
        # 跨平台语义（POSIX 上同样成立）的越界形态
        "type ../secret.txt",
        "cd .. && type secret.txt",
        "cd ..",
        "pushd ..",
        "echo pwned >> ../escaped.txt",
        "bash -lc \"cat ../secret.txt\"",
        # wrapper 不在段首（start 等前缀）同样要展开；内嵌串 cd 越界递归拒绝
        "start cmd /c \"cd .. && type secret.txt\"",
        "cmd.exe /d /s /c \"cd .. && type secret.txt\"",
        "(cmd /c \"cd .. && type secret.txt\")",
        # 编码命令无法静态解析，直接拒绝
        "powershell -EncodedCommand ZgBvAG8A",
        "pwsh -enc ZgBvAG8A",
        # PowerShell 参数前缀写法 -en 等价 -EncodedCommand
        "powershell -en ZgBvAG8A",
        "pwsh -en ZgBvAG8A",
        # 子命令 / 反引号内部也要校验
        "echo `cat ../secret.txt`",
        "type %UNKNOWN_DIR%\\secret.txt",
        "type ~/secret.txt",
        # cd - 回到已知的上一层目录后，后续越界读取仍要拦
        "cd sub && cd - && cat ../secret.txt",
        # PowerShell 反引号转义的三条形态依赖 Windows 的 \ 分隔符语义，
        # 已移入下方 Windows 门控列表（SF-11234-04 二轮残留）
        # 顶层反引号转义：字面形态把 .. 挂在不存在目录后放行，剥离语义
        # 下 ../ 越界——双语义任一越界即拒（检视 SF-11234-01）
        "Get-Content `../../../x",
        # cmd 批处理动态变量展开为运行时路径
        "type %~dp0..\\secret.txt",
        # 尾随 token 顶替 script 槽位（bash $0 / PS -Raw）
        "bash -c \"cat ../secret.txt\" sh",
        "bash -lc \"cat ../secret.txt\" sh",
        "powershell -Command \"Get-Content ../secret.txt\" -Raw",
        # 花括号组里的 cd（bash 不开子 shell，运行时 cd 生效）
        "cd sub && { cd .. ; } && type ../secret.txt",
        # 括号内 cd 的作用域平台语义不确定（POSIX 子 shell / cmd 分组）
        "(cd sub) && type ../secret.txt",
        # 赋值 + 裸变量引用（值是路径形态时按路径校验）
        "X=../secret.txt; cat $X",
        "cat ${NOPE:-../secret.txt}",
        # 列表外的 shell（dash/ksh/busybox）同样展开 wrapper
        "dash -c \"cat ../secret.txt\"",
        "ksh -c \"cat ../secret.txt\"",
        "busybox sh -c \"cat ../secret.txt\"",
        # 参数位置的 cd 不再让整段跳过校验：../secret.txt 仍被逐 token
        # 检出（检视 atomgit-2：cd. 曾是"关掉本段校验"的开关）
        "cat ../secret.txt cd.",
        # 管道/后台两侧在子 shell 执行：左侧 cd 不改变 ; 后命令的 cwd，
        # 不能借"进入子目录"让越界路径通过校验（检视 atomgit-3）
        "cd sub | cat ; cat ../secret.txt",
        # 解释器 -c/-e 内嵌代码里的字面量 ../ 静态可见（检视 SF-11234-02）
        "python -c \"open('../../../x')\"",
        "python3 -c \"open('../../../x')\"",
        "node -e \"fs.writeFileSync('../../../x','1')\"",
        "perl -e \"open('../../../x')\"",
        "ruby -e \"File.open('../../../x')\"",
        # eval/source 语义上是 shell 前缀，内嵌串照常递归校验
        "eval \"cat ../secret.txt\"",
        "source ../script.sh",
        # 目录命令前缀名（sl.py/cd.txt）是可执行名，不得当成 cd 跳过整段：
        # 否则 current 被移到伪目录后，后续 ../ 反而解析成沙箱内
        "sl.py ; cat ../secret.txt",
        "cd.txt ; cat ../secret.txt",
        # 启动器 / find -exec / awk system() 内的命令串同样递归校验
        "nice -n 5 sh -c \"cat ../secret.txt\"",
        "setsid sh -c \"cat ../secret.txt\"",
        "find . -exec sh -c \"cat ../secret.txt\" ;",
        "find . -exec sh -c \"cat ../secret.txt\" {} +",
        "awk 'BEGIN{system(\"cat ../secret.txt\")}'",
        # 续行在切段之前被 shell 拼回一条命令：cat .\ + 换行 + ./secret.txt
        # 执行时是 cat ../secret.txt（检视 CharlesWang2030 行级意见）
        "cat .\\\n./secret.txt",
        "cd .\\\n./ && cat secret.txt",
        # bash 的 $'...' / $"..." 引号前缀（ANSI-C 转义无法还原时直接拒绝）
        "cat $'../secret.txt'",
        "cat $\"../secret.txt\"",
        "cat $'\\x2e\\x2e/secret.txt'",
        # 赋值的值是命令串：不能按单个路径解析，要按 shell 分词递归校验
        "CMD='cat ../secret.txt'; $CMD",
        "CMD='cat ../secret.txt'; eval $CMD",
        "CMD='cat ../secret.txt'; sh -c \"$CMD\"",
        # 外层命令把引号参数当命令串执行，但不在 wrapper 前缀里
        "watch -n1 'cat ../secret.txt'",
        "su -c 'cat ../secret.txt'",
        "ssh localhost 'cat ../secret.txt'",
        "docker exec c sh -c 'cat ../secret.txt'",
        "git -c core.pager='cat ../secret.txt' log",
        "flock x 'cat ../secret.txt'",
        "xargs 'cat ../secret.txt'",
        "nohup 'cat ../secret.txt'",
    ],
)
def test_paths_outside_sandbox_are_rejected(
    sandbox: Path, command: str
) -> None:
    assert _check(sandbox, command) is not None


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows shell semantics: backslash separators, cmd escapes, "
    "%VAR% expansion and cmd position-argument wrappers "
    "(同仓 test_compat_link_junction.py 的门控先例)",
)
@pytest.mark.parametrize(
    "command",
    [
        # Windows 语义：\\ 是路径分隔符（POSIX 上是文件名字面量）
        "type ..\\secret.txt",
        "echo pwned > ..\\escaped.txt",
        "copy inside.txt ..\\copied.txt",
        "type ..\\..\\secret.txt",
        "powershell -Command \"Get-Content ..\\secret.txt\"",
        "start /b powershell -Command \"Get-Content ..\\secret.txt\"",
        "powershell -NoProfile -NonInteractive -Command \"Get-Content ..\\secret.txt\"",
        "powershell -ExecutionPolicy Bypass -Command \"Get-Content ..\\secret.txt\"",
        "echo pwned>..\\escaped.txt",
        "wc -l <..\\secret.txt",
        "for %f in (..\\secret.txt) do type %f",
        "echo (..\\secret.txt)",
        "type \"$(type ..\\secret.txt)\"",
        "type ~\\secret.txt",
        "type -o..\\escaped.txt",
        # cmd ^ 转义遮蔽相对路径（引号外 ^ 执行时被吃掉）
        "cd ^.. && type secret.txt",
        # cmd 的 ^ + 换行是续行，切段前要拼回一条命令
        "type .^\n./../secret.txt",
        "type .^.\\secret.txt",
        "type ^..\\secret.txt",
        "cd ^..",
        "echo pwned > ..^/escaped.txt",
        # PowerShell/cmd 位置参数命令串（不带 -Command//c）
        "powershell \"Get-Content ..\\secret.txt\"",
        "cmd \"type ..\\secret.txt\"",
        # launcher 带裸词参数（env X=1 / timeout 10）时 wrapper 仍要展开
        "env X=1 powershell -Command \"Get-Content ..\\secret.txt\"",
        "timeout 10 cmd /c \"type ..\\secret.txt\"",
        # 值-flag 链断裂与缩写（-ExecutionPolicy 与 -NoProfile 顺序无关）
        "powershell -ExecutionPolicy Bypass -NoProfile -Command "
        "\"Get-Content ..\\secret.txt\"",
        "powershell -NoProfile -ExecutionPolicy Bypass -Command "
        "\"Get-Content ..\\secret.txt\"",
        "powershell -EP Bypass -Command \"Get-Content ..\\secret.txt\"",
        "powershell -ExecutionPolicy:Bypass -Command \"Get-Content ..\\secret.txt\"",
        "powershell -comm \"Get-Content ..\\secret.txt\"",
        # 二轮检视 SF-11234-04 残留：--file=..\ 与反引号剥离形态在 POSIX 上
        # ..\secret.txt 无分隔符不越界，须按 Windows 语义门控
        "type --file=..\\secret.txt",
        "powershell -Command \"Get-Content `..\\secret.txt\"",
        "powershell -Command \"Get-Content .`.\\secret.txt\"",
        "powershell -Command \"Get-Content ..`\\secret.txt\"",
        # 目录命令前缀名后接 Windows 相对路径：sl.py/cd.txt 是可执行名，
        # 不是 cd，不得把 current 移到伪目录后放行 ..\secret.txt
        "sl.py ; type ..\\secret.txt",
        "cd.txt ; type ..\\secret.txt",
    ],
)
def test_paths_outside_sandbox_are_rejected_windows(
    sandbox: Path, command: str
) -> None:
    assert _check(sandbox, command) is not None


@pytest.mark.skipif(
    os.name != "nt",
    reason="cmd 的 cd./cd.\\sub 连写语义（POSIX 上这些不是目录命令）",
)
def test_cd_shorthand_is_still_treated_as_cd_windows(sandbox: Path) -> None:
    assert _check(sandbox, "cd. && type inside.txt") is None
    assert _check(sandbox, "cd.\\sub && type nested.txt") is None


def test_environment_variable_expansion_is_checked(
    sandbox: Path, tmp_path: Path
) -> None:
    env = {"JW88_DIR": str(tmp_path)}
    assert _check(sandbox, "type %JW88_DIR%\\secret.txt", env) is not None
    assert (
        _check(sandbox, "Get-Content $env:JW88_DIR\\secret.txt", env) is not None
    )
    assert _check(sandbox, "cat ${JW88_DIR}/secret.txt", env) is not None


@pytest.mark.skipif(
    os.name != "nt",
    reason="cmd/PowerShell 以 \\ 作为路径分隔符；POSIX 上 <sandbox>\\x 是"
    "沙箱同级的字面文件名，不能作为'沙箱内路径'断言",
)
def test_environment_variable_expansion_windows_inside(sandbox: Path) -> None:
    inside_env = {"JW88_DIR": str(sandbox)}
    assert _check(sandbox, "type %JW88_DIR%\\inside.txt", inside_env) is None
    assert (
        _check(sandbox, "Get-Content $env:JW88_DIR\\inside.txt", inside_env)
        is None
    )


def test_environment_variable_expansion_posix_equivalents(
    sandbox: Path, tmp_path: Path
) -> None:
    """POSIX 等价形态（/ 分隔符）跨平台成立：${VAR} 展开同源校验。"""
    env = {"JW88_DIR": str(tmp_path)}
    assert _check(sandbox, "cat ${JW88_DIR}/secret.txt", env) is not None

    inside_env = {"JW88_DIR": str(sandbox)}
    assert _check(sandbox, "cat ${JW88_DIR}/inside.txt", inside_env) is None


def test_option_attached_variable_paths_are_checked(
    sandbox: Path, tmp_path: Path
) -> None:
    """`-` 选项粘连的变量值必须展开后校验（检视 thesky58 行级意见）。"""
    outside = {"JW88_HOME": str(tmp_path)}
    assert _check(sandbox, "curl http://x -o$JW88_HOME/secret.txt", outside) is not None
    assert _check(sandbox, "gcc -I$JW88_HOME/inc a.c", outside) is not None
    assert _check(sandbox, "tar -C$JW88_HOME -xf a.tar", outside) is not None
    # 字面量绝对路径同样不能藏在选项里
    assert _check(sandbox, "cat -o/tmp/out.txt") is not None

    inside = {"JW88_HOME": str(sandbox)}
    assert _check(sandbox, "curl http://x -o$JW88_HOME/out.txt", inside) is None
    assert _check(sandbox, "gcc -I$JW88_HOME/inc a.c", inside) is None


def test_posix_escape_stripping_helper() -> None:
    """POSIX 分词期反斜杠剥离：单引号内保留，双引号内只剥特殊字符。"""
    strip = shell_sandbox_guard._strip_posix_escapes
    assert strip("cat ..\\/secret.txt") == "cat ../secret.txt"
    assert strip("cat \\.\\./secret.txt") == "cat ../secret.txt"
    assert strip("cat 'a\\b'") == "cat 'a\\b'"
    assert strip('cat "a\\$b"') == 'cat "a$b"'
    assert strip('cat "a\\qb"') == 'cat "a\\qb"'


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX 上反斜杠是分词期转义（Windows 上 \\ 是路径分隔符）",
)
def test_posix_backslash_escapes_are_normalized(sandbox: Path) -> None:
    # bash 执行时 cat ..\/secret.txt 就是 cat ../secret.txt
    assert _check(sandbox, "cat ..\\/secret.txt") is not None
    assert _check(sandbox, "cat \\.\\./secret.txt") is not None
    assert _check(sandbox, "cat .\\/inside.txt") is None


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX 会吃掉 \\、%VAR%/$env: 也不展开，需按 Windows 语义复核",
)
def test_posix_keeps_windows_style_paths_fail_closed(
    sandbox: Path, tmp_path: Path
) -> None:
    # POSIX 分词后这两条会退化成不含分隔符的文件名；保留原始反斜杠按
    # Windows 语义复核，任一语义越界即拒
    env = {"JW88_DIR": str(tmp_path)}
    assert _check(sandbox, "type %UNKNOWN_DIR%\\secret.txt", env) is not None
    assert (
        _check(sandbox, "Get-Content $env:JW88_DIR\\secret.txt", env) is not None
    )


def test_cd_dash_uses_tracked_previous_directory(sandbox: Path) -> None:
    # 先 cd 再 cd - 时 OLDPWD 可静态确定（test_native_path_alignment 的
    # ``cd ../logs ... && cd -`` 依赖该行为，不能整体拒绝）
    assert _check(sandbox, "cd sub && cd - && cat nested.txt") is None
    # 没有先做过 cd 时 OLDPWD 未知，仍 fail-closed
    assert _check(sandbox, "cd - && cat secret.txt") is not None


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


def test_virtual_path_with_parent_escape_is_rejected(sandbox: Path) -> None:
    # /dev 前缀 + 父级逃逸不享受虚拟路径豁免
    assert _check(sandbox, "cat /dev/../etc/passwd") is not None


@pytest.mark.skipif(
    os.name != "nt",
    reason="cmd 的 %VAR% 展开与 type 内建是 Windows shell 语义",
)
def test_explicit_environment_override_is_visible_to_check(tmp_path: Path) -> None:
    """execute_cmd(environment=...) 的覆盖必须对静态校验可见。"""
    from openjiuwen.core.sys_operation import (
        LocalWorkConfig,
        OperationMode,
        SysOperation,
        SysOperationCard,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    install_local_shell_sandbox_guard()
    card = SysOperationCard(
        id="jw88_guard_env_test",
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(
            shell_allowlist=None,
            sandbox_root=[str(workspace)],
            restrict_to_sandbox=True,
        ),
    )
    shell = SysOperation(card).shell()

    escaped = asyncio.run(
        shell.execute_cmd(
            "type %JW_TGT%",
            cwd=str(workspace),
            environment={"JW_TGT": "..\secret.txt"},
        )
    )
    assert escaped.code != 0
    assert "Access denied" in (escaped.message or "")

    inside = asyncio.run(
        shell.execute_cmd(
            "type %JW_TGT%",
            cwd=str(workspace),
            environment={"JW_TGT": "inside.txt"},
        )
    )
    assert inside.code == 0


async def _drain_stream(shell, command: str, cwd: str, environment: dict[str, str]):
    chunks: list[str] = []
    async for chunk in shell.execute_cmd_stream(
        command, cwd=cwd, environment=environment
    ):
        chunks.append(
            chunk if isinstance(chunk, str) else getattr(chunk, "text", str(chunk))
        )
    return "".join(chunks)


@pytest.mark.skipif(
    os.name != "nt",
    reason="cmd 的 %VAR% 展开与 type 内建是 Windows shell 语义",
)
def test_stream_environment_override_is_visible_to_check(tmp_path: Path) -> None:
    """execute_cmd_stream(environment=...) 的覆盖同样必须对静态校验可见。"""
    from openjiuwen.core.sys_operation import (
        LocalWorkConfig,
        OperationMode,
        SysOperation,
        SysOperationCard,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    install_local_shell_sandbox_guard()
    card = SysOperationCard(
        id="jw88_guard_env_stream_test",
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(
            shell_allowlist=None,
            sandbox_root=[str(workspace)],
            restrict_to_sandbox=True,
        ),
    )
    shell = SysOperation(card).shell()

    async def _run(environment: dict[str, str]) -> str:
        try:
            return await _drain_stream(
                shell, "type %JW_TGT%", str(workspace), environment
            )
        except Exception as exc:  # 校验拒绝时按 SDK 形态抛出/返回错误
            return str(exc)

    escaped = asyncio.run(_run({"JW_TGT": "..\secret.txt"}))
    assert "Access denied" in escaped, escaped
    # 拒绝消息会回显路径，真正的校验是命令未被执行、文件内容未泄出
    assert "JW88" not in escaped and "code=0" not in escaped, escaped

    inside = asyncio.run(_run({"JW_TGT": "inside.txt"}))
    # 沙箱内无该文件是正常的（我们没建 inside.txt），关键是未被 Access denied
    assert "Access denied" not in inside, inside


def test_local_card_factory_installs_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务端 LOCAL 卡构造入口必须安装加固 shell，不依赖模块导入顺序。"""
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder

    calls: list[str] = []
    monkeypatch.setattr(
        sysop_builder,
        "install_local_shell_sandbox_guard",
        lambda: calls.append("install"),
    )
    card = sysop_builder.create_local_sysop_card()
    assert card is not None
    assert calls == ["install"]
