# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Server-managed workspace paths."""

from __future__ import annotations

import os
import pwd
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path


def _effective_user_home() -> Path:
    """Return the effective user's home directory without trusting $HOME."""
    try:
        return Path(pwd.getpwuid(os.geteuid()).pw_dir)
    except KeyError:
        return Path.home()


def _writable_directory(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(
            path, os.W_OK | os.X_OK, effective_ids=os.access in os.supports_effective_ids,
        )
    except OSError:
        return False


def _fallback_home() -> Path:
    return Path(tempfile.gettempdir()) / f"jiuwenbox-state-{os.geteuid()}"


def resolve_jiuwenbox_home(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the state directory and initialize a private fallback if needed."""
    env = os.environ if env is None else env
    override = env.get("JIUWENBOX_HOME", "").strip()
    if override:
        return Path(override).expanduser()

    try:
        home = _effective_user_home()
    except RuntimeError:
        home = None

    if home is not None:
        candidate = home / ".jiuwenbox"
        try:
            if candidate.exists() or candidate.is_symlink():
                if _writable_directory(candidate):
                    return candidate
            elif _writable_directory(home):
                return candidate
        except OSError:
            pass

    path = _fallback_home()
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    is_private_directory = stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
    if not is_private_directory or info.st_uid != os.geteuid() or not _writable_directory(path):
        raise PermissionError(f"Unsafe JiuwenBox fallback state directory: {path}")
    return path


JIUWENBOX_HOME = resolve_jiuwenbox_home()
SANDBOX_WORKSPACE = JIUWENBOX_HOME / "workspace"
