"""The release path guard uses the SDK policy for skill reads."""

from types import SimpleNamespace

import pytest
from openjiuwen.harness.security.permission_engine.models import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail

SHELL = ["bash", "powershell", "mcp_exec_command", "create_terminal"]


def _permissions() -> dict:
    """The permissions Swarm ships (resources/config.yaml), switched on in manual mode."""
    return {
        "enabled": True,
        "mode": "manual",
        "defaults": {"*": "allow"},
        "tools": {"bash": "allow", "write_file": "allow"},
        "rules": [{"id": "shell_allow_ls", "tools": SHELL, "pattern": "ls *", "severity": "LOW"}],
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "ask", "write": "ask", "exec": "ask"},
            "workspace": {"read": "allow", "write": "allow", "exec": "ask"},
            "paths": [
                {"path": "**/.ssh/**", "match": "glob", "read": "ask", "write": "ask", "exec": "ask"},
                {"path": "**/.env*", "match": "glob", "read": "ask", "write": "ask", "exec": "ask"},
            ],
        },
        "external_directory": {"*": "ask"},
    }


@pytest.fixture
def guard(tmp_path):
    work = tmp_path / "work"
    skill = tmp_path / "agent" / "skills" / "workswarm-builtin"
    guide = skill / "references" / "capabilities" / "xlsx" / "references" / "create.md"
    config = tmp_path / "config" / "config.yaml"
    for path in (guide, config):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
    work.mkdir()
    (skill / ".env.local").write_text("x\n")
    (skill / "linked.yaml").symlink_to(config)
    rail = build_permission_rail({"permissions": _permissions()}, session_id="guard", workspace_root=work)
    return SimpleNamespace(rail=rail, work=work, skills=skill.parent, skill=skill, guide=guide, config=config,
                           tmp=tmp_path)


async def _level(h, tool: str, args: dict) -> PermissionLevel:
    return (await h.rail._engine.check_permission(tool, args)).permission  # pylint: disable=protected-access


async def test_reads_under_skill_folder_follow_default_ask(guard):
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ASK
    assert await _level(guard, "bash", {"command": f"cat {guard.guide}"}) == PermissionLevel.ASK


async def test_redirect_to_dev_null_keeps_the_default_question(guard):
    assert await _level(guard, "bash", {"command": "ls 2>/dev/null"}) == PermissionLevel.ASK
    assert await _level(guard, "bash", {"command": "ls >/dev/null 2>&1"}) == PermissionLevel.ASK


async def test_every_other_question_is_kept(guard):
    asked = [
        ("write_file", {"file_path": str(guard.skill / "new.md"), "content": "x"}),
        ("bash", {"command": f"python3 {guard.skill}/scripts/run.py"}),
        ("read_file", {"file_path": str(guard.config)}),
        ("read_file", {"file_path": f"{guard.skill}/../../../config/config.yaml"}),
        ("read_file", {"file_path": str(guard.skill / "linked.yaml")}),
        ("bash", {"command": f"ls > {guard.tmp / 'out.txt'}"}),
        ("bash", {"command": f"cat {guard.guide} {guard.config}"}),
        ("bash", {"command": "cat /dev/null"}),
    ]
    for tool, args in asked:
        assert await _level(guard, tool, args) == PermissionLevel.ASK, (tool, args)
    assert await _level(guard, "read_file", {"file_path": str(guard.skill / ".env.local")}) == PermissionLevel.DENY


def _with_rules(defaults=None, paths=()) -> dict:
    permissions = _permissions()
    if defaults:
        permissions["file_guard"]["defaults"].update(defaults)
    permissions["file_guard"]["paths"].extend(paths)
    return permissions


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        pytest.param({"paths": [{"path": "{skill}", "match": "prefix", "read": "ask"}]},
                     PermissionLevel.ASK, id="prefix-ask-on-the-skill-folder"),
        pytest.param({"paths": [{"path": "**/capabilities/**", "match": "glob", "read": "ask"}]},
                     PermissionLevel.ASK, id="glob-ask-on-the-skill-file"),
        pytest.param({"paths": [{"path": "{skill}", "match": "prefix", "read": "deny"}]},
                     PermissionLevel.DENY, id="prefix-deny-on-the-skill-folder"),
        pytest.param({"paths": [{"path": "**/capabilities/**", "match": "glob", "read": "deny"}]},
                     PermissionLevel.DENY, id="glob-deny-on-the-skill-file"),
        pytest.param({"defaults": {"read": "deny"}}, PermissionLevel.DENY, id="default-deny"),
    ],
)
async def test_an_explicit_rule_or_a_deny_on_a_skill_file_is_kept(guard, rules, expected):
    paths = [{**rule, "path": rule["path"].format(skill=guard.skill)} for rule in rules.get("paths", ())]
    guard.rail.update_config(_with_rules(rules.get("defaults"), paths))

    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == expected
    assert await _level(guard, "bash", {"command": f"cat {guard.guide}"}) == expected


async def test_a_deny_on_dev_null_is_kept(guard):
    """A rule denying a redirect to /dev/null is kept."""
    guard.rail.update_config(_with_rules(paths=[{"path": "/dev/null", "match": "prefix", "write": "deny"}]))

    assert await _level(guard, "bash", {"command": "ls 2>/dev/null"}) == PermissionLevel.DENY


async def test_default_question_survives_a_config_update(guard):
    guard.rail.update_config(_permissions())
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ASK


def test_smart_mode_keeps_sdk_skill_read_questions(guard):
    rail = build_permission_rail(
        {"permissions": {**_permissions(), "mode": "auto"}}, session_id="guard-auto",
        workspace_root=guard.work, enable_auto_permission=True,
    )
    path_guard = rail.base_rail._engine._file_guard  # pylint: disable=protected-access
    assert path_guard.evaluate("read_file", {"file_path": str(guard.guide)}).permission == PermissionLevel.ASK
    assert path_guard.evaluate("read_file", {"file_path": str(guard.skill / ".env.local")}).permission == PermissionLevel.DENY
