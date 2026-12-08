# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Server-managed workspace paths."""

from __future__ import annotations

import os
import pwd
from pathlib import Path


def _effective_user_home() -> Path:
    """Return the effective user's home directory without trusting $HOME."""
    try:
        return Path(pwd.getpwuid(os.geteuid()).pw_dir)
    except KeyError:
        return Path.home()


def _jiuwenbox_home() -> Path:
    """Per-process state directory. ``JIUWENBOX_HOME`` isolates worker processes."""
    override = os.environ.get("JIUWENBOX_HOME", "")
    if override.strip():
        return Path(override.strip()).expanduser()
    return _effective_user_home() / ".jiuwenbox"


JIUWENBOX_HOME = _jiuwenbox_home()
SANDBOX_WORKSPACE = JIUWENBOX_HOME / "workspace"
