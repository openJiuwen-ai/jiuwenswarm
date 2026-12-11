# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace

from openjiuwen.core.foundation.tool import LocalFunction
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperation, SysOperationCard
from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation

from jiuwenswarm.agents.harness.common.tools import command_tools
from jiuwenswarm.common.security_shell_execution import resolve_shell_cwd, resolve_shell_execution


def make_operation(mode=OperationMode.LOCAL):
    operation = SysOperation(SysOperationCard(id="security-shell-test", mode=mode))
    operation._instances["shell"] = ShellOperation("shell", mode, "test", LocalWorkConfig())
    return operation


def make_context(operation):
    bound = command_tools.create_command_tool(operation, agent_id="security-test")
    manager = SimpleNamespace(_tool_instances={"bash": bound})
    ctx = SimpleNamespace(agent=SimpleNamespace(ability_manager=manager))
    return ctx, SimpleNamespace(name="bash"), bound


def test_bound_tool_restores_real_workdir(tmp_path, monkeypatch):
    monkeypatch.setattr(command_tools, "_resolve_command_workdir", lambda _value: tmp_path)
    ctx, call, _ = make_context(make_operation())
    assert resolve_shell_cwd(ctx, call, {"workdir": str(tmp_path)}) == str(tmp_path)


def test_bound_tool_produces_local_delete_proof_without_executing(tmp_path, monkeypatch):
    monkeypatch.setattr(command_tools, "_resolve_command_workdir", lambda _value: tmp_path)
    ctx, call, bound = make_context(make_operation())
    proof = resolve_shell_execution(ctx, call, {
        "command": "Remove-Item -LiteralPath 'C:\\Temp\\isolated-target.txt'",
        "shell_type": "powershell",
        "workdir": str(tmp_path),
    })
    assert proof is not None
    assert proof.dialect == "powershell"
    assert proof.cwd == tmp_path
    assert bound._operation.mode == OperationMode.LOCAL


def test_plain_local_function_cannot_forge_operation_proof(tmp_path, monkeypatch):
    monkeypatch.setattr(command_tools, "_resolve_command_workdir", lambda _value: tmp_path)
    operation = make_operation()
    ordinary = LocalFunction(command_tools.mcp_exec_command.card, command_tools.mcp_exec_command._func)
    ordinary._operation = operation
    manager = SimpleNamespace(_tool_instances={"bash": ordinary})
    ctx = SimpleNamespace(agent=SimpleNamespace(ability_manager=manager))
    call = SimpleNamespace(name="bash")
    assert resolve_shell_execution(ctx, call, {
        "command": "Remove-Item -LiteralPath 'C:\\Temp\\isolated-target.txt'",
        "shell_type": "powershell",
        "workdir": str(tmp_path),
    }) is None


def test_sandbox_operation_has_cwd_but_no_local_delete_proof(tmp_path, monkeypatch):
    monkeypatch.setattr(command_tools, "_resolve_command_workdir", lambda _value: tmp_path)
    operation = make_operation()
    operation.mode = OperationMode.SANDBOX
    ctx, call, _ = make_context(operation)
    args = {
        "command": "Remove-Item -LiteralPath 'C:\\Temp\\isolated-target.txt'",
        "shell_type": "powershell",
        "workdir": str(tmp_path),
    }
    assert resolve_shell_cwd(ctx, call, args) == str(tmp_path)
    assert resolve_shell_execution(ctx, call, args) is None
