# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Filesystem-only path adaptation and Windows filesystem-quirk workarounds."""

from __future__ import annotations

import ntpath
import os
import sys
import time
from pathlib import Path


def atomic_replace(src: Path, dst: Path, max_attempts: int = 10) -> None:
    """``os.replace`` retry: a virus scanner or indexer briefly holding the
    destination open raises Windows ``PermissionError`` ([WinError 5]) on an
    otherwise-healthy file; retrying rides out the window instead of failing
    the save outright. ``max_attempts`` is the total attempt count (including
    the first), not a retry count; always tries at least once.
    """
    for attempt in range(max(1, max_attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == max(1, max_attempts) - 1:
                raise
            time.sleep(0.002 * (attempt + 1))


def extended_path(path: str | Path) -> str:
    """Return an absolute Windows extended path, preserving other platforms.

    Use only at filesystem boundaries, after validating untrusted paths. This
    does not resolve symbolic links or change package identities.
    """
    value = os.fspath(path)
    if sys.platform != "win32" or value.startswith(("\\\\?\\", "\\\\.\\")):
        return value
    value = ntpath.abspath(value)
    if value.startswith("\\\\"):
        return ntpath.join("\\\\?\\UNC", value[2:])
    drive, tail = ntpath.splitdrive(value)
    # Join from the extended drive anchor; an ordinary absolute drive drops the prefix.
    return ntpath.join(f"\\\\?\\{drive}", tail)
