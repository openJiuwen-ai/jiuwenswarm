"""Approval transfers preserve the shared policy and the owning shell's literals."""

import base64
from copy import deepcopy
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.host import ToolPermissionHost
from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
from jiuwenswarm.server.runtime.runtime_guard_bridge import RuntimeApprovalRequests, WindowsGuardExecution
from jiuwenswarm.server.runtime.runtime_guard_policy import evaluate_resource, program_policy_args, program_tool_args


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_session_overlay_upsert_keeps_confirmed_runtime_handoff(tmp_path, changed):
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import build_operation_grants
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import apply_session_permissions_overlay

    config = {"enabled": True, "package_builtin_rules": False, "tools": {"bash": "ask"}}
    args = {"command": 'rm old.txt && echo "after" && ls -la', "workdir": str(tmp_path), "shell_type": "bash"}
    existing = build_operation_grants("bash", args, config, tmp_path, mode="allow_with_scope", scope="subcommands")
    live = apply_session_permissions_overlay(config, {"approval_overrides": existing})

    def save(_snapshot, *, approval_grants, **_kwargs):
        nonlocal live
        # The host upserts existing IDs in place; a repeated echo/ls retains its position.
        live = apply_session_permissions_overlay(live, {"approval_overrides": approval_grants})
        assert _snapshot == live  # SDK and host must agree before refreshing, too.
        return True

    rail = PermissionInterruptRail(config=deepcopy(live), host=ToolPermissionHost(
        resolve_workspace_dir=lambda: tmp_path, get_permissions_snapshot=lambda **_kwargs: deepcopy(live),
        persist_session_allow_rule=save))
    args = {**args, "command": 'rm new.txt && echo "after" && ls -la'}
    call = ToolCall(id="call", name="bash", type="function", arguments=json.dumps(args))
    ctx = SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "s"))
    assert type(await rail.resolve_interrupt(ctx, call, None)).__name__ == "InterruptResult"
    assert type(await rail.resolve_interrupt(ctx, call, {
        "approved": True, "auto_confirm": True, "persist_allow": False})).__name__ == "ApproveResult"
    if changed:
        live["tools"]["bash"] = "deny"
    receipt = rail.take_runtime_approval("s", "call", "bash", args, include_operation=True)
    assert bool(receipt) is not changed
    if receipt:
        assert receipt["operation"]["command"] == args["command"]


async def handoff(tmp_path, args, config):
    engine = PermissionEngine(config, workspace_root=tmp_path / "workspace")
    rail = PermissionInterruptRail(engine=engine,
        host=ToolPermissionHost(resolve_workspace_dir=lambda: tmp_path / "workspace"))
    call = ToolCall(id="call", name="bash", type="function", arguments=json.dumps(args))
    await rail.resolve_interrupt(SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "s")), call,
        {"approved": True, "auto_confirm": False, "authorization_mode": "allow", "authorization_scope": "exact"})
    receipt = rail.take_runtime_approval("s", "call", "bash", args, include_operation=True)
    cards, registry = [], RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "unused.dll",
        directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    return receipt, execution, cards


@pytest.mark.asyncio
async def test_legacy_display_access_transfers_as_read(tmp_path):
    target = tmp_path / "data.txt"
    target.write_text("test")
    args = {"command": f"cat {target.as_posix()};", "shell_type": "bash", "workdir": str(tmp_path)}
    receipt, execution, cards = await handoff(tmp_path, args,
        {"enabled": True, "package_builtin_rules": False, "external_directory": "ask"})
    assert any(action == "access" for _path, action in receipt["accesses"])
    execution.seed_approved_operation(receipt)
    assert await execution.check_access(123, str(target), 1)
    for path, action in receipt["accesses"]:
        if action == "access":
            normalized_path = str(execution.file_path(path))
            for runtime_action in ("read", "write", "exec"):
                assert execution.context.matches({"kind": "file", "accesses": [(normalized_path, runtime_action)]},
                    execution_id=execution.context.execution_id,
                    policy_version=execution.context.policy_version) is (runtime_action == "read")
            assert await execution.check_access(123, path, 1)
    assert not cards
    await execution.close()


@pytest.mark.asyncio
async def test_access_read_transfer_does_not_override_explicit_deny(tmp_path):
    from tests.unit_tests.agentserver.test_runtime_guard_bridge import make_execution

    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("DENY must not ask")),
                                       RuntimeApprovalRequests(), read="deny")
    execution.seed_approved_accesses([(str(target), "access")])
    assert execution.context.matches({"kind": "file", "accesses": [(str(target), "read")]},
        execution_id=execution.context.execution_id, policy_version=execution.context.policy_version)
    assert not await execution.check_access(123, str(target), 1)
    await execution.close()


@pytest.mark.asyncio
async def test_file_confirmation_cannot_outlive_its_policy_version(tmp_path, monkeypatch):
    from tests.unit_tests.agentserver.test_runtime_guard_bridge import make_execution

    registry = RuntimeApprovalRequests()

    async def emit(event):
        assert registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True))

    target, execution = make_execution(tmp_path, emit, registry)
    approve = execution._approve

    async def confirm_then_reload(*args, **kwargs):
        outcome = await approve(*args, **kwargs)
        assert outcome
        config = deepcopy(execution.engine().config)
        config["file_guard"]["paths"][0]["read"] = "deny"
        execution.engine().update_config(config)
        execution._policy()
        return outcome

    monkeypatch.setattr(execution, "_approve", confirm_then_reload)
    try:
        assert not await execution.check_access(123, str(target), 1)
    finally:
        await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("move,shell", [("mv", "bash"), ("move", "cmd")])
async def test_move_handoff_covers_runtime_rename_without_losing_deny(tmp_path, move, shell):
    source, target = tmp_path / "source.txt", tmp_path / "target.txt"
    source.write_text("test")
    args = {"command": f'{move} "{source.as_posix()}" "{target.as_posix()}"',
            "shell_type": shell, "workdir": str(tmp_path)}
    config = {"enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "ask", "write": "ask", "exec": "allow"}}}
    receipt, execution, cards = await handoff(tmp_path, args, config)
    assert (str(source), "delete") in receipt["accesses"]
    execution.seed_approved_operation(receipt)
    assert await execution.check_file_batch(123, [(str(source), 8), (str(target), 2)])
    assert not cards
    config = deepcopy(execution.engine().config)
    config["file_guard"]["paths"] = [{"path": str(source), "write": "deny"}]
    execution.engine().update_config(config)
    assert not await execution.check_file_batch(123, [(str(source), 8), (str(target), 2)])
    assert not cards
    await execution.close()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows file identity applies here")
async def test_linked_file_approval_is_bound_to_the_observed_identity(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import runtime_guard_bridge
    from jiuwenswarm.server.runtime.win_file_identity import WindowsFileIdentity

    target = tmp_path / "path.txt"
    other_name = tmp_path / "other.txt"
    names = tuple(sorted((target.resolve(), other_name.resolve())))
    current = WindowsFileIdentity(1, "original-id", names)
    monkeypatch.setattr(runtime_guard_bridge, "read_file_identity", lambda _path: current)
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
                       "paths": [{"path": str(other_name), "write": "ask"}]}}, workspace_root=tmp_path)
    registry, cards = RuntimeApprovalRequests(), []

    async def emit(event):
        nonlocal current
        cards.append(event)
        assert event["resource"]["can_remember"] is False
        if len(cards) == 1:
            current = WindowsFileIdentity(1, "different-id", names)
        assert registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True))

    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "unused.dll",
        directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry)
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    try:
        assert not await execution.check_access(123, str(target), 2)
        assert await execution.check_access(123, str(target), 2)
        assert len(cards) == 2
        assert await execution.check_access(123, str(target), 2)
        assert len(cards) == 2
    finally:
        await execution.close()


@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
def test_native_program_arguments_are_powershell_literals(tmp_path, shell):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f"{shell} unavailable")
    subject = {"exe": str(tmp_path / "App Space" / "tool.exe"),
               "argv": ["a&b", "x y", 'q"z', "it's", "$env:SECRET", "", "-flag", "semi;colon"],
               "cwd": str(tmp_path)}
    args = program_tool_args(subject, "powershell", "powershell")
    encoded = base64.b64encode(args["command"].encode()).decode()
    script = f"$text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'));" + """
        $tokens=$null; $errors=$null
        $ast=[System.Management.Automation.Language.Parser]::ParseInput($text,[ref]$tokens,[ref]$errors)
        if($errors.Count){throw ($errors.Message -join ';')}
        $command=$ast.EndBlock.Statements[0].PipelineElements[0]
        if($command.InvocationOperator -ne 'Ampersand'){throw 'Missing invocation operator'}
        @($command.CommandElements | ForEach-Object {
            if($_ -isnot [System.Management.Automation.Language.StringConstantExpressionAst]){throw 'Not literal'}
            $_.Value
        }) | ConvertTo-Json -Compress
    """
    result = subprocess.run([executable, "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, encoding="utf-8", timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [subject["exe"], *subject["argv"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["powershell", "core.powershell", "mcp_exec_command"])
@pytest.mark.parametrize("argv", [["a"], ["a&b", "x y", 'q"z', "it's", "$env:SECRET", "", "semi;colon"]])
async def test_native_powershell_program_does_not_add_an_ast_ask(tmp_path, source, argv):
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": {source: "allow"},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}},
        workspace_root=tmp_path)
    subject = {"kind": "program", "exe": str(tmp_path / "App Space" / "app.exe"),
               "argv": argv, "cwd": str(tmp_path), "source_shell": "powershell"}
    result = await evaluate_resource(engine, subject, source_tool=source)
    assert result.is_allowed, (result.permission, result.matched_rule)


@pytest.mark.asyncio
@pytest.mark.parametrize("deny", ["tool", "exec", "command"])
async def test_native_powershell_program_keeps_explicit_denials(tmp_path, deny):
    config = {"enabled": True, "package_builtin_rules": False, "tools": {"powershell": "allow"},
              "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}}
    if deny == "tool":
        config["tools"]["powershell"] = "deny"
    elif deny == "exec":
        config["file_guard"]["defaults"]["exec"] = "deny"
    else:
        config["rules"] = [{"tools": ["powershell"], "pattern": r"re:.*app\.exe.*", "action": "deny"}]
    subject = {"kind": "program", "exe": str(tmp_path / "app.exe"), "argv": ["a&b"],
               "cwd": str(tmp_path), "source_shell": "powershell"}
    assert (await evaluate_resource(PermissionEngine(config, workspace_root=tmp_path), subject,
                                    source_tool="powershell")).is_denied


@pytest.mark.asyncio
async def test_program_host_keeps_powershell_invocation_text(tmp_path, monkeypatch):
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult
    from tests.unit_tests.agentserver.test_runtime_guard_manager import assembled_manager

    owner, rail = assembled_manager(tmp_path, monkeypatch,
        {"permissions": {"enabled": True, "package_builtin_rules": False}})
    rail.evaluate_runtime_permission = AsyncMock(return_value=PermissionResult(PermissionLevel.ALLOW))
    subject = {"kind": "program", "exe": str(tmp_path / "App Space" / "app.exe"), "argv": ["a&b", "it's"],
               "cwd": str(tmp_path), "source_tool": "powershell", "source_shell": "powershell"}
    await owner.program_decision(subject, PermissionResult(PermissionLevel.UNDETERMINED),
        session=SimpleNamespace(get_session_id=lambda: "runtime-session"), tool_call_id="parent", execution_id="exec")
    ctx, call, _result = rail.evaluate_runtime_permission.await_args.args
    host_args = json.loads(call.arguments)
    assert host_args == program_tool_args(subject)
    assert host_args["command"].startswith("& ")
    assert ctx.inputs.tool_args == host_args and call.name == "powershell"


def test_powershell_script_is_not_rewritten_as_native_argv(tmp_path):
    script = "& 'C:/Tools/app.exe' 'a&b'"
    subject = {"exe": "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
               "argv": ["-NoProfile", "-Command", script], "cwd": str(tmp_path)}
    original = deepcopy(subject)
    for build in (program_tool_args, program_policy_args):
        assert build(subject)["command"] == script
    assert subject == original


@pytest.mark.asyncio
async def test_approved_root_url_matches_winhttp_without_allowing_other_requests(tmp_path):
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import operation_subject

    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
                              "net_guard": {"enabled": True, "defaults": "ask"}})
    execution = WindowsGuardExecution(session_id="s", tool_call_id="call", dll=tmp_path / "unused.dll",
        directory=tmp_path, engine=lambda: engine, emit=AsyncMock(side_effect=AssertionError("Already approved")))
    execution.job = SimpleNamespace(contains=lambda pid: pid == 123, close=lambda: None)
    subject = operation_subject("mcp_fetch_webpage", {"url": "https://example.test"}, {})
    execution.seed_approved_operation({"operation": subject, "accesses": []})
    assert await execution.check_resource(123, {"kind": "url", "url": "https://example.test/"})
    assert not execution.context.matches({"kind": "url", "url": "https://example.test/other"},
        execution_id=execution.context.execution_id, policy_version=execution.context.policy_version)
    await execution.close()


@pytest.mark.parametrize("shell,command", [("powershell", "Write-Output 'a&b'"),
    ("bash", "printf '%s' 'a&b'"), ("cmd", "echo test")])
def test_local_and_acl_launchers_keep_the_same_shell_script(tmp_path, shell, command):
    from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation
    from openjiuwen.core.sys_operation.shell import ShellType
    from openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox import JiuwenBoxShellProvider

    if shell == "cmd" and sys.platform != "win32":
        pytest.skip("CMD requires Windows")
    local, use_shell, resolved_shell = ShellOperation._resolve_execution_plan(command, ShellType(shell))
    if use_shell:
        # The LOCAL create_subprocess_shell boundary uses the host CMD launcher.
        assert resolved_shell == "cmd" and isinstance(local, str)
        local = ["cmd", "/c", local]
    acl = JiuwenBoxShellProvider._shell_argv(command, shell)
    for plan in (local, acl):
        subject = {"exe": plan[0], "argv": plan[1:], "cwd": str(tmp_path)}
        args = program_tool_args(subject, source_shell=shell)
        assert args["command"] == command
        assert args["shell_type"] == shell
