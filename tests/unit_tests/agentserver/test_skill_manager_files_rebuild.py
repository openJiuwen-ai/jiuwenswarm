# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""skills.files.* / evolution.save / rebuild 契约测试."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill.archive_store import (
    ARCHIVE_DIRNAME,
    CONTENT_DIRNAME,
    INDEX_FILENAME,
    VERSIONS_DIRNAME,
)
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError


def _write_skill(skill_dir: Path, *, name: str, body: str = "# Body") -> None:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: demo\n---\n{body}\n",
        encoding="utf-8",
    )


def _write_version_bundle(
    skill_dir: Path,
    *,
    name: str,
    version: str = "2.0.0",
    storage_id: str = "ver-8f31d0",
    body: str = "# version body",
) -> Path:
    _write_version_index(skill_dir, version=version, storage_id=storage_id)
    content = (
        skill_dir / ARCHIVE_DIRNAME / VERSIONS_DIRNAME / CONTENT_DIRNAME / storage_id
    )
    _write_skill(content, name=name, body=body)
    return content


def _write_version_index(
    skill_dir: Path,
    *,
    version: str,
    storage_id: str,
) -> None:
    index_dir = skill_dir / ARCHIVE_DIRNAME / VERSIONS_DIRNAME
    index_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 2,
        "current_version": version,
        "installed_asset_id": "asset-1",
        "versions": [
            {
                "version": version,
                "storage_id": storage_id,
                "source": "skillhub",
                "checksum_sha256": "abc",
                "created_at": "2026-08-04T10:00:00Z",
                "updated_at": "2026-08-04T10:00:00Z",
            }
        ],
        "remote_asset_id": None,
        "last_published_version": None,
        "updated_at": "2026-08-04T10:00:00Z",
    }
    (index_dir / INDEX_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _pending_evolution(skill_id: str, content: str = "Always check paths first.") -> dict:
    return {
        "skill_id": skill_id,
        "version": "1.0.0",
        "updated_at": "2026-08-04T10:00:00Z",
        "entries": [
            {
                "id": "exp-001",
                "source": "user",
                "timestamp": "2026-08-04T10:00:00Z",
                "context": "demo",
                "applied": False,
                "score": 0.9,
                "change": {
                    "section": "Troubleshooting",
                    "action": "append",
                    "content": content,
                    "target": "body",
                },
            }
        ],
    }


@pytest.mark.asyncio
async def test_skills_files_list_hides_archive(manager: SkillManager) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "checklist.md").write_text("# ok", encoding="utf-8")
    archive_secret = skill_dir / ARCHIVE_DIRNAME / "secret.txt"
    archive_secret.parent.mkdir(parents=True)
    archive_secret.write_text("nope", encoding="utf-8")
    manager._add_local_skill({"name": "document-review", "source": "local"})

    result = await manager.handle_skills_files_list({"name": "document-review"})
    paths = {item["path"] for item in result["files"]}
    assert "SKILL.md" in paths
    assert "references" in paths
    assert "references/checklist.md" in paths
    assert not any(p == ARCHIVE_DIRNAME or p.startswith(f"{ARCHIVE_DIRNAME}/") for p in paths)


@pytest.mark.asyncio
async def test_skills_files_get_text_and_reject_archive(manager: SkillManager) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "checklist.md").write_text("# checklist", encoding="utf-8")
    manager._add_local_skill({"name": "document-review", "source": "local"})

    data = await manager.handle_skills_files_get(
        {"name": "document-review", "path": "references/checklist.md"}
    )
    assert data["path"] == "references/checklist.md"
    assert data["type"] == "file"
    assert data["encoding"] == "utf-8"
    assert "checklist" in data["content"]

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_files_get(
            {"name": "document-review", "path": ".archive/secret.txt"}
        )
    assert exc_info.value.code == "SKILL_UNSAFE_PATH"

    with pytest.raises(SkillRpcError):
        await manager.handle_skills_files_get(
            {"name": "document-review", "path": "../outside.md"}
        )


@pytest.mark.asyncio
async def test_skills_files_get_binary_returns_download_url(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review")
    bin_path = skill_dir / "clip.png"
    bin_path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    manager._add_local_skill({"name": "document-review", "source": "local"})

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.web_file_download.build_file_download_info",
        lambda *args, **kwargs: {
            "download_url": "/file-api/download?token=demo",
            "download_token": "demo",
            "name": "clip.png",
            "size": 8,
            "mime_type": "image/png",
        },
    )

    data = await manager.handle_skills_files_get(
        {"name": "document-review", "path": "clip.png", "session_id": "s1"}
    )
    assert "content" not in data
    assert data["download_url"] == "/file-api/download?token=demo"


@pytest.mark.asyncio
@pytest.mark.parametrize("versioned", [False, True])
async def test_evolution_save_refreshes_generated_files(manager: SkillManager, versioned: bool) -> None:
    from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore

    name = "document-review"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name, body="# Workspace")
    roots = [skill]
    if versioned:
        roots.append(_write_version_bundle(skill, name=name, body="# Published"))
    manager._add_local_skill({"name": name, "source": "teamskillshub" if versioned else "local"})
    log = _pending_evolution(name, "Old rule")
    other = _pending_evolution(name, "Keep this example")["entries"][0]
    other["id"] = "exp-002"
    other["change"]["section"] = "Examples"
    log["entries"].append(other)
    for root in roots:
        (root / "evolutions.json").write_text(json.dumps(log), encoding="utf-8")
        await EvolutionStore(str(root.parent)).render_evolution_markdown(root.name)
        (root / "evolution" / "notes.md").write_text("Manual notes", encoding="utf-8")

    log["entries"][0]["change"]["content"] = "New rule"
    await manager.handle_skills_evolution_save({"name": name, "entries": log["entries"]})
    preview = await manager.handle_skills_files_get({"name": name, "path": "evolution/troubleshooting.md"})
    assert "New rule" in preview["content"]
    for root in roots:
        for path in (root / "SKILL.md", root / "evolution" / "troubleshooting.md"):
            text = path.read_text(encoding="utf-8")
            assert "New rule" in text and "Old rule" not in text

    await manager.handle_skills_evolution_save({"name": name, "entries": [other]})
    for root in roots:
        assert not (root / "evolution" / "troubleshooting.md").exists()
        assert "Keep this example" in (root / "evolution" / "examples.md").read_text(encoding="utf-8")

    await manager.handle_skills_evolution_save({"name": name, "entries": []})
    for root in roots:
        index = (root / "SKILL.md").read_text(encoding="utf-8")
        assert "evolution-index-start" not in index
        assert ("# Workspace" if root == skill else "# Published") in index
        assert not (root / "evolution" / "examples.md").exists()
        assert (root / "evolution" / "notes.md").read_text(encoding="utf-8") == "Manual notes"


@pytest.mark.asyncio
async def test_evolution_save_omits_skipped_entries_from_preview(manager: SkillManager) -> None:
    name = "local-doc"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name)
    manager._add_local_skill({"name": name, "source": "local"})
    active = _pending_evolution(name, "Show this")["entries"][0]
    skipped = _pending_evolution(name, "Skip this")["entries"][0]
    skipped["id"] = "exp-002"
    skipped["change"].update(section="Examples", skip_reason="already applied")

    saved = await manager.handle_skills_evolution_save({"name": name, "entries": [active, skipped]})
    assert saved["entry_count"] == 2
    preview = skill / "evolution" / "troubleshooting.md"
    assert "Show this" in preview.read_text(encoding="utf-8")
    assert not (skill / "evolution" / "examples.md").exists()
    assert "Skip this" not in (skill / "SKILL.md").read_text(encoding="utf-8")

    await manager.handle_skills_evolution_save({"name": name, "entries": [skipped]})
    assert not preview.exists()
    assert "evolution-index-start" not in (skill / "SKILL.md").read_text(encoding="utf-8")
    assert "Skip this" in (skill / "evolutions.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["append", "skip"])
async def test_evolution_save_checks_sections_before_rendering(manager: SkillManager, monkeypatch, action: str) -> None:
    from unittest.mock import AsyncMock

    name = "local-doc"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name)
    manager._add_local_skill({"name": name, "source": "local"})
    entries = _pending_evolution(name)["entries"]
    entries[0]["change"].update(action=action, section="Uncategorized")
    render = AsyncMock(return_value=(b"", {}))
    monkeypatch.setattr("jiuwenswarm.server.runtime.skill.skill_manager._render_evolution_files", render)

    with pytest.raises(ValueError, match="section"):
        await manager.handle_skills_evolution_save({"name": name, "entries": entries})
    render.assert_not_awaited()
    assert not (skill / "evolutions.json").exists()


@pytest.mark.asyncio
async def test_evolution_save_preserves_files_on_incomplete_render(manager: SkillManager, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore

    name = "local-doc"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name)
    manager._add_local_skill({"name": name, "source": "local"})
    await manager.handle_skills_evolution_save({"name": name, "entries": _pending_evolution(name)["entries"]})
    paths = [skill / "SKILL.md", skill / "evolutions.json", skill / "evolution" / "troubleshooting.md"]
    before = [p.read_bytes() for p in paths]
    monkeypatch.setattr(EvolutionStore, "render_evolution_markdown", AsyncMock())

    with pytest.raises(RuntimeError, match="Incomplete evolution Markdown"):
        changed = _pending_evolution(name, "New")["entries"]
        await manager.handle_skills_evolution_save({"name": name, "entries": changed})
    assert [p.read_bytes() for p in paths] == before


@pytest.mark.asyncio
async def test_evolution_save_rolls_back_generated_files(manager: SkillManager, monkeypatch) -> None:
    name = "document-review"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name)
    _write_version_bundle(skill, name=name)
    manager._add_local_skill({"name": name, "source": "teamskillshub"})
    entries = _pending_evolution(name)["entries"]
    await manager.handle_skills_evolution_save({"name": name, "entries": entries})

    def snapshot():
        return {p: p.read_bytes() for p in skill.rglob("*") if p.is_file()}

    def fail_update(*args):
        raise OSError("version update failed")

    original = snapshot()
    assert sum(path.name == "troubleshooting.md" for path in original) == 2
    monkeypatch.setattr("jiuwenswarm.server.runtime.skill.skill_manager.touch_version_metadata", fail_update)
    with pytest.raises(RuntimeError, match="version update failed"):
        await manager.handle_skills_evolution_save({"name": name, "entries": []})
    assert snapshot() == original


@pytest.mark.asyncio
async def test_evolution_save_preserves_manual_file_on_name_collision(manager: SkillManager) -> None:
    name = "document-review"
    skill = manager._skills_dir / name
    _write_skill(skill, name=name)
    manager._add_local_skill({"name": name, "source": "local"})
    manual = skill / "evolution" / "troubleshooting.md"
    manual.parent.mkdir()
    manual.write_text("My checklist", encoding="utf-8")
    entries = _pending_evolution(name)["entries"]

    with pytest.raises(RuntimeError, match="troubleshooting.md"):
        await manager.handle_skills_evolution_save({"name": name, "entries": entries})
    assert manual.read_text(encoding="utf-8") == "My checklist"
    assert not (skill / "evolutions.json").exists()
    assert "evolution-index-start" not in (skill / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_evolution_save_syncs_default_version_copy(manager: SkillManager) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review", body="# workspace")
    content = _write_version_bundle(skill_dir, name="document-review")
    manager._add_local_skill({"name": "document-review", "source": "teamskillshub"})

    entries = [
        {
            "id": "exp-001",
            "change": {"content": "Check governing law first."},
        }
    ]
    result = await manager.handle_skills_evolution_save(
        {"name": "document-review", "entries": entries}
    )
    assert result["success"] is True
    assert result["entry_count"] == 1

    ws_evo = json.loads((skill_dir / "evolutions.json").read_text(encoding="utf-8"))
    ver_evo = json.loads((content / "evolutions.json").read_text(encoding="utf-8"))
    assert ws_evo["entries"][0]["change"]["content"] == "Check governing law first."
    assert ver_evo["entries"][0]["change"]["content"] == "Check governing law first."


@pytest.mark.asyncio
async def test_rebuild_unversioned_returns_followup(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = manager._skills_dir / "local-doc"
    _write_skill(skill_dir, name="local-doc", body="# original")
    (skill_dir / "evolutions.json").write_text(
        json.dumps(_pending_evolution("local-doc"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    manager._add_local_skill({"name": "local-doc", "source": "local"})

    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        manager,
        "_prepare_evolve_rebuild_followup",
        AsyncMock(
            return_value={
                "result_type": "followup",
                "action": "run_rebuild_followup",
                "followup_prompt": "Please rebuild local-doc",
                "skill_name": "local-doc",
            }
        ),
    )

    result = await manager.handle_skills_rebuild({"name": "local-doc", "version": None})
    assert result["success"] is True
    assert result["result_type"] == "followup"
    assert result["action"] == "run_rebuild_followup"
    assert "Please rebuild local-doc" in result["followup_prompt"]
    # prepare 层不改写 SKILL.md，交给 interface 静默 Agent follow-up
    assert "# original" in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    # rebuild 后清除经验文件，详情不再展示经验入口
    assert not (skill_dir / "evolutions.json").exists()
    listed = await manager.handle_skills_list({})
    card = next(s for s in listed["skills"] if s["name"] == "local-doc")
    assert card["has_evolutions"] is False


@pytest.mark.asyncio
async def test_rebuild_default_version_returns_followup_and_syncs_mid_state(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review", body="# workspace original")
    content = _write_version_bundle(
        skill_dir, name="document-review", body="# version original"
    )
    (skill_dir / "evolutions.json").write_text(
        json.dumps(_pending_evolution("document-review"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    manager._add_local_skill({"name": "document-review", "source": "teamskillshub"})

    async def _fake_prepare(store, skill_name, **kwargs):
        staged = Path(store.base_dir) / skill_name
        evo = staged / "evolutions.json"
        if evo.is_file():
            data = json.loads(evo.read_text(encoding="utf-8"))
            data["entries"] = []
            evo.write_text(json.dumps(data), encoding="utf-8")
        (staged / "archive").mkdir(exist_ok=True)
        return {
            "result_type": "followup",
            "action": "run_rebuild_followup",
            "followup_prompt": "rebuild document-review",
            "skill_name": skill_name,
        }

    monkeypatch.setattr(
        manager,
        "_prepare_evolve_rebuild_followup",
        _fake_prepare,
    )

    result = await manager.handle_skills_rebuild(
        {"name": "document-review", "version": "2.0.0"}
    )
    assert result["success"] is True
    assert result["result_type"] == "followup"
    assert result["rebuild_target"]["is_default"] is True
    assert result["rebuild_target"]["swap_workspace"] is False

    assert not (skill_dir / "evolutions.json").exists()
    assert not (content / "evolutions.json").exists()
    detail = await manager.handle_skills_get({"name": "document-review"})
    assert detail["has_evolutions"] is False


@pytest.mark.asyncio
async def test_skills_files_list_rejects_version_param(manager: SkillManager) -> None:
    skill_dir = manager._skills_dir / "document-review"
    _write_skill(skill_dir, name="document-review")
    manager._add_local_skill({"name": "document-review", "source": "local"})

    with pytest.raises(ValueError, match="不接受 version"):
        await manager.handle_skills_files_list(
            {"name": "document-review", "version": "2.0.0"}
        )


@pytest.mark.asyncio
async def test_rebuild_non_default_sets_swap_workspace(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill_dir = manager._skills_dir / "multi-ver"
    _write_skill(skill_dir, name="multi-ver", body="# workspace untouched")
    index_dir = skill_dir / ARCHIVE_DIRNAME / VERSIONS_DIRNAME
    index_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 2,
        "current_version": "2.0.0",
        "installed_asset_id": "asset-1",
        "versions": [
            {
                "version": "1.0.0",
                "storage_id": "ver-old",
                "source": "skillhub",
                "checksum_sha256": "old",
                "created_at": "2026-08-01T10:00:00Z",
                "updated_at": "2026-08-01T10:00:00Z",
            },
            {
                "version": "2.0.0",
                "storage_id": "ver-new",
                "source": "skillhub",
                "checksum_sha256": "new",
                "created_at": "2026-08-04T10:00:00Z",
                "updated_at": "2026-08-04T10:00:00Z",
            },
        ],
        "remote_asset_id": None,
        "last_published_version": None,
        "updated_at": "2026-08-04T10:00:00Z",
    }
    (index_dir / INDEX_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    old_content = (
        skill_dir / ARCHIVE_DIRNAME / VERSIONS_DIRNAME / CONTENT_DIRNAME / "ver-old"
    )
    new_content = (
        skill_dir / ARCHIVE_DIRNAME / VERSIONS_DIRNAME / CONTENT_DIRNAME / "ver-new"
    )
    _write_skill(old_content, name="multi-ver", body="# old version")
    _write_skill(new_content, name="multi-ver", body="# default version")
    manager._add_local_skill({"name": "multi-ver", "source": "teamskillshub"})

    entries = _pending_evolution("multi-ver")["entries"]
    await manager.handle_skills_evolution_save({"name": "multi-ver", "entries": entries})
    preview = skill_dir / "evolution" / "troubleshooting.md"
    assert preview.is_file()
    assert "evolution-index-start" in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    notes = skill_dir / "evolution" / "notes.md"
    notes.write_text("Manual notes", encoding="utf-8")

    async def _fake_prepare(store, skill_name, **kwargs):
        staged = Path(store.base_dir) / skill_name
        evo = staged / "evolutions.json"
        if evo.is_file():
            data = json.loads(evo.read_text(encoding="utf-8"))
            data["entries"] = []
            evo.write_text(json.dumps(data), encoding="utf-8")
        return {
            "result_type": "followup",
            "action": "run_rebuild_followup",
            "followup_prompt": "rebuild multi-ver",
            "skill_name": skill_name,
        }

    monkeypatch.setattr(
        manager,
        "_prepare_evolve_rebuild_followup",
        _fake_prepare,
    )

    result = await manager.handle_skills_rebuild(
        {"name": "multi-ver", "version": "1.0.0"}
    )
    assert result["success"] is True
    assert result["result_type"] == "followup"
    assert result["rebuild_target"]["swap_workspace"] is True
    assert result["rebuild_target"]["is_default"] is False
    # prepare 后目标版本与 workspace 的 evolutions 均已清除
    assert "# workspace untouched" in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert not (old_content / "evolutions.json").exists()
    assert not (skill_dir / "evolutions.json").exists()
    assert not preview.exists()
    assert "evolution-index-start" not in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert notes.read_text(encoding="utf-8") == "Manual notes"
    assert "# default version" in (new_content / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_rebuild_without_evolutions_fails(manager: SkillManager) -> None:
    skill_dir = manager._skills_dir / "empty-evo"
    _write_skill(skill_dir, name="empty-evo")
    manager._add_local_skill({"name": "empty-evo", "source": "local"})

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_rebuild({"name": "empty-evo", "version": None})
    assert exc_info.value.code == "SKILL_REBUILD_FAILED"


def test_req_methods_registered() -> None:
    from jiuwenswarm.common.schema.message import ReqMethod

    assert ReqMethod.SKILLS_FILES_LIST.value == "skills.files.list"
    assert ReqMethod.SKILLS_FILES_GET.value == "skills.files.get"
    assert ReqMethod.SKILLS_REBUILD.value == "skills.rebuild"
