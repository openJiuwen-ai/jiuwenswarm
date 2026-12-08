"""Resource scope and persistence do not broaden existing permission behavior."""

from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse, PermissionLevel, PermissionResult
from jiuwenswarm.server.runtime.runtime_guard_policy import (
    evaluate_resource, resource_grant, resource_grant_matches, SessionResourceGrants, persist_resource_grant,
    approved_programs, _literal_programs, program_tool_args, require_outside_workspace_delete_approval,
    OUTSIDE_WORKSPACE_DELETE_RULE,
)
from tests.unit_tests.agentserver.test_runtime_guard_bridge import make_execution
from jiuwenswarm.server.runtime.runtime_guard_bridge import RuntimeApprovalRequests


@pytest.mark.asyncio
@pytest.mark.parametrize("net", [
    {"defaults": "deny", "urls": {"203.0.113.1": {"action": "allow"}}},
    {"defaults": {"fetch": "allow"}},
    {"defaults": "deny", "urls": {"203.0.113.1": "ALLOW"}},
    {"defaults": "deny", "urls": {"203.0.113.1:443": "allow"}},
    {"defaults": "deny", "urls": {"203.0.113.*": "ask"}},
    {"defaults": "deny", "urls": {"203.0.113.1": "deny"}},
])
async def test_endpoint_decision_is_existing_netguard_decision(tmp_path, net):
    from openjiuwen.harness.security.permission_engine.netguard.net_guard import build_net_guard_checker
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "net_guard": {"enabled": True, **net}})
    expected = build_net_guard_checker(engine.config).check_url("203.0.113.1:443")
    result = await evaluate_resource(engine, {"kind": "endpoint", "address": "203.0.113.1", "port": 443, "protocol": "tcp"})
    assert result.permission.value == (expected.permission.value if expected else "allow")
    assert result.matched_rule == (expected.matched_rule if expected else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("bash,powershell", [("deny", "allow"), ("allow", "deny"), ("allow", "ask")])
async def test_actual_powershell_uses_powershell_rules(tmp_path, bash, powershell):
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "tools": {"bash": bash, "powershell": powershell}}, workspace_root=tmp_path)
    subject = {"kind": "program", "exe": str(tmp_path / "powershell.exe"),
               "argv": ["-NoProfile", "-Command", "Write-Output OK"], "cwd": str(tmp_path)}
    original = await engine.check_permission("powershell", {"command": "Write-Output OK", "shell_type": "powershell"})
    assert (await evaluate_resource(engine, subject)).permission == original.permission


@pytest.mark.asyncio
@pytest.mark.parametrize("source,shell,executable", [("powershell", "powershell", "powershell.exe"),
    ("core.powershell", "powershell", "powershell.exe"), ("mcp_exec_command", "bash", "bash.exe"),
    ("exec_command", "bash", "bash.exe"), ("mcp_exec_command", "powershell", "powershell.exe")])
async def test_trusted_shell_tool_identity_is_preserved(tmp_path, source, shell, executable):
    normalized = "mcp_exec_command" if source == "exec_command" else source
    tools = {"bash": "deny", "powershell": "deny", "core.powershell": "deny", "mcp_exec_command": "deny"}
    tools[normalized] = "allow"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": tools}, workspace_root=tmp_path)
    subject = {"kind": "program", "exe": str(tmp_path / executable), "cwd": str(tmp_path),
               "argv": ["-lc", "echo OK"] if shell == "bash" else ["-Command", "Write-Output OK"]}
    result = await evaluate_resource(engine, subject, source_tool=source, source_shell=shell)
    assert result.is_allowed
    assert program_tool_args(subject, source, shell)["shell_type"] == shell


@pytest.mark.asyncio
async def test_child_batch_delete_keeps_existing_threshold(tmp_path):
    paths = [tmp_path / "a.txt", tmp_path / "b.txt"]
    for path in paths:
        path.write_text("test")
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": {"bash": "allow"},
        "soft_delete": {"enabled": True, "batch_delete_threshold": 2}}, workspace_root=tmp_path)
    subject = {"kind": "program", "exe": str(tmp_path / "rm.exe"), "argv": [str(p) for p in paths], "cwd": str(tmp_path)}
    result = await evaluate_resource(engine, subject)
    assert result.needs_approval and "del_guard:batch_delete" in result.matched_rule
    assert (await evaluate_resource(engine, subject, command_approved=True)).is_allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_runtime_keeps_existing_project_config_confirmation(tmp_path, enabled):
    cards, registry = [], RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    _target, obj = make_execution(tmp_path, emit, registry)
    engine = PermissionEngine({"enabled": enabled, "package_builtin_rules": False}, workspace_root=tmp_path)
    obj.engine = lambda: engine
    a = {"kind": "file", "accesses": [(str(tmp_path / "package.json"), "write")]}
    parent = resource_grant(a, PermissionConfirmResponse(
        approved=True, authorization_mode="allow_with_scope", authorization_scope="parent"))
    obj.seed_approved_operation({"operation": a, "accesses": a["accesses"], "grants": [parent]})
    assert await obj.check_access(123, str(tmp_path / "package.json"), 2)
    assert (await obj.check_access(123, str(tmp_path / "setup.py"), 2)) is (not enabled)
    assert len(cards) == int(enabled)
    await obj.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["read", "write", "exec"])
@pytest.mark.parametrize("decision", ["allow", "ask", "deny"])
async def test_runtime_control_directory_uses_configured_file_rules(tmp_path, action, decision):
    root = tmp_path / "skills"
    target = root / "script.py"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"},
                       "paths": [{"path": str(root), "read": decision, "write": decision, "exec": decision}]}},
        workspace_root=tmp_path)
    result = await evaluate_resource(engine, {"kind": "file", "accesses": [(str(target), action)]})
    assert result.permission.value == decision


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["default", "auto_approve", "full_access"])
async def test_explicit_outside_delete_is_ask_without_charging_writes(tmp_path, profile):
    root = tmp_path / "workspace"
    engine = PermissionEngine({"enabled": profile != "full_access", "package_builtin_rules": False},
                              workspace_root=root)
    if profile == "auto_approve":
        engine.set_permission_checks_active(lambda: False)
    outside = tmp_path / "workspace-evil" / "outside.txt"
    inside = root / "nested" / "inside.txt"
    for target, expected in ((outside, PermissionLevel.ASK), (inside, PermissionLevel.ALLOW),
                             (root, PermissionLevel.ASK)):
        subject = {"kind": "file", "accesses": [(str(target), "delete")]}
        base = await evaluate_resource(engine, subject)
        result = require_outside_workspace_delete_approval(engine, subject, base, event_name="file_delete")
        assert result.permission == expected
        assert (OUTSIDE_WORKSPACE_DELETE_RULE in (result.matched_rule or "")) is (expected == PermissionLevel.ASK)
    write_subject = {"kind": "file", "accesses": [(str(outside), "write")]}
    write_base = await evaluate_resource(engine, write_subject)
    write_result = require_outside_workspace_delete_approval(engine, write_subject, write_base,
                                                              event_name="file_write")
    assert write_result.permission == PermissionLevel.ALLOW


@pytest.mark.asyncio
async def test_outside_delete_requires_a_verified_explicit_event_and_preserves_deny(tmp_path):
    target = tmp_path / "outside.txt"
    engine = PermissionEngine({"enabled": False, "package_builtin_rules": False}, workspace_root=None)
    subject = {"kind": "file", "accesses": [(str(target), "delete")]}
    allowed = PermissionResult(PermissionLevel.ALLOW)
    assert require_outside_workspace_delete_approval(engine, subject, allowed).is_allowed
    assert require_outside_workspace_delete_approval(engine, subject, allowed,
                                                      event_name="file_delete").needs_approval
    denied = PermissionResult(PermissionLevel.DENY, matched_rule="test:deny")
    assert require_outside_workspace_delete_approval(engine, subject, denied,
                                                      event_name="file_delete") is denied


@pytest.mark.asyncio
@pytest.mark.parametrize("command_approved", [False, True])
@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_runtime_skill_program_preserves_sdk_control_plane_deny(tmp_path, command_approved, decision):
    root, exe = tmp_path / "skills", tmp_path / "python.exe"
    subject = {"kind": "program", "exe": str(exe), "argv": [str(root / "session_state.py"), "init"],
               "cwd": str(tmp_path)}
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": {"bash": decision},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}},
        workspace_root=tmp_path, immutable_control_roots=[root])
    expected = await engine.check_permission("bash", program_tool_args(subject), file_accesses=[(exe, "exec")])
    assert expected.is_denied and expected.matched_rule == "immutable_control_plane"
    result = await evaluate_resource(engine, subject, command_approved=command_approved)
    assert result.permission == expected.permission
    assert result.matched_rule == expected.matched_rule


@pytest.mark.asyncio
@pytest.mark.parametrize("command_approved", [False, True])
@pytest.mark.parametrize("decision", ["allow", "ask", "deny"])
async def test_unprotected_runtime_script_keeps_command_rule_and_approval(tmp_path, command_approved, decision):
    subject = {"kind": "program", "exe": str(tmp_path / "python.exe"),
               "argv": [str(tmp_path / "data" / "script.py")], "cwd": str(tmp_path)}
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": {"bash": decision},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}},
        workspace_root=tmp_path, immutable_control_roots=[tmp_path / "skills"])
    result = await evaluate_resource(engine, subject, command_approved=command_approved)
    assert result.permission.value == ("allow" if command_approved and decision == "ask" else decision)


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["once", "once-scoped", "session", "permanent"])
async def test_runtime_file_scope_depends_on_remember_choice(tmp_path, choice):
    cards, registry = [], RuntimeApprovalRequests()
    remember = choice in {"session", "permanent"}

    async def emit(event):
        cards.append(event)
        if len(cards) != 1:
            reply = PermissionConfirmResponse(approved=False)
        else:
            reply = PermissionConfirmResponse(
                approved=True, auto_confirm=remember, persist_allow=choice == "permanent",
                authorization_scope="parent" if choice == "once-scoped" else None,
                authorization_mode="allow_with_scope" if choice == "once-scoped" else None,
            )
        registry.resolve("s", event["request_id"], reply)

    target, obj = make_execution(tmp_path, emit, registry)
    obj.persist = Mock(return_value=True)
    assert await obj.check_access(123, str(target), 2)
    assert await obj.check_access(123, str(target), 2)
    assert len(cards) == 1
    assert (await obj.check_access(123, str(tmp_path / "B.txt"), 2)) is remember
    assert not await obj.check_access(123, str(tmp_path / "B.txt"), 1)
    assert not await obj.check_access(123, str(tmp_path.parent / "outside.txt"), 2)
    assert len(cards) == (3 if remember else 4)
    assert obj.persist.call_count == int(remember)
    if remember:
        assert obj.persist.call_args.kwargs["permanent"] is (choice == "permanent")
    await obj.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("remember", [False, True])
async def test_only_remembered_parent_scope_survives_handoff(tmp_path, remember):
    import json
    from types import SimpleNamespace
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from openjiuwen.harness.security.host import ToolPermissionHost

    registry = RuntimeApprovalRequests()
    async def emit(event):
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    target, obj = make_execution(tmp_path, AsyncMock(side_effect=emit), registry)
    rail = PermissionInterruptRail(engine=obj.engine(), host=ToolPermissionHost(resolve_workspace_dir=lambda: tmp_path / "workspace"))
    args = {"file_path": str(target)}
    call = ToolCall(id="c", name="read_file", type="function", arguments=json.dumps(args))
    state = {}
    session = SimpleNamespace(get_session_id=lambda: "s", get_state=state.get, update_state=state.update)
    await rail.resolve_interrupt(SimpleNamespace(session=session), call, {
        "approved": True, "auto_confirm": remember, "persist_allow": False,
        "authorization_mode": "allow_with_scope", "authorization_scope": "parent",
    })
    receipt = rail.take_runtime_approval("s", "c", "read_file", args, include_operation=True)
    assert json.loads(receipt["grants"][0]["pattern"])["scope"] == ("parent" if remember else "exact")
    obj.seed_approved_operation(receipt)
    assert await obj.check_access(123, str(target), 1)
    assert (await obj.check_access(123, str(tmp_path / "B.txt"), 1)) is remember
    assert obj.emit.await_count == int(not remember)
    await obj.close()


@pytest.mark.asyncio
async def test_once_rename_reuses_exact_joint_receipt_within_execution(tmp_path):
    cards, registry = [], RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=len(cards) == 1))

    source, obj = make_execution(tmp_path, emit, registry)
    destination = str(tmp_path / "destination.txt")
    pair = [(str(source), 8), (destination, 2)]
    try:
        assert await obj.check_file_batch(123, pair)
        assert await obj.check_access(123, str(source), 8)
        assert await obj.check_file_batch(123, pair)
        assert len(cards) == 1
        assert not await obj.check_file_batch(123, [(str(source), 8), (str(tmp_path / "different.txt"), 2)])
        assert len(cards) == 2
    finally:
        await obj.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["exact", "subcommands"])
@pytest.mark.parametrize("has_accesses", [False, True])
async def test_command_handoff_keeps_only_runtime_file_grants(tmp_path, scope, has_accesses):
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import (
        build_operation_grants, operation_subject,
    )

    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("Already approved")),
                                       RuntimeApprovalRequests())
    args = {"command": "echo approved && echo again", "shell_type": "bash", "workdir": str(tmp_path)}
    operation = operation_subject("bash", args, {})
    grants = build_operation_grants("bash", args, {}, mode="allow_with_scope", scope=scope)
    assert grants
    execution.seed_approved_operation({"operation": operation, "grants": grants,
                                      "accesses": [(str(target), "read")] if has_accesses else []})
    assert len(execution.context._grants) == int(has_accesses)
    assert execution.approved_programs
    assert execution.approved_programs_version == execution.context.policy_version
    if has_accesses:
        assert await execution.check_access(123, str(target), 1)
    await execution.close()


@pytest.mark.asyncio
async def test_rm_approval_handoff_preserves_delete_as_distinct_action(tmp_path):
    import json
    import shlex
    from types import SimpleNamespace
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from openjiuwen.harness.security.host import ToolPermissionHost

    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("Already approved")),
                                       RuntimeApprovalRequests())
    target.write_text("temporary test file", encoding="utf-8")
    rail = PermissionInterruptRail(engine=execution.engine(),
                                  host=ToolPermissionHost(resolve_workspace_dir=lambda: tmp_path / "workspace"))
    args = {"command": "rm " + shlex.quote(target.as_posix()), "shell_type": "bash", "workdir": str(tmp_path)}
    call = ToolCall(id="call", name="bash", type="function", arguments=json.dumps(args))
    await rail.resolve_interrupt(SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "s")), call,
        {"approved": True, "auto_confirm": False, "authorization_mode": "allow", "authorization_scope": "exact"})
    receipt = rail.take_runtime_approval("s", "call", "bash", args, include_operation=True)
    assert (str(target), "delete") in receipt["accesses"]
    execution.seed_approved_operation(receipt)
    assert await execution.check_access(123, str(target), 8)
    assert not execution.context.matches({"kind": "file", "accesses": [(str(target), "read")]},
        execution_id=execution.context.execution_id, policy_version=execution.context.policy_version)

    config = deepcopy(execution.engine().config)
    config["file_guard"]["paths"][0]["write"] = "deny"
    execution.engine().update_config(config)
    assert not await execution.check_access(123, str(target), 8)
    await execution.close()


def test_unknown_preapproved_file_action_is_still_rejected(tmp_path):
    target, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests())
    with pytest.raises(ValueError, match="Invalid pre-approved file operation"):
        execution.seed_approved_accesses([(str(target), "unknown_action")])


@pytest.mark.asyncio
async def test_native_literal_argv_does_not_get_shell_path_rewriting(tmp_path):
    import shlex
    import sys
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import build_operation_grants

    args = {"command": shlex.join([Path(sys.executable).as_posix(), "--data", r"C:\literal\data"]),
            "workdir": str(tmp_path), "shell_type": "bash"}
    config = {"enabled": True, "package_builtin_rules": False, "tools": {"bash": "ask"},
              "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}}}
    config["approval_overrides"] = build_operation_grants("bash", args, config)
    engine = PermissionEngine(config)
    base = {"kind": "program", "exe": str(Path(sys.executable).resolve()), "cwd": str(tmp_path)}
    original = {**base, "argv": ["--data", "C:/literal/data"]}
    changed = {**base, "argv": ["--data", r"C:\literal\data"]}
    assert (await evaluate_resource(engine, original, source_tool="bash", source_shell="bash")).is_allowed
    assert (await evaluate_resource(engine, changed, source_tool="bash", source_shell="bash")).needs_approval


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_host_callback_retains_native_binding_and_cleans_up(tmp_path, raises):
    import asyncio
    import sys
    from openjiuwen.harness.security.permission_engine.approve.command_identity import bound_native_identity
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import operation_subject
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

    _target, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests())
    execution.source_tool, execution.source_shell = "bash", "bash"
    subject = {"kind": "program", "exe": str(Path(sys.executable).resolve()), "cwd": str(tmp_path),
               "argv": ["--data", r"C:\literal\data"]}
    args = program_tool_args(subject, "bash", "bash")
    async def decision(_subject, _local):
        await asyncio.sleep(0)
        identity = operation_subject("bash", args, {})["command_identity"]
        assert identity["argv"][-1] == ["literal", r"C:\literal\data"]
        if raises:
            raise RuntimeError("host unavailable")
        return PermissionResult(PermissionLevel.ALLOW)
    execution.program_decision = decision
    if raises:
        with pytest.raises(RuntimeError, match="host unavailable"):
            await execution._host_program_decision(subject, PermissionResult(PermissionLevel.UNDETERMINED))
    else:
        assert (await execution._host_program_decision(subject, PermissionResult(PermissionLevel.UNDETERMINED))).is_allowed
    assert bound_native_identity("bash", args) == (False, None)
    await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "url"])
@pytest.mark.parametrize("source", ["config", "session"])
async def test_repeated_remembered_access_does_not_accumulate_grants(tmp_path, kind, source):
    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("Already remembered")),
                                       RuntimeApprovalRequests())
    subject = ({"kind": "file", "accesses": [(str(target), "read")]} if kind == "file" else
               {"kind": "url", "url": "https://site.test/a"})
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True, authorization_mode="allow"))
    config = deepcopy(execution.engine().config)
    config["net_guard"] = {"enabled": True, "defaults": "ask"}
    if source == "config":
        config["approval_overrides"] = [grant]
    execution.engine().update_config(config)
    if source == "session":
        execution.session_grants = SessionResourceGrants()
        _engine, version = execution._policy()
        execution.session_grants.remember(grant, version)

    for _ in range(5):
        assert await execution.check_resource(123, subject)
    assert len(execution.context._grants) == (2 if kind == "url" else 1)
    if kind == "url":
        assert await execution.check_resource(123, {"kind": "domain", "hostname": "site.test"})
    await execution.close()


@pytest.mark.asyncio
async def test_remembered_domain_url_derives_only_current_host_dns(tmp_path):
    cards, registry = [], RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    _target, obj = make_execution(tmp_path, emit, registry)
    grant = resource_grant({"kind": "url", "url": "https://www.example.com/a"}, PermissionConfirmResponse(
        approved=True, authorization_mode="allow_with_scope", authorization_scope="domain"))
    obj.engine().update_config({"enabled": True, "package_builtin_rules": False, "approval_overrides": [grant],
                                "net_guard": {"enabled": True, "defaults": "ask"}})
    assert await obj.check_resource(123, {"kind": "url", "url": "https://api.example.com/b"})
    assert await obj.check_resource(123, {"kind": "domain", "hostname": "api.example.com"})
    assert not cards
    # Other DNS names still need an admitted URL in this execution.
    assert not await obj.check_resource(123, {"kind": "domain", "hostname": "unused.example.com"})
    assert not await obj.check_resource(123, {"kind": "endpoint", "address": "127.0.0.1", "port": 443, "protocol": "tcp"})
    obj.engine().update_config({"enabled": True, "package_builtin_rules": False, "approval_overrides": [grant],
        "net_guard": {"enabled": True, "defaults": "ask", "urls": {"api.example.com": "deny"}}})
    assert not await obj.check_resource(123, {"kind": "domain", "hostname": "api.example.com"})
    assert len(cards) == 2
    await obj.close()


def test_literal_commands_cover_user_rm_sequence(tmp_path):
    commands = [argv for argv, _cwd in _literal_programs(
        'echo "temporary test file" > temp_test.txt && ls -la temp_test.txt && '
        'rm temp_test.txt && echo "---after rm---" && ls -la temp_test.txt 2>&1', str(tmp_path))]
    assert commands == [["echo", "temporary test file"], ["ls", "-la", "temp_test.txt"],
                        ["rm", "temp_test.txt"], ["echo", "---after rm---"], ["ls", "-la", "temp_test.txt"]]


@pytest.mark.parametrize("command", ["rm $target", "rm *.txt", "rm $(cat file)", "rm `cat file`", "rm ~/*",
    "for f in a b; do rm $f; done", "f() { rm a; }; f", "PATH=/other rm a",
    "source runner.sh; rm a", "eval 'rm a'", "rm {a,b}", "echo test > $target", 'cd "$target" && rm a',
    "cd && rm a", "cd - && rm a", "pushd sub; rm a; popd", "alias rm=other; rm a"])
def test_dynamic_or_state_changing_commands_have_no_literal_child_grants(command, tmp_path):
    assert not _literal_programs(command, str(tmp_path))


@pytest.mark.parametrize("command,expected", [
    ('cd sub && rm a', [("a", "sub")]),
    ('cd sub || rm a', [("a", ".")]),
    ('cd sub; rm a', [("a", "."), ("a", "sub")]),
    ('cd sub\nrm a', [("a", "."), ("a", "sub")]),
    ('cd sub && cd ../other && rm a', [("a", "other")]),
    ('cd sub || cd other; rm a', [("a", "."), ("a", "sub"), ("a", "other")]),
    ('(cd sub && rm a); rm b', [("a", "sub"), ("b", ".")]),
    ('{ cd sub && rm a; } && rm b', [("a", "sub"), ("b", "sub")]),
    ('cd sub | cat; rm a', [("a", ".")]),
    ('(cd sub && rm a) | cat; rm b', [("a", "sub"), ("b", ".")]),
    ('cd sub & rm a', [("a", ".")]),
    ('cd sub && rm a & rm b', [("a", "sub"), ("b", ".")]),
    ('cd -- "sub dir" && rm a', [("a", "sub dir")]),
    ('cd -P sub && rm a', [("a", "sub")]),
    ('cd sub && # next\nrm a # done', [("a", "sub")]),
    ('cd sub >out && rm a', [("a", "sub")]),
    ('cd sub && >a && rm a', [("a", "sub")]),
    ('>a; rm a', [("a", ".")]),
])
def test_literal_program_directories_follow_shell_control_flow(tmp_path, command, expected):
    actual = {(argv[-1], str(Path(directory).relative_to(tmp_path)))
              for argv, directory in _literal_programs(command, str(tmp_path)) if argv[0] == "rm"}
    assert actual == {(arg, str(Path(directory))) for arg, directory in expected}


def test_cd_binds_relative_executable_and_msys_drive_path(tmp_path):
    sub = tmp_path / "中文目录"
    sub.mkdir()
    (sub / "local-rm.exe").touch()  # Resolve only; this unit test never launches it.
    target = sub.as_posix()
    msys = "/" + target[0].lower() + target[2:]
    for directory in (target, msys):
        programs = approved_programs({"kind": "command", "command": f'cd "{directory}" && ./local-rm.exe a',
                                      "cwd": str(tmp_path), "shell_type": "bash"})
        assert {"kind": "program", "exe": str(sub / "local-rm.exe"), "argv": ["a"], "cwd": str(sub)} in programs


def test_literal_inline_shell_keeps_its_child_directory_local(tmp_path):
    command = '''bash -c 'cd sub && rm a' && rm b'''
    programs = approved_programs({"kind": "command", "command": command, "cwd": str(tmp_path), "shell_type": "bash"})
    rm = {(tuple(item["argv"]), item["cwd"]) for item in programs if Path(item["exe"]).stem == "rm"}
    assert rm == {(("a",), str(tmp_path / "sub")), (("b",), str(tmp_path))}
    nested_forks = [item for item in programs if Path(item["exe"]).stem == "bash" and item["argv"][0] == "-c"]
    assert {item["cwd"] for item in nested_forks} == {str(tmp_path), str(tmp_path / "sub")}


@pytest.mark.asyncio
@pytest.mark.parametrize("exec_decision,command_decision,expected", [
    ("allow", "ask", "allow"), ("allow", "deny", "deny"), ("ask", "ask", "ask"), ("deny", "ask", "deny"),
])
async def test_confirmed_command_preserves_exec_check_and_explicit_deny(tmp_path, exec_decision, command_decision, expected):
    exe = tmp_path / "rm.exe"
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False, "tools": {"bash": command_decision},
                              "file_guard": {"enabled": True, "paths": [{"path": str(exe), "exec": exec_decision}]}},
                             workspace_root=tmp_path / "workspace")
    subject = {"kind": "program", "exe": str(exe), "argv": ["a"], "cwd": str(tmp_path)}
    assert (await evaluate_resource(engine, subject, command_approved=True)).permission.value == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("with_cd", [False, True])
async def test_seeded_program_binds_executable_args_cwd_and_policy(tmp_path, with_cd):
    command = "cd sub && rm a.txt" if with_cd else "rm a.txt"
    programs = approved_programs({"kind": "command", "command": command, "cwd": str(tmp_path), "shell_type": "bash"})
    rm = next(item for item in programs if item["exe"].lower().endswith("rm.exe"))
    cards = []
    registry = RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    _target, execution = make_execution(tmp_path, emit, registry)
    config = {"enabled": True, "package_builtin_rules": False, "tools": {"bash": "ask"}}
    execution.engine().update_config(config)
    execution.seed_approved_operation({"accesses": [], "operation": {
        "kind": "command", "command": command, "cwd": str(tmp_path), "shell_type": "bash"}})
    assert await execution.check_resource(123, rm)
    for changed in [{**rm, "argv": ["b.txt"]}, {**rm, "cwd": str(tmp_path / "other")},
                    {**rm, "exe": str(tmp_path / "rm.exe")}]:
        assert not await execution.check_resource(123, changed)
    assert len(cards) == 3
    execution.engine().update_config({**config, "tools": {"bash": "deny"}})
    assert not await execution.check_resource(123, rm)
    assert len(cards) == 3
    await execution.close()


@pytest.mark.asyncio
async def test_approved_url_reuses_exact_request_and_dns_but_not_path_ip_or_deny(tmp_path):
    cards = []
    registry = RuntimeApprovalRequests()

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=False))

    _target, execution = make_execution(tmp_path, emit, registry)
    config = {"enabled": True, "package_builtin_rules": False,
              "net_guard": {"enabled": True, "defaults": "ask"}}
    execution.engine().update_config(config)
    url = {"kind": "url", "url": "https://site.test/a"}
    execution.seed_approved_operation({"accesses": [], "operation": url})
    assert await execution.check_resource(123, url)
    assert await execution.check_resource(123, {"kind": "domain", "hostname": "site.test"})
    for subject in [{"kind": "url", "url": "https://site.test/b"}, {"kind": "domain", "hostname": "other.test"},
                    {"kind": "endpoint", "address": "127.0.0.1", "port": 443, "protocol": "tcp"}]:
        assert not await execution.check_resource(123, subject)
    assert len(cards) == 3
    execution.engine().update_config({**config, "net_guard": {"enabled": True, "defaults": "ask", "urls": {"site.test": "deny"}}})
    assert not await execution.check_resource(123, url)
    assert not await execution.check_resource(123, {"kind": "domain", "hostname": "site.test"})
    assert len(cards) == 3
    await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("hostname,urls,default,expected", [
    ("WWW.TAOBAO.COM.", {"www.taobao.com": "deny"}, "allow", "deny"),
    ("api.taobao.com", {"*.taobao.com": "deny"}, "allow", "deny"),
    ("www.taobao.com", {"*.taobao.com": "allow", "www.taobao.com": "deny"}, "allow", "deny"),
    ("例子.测试", {"xn--fsqu00a.xn--0zwm56d": "deny"}, "allow", "deny"),
    ("site.test", {"https://site.test/private": "allow"}, "ask", "ask"),
    ("site.test", {"site.test:443": "allow"}, "deny", "deny"),
    ("site.test", {"site.test": "allow"}, "deny", "allow"),
    ("site.test", {"site.test": "ask"}, "deny", "ask"),
])
async def test_domain_uses_existing_netguard_without_url_or_ip_expansion(tmp_path, hostname, urls, default, expected):
    config = {"enabled": True, "package_builtin_rules": False,
              "net_guard": {"enabled": True, "defaults": default, "urls": urls}}
    engine = PermissionEngine(config, workspace_root=tmp_path)
    before = deepcopy(engine.config)
    result = await evaluate_resource(engine, {"kind": "domain", "hostname": hostname})
    assert result.permission.value == expected
    assert engine.config == before


@pytest.mark.parametrize("tools,expected", [(["source"], True), ([], False), ([None], False),
                                           (["one", "two"], False), ("source", False), (None, False)])
def test_resource_matching_retains_source_format_validation(tools, expected):
    subject = {"kind": "domain", "hostname": "site.test"}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
    grant["tools"] = tools
    assert resource_grant_matches(grant, subject) is expected


@pytest.mark.asyncio
async def test_domain_approval_does_not_authorize_other_resource_kinds_or_domains(tmp_path):
    subject = {"kind": "domain", "hostname": "site.test"}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
    assert resource_grant_matches(grant, subject)
    for other in [{"kind": "domain", "hostname": "sub.site.test"},
                  {"kind": "domain", "hostname": "other.test"},
                  {"kind": "url", "url": "https://site.test/path"},
                  {"kind": "endpoint", "address": "127.0.0.1", "port": 443, "protocol": "tcp"}]:
        assert not resource_grant_matches(grant, other)


@pytest.mark.parametrize("permanent", [False, True])
def test_persist_only_new_delta(monkeypatch, permanent):
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_persist as storage
    calls = []
    monkeypatch.setattr(storage, "persist_merged_allow_rule_snapshot", lambda *a, **kw: calls.append((a, kw)) or True)
    monkeypatch.setattr(storage, "persist_session_allow_rule", lambda *a, **kw: calls.append((a, kw)) or True)
    config, grant = {"approval_overrides": [{"id": "old-session"}]}, {"id": "new"}
    assert persist_resource_grant("s", config, grant, permanent=permanent)
    assert calls[0][1]["approval_grants"] == [grant]
    assert calls[0][1].get("session_id") == (None if permanent else "s")


def test_empty_accesses_skip_snapshot_but_operation_still_refreshes(tmp_path):
    _, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests())
    execution._policy = Mock(wraps=execution._policy)
    execution.seed_approved_accesses([])
    execution._policy.assert_not_called()
    operation = {"kind": "url", "url": "https://example.test/approved"}
    execution.seed_approved_operation({"operation": operation, "accesses": []})
    execution._policy.assert_called_once()
    assert execution.context.matches(operation, execution_id=execution.context.execution_id,
                                     policy_version=execution.context.policy_version)


@pytest.mark.asyncio
@pytest.mark.parametrize("permanent", [False, True])
@pytest.mark.parametrize("outcome", ["failed", "not_visible", "visible"])
async def test_save_result_and_session_fallback(tmp_path, permanent, outcome):
    registry = RuntimeApprovalRequests()
    cards = []

    async def emit(event):
        cards.append(event)
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(
            approved=True, auto_confirm=True, persist_allow=permanent))

    target, execution = make_execution(tmp_path, emit, registry)
    memory = SessionResourceGrants()
    execution.session_grants = memory

    def persist(_session, config, grant, **_kwargs):
        if outcome == "visible":
            updated = deepcopy(config)
            updated.setdefault("approval_overrides", []).append(grant)
            execution.engine().update_config(updated)
        return outcome != "failed"

    execution.persist = persist
    execution.notify = AsyncMock()
    assert await execution.check_access(123, str(target), 1)
    execution.notify.assert_awaited_once()
    assert execution.notify.call_args.args[0]["persisted"] is (outcome != "failed")
    assert memory.matches({"kind": "file", "accesses": [(str(target), "read")]},
                          execution.context.policy_version) is (outcome != "visible")
    # The execution-local grant never widens read to write.
    assert await execution.check_access(123, str(target), 2)
    assert len(cards) == 2
    await execution.close()

    # A subsequent execution must reuse either the refreshed snapshot or the
    # in-memory fallback; an explicit DENY still takes precedence over both.
    _, following = make_execution(tmp_path, emit, registry)
    following.engine = execution.engine
    following.session_grants = memory
    assert await following.check_access(123, str(target), 1)
    assert len(cards) == 2
    config = deepcopy(following.engine().config)
    config["file_guard"]["paths"][0]["read"] = "deny"
    following.engine().update_config(config)
    assert not await following.check_access(123, str(target), 1)
    assert len(cards) == 2
    await following.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed_during", ["persist", "notify"])
async def test_save_rechecks_deny_before_remembering(tmp_path, changed_during):
    registry = RuntimeApprovalRequests()

    async def emit(event):
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True, auto_confirm=True))

    target, execution = make_execution(tmp_path, emit, registry)
    memory = SessionResourceGrants()
    execution.session_grants = memory

    def revoke():
        config = deepcopy(execution.engine().config)
        config["file_guard"]["paths"][0]["read"] = "deny"
        execution.engine().update_config(config)

    def persist(*_args, **_kwargs):
        if changed_during == "persist":
            revoke()
        return True

    async def notify(_event):
        if changed_during == "notify":
            revoke()

    execution.persist, execution.notify = persist, notify
    assert not await execution.check_access(123, str(target), 1)
    assert not memory.grants
    await execution.close()


@pytest.mark.asyncio
async def test_preapproved_batch_subset_and_policy_revoke(tmp_path):
    registry = RuntimeApprovalRequests()
    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("No card expected")), registry)
    execution.seed_approved_accesses([(str(target), "read"), (str(tmp_path / "other"), "read")])
    assert await execution.check_access(123, str(target), 1)
    config = deepcopy(execution.engine().config)
    config["file_guard"]["paths"][0]["read"] = "deny"
    execution.engine().update_config(config)
    assert not await execution.check_access(123, str(target), 1)
    await execution.close()


@pytest.mark.asyncio
async def test_policy_change_during_save_notification_rejects(tmp_path):
    registry = RuntimeApprovalRequests()

    async def emit(event):
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(approved=True, auto_confirm=True))

    target, execution = make_execution(tmp_path, emit, registry)
    execution.persist = lambda *_a, **_kw: False

    async def notify(_event):
        execution.context.finish()

    execution.notify = notify
    assert not await execution.check_access(123, str(target), 1)
    await execution.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("checks", [True, False])
async def test_full_access_and_url_does_not_authorize_endpoint(checks):
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False,
        "net_guard": {"enabled": True, "defaults": "ask", "urls": {"https://127.0.0.1/a": "allow"}}})
    engine.set_permission_checks_active(lambda: checks)
    endpoint = {"kind": "endpoint", "address": "127.0.0.1", "port": 443, "protocol": "tcp"}
    assert (await evaluate_resource(engine, endpoint)).needs_approval is checks
    url = {"kind": "url", "url": "https://127.0.0.1/a"}
    grant = resource_grant(url, PermissionConfirmResponse(approved=True))
    assert not resource_grant_matches(grant, endpoint)


def test_parent_scope_preserves_action(tmp_path):
    subject = {"kind": "file", "accesses": [(str(tmp_path / "a"), "read")]}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True, authorization_mode="allow_with_scope", authorization_scope="parent"))
    assert resource_grant_matches(grant, {"kind": "file", "accesses": [(str(tmp_path / "b"), "read")]})
    assert not resource_grant_matches(grant, {"kind": "file", "accesses": [(str(tmp_path / "b"), "write")]})


def test_session_disk_restore_isolation_and_revoke(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_persist as storage
    from jiuwenswarm.common import config, utils
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(config, "get_config", lambda: {"permissions": {"enabled": True}})
    subject = {"kind": "endpoint", "address": "127.0.0.1", "port": 8080, "protocol": "tcp"}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
    assert persist_resource_grant("s", {}, grant, permanent=False)
    restored = storage.get_permissions_with_session_overlay({}, session_id="s")
    assert resource_grant_matches(restored["approval_overrides"][0], subject)
    assert not storage.get_permissions_with_session_overlay({}, session_id="other").get("approval_overrides")
    storage.session_permissions_overlay_path("s").unlink()
    assert not storage.get_permissions_with_session_overlay({}, session_id="s").get("approval_overrides")


@pytest.mark.asyncio
async def test_guard_control_files_follow_existing_file_policy(tmp_path):
    target, execution = make_execution(tmp_path, AsyncMock(side_effect=AssertionError("No ASK")), RuntimeApprovalRequests())
    execution.engine().update_config({"enabled": False})
    assert await execution.check_access(123, str(execution.dll_source), 2)
    assert await execution.check_access(123, str(target), 2)
    execution.engine().update_config({"enabled": True, "package_builtin_rules": False, "file_guard": {
        "enabled": True, "paths": [{"path": str(execution.dll_source), "write": "deny"}]}})
    assert not await execution.check_access(123, str(execution.dll_source), 2)
    await execution.close()
