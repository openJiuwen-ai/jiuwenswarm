# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Application source reconciliation, ordinary copy migration and shared startup."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from agent_gateway.common.extension_packages import builtin_ids, state_path
from openjiuwen.core.extension.install_state import InstallState

from jiuwenswarm.common import extension_config, paths
from jiuwenswarm.extensions_v2 import builtin_packages, installation

from .support import archive_package, write_package


@pytest.fixture
def sources(tmp_path, monkeypatch):
    shipped, extra = tmp_path / "app" / "resources" / "builtin_extension_pks", tmp_path / "extra"
    shipped.mkdir(parents=True)
    extra.mkdir()
    monkeypatch.setattr(paths, "find_package_root", lambda: tmp_path / "app")
    monkeypatch.setattr(paths, "get_builtin_extension_pkgs_dir", lambda: tmp_path / "builtin_extension_pkgs")
    monkeypatch.setattr(extension_config, "_read_config", lambda: {})
    monkeypatch.setattr(extension_config, "resolve_install_dir", lambda: tmp_path / "extension_pkgs")
    monkeypatch.setattr(extension_config, "resolve_install_report_path", lambda: tmp_path / "extension" / "report.yaml")
    monkeypatch.delenv("EXTENSION_BUILTIN_EXCLUDE", raising=False)
    monkeypatch.delenv("EXTENSION_BUILTIN_DIR", raising=False)
    return shipped, extra


def _prepare() -> dict:
    store = extension_config.resolve_install_dir()
    return installation._prepare_once(
        store, extension_config.resolve_install_report_path(), InstallState(state_path(store)), "test",
    )


def _copy(parent: Path, package_id: str, version: str = "1.0.0", *, enabled: bool = False) -> Path:
    source = write_package(parent.parent / "source", package_id, version, enable=enabled)
    return Path(shutil.copytree(source, parent / package_id / version))


def test_combine_exclude_and_replace_before_duplicate_check(sources, monkeypatch):
    shipped, extra = sources
    write_package(shipped, "login")
    archive_package(write_package(extra, "search"))
    assert builtin_ids(_prepare()) == {"login"}
    monkeypatch.setenv("EXTENSION_BUILTIN_DIR", str(extra))
    assert builtin_ids(_prepare()) == {"login", "search"}
    archive_package(write_package(extra, "login"))
    conflict = _prepare()
    assert [item["package_id"] for item in conflict["builtins"]] == ["search"]
    assert conflict["builtin_conflicts"][0]["ids"] == ["login"]
    assert builtin_ids(conflict) == {"login", "search"}
    monkeypatch.setenv("EXTENSION_BUILTIN_EXCLUDE", "login, theme")
    replaced = _prepare()
    assert not replaced["builtin_conflicts"]
    assert all(Path(item["source"]).parent == extra for item in replaced["builtins"])
    assert builtin_ids(replaced) == {"login", "search"}
    monkeypatch.setenv("EXTENSION_BUILTIN_EXCLUDE", "*")
    monkeypatch.delenv("EXTENSION_BUILTIN_DIR")
    assert not _prepare()["builtins"]
    assert not (paths.get_builtin_extension_pkgs_dir() / "login").exists()


def test_only_shipped_directories_are_installed_and_changes_preserve_sources(sources, monkeypatch):
    shipped, extra = sources
    source = write_package(shipped, "login", module_source="value = 1", enable=False)
    write_package(extra, "ignored")
    archive_package(write_package(extra, "search"))
    monkeypatch.setenv("EXTENSION_BUILTIN_DIR", str(extra))
    cache = source / "__pycache__"
    cache.mkdir()
    (cache / "extension.pyc").write_bytes(b"cache")
    (source / ".env").write_text("development only", encoding="utf-8")
    first = _prepare()
    assert not first["builtin_conflicts"]
    assert builtin_ids(first) == {"login", "search"}
    row = next(item for item in first["builtins"] if item["package_id"] == "login")
    root = Path(row["install_path"])
    assert Path(row["source"]) == source
    assert root == paths.get_builtin_extension_pkgs_dir() / "login" / "1.0.0"
    assert not (root / "__pycache__").exists() and not (root / ".env").exists()
    assert (root / "extension.py").read_text() == "value = 1"
    assert not first["packages"]

    # A developer may keep the version, file size and timestamp while changing the code.
    module = source / "extension.py"
    before = module.stat()
    module.write_text("value = 2", encoding="utf-8")
    os.utime(module, ns=(before.st_atime_ns, before.st_mtime_ns))
    updated = _prepare()
    new = next(item for item in updated["builtins"] if item["package_id"] == "login")
    assert new["source_digest"] != row["source_digest"]
    assert (root / "extension.py").read_text() == "value = 2"
    (root / "extension.py").unlink()
    assert not _prepare()["builtin_conflicts"]
    assert (root / "extension.py").read_text() == "value = 2"
    assert (cache / "extension.pyc").read_bytes() == b"cache"
    shutil.rmtree(source)
    assert builtin_ids(_prepare()) == {"search"} and not root.exists()


def test_release_reuses_build_digest_and_falls_back_for_old_metadata(sources, monkeypatch, tmp_path):
    from jiuwenswarm.extensions_v2 import builtin_sources
    from scripts.build_config import write_build_metadata

    shipped, _ = sources
    source = write_package(tmp_path / "checkout", "login")
    metadata = shipped.parent / "build-metadata.json"
    write_build_metadata(metadata, "0.2.10", builtin_dir=source.parent)
    expected = json.loads(metadata.read_text(encoding="utf-8"))["builtin_extensions"][source.name]
    first = _prepare()["builtins"][0]
    assert first["source_digest"] == expected
    with monkeypatch.context() as patch:
        patch.setattr(builtin_sources, "directory_digest", lambda *_: pytest.fail("unexpected source hash"))
        patch.setattr(builtin_packages, "stage_package", lambda *_: pytest.fail("unexpected reinstall"))
        assert _prepare()["builtins"] == [first]

    (shipped / source.name / "extension.py").write_text("value = 3", encoding="utf-8")
    for value in ("{}", "{broken", '{"builtin_extensions": []}', '{"builtin_extensions": {"login-1.0.0": "bad"}}'):
        metadata.write_text(value, encoding="utf-8")
        row = _prepare()["builtins"][0]
        assert row["source_digest"] == builtin_sources.directory_digest(shipped / source.name)
        assert row["source_digest"] != expected
        assert (Path(row["install_path"]) / "extension.py").read_text() == "value = 3"


def test_shipped_directory_and_zip_with_identical_id_conflict_even_with_same_content(sources):
    shipped, _ = sources
    archive_package(write_package(shipped, "login"))
    data = _prepare()
    assert not data["builtins"]
    assert data["builtin_conflicts"][0]["ids"] == ["login"]


def test_source_link_and_invalid_source_do_not_replace_an_install(sources):
    shipped, extra = sources
    source = write_package(shipped, "login", module_source="value = 1")
    root = Path(_prepare()["builtins"][0]["install_path"])
    outside = extra / "linked.py"
    outside.write_text("value = 2", encoding="utf-8")
    try:
        (source / "linked.py").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    data = _prepare()
    assert not data["builtins"] and data["builtin_conflicts"]
    assert not (root / "linked.py").exists() and outside.is_file()
    (source / "linked.py").unlink()
    (source / "manifest.json").write_text("{}", encoding="utf-8")
    assert _prepare()["builtin_conflicts"]
    assert (root / "extension.py").read_text() == "value = 1"


@pytest.mark.parametrize("as_directory", [True, False], ids=["source", "zip"])
def test_unchanged_install_collects_file_metadata_once_and_repairs_missing_files(sources, monkeypatch, as_directory):
    shipped, _ = sources
    source = write_package(shipped if as_directory else shipped.parent / "zip-sources", "login")
    assets = source / "assets"
    assets.mkdir()
    (assets / "icon.svg").write_text("original", encoding="utf-8")
    if not as_directory:
        archive_package(source).replace(shipped / "login.zip")
    first = _prepare()["builtins"][0]
    root = Path(first["install_path"])
    cache = root / "__pycache__"
    cache.mkdir()
    (cache / "extension.pyc").touch()
    scans = []
    collect = builtin_packages._files

    def record_scan(directory):
        scans.append(directory)
        return collect(directory)

    monkeypatch.setattr(builtin_packages, "_files", record_scan)
    assert _prepare()["builtins"] == [first]
    assert scans == [root]
    assert (cache / "extension.pyc").is_file()

    (root / "assets" / "icon.svg").unlink()
    repaired = _prepare()["builtins"][0]
    assert (root / "assets" / "icon.svg").read_text(encoding="utf-8") == "original"
    assert repaired["files"] == collect(root)
    assert "assets/icon.svg" in repaired["files"]


def test_installed_link_is_rejected_even_in_ignored_bytecode(sources):
    shipped, extra = sources
    write_package(shipped, "login")
    root = Path(_prepare()["builtins"][0]["install_path"])
    target = extra / "outside.pyc"
    target.write_bytes(b"outside")
    cache = root / "__pycache__"
    cache.mkdir()
    try:
        (cache / "extension.pyc").symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable: {exc}")
    result = _prepare()
    assert not result["builtins"]
    assert result["builtin_conflicts"]
    assert target.read_bytes() == b"outside"


def test_reuse_change_repair_and_cleanup_only_application_copies(sources, monkeypatch):
    shipped, _ = sources
    source = write_package(shipped.parent / "zip-sources", "login")
    archive = archive_package(source).replace(shipped / "login.zip")
    old = _prepare()["builtins"][0]
    root = Path(old["install_path"])
    with monkeypatch.context() as patch:
        patch.setattr(builtin_packages, "stage_package", lambda *_: pytest.fail("unexpected extraction"))
        assert _prepare()["builtins"][0]["source_digest"] == old["source_digest"]
    (source / "new.txt").write_text("changed", encoding="utf-8")
    archive_package(source).replace(archive)
    assert _prepare()["builtins"][0]["source_digest"] != old["source_digest"]
    assert (root / "new.txt").read_text() == "changed"
    (root / "new.txt").unlink()
    (root / "extra.txt").touch()
    foreign = _copy(paths.get_builtin_extension_pkgs_dir(), "foreign")
    ordinary = _copy(extension_config.resolve_install_dir(), "notes")
    result = _prepare()
    assert (root / "new.txt").is_file() and not (root / "extra.txt").exists()
    assert not foreign.exists() and ordinary.is_dir()
    assert result["packages"][0]["enabled"]
    archive.unlink()
    monkeypatch.setenv("EXTENSION_BUILTIN_DIR", str(shipped / "missing"))
    assert _prepare()["builtin_conflicts"] and root.is_dir()
    monkeypatch.delenv("EXTENSION_BUILTIN_DIR")
    assert not _prepare()["builtins"] and not root.exists()
    assert ordinary.is_dir()


def test_builtin_cannot_depend_on_an_ordinary_or_excluded_package(sources, monkeypatch):
    shipped, _ = sources
    write_package(shipped, "feature", requires=[("base", ">=1.0.0")])
    write_package(shipped, "base")
    _copy(extension_config.resolve_install_dir(), "base", enabled=True)
    assert not _prepare()["builtin_conflicts"]
    monkeypatch.setenv("EXTENSION_BUILTIN_EXCLUDE", "base")
    data = _prepare()
    assert not data["builtins"]
    assert "base" in data["builtin_conflicts"][0]["zh"]
    assert data["packages"][0]["enabled"]


def test_upgrade_keeps_disabled_version_staged_operation_and_user_files(sources):
    install = extension_config.resolve_install_dir()
    older = _copy(install, "notes")
    _copy(install, "notes", "2.0.0")
    original = (older / "manifest.json").read_bytes()
    ledger = InstallState(state_path(install))
    ledger.update(lambda data: data.update(packages=[{
        "package_id": "notes", "version": "1.0.0", "domain": "agentserver", "install_path": str(older),
        "origin": "market", "enabled": True, "active": False,
    }], other={"keep": True}))
    last = ledger.path.with_name("system_plugin_last_active.json")
    last.write_text('{"notes": "1.0.0"}')
    pending = ledger.path.with_name("report-conflicts.json")
    staged = _copy(ledger.path.parent / "conflict-staging", "pending")
    pending.write_text(json.dumps({
        "pending_enable": {"agentserver": {"package_id": "notes", "version": "1.0.0"}},
        "candidates": {"agentserver": [{
            "package_id": "pending", "root": str(staged), "container_root": str(staged.parent),
        }]},
    }))
    data = _prepare()
    assert data["last_active_version"]["notes"] == "1.0.0"
    assert not any(row["enabled"] for row in data["packages"])
    assert data["other"]["keep"] and data["packages"][0]["origin"] == "market"
    assert data["conflicts"]["pending_enable"]["agentserver"]["package_id"] == "notes"
    assert data["conflicts"]["candidates"]["agentserver"][0]["disabled"] == "1"
    assert staged.exists() and not last.exists() and not pending.exists()
    assert original == (older / "manifest.json").read_bytes()
    # A crash after committing the marker must not cause legacy data to win again.
    last.write_text('{"notes": "2.0.0"}')
    _copy(install, "notes", "3.0.0", enabled=True)
    result = _prepare()
    assert result["last_active_version"]["notes"] == "1.0.0" and not last.exists()
    assert not any(row["enabled"] for row in result["packages"])


@pytest.mark.parametrize("name", ["system_plugin_last_active.json", "report-conflicts.json"])
@pytest.mark.parametrize("content", [b"{", b"[]", b"\xff"])
def test_corrupt_legacy_file_does_not_block_migration(sources, name: str, content: bytes) -> None:
    install = extension_config.resolve_install_dir()
    _copy(install, "notes", enabled=False)
    ledger = state_path(install)
    ledger.parent.mkdir()
    damaged = ledger.with_name(name)
    damaged.write_bytes(content)

    for _ in range(2):
        result = _prepare()
        assert result["packages"][0]["enabled"] is False
        assert InstallState(ledger).read() == result
        assert damaged.read_bytes() == content


def test_migration_never_overwrites_unreadable_install_state(sources) -> None:
    ledger = state_path(extension_config.resolve_install_dir())
    ledger.parent.mkdir()
    ledger.write_bytes(b"{")
    with pytest.raises(ValueError):
        _prepare()
    assert ledger.read_bytes() == b"{"


@pytest.mark.asyncio
async def test_live_process_reuses_installation_until_last_user_exits(sources, monkeypatch):
    shipped, _ = sources
    monkeypatch.setenv(installation.STARTUP_ENV, "first")
    write_package(shipped, "login")
    usage = state_path(extension_config.resolve_install_dir()).with_suffix(".use.lock")
    try:
        first = await installation.prepare_packages()
        write_package(shipped, "new")
        monkeypatch.delenv(installation.STARTUP_ENV)
        assert await installation.prepare_packages() == first
        installation._usage_locks.pop(usage).release()
        monkeypatch.delenv(installation.STARTUP_ENV)
        assert builtin_ids(await installation.prepare_packages()) == {"login", "new"}
    finally:
        if usage in installation._usage_locks:
            installation._usage_locks.pop(usage).release()


def test_migrated_recovery_updates_only_ordinary_switches_with_custom_report_dir(sources, tmp_path):
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    install = extension_config.resolve_install_dir()
    root = _copy(install, "notes")
    _copy(install, "login")
    write_package(sources[0], "login")
    _prepare()
    ledger = InstallState(state_path(install))
    before = (root / "manifest.json").read_bytes()
    recovery = SystemPluginRecovery(install, tmp_path / "custom-recovery")
    point = recovery.begin_session("migrated")
    assert "login" not in str(point)

    def disable(data):
        for row in data["packages"]:
            row.update(enabled=False, active=False, status="disabled")

    ledger.update(disable)
    recovery.restore(point["id"])
    data = ledger.read()
    assert {row["package_id"]: row["enabled"] for row in data["packages"]} == {"login": False, "notes": True}
    assert (root / "manifest.json").read_bytes() == before
    assert data["builtins"][0]["package_id"] == "login"
    assert not (tmp_path / "custom-recovery" / ledger.path.name).exists()


def test_ordinary_staged_bundle_cannot_replay_when_member_becomes_builtin(sources):
    shipped, _ = sources
    write_package(shipped, "reserved")
    report = extension_config.resolve_install_report_path()
    container = report.parent / "conflict-staging" / "candidate"
    rows = []
    for package_id in ("reserved", "unrelated"):
        member = _copy(container, package_id)
        rows.append({"package_id": package_id, "root": str(member), "container_root": str(container)})
    report.with_name("report-conflicts.json").write_text(json.dumps({"candidates": {"agentserver": rows}}))
    data = _prepare()
    assert not data["conflicts"]["candidates"]["agentserver"]
    assert container.exists()


def test_invalid_rows_do_not_block_other_plugins_during_recovery_or_restart(sources, tmp_path: Path) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    install = extension_config.resolve_install_dir()
    root = _copy(install, "notes")
    _prepare()
    ledger = InstallState(state_path(install))
    history = SystemPluginRecovery(install, tmp_path / "recovery")
    point = history.begin_session("valid")
    damaged = [
        None,
        {"version": "1.0.0"},
        {"package_id": [], "version": "1.0.0"},
        {"package_id": "notes", "active": True, "enabled": True},
    ]

    def damage(data: dict) -> None:
        data["packages"][0].update(enabled=False, active=False, status="disabled")
        data["packages"].extend(damaged)
        data["bundles"].append(None)
        data["last_active_version"].clear()

    ledger.update(damage)
    history.restore(point["id"])
    restored = ledger.read()
    assert restored["packages"][0]["enabled"] is True
    assert restored["last_active_version"] == {"notes": "1.0.0"}
    assert restored["packages"][1:] == damaged
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["enable"] is False

    restarted = _prepare()
    assert [row["package_id"] for row in restarted["packages"]] == ["notes"]
    assert restarted["packages"][0]["enabled"] is True
