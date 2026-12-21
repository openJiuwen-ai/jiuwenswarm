# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-run Git history for the LH public-check and verification contract.

The snapshot scanner alone decides file membership. Git only stores its
blobs and creates the detached worktrees used by checks and reviews.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from jiuwenswarm.long_horizon.clarification.snapshot import (
    SNAPSHOT_VIEW_MANIFEST_NAME,
    SnapshotEntry,
    WorkspaceSnapshotError,
)


def _git(cwd: Path, *args: str, data: bytes = b"", index: Path | None = None) -> bytes:
    """Run a local Git command without inheriting the caller's repository or hooks."""
    executable = shutil.which("git")
    if not executable:
        raise WorkspaceSnapshotError("Git is required for Long Horizon verification")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="file", GIT_NO_REPLACE_OBJECTS="1")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        result = subprocess.run(
            [executable, "-c", "user.name=jiuwenswarm-lh", "-c", "user.email=lh@localhost",
             "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=cwd, input=data, capture_output=True, env=env, timeout=120, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceSnapshotError(f"verification Git command failed: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[:500]
        raise WorkspaceSnapshotError(f"verification Git {args[0]} failed: {detail}")
    return result.stdout


def _mode(entry: SnapshotEntry) -> bytes:
    if entry.kind == "symlink":
        return b"120000"
    return b"100755" if entry.mode & 0o100 else b"100644"


class VerificationGit:
    """Own the isolated S0 repository and retain all candidate checkpoints."""

    def __init__(self, repository: Path, dependencies: tuple[str, ...]) -> None:
        self.repository = repository.resolve()
        self.dependencies = dependencies

    def _init(self) -> None:
        self.repository.mkdir(mode=0o700)
        _git(self.repository, "init", "--bare", "--quiet", "--template=", "--initial-branch=S0")
        info = self.repository / "info"
        info.mkdir(exist_ok=True)
        # Root-anchored names without trailing slashes also match directory links.
        (info / "exclude").write_text("".join(f"/{name}\n" for name in self.dependencies), encoding="utf-8")
        # Checkout must reproduce the snapshot bytes, including line endings.
        (info / "attributes").write_text("* -text -filter -ident -working-tree-encoding\n", encoding="utf-8")

    def _tree(self, blobs: Path, entries: tuple[SnapshotEntry, ...]) -> str:
        """Write the manifest to a private empty index, with no Git ignore scan."""
        digests = list(dict.fromkeys(entry.content_hash for entry in entries))
        for digest in digests:
            path = blobs / digest
            if not re.fullmatch("[0-9a-f]{64}", digest) or path.is_symlink():
                raise WorkspaceSnapshotError("invalid checkpoint blob")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise WorkspaceSnapshotError("checkpoint blob digest mismatch")
        # Batch by content hash. Only hex names go through the line-based API;
        # paths from the project use NUL records to preserve tabs and newlines.
        names = b"".join(digest.encode("ascii") + b"\n" for digest in digests)
        hashes = _git(blobs, f"--git-dir={self.repository}", "hash-object", "-w", "--no-filters", "--stdin-paths",
                      data=names).splitlines()
        objects = dict(zip(digests, hashes, strict=True))
        records = []
        for entry in entries:
            path = os.fsencode(Path(entry.relative_path).as_posix())
            records.append(_mode(entry) + b" blob " + objects[entry.content_hash] + b"\t" + path)
        with tempfile.TemporaryDirectory(dir=self.repository) as folder:
            index = Path(folder) / "index"
            _git(self.repository, "update-index", "-z", "--index-info", index=index,
                 data=b"".join(record + b"\0" for record in records))
            tree = _git(self.repository, "write-tree", index=index).decode("ascii").strip()
        actual = _git(self.repository, "ls-tree", "-r", "-z", tree).split(b"\0")[:-1]
        if sorted(records) != sorted(actual):
            raise WorkspaceSnapshotError("Git tree differs from the snapshot manifest")
        return tree

    def checkpoint(self, blobs: Path, entries: tuple[SnapshotEntry, ...], view: Path, *,
                   name: str, parent: str) -> tuple[str, str]:
        """Create a checkpoint and supply the frozen repository to S0's model view."""
        if not parent:
            self._init()
        tree = self._tree(blobs, entries)
        parents = ["-p", parent] if parent else []
        commit = _git(self.repository, "commit-tree", tree, *parents, "-m", name).decode("ascii").strip()
        if parent:
            _git(self.repository, "update-ref", f"refs/checkpoints/{commit}", commit)
            return commit, ""

        _git(self.repository, "update-ref", "HEAD", commit)
        # Give the read-only view its own object store and index at S0. Never
        # check out over its filtered files or expose later candidate refs.
        bundle = view.parent / "history.bundle"
        _git(self.repository, "bundle", "create", str(bundle), "HEAD")
        _git(view, "init", "--quiet", "--template=", "--initial-branch=S0")
        info = view / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text(f"/{SNAPSHOT_VIEW_MANIFEST_NAME}\n", encoding="utf-8")
        shutil.copyfile(self.repository / "info" / "attributes", info / "attributes")
        _git(view, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", str(bundle), "HEAD")
        _git(view, "update-ref", "HEAD", commit)
        _git(view, "read-tree", commit)
        # Populate the stat cache before the host records view_identity. A
        # read-only "git status" must not appear to mutate the frozen view.
        _git(view, "status", "--porcelain", "--untracked-files=no")
        return commit, str(bundle)

    def validate(self, commit: str, parent: str) -> None:
        """Verify the exact checkpoint and its parent before resuming."""
        if not re.fullmatch("(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
            raise WorkspaceSnapshotError("missing or invalid verification commit")
        row = _git(self.repository, "rev-list", "--parents", "-1", commit).decode("ascii").split()
        if row != ([commit, parent] if parent else [commit]):
            raise WorkspaceSnapshotError("verification checkpoint lineage mismatch")

    def checkout(self, commit: str, destination: Path) -> None:
        """Create a detached worktree for the exact saved checkpoint."""
        _git(self.repository, "worktree", "add", "--quiet", "--detach", str(destination), commit)

    def remove(self, path: Path) -> None:
        """Remove a disposable worktree even if the reviewer left edits in it."""
        if path.exists():
            _git(self.repository, "worktree", "remove", "--force", str(path))
        else:
            self.prune()

    def prune(self) -> None:
        """Forget worktrees discarded when resuming an interrupted run."""
        _git(self.repository, "worktree", "prune", "--expire", "now")
