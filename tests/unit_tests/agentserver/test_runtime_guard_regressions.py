"""Live invalidation, lazy dependencies and approval continuity regressions."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse
from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution, RuntimeApprovalRequests
from jiuwenswarm.server.runtime.runtime_guard_manager import assemble_guarded_agent
from tests.unit_tests.agentserver.test_runtime_guard_bridge import make_execution


def test_live_snapshot_cache_observes_files_environment_and_context(tmp_path, monkeypatch):
    from jiuwenswarm.common import config, utils, permission_profile
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        apply_permission_trusted_dirs, build_permission_rail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_persist as storage

    config_file = tmp_path / "config.yaml"
    data = {"permissions": {"enabled": True, "package_builtin_rules": False,
                           "net_guard": {"enabled": True, "defaults": "${GUARD_TEST_DEFAULT:-deny}"}}}
    config_file.write_text(json.dumps(data))
    monkeypatch.setenv("CLAW_BEHAVIOR_SECURITY", "0")
    monkeypatch.delenv("GUARD_TEST_DEFAULT", raising=False)
    monkeypatch.setattr(config, "get_config_file", lambda: config_file)
    monkeypatch.setattr(utils, "get_config_file", lambda: config_file)
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(utils, "get_workspace_dir", lambda: tmp_path / "workspace")
    monkeypatch.setattr(utils, "get_config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(utils, "get_agent_skills_dir", lambda: tmp_path / "skills")
    read = Mock(wraps=storage.get_permissions_with_session_overlay)
    monkeypatch.setattr(storage, "get_permissions_with_session_overlay", read)
    rail = build_permission_rail(config.get_config())
    assert rail is not None
    assert rail.runtime_engine("s").check_network_access("https://example.test").is_denied
    rail.runtime_engine("s")  # The first refresh changes the engine config identity.
    read.reset_mock()
    for _ in range(10):
        rail.runtime_engine("s")
    read.assert_not_called()

    # Environment substitutions remain live without waiting for a TTL.
    monkeypatch.setenv("GUARD_TEST_DEFAULT", "allow")
    assert rail.runtime_engine("s").check_network_access("https://example.test").is_allowed
    data["permissions"]["net_guard"]["urls"] = {"example.test": "deny"}
    config_file.write_text(json.dumps(data))
    assert rail.runtime_engine("s").check_network_access("https://example.test").is_denied

    overlay = storage.session_permissions_overlay_path("s")
    overlay.parent.mkdir(parents=True)
    overlay.write_text(json.dumps({"approval_overrides": [{"id": "session-marker"}]}))
    assert rail.runtime_engine("s").config["approval_overrides"][0]["id"] == "session-marker"
    assert not rail.runtime_engine("other").config.get("approval_overrides")
    overlay.unlink()
    assert not rail.runtime_engine("s").config.get("approval_overrides")

    trusted = tmp_path / "trusted"
    apply_permission_trusted_dirs(rail, [str(trusted)])
    assert any(str(trusted).replace("\\", "/") == item["path"]
               for item in rail.runtime_engine("s").config["file_guard"]["paths"])
    apply_permission_trusted_dirs(rail, [])
    assert not any(item.get("_jiuwenswarm_runtime_trusted_dir")
                   for item in rail.runtime_engine("s").config["file_guard"]["paths"])
    monkeypatch.setattr(permission_profile, "current_permission_profile", lambda: "full_access")
    assert rail.runtime_engine("s").config["tools"]["bash"] == "allow"
    monkeypatch.setattr(permission_profile, "current_permission_profile", lambda: "default")
    assert rail.runtime_engine("s").config["tools"]["bash"] == "ask"


@pytest.mark.asyncio
async def test_off_assembly_never_locates_dll_and_enabled_launch_fails_closed(tmp_path, monkeypatch):
    from jiuwenswarm.common import config, utils
    from jiuwenswarm.server.runtime import runtime_guard_bundle as bundle
    from openjiuwen.core.sys_operation.local.process_launcher import create_process

    settings = {"sandbox": {"enabled": False, "startup_mode": "dll"}}
    monkeypatch.setattr(config, "get_config", lambda: settings)
    monkeypatch.setattr(utils, "get_config_dir", lambda: tmp_path)
    locate = Mock(side_effect=RuntimeError("missing native package"))
    monkeypatch.setattr(bundle, "locate_guard_dll", locate)
    instance = SimpleNamespace(invoke=AsyncMock())
    owner = assemble_guarded_agent(instance, session_id="s", permission_rail=lambda: None,
                                   workspace=lambda: str(tmp_path))
    await instance.invoke()
    factory = AsyncMock(return_value="original")
    async with owner.tool_execution(tool_name="pwsh", inputs={}, session=None, tool_call_id="c"):
        assert await create_process(factory) == "original"
    locate.assert_not_called()
    settings["sandbox"]["enabled"] = True
    factory.reset_mock()
    async with owner.tool_execution(tool_name="pwsh", inputs={}, session=None, tool_call_id="next"):
        with pytest.raises(RuntimeError, match="missing native"):
            await create_process(factory)
    locate.assert_called_once()
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_resource_checks_reuse_revision_but_see_in_place_denies(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import runtime_guard_bridge as bridge

    target, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests(), read="allow")
    execution.engine = Mock(wraps=execution.engine)
    digest = Mock(wraps=bridge.hashlib.sha256)
    monkeypatch.setattr(bridge.hashlib, "sha256", digest)
    assert await execution.check_access(123, str(target), 1)
    initial_hashes = digest.call_count
    for _ in range(9):
        assert await execution.check_access(123, str(target), 1)
    assert execution.engine.call_count == 10
    assert initial_hashes > 0 and digest.call_count == initial_hashes
    execution.engine().config["file_guard"]["paths"][0]["read"] = "deny"
    execution._policy()
    assert digest.call_count > initial_hashes
    # Refresh the checker as supported by the engine, then enforce the deny.
    execution.engine().update_config(execution.engine().config)
    assert not await execution.check_access(123, str(target), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_transport_uses_one_snapshot_and_keeps_explicit_deny(tmp_path, explicit):
    _, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests())
    execution.engine().update_config({"enabled": True, "package_builtin_rules": False,
        "net_guard": {"enabled": True, "defaults": "deny", "urls": {"203.0.113.1": "deny"} if explicit else {}}})
    execution.engine = Mock(wraps=execution.engine)
    assert await execution.check_transport_resource(123, {
        "kind": "endpoint", "address": "203.0.113.1", "port": 443, "protocol": "tcp",
    }) is (not explicit)
    assert execution.engine.call_count == 1


@pytest.mark.asyncio
async def test_root_metadata_does_not_break_exact_preapproval(tmp_path):
    _, execution = make_execution(tmp_path, AsyncMock(), RuntimeApprovalRequests())
    execution.engine().update_config({"enabled": True, "package_builtin_rules": False,
                                     "tools": {"bash": "ask"}})
    subject = {"kind": "program", "exe": str(tmp_path / "program.exe"), "argv": ["one"], "cwd": str(tmp_path)}
    _, version = execution._policy()
    execution.approved_programs, execution.approved_programs_version = [subject], version
    assert await execution.check_resource(123, {**subject, "root_command_approved": False})
    denied = deepcopy(execution.engine().config)
    denied["tools"]["bash"] = "deny"
    execution.engine().update_config(denied)
    assert not await execution.check_resource(123, {**subject, "root_command_approved": True})
    execution.emit.assert_not_awaited()


def test_command_tool_names_match_sdk():
    from openjiuwen.harness.rails.security.tool_security_rail import _COMMAND_REQUIRED_TOOLS
    from jiuwenswarm.server.runtime.runtime_guard_policy import COMMAND_TOOLS, is_command_tool, program_tool_name

    assert COMMAND_TOOLS == _COMMAND_REQUIRED_TOOLS
    assert is_command_tool("pwsh") and is_command_tool("exec_command")
    assert program_tool_name({"exe": "child.exe"}, "pwsh") == "pwsh"


@pytest.mark.asyncio
@pytest.mark.parametrize("composed", [False, True])
@pytest.mark.parametrize("change", ["grant_only", "rule", "revoke_grant", "host", "notify"])
async def test_save_preserves_other_grants_only_for_its_own_addition(tmp_path, composed, change):
    registry, cards = RuntimeApprovalRequests(), []
    a, b = tmp_path / "a.txt", tmp_path / "other" / "b.txt"
    first = {"kind": "file", "accesses": [(str(a), "read")]}
    second = {"kind": "file", "accesses": [(str(b), "read")]}
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant

    old_grant = resource_grant({"kind": "url", "url": "https://old.test/"}, PermissionConfirmResponse(approved=True))
    config = {"enabled": True, "package_builtin_rules": False, "approval_overrides": [old_grant],
              "file_guard": {"enabled": True, "paths": [
                  {"path": str(path), "read": "ask", "write": "deny"} for path in (a, b)]}}
    if composed:
        config["composition"] = {"schema_version": 1, "revision": "v1", "source_order": ["user"]}
    engine = PermissionEngine(config, workspace_root=tmp_path / "workspace")
    host_revision = ["v1"]

    async def emit(event):
        cards.append(event["resource"])
        approved = event["resource"]["accesses"] == second["accesses"]
        registry.resolve("s", event["request_id"], PermissionConfirmResponse(
            approved=approved, auto_confirm=approved, persist_allow=composed,
            authorization_mode="allow", authorization_scope="exact"))

    def save(_session, current, grant, **_kwargs):
        updated = deepcopy(current)
        updated["approval_overrides"].append(grant)
        if composed:
            updated["composition"]["revision"] = "v2"
        if change == "rule":
            updated["file_guard"]["paths"][0]["read"] = "deny"
        if change == "revoke_grant":
            updated["approval_overrides"].remove(old_grant)
        if change == "host":
            host_revision[0] = "v2"
        engine.update_config(updated)
        return True

    async def notify(_event):
        if change == "notify":
            updated = deepcopy(engine.config)
            updated["file_guard"]["paths"][0]["read"] = "deny"
            engine.update_config(updated)

    execution = WindowsGuardExecution(session_id="s", tool_call_id="c", dll=tmp_path / "guard.dll",
        directory=tmp_path, engine=lambda: engine, emit=emit, approvals=registry, persist=save,
        notify=notify, policy_revision=lambda: host_revision[0])
    execution.job = SimpleNamespace(contains=lambda _pid: True)
    execution.seed_approved_accesses(first["accesses"])
    execution.approved_programs_version = execution.context.policy_version
    assert await execution.check_resource(123, first)
    assert await execution.check_resource(123, second) is (change != "notify")
    assert await execution.check_resource(123, first) is (change == "grant_only")
    if change == "grant_only":
        assert len(cards) == 1
        assert execution.approved_programs_version == execution.context.policy_version
        assert not await execution.check_access(123, str(a), 2)
