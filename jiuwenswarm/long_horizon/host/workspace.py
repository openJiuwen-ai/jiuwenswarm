# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S0, candidates and scratch copies of one Long Horizon run.

Everything lives under the run's artifacts root
(``<team_ws_root>/long-horizon/<run_id>/``):

* ``s0/`` -- the frozen pre-run state with its read-only model view and an
  isolated Git repository for this run's checkpoint lineage;
* ``candidates/<name>/`` -- content-addressed captures of the project after
  each coding stage (the view is dropped; restore reads the blobs);
* ``scratch/<label>/`` -- disposable detached candidate worktrees for host
  checks, the Manager and the Reviewer, so they never touch the project.

All snapshot I/O is synchronous file and Git work; callers run it through
:func:`asyncio.to_thread` so the shared event loop is never blocked.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.long_horizon.clarification.compat import Workspace
from jiuwenswarm.long_horizon.clarification.snapshot import (
    WorkspaceSnapshot,
    WorkspaceSnapshotError,
    WorkspaceSnapshotter,
)
from jiuwenswarm.long_horizon.host.verification_git import VerificationGit

# Dependency directories the snapshot excludes but checks usually need; a
# scratch copy links them from the project instead of copying them.
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv", "vendor", ".bundle")


@dataclass(frozen=True)
class Candidate:
    """One saved project state.

    Attributes:
        name: Run-unique name (``s0``, ``p0``, ``p1``, ``r1`` ...).
        snapshot: The underlying recovery snapshot.
        tree: Content digest of the in-scope files (path, kind, mode, bytes).
        files: ``relative path -> content hash`` of the in-scope files.
        commit: The durable checkpoint in the run's isolated Git repository.
        parent_commit: The preceding selected checkpoint, empty for S0.
    """

    name: str
    snapshot: WorkspaceSnapshot
    tree: str
    files: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    commit: str = ""
    parent_commit: str = ""


@dataclass(frozen=True)
class RestoreOutcome:
    """Result of restoring the project to an earlier candidate."""

    restored: bool
    reason: str = ""


def _primary_root(snapshot: WorkspaceSnapshot) -> Any:
    roots = snapshot.roots
    if not roots:
        raise WorkspaceSnapshotError("snapshot has no workspace roots")
    return next((root for root in roots if root.is_primary), roots[0])


def tree_digest(snapshot: WorkspaceSnapshot) -> tuple[str, dict[str, str]]:
    """Return the content digest and file map of ``snapshot``'s primary root."""
    root = _primary_root(snapshot)
    files = {entry.relative_path: entry.content_hash for entry in root.entries}
    rows = sorted((entry.relative_path, entry.kind, entry.mode, entry.content_hash) for entry in root.entries)
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), files


def view_root(snapshot: WorkspaceSnapshot) -> Path:
    """Return the read-only model view of ``snapshot`` (S0 only keeps one)."""
    return Path(_primary_root(snapshot).view_root).resolve(strict=True)


_CONTROLLER_METADATA = frozenset({".pact", ".pact-io"})


def _controller_metadata(relative: str) -> bool:
    return relative.split("/", 1)[0] in _CONTROLLER_METADATA


def view_identity(view: Path) -> str:
    """Content identity of a frozen view (LH ``view_identity``): paths, links and bytes."""
    digest = hashlib.sha256()
    view = Path(view)
    for base, dirs, files in os.walk(view, followlinks=False):
        links = [name for name in dirs if (Path(base) / name).is_symlink()]
        dirs[:] = sorted(
            name for name in dirs
            if not (Path(base) / name).is_symlink()
            and not _controller_metadata((Path(base) / name).relative_to(view).as_posix())
        )
        for name in sorted([*files, *links]):
            path = Path(base) / name
            rel = path.relative_to(view).as_posix()
            if _controller_metadata(rel):
                continue
            digest.update(rel.encode() + b"\x00")
            if path.is_symlink():
                digest.update(b"link\x00" + os.readlink(path).encode() + b"\x00")
            else:
                digest.update(b"file\x00" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def changed_paths(base: Candidate, candidate: Candidate) -> dict[str, list[str]]:
    """Paths added, modified and deleted from ``base`` to ``candidate``."""
    added = sorted(set(candidate.files) - set(base.files))
    deleted = sorted(set(base.files) - set(candidate.files))
    modified = sorted(path for path in set(base.files) & set(candidate.files)
                      if base.files[path] != candidate.files[path])
    return {"added": added, "modified": modified, "deleted": deleted}


def _safe_child(root: Path, relative: str) -> Path:
    destination = root / relative
    root_real = os.path.realpath(root)
    if os.path.commonpath([root_real, os.path.realpath(destination.parent)]) != root_real:
        raise WorkspaceSnapshotError(f"snapshot path escapes its root: {relative}")
    return destination


def _link_dependencies(source: Path, destination: Path) -> None:
    for name in DEPENDENCY_DIRS:
        dependency = source / name
        link = destination / name
        if dependency.is_dir() and not (link.exists() or link.is_symlink()):
            os.symlink(dependency, link, target_is_directory=True)


def materialize(candidate: Candidate, destination: Path, *, link_from: Path | None = None) -> Path:
    """Write a full copy of ``candidate`` to ``destination`` from its blobs.

    Covers modified, deleted and added files (unlike a ``git archive HEAD``
    copy). Dependency directories excluded from the snapshot are symlinked
    from ``link_from`` when present there.

    Args:
        candidate: The candidate to copy.
        destination: A directory that must not exist yet.
        link_from: The live project whose dependency directories to link.

    Returns:
        The resolved destination.
    """
    if destination.exists() or destination.is_symlink():
        raise WorkspaceSnapshotError(f"scratch destination already exists: {destination}")
    destination.mkdir(parents=True)
    blob_root = Path(candidate.snapshot.artifact_root) / "blobs"
    root = _primary_root(candidate.snapshot)
    try:
        for entry in root.entries:
            target = _safe_child(destination, entry.relative_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = (blob_root / entry.content_hash).read_bytes()
            if hashlib.sha256(data).hexdigest() != entry.content_hash:
                raise WorkspaceSnapshotError(f"corrupt candidate blob for {entry.relative_path}")
            if entry.kind == "symlink":
                os.symlink(os.fsdecode(data), target, target_is_directory=entry.symlink_target_is_dir)
                continue
            target.write_bytes(data)
            if os.name != "nt":
                target.chmod(entry.mode)
        if link_from is not None:
            _link_dependencies(link_from, destination)
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination.resolve()


def _set_aside(path: Path) -> None:
    """Rename an unrecorded capture out of the way of a new save under its name."""
    if not (path.exists() or path.is_symlink()):
        return
    path.rename(path.with_name(f"{path.name}.unrecorded-{os.urandom(4).hex()}"))


class RunWorkspace:
    """S0, candidates and scratch copies for one bound run.

    Args:
        project_dir: The user's project (the coding stages' root).
        artifacts_root: The run's artifacts root.
    """

    def __init__(self, project_dir: Path, artifacts_root: Path) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.artifacts_root = Path(artifacts_root)
        self.s0: Candidate | None = None
        self.candidates: dict[str, Candidate] = {}
        self.latest: Candidate | None = None
        self._snapshotter = WorkspaceSnapshotter()
        self._git = VerificationGit(self.artifacts_root / "s0" / "checkpoints.git", DEPENDENCY_DIRS)
        self._scratch_counter = 0

    # -- S0 -------------------------------------------------------------

    async def freeze_s0(self) -> Candidate:
        """Freeze the initial files as the sole root of the run's Git history."""
        if self.s0 is not None:
            return self.s0
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        snapshot = await asyncio.to_thread(self._capture, self.artifacts_root / "s0", "s0", "")
        tree, files = tree_digest(snapshot)
        self.s0 = Candidate(name="s0", snapshot=snapshot, tree=tree, files=files, commit=_primary_root(snapshot).git_head)
        self.latest = self.s0
        return self.s0

    def s0_view(self) -> Path:
        """The read-only S0 view investigation stages use as their root."""
        if self.s0 is None:
            raise WorkspaceSnapshotError("S0 is not frozen yet")
        return view_root(self.s0.snapshot)

    # -- candidates -----------------------------------------------------

    async def save(self, name: str) -> Candidate:
        """Capture the project as candidate ``name`` and make it the latest."""
        if self.latest is None:
            raise WorkspaceSnapshotError("S0 is not frozen yet")
        if name == "s0" or name in self.candidates:
            raise WorkspaceSnapshotError(f"candidate {name!r} already saved")
        parent = self.latest.commit
        destination = self.artifacts_root / "candidates" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        snapshot = await asyncio.to_thread(self._capture, destination, name, parent)
        tree, files = tree_digest(snapshot)
        candidate = Candidate(name=name, snapshot=snapshot, tree=tree, files=files,
                              commit=_primary_root(snapshot).git_head, parent_commit=parent)
        self.candidates[name] = candidate
        self.latest = candidate
        return candidate

    def _capture(self, destination: Path, name: str, parent: str) -> WorkspaceSnapshot:
        snapshot = self._snapshotter.capture(
            Workspace.from_cwd(str(self.project_dir)), destination,
            snapshot_id=name, include_git_history=False,
            checkpoint=partial(self._git.checkpoint, name="S0" if not parent else name, parent=parent),
        )
        if parent:
            # Only S0 is used for investigation. Checks use detached worktrees.
            for root in snapshot.roots:
                shutil.rmtree(root.view_root, ignore_errors=True)
        return snapshot

    async def project_matches(self, candidate: Candidate) -> bool:
        """Whether the project still equals ``candidate`` (in-scope files)."""
        return await asyncio.to_thread(self._snapshotter.matches, candidate.snapshot)

    async def restore(self, candidate: Candidate) -> RestoreOutcome:
        """Restore the project to ``candidate`` when nobody else changed it.

        Only restores when the project still equals the latest saved
        candidate, i.e. the run's own changes are the only ones; otherwise
        reports a conflict and leaves the project untouched.
        """
        latest = self.latest
        if latest is None:
            return RestoreOutcome(False, "no candidate saved yet")
        if not await self.project_matches(latest):
            return RestoreOutcome(False, "the project changed outside this run since the last saved candidate")
        if latest.tree != candidate.tree:
            await asyncio.to_thread(self._snapshotter.restore, candidate.snapshot)
        # An identical tree can have a different history of protected edits.
        self.latest = candidate
        return RestoreOutcome(True)

    # -- resume ---------------------------------------------------------

    def manifest(self) -> dict[str, Any]:
        """Persistable identity of S0 and the saved candidates, in save order."""
        def row(candidate: Candidate) -> dict[str, str]:
            return {
                "name": candidate.name,
                "snapshot": os.path.relpath(candidate.snapshot.artifact_root, self.artifacts_root),
                "manifest_hash": candidate.snapshot.manifest_hash,
                "tree": candidate.tree,
                "commit": candidate.commit,
                "parent_commit": candidate.parent_commit,
            }

        return {
            "s0": row(self.s0) if self.s0 is not None else None,
            "candidates": [row(candidate) for candidate in self.candidates.values()],
            "latest": self.latest.name if self.latest is not None else None,
        }

    def load_manifest(self, manifest: Mapping[str, Any]) -> None:
        """Reload S0 and the candidates an earlier epoch of this run saved.

        Every snapshot must still match its recorded manifest digest and tree.
        Captures that were never recorded (interrupted mid-save) and all
        scratch copies are discarded, so their names can be used again.

        Args:
            manifest: A value returned by :meth:`manifest`.

        Raises:
            WorkspaceSnapshotError: A recorded snapshot is missing or changed.
        """
        base = self.artifacts_root.resolve()
        known_commits: set[str] = set()

        def load(row: Mapping[str, Any]) -> Candidate:
            root = (base / str(row["snapshot"])).resolve()
            if not root.is_relative_to(base):
                raise WorkspaceSnapshotError(f"candidate {row['name']!r} lies outside the run artifacts")
            snapshot = WorkspaceSnapshotter.load(root, expected_manifest_hash=str(row["manifest_hash"]))
            tree, files = tree_digest(snapshot)
            if tree != row["tree"]:
                raise WorkspaceSnapshotError(f"candidate {row['name']!r} changed after it was saved")
            commit = str(row.get("commit") or "")
            parent = str(row.get("parent_commit") or "")
            if not commit or commit != _primary_root(snapshot).git_head:
                raise WorkspaceSnapshotError("snapshot has no matching verification checkpoint")
            if (row["name"] == "s0" and parent) or (row["name"] != "s0" and parent not in known_commits):
                raise WorkspaceSnapshotError("unknown verification checkpoint parent")
            self._git.validate(commit, parent)
            known_commits.add(commit)
            return Candidate(name=str(row["name"]), snapshot=snapshot, tree=tree, files=files,
                             commit=commit, parent_commit=parent)

        s0_row = manifest.get("s0")
        self.s0 = load(s0_row) if s0_row else None
        self.candidates = {}
        for row in manifest.get("candidates") or []:
            candidate = load(row)
            self.candidates[candidate.name] = candidate
        latest = manifest.get("latest")
        self.latest = self.s0 if latest in (None, "s0") else self.candidates.get(str(latest))
        if latest not in (None, "s0") and self.latest is None:
            raise WorkspaceSnapshotError(f"latest candidate {latest!r} was not recorded")
        # Unrecorded captures are moved aside, not deleted: they may be the only
        # copy when an earlier state could not be written.
        if self.s0 is None:
            _set_aside(self.artifacts_root / "s0")
        candidates_dir = self.artifacts_root / "candidates"
        if candidates_dir.is_dir():
            for child in list(candidates_dir.iterdir()):
                if child.name not in self.candidates and ".unrecorded-" not in child.name:
                    _set_aside(child)
        shutil.rmtree(self.artifacts_root / "scratch", ignore_errors=True)
        if self.s0 is not None:
            self._git.prune()
        self._scratch_counter = 0

    # -- scratch --------------------------------------------------------

    async def scratch(self, candidate: Candidate, label: str) -> Path:
        """Check out the selected candidate with its exact frozen ancestry."""
        self._scratch_counter += 1
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in label).strip(".-") or "scratch"
        destination = self.artifacts_root.resolve() / "scratch" / f"{self._scratch_counter:03d}-{safe}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._git.checkout, candidate.commit, destination)
        try:
            await asyncio.to_thread(_link_dependencies, self.project_dir, destination)
        except BaseException:
            await self.discard_scratch(destination)
            raise
        return destination

    async def discard_scratch(self, path: Path) -> None:
        """Remove a scratch copy (dependency links are removed, not followed)."""
        await asyncio.to_thread(self._git.remove, path)


__all__ = [
    "Candidate",
    "DEPENDENCY_DIRS",
    "RestoreOutcome",
    "RunWorkspace",
    "changed_paths",
    "materialize",
    "tree_digest",
    "view_identity",
    "view_root",
]
