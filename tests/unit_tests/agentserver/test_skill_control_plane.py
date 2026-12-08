"""Installed scripts may execute; skill contents and host configuration stay protected."""

from pathlib import Path

import pytest

from jiuwenswarm.common.security_control_plane import SwarmPermissionEngine


@pytest.fixture
def engine(monkeypatch, tmp_path):
    from jiuwenswarm.common import utils

    skills, config = tmp_path / "skills", tmp_path / "config"
    skills.mkdir()
    config.mkdir()
    monkeypatch.setattr(utils, "get_agent_skills_dir", lambda: skills)
    monkeypatch.setattr(utils, "get_config_dir", lambda: config)
    cfg = {
        "enabled": True, "package_builtin_rules": False, "tools": {"bash": "allow"},
        "file_guard": {"enabled": True, "defaults": {"read": "allow", "write": "allow", "exec": "allow"}},
    }
    return SwarmPermissionEngine(cfg, workspace_root=tmp_path), skills, config


@pytest.mark.asyncio
async def test_installed_script_runs_under_ordinary_policy_after_live_updates(engine):
    permission, skills, _ = engine
    script = skills / "demo" / "scripts" / "run.py"
    updates = (lambda: None, lambda: permission.update_config(permission.config),
               lambda: permission.update_trusted_dirs([skills]),
               lambda: permission.update_workspace_root(skills.parent / "project"))
    for update, expected in zip(updates, ("allow", "allow", "ask", "ask")):
        update()
        result = await permission.check_permission("bash", {"command": f'python "{script}"'})
        assert result.permission.value == expected
        assert result.matched_rule != "immutable_control_plane"
        assert permission.check_file_accesses([(script, "exec")]).permission.value == expected


@pytest.mark.asyncio
async def test_skill_execution_does_not_override_tool_deny(engine):
    permission, skills, _ = engine
    permission.update_config({**permission.config, "tools": {"bash": "deny"}})
    result = await permission.check_permission("bash", {"command": f'python "{skills}/run.py"'})
    assert result.permission.value == "deny"


@pytest.mark.parametrize("action", ["write", "delete"])
def test_skill_mutation_remains_unconditionally_denied(engine, action):
    permission, skills, _ = engine
    result = permission._immutable_control_guard.evaluate_accesses([(skills / "demo" / "run.py", action)])
    assert result.permission.value == "deny"
    assert result.matched_rule == "immutable_control_plane"


def test_isolated_instance_still_protects_default_installed_skills(engine, monkeypatch, tmp_path):
    permission, active_skills, _ = engine
    home = tmp_path / "system-home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    default_workspace = home / ".jiuwenswarm/agent/workspace"
    default_skill = default_workspace / "skills/demo/SKILL.md"
    isolated = SwarmPermissionEngine(permission.config, workspace_root=tmp_path)

    for skill in (default_skill, active_skills / "demo/SKILL.md"):
        write = isolated.check_file_accesses([(skill, "write")])
        delete = isolated._immutable_control_guard.evaluate_accesses([(skill, "delete")])
        assert write.is_denied and write.matched_rule == "immutable_control_plane"
        assert delete.is_denied and delete.matched_rule == "immutable_control_plane"
        assert isolated.check_file_accesses([(skill, "read")]).is_allowed
    assert isolated.check_file_accesses([(default_workspace / "notes.txt", "write")]).is_allowed


def test_config_execution_and_mixed_script_delete_stay_denied(engine):
    permission, skills, config = engine
    for accesses in ([(config / "run.py", "exec")],
                     [(skills / "run.py", "exec"), (skills / "run.py", "delete")]):
        result = permission._immutable_control_guard.evaluate_accesses(accesses)
        assert result.permission.value == "deny"
        assert result.matched_rule == "immutable_control_plane"


def test_skill_link_to_config_cannot_exempt_config_execution(engine):
    permission, skills, config = engine
    link = skills / "linked"
    try:
        link.symlink_to(config, target_is_directory=True)
    except OSError:
        pytest.skip("Creating directory symlinks requires local privileges")
    result = permission.check_file_accesses([(link / "run.py", "exec")])
    assert result.permission.value == "deny"


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["rm", "write"])
async def test_running_a_skill_cannot_hide_mutation_in_the_same_command(engine, suffix):
    permission, skills, _ = engine
    script = skills / "demo" / "run.py"
    mutation = f'rm "{script}"' if suffix == "rm" else f'echo changed > "{script}"'
    result = await permission.check_permission("bash", {"command": f'python "{script}" && {mutation}'})
    assert result.permission.value == "deny"
    assert result.matched_rule == "immutable_control_plane"


def test_swarm_rail_and_guard_fallback_use_the_same_skill_protection(engine, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from jiuwenswarm.common import config
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
    from jiuwenswarm.server.runtime.runtime_guard_manager import assemble_guarded_agent

    permission, skills, _ = engine
    live = {"permissions": permission.config}
    monkeypatch.setattr(config, "get_config", lambda: live)
    rail = build_permission_rail(live)
    assert isinstance(rail.runtime_engine("skill-session"), SwarmPermissionEngine)
    instance = SimpleNamespace(invoke=AsyncMock(), stream=AsyncMock())
    manager = assemble_guarded_agent(instance, session_id="skill-session", permission_rail=lambda: None,
                                     workspace=lambda: str(skills.parent))
    fallback = manager.engine()
    assert isinstance(fallback, SwarmPermissionEngine)
    assert fallback.check_file_accesses([(skills / "run.py", "exec")]).permission.value == "allow"
    assert fallback.check_file_accesses([(skills / "run.py", "write")]).permission.value == "deny"
