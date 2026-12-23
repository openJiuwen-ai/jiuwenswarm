# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户自建专家包禁止进程内代码条目。

个人版直接放行。企业版下，用户 local 包（含专家团引用的本地成员）
manifest 的 tools / rails / subagents 必须为空。导入落盘时包尚未进入
local 根，因此导入路径对企业版一律按用户自建包检查。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

CODE_ENTRY_FIELDS = ("tools", "rails", "subagents")
DETAIL_KEY = "agentManagement.errors.codeEntryForbidden"
ERROR_CODE = "ASSET_CODE_ENTRY_FORBIDDEN"


class UserOwnedCodeEntryError(ValueError):
    """用户自建包携带代码条目。``detail_key`` 供用户面双语提示。"""

    def __init__(self, message: str, *, field: str, package_id: str) -> None:
        super().__init__(message)
        self.detail_key = DETAIL_KEY
        self.code = ERROR_CODE
        self.field = field
        self.package_id = package_id


def _field_present(manifest: dict[str, Any], field: str) -> bool:
    value = manifest.get(field)
    if value in (None, "", [], {}):
        return False
    return True


def manifest_code_entry_field(manifest: dict[str, Any] | None) -> str | None:
    if not isinstance(manifest, dict):
        return None
    for field in CODE_ENTRY_FIELDS:
        if _field_present(manifest, field):
            return field
    return None


def _raise_if_code_entries(manifest: dict[str, Any] | None, package_id: str) -> None:
    field = manifest_code_entry_field(manifest)
    if field is None:
        return
    raise UserOwnedCodeEntryError(
        f"enterprise user-owned package forbids manifest field {field!r}: {package_id}",
        field=field,
        package_id=package_id,
    )


def _read_manifest(pkg_dir: Path) -> dict[str, Any] | None:
    from jiuwenswarm.server.runtime.extension_package_manager import read_package_manifest

    manifest = read_package_manifest(pkg_dir)
    return manifest if isinstance(manifest, dict) else None


def assert_enterprise_import_has_no_code_entries(
    *,
    kind: str,
    pkg_root: Path,
    manifest: dict[str, Any] | None,
) -> None:
    """导入落盘前检查。企业版用户导入的专家/专家团一律视为自建包。"""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    if kind not in {"agent_templates", "agent_groups"}:
        return
    package_id = pkg_root.name
    _raise_if_code_entries(manifest, package_id)
    if kind != "agent_groups":
        return
    agents_dir = pkg_root / "agents"
    if not agents_dir.is_dir():
        return
    for child in sorted(agents_dir.iterdir()):
        if not child.is_dir():
            continue
        _raise_if_code_entries(_read_manifest(child), child.name)


def assert_user_owned_template_loadable(package_id: str, pkg_dir: Path) -> None:
    """单聊热装载：仅拦截用户自建本地专家包。"""
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
        _is_user_owned,
    )

    if not is_enterprise():
        return
    wanted = str(package_id or "").strip()
    if not wanted or not _is_user_owned("agent_template", wanted):
        return
    _raise_if_code_entries(_read_manifest(pkg_dir), wanted)


def assert_user_owned_group_members_loadable(group_id: str, package_dir: Path) -> None:
    """专家团拉起：检查团包自身及本地成员专家。"""
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
        _is_user_owned,
    )
    from jiuwenswarm.server.runtime.extension_package_manager import (
        resolve_agent_template_dir,
    )

    if not is_enterprise():
        return
    wanted_group = str(group_id or "").strip()
    if wanted_group and _is_user_owned("agent_group", wanted_group):
        _raise_if_code_entries(_read_manifest(package_dir), wanted_group)

    manifest = _read_manifest(package_dir) or {}
    member_ids: list[str] = []
    for key in ("leader", "leader_id", "leaderId"):
        value = manifest.get(key)
        if isinstance(value, str) and value.strip():
            member_ids.append(value.strip())
    members = (
        manifest.get("agents")
        or manifest.get("members")
        or manifest.get("member_ids")
        or manifest.get("memberIds")
    )
    if isinstance(members, list):
        for item in members:
            if isinstance(item, str) and item.strip():
                member_ids.append(item.strip())
            elif isinstance(item, dict):
                ident = item.get("id") or item.get("agent_template") or item.get("name")
                if isinstance(ident, str) and ident.strip():
                    member_ids.append(ident.strip())

    agents_dir = package_dir / "agents"
    if agents_dir.is_dir():
        for child in agents_dir.iterdir():
            if child.is_dir():
                member_ids.append(child.name)

    seen: set[str] = set()
    for member_id in member_ids:
        if member_id in seen:
            continue
        seen.add(member_id)
        if not _is_user_owned("agent_template", member_id):
            bundled = agents_dir / member_id
            if bundled.is_dir():
                _raise_if_code_entries(_read_manifest(bundled), member_id)
            continue
        try:
            member_dir = resolve_agent_template_dir(member_id)
        except Exception:  # noqa: BLE001 成员目录解析失败交给后续拉起报错
            continue
        _raise_if_code_entries(_read_manifest(member_dir), member_id)


def package_declares_skills(pkg_dir: Path, manifest: dict[str, Any] | None = None) -> bool:
    data = manifest if isinstance(manifest, dict) else _read_manifest(pkg_dir)
    skills = data.get("skills") if isinstance(data, dict) else None
    if isinstance(skills, list) and any(skills):
        return True
    skills_dir = pkg_dir / "skills"
    if skills_dir.is_dir():
        try:
            return any(skills_dir.iterdir())
        except OSError:
            return False
    agents_dir = pkg_dir / "agents"
    if agents_dir.is_dir():
        for child in agents_dir.iterdir():
            if child.is_dir() and package_declares_skills(child):
                return True
    return False
