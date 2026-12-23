# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Small synchronous file operations used behind the async session store."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def read_value(path: Path, *, offset: int, size: int) -> str:
    with path.open("rb") as stream:
        stream.seek(offset)
        raw = stream.read(size)
    if len(raw) != size:
        raise OSError("PTC store value is shorter than its recorded byte range")
    return raw.decode("utf-8")


def append_bytes(path: Path, payload: bytes, *, truncate_to: int | None = None) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if truncate_to is not None:
            stream.truncate(truncate_to)
        stream.seek(0, os.SEEK_END)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        return stream.tell()


def rollback(path: Path, size: int) -> None:
    with path.open("r+b") as stream:
        stream.truncate(size)
        stream.flush()
        os.fsync(stream.fileno())


def copy_store_for_fork(source: Path, target: Path) -> None:
    """Copy a complete store file so parent and fork can append independently."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


__all__ = ["append_bytes", "copy_store_for_fork", "read_value", "rollback"]
