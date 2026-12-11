"""技能卸载必须把目录删除失败报告给调用方，而不是静默成功。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from jiuwenswarm.server.runtime.skill import skill_manager as sm


def _write_skill(workspace: Path, name: str = "demo-lock") -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: uninstall regression\n---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


def test_local_uninstall_reports_failure_and_keeps_ledger(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path)
    manager._add_local_skill({"name": "demo-lock", "origin": "local", "source": "local"})

    with patch.object(sm, "_safe_rmtree", return_value=False):
        result = asyncio.run(manager.handle_skills_uninstall({"name": "demo-lock"}))

    assert result["success"] is False
    assert result["error_code"] == sm.ERROR_SKILL_REMOVE_FAILED
    assert "技能目录删除失败" in result["detail"]
    assert str(dest) not in result["detail"]
    assert str(dest) not in result["error_message"]
    assert dest.is_dir()
    assert (dest / "SKILL.md").is_file()
    assert any(item.get("name") == "demo-lock" for item in manager.get_local_skills())


def test_local_uninstall_still_removes_skill_when_delete_succeeds(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path)
    manager._add_local_skill({"name": "demo-lock", "origin": "local", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall({"name": "demo-lock"}))

    assert result["success"] is True
    assert not dest.exists()
    assert not any(item.get("name") == "demo-lock" for item in manager.get_local_skills())


def test_enterprise_uninstall_reports_failure_and_keeps_installation(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path), service_id="svc", agent_id="agent")
    dest = _write_skill(tmp_path)
    manager.record_skill_installation(
        name="demo-lock",
        source_type="user",
        origin="local:demo-lock",
        source="local",
        entity_dir="demo-lock",
    )

    with patch.object(sm, "_safe_rmtree", return_value=False):
        result = asyncio.run(manager.handle_skills_web_uninstall({"name": "demo-lock"}))

    assert result["success"] is False
    assert result["error_code"] == sm.ERROR_SKILL_REMOVE_FAILED
    assert str(dest) not in result["error_message"]
    assert dest.is_dir()
    assert (dest / "SKILL.md").is_file()
    assert [item["name"] for item in manager.list_skill_installations()] == ["demo-lock"]


def test_mirror_cleanup_failure_does_not_keep_primary_registered(
    tmp_path: Path,
    monkeypatch,
) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path)
    mirror_root = tmp_path / "mirror-skills"
    mirror_dest = mirror_root / "demo-lock"
    mirror_dest.mkdir(parents=True)
    (mirror_dest / "SKILL.md").write_text("# mirror copy\n", encoding="utf-8")
    manager._add_local_skill({"name": "demo-lock", "origin": "local", "source": "local"})
    monkeypatch.setattr(manager, "_get_mirror_skills_dirs", lambda: [mirror_root])
    real_safe_rmtree = sm._safe_rmtree

    def fail_only_mirror(path: Path) -> bool:
        if Path(path) == mirror_dest:
            return False
        return real_safe_rmtree(path)

    monkeypatch.setattr(sm, "_safe_rmtree", fail_only_mirror)

    result = asyncio.run(manager.handle_skills_uninstall({"name": "demo-lock"}))

    assert result["success"] is True
    assert not dest.exists()
    assert mirror_dest.is_dir()
    assert not any(item.get("name") == "demo-lock" for item in manager.get_local_skills())
