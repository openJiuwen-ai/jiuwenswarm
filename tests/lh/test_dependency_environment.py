# Copyright (c) 2026 Chrys. All rights reserved.

"""Focused offline pnpm dependency capture and per-role hydration tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.dependency_environment import (
    CAPTURE_SCHEMA,
    DependencyIntegrityError,
    DependencySession,
    DependencyScope,
    capture_dependency_input,
    dependency_scope_for,
    descriptor_cleanup_available,
)
from jiuwenswarm.lh.run_json import parse_lh_arguments
from jiuwenswarm.pact_core.checkpoint import CheckpointStore

_REQUIRES_DESCRIPTOR_CLEANUP = pytest.mark.skipif(
    not descriptor_cleanup_available(),
    reason="descriptor-anchored dependency cleanup is unavailable on this platform",
)

LOCK = """lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      offline-ui:
        specifier: workspace:*
        version: link:packages/app

  packages/app:
    dependencies: {}
"""


def git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        text=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode is not None:
        path.chmod(mode)


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "dep@example.invalid")
    git(repo, "config", "user.name", "Dependency test")
    write(repo / "package.json", json.dumps({
        "name": "root-workspace",
        "private": True,
        "packageManager": "pnpm@9.0.0",
        "dependencies": {"offline-ui": "workspace:*"},
    }) + "\n")
    write(repo / "pnpm-lock.yaml", LOCK)
    write(repo / "pnpm-workspace.yaml", "packages:\n  - packages/*\n")
    write(repo / "packages/app/package.json", json.dumps({
        "name": "offline-ui",
        "version": "1.0.0",
        "main": "index.js",
    }) + "\n")
    write(repo / "packages/app/index.js", 'module.exports = require("./value.js");\n')
    write(repo / "packages/app/value.js", 'module.exports = "candidate-source";\n')
    write(repo / "packages/shared/package.json", '{"name":"shared","version":"1.0.0"}\n')
    write(repo / "packages/shared/value.js", 'module.exports = "shared-source";\n')
    write(repo / ".gitignore", "node_modules/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline")
    return repo


def install_modules(repo: Path) -> None:
    modules = repo / "node_modules"
    write(modules / ".modules.yaml", "layoutVersion: 5\n")
    write(modules / ".pnpm/lock.yaml", LOCK)
    package = modules / ".pnpm/dep@1.0.0/node_modules/dep"
    write(package / "package.json", '{"name":"dep","version":"1.0.0"}\n')
    write(package / "index.js", 'module.exports = "root-dep-1.0.0";\n')
    write(package / "bin.js", '#!/usr/bin/env node\nconsole.log(require("./index.js"));\n', 0o755)
    (modules / "dep").symlink_to(".pnpm/dep@1.0.0/node_modules/dep")
    (modules / "offline-ui").symlink_to("../packages/app")
    (modules / ".bin").mkdir()
    (modules / ".bin/dep-tool").symlink_to("../dep/bin.js")
    write(modules / ".npmrc", "//registry.example.invalid/:_authToken=PRIVATE-TOKEN\n")
    write(package / ".env", "PRIVATE-ENV=1\n")

    app_modules = repo / "packages/app/node_modules"
    app_modules.mkdir(parents=True)
    (app_modules / "@acme").mkdir()
    (app_modules / "@acme/shared").symlink_to("../../../shared")
    app_modules.joinpath(".bin").mkdir()
    app_modules.joinpath(".bin/app-tool").symlink_to("../../../../node_modules/.bin/dep-tool")
    write(app_modules / "localdep/version.js", 'module.exports = "app-dep-2.0.0";\n')


def tree_snapshot(root: Path) -> str:
    rows: list[tuple[str, str, str]] = []
    if not root.exists():
        return ""
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames):
            path = Path(directory) / name
            rows.append((path.relative_to(root).as_posix(), "dir", oct(stat.S_IMODE(path.lstat().st_mode))))
        for name in sorted(filenames):
            path = Path(directory) / name
            if path.is_symlink():
                rows.append((path.relative_to(root).as_posix(), "link", os.readlink(path)))
            else:
                rows.append((
                    path.relative_to(root).as_posix(),
                    "file",
                    hashlib.sha256(path.read_bytes()).hexdigest() + ":" + oct(stat.S_IMODE(path.stat().st_mode)),
                ))
    return json.dumps(rows, separators=(",", ":"))


def make_arena(tmp_path: Path, repo: Path) -> Path:
    arena = tmp_path / "arena"
    shutil.copytree(repo, arena, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    git(arena, "init", "-q")
    git(arena, "config", "user.email", "dep@example.invalid")
    git(arena, "config", "user.name", "Dependency test")
    git(arena, "add", "-A")
    git(arena, "commit", "-qm", "S0")
    return arena


def make_worktree(arena: Path, tmp_path: Path, name: str = "worker") -> Path:
    target = tmp_path / name
    git(arena, "worktree", "add", "-q", "--detach", str(target), "HEAD")
    return target


def capture(arena: Path, tmp_path: Path, **overrides) -> dict[str, object]:
    options = {"deadline": time.time() + 60}
    options.update(overrides)
    return capture_dependency_input(
        arena,
        tmp_path / "dependency-input",
        **options,
    )


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_capture_detaches_every_root_and_keeps_the_original_caller_unchanged(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    before = tree_snapshot(repo / "node_modules") + tree_snapshot(repo / "packages/app/node_modules")
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["schema"] == CAPTURE_SCHEMA
    assert result["status"] == "ready"
    assert result["roots"] == ["node_modules", "packages/app/node_modules"]
    assert not (arena / "node_modules").exists()
    assert not (arena / "packages/app/node_modules").exists()
    assert Path(result["input_dir"]).is_dir()
    assert (Path(result["input_dir"]) / "manifest.json").is_file()
    assert tree_snapshot(repo / "node_modules") + tree_snapshot(repo / "packages/app/node_modules") == before
    assert (Path(result["input_dir"]) / "roots/node_modules/offline-ui").is_symlink()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_role_gets_private_copy_and_workspace_link_uses_candidate_source(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)
    write(checkout / "packages/shared/value.js", 'module.exports = "candidate-edit";\n')
    write(repo / "packages/shared/value.js", 'module.exports = "original-source";\n')

    session = DependencySession(result, checkout, "P0", deadline=time.time() + 60)
    with session:
        report = session.report()
        assert report["status"] == "materialized"
        assert (checkout / "node_modules/dep/index.js").is_file()
        assert (checkout / "packages/app/node_modules/localdep/version.js").is_file()
        assert (checkout / "packages/app/node_modules/@acme/shared").resolve() == (
            checkout / "packages/shared"
        ).resolve()
        assert (checkout / "node_modules/offline-ui").resolve() == (checkout / "packages/app").resolve()
        assert not (checkout / "node_modules/.npmrc").exists()
        assert not (checkout / "node_modules/dep/.env").exists()
        assert (checkout / "node_modules/dep/package.json").stat().st_ino != (
            repo / "node_modules/dep/package.json"
        ).stat().st_ino
        assert "candidate-edit" in (checkout / "packages/shared/value.js").read_text()
        assert "original-source" in (repo / "packages/shared/value.js").read_text()
    assert session.report()["status"] == "clean"
    assert not (checkout / "node_modules").exists()
    assert not (checkout / "packages/app/node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_unclaimed_outer_workspace_rejects_the_whole_group(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    write(repo / "legacy/standalone/package.json", '{"name":"legacy","version":"1.0.0"}\n')
    write(repo / "legacy/standalone/node_modules/dep/package.json", '{"name":"dep"}\n')
    git(repo, "add", "legacy/standalone/package.json")
    git(repo, "commit", "-qm", "unclaimed package")
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["status"] == "rejected"
    assert "importer" in result["reason"]
    assert (arena / "node_modules").is_dir()
    assert (arena / "packages/app/node_modules").is_dir()
    assert (arena / "legacy/standalone/node_modules").is_dir()
    checkout = make_worktree(arena, tmp_path)
    with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
        assert session.report()["status"] == "rejected"
        assert not (checkout / "node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_unclaimed_missing_manifest_and_unusable_root_reject_the_group(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    write(repo / "legacy/standalone/node_modules/dep/package.json", '{"name":"dep"}\n')
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["status"] == "rejected"
    assert "manifest" in result["reason"]
    assert (arena / "node_modules").is_dir()
    assert (arena / "legacy/standalone/node_modules").is_dir()


@pytest.mark.parametrize("mutation", ["marker", "install-lock", "stale-lock", "root-manifest", "not-pnpm"])
@_REQUIRES_DESCRIPTOR_CLEANUP
def test_unqualified_root_metadata_skips_the_group(tmp_path, mutation):
    repo = make_repo(tmp_path)
    install_modules(repo)
    if mutation == "marker":
        (repo / "node_modules/.modules.yaml").unlink()
    elif mutation == "install-lock":
        (repo / "node_modules/.pnpm/lock.yaml").unlink()
    elif mutation == "stale-lock":
        (repo / "node_modules/.pnpm/lock.yaml").write_text("lockfileVersion: '8.0'\n")
    elif mutation == "root-manifest":
        (repo / "package.json").unlink()
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "no root manifest")
    else:
        write(repo / "package.json", json.dumps({"name": "root", "packageManager": "npm@10"}) + "\n")
        git(repo, "add", "package.json")
        git(repo, "commit", "-qm", "not pnpm")
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["status"] in {"skipped", "rejected"}
    assert (arena / "node_modules").is_dir()
    checkout = make_worktree(arena, tmp_path)
    with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
        assert not (checkout / "node_modules").exists()
        assert session.report()["status"] in {"skipped", "rejected"}


@pytest.mark.parametrize("relative", ["node_modules", "packages/app/node_modules"])
@_REQUIRES_DESCRIPTOR_CLEANUP
def test_tracked_source_inside_dependency_root_is_preserved_on_rejection(tmp_path, relative):
    repo = make_repo(tmp_path)
    install_modules(repo)
    sentinel = f"{relative}/tracked-sentinel.txt"
    write(repo / sentinel, "original-sentinel\n")
    arena = make_arena(tmp_path, repo)
    # prepare_arena force-adds ignored files the caller tracks; mirror that.
    git(arena, "--literal-pathspecs", "add", "-f", "--", sentinel)
    git(arena, "commit", "-qm", "force-track sentinel")
    before = tree_snapshot(arena)

    result = capture(arena, tmp_path)

    assert result["status"] == "rejected"
    assert "tracked file" in result["reason"]
    assert tree_snapshot(arena) == before
    assert (arena / sentinel).read_text() == "original-sentinel\n"
    checkout = make_worktree(arena, tmp_path)
    assert (checkout / sentinel).read_text() == "original-sentinel\n"


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_mid_capture_error_restores_arena_and_tracked_fallback(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    before = tree_snapshot(arena / "node_modules") + tree_snapshot(arena / "packages/app/node_modules")
    tracked_before = (arena / "packages/app/value.js").read_bytes()

    def fail_scan(*args, **kwargs):
        raise OSError("simulated mid-capture IO failure")

    monkeypatch.setattr("jiuwenswarm.lh.dependency_environment._scan_manifest", fail_scan)
    result = capture(arena, tmp_path)

    assert result["status"] == "skipped"
    assert "simulated mid-capture IO failure" in result["reason"]
    assert tree_snapshot(arena / "node_modules") + tree_snapshot(
        arena / "packages/app/node_modules"
    ) == before
    assert (arena / "packages/app/value.js").read_bytes() == tracked_before
    checkout = make_worktree(arena, tmp_path)
    assert (checkout / "packages/app/value.js").read_bytes() == tracked_before


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_unrestorable_capture_rollback_raises_integrity_error(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    input_root = tmp_path / "dependency-input"
    original_rename = os.rename

    def fail_restore(source, destination, *args, **kwargs):
        if str(source).startswith(str(input_root) + os.sep):
            raise OSError("simulated restore failure")
        return original_rename(source, destination, *args, **kwargs)

    def fail_scan(*args, **kwargs):
        raise OSError("simulated mid-capture IO failure")

    monkeypatch.setattr("jiuwenswarm.lh.dependency_environment.os.rename", fail_restore)
    monkeypatch.setattr("jiuwenswarm.lh.dependency_environment._scan_manifest", fail_scan)

    with pytest.raises(DependencyIntegrityError, match="could not restore"):
        capture(arena, tmp_path)


def test_run_json_capture_propagates_integrity_failure(tmp_path, monkeypatch):
    from jiuwenswarm.lh import run_json as run_json_module

    def fail_capture(*args, **kwargs):
        raise DependencyIntegrityError("dependency_integrity: arena incomplete")

    monkeypatch.setattr(run_json_module, "capture_dependency_input", fail_capture)
    monkeypatch.setattr(run_json_module, "descriptor_cleanup_available", lambda: True)
    options = SimpleNamespace(
        workdir=tmp_path,
        no_dependency_materialization=False,
        workflow="suite",
        hosted_run_json=True,
        snapshot_max_total_bytes=1024,
    )
    budget = SimpleNamespace(deadline_unix=time.time() + 60)
    with pytest.raises(DependencyIntegrityError, match="arena incomplete"):
        run_json_module._capture_hosted_dependencies(options, tmp_path / "scratch", budget)


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_nested_only_installation_is_rejected_without_a_top_level_root(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    shutil.rmtree(repo / "node_modules")
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["status"] == "rejected"
    assert "top-level" in result["reason"]
    assert (arena / "packages/app/node_modules").is_dir()
    checkout = make_worktree(arena, tmp_path)
    with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
        assert session.report()["status"] == "rejected"
        assert not (checkout / "node_modules").exists()
        assert not (checkout / "packages/app/node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_qualified_normal_installation_keeps_the_top_level_root(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)

    result = capture(arena, tmp_path)

    assert result["status"] == "ready"
    assert result["roots"] == ["node_modules", "packages/app/node_modules"]
    assert (Path(result["input_dir"]) / "roots/node_modules/.modules.yaml").is_file()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_candidate_manifest_drift_skips_both_roots_without_using_p1_identity(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)
    manifest = json.loads((checkout / "packages/app/package.json").read_text())
    manifest["dependencies"] = {"new-dep": "3.0.0"}
    write(checkout / "packages/app/package.json", json.dumps(manifest) + "\n")
    git(checkout, "add", "packages/app/package.json")
    git(checkout, "commit", "-qm", "candidate manifest edit")

    with DependencySession(result, checkout, "P1", deadline=time.time() + 60) as session:
        report = session.report()
        assert report["status"] == "skipped"
        assert "identity changed" in report["reason"]
        assert not (checkout / "node_modules").exists()
        assert not (checkout / "packages/app/node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_added_and_deleted_manifest_identity_is_detected(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)
    write(checkout / "packages/app/new/package.json", '{"name":"new"}\n')
    git(checkout, "add", "packages/app/new/package.json")
    git(checkout, "commit", "-qm", "add package manifest")

    with DependencySession(result, checkout, "P1", deadline=time.time() + 60) as session:
        assert session.report()["status"] == "skipped"
        assert not (checkout / "node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_partial_install_rolls_back_every_created_root(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)
    original = DependencySession._copy_file

    def fail_nested(self, source, destination, entry):
        if entry["path"].startswith("packages/app/node_modules/"):
            raise OSError("simulated copy failure")
        return original(self, source, destination, entry)

    monkeypatch.setattr(DependencySession, "_copy_file", fail_nested)
    with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
        assert session.report()["status"] == "skipped"
        assert "simulated copy failure" in session.report()["reason"]
        assert not (checkout / "node_modules").exists()
        assert not (checkout / "packages/app/node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_writer_error_still_removes_every_root(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)

    with pytest.raises(RuntimeError, match="simulated worker failure"):
        with DependencySession(result, checkout, "P0", deadline=time.time() + 60):
            assert (checkout / "node_modules").is_dir()
            assert (checkout / "packages/app/node_modules").is_dir()
            raise RuntimeError("simulated worker failure")
    assert not (checkout / "node_modules").exists()
    assert not (checkout / "packages/app/node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_worker_removed_roots_are_clean_and_replaced_ancestor_is_fatal(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)

    removed = make_worktree(arena, tmp_path, "removed")
    with DependencySession(result, removed, "P0", deadline=time.time() + 60) as session:
        shutil.rmtree(removed / "packages/app/node_modules")
        shutil.rmtree(removed / "node_modules")
    assert session.report()["status"] == "clean"
    assert not (removed / "node_modules").exists()

    changed = make_worktree(arena, tmp_path, "changed")
    external = tmp_path / "external-sentinel"
    write(external / "sentinel.txt", "unchanged\n")
    session = DependencySession(result, changed, "P1", deadline=time.time() + 60)
    session.__enter__()
    (changed / "packages").rename(changed / "packages-real")
    (changed / "packages").symlink_to(external)
    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)
    assert session.report()["status"] == "dirty"
    assert (external / "sentinel.txt").read_text() == "unchanged\n"
    assert not (external / "app").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_genuinely_removed_ancestor_counts_as_clean(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "ancestor-removed")

    with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
        shutil.rmtree(checkout / "packages")

    assert session.report()["status"] == "clean"
    assert not (checkout / "node_modules").exists()
    assert not (checkout / "packages").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_renamed_root_aborts_and_preserves_the_developer_tree(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "root-renamed")
    session = DependencySession(result, checkout, "P0", deadline=time.time() + 60)
    session.__enter__()
    moved = checkout / "node_modules-renamed"
    (checkout / "node_modules").rename(moved)
    write(moved / "developer.txt", "preserve me\n")

    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)

    assert session.report()["status"] == "dirty"
    assert (moved / "developer.txt").read_text() == "preserve me\n"
    assert (moved / "dep/index.js").is_file()
    assert not (checkout / "node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_renamed_ancestor_aborts_and_preserves_the_developer_tree(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "ancestor-renamed")
    session = DependencySession(result, checkout, "P0", deadline=time.time() + 60)
    session.__enter__()
    moved = checkout / "packages-renamed"
    (checkout / "packages").rename(moved)
    write(moved / "app/node_modules/developer.txt", "preserve me\n")

    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)

    assert session.report()["status"] == "dirty"
    assert (moved / "app/node_modules/developer.txt").read_text() == "preserve me\n"
    assert (checkout / "node_modules").is_dir()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_aborted_work_with_a_renamed_root_closes_owned_descriptors(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "root-renamed-aborted")
    moved = checkout / "node_modules-renamed"

    with pytest.raises(DependencyIntegrityError, match="not removed"):
        with DependencySession(result, checkout, "P0", deadline=time.time() + 60) as session:
            (checkout / "node_modules").rename(moved)
            raise RuntimeError("simulated writer abort")

    assert session.report()["status"] == "dirty"
    assert session._root_fds == {}
    assert (moved / "dep/index.js").is_file()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_replaced_root_directory_is_not_deleted(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "root-replaced")
    session = DependencySession(result, checkout, "P0", deadline=time.time() + 60)
    session.__enter__()
    shutil.rmtree(checkout / "node_modules")
    write(checkout / "node_modules/developer.txt", "preserve me\n")

    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)

    assert session.report()["status"] == "dirty"
    assert (checkout / "node_modules/developer.txt").read_text() == "preserve me\n"


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_replaced_root_symlink_is_not_followed(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path, "root-link")
    external = tmp_path / "external-modules"
    write(external / "sentinel.txt", "unchanged\n")
    session = DependencySession(result, checkout, "P0", deadline=time.time() + 60)
    session.__enter__()
    original = checkout / "node_modules-original"
    (checkout / "node_modules").rename(original)
    (checkout / "node_modules").symlink_to(external, target_is_directory=True)

    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)

    assert session.report()["status"] == "dirty"
    assert (external / "sentinel.txt").read_text() == "unchanged\n"
    assert not (external / "dep").exists()
    assert (original / "dep/index.js").is_file()


@pytest.mark.parametrize("role", ["P0", "P1"])
@_REQUIRES_DESCRIPTOR_CLEANUP
def test_dirty_p0_p1_cleanup_keeps_the_prior_checkpoint_and_publishes_nothing(tmp_path, role):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    store = CheckpointStore(
        arena,
        "work-" + role.lower() + "e" * 31,
        worktree_root=tmp_path / "worktrees",
    )
    initialization = store.initialize()
    checkout = store.worker_worktree
    prior = initialization.baseline_commit
    if role == "P1":
        write(checkout / "packages/app/value.js", 'module.exports = "prior-candidate";\n')
        prior = store.checkpoint_worker(round_number=1).commit

    session = DependencySession(result, checkout, role, deadline=time.time() + 60)
    session.__enter__()
    (checkout / "node_modules").rename(checkout / "node_modules-renamed")
    with pytest.raises(DependencyIntegrityError, match="not removed"):
        session.__exit__(None, None, None)

    assert session.report()["status"] == "dirty"
    assert store.current_commit == prior
    assert git(arena, "rev-parse", store.checkpoint_ref) == prior
    assert (checkout / "node_modules-renamed").is_dir()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_byte_cap_and_deadline_never_materialize(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    capped = capture(arena, tmp_path, max_total_bytes=1)
    assert capped["status"] == "skipped"
    assert (arena / "node_modules").is_dir()
    checkout = make_worktree(arena, tmp_path)
    with DependencySession(capped, checkout, "P0", deadline=time.time() + 60) as session:
        assert session.report()["status"] == "skipped"
        assert not (checkout / "node_modules").exists()

    expired = capture(arena, tmp_path, deadline=time.time() - 1)
    assert expired["status"] == "skipped"
    assert "deadline" in expired["reason"]
    assert (arena / "node_modules").is_dir()
    assert not (checkout / "node_modules").exists()


def test_opt_out_is_accepted_by_the_run_json_lh_parser_and_disables_the_scope(tmp_path):
    options = parse_lh_arguments(["--no-dependency-materialization"])
    assert options.no_dependency_materialization is True
    controller = SimpleNamespace(_args=SimpleNamespace(
        dependency_materialization=False,
        hosted_run_json=True,
        workflow="suite",
        dependency_capture={"schema": CAPTURE_SCHEMA, "status": "ready"},
        snapshot_max_total_bytes=1024,
    ))
    handle = SimpleNamespace(workdir=tmp_path)
    session = dependency_scope_for(controller, None, handle, role="P0", deadline=None, clock=time.time)
    assert not session.enabled
    assert session.report() is None

    controller._args = SimpleNamespace(
        dependency_materialization=True,
        hosted_run_json=True,
        workflow="benchmark",
        dependency_capture=None,
        snapshot_max_total_bytes=1024,
    )
    assert not dependency_scope_for(controller, None, handle, role="P0", deadline=None, clock=time.time).enabled
    controller._args = SimpleNamespace(
        dependency_materialization=True,
        hosted_run_json=False,
        workflow="suite",
        dependency_capture=None,
        snapshot_max_total_bytes=1024,
    )
    assert not dependency_scope_for(controller, None, handle, role="P0", deadline=None, clock=time.time).enabled
    controller._args = SimpleNamespace(
        dependency_materialization=True,
        hosted_run_json=True,
        workflow="suite",
        dependency_capture={
            "schema": CAPTURE_SCHEMA,
            "status": "skipped",
            "reason": "fixture",
            "input_dir": None,
            "roots": [],
            "identity": {},
        },
        snapshot_max_total_bytes=1024,
    )
    enabled = dependency_scope_for(controller, None, handle, role="P0", deadline=None, clock=time.time)
    assert enabled.enabled
    with enabled:
        assert enabled.report()["status"] == "skipped"


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_disabled_scope_is_a_noop_and_writes_no_report(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    checkout = make_worktree(arena, tmp_path)
    with DependencySession(result, checkout, "P0", enabled=False) as session:
        assert session.report() is None
        assert not (checkout / "node_modules").exists()


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_promotion_after_candidate_removes_gitignore_stays_clean(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    store = CheckpointStore(arena, "work-" + "c" * 32, worktree_root=tmp_path / "worktrees")
    store.initialize()
    checkout = store.worker_worktree
    (checkout / ".gitignore").write_text("# validate candidate without its original ignore rule\n")
    write(checkout / "src/after-ignore.txt", "candidate addition\n")
    git(checkout, "add", "-A")
    with DependencySession(result, checkout, "P1", deadline=time.time() + 60):
        assert (checkout / "node_modules").is_dir()
    assert not (checkout / "node_modules").exists()
    checkpoint = store.checkpoint_worker(round_number=1)
    files = git(arena, "ls-tree", "-r", "--name-only", checkpoint.commit).splitlines()
    assert not any(path == "node_modules" or path.startswith("node_modules/") for path in files)
    promoted = store.promote(checkpoint.commit, store.loop_root / "final.patch")
    assert promoted.status == "applied"
    assert (arena / ".gitignore").read_text().startswith("# validate candidate")
    assert (arena / "src/after-ignore.txt").is_file()
    assert store.workspace_identity().workspace_tree == checkpoint.tree


@_REQUIRES_DESCRIPTOR_CLEANUP
def test_p1_copy_sees_the_committed_p0_candidate_edit(tmp_path):
    repo = make_repo(tmp_path)
    install_modules(repo)
    arena = make_arena(tmp_path, repo)
    result = capture(arena, tmp_path)
    store = CheckpointStore(arena, "work-" + "d" * 32, worktree_root=tmp_path / "worktrees")
    store.initialize()
    p0 = store.worker_worktree
    with DependencySession(result, p0, "P0", deadline=time.time() + 60):
        write(p0 / "packages/app/value.js", 'module.exports = "p0-candidate";\n')
    checkpoint = store.checkpoint_worker(round_number=1)
    p1 = tmp_path / "p1"
    git(arena, "worktree", "add", "-q", "--detach", str(p1), checkpoint.commit)
    with DependencySession(result, p1, "P1", deadline=time.time() + 60):
        assert (p1 / "node_modules").is_dir()
        assert (p1 / "packages/app/value.js").read_text().strip().startswith("module.exports")
        assert "p0-candidate" in (p1 / "packages/app/value.js").read_text()
        assert (p1 / "node_modules/offline-ui").resolve() == (p1 / "packages/app").resolve()
    assert not (p1 / "node_modules").exists()


def test_scope_alias_is_the_single_implementation():
    assert DependencyScope is DependencySession
