"""Single-skill uninstall must not degrade to name-only deletion on an unknown origin."""

from __future__ import annotations

import asyncio
from pathlib import Path

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

ORIGIN = "https://skills.example/sds-fixture.zip"


def _write_skill(workspace: Path, name: str) -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: origin guard\n---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


def _record_user_skill(manager: SkillManager, name: str) -> dict:
    return manager.record_skill_installation(
        name=name,
        source_type="user",
        origin=ORIGIN,
        source="skill-source",
        source_id="sds-fixture",
        skill_id="sds-contract-skill",
        version_id="v1",
        version="1.0.0",
    )


def test_unknown_origin_does_not_fall_back_to_name_delete(tmp_path: Path) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path))
    skill_dir = _write_skill(tmp_path, "sds-contract-skill")
    _record_user_skill(manager, "sds-contract-skill")

    result = asyncio.run(
        manager.handle_skills_uninstall(
            {"name": "sds-contract-skill", "origin": "unknown-sds-b5b0917b69e0"}
        )
    )

    assert result["success"] is False
    assert result["error_code"] == "not_found"
    assert skill_dir.is_dir()
    installations = manager.list_skill_installations()
    assert len(installations) == 1
    assert installations[0]["origin"] == ORIGIN


def test_matching_origin_still_uninstalls(tmp_path: Path) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path))
    skill_dir = _write_skill(tmp_path, "sds-contract-skill")
    _record_user_skill(manager, "sds-contract-skill")

    result = asyncio.run(
        manager.handle_skills_uninstall(
            {"name": "sds-contract-skill", "origin": ORIGIN}
        )
    )

    assert result["success"] is True
    assert not skill_dir.exists()
    assert manager.list_skill_installations() == []


def test_placeholder_origin_keeps_name_only_uninstall(tmp_path: Path) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path))
    skill_dir = _write_skill(tmp_path, "local-skill")
    manager._add_local_skill({"name": "local-skill", "origin": "local", "source": "local"})

    result = asyncio.run(
        manager.handle_skills_uninstall({"name": "local-skill", "origin": "local"})
    )

    assert result["success"] is True
    assert not skill_dir.exists()


def test_omitted_origin_keeps_name_only_uninstall(tmp_path: Path) -> None:
    manager = SkillManager(workspace_dir=str(tmp_path))
    skill_dir = _write_skill(tmp_path, "unmanaged-skill")

    result = asyncio.run(manager.handle_skills_uninstall({"name": "unmanaged-skill"}))

    assert result["success"] is True
    assert not skill_dir.exists()
