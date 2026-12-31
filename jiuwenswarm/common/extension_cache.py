# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bounded process-local cache for parsed, local extension metadata only."""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
import time
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from threading import Lock
from typing import Any, Awaitable, Callable, TypeVar

_T = TypeVar("_T")
_MAX_ENTRIES = 512
_MAX_SOURCE_BYTES = 16 * 1024 * 1024
_lock = Lock()
_entries: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()


def _revision(path: Path) -> tuple:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
        raise ValueError("not a small regular file")
    # Check readability even on hits. Windows st_ctime is creation time,
    # so use the file's ChangeTime to catch edits with restored mtime.
    with path.open("rb") as handle:
        current = os.fstat(handle.fileno())
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError("file replaced during lookup")
        change = current.st_ctime_ns
        digest = None
        if os.name == "nt":
            import ctypes
            import msvcrt

            basic = (ctypes.c_int64 * 5)()
            native = ctypes.c_void_p(msvcrt.get_osfhandle(handle.fileno()))
            if not ctypes.windll.kernel32.GetFileInformationByHandleEx(native, 0, basic, ctypes.sizeof(basic)):
                raise OSError("cannot read file change time")
            change = basic[3]
        elif time.time_ns() - change < 2_000_000_000:
            # POSIX filesystems can give two same-length writes the same
            # mtime and ctime. Verify recent writes until that tick is past.
            digest = hashlib.sha256(handle.read(1024 * 1024 + 1)).digest()
    return current.st_dev, current.st_ino, current.st_mtime_ns, change, digest, current.st_size


def _linked(path: Path) -> bool:
    info = path.lstat()
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)


def _key(kind: str, path: Path, scope: tuple) -> tuple | None:
    from jiuwenswarm.common.edition import is_enterprise
    from jiuwenswarm.common.paths import get_profile_data_dir

    if not isinstance(path, Path) or os.getenv("JIUWENSWARM_EXTENSION_CACHE") == "0" or is_enterprise():
        return None
    try:
        root = path.absolute()
        if kind not in {"group", "members"}:
            revision = _revision(root)
            return (kind, get_profile_data_dir(), scope, root, revision, revision[-1])
        if _linked(root):
            return None
        root = root.resolve(strict=True)
        # Templates may refer to instructions and nested member manifests.
        # Never follow links, cache partial trees or index an unbounded package.
        files = []
        size = 0
        directories = [root]
        while directories:
            for child in directories.pop().iterdir():
                if _linked(child):
                    return None
                if child.is_dir():
                    directories.append(child)
                    files.append((child, None))
                else:
                    revision = _revision(child)
                    files.append((child, revision))
                    size += revision[-1]
                if len(files) > 128 or size > 1024 * 1024:
                    return None
        return (kind, get_profile_data_dir(), scope, root, tuple(sorted(files)), size)
    except (OSError, ValueError, RuntimeError):
        return None


def _lookup(key: tuple | None) -> Any:
    if key is None:
        return None
    with _lock:
        entry = _entries.get(key)
        if entry is None:
            return None
        _entries.move_to_end(key)
    try:
        return deepcopy(entry[0])
    except (TypeError, ValueError, RecursionError):
        return None


def _publish(key: tuple, value: Any) -> None:
    if value is None:
        return
    try:
        snapshot = deepcopy(value)
    except (TypeError, ValueError, RecursionError):
        return
    with _lock:
        _entries[key] = (snapshot, key[-1])
        _entries.move_to_end(key)
        while len(_entries) > _MAX_ENTRIES or sum(item[1] for item in _entries.values()) > _MAX_SOURCE_BYTES:
            _entries.popitem(last=False)


def load(kind: str, path: Path, reader: Callable[[Path], _T]) -> _T:
    """Reuse plain parsed data, never assembled agents or live tools."""
    key = _key(kind, path, ())
    cached = _lookup(key)
    if cached is not None:
        return cached
    value = reader(path)
    if key is not None and key == _key(kind, path, ()):
        _publish(key, value)
    return value


async def aload(
    kind: str, path: Path, reader: Callable[[Path], Awaitable[_T]], scope: tuple = (),
) -> _T:
    """Keep filesystem checks off the event loop and Core reads on their owning loop."""
    key = await asyncio.to_thread(_key, kind, path, scope)
    cached = _lookup(key)
    if cached is not None:
        return cached
    value = await reader(path)
    if key is not None and key == await asyncio.to_thread(_key, kind, path, scope):
        _publish(key, value)
    return value
