"""The path guard does not ask about the agent's own skill files or a redirect to /dev/null."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.harness.security import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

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
    # P3-2 后 rail 不再持有 _engine；走 rail 的生产判定入口（含判定前刷新
    # skill read roots），内部经 manager 按 rail 的 key 寻址。
    result = await h.rail._first_permission_check(tool, tool, args, None)  # pylint: disable=protected-access
    return result.permission


async def test_read_under_listed_skill_folder_is_not_asked(guard):
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ASK

    guard.rail.set_skill_read_roots(lambda: [str(guard.skills)])

    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ALLOW
    assert await _level(guard, "bash", {"command": f"cat {guard.guide}"}) == PermissionLevel.ALLOW


async def test_redirect_to_dev_null_is_not_asked(guard):
    assert await _level(guard, "bash", {"command": "ls 2>/dev/null"}) == PermissionLevel.ALLOW
    assert await _level(guard, "bash", {"command": "ls >/dev/null 2>&1"}) == PermissionLevel.ALLOW


async def test_every_other_question_is_kept(guard):
    guard.rail.set_skill_read_roots(lambda: [str(guard.skills)])
    asked = [
        ("write_file", {"file_path": str(guard.skill / "new.md"), "content": "x"}),
        ("bash", {"command": f"python3 {guard.skill}/scripts/run.py"}),
        ("read_file", {"file_path": str(guard.config)}),
        ("read_file", {"file_path": f"{guard.skill}/../../../config/config.yaml"}),
        ("read_file", {"file_path": str(guard.skill / "linked.yaml")}),
        ("bash", {"command": f"ls > {guard.tmp / 'out.txt'}"}),
        ("bash", {"command": f"cat {guard.guide} {guard.config}"}),
    ]
    for tool, args in asked:
        assert await _level(guard, tool, args) == PermissionLevel.ASK, (tool, args)
    assert await _level(guard, "read_file", {"file_path": str(guard.skill / ".env.local")}) != PermissionLevel.ALLOW
    # shield's builtin discard-sink rules allow all three axes on /dev/null
    # (_DEV_NULL_ALLOW_RULES), so a plain read is allowed rather than asked.
    assert await _level(guard, "bash", {"command": "cat /dev/null"}) == PermissionLevel.ALLOW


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
    """The exemption only lifts the question that file_guard.defaults asks; it changes no other rule."""
    paths = [{**rule, "path": rule["path"].format(skill=guard.skill)} for rule in rules.get("paths", ())]
    # P3-2 contract: the host snapshot is the single source of truth for a
    # decision, so rules injected via update_config would be overwritten right
    # before _first_permission_check judges. Install them through a snapshot
    # stub instead.
    guard.rail._host.get_permissions_snapshot = (  # pylint: disable=protected-access
        lambda *args, **kwargs: deepcopy(_with_rules(rules.get("defaults"), paths))
    )
    guard.rail.set_skill_read_roots(lambda: [str(guard.skills)])

    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == expected
    assert await _level(guard, "bash", {"command": f"cat {guard.guide}"}) == expected


async def test_a_deny_on_dev_null_is_kept(guard):
    """A redirect to /dev/null is exempt only from the default question; a rule that denies it is kept."""
    guard.rail._host.get_permissions_snapshot = (  # pylint: disable=protected-access
        lambda *args, **kwargs: deepcopy(
            _with_rules(paths=[{"path": "/dev/null", "match": "prefix", "write": "deny"}])
        )
    )

    assert await _level(guard, "bash", {"command": "ls 2>/dev/null"}) == PermissionLevel.DENY


async def test_exemption_survives_a_config_update(guard):
    guard.rail.set_skill_read_roots(lambda: [str(guard.skills)])
    guard.rail.update_config(_permissions())

    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ALLOW


async def test_roots_are_read_when_the_guard_asks(guard):
    roots: list[str] = []
    guard.rail.set_skill_read_roots(lambda: roots)
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ASK

    roots.append(str(guard.skills))

    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ALLOW


async def test_smart_mode_path_guard_skips_reads_under_listed_skill_folder(guard, tmp_path):
    # P3-2: the decision goes through the manager under the wrapped manual
    # rail's key, so the same behavior is asserted at that public surface.
    # Smart auto mode keeps tools-level defaults on ask (the Smart rail's
    # reviewer consumes that ask), so the path-guard exemption is asserted via
    # the component-level ask_accesses signal instead of the overall level.
    work = tmp_path / "work-auto"
    work.mkdir()
    rail = build_permission_rail(
        {"permissions": {**_permissions(), "mode": "auto"}}, session_id="guard-auto",
        workspace_root=work, enable_auto_permission=True,
    )
    base = rail.base_rail
    from agent_shield.tool_permission import get_permission_manager

    manager = get_permission_manager()

    async def answer(path: Path):
        return await manager.check_permission(
            "read_file", {"file_path": str(path)}, base.permission_key,
        )

    secret = (await answer(guard.skill / ".env.local")).permission
    before = await answer(guard.guide)
    assert before.permission == PermissionLevel.ASK
    assert before.ask_accesses, "the path guard should ask about the unlisted skill file"

    rail.set_skill_read_roots(lambda: [str(guard.skills)])

    after = await answer(guard.guide)
    assert not after.ask_accesses, "the path guard should skip reads under listed skill folders"
    assert (await answer(guard.skill / ".env.local")).permission == secret


async def test_a_skill_folder_link_is_checked_against_its_current_target(guard):
    # The listed folder is a link. After it points at another target under the
    # same name, the old target asks again and the new one is exempt.
    old, new = guard.tmp / "skills-old", guard.tmp / "skills-new"
    for target in (old, new):
        (target / "s").mkdir(parents=True)
        (target / "s" / "SKILL.md").write_text("x\n")
    link = guard.tmp / "skills-link"
    link.symlink_to(old, target_is_directory=True)
    guard.rail.set_skill_read_roots(lambda: [str(link)])

    assert await _level(guard, "read_file", {"file_path": str(link / "s" / "SKILL.md")}) == PermissionLevel.ALLOW
    assert await _level(guard, "read_file", {"file_path": str(old / "s" / "SKILL.md")}) == PermissionLevel.ALLOW

    link.unlink()
    link.symlink_to(new, target_is_directory=True)

    assert await _level(guard, "read_file", {"file_path": str(old / "s" / "SKILL.md")}) == PermissionLevel.ASK
    assert await _level(guard, "read_file", {"file_path": str(link / "s" / "SKILL.md")}) == PermissionLevel.ALLOW
    assert await _level(guard, "read_file", {"file_path": str(new / "s" / "SKILL.md")}) == PermissionLevel.ALLOW


def test_adapter_lists_the_skill_rail_folders():
    adapter = SimpleNamespace(_skill_rail=SimpleNamespace(skills_dir=["/a/skills", Path("/b/skills")]))
    assert JiuWenSwarmDeepAdapter._skill_read_roots(adapter) == ["/a/skills", "/b/skills"]
    assert JiuWenSwarmDeepAdapter._skill_read_roots(SimpleNamespace(_skill_rail=None)) == []

    bound = []
    rail = SimpleNamespace(set_skill_read_roots=bound.append)
    adapter = SimpleNamespace(_permission_rail=rail, _skill_read_roots=lambda: ["/a/skills"])
    JiuWenSwarmDeepAdapter._bind_skill_read_roots(adapter)
    # Iterable contract (core ToolSecurityRail receivers): the current
    # snapshot is published eagerly.
    assert bound == [["/a/skills"]]

    # Provider contract (PermissionInterruptRail receivers): the callable
    # itself is bound so each recheck re-resolves the current listing.
    provider_bound = []
    provider_rail = SimpleNamespace(
        set_skill_read_roots=provider_bound.append,
        _publish_skill_read_roots=lambda: None,
    )
    adapter = SimpleNamespace(_permission_rail=provider_rail, _skill_read_roots=lambda: [])
    JiuWenSwarmDeepAdapter._bind_skill_read_roots(adapter)
    assert provider_bound == [adapter._skill_read_roots]


async def test_team_skill_roots_follow_current_member_visibility(guard):
    from openjiuwen.agent_teams.rails.team_skill_use_rail import TeamSkillUseRail
    from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import _TeamPermissionBindingRail

    member_only = guard.skill.parent / "hidden"
    member_only.mkdir()
    hidden_file = member_only / "reference.txt"
    hidden_file.write_text("hidden\n", encoding="utf-8")
    for skill in (guard.skill, member_only):
        (skill / "SKILL.md").write_text(
            f"---\nname: {skill.name}\ndescription: Test Skill\n---\nDetails\n", encoding="utf-8",
        )

    disabled = {"hidden"}
    skill_rail = TeamSkillUseRail(
        skills_dir=str(guard.skill.parent),
        visibility_provider=lambda: (set(), disabled.copy()),
        include_tools=False,
    )
    agent = SimpleNamespace(find_rails_by_type=lambda types: [skill_rail] if isinstance(skill_rail, types) else [])
    binding = _TeamPermissionBindingRail(SimpleNamespace(agent=agent))
    guard.rail.set_skill_read_roots(binding._visible_skill_read_roots)

    await skill_rail.reload_skills()
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ALLOW
    assert await _level(guard, "read_file", {"file_path": str(hidden_file)}) == PermissionLevel.ASK
    disabled.add(guard.skill.name)
    await skill_rail.reload_skills()
    assert await _level(guard, "read_file", {"file_path": str(guard.guide)}) == PermissionLevel.ASK


@pytest.mark.parametrize("evidence", ["defaults", "rule", "count", "path", "action", "duplicate"])
def test_exemptions_require_agreement_with_the_original_call(tmp_path, evidence):
    from unittest.mock import Mock
    from jiuwenswarm.agents.harness.common.rails.permissions.path_guard_exemptions import PathGuardExemptions

    root = str(tmp_path / "skills")
    path = root + "/guide.md"
    args = {"command": f"cat {path}"}
    rule, paths, asks = "file_guard:defaults", [path], [(path, "read")]
    if evidence == "rule":
        rule = "file_guard:glob"
    elif evidence == "count":
        paths = [path, path]
    elif evidence == "path":
        paths = [path + ".other"]
    elif evidence == "action":
        asks = [(path, "exec")]
    elif evidence == "duplicate":
        rule += "|file_guard:defaults"
        paths = [path, path]
        asks = [(path, "read"), (path, "write")]
    result = SimpleNamespace(permission=PermissionLevel.ASK, matched_rule=rule, external_paths=paths)
    sdk = Mock()
    sdk.evaluate.return_value = result
    sdk.collect_ask_accesses.return_value = asks
    guard = PathGuardExemptions(sdk, lambda: [root])

    assert guard.evaluate("bash", args) is (None if evidence == "defaults" else result)
    assert guard.collect_ask_accesses("bash", args) == ([] if evidence == "defaults" else asks)
    assert all(call.args == ("bash", args) for call in sdk.evaluate.call_args_list)
