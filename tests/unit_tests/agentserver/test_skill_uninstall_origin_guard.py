"""Single-skill uninstall must not degrade to name-only deletion on an unknown origin."""

from __future__ import annotations

import asyncio
from pathlib import Path

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

ORIGIN = "https://skills.example/sds-fixture.zip"
UPLOAD_ORIGIN = "file-api:upload"


def _write_skill(workspace: Path, name: str) -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: origin guard\n---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


def _record_user_skill(
    manager: SkillManager,
    name: str,
    *,
    skill_id: str = "sds-contract-skill",
) -> dict:
    return manager.record_skill_installation(
        name=name,
        source_type="user",
        origin=ORIGIN,
        source="skill-source",
        source_id="sds-fixture",
        skill_id=skill_id,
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


def _append_upload_installation(manager: SkillManager, name: str) -> dict:
    """写入一条 origin='file-api:upload' 的企业安装账本记录.

    上传安装走 ``replace_by_name`` + ``_add_installed_plugin``，当前身份键按
    origin 去重；但历史账本里同一 origin 下可以留下多条记录，测试直接落盘
    构造这种数据形态。
    """
    record = {
        "name": name,
        "declared_name": name,
        "entity_dir": name,
        "source_type": "user",
        "source": "file-api",
        "origin": UPLOAD_ORIGIN,
        "version": "1.0.0",
        "installed_at": "2026-12-15T00:00:00+00:00",
        "enabled": True,
    }
    manager._state.setdefault("installed_plugins", []).append(record)
    manager._save_state()
    return record


def test_multiple_installations_share_origin_uninstall_target(tmp_path: Path) -> None:
    """企业版多次上传会在同一 origin 下留下多条记录，卸载要按 name 命中目标。"""
    manager = SkillManager(workspace_dir=str(tmp_path))
    kept_dir = _write_skill(tmp_path, "upload-keep")
    target_dir = _write_skill(tmp_path, "upload-target")
    _append_upload_installation(manager, "upload-keep")
    _append_upload_installation(manager, "upload-target")
    assert len(manager.list_skill_installations()) == 2

    result = asyncio.run(
        manager.handle_skills_uninstall({"name": "upload-target", "origin": UPLOAD_ORIGIN})
    )

    assert result["success"] is True
    assert not target_dir.exists()
    assert kept_dir.is_dir()
    assert [r["name"] for r in manager.list_skill_installations()] == ["upload-keep"]


def test_origin_of_another_skill_does_not_delete_it(tmp_path: Path) -> None:
    """origin 唯一命中别的技能时，不能按 origin 把那条删掉。"""
    manager = SkillManager(workspace_dir=str(tmp_path))
    other_dir = _write_skill(tmp_path, "upload-other")
    _append_upload_installation(manager, "upload-other")

    result = asyncio.run(
        manager.handle_skills_uninstall({"name": "not-installed", "origin": UPLOAD_ORIGIN})
    )

    assert result["success"] is False
    assert result["error_code"] == "not_found"
    assert other_dir.is_dir()
    assert [r["name"] for r in manager.list_skill_installations()] == ["upload-other"]


def test_unknown_name_under_shared_origin_deletes_nothing(tmp_path: Path) -> None:
    """同一 origin 多条记录时，未安装的 name 不能删掉其中任意一条。"""
    manager = SkillManager(workspace_dir=str(tmp_path))
    first_dir = _write_skill(tmp_path, "upload-first")
    second_dir = _write_skill(tmp_path, "upload-second")
    _append_upload_installation(manager, "upload-first")
    _append_upload_installation(manager, "upload-second")

    result = asyncio.run(
        manager.handle_skills_uninstall({"name": "not-installed", "origin": UPLOAD_ORIGIN})
    )

    assert result["success"] is False
    assert result["error_code"] == "not_found"
    assert first_dir.is_dir()
    assert second_dir.is_dir()
    assert sorted(r["name"] for r in manager.list_skill_installations()) == [
        "upload-first",
        "upload-second",
    ]
