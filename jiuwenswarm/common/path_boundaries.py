# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Canonical path boundaries shared by project registration and file previews."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath

from agent_gateway.common.work_mode import SUPPORTED_WORK_MODES

from jiuwenswarm.common.paths import (
    get_agent_root_dir,
    get_market_apps_dir,
    get_user_workspace_dir,
)


def path_contains(root: Path, target: Path) -> bool:
    """Return whether a canonical target equals root or is one of its children."""
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _default_project_roots() -> list[Path]:
    """Return the roots that hold the projects created from a name only.

    ``project_store.resolve_default_project_dir`` generates those under
    ``<agent root>/workspace/<work_mode>/<name>``.
    """
    workspace = get_agent_root_dir().expanduser()
    roots: list[Path] = []
    for work_mode in sorted(SUPPORTED_WORK_MODES):
        try:
            roots.append((workspace / "workspace" / work_mode).resolve(strict=False))
        except (OSError, RuntimeError, ValueError):
            continue
    return roots


def _system_protected_roots() -> list[Path]:
    """Return OS-owned trees that must never become a project root.

    Extracted so tests can point the system trees at a temporary layout that
    mirrors deployments where the data directory lives under one of them, for
    example a root account's ``/root`` home on servers and CI runners.
    """
    roots: list[Path] = []
    for variable in ("SystemRoot", "WINDIR", "ProgramData", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(variable, "").strip()
        if value:
            roots.append(Path(value))
    if os.name != "nt":
        for item in (
            "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc",
            "/root", "/run", "/sbin", "/sys", "/usr", "/var",
        ):
            roots.append(Path(item))
    else:
        roots.append(Path("C:/Windows"))
    return roots


def _strict_descendant_root(roots: Iterable[Path], resolved: Path) -> Path | None:
    """Return the first root that strictly contains *resolved*, if any."""
    for root in roots:
        canonical = root.expanduser().resolve(strict=False)
        if resolved != canonical and path_contains(canonical, resolved):
            return canonical
    return None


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
    #
    # Projects created from a name only are generated under
    # <agent workspace>/<work_mode>/<name>, inside the same data directory.
    # Allow each of those project directories the same way, but not the mode
    # roots (every blank project at once), the agent workspace that holds
    # skills, memory and extensions, or any other sibling state.
    market_apps_root = get_market_apps_dir().expanduser().resolve(strict=False)
    managed_root = _strict_descendant_root(
        (market_apps_root, *_default_project_roots()), resolved
    )

    if managed_root is None:
        try:
            data_root = get_user_workspace_dir().expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            data_root = None
        if data_root is not None and path_contains(data_root, resolved):
            raise ValueError("project_dir must not be a home, system, credential, or application data directory")

    for root in _system_protected_roots():
        try:
            protected_root = root.expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if managed_root is not None and path_contains(protected_root, managed_root):
            # The data directory itself can sit inside a system tree, for
            # example a root account's /root home on servers and CI runners.
            # resolved is a strict descendant of a managed project root, and
            # that root is a fixed subtree of the data directory, so nothing
            # beyond the managed subtree is exposed.
            continue
        if path_contains(protected_root, resolved) and not path_contains(home, resolved):
            # The current account's own home subtree stays registrable: only
            # the home directory itself is account-wide (rejected above), and
            # credential directories inside it keep their dedicated checks.
            # This keeps a root account's home usable even though it sits
            # inside a hardcoded system tree (/root on Linux, /var/root on
            # macOS), while another account's home inside such a tree stays
            # protected because it is not this account's home.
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
    # Such a root already sits inside the data directory (usually inside the
    # account home too), so only the path below it tells what the project holds.
    parts_to_check = resolved.relative_to(managed_root).parts if managed_root is not None else resolved.parts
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
