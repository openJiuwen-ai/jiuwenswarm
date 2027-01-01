# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP marketplace registry.

Reads validated package manifests under the built-in and Hub package roots
and exposes MCP records for the ``mcp.*`` RPC handlers. Connection state is derived from
``<workspace>/mcp/state.json`` (merged with config.yaml's hand-written
``mcp.servers`` by ``get_mcp_servers``).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_workspace_dir  # re-export for test patches

from jiuwenswarm.server.runtime.mcp.paths import (
    has_skill_file as _has_skill_file,
    load_json,
    package_roots as _ordered_package_roots,
    resolve_mcp_workspace_dir,
)
from jiuwenswarm.server.runtime.mcp.package_manifest import (
    McpPackageManifest,
    iter_mcp_packages,
    load_mcp_package,
    resolve_mcp_package,
)

logger = logging.getLogger(__name__)

# MCP 工作区根目录：所有 MCP 相关数据（内置包缓存/连接状态/凭证/
# 已装 skill）统一收敛到 <workspace>/mcp/ 下（实现在 paths.py）。
# Fields masked out of the returned mcp_spec to avoid leaking secrets.
_SENSITIVE_MCP_KEYS = frozenset({"headers", "env"})

# Earlier built-in seeds shipped these marketplace package ids. They are kept
# only to filter stale state.json records after the bundle dropped them.
_LEGACY_BUILTIN_PACKAGE_IDS = frozenset({
    "amap",
    "baidu-map",
    "canva",
    "ctrip-wendao",
    "dingtalk",
    "feishu",
    "gitcode",
    "github",
    "harmonyos-mcp",
    "huaweiyun-mcp",
    "netease-mail",
    "qcc-company",
    "ssh-mcp-server",
    "tmeet",
    "tyc-mcp",
    "wecom",
    "wind-finance",
    "yingmi-mcp",
})


# Names whose in-flight connect/auth flow the user cancelled via
# ``mcp.cancel_connect`` (e.g. a mis-clicked CLI OAuth, or giving up on the
# 10-min hold-open wait). Cleared when a fresh connect starts; checked at step
# boundaries in ``_connect_cli`` and by the wait_auth poller so the flow
# unwinds promptly instead of waiting out the timeout.
_CONNECT_CANCELLED: set[str] = set()

# CLI connect error codes surfaced via mcp.connect's payload ``code`` field.
# The frontend maps each to a friendly i18n string (connectorMarket.errors.*)
# instead of the raw error. See _classify_install_failure for the cause → code
# mapping.
CODE_RUNTIME_MISSING = "MCP_RUNTIME_MISSING"   # node/npm/<cli> not on PATH
CODE_INSTALL_NETWORK = "MCP_INSTALL_NETWORK"   # init ran but registry unreachable
CODE_CLI_INCOMPLETE = "MCP_CLI_INCOMPLETE"     # version still unparseable/low
# Custom MCP name conflicts with builtin marketplace package dir; 
# builtin shadows custom on connect, so reject registration and prompt user to rename.
CODE_NAME_CONFLICT = "MCP_NAME_CONFLICT"
# Env-token CLI MCPs (auth: [] in cli.json, e.g. gitcode) authenticate via a
# token-schema env var; the CLI's auth status rejected the stored token at
# connect time. Frontend maps this to a "token invalid, re-enter" hint.
CODE_CREDENTIALS_INVALID = "MCP_CREDENTIALS_INVALID"
# CLI install script could not find PowerShell (npm postinstall spawn
# powershell.exe ENOENT); frontend shows a friendly hint instead of the
# misleading "version too low".
CODE_INSTALL_SCRIPT_DEP = "MCP_INSTALL_SCRIPT_DEP"

# Network-failure substrings matched (case-insensitively) against init command
# stderr. Covers npm's common registry/connectivity errors; the token codes are
# locale-stable unlike the surrounding prose. Kept lowercase because the
# match runs against the lowercased error string.
_NETWORK_ERR_MARKERS = (
    "etimedout", "econnrefused", "enotfound", "eai_again",
    "econnreset", "econnaborted", "enetunreachable",
    "registry", "network", "getaddrinfo", "socket hang up",
)


class CliConnectError(ValueError):
    """A CLI MCP connect failure carrying a structured ``code`` (CODE_*) plus
    ``runtime`` and ``install_cmd`` so the handler can surface an actionable
    i18n hint. Subclasses ValueError for backward-compat with ``except ValueError``.
    """

    def __init__(self, code: str, message: str, *, runtime: str = "", install_cmd: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.runtime = runtime
        self.install_cmd = install_cmd


class McpRegistryError(ValueError):
    """A user-facing MCP registry failure carrying a structured ``code`` (CODE_*)
    so the mcp.register_custom handler can surface an actionable i18n hint.
    Subclasses ValueError for backward-compat with ``except ValueError``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# NAME_MAX (255 bytes) minus the longest suffix we append: "<name>.json"
# for credential files. Other uses are bare path components.
_CUSTOM_MCP_NAME_MAX_BYTES = 255 - len(".json")
_PATH_UNSAFE_CHARS = frozenset("/\\:\0")
_INVALID_NAME_CHARS = _PATH_UNSAFE_CHARS | {":"}


def validate_mcp_name_path(name: str) -> str:
    """Reject names unsafe as a single filesystem path component."""
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    try:
        encoded = n.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("mcp name must be valid UTF-8") from exc
    if len(encoded) > _CUSTOM_MCP_NAME_MAX_BYTES:
        raise ValueError(f"mcp name must be at most {_CUSTOM_MCP_NAME_MAX_BYTES} bytes")
    if n in {".", ".."} or any(char in n for char in _PATH_UNSAFE_CHARS):
        raise ValueError("mcp name contains invalid path characters")
    return n


def _validate_custom_name(name: str) -> str:
    """Normalize a custom MCP name and reject names unsafe as a path component."""
    n = validate_mcp_name_path(name)
    if any(char in n for char in _INVALID_NAME_CHARS):
        raise ValueError("mcp name contains invalid path characters")
    return n


_MCP_ROOT = "mcp"
_PACKAGES_SUBDIR = "mcp_builtins"
_HUB_PACKAGES_SUBDIR = "mcp_hub"
_LOCAL_PACKAGES_SUBDIR = "mcp_local"

# Thin re-exports so existing call sites (and tests that patch
# registry._load_json) keep working after load_json moved to paths.py.
_load_json = load_json


def _mcp_root() -> Path:
    """<workspace>/mcp/ — unified MCP data root."""
    return resolve_mcp_workspace_dir(get_workspace_dir) / _MCP_ROOT


def _packages_dir() -> Path:
    """<workspace>/mcp/mcp_builtins/ — built-in package directory."""
    return _mcp_root() / _PACKAGES_SUBDIR


def _hub_packages_dir() -> Path:
    return _mcp_root() / _HUB_PACKAGES_SUBDIR


def _local_packages_dir() -> Path:
    return _mcp_root() / _LOCAL_PACKAGES_SUBDIR


def local_packages_dir() -> Path:
    """Return the directory holding user-imported MCP packages."""
    return _local_packages_dir()


def _package_roots() -> tuple[Path, Path, Path]:
    return _ordered_package_roots(_mcp_root(), _packages_dir())


def resolve_package(name: str) -> McpPackageManifest | None:
    """Resolve a local MCP package for callers outside the registry."""
    return _resolve_package(name)


def package_root_source(package: McpPackageManifest) -> str:
    """Public source of a package, decided solely by its root directory."""
    parent = package.root.parent.name
    if parent == _HUB_PACKAGES_SUBDIR:
        return "hub"
    if parent == _LOCAL_PACKAGES_SUBDIR:
        return "local"
    return "builtin"


def list_local_packages() -> list[McpPackageManifest]:
    """Read installed connector manifests using the registry's root precedence."""
    return iter_mcp_packages(*_package_roots())


def _resolve_package(name: str) -> McpPackageManifest | None:
    return resolve_mcp_package(str(name or "").strip(), *_package_roots())


def is_stale_marketplace_record(
    name: str, record: dict[str, Any] | None = None
) -> bool:
    """True when a state record points to a marketplace package that is gone.

    Read-only filter; state.json is left untouched. A record is considered
    stale when its package no longer resolves and it matches a known legacy
    builtin, a Hub install, or a CLI/skill-only type (custom MCPs can only be
    stdio/remote).
    """
    n = str(name or "").strip()
    if not n:
        return False
    try:
        if _resolve_package(n) is not None:
            return False
    except Exception:  # noqa: BLE001
        pass
    if n in _LEGACY_BUILTIN_PACKAGE_IDS:
        return True
    if record is None:
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record
            record = get_mcp_record(n)
        except Exception:  # noqa: BLE001
            record = None
    if isinstance(record, dict) and str(
        record.get("integration_type", "") or ""
    ).strip() in {"cli", "skill-only"}:
        return True
    try:
        from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
            HubInstallStateStore,
        )
        return HubInstallStateStore(_mcp_root()).get_by_package_id(n) is not None
    except Exception:  # noqa: BLE001
        return False


def _pkg_dir(name: str) -> Path:
    package = _resolve_package(name)
    return package.root if package is not None else _packages_dir() / str(name or "").strip()


def _detect_integration_type(pkg_dir: Path) -> str:
    """Return the integration type explicitly declared by the package."""
    return load_mcp_package(pkg_dir).integration_type


def _index_entry_from_package(package: McpPackageManifest) -> dict[str, Any]:
    """Return display metadata from an already-loaded package manifest."""
    raw = package.raw
    display_name = raw.get("display_name") if isinstance(raw.get("display_name"), dict) else {}
    display_description = (
        raw.get("display_description")
        if isinstance(raw.get("display_description"), dict)
        else {}
    )
    examples = raw.get("examples") if isinstance(raw.get("examples"), dict) else {}
    return {
        **raw,
        "display_name_i18n": display_name,
        "display_name": display_name.get("zh") or package.name,
        "display_name_en": display_name.get("en") or package.name,
        "name": display_name.get("zh") or package.name,
        "name_en": display_name.get("en") or package.name,
        "description_zh": display_description.get("zh") or package.description,
        "description_en": display_description.get("en") or package.description,
        "description": display_description.get("en") or package.description,
        "examples_zh": examples.get("zh") or [],
        "examples": examples.get("en") or [],
    }


def _load_index_entry(name: str) -> dict[str, Any]:
    """Return display metadata from a package's own manifest."""
    package = _resolve_package(name)
    return _index_entry_from_package(package) if package is not None else {}


def _connector_meta_by_name(name: str) -> dict[str, Any]:
    """Load display metadata for a connector MCP by marketplace name.
    """
    n = str(name or "").strip()
    if not n:
        return {}
    return _load_index_entry(n)


def get_connector_catalog_display(name: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(displayName, displayDescription)`` for equipment show cards.

    Values are ``{zh, en}`` dicts aligned with extension catalog cards.
    Unknown connectors fall back to the connector id and empty description.
    """
    n = str(name or "").strip()
    if not n:
        return {"zh": "", "en": ""}, {"zh": "", "en": ""}
    meta = _connector_meta_by_name(n)
    display_name = {
        "zh": str(
            meta.get("display_name")
            or meta.get("name")
            or meta.get("name_zh")
            or n
        ),
        "en": str(
            meta.get("name_en")
            or meta.get("display_name_en")
            or meta.get("name")
            or meta.get("display_name")
            or n
        ),
    }
    display_desc = {
        "zh": str(meta.get("description_zh") or meta.get("description") or ""),
        "en": str(
            meta.get("description")
            or meta.get("description_en")
            or meta.get("description_zh")
            or ""
        ),
    }
    return display_name, display_desc


def _bundled_skill_names(package: McpPackageManifest) -> list[str]:
    """Bundled skill runtime names from manifest-declared directories."""
    names: list[str] = []
    for skills_dir in package.skill_dirs:
        if _has_skill_file(skills_dir):
            names.append(package.package_id)
            continue
        for entry in sorted(skills_dir.iterdir()):
            if entry.is_dir() and _has_skill_file(entry):
                names.append(entry.name)
    return names


def _mask_mcp_spec(mcp_spec: dict[str, Any]) -> dict[str, Any]:
    masked = dict(mcp_spec)
    for key in _SENSITIVE_MCP_KEYS:
        if key in masked and isinstance(masked[key], dict):
            masked[key] = {k: "***" for k in masked[key]}
    return masked


def _package_icon_url(package: McpPackageManifest) -> str | None:
    """Return a signed icon URL; the stat in the cache key refreshes it on update."""
    icon = package.icon_file
    if icon is None:
        return None
    try:
        stat = icon.stat()
        relative = icon.relative_to(package.root).as_posix()
    except (OSError, ValueError):
        return None
    from jiuwenswarm.server.runtime.package_avatars import cached_package_avatar_url

    url = cached_package_avatar_url(
        relative,
        package_dir=package.root,
        cache_key=f"{icon}:{stat.st_mtime_ns}:{stat.st_size}",
    )
    return url or None


def _manifest_update_time(package: McpPackageManifest) -> int:
    """Content update time: manifest value, else manifest.json mtime."""
    raw_value = package.raw.get("update_time") if isinstance(package.raw, dict) else None
    from jiuwenswarm.server.runtime.marketplace.listing import normalize_timestamp

    value = normalize_timestamp(raw_value)
    if value:
        return value
    try:
        return (package.root / "manifest.json").stat().st_mtime_ns // 1_000_000
    except OSError:
        return 0


def _manifest_tags(meta: dict[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    raw_tags = meta.get("tags")
    if not isinstance(raw_tags, list):
        return [], []
    plain: list[str] = []
    localized: list[dict[str, str]] = []
    for tag in raw_tags:
        if isinstance(tag, dict):
            zh = str(tag.get("zh") or "")
            en = str(tag.get("en") or "")
            if zh or en:
                plain.append(zh or en)
                localized.append({"zh": zh, "en": en})
        elif isinstance(tag, str) and tag.strip():
            plain.append(tag.strip())
            localized.append({"zh": tag.strip(), "en": tag.strip()})
    return plain, localized


def normalize_record_update_time(record: dict[str, Any]) -> int:
    """Normalize a state.json custom record's content update time."""
    from jiuwenswarm.server.runtime.marketplace.listing import normalize_timestamp

    for key in ("update_time", "updated_at_ms", "updated_at_ns"):
        value = record.get(key)
        if value not in (None, ""):
            return normalize_timestamp(value)
    return 0


def _build_summary(
    name: str,
    package: McpPackageManifest,
    meta: dict[str, Any],
    connected_names: set[str],
    connecting_names: set[str] | None = None,
    *,
    include_scan_risks: bool = False,
    cfg: Any = None,
) -> dict[str, Any]:
    integration_type = package.integration_type
    bundled = _bundled_skill_names(package)
    is_connected = name in connected_names
    is_connecting = name in (connecting_names or set())
    # connection_state: connected (apply done) > connecting (connect in
    # progress, apply not yet run / OAuth in flight) > disconnected. The
    # "connecting" badge lets the user reload the tab mid-connect and still
    # see "connecting" — not a phantom "connected" before apply finishes.
    if is_connected:
        connection_state = "connected"
    elif is_connecting:
        connection_state = "connecting"
    else:
        connection_state = "disconnected"
    # Icon: source meta.icon is unreliable (mostly unset); resolve the
    # manifest-declared image to a signed HTTP URL so catalogs stay small.
    icon = _package_icon_url(package)
    tags, tags_i18n = _manifest_tags(meta)
    display_name = meta.get("display_name") or meta.get("name") or meta.get("name_zh") or name
    display_name_i18n = meta.get("display_name_i18n")
    if not isinstance(display_name_i18n, dict) or not display_name_i18n:
        en_name = meta.get("display_name_en") or display_name
        display_name_i18n = {"zh": display_name, "en": en_name}
    root_name = package.root.parent.name
    root_id = (
        "mcp.hub"
        if root_name == _HUB_PACKAGES_SUBDIR
        else "mcp.local"
        if root_name == _LOCAL_PACKAGES_SUBDIR
        else "mcp.builtin"
    )
    data = {
        "id": name,
        "package_name": name,
        "name": name,
        # 中文名优先：display_name > name(中文) > name_zh > 包名
        "display_name": display_name,
        "display_name_i18n": display_name_i18n,
        # 中文描述优先（索引里 description_zh 是干净中文，description 是英文）
        "description": meta.get("description_zh") or meta.get("description", ""),
        "description_i18n": {
            "zh": str(meta.get("description_zh") or meta.get("description") or ""),
            "en": str(meta.get("description_en") or meta.get("description") or ""),
        },
        "category": meta.get("category", ""),
        "integration_type": integration_type,
        "editable": False,
        "update_time": _manifest_update_time(package),
        "tags": tags,
        "tags_i18n": tags_i18n,
        "connection_state": connection_state,
        "has_bundled_skills": bool(bundled),
        "icon": icon,
        # source: built_in (marketplace package on disk) vs customize
        # (user-registered, no package). Drives the frontend's "edit"
        # button visibility — only customize MCPs are editable.
        # Manifest 中的 source 只用于资产描述，不决定运行时来源。目录是
        # 唯一可信来源，避免 Hub 包伪装成预置包或预置包被错误标成 Hub。
        "source": (
            "hub"
            if root_name == _HUB_PACKAGES_SUBDIR
            else "local"
            if root_name == _LOCAL_PACKAGES_SUBDIR
            else "builtin"
        ),
        # 连接状态用 connection_state 单字段表达；会话级启用走 chat.send 的
        # ``mcp`` 字段（非持久 flag），不在此返回 enabled/connected 冗余字段。
    }
    _attach_mcp_scan_fields(
        data, name, root_ids=(root_id,), include_risks=include_scan_risks, cfg=cfg
    )
    return data


def _resolve_mcp_scan_cfg() -> Any:
    try:
        from jiuwenswarm.common.asset_scan import resolve_scan_config

        return resolve_scan_config()
    except Exception:  # noqa: BLE001 - scan metadata must never break MCP APIs
        return None


def _attach_mcp_scan_fields(
    payload: dict[str, Any],
    asset_id: str,
    *,
    root_ids: tuple[str, ...] | None = None,
    include_risks: bool = True,
    cfg: Any = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or "scan" in payload:
        return payload
    try:
        from jiuwenswarm.common.asset_scan import (
            ASSET_KIND_AGENT_MCP,
            attach_asset_scan_fields,
        )

        attach_asset_scan_fields(
            payload,
            ASSET_KIND_AGENT_MCP,
            asset_id,
            root_ids=root_ids or ("mcp.local", "mcp.hub", "mcp.builtin"),
            cfg=cfg,
            include_risks=include_risks,
        )
    except Exception:  # noqa: BLE001 - scan metadata must never break MCP APIs
        logger.debug("[mcp.registry] attach asset scan fields failed", exc_info=True)
    return payload


def _notify_asset_scan_operation() -> None:
    try:
        from jiuwenswarm.common.asset_scan import schedule_asset_scan_reconcile

        schedule_asset_scan_reconcile("operation")
    except Exception:  # noqa: BLE001
        pass


def _build_detail(
    name: str,
    package: McpPackageManifest,
    meta: dict[str, Any],
    connected_names: set[str],
    connecting_names: set[str] | None = None,
    *,
    cfg: Any = None,
) -> dict[str, Any] | None:
    if cfg is None:
        cfg = _resolve_mcp_scan_cfg()
    summary = _build_summary(
        name, package, meta, connected_names, connecting_names, include_scan_risks=True, cfg=cfg
    )
    mcp_spec = _mask_mcp_spec(package.server_config or {})
    cli_present = package.integration_type == "cli"
    # skills: full {name, description} list (bundled_skills is just names).
    # tools: tools currently registered for a connected MCP. 
    skills = get_mcp_skills(name)
    detail: dict[str, Any] = {
        **summary,
        # 中文描述优先：description_zh > description(中文兜底) > "" ;
        # 索引里 description_zh 是干净的中文描述，description 是英文。
        "description": meta.get("description_zh") or meta.get("description", ""),
        # 示例同样优先取中文
        "examples": meta.get("examples_zh") or meta.get("examples", []),
        "mcp_spec": mcp_spec or None,
        "cli_spec_present": cli_present,
        "bundled_skills": _bundled_skill_names(package),
        "skills": skills,
        "tools": get_mcp_tools(name),
    }
    return detail


def _connected_server_names() -> set[str]:
    """Names of MCPs currently connected (state==connected) in state.json.

    This drives the frontend's "connected" badge, so it must NOT include
    ``connecting`` MCPs — an MCP mid-connect (apply not done / OAuth in
    flight) renders as "connecting", not "connected". get_mcp_servers merges
    both connected and connecting (so apply/init can register a connecting
    MCP), but the badge reads only connected.

    disable keeps the connection (config + credentials stay), only hiding
    tools from the agent; disconnect removes the record.
    """
    names: set[str] = set()
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            list_truly_connected_mcps,
        )
        for rec in list_truly_connected_mcps():
            n = str(rec.get("name", "") or "").strip()
            if n:
                names.add(n)
    except Exception:  # noqa: BLE001
        pass
    return names


def _connecting_server_names() -> set[str]:
    """Names of MCPs in the ``connecting`` state (connect in progress).

    Drives the frontend's "connecting" badge. An MCP lands here between
    ``connect_mcp`` (which writes state=connecting) and the handler's flip to
    connected. On a restart while still connecting, the record stays
    connecting — so the frontend shows "connecting" (not "connected"), while
    get_mcp_servers still merges it (list_connected_mcps includes connecting)
    so init re-reads it.
    """
    names: set[str] = set()
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            list_connecting_mcps,
        )
        for rec in list_connecting_mcps():
            n = str(rec.get("name", "") or "").strip()
            if n:
                names.add(n)
    except Exception:  # noqa: BLE001
        pass
    return names


_MCP_LIST_FILTERS = ("builtin", "local")


def list_marketplace_mcps(mcp_filter: str = "builtin") -> list[dict[str, Any]]:
    """List MCPs as summaries, scoped by ``mcp_filter``.

    - ``builtin``: 仅预置货架（marketplace 包目录，不含用户上传的 mcp_local），
      含各自连接状态徽标。
    - ``local``: 用户上传包（mcp_local）+ 已连接的预置/Hub MCP + 自定义 MCP
      （registered+connected，自定义默认已安装）。「我的」与会话页选择器用它——
      会话级启用只对 connected 有意义。

    其余值按 ``builtin`` 兜底。
    """
    f = str(mcp_filter or "builtin").strip().lower() or "builtin"
    if f not in _MCP_LIST_FILTERS:
        logger.debug("[mcp.registry] unknown mcp.list filter %r, fallback builtin", mcp_filter)
        f = "builtin"

    scan_cfg = _resolve_mcp_scan_cfg()
    package_roots = _package_roots()
    connected = _connected_server_names()
    connecting = _connecting_server_names()
    out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    if any(root.is_dir() for root in package_roots):
        # 华为系（华为云 / 鸿蒙）置顶，其余按包名字母序——让首屏突出自有生态。
        priority = {"huaweiyun-mcp": 0, "harmonyos-mcp": 0}
        for package in sorted(
            iter_mcp_packages(*package_roots),
            key=lambda item: (priority.get(item.package_id, 1), item.package_id),
        ):
            name = package.package_id
            is_local_package = package.root.parent.name == _LOCAL_PACKAGES_SUBDIR
            # builtin scope is the preset shelf only; uploaded packages live in mine.
            if f == "builtin" and is_local_package:
                continue
            # local: connected presets plus every uploaded package.
            if f == "local" and not is_local_package and name not in connected:
                continue
            meta = _index_entry_from_package(package)
            out.append(_build_summary(name, package, meta, connected, connecting, cfg=scan_cfg))
            seen_names.add(name)
    else:
        logger.debug("[mcp.registry] marketplace package roots not found: %s", package_roots)
    # 自定义 MCP（无 marketplace 包）只出现在 local——builtin 是纯预置目录。
    if f == "local":
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import (
                list_registered_mcps,
            )
            for rec in list_registered_mcps():
                name = str(rec.get("name", "") or "").strip()
                if not name or name in seen_names or is_stale_marketplace_record(name, rec):
                    continue
                itype = str(rec.get("integration_type", "") or "remote-mcp").strip() or "remote-mcp"
                state_val = str(rec.get("state", "") or "").strip()
                if state_val == "connected":
                    connection_state = "connected"
                elif state_val == "connecting":
                    connection_state = "connecting"
                else:
                    connection_state = "disconnected"
                out.append({
                    "id": name,
                    "package_name": name,
                    "name": name,
                    "display_name": name,
                    "display_name_i18n": {"zh": name, "en": name},
                    "description": "User-defined custom MCP server",
                    "description_i18n": {
                        "zh": "用户自定义的 MCP 服务",
                        "en": "User-defined custom MCP server",
                    },
                    "category": "",
                    "integration_type": itype,
                    "editable": True,
                    "update_time": normalize_record_update_time(rec),
                    "connection_state": connection_state,
                    "has_bundled_skills": False,
                    "icon": None,
                    "source": "local",
                    "tags": [],
                    "tags_i18n": [],
                })
                _attach_mcp_scan_fields(
                    out[-1],
                    name,
                    root_ids=("mcp.local", "mcp.hub", "mcp.builtin"),
                    include_risks=False,
                    cfg=scan_cfg,
                )
                seen_names.add(name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[mcp.registry] custom MCP list append failed: %s", exc)
        from jiuwenswarm.extensions.app_market.app_mcp import chat_services

        for app, entry in chat_services():
            name = entry["name"]
            if name in seen_names:
                continue
            out.append(_app_summary(app, name))
    return out


def _app_summary(app: Any, name: str) -> dict[str, Any]:
    from jiuwenswarm.extensions.app_market.manager import get_app_icon

    return {
        "name": name, "package_name": name, "id": name,
        "display_name": app.name, "display_name_i18n": {"zh": app.name, "en": app.name},
        "description": app.description, "description_i18n": {"zh": app.description, "en": app.description},
        "category": "", "integration_type": "remote-mcp", "editable": False,
        "connection_state": "connected", "source": "local", "has_bundled_skills": False,
        "icon": get_app_icon(app) or None, "tags": [], "tags_i18n": [], "update_time": 0,
    }


def app_server_entry(name: str) -> dict[str, str] | None:
    from jiuwenswarm.extensions.app_market.app_mcp import chat_entry

    return chat_entry(name)


def get_mcp(name: str) -> dict[str, Any] | None:
    """Return one MCP's detail, or None if not found.

    Marketplace MCPs are read from their package dir; custom MCPs (no
    package) are synthesized from their state.json record so the frontend can
    load detail + tools for them too.
    """
    target = str(name or "").strip()
    if not target:
        return None
    scan_cfg = _resolve_mcp_scan_cfg()
    package = _resolve_package(target)
    if package is not None:
        meta = _index_entry_from_package(package)
        connected = _connected_server_names()
        connecting = _connecting_server_names()
        return _build_detail(target, package, meta, connected, connecting, cfg=scan_cfg)
    # Custom MCP: no marketplace package — synthesize a detail from state.json
    # so the frontend can show it and render its tools panel.
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            get_mcp_record,
        )
        rec = get_mcp_record(target)
    except Exception:  # noqa: BLE001
        rec = None
    if rec is None and target.startswith("jwapp_"):
        from jiuwenswarm.extensions.app_market.app_mcp import chat_services

        for app, entry in chat_services():
            if entry["name"] == target:
                return {**_app_summary(app, target), "tools": get_mcp_tools(target), "skills": []}
    if rec is None or is_stale_marketplace_record(target, rec):
        return None
    itype = str(rec.get("integration_type", "") or "remote-mcp").strip() or "remote-mcp"
    state_val = str(rec.get("state", "") or "").strip()
    is_conn = state_val == "connected"
    is_conn_ing = state_val == "connecting"
    if is_conn:
        connection_state = "connected"
    elif is_conn_ing:
        connection_state = "connecting"
    else:
        connection_state = "disconnected"
    # Echo the connection fields back so the frontend's edit dialog can
    # pre-fill the form (transport/command/args/env/url/headers/timeout_s).
    # Custom MCPs have no package on disk, so state.json is the only source
    # of these values; without them the edit dialog would show blank fields
    # and the user would have to retype everything.
    custom_detail = {
        "id": target,
        "package_name": target,
        "name": target,
        "display_name": target,
        "display_name_i18n": {"zh": target, "en": target},
        "category": "",
        "integration_type": itype,
        "editable": True,
        "update_time": normalize_record_update_time(rec),
        "connection_state": connection_state,
        "has_bundled_skills": False,
        "icon": None,
        "source": "local",
        "description": "User-defined custom MCP server",
        "description_i18n": {
            "zh": "用户自定义的 MCP 服务",
            "en": "User-defined custom MCP server",
        },
        "tags": [],
        "tags_i18n": [],
        "examples": [],
        "examples_i18n": {"zh": [], "en": []},
        "mcp_spec": None,
        "cli_spec_present": False,
        "bundled_skills": [],
        "skills": [],
        "tools": get_mcp_tools(target),
        # Edit-dialog prefill fields (mirrors record_to_mcp_entry's field set).
        "transport": rec.get("transport") or "streamable-http",
        "command": rec.get("command"),
        "args": rec.get("args") or [],
        "env": rec.get("env") or {},
        "url": rec.get("url"),
        "headers": rec.get("headers") or {},
        "timeout_s": rec.get("timeout_s"),
        "dynamic_token_url": rec.get("dynamic_token_url"),
        "ssl_verify": rec.get("ssl_verify"),
        "server_tls_verify": rec.get("server_tls_verify"),
    }
    _attach_mcp_scan_fields(
        custom_detail, target, root_ids=("mcp.local", "mcp.hub", "mcp.builtin"), cfg=scan_cfg
    )
    return custom_detail


def _skill_description(skill_dir: Path) -> str:
    """Read the description field from a SKILL.md frontmatter."""
    md_path = skill_dir / "SKILL.md"
    if not md_path.is_file():
        return ""
    try:
        text = md_path.read_text(encoding="utf-8")
    except OSError:
        return ""
    # frontmatter: ---\n...description: ...\n---
    import re
    m = re.search(r"^description:\s*(.+?)$", text, re.MULTILINE | re.IGNORECASE)
    return m.group(1).strip().strip("\"'") if m else ""


def get_mcp_skills(name: str) -> list[dict[str, str]]:
    """List an MCP's bundled skills with name + description."""
    n = str(name or "").strip()
    if not n:
        return []
    package = _resolve_package(n)
    if package is None:
        return []
    out: list[dict[str, str]] = []
    for skills_dir in package.skill_dirs:
        if _has_skill_file(skills_dir):
            out.append({"name": n, "description": _skill_description(skills_dir)})
            continue
        for entry in sorted(skills_dir.iterdir()):
            if entry.is_dir() and _has_skill_file(entry):
                out.append({"name": entry.name, "description": _skill_description(entry)})
    return out


def get_mcp_tools(name: str) -> list[dict[str, Any]]:
    """Return the tools currently registered for a connected MCP server.

    Reads from the live ToolMgr's registered servers (no remote reconnect) so
    it is safe to call synchronously from ``mcp.show``. Returns ``[]`` when
    the MCP is not connected, has no MCP server (CLI/skill-only), or the
    ToolMgr is unavailable (cold start). Each tool: ``{name, description}``.
    """
    n = str(name or "").strip()
    if not n:
        return []
    try:
        from openjiuwen.core.runner import Runner
        resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
        if resource_registry is None:
            return []
        tool_mgr = resource_registry.tool()
        server_ids = list(tool_mgr.get_mcp_server_ids(n))
        if not server_ids:
            # Fallback: match by server_name when no server_id resolves.
            for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
                if getattr(res.config, "server_name", "") == n:
                    server_ids.append(sid)
        tools: list[dict[str, Any]] = []
        seen: set[str] = set()
        for sid in server_ids:
            for tid in tool_mgr.get_mcp_tool_ids(sid):
                tool = getattr(tool_mgr, "_tools", {}).get(tid)
                if tool is None or not hasattr(tool, "card"):
                    continue
                card = tool.card
                if card.name in seen:
                    continue
                seen.add(card.name)
                tools.append({"name": card.name, "description": card.description or ""})
        return tools
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mcp.registry] get_mcp_tools '%s' failed: %s", n, exc)
        return []


# --- F-1: connect / disconnect / enable / disable / status ---
def _marketplace_mcp_cfg(name: str) -> dict[str, Any] | None:
    """Return the manifest-declared MCP server configuration."""
    package = _resolve_package(name)
    if package is None or not package.server_config:
        return None
    config = dict(package.server_config)
    if package.credentials_type == "oauth" and package.integration_type == "remote-mcp":
        # OAuth belongs to the host; distributable packages need no token field.
        headers = dict(config["headers"]) if isinstance(config.get("headers"), dict) else {}
        if not any(str(key).lower() == "authorization" for key in headers):
            headers["Authorization"] = "Bearer ${OAUTH_ACCESS_TOKEN}"
        config["headers"] = headers
    return config


def _normalize_transport(raw: str, cfg: dict[str, Any]) -> str:
    """Map a marketplace mcp.json transport value to one openjiuwen accepts.

    openjiuwen's MCP client registry only knows: sse / stdio / streamable-http
    / streamable_http / playwright / openapi. Marketplaces use a mix:
    ``streamableHttp`` (camelCase), ``streamable-http``, ``sse``, or omit
    ``type`` entirely (GitHub/Notion/kdocs have only ``url``). Normalize so
    config.yaml stores a value openjiuwen can register without a runtime
    ``Unsupported MCP client type`` rejection.

    Defaults: command present -> stdio; url present -> streamable-http;
    everything else falls back to streamable-http (the modern MCP HTTP
    transport; plain ``http`` is not an openjiuwen client).
    """
    t = str(raw or "").strip().lower()
    if t in ("sse", "stdio"):
        return t
    if t in ("streamablehttp", "streamable-http", "streamable_http"):
        return "streamable-http"
    # 'http' is not a real openjiuwen client; treat as streamable-http.
    if t == "http":
        return "streamable-http"
    # Unknown/empty: derive from command vs url.
    if cfg.get("command"):
        return "stdio"
    return "streamable-http"


def build_config_entry(name: str) -> dict[str, Any] | None:
    """Convert marketplace mcp.json (marketplace format) -> mcp.servers entry.
    Result fields: name/transport[/command/args/env | url/headers]/enabled/server_id_scope.
    """
    n = str(name or "").strip()
    if not n:
        return None
    cfg = _marketplace_mcp_cfg(n)
    if cfg is None:
        return None
    entry: dict[str, Any] = {"name": n}
    entry["transport"] = _normalize_transport(cfg.get("type", ""), cfg)
    if entry["transport"] == "stdio":
        # Run the child in the package root so relative args
        # ("scripts/server.py") resolve. cwd is per-spawn; the host's own
        # process cwd is never changed.
        package = _resolve_package(n)
        if package is not None:
            entry["cwd"] = str(package.root)
    if cfg.get("command"):
        entry["command"] = str(cfg.get("command"))
    if isinstance(cfg.get("args"), list):
        entry["args"] = [str(a) for a in cfg["args"]]
    if isinstance(cfg.get("env"), dict):
        entry["env"] = {str(k): str(v) for k, v in cfg["env"].items()}
    if cfg.get("url"):
        entry["url"] = str(cfg.get("url"))
    if isinstance(cfg.get("headers"), dict):
        entry["headers"] = {str(k): str(v) for k, v in cfg["headers"].items()}
    if isinstance(cfg.get("timeout"), (int, float)) and int(cfg["timeout"]) > 0:
        entry["timeout_s"] = int(cfg["timeout"])
    entry["enabled"] = True
    entry["server_id_scope"] = f"mcp:{n}"
    return entry


def cancel_connect(name: str) -> dict[str, Any]:
    """User-initiated abort of an in-flight ``mcp.connect`` / ``mcp.wait_auth`` flow.

    Marks the name cancelled (checked by ``_await_cli_auth`` /
    ``_run_mcp_connect_flow``), kills any pending authWaitForExit CLI proc, and
    rolls back a still-``connecting`` state.json record (marketplace → removed,
    custom → registered) so the card doesn't stay stuck in "connecting".
    Idempotent and safe when nothing is in flight.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    _CONNECT_CANCELLED.add(n)
    try:
        from jiuwenswarm.server.runtime.mcp.cli_driver import (
            cancel_pending_auth_proc,
        )
        cancel_pending_auth_proc(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] cancel pending auth proc '%s' failed: %s", n, exc)
    # Roll back only an in-flight connecting record. Never touch a record that
    # already reached connected (e.g. the auth completed a split-second before
    # the cancel landed) — that would silently unlink a working MCP.
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record
        rec = get_mcp_record(n)
        if isinstance(rec, dict) and rec.get("state") == "connecting":
            rollback_failed_connect(n, wipe_credentials=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] cancel rollback '%s' failed: %s", n, exc)
    return {"type": "cancelled", "name": n}


def was_connect_cancelled(name: str) -> bool:
    """True when the user cancelled the in-flight connect/auth flow for name."""
    return str(name or "").strip() in _CONNECT_CANCELLED


def clear_connect_cancel(name: str) -> None:
    """Forget a prior cancel marker (called when a fresh connect starts)."""
    _CONNECT_CANCELLED.discard(str(name or "").strip())


def connect_mcp(name: str, *, install_only: bool = False) -> dict[str, Any]:
    """Install a marketplace MCP (dispatch by integration_type).

    * remote-mcp / stdio-mcp (form A/B): upsert into state.json.
    * cli (form C): run CliDriver install+version, then walk auth steps.
      An auth step with authUrlDomain+authWaitForExit returns an
      ``auth_required`` sentinel; the handler shows the URL to the user and
      resumes via :func:`complete_cli_auth`. When all steps are done, install
      bundled skills and (if cli.json declares an mcp subcommand) register
      a stdio entry.

    ``install_only`` (CLI only): skip bundled-skill copy/load — run CLI
    install + auth only. The state.json record is written without a ``skills``
    field so ``connected_mcp_skill_dirs`` derives no scan dir and the agent
    never sees the MCP's skills. Used when another feature wants the CLI
    installed + authenticated but manages skills itself. Default False keeps
    the full connect flow unchanged.
    """
    n = validate_mcp_name_path(name)
    # A fresh connect supersedes any previous cancel marker (the user may have
    # cancelled once, then decided to retry).
    clear_connect_cancel(n)
    package = _resolve_package(n)
    if package is None:
        # No marketplace package — this is a custom MCP. Its definition lives
        # in state.json (register_custom_mcp wrote it with state=registered).
        # Connect means: mark it connected so it is selectable per session
        # (the handler flips connecting → connected). Raise KeyError if there
        # is no state.json record — that's a genuine "not found".
        from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record
        rec = get_mcp_record(n)
        if rec is None:
            raise KeyError(f"mcp '{n}' not found")
        itype = str(rec.get("integration_type", "") or "remote-mcp").strip() or "remote-mcp"
        # ${VAR} placeholders must be filled before probing: a literal
        # placeholder only earns a 401. State records carry no "name".
        from jiuwenswarm.server.runtime.mcp.credential import (
            CredentialStore,
            build_credentials_prompt,
            extract_placeholders,
        )
        stored = set(CredentialStore().get_all(n).keys())
        missing = {
            key for key in extract_placeholders(rec)
            if key not in stored and not os.environ.get(key)
        }
        if missing:
            return {
                "name": n,
                "integration_type": itype,
                **build_credentials_prompt(n, sorted(missing)),
            }
        # Persist as connecting (NOT connected): the MCP server is not yet
        # loaded into an agent session. connecting means "connect in
        # progress" — get_mcp_servers merges it, the frontend shows
        # "connecting" (not the phantom "connected"), and a restart re-reads
        # it (like connected) so a crash mid-connect doesn't silently drop
        # the connection. The handler flips state to connected; session-level
        # loading is driven later by chat.send's ``mcp`` field
        # (reconcile_session_mcp), not by connect.
        from jiuwenswarm.server.runtime.mcp.state_store import (
            set_mcp_state,
        )
        set_mcp_state(n, state="connecting")
        # Return the definition so the handler can build McpServerConfig from it.
        mcp_entry = {
            "name": n,
            "transport": rec.get("transport", "streamable-http"),
            "enabled": True,
        }

        for key in (
            "url", "headers", "command", "args", "env",
            "timeout_s", "server_id_scope", "dynamic_token_url", "ssl_verify", "server_tls_verify",
            "cwd",
        ):
            if key in rec:
                mcp_entry[key] = rec[key]

        # Return the entry flat (name/integration_type/auth_required merged in)
        # so the handler can treat it identically to the marketplace path's
        # build_config_entry result: build_mcp_server_config(entry) and
        # _mask_sensitive_fields(item) read transport/url/headers at top level.
        mcp_entry["integration_type"] = itype
        mcp_entry["auth_required"] = False
        return mcp_entry
    itype = package.integration_type
    if itype != "cli":
        entry = build_config_entry(n)
        from jiuwenswarm.server.runtime.mcp.credential import (
            CredentialStore,
            KIND_OAUTH,
            detect_credential_kind,
            required_tokens_from_schema,
        )
        kind = detect_credential_kind(n)
        # Form D — skill-only MCP: no cli.json, no usable mcp.json, but a
        # bundled skills/ directory. No MCP server to register; "connecting"
        # means installing the skills so the agent can invoke them. token-
        # schema.json (when present) declares required tokens the skill script
        # reads from env — surface a prompt if any are still missing.
        if entry is None:
            if not package.skill_dirs:
                # Neither an mcp.json host nor bundled skills — nothing to connect.
                raise ValueError(
                    f"mcp '{n}' has no usable mcp.json and no skills directory"
                )
            schema_tokens = required_tokens_from_schema(n)
            if schema_tokens:
                store = CredentialStore()
                stored = set(store.get_all(n).keys()) if n else set()
                missing = [k for k in schema_tokens if k not in stored]
                if missing:
                    from jiuwenswarm.server.runtime.mcp.credential import (
                        build_credentials_prompt,
                    )
                    return {
                        "name": n,
                        "integration_type": itype,
                        **build_credentials_prompt(n, missing),
                    }
            # No missing tokens (or a credentialless skill package with no
            # token-schema at all) — install the bundled skills + mark connected.
            skills = _install_bundled_skills_safe(n)
            # skill-only MCPs have nothing BUT their bundled skills: an install
            # that produces zero skills (copy failed / swallowed) must NOT be
            # persisted as connected, or state.json claims "connected" while
            # the agent sees no skills (and a restart re-reads the same stale
            # record). Fail the connect instead of writing a phantom entry.
            if not skills:
                raise RuntimeError(
                    f"mcp '{n}' skill install produced no skills; "
                    f"refusing to mark connected"
                )
            from jiuwenswarm.server.runtime.mcp.state_store import (
                upsert_mcp_record,
            )
            upsert_mcp_record(
                n, {"name": n, "server_id_scope": f"mcp:{n}"},
                state="connected",
                integration_type=itype, skills=skills,
            )
            return {
                "name": n,
                "integration_type": itype,
                "auth_required": False,
                "installed_skills": skills,
                "mcp_entry": None,
            }
        # Host-managed OAuth (Canva): return the auth_required sentinel before
        # writing any server entry. mcp.wait_auth holds the request while the
        # user completes the browser flow; only token completion registers it.
        if kind == KIND_OAUTH:
            from jiuwenswarm.server.runtime.mcp.oauth_flow import (
                is_host_oauth_mcp,
                load_oauth_credentials,
            )
            if is_host_oauth_mcp(n) and load_oauth_credentials(n) is None:
                return {
                    "name": n,
                    "integration_type": itype,
                    "auth_required": True,
                    "auth_pending": True,
                    "host_oauth": True,
                    "step_index": 0,
                    "steps_total": 1,
                    "auth_url": None,
                    "credential_kind": "oauth",
                }
        # Form B (mcp.json with ${VAR}): resolve placeholders from the store; if
        # any token is not yet provisioned, return credentials_required.
        if kind == "token":
            store = CredentialStore()
            placeholders_missing = _entry_missing_tokens(entry, store)
            if placeholders_missing:
                from jiuwenswarm.server.runtime.mcp.credential import (
                    build_credentials_prompt,
                )
                return {
                    "name": n,
                    "integration_type": itype,
                    **build_credentials_prompt(n, sorted(placeholders_missing)),
                }
            # state.json stores ${VAR} placeholders (no plaintext tokens).
            # Resolution happens at McpServerConfig build time
            # (interface_deep._build_mcp_server_config consults CredentialStore
            # + os.environ), so the spawned process gets real credentials while
            # state.json stays secret-free.
        # Shared tail: install bundled skills for ANY form (A/B/C), not just CLI.
        # install_mcp_skills is a no-op for packages without skills/, so form
        # A/B MCPs with skills (e.g. notion's 4 skills) get them too.
        skills = _install_bundled_skills_safe(n)
        # Write to state.json as connecting (NOT connected): the MCP is not
        # loaded into an agent session here. connecting means "connect in
        # progress" — get_mcp_servers merges it, the frontend shows
        # "connecting" (not the phantom "connected" a premature write would
        # leave), and a restart re-reads it (like connected). The handler
        # flips to connected; session-level loading is driven later by
        # chat.send's ``mcp`` field (reconcile_session_mcp), not by connect.
        from jiuwenswarm.server.runtime.mcp.state_store import (
            upsert_mcp_record,
        )
        upsert_mcp_record(
            n, entry, state="connecting",
            integration_type=itype, skills=skills or None,
        )
        result = dict(entry)
        result["installed_skills"] = skills
        return result
    # CLI form: some CLI MCPs (gitcode) authenticate via an environment-
    # variable token read by the CLI's own ``auth status`` (gitcode reads
    # GITCODE_TOKEN/GC_TOKEN from env) — NOT via the OAuth auth steps in
    # cli.json. For those, token-schema.json declares the required env keys;
    # surface a credentials_required prompt BEFORE install/auth so the user
    # provisions the token first. 
    if not install_only:
        from jiuwenswarm.server.runtime.mcp.credential import (
            CredentialStore,
            required_tokens_from_schema,
        )
        schema_tokens = required_tokens_from_schema(n)
        if schema_tokens:
            store = CredentialStore()
            stored = set(store.get_all(n).keys()) if n else set()
            missing = [k for k in schema_tokens if k not in stored]
            if missing:
                from jiuwenswarm.server.runtime.mcp.credential import (
                    build_credentials_prompt,
                )
                return {
                    "name": n,
                    "integration_type": "cli",
                    **build_credentials_prompt(n, missing),
                }
    return _connect_cli(n, 0, install_only=install_only)


def _install_bundled_skills_safe(name: str) -> list[str]:
    """Install bundled skills, swallowing errors (skills are optional)."""
    try:
        from jiuwenswarm.server.runtime.mcp.skill_installer import (
            install_mcp_skills,
        )
        installed = install_mcp_skills(name).get("installed", [])
        if installed:
            _notify_asset_scan_operation()
        return installed
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] skill install '%s' failed: %s", name, exc)
        return []


def rollback_failed_connect(name: str, *, wipe_credentials: bool = True) -> None:
    """Roll back a state.json entry after a failed connect/CLI auth.

    Marketplace MCP (has package dir): remove record + uninstall skills.
    Custom MCP: flip state back to ``registered`` so the user can retry/edit.

    ``wipe_credentials`` drops the stored tokens; pass it only when the server
    rejected them (auth failure). A timeout or an unreachable server must not
    destroy a correct token — wiping then forces connect_mcp's missing-token
    check to re-prompt.
    """
    n = str(name or "").strip()
    if not n:
        return
    try:
        if _resolve_package(n) is not None:
            from jiuwenswarm.server.runtime.mcp.skill_installer import (
                uninstall_mcp_skills,
            )
            from jiuwenswarm.server.runtime.mcp.state_store import (
                remove_mcp_record,
            )
            uninstall_mcp_skills(n)
            remove_mcp_record(n)
        else:
            from jiuwenswarm.server.runtime.mcp.state_store import (
                set_mcp_state,
            )
            set_mcp_state(n, state="registered")
        if wipe_credentials:
            _wipe_stored_credentials(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] rollback '%s' failed: %s", n, exc)


def settle_connecting_mcp(name: str, *, probe_ok: bool) -> None:
    """Apply a startup probe result to a ``connecting`` record.

    A live server is promoted to connected; a failed one is lowered to a
    retryable state so the card cannot stay on "connecting" forever. The
    conditional write leaves a connect that finished meanwhile untouched.
    """
    n = str(name or "").strip()
    if not n:
        return
    from jiuwenswarm.server.runtime.mcp.state_store import set_mcp_state_if

    target = "connected"
    if not probe_ok:
        try:
            is_custom = _resolve_package(n) is None
        except Exception:  # noqa: BLE001 - a broken package must not block settling
            is_custom = False
        target = "registered" if is_custom else "disconnected"
    try:
        set_mcp_state_if(n, expected="connecting", state=target)
    except Exception as exc:  # noqa: BLE001 - startup self-heal is best-effort
        logger.warning("[mcp.registry] settle connecting '%s' failed: %s", n, exc)


def _entry_missing_tokens(entry: dict[str, Any], store: Any) -> set[str]:
    """Collect ${VAR} placeholders not yet in the CredentialStore."""
    from jiuwenswarm.server.runtime.mcp.credential import extract_placeholders
    found = extract_placeholders(entry)
    if not found:
        return set()
    name = str(entry.get("name", "")).strip()
    stored = set(store.get_all(name).keys()) if name else set()
    return found - stored


def _cli_cred_tokens_stored(name: str) -> bool:
    """True when every token-schema required key is in the CredentialStore."""
    try:
        from jiuwenswarm.server.runtime.mcp.credential import (
            CredentialStore,
            required_tokens_from_schema,
        )
        keys = required_tokens_from_schema(name)
        if not keys:
            return False
        store = CredentialStore()
        stored = set(store.get_all(name).keys()) if name else set()
        return all(k in stored for k in keys)
    except Exception:  # noqa: BLE001
        return False


def _classify_install_failure(n: str, inst: Any) -> CliConnectError:
    """Map a failed CliDriver.install() onto a CliConnectError by cause.

    CLI binary missing → MCP_CLI_INCOMPLETE, runtime/package-manager missing →
    MCP_RUNTIME_MISSING, install_script_dep → MCP_INSTALL_SCRIPT_DEP, network
    stderr → MCP_INSTALL_NETWORK, else → MCP_CLI_INCOMPLETE.
    """
    runtime = inst.runtime or ""
    install_cmd = inst.install_cmd or ""
    if inst.error_kind == "binary_not_found":
        if getattr(inst, "cli_binary_missing", False):
            # The CLI's own versionCheck binary is absent: the CLI itself is
            # not installed. The actionable hint is the install command, not
            # "node is missing" (the runtime may be perfectly fine).
            return CliConnectError(
                CODE_CLI_INCOMPLETE,
                f"mcp '{n}' CLI binary not found on PATH; {inst.error}",
                runtime=runtime, install_cmd=install_cmd,
            )
        return CliConnectError(
            CODE_RUNTIME_MISSING,
            f"mcp '{n}' CLI runtime '{runtime or 'unknown'}' not found on PATH; {inst.error}",
            runtime=runtime, install_cmd=install_cmd,
        )
    if inst.error_kind == "install_script_dep":
        # Structured CliDriver signal; outranks the network-text heuristic.
        return CliConnectError(
            CODE_INSTALL_SCRIPT_DEP,
            f"mcp '{n}' CLI install script requires PowerShell but none was found; {inst.error}",
            runtime=runtime, install_cmd=install_cmd,
        )
    err_lower = (inst.error or "").lower()
    if any(marker in err_lower for marker in _NETWORK_ERR_MARKERS):
        return CliConnectError(
            CODE_INSTALL_NETWORK,
            f"mcp '{n}' CLI install failed (network): {inst.error}",
            runtime=runtime, install_cmd=install_cmd,
        )
    return CliConnectError(
        CODE_CLI_INCOMPLETE,
        f"mcp '{n}' CLI version check failed: got {inst.version!r}, "
        f"expected {inst.min_version!r}; {inst.error}",
        runtime=runtime, install_cmd=install_cmd,
    )


def _connect_cli(name: str, step_index: int, *, install_only: bool = False) -> dict[str, Any]:
    """Run install + version + auth steps for a CLI MCP.

    Returns an auth_required sentinel or a final result dict.
    """
    from jiuwenswarm.server.runtime.mcp.cli_driver import CliDriver

    n = str(name or "").strip()
    if was_connect_cancelled(n):
        # Cancelled while a previous step was still running — abort before
        # doing any more work; the handler returns the cancelled payload.
        return {"type": "cancelled", "name": n, "integration_type": "cli"}
    drv = CliDriver(n)
    inst = drv.install()
    if was_connect_cancelled(n):
        # Cancelled while the (possibly slow, network-bound) install ran.
        return {"type": "cancelled", "name": n, "integration_type": "cli"}
    if not inst.version_ok:
        raise _classify_install_failure(n, inst)
    steps_total = drv.auth_steps_count()
    idx = max(0, int(step_index))
    # First-connect fast path (idx == 0): probe status before launching any
    # auth step. If a prior login's token is still valid, skip the browser
    # OAuth entirely and finalize. Without this, every connect re-runs
    # ``dws auth login -y`` (pops a browser) even when the user is already
    # authenticated. Resume calls (idx > 0, from complete_cli_auth) already
    # checked status upstream and must not re-probe here.
    status = drv.status() if idx == 0 else None
    if idx == 0 and status.authenticated:
        return _finalize_cli(n, inst, install_only=install_only)
    # Zero-step env-token CLI MCPs (gitcode): the user provisioned the token
    # but ``auth status`` still reports unauthenticated, so the token is
    # invalid - wipe it and fail connect so the next attempt re-prompts.
    # OAuth CLIs (steps_total > 0), resume calls (idx > 0) and install_only
    # callers never reach this branch.
    env_token_rejected = (
        idx == 0
        and not install_only
        and steps_total == 0
        and drv.manifest.status_cmd
        and not status.authenticated
        and _cli_cred_tokens_stored(n)
    )
    if env_token_rejected:
        _wipe_stored_credentials(n)
        raise CliConnectError(
            CODE_CREDENTIALS_INVALID,
            f"mcp '{n}' token rejected by CLI auth status: {status.output[:200]}",
            runtime=inst.runtime or "",
        )
    if idx < steps_total:
        step = drv.auth_step(idx)
        if step.needs_user_action:
            # If the CLI binary opens the browser itself (authSuppressBrowser),
            # don't surface auth_url to the frontend — the frontend would open a
            # second tab (a duplicate of the one the CLI already opened).
            # CLIs that only print the URL (no suppress) need the frontend to
            # open it. The frontend opens the URL only when it's non-empty.
            auth_url = step.auth_url
            if auth_url and drv.manifest.auth_suppress_browser:
                auth_url = None
            return {
                "name": n,
                "integration_type": "cli",
                "auth_required": True,
                "step_index": idx,
                "steps_total": steps_total,
                "auth_url": auth_url,
                "auth_domain": step.auth_domain,
                "command": step.command,
                "install": {
                    "version": inst.version,
                    "min_version": inst.min_version,
                    "version_ok": inst.version_ok,
                },
            }
        if not step.succeeded:
            if step.error_kind == "binary_not_found":
                # auth command's binary missing = CLI not properly installed.
                raise CliConnectError(
                    CODE_CLI_INCOMPLETE,
                    f"mcp '{n}' auth step {idx} failed (CLI binary missing): {step.error}",
                    runtime=inst.runtime or "",
                    install_cmd=inst.install_cmd or "",
                )
            raise ValueError(f"mcp '{n}' auth step {idx} failed: {step.error}")
        return _connect_cli(n, idx + 1, install_only=install_only)
    return _finalize_cli(n, inst, install_only=install_only)


def _finalize_cli(name: str, install_result: Any, *, install_only: bool = False) -> dict[str, Any]:
    """Install bundled skills for a CLI MCP (form C).

    Pure CLI MCPs (feishu/dingtalk/zsxq/awesun/lovrabet) are NOT MCP servers —
    their CLI binary (e.g. lark-cli) exposes business-domain subcommands
    (docs/im/calendar/...) that a bundled SKILL.md teaches the agent to invoke
    via the exec/command tool. There is no ``mcp`` subcommand on these CLIs,
    so we do NOT register a stdio MCP entry.

    Hybrid packages that ship a real mcp.json with a ``command`` (e.g.
    cloudbase: ``npx -y @cloudbase/cloudbase-mcp``) DO register a stdio entry
    from that mcp.json — the cli.json is only for the auth prelude there.

    ``install_only``: skip skill copy entirely — ``skills`` stays empty and
    the state.json record carries no ``skills`` field, so
    ``connected_mcp_skill_dirs`` derives no scan dir and the agent never sees
    the MCP's skills. The CLI install + auth still ran above; this only
    suppresses the skill side-effects. Used when another feature manages
    skills itself.
    """
    from jiuwenswarm.server.runtime.mcp.skill_installer import (
        install_mcp_skills,
    )
    n = str(name or "").strip()
    if install_only:
        skills_installed: list[str] = []
    else:
        skills_installed = install_mcp_skills(n).get("installed", [])
        if skills_installed:
            _notify_asset_scan_operation()
    entry: dict[str, Any] | None = None
    mcp_cfg = _marketplace_mcp_cfg(n)
    # Only register an MCP server when the package explicitly declares one
    # via mcp.json's command field (hybrid CLI+MCP packages like cloudbase).
    # Pure CLI MCPs (no mcp.json, or mcp.json without command) expose tools
    # via skills + the CLI binary, not via MCP — registering a bogus
    # ``<bin> mcp`` stdio entry would fail at connect time.
    if mcp_cfg and mcp_cfg.get("command"):
        entry = build_config_entry(n)
        if entry is not None:
            # Hybrid CLI+MCP also writes the stdio entry to state.json. Write
            # as connecting, NOT connected: the MCP server is not loaded into
            # an agent session here. connecting lets get_mcp_servers merge the
            # entry, shows "connecting" on the frontend, and re-reads on
            # restart. _finalize_cli_auth flips to connected; session-level
            # loading is driven later by chat.send's ``mcp`` field
            # (reconcile_session_mcp), not by connect.
            from jiuwenswarm.server.runtime.mcp.state_store import (
                upsert_mcp_record,
            )
            upsert_mcp_record(
                n, entry, state="connecting",
                integration_type="cli", skills=skills_installed or None,
            )
    # Pure CLI (no mcp.json command) still needs a state.json record so
    # disconnect/enable/disable can find it; it carries skills, not an MCP entry.
    if entry is None:
        # A pure CLI has no MCP server — its bundled skills ARE the payload.
        # A zero-skill install (copy failed) must not be persisted: the handler
        # would promote connecting → connected and a restart re-reads a stale
        # "connected" record with no skills on disk. Fail the connect instead.
        if not install_only and not skills_installed:
            package = _resolve_package(n)
            if package is not None and package.skill_dirs:
                raise RuntimeError(
                    f"mcp '{n}' skill install produced no skills; "
                    f"refusing to connect"
                )
        from jiuwenswarm.server.runtime.mcp.state_store import (
            upsert_mcp_record,
        )
        upsert_mcp_record(
            n, {"name": n, "server_id_scope": f"mcp:{n}"},
            state="connecting",
            integration_type="cli", skills=skills_installed or None,
        )
    return {
        "name": n,
        "integration_type": "cli",
        "auth_required": False,
        "installed_skills": skills_installed,
        "install": {
            "version": install_result.version,
            "min_version": install_result.min_version,
            "version_ok": install_result.version_ok,
        },
        "mcp_entry": entry,
    }


def complete_cli_auth(name: str, step_index: int, *, install_only: bool = False) -> dict[str, Any]:
    """Resume a CLI connect after the user completed OAuth in browser.

    Polls status; on success advances to the next auth step or finalizes.
    Returns the same shape as :func:`_connect_cli`.
    """
    from jiuwenswarm.server.runtime.mcp.cli_driver import CliDriver

    n = str(name or "").strip()
    drv = CliDriver(n)
    idx = max(0, int(step_index))
    # Check status FIRST: some authWaitForExit CLIs (wecom-cli init, dws auth
    # login) don't exit promptly after the user completes OAuth in the browser
    # — the proc keeps running. Status is the authoritative signal; the proc's
    # liveness is only a fallback hint for CLIs whose status command can't tell.
    status = drv.status()
    if not status.authenticated:
        # Status says not authenticated — fall back to "still waiting" if the
        # auth proc is still running (the user may not have finished in browser).
        proc_done = drv.auth_proc_done()
        if proc_done is False:
            return {
                "name": n,
                "integration_type": "cli",
                "auth_required": True,
                "auth_pending": True,
                "step_index": idx,
                "output": "auth process still running",
            }
        return {
            "name": n,
            "integration_type": "cli",
            "auth_required": True,
            "auth_pending": True,
            "step_index": idx,
            "matched": status.matched,
            "output": status.output,
        }
    return _connect_cli(n, idx + 1, install_only=install_only)


def complete_oauth_callback(query: dict[str, Any]) -> bool:
    """Expose callback completion through the existing registered MCP facade."""
    from jiuwenswarm.server.runtime.mcp.oauth_flow import complete_oauth_flow

    return complete_oauth_flow(query)


async def complete_oauth_callback_async(query: dict[str, Any]) -> bool:
    """Async twin of :func:`complete_oauth_callback`.

    统一异步入口（``common.mcp_oauth.complete_oauth_flow_async`` 经本注入点
    取用）：本地实现经 ``to_thread`` 包装，避免在事件循环内做文件 IO；与
    gateway 侧 WS 远端实现（``gateway/routing/mcp_remote``）同签名互换。
    """
    import asyncio

    return await asyncio.to_thread(complete_oauth_callback, query)


def complete_host_oauth_auth(name: str) -> dict[str, Any]:
    """Finish a host-managed OAuth MCP connect after the callback succeeded.

    Reuses ``connect_mcp``'s marketplace tail: install bundled skills, persist
    the remote entry as ``connecting``, and return it for the live-connect probe.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    package = _resolve_package(n)
    if package is None or package.integration_type == "cli":
        raise ValueError(f"mcp '{n}' is not a host OAuth MCP")
    entry = build_config_entry(n)
    if entry is None:
        raise ValueError(f"mcp '{n}' has no usable mcp.json")
    skills = _install_bundled_skills_safe(n)
    from jiuwenswarm.server.runtime.mcp.state_store import (
        upsert_mcp_record,
    )
    upsert_mcp_record(
        n, entry, state="connecting",
        integration_type=package.integration_type, skills=skills or None,
    )
    result = dict(entry)
    result["installed_skills"] = skills
    return result


def _wipe_stored_credentials(n: str) -> None:
    """Delete the local CredentialStore token file for MCP ``n``.

    Called from the disconnect path (both custom and marketplace) so a
    disconnect severs the auth — the stored ``${VAR}`` tokens must not linger
    on disk after the user disconnects (reconnect re-prompts). Best-effort:
    a failure here must not strand the disconnect (state/skill cleanup already
    ran). Mirrors ``delete_custom_mcp``'s credential wipe.
    """
    try:
        from jiuwenswarm.server.runtime.mcp.oauth_flow import disconnect_oauth
        disconnect_oauth(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] wipe credentials '%s' failed: %s", n, exc)


def disconnect_mcp(name: str) -> dict[str, Any]:
    """Remove an MCP. For CLI form: unauth + remove skills first."""
    n = validate_mcp_name_path(name)
    from jiuwenswarm.server.runtime.mcp.state_store import (
        remove_mcp_record,
    )
    package = _resolve_package(n)
    if package is None:
        # Custom MCP: disconnect flips state connected -> registered (keeps the
        # definition so the user can re-connect without re-registering). The
        # handler calls apply_mcp_change(name, "remove") to tear down the MCP
        # server; here we just persist the softer disconnected state.
        from jiuwenswarm.server.runtime.mcp.state_store import (
            set_mcp_state, get_mcp_record,
        )
        rec = get_mcp_record(n)
        if rec is None:
            return {"name": n, "removed": False}
        set_mcp_state(n, state="registered")
        _wipe_stored_credentials(n)
        return {"name": n, "removed": True, "state": "registered"}
    itype = package.integration_type
    if itype == "cli":
        try:
            from jiuwenswarm.server.runtime.mcp.cli_driver import CliDriver
            drv = CliDriver(n)
            drv.unauth()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[mcp.registry] cli unauth '%s' failed: %s", n, exc)
    # Uninstall bundled skills for any type that has them. Previously only the
    # ``cli`` branch called this, so skill-only / remote-mcp / stdio-mcp MCPs
    # left orphaned ``mcp/skills/<name>/`` dirs and stale ``skill_configs``
    # entries behind after disconnect — the agent could still read those
    # skills. ``uninstall_mcp_skills`` is a no-op when no skills dir exists,
    # so pure remote MCPs without bundled skills are unaffected.
    try:
        from jiuwenswarm.server.runtime.mcp.skill_installer import (
            uninstall_mcp_skills,
        )
        uninstall_mcp_skills(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] skill uninstall '%s' failed: %s", n, exc)
    # Disconnect wipes the local CredentialStore token file
    # (mcp/credentials/<name>.json) — a disconnect severs the auth, so the
    # stored token must not linger on disk (reconnect re-prompts for it).
    # CLI unauth above clears the CLI-managed OAuth login state, which is a
    # separate credential store from these static ${VAR} tokens.
    _wipe_stored_credentials(n)
    removed = remove_mcp_record(n)
    return removed if removed is not None else {"name": n, "removed": False}


def register_custom_mcp(name: str, config: dict[str, Any]) -> dict[str, Any]:
    """Register a user-defined MCP server into state.json.

    Unlike marketplace MCPs this has no package on disk; the caller supplies
    transport/command/args/env or url/headers directly. The entry is written
    enabled with a ``mcp:<name>`` server_id_scope.
    """
    n = _validate_custom_name(name)
    # Reject names colliding with builtin marketplace dirs —
    # connect_mcp dispatches by dir existence, so builtins shadow customs.
    # Custom-vs-custom dupes are intentionally overwritten by upsert.
    if _resolve_package(n) is not None:
        raise McpRegistryError(
            CODE_NAME_CONFLICT,
            f"MCP name '{n}' conflicts with a builtin marketplace package; "
            f"choose a different name",
        )
    raw_transport = str(config.get("transport", "")).strip().lower()
    if raw_transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
        raise ValueError("transport must be one of stdio|sse|http|streamable-http")
    # Normalize to a value openjiuwen's MCP client registry accepts (sse/stdio/
    # streamable-http). 'http' is not a real openjiuwen client — map to
    # streamable-http so a custom remote MCP the user typed as "http" registers
    # instead of failing with "Unsupported MCP client type".
    transport = _normalize_transport(raw_transport, config)
    entry: dict[str, Any] = {"name": n, "transport": transport, "enabled": True, "server_id_scope": f"mcp:{n}"}
    if transport == "stdio":
        command = str(config.get("command", "")).strip()
        if not command:
            raise ValueError("stdio transport requires command")
        args = config.get("args")
        if isinstance(args, list):
            # Explicit args — command stays verbatim, args used as-is.
            entry["command"] = command
            entry["args"] = [str(a) for a in args]
        elif args is None or (isinstance(args, str) and not args.strip()):
            # No explicit args: if the command field holds the whole invocation
            # (e.g. "npx -y bing-cn-mcp"), split it into command + args. MCP's
            # stdio transport requires command to be just the binary and args
            # to be a list. A bare single-token command still gets args=[] so
            # downstream validation passes.
            parts = command.split()
            entry["command"] = parts[0]
            entry["args"] = parts[1:] if len(parts) > 1 else []
        else:
            # args is a non-empty string — wrap as a single-element list.
            entry["command"] = command
            entry["args"] = [str(args)]
        if isinstance(config.get("env"), dict):
            entry["env"] = {str(k): str(v) for k, v in config["env"].items()}
    else:
        url = str(config.get("url", "")).strip()
        if not url:
            raise ValueError("remote transport requires url")
        entry["url"] = url
        if isinstance(config.get("headers"), dict):
            entry["headers"] = {str(k): str(v) for k, v in config["headers"].items()}
        if isinstance(config.get("env"), dict):
            entry["env"] = {str(k): str(v) for k, v in config["env"].items()}
    # Optional enterprise fields: only touch when the caller sent the key, so
    # standalone register_custom payloads (no timeout / dynamic_token) keep
    # prior store values unchanged. Explicit null/"" clears via upsert.
    if "timeout_s" in config:
        if isinstance(config.get("timeout_s"), (int, float)) and int(config["timeout_s"]) > 0:
            entry["timeout_s"] = int(config["timeout_s"])
        else:
            entry["timeout_s"] = None
    if "dynamic_token_url" in config:
        entry["dynamic_token_url"] = str(config.get("dynamic_token_url") or "").strip() or None
    if "server_tls_verify" in config:
        verify = config["server_tls_verify"]
        entry["server_tls_verify"] = verify if isinstance(verify, bool) else None
    if "ssl_verify" in config:
        ssl_verify = config.get("ssl_verify")
        entry["ssl_verify"] = bool(ssl_verify) if isinstance(ssl_verify, bool) else None
    from jiuwenswarm.server.runtime.mcp.state_store import (
        get_mcp_record,
        upsert_mcp_record,
    )
    prior = get_mcp_record(n)
    was_connected = bool(prior and prior.get("state") == "connected")
    from time import time

    update_time = int(time() * 1000)
    upsert_mcp_record(
        n, entry, state="registered",
        integration_type="remote-mcp" if transport != "stdio" else "stdio-mcp",
        update_time=update_time,
    )
    entry["id"] = n
    entry["package_name"] = n
    entry["source"] = "local"
    entry["editable"] = True
    entry["update_time"] = update_time
    entry["was_connected"] = was_connected
    return entry


def delete_custom_mcp(name: str) -> dict[str, Any]:
    """Permanently delete a user-defined custom MCP — terminal counterpart to
    :func:`disconnect_mcp` (which keeps the record + tokens for reconnect).

    Wipes the state.json record, stored credentials, and bundled skills.
    Only ``source=customize`` MCPs are deletable — marketplace MCPs are driven
    by their package dir and would re-surface after a state-only delete.

    Live-server teardown is the handler's job (``apply_mcp_change(remove)``);
    this owns persistent cleanup only. Raises ``ValueError`` for built-in /
    empty name, ``KeyError`` when no state record exists.
    """
    n = validate_mcp_name_path(name)
    package = _resolve_package(n)
    if package is not None:
        package_root = getattr(package, "root", None)
        if package_root is not None and package_root.parent.name == _LOCAL_PACKAGES_SUBDIR:
            return delete_local_mcp_package(n)
        raise ValueError(f"MCP '{n}' is a built-in marketplace package and cannot be deleted")
    from jiuwenswarm.server.runtime.mcp.state_store import (
        get_mcp_record,
        remove_mcp_record,
    )
    rec = get_mcp_record(n)
    if rec is None:
        raise KeyError(f"mcp '{n}' not found in state")
    was_connected = str(rec.get("state", "") or "").strip() == "connected"
    remove_mcp_record(n)  # definition's only home (custom MCPs never write config.yaml)
    # Best-effort: a cred/perms error here must not strand the deletion.
    try:
        from jiuwenswarm.server.runtime.mcp.oauth_flow import disconnect_oauth
        disconnect_oauth(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] delete credentials '%s' failed: %s", n, exc)
    try:
        from jiuwenswarm.server.runtime.mcp.skill_installer import uninstall_mcp_skills
        uninstall_mcp_skills(n)  # no-op when no skills dir exists
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] skill uninstall '%s' failed: %s", n, exc)
    return {"name": n, "removed": True, "was_connected": was_connected}


def delete_local_mcp_package(name: str) -> dict[str, Any]:
    """Delete an uploaded MCP package under ``mcp_local`` and its local state."""
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    package = _resolve_package(n)
    if package is None:
        raise KeyError(f"mcp '{n}' not found")
    if package.root.parent.name != _LOCAL_PACKAGES_SUBDIR:
        raise ValueError(f"MCP '{n}' is not an uploaded local package")
    from jiuwenswarm.server.runtime.mcp.state_store import (
        get_mcp_record,
        remove_mcp_record,
    )

    rec = get_mcp_record(n)
    was_connected = bool(rec and rec.get("state") == "connected")
    try:
        from jiuwenswarm.server.runtime.mcp.oauth_flow import disconnect_oauth
        disconnect_oauth(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] delete credentials '%s' failed: %s", n, exc)
    try:
        from jiuwenswarm.server.runtime.mcp.skill_installer import uninstall_mcp_skills
        uninstall_mcp_skills(n)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[mcp.registry] skill uninstall '%s' failed: %s", n, exc)
    import shutil

    shutil.rmtree(package.root, ignore_errors=True)
    # A leftover directory keeps blocking re-import; report the failure instead of
    # dropping the record and claiming success.
    if package.root.exists():
        raise OSError(f"failed to delete MCP package directory: {n}")
    remove_mcp_record(n)
    return {"name": n, "removed": True, "was_connected": was_connected}


def save_mcp_credentials(name: str, tokens: dict[str, Any]) -> dict[str, Any]:
    """Persist user-supplied tokens for a form-B MCP (tianyancha/gildata/...).

    Tokens are written to the local CredentialStore keyed by MCP name; they
    are never echoed back. :func:`connect_mcp` reads them when resolving
    ``${VAR}`` placeholders at connect time.
    """
    from jiuwenswarm.server.runtime.mcp.credential import CredentialStore
    n = validate_mcp_name_path(name)
    if not isinstance(tokens, dict) or not tokens:
        raise ValueError("tokens (non-empty dict) is required")
    store = CredentialStore()
    for key, value in tokens.items():
        if value is None:
            continue
        store.save_token(n, str(key), str(value))
    return {"name": n, "saved_keys": sorted(str(k) for k in tokens.keys() if tokens[k] is not None)}

__all__ = [
    "list_marketplace_mcps",
    "get_mcp",
    "validate_mcp_name_path",
    "get_connector_catalog_display",
    "get_mcp_skills",
    "build_config_entry",
    "connect_mcp",
    "disconnect_mcp",
    "complete_cli_auth",
    "complete_oauth_callback",
    "complete_host_oauth_auth",
    "register_custom_mcp",
    "delete_custom_mcp",
    "save_mcp_credentials",
    "rollback_failed_connect",
    "settle_connecting_mcp",
    "CliConnectError",
    "McpRegistryError",
    "CODE_RUNTIME_MISSING",
    "CODE_INSTALL_NETWORK",
    "CODE_CLI_INCOMPLETE",
    "CODE_NAME_CONFLICT",
    "CODE_CREDENTIALS_INVALID",
    "CODE_INSTALL_SCRIPT_DEP",
]


# --------------------------------------------------------------------------- #
# common 注入点自注册：import 即注册，供 common 经
# ``common.external_providers.provider("mcp_registry")`` 反向取用（分层规则 R1）。
# --------------------------------------------------------------------------- #
def _register_common_provider() -> None:
    import sys

    from e2a.provider_domains import PROVIDER_DOMAIN_MCP_REGISTRY

    from jiuwenswarm.common.external_providers import register

    register(PROVIDER_DOMAIN_MCP_REGISTRY, sys.modules[__name__])


_register_common_provider()
