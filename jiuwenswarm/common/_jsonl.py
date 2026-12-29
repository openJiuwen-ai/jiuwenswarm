# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JSONL rotation primitives without workspace or application logging setup."""

from __future__ import annotations

import os
import time
from _thread import LockType
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import IO

_LOG_FILE_MAX_BYTES = 20 * 1024 * 1024
_LOG_FILE_BACKUP_COUNT = 20


@contextmanager
def _jsonl_write_lock(
    path: Path,
    *,
    thread_lock: LockType,
    opener: Callable[[str, int], int] | None = None,
    timeout: float | None = None,
) -> Iterator[IO]:
    """Keep a stable sidecar locked across size checks, rotation and append."""
    import portalocker

    start = time.monotonic()
    if not thread_lock.acquire(timeout=-1 if timeout is None else timeout):
        raise TimeoutError("jsonl_thread_lock")
    try:
        remaining = 1.0 if timeout is None else max(0.0, timeout - (time.monotonic() - start))
        with portalocker.Lock(
            str(path) + ".lock", mode="a", timeout=remaining, check_interval=0.025, opener=opener,
        ) as lock_file:
            yield lock_file
    except portalocker.exceptions.LockException as exc:
        if timeout is None:
            raise
        raise TimeoutError("jsonl_file_lock") from exc
    finally:
        thread_lock.release()


def _jsonl_needs_rotation(size: int, added_bytes: int, max_bytes: int, backup_count: int) -> bool:
    return size > 0 and max_bytes > 0 and backup_count > 0 and size + added_bytes > max_bytes


def _rotate_jsonl(path: Path, backup_count: int) -> None:
    """Move numbered backups without opening the caller's next output file."""
    # FileHandler normalizes ".." lexically, which can cross a directory symlink.
    # Resolve only the parent and never dereference the log entry itself.
    target = path.parent.resolve(strict=True) / path.name if os.pardir in path.parts else path
    handler = RotatingFileHandler(target, backupCount=backup_count, delay=True, encoding="utf-8")
    try:
        if not Path(handler.baseFilename).parent.samefile(path.parent):
            raise PermissionError("jsonl_rotation_directory_changed")
        handler.doRollover()
    finally:
        handler.close()
