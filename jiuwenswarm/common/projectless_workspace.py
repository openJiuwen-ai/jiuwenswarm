"""Resolve the legacy task root for historical artifact downloads."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


_TASKS_DIR_ENV = "JIUWENSWARM_TASKS_DIR"


def get_projectless_tasks_dir() -> Path:
    """Return the task root below the platform's Documents directory.

    ``JIUWENSWARM_TASKS_DIR`` remains the authoritative deployment override.
    Otherwise Windows honors the user's configured Documents known folder,
    Linux honors ``user-dirs.dirs``, and macOS uses ``~/Documents``.
    """
    configured = os.environ.get(_TASKS_DIR_ENV, "").strip()
    base = (
        Path(configured).expanduser()
        if configured
        else _get_documents_dir() / "JiuwenSwarm"
    )
    return base.resolve()


def _get_documents_dir() -> Path:
    if sys.platform == "win32":
        configured = _get_windows_documents_dir()
        if configured is not None:
            return configured
    elif sys.platform.startswith("linux"):
        configured = _get_linux_documents_dir()
        if configured is not None:
            return configured
    return Path.home() / "Documents"


def _get_windows_documents_dir() -> Path | None:
    try:
        import winreg

        key_path = (
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        )
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            raw_value, _ = winreg.QueryValueEx(key, "Personal")
        value = os.path.expandvars(str(raw_value)).strip()
        return Path(value).expanduser() if value else None
    except (ImportError, OSError, TypeError):
        return None


def _get_linux_documents_dir() -> Path | None:
    config_home = Path(
        os.environ.get("XDG_CONFIG_HOME", "").strip() or Path.home() / ".config"
    )
    user_dirs_path = config_home / "user-dirs.dirs"
    try:
        lines = user_dirs_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        match = re.match(r'^\s*XDG_DOCUMENTS_DIR\s*=\s*"(.*)"\s*$', line)
        if match is None:
            continue
        value = match.group(1).replace("$HOME", str(Path.home()))
        value = os.path.expandvars(value).strip()
        return Path(value).expanduser() if value else None
    return None
