# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared file rules for source checkouts, installed packages and release builds.

Build tools load this module with runpy, without importing the application.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

_IGNORED = frozenset({".env", ".git", ".pytest_cache", ".venv", "__pycache__", "node_modules"})


def _check_link(info: os.stat_result) -> None:
    junction = os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    if stat.S_ISLNK(info.st_mode) or junction:
        raise ValueError("redirected built-in entry")


def check_source(path: Path) -> None:
    """Reject links before opening a package or its outer manifest."""
    _check_link(path.lstat())


def is_source_dir(path: Path) -> bool:
    """Only direct children of the shipped root represent source packages."""
    return not path.name.startswith(".") and path.name not in _IGNORED and path.is_dir()


def package_files(root: Path, *, source: bool) -> Iterator[tuple[Path, os.stat_result]]:
    """Check links and enumerate files in one walk, without following junctions."""
    check_source(root)
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                _check_link(info)
                if source:
                    name = entry.name
                    if name in _IGNORED or name.startswith(".env.") or name.endswith((".pyc", ".pyo")):
                        continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode):
                    if path.suffix == ".pyc" and "__pycache__" in path.parts:
                        continue
                    yield path, info
                else:
                    raise ValueError("unexpected built-in file type")


def directory_digest(root: Path) -> str:
    """Hash relative names and file contents, independent of checkout paths and timestamps."""
    digest = hashlib.sha256()
    names = sorted(path.relative_to(root).as_posix() for path, _ in package_files(root, source=True))
    for name in names:
        digest.update(name.encode("utf-8") + b"\0")
        with (root / name).open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def copy_source(root: Path, destination: Path) -> None:
    """Copy exactly the files covered by the directory digest."""
    destination.mkdir(parents=True)
    for path, _ in package_files(root, source=True):
        target = destination / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def read_build_digests(directory: Path) -> dict[str, str]:
    """A checkout or an older release may have no usable precomputed digests."""
    try:
        metadata = json.loads((directory.parent / "build-metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    digests = metadata.get("builtin_extensions") if isinstance(metadata, dict) else None
    if not isinstance(digests, dict):
        return {}
    return {
        name: digest for name, digest in digests.items()
        if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
    }
