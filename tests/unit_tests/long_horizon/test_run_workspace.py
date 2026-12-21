# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""RunWorkspace: S0 view, candidates, scratch copies and guarded restore."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.long_horizon.clarification.event_evidence import validate_model_view
from jiuwenswarm.long_horizon.clarification.model import JiuwenClarificationModel
from jiuwenswarm.long_horizon.clarification.snapshot import WorkspaceSnapshotError
from jiuwenswarm.long_horizon.clarification.types import PactAcceptanceCriterion
from jiuwenswarm.long_horizon.host.workspace import DEPENDENCY_DIRS, RunWorkspace, changed_paths, view_identity


def _git(directory: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-c", "user.email=a@b", "-c", "user.name=t", *args], cwd=directory, timeout=10,
    )


def _project(tmp_path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (project / "README.md").write_text("readme\n", encoding="utf-8")
    (project / "old.txt").write_text("old\n", encoding="utf-8")
    (project / "node_modules" / "dep").mkdir(parents=True)
    (project / "node_modules" / "dep" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    return project


@pytest.mark.asyncio
async def test_s0_view_and_candidate_diff(tmp_path):
    project = _project(tmp_path)
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    s0 = await workspace.freeze_s0()
    view = workspace.s0_view()
    assert (view / "src" / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert not (view / "node_modules").exists()
    (project / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
    (project / "old.txt").unlink()
    (project / "new.txt").write_text("new\n", encoding="utf-8")
    p0 = await workspace.save("p0")
    assert p0.tree != s0.tree and workspace.latest is p0
    assert changed_paths(s0, p0) == {"added": ["new.txt"], "modified": ["src/app.py"], "deleted": ["old.txt"]}
    with pytest.raises(OSError):
        await workspace.save("p0")


@pytest.mark.asyncio
async def test_scratch_is_a_full_copy_with_linked_dependencies(tmp_path):
    project = _project(tmp_path)
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    await workspace.freeze_s0()
    (project / "new.txt").write_text("new\n", encoding="utf-8")
    (project / "old.txt").unlink()
    candidate = await workspace.save("p0")
    scratch = await workspace.scratch(candidate, "review 1")
    assert (scratch / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert not (scratch / "old.txt").exists()
    assert (scratch / "node_modules").is_symlink()
    (scratch / "build.log").write_text("x", encoding="utf-8")
    assert not (project / "build.log").exists()
    await workspace.discard_scratch(scratch)
    assert not scratch.exists()
    assert (project / "node_modules" / "dep" / "index.js").is_file()


@pytest.mark.asyncio
async def test_restore_only_when_the_project_still_matches_the_latest_candidate(tmp_path):
    project = _project(tmp_path)
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    await workspace.freeze_s0()
    first = await workspace.save("p0")
    (project / "src" / "app.py").write_text("print('regressed')\n", encoding="utf-8")
    await workspace.save("r1")
    assert await workspace.project_matches(workspace.latest)
    outcome = await workspace.restore(first)
    assert outcome.restored
    assert (project / "src" / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert workspace.latest is first

    (project / "src" / "app.py").write_text("print('r2')\n", encoding="utf-8")
    await workspace.save("r2")
    (project / "README.md").write_text("edited by the user\n", encoding="utf-8")
    conflict = await workspace.restore(first)
    assert not conflict.restored and "outside this run" in conflict.reason
    assert (project / "README.md").read_text(encoding="utf-8") == "edited by the user\n"


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="git fixture uses POSIX paths")
async def test_s0_of_a_git_project_keeps_uncommitted_changes(tmp_path):
    project = _project(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "add", "."], cwd=project, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"],
                   cwd=project, check=True)
    (project / "src" / "app.py").write_text("print('dirty')\n", encoding="utf-8")
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    await workspace.freeze_s0()
    assert (workspace.s0_view() / "src" / "app.py").read_text(encoding="utf-8") == "print('dirty')\n"
    candidate = await workspace.save("p0")
    scratch = await workspace.scratch(candidate, "check")
    assert (scratch / "src" / "app.py").read_text(encoding="utf-8") == "print('dirty')\n"
    await workspace.discard_scratch(scratch)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_git", (False, True))
@pytest.mark.skipif(os.name == "nt", reason="uses POSIX file modes, symlinks and names")
async def test_isolated_git_contract_matches_the_manifest_and_public_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_git: bool,
) -> None:
    project = _project(tmp_path)
    for dependency in DEPENDENCY_DIRS:
        (project / dependency).mkdir(exist_ok=True)
        (project / dependency / "data").write_bytes(b"dependency")
    (project / ".gitignore").write_text("private.txt\nforced.txt\n", encoding="utf-8")
    (project / "src" / ".gitignore").write_text("local.txt\n", encoding="utf-8")
    ignored = tmp_path / "global-ignore"
    ignored.write_text("global.txt\n", encoding="utf-8")
    config = tmp_path / "gitconfig"
    config.write_text(f"[core]\n    excludesFile = {ignored}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    for name in ("src/local.txt", "global.txt", "private.txt", "forced.txt", "info.txt"):
        (project / name).write_text(name, encoding="utf-8")
    if with_git:
        _git(project, "init", "-q", "--template=")
        (project / ".git" / "info").mkdir(exist_ok=True)
        (project / ".git" / "info" / "exclude").write_text("info.txt\n", encoding="utf-8")
        _git(project, "add", "--force", "src/app.py", "forced.txt")
        _git(project, "commit", "-qm", "original")
        original = _git(project, "rev-parse", "HEAD").strip()
        index = (project / ".git" / "index").read_bytes()
    app = project / "src" / "app.py"
    app.write_bytes(b"print('dirty')\r\n")
    app.chmod(0o755)
    (project / "app-link").symlink_to("src/app.py")
    (project / "tab\tand\nnewline").write_bytes(b"\0binary\xff")
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    s0 = await workspace.freeze_s0()
    view = workspace.s0_view()
    root = s0.snapshot.roots[0]
    assert root.is_primary and root.git_head == s0.commit
    assert _git(view, "rev-list", "--all").splitlines() == [s0.commit.encode()]
    validate_model_view(s0.snapshot)
    before_status = view_identity(view)
    _git(view, "status", "--porcelain")
    assert view_identity(view) == before_status
    assert {"src/local.txt", "global.txt", "info.txt"}.issubset(s0.files)
    assert ("forced.txt" in s0.files) is with_git
    assert "private.txt" not in s0.files
    entries = {entry.relative_path: entry for entry in root.entries}
    rows = _git(view, "ls-tree", "-rz", "HEAD").split(b"\0")[:-1]
    assert len(rows) == len(entries)
    for row in rows:
        meta, path = row.split(b"\t", 1)
        mode, kind, oid = meta.split()
        entry = entries[os.fsdecode(path)]
        assert kind == b"blob"
        expected = b"100755" if entry.mode & 0o100 else b"100644"
        assert mode == (b"120000" if entry.kind == "symlink" else expected)
        blob = _git(view, "cat-file", "blob", oid.decode())
        assert hashlib.sha256(blob).hexdigest() == entry.content_hash
        if entry.kind == "symlink":
            assert blob == b"src/app.py"

    # Stop at the actual generation boundary, without contacting a model.
    model = JiuwenClarificationModel(worker=object(), snapshot=s0.snapshot, output_dir=tmp_path / "calls")
    capture = AsyncMock(side_effect=RuntimeError("captured"))
    monkeypatch.setattr(model, "_structured", capture)
    ac = PactAcceptanceCriterion(id="ac1", text="Only change src/app.py")
    with pytest.raises(RuntimeError, match="captured"):
        await model.generate_public_verification("task", acceptance_criteria=(ac,))
    prompt = capture.await_args.args[1]
    assert f"Frozen primary Git baseline commit (identity evidence): {s0.commit}" in prompt
    assert "detached candidate checkout" in prompt

    app.write_bytes(b"print('new')\r\n")
    p0 = await workspace.save("p0")
    scratch = await workspace.scratch(p0, "check")
    assert _git(scratch, "rev-parse", "--abbrev-ref", "HEAD").strip() == b"HEAD"
    assert _git(scratch, "rev-list", "HEAD").splitlines() == [p0.commit.encode(), s0.commit.encode()]
    assert _git(scratch, "diff", "--name-status", s0.commit, "HEAD") == b"M\tsrc/app.py\n"
    assert (scratch / "src" / "app.py").read_bytes() == app.read_bytes()
    for dependency in DEPENDENCY_DIRS:
        assert (scratch / dependency).is_symlink()
        assert (scratch / dependency / "data").read_bytes() == b"dependency"
        assert not _git(scratch, "ls-tree", "HEAD", "--", dependency)
    assert not _git(scratch, "status", "--porcelain")
    (scratch / "extra").touch()
    assert _git(scratch, "status", "--porcelain") == b"?? extra\n"
    await workspace.discard_scratch(scratch)
    if with_git:
        assert _git(project, "rev-parse", "HEAD").strip() == original != s0.commit.encode()
        assert (project / ".git" / "index").read_bytes() == index
    else:
        assert not (project / ".git").exists()


@pytest.mark.asyncio
async def test_checkpoint_history_survives_resume_and_branches_from_restored_candidate(tmp_path: Path) -> None:
    project = _project(tmp_path)
    artifacts = tmp_path / "artifacts"
    workspace = RunWorkspace(project, artifacts)
    s0 = await workspace.freeze_s0()
    (project / "src" / "app.py").write_bytes(b"new")
    p0 = await workspace.save("p0")
    (project / "old.txt").write_bytes(b"tampered")
    p1 = await workspace.save("p1")
    (project / "old.txt").write_bytes(b"old\n")
    r1 = await workspace.save("r1")
    assert p0.tree == r1.tree and p0.commit != r1.commit
    abandoned = await workspace.scratch(r1, "interrupted")

    resumed = RunWorkspace(project, artifacts)
    resumed.load_manifest(workspace.manifest())
    assert not abandoned.exists()
    assert resumed.latest.commit == r1.commit
    scratch = await resumed.scratch(resumed.latest, "resumed")
    assert _git(scratch, "log", "--format=%H", f"{s0.commit}..HEAD", "--", "old.txt").splitlines() == [
        r1.commit.encode(), p1.commit.encode(),
    ]
    await resumed.discard_scratch(scratch)
    (project / "user-change").touch()
    assert not (await resumed.restore(resumed.candidates["p0"])).restored
    assert resumed.latest.commit == r1.commit
    (project / "user-change").unlink()
    assert (await resumed.restore(resumed.candidates["p0"])).restored
    r2 = await resumed.save("r2")
    assert r2.parent_commit == p0.commit
    scratch = await resumed.scratch(r2, "after-restore")
    assert not _git(scratch, "log", "--format=%H", f"{s0.commit}..HEAD", "--", "old.txt")
    await resumed.discard_scratch(scratch)

    broken = resumed.manifest()
    broken["candidates"][-1]["parent_commit"] = r1.commit
    with pytest.raises(WorkspaceSnapshotError, match="lineage mismatch"):
        RunWorkspace(project, artifacts).load_manifest(broken)


@pytest.mark.asyncio
async def test_empty_source_also_has_a_frozen_git_baseline(tmp_path: Path) -> None:
    project = tmp_path / "empty"
    project.mkdir()
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    s0 = await workspace.freeze_s0()
    assert s0.commit and not _git(workspace.s0_view(), "ls-tree", "-r", "HEAD")
    assert not _git(workspace.s0_view(), "status", "--porcelain")
    (project / "added").touch()
    scratch = await workspace.scratch(await workspace.save("p0"), "check")
    assert _git(scratch, "diff", "--name-status", s0.commit, "HEAD") == b"A\tadded\n"
    await workspace.discard_scratch(scratch)
