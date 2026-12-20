# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the ordinary Skill Hub publishing name preflight."""

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


pytestmark = pytest.mark.usefixtures("allow_macos_pytest_temp_sources")


def _skill_dir(tmp_path, name, extra=""):
    skill_dir = tmp_path / name
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        f'---\nname: "{name}"\ndescription: Test Hub publishing name\n{extra}---\nDemo\n',
        encoding="utf-8",
    )
    return skill_dir


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["payment-check", "2-stage", "a" * 64])
async def test_hub_validate_accepts_ordinary_publish_names(tmp_path, name):
    manager = SkillManager(workspace_dir=str(tmp_path / "workspace"), persist_skills_state=False)
    skill_dir = _skill_dir(tmp_path, name)

    result = await manager.handle_skills_team_skills_hub_validate({"path": str(skill_dir)})

    assert result["success"] is True
    assert result["name"] == name


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["MySkill", "a_b", "a--b", "-a", "a-", "a" * 65])
async def test_hub_validate_rejects_invalid_ordinary_publish_names(tmp_path, name):
    manager = SkillManager(workspace_dir=str(tmp_path / "workspace"), persist_skills_state=False)
    skill_dir = _skill_dir(tmp_path, name)

    result = await manager.handle_skills_team_skills_hub_validate({"path": str(skill_dir)})

    assert result["success"] is False
    assert "64" in result["detail"]
    assert "SKILL.md" in result["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["MySkill", "a_b"])
async def test_legacy_local_import_names_are_unchanged(tmp_path, name):
    manager = SkillManager(workspace_dir=str(tmp_path / "workspace"), persist_skills_state=False)
    skill_dir = _skill_dir(tmp_path, name)

    result = await manager.handle_skills_import_local({"path": str(skill_dir)})

    assert result["success"] is True
    assert (manager.skills_dir / name / "SKILL.md").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("roles", "success"),
    [("  - id: writer\n  - id: reviewer\n", True), ("  - id: writer\n", False)],
)
async def test_hub_validate_preserves_swarm_skill_role_checks(tmp_path, roles, success):
    manager = SkillManager(workspace_dir=str(tmp_path / "workspace"), persist_skills_state=False)
    skill_dir = _skill_dir(tmp_path, "Team_Skill", f"kind: team-skill\nroles:\n{roles}")

    result = await manager.handle_skills_team_skills_hub_validate({"path": str(skill_dir)})

    assert result["success"] is success
    if not success:
        assert any("at least 2 entries" in error for error in result["errors"])


@pytest.mark.asyncio
@pytest.mark.parametrize(("params", "success"), [({}, True), ({"skill_type": "skill"}, False)])
async def test_hub_validate_distinguishes_swarm_kind_from_explicit_skill(tmp_path, params, success):
    manager = SkillManager(workspace_dir=str(tmp_path / "workspace"), persist_skills_state=False)
    skill_dir = _skill_dir(tmp_path, "Team_Skill", "kind: swarm-skill\nroles:\n  - id: writer\n  - id: reviewer\n")

    result = await manager.handle_skills_team_skills_hub_validate({"path": str(skill_dir), **params})

    assert result["success"] is success
    if not success:
        assert "SKILL.md" in result["detail"]
