# Copyright (c) 2026 Chrys. All rights reserved.
"""Observe prerequisites in Core's isolated check runner before its shell starts.

The runner still owns all command execution, output, timeouts and verdicts.
Core persists the observations in its ordinary candidate-bound check results.

The runner starts every check in the one disposable checkout Core made for the
verification. A derived check is written for the committed candidate, so before
one starts the checkout is returned to that commit and what the previous check
left in it is recorded on that check's result.

A Git checkout of the candidate carries none of the project's installed,
ignored dependencies. When the controller captured them for this Work and the
candidate still has the manifests and lock files they were installed for, the
checkout receives its own copy before the first check (``_hand_over``). A
failed derived check that names a project tool the checkout does not have is
recorded as a missing dependency, not as candidate behavior: a tool named by
its ``.bin`` name, or a file named by its path inside the install location of
a package the project declares, where only an install could have put it. The
same file reached under a directory the shell supplies (``"$PWD/..."``) counts
when the run's own output names the checkout's copy as the one it looked for;
when that output names no copy at all, the witness records the launch as
unconfirmed, and the failure is no evidence about the candidate either.

That copy stays what was captured for every derived check (``_DependencyGuard``):
what one check changed, removed or added under the copied roots is recorded on
its result and put back from the capture before the next derived check starts.
A derived check that cannot get the captured dependencies is not run, and its
result says why. One that failed after changing what an install put in place (a
declared package's files, a ``.bin`` entry) is no evidence about the candidate;
results a tool keeps under the copied roots are put back too, but rewriting them
leaves the check's failure to the candidate.

Before a derived check starts, the shell that runs its command reads the same text
without running it (``-n``). When it refuses the text and the check then fails with
that status and that diagnostic, the result records the refusal as a method
prerequisite (``shell_syntax``): the run stopped before anything it was written to
assert, the same way on every candidate. Whatever the command starts later, and
how that process ends, stays the check's own result.

This file runs as ``python -I`` from Core's verification command: it imports
nothing but the standard library.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import stat
import sys
import tempfile
import time
from pathlib import Path

# Only execution tools supplied by the runtime. A missing candidate executable
# is implementation evidence and must remain eligible for a Worker.
_TOOLS = {"cargo", "rustc", "python3", "node", "npm", "make", "cmake", "chromium", "bash"}
_STRICT = r"(?:set[ \t]+-(?P<flags>[eu]+)[ \t]*;[ \t]*)?"
_FIRST_TOOL = re.compile(_STRICT + r"(?P<tool>[a-z0-9]+)(?=[ \t\n]|$)")
_PIPEFAIL = re.compile(r"set[ \t]+-(?P<flags>[eu]*)o[ \t]+pipefail[ \t]*(?:;|\n|$)")
_TMP = re.compile(r"(?:^|[;\n])[ \t]*(?:env[ \t]+)?TMPDIR=(/tmp/[A-Za-z0-9_./-]+)(?=[ \t])")
# Variables that point Git at another repository, index or work tree.
_GIT_REDIRECTS = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_PREFIX",
    }
)
_RESIDUE_ENTRIES = 20
# Kept equal to dependency_environment (a test compares them): the files whose
# Git blob ids identify what the captured dependencies were installed for, and
# the one read bound of the dependency manifest.
_DEPENDENCY_IDENTITY_NAMES = frozenset(
    {
        "package.json",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "pnpm-workspace.yml",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
    }
)
_DEPENDENCY_MANIFEST_SCHEMA = "long-horizon/dependency-manifest/v1"
_DEPENDENCY_MANIFEST_BYTES = 16 * 1024 * 1024
_HANDOFF_SCHEMA = "long-horizon/dependency-handoff/v1"
_NPM_LOCKS = ("package-lock.json", "npm-shrinkwrap.json")
_PACKAGE_RUNNERS = frozenset({"npm", "pnpm", "yarn"})
_TOKEN = re.compile(r"[A-Za-z0-9@._:+/-]+")
# An npm package name as an install location spells it: ``name`` or ``@scope/name``.
_PACKAGE_NAME = re.compile(r"(?:@[A-Za-z0-9][\w.~-]*/)?[A-Za-z0-9][\w.~-]*")
_CHUNK = 1024 * 1024


def _git(arguments: list[str], root: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if key not in _GIT_REDIRECTS}
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )


def _checkout_git(checkout: dict, *arguments: str) -> subprocess.CompletedProcess:
    """Run Git on the identified checkout only: never rediscovered, never hooked."""
    fixed = ["--git-dir=" + checkout["git_dir"], "--work-tree=" + checkout["root"]]
    return _git([*fixed, "-c", "core.hooksPath=" + os.devnull, *arguments], checkout["root"])


def _checkout_state(checkout: dict) -> tuple[list[str] | None, bool]:
    """Return Git's status lines and whether HEAD is detached at the sealed candidate."""
    status = _checkout_git(checkout, "status", "--porcelain")
    head = _checkout_git(checkout, "rev-parse", "--verify", "HEAD")
    branch = _checkout_git(checkout, "symbolic-ref", "-q", "HEAD")
    detached = head.returncode == 0 and head.stdout.strip() == checkout["candidate"] and branch.returncode == 1
    return (status.stdout.splitlines() if status.returncode == 0 else None), detached


def _link_intact(checkout: dict) -> bool:
    link = os.path.join(checkout["root"], ".git")
    return not os.path.islink(link) and os.path.isfile(link) and Path(link).read_bytes() == checkout["link"]


def _sealed_checkout(candidate: object) -> dict | None:
    """Identify Core's disposable verification checkout; None leaves the directory alone."""
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", candidate):
        return None
    root = os.path.realpath(os.getcwd())
    link = os.path.join(root, ".git")
    # Core adds the checkout as a linked worktree: its .git is a file naming a private directory.
    if os.path.islink(link) or not os.path.isfile(link):
        return None
    found = _git(["rev-parse", "--absolute-git-dir", "--show-toplevel"], root)
    paths = found.stdout.splitlines()
    if found.returncode != 0 or len(paths) != 2 or os.path.realpath(paths[1]) != root:
        return None
    checkout = {"root": root, "git_dir": paths[0], "candidate": candidate, "link": Path(link).read_bytes()}
    # Only a clean, detached checkout of the sealed candidate is ever put back. Whatever
    # appears in it afterwards was written by the commands the runner started there.
    return checkout if _checkout_state(checkout) == ([], True) else None


def _put_back(checkout: dict) -> dict | None:
    """Return the checkout to the committed candidate; describe what a check left in it.

    Tracked files, the index and HEAD go back to the candidate, and untracked files that Git
    does not ignore are removed. Ignored files stay, and no ref is moved.
    """
    intact = _link_intact(checkout)
    entries, detached = _checkout_state(checkout)
    if intact and entries == [] and detached:
        return None
    restored = False
    if intact:
        _checkout_git(checkout, "checkout", "--quiet", "--force", "--detach", checkout["candidate"])
        _checkout_git(checkout, "clean", "-ffd", "--quiet")
        restored = _link_intact(checkout) and _checkout_state(checkout) == ([], True)
    entries = entries or []
    return {
        "entries": [line[:300] for line in entries[:_RESIDUE_ENTRIES]],
        "omitted": max(0, len(entries) - _RESIDUE_ENTRIES),
        "head_moved": not detached,
        "restored": restored,
    }


def _safe_relative(value: object) -> bool:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def _checkout_identity(root: str) -> dict[str, str] | None:
    """Blob ids of the candidate's tracked manifests and lock files, as the capture records them."""
    listed = _git(["ls-tree", "-r", "-z", "HEAD"], root)
    if listed.returncode != 0:
        return None
    identity: dict[str, str] = {}
    for record in listed.stdout.split("\0"):
        if not record:
            continue
        metadata, separator, name = record.partition("\t")
        parts = metadata.split()
        if not separator or len(parts) != 3:
            return None
        if parts[1] == "blob" and name.rsplit("/", 1)[-1] in _DEPENDENCY_IDENTITY_NAMES:
            identity[name] = parts[2]
    return identity


def _read_dependency_manifest(input_dir: Path) -> dict:
    path = input_dir / "manifest.json"
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > _DEPENDENCY_MANIFEST_BYTES:
        raise ValueError("dependency manifest is not a regular file within its read bound")
    manifest = json.loads(path.read_bytes())
    roots, entries, identity = manifest.get("roots"), manifest.get("entries"), manifest.get("identity")
    if (
        manifest.get("schema") != _DEPENDENCY_MANIFEST_SCHEMA
        or not isinstance(roots, list)
        or not roots
        or not all(_safe_relative(root) for root in roots)
        or not isinstance(entries, list)
        or not isinstance(identity, dict)
    ):
        raise ValueError("dependency manifest is malformed")
    for entry in entries:
        path_value = entry.get("path") if isinstance(entry, dict) else None
        if not _safe_relative(path_value) or not any(
            path_value == root or path_value.startswith(root + "/") for root in roots
        ):
            raise ValueError("dependency manifest entry is outside its roots")
        if entry.get("kind") not in ("dir", "file", "link"):
            raise ValueError("dependency manifest entry kind is invalid")
    return manifest


def _copy_dependency_file(source: Path, destination: Path, entry: dict) -> None:
    info = os.lstat(source)
    if not stat.S_ISREG(info.st_mode) or info.st_size != entry.get("size"):
        raise ValueError("captured dependency file changed: " + entry["path"])
    digest = hashlib.sha256()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(destination, flags, 0o600)
    with open(source, "rb") as reader, os.fdopen(descriptor, "wb") as writer:
        while True:
            chunk = reader.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            writer.write(chunk)
    if digest.hexdigest() != entry.get("sha256"):
        raise ValueError("captured dependency file changed: " + entry["path"])


def _remove_copied(root: str, roots: list[str]) -> None:
    for relative in roots:
        target = os.path.join(root, relative)
        if not os.path.lexists(target) or os.path.islink(target):
            continue
        for directory, _dirs, _files in os.walk(target):
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
        shutil.rmtree(target, ignore_errors=True)


def _hand_over(input_dir: Path, root: str, manifest: dict | None = None) -> dict:
    """Give this checkout its own copy of the dependencies captured for the Work.

    Only for a candidate whose tracked manifests and lock files are, blob for
    blob, the ones the dependencies were installed for: a candidate that
    changed them gets nothing, because the installed tools would not be the
    locked ones. Destinations must be free, ignored by the candidate's own
    rules and below real directories. Every file is checked against the
    manifest's size and digest while it is copied; a failure removes what was
    copied. Nothing outside this checkout is written.
    """
    started = time.monotonic()
    summary: dict = {"schema": _HANDOFF_SCHEMA, "status": "skipped", "reason": "", "roots": []}

    def done(status: str, reason: str = "") -> dict:
        summary.update(status=status, reason=reason[:300], seconds=round(time.monotonic() - started, 3))
        return summary

    if manifest is None:
        try:
            manifest = _read_dependency_manifest(input_dir)
        except (OSError, ValueError, AttributeError) as exc:
            return done("skipped", f"captured dependency manifest is unavailable: {exc}")
    roots = list(manifest["roots"])
    summary["roots"] = roots
    if _checkout_identity(root) != manifest["identity"]:
        return done(
            "skipped",
            "the candidate's package manifests or lock files are not the ones the dependencies were installed for",
        )
    for relative in roots:
        parent = root
        for part in relative.split("/")[:-1]:
            parent = os.path.join(parent, part)
            if os.path.islink(parent) or not os.path.isdir(parent):
                return done("skipped", f"dependency destination parent is not a real directory: {relative}")
        if os.path.lexists(os.path.join(root, relative)):
            return done("skipped", f"occupied dependency destination: {relative}")
        # The root does not exist yet: the trailing slash lets a directory-only rule match it.
        if _git(["check-ignore", "-q", "--no-index", "--", relative + "/"], root).returncode != 0:
            return done("skipped", f"dependency root is not ignored by the candidate's rules: {relative}")
    source = input_dir / "roots"
    created: list[str] = []
    files = size = 0
    try:
        for entry in sorted(manifest["entries"], key=lambda item: item["path"]):
            relative = entry["path"]
            destination = os.path.join(root, relative)
            if entry["kind"] == "dir":
                os.mkdir(destination, 0o700)
                if relative in roots:
                    created.append(relative)
            elif entry["kind"] == "file":
                _copy_dependency_file(source / relative, Path(destination), entry)
                files += 1
                size += int(entry["size"])
            else:
                target = entry.get("target")
                if not isinstance(target, str) or not target or os.path.isabs(target):
                    raise ValueError("captured dependency link is invalid: " + relative)
                resolved = os.path.realpath(os.path.join(os.path.dirname(destination), target))
                if os.path.commonpath([resolved, root]) != root:
                    raise ValueError("captured dependency link leaves the checkout: " + relative)
                os.symlink(target, destination)
        for entry in sorted(manifest["entries"], key=lambda item: item["path"], reverse=True):
            mode = entry.get("mode")
            if entry["kind"] == "link" or isinstance(mode, bool) or not isinstance(mode, int):
                continue
            # Directories stay owner-writable so that Core can remove the checkout.
            os.chmod(os.path.join(root, entry["path"]), (mode | 0o700) if entry["kind"] == "dir" else mode)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _remove_copied(root, created)
        return done("skipped", f"dependency copy failed: {exc}")
    summary.update(files=files, bytes=size)
    return done("materialized")


def _project_json(root: str, name: str) -> dict:
    """One of the candidate's own JSON files at the checkout root, within the manifest read bound."""
    path = os.path.join(root, name)
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > _DEPENDENCY_MANIFEST_BYTES:
            return {}
        value = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _entry_state(path: str) -> tuple | None:
    """The lstat identity of one copied entry; None when nothing is there."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return ("unreadable", exc.errno)
    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(path)
        except OSError:
            target = None
        return ("link", info.st_ino, info.st_ctime_ns, target)
    if stat.S_ISDIR(info.st_mode):
        return ("dir", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns, info.st_ctime_ns)
    kind = "file" if stat.S_ISREG(info.st_mode) else "other"
    return (kind, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode))


def _same_entry(before: tuple | None, now: tuple | None) -> bool:
    if before is None or now is None or before[0] != now[0]:
        return before == now
    # A directory is the same directory while its inode and mode are; its times say
    # only that its entries changed, which the listing settles.
    return before[:3] == now[:3] if before[0] == "dir" else before == now


def _remove_tree(path: str) -> None:
    """Remove a real directory inside the checkout; links in it are removed, never followed."""
    os.chmod(path, 0o700)
    for directory, names, _files in os.walk(path):
        for name in names:
            child = os.path.join(directory, name)
            if not os.path.islink(child):
                os.chmod(child, 0o700)
    shutil.rmtree(path)


class _DependencyGuard:
    """Keep one verification's copied dependencies at what the controller captured.

    The identity of every copied entry is taken once, right after ``_hand_over``.
    Changing a file's content or metadata gives it a new ctime, which no ordinary
    write can set back; replacing an entry gives it a new inode; adding or removing
    an entry gives its directory a new mtime. So between checks one lstat per copied
    entry finds what a check changed, and only directories whose times moved are
    listed. Changed and removed entries are copied again from the capture with the
    manifest's size and digest, entries a check added are removed. Nothing is
    followed through a link and nothing outside the copied roots is written. When the
    copy cannot be put back, the guard stops vouching for it and later derived
    checks are not run.
    """

    def __init__(self, input_dir: Path, root: str, manifest: dict) -> None:
        self.source = input_dir / "roots"
        self.root = root
        self.entries = {str(entry["path"]): entry for entry in manifest["entries"]}
        self.children: dict[str, set[str]] = {
            path: set() for path, entry in self.entries.items() if entry["kind"] == "dir"
        }
        for path in self.entries:
            parent, _separator, name = path.rpartition("/")
            if parent in self.children:
                self.children[parent].add(name)
        self.trusted = True
        self.reason = ""
        self.baseline = self._snapshot()
        if any(_entry_state(self._path(path)) is None for path in manifest["roots"]):
            raise ValueError("a copied dependency root is missing")

    def _path(self, relative: str) -> str:
        return os.path.join(self.root, relative)

    def _real_parents(self, relative: str) -> bool:
        """Whether every directory between the checkout and ``relative`` is a real directory."""
        parts = relative.split("/")[:-1]
        current = self.root
        for part in parts:
            current = os.path.join(current, part)
            try:
                if not stat.S_ISDIR(os.lstat(current).st_mode):
                    return False
            except OSError:
                return False
        return True

    def _snapshot(self) -> dict[str, tuple | None]:
        states: dict[str, tuple | None] = {}
        gone: set[str] = set()
        # Sorted: a directory is seen before what is below it, and nothing below a
        # directory that is no longer a real directory is looked up through it.
        for path in sorted(self.entries):
            if path.rpartition("/")[0] in gone:
                states[path] = None
                gone.add(path)
                continue
            state = _entry_state(self._path(path))
            states[path] = state
            if self.entries[path]["kind"] == "dir" and (state is None or state[0] != "dir"):
                gone.add(path)
        return states

    def changes(self) -> dict[str, list[str]] | None:
        """What differs from the captured copy now: changed, removed and added entries."""
        current = self._snapshot()
        changed: list[str] = []
        removed: list[str] = []
        added: list[str] = []
        for path, before in self.baseline.items():
            now = current[path]
            if now is None:
                removed.append(path)
                continue
            if not _same_entry(before, now):
                changed.append(path)
            if self.entries[path]["kind"] == "dir" and now[0] == "dir" and (
                before is None or before[3:] != now[3:] or not _same_entry(before, now)
            ):
                try:
                    names = set(os.listdir(self._path(path)))
                except OSError:
                    if path not in changed:
                        changed.append(path)
                    continue
                added.extend(path + "/" + name for name in sorted(names - self.children[path]))
        if not (changed or removed or added):
            return None
        return {"changed": sorted(changed), "removed": sorted(removed), "added": sorted(added)}

    def restore(self, found: dict[str, list[str]]) -> bool:
        """Put the copy back to the capture; False (and no further checks) when it cannot be."""
        try:
            self._restore(found)
            left = self.changes()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            left, error = {"unrestored": ["?"]}, exc
        else:
            error = None
        if left is not None:
            self.trusted = False
            first = next((paths[0] for paths in left.values() if paths), "?")
            self.reason = f"could not restore {first}" + (f": {error}" if error is not None else "")
            self.reason = self.reason[:300]
            return False
        return True

    def _restore(self, found: dict[str, list[str]]) -> None:
        # A directory a check made inaccessible is opened again first, top-down.
        for path in sorted(self.entries):
            if self.entries[path]["kind"] == "dir" and self._real_parents(path):
                info = os.lstat(self._path(path)) if os.path.lexists(self._path(path)) else None
                if info is not None and stat.S_ISDIR(info.st_mode) and (info.st_mode & 0o700) != 0o700:
                    os.chmod(self._path(path), stat.S_IMODE(info.st_mode) | 0o700)
        found = self.changes() or {"changed": [], "removed": [], "added": []}
        replace = set(found["removed"])
        modes: set[str] = set()
        for path in found["changed"]:
            if self.entries[path]["kind"] != "dir":
                replace.add(path)
                continue
            state = _entry_state(self._path(path))
            if state is not None and state[0] == "dir" and self._real_parents(path):
                modes.add(path)
                continue
            # Not a directory any more: it goes, with everything the capture has below it.
            replace.add(path)
            replace.update(entry for entry in self.entries if entry.startswith(path + "/"))
        for path in sorted(replace | set(found["added"])):
            if not self._real_parents(path):
                continue  # it goes with the ancestor that replaced its directory
            full = self._path(path)
            try:
                info = os.lstat(full)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode):
                _remove_tree(full)
            else:
                os.unlink(full)
        for path in sorted(replace):
            entry = self.entries[path]
            full = self._path(path)
            if not self._real_parents(path):
                raise ValueError("dependency destination parent is not a real directory: " + path)
            if entry["kind"] == "dir":
                os.mkdir(full, 0o700)
            elif entry["kind"] == "file":
                _copy_dependency_file(self.source / path, Path(full), entry)
            else:
                target = entry.get("target")
                if not isinstance(target, str) or not target or os.path.isabs(target):
                    raise ValueError("captured dependency link is invalid: " + path)
                resolved = os.path.realpath(os.path.join(os.path.dirname(full), target))
                if os.path.commonpath([resolved, self.root]) != self.root:
                    raise ValueError("captured dependency link leaves the checkout: " + path)
                os.symlink(target, full)
        for path in sorted(replace | modes, reverse=True):
            entry = self.entries[path]
            mode = entry.get("mode")
            if entry["kind"] == "link" or isinstance(mode, bool) or not isinstance(mode, int):
                continue
            os.chmod(self._path(path), (mode | 0o700) if entry["kind"] == "dir" else mode)
        # What was put back is the new identity of the copy.
        self.baseline = self._snapshot()
        for path, entry in self.entries.items():
            state = self.baseline[path]
            if state is None or state[0] != entry["kind"]:
                raise ValueError("dependency entry was not restored: " + path)
            if entry["kind"] == "file" and state[2] != entry.get("size"):
                raise ValueError("dependency file was not restored: " + path)
            if entry["kind"] == "link" and state[3] != entry.get("target"):
                raise ValueError("dependency link was not restored: " + path)
        touched = {path.rpartition("/")[0] for path in replace | set(found["added"])} | replace
        for path in sorted(touched & set(self.children)):
            if set(os.listdir(self._path(path))) != self.children[path]:
                raise ValueError("dependency directory was not restored: " + path)

    def refusal(self) -> str:
        """The command a derived check runs instead when the copy is no longer the capture."""
        message = (
            "dependency_integrity: the copied project dependencies of this verification are no longer the "
            "captured ones (" + self.reason + "); this check was not run"
        )
        return "printf '%s\\n' " + shlex.quote(message) + " >&2; exit 1"


def _residue_paths(paths: list[str]) -> list[str]:
    return [path[:300] for path in paths[:_RESIDUE_ENTRIES]]


def _declared_tools(root: str, manifest: dict | None) -> frozenset[str]:
    """Executables the project's dependencies provide: captured ``.bin`` entries and npm lock bins."""
    names: set[str] = set()
    for entry in (manifest or {}).get("entries", ()):
        path = entry.get("path", "") if isinstance(entry, dict) else ""
        parent, _separator, name = path.rpartition("/")
        if parent.endswith("node_modules/.bin") and name:
            names.add(name)
    for lock in _NPM_LOCKS:
        packages = _project_json(root, lock).get("packages", {})
        for key, value in packages.items() if isinstance(packages, dict) else ():
            # The project's own executables are what its author has to write.
            bins = value.get("bin") if key and isinstance(value, dict) else None
            if isinstance(bins, dict):
                names.update(name for name in bins if isinstance(name, str))
    return frozenset(names)


def _install_location(path: object) -> bool:
    """A checkout-relative directory where an npm install puts one package (``.../node_modules/[@scope/]name``)."""
    if not _safe_relative(path):
        return False
    parts = path.split("/")
    if "node_modules" not in parts:
        return False
    last = len(parts) - 1 - parts[::-1].index("node_modules")
    return _PACKAGE_NAME.fullmatch("/".join(parts[last + 1 :])) is not None


def _declared_packages(root: str, manifest: dict | None) -> frozenset[str]:
    """Where an install puts the packages the project declares, relative to the checkout.

    The candidate's npm lock files name every install location; its root
    ``package.json`` names the direct dependencies of a project without one; the
    captured manifest names what the original workspace had installed.
    """
    locations: set[str] = set()
    for lock in _NPM_LOCKS:
        document = _project_json(root, lock)
        packages, dependencies = document.get("packages"), document.get("dependencies")
        if isinstance(packages, dict):
            locations.update(key for key in packages if _install_location(key))
        elif isinstance(dependencies, dict):
            # lockfileVersion 1 lists the top level by package name.
            locations.update("node_modules/" + name for name in dependencies if isinstance(name, str))
    package = _project_json(root, "package.json")
    for field in ("dependencies", "devDependencies", "optionalDependencies"):
        names = package.get(field)
        if isinstance(names, dict):
            locations.update("node_modules/" + name for name in names if isinstance(name, str))
    roots = [
        item for item in (manifest or {}).get("roots", ()) if isinstance(item, str) and item.endswith("node_modules")
    ]
    for entry in (manifest or {}).get("entries", ()):
        path = entry.get("path") if isinstance(entry, dict) else None
        if isinstance(path, str) and any(path.startswith(item + "/") for item in roots):
            locations.add(path)
    return frozenset(location for location in locations if _install_location(location))


def _tool_directories(manifest: dict | None) -> tuple[str, ...]:
    """Checkout-relative ``.bin`` directories that can provide a declared tool."""
    directories = {"node_modules/.bin"}
    for relative in (manifest or {}).get("roots", ()):
        if isinstance(relative, str) and relative.rsplit("/", 1)[-1] == "node_modules":
            directories.add(relative + "/.bin")
    return tuple(sorted(directories))


def _installed_entries(paths: list[str], packages: frozenset[str], directories: tuple[str, ...]) -> list[str]:
    """The copied entries among ``paths`` that an install of the project's dependencies put in place.

    A check runs the project's tools from what an install put in place: the files inside
    the install location of a declared package and the ``.bin`` entries that start them.
    Anything else under the copied roots, such as the results a test runner keeps there
    between runs or a package manager's own records, is state the tools write while they
    run. Without a declared package the two cannot be told apart, and every entry counts.
    """
    if not packages:
        return list(paths)
    installed = []
    for path in paths:
        if path in directories or path.rpartition("/")[0] in directories:
            installed.append(path)
            continue
        # The entry itself or one of its directories is an install location.
        location = path
        while location and location not in packages:
            location = location.rpartition("/")[0]
        if location:
            installed.append(path)
    return installed


def _missing_tools(root: str, names: list[str], directories: tuple[str, ...]) -> list[str]:
    """The names no ``.bin`` directory of the checkout provides; a dangling link provides nothing."""
    return [
        name
        for name in names
        if not any(os.path.exists(os.path.join(root, directory, name)) for directory in directories)
    ]


def _command_texts(command: str, root: str) -> list[str]:
    """A command and the text of each package script it runs through a package runner."""
    tokens = _TOKEN.findall(command)
    texts = [command]
    if any(token.rsplit("/", 1)[-1] in _PACKAGE_RUNNERS for token in tokens):
        try:
            scripts = json.loads(Path(root, "package.json").read_bytes()).get("scripts", {})
        except (OSError, ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict):
            texts.extend(scripts[token] for token in tokens if isinstance(scripts.get(token), str))
    return texts


def _named_project_tools(command: str, root: str, declared: frozenset[str]) -> list[str]:
    """Declared tools a command names, directly or through the package script it runs."""
    if not declared:
        return []
    named = {token.rsplit("/", 1)[-1] for text in _command_texts(command, root) for token in _TOKEN.findall(text)}
    return sorted(named & declared)


def _named_dependency_paths(command: str, root: str, packages: frozenset[str]) -> list[str]:
    """Files inside a declared package's install location that a command names by their path.

    Only a path relative to the directory the check starts in counts: one
    written from another directory or through a variable is not resolved.
    """
    found: list[str] = []
    if not packages:
        return found
    for text in _command_texts(command, root):
        for token in _TOKEN.findall(text):
            path = token
            while path.startswith("./"):
                path = path[2:]
            if (
                _safe_relative(path)
                and path not in found
                and any(path == location or path.startswith(location + "/") for location in packages)
            ):
                found.append(path)
    return found


def _respelled_dependency_paths(command: str, root: str, packages: frozenset[str]) -> list[str]:
    """Files inside a declared package's install location that a command reaches after a prefix.

    ``"$PWD/node_modules/pkg/bin/x.js"``, ``"$(pwd)/..."`` or ``"$dir/..."`` name such a
    file under a directory the shell supplies, which the wrapper does not resolve. Each is
    returned relative to the checkout; whether the run looked for it there is read from the
    run's own record (``_launch_record``). A word that names an existing file as it is
    written runs that file and is not returned.
    """
    found: list[str] = []
    if not packages:
        return found
    for text in _command_texts(command, root):
        for token in _TOKEN.findall(text):
            word = token
            while word.startswith("./"):
                word = word[2:]
            if _safe_relative(word) and any(word == item or word.startswith(item + "/") for item in packages):
                # A path from the start directory: ``_named_dependency_paths`` decides it.
                continue
            for start in range(1, len(word)):
                path = word[start:]
                if word[start - 1] != "/" or not _safe_relative(path):
                    continue
                if any(path == item or path.startswith(item + "/") for item in packages):
                    literal = word if word.startswith("/") else os.path.join(root, word)
                    if path not in found and not os.path.exists(literal):
                        found.append(path)
                    break
    return found


# An absolute path a process printed, up to the next blank, quote or bracket; the
# ``:line:column`` of a stack frame and a closing colon are not part of it.
_PRINTED_PATH = re.compile(r"(?<![\w.~@+%-])/[^\s'\"`<>|;,()\[\]{}]+")
_PRINTED_POSITION = re.compile(r"(?::\d+)*:?\Z")


def _launch_record(root: str, path: str, row: dict) -> str | None:
    """What a failed run printed about the checkout-relative dependency file ``path``.

    ``"missing"`` when it names the checkout's own copy, which is not there, and no copy
    that is: the run looked for the program where only an install could have put it.
    ``None`` when it names a copy that exists: the program was there, and it ran.
    ``"unconfirmed"`` when it names no copy, or only copies elsewhere that are not there.
    """
    printed = []
    for stream in ("stdout_tail", "stderr_tail"):
        text = row.get(stream)
        for match in _PRINTED_PATH.finditer(text if isinstance(text, str) else ""):
            copy = os.path.normpath(_PRINTED_POSITION.sub("", match.group(0)))
            if copy.endswith("/" + path):
                printed.append(copy)
    if any(os.path.exists(copy) for copy in printed):
        return None
    own = os.path.realpath(os.path.join(root, path))
    if any(os.path.realpath(copy) == own for copy in printed):
        return "missing"
    return "unconfirmed"


def _uninstalled_programs(root: str, paths: list[str]) -> list[str]:
    """Named dependency files the checkout lacks where only an install could have put them.

    A file the check put in place itself is there now. A path that resolves, through
    an installed link, into the project's own files, or a location the candidate's
    ignore rules do not keep out of its commits, is something the candidate could
    have to deliver: neither is counted.
    """
    missing = []
    for path in paths:
        target = os.path.join(root, path)
        if os.path.exists(target):
            continue
        resolved = os.path.relpath(os.path.realpath(target), root)
        if not _safe_relative(resolved):
            continue
        if _git(["check-ignore", "-q", "--no-index", "--", resolved], root).returncode == 0:
            missing.append(path)
    return missing


def _leading_tool(script, errexit):
    first = _FIRST_TOOL.match(script)
    if not first or first["tool"] not in _TOOLS:
        return None
    # A fallback, pipeline or command substitution may run the product
    # despite a missing tool. Require simple literal arguments and, for a
    # sequence, an unconditional leading errexit prologue.
    tail = re.split(r"([;\n])", script[first.end() :].rstrip(), maxsplit=1)
    if len(tail) > 1 and not errexit and "e" not in (first["flags"] or ""):
        return None
    if not re.fullmatch(r"(?:[ \t]+[-a-zA-Z0-9_./+:=]+)*(?:[ \t]*>/dev/null)?[ \t]*", tail[0]):
        return None
    return first["tool"]


def _observed_shell(command, opened):
    script = command.lstrip()
    # Only literal shell invocations are eligible for an inner-shell probe.
    nested = re.fullmatch(r"(?:exec )?(/bin/bash|bash) (-l?c) '([^']*)'\s*", script, re.S)
    if nested:
        binary, mode, script = nested.groups()
        if binary == "bash" and os.path.realpath(shutil.which(binary) or "") != os.path.realpath("/bin/bash"):
            return command, ()

    probes = []
    strict = _PIPEFAIL.match(script)
    if strict:
        probes.append(("shell_option", "pipefail", "(set -o pipefail) 2>/dev/null"))
    tool = _leading_tool(script[strict.end() :].lstrip() if strict else script, strict and "e" in strict["flags"])
    if tool:
        probes.append(("tool_lookup", tool, "command -v " + tool + " >/dev/null 2>&1"))
    temp = _TMP.search(script.split("<<", 1)[0])
    if temp and ".." not in Path(temp[1]).parts:
        probes.append(("temp_directory", temp[1], "test -d " + shlex.quote(temp[1])))
    if not probes:
        return command, ()
    marker = tempfile.TemporaryFile()
    fd = marker.fileno()
    if fd > 9 and nested is None:
        # Plain POSIX sh guarantees redirection only through descriptor 9.
        # No lookup evidence is preferable to changing the shell semantics.
        marker.close()
        return command, ()
    # The original shell (including its login files) starts exactly once.
    # Only the trusted prologue can write this private descriptor. Close it
    # before the registered command or any candidate code starts.
    # Evaluate reachable prerequisites in execution order, so an unsupported
    # prologue wins over a missing directory used by a later command.
    clauses = [f"! {predicate}; then printf {i} >&{fd};" for i, (_, _, predicate) in enumerate(probes)]
    prefix = "if " + " elif ".join(clauses) + f" fi; exec {fd}>&-; "
    if nested:
        binary, mode, _script = nested.groups()
        wrapped = shlex.join(["exec", binary, mode, prefix + script])
    else:
        wrapped = prefix + script
    opened.append((probes, marker))
    return wrapped, (fd,)


# Reading a command without running it takes the shell no time; this only bounds a stuck process.
_READ_SECONDS = 10


def _read_by(command):
    """The shell that reads ``command`` when the runner starts it, and the text that shell reads.

    Core's runner hands every command to ``/bin/sh -c``. The suite registers a script that
    declares Bash as exactly ``exec <bash> [options] -c <script>``: that line always reads,
    and the script is what Bash reads.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        return "/bin/sh", command
    if (
        len(words) in (4, 5)
        and words[0] == "exec"
        and os.path.isabs(words[1])
        and os.path.basename(words[1]) == "bash"
        and words[-2] == "-c"
        and shlex.join(words) == command
    ):
        return words[1], words[-1]
    return "/bin/sh", command


def _unreadable(command, popen):
    """What the shell that runs ``command`` reports when it only reads it (``-n``) and refuses it.

    Reading executes nothing. ``None`` when the shell reads the text, or when its reading
    could not be observed.
    """
    shell, text = _read_by(command)
    try:
        process = popen(
            [shell, "-n", "-c", text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
    except OSError:
        return None
    try:
        _, stderr = process.communicate(timeout=_READ_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return None
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    if process.returncode == 0 or not lines:
        return None
    return {"shell": shell, "exit_code": process.returncode, "diagnostic": lines[0].strip()}


def _shell_syntax(row, refused):
    """The witness that a failed derived check ended where its shell stopped reading the command.

    It holds when the run ended with the status the same shell gave the same text when it
    only read it, and printed the same diagnostic: the run never reached what the command
    was written to assert, and nothing in the candidate changes that text.
    """
    stderr = row.get("stderr_tail")
    if (
        refused is None
        or row.get("source") != "derived"
        or row.get("status") != "failed"
        or type(row.get("exit_code")) is not int
        or row["exit_code"] != refused["exit_code"]
        or not isinstance(stderr, str)
        or refused["diagnostic"] not in stderr
    ):
        return None
    return {"kind": "shell_syntax", "value": refused["shell"], "diagnostic": refused["diagnostic"][:300]}


def _record_completed_check(payload, manifest, index, observation):
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "pact-runtime/check-results/v1"
        or payload.get("candidate") != manifest["candidate"]
        or payload.get("checks_fingerprint") != manifest["checks_fingerprint"]
    ):
        return index
    rows = payload.get("results")
    if not isinstance(rows, list) or len(rows) != index + 1 or index >= len(manifest["checks"]):
        return index
    row = rows[index]
    registered = manifest["checks"][index]
    identity = ("name", "source", "command", "fingerprint")
    if not isinstance(row, dict) or any(row.get(k) != registered.get(k) for k in identity):
        return index
    code, stderr = row.get("exit_code"), row.get("stderr_tail")
    if (
        observation
        and isinstance(observation[0], dict)
        and row.get("status") == "failed"
        and row["source"] == "derived"
        and type(code) is int
        and isinstance(stderr, str)
    ):
        proof = observation[0]
        kind, value = proof["kind"], proof["value"]
        if (
            (kind == "shell_option" and code == 2 and value in stderr)
            or (kind == "tool_lookup" and code == 127 and value in stderr)
            or (kind == "temp_directory" and "ENOENT" in stderr and "mkdtemp" in stderr and value + "/" in stderr)
        ):
            row["method_prerequisite"] = proof
    # Core may publish a null exit code without launching a child (e.g. a
    # changed definition). Always advance this *slot*, even on duplicate commands.
    return index + 1


def run_observed(runner: Path, manifest_path: Path, manifest_digest: str, dependency_input: Path | None = None):
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_digest:
        raise SystemExit("check_manifest_changed")
    manifest = json.loads(raw)
    checks = manifest["checks"]
    index = 0
    observation = []
    checkout = None
    if any(check.get("source") == "derived" for check in checks[1:]):
        try:
            checkout = _sealed_checkout(manifest.get("candidate"))
        except (OSError, subprocess.SubprocessError):
            checkout = None
    root = os.path.realpath(os.getcwd())
    handoff = None
    dependencies = None
    derived = any(check.get("source") == "derived" for check in checks)
    guard = None
    if derived and dependency_input is not None:
        try:
            dependencies = _read_dependency_manifest(dependency_input)
        except (OSError, ValueError, AttributeError):
            dependencies = None
        try:
            handoff = _hand_over(dependency_input, root, dependencies)
        except (OSError, subprocess.SubprocessError) as exc:
            handoff = {"schema": _HANDOFF_SCHEMA, "status": "skipped", "reason": str(exc)[:300], "roots": []}
        if handoff.get("status") == "materialized" and dependencies is not None:
            try:
                guard = _DependencyGuard(dependency_input, root, dependencies)
                handoff["watched"] = True
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Without its identity the copy cannot be vouched for between checks.
                guard = None
                handoff.update(watched=False, reason=f"copied dependencies cannot be watched: {exc}"[:300])
    try:
        declared = _declared_tools(root, dependencies) if derived else frozenset()
        packages = _declared_packages(root, dependencies) if derived else frozenset()
    except (OSError, ValueError):
        declared = packages = frozenset()
    tool_directories = _tool_directories(dependencies)
    # What a derived check names of the project's dependencies that its checkout does not
    # have when it starts: tools by their ``.bin`` name, files by their path from the start
    # directory, and files reached through a directory the shell supplies.
    absent: dict[int, tuple[list[str], list[str], list[str]]] = {}
    # Derived checks that were not run because the copied dependencies were not the capture,
    # and what was put back right before a derived check started.
    refused: dict[int, str] = {}
    at_start: dict[int, dict] = {}
    # Derived checks whose command the shell that runs it refused to read.
    unreadable: dict[int, dict] = {}

    def guarded(found: dict[str, list[str]]) -> dict:
        started = time.monotonic()
        restored = guard.restore(found)
        listed = [path for paths in found.values() for path in paths]
        return {
            "changed": _residue_paths(found["changed"]),
            "removed": _residue_paths(found["removed"]),
            "added": _residue_paths(found["added"]),
            "omitted": max(0, len(listed) - sum(min(len(paths), _RESIDUE_ENTRIES) for paths in found.values())),
            "restored": restored,
            "seconds": round(time.monotonic() - started, 3),
        }
    original_dumps = json.dumps
    original_popen = subprocess.Popen

    def finish_occurrence(occurrence):
        if occurrence and isinstance(occurrence[0], tuple):
            probes, marker = occurrence.pop()
            with marker:
                try:
                    marker.seek(0)
                    observed = marker.read(2)
                except OSError:
                    return
                for i, (kind, value, _) in enumerate(probes):
                    if observed == str(i).encode("ascii"):
                        occurrence.append({"kind": kind, "value": value})
                        break

    class ObservedPopen(original_popen):
        def __init__(self, args, *extra, **kwargs):
            nonlocal observation
            self._prerequisite_observation = []
            if (
                isinstance(args, str)
                and index < len(checks)
                and checks[index]["source"] == "derived"
                and checks[index]["command"] == args
                and kwargs.get("shell") is True
                and not extra
                and not any(kwargs.get(k) is not None for k in ("cwd", "env", "executable"))
                and not kwargs.get("pass_fds")
                and os.name == "posix"
            ):
                observation = self._prerequisite_observation
                if guard is not None and guard.trusted:
                    # Whatever changed the copy since the last check ended (a process
                    # left running, a supplied command) is put back before this one.
                    try:
                        found = guard.changes()
                    except OSError as exc:
                        guard.trusted, guard.reason, found = False, f"cannot inspect the copy: {exc}"[:300], None
                    if found is not None:
                        at_start[index] = guarded(found)
                if guard is not None and not guard.trusted:
                    refused[index] = guard.reason
                    args, descriptors = guard.refusal(), ()
                else:
                    try:
                        absent[index] = (
                            _missing_tools(root, _named_project_tools(args, root, declared), tool_directories),
                            [
                                path
                                for path in _named_dependency_paths(args, root, packages)
                                if not os.path.exists(os.path.join(root, path))
                            ],
                            [
                                path
                                for path in _respelled_dependency_paths(args, root, packages)
                                if not os.path.exists(os.path.join(root, path))
                            ],
                        )
                    except OSError:
                        absent[index] = ([], [], [])
                    found = _unreadable(args, original_popen)
                    if found is not None:
                        unreadable[index] = found
                    try:
                        args, descriptors = _observed_shell(args, observation)
                    except OSError:
                        descriptors = ()
                if descriptors:
                    kwargs["pass_fds"] = descriptors
            super().__init__(args, *extra, **kwargs)

        def wait(self, *args, **kwargs):
            result = super().wait(*args, **kwargs)
            finish_occurrence(self._prerequisite_observation)
            return result

    def append_observation(payload, *args, **kwargs):
        # Both pinned runners publish the completed row before starting the
        # next one. Preserve their streamed output and their atomic write,
        # including when the collection subsequently times out.
        nonlocal index, observation, checkout
        following = _record_completed_check(payload, manifest, index, observation)
        if following != index:
            row = payload["results"][index]
            if row.get("source") == "derived":
                if "method_prerequisite" not in row:
                    # A command its shell cannot read fails the same way on every candidate.
                    unread = _shell_syntax(row, unreadable.get(index))
                    if unread is not None:
                        row["method_prerequisite"] = unread
                if handoff is not None:
                    row["dependency_handoff"] = handoff
                missing: list[str] = []
                unconfirmed: list[str] = []
                names, paths, respelled = absent.get(index) or ([], [], [])
                if (
                    row.get("status") == "failed"
                    and type(row.get("exit_code")) is int
                    and (names or paths or respelled)
                ):
                    # Only a tool still missing now that the check ended: one the
                    # check put in place itself was there for it to run.
                    try:
                        missing = _missing_tools(root, names, tool_directories) + _uninstalled_programs(root, paths)
                        for path in _uninstalled_programs(root, [item for item in respelled if item not in missing]):
                            # Where the shell sent the run is what the run printed.
                            launch = _launch_record(root, path, row)
                            if launch == "missing":
                                missing.append(path)
                            elif launch == "unconfirmed":
                                unconfirmed.append(path)
                    except (OSError, subprocess.SubprocessError):
                        missing, unconfirmed = [], []
                if missing:
                    # The check names a tool the project's dependencies provide and
                    # this checkout lacks: what failed is the environment.
                    row["dependency_prerequisite"] = {
                        "kind": "project_tool",
                        "value": missing[0],
                        "tools": missing,
                        "handoff": (handoff or {}).get("status", "not_captured"),
                    }
                elif unconfirmed:
                    # The check names such a program, the checkout lacks it, and the run's
                    # record names neither the checkout's copy nor a copy that ran: whether
                    # the tool started is undecided, so the failure is no evidence about the
                    # candidate either.
                    row["dependency_prerequisite"] = {
                        "kind": "project_tool",
                        "value": unconfirmed[0],
                        "tools": unconfirmed,
                        "handoff": (handoff or {}).get("status", "not_captured"),
                        "launch": "unconfirmed",
                    }
                if index in at_start:
                    row["dependency_restored_before_start"] = at_start[index]
                if index in refused:
                    row["dependency_prerequisite"] = {
                        "kind": "dependency_integrity",
                        "value": "not run",
                        "reason": refused[index],
                        "restored": False,
                    }
            if guard is not None and guard.trusted and (
                row.get("source") == "derived"
                or (following < len(checks) and checks[following].get("source") == "derived")
            ):
                # What this check left in the copied dependencies, put back before the
                # next derived check. A supplied command keeps its own sequence: it is
                # looked at only where the derived checks begin.
                try:
                    found = guard.changes()
                except OSError as exc:
                    guard.trusted, guard.reason, found = False, f"cannot inspect the copy: {exc}"[:300], None
                if found is not None:
                    left_behind = guarded(found)
                    row["dependency_residue"] = left_behind
                    # What the run changed of an install (a package's files, a .bin entry)
                    # can have changed the tools it ran; results a tool rewrote elsewhere
                    # under the copied roots are put back like any entry but do not decide
                    # the row.
                    installed = _installed_entries(found["changed"] + found["removed"], packages, tool_directories)
                    if (
                        row.get("source") == "derived"
                        and row.get("status") == "failed"
                        and type(row.get("exit_code")) is int
                        and "dependency_prerequisite" not in row
                        and installed
                    ):
                        # It failed on dependencies it had changed itself: that says
                        # nothing about the candidate.
                        row["dependency_prerequisite"] = {
                            "kind": "dependency_integrity",
                            "value": installed[0][:300],
                            "reason": "the check changed the captured dependencies while it ran",
                            "restored": left_behind["restored"],
                        }
            # Supplied commands are the task owner's own sequence and keep sharing the
            # checkout. A derived check gets the committed candidate, before the runner
            # reads its pinned definition files.
            if checkout is not None and following < len(checks) and checks[following].get("source") == "derived":
                try:
                    left = _put_back(checkout)
                except (OSError, subprocess.SubprocessError):
                    left = {"entries": [], "omitted": 0, "head_moved": False, "restored": False}
                if left is not None:
                    payload["results"][index]["checkout_residue"] = left
                    if not left["restored"]:
                        # The checkout is no longer one this wrapper can vouch for.
                        checkout = None
            observation = []
            index = following
        return original_dumps(payload, *args, **kwargs)

    sys.argv = [str(runner), str(manifest_path), manifest_digest]
    try:
        subprocess.Popen = ObservedPopen
        json.dumps = append_observation
        runpy.run_path(str(runner), run_name="__main__")
    finally:
        subprocess.Popen = original_popen
        json.dumps = original_dumps
        finish_occurrence(observation)


def observed_command(config, installed_runner, dependency_input: Path | None = None):
    """Wrap only the exact Core-generated manifest invocation.

    ``dependency_input`` is the controller-private dependency input captured
    for this Work; the wrapper hands a copy of it to the verification checkout.
    """
    manifest_path = config.plan_file.with_suffix(".checks.json")
    if os.name != "posix" or not config.verify_command or not manifest_path.is_file():
        return config.verify_command
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    expected = [sys.executable, "-I", str(installed_runner), str(manifest_path), digest]
    if config.verify_command != shlex.join(expected):
        return config.verify_command
    handed = [str(Path(dependency_input))] if dependency_input is not None else []
    return shlex.join([*expected[:2], str(Path(__file__).resolve()), *expected[2:], *handed])


if __name__ == "__main__":
    run_observed(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        sys.argv[3],
        Path(sys.argv[4]) if len(sys.argv) > 4 else None,
    )
