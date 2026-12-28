# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""File-download token API.

HMAC tokens live in ``jiuwenswarm.common.file_download_token`` so Gateway can
mint them without importing this package. Path boundary checks stay here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from jiuwenswarm.common.file_download_token import (
    PURPOSE_ASSET_EXPORT,
    PURPOSE_SKILL_CONTENT_IMAGE,
    WebFileDownloadManager,
    build_file_download_info,
    build_verified_asset_download_info,
    generate_file_download_token,
    generate_file_upload_token,
    generate_skill_content_image_token,
    validate_file_download_token,
)

__all__ = [
    "PURPOSE_ASSET_EXPORT",
    "PURPOSE_SKILL_CONTENT_IMAGE",
    "WebFileDownloadManager",
    "build_file_download_info",
    "build_verified_asset_download_info",
    "generate_file_download_token",
    "generate_file_upload_token",
    "generate_skill_content_image_token",
    "is_path_within_user_dirs",
    "rejection_reason_for_deliverable",
    "validate_file_download_token",
]

#: System directories that a delivered file outside the user directories is never read from.
_SYSTEM_DIRECTORY = re.compile(r"^/(?:etc|proc|sys|dev|boot|run)/")
#: Credential directories and files that are never delivered, wherever they are stored.
_CREDENTIAL_FILE = re.compile(
    r"/\.(?:ssh|aws|gnupg)/"
    r"|/(?:\.kube/config|\.docker/config\.json|\.git-credentials|\.netrc|\.npmrc|\.pypirc"
    r"|\.env(?:\.[^/]*)?|id_rsa[^/]*|id_ed25519[^/]*|[^/]*\.(?:pem|pfx|key))$",
    re.IGNORECASE,
)


def _resolve_user_dirs() -> list[Path]:
    """返回用户态业务目录根（注入目录 workspace / sessions / agent workspace + 项目目录）。"""
    from jiuwenswarm.common.paths import (
        get_agent_sessions_dir,
        get_agent_workspace_dir,
        get_user_workspace_dir,
    )

    roots: list[Path] = []
    for factory in (get_user_workspace_dir, get_agent_sessions_dir, get_agent_workspace_dir):
        try:
            root = Path(factory()).resolve(strict=False)
        except Exception:  # noqa: BLE001
            continue
        roots.append(root)

    try:
        from jiuwenswarm.server.runtime.session import project_store

        for project in project_store.list_projects(include_hidden=True):
            project_dir = str(project.project_dir or "").strip()
            if not project_dir:
                continue
            try:
                roots.append(Path(project_dir).resolve(strict=False))
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass
    return roots


def is_path_within_user_dirs(path_str: str) -> bool:
    """判断路径是否位于用户态业务目录内（Phase 2 下载/上传边界校验）。"""
    if not path_str or not str(path_str).strip():
        return False
    try:
        candidate = Path(str(path_str)).resolve(strict=False)
    except OSError:
        return False
    for root in _resolve_user_dirs():
        if candidate == root or root in candidate.parents:
            return True
    return False


def rejection_reason_for_deliverable(path_str: str) -> str | None:
    """Return why ``path_str`` must not be handed to the user, or ``None`` when it may.

    A symbolic link can lead anywhere, so it is never delivered. A path written
    inside the user directories must also resolve inside them; this stops a link
    extracted into a session directory from exposing another file. Credential
    files are never delivered. Outside the user directories, files under system
    directories are not delivered either.
    """
    if os.path.islink(path_str):
        return "symbolic link"
    roots = _resolve_user_dirs()
    resolved = os.path.realpath(path_str)
    written = Path(os.path.abspath(path_str))
    inside_user_dirs = any(root in Path(resolved).parents for root in roots)
    if not inside_user_dirs and any(root in written.parents for root in roots):
        return "resolves outside the user directories"
    normalized = resolved.replace("\\", "/")
    # The given path is checked too: a container path does not resolve on the gateway host.
    if not inside_user_dirs and (
        _SYSTEM_DIRECTORY.match(normalized) or _SYSTEM_DIRECTORY.match(path_str.replace("\\", "/"))
    ):
        return "system directory"
    if _CREDENTIAL_FILE.search(normalized):
        return "credential file"
    return None
