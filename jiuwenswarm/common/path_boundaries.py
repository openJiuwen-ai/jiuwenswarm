# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Canonical path boundaries shared by project registration and file previews."""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

from jiuwenswarm.common.paths import get_market_apps_dir, get_user_workspace_dir


def path_contains(root: Path, target: Path) -> bool:
    """Return whether a canonical target equals root or is one of its children."""
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _wide_roots(home: Path) -> list[Path]:
    """Return roots whose direct children are account or application trees."""
    roots: list[Path] = []
    if home.parent != home and home.parent.name.lower() == "users":
        roots.append(home.parent)
    if os.name == "nt":
        roots.append(Path(f"{os.environ.get('SystemDrive', 'C:')}/Users"))
    else:
        roots.extend(Path(item) for item in ("/home", "/opt", "/srv", "/mnt", "/media"))
    return roots


def resolve_project_dir(project_dir: str | Path) -> Path:
    """Resolve and validate a directory before it becomes a file authorization root.

    Projects are user-owned working directories, not a way to expose an entire
    account, operating-system tree, credentials, or JiuwenSwarm's own state.
    """
    raw = str(project_dir or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("project_dir must be a non-empty absolute path")
    windows_path = PureWindowsPath(raw)
    if windows_path.is_absolute() and not windows_path.drive:
        raise ValueError("project_dir must not be a UNC share root")
    if windows_path.is_absolute() and windows_path.parent == windows_path:
        raise ValueError("project_dir must not be a filesystem root")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("project_dir must be an absolute path")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("project_dir must be an existing directory") from exc
    if not resolved.is_dir():
        raise ValueError("project_dir must be an existing directory")
    if resolved == resolved.parent:
        raise ValueError("project_dir must not be a filesystem root")

    home = Path.home().expanduser().resolve(strict=False)
    # Only the home directory itself is an account-wide root. Projects inside
    # the home directory are the normal case and must stay registrable, so
    # children of the home directory are not rejected here.
    if resolved == home:
        raise ValueError("project_dir must not be a home, system, credential, or application data directory")

    # Installed market apps live under <profile>/apps/<app_dir>. Allow those
    # per-app subdirectories as project roots without exposing the apps root
    # itself or any sibling state inside the workspace data directory.
    market_apps_root = get_market_apps_dir().expanduser().resolve(strict=False)
    is_market_app_dir = resolved != market_apps_root and path_contains(market_apps_root, resolved)

    protected: list[Path] = []
    if not is_market_app_dir:
        protected.append(get_user_workspace_dir())
    for variable in ("SystemRoot", "WINDIR", "ProgramData", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(variable, "").strip()
        if value:
            protected.append(Path(value))
    if os.name != "nt":
        for item in (
            "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc",
            "/root", "/run", "/sbin", "/sys", "/usr", "/var",
        ):
            protected.append(Path(item))
    else:
        protected.append(Path("C:/Windows"))

    for root in protected:
        try:
            protected_root = root.expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if path_contains(protected_root, resolved):
            raise ValueError("project_dir must not be a home, system, credential, or application data directory")

    # Wide roots host one subtree per account or per installed application.
    # Reject the root itself and its direct children (a whole account home or
    # application tree) while keeping deeper project directories registrable.
    for root in _wide_roots(home):
        try:
            wide_root = root.expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved == wide_root or resolved.parent == wide_root:
            raise ValueError("project_dir must not be a home, system, credential, or application data directory")

    # A project may legitimately contain code or .git metadata, but credentials
    # and unrelated account-wide state must never become a readable project root.
    sensitive_names = {".aws", ".config", ".gnupg", ".jiuwenswarm", ".kube", ".ssh"}
    parts_to_check = resolved.relative_to(market_apps_root).parts if is_market_app_dir else resolved.parts
    if any(part.lower() in sensitive_names for part in parts_to_check):
        raise ValueError("project_dir must not contain a credential directory")
    for root in (Path.home(), get_user_workspace_dir()):
        home = root.expanduser().resolve(strict=False)
        for name in (".aws", ".config", ".gnupg", ".ssh"):
            if path_contains((home / name).resolve(strict=False), resolved):
                raise ValueError("project_dir must not contain a credential directory")
    from jiuwenswarm.common.paths import get_extensions_dir

    if path_contains(get_extensions_dir().resolve(strict=False), resolved):
        raise ValueError("project_dir must not contain the managed Rail extension directory")
    return resolved


def is_allowed_project_dir(project_dir: str | Path) -> bool:
    """Validate persisted project roots without raising during request handling."""
    try:
        resolve_project_dir(project_dir)
        return True
    except ValueError:
        return False
