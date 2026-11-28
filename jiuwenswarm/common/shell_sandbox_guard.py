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
    r"(?i)^(cd|chdir|pushd|popd|set-location)(?P<inline>.*)$"
)
_LAUNCHER = r"(?:start(?:\.exe)?|call|xargs|env|timeout|nohup|sudo|exec|command)"
_WRAPPER_SHELL = (
    r"(?P<shell>powershell(?:\.exe)?|pwsh(?:\.exe)?|cmd(?:\.exe)?|"
    r"bash(?:\.exe)?|sh(?:\.exe)?|zsh)"
)
_WRAPPER_SCRIPT = re.compile(
    rf"""(?isx)
    ^\s*
    ["']?(?:[^\s"'\\/]+[\\/])*          # wrapper 前的目录部分
    (?:
        {_LAUNCHER}
        (?:\s+(?:"[^"]*"|'[^']*'|/\S+|-\S+))*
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
# -ExecutionPolicy 歧义，PowerShell 不接受）。
_PS_ENCODED_COMMAND = re.compile(
    r"(?i)(?:powershell|pwsh)(?:\.exe)?[^\r\n]*?\s-"
    r"(?:en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|"
    r"encodedcomm|encodedcomma|encodedcomman|encodedcommand)(?=\s|:|$)"
)
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")
_BACKTICK_SUBSTITUTION = re.compile(r"`([^`]*)`")
_REDIRECTION_PREFIX = re.compile(r"^[0-9&]?>>?")
_WINDOWS_SHORT_FLAG = re.compile(r"/[A-Za-z][\w-]*")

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
_DRIVE_ABSOLUTE = re.compile(r"^[A-Za-z]:")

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
    """
    unresolved = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        value = _lookup_var(match.group(1), env, cwd)
        if value is None:
            unresolved = True
            return match.group(0)
        return value

    text = _PS_ENV.sub(_replace, text)
    text = _BASH_BRACE_ENV.sub(_replace, text)
    text = _BASH_ENV.sub(_replace, text)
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


def _split_segments(command: str) -> list[str]:
    """按命令分隔符切段（引号内的分隔符不切）。"""
    segments: list[str] = []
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
        if char in ("'", '"'):
            quote = char
            buffer.append(char)
            index += 1
            continue
        if command.startswith("&&", index) or command.startswith("||", index):
            segments.append("".join(buffer))
            buffer = []
            index += 2
            continue
        # 括号按分隔符处理：`for %f in (..\x) do type %f`、`echo (..\x)`、
        # `(cmd /c "...")` 里的内容都要被单独切出来校验。
        if char in ";&\n\r|()":
            segments.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    segments.append("".join(buffer))
    return [segment for segment in segments if segment.strip()]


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


def _strip_flags(token: str) -> str | None:
    """把 token 归一成需要校验的路径；纯选项返回 None。"""
    raw = _REDIRECTION_PREFIX.sub("", token).strip()
    if not raw:
        return None
    raw = raw.strip("\"'")
    if not raw:
        return None
    if raw.startswith("-"):
        if "=" in raw:
            # --output=..\escaped.txt / --file=../x
            raw = raw.split("=", 1)[1]
        else:
            # -o../escaped.txt 这类粘连写法：取首个 ".." 之后的部分校验
            offset = raw.find("..")
            if offset < 0:
                return None
            raw = raw[offset:]
    elif os.name == "nt" and _WINDOWS_SHORT_FLAG.fullmatch(raw):
        # cmd 工具选项：/d /s /q
        return None
    raw = raw.strip().strip("\"'")
    return raw or None


def _is_option(token: str) -> bool:
    return token.startswith("-") or (
        os.name == "nt" and _WINDOWS_SHORT_FLAG.fullmatch(token) is not None
    )


def _expand_user(piece: str) -> Path:
    """展开 ``~``；兼容 Windows 风格 ``~\\dir`` 在 POSIX 上的写法。"""
    if piece.startswith("~") and len(piece) > 1 and piece[1] in "\\/":
        piece = "~/" + piece[2:]
    return Path(piece).expanduser()


def _resolve_piece(
    piece: str, cwd: Path, roots: list[Path]
) -> str | None:
    piece = piece.strip().strip("\"'")
    if not piece:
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
    token: str, cwd: Path, roots: list[Path], env: dict[str, str]
) -> str | None:
    if _CMD_DYNAMIC_ENV.search(token):
        # %~dp0/%~f1 等 cmd 批处理动态变量只在批处理里展开为运行时路径，
        # 静态无法求值；出现在路径位置一律拒绝
        return (
            f"command references dynamic batch variable {token!r} that "
            "cannot be resolved inside the sandbox"
        )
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
    tokens: list[str], cwd: Path, roots: list[Path], env: dict[str, str]
) -> tuple[str | None, Path | None]:
    """跟踪段内 cd/Set-Location/pushd；返回 (错误, 新 cwd)。"""
    match = _CD_COMMANDS.match(tokens[0])
    if not match:
        return None, cwd
    inline = match.group("inline") or ""
    if inline and inline[0] not in "\\/.":
        # 前缀相同但不是目录命令，如 "cdrom" 之类
        return None, cwd
    command = match.group(1).lower()
    args = ([inline] if inline else []) + tokens[1:]
    if command == "popd":
        # 目录栈目标无法静态确定
        return None, None
    args = [arg for arg in args if not _is_option(arg)]
    if not args:
        # 裸 `cd` 在 bash 下回到 HOME、在 cmd 下仅打印；无法静态确定
        return None, None
    target = args[0]
    expanded, unresolved = _expand_vars(target, env, cwd)
    if unresolved or not expanded.strip().strip("\"'") or expanded.strip() in ("-",):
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


def _strip_wrapper_value_args(args_prefix: str, script: str) -> str:
    """剥掉 script 开头残留的"flag 值"词（`-ExecutionPolicy Bypass`）。

    ``_WRAPPER_SCRIPT`` 的参数组只吃 ``-flag``/``/flag`` 形态，flag 的独立
    值（如 ``Bypass``）会落到 script 首词。这些值不是命令的一部分，必须
    剥掉，否则真正的命令串（含越界路径）会被引号包裹成单个"文件名"而
    漏判（路径中的 ``..`` 混在带空格的"文件名"里，normpath 不展开）。
    """
    arg_words = args_prefix.split()
    script_words = script.split()
    while arg_words and script_words:
        flag = arg_words[-1].lower()
        if flag not in _WRAPPER_VALUE_FLAGS:
            break
        # args 尾是"自带值"的 flag：script 首词即它的值，剥掉
        script_words = script_words[1:]
        arg_words = arg_words[:-1]
    # 剥掉值后可能露出残留的命令 flag（`-Command`/`-c`//`c`）：
    # 它后面才是真正的脚本串
    while script_words and script_words[0].lower() in _WRAPPER_COMMAND_FLAGS:
        script_words = script_words[1:]
    return " ".join(script_words)


def _check_wrapped_script(
    segment: str,
    cwd: Path,
    roots: list[Path],
    env: dict[str, str],
    depth: int,
) -> str | None:
    """展开 powershell -Command / cmd /c 内嵌脚本后递归校验。

    不要求 wrapper 位于段首：``start cmd /c "..."``、``& cmd /c`` 等同样展开。
    """
    if _PS_ENCODED_COMMAND.search(segment):
        return (
            "powershell encoded command cannot be verified inside the sandbox"
        )
    match = _WRAPPER_SCRIPT.search(segment)
    if not match:
        return None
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
        return None
    if match.group("shell").lower().startswith(("powershell", "pwsh")):
        # PowerShell 反引号转义（`.→.`、`..→..）会遮蔽相对路径，先剥再校验
        script = _strip_ps_escapes(script)
    return check_command_paths(script, cwd, roots, env, depth=depth + 1)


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
    command = _strip_cmd_escapes(command)
    environment = env if env is not None else _environment_view()
    try:
        current: Path | None = Path(os.path.normpath(str(cwd))).resolve(strict=False)
    except OSError:
        return "shell workdir cannot be resolved"

    for segment in _split_segments(command):
        tokens = _tokenize(segment)
        if not tokens:
            continue

        wrapper_error = _check_wrapped_script(
            segment, current, roots, environment, depth
        )
        if wrapper_error:
            return wrapper_error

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

        cd_match = _CD_COMMANDS.match(tokens[0])
        is_cd = cd_match is not None and (
            not cd_match.group("inline") or cd_match.group("inline")[0] in "\\/."
        )
        if is_cd:
            # cd 的目标已由 _apply_cd 结合当前目录校验；不能再按"cd 之后的
            # 新目录"重复解析一遍（`cd ..` 会因此被误判为越界）。
            cd_error, next_cwd = _apply_cd(tokens, current, roots, environment)
            if cd_error:
                return cd_error
            if next_cwd is None:
                return (
                    "shell command changes working directory in a way that "
                    "cannot be verified inside the sandbox"
                )
            current = next_cwd
            continue

        for token in tokens:
            candidate = _strip_flags(token)
            if candidate is None:
                continue
            error = _check_token(candidate, current, roots, environment)
            if error:
                return error
    return None


class HardenedLocalShellOperation(ShellOperation):
    """LOCAL shell：在 SDK 绝对路径校验之外补齐相对路径/变量/命令内 cd。"""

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
            return check_command_paths(command, actual_cwd, roots)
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
