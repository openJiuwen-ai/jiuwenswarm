"""Exercise catalog installation, real discovery boundaries and legacy migration."""

import json
import asyncio
import re
import shutil
import hashlib
import os
import io
import zipfile
from pathlib import Path

import pytest

from jiuwenswarm.common import utils
from jiuwenswarm.common.builtin_skills import (
    BUILTIN_CATALOG_NAME,
    list_installed_catalog_capabilities,
    migrate_builtin_catalog,
    skill_tree_digest,
    with_builtin_catalog,
)
from jiuwenswarm.common import paths


def _workspace(tmp_path):
    builtin = tmp_path / "builtin"
    seed = builtin / BUILTIN_CATALOG_NAME
    leaf = seed / "references" / "capabilities" / "sample"
    leaf.mkdir(parents=True)
    (seed / "SKILL.md").write_text("---\nname: workswarm-builtin\ndescription: catalog\n---\n", encoding="utf-8")
    (leaf / "SKILL.md").write_text("---\nname: sample\ndescription: sample\n---\n", encoding="utf-8")
    (seed / "legacy_hashes.json").write_text(json.dumps({"sample": skill_tree_digest(leaf)}), encoding="utf-8")
    skills = tmp_path / "skills"
    shutil.copytree(seed, skills / BUILTIN_CATALOG_NAME)
    shutil.copytree(leaf, skills / "sample")
    state = {"installed_plugins": [{"name": "sample", "source": "builtin"}], "skill_configs": {"sample": {"enabled": False}}}
    (skills / "skills_state.json").write_text(json.dumps(state), encoding="utf-8")
    return builtin, skills


def _resource_path(path):
    if os.name == "nt" and not str(path).startswith("\\\\?\\"):
        return Path("\\\\?\\" + str(path.resolve()))
    return path


def test_migration_archives_unchanged_skills_and_preserves_disabled_choice(tmp_path):
    builtin, skills = _workspace(tmp_path)
    original = (skills / "sample" / "SKILL.md").read_bytes()
    migrate_builtin_catalog(builtin, skills)
    migrate_builtin_catalog(builtin, skills)
    assert not (skills / "sample").exists()
    assert (skills / BUILTIN_CATALOG_NAME / ".legacy" / "sample" / "SKILL.md").read_bytes() == original
    state = json.loads((skills / "skills_state.json").read_text())
    assert state["installed_plugins"] == []
    assert state["builtin_catalog_migrated"] == ["sample"]
    assert state["builtin_catalog_disabled"] == ["sample"]
    assert "`sample`" in (skills / BUILTIN_CATALOG_NAME / "references" / "migration.md").read_text(encoding="utf-8")
    assert with_builtin_catalog(["sample"], skills) == [BUILTIN_CATALOG_NAME, "sample"]


def test_external_skill_install_rejects_catalog_child_name(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.assets.adapters.skill import SkillAssetAdapter
    from jiuwenswarm.server.runtime.assets.errors import AssetError, AssetErrorCode
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    migrate_builtin_catalog(builtin, skills)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: skills)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    package = tmp_path / "external"
    package.mkdir()
    skill_file = package / "SKILL.md"
    skill_file.write_text("---\nname: sample\ndescription: External sample\n---\n", encoding="utf-8")

    for path in (package, skill_file):
        for force in (False, True):
            with pytest.raises(skill_manager.SkillRpcError) as error:
                asyncio.run(manager.handle_skills_import_local({"path": str(path), "force": force}))
            assert error.value.code == skill_manager.ERROR_SKILL_IS_BUILTIN
    market_results = (
        asyncio.run(manager.handle_skills_install({"spec": "sample@market", "force": True})),
        asyncio.run(manager.handle_skills_clawhub_download({"slug": "sample", "force": True})),
        manager._commit_skillnet_install(package, "sample", {}, "https://example.com/sample", force=True),
    )
    for result in market_results:
        assert result["code"] == skill_manager.ERROR_SKILL_IS_BUILTIN

    asset_package = tmp_path / "imported" / "sample"
    shutil.copytree(package, asset_package)
    with pytest.raises(AssetError) as error:
        SkillAssetAdapter().import_package(asset_package)
    assert error.value.code == AssetErrorCode.BUILTIN_READ_ONLY
    installer = manager._skillpack_installer("https://example.com")
    assert installer._local_action({"name": "sample", "kind": "skill"})[0] == "blocked"

    assert not (skills / "sample").exists()
    assert manager.list_skill_installations() == []

    skill_file.write_text("---\nname: external\ndescription: External sample\n---\n", encoding="utf-8")
    assert asyncio.run(manager.handle_skills_import_local({"path": str(package)}))["success"]
    assert (skills / "external" / "SKILL.md").is_file()


def test_marketplace_install_builtin_conflict_after_clone_reports_plugin_name(
    tmp_path, monkeypatch
):
    """A catalog conflict appearing after marketplace lookup must not raise NameError."""
    from jiuwenswarm.server.runtime.skill import skill_manager

    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    repo_dir = manager._marketplace_dir / "market"
    plugin_src = repo_dir / "skills" / "sample"
    plugin_src.mkdir(parents=True)
    (plugin_src / "SKILL.md").write_text(
        "---\nname: sample\ndescription: External sample\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        manager,
        "_get_marketplaces",
        lambda: [{"name": "market", "url": "https://example.com/market.git"}],
    )

    async def _fake_git_pull(_repo_path):
        return "deadbeef"

    monkeypatch.setattr(manager, "_git_pull", _fake_git_pull)
    checks = []

    def conflict_after_lookup(_skills_dir, name):
        checks.append(name)
        if len(checks) == 1:
            return None
        return f"技能 {name} 是平台内置能力，无需安装，可直接在对话中使用"

    monkeypatch.setattr(
        skill_manager, "builtin_catalog_name_conflict", conflict_after_lookup
    )

    result = asyncio.run(
        manager.handle_skills_install({"spec": "sample@market", "force": True})
    )

    assert checks == ["sample", "sample"]
    assert result["success"] is False
    assert result["code"] == skill_manager.ERROR_SKILL_IS_BUILTIN
    assert result["detail_key"] == "skills.errors.builtinCapability"
    assert result["detail_params"] == {"name": "sample"}
    assert not (manager._skills_dir / "sample").exists()


def test_clawhub_install_builtin_conflict_after_extract_reports_slug_and_details(
    tmp_path, monkeypatch
):
    """ClawHub conflict after extraction must report slug and preserve detail metadata."""
    from jiuwenswarm.server.runtime.skill import skill_manager

    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    asyncio.run(manager.handle_skills_clawhub_set_token({"token": "test-token"}))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "sample/SKILL.md",
            "---\nname: sample\ndescription: Downloaded sample\n---\nbody\n",
        )

    class _Response:
        content = archive.getvalue()

        @staticmethod
        def raise_for_status():
            return None

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, *, params, headers):
            assert url == "https://clawhub.ai/api/v1/download"
            assert params == {"slug": "sample"}
            return _Response()

    monkeypatch.setattr(
        skill_manager.httpx, "AsyncClient", lambda timeout: _Client()
    )
    checks = []

    def conflict_after_lookup(_skills_dir, name):
        checks.append(name)
        if len(checks) == 1:
            return None
        return f"技能 {name} 是平台内置能力，无需安装，可直接在对话中使用"

    monkeypatch.setattr(
        skill_manager, "builtin_catalog_name_conflict", conflict_after_lookup
    )

    result = asyncio.run(
        manager.handle_skills_clawhub_download({"slug": "sample", "force": True})
    )

    assert checks == ["sample", "sample"]
    assert result["success"] is False
    assert result["code"] == skill_manager.ERROR_SKILL_IS_BUILTIN
    assert result["detail_key"] == "skills.errors.builtinCapability"
    assert result["detail_params"] == {"name": "sample"}
    assert not (manager._skills_dir / "sample").exists()


def test_builtin_install_uses_installed_catalog_capability(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    shutil.rmtree(skills / "sample")
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["installed_plugins"] = []
    state_file.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(skill_manager, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    manager._skills_dir = skills
    manager._state_file = state_file
    manager.reload_state()

    result = asyncio.run(manager.handle_skills_install_builtin({"name": "sample"}))
    assert result["success"] is True
    assert result["already_available"] is True
    assert result["skill"] == {"name": BUILTIN_CATALOG_NAME, "capability": "sample"}
    assert not (skills / "sample").exists()

    bare = asyncio.run(manager.handle_skills_install({"spec": "sample"}))
    assert bare["success"] is True
    assert bare["skill"]["capability"] == "sample"
    assert not (skills / "sample").exists()


def test_builtin_install_rejects_catalog_member_before_workspace_migration(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    shutil.rmtree(skills / BUILTIN_CATALOG_NAME)
    shutil.rmtree(skills / "sample")
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["installed_plugins"] = []
    state_file.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(skill_manager, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    manager._skills_dir = skills
    manager._state_file = state_file
    manager.reload_state()

    result = asyncio.run(manager.handle_skills_install_builtin({"name": "sample"}))
    assert result["success"] is False
    assert result["code"] == skill_manager.ERROR_SKILL_IS_BUILTIN
    assert not (skills / "sample").exists()


def test_builtin_install_still_allows_catalog_entry(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    shutil.rmtree(skills / BUILTIN_CATALOG_NAME)
    shutil.rmtree(skills / "sample")
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["installed_plugins"] = []
    state_file.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(skill_manager, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    manager._skills_dir = skills
    manager._state_file = state_file
    manager.reload_state()

    result = asyncio.run(manager.handle_skills_install_builtin({"name": BUILTIN_CATALOG_NAME}))
    assert result["success"] is True
    assert (skills / BUILTIN_CATALOG_NAME / "SKILL.md").is_file()


def test_skill_sync_rejects_catalog_child_during_preflight(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    migrate_builtin_catalog(builtin, skills)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        for name in ("external", "sample"):
            archive.writestr(f"{name}/SKILL.md", f"---\nname: {name}\ndescription: External skill\n---\n")
    params = {"zip_bytes": body.getvalue(), "overwrite": True}

    with pytest.raises(skill_manager.SkillRpcError) as error:
        asyncio.run(manager.handle_skill_sync_apply(params))
    assert error.value.code == skill_manager.ERROR_SKILL_IS_BUILTIN
    assert not (skills / "external").exists()

    result = asyncio.run(manager.handle_skill_sync_apply({**params, "mode": "best_effort"}))
    assert [entry["name"] for entry in result["applied"]] == ["external"]
    assert [(entry["name"], entry["reason"]) for entry in result["skipped"]] == [
        ("sample", skill_manager.ERROR_SKILL_IS_BUILTIN),
    ]
    assert not (skills / "sample").exists()


def test_force_install_preserves_builtin_catalog(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    migrate_builtin_catalog(builtin, skills)
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["installed_plugins"].append({"name": BUILTIN_CATALOG_NAME, "source": "builtin"})
    state_file.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    catalog = skills / BUILTIN_CATALOG_NAME
    original_catalog = skill_tree_digest(catalog)
    original_state = state_file.read_bytes()

    package = tmp_path / "external"
    package.mkdir()
    names = [BUILTIN_CATALOG_NAME]
    uppercase_name = BUILTIN_CATALOG_NAME.upper()
    if (skills / uppercase_name / "SKILL.md").is_file():
        names.append(uppercase_name)
    for name in names:
        (package / "SKILL.md").write_text(f"---\nname: {name}\ndescription: External skill\n---\n", encoding="utf-8")
        results = (
            asyncio.run(manager.handle_skills_install({"spec": f"{name}@market", "force": True})),
            asyncio.run(manager.handle_skills_clawhub_download({"slug": name, "force": True})),
            manager._commit_skillnet_install(package, name, {}, "https://example.com/skill", force=True),
        )
        for result in results:
            assert result["code"] == skill_manager.ERROR_SKILL_IS_BUILTIN
        assert skill_tree_digest(catalog) == original_catalog
        assert state_file.read_bytes() == original_state


def test_migration_preserves_user_edits_and_same_named_local_skills(tmp_path):
    builtin, skills = _workspace(tmp_path)
    page = skills / "sample" / "SKILL.md"
    page.write_text("user customization", encoding="utf-8")
    migrate_builtin_catalog(builtin, skills)
    assert page.read_text() == "user customization"
    assert with_builtin_catalog(["sample"], skills) == ["sample"]
    state = json.loads((skills / "skills_state.json").read_text())
    assert state["installed_plugins"][0]["name"] == "sample"
    shutil.copyfile(builtin / BUILTIN_CATALOG_NAME / "references" / "capabilities" / "sample" / "SKILL.md", page)
    state["local_skills"] = [{"name": "sample", "source": "local"}]
    (skills / "skills_state.json").write_text(json.dumps(state))
    migrate_builtin_catalog(builtin, skills)
    assert page.is_file()


def test_migration_recovers_after_move_before_state_commit(tmp_path):
    builtin, skills = _workspace(tmp_path)
    archive = skills / BUILTIN_CATALOG_NAME / ".legacy" / "sample"
    archive.parent.mkdir()
    (skills / "sample").rename(archive)
    migrate_builtin_catalog(builtin, skills)
    assert json.loads((skills / "skills_state.json").read_text())["builtin_catalog_migrated"] == ["sample"]


def test_tree_digest_ignores_checkout_line_endings_and_detects_new_resources(tmp_path):
    page = tmp_path / "SKILL.md"
    page.write_bytes(b"a\nb\n")
    expected = skill_tree_digest(tmp_path)
    page.write_bytes(b"a\r\nb\r\n")
    assert skill_tree_digest(tmp_path) == expected
    (tmp_path / "user-note.txt").write_text("keep")
    assert skill_tree_digest(tmp_path) != expected


def test_known_historical_release_and_reinstalled_copy_are_both_archived(tmp_path):
    builtin, skills = _workspace(tmp_path)
    migrate_builtin_catalog(builtin, skills)
    source = skills / "sample"
    shutil.copytree(builtin / BUILTIN_CATALOG_NAME / "references/capabilities/sample", source)
    (source / "SKILL.md").write_text("trusted older release", encoding="utf-8")
    digest = skill_tree_digest(source)
    versions = {"sample": [{"revision": "verified-test-release", "digest": digest}]}
    (builtin / BUILTIN_CATALOG_NAME / "legacy_versions.json").write_text(json.dumps(versions))
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text())
    state["installed_plugins"] = [{"name": "sample", "source": "builtin"}]
    state_file.write_text(json.dumps(state))
    migrate_builtin_catalog(builtin, skills)
    migrate_builtin_catalog(builtin, skills)
    assert not source.exists()
    archives = list((skills / BUILTIN_CATALOG_NAME / ".legacy").glob("sample*"))
    assert len(archives) == 2
    assert any((a / "SKILL.md").read_text() == "trusted older release" for a in archives)
    assert json.loads(state_file.read_text())["installed_plugins"] == []


def test_catalog_navigation_updates_known_release_and_preserves_user_edit(tmp_path):
    builtin, skills = _workspace(tmp_path)
    catalog = skills / BUILTIN_CATALOG_NAME
    previous = (catalog / "SKILL.md").read_bytes()
    digest = hashlib.sha256(previous.replace(b"\r\n", b"\n")).hexdigest()
    versions = {"_catalog_files": {"SKILL.md": [{"digest": digest}]}}
    (builtin / BUILTIN_CATALOG_NAME / "legacy_versions.json").write_text(json.dumps(versions))
    seed = builtin / BUILTIN_CATALOG_NAME / "SKILL.md"
    seed.write_text("App Market navigation", encoding="utf-8")
    migrate_builtin_catalog(builtin, skills)
    assert (catalog / "SKILL.md").read_text() == "App Market navigation"
    assert list((catalog / ".legacy/catalog-files").iterdir())[0].read_bytes() == previous
    (catalog / "SKILL.md").write_text("my custom navigation", encoding="utf-8")
    seed.write_text("updated packaged navigation", encoding="utf-8")
    migrate_builtin_catalog(builtin, skills)
    assert (catalog / "SKILL.md").read_text() == "my custom navigation"


def test_catalog_capability_updates_known_release_and_preserves_user_edit(tmp_path):
    builtin, skills = _workspace(tmp_path)
    catalog = skills / BUILTIN_CATALOG_NAME
    target = catalog / "references/capabilities/sample"
    previous_digest = skill_tree_digest(target)
    versions = {"sample": [{"digest": previous_digest, "revision": "previous"}]}
    (builtin / BUILTIN_CATALOG_NAME / "legacy_versions.json").write_text(
        json.dumps(versions),
        encoding="utf-8",
    )
    source = builtin / BUILTIN_CATALOG_NAME / "references/capabilities/sample/SKILL.md"
    source.write_text(
        "---\nname: sample\ndescription: updated\n---\nnew rules\n",
        encoding="utf-8",
    )

    migrate_builtin_catalog(builtin, skills)

    assert target.joinpath("SKILL.md").read_bytes() == source.read_bytes()
    backups = list((catalog / ".legacy/catalog-capabilities").glob("sample-*"))
    assert len(backups) == 1
    assert skill_tree_digest(backups[0]) == previous_digest

    target.joinpath("SKILL.md").write_text("user customization\n", encoding="utf-8")
    source.write_text(
        "---\nname: sample\ndescription: newer\n---\nnewer rules\n",
        encoding="utf-8",
    )
    migrate_builtin_catalog(builtin, skills)
    assert target.joinpath("SKILL.md").read_text(encoding="utf-8") == "user customization\n"


def test_unreadable_catalog_capability_does_not_abort_legacy_migration(tmp_path, monkeypatch):
    from jiuwenswarm.common import builtin_skills

    builtin, skills = _workspace(tmp_path)
    catalog = skills / BUILTIN_CATALOG_NAME
    target = catalog / "references/capabilities/sample"
    previous_digest = skill_tree_digest(target)
    (builtin / BUILTIN_CATALOG_NAME / "legacy_versions.json").write_text(
        json.dumps({"sample": [{"digest": previous_digest, "revision": "previous"}]}),
        encoding="utf-8",
    )
    source = builtin / BUILTIN_CATALOG_NAME / "references/capabilities/sample/SKILL.md"
    source.write_text("---\nname: sample\ndescription: updated\n---\nnew rules\n", encoding="utf-8")
    original_digest = builtin_skills.skill_tree_digest

    def digest_with_unreadable_target(directory):
        if Path(directory).resolve() == target.resolve():
            raise OSError("unreadable capability")
        return original_digest(directory)

    monkeypatch.setattr(builtin_skills, "skill_tree_digest", digest_with_unreadable_target)

    migrate_builtin_catalog(builtin, skills)

    assert target.joinpath("SKILL.md").read_text(encoding="utf-8").endswith("sample\n---\n")
    assert not (skills / "sample").exists()
    state = json.loads((skills / "skills_state.json").read_text(encoding="utf-8"))
    assert "sample" in state["builtin_catalog_migrated"]


@pytest.mark.parametrize("changed", ["SKILL.md", "references/team-npc.md", "scripts/publish.py", "local.txt"])
def test_app_builder_mirrors_bundle_without_version_history(tmp_path, changed):
    builtin, skills = _workspace(tmp_path)
    catalog = skills / BUILTIN_CATALOG_NAME
    relative = Path("references/capabilities/workswarm-app-builder")
    source = builtin / BUILTIN_CATALOG_NAME / relative
    target = catalog / relative
    for name in ("SKILL.md", "references/team-npc.md", "scripts/publish.py"):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    shutil.copytree(source, target)
    (target / changed).write_text("local edit", encoding="utf-8")
    other = catalog / "references/capabilities/sample/SKILL.md"
    other.write_text("custom skill", encoding="utf-8")

    migrate_builtin_catalog(builtin, skills)
    migrate_builtin_catalog(builtin, skills)

    assert skill_tree_digest(target) == skill_tree_digest(source)
    assert other.read_text(encoding="utf-8") == "custom skill"
    assert not list((catalog / ".legacy/catalog-capabilities").glob("workswarm-app-builder-*"))
    assert not list(target.parent.glob(".builtin-capability-refresh-*"))


def test_app_builder_restores_previous_tree_on_publish_failure(tmp_path, monkeypatch):
    builtin, skills = _workspace(tmp_path)
    relative = Path(BUILTIN_CATALOG_NAME) / "references/capabilities/workswarm-app-builder"
    source = builtin / relative
    target = skills / relative
    source.mkdir(parents=True)
    target.mkdir(parents=True)
    (source / "SKILL.md").write_text("new", encoding="utf-8")
    (target / "SKILL.md").write_text("previous", encoding="utf-8")
    rename = Path.rename

    def fail_publish(path: Path, destination: Path) -> Path:
        if path.name == target.name and destination == target:
            raise OSError("publish failed")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_publish)
    with pytest.raises(OSError, match="publish failed"):
        migrate_builtin_catalog(builtin, skills)

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "previous"
    assert not list(target.parent.glob(".builtin-capability-refresh-*"))


def test_app_builder_skips_incomplete_bundle(tmp_path):
    builtin, skills = _workspace(tmp_path)
    relative = Path(BUILTIN_CATALOG_NAME) / "references/capabilities/workswarm-app-builder"
    (builtin / relative).mkdir(parents=True)
    target = skills / relative
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("working copy", encoding="utf-8")

    migrate_builtin_catalog(builtin, skills)

    assert (target / "SKILL.md").read_text(encoding="utf-8") == "working copy"


def test_skill_list_reconciles_stale_state_and_separates_customized_builtin(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skill_manager

    builtin, skills = _workspace(tmp_path)
    state_file = skills / "skills_state.json"
    state = json.loads(state_file.read_text())
    state["installed_plugins"].append({"name": BUILTIN_CATALOG_NAME, "source": "builtin"})
    state_file.write_text(json.dumps(state))
    monkeypatch.setattr(skill_manager, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(skill_manager, "get_agent_skills_dir", lambda: skills)
    manager = skill_manager.SkillManager(workspace_dir=str(tmp_path))
    manager._skills_dir = skills
    manager._state_file = state_file
    manager.reload_state()
    migrate_builtin_catalog(builtin, skills)
    # Simulate an old installer bringing back an identical top-level copy.
    shutil.copytree(builtin / BUILTIN_CATALOG_NAME / "references/capabilities/sample", skills / "sample")
    state_file.write_text(json.dumps(state))
    listed = asyncio.run(manager.handle_skills_list({"with_installed": True}))
    assert [s["name"] for s in listed["skills"] if s["source"] == "builtin"] == [
        BUILTIN_CATALOG_NAME,
    ]
    assert not (skills / "sample").exists()
    # Unknown modifications remain active assets, but are no longer builtins.
    (skills / "sample").mkdir()
    (skills / "sample/SKILL.md").write_text("---\nname: sample\ndescription: custom\n---\nmy custom rules")
    state_file.write_text(json.dumps(state))
    listed = asyncio.run(manager.handle_skills_list({}))
    customized = next(s for s in listed["skills"] if s["name"] == "sample")
    assert customized["source"] == "local"
    assert "my custom rules" in (skills / "sample/SKILL.md").read_text()


def test_shipped_catalog_has_one_discovery_entry_and_all_leaf_links_work(tmp_path, monkeypatch):
    from openjiuwen.harness.rails import SkillUseRail
    from openjiuwen.symphony.discovery import scan_skill_directories

    source = _resource_path(paths.get_builtin_skills_dir())
    skills = _resource_path(tmp_path / "skills")
    monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: source)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: skills)
    utils.ensure_default_builtin_skills()
    utils.ensure_default_builtin_skills()
    assert [p.name for p in skills.iterdir() if p.is_dir()] == [BUILTIN_CATALOG_NAME]
    assert len(scan_skill_directories([skills]).items) == 1
    assert [p.name for p, _ in SkillUseRail._discover_skill_dirs([skills])] == [BUILTIN_CATALOG_NAME]
    root = skills / BUILTIN_CATALOG_NAME
    catalog = root / "references" / "catalog.md"
    links = re.findall(r"\]\((capabilities/[^)]+/SKILL\.md)\)", catalog.read_text(encoding="utf-8"))
    legacy_names = set(json.loads((source / BUILTIN_CATALOG_NAME / "legacy_hashes.json").read_text()))
    linked_names = {Path(link).parts[1] for link in links}
    shipped_names = {
        path.parent.name
        for path in (source / BUILTIN_CATALOG_NAME / "references/capabilities").glob("*/SKILL.md")
    }
    assert linked_names == shipped_names
    assert legacy_names <= linked_names
    assert all((catalog.parent / link).is_file() for link in links)
    assert "capabilities/jiuwen-system-plugin-dev/SKILL.md" in links
    assert "deepseek-harness-plugin-converter" not in linked_names
    assert (root / "references/capabilities/jiuwen-system-plugin-dev/tasks/dsh-convert.md").is_file()
    assert not (skills / "jiuwen-system-plugin-dev").exists()
    assert (root / "references" / "capabilities" / "workswarm-app-builder" / "scripts" / "publish.py").is_file()
    # 入口是唯一被注入的技能描述：要能读到每个内置能力的名称与用途，
    # 否则模型只能看到「按目录检索」，无法把用户提到的能力名映射过去。
    skill_md = (root / "SKILL.md").read_text(encoding="utf-8")
    description = re.search(r"^description:\s*(.+)$", skill_md, re.MULTILINE).group(1)
    entries = dict(re.findall(r"([A-Za-z0-9_-]+)（([^）]*)）", description))
    assert set(entries) == shipped_names
    assert f"（{len(shipped_names)} 项" in description or f"收录 {len(shipped_names)} 项" in description
    assert all(4 <= len(blurb) <= 24 for blurb in entries.values())
    # 只允许名称与短简介，不退回逐个注入完整描述的量级。
    assert len(description) < 1800


@pytest.mark.parametrize("with_other_skills", [False, True], ids=["catalog-only", "with-other-skills"])
def test_catalog_description_carries_names_and_intros_into_the_prompt(tmp_path, with_other_skills):
    """唯一注入的技能条目里要能直接读到内置能力名称与简介。"""
    from types import SimpleNamespace

    from openjiuwen.harness.rails import SkillUseRail

    class _Fs:
        async def read_file(self, path, **_kwargs):
            try:
                content = Path(path).read_text(encoding="utf-8")
            except OSError as exc:
                return SimpleNamespace(code=1, message=str(exc), data=None)
            return SimpleNamespace(code=0, message="", data=SimpleNamespace(content=content))

    skills = _resource_path(tmp_path / "skills")
    catalog = skills / BUILTIN_CATALOG_NAME
    catalog.mkdir(parents=True)
    source = _resource_path(paths.get_builtin_skills_dir()) / BUILTIN_CATALOG_NAME / "SKILL.md"
    shutil.copy2(source, catalog / "SKILL.md")
    if with_other_skills:
        for name in ("te-experiment", "te-ideation", "te-planning", "te-review", "te-writing"):
            sibling = skills / name
            sibling.mkdir()
            (sibling / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: A separate installed skill\n---\n",
                encoding="utf-8",
            )
    # This test measures the shipped catalog entry, not every installed skill.
    rail = SkillUseRail(
        skills_dir=str(skills),
        skill_mode="all",
        enabled_skills=[BUILTIN_CATALOG_NAME],
    )
    rail.sys_operation = SimpleNamespace(fs=lambda: _Fs())
    rail.system_prompt_builder = SimpleNamespace(language="cn")
    asyncio.run(rail._prepare_skills())
    prompt = rail._build_all_mode_prompt()

    skill_names = {skill.name for skill in rail.skills}
    assert BUILTIN_CATALOG_NAME in skill_names
    assert skill_names <= {
        "te-experiment",
        "te-ideation",
        "te-planning",
        "te-review",
        "te-writing",
        BUILTIN_CATALOG_NAME,
    }
    assert "xlsx（Excel、表格、公式与图表）" in prompt
    assert "swarmskill-creator（团队技能、SwarmFlow、多角色工作流）" in prompt
    assert len(prompt) < 2600


@pytest.mark.parametrize("customized", [False, True])
def test_packaged_system_plugin_copy_migrates_only_when_its_full_resources_match(tmp_path, monkeypatch, customized):
    shipped = _resource_path(paths.get_builtin_skills_dir())
    builtin = _resource_path(tmp_path / "builtin")
    skills = _resource_path(tmp_path / "skills")
    name = "jiuwen-system-plugin-dev"
    seed = builtin / BUILTIN_CATALOG_NAME
    source = seed / "references" / "capabilities" / name
    shutil.copytree(shipped / BUILTIN_CATALOG_NAME / "references" / "capabilities" / name, source)
    shutil.copyfile(shipped / BUILTIN_CATALOG_NAME / "SKILL.md", seed / "SKILL.md")
    (seed / "legacy_hashes.json").write_text(
        json.dumps({name: skill_tree_digest(source)}), encoding="utf-8",
    )
    legacy = skills / name
    shutil.copytree(source, legacy)
    assert skill_tree_digest(legacy) == skill_tree_digest(source)
    assert (legacy / "scripts/build_package.py").is_file()
    assert (legacy / "scripts/finalize_package.py").is_file()
    if customized:
        with (legacy / "SKILL.md").open("a", encoding="utf-8") as page:
            page.write("\nUser-authored local instructions.\n")
    original = skill_tree_digest(legacy)
    state_path = skills / "skills_state.json"
    state_path.write_text(json.dumps({
        "installed_plugins": [{"name": name, "source": "builtin"}],
        "skill_configs": {name: {"enabled": False}},
    }), encoding="utf-8")
    monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: skills)

    utils.ensure_default_builtin_skills()

    state = json.loads(state_path.read_text(encoding="utf-8"))
    installed = {item["name"]: item for item in state["installed_plugins"]}
    assert installed[BUILTIN_CATALOG_NAME]["source"] == "builtin"
    if customized:
        assert skill_tree_digest(legacy) == original
        assert set(installed) == {BUILTIN_CATALOG_NAME, name}
        assert installed[name]["source"] == "local"
        assert installed[name]["legacy_builtin"] is True
        assert name not in state.get("builtin_catalog_migrated", [])
    else:
        assert not legacy.exists()
        archived = skills / BUILTIN_CATALOG_NAME / ".legacy" / name
        assert skill_tree_digest(archived) == original
        assert set(installed) == {BUILTIN_CATALOG_NAME}
        assert name in state["builtin_catalog_migrated"]
        assert name in state["builtin_catalog_disabled"]
    assert state["skill_configs"][name]["enabled"] is False


def test_previous_develop_plugin_skill_digests_are_registered_for_catalog_upgrade():
    catalog = _resource_path(paths.get_builtin_skills_dir()) / BUILTIN_CATALOG_NAME
    versions = json.loads((catalog / "legacy_versions.json").read_text(encoding="utf-8"))
    legacy_hashes = json.loads((catalog / "legacy_hashes.json").read_text(encoding="utf-8"))
    previous = {
        "jiuwen-system-plugin-dev": "13bb81e8aaa78f4276a1701f94d29b3cb99e666548f1156da02f745040270f85",
        "deepseek-harness-plugin-converter": "5e785a1f588781366cb40e6d27fddce6f8fea9430636895c6a4e39e8ad6688f3",
    }
    assert legacy_hashes["jiuwen-system-plugin-dev"] == previous["jiuwen-system-plugin-dev"]
    for name, digest in previous.items():
        assert {"digest": digest, "revision": "54b1a83736a5bc358417be6b539b785d84d95515"} in versions[name]
    assert "deepseek-harness-plugin-converter" not in legacy_hashes
    release = "1055a8796320a6c058b2da4ab205811e722e293a"
    before_merge = {
        "jiuwen-system-plugin-dev": "2b07ee353fb501dec09ed0d8b598017b6afc8c9214ff55ca733466254409d7c4",
        "deepseek-harness-plugin-converter": "ce93db122388f48da0e7a7ba95746ebbcdc51778401e35110201db4b7d98ba03",
        "SKILL.md": "7c9f0569be10b8104c0d8310a8d0b09f5cbfec46f2dc8595db50b58aa46df815",
        "references/catalog.md": "631f57b79a8a5e3e879c0887cd7274a50eb145cdd0d284b1483f49b33c237368",
    }
    for name, digest in before_merge.items():
        history = versions["_catalog_files"] if name.endswith(".md") else versions
        assert {"digest": digest, "revision": release} in history[name]
    assert {
        "digest": "75bb12a030d9dae4e0616a63caf2d0e594b02402b1aed7e6658e93163baad4df",
        "revision": "726f753031a112bec5f6f4cf5b51ef95c63bdb72",
    } in versions["_catalog_files"]["skill_display.md"]
    assert {
        "digest": "7f614cd3f3df48bb538881fe978cd626ef31329373dfab3780705bc7afd62ceb",
        "revision": "c0c03e5fb775c94d9a3c3136d8ec7be29426c3a5",
    } in versions["jiuwen-system-plugin-dev"]
    assert {
        "digest": "dc10a60f658aa66bb14c6f606793afac4acf30e1080538e261a0e7f510d5b120",
        "revision": "fe4366871c58ab9461777ef7723bbd66442c56e6",
    } in versions["jiuwen-system-plugin-dev"]
    assert {
        "digest": "0d3ecbcad2e2877c3074c53a39819458365e477537f57b539290b4bd8d77bec1",
        "revision": "622b3d16420d39f87d2cd23e0b868e31a5ddb831",
    } in versions["jiuwen-system-plugin-dev"]
    assert {
        "digest": "cab996a79202ffb4913010b9725d540362fbece95d7e8b0f225f082005f5816a",
        "revision": "d35f8bad36bdb904cd169c98bce9a4abd3f463ce",
    } in versions["jiuwen-system-plugin-dev"]
    assert {
        "digest": "884d7b4aa39b4c48790518e826c554f1e55577dbfe1b4d347a1eedc3924c6ebb",
        "revision": "b5c94974fd906c041718b136cf41e109cd531e66",
    } in versions["jiuwen-system-plugin-dev"]
    assert {
        "digest": "69d19ed0bb6b08d1714f8f52b753196e75e48bdf0ca3f8a27906c24de3abd0b9",
        "revision": "6b155347e659056715c214c597e13242fc9a2b5b",
    } in versions["jiuwen-system-plugin-dev"]


def _plugin_merge_workspace(tmp_path: Path, customized: str | None) -> tuple[Path, Path]:
    """Pair a legacy converter that reads developer guides with a new bundled catalog."""
    builtin, skills = _workspace(_resource_path(tmp_path))
    seed = builtin / BUILTIN_CATALOG_NAME
    catalog = skills / BUILTIN_CATALOG_NAME
    relative = Path("references/capabilities")
    source = _resource_path(paths.get_builtin_skills_dir()) / BUILTIN_CATALOG_NAME
    dev = "jiuwen-system-plugin-dev"
    converter = "deepseek-harness-plugin-converter"
    shutil.copytree(source / relative / dev, seed / relative / dev)
    history = {"_catalog_files": {}}
    guide = Path("references/source-reading.md")
    for name in (dev, converter):
        leaf = catalog / relative / name
        leaf.mkdir()
        if name == dev:
            (leaf / guide.parent).mkdir()
            (leaf / guide).write_text("old developer guide", encoding="utf-8")
        link = f"[guide](../{dev}/{guide.as_posix()})" if name == converter else ""
        (leaf / "SKILL.md").write_text(f"shipped {name}\n{link}", encoding="utf-8")
        history[name] = [{"digest": skill_tree_digest(leaf)}]
    for page in ("SKILL.md", "references/catalog.md"):
        previous = f"see {converter}/SKILL.md\n"
        (catalog / page).write_text(previous, encoding="utf-8")
        history["_catalog_files"][page] = [{"digest": hashlib.sha256(previous.encode()).hexdigest()}]
        shutil.copy2(source / page, seed / page)
    sample = catalog / relative / "sample"
    history["sample"] = [{"digest": skill_tree_digest(sample)}]
    (seed / relative / "sample/SKILL.md").write_text("unrelated update", encoding="utf-8")
    if customized == "unknown-converter":
        del history[converter]
    (seed / "legacy_versions.json").write_text(json.dumps(history), encoding="utf-8")
    old = catalog / relative / converter
    replacement = catalog / relative / dev
    if customized == "converter":
        (old / "notes.md").write_text("keep my instructions", encoding="utf-8")
    if customized == "developer":
        (replacement / "SKILL.md").write_text("my developer", encoding="utf-8")
        (replacement / "tasks").mkdir()
        (replacement / "tasks/dsh-convert.md").write_text("my task", encoding="utf-8")
    if customized == "missing-task":
        (seed / relative / dev / "tasks/dsh-convert.md").unlink()
    if customized == "navigation":
        (catalog / "references/catalog.md").write_text(f"my link to {converter}/SKILL.md", encoding="utf-8")
    if customized == "unlinked":
        (catalog / "SKILL.md").write_text(f"my notes about {dev}", encoding="utf-8")
    return builtin, skills


@pytest.mark.parametrize(
    "customized",
    [None, "converter", "developer", "navigation", "unlinked", "missing-task", "unknown-converter"],
)
def test_plugin_merge_keeps_legacy_dependencies_until_the_route_can_switch(
    tmp_path: Path,
    customized: str | None,
) -> None:
    builtin, skills = _plugin_merge_workspace(tmp_path, customized)
    seed = builtin / BUILTIN_CATALOG_NAME
    catalog = skills / BUILTIN_CATALOG_NAME
    leaves = catalog / "references/capabilities"
    old = leaves / "deepseek-harness-plugin-converter"
    replacement = leaves / "jiuwen-system-plugin-dev"
    old_digest = skill_tree_digest(old)
    developer_digest = skill_tree_digest(replacement)
    pages = [catalog / "SKILL.md", catalog / "references/catalog.md"]
    navigation = [page.read_bytes() for page in pages]

    migrate_builtin_catalog(builtin, skills)
    migrate_builtin_catalog(builtin, skills)

    names = list_installed_catalog_capabilities(catalog)
    assert replacement.name in names
    assert (leaves / "sample/SKILL.md").read_text(encoding="utf-8") == "unrelated update"
    archives = list((catalog / ".legacy/catalog-capabilities").glob(f"{old.name}-*"))
    if customized:
        assert old.name in names
        assert skill_tree_digest(old) == old_digest
        assert skill_tree_digest(replacement) == developer_digest
        assert (replacement / "references/source-reading.md").read_text(encoding="utf-8") == "old developer guide"
        assert [page.read_bytes() for page in pages] == navigation
        assert not archives
    else:
        assert skill_tree_digest(replacement) == skill_tree_digest(seed / replacement.relative_to(catalog))
        assert old.name not in names
        assert not old.exists()
        assert len(archives) == 1 and skill_tree_digest(archives[0]) == old_digest
        for page in pages:
            assert page.read_bytes() == (seed / page.relative_to(catalog)).read_bytes()


def test_plugin_merge_retries_an_interrupted_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.common import builtin_skills

    builtin, skills = _plugin_merge_workspace(tmp_path, None)
    catalog = skills / BUILTIN_CATALOG_NAME
    old = catalog / "references/capabilities/deepseek-harness-plugin-converter"
    digest = skill_tree_digest(old)
    backup = builtin_skills._capability_backup

    def fail_once(root: Path, name: str, version: str) -> Path:
        if name == old.name:
            raise PermissionError("archive locked")
        return backup(root, name, version)

    with monkeypatch.context() as locked:
        locked.setattr(builtin_skills, "_capability_backup", fail_once)
        migrate_builtin_catalog(builtin, skills)
    assert skill_tree_digest(old) == digest
    assert old.name not in (catalog / "SKILL.md").read_text(encoding="utf-8")
    migrate_builtin_catalog(builtin, skills)
    assert not old.exists()
    archived, = (catalog / ".legacy/catalog-capabilities").glob(f"{old.name}-*")
    assert skill_tree_digest(archived) == digest


def test_failed_seed_copy_does_not_hide_legacy_install(tmp_path, monkeypatch):
    builtin, skills = _workspace(tmp_path)
    # Simulate a missing/unusable catalog before the first successful install.
    catalog = skills / BUILTIN_CATALOG_NAME
    hidden = skills / ".interrupted"
    catalog.rename(hidden)
    monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: skills)
    def fail_copy(*args, **kwargs):
        raise OSError("copy failed")
    monkeypatch.setattr(utils.shutil, "copytree", fail_copy)
    utils.ensure_default_builtin_skills()
    assert (skills / "sample" / "SKILL.md").is_file()
    assert not catalog.exists()
    assert not json.loads((skills / "skills_state.json").read_text()).get("builtin_catalog_migrated")


def test_catalog_tool_exposes_prompt_then_reads_leaf_on_demand():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from openjiuwen.core.single_agent.skills.skill_manager import Skill
    from openjiuwen.core.sys_operation.sys_operation import SysOperation
    from openjiuwen.harness.tools import SkillTool

    root = paths.get_builtin_skills_dir() / BUILTIN_CATALOG_NAME
    reads = []
    async def read_file(path):
        reads.append(Path(path).relative_to(root).as_posix())
        return SimpleNamespace(code=0, data=SimpleNamespace(content=Path(path).read_text(encoding="utf-8")))
    operation = Mock(spec=SysOperation)
    operation.fs.return_value.read_file = read_file
    tool = SkillTool(operation=operation, get_skills=lambda: [Skill(name=BUILTIN_CATALOG_NAME, directory=root)])
    async def scenario():
        parent = await tool.invoke({"skill_name": BUILTIN_CATALOG_NAME})
        assert parent.success
        rendered = parent.data["content"]
        assert "code 模式" in rendered and "不构成应用发布授权" in rendered
        assert "persist_session:false" not in rendered
        assert reads == ["SKILL.md"]
        leaf = await tool.invoke({"skill_name": BUILTIN_CATALOG_NAME, "relative_file_path": "references/capabilities/workswarm-app-builder/SKILL.md"})
        assert leaf.success and "persist_session:false" in leaf.data["content"]
        assert len(reads) == 2
    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_first_turn_catalog_arguments_load_budget_skills(language):
    from types import SimpleNamespace

    from openjiuwen.core.sys_operation import OperationMode, SysOperation, SysOperationCard
    from openjiuwen.harness.rails import SkillUseRail
    from openjiuwen.harness.tools import SkillTool

    operation = SysOperation(SysOperationCard(id="catalog-routing-test", mode=OperationMode.LOCAL))
    rail = SkillUseRail(
        skills_dir=str(_resource_path(paths.get_builtin_skills_dir())),
        skill_mode="all",
        enabled_skills=[BUILTIN_CATALOG_NAME],
    )
    rail.set_sys_operation(operation)
    rail.system_prompt_builder = SimpleNamespace(language=language)
    await rail.reload_skills()
    prompt = rail._build_skills_section().content[language]
    example = re.search(r'\{[^{}\n]*"skill_name"[^{}\n]*\}', prompt)
    assert example, "The initial catalog description must show runnable skill_tool arguments"
    args = json.loads(example[0])
    template = "references/capabilities/<name>/SKILL.md"
    assert template in prompt
    assert args == {"skill_name": BUILTIN_CATALOG_NAME, "relative_file_path": template.replace("<name>", "xlsx")}
    assert "DeepSeek Harness" in prompt
    entries = re.findall(r"jiuwen-system-plugin-dev（([^）]+)）", prompt)
    assert len(entries) == 1 and "系统插件" in entries[0] and "DSH" in entries[0]
    assert "deepseek-harness-plugin-converter" not in prompt
    assert "jiuwenswarm extension query --json" not in prompt

    tool = SkillTool(operation, rail.get_skills_for_session)
    for name, inputs in (
        ("xlsx", args),
        ("docx-pro", {**args, "relative_file_path": template.replace("<name>", "docx-pro")}),
    ):
        result = await tool.invoke(inputs)
        assert result.success, result.error
        assert f"\nname: {name}\n" in result.data["skill_content"]

    plugin_path = template.replace("<name>", "jiuwen-system-plugin-dev")
    plugin = await tool.invoke({**args, "relative_file_path": plugin_path})
    assert plugin.success, plugin.error
    entry = plugin.data["skill_content"]
    assert "guides/installation.md" in entry
    # Keep installation consent and feedback separate, regardless of the host's question tool.
    assert "ask_user" not in entry
    prompts = [line for line in entry.splitlines() if "提问工具" in line]
    assert any("立即安装" in line and "满意" not in line for line in prompts)
    assert any("使用效果" in line and "满意" in line for line in prompts)
    capability = Path(plugin_path).parent
    # Exercise the arguments the model sees instead of constructing a working path in the test.
    example = re.search(r"```json\s+(.*?)\s*```", entry, re.DOTALL)
    assert example, "The system plugin skill must show how to read its template"
    manifest_args = json.loads(example[1])
    assert manifest_args["relative_file_path"] == (capability / "templates/system-plugin/manifest.json").as_posix()
    manifest = await tool.invoke(manifest_args)
    assert manifest.success, manifest.error
    assert json.loads(manifest.data["skill_content"])["package"]["domain"] == "agentserver"
    for task in ("create", "edit", "dsh-convert"):
        leaf = f"tasks/{task}.md"
        assert leaf in entry
        task_path = (capability / leaf).as_posix()
        result = await tool.invoke({**args, "relative_file_path": task_path})
        assert result.success, result.error
        assert result.data["skill_content"].strip()
    query_path = (capability / "guides/installation.md").as_posix()
    query = await tool.invoke({**args, "relative_file_path": query_path})
    assert query.success, query.error
    assert "jiuwenswarm extension query --json" in query.data["skill_content"]
    assert "state.active" in query.data["skill_content"]


def _catalog_upgrade(tmp_path, monkeypatch):
    builtin, skills = _workspace(tmp_path)
    catalog = skills / BUILTIN_CATALOG_NAME
    old_navigation = "original capability navigation\n"
    (catalog / "references/catalog.md").write_text(old_navigation, encoding="utf-8")
    seed = builtin / BUILTIN_CATALOG_NAME
    (seed / "references/catalog.md").write_text("navigation with system plugin development\n", encoding="utf-8")
    capability = seed / "references/capabilities/jiuwen-system-plugin-dev"
    capability.mkdir()
    (capability / "SKILL.md").write_text("system plugin development\n", encoding="utf-8")
    (capability / "scripts").mkdir()
    (capability / "scripts/build_package.py").write_text("packaged script\n", encoding="utf-8")
    versions = {"_catalog_files": {"references/catalog.md": [{
        "digest": hashlib.sha256(old_navigation.encode()).hexdigest(),
    }]}}
    (seed / "legacy_versions.json").write_text(json.dumps(versions), encoding="utf-8")
    state_path = skills / "skills_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["installed_plugins"].append({"name": BUILTIN_CATALOG_NAME, "source": "builtin"})
    state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: builtin)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: skills)
    return seed, catalog


def test_existing_catalog_receives_new_capability_and_preserves_user_changes(tmp_path, monkeypatch):
    seed, catalog = _catalog_upgrade(tmp_path, monkeypatch)
    custom = catalog / "references/capabilities/sample/SKILL.md"
    custom.write_text("my existing capability edit\n", encoding="utf-8")
    utils.ensure_default_builtin_skills()
    installed = catalog / "references/capabilities/jiuwen-system-plugin-dev"
    assert (installed / "scripts/build_package.py").read_text() == "packaged script\n"
    assert (catalog / "references/catalog.md").read_bytes() == (seed / "references/catalog.md").read_bytes()
    assert custom.read_text() == "my existing capability edit\n"
    assert not list(installed.parent.glob(".builtin-capability-*"))
    (installed / "SKILL.md").write_text("my system plugin instructions\n", encoding="utf-8")
    (catalog / "references/catalog.md").write_text("my navigation\n", encoding="utf-8")
    (seed / "references/capabilities/jiuwen-system-plugin-dev/SKILL.md").write_text("new shipped instructions\n", encoding="utf-8")
    utils.ensure_default_builtin_skills()
    assert (installed / "SKILL.md").read_text() == "my system plugin instructions\n"
    assert (catalog / "references/catalog.md").read_text() == "my navigation\n"
    assert custom.read_text() == "my existing capability edit\n"


def test_failed_catalog_capability_copy_keeps_old_navigation_and_no_partial_leaf(tmp_path, monkeypatch):
    from jiuwenswarm.common import builtin_skills

    _, catalog = _catalog_upgrade(tmp_path, monkeypatch)
    def fail_copy(source, destination):
        Path(destination).mkdir()
        (Path(destination) / "partial.txt").write_text("interrupted")
        raise OSError("capability copy interrupted")
    monkeypatch.setattr(builtin_skills.shutil, "copytree", fail_copy)
    utils.ensure_default_builtin_skills()
    assert (catalog / "references/catalog.md").read_text() == "original capability navigation\n"
    assert not (catalog / "references/capabilities/jiuwen-system-plugin-dev").exists()
    assert not list((catalog / "references/capabilities").glob(".builtin-capability-*"))
