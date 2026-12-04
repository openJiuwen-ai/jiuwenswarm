"""Invocation-local adapters for the existing core Bash tool (not a sandbox)."""

from __future__ import annotations

import os
import logging
import re
import sys
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.tool.schema import ToolOutput
from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
from openjiuwen.core.sys_operation.base import OperationMode
from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation
from openjiuwen.core.sys_operation.shell import ShellType
from openjiuwen.core.sys_operation.shell_process_registry import (
    consume_shell_session_cancelled, kill_shell_processes_for_session,
    reset_shell_session_id, set_shell_session_id,
)
from openjiuwen.harness.schema.build_context import parent_sys_operation
from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, register_tool_provider
from openjiuwen.harness.tools.shell.bash import BashTool

from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError
from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import _kill_children, _stop_process
from jiuwenswarm.server.jiuwenmate.cli_group_commands import UnsafeGroupRead, parse_group_read
from jiuwenswarm.agents.harness.common.prompt.shell_environment import (
    build_shell_environment_prompt, get_shell_capabilities,
)

_KEY = "jiuwenmate.bash_runtime"
PROVIDER = "jiuwenmate.bash"
WEB_FETCH_PROVIDER = "core.web_fetch"


async def shell_environment_guidance(language: str = "cn") -> str:
    """Describe the execution host using the existing bounded, cached Shell probe."""
    os_type = sys.platform
    capabilities = await get_shell_capabilities(os_type)
    environment = build_shell_environment_prompt(language, os_type, capabilities=capabilities)
    if language == "cn":
        default = (
            "Windows 的 auto 根据命令特征选择 Shell，未识别时使用 cmd。"
            if os_type.startswith("win") else "当前平台的 auto 使用 /bin/sh，不代表用户的登录 Shell。"
        )
        return (
            f"# 运行环境\n\n## 平台与 Shell\n\n- 当前执行平台：`{os_type}`。"
            "命令运行在 Agent 所在主机，消息渠道和用户客户端不决定命令环境。\n\n"
            f"{environment}\n\n"
            "- `bash` 是工具名，不保证命令由 Bash 执行。" + default + "\n"
            '- Bash 专属语法显式指定 `shell_type="bash"`；PowerShell cmdlet 指定 '
            '`shell_type="powershell"`；CMD 语法仅在 Windows 使用 `shell_type="cmd"`。\n'
            "- 不依赖 auto 猜测 heredoc（<<）或脚本类型；确认目标 Shell 可用，再明确选择。"
            "路径必须匹配当前主机及所选 Shell，不照搬另一操作系统的路径。"
        )
    default = (
        "On Windows, auto selects a Shell from command syntax and falls back to cmd for unrecognized commands."
        if os_type.startswith("win") else "On this platform, auto uses /bin/sh, not the user's login Shell."
    )
    return (
        f"# Runtime Environment\n\n## Platform and Shell\n\n- Execution platform: `{os_type}`. "
        "Commands run on the Agent host; neither the message channel nor the user's client selects the Shell.\n\n"
        f"{environment}\n\n- `bash` is the tool name, not a guarantee of Bash execution. {default}\n"
        '- Select `shell_type="bash"` for Bash-specific syntax and `shell_type="powershell"` for PowerShell '
        'cmdlets. Use `shell_type="cmd"` for CMD syntax only on Windows.\n'
        "- Do not rely on auto to infer heredoc (<<) or script syntax. Confirm the Shell is available and select it "
        "explicitly. Paths must match the execution host and selected Shell, not another operating system."
    )


_CLI_SHARING_GUIDANCE = (
    "飞书群消息、消息详情和消息附件的 CLI 读取会由宿主检查来源，并在跨群时暂停当前 Bash 调用等待所有者审批。"
    "批准后原调用返回冻结的获批结果，附件导入本 Session 的 imports；不要自行批准或改用其他命令绕过拒绝。"
    "请使用单条明确的 lark-cli 读取命令，不混入重定向、管道、动态参数或其他脚本；这类命令无法确认范围时不会执行。"
    "完全访问不跳过跨群业务审批，文档、日历和授权等其他 CLI 功能仍按原方式使用。"
)
BASH_PROMPT = (
    "\n\n# 命令使用约定（非技术隔离）\n\n"
    "可以使用 bash 运行必要的脚本和已准备的 CLI，默认工作目录为本次 Session 的私有草稿目录。"
    "普通中间文件直接放在本次 Session 目录；只有 Lark Slides 专用计划、截图等放在其中的 `.lark-slides/`。"
    "最终交付文件放到本 Session 的 `sessions/<session_id>/output/`，并用 `share_file` 登记该目录下的工作空间相对路径。"
    "按本次执行注入的目录说明操作文件；不访问其他同事、个人版目录、宿主配置、数据库、群公共消息库，"
    "文件工具使用工作空间相对路径；Bash 只使用本次执行指定的 Session 目录与 `JIUWENMATE_OUTPUT_DIR`。"
    "不要使用其他绝对路径、..、符号链接或脚本绕过原工具的权限拒绝和版本冲突。"
    "sessions/ 中只使用本次 Session 的草稿和 output，不访问其他会话；普通文件操作优先使用文件工具。"
    "不读取、显示或复制 Secret、Token 和认证配置；不全局安装依赖。飞书用户授权只按 Skill 为当前 Agent 的独立 CLI profile 完成，"
    "不借用其他 Agent 或个人版登录态，也不切换到其他飞书用户。"
    "飞书应用级操作默认使用 bot；读取个人日历等用户资源时，按 lark-shared 与 lark-calendar Skill 的说明，"
    "在当前同事独立的 Lark CLI 配置中完成一次用户登录，并显式使用 --as user。"
    "Agent 工具无法在同一轮等待用户授权：按 Skill 指引用非阻塞登录获取验证链接，只把链接交给用户；"
    "用户完成授权并再次发消息后，再核验登录状态并继续，不要启动会被中断的长轮询。"
    "同一同事的用户登录态在其私聊和群聊间共享；群内查询直接在当前群回复，群成员均可见，不另发确认卡片。"
    "不要读取、显示或复制 Token、用户认证文件或 Secret。"
    "只能使用宿主为当前同事准备的飞书应用。命令超时或回执缺失表示结果未知，不自动重复创建文档。"
    "后台启动不表示完成；执行结束时后台命令会清理。文档创建成功与请求者获得访问权须分别核实。"
) + _CLI_SHARING_GUIDANCE
FULL_ACCESS_BASH_PROMPT = (
    "\n\n# 命令使用约定\n\n"
    "你可以使用 bash 运行必要的脚本、命令和联网操作。当前员工已启用完全访问，命令与文件工具都受服务进程的 OS 用户权限约束，"
    "不要尝试绕过操作系统权限。执行时仍优先使用本次 Session 草稿目录，最终交付文件放到本 Session 的 `sessions/<session_id>/output/`，"
    "并用 `share_file` 登记该目录下的工作空间相对路径。不要读取、显示或复制 Secret、Token 和认证配置；不全局安装依赖。"
) + _CLI_SHARING_GUIDANCE
WEB_FETCH_PROMPT = (
    "\n\n# 网页读取\n\n"
    "消息中的 http 或 https 链接，先用 fetch_webpage 读取正文，再据此回答。"
    "读取失败时说明工具返回的原因，不要声称没有联网能力。不要用 bash 去访问网页。"
)

HOST_PROMPT_MARKER = "\n\n<!-- jiuwenmate-host-guidance -->"
_LEGACY_WORKSPACE_START = re.compile(
    r"\n\n#{1,2} 办公目录\n\n"
    r"(?=你可以用 list_files 和 read_file 查看办公目录中的文件，用 write_file 和 edit_file 创建或修改文件。)"
)

_HOST_PROMPT_HEADINGS = frozenset({
    "办公目录", "命令使用约定（非技术隔离）", "命令使用约定", "网页读取", "飞书 CLI",
    "已装配技能", "已装配插件", "已装配连接器", "连接器附带说明", "已装配知识",
})


def _refresh_host_prompt(prompt: str, *, has_bash: bool, bash_prompt: str = BASH_PROMPT) -> str:
    """Upgrade owned chapters, keeping custom headings and fenced examples intact."""
    persona, marker, host_prompt = prompt.partition(HOST_PROMPT_MARKER)
    if not marker:
        # Older publications have no marker. The last canonical office block
        # starts the generated suffix; a matching title alone proves no ownership.
        legacy = list(_LEGACY_WORKSPACE_START.finditer(prompt))
        if legacy:
            start = legacy[-1].start()
            persona, host_prompt = prompt[:start], prompt[start:]
        else:
            persona, host_prompt = prompt, ""
    lines = host_prompt.splitlines(keepends=True)
    boundaries: list[tuple[int, str]] = []
    fence = ""
    for index, line in enumerate(lines):
        match = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if match:
            marker, suffix = match.groups()
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and not suffix.strip():
                fence = ""
            continue
        if fence:
            continue
        heading = re.match(r"^#{1,2} (.+?)\r?\n?$", line)
        if heading:
            title = heading.group(1)
            boundaries.append((index, title))
            if title in _HOST_PROMPT_HEADINGS and line.startswith("## "):
                lines[index] = line[1:]
        elif line.startswith("<!-- jm-feishu-cli -->"):
            boundaries.append((index, ""))
    found_bash = False
    for position in reversed(range(len(boundaries))):
        start, title = boundaries[position]
        if has_bash and title in {"命令使用约定（非技术隔离）", "命令使用约定"}:
            end = boundaries[position + 1][0] if position + 1 < len(boundaries) else len(lines)
            lines[start:end] = [bash_prompt.lstrip("\n") + "\n\n"]
            found_bash = True
    prompt = "".join(lines)
    if has_bash and not found_bash:
        prompt += bash_prompt
    if WEB_FETCH_PROMPT not in prompt:
        prompt += WEB_FETCH_PROMPT
    return persona + HOST_PROMPT_MARKER + prompt


def _without_web_fetch(tools: list[Any]) -> list[Any]:
    return [item for item in tools if not (isinstance(item, dict) and item.get("type") == WEB_FETCH_PROVIDER)]


def with_bash_tool(fields: dict[str, Any]) -> dict[str, Any]:
    tools = list(fields.get("tools") or [])
    if any(item.get("type") in {PROVIDER, "core.bash"} or item.get("name") == "bash" for item in tools):
        raise PersistentAgentError("a plugin conflicts with the built-in bash tool", code="INVALID_CONFIG")
    # Build selected plugin tools together so their actual model-facing names
    # can be checked before core registers any of this Invocation's instances.
    # fetch_webpage is built in the same pass; its model-facing name must not collide.
    nested = [*_without_web_fetch(tools), {"type": WEB_FETCH_PROVIDER}]
    return {**fields, "tools": [{"type": PROVIDER, "params": {"tools": nested}}]}


def refresh_builtin_tools(fields: dict[str, Any]) -> dict[str, Any]:
    """Refresh host tools and command guidance without republishing user drafts."""
    tools = fields.get("tools")
    updated: list[Any] | Any = tools
    if isinstance(tools, list):
        updated = []
        for item in tools:
            if isinstance(item, dict) and item.get("type") == "jiuwenmate.personal_calendar":
                continue
            if not isinstance(item, dict) or item.get("type") != PROVIDER:
                updated.append(item)
                continue
            params = dict(item.get("params") or {})
            nested = [child for child in (params.get("tools") or [])
                      if not (isinstance(child, dict) and child.get("type") == "jiuwenmate.personal_calendar")]
            if not any(isinstance(child, dict) and child.get("type") == WEB_FETCH_PROVIDER for child in nested):
                nested.append({"type": WEB_FETCH_PROVIDER})
            params["tools"] = nested
            updated.append({**item, "params": params})
    prompt = fields.get("system_prompt") or ""
    has_bash = isinstance(updated, list) and any(
        isinstance(item, dict) and item.get("type") == PROVIDER for item in updated
    )
    bash_prompt = FULL_ACCESS_BASH_PROMPT if fields.get("permission_profile") == "full_access" else BASH_PROMPT
    prompt = _refresh_host_prompt(prompt, has_bash=has_bash, bash_prompt=bash_prompt)
    return {**fields, "tools": updated, "system_prompt": prompt}


def bind_bash_runtime(context, *, office: Path, cli, permission_profile: str = "default", group_cli=None) -> None:
    session_workspace = office / "sessions" / context.execution.session_id
    output_dir = session_workspace / "output"
    context.extras[_KEY] = (session_workspace, output_dir, cli, context.execution, [], permission_profile, group_cli)


def _process_key(execution) -> str:
    return f"jm:{execution.namespace_id}:{execution.agent_id}:{execution.execution_id}"


async def close_bash_runtime(context) -> None:
    if context is not None and _KEY in context.extras:
        execution = context.extras[_KEY][3]
        for tool in context.extras[_KEY][4]:
            await tool.aclose()
        key = _process_key(execution)
        kill_shell_processes_for_session(key)
        consume_shell_session_cancelled(key)


def _has_cmd_chaining_or_substitution(text: str) -> bool:
    """Return True when cmd.exe would run extra commands or expand variables.

    cmd 的引号/转义与 POSIX shell 不同：``"`` 切换引号状态，``^`` 在引号外
    转义下一个字符（``^"`` 是字面引号且**不**切换引号状态，``^&`` 是字面
    ``&``），``;`` 不是分隔符。allowlist 只授权首个 token，这段检查保证
    命令串里不存在会脱离授权范围执行的部分：

    - 引号外的 ``&``/``|``/换行（命令分隔）；
    - ``^`` 转义与引号组合时产生"字面引号不进入引号态"的旁路形态；
    - ``%VAR%`` 在 cmd 引号内仍会展开（``"x %PATH%"`` 输出的就是展开后的
      值），可借变量值夹带操作符；孤立 ``%``（无闭合）与 ``%%`` 是字面量。
    """
    in_double = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "^":
            # 引号内 ^ 是字面量；引号外 ^ 转义下一个字符。被转义的引号是
            # 字面引号，不进入引号态——这本身就是与 POSIX 语义相悖的旁路
            # 形态，allowlist 模式下整体拒绝，不给绕过留组合空间。
            return True
        if in_double:
            if char == '"':
                in_double = False
            elif char == "%" and _has_closing_percent(text, index + 1):
                return True
            index += 1
            continue
        if char == '"':
            in_double = True
        elif char in "&|\r\n(":
            return True
        elif char == "%" and _has_closing_percent(text, index + 1):
            return True
        index += 1
    return False


def _has_closing_percent(text: str, start: int) -> bool:
    """cmd 的 %VAR% 需要成对闭合才展开；孤立 % 与 %% 是字面量。

    闭合判定沿用 cmd 语义：闭合 % 与起始 % 之间必须存在非空白内容
    （``50% off`` 的 % 无闭合，``a%1b`` 的 %1 无闭合，均按字面量放行）。
    """
    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "%":
            return index > start
        if char != " ":
            index += 1
            continue
        return False
    return False


def _has_posix_chaining_or_substitution(text: str) -> bool:
    """Return True when bash/sh would chain commands or substitute output."""
    in_single = False
    in_double = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in "\r\n":
            return True
        if in_single:
            if char == "'":
                in_single = False
            index += 1
            continue
        if in_double:
            if char == "\\" and index + 1 < length and text[index + 1] in '$`"\\':
                index += 2
                continue
            if char == '"':
                in_double = False
            elif char in "`$":
                return True
            index += 1
            continue
        if char == "\\":
            index += 2
            continue
        if char == "'":
            in_single = True
        elif char == '"':
            in_double = True
        elif char in ";&|`" or text[index:index + 2] in ("$(", "<(", ">("):
            return True
        index += 1
    return False


def _has_powershell_chaining_or_substitution(text: str) -> bool:
    """Return True when PowerShell would chain commands or substitute output."""
    in_single = False
    in_double = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\n":
            return True
        if in_single:
            if char == "'":
                in_single = False
            index += 1
            continue
        if in_double:
            if char == "`" and index + 1 < length:
                # `n / `r 展开为换行，等于语句分隔；其余转义保持跳过
                if text[index + 1] in "nr":
                    return True
                index += 2
                continue
            if char == '"':
                in_double = False
            elif char in "`$(":
                return True
            index += 1
            continue
        if char == "`":
            if index + 1 < length and text[index + 1] in "nr":
                # 裸词 `n / `r 同样展开为换行（实测 Write-Output A`nwhoami 换行）
                return True
            index += 2
            continue
        if char == "'":
            in_single = True
        elif char == '"':
            in_double = True
        elif char in ";&|(" or text[index:index + 2] in ("$(",):
            return True
        index += 1
    return False


class _OwnedShell(ShellOperation):
    def __init__(self, config):
        super().__init__("shell", OperationMode.LOCAL, "JiuwenMate Invocation shell", config)
        self.processes = []

    def _check_allowlist(self, command: str) -> bool:
        """按实际执行 Shell 的语义先拒绝串联/替换，再走 core 首 token 校验。

        core 的 ``_check_allowlist`` 只按 POSIX 语义解析引号；Windows cmd 下
        ``^"`` 是字面引号且不进入引号态，其后引号外的 ``&`` 仍是命令分隔符，
        ``echo safe ^" & echo INJECTED ^"`` 会借引号态错位绕过首 token 校验
        执行第二条命令。allowlist 模式授权的是"一条已列名命令"，这里按
        ``_resolve_execution_plan`` 解析出的真实 Shell 选择引号/转义模型，
        任一模型的串联/替换形态都拒绝；模型解析失败时对所有候选模型保守
        拒绝。full_access 档不启用 allowlist，不经过此路径。
        """
        if not getattr(self._run_config, "shell_allowlist", None):
            return True
        text = command.strip()
        if not text:
            return True
        try:
            _, _, shell_name = self._resolve_execution_plan(text, ShellType.AUTO)
        except Exception:
            shell_name = None
        if shell_name == "cmd":
            blocked = _has_cmd_chaining_or_substitution(text)
        elif shell_name in ("bash", "sh"):
            blocked = _has_posix_chaining_or_substitution(text)
        elif shell_name == "powershell":
            blocked = _has_powershell_chaining_or_substitution(text)
        else:
            blocked = (
                _has_posix_chaining_or_substitution(text)
                or _has_powershell_chaining_or_substitution(text)
                or _has_cmd_chaining_or_substitution(text)
            )
        if blocked:
            return False
        return super()._check_allowlist(command)

    async def _create_subprocess(self, command, cwd, env, *, shell_type="auto", background=False, stream=False):
        if parse_group_read(command) is not None:
            raise UnsafeGroupRead("matched group reads must use the host approval adapter")
        process = await super()._create_subprocess(command, cwd, env, shell_type=shell_type,
                                                   background=background, stream=stream)
        if os.name == "nt":
            kill = process.kill

            def kill_tree():
                _kill_children(process.pid)
                kill()

            # Affect only this newly created handle: core's timeout/cancel path
            # otherwise kills cmd.exe alone, leaving its CLI/script running.
            process.kill = kill_tree
        self.processes = [item for item in self.processes if item.returncode is None]
        self.processes.append(process)
        return process

    async def aclose(self):
        for process in self.processes:
            if process.returncode is None:
                await _stop_process(process)
        self.processes.clear()


class _Shell:
    def __init__(self, shell, session_workspace, output_dir, cli, execution):
        self._shell = shell
        self._session_workspace = session_workspace
        self._output_dir = output_dir
        self._cli = cli
        self._execution = execution

    async def aclose(self):
        await self._shell.aclose()

    def _params(self, cwd, environment):
        env = dict(environment or {})
        child = self._cli.shell_environment(self._execution.namespace_id, self._execution.agent_id)
        managed = {"PATH", "LARKSUITE_CLI_CONFIG_DIR", "LARKSUITE_CLI_DATA_DIR"}
        env.update({key: value for key, value in child.items() if key in managed})
        env["JIUWENMATE_OUTPUT_DIR"] = str(self._output_dir)
        for key in os.environ:
            if key.startswith(("LARK_", "FEISHU_", "LARKSUITE_")) and key not in managed:
                env[key] = ""
        directory = str(self._session_workspace) if not cwd else os.fspath(cwd)
        if not os.path.isabs(directory):
            directory = str(self._session_workspace / directory)
        return {"cwd": directory, "environment": env}

    async def execute_cmd(self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"):
        return await self._shell.execute_cmd(command, timeout=timeout, options=options, shell_type=shell_type,
                                              **self._params(cwd, environment))

    async def execute_cmd_stream(
        self, command, *, cwd=None, timeout=300, environment=None, options=None, shell_type="auto"
    ):
        async for chunk in self._shell.execute_cmd_stream(command, timeout=timeout, options=options,
                shell_type=shell_type, **self._params(cwd, environment)):
            yield chunk

    async def execute_cmd_background(self, command, *, cwd=None, environment=None, grace=3.0, shell_type="auto"):
        return await self._shell.execute_cmd_background(command, grace=grace, shell_type=shell_type,
                                                         **self._params(cwd, environment))


class _Operation:
    def __init__(self, parent, shell):
        self._parent, self._shell = parent, shell

    def shell(self):
        return self._shell

    def fs(self):
        return self._parent.fs()


class _PersistentBash(BashTool):
    def __init__(self, operation, session_workspace, execution, language, group_cli=None):
        super().__init__(operation, language=language)
        self._session_workspace, self._execution = session_workspace, execution
        self._group_cli = group_cli

    async def _cli_read(self, inputs):
        from openjiuwen.harness import persistent_agent as core

        command = inputs.get("command", "")
        try:
            plan = parse_group_read(command)
            if plan is None:
                return None
            if self._group_cli is None:
                raise UnsafeGroupRead("当前执行没有可用的群消息授权上下文")
            result = await self._group_cli.execute(self._execution, command, plan)
        except core.GroupContentApprovalRequired as exc:
            from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
            from openjiuwen.core.single_agent.interrupt.response import InterruptKind, InterruptRequest
            from openjiuwen.harness.persistent_agent.tools.group_history import GROUP_SHARE_INTERRUPT_OWNER
            from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmPayload

            raise ToolInterruptException(request=InterruptRequest(
                message="CLI 跨群内容分享需要所有者批准。", payload_schema=ConfirmPayload.to_schema(),
                metadata={"kind": "group_share", "approval_id": exc.approval_id, "origin": "cli_group_read"},
                interrupt_owner=GROUP_SHARE_INTERRUPT_OWNER, interrupt_kind=InterruptKind.CONFIRM,
            )) from None
        except UnsafeGroupRead as exc:
            message = f"群内容读取未执行：{exc}。请使用来源明确的单条 CLI 读取命令。"
            return ToolOutput(
                success=False, data={"content": message, "status": "cli_group_read_blocked"}, error=message
            )
        except Exception as exc:
            logging.getLogger(__name__).warning("CLI sharing failed request=%s error_type=%s",
                                                self._execution.request_id, type(exc).__name__)
            message = "CLI 群内容读取或授权检查失败，未返回候选内容。请检查宿主日志后再决定是否继续。"
            return ToolOutput(
                success=False, data={"content": message, "status": "cli_group_read_failed"}, error=message
            )
        import json

        content = "宿主已处理原 CLI 读取请求：\n" + json.dumps(result, ensure_ascii=False)
        return self._bounded(ToolOutput(success=result.get("ok") is True, data={"content": content},
                                        error=None if result.get("ok") is True else "未获准分享跨群内容"))

    def _inputs(self, inputs):
        # Core's large-output persistence uses a shared temporary directory.
        # Keep this adapter's output inline and bounded instead of sharing files.
        directory = inputs.get("workdir") or str(self._session_workspace)
        if not os.path.isabs(directory):
            directory = str(self._session_workspace / directory)
        return {**inputs, "workdir": directory, "max_output_chars": 0}

    def _build_history_path(self, session):
        return str(self._session_workspace / ".bash-history.json")

    async def aclose(self):
        await self._operation.shell().aclose()

    @staticmethod
    def _bounded(output):
        for key in ("content", "text"):
            if (
                isinstance(output.data, dict)
                and isinstance(output.data.get(key), str)
                and len(output.data[key]) > 20000
            ):
                output.data[key] = output.data[key][:20000] + "\n[输出已截断]"
        if isinstance(output.error, str):
            output.error = output.error[:20000]
        return output

    async def invoke(self, inputs, **kwargs):
        guarded = await self._cli_read(inputs)
        if guarded is not None:
            return guarded
        token = set_shell_session_id(_process_key(self._execution))
        try:
            return self._bounded(await super().invoke(self._inputs(inputs), **kwargs))
        finally:
            reset_shell_session_id(token)

    async def stream(self, inputs, **kwargs):
        guarded = await self._cli_read(inputs)
        if guarded is not None:
            yield guarded
            return
        token = set_shell_session_id(_process_key(self._execution))
        try:
            async for output in super().stream(self._inputs(inputs), **kwargs):
                yield self._bounded(output)
        finally:
            reset_shell_session_id(token)


def build_bash_tool(params: dict[str, Any], context):
    if set(params) - {"tools"} or _KEY not in context.extras:
        raise ValueError("Bash requires a trusted JiuwenMate Invocation")
    session_workspace, output_dir, cli, execution, tools, permission_profile, group_cli = context.extras[_KEY]
    parent = parent_sys_operation(context)
    if parent is not None and parent.mode != OperationMode.LOCAL:
        raise ValueError("JiuwenMate Bash requires the local operation")
    # With enable_sys_operation alone, core creates its default after tool providers.
    # Use an Invocation-local default in that case; explicit parent policy is copied.
    config = LocalWorkConfig() if parent is None else parent._run_config.model_copy(deep=True)
    if not isinstance(config, LocalWorkConfig):
        raise ValueError("Unsupported Bash operation config")
    if permission_profile == "full_access":
        config.shell_allowlist = None
        config.restrict_to_sandbox = False
    elif config.shell_allowlist is not None:
        config.shell_allowlist = [*config.shell_allowlist, "lark-cli", "lark-cli.cmd"]
    operation = SysOperation(SysOperationCard(id=f"jm-bash:{execution.execution_id}", work_config=config))
    shell = _Shell(_OwnedShell(config), session_workspace, output_dir, cli, execution)
    tool = _PersistentBash(
        _Operation(parent or operation, shell), session_workspace, execution, context.language, group_cli
    )
    tools.append(tool)
    from openjiuwen.harness.manifest import ensure_builtin_elements_registered

    ensure_builtin_elements_registered()
    selected = []
    names = {"bash"}
    for declaration in params.get("tools", []):
        spec = BuiltinToolSpec.model_validate(declaration)
        if spec.type == PROVIDER:
            raise PersistentAgentError("recursive bash tool declaration", code="INVALID_CONFIG")
        built = spec.build(language=context.language, context=context)
        for child in (built if isinstance(built, list) else [built]):
            if child is None:
                continue
            card = getattr(child, "card", child)
            if card.name in names:
                raise PersistentAgentError(f"duplicate tool name: {card.name}", code="INVALID_CONFIG")
            names.add(card.name)
            selected.append(child)
    from jiuwenswarm.server.jiuwenmate.media.vision_runtime import office_vision_tools

    office = session_workspace.parent.parent
    from jiuwenswarm.server.jiuwenmate.media.execution_media import SCOPE_KEY

    for child in office_vision_tools(office, language=getattr(context, "language", "cn"), agent_id=execution.agent_id,
                                    image_scope=context.extras.get(SCOPE_KEY)):
        if child.card.name in names:
            raise PersistentAgentError(f"duplicate tool name: {child.card.name}", code="INVALID_CONFIG")
        names.add(child.card.name)
        selected.append(child)
    return [*selected, tool] if selected else tool


register_tool_provider(PROVIDER, build_bash_tool)
