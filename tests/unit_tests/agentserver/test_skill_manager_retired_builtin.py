from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

_RETIRED = "delayed-restart-app"


def _write_skill(workspace: Path, name: str) -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: retired skill\n---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


def _write_state(
    workspace: Path,
    *,
    plugins: list[dict] | None = None,
    local_skills: list[dict] | None = None,
    configs: dict | None = None,
) -> Path:
    state_file = workspace / "skills" / "skills_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "marketplaces": [],
                "installed_plugins": plugins or [],
                "local_skills": local_skills or [],
                "skill_configs": configs or {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return state_file


def test_retired_builtin_skill_removes_directory_and_ledger_entries(tmp_path: Path) -> None:
    workspace = tmp_path / "personal"
    skill_dir = _write_skill(workspace, _RETIRED)
    builtin_record = {
        "name": _RETIRED,
        "source": "builtin",
        "origin": f"builtin:{_RETIRED}",
        "marketplace": "builtin",
    }
    state_file = _write_state(
        workspace,
        plugins=[builtin_record],
        local_skills=[builtin_record],
        configs={_RETIRED: {"enabled": False}},
    )

    manager = SkillManager(workspace_dir=str(workspace))

    assert not skill_dir.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["installed_plugins"] == []
    assert state["local_skills"] == []
    assert _RETIRED not in state["skill_configs"]
    assert manager.list_skill_installations() == []


def test_retired_cleanup_failure_keeps_records_and_skips_local_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "personal"
    skill_dir = _write_skill(workspace, _RETIRED)
    builtin_record = {
        "name": _RETIRED,
        "source": "builtin",
        "origin": f"builtin:{_RETIRED}",
        "marketplace": "builtin",
    }
    state_file = _write_state(
        workspace,
        plugins=[builtin_record],
        configs={_RETIRED: {"enabled": False}},
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager._safe_rmtree",
        lambda _path: False,
    )

    manager = SkillManager(workspace_dir=str(workspace))

    assert skill_dir.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert [record["name"] for record in state["installed_plugins"]] == [_RETIRED]
    assert state["skill_configs"][_RETIRED]["enabled"] is False
    assert manager.get_local_skills() == []


def test_retired_cleanup_preserves_local_record_and_directory(tmp_path: Path) -> None:
    workspace = tmp_path / "personal"
    skill_dir = _write_skill(workspace, _RETIRED)
    local_record = {
        "name": _RETIRED,
        "origin": f"local:{_RETIRED}",
        "source": "local",
    }
    state_file = _write_state(
        workspace,
        local_skills=[local_record],
        configs={_RETIRED: {"enabled": False}},
    )

    manager = SkillManager(workspace_dir=str(workspace))

    assert skill_dir.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["local_skills"] == [local_record]
    assert state["skill_configs"][_RETIRED]["enabled"] is False
    assert manager.get_local_skills() == [local_record]


def test_retired_cleanup_preserves_enterprise_prebuilt_record_and_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager.is_enterprise",
        lambda: True,
    )
    workspace = tmp_path / "tenant"
    skill_dir = _write_skill(workspace, _RETIRED)
    prebuilt_record = {
        "name": _RETIRED,
        "source_type": "prebuilt",
        "origin": "https://artifacts.example/delayed-restart-app.zip",
        "source": "customer-skillhub",
        "version": "1.0.0",
    }
    state_file = _write_state(workspace, plugins=[prebuilt_record])

    manager = SkillManager(workspace_dir=str(workspace))

    assert skill_dir.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["installed_plugins"] == [prebuilt_record]
    assert [record["name"] for record in manager.list_skill_installations()] == [_RETIRED]


def test_retired_cleanup_symlink_outside_skills_root_does_not_break_init(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "personal"
    external_skill = tmp_path / "external-skill"
    external_skill.mkdir(parents=True, exist_ok=True)
    (external_skill / "SKILL.md").write_text(
        f"---\nname: {_RETIRED}\ndescription: linked skill\n---\n# {_RETIRED}\n",
        encoding="utf-8",
    )
    skills_dir = workspace / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_link = skills_dir / _RETIRED
    try:
        skill_link.symlink_to(external_skill, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    state_file = _write_state(workspace)
    initial_state = state_file.read_text(encoding="utf-8")

    manager = SkillManager(workspace_dir=str(workspace))

    assert skill_link.is_symlink()
    assert (external_skill / "SKILL.md").exists()
    assert state_file.read_text(encoding="utf-8") == initial_state
    assert manager.get_local_skills() == []
