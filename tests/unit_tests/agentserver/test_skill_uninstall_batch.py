"""Batch uninstall keeps single-skill rules and reports each item."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import REST_ROUTES
from jiuwenswarm.server.dispatch import HANDLERS
from jiuwenswarm.server.handlers.skills import handle_skills_request
from jiuwenswarm.server.runtime.agent_adapter.management_routes import _SKILL_ROUTES
from jiuwenswarm.server.runtime.skill import skill_manager as sm


def _write_skill(workspace: Path, name: str, *, kind: str = "") -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    kind_line = f"kind: {kind}\n" if kind else ""
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: batch uninstall\n{kind_line}---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


_PACK_BODY = """# Pack

## When to use

Use for the complete task.

## Do not use

Do not use for one step.

## Required inputs

The user goal.

## Side effects and confirmation

Follow member permissions.

## Included Skills

- `first-skill`
- `second-skill`

## Execution Process

Run the members in order.

## Failure handling

Return partial results.

## Final output

Return the combined result.
"""


def _write_pack(
    workspace: Path,
    name: str,
    members: tuple[str, ...] = ("first-skill", "second-skill"),
) -> None:
    root = workspace / "skills" / name
    root.mkdir(parents=True, exist_ok=True)
    member_yaml = "\n".join(f"  - {member}" for member in members)
    (root / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "kind: skillpack\n"
        "description: batch pack\n"
        "skills:\n"
        f"{member_yaml}\n"
        "---\n"
        f"{_PACK_BODY}",
        encoding="utf-8",
    )


def _result_by_name(payload: dict, name: str) -> dict:
    matches = [item for item in payload["results"] if item["name"] == name]
    assert len(matches) == 1
    return matches[0]


def test_batch_route_is_registered_without_path_name() -> None:
    assert ReqMethod.SKILLS_UNINSTALL_BATCH.value == "skills.uninstall_batch"
    assert REST_ROUTES["skills.uninstall_batch"] == ("POST", "/skills/actions/uninstall-batch")
    assert "{name}" not in REST_ROUTES["skills.uninstall_batch"][1]
    assert HANDLERS[ReqMethod.SKILLS_UNINSTALL_BATCH] is handle_skills_request
    assert _SKILL_ROUTES[ReqMethod.SKILLS_UNINSTALL_BATCH] == "handle_skills_uninstall_batch"


def test_batch_uninstalls_two_local_skills(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    first = _write_skill(tmp_path, "alpha")
    second = _write_skill(tmp_path, "beta")
    manager._add_local_skill({"name": "alpha", "origin": "local", "source": "local"})
    manager._add_local_skill({"name": "beta", "origin": "local", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "alpha"}, {"name": "beta"}],
    }))

    assert result["success"] is True
    assert result["succeeded_count"] == 2
    assert result["failed_count"] == 0
    assert not first.exists()
    assert not second.exists()
    assert manager.get_local_skills() == []


def test_batch_keeps_going_when_one_skill_is_prebuilt(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    user_dir = _write_skill(tmp_path, "user-skill")
    prebuilt_dir = _write_skill(tmp_path, "managed-skill")
    manager._add_local_skill({"name": "user-skill", "origin": "local", "source": "local"})
    manager.record_skill_installation(
        name="managed-skill",
        source_type="prebuilt",
        origin="prebuilt:managed-skill",
        source="prebuilt",
        entity_dir="managed-skill",
    )

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "user-skill"}, {"name": "managed-skill"}],
    }))

    assert result["success"] is False
    assert _result_by_name(result, "user-skill")["success"] is True
    assert _result_by_name(result, "managed-skill")["error_code"] == "prebuilt_not_removable"
    assert not user_dir.exists()
    assert prebuilt_dir.is_dir()
    assert [item["name"] for item in manager.list_skill_installations()] == ["managed-skill"]


def test_batch_reports_directory_delete_failure_and_continues(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    locked = _write_skill(tmp_path, "locked-skill")
    free = _write_skill(tmp_path, "free-skill")
    manager._add_local_skill({"name": "locked-skill", "origin": "local", "source": "local"})
    manager._add_local_skill({"name": "free-skill", "origin": "local", "source": "local"})
    original = sm._safe_rmtree

    def fail_locked(path: Path) -> bool:
        if Path(path).name == "locked-skill":
            return False
        return original(path)

    with patch.object(sm, "_safe_rmtree", side_effect=fail_locked):
        result = asyncio.run(manager.handle_skills_uninstall_batch({
            "items": [{"name": "locked-skill"}, {"name": "free-skill"}],
        }))

    assert _result_by_name(result, "locked-skill")["error_code"] == sm.ERROR_SKILL_REMOVE_FAILED
    assert _result_by_name(result, "free-skill")["success"] is True
    assert locked.is_dir()
    assert not free.exists()
    assert any(item.get("name") == "locked-skill" for item in manager.get_local_skills())


def test_batch_blocks_member_that_is_still_referenced(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    member = _write_skill(tmp_path, "first-skill")
    _write_pack(tmp_path, "demo-pack")

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "first-skill"}],
    }))

    item = _result_by_name(result, "first-skill")
    assert item["success"] is False
    assert item["error_code"] == "SKILL_REFERENCED_BY_PACK"
    assert item["referencing_skillpacks"] == ["demo-pack"]
    assert member.is_dir()
    assert (tmp_path / "skills" / "demo-pack").is_dir()


def test_batch_rejects_invalid_requests_without_deleting(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    kept = _write_skill(tmp_path, "kept-skill")
    manager._add_local_skill({"name": "kept-skill", "origin": "local", "source": "local"})

    cases = [
        {"items": []},
        {"items": [{"name": ["kept-skill"]}]},
        {"items": [{"name": "kept-skill", "origin": {}}]},
        {"items": "kept-skill"},
        {"items": [{"name": f"skill-{index}"} for index in range(sm.BATCH_UNINSTALL_LIMIT + 1)]},
    ]
    codes = []
    for params in cases:
        result = asyncio.run(manager.handle_skills_uninstall_batch(params))
        codes.append(result["error_code"])
        assert result["results"] == []
        assert result["success"] is False

    assert codes[:4] == ["invalid_params"] * 4
    assert codes[4] == "batch_too_large"
    assert kept.is_dir()
    assert any(item.get("name") == "kept-skill" for item in manager.get_local_skills())


def test_batch_dedupes_the_same_name_and_origin(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path, "alpha")
    manager._add_local_skill({"name": "alpha", "origin": "local", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [
            {"name": "alpha", "origin": "local"},
            {"name": "alpha", "origin": "local"},
        ],
    }))

    assert result["total"] == 1
    assert result["results"][0]["success"] is True
    assert result["results"][0]["origin"] == "local"
    assert not dest.exists()


def test_batch_uninstalls_each_skill_that_shares_local_origin(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    first = _write_skill(tmp_path, "alpha")
    second = _write_skill(tmp_path, "beta")
    kept = _write_skill(tmp_path, "kept-skill")
    manager._add_local_skill({"name": "alpha", "origin": "local", "source": "local"})
    manager._add_local_skill({"name": "beta", "origin": "local", "source": "local"})
    manager._add_local_skill({"name": "kept-skill", "origin": "hub:kept", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [
            {"name": "alpha", "origin": "local"},
            {"name": "beta", "origin": "local"},
        ],
    }))

    assert result["success"] is True
    assert result["succeeded_count"] == 2
    assert _result_by_name(result, "alpha")["origin"] == "local"
    assert _result_by_name(result, "beta")["origin"] == "local"
    assert not first.exists()
    assert not second.exists()
    assert kept.is_dir()


def test_batch_treats_project_origin_as_name_only(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    first = _write_skill(tmp_path, "alpha")
    second = _write_skill(tmp_path, "beta")
    manager._add_local_skill({"name": "alpha", "origin": "project", "source": "local"})
    manager._add_local_skill({"name": "beta", "origin": "project", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [
            {"name": "alpha", "origin": "project"},
            {"name": "beta", "origin": "project"},
        ],
    }))

    assert result["success"] is True
    assert not first.exists()
    assert not second.exists()


def test_batch_dedupes_local_placeholder_with_omitted_origin(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path, "alpha")
    manager._add_local_skill({"name": "alpha", "origin": "local", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "alpha", "origin": "local"}, {"name": "alpha"}],
    }))

    assert result["total"] == 1
    assert result["results"][0]["success"] is True
    assert result["results"][0]["origin"] == "local"
    assert not dest.exists()


def test_batch_keeps_prefixed_local_origin_exact(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path, "alpha")
    manager._add_local_skill({"name": "alpha", "origin": "local:alpha", "source": "local"})

    missed = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "alpha", "origin": "local:other"}],
    }))

    assert missed["results"][0]["error_code"] == "not_found"
    assert dest.is_dir()

    removed = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "alpha", "origin": "local:alpha"}],
    }))

    assert removed["success"] is True
    assert not dest.exists()


def test_batch_removes_container_member_with_its_pack(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    container = tmp_path / "skills" / "container-pack"
    member = container / "skills" / "first-skill"
    member.mkdir(parents=True)
    (member / "SKILL.md").write_text(
        "---\nname: first-skill\ndescription: member\n---\n# first-skill\n",
        encoding="utf-8",
    )

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "first-skill"}, {"name": "container-pack"}],
    }))

    assert _result_by_name(result, "container-pack")["success"] is True
    member_result = _result_by_name(result, "first-skill")
    assert member_result["success"] is True
    assert member_result["removed_with_pack"] is True
    assert not container.exists()


def test_batch_uninstalls_external_member_after_its_pack(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    member = _write_skill(tmp_path, "first-skill")
    _write_pack(tmp_path, "demo-pack")

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "first-skill"}, {"name": "demo-pack"}],
    }))

    assert [item["name"] for item in result["results"]] == ["first-skill", "demo-pack"]
    assert _result_by_name(result, "demo-pack")["success"] is True
    member_result = _result_by_name(result, "first-skill")
    assert member_result["success"] is True
    assert member_result["removed_with_pack"] is False
    assert not member.exists()
    assert not (tmp_path / "skills" / "demo-pack").exists()


def test_batch_origin_deletes_only_the_matching_installation(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    kept = _write_skill(tmp_path, "docx-b")
    removed = _write_skill(tmp_path, "docx-a")
    manager._state["installed_plugins"] = [
        {
            "name": "docx",
            "origin": "hub:a",
            "source_type": "user",
            "entity_dir": "docx-a",
        },
        {
            "name": "docx",
            "origin": "hub:b",
            "source_type": "user",
            "entity_dir": "docx-b",
        },
    ]
    manager._save_state()

    result = asyncio.run(manager.handle_skills_uninstall_batch({
        "items": [{"name": "docx", "origin": "hub:a"}],
    }))

    assert result["success"] is True
    assert result["results"][0]["origin"] == "hub:a"
    assert not removed.exists()
    assert kept.is_dir()
    remaining = manager.list_skill_installations()
    assert [item["origin"] for item in remaining] == ["hub:b"]


def test_single_uninstall_still_removes_one_local_skill(tmp_path: Path) -> None:
    manager = sm.SkillManager(workspace_dir=str(tmp_path))
    dest = _write_skill(tmp_path, "alpha")
    manager._add_local_skill({"name": "alpha", "origin": "local", "source": "local"})

    result = asyncio.run(manager.handle_skills_uninstall({"name": "alpha"}))

    assert result["success"] is True
    assert not dest.exists()
