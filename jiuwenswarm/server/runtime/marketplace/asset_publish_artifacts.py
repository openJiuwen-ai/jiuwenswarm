# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Tenant-owned enterprise Skill packages, independent of session uploads."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

from jiuwenswarm.common.paths import get_agent_workspace_dir
from jiuwenswarm.common.safe_archive import _is_link
from jiuwenswarm.enterprise.capabilities.workspace.zones import PUBLISH_UPLOADS
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key

from .asset_package_builder import PreparedPackage, build_asset_package
from .asset_publish_store import PublishStoreError


def check_tenant(key: str) -> None:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) or key == build_tenant_key():
        raise PublishStoreError("AUTH_REQUIRED")


def _reject_links(*paths: Path) -> None:
    for path in paths:
        try:
            if _is_link(path):
                raise PublishStoreError("artifact_changed")
        except FileNotFoundError:
            # First prepare may create the directory. Cleanup is idempotent.
            continue


def package_root(tenant_key: str) -> Path:
    check_tenant(tenant_key)
    workspace = get_agent_workspace_dir(tenant_key)
    root = workspace / PUBLISH_UPLOADS
    _reject_links(root.parent, root)
    return root


def artifact_path(tenant_key: str, draft_id: str, relative: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", draft_id) or relative != f"{draft_id}/artifact.zip":
        raise PublishStoreError("invalid_artifact")
    root = package_root(tenant_key)
    path = root / relative
    _reject_links(path.parent, path)
    return path


def _shared_group(directory: Path) -> int | None:
    if os.name != "posix":
        return None
    info = directory.lstat()
    # A group-only directory opts in even without SGID. An ordinary 0775
    # workspace or a world-writable directory is not a sharing policy.
    mode = stat.S_IMODE(info.st_mode)
    if not stat.S_ISDIR(info.st_mode) or mode not in (0o770, 0o2770, 0o2775):
        return None
    if info.st_gid != os.getegid() and info.st_gid not in os.getgroups():
        raise PublishStoreError("artifact_unavailable")
    return info.st_gid


def _set_permissions(path: Path, mode: int, gid: int | None, *, created: bool = True) -> None:
    """Set permissions on the opened inode. Only change the group of new objects."""
    if os.name != "posix":
        return
    is_directory = bool(mode & stat.S_IXUSR)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if is_directory:
        flags |= os.O_DIRECTORY
    fd = os.open(path, flags, mode=0o600)
    try:
        info = os.fstat(fd)
        if not is_directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise PublishStoreError("artifact_unavailable")
        if gid is not None and info.st_gid != gid:
            if not created:
                raise PublishStoreError("artifact_unavailable")
            os.fchown(fd, -1, gid)
        os.fchmod(fd, mode)
        actual = os.fstat(fd)
        if stat.S_IMODE(actual.st_mode) != mode or (gid is not None and actual.st_gid != gid):
            raise PublishStoreError("artifact_unavailable")
    finally:
        os.close(fd)


def _ensure_directory(path: Path, private_mode: int) -> None:
    gid = None if path.exists() else _shared_group(path.parent)
    try:
        path.mkdir(mode=0o700 if gid is not None else private_mode)
    except FileExistsError:
        if _is_link(path) or not path.is_dir():
            raise PublishStoreError("artifact_unavailable") from None
    else:
        if gid is not None:
            try:
                _set_permissions(path, 0o2770, gid)
            except BaseException:
                path.rmdir()
                raise


def build_skill_artifact(source: Path, identity, metadata: dict, root: Path) -> PreparedPackage:
    """Keep the builder's temporary snapshot private, even with a shared GID."""
    _ensure_directory(root.parent, 0o755)
    _ensure_directory(root, 0o700)
    gid = _shared_group(root)
    if gid is not None:
        info = root.lstat()
        # A different group member cannot chmod the root. Explicitly assign
        # the trusted GID to our own children in either case.
        if info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) != 0o2770:
            _set_permissions(root, 0o2770, gid, created=False)
    directory = root / uuid.uuid4().hex
    directory.mkdir(mode=0o700)
    try:
        # Strip inherited SGID before mkdtemp so even the staging directory
        # stays 0700. Share the draft only after the ZIP has been verified.
        _set_permissions(directory, 0o700, gid)
        package = build_asset_package(source, identity, metadata, directory)
        archive = directory / "artifact.zip"
        package.artifact_path.rename(archive)
        package.artifact_path.parent.rmdir()
        _set_permissions(archive, 0o640 if gid is not None else 0o600, gid)
        _set_permissions(directory, 0o2770 if gid is not None else 0o700, gid)
        return replace(package, artifact_path=archive)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def remove_skill_artifact(path: Path) -> None:
    """Never recurse into a tenant directory or follow a substituted link."""
    if path.name != "artifact.zip" or not re.fullmatch(r"[a-f0-9]{32}", path.parent.name):
        raise PublishStoreError("invalid_artifact")
    _reject_links(path.parent.parent.parent, path.parent.parent, path.parent, path)
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except FileNotFoundError:
        pass
