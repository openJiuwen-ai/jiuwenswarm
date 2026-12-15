# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""代码模式本地 shell 沙箱硬化（restrict_to_sandbox）。

openjiuwen 的本地 shell 沙箱只校验两件事：调用方传入的 ``cwd`` 在沙箱根内，
以及命令串里**字面量绝对路径**在沙箱根内。相对路径（``..\\secret.txt``）、
命令内改变目录（``cd .. && type secret.txt``）、环境变量展开
（``%VAR%`` / ``$env:VAR`` / ``$VAR``）和 ``~`` 都不解析，命令原样交给
shell 执行——代码模式声称的工作目录隔离因此可被绕过，能读写工作区外任意
文件。同产品的 ``FsOperation`` 会先把相对路径按 cwd 解析再判定沙箱，说明
这是 shell 校验的遗漏。

本模块通过 openjiuwen 的 ``OperationRegistry`` 扩展点，为 LOCAL 模式注册
一个加固后的 shell operation：在原有绝对路径校验之外，按命令执行时的
cwd 解析相对路径/``~``/变量展开结果，并跟踪同一命令串内的
``cd``/``Set-Location``/``pushd``。只对 ``restrict_to_sandbox=True`` 的
SysOperation 生效，非沙箱模式行为不变。

这是一层静态文本校验（兜底），长期方案仍是 OS 级隔离（Windows Job/
AppContainer、POSIX namespace/chroot）。
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
from pathlib import Path

from openjiuwen.core.sys_operation.base import OperationMode
from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation
from openjiuwen.core.sys_operation.registry import OperationRegistry

logger = logging.getLogger(__name__)

_INSTALLED = False

# 同一命令串内的目录切换命令（Windows cmd / PowerShell / POSIX）
_CD_COMMANDS = re.compile(
    r"(?i)^(cd|chdir|pushd|popd|set-location|sl)(?P<inline>.*)$"
)
# cmd 的目录命令连写只接受路径形态：cd.、cd..、cd\、cd..\sub 合法；
# cd.py / sl.txt / pushd.exe 是可执行名，不是目录切换。否则
# ``sl.py ; cat ../secret.txt`` 会被误当成 ``cd .py``：整段被跳过，且
# current 被移到 ``<cwd>/.py``，后续 ../ 反而解析成沙箱内而放行。
_CD_INLINE_PATH = re.compile(r"(?:\.{1,2}(?:[\\/].*)?|[\\/].*)?")


def _is_cd_inline_path(inline: str) -> bool:
    return _CD_INLINE_PATH.fullmatch(inline) is not None


_LAUNCHER = (
    r"(?:start(?:\.exe)?|call|xargs|env|timeout|nohup|sudo|exec|command|"
    r"nice|ionice|stdbuf|setsid|time)"
)
# 解释器家族：-c/-e/--script 的内嵌代码不是 shell 命令，走独立的父级组件
# 检查（不做 check_command_paths 递归）；eval/source 语义上是 shell 前缀，
# 内嵌串照常递归校验。
_INTERPRETER_SHELL_PREFIXES = (
    "python",
    "node",
    "perl",
    "ruby",
    "php",
    # awk 的 system()/popen() 与管道可执行外部命令，其程序串属于内嵌代码；
    # 与解释器 -c/-e 同等对待，含父级组件即拒
    "awk",
    "gawk",
    "mawk",
)
_WRAPPER_SHELL = (
    r"(?P<shell>powershell(?:\.exe)?|pwsh(?:\.exe)?|cmd(?:\.exe)?|"
    r"bash(?:\.exe)?|sh(?:\.exe)?|zsh|dash(?:\.exe)?|ksh(?:\.exe)?|"
    r"tcsh(?:\.exe)?|csh(?:\.exe)?|fish(?:\.exe)?|busybox(?:\.exe)?|"
    r"python(?:3(?:\.\d+)?(?:\.exe)?|2)?|python\d(?:\.\d+)?(?:\.exe)?|"
    r"node(?:\.exe)?|perl(?:\.exe)?|ruby(?:\.exe)?|php(?:\.exe)?|"
    r"awk(?:\.exe)?|gawk(?:\.exe)?|mawk(?:\.exe)?|"
    r"eval|source)"
)
# wrapper 命中后，该段的 /X 短旗标按 flag 处理（不再按 POSIX 根路径校验）：
# cmd 族（cmd /c、cmd /d /s /c）在 POSIX 上也用 /X 形态
_SEGMENT_CMD_FLAG_SHELL_PREFIXES = ("cmd",)
_WRAPPER_SCRIPT = re.compile(
    rf"""(?isx)
    ^\s*
    ["']?(?:[^\s"'\\/]+[\\/])*          # wrapper 前的目录部分
    (?:
        {_LAUNCHER}
        (?:\s+(?:"[^"]*"|'[^']*'|\S+))*
        \s+
    )?
    ["']?{_WRAPPER_SHELL}["']?
    # 参数/标志（含 -Command/-c//c）；PowerShell/cmd 位置参数命令串
    # （`powershell "Get-Content ..\x"`、`cmd "type ..\x"`，不带
    # -Command//c）同样作为内嵌脚本递归校验。
    (?P<args>(?:\s+(?:"[^"]*"|'[^']*'|/\S+|-\S+))*)
    \s+(?P<script>.+)$
    """
)
# PowerShell 参数允许无歧义前缀：-EncodedCommand 可写成 -en/-enc/...（-e 与
# -ExecutionPolicy 歧义，PowerShell 不接受）。flag 可被引号包裹或带 :/= 粘连值。
_PS_ENCODED_COMMAND = re.compile(
    r"""(?ix)(?:powershell|pwsh)(?:\.exe)?
    [^\r\n]*?\s["']?                               # flag 前可带引号
    (?:-|/)                                         # flag 引导符（/ 别名）
    (?:en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|
       encodedcomm|encodedcomma|encodedcomman|encodedcommand)
    ["']?                                           # flag 后可带引号
    (?=[\s:=]|$)"""
)
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")
_BACKTICK_SUBSTITUTION = re.compile(r"`([^`]*)`")
_REDIRECTION_PREFIX = re.compile(r"^[0-9&]?>>?")
_WINDOWS_SHORT_FLAG = re.compile(r"/[A-Za-z][\w-]*")
# bash/POSIX 赋值（`X=../x`、`set X=..`）：赋值形态 token，值是路径时按路径校验
_ASSIGNMENT_TOKEN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
# bash 带默认值的参数展开 `${VAR:-word}`/`${VAR:=word}` 等
_BASH_DEFAULT_EXPANSION = re.compile(r"\$\{(\w+):[-+?](.*?)\}", re.DOTALL)

_CMD_ENV = re.compile(r"%([^%]+)%")
# cmd 批处理动态变量（%~dp0 等）与 for 引用（%f）：交互命令行里不展开、
# 批处理里展开为运行时值，静态无法求值
_CMD_DYNAMIC_ENV = re.compile(r"%~[^%\s]+%?")
_PS_ENV = re.compile(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_BASH_BRACE_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_BASH_ENV = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_VAR_ONLY = re.compile(
    r"^(?:%[^%]+%|\$env:[A-Za-z_][A-Za-z0-9_]*"
    r"|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)$",
    re.IGNORECASE,
)
_DRIVE_ABSOLUTE = re.compile(r"[A-Za-z]:[\\/]")
# bash 的 $'...'（ANSI-C）与 $"..."（本地化）引号前缀：里面若含反斜杠
# 转义（$'\x2e\x2e/'），静态无法还原其求值结果，必须 fail-closed
_ANSI_C_ESCAPE_QUOTING = re.compile(
    r"\$'[^']*\\[^']*'" + r'|\$"[^"]*\\[^"]*"'
)
# 引号里可能是"待执行命令串"的段：外层命令把引号参数当脚本/子命令执行
_QUOTED_COMMAND_SINKS = frozenset(
    {
        "sh", "bash", "zsh", "dash", "ksh", "fish", "busybox", "cmd",
        "powershell", "pwsh", "eval", "source", ".", "xargs", "watch",
        "su", "doas", "ssh", "docker", "podman", "flock", "parallel",
        "script", "chroot", "nsenter", "runuser", "git", "make", "cmake",
        "ninja", "npm", "yarn", "pnpm", "pip", "pip3", "cargo", "go",
        "pytest", "tox", "env", "timeout", "nohup", "setsid", "exec",
        "command", "nice", "ionice", "stdbuf", "start", "call",
        "python", "python2", "python3", "perl", "ruby", "node", "php",
        "awk", "gawk", "mawk",
    }
)
# 引号命令串首词若是这些"会读写路径"的命令，按命令递归校验；普通文案
# （``echo 'see ../docs'``、``git commit -m 'fix ../x'``）不在此列，避免误拒
_QUOTED_COMMAND_WORDS = frozenset(
    {
        "cat", "tac", "type", "more", "less", "head", "tail", "cp", "copy",
        "mv", "move", "rm", "del", "erase", "dir", "ls", "find", "grep",
        "rg", "fgrep", "egrep", "sed", "awk", "gawk", "mawk", "dd", "tee",
        "sort", "uniq", "wc", "cut", "tr", "strings", "python", "python2",
        "python3", "node", "perl", "ruby", "php", "sh", "bash", "zsh",
        "dash", "ksh", "fish", "busybox", "cmd", "powershell", "pwsh",
        "eval", "source", "xargs", "env", "timeout", "sudo", "su", "doas",
        "ssh", "scp", "rsync", "docker", "podman", "watch", "flock",
        "parallel", "script", "chroot", "nsenter", "runuser", "git", "make",
        "cmake", "ninja", "npm", "yarn", "pnpm", "pip", "pip3", "cargo",
        "go", "pytest", "tox", "tar", "zip", "unzip", "gzip", "gunzip",
        "7z", "curl", "wget", "chmod", "chown", "ln", "touch", "mkdir",
        "rmdir", "mount",
    }
)
_LAUNCHER_WORDS = frozenset(
    {
        "start", "start.exe", "call", "xargs", "env", "timeout", "nohup",
        "sudo", "doas", "exec", "command", "nice", "ionice", "stdbuf",
        "setsid", "time",
    }
)
_QUOTED_STRING = re.compile(r'"([^"]*)"|\'([^\']*)\'')

# PowerShell/其它 shell 的伪变量：不是文件路径，展开为空
_NON_PATH_VARS = frozenset(
    {"null", "true", "false", "_", "lastexitcode", "matches", "args", "errorlevel"}
)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _join_line_continuations(command: str) -> str:
    """合并续行：``\\``/换行（POSIX）、``^``/换行（cmd）、`` ` ``/换行
    （PowerShell）。

    续行在分词之前就被 shell 吃掉，``cat .\\`` + 换行 + ``./secret.txt``
    执行时是 ``cat ../secret.txt``；若不先合并，切段会把一条越界命令拆成
    两个"各自在沙箱内"的片段（``.\\`` 与 ``./secret.txt``）而放行。
    单引号内的反斜杠/反引号是字面量，不合并；POSIX 双引号内的
    ``\\``+换行仍是续行。
    """
    chars: list[str] = []
    quote: str | None = None
    index = 0
    length = len(command)
    while index < length:
        char = command[index]
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
            chars.append(char)
            index += 1
            continue
        if index + 1 < length and command[index + 1] in "\r\n":
            # 反斜杠续行跨平台（Windows 上也可能跑 bash）；cmd 的 ^ 与
            # PowerShell 的 ` 只在 nt 下按续行处理
            is_continuation = char == "\\" or (
                os.name == "nt" and char in ("^", "`")
            )
            # cmd 双引号内的 ^ 是字面量；POSIX 双引号内 \ 仍是续行
            in_literal_quote = quote == "'" or (quote == '"' and char == "^")
            if is_continuation and not in_literal_quote:
                index += 2
                if (
                    command[index - 1] == "\r"
                    and index < length
                    and command[index] == "\n"
                ):
                    index += 1
                continue
        chars.append(char)
        index += 1
    return "".join(chars)


def _strip_posix_escapes(command: str) -> str:
    """剥掉 POSIX shell 分词期吃掉的 ``\\`` 转义（单引号内保留）。

    ``cat ..\\/secret.txt``、``cat \\.\\./secret.txt`` 执行时都是
    ``cat ../secret.txt``；不剥的话 token 只是带 ``\\`` 的沙箱内文件名，
    相对路径防线在 Linux/macOS 上形同虚设。双引号内只剥
    ``$``/`` ` ``/``"``/``\\`` 前的反斜杠（其余反斜杠是字面量）。
    """
    chars: list[str] = []
    quote: str | None = None
    index = 0
    length = len(command)
    while index < length:
        char = command[index]
        if quote is not None:
            if (
                char == "\\"
                and quote == '"'
                and index + 1 < length
                and command[index + 1] in '$`"\\'
            ):
                chars.append(command[index + 1])
                index += 2
                continue
            chars.append(char)
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            chars.append(char)
            index += 1
            continue
        if char == "\\":
            if index + 1 < length:
                chars.append(command[index + 1])
                index += 2
            else:
                index += 1
            continue
        chars.append(char)
        index += 1
    return "".join(chars)


def _strip_cmd_escapes(command: str) -> str:
    """去掉 cmd 的 ``^`` 转义（引号内 ``^`` 是字面量，保留）。

    ``cd ^..``、``type .^./x`` 里 ``^`` 会在执行时被 cmd 吃掉，静态分析
    必须按去掉 ``^`` 后的形态解析，否则 ``..`` 会被遮蔽导致漏判。
    """
    if os.name != "nt":
        return command
    chars: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(command):
        char = command[index]
        if quote is not None:
            chars.append(char)
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
            chars.append(char)
        elif char == "^":
            # `^x` 转义为 `x`（丢弃 `^`，保留下一个字符）；行尾 `^` 是
            # 续行符，仅丢弃 `^`
            pass
        else:
            chars.append(char)
        index += 1
    return "".join(chars)


def _strip_ps_escapes(script: str) -> str:
    """去掉 PowerShell 的 `` ` `` 转义（单引号串内 `` ` `` 是字面量，保留）。

    ``Get-Content .`.\\x``、``Get-Content `..\\x`` 里 `` ` `` 会在执行时被
    PowerShell 吃掉；不剥会导致越界路径被遮蔽而漏判。`` `` `` 双写是字面
    反引号。
    """
    chars: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(script):
        char = script[index]
        if quote is not None:
            chars.append(char)
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
            chars.append(char)
        elif char == "`":
            # `x 转义为 x；`` 双写是字面 `；行尾 ` 丢弃
            if index + 1 < len(script):
                chars.append(script[index + 1])
                index += 1
        else:
            chars.append(char)
        index += 1
    return "".join(chars)


def _environment_view() -> dict[str, str]:
    """合并 Windows 大小写不敏感的变量查找。"""
    view: dict[str, str] = {}
    for name, value in os.environ.items():
        view[name] = value
        view.setdefault(name.upper(), value)
        view.setdefault(name.lower(), value)
    return view


def _lookup_var(name: str, env: dict[str, str], cwd: Path) -> str | None:
    lowered = name.lower()
    if lowered in ("cd", "pwd"):
        return str(cwd)
    if lowered in _NON_PATH_VARS:
        return ""
    for key in (name, name.upper(), name.lower()):
        if key in env:
            return env[key]
    return None


def _expand_vars(text: str, env: dict[str, str], cwd: Path) -> tuple[str, bool]:
    """展开 cmd ``%VAR%``、PowerShell ``$env:VAR``、bash ``$VAR``/``${VAR}``。

    返回 ``(展开结果, 是否存在无法解析的变量)``。规则保守：命令里引用了未知
    变量时由调用方决定是否拒绝（路径形态的 token 直接拒绝）。
    ``${VAR:-word}``/``${VAR:=word}`` 带默认值的展开里，默认词按字面量
    校验（无法判断运行时 VAR 是否已设置时，两个分支都要在沙箱内）。
    """
    unresolved = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        value = _lookup_var(match.group(1), env, cwd)
        if value is None:
            unresolved = True
            return match.group(0)
        return value

    def _replace_default(match: re.Match[str]) -> str:
        nonlocal unresolved
        value = _lookup_var(match.group(1), env, cwd)
        if value is not None:
            return value
        # 变量未设置：默认词替换进去（unresolved 不置位——默认词就是结果）
        return match.group(2)

    text = _PS_ENV.sub(_replace, text)
    text = _BASH_BRACE_ENV.sub(_replace, text)
    text = _BASH_ENV.sub(_replace, text)
    text = _BASH_DEFAULT_EXPANSION.sub(_replace_default, text)
    text = _CMD_ENV.sub(_replace, text)
    return text, unresolved


def _looks_like_path(token: str) -> bool:
    raw = token.strip().strip("\"'")
    return (
        "/" in raw
        or "\\" in raw
        or raw.startswith("~")
        or raw in (".", "..")
        or raw.startswith("..")
        or bool(_DRIVE_ABSOLUTE.match(raw))
        or bool(_VAR_ONLY.fullmatch(raw))
    )


def _split_segments(command: str) -> list[tuple[str, str]]:
    """按命令分隔符切段，返回 ``(段, 段后分隔符)``（引号内的分隔符不切）。

    分隔符种类必须保留：``|``（管道）与单个 ``&``（后台）两侧在子 shell
    中执行，段内的 ``cd`` 不影响外层后续段的 cwd——``cd sub | cat ; cat
    ../x`` 里管道左侧的 ``cd sub`` 不改变 ``; `` 后命令的工作目录。cmd
    的管道两侧同样在子 shell 中执行。

    cmd.exe 不认单引号（引号只有双引号一种），Windows 上单引号内的
    ``&&``/``&`` 照样是分隔符——nt 平台对单引号内容也保守切分，
    防止 ``echo 'a&&type ..\\x&&rem '`` 借"单引号区"走私。
    """
    treat_single_quote = os.name != "nt"
    segments: list[tuple[str, str]] = []
    buffer: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(command):
        char = command[index]
        if quote is not None:
            buffer.append(char)
            if char == quote:
                quote = None
            index += 1
            continue
        if char == '"':
            quote = char
            buffer.append(char)
            index += 1
            continue
        if char == "'" and treat_single_quote:
            quote = char
            buffer.append(char)
            index += 1
            continue
        if command.startswith("&&", index) or command.startswith("||", index):
            segments.append(("".join(buffer), command[index:index + 2]))
            buffer = []
            index += 2
            continue
        # 括号按分隔符处理：`for %f in (..\x) do type %f`、`echo (..\x)`、
        # `(cmd /c "...")` 里的内容都要被单独切出来校验。
        if char in ";&\n\r|()":
            segments.append(("".join(buffer), char))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    segments.append(("".join(buffer), ""))
    return [(segment, separator) for segment, separator in segments if segment.strip()]


def _tokenize(segment: str) -> list[str]:
    """按空白切词并去掉引号（保留引号内的空白）。"""
    tokens: list[str] = []
    buffer: list[str] = []
    quote: str | None = None
    for char in segment:
        if quote is not None:
            if char == quote:
                # cmd/PowerShell 相邻引号串是拼接（`"a""b"` → `ab`）；
                # 关闭引号后紧跟非空白/引号时，下一个引号重新开引号。
                quote = None
            else:
                buffer.append(char)
            continue
        if char in ("'", '"'):
            quote = char
            continue
        # 粘连重定向（`hi>..\x`、`<..\x`）也把目标切成独立 token 校验；
        # 引号内的 <> 不切。
        if char in "<>":
            if buffer:
                tokens.append("".join(buffer))
                buffer = []
            tokens.append(char)
            continue
        if char.isspace():
            if buffer:
                tokens.append("".join(buffer))
                buffer = []
            continue
        buffer.append(char)
    if buffer:
        tokens.append("".join(buffer))
    return tokens


def _option_path_offset(raw: str) -> int:
    """``-`` 选项 token 里粘连路径值的起始下标；纯选项返回 -1。

    ``-o../x``、``-o/x``、``-C~``、``-o$HOME/..`` 展开后 ``-o/root/x``
    以及 ``-oC:\\x`` 都要从值的起始位置切出来校验，否则选项把越界路径
    藏起来。
    """
    offsets: list[int] = []
    for marker in ("..", "/", "\\", "~"):
        index = raw.find(marker)
        if index >= 0:
            offsets.append(index)
    drive = _DRIVE_ABSOLUTE.search(raw)
    if drive is not None:
        offsets.append(drive.start())
    return min(offsets) if offsets else -1


def _strip_flags(
    token: str,
    *,
    cmd_flags: bool = False,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> str | None:
    """把 token 归一成需要校验的路径；纯选项返回 None。

    ``cmd_flags``：本段命中 cmd 族 wrapper 时为 True——``cmd /c dir`` 的
    ``/c`` 在 POSIX 上不是根路径而是 cmd 的 flag，须按选项跳过，否则
    非 Windows 平台会把 cmd 族命令误拒。

    选项先做变量展开再判定：``-o$HOME/.bashrc`` 展开前既没有 ``..`` 也
    没有绝对路径字面量，不展开就整个跳过；展开后按粘连值切出路径校验。
    无法解析的变量原样保留，交给 ``_check_token`` 按路径形态 fail-closed。
    """
    raw = _REDIRECTION_PREFIX.sub("", token).strip()
    if not raw:
        return None
    raw = raw.strip("\"'")
    if not raw:
        return None
    if raw.startswith("-"):
        if env is not None and cwd is not None:
            expanded, _unresolved = _expand_vars(raw, env, cwd)
            if expanded.strip():
                raw = expanded.strip()
        if "=" in raw:
            # --output=..\escaped.txt / --file=../x
            raw = raw.split("=", 1)[1]
        else:
            # -o../escaped.txt / -o/abs/x / -oC:\x 这类粘连写法：切出值校验。
            # 只认带真实选项名的前缀：``--- sub/output.txt ---`` 这类带空白
            # 的引号文本（echo 参数）不是粘连选项，里面的 ``/`` 也不能当成
            # 绝对路径拒绝
            offset = _option_path_offset(raw)
            prefix = raw[:offset] if offset >= 0 else ""
            if (
                offset < 0
                or not prefix.lstrip("-")
                or any(char.isspace() for char in prefix)
            ):
                return None
            raw = raw[offset:]
    elif (os.name == "nt" or cmd_flags) and _WINDOWS_SHORT_FLAG.fullmatch(raw):
        # cmd 工具选项：/d /s /q（POSIX 上仅 cmd 族 wrapper 命中的段内）
        return None
    raw = raw.strip().strip("\"'")
    return raw or None


def _is_option(token: str, *, cmd_flags: bool = False) -> bool:
    return token.startswith("-") or (
        (os.name == "nt" or cmd_flags) and _WINDOWS_SHORT_FLAG.fullmatch(token) is not None
    )


def _expand_user(piece: str) -> Path:
    """展开 ``~``；兼容 Windows 风格 ``~\\dir`` 在 POSIX 上的写法。"""
    if piece.startswith("~") and len(piece) > 1 and piece[1] in "\\/":
        piece = "~/" + piece[2:]
    return Path(piece).expanduser()


# POSIX 虚拟/系统路径豁免（与 SDK 基类 _extract_abs_paths 的豁免一致）：
# /dev/null 重定向、/proc/* 读取是 shell 最高频惯用语，不承载用户数据
_VIRTUAL_PATH_PREFIXES = ("/dev/", "/proc/", "/sys/")


def _is_virtual_path(piece: str) -> bool:
    normalized = piece.strip().strip("\"'")
    if any(normalized.startswith(prefix) for prefix in _VIRTUAL_PATH_PREFIXES):
        # /dev/../etc 这类"虚拟前缀+父级逃逸"不豁免：只放行纯虚拟子树
        return not _contains_parent_component(normalized)
    return False


def _resolve_piece(
    piece: str, cwd: Path, roots: list[Path]
) -> str | None:
    piece = piece.strip().strip("\"'")
    if not piece:
        return None
    if _is_virtual_path(piece):
        # /dev/null、/proc/cpuinfo 等虚拟路径：非数据文件，放行
        return None
    try:
        path = _expand_user(piece)
    except RuntimeError:
        return f"command references path {piece!r} that cannot be resolved"
    if not path.is_absolute():
        path = cwd / path
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return f"command references path {piece!r} that cannot be resolved"
    if not any(_is_within(resolved, root) for root in roots):
        return (
            f"command references path {piece!r} outside sandbox "
            f"{[str(root) for root in roots]}"
        )
    return None


def _check_token(
    token: str,
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    depth: int = 0,
) -> str | None:
    if _CMD_DYNAMIC_ENV.search(token):
        # %~dp0/%~f1 等 cmd 批处理动态变量只在批处理里展开为运行时路径，
        # 静态无法求值；出现在路径位置一律拒绝
        return (
            f"command references dynamic batch variable {token!r} that "
            "cannot be resolved inside the sandbox"
        )
    assignment = _ASSIGNMENT_TOKEN.match(token.strip().strip("\"'"))
    if assignment and _looks_like_path(assignment.group(2)):
        # `X=../secret.txt; cat $X` / `set X=..\x & type %X%`：赋值的值是
        # 路径形态。后续裸变量引用按不透明值放行会漏判，这里把赋值值
        # 本身按路径校验（值在沙箱内则赋值无害，越界则拒绝）
        value = assignment.group(2).strip().strip("\"'")
        expanded_value, unresolved_value = _expand_vars(value, env, cwd)
        if unresolved_value:
            if _looks_like_path(value):
                return (
                    f"command references path {token!r} that cannot be "
                    "resolved inside the sandbox"
                )
            return None
        value = expanded_value.strip().strip("\"'")
        if value:
            # `CMD='cat ../secret.txt'; $CMD` / `eval $CMD`：引号把整条
            # 命令塞进一个 token，按单路径解析会把 `cat ../secret.txt`
            # 当成 cwd 下带空格的文件名而放行。值里有空白或 shell 元
            # 字符时按命令串递归校验，shell 执行时怎么分词就怎么检查。
            if re.search(r"[\s;&|<>`]|\$\(", value):
                return check_command_paths(
                    value, cwd, roots, env, depth=depth + 1
                )
            error = _resolve_piece(value, cwd, roots)
            if error:
                return error
            return None
    expanded, unresolved = _expand_vars(token, env, cwd)
    if unresolved:
        if _VAR_ONLY.fullmatch(token.strip().strip("\"'")):
            # 裸变量（循环变量 $f、cmd 动态变量 %DATE%/%RANDOM%、未导出的
            # $HOME 等）的运行时值不一定是路径，也无法从 os.environ 取得；
            # 按不透明值放行。与分隔符相邻的写法（%DIR%\x、$DIR/x）仍是
            # 路径形态，继续按无法解析拒绝。
            return None
        if _looks_like_path(token):
            return (
                f"command references path {token!r} that cannot be resolved "
                f"inside the sandbox"
            )
        return None
    expanded = expanded.strip()
    if not expanded:
        return None

    pieces = [expanded]
    if ";" in expanded:
        pieces = expanded.split(";")
    elif os.name != "nt" and _VAR_ONLY.fullmatch(token) and ":" in expanded:
        # POSIX 的 $PATH 风格变量以 ':' 分隔多个路径
        pieces = expanded.split(":")
    for piece in pieces:
        error = _resolve_piece(piece, cwd, roots)
        if error:
            return error
    return None


def _apply_cd(
    tokens: list[str],
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    cd_index: int = 0,
    previous: Path | None = None,
) -> tuple[str | None, Path | None]:
    """跟踪段内 cd/Set-Location/pushd；返回 (错误, 新 cwd)。"""
    match = _CD_COMMANDS.match(tokens[cd_index])
    inline = match.group("inline") or ""
    if not _is_cd_inline_path(inline):
        # 前缀相同但不是目录命令，如 "cdrom"、"sl.py"、"cd.txt" 之类
        return None, cwd
    command = match.group(1).lower()
    args = ([inline] if inline else []) + tokens[cd_index + 1:]
    if command == "popd":
        # 目录栈目标无法静态确定
        return None, None
    if command in ("cd", "chdir") and any(arg == "-" for arg in args):
        # ``cd -`` 回到 OLDPWD：只有本次命令里已经解析过上一次 cd 时
        # 才能静态确定目标（管道/后台子 shell 里 OLDPWD 不可靠，调用方
        # 传 previous=None，仍按无法确定拒绝）
        if previous is not None:
            return None, previous
        return (
            "shell working directory change cannot be resolved inside the sandbox",
            cwd,
        )
    args = [arg for arg in args if not _is_option(arg)]
    if not args:
        # 裸 `cd` 在 bash 下回到 HOME、在 cmd 下仅打印；无法静态确定
        return None, None
    target = args[0]
    expanded, unresolved = _expand_vars(target, env, cwd)
    # 落到本分支的都是已确认的目标；unresolved/空串按无法确定拒绝
    if unresolved or not expanded.strip().strip("\"'"):
        return (
            "shell working directory change cannot be resolved inside the sandbox",
            cwd,
        )
    try:
        path = _expand_user(expanded.strip().strip("\"'"))
    except RuntimeError:
        return (
            "shell working directory change cannot be resolved inside the sandbox",
            cwd,
        )
    if not path.is_absolute():
        path = cwd / path
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return (
            "shell working directory change cannot be resolved inside the sandbox",
            cwd,
        )
    if not any(_is_within(resolved, root) for root in roots):
        return (
            f"shell working directory change {target!r} outside sandbox "
            f"{[str(root) for root in roots]}",
            cwd,
        )
    return None, resolved


# wrapper 参数中"自带值"的 flag：值不是路径，跟 flag 一起留在 script 外
_WRAPPER_VALUE_FLAGS = frozenset(
    {
        "-executionpolicy",
        "-outputformat",
        "-inputformat",
        "-configurationname",
        "-windowstyle",
        "/p",
        "/u",
        "/k",
    }
)
# 指示"其后是内嵌命令串"的 flag
_WRAPPER_COMMAND_FLAGS = frozenset({"-command", "-c", "/c", "-lc", "-ic"})
# 无值开关 flag：夹在值 flag 后面时随值一起剥掉（-NoProfile 等）
_WRAPPER_SWITCH_FLAGS = frozenset(
    {
        "-noprofile",
        "-noninteractive",
        "-nologo",
        "-noexit",
        "-noheader",
        "-sta",
        "-mta",
        "-n",
        "/d",
        "/s",
        "/q",
        "/e",
        "/v",
        "/k",
        "/i",
    }
)
# 值形态（PowerShell ExecutionPolicy 等），用于识别 script 首词是否为值
_WRAPPER_VALUE_WORDS = frozenset(
    {
        "bypass",
        "remotesigned",
        "restricted",
        "unrestricted",
        "allsigned",
        "default",
        "text",
        "xml",
        "hidden",
        "minimized",
        "maximized",
        "normal",
        "silentlycontinue",
        "continue",
        "stop",
        "inquire",
    }
)


def _normalize_wrapper_flag(word: str) -> str:
    """归一 wrapper flag：去引号、去 ``=`` 粘连值、容忍前缀缩写。

    PowerShell/cmd 允许无歧义前缀（``-comm`` → ``-Command``）、
    ``-flag:value``/``-flag=value`` 粘连，以及 PowerShell 取首字母+大写
    字母的缩写（``-EP`` → ``-ExecutionPolicy``）。
    """
    flag = word.strip().strip("\"'").lower()
    if not flag.startswith("-") and not flag.startswith("/"):
        return flag
    body = flag.lstrip("-/").split(":", 1)[0].split("=", 1)[0]
    if not body:
        return flag
    for known in (
        _WRAPPER_VALUE_FLAGS
        | _WRAPPER_COMMAND_FLAGS
        | _WRAPPER_SWITCH_FLAGS
    ):
        full = known.lstrip("-/")
        if full.startswith(body):
            return known
        # PowerShell 缩写：body 的首字符与 known 相同，其余字符按序是
        # known 的大写字段子序列（EP → e**P**ecutionpolicy 的 E 与 P）
        if body[0] == full[0] and len(body) > 1 and _is_abbrev(body, full):
            return known
    return flag


def _is_abbrev(abbrev: str, full: str) -> bool:
    """判断 abbrev 是否是 full 的首字母+任意字符子序列缩写。"""
    if len(abbrev) >= len(full):
        return False
    pos = 0
    for char in abbrev[1:]:
        index = full.find(char, pos + 1)
        if index < 0:
            return False
        pos = index
    return True


def _strip_wrapper_value_args(args_prefix: str, script: str) -> str:
    """剥掉 script 开头残留的"flag 值"词（`-ExecutionPolicy Bypass`）。

    ``_WRAPPER_SCRIPT`` 的参数组只吃 ``-flag``/``/flag`` 形态，flag 的独立
    值（如 ``Bypass``）会落到 script 首词。这些值不是命令的一部分，必须
    剥掉，否则真正的命令串（含越界路径）会被引号包裹成单个"文件名"而
    漏判（路径中的 ``..`` 混在带空格的"文件名"里，normpath 不展开）。

    归一化兼容缩写（``-EP``/``-comm``）与 ``-flag:value``/``-flag=value``
    粘连；``-NoProfile`` 这类开关 flag 夹在值 flag 后面时也从 args 段
    继续剥除。
    """
    arg_words = [_normalize_wrapper_flag(word) for word in args_prefix.split()]
    script_words = script.split()
    while arg_words and script_words:
        flag = arg_words[-1]
        if flag not in _WRAPPER_VALUE_FLAGS:
            break
        # args 尾是"自带值"的 flag：script 首词即它的值，剥掉
        script_words = script_words[1:]
        arg_words = arg_words[:-1]
    # 剥掉值后 script 里可能残留开关 flag（-NoProfile）与命令 flag
    # （-Command/-c//c）：它们后面才是真正的脚本串
    while script_words:
        flag = _normalize_wrapper_flag(script_words[0])
        if (
            flag in _WRAPPER_VALUE_FLAGS
            and len(script_words) > 1
            and _normalize_wrapper_flag(script_words[1]) in _WRAPPER_VALUE_FLAGS
        ):
            # 连续的值 flag + 值（`-EP Bypass` 缩写形态落到 script 里）
            script_words = script_words[2:]
            continue
        if flag in _WRAPPER_COMMAND_FLAGS or flag in _WRAPPER_SWITCH_FLAGS:
            script_words = script_words[1:]
            continue
        break
    return " ".join(script_words)


_PARENT_COMPONENT = re.compile(r"(?:^|[^A-Za-z0-9_])(\.\.[/\\]|\.\.$)")


def _contains_parent_component(text: str) -> bool:
    """文本里是否含独立 ``..`` 路径组件（前后是边界，不是文件名中段）。"""
    return _PARENT_COMPONENT.search(text) is not None


def _check_wrapped_script(
    segment: str,
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    depth: int,
) -> tuple[str | None, bool, bool]:
    """展开 powershell -Command / cmd /c 内嵌脚本后递归校验。

    不要求 wrapper 位于段首：``start cmd /c "..."``、``& cmd /c`` 等同样展开。
    返回 ``(错误, wrapper 是否命中, 是否为 cmd 族)``——命中后调用方对本段
    跳过逐 token 校验（内嵌脚本已递归校验；且 cmd 族段的 ``/X`` 需按 flag
    处理，POSIX 上不能当根路径）。
    """
    if _PS_ENCODED_COMMAND.search(segment):
        return (
            "powershell encoded command cannot be verified inside the sandbox",
            True,
            False,
        )
    match = _WRAPPER_SCRIPT.search(segment)
    if not match:
        return None, False, False
    shell = match.group("shell").lower()
    is_cmd = shell.startswith(_SEGMENT_CMD_FLAG_SHELL_PREFIXES)
    is_interpreter = shell.startswith(_INTERPRETER_SHELL_PREFIXES)
    script = match.group("script").strip()
    # `-ExecutionPolicy Bypass` 这类"flag + 值"会被参数组切成：args 吃掉
    # flag、script 吃掉值。值的形态（Bypass/RemoteSigned…）无法静态枚举，
    # 归还策略：args 尾若是 flag 而 script 首词不是 shell 关键字，则把首词
    # 视作 flag 的值留在 script 外——但 `-Command`/`-c`/`/c` 之后才是真正
    # 的命令串，因此先剥掉 script 里可能残留的 flag/值前缀再校验。
    args_prefix = match.group("args") or ""
    if args_prefix:
        script = _strip_wrapper_value_args(args_prefix, script)
    # 段尾可能带子shell/脚本块闭合符：`(cmd /c "...")`、`{ cmd /c "..." }`
    while script and script[-1] in ")]}":
        script = script[:-1].rstrip()
    if len(script) >= 2 and script[0] == script[-1] and script[0] in "\"'":
        # `cmd /c "..."` / `powershell -Command "..."`：去掉整体包裹的引号
        script = script[1:-1].strip()
    if not script:
        return None, True, is_cmd
    if is_interpreter:
        # 解释器（python/node/perl/ruby/php）的 -c/-e 内嵌代码不是 shell
        # 命令，不做命令递归；但引号串里的 `` ../ `` 父级组件静态可见，
        # 执行时解释器会按相对路径打开——含父级组件即拒绝。这是实际绕过
        # 点（``python -c "open('../x')"``），不属于已声明的动态拼接限制。
        if _contains_parent_component(script):
            return (
                (
                    "interpreter inline code references parent paths "
                    "outside the sandbox"
                ),
                True,
                is_cmd,
            )
        for quoted_arg in re.findall(r'"[^"]*"|\'[^\']*\'', args_prefix):
            if _contains_parent_component(quoted_arg[1:-1]):
                return (
                    (
                        "interpreter inline code references parent paths "
                        "outside the sandbox"
                    ),
                    True,
                    is_cmd,
                )
        return None, True, is_cmd
    if shell.startswith(("powershell", "pwsh")):
        # PowerShell 反引号转义（`.→.`、`..→..）会遮蔽相对路径，先剥再校验
        script = _strip_ps_escapes(script)
    # args 里被引号包裹的"参数"可能是真正的内嵌脚本（贪婪回溯后 script 只
    # 剩尾随词），把引号参数一并递归校验，避免尾随 token 顶替 script 槽位
    for quoted_arg in re.findall(r'"[^"]*"|\'[^\']*\'', args_prefix):
        inner = quoted_arg[1:-1]
        if _contains_parent_component(inner):
            inner_error = check_command_paths(
                inner, cwd, roots, env, depth=depth + 1
            )
            if inner_error:
                return inner_error, True, is_cmd
    return check_command_paths(script, cwd, roots, env, depth=depth + 1), True, is_cmd


# 程序内执行入口（awk system() / popen()、解释器 open()/exec*() 等）的
# 参数里出现父级路径：与引号/分词语义无关的兜底检测。
_SUBPROCESS_PARENT_CALL = re.compile(
    r"(?is)\b(?:system|popen|exec[a-z]*|spawn[a-z]*|open)\s*\([^)]*\.\.[/\\]"
)

# find 的 -exec/-execdir/-ok/-okdir 直接启动子命令，不经过 shell 分词；
# ``find . -exec sh -c "cat ../x" \;`` 里的命令串落在引号参数槽位，若按
# 普通文件名解析会落在沙箱内而放行。从句内命令递归校验。
_FIND_EXEC_FLAG = re.compile(
    r"(?:^|\s)-(?:exec|execdir|ok|okdir)\s+", re.IGNORECASE
)
_FIND_EXEC_TERMINATOR = re.compile(r"\s*\{\}\s*(?:\+)?\s*$")


def _check_find_exec(
    segment: str,
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    depth: int,
) -> str | None:
    """递归校验 ``find -exec`` 从句中实际执行的命令。"""
    matches = list(_FIND_EXEC_FLAG.finditer(segment))
    if not matches:
        return None
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(segment)
        clause = segment[match.end():end].strip()
        # _split_segments 已按 ';' 切段：POSIX 的 '\;' 终结符只残留一个 '\'
        if clause.endswith("\\"):
            clause = clause[:-1].rstrip()
        # `-exec ... {} +` / `-exec ... {}` 的占位与终结符不属于命令本身
        clause = _FIND_EXEC_TERMINATOR.sub("", clause).strip()
        if not clause:
            continue
        error = check_command_paths(clause, cwd, roots, env, depth=depth + 1)
        if error:
            return error
    return None


def _command_word(text: str) -> str:
    """取文本首个词（去掉包装符号/路径前缀），用于识别命令名。"""
    stripped = text.strip().lstrip("([{")
    if not stripped:
        return ""
    word = re.split(r"[\s;|&()<>]+", stripped, maxsplit=1)[0]
    return os.path.basename(word.replace("\\", "/")).lower()


def _segment_command_word(tokens: list[str]) -> str:
    """跳过 launcher 前缀（sudo/env/timeout/nice…）后的首个命令名。"""
    index = 0
    word = _command_word(tokens[0])
    while word in _LAUNCHER_WORDS and index + 1 < len(tokens):
        index += 1
        while index < len(tokens):
            token = tokens[index]
            if (
                token.startswith("-")
                or _ASSIGNMENT_TOKEN.match(token)
                or token.isdigit()
            ):
                index += 1
                continue
            break
        if index >= len(tokens):
            return ""
        word = _command_word(tokens[index])
    return word


def _check_quoted_commands(
    segment: str,
    tokens: list[str],
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    depth: int,
) -> str | None:
    """校验外层命令会当脚本执行、却绕开 wrapper 识别的引号命令串。

    ``watch -n1 'cat ../secret.txt'``、``su -c '...'``、``ssh host '...'``、
    ``docker exec c sh -c '...'``、``git -c core.pager='...'`` 都不在
    ``_WRAPPER_SCRIPT`` 的 wrapper 前缀里，引号串退化成带空格的普通参数
    而按沙箱内文件名放行。这里按外层命令是否为"命令串 sink"、内层首词
    是否为会读写路径的命令来决定递归校验；``echo 'see ../docs'`` 这类
    文案参数不递归，避免误拒。
    """
    # xargs/nohup 这类本身就在 sink 名单里、又被当作 launcher 跳过的命令，
    # 原始首词也要认；否则 ``xargs 'cat ../x'`` 会因跳到内层首词而漏判
    outer_words = {_command_word(tokens[0]), _segment_command_word(tokens)}
    if not (outer_words & _QUOTED_COMMAND_SINKS):
        return None
    for match in _QUOTED_STRING.finditer(segment):
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        inner = (inner or "").strip()
        if not inner:
            continue
        if not (
            _contains_parent_component(inner)
            or "/" in inner
            or "\\" in inner
        ):
            continue
        if _command_word(inner) not in _QUOTED_COMMAND_WORDS:
            continue
        error = check_command_paths(inner, cwd, roots, env, depth=depth + 1)
        if error:
            return error
    return None


def check_command_paths(
    command: str,
    cwd: str | os.PathLike[str],
    roots: list[Path],
    env: dict[str, str] | None = None,
    *,
    depth: int = 0,
) -> str | None:
    """静态校验命令中所有可见路径是否都在沙箱根内。

    返回错误描述（调用方拼 ``Access denied: ...``），全部通过返回 ``None``。
    保守策略：命令内 cwd 无法确定（``popd``/裸 ``cd``）或变量无法展开时，
    后续相对路径一律拒绝。
    """
    if not roots:
        return None
    if depth > 4:
        return "shell command nesting is too deep to verify inside the sandbox"
    # 续行在分词前就合并成一条命令；POSIX 的分词期反斜杠也要先剥，
    # 否则续行/转义都能把一条越界命令拆成"各自在沙箱内"的片段
    command = _join_line_continuations(command)
    if os.name == "nt":
        candidates = [command]
    else:
        # POSIX 语义剥掉 ``\`` 转义后，``%VAR%\x`` / ``$env:VAR\x`` 这类
        # Windows 形态会退化成不含分隔符的文件名而漏判；保留原始反斜杠
        # 按 Windows 语义复核，两种语义任一越界即拒（与下方 PowerShell
        # 反引号双语义同策略）
        candidates = [_strip_posix_escapes(command)]
        if "\\" in command:
            candidates.append(command)
    variants: list[str] = []
    for candidate in candidates:
        candidate = _strip_cmd_escapes(candidate)
        # $'...' 里的反斜杠转义（\x2e\x2e/）无法静态还原，直接拒绝；
        # 不含转义时按普通引号串分析
        if _ANSI_C_ESCAPE_QUOTING.search(candidate):
            return (
                "shell ANSI-C quoting contains escape sequences that cannot be "
                "verified inside the sandbox"
            )
        candidate = candidate.replace("$'", "'").replace('$"', '"')
        if candidate not in variants:
            variants.append(candidate)
        # PowerShell 反引号转义双语义：shell_type=powershell（显式传入或
        # Windows auto 判定）时执行期反引号会被吃掉——含反引号的 token 按
        # "字面文件名"解析时 `` .. `` 组件挂在不存在目录后不会被收敛，越界
        # 形态被遮蔽放行（``Get-Content `../../../x``）。bash 语义下反引号是
        # 命令替换，已有递归校验。两种语义任一越界即拒。
        if "`" in candidate:
            escaped = _strip_ps_escapes(candidate)
            if escaped not in variants:
                variants.append(escaped)
    environment = env if env is not None else _environment_view()
    try:
        base: Path = Path(os.path.normpath(str(cwd))).resolve(strict=False)
    except OSError:
        return "shell workdir cannot be resolved"

    for variant in variants:
        error = _check_variant(variant, base, roots, environment, depth)
        if error:
            return error
    return None


def _check_variant(
    command: str,
    base: Path,
    roots: list[Path],
    environment: dict[str, str],
    depth: int,
) -> str | None:
    """单语义（原样 / PowerShell 转义剥离后）的逐段校验。"""
    # 括号分组里的 cd 在 POSIX 是子 shell（不改变外层目录）、在 cmd 是普通
    # 分组（改变目录），作用域平台语义不确定——命令串里出现"括号内 cd"时，
    # 其后段的相对路径无法可靠判定，整条命令 fail-closed 拒绝
    if re.search(r"\(\s*(?:cd|chdir|pushd|set-location)\b", command, re.IGNORECASE):
        return (
            "shell command changes working directory inside a grouping "
            "whose scope cannot be verified inside the sandbox"
        )
    # 引号包裹的子进程调用（awk system()、python open() 等）：Windows 上
    # 单引号不是 cmd 的引号，_split_segments 会把括号切开，引号内的命令串
    # 退化为"带空格的单个 token"按文件名解析而漏判。下面这条不依赖引号
    # 语义：调用参数里出现父级路径即拒绝（保守，覆盖 find -exec 之外的
    # 程序内执行入口）。
    if _SUBPROCESS_PARENT_CALL.search(command):
        return (
            "command runs inline code that references parent paths "
            "outside the sandbox"
        )
    current = base
    # 上一个普通段解析出的 cwd（OLDPWD），供同一命令后续的 ``cd -`` 使用
    previous: Path | None = None
    # 进入本段前生效的分隔符：`` | ``（管道）与单个 `` & ``（后台）两侧在
    # 子 shell 中执行，段内的 cd 不改变外层后续段的 cwd。
    entering = ""
    for segment, separator in _split_segments(command):
        came_from_pipe = entering in ("|", "&")
        entering = separator
        tokens = _tokenize(segment)
        if not tokens:
            continue

        wrapper_error, wrapper_matched, wrapper_is_cmd = _check_wrapped_script(
            segment, current, roots, environment, depth
        )
        if wrapper_error:
            return wrapper_error
        # cmd 族 wrapper 命中的段：/X 短旗标按 flag 处理（POSIX 上 /c 不是
        # 根路径，``cmd /c dir`` 不能因 /c 被拒）
        cmd_flags = wrapper_matched and wrapper_is_cmd
        # 不在 wrapper 前缀里的"命令串 sink"（watch/su/ssh/docker/git -c）
        quoted_error = _check_quoted_commands(
            segment, tokens, current, roots, environment, depth
        )
        if quoted_error:
            return quoted_error

        # PowerShell `$(...)` / bash 反引号子命令：内部内容按命令递归校验
        for pattern in (_SUBSTITUTION, _BACKTICK_SUBSTITUTION):
            for body in pattern.findall(segment):
                if not body.strip():
                    continue
                sub_error = check_command_paths(
                    body, current, roots, environment, depth=depth + 1
                )
                if sub_error:
                    return sub_error

        exec_error = _check_find_exec(segment, current, roots, environment, depth)
        if exec_error:
            return exec_error

        cd_index = _cd_command_index(tokens)
        if cd_index is not None:
            # cd 的目标已由 _apply_cd 结合当前目录校验；不能再按"cd 之后的
            # 新目录"重复解析一遍（`cd ..` 会因此被误判为越界）。
            subshell = separator in ("|", "&") or came_from_pipe
            cd_error, next_cwd = _apply_cd(
                tokens,
                current,
                roots,
                environment,
                cd_index=cd_index,
                # 子 shell 的 OLDPWD 继承自父级但后续 cd 不回传，cd - 不按
                # 外层记录解析，仍走 fail-closed
                previous=None if subshell else previous,
            )
            if cd_error:
                return cd_error
            if next_cwd is None:
                return (
                    "shell command changes working directory in a way that "
                    "cannot be verified inside the sandbox"
                )
            # 管道/后台段内的 cd 不影响外层后续段的 cwd（``cd sub | cat ;
            # cat ../x`` 不能借"进入子目录"让越界路径通过校验）
            if not subshell:
                previous, current = current, next_cwd
            continue

        for token in tokens:
            candidate = _strip_flags(
                token,
                cmd_flags=cmd_flags,
                env=environment,
                cwd=current,
            )
            if candidate is None:
                continue
            error = _check_token(candidate, current, roots, environment, depth)
            if error:
                return error
    return None


_COMMAND_POSITION_KEYWORDS = frozenset(
    {"do", "then", "else", "elif", "if", "while", "until", "!", "{"}
)


def _is_cd_like(token: str) -> bool:
    match = _CD_COMMANDS.match(token)
    if match is None:
        return False
    return _is_cd_inline_path(match.group("inline") or "")


def _cd_command_index(tokens: list[str]) -> int | None:
    """段内**命令位置**的 cd 索引；参数位置的 cd（``echo cd``、``man cd``、
    ``cat ../secret.txt cd.``）不是目录切换——既不按 cd 处理，也不能让它的
    存在跳过本段其余 token 的校验（后者是可静态推导的越界读取）。"""
    if _is_cd_like(tokens[0]):
        return 0
    if (
        len(tokens) >= 2
        and tokens[0].lower() in _COMMAND_POSITION_KEYWORDS
        and _is_cd_like(tokens[1])
    ):
        # `{ cd ..` / `then cd ..` / `do cd ..`：控制关键字后的首 token 也是
        # 命令位置
        return 1
    return None


class HardenedLocalShellOperation(ShellOperation):
    """LOCAL shell：在 SDK 绝对路径校验之外补齐相对路径/变量/命令内 cd。"""

    # 本次调用显式传入的 environment（execute_cmd 家族入口暂存，供静态
    # 校验展开变量用；并发调用各自绑定独立 token，互不串扰）
    _explicit_environment: contextvars.ContextVar[dict[str, str | None] | None] = (
        contextvars.ContextVar("jw88_explicit_env", default=None)
    )

    def _sandbox_environment(self) -> dict[str, str]:
        """取本工具调用实际生效的环境（含 execution_environment 覆盖）。

        静态校验必须按命令执行时看到的变量值展开：``execute_cmd(environment=...)``
        的覆盖在 SDK 里由 ``execution_environment_overlay()`` 求值，与命令
        执行用的是同一层，这里取同样的合并结果，避免"分析用 os.environ、
        执行用覆盖值"的不一致造成漏判或误拒。
        """
        try:
            from openjiuwen.core.sys_operation.execution_environment import (
                execution_environment_overlay,
            )
            from openjiuwen.core.sys_operation.local.utils import OperationUtils

            explicit = self._explicit_environment.get()
            overlay = execution_environment_overlay(explicit)
            merged = OperationUtils.prepare_environment(overlay)
            return {str(key): str(value) for key, value in merged.items()}
        except Exception:  # noqa: BLE001 - 取不到覆盖环境时退回宿主环境
            logger.debug("sandbox env overlay unavailable; using host env")
            return _environment_view()

    async def _checked_execute(self, method, command, **kwargs):
        """暂存显式 environment 后执行，保证静态校验看到同一份覆盖。"""
        token = self._explicit_environment.set(kwargs.get("environment"))
        try:
            return await method(command, **kwargs)
        finally:
            self._explicit_environment.reset(token)

    async def execute_cmd(self, command: str, **kwargs):  # noqa: D401
        return await self._checked_execute(super().execute_cmd, command, **kwargs)

    async def execute_cmd_stream(self, command: str, **kwargs):  # noqa: D401
        # 生成器体内才设置 token：super() 的校验发生在首次迭代时
        token = self._explicit_environment.set(kwargs.get("environment"))
        try:
            async for chunk in super().execute_cmd_stream(command, **kwargs):
                yield chunk
        finally:
            self._explicit_environment.reset(token)

    async def execute_cmd_background(self, command: str, **kwargs):  # noqa: D401
        token = self._explicit_environment.set(kwargs.get("environment"))
        try:
            return await super().execute_cmd_background(command, **kwargs)
        finally:
            self._explicit_environment.reset(token)

    def _check_shell_sandbox(  # noqa: D401
        self, command: str, actual_cwd: Path
    ) -> str | None:
        error = super()._check_shell_sandbox(command, actual_cwd)
        if error:
            return error
        roots = self._get_sandbox_roots()
        if not roots:
            return None
        try:
            return check_command_paths(
                command, actual_cwd, roots, env=self._sandbox_environment()
            )
        except Exception:  # noqa: BLE001 - 分析失败必须拒绝，不能放行
            logger.warning(
                "shell sandbox path analysis failed; command denied", exc_info=True
            )
            return "shell sandbox path analysis failed"


def install_local_shell_sandbox_guard() -> None:
    """注册加固版 LOCAL shell operation（进程内幂等）。"""
    global _INSTALLED
    if _INSTALLED:
        return
    OperationRegistry.register(
        HardenedLocalShellOperation,
        name="shell",
        mode=OperationMode.LOCAL,
        description="local shell operation (jiuwenswarm sandbox hardening)",
    )
    _INSTALLED = True


__all__ = [
    "HardenedLocalShellOperation",
    "check_command_paths",
    "install_local_shell_sandbox_guard",
]
