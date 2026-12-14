# Copyright (c) 2026 Chrys. All rights reserved.

"""Offline pnpm and npm dependency parity for hosted suite role and check checkouts.

The prepared run-json arena is disposable.  Before Core starts, the installed
dependency roots are discovered from *every* outer ``node_modules`` directory in
that arena, qualified against the tracked lock file and package manifests, and
then moved into a controller-private input that Core never sees.  Each writer
call receives a fresh short-lived copy of that input; the copy is removed again
before Core captures the candidate.  Each public verification of a candidate
whose manifests and lock files are still the captured ones receives its own
copy in Core's disposable verification checkout (see ``check_prerequisites``).

Two layouts are supported.  A pnpm workspace is qualified against the tracked
root ``pnpm-lock.yaml`` importers.  An npm project has exactly one root
``node_modules`` whose installed package versions (npm's own
``node_modules/.package-lock.json``) are the ones the tracked root
``package-lock.json`` or ``npm-shrinkwrap.json`` locks.  Ambiguity rejects the
whole set: a partially installed tree could silently resolve a child importer
through an ancestor.  Rejected and skipped captures never modify the arena; a
move that cannot be rolled back raises ``DependencyIntegrityError`` instead of
letting Core start from a partial tree.  The caller's checkout and Git index are
never modified.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from jiuwenswarm.pact_core.artifacts import atomic_write_text

CAPTURE_SCHEMA = "long-horizon/dependency-input/v1"
MANIFEST_SCHEMA = "long-horizon/dependency-manifest/v1"
DEFAULT_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 200_000
DEFAULT_MAX_LOCK_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
DEFAULT_GIT_TIMEOUT = 20.0
_FREE_SPACE_MARGIN = 16 * 1024 * 1024
_CHUNK = 1024 * 1024
_MAX_IDENTITY_FILES = 4096
_MAX_TREE_BYTES = 64 * 1024 * 1024

_NPM_LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json")
_OTHER_LOCKFILES = frozenset(
    {
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
    }
)
_IDENTITY_NAMES = _OTHER_LOCKFILES | {"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
                                      "pnpm-workspace.yml"}
_MANAGER_MARKERS = (".package-lock.json", ".yarn-integrity", ".yarn-state.yml")
# Package-manager and environment configuration is excluded by name only.  Its
# contents are never read, hashed, or copied into a role checkout.
_PRIVATE_NAMES = frozenset(
    {
        ".npmrc",
        ".pnpmrc",
        ".yarnrc",
        ".yarnrc.yml",
        ".netrc",
        ".git-credentials",
        ".DS_Store",
        ".env",
        "npm-debug.log",
        "pnpm-debug.log",
        "yarn-error.log",
    }
)
_PRIVATE_PREFIXES = (".env.",)

_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def descriptor_cleanup_available() -> bool:
    """Whether this platform provides the descriptor-anchored deletion contract."""
    if not (_O_DIRECTORY and _O_NOFOLLOW):
        return False
    dir_fd_functions = (os.open, os.stat, os.unlink, os.rmdir)
    if any(function not in os.supports_dir_fd for function in dir_fd_functions):
        return False
    if os.listdir not in os.supports_fd:
        return False
    return os.stat in os.supports_follow_symlinks


class DependencyIntegrityError(RuntimeError):
    """A materialized dependency root could not be safely removed or restored."""


class _Skip(Exception):
    """The common layout is not safely available; keep the ordinary writer flow."""


class _Reject(Exception):
    """The dependency group is unsafe or ambiguous; never materialize any root."""


class _Changed(Exception):
    """A directory component no longer has the identity observed at install."""


@dataclass(frozen=True)
class DependencyReport:
    role: str
    status: str
    reason: str
    roots: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "schema": CAPTURE_SCHEMA,
            "role": self.role,
            "status": self.status,
            "reason": self.reason,
            "roots": list(self.roots),
        }


def _is_private(name: str) -> bool:
    return name in _PRIVATE_NAMES or name.startswith(_PRIVATE_PREFIXES)


def _safe_part(part: str) -> bool:
    return bool(part) and part not in {".", ".."} and "/" not in part and "\0" not in part


def _safe_relative(value: str | Path) -> bool:
    text = str(value).replace("\\", "/")
    if not text or text.startswith("/"):
        return False
    return all(_safe_part(part) for part in text.split("/"))


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
    except ValueError:
        return False
    return True


def _git_env() -> dict[str, str]:
    return {
        **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "LC_ALL": "C",
    }


def _git(
    cwd: Path,
    *args: str,
    deadline: float | None = None,
    clock: Callable[[], float] = time.time,
    check: bool = True,
    timeout: float = DEFAULT_GIT_TIMEOUT,
) -> subprocess.CompletedProcess[bytes]:
    remaining = float(timeout)
    if deadline is not None:
        remaining = min(remaining, max(0.0, float(deadline) - clock()))
        if remaining <= 0:
            raise _Skip("dependency Git inspection deadline reached")
    try:
        process = subprocess.run(
            ["git", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=remaining,
            env=_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _Skip(f"dependency Git inspection failed: {exc}") from exc
    if check and process.returncode != 0:
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise _Skip(f"dependency Git inspection failed: {detail or process.returncode}")
    return process


def _tracked_files(worktree: Path, *, deadline: float | None, clock: Callable[[], float]) -> tuple[str, ...]:
    output = _git(worktree, "ls-tree", "-r", "-z", "--name-only", "HEAD", deadline=deadline, clock=clock).stdout
    if len(output) > _MAX_TREE_BYTES:
        raise _Skip("tracked tree exceeds the dependency read bound")
    return tuple(path for path in output.decode("utf-8", errors="surrogateescape").split("\0") if path)


def _tracked_blob(
    worktree: Path,
    path: str,
    *,
    max_bytes: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> bytes:
    size_output = _git(
        worktree, "cat-file", "-s", f"HEAD:{path}", deadline=deadline, clock=clock
    ).stdout.strip()
    try:
        size = int(size_output)
    except ValueError as exc:
        raise _Skip(f"cannot size tracked file {path}") from exc
    if size > max_bytes:
        raise _Reject(f"tracked file is larger than the dependency read bound: {path}")
    data = _git(worktree, "cat-file", "blob", f"HEAD:{path}", deadline=deadline, clock=clock).stdout
    if len(data) > max_bytes:
        raise _Reject(f"tracked file is larger than the dependency read bound: {path}")
    return data


def _tracked_dirs(files: tuple[str, ...]) -> frozenset[str]:
    directories: set[str] = set()
    for path in files:
        parts = path.split("/")
        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]))
    return frozenset(directories)


def _normalise_importer(key: object) -> str:
    if not isinstance(key, str):
        raise _Reject("pnpm lock importer is not a string")
    value = key.strip()
    if value.startswith("./"):
        value = value[2:]
    value = value.rstrip("/")
    if value in {"", "."}:
        return ""
    if not _safe_relative(value):
        raise _Reject(f"unsupported pnpm lock importer: {key!r}")
    return value


def _lock_importers(
    data: bytes,
    *,
    max_bytes: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> frozenset[str]:
    if len(data) > max_bytes:
        raise _Reject("pnpm lock exceeds the dependency read bound")
    try:
        parsed = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise _Reject(f"pnpm lock is not safe YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise _Reject("pnpm lock is not an object")
    importers = parsed.get("importers")
    if not isinstance(importers, dict) or not importers:
        raise _Reject("pnpm lock has no importers")
    if deadline is not None and clock() >= deadline:
        raise _Skip("dependency lock inspection deadline reached")
    return frozenset(_normalise_importer(key) for key in importers)


def _check_time(deadline: float | None, clock: Callable[[], float]) -> None:
    if deadline is not None and clock() >= deadline:
        raise _Skip("dependency deadline reached")


def _scan_roots(
    workspace: Path,
    *,
    max_entries: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> list[tuple[str, os.stat_result]]:
    """Find every outer ``node_modules`` without following any symlink."""
    found: list[tuple[str, os.stat_result]] = []
    stack: list[tuple[Path, str]] = [(workspace, "")]
    seen = 0
    while stack:
        directory, prefix = stack.pop()
        _check_time(deadline, clock)
        try:
            with os.scandir(directory) as iterator:
                children = sorted(iterator, key=lambda item: item.name)
        except OSError as exc:
            raise _Reject(f"cannot scan prepared arena: {exc}") from exc
        for child in children:
            seen += 1
            if seen > max_entries:
                raise _Reject("prepared arena exceeds the dependency scan entry bound")
            name = child.name
            relative = f"{prefix}/{name}" if prefix else name
            try:
                info = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise _Reject(f"cannot inspect prepared arena entry {relative}: {exc}") from exc
            if name == "node_modules":
                # An outer dependency root is never descended into while the
                # arena is being searched; its manifest/copy is handled later.
                found.append((relative, info))
                continue
            if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode) and name not in {".git", ".pact"}:
                stack.append((Path(child.path), relative))
            if seen % 256 == 0:
                _check_time(deadline, clock)
    return sorted(found, key=lambda item: item[0])


def _lstat(path: Path) -> os.stat_result:
    return os.lstat(path)


def _regular_file(path: Path, what: str) -> None:
    try:
        info = _lstat(path)
    except OSError as exc:
        raise _Reject(f"missing {what}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise _Reject(f"{what} is not a regular file")


def _real_directory(path: Path, what: str) -> None:
    try:
        info = _lstat(path)
    except OSError as exc:
        raise _Reject(f"missing {what}: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise _Reject(f"{what} is not a real directory")


def _assert_safe_parents(base: Path, relative: str) -> None:
    current = base
    parts = relative.split("/")
    for part in parts[:-1]:
        current = current / part
        try:
            info = _lstat(current)
        except OSError as exc:
            raise _Reject(f"missing dependency ancestor {current}: {exc}") from exc
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise _Reject(f"dependency ancestor is not a real directory: {current}")


def _assert_ignored(
    worktree: Path,
    relative: str,
    *,
    deadline: float | None,
    clock: Callable[[], float],
) -> None:
    process = _git(
        worktree,
        "check-ignore",
        "-q",
        "--no-index",
        "--",
        relative,
        deadline=deadline,
        clock=clock,
        check=False,
    )
    if process.returncode != 0:
        raise _Reject(f"dependency root is not ignored by the tracked rules: {relative}")


def _validate_roots(
    workspace: Path,
    worktree: Path,
    roots: list[tuple[str, os.stat_result]],
    tracked: tuple[str, ...],
    importers: frozenset[str],
    lock_bytes: bytes,
    *,
    max_lock_bytes: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> tuple[str, ...]:
    tracked_set = set(tracked)
    accepted: list[str] = []
    for relative, info in roots:
        if not _safe_relative(relative):
            raise _Reject(f"unsupported dependency root: {relative!r}")
        parent = relative[: -len("/node_modules")] if "/" in relative else ""
        manifest_path = "package.json" if not parent else f"{parent}/package.json"
        if manifest_path not in tracked_set:
            raise _Reject(f"dependency root has no tracked package manifest: {relative}")
        if parent not in importers:
            raise _Reject(f"dependency root is not a pnpm lock importer: {relative}")
        if any(
            tracked_path == relative or tracked_path.startswith(relative + "/")
            for tracked_path in tracked
        ):
            raise _Reject(f"tracked file exists under dependency root: {relative}")
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise _Reject(f"dependency root is not a real directory: {relative}")
        _assert_safe_parents(workspace, relative)
        for lock in _OTHER_LOCKFILES:
            if (parent and f"{parent}/{lock}" in tracked_set) or os.path.lexists(workspace / (f"{parent}/{lock}" if parent else lock)):
                raise _Reject(f"independent package-manager lock at {parent or '.'}: {lock}")
        if parent and (
            f"{parent}/pnpm-lock.yaml" in tracked_set
            or os.path.lexists(workspace / parent / "pnpm-lock.yaml")
        ):
            raise _Reject(f"nested package has an independent pnpm lock: {parent}")
        nested_marker = workspace / (f"{parent}/node_modules" if parent else "node_modules")
        for marker in _MANAGER_MARKERS:
            if os.path.lexists(nested_marker / marker):
                raise _Reject(f"ambiguous package-manager marker under {relative}: {marker}")
        _assert_ignored(workspace, relative, deadline=deadline, clock=clock)
        if not parent:
            _regular_file(workspace / "node_modules/.modules.yaml", "node_modules/.modules.yaml")
            _regular_file(workspace / "node_modules/.pnpm/lock.yaml", "node_modules/.pnpm/lock.yaml")
            if (workspace / "node_modules/.pnpm/lock.yaml").read_bytes() != lock_bytes:
                raise _Reject("installed pnpm lock differs from the tracked root lock")
        else:
            nested_lock = workspace / relative / ".pnpm/lock.yaml"
            if os.path.lexists(nested_lock):
                _regular_file(nested_lock, f"{relative}/.pnpm/lock.yaml")
                if nested_lock.read_bytes() != lock_bytes:
                    raise _Reject(f"nested package has a different pnpm lock: {relative}")
            nested_marker = workspace / relative / ".modules.yaml"
            if os.path.lexists(nested_marker):
                _regular_file(nested_marker, f"{relative}/.modules.yaml")
        accepted.append(relative)
    if "node_modules" not in accepted:
        raise _Reject(
            "dependency group has no qualified top-level pnpm installation at the root node_modules"
        )
    if len(accepted) != len(set(accepted)):
        raise _Reject("ambiguous dependency root set")
    return tuple(sorted(accepted))


def _npm_packages(data: bytes, what: str) -> dict[str, dict]:
    """Return the ``packages`` map of an npm lock file (version 2 or 3)."""
    try:
        parsed = json.loads(data)
    except (UnicodeDecodeError, ValueError) as exc:
        raise _Reject(f"{what} is not valid JSON: {exc}") from exc
    packages = parsed.get("packages") if isinstance(parsed, dict) else None
    if not isinstance(packages, dict):
        raise _Skip(f"{what} has no packages map (npm lock file version 2 or later is required)")
    if any(not isinstance(key, str) or not isinstance(value, dict) for key, value in packages.items()):
        raise _Reject(f"{what} has a malformed packages map")
    return packages


def _validate_npm_roots(
    workspace: Path,
    roots: list[tuple[str, os.stat_result]],
    tracked: tuple[str, ...],
    lock_name: str,
    lock_bytes: bytes,
    *,
    max_lock_bytes: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> tuple[str, ...]:
    """Qualify the one root ``node_modules`` of an npm project against its tracked lock.

    npm records what it installed in ``node_modules/.package-lock.json``. Every
    installed package must be one the tracked lock locks, at the same version
    (and the same source, when both record it); a package the lock names but
    the install omitted (an optional or platform package) is simply absent.
    Nested installations and other package managers make the set ambiguous.
    """
    if [relative for relative, _info in roots] != ["node_modules"]:
        raise _Reject("npm dependency roots other than the root node_modules are not supported")
    _relative, info = roots[0]
    tracked_set = set(tracked)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise _Reject("dependency root is not a real directory: node_modules")
    if any(path == "node_modules" or path.startswith("node_modules/") for path in tracked):
        raise _Reject("tracked file exists under dependency root: node_modules")
    for lock in _OTHER_LOCKFILES | {"pnpm-lock.yaml"}:
        if lock != lock_name and (lock in tracked_set or os.path.lexists(workspace / lock)):
            raise _Reject(f"independent package-manager lock at .: {lock}")
    for marker in (".modules.yaml", ".pnpm", ".yarn-integrity", ".yarn-state.yml"):
        if os.path.lexists(workspace / "node_modules" / marker):
            raise _Reject(f"ambiguous package-manager marker under node_modules: {marker}")
    _assert_ignored(workspace, "node_modules", deadline=deadline, clock=clock)
    hidden = workspace / "node_modules/.package-lock.json"
    _regular_file(hidden, "node_modules/.package-lock.json")
    if hidden.stat().st_size > max_lock_bytes:
        raise _Reject("installed npm lock exceeds the dependency read bound")
    locked = _npm_packages(lock_bytes, lock_name)
    installed = _npm_packages(hidden.read_bytes(), "node_modules/.package-lock.json")
    for key, entry in installed.items():
        _check_time(deadline, clock)
        expected = locked.get(key)
        if key == "" or expected is None:
            raise _Reject(f"installed npm package is not in the tracked lock: {key or '.'}")
        for field in ("version", "resolved", "integrity"):
            if field in entry and field in expected and entry[field] != expected[field]:
                raise _Reject(f"installed npm package differs from the tracked lock: {key} ({field})")
        if entry.get("link") is True and entry.get("resolved") != expected.get("resolved"):
            raise _Reject(f"installed npm workspace link differs from the tracked lock: {key}")
    return ("node_modules",)


def _identity_for_head(
    worktree: Path,
    *,
    max_bytes: int | None = None,
    deadline: float | None,
    clock: Callable[[], float],
) -> dict[str, str]:
    """Return the tracked manifest/workspace/lock identity at one Git tree.

    Git blob IDs are content identities, so the expected map comes from the
    arena's frozen S0 tree and the observed map comes from the candidate HEAD;
    neither is inferred from the other side of the comparison.
    """
    del max_bytes  # The identity is read from tree metadata, not blob contents.
    output = _git(worktree, "ls-tree", "-r", "-z", "HEAD", deadline=deadline, clock=clock).stdout
    if len(output) > _MAX_TREE_BYTES:
        raise _Reject("candidate Git tree exceeds the dependency identity read bound")
    identity: dict[str, str] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, separator, raw_name = record.partition(b"\t")
        if not separator:
            raise _Skip("dependency Git tree record is malformed")
        parts = metadata.split()
        if len(parts) != 3:
            raise _Skip("dependency Git tree metadata is malformed")
        _mode, kind, oid = parts
        if kind != b"blob":
            continue
        path = raw_name.decode("utf-8", errors="surrogateescape")
        if path.rsplit("/", 1)[-1] not in _IDENTITY_NAMES:
            continue
        if len(identity) >= _MAX_IDENTITY_FILES:
            raise _Reject("candidate has too many manifest/workspace/lock files")
        identity[path] = oid.decode("ascii")
        if len(identity) % 256 == 0:
            _check_time(deadline, clock)
    if "package.json" not in identity or not any(
        lock in identity for lock in ("pnpm-lock.yaml", *_NPM_LOCKFILES)
    ):
        raise _Skip("root package.json and a supported lock file are not tracked")
    return identity


def _restore_roots(workspace: Path, input_root: Path, moved: list[str]) -> None:
    """Move detached roots back and fail closed when the arena is incomplete."""
    failures: list[str] = []
    for relative in reversed(moved):
        destination = input_root / "roots" / relative
        source = workspace / relative
        if not os.path.lexists(destination):
            if not os.path.lexists(source):
                failures.append(f"{relative} is missing")
            continue
        if os.path.lexists(source):
            failures.append(f"{relative} is occupied")
            continue
        try:
            source.parent.mkdir(parents=True, exist_ok=True)
            os.rename(destination, source)
        except OSError as exc:
            failures.append(f"{relative}: {exc}")
            continue
        if os.path.lexists(destination) or not os.path.lexists(source):
            failures.append(f"{relative} was not restored")
    if failures:
        raise DependencyIntegrityError(
            "dependency_integrity: could not restore the prepared arena: "
            + "; ".join(failures)
        )


def _discard_input(input_root: Path) -> None:
    try:
        shutil.rmtree(input_root)
    except OSError:
        pass


def _move_roots(workspace: Path, input_root: Path, roots: tuple[str, ...]) -> list[str]:
    moved: list[str] = []
    try:
        for relative in roots:
            destination = input_root / "roots" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.rename(workspace / relative, destination)
            moved.append(relative)
    except BaseException as exc:
        try:
            _restore_roots(workspace, input_root, moved)
        except DependencyIntegrityError as restore_exc:
            raise restore_exc from exc
        _discard_input(input_root)
        raise
    return moved


def _scan_manifest(
    input_root: Path,
    roots: tuple[str, ...],
    *,
    max_total_bytes: int,
    max_entries: int,
    deadline: float | None,
    clock: Callable[[], float],
) -> tuple[dict[str, object], ...]:
    entries: list[dict[str, object]] = []
    total = 0
    for relative in roots:
        root = input_root / "roots" / relative
        _real_directory(root, f"private dependency root {relative}")
        entries.append({"path": relative, "kind": "dir", "mode": stat.S_IMODE(_lstat(root).st_mode)})
        stack: list[tuple[Path, str]] = [(root, relative)]
        while stack:
            directory, prefix = stack.pop()
            _check_time(deadline, clock)
            try:
                with os.scandir(directory) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise _Skip(f"cannot inspect private dependency root {relative}: {exc}") from exc
            for child in children:
                if _is_private(child.name):
                    continue
                name = f"{prefix}/{child.name}"
                if not _safe_relative(name):
                    raise _Reject(f"unsupported dependency entry: {name!r}")
                try:
                    info = child.stat(follow_symlinks=False)
                except OSError as exc:
                    raise _Skip(f"cannot inspect dependency entry {name}: {exc}") from exc
                mode = stat.S_IMODE(info.st_mode)
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(child.path)
                    if os.path.isabs(target):
                        raise _Reject(f"absolute dependency link: {name}")
                    entries.append({"path": name, "kind": "link", "target": target})
                elif stat.S_ISDIR(info.st_mode):
                    entries.append({"path": name, "kind": "dir", "mode": mode})
                    stack.append((Path(child.path), name))
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > max_total_bytes:
                        raise _Skip("dependency roots exceed the configured byte cap")
                    entries.append(
                        {
                            "path": name,
                            "kind": "file",
                            "size": info.st_size,
                            "mode": mode,
                            "sha256": _sha256_file(child.path, deadline=deadline, clock=clock),
                        }
                    )
                else:
                    raise _Reject(f"unsupported dependency entry type: {name}")
                if len(entries) > max_entries:
                    raise _Skip("dependency roots exceed the configured entry cap")
                if len(entries) % 256 == 0:
                    _check_time(deadline, clock)
    return tuple(sorted(entries, key=lambda item: str(item["path"])))


def _sha256_file(path: Path | str, *, deadline: float | None, clock: Callable[[], float]) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            while True:
                _check_time(deadline, clock)
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as exc:
        raise _Skip(f"cannot hash dependency file: {exc}") from exc
    return digest.hexdigest()


def _seal_input(input_root: Path, entries: tuple[dict[str, object], ...]) -> None:
    """Make the controller-private input immutable to ordinary role writes."""
    for entry in sorted(entries, key=lambda item: str(item["path"]), reverse=True):
        path = input_root / "roots" / str(entry["path"])
        try:
            if entry["kind"] == "dir":
                os.chmod(path, 0o500)
            elif entry["kind"] == "file":
                os.chmod(path, 0o400)
        except OSError:
            continue
    try:
        os.chmod(input_root / "roots", 0o500)
        os.chmod(input_root, 0o500)
    except OSError:
        pass


def capture_dependency_input(
    workspace: Path,
    input_root: Path,
    *,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_lock_bytes: int = DEFAULT_MAX_LOCK_BYTES,
    deadline: float | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, object]:
    """Qualify and detach the arena's pnpm roots before Core runs.

    Returns a serialisable capture record.  A non-``ready`` record never
    authorises any role-side materialization.
    """
    workspace = Path(workspace).expanduser().resolve()
    input_root = Path(input_root).expanduser().resolve()
    result: dict[str, object] = {
        "schema": CAPTURE_SCHEMA,
        "status": "skipped",
        "reason": "",
        "input_dir": None,
        "roots": [],
        "identity": {},
    }
    if not descriptor_cleanup_available():
        result["reason"] = "descriptor-anchored dependency cleanup is unavailable on this platform"
        return result
    if _is_within(input_root, workspace):
        result["reason"] = "controller-private dependency input is inside the prepared arena"
        return result
    try:
        if not workspace.is_dir() or workspace.is_symlink():
            raise _Skip("prepared arena is not a real directory")
        if (
            isinstance(max_total_bytes, bool)
            or not isinstance(max_total_bytes, int)
            or max_total_bytes <= 0
        ):
            raise _Skip("dependency byte cap is not positive")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries <= 0:
            raise _Skip("dependency entry cap is not positive")
        # Discovery is read-only.  Nothing is moved out of the prepared arena
        # until every root has been qualified; a rejected or skipped capture
        # therefore leaves the original working tree exactly as it was.
        found = _scan_roots(
            workspace, max_entries=max_entries, deadline=deadline, clock=clock
        )
        result["roots"] = [relative for relative, _info in found]
        if not found:
            result["status"] = "empty"
            return result
        tracked = _tracked_files(workspace, deadline=deadline, clock=clock)
        npm_locks = [lock for lock in _NPM_LOCKFILES if lock in tracked]
        if "package.json" not in tracked or ("pnpm-lock.yaml" not in tracked and not npm_locks):
            raise _Skip("root package.json and a supported lock file are not tracked")
        layout = "pnpm" if "pnpm-lock.yaml" in tracked else "npm"
        if layout == "npm" and len(npm_locks) != 1:
            raise _Reject("both package-lock.json and npm-shrinkwrap.json are tracked")
        lock_name = "pnpm-lock.yaml" if layout == "pnpm" else npm_locks[0]
        lock_bytes = _tracked_blob(
            workspace, lock_name, max_bytes=max_lock_bytes, deadline=deadline, clock=clock
        )
        importers = (
            _lock_importers(lock_bytes, max_bytes=max_lock_bytes, deadline=deadline, clock=clock)
            if layout == "pnpm"
            else frozenset()
        )
        try:
            root_package = json.loads(
                _tracked_blob(
                    workspace, "package.json", max_bytes=max_lock_bytes, deadline=deadline, clock=clock
                )
            )
        except (TypeError, ValueError) as exc:
            raise _Skip(f"root package.json is not valid JSON: {exc}") from exc
        if not isinstance(root_package, dict):
            raise _Skip("root package.json is not an object")
        manager = root_package.get("packageManager")
        if manager is not None and (not isinstance(manager, str) or not manager.startswith(layout + "@")):
            raise _Skip(f"root package manager is not {layout}")
        identity = _identity_for_head(
            workspace, max_bytes=max_lock_bytes, deadline=deadline, clock=clock
        )
        result["identity"] = dict(sorted(identity.items()))
        if layout == "pnpm":
            roots = _validate_roots(
                workspace,
                workspace,
                found,
                tracked,
                importers,
                lock_bytes,
                max_lock_bytes=max_lock_bytes,
                deadline=deadline,
                clock=clock,
            )
        else:
            roots = _validate_npm_roots(
                workspace,
                found,
                tracked,
                lock_name,
                lock_bytes,
                max_lock_bytes=max_lock_bytes,
                deadline=deadline,
                clock=clock,
            )
        input_root.mkdir(parents=True, exist_ok=False)
        moved = _move_roots(workspace, input_root, roots)
        try:
            entries = _scan_manifest(
                input_root,
                roots,
                max_total_bytes=max_total_bytes,
                max_entries=max_entries,
                deadline=deadline,
                clock=clock,
            )
            manifest = {
                "schema": MANIFEST_SCHEMA,
                "roots": list(roots),
                "identity": dict(sorted(identity.items())),
                "entries": list(entries),
            }
            # The writer and every reader agree on the bytes actually written:
            # compact JSON, checked against the one read bound before sealing.
            encoded = json.dumps(manifest, separators=(",", ":"), ensure_ascii=True) + "\n"
            if len(encoded.encode("ascii")) > DEFAULT_MAX_MANIFEST_BYTES:
                raise _Skip("dependency manifest exceeds its read bound")
            atomic_write_text(input_root / "manifest.json", encoded)
            _seal_input(input_root, entries)
        except BaseException as exc:
            try:
                _restore_roots(workspace, input_root, moved)
            except DependencyIntegrityError as restore_exc:
                raise restore_exc from exc
            _discard_input(input_root)
            raise
        result.update(status="ready", input_dir=str(input_root), roots=list(roots), layout=layout)
        return result
    except _Reject as exc:
        result.update(status="rejected", reason=str(exc))
        return result
    except _Skip as exc:
        result.update(status="skipped", reason=str(exc))
        return result
    except OSError as exc:
        result.update(status="skipped", reason=f"dependency capture failed: {exc}")
        return result


def _open_chain(base: Path, parts: list[str], expected: tuple[tuple[int, int], ...] | None = None) -> int:
    if not _O_DIRECTORY:
        raise DependencyIntegrityError("this platform cannot open directories safely")
    fd = os.open(base, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
    try:
        for index, part in enumerate(parts):
            if not _safe_part(part):
                raise DependencyIntegrityError(f"unsafe dependency path component: {part!r}")
            flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW
            next_fd = os.open(part, flags, dir_fd=fd)
            info = os.fstat(next_fd)
            if expected is not None and index < len(expected):
                if (info.st_dev, info.st_ino) != expected[index]:
                    os.close(next_fd)
                    raise _Changed(f"dependency ancestor identity changed: {part}")
            if not stat.S_ISDIR(info.st_mode):
                os.close(next_fd)
                raise DependencyIntegrityError(f"dependency ancestor is not a directory: {part}")
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _record_chain(worktree: Path, parts: list[str]) -> tuple[tuple[int, int], ...]:
    if not _O_DIRECTORY:
        raise DependencyIntegrityError("this platform cannot open directories safely")
    fd = os.open(worktree, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
    tokens: list[tuple[int, int]] = []
    try:
        for part in parts:
            if not _safe_part(part):
                raise DependencyIntegrityError(f"unsafe dependency path component: {part!r}")
            next_fd = os.open(part, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
            info = os.fstat(next_fd)
            tokens.append((info.st_dev, info.st_ino))
            os.close(fd)
            fd = next_fd
        return tuple(tokens)
    finally:
        os.close(fd)


def _remove_tree_at(parent_fd: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        try:
            os.unlink(name, dir_fd=parent_fd)
        except FileNotFoundError:
            return
        return
    child_fd = os.open(
        name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=parent_fd
    )
    try:
        try:
            os.fchmod(child_fd, 0o700)
        except OSError:
            pass
        for child in os.listdir(child_fd):
            _remove_tree_at(child_fd, child)
    finally:
        os.close(child_fd)
    os.rmdir(name, dir_fd=parent_fd)


def _remove_tree_at_fd(directory_fd: int) -> None:
    """Remove every entry below one already-open directory descriptor."""
    try:
        os.fchmod(directory_fd, 0o700)
    except OSError:
        pass
    for child in os.listdir(directory_fd):
        _remove_tree_at(directory_fd, child)


def _directory_unlinked_and_empty(directory_fd: int) -> bool:
    """Whether an owned directory has no remaining name and no entries.

    Linux reports an unlinked directory with ``st_nlink == 0``.  APFS keeps the
    link count while the descriptor is open, so Darwin's tracked path is used to
    decide whether any name still resolves to this exact directory.
    """
    info = os.fstat(directory_fd)
    if not stat.S_ISDIR(info.st_mode):
        return False
    unlinked = info.st_nlink == 0
    if not unlinked:
        try:
            import fcntl
        except ImportError:
            return False
        getpath = getattr(fcntl, "F_GETPATH", None)
        if getpath is None:
            return False
        try:
            raw = fcntl.fcntl(directory_fd, getpath, b"\0" * 1024)
        except OSError:
            return False
        path = raw.split(b"\0", 1)[0]
        if not path:
            return False
        try:
            current = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            unlinked = True
        except OSError:
            return False
        else:
            unlinked = (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
    if not unlinked:
        return False
    try:
        return not os.listdir(directory_fd)
    except OSError:
        return False


class DependencySession:
    """One fresh private dependency copy around one actual writer call."""

    def __init__(
        self,
        capture: dict[str, object] | None,
        worktree: Path,
        role: str,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.time,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        enabled: bool = True,
    ) -> None:
        self.capture = capture
        self.worktree = Path(worktree).expanduser().resolve()
        self.role = role
        self.deadline = deadline
        self.clock = clock
        self.max_total_bytes = max_total_bytes
        self.max_entries = max_entries
        self.enabled = bool(enabled)
        self._status = "disabled" if not enabled else "skipped"
        self._reason = "" if enabled else "dependency materialization is not enabled for this run"
        self._roots: tuple[str, ...] = ()
        self._entries: tuple[dict[str, object], ...] = ()
        self._installed: list[str] = []
        self._tokens: dict[str, tuple[tuple[int, int], ...]] = {}
        self._root_identities: dict[str, tuple[int, int]] = {}
        self._root_fds: dict[str, int] = {}
        self._identity: dict[str, str] = {}
        self._input_dir: Path | None = None

    def __enter__(self) -> "DependencySession":
        if not self.enabled:
            return self
        if not descriptor_cleanup_available():
            self._status = "skipped"
            self._reason = "descriptor-anchored dependency cleanup is unavailable on this platform"
            return self
        capture = self.capture
        if not isinstance(capture, dict) or capture.get("schema") != CAPTURE_SCHEMA:
            self._status = "skipped"
            self._reason = "no authenticated dependency input was captured"
            return self
        status = capture.get("status")
        if status != "ready":
            self._status = str(status or "skipped")
            self._reason = str(capture.get("reason") or "dependency input is unavailable")
            return self
        try:
            self._install(capture)
        except DependencyIntegrityError:
            raise
        except _Skip as exc:
            self._rollback()
            self._roots = ()
            self._status = "skipped"
            self._reason = str(exc)
        except _Reject as exc:
            self._rollback()
            self._roots = ()
            self._status = "rejected"
            self._reason = str(exc)
        except OSError as exc:
            self._rollback()
            self._roots = ()
            self._status = "skipped"
            self._reason = f"dependency materialization failed: {exc}"
        return self

    def __exit__(self, exc_type: object, exc: BaseException | None, tb: object) -> bool:
        if not self._installed:
            return False
        try:
            self._remove_installed()
        except BaseException as cleanup_exc:
            self._status = "dirty"
            self._reason = f"dependency cleanup was not confirmed: {cleanup_exc}"
            error = DependencyIntegrityError(
                f"dependency_integrity: {self.role} dependency roots were not removed: {cleanup_exc}"
            )
            if exc is not None:
                raise error from exc
            raise error from cleanup_exc
        self._status = "clean"
        self._reason = ""
        return False

    def report(self) -> dict[str, object] | None:
        if not self.enabled:
            return None
        return DependencyReport(self.role, self._status, self._reason, self._roots).as_dict()

    def _install(self, capture: dict[str, object]) -> None:
        if not self.worktree.is_dir() or self.worktree.is_symlink():
            raise _Skip("role checkout is not a real directory")
        input_dir = Path(str(capture.get("input_dir") or ""))
        if not input_dir.is_dir() or input_dir.is_symlink():
            raise _Skip("controller-private dependency input is not available")
        if _is_within(input_dir, self.worktree) or _is_within(self.worktree, input_dir):
            raise _Skip("role checkout overlaps the controller-private dependency input")
        roots = capture.get("roots")
        if not isinstance(roots, list) or not roots or any(
            not isinstance(root, str) or not _safe_relative(root) for root in roots
        ):
            raise _Skip("dependency capture has an invalid root set")
        self._input_dir = input_dir
        self._identity = dict(capture.get("identity") or {}) if isinstance(capture.get("identity"), dict) else {}
        observed = _identity_for_head(
            self.worktree, max_bytes=DEFAULT_MAX_LOCK_BYTES, deadline=self.deadline, clock=self.clock
        )
        if observed != self._identity:
            raise _Skip("candidate manifest/workspace/lock identity changed since capture")
        manifest = self._read_manifest(input_dir)
        if tuple(manifest.get("roots", ())) != tuple(roots):
            raise _Reject("dependency manifest root set disagrees with its capture")
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            raise _Reject("dependency manifest has no entries")
        self._entries = tuple(self._validate_entries(entries, roots))
        total = sum(int(entry.get("size", 0)) for entry in self._entries if entry["kind"] == "file")
        if total > self.max_total_bytes:
            raise _Skip("dependency roots exceed the configured byte cap")
        try:
            free = shutil.disk_usage(self.worktree).free
        except OSError as exc:
            raise _Skip(f"cannot determine free space for dependency copy: {exc}") from exc
        if free < total + _FREE_SPACE_MARGIN:
            raise _Skip("insufficient free space for the dependency copy")
        for root in roots:
            _assert_safe_parents(self.worktree, root)
            if os.path.lexists(self.worktree / root):
                raise _Skip(f"occupied dependency destination: {root}")
        self._roots = tuple(sorted(roots))
        try:
            self._copy_entries(input_dir, self._entries)
            self._validate_links(roots)
        except BaseException:
            self._rollback()
            raise
        self._status = "materialized"
        self._reason = ""

    def _read_manifest(self, input_dir: Path) -> dict[str, object]:
        path = input_dir / "manifest.json"
        try:
            info = _lstat(path)
        except OSError as exc:
            raise _Reject(f"dependency manifest is unavailable: {exc}") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise _Reject("dependency manifest is not a regular file")
        if info.st_size > DEFAULT_MAX_MANIFEST_BYTES:
            raise _Reject("dependency manifest exceeds its read bound")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _Reject(f"dependency manifest is invalid: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("schema") != MANIFEST_SCHEMA:
            raise _Reject("dependency manifest schema is unsupported")
        return payload

    def _validate_entries(
        self, entries: list[object], roots: list[str]
    ) -> list[dict[str, object]]:
        validated: list[dict[str, object]] = []
        seen: set[str] = set()
        for raw in entries:
            if not isinstance(raw, dict):
                raise _Reject("dependency manifest entry is not an object")
            path = raw.get("path")
            kind = raw.get("kind")
            if not isinstance(path, str) or not _safe_relative(path):
                raise _Reject("dependency manifest path is unsafe")
            if path in seen:
                raise _Reject("dependency manifest path is duplicated")
            if not any(path == root or path.startswith(root + "/") for root in roots):
                raise _Reject("dependency manifest path escapes its root")
            seen.add(path)
            entry: dict[str, object] = {"path": path, "kind": kind}
            if kind == "dir":
                mode = raw.get("mode", 0o755)
                if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o7777:
                    raise _Reject("dependency manifest directory mode is invalid")
                entry["mode"] = mode
            elif kind == "file":
                size = raw.get("size")
                mode = raw.get("mode", 0o644)
                digest = raw.get("sha256")
                if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                    raise _Reject("dependency manifest file size is invalid")
                if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o7777:
                    raise _Reject("dependency manifest file mode is invalid")
                if not isinstance(digest, str) or len(digest) != 64:
                    raise _Reject("dependency manifest file digest is invalid")
                entry.update(size=size, mode=mode, sha256=digest)
            elif kind == "link":
                target = raw.get("target")
                if not isinstance(target, str) or not target or os.path.isabs(target):
                    raise _Reject("dependency manifest link target is invalid")
                entry["target"] = target
            else:
                raise _Reject("dependency manifest entry kind is invalid")
            validated.append(entry)
        return validated

    def _copy_entries(self, input_dir: Path, entries: tuple[dict[str, object], ...]) -> None:
        for index, entry in enumerate(entries):
            _check_time(self.deadline, self.clock)
            path = str(entry["path"])
            source = input_dir / "roots" / path
            destination = self.worktree / path
            kind = entry["kind"]
            if index >= self.max_entries:
                raise _Skip("dependency roots exceed the configured entry cap")
            if kind == "dir":
                try:
                    source_info = _lstat(source)
                except OSError as exc:
                    raise _Reject(f"private dependency directory is missing: {path}") from exc
                if not stat.S_ISDIR(source_info.st_mode) or stat.S_ISLNK(source_info.st_mode):
                    raise _Reject(f"private dependency directory is invalid: {path}")
                if os.path.lexists(destination):
                    raise _Skip(f"occupied dependency destination: {path}")
                tokens = (
                    _record_chain(self.worktree, path.split("/")[:-1])
                    if path in self._roots
                    else ()
                )
                os.mkdir(destination, 0o700)
                if path in self._roots:
                    root_fd: int | None = None
                    try:
                        root_fd = os.open(
                            destination, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW
                        )
                        info = os.fstat(root_fd)
                        if not stat.S_ISDIR(info.st_mode):
                            raise _Skip(f"dependency root is not a directory: {path}")
                    except BaseException:
                        if root_fd is not None:
                            os.close(root_fd)
                        try:
                            os.rmdir(destination)
                        except OSError:
                            pass
                        raise
                    self._installed.append(path)
                    self._tokens[path] = tokens
                    self._root_identities[path] = (info.st_dev, info.st_ino)
                    self._root_fds[path] = root_fd
            elif kind == "file":
                self._copy_file(source, destination, entry)
            elif kind == "link":
                if os.path.lexists(destination):
                    raise _Skip(f"occupied dependency destination: {path}")
                os.symlink(str(entry["target"]), destination)
        for entry in sorted(entries, key=lambda item: str(item["path"]), reverse=True):
            path = self.worktree / str(entry["path"])
            if entry["kind"] == "file":
                os.chmod(path, int(entry["mode"]))
            elif entry["kind"] == "dir":
                os.chmod(path, int(entry["mode"]))

    def _copy_file(self, source: Path, destination: Path, entry: dict[str, object]) -> None:
        try:
            info = _lstat(source)
        except OSError as exc:
            raise _Reject(f"private dependency file is missing: {entry['path']}") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise _Reject(f"private dependency file is not regular: {entry['path']}")
        if info.st_size != entry["size"]:
            raise _Reject(f"private dependency file size changed: {entry['path']}")
        if os.path.lexists(destination):
            raise _Skip(f"occupied dependency destination: {entry['path']}")
        digest = hashlib.sha256()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
        fd: int | None = None
        try:
            fd = os.open(destination, flags, 0o600)
            with source.open("rb") as reader, os.fdopen(fd, "wb") as writer:
                fd = None
                while True:
                    _check_time(self.deadline, self.clock)
                    chunk = reader.read(_CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                    writer.write(chunk)
        except OSError as exc:
            if fd is not None:
                os.close(fd)
            try:
                destination.unlink()
            except OSError:
                pass
            raise _Skip(f"cannot copy dependency file {entry['path']}: {exc}") from exc
        if digest.hexdigest() != entry["sha256"]:
            raise _Reject(f"private dependency file digest changed: {entry['path']}")

    def _validate_links(self, roots: list[str]) -> None:
        tracked = _tracked_files(self.worktree, deadline=self.deadline, clock=self.clock)
        tracked_dirs = _tracked_dirs(tracked)
        resolved_roots = tuple((self.worktree / root).resolve() for root in roots)
        for root in roots:
            base = self.worktree / root
            for directory, dirnames, filenames in os.walk(base, followlinks=False):
                _check_time(self.deadline, self.clock)
                for name in (*dirnames, *filenames):
                    path = Path(directory) / name
                    if not path.is_symlink():
                        continue
                    target = os.readlink(path)
                    if os.path.isabs(target):
                        raise _Reject(f"absolute dependency link: {path}")
                    resolved = (path.parent / target).resolve(strict=False)
                    if not _is_within(resolved, self.worktree):
                        raise _Reject(f"dependency link escapes the role checkout: {path}")
                    if any(_is_within(resolved, candidate) for candidate in resolved_roots):
                        if not resolved.exists():
                            raise _Reject(f"broken dependency link: {path}")
                        continue
                    if resolved == self.worktree:
                        continue
                    try:
                        relative = resolved.relative_to(self.worktree).as_posix()
                    except ValueError as exc:
                        raise _Reject(f"dependency link escapes the role checkout: {path}") from exc
                    if relative not in tracked_dirs or not resolved.is_dir():
                        raise _Reject(
                            f"dependency link does not resolve to a tracked workspace directory: {path}"
                        )

    def _rollback(self) -> None:
        try:
            self._remove_installed()
        except BaseException as exc:
            self._status = "dirty"
            self._reason = f"dependency rollback was not confirmed: {exc}"
            raise DependencyIntegrityError(
                f"dependency_integrity: rollback could not remove dependency roots: {exc}"
            ) from exc

    def _remove_installed(self) -> None:
        try:
            for root in sorted(self._installed, key=lambda value: value.count("/"), reverse=True):
                self._remove_root(root)
        finally:
            for relative in tuple(self._root_fds):
                self._close_root_descriptor(relative)
            self._installed.clear()

    def _forget_root(self, relative: str) -> None:
        self._tokens.pop(relative, None)
        self._root_identities.pop(relative, None)
        self._close_root_descriptor(relative)

    def _close_root_descriptor(self, relative: str) -> None:
        fd = self._root_fds.pop(relative, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _remove_root(self, relative: str) -> None:
        parts = relative.split("/")
        expected = self._tokens.get(relative, ())
        root_fd = self._root_fds.get(relative)
        if root_fd is None:
            raise DependencyIntegrityError(
                f"managed dependency root has no owned descriptor: {relative}"
            )
        parent_fd: int | None = None
        try:
            try:
                parent_fd = _open_chain(self.worktree, parts[:-1], expected)
            except FileNotFoundError:
                if _directory_unlinked_and_empty(root_fd):
                    self._forget_root(relative)
                    return
                raise DependencyIntegrityError(
                    f"managed dependency ancestor is missing or renamed: {relative}"
                ) from None
            except _Changed as exc:
                raise DependencyIntegrityError(f"managed dependency ancestor changed: {relative}: {exc}") from exc
            except OSError as exc:
                raise DependencyIntegrityError(
                    f"cannot open dependency ancestor safely: {relative}: {exc}"
                ) from exc
            try:
                child_fd = os.open(
                    parts[-1],
                    os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW,
                    dir_fd=parent_fd,
                )
            except FileNotFoundError:
                if _directory_unlinked_and_empty(root_fd):
                    self._forget_root(relative)
                    return
                raise DependencyIntegrityError(
                    f"managed dependency root is missing or renamed: {relative}"
                ) from None
            except OSError as exc:
                raise DependencyIntegrityError(
                    f"managed dependency root was replaced or cannot be opened: {relative}: {exc}"
                ) from exc
            try:
                opened = os.fstat(child_fd)
                owned = os.fstat(root_fd)
                if not stat.S_ISDIR(opened.st_mode):
                    raise DependencyIntegrityError(
                        f"managed dependency root was replaced by a non-directory: {relative}"
                    )
                if (opened.st_dev, opened.st_ino) != (owned.st_dev, owned.st_ino):
                    raise DependencyIntegrityError(
                        f"managed dependency root identity changed: {relative}"
                    )
                try:
                    _remove_tree_at_fd(child_fd)
                except OSError as exc:
                    raise DependencyIntegrityError(
                        f"managed dependency root could not be removed: {relative}: {exc}"
                    ) from exc
            finally:
                os.close(child_fd)
            try:
                current = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                if _directory_unlinked_and_empty(root_fd):
                    self._forget_root(relative)
                    return
                raise DependencyIntegrityError(
                    f"managed dependency root disappeared during cleanup: {relative}"
                ) from None
            if (current.st_dev, current.st_ino) != (owned.st_dev, owned.st_ino):
                raise DependencyIntegrityError(
                    f"managed dependency root identity changed during cleanup: {relative}"
                )
            try:
                os.rmdir(parts[-1], dir_fd=parent_fd)
            except OSError as exc:
                raise DependencyIntegrityError(
                    f"managed dependency root could not be removed: {relative}: {exc}"
                ) from exc
            self._forget_root(relative)
        finally:
            if parent_fd is not None:
                os.close(parent_fd)
            self._close_root_descriptor(relative)


def dependency_scope_for(
    controller: Any,
    runtime: Any,
    handle: Any,
    *,
    role: str,
    deadline: float | None,
    clock: Callable[[], float],
) -> DependencySession:
    """Build the one scope used by real P0 and both P1 writer paths."""
    del runtime
    args = getattr(controller, "_args", None)
    capture = getattr(args, "dependency_capture", None) if args is not None else None
    enabled = bool(
        args is not None
        and getattr(args, "dependency_materialization", True)
        and getattr(args, "hosted_run_json", False)
        and getattr(args, "workflow", "") == "suite"
        and isinstance(capture, dict)
    )
    cap = getattr(args, "snapshot_max_total_bytes", DEFAULT_MAX_TOTAL_BYTES)
    return DependencySession(
        capture,
        handle.workdir,
        role,
        deadline=deadline,
        clock=clock,
        max_total_bytes=cap,
        enabled=enabled,
    )


def verification_dependency_input(args: Any) -> Path | None:
    """The captured input that public verification checkouts copy, when this run uses one.

    The same opt-in as the writer scope: a hosted suite run whose capture is
    ready and whose dependency materialization was not switched off.
    """
    capture = getattr(args, "dependency_capture", None)
    if not (
        getattr(args, "dependency_materialization", True)
        and getattr(args, "hosted_run_json", False)
        and getattr(args, "workflow", "") == "suite"
        and isinstance(capture, dict)
        and capture.get("schema") == CAPTURE_SCHEMA
        and capture.get("status") == "ready"
        and isinstance(capture.get("input_dir"), str)
        and capture.get("input_dir")
    ):
        return None
    return Path(str(capture["input_dir"]))


# Backwards-compatible name for callers that used the prototype's class.
DependencyScope = DependencySession

__all__ = [
    "CAPTURE_SCHEMA",
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_MAX_LOCK_BYTES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "DependencyIntegrityError",
    "DependencyReport",
    "DependencyScope",
    "DependencySession",
    "MANIFEST_SCHEMA",
    "capture_dependency_input",
    "dependency_scope_for",
    "descriptor_cleanup_available",
    "verification_dependency_input",
]
