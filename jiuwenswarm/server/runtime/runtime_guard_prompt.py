"""Present authenticated runtime operations through the ordinary Guard prompt."""

from dataclasses import replace
from pathlib import Path

from openjiuwen.harness.security.permission_engine.approve.ask_presentation import (
    build_permission_ask_presentation,
)
from openjiuwen.harness.security.permission_engine.approve.command_identity import native_command_identity
from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

from jiuwenswarm.agents.harness.common.rails.interrupt.permission_prompt import _code_block, build_permission_prompt
from jiuwenswarm.server.runtime.runtime_guard_policy import program_tool_args, program_tool_name, resource_source


_ACTIONS = {"read": "读取", "write": "写入", "delete": "删除", "exec": "执行", "access": "访问"}


def runtime_permission_prompt(subject, result=None, permission_config=None, *, source_tool=None, source_shell=None):
    """Return display fields only; the resource/grant identity stays untouched."""
    result = result if result is not None else PermissionResult(PermissionLevel.ASK)
    kind = subject.get("kind", "file")
    tool = source_tool or resource_source({**subject, "kind": kind})
    args = {}
    operations = ()
    intent = ""
    details = ""
    if kind == "program":
        tool = program_tool_name(subject, source_tool)
        args = program_tool_args(subject, source_tool, source_shell)
        # Shorten only the displayed goal. The full executable and exact argv
        # remain in the command details and in the authenticated resource.
        short_exe = subject["exe"].replace("\\", "/").rsplit("/", 1)[-1]
        short_args = program_tool_args({**subject, "exe": short_exe}, source_tool, source_shell)
        goal = "执行 " + short_args["command"]
        args["description"] = "运行中的程序请求启动子程序"
        details = (f"实际程序：\n\n{_code_block(subject['exe'])}\n\n"
                   "本次审批仅针对程序启动；文件操作将继续按文件访问策略检查。")
        identity = native_command_identity(subject["exe"], subject["argv"], subject["cwd"], args["shell_type"])
        # Use the SDK's implementation-bound operand schemas, not basename
        # guesses, to describe file effects of a native command.
        if identity:
            operations = tuple((path, action, "tool_arg") for path, action in identity["accesses"])
    elif kind == "process":
        intent = "助手想要终止一个进程"
        goal = "终止进程 PID：" + str(subject["pid"])
        args = {"pid": subject["pid"], "description": "运行中的程序请求终止进程"}
    elif kind == "file":
        operations = tuple((path, action, "tool_arg") for path, action in subject["accesses"])
        actions = {action for _, action, _ in operations}
        action = next(iter(actions)) if len(actions) == 1 else "access"
        label = _ACTIONS.get(action, "访问")
        intent = f"助手想要{label}你设备上的文件"
        goal = "；".join(f"{_ACTIONS.get(action, '访问')} {path.replace(chr(92), '/').rsplit('/', 1)[-1]}"
                        for path, action, _ in operations)
        args = {"description": f"运行中的程序请求{label}文件"}
    elif kind == "url":
        intent = "助手想要获取网页内容"
        goal = "访问网址：" + subject["url"]
        args = {"url": subject["url"], "description": "运行中的程序请求访问网址"}
    elif kind == "domain":
        intent = "助手想要解析网络域名"
        goal = "解析域名：" + subject["hostname"]
        args = {"description": "运行中的程序请求解析域名"}
    else:
        intent = "助手想要建立网络连接"
        address = subject["address"]
        endpoint = f"[{address}]:{subject['port']}" if ":" in address else f"{address}:{subject['port']}"
        goal = f"建立 {subject['protocol'].upper()} 连接：{endpoint}"
        args = {"description": "运行中的程序请求建立网络连接"}

    presentation = build_permission_ask_presentation(
        tool, args, result, permission_config,
        workspace=Path(subject["cwd"]) if kind == "program" else None,
    )
    if kind == "program":
        known_paths = {path for path, _, _ in operations}
        operations += tuple((path, "access", "tool_arg") for path in result.external_paths or []
                            if path not in known_paths)
    if kind != "program":
        details = _code_block(goal) if kind != "file" else ""
    presentation = replace(
        presentation,
        intent=intent or presentation.intent,
        summary=presentation.summary if kind == "program" else "",
        details=details,
        file_operations=operations,
    )
    title, message = build_permission_prompt(
        tool, args, "",
        {"matched_rule": result.matched_rule, "ask_reason": result.reason},
        permission_config, presentation=presentation,
    )
    return {"title": title, "message": message, "call_goal": " ".join(goal.splitlines()).replace("\\", "/")}
