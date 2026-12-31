# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Agent_template / plugin package manager (catalog + lifecycle)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import tarfile
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlsplit

import aiofiles.os
import yaml

from jiuwenswarm.common.filesystem_paths import extended_path
from jiuwenswarm.common.paths import get_workspace_root_dir
from jiuwenswarm.common.paths import (
    get_agent_skills_dir,
    get_agent_workspace_dir,
)
from jiuwenswarm.common.utils import mask_sensitive
from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record
from jiuwenswarm.server.runtime.package_avatars import resolve_package_avatar_url
from jiuwenswarm.server.runtime.marketplace.hub_asset_installer import (
    install_hub_asset_package,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubAssetKind,
    HubAssetPort,
    HubAssetQuery,
    HubAssetSummary,
    HubDownloadRequest,
    HubSearchRequest,
    create_package_hub_port,
    hub_asset_matches_visible_query,
    verify_package_hub_tls,
)
from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
    HubInstallStateStore,
)
from jiuwenswarm.server.runtime.marketplace.hub_package_downloader import (
    HubPackageDownloader,
)
from jiuwenswarm.server.runtime.marketplace.listing import (
    CatalogResult,
    build_category_facets,
    filter_cards,
    normalize_sources,
    paginate,
    resolve_category,
    sort_cards,
    validate_list_params,
)

if TYPE_CHECKING:
    from openjiuwen.harness.resources import AgentTemplateCard, AgentTemplateSpec, RuntimeSpec

logger = logging.getLogger(__name__)


class AgentGroupPackageError(ValueError):
    """Validation or lookup failure with a stable AgentGroup error code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class AgentGroupConnectorsPending(AgentGroupPackageError):
    """The group definition is available, but its connectors are not ready."""

    detail_key = "agentManagement.group.states.connectorsPending"

    def __init__(self, pending: list[str]) -> None:
        super().__init__(f"connector not connected: {', '.join(pending)}", "AGENT_GROUP_CONNECTORS_PENDING")
        self.pending_connectors = pending


_CATALOG_PREVIEWABLE_EXTS: frozenset[str] = frozenset(
    {".md", ".mdx", ".json", ".py", ".pdf"}
)
_MAX_PREVIEW_FILE_BYTES = 1 * 1024 * 1024
_PREVIEW_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"authorization|auth[_-]?(?:code|token)|credential|private[_-]?key|"
    r"user[_-]?id|project[_-]?id|amap[_-]?key|map[_-]?ak)"
)
_PREVIEW_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?"
    r"-----END [^-\r\n]*PRIVATE KEY-----",
    re.DOTALL,
)
_MAX_IMPORT_FILE_COUNT = 10_000
_MAX_IMPORT_TOTAL_BYTES = 512 * 1024 * 1024
_MAX_IMPORT_PATH_DEPTH = 32
_AVATAR_MIME = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_AGENT_TEMPLATE_KIND = "agent_templates"
_AGENT_GROUP_KIND = "agent_groups"
_PLUGIN_PACKAGE_KIND = "plugin_packages"
_HUB_PREVIEW_ARCHIVE_LIMIT = 8
_EXTERNAL_HARNESS_PROVIDERS = frozenset({"claudecode", "codex"})
_EXTERNAL_HARNESS_UNSUPPORTED_FIELDS = ("tools", "rails", "subagents")
_EXTERNAL_HARNESS_TAG = {"zh": "三方Harness", "en": "External Harness"}


class _HubPreviewArchive(NamedTuple):
    body: bytes
    package_root: str


_HUB_PREVIEW_ARCHIVES: OrderedDict[tuple[str, str, str, bool], _HubPreviewArchive] = OrderedDict()


def _create_package_hub_downloader(
    kind: HubAssetKind, *, retry_transient_errors: bool = False
) -> HubPackageDownloader:
    return HubPackageDownloader(
        verify=verify_package_hub_tls(kind),
        retry_transient_errors=retry_transient_errors,
    )


def reject_package_name(name: Any, kind: str) -> str:
    """Reject empty, dotted, separator, or absolute package names."""
    raw = str(name or "").strip()
    if not raw:
        error = f"invalid {kind} name: empty"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    if raw in (".", ".."):
        error = f"invalid {kind} name: {raw}"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    if raw.startswith("."):
        error = f"invalid {kind} name (hidden): {raw}"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    if "/" in raw or "\\" in raw:
        error = f"invalid {kind} name (path separator): {raw}"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    if Path(raw).is_absolute() or PureWindowsPath(raw).is_absolute():
        error = f"invalid {kind} name (absolute): {raw}"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    # "C:name" is drive-relative on Windows and replaces the base path on join.
    if PureWindowsPath(raw).drive:
        error = f"invalid {kind} name (drive): {raw}"
        if kind == "agent_group":
            raise AgentGroupPackageError(error, "AGENT_GROUP_NAME_INVALID")
        raise ValueError(error)
    return raw


def _resources_plugins_root() -> Path | None:
    """Return package resources/.../plugins if present."""
    current = Path(__file__).resolve()
    for parent in current.parents:
        candidate = parent / "resources" / "agent" / "workspace" / "plugins"
        if candidate.is_dir():
            return candidate
    return None


def get_equipment_resources_agent_templates_dir() -> Path | None:
    """Return package resources agent_templates dir, or None if absent."""
    root = _resources_plugins_root()
    if root is None:
        return None
    path = root / _AGENT_TEMPLATE_KIND
    return path if path.is_dir() else None


def get_equipment_resources_agent_groups_dir() -> Path | None:
    """Return package resources agent_groups dir, or None if absent."""
    root = _resources_plugins_root()
    if root is None:
        return None
    path = root / _AGENT_GROUP_KIND
    return path if path.is_dir() else None


def get_equipment_resources_plugin_packages_dir() -> Path | None:
    """Return package resources plugin_packages dir, or None if absent."""
    root = _resources_plugins_root()
    if root is None:
        return None
    path = root / _PLUGIN_PACKAGE_KIND
    return path if path.is_dir() else None


def _is_previewable_file(rel_posix: str) -> bool:
    """Return whether a package-relative file can be rendered by the frontend."""
    if not rel_posix:
        return False
    parts = rel_posix.split("/")
    if any(part.startswith(".") for part in parts):
        return False
    return Path(rel_posix).suffix.lower() in _CATALOG_PREVIEWABLE_EXTS


def _redact_preview_content(content: str, suffix: str) -> str:
    """Mask credentials and PII before preview content reaches the browser."""
    def redact_text(text: str) -> str:
        text = _PREVIEW_PRIVATE_KEY_PATTERN.sub("******", text)
        redacted: list[str] = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            separators = [index for index in (body.find(":"), body.find("=")) if index >= 0]
            if separators:
                index = min(separators)
                if _PREVIEW_SENSITIVE_KEY_PATTERN.search(body[:index]):
                    redacted.append(f"{body[: index + 1]} ******{ending}")
                    continue
            redacted.append(mask_sensitive(line))
        return "".join(redacted)

    if suffix.lower() != ".json":
        return redact_text(content)
    try:
        value = json.loads(content)
    except ValueError:
        return redact_text(content)

    def redact(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                key: (
                    "******"
                    if _PREVIEW_SENSITIVE_KEY_PATTERN.search(str(key))
                    else redact(child)
                )
                for key, child in item.items()
            }
        if isinstance(item, list):
            return [redact(child) for child in item]
        if isinstance(item, str):
            return mask_sensitive(item)
        return item

    return json.dumps(redact(value), ensure_ascii=False, indent=2)


def read_package_manifest(pkg_dir: Path) -> dict | None:
    """Parse package manifest.json, or None if missing/corrupt."""
    manifest_path = pkg_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def read_plugin_package_config(pkg_dir: Path) -> dict[str, Any]:
    """Read optional package-local YAML and reject paths outside the package."""
    root = pkg_dir.resolve()
    path = (root / "config.yaml").resolve()
    if not path.is_relative_to(root):
        raise ValueError("Plugin config.yaml must stay inside the package")
    if not path.is_file():
        return {}
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(config, dict):
        raise ValueError("Plugin configuration must be a mapping")
    return config


def agent_template_runtime(
    manifest: AgentTemplateSpec | AgentTemplateCard | dict[str, Any],
) -> RuntimeSpec | None:
    """Return one normalized, installable External Harness runtime declaration.

    Accepts the loaded spec, openjiuwen's manifest card (provider name and
    ``runtime.config`` only — no full package load), or a raw manifest dict.
    Which providers this host runs is host policy, checked here.
    """
    from openjiuwen.harness.resources import AgentTemplateCard, AgentTemplateSpec, RuntimeSpec

    if isinstance(manifest, AgentTemplateSpec):
        runtime = manifest.runtime
    elif isinstance(manifest, AgentTemplateCard):
        runtime = (
            None
            if manifest.runtime == "native"
            else RuntimeSpec.model_validate(
                {"provider_name": manifest.runtime_provider or "", "config": manifest.runtime_config}
            )
        )
    elif isinstance(manifest, dict):
        raw_runtime = manifest.get("runtime")
        if (
            isinstance(raw_runtime, dict)
            and raw_runtime.get("provider_name") not in _EXTERNAL_HARNESS_PROVIDERS
        ):
            allowed = ", ".join(sorted(_EXTERNAL_HARNESS_PROVIDERS))
            raise ValueError(
                f"runtime.provider_name must be one of: {allowed}; got {raw_runtime.get('provider_name')!r}"
            )
        runtime = None if raw_runtime is None else RuntimeSpec.model_validate(raw_runtime)
    else:
        raise TypeError("agent template manifest must be AgentTemplateSpec or dict")

    if runtime is None:
        return None
    if runtime.provider_name not in _EXTERNAL_HARNESS_PROVIDERS:
        allowed = ", ".join(sorted(_EXTERNAL_HARNESS_PROVIDERS))
        raise ValueError(
            f"runtime.provider_name must be one of: {allowed}; got {runtime.provider_name!r}"
        )
    return runtime


def _validate_agent_template_runtime_package(package_dir: Path) -> None:
    """Validate runtime-only constraints before an expert package is installed."""
    manifest = read_package_manifest(package_dir)
    if manifest is None:
        raise ValueError(
            f"agent_template package missing/corrupt manifest.json: {package_dir.name}"
        )
    runtime = agent_template_runtime(manifest)
    if runtime is None:
        return
    for field_name in _EXTERNAL_HARNESS_UNSUPPORTED_FIELDS:
        if manifest.get(field_name):
            raise ValueError(
                f"External Harness agent_template does not support manifest field {field_name!r}"
            )

    from openjiuwen.harness.resources import load_agent_template_package

    spec = load_agent_template_package(package_dir / "manifest.json")
    agent_template_runtime(spec)


def _source_from_pkg_dir(pkg_dir: Path) -> str:
    """Derive API source from ownership directory (built_in → builtin)."""
    parent = pkg_dir.parent.name
    if parent == "built_in":
        return "builtin"
    return "local"


def _i18n(value: Any, fallback: str = "") -> dict[str, str]:
    """Normalize a display string/dict into {zh, en}."""
    if isinstance(value, dict):
        zh = value.get("zh")
        en = value.get("en")
        zh_s = str(zh) if zh not in (None, "") else (str(en) if en not in (None, "") else fallback)
        en_s = str(en) if en not in (None, "") else (str(zh) if zh not in (None, "") else fallback)
        return {"zh": zh_s, "en": en_s}
    if isinstance(value, str) and value:
        return {"zh": value, "en": value}
    return {"zh": fallback, "en": fallback}


def _persona_face(instruction: Any) -> tuple[str, str]:
    """(text, source key) of the face cards show; key is "" for plain strings."""
    if isinstance(instruction, str):
        return instruction, ""
    if isinstance(instruction, dict):
        for key in ("zh", "cn", "en"):
            value = instruction.get(key)
            if isinstance(value, str) and value.strip():
                return value, key
        for key, value in instruction.items():
            if isinstance(value, str) and value.strip():
                return value, str(key)
    return "", ""


def _instruction_as_persona_text(instruction: Any) -> str:
    """Card ``persona`` stays a plain string; pick zh/cn then en from a map."""
    return _persona_face(instruction)[0]


_AGENT_RULE_LANG_SLOTS = frozenset({"zh", "en", "cn"})


def _is_agent_rule_markdown(path: Path) -> bool:
    """``AGENT.md`` or ``AGENT.{zh|en}.md`` (legacy ``AGENT.cn.md``) at a member root."""
    if path.name == "AGENT.md":
        return path.is_file()
    if path.suffix.lower() != ".md":
        return False
    stem = path.stem
    if not stem.startswith("AGENT."):
        return False
    token = stem[len("AGENT."):].strip().lower()
    return token in _AGENT_RULE_LANG_SLOTS and path.is_file()


def _agent_rule_markdown_paths(pkg_dir: Path) -> list[Path]:
    """Leader/member rule files recognized by the bilingual AgentGroup contract."""
    try:
        entries = list(pkg_dir.iterdir())
    except OSError:
        return []
    return sorted(
        (path for path in entries if _is_agent_rule_markdown(path)),
        key=lambda path: path.name,
    )


def _manifest_display_description(manifest: dict[str, Any]) -> dict[str, str]:
    """UI short copy: ``display_description`` with ``description`` fallback (agent_template)."""
    description = manifest.get("description")
    fallback = description.strip() if isinstance(description, str) else ""
    return _i18n(manifest.get("display_description"), fallback)


def _resolve_agent_group_member_display_name_i18n(
    package_dir: Path,
    member_id: str,
    *,
    fallback: Any = "",
) -> dict[str, str]:
    """Resolve one AgentGroup member's localized display name.

    AgentGroup member manifests use ``name`` as the stable package/template
    identifier and may carry the user-facing localized value separately in
    ``display_name``.  Prefer the latter while retaining the legacy ``name``
    fallback used by older groups.
    """
    member_card = _agent_group_member_card(package_dir, member_id)
    raw_display_name = member_card.display_name if member_card is not None else ""
    if raw_display_name in ("", {}):
        raw_display_name = member_card.name if member_card is not None else ""
    if raw_display_name in ("", {}):
        raw_display_name = fallback
    fallback_text = fallback if isinstance(fallback, str) else ""
    return _i18n(raw_display_name, fallback_text)


def _agent_group_member_card(package_dir: Path, member_id: str) -> AgentTemplateCard | None:
    """openjiuwen's manifest card of one AgentGroup member; ``None`` when unreadable.

    Read synchronously: Team assembly and the group catalog that need it run
    synchronously. The manifest rules are openjiuwen's either way.
    """
    from openjiuwen.harness.resources.template_card import load_agent_template_card

    try:
        return load_agent_template_card(package_dir / "agents" / member_id / "manifest.json")
    except ValueError:
        return None


def resolve_agent_group_member_display_name(
    package_dir: Path,
    member_id: str,
    *,
    fallback: str = "",
) -> str:
    """Resolve one AgentGroup member's Chinese-compatible display name.

    Keep the existing string-returning helper for Team assembly.  Leader
    identity snapshots use the localized helper above so the English value is
    not discarded at the session boundary.
    """
    return _resolve_agent_group_member_display_name_i18n(
        package_dir,
        member_id,
        fallback=fallback,
    ).get("zh", "").strip()


def _marketplace_index(entries: list[dict]) -> dict[str, dict]:
    """Index marketplace entries by id."""
    out: dict[str, dict] = {}
    for entry in entries:
        pkg_id = entry.get("id")
        if isinstance(pkg_id, str) and pkg_id:
            out[pkg_id] = entry
    return out


def _read_readme_details(pkg_dir: Path) -> str:
    """Return README.md text, or empty string."""
    readme = pkg_dir / "README.md"
    if not readme.is_file():
        return ""
    try:
        return readme.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _read_agent_template_persona(pkg_dir: Path) -> str:
    """Return persona markdown; prefer zh/cn then en (dirs, suffixes, then flat)."""
    persona_dir = pkg_dir / "persona"
    if not persona_dir.is_dir():
        return ""

    def _read_text(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    for lang in ("zh", "cn", "en"):
        lang_dir = persona_dir / lang
        if not lang_dir.is_dir():
            continue
        for entry in sorted(lang_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and entry.suffix.lower() == ".md":
                text = _read_text(entry)
                if text is not None:
                    return text

    for token in ("zh", "cn", "en"):
        matches = sorted(
            (path for path in persona_dir.glob(f"*.{token}.md") if path.is_file()),
            key=lambda path: path.name,
        )
        for path in matches:
            text = _read_text(path)
            if text is not None:
                return text

    for entry in sorted(persona_dir.iterdir(), key=lambda p: p.name):
        if not (entry.is_file() and entry.suffix.lower() == ".md"):
            continue
        stem = entry.stem
        if "." in stem and stem.rsplit(".", 1)[-1].lower() in _AGENT_RULE_LANG_SLOTS:
            continue
        text = _read_text(entry)
        if text is not None:
            return text
    return ""


def _parse_skill_frontmatter_text(text: str) -> dict[str, Any]:
    """Parse SKILL.md YAML frontmatter text for name/description (best-effort)."""
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
    if not match:
        return {}
    fm_text = match.group(1)
    try:
        loaded = yaml.safe_load(fm_text)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        logger.debug(
            "SKILL.md frontmatter YAML parse failed, falling back to line parser",
            exc_info=True,
        )
    meta: dict[str, Any] = {}
    for line in fm_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, val = line.partition(":")
        meta[key.strip()] = val.strip().strip("'\"")
    return meta


def _parse_skill_frontmatter(skill_md: Path) -> dict[str, Any]:
    """Parse SKILL.md YAML frontmatter for name/description (best-effort)."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    return _parse_skill_frontmatter_text(text)


def _skill_id_from_spec(spec: Any) -> str | None:
    """Extract skill id (directory basename) from a manifest skills entry."""
    if isinstance(spec, str) and spec.strip():
        return Path(spec.strip()).name or None
    if isinstance(spec, dict):
        raw = spec.get("dir") or spec.get("id") or ""
        if isinstance(raw, str) and raw.strip():
            return Path(raw.strip()).name or None
    return None


def _read_package_text(pkg_dir: Path, rel: str) -> str | None:
    path = pkg_dir.joinpath(*PurePosixPath(rel).parts)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None


def _map_skills_with_reader(manifest: dict, read_text: Any) -> list[dict]:
    """Map manifest skills → ability cards using a package-relative text reader."""
    specs = manifest.get("skills")
    if not isinstance(specs, list):
        return []
    cards: list[dict] = []
    for spec in specs:
        skill_id = _skill_id_from_spec(spec)
        if not skill_id:
            continue
        text = read_text(f"skills/{skill_id}/SKILL.md")
        meta = _parse_skill_frontmatter_text(text) if text else {}
        name = meta.get("name") if isinstance(meta.get("name"), str) else skill_id
        desc = meta.get("description")
        if not isinstance(desc, str):
            desc = ""
        cards.append(
            {
                "id": skill_id,
                "displayName": _i18n(name, skill_id),
                "displayDescription": _i18n(desc),
                "avatar": "",
            }
        )
    return cards


def _map_skills(pkg_dir: Path, manifest: dict) -> list[dict]:
    """Map manifest skills → ability cards (id from dir name)."""
    return _map_skills_with_reader(
        manifest, lambda rel: _read_package_text(pkg_dir, rel)
    )


def _map_class_entries(manifest: dict, key: str) -> list[dict]:
    """Map tools/rails entries (class + display*) → ability cards."""
    specs = manifest.get(key)
    if not isinstance(specs, list):
        return []
    cards: list[dict] = []
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        entry_id = spec.get("class") or spec.get("id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            continue
        cards.append(
            {
                "id": entry_id.strip(),
                "displayName": _i18n(
                    spec.get("display_name"), entry_id.strip()
                ),
                "displayDescription": _i18n(spec.get("display_description")),
            }
        )
    return cards


def _connector_display(name: str) -> tuple[dict[str, str], dict[str, str]]:
    """Resolve connector marketplace displayName/description ({zh,en})."""
    try:
        from jiuwenswarm.server.runtime.mcp.registry import (
            get_connector_catalog_display,
        )

        return get_connector_catalog_display(name)
    except Exception:  # noqa: BLE001 — show must not fail if MCP catalog is unavailable
        logger.debug("connector display lookup failed for %s", name, exc_info=True)
        return _i18n(name, name), _i18n("")


def _map_mcps_with_reader(manifest: dict, read_text: Any) -> list[dict]:
    """Map mcps from manifest using a package-relative text reader."""
    cards: list[dict] = []
    seen: set[str] = set()

    def _add(
        mcp_id: str,
        display_name: Any = None,
        display_desc: Any = None,
        *,
        kind: str = "package",
    ) -> None:
        if not mcp_id or mcp_id in seen:
            return
        seen.add(mcp_id)
        cards.append(
            {
                "id": mcp_id,
                "displayName": _i18n(display_name, mcp_id),
                "displayDescription": _i18n(display_desc),
                "kind": kind,
            }
        )

    def _add_from_mcp_text(text: str | None) -> None:
        if not text:
            return
        try:
            data = json.loads(text)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        mcp_servers = data.get("mcpServers")
        if isinstance(mcp_servers, dict):
            for name in mcp_servers:
                if isinstance(name, str) and name.strip():
                    _add(name.strip(), name.strip())
            return
        servers = data.get("servers")
        if isinstance(servers, list):
            for server in servers:
                if not isinstance(server, dict):
                    continue
                mcp_id = server.get("server_id") or server.get("name")
                if isinstance(mcp_id, str) and mcp_id.strip():
                    _add(mcp_id.strip(), mcp_id.strip(), server.get("description"))

    specs = manifest.get("mcps")
    if not isinstance(specs, list):
        return cards
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        connector = spec.get("connector")
        if isinstance(connector, str) and connector.strip():
            name = connector.strip()
            dn, dd = _connector_display(name)
            override_name = spec.get("display_name")
            override_desc = spec.get("display_description")
            if override_name not in (None, ""):
                dn = override_name
            if override_desc not in (None, ""):
                dd = override_desc
            _add(name, dn, dd, kind="connector")
            continue
        mcp_id = spec.get("id") or spec.get("server_id") or spec.get("name")
        if isinstance(mcp_id, str) and mcp_id.strip():
            _add(
                mcp_id.strip(),
                spec.get("display_name"),
                spec.get("display_description"),
            )
            continue
        file_ref = spec.get("file")
        if isinstance(file_ref, str) and file_ref.strip():
            _add_from_mcp_text(read_text(file_ref.replace("\\", "/")))
            continue
        dir_ref = spec.get("dir")
        if isinstance(dir_ref, str) and dir_ref.strip():
            prefix = dir_ref.strip().replace("\\", "/").rstrip("/")
            for filename in ("mcp.json", "mcps.json"):
                text = read_text(f"{prefix}/{filename}")
                if text is not None:
                    _add_from_mcp_text(text)
                    break
    return cards


def _map_mcps(pkg_dir: Path, manifest: dict) -> list[dict]:
    """Map mcps from manifest: package ``file``/``dir`` plus host ``connector`` deps."""
    return _map_mcps_with_reader(
        manifest, lambda rel: _read_package_text(pkg_dir, rel)
    )


def _connector_names_from_manifest(manifest: dict) -> list[str]:
    """Deduplicate non-empty ``mcps[].connector`` names (same rules as install gate)."""
    specs = manifest.get("mcps")
    if specs is None:
        return []
    if not isinstance(specs, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for spec in specs:
        if not isinstance(spec, dict) or "connector" not in spec:
            continue
        connector = spec.get("connector")
        if not isinstance(connector, str) or not connector.strip():
            continue
        name = connector.strip()
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _package_connection_state(manifest: dict, *, installed: bool) -> str:
    """Aggregate package-level MCP connection_state for list/show cards."""
    return _connection_state(_connector_names_from_manifest(manifest), installed=installed)


def _connection_state(names: list[str] | tuple[str, ...], *, installed: bool) -> str:
    """Aggregate MCP connection_state over a package's connector names.

    No connectors → mirrors ``installed`` (connected if installed else disconnected).
    With connectors → AND over ``get_mcp_record`` states: any ``connecting`` wins;
    all ``connected`` → connected; otherwise disconnected.
    """
    if not names:
        return "connected" if installed else "disconnected"
    any_connecting = False
    all_connected = True
    for name in names:
        rec = get_mcp_record(name)
        state = rec.get("state") if isinstance(rec, dict) else None
        if state == "connecting":
            any_connecting = True
            all_connected = False
        elif state != "connected":
            all_connected = False
    if any_connecting:
        return "connecting"
    if all_connected:
        return "connected"
    return "disconnected"


def _package_avatar_file(pkg_dir: Path, raw: Any) -> tuple[Path, str] | None:
    if not isinstance(raw, str):
        return None
    rel = raw.strip().replace("\\", "/")
    if not rel or PureWindowsPath(rel).anchor or ".." in PurePosixPath(rel).parts:
        return None
    mime = _AVATAR_MIME.get(Path(rel).suffix.lower())
    if mime is None:
        return None
    try:
        root = pkg_dir.resolve()
        full = (pkg_dir / rel).resolve()
        full.relative_to(root)
        if full.is_file():
            return full, mime
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _avatar_data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _resolve_package_avatar(pkg_dir: Path, manifest: dict) -> str:
    """Inline manifest avatar as a data URL so the frontend can render <img src>."""
    avatar = _package_avatar_file(pkg_dir, manifest.get("avatar"))
    if avatar is None:
        return ""
    path, mime = avatar
    try:
        return _avatar_data_url(path.read_bytes(), mime)
    except OSError:
        return ""


def resolve_package_avatar_thumbnail(pkg_dir: Path, reference: str) -> str:
    """Return a package avatar small enough to replay from a roster event."""
    from .marketplace.hub_avatar_cache import MAX_INPUT_BYTES, MAX_THUMBNAIL_BYTES, thumbnail

    avatar = _package_avatar_file(pkg_dir, reference)
    if avatar is None:
        return ""
    path, mime = avatar
    limit = MAX_THUMBNAIL_BYTES if mime == "image/svg+xml" else MAX_INPUT_BYTES
    try:
        with path.open("rb") as image:
            data = image.read(limit + 1)
        if not data or len(data) > limit:
            return ""
        if mime == "image/svg+xml":
            return _avatar_data_url(data, mime)
        return thumbnail(data)
    except Exception:  # noqa: BLE001 - avatar I/O or decoding must not fail delegation
        return ""


def _resolve_plugin_card_avatar(pkg_dir: Path, manifest: dict, *, source: str) -> str:
    avatar = _resolve_package_avatar(pkg_dir, manifest)
    if avatar or source != "builtin" or manifest.get("package_type") != "plugin":
        return avatar
    # The copied package may predate the bundled icon. Keep installed files intact.
    resources_root = _resources_root(_PLUGIN_PACKAGE_KIND)
    if resources_root is None:
        return ""
    resource_dir = resources_root / pkg_dir.name
    resource_manifest = read_package_manifest(resource_dir)
    if resource_manifest is None or resource_manifest.get("package_type") != "plugin":
        return ""
    return _resolve_package_avatar(resource_dir, resource_manifest)


def _plugin_update_time(
    pkg_dir: Path, manifest: dict, marketplace: dict | None
) -> int:
    """Content update time: marketplace entry, manifest, then manifest.json mtime."""
    from jiuwenswarm.server.runtime.marketplace.listing import normalize_timestamp

    if isinstance(marketplace, dict):
        if "update_time" in marketplace:
            parsed = normalize_timestamp(marketplace.get("update_time"))
            if parsed:
                return parsed
        else:
            # Older entries have no content timestamp; updated_at_ns is the only
            # legacy signal. New entries always carry update_time, including 0,
            # so this fallback must not treat a status write as content time.
            parsed = normalize_timestamp(marketplace.get("updated_at_ns"))
            if parsed:
                return parsed
    parsed = normalize_timestamp(manifest.get("update_time"))
    if parsed:
        return parsed
    try:
        return (pkg_dir / "manifest.json").stat().st_mtime_ns // 1_000_000
    except OSError:
        return 0


def _plugin_i18n_text(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {
            "zh": str(value.get("zh") or ""),
            "en": str(value.get("en") or ""),
        }
    text = str(value or "")
    return {"zh": text, "en": text}


def _plugin_tags_i18n(tags: Any) -> list[dict[str, str]]:
    if not isinstance(tags, list):
        return []
    result: list[dict[str, str]] = []
    for tag in tags:
        if isinstance(tag, dict):
            result.append(
                {"zh": str(tag.get("zh") or ""), "en": str(tag.get("en") or "")}
            )
        elif isinstance(tag, str) and tag.strip():
            result.append({"zh": tag.strip(), "en": tag.strip()})
    return result


def _build_list_card(
    pkg_dir: Path,
    *,
    package_type: str,
    source: str,
    marketplace: dict | None,
    installed: bool | None = None,
    include_team_compatibility: bool = False,
) -> dict | None:
    """Build one plugin list card with marketplace status overlay.

    AgentTemplate cards come from openjiuwen's manifest card instead
    (``_build_agent_template_list_card``).
    """
    manifest = read_package_manifest(pkg_dir)
    if manifest is None or manifest.get("package_type") != package_type:
        return None
    category = manifest.get("category")
    public_source = source
    if (
        package_type == _PLUGIN_PACKAGE_KIND
        and isinstance(marketplace, dict)
        and marketplace.get("source") == "hub"
    ):
        # Hub installs live under the local root; the ledger entry carries provenance.
        public_source = "hub"
    display_name_i18n = _plugin_i18n_text(manifest.get("display_name") or pkg_dir.name)
    description_i18n = _plugin_i18n_text(
        _manifest_display_description(manifest)
        if package_type == "agent_template"
        else (manifest.get("display_description") or "")
    )
    tags = manifest.get("tags") if isinstance(manifest.get("tags"), list) else []
    card: dict[str, Any] = {
        "id": pkg_dir.name,
        "packageName": pkg_dir.name,
        "package_name": pkg_dir.name,
        "displayName": manifest.get("display_name") or pkg_dir.name,
        "display_name": display_name_i18n["zh"]
        or display_name_i18n["en"]
        or pkg_dir.name,
        "display_name_i18n": display_name_i18n,
        "displayDescription": (
            _manifest_display_description(manifest)
            if package_type == "agent_template"
            else (manifest.get("display_description") or {})
        ),
        "description": description_i18n["zh"] or description_i18n["en"],
        "description_i18n": description_i18n,
        "category": category if isinstance(category, str) else "",
        "tags": tags,
        "tags_i18n": _plugin_tags_i18n(tags),
        "source": public_source,
        "editable": public_source == "local",
        "update_time": _plugin_update_time(pkg_dir, manifest, marketplace),
        "avatar": _resolve_plugin_card_avatar(pkg_dir, manifest, source=source),
    }
    if installed is not None:
        card["installed"] = installed
    elif marketplace is not None:
        card["installed"] = bool(marketplace.get("installed", False))
    else:
        card["installed"] = False
    card["connection_state"] = _package_connection_state(
        manifest, installed=bool(card["installed"])
    )
    return card


async def _build_agent_template_list_card(
    pkg_dir: Path,
    *,
    source: str,
    marketplace: dict | None,
    include_team_compatibility: bool = False,
) -> dict | None:
    """Build one expert list card from openjiuwen's manifest card (display fields only)."""
    from openjiuwen.harness.resources import read_agent_template_card

    try:
        manifest_card = await read_agent_template_card(pkg_dir / "manifest.json")
    except ValueError:
        return None
    card_description = getattr(manifest_card, "description", "")
    card_description = card_description.strip() if isinstance(card_description, str) else ""
    card: dict[str, Any] = {
        "id": pkg_dir.name,
        "displayName": manifest_card.display_name or pkg_dir.name,
        "displayDescription": _i18n(manifest_card.display_description, card_description),
        "category": manifest_card.category,
        "tags": list(manifest_card.tags),
        "source": source,
        "avatar": resolve_package_avatar_url(manifest_card.avatar, package_dir=pkg_dir),
    }
    card["installed"] = bool(marketplace.get("installed", False)) if marketplace is not None else False
    card["connection_state"] = _connection_state(manifest_card.connectors, installed=bool(card["installed"]))
    if include_team_compatibility:
        card["teamCompatible"] = await _agent_template_team_compatibility(pkg_dir)
    if manifest_card.runtime_provider:
        card["runtime"] = {"provider_name": manifest_card.runtime_provider}
    return card


async def _agent_template_team_compatibility(pkg_dir: Path) -> dict[str, bool]:
    """Expose the same Team compatibility checks used during group creation."""
    try:
        from openjiuwen.harness.resources import aload_agent_template_package

        await aload_agent_template_package(pkg_dir / "manifest.json")
    except (OSError, TypeError, ValueError):
        return {"leader": False, "member": False}
    return {
        "leader": True,
        "member": not bool(_agent_rule_markdown_paths(pkg_dir)),
    }


def _build_show_card(
    pkg_dir: Path,
    *,
    package_type: str,
    marketplace: dict | None,
    source: str | None = None,
    installed: bool | None = None,
) -> dict | None:
    """Build one show/detail card (no components; skills/tools/rails/mcps mapped)."""
    manifest = read_package_manifest(pkg_dir)
    if manifest is None or manifest.get("package_type") != package_type:
        return None
    resolved_source = source if source is not None else _source_from_pkg_dir(pkg_dir)
    public_source = resolved_source
    if (
        package_type == _PLUGIN_PACKAGE_KIND
        and isinstance(marketplace, dict)
        and marketplace.get("source") == "hub"
    ):
        public_source = "hub"
    version = manifest.get("version")
    tags = manifest.get("tags")
    details = _read_readme_details(pkg_dir)
    if package_type == "agent_template":
        description = manifest.get("description")
        details = description if isinstance(description, str) else ""
    display_description = (
        _manifest_display_description(manifest)
        if package_type == "agent_template"
        else (manifest.get("display_description") or {})
    )
    card: dict[str, Any] = {
        "id": pkg_dir.name,
        "packageName": pkg_dir.name,
        "package_name": pkg_dir.name,
        "displayName": manifest.get("display_name") or pkg_dir.name,
        "displayDescription": display_description,
        "category": manifest.get("category")
        if isinstance(manifest.get("category"), str)
        else "",
        "source": public_source,
        "editable": public_source == "local",
        "update_time": _plugin_update_time(pkg_dir, manifest, marketplace),
        "avatar": resolve_package_avatar_url(manifest.get("avatar"), package_dir=pkg_dir)
        if package_type == "agent_template"
        else _resolve_plugin_card_avatar(pkg_dir, manifest, source=resolved_source),
        "version": version if isinstance(version, str) else "",
        "details": details,
        "tags": tags if isinstance(tags, list) else [],
        "skills": _map_skills(pkg_dir, manifest),
        "tools": _map_class_entries(manifest, "tools"),
        "rails": _map_class_entries(manifest, "rails"),
        "mcps": _map_mcps(pkg_dir, manifest),
    }
    display_name_i18n = _plugin_i18n_text(manifest.get("display_name") or pkg_dir.name)
    description_i18n = _plugin_i18n_text(display_description)
    card["display_name"] = (
        display_name_i18n["zh"] or display_name_i18n["en"] or pkg_dir.name
    )
    card["display_name_i18n"] = display_name_i18n
    card["description"] = description_i18n["zh"] or description_i18n["en"]
    card["description_i18n"] = description_i18n
    card["tags_i18n"] = _plugin_tags_i18n(card["tags"])
    if package_type == "agent_template":
        card["persona"] = _read_agent_template_persona(pkg_dir)
    if installed is not None:
        card["installed"] = installed
    elif marketplace is not None:
        card["installed"] = bool(marketplace.get("installed", False))
    else:
        card["installed"] = False
    card["connection_state"] = _package_connection_state(
        manifest, installed=bool(card["installed"])
    )
    # Same readiness rule as install gate: only state=="connected" is ready.
    card["pending_connectors"] = unready_connectors(
        _connector_names_from_manifest(manifest)
    )
    quick = manifest.get("quick_inputs")
    card["quickInputs"] = quick if isinstance(quick, list) else []
    if package_type == "agent_template":
        runtime = manifest.get("runtime")
        if isinstance(runtime, dict):
            card["runtime"] = runtime
    return card


def _iter_resource_package_dirs(kind: str) -> list[Path]:
    """Return valid package dirs under the package resources shelf for kind."""
    if kind == "agent_templates":
        root = get_equipment_resources_agent_templates_dir()
    elif kind == "agent_groups":
        root = get_equipment_resources_agent_groups_dir()
    elif kind == "plugin_packages":
        root = get_equipment_resources_plugin_packages_dir()
    else:
        return []
    if root is None:
        return []
    root = Path(extended_path(root))
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    out: list[Path] = []
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if entry.name in ("built_in", "local"):
            continue
        if (entry / "manifest.json").is_file():
            out.append(entry)
    return out


def _iter_local_package_dirs(local_root: Path) -> list[Path]:
    """Return package dirs under the user local/ root."""
    local_root = Path(extended_path(local_root))
    if not local_root.is_dir():
        return []
    try:
        entries = sorted(local_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [
        entry
        for entry in entries
        if entry.is_dir() and not entry.name.startswith(".")
    ]


def _equipment_package_dirs(
    *,
    kind: str,
    package_type: str,
    local_root: Path,
    built_in_root: Path,
) -> list[tuple[Path, str]]:
    """``(package dir, source)`` from resources shelf + local/; conflicts raise."""
    built_in_root = Path(extended_path(built_in_root))
    resource_dirs = _iter_resource_package_dirs(kind)
    resource_ids = {pkg.name for pkg in resource_dirs}
    found = [(pkg_dir, "builtin") for pkg_dir in resource_dirs]
    for pkg_dir in _iter_local_package_dirs(local_root):
        if pkg_dir.name in resource_ids:
            raise ValueError(
                f"{package_type} package conflict: {pkg_dir.name} exists in both "
                "local and resources"
            )
        if (built_in_root / pkg_dir.name).is_dir():
            raise ValueError(
                f"{package_type} package conflict: {pkg_dir.name} exists in both "
                "local and built_in"
            )
        found.append((pkg_dir, "local"))
    return found


def _list_equipment_cards(
    *,
    kind: str,
    package_type: str,
    local_root: Path,
    built_in_root: Path,
    marketplace_by_id: dict[str, dict],
) -> list[dict]:
    """List plugin cards from resources shelf + local/; marketplace provides state."""
    cards: list[dict] = []
    for pkg_dir, source in _equipment_package_dirs(
        kind=kind, package_type=package_type, local_root=local_root, built_in_root=built_in_root
    ):
        card = _build_list_card(
            pkg_dir,
            package_type=package_type,
            source=source,
            marketplace=marketplace_by_id.get(pkg_dir.name),
        )
        if card is not None:
            cards.append(card)
    return cards


def _resolve_show_package_dir(
    name: str,
    *,
    kind_label: str,
    local_root: Path,
    built_in_root: Path,
    resources_root: Path | None,
) -> tuple[Path, str] | None:
    """Resolve show path: local → built_in → resources. Conflict raises."""
    try:
        safe_name = reject_package_name(name, kind_label)
    except ValueError:
        return None
    local_dir = Path(extended_path(local_root / safe_name))
    built_in_dir = Path(extended_path(built_in_root / safe_name))
    resource_dir = (
        Path(extended_path(resources_root / safe_name)) if resources_root is not None else None
    )
    local_exists = local_dir.is_dir()
    built_in_exists = built_in_dir.is_dir()
    resource_exists = resource_dir is not None and resource_dir.is_dir()

    if local_exists and built_in_exists:
        raise ValueError(
            f"{kind_label} package conflict: {safe_name} exists in both local and built_in"
        )
    if local_exists and resource_exists:
        raise ValueError(
            f"{kind_label} package conflict: {safe_name} exists in both local and resources"
        )
    if local_exists:
        return local_dir, "local"
    if built_in_exists:
        return built_in_dir, "builtin"
    if resource_exists:
        return resource_dir, "builtin"
    return None


def _equipment_workspace(agent_workspace: Path | None = None) -> Path:
    """Return the effective equipment workspace root."""
    return agent_workspace if agent_workspace is not None else get_agent_workspace_dir()


def _agent_group_catalog_bound() -> bool:
    """False when enterprise has no bound tenant.

    agent_groups 按工作空间根/租户根隔离（_agent_group_home）：个人版在
    profile/.agent_teams，企业版在绑定租户的
    profile/profile_{tk}/.agent_teams；未绑定租户的
    企业版目录类读操作返回空、写操作报错，不回退共享根。
    """
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    if not is_enterprise():
        return True
    return TenantContext.current_tenant_root() is not None


def _agent_group_home(*, agent_workspace: Path | None = None) -> Path:
    """Home directory that owns ``.agent_teams/agent_groups``.

    个人版：工作空间根（profile）；企业版：当前请求绑定的租户根
    （profile/profile_{tk}）——团队名册/任务按租户隔离。
    未绑定租户的企业版调用必须报错，不得回退共享根或默认租户键。
    """
    if agent_workspace is not None:
        # agent_workspace 即 <工作空间根>/agent/workspace，上溯两级即工作空间根
        return agent_workspace.parent.parent
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    if is_enterprise():
        bound = TenantContext.current_tenant_root()
        if bound is None:
            raise AgentGroupPackageError(
                "agent_group requires a bound tenant",
                "AGENT_GROUP_TENANT_REQUIRED",
            )
        return bound
    return get_workspace_root_dir()


def _kind_root(kind: str, *, agent_workspace: Path | None = None) -> Path:
    if kind == _AGENT_GROUP_KIND:
        return _agent_group_home(agent_workspace=agent_workspace) / ".agent_teams" / _AGENT_GROUP_KIND
    return _equipment_workspace(agent_workspace) / "plugins" / kind


_BUILTIN_SEEDED_MARKER = ".builtin_seeded"


def builtin_package_seed_ids(kind: str) -> set[str]:
    """Return the shipped package ids already seeded in this home."""
    marker = _kind_root(kind) / _BUILTIN_SEEDED_MARKER
    try:
        return set(marker.read_text(encoding="utf-8").split())
    except OSError:
        return set()


def builtin_package_seeded(kind: str, package_id: str) -> bool:
    """Whether a shipped package of this kind was already seeded in this home.

    Reads the ``.builtin_seeded`` marker next to the kind root (same contract
    as the AgentGroup shelf): once a package id is recorded, later starts do
    not seed it again, so an explicit uninstall is respected.
    """
    return package_id in builtin_package_seed_ids(kind)


def mark_builtin_package_seeded(kind: str, package_id: str) -> None:
    """Record a shipped package id in the ``.builtin_seeded`` marker."""
    if builtin_package_seeded(kind, package_id):
        return
    marker = _kind_root(kind) / _BUILTIN_SEEDED_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    with marker.open("a", encoding="utf-8") as stream:
        stream.write(f"{package_id}\n")


def expert_package_roots(package_type: str) -> tuple[Path, Path, Path]:
    """Return ``(marketplace.json, local/, built_in/)`` for installed expert packages.

    ``package_type`` is ``"agent_template"`` or ``"agent_group"``. Only path
    computation — callers read these locations themselves (asynchronously).
    """
    kind = {"agent_template": _AGENT_TEMPLATE_KIND, "agent_group": _AGENT_GROUP_KIND}[package_type]
    return marketplace_path(kind), get_local_root(kind), _built_in_root(kind)


def _built_in_root(kind: str, *, agent_workspace: Path | None = None) -> Path:
    return _kind_root(kind, agent_workspace=agent_workspace) / "built_in"


def get_local_root(kind: str, *, agent_workspace: Path | None = None) -> Path:
    """Return the local package root for an equipment kind."""
    return _kind_root(kind, agent_workspace=agent_workspace) / "local"


def marketplace_path(kind: str, *, agent_workspace: Path | None = None) -> Path:
    """Return the marketplace registry path for an equipment kind."""
    return _kind_root(kind, agent_workspace=agent_workspace) / "marketplace.json"


def _resources_root(kind: str) -> Path | None:
    if kind == _AGENT_TEMPLATE_KIND:
        return get_equipment_resources_agent_templates_dir()
    if kind == _AGENT_GROUP_KIND:
        return get_equipment_resources_agent_groups_dir()
    if kind == _PLUGIN_PACKAGE_KIND:
        return get_equipment_resources_plugin_packages_dir()
    return None


def _read_marketplace_entries(registry_path: Path) -> list[dict]:
    if not registry_path.is_file():
        return []
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(data, dict):
        return []
    plugins = data.get("plugins")
    if not isinstance(plugins, list):
        return []
    return [entry for entry in plugins if isinstance(entry, dict)]


def _slim_marketplace_entry(entry: dict) -> dict:
    """Keep only the runtime marketplace contract."""
    slim: dict[str, Any] = {"id": entry.get("id")}
    source = entry.get("source")
    if isinstance(source, str) and source:
        slim["source"] = source
    slim["installed"] = bool(entry.get("installed", False))
    updated_at_ns = entry.get("updated_at_ns")
    if isinstance(updated_at_ns, int):
        slim["updated_at_ns"] = updated_at_ns
    update_time = entry.get("update_time")
    if isinstance(update_time, int):
        slim["update_time"] = update_time
    return slim


def _write_marketplace_entries(registry_path: Path, entries: list[dict]) -> None:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"plugins": [_slim_marketplace_entry(entry) for entry in entries]}
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=registry_path.parent,
            prefix=f".{registry_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp_path.replace(registry_path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _read_marketplace(kind: str, *, agent_workspace: Path | None = None) -> list[dict]:
    return _read_marketplace_entries(
        marketplace_path(kind, agent_workspace=agent_workspace)
    )


def _current_time_ms() -> int:
    """Current Unix time in milliseconds."""
    return int(time.time() * 1000)


def _marketplace_update_time(record: dict, update_time: int | None) -> int:
    """Resolve a content timestamp without turning "unknown" into install time."""
    if update_time is None:
        previous = record.get("update_time")
        return (
            previous
            if isinstance(previous, int)
            and not isinstance(previous, bool)
            and previous > 0
            else 0
        )
    if isinstance(update_time, bool) or not isinstance(update_time, (int, float)):
        return 0
    return int(update_time) if update_time > 0 else 0


def _upsert_marketplace_entry(
    kind: str,
    package_id: str,
    *,
    fields: dict,
    update_time: int | None = None,
) -> None:
    """Write one marketplace entry.

    ``update_time`` is the content timestamp: pass the Hub asset's update time for
    Hub installs, ``_current_time_ms()`` for local content changes, and ``None``
    for status-only changes so the existing content timestamp is preserved.
    Explicit ``0`` means the content time is unknown and must stay unknown.
    """
    entries = _read_marketplace(kind)
    record = {"id": package_id, **fields}
    for entry in entries:
        if entry.get("id") == package_id:
            record = {**entry, **record}
            break
    from time import time_ns

    record["update_time"] = _marketplace_update_time(record, update_time)
    if "updated_at_ns" not in fields:
        record["updated_at_ns"] = time_ns()
    # Drop name/description/version/enabled and any other leftover catalog cache.
    for index, entry in enumerate(entries):
        if entry.get("id") == package_id:
            entries[index] = record
            break
    else:
        entries.append(record)
    _write_marketplace_entries(marketplace_path(kind), entries)


def _remove_marketplace_entry(kind: str, package_id: str) -> None:
    entries = _read_marketplace(kind)
    kept = [entry for entry in entries if entry.get("id") != package_id]
    if len(kept) != len(entries):
        _write_marketplace_entries(marketplace_path(kind), kept)


def _rename_marketplace_entry(
    kind: str,
    old_id: str,
    new_id: str,
    *,
    fields: dict,
    update_time: int | None = None,
) -> None:
    """Move one marketplace entry in a single read/write cycle."""
    entries = _read_marketplace(kind)
    for index, entry in enumerate(entries):
        if entry.get("id") != old_id:
            continue
        record = {**entry, **fields, "id": new_id}
        record["update_time"] = _marketplace_update_time(record, update_time)
        record["updated_at_ns"] = time.time_ns()
        entries[index] = record
        _write_marketplace_entries(marketplace_path(kind), entries)
        return
    _upsert_marketplace_entry(kind, new_id, fields=fields, update_time=update_time)


def read_agent_template_marketplace_entries() -> list[dict]:
    """Read expert marketplace entries."""
    return _read_marketplace(_AGENT_TEMPLATE_KIND)


def read_plugin_marketplace_entries() -> list[dict]:
    """Read plugin marketplace entries."""
    return _read_marketplace(_PLUGIN_PACKAGE_KIND)


def read_agent_group_marketplace_entries() -> list[dict]:
    """Read AgentGroup marketplace entries."""
    if not _agent_group_catalog_bound():
        return []
    return _read_marketplace(_AGENT_GROUP_KIND)


def upsert_agent_template_marketplace_entry(
    package_id: str,
    *,
    installed: bool,
    source: str = "local",
    update_time: int | None = None,
) -> None:
    """Update one expert marketplace entry."""
    _upsert_marketplace_entry(
        _AGENT_TEMPLATE_KIND,
        package_id,
        fields={"installed": installed, "source": source},
        update_time=update_time,
    )


def upsert_plugin_marketplace_entry(
    package_id: str,
    *,
    installed: bool,
    source: str = "local",
    update_time: int | None = None,
) -> None:
    """Update one plugin marketplace entry."""
    _upsert_marketplace_entry(
        _PLUGIN_PACKAGE_KIND,
        package_id,
        fields={"installed": installed, "source": source},
        update_time=update_time,
    )


def upsert_agent_group_marketplace_entry(
    package_id: str,
    *,
    installed: bool,
    source: str = "local",
    update_time: int | None = None,
) -> None:
    """Update one AgentGroup marketplace entry."""
    _upsert_marketplace_entry(
        _AGENT_GROUP_KIND,
        package_id,
        fields={
            "installed": installed,
            "source": source,
            "updated_at_ns": time.time_ns(),
        },
        update_time=update_time,
    )


def remove_agent_template_marketplace_entry(package_id: str) -> None:
    """Remove one expert marketplace entry."""
    _remove_marketplace_entry(_AGENT_TEMPLATE_KIND, package_id)


def remove_plugin_marketplace_entry(package_id: str) -> None:
    """Remove one plugin marketplace entry."""
    _remove_marketplace_entry(_PLUGIN_PACKAGE_KIND, package_id)


def remove_agent_group_marketplace_entry(package_id: str) -> None:
    """Remove one AgentGroup marketplace entry."""
    _remove_marketplace_entry(_AGENT_GROUP_KIND, package_id)


def _package_dir_if_present(root: Path, safe_name: str) -> Path | None:
    root = Path(extended_path(root))
    if not root.is_dir():
        return None
    root_resolved = root.resolve()
    candidate = (root / safe_name).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ValueError(f"invalid package path (escapes root): {safe_name}")
    if candidate.is_dir():
        return candidate
    return None


def _validate_package_manifest(
    candidate: Path, kind_label: str, package_type: str
) -> Path:
    manifest = read_package_manifest(candidate)
    if manifest is None:
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json: {candidate.name}")
    declared = manifest.get("package_type")
    if declared != package_type:
        raise ValueError(
            f"{kind_label} package wrong package_type: {candidate.name} "
            f"(expected {package_type}, got {declared!r})"
        )
    return candidate


def _canonical_hub_manifest(manifest: dict, *, package_type: str) -> tuple[dict, bool]:
    """Copy Hub manifest aliases into Jiuwenswarm's canonical schema."""
    normalized = dict(manifest)
    changed = False
    aliases = {
        "packageType": "package_type",
        "displayName": "display_name",
        "displayDescription": "display_description",
        "defaultInitInput": "default_init_input",
        "quickInputs": "quick_inputs",
    }
    for hub_field, canonical_field in aliases.items():
        if canonical_field not in normalized and hub_field in normalized:
            normalized[canonical_field] = normalized[hub_field]
            changed = True

    if package_type == "agent_template":
        agent_card = normalized.get("agentCard")
        if isinstance(agent_card, dict):
            if "name" not in normalized and "id" in agent_card:
                normalized["name"] = agent_card["id"]
                changed = True
            if "description" not in normalized and "description" in agent_card:
                normalized["description"] = agent_card["description"]
                changed = True
    return normalized, changed


def _normalize_hub_equipment_manifest(package_root: Path, *, package_type: str) -> None:
    """Translate Hub manifest aliases into Jiuwenswarm's canonical schema."""
    manifest = read_package_manifest(package_root)
    if manifest is None:
        raise ValueError(
            f"{package_type} package missing/corrupt manifest.json: {package_root.name}"
        )
    normalized, changed = _canonical_hub_manifest(manifest, package_type=package_type)
    if changed:
        (package_root / "manifest.json").write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def _resolve_package_dir(
    name: Any, *, kind: str, kind_label: str, package_type: str
) -> Path:
    safe_name = reject_package_name(name, kind_label)
    local_dir = _package_dir_if_present(get_local_root(kind), safe_name)
    built_in_dir = _package_dir_if_present(_built_in_root(kind), safe_name)
    if local_dir is not None and built_in_dir is not None:
        raise ValueError(
            f"{kind_label} package conflict: {safe_name} exists in both local and built_in"
        )
    if local_dir is not None:
        return _validate_package_manifest(local_dir, kind_label, package_type)
    if built_in_dir is not None:
        return _validate_package_manifest(built_in_dir, kind_label, package_type)
    raise ValueError(f"{kind_label} package not found: {safe_name}")


def resolve_agent_template_dir(name: Any) -> Path:
    """Resolve an installed expert package directory."""
    return _resolve_package_dir(
        name,
        kind=_AGENT_TEMPLATE_KIND,
        kind_label="agent_template",
        package_type="agent_template",
    )


def get_agent_group_search_roots() -> list[tuple[str, Path | None]]:
    """Return AgentGroup roots in catalog search order."""
    if not _agent_group_catalog_bound():
        return [
            ("local", None),
            ("built_in", None),
            ("resources", _resources_root(_AGENT_GROUP_KIND)),
        ]
    return [
        ("local", get_local_root(_AGENT_GROUP_KIND)),
        ("built_in", _built_in_root(_AGENT_GROUP_KIND)),
        ("resources", _resources_root(_AGENT_GROUP_KIND)),
    ]


def resolve_agent_group_dir(name: Any) -> Path:
    """Resolve one installed AgentGroup package for Team assembly."""
    safe_name = reject_package_name(name, "agent_group")
    market = _marketplace_index(read_agent_group_marketplace_entries())
    entry = market.get(safe_name)
    if entry is None or not bool(entry.get("installed", False)):
        raise AgentGroupPackageError(
            f"agent_group package not installed: {safe_name}",
            "AGENT_GROUP_NOT_INSTALLED",
        )
    candidate = _resolve_package_dir(
        safe_name,
        kind=_AGENT_GROUP_KIND,
        kind_label="agent_group",
        package_type="agent_group",
    )
    manifest = read_package_manifest(candidate)
    if manifest is None:
        raise ValueError(
            f"agent_group package missing/corrupt manifest.json: {safe_name}"
        )
    declared_type = manifest.get("package_type")
    if declared_type != "agent_group":
        raise ValueError(
            f"agent_group package wrong package_type: {safe_name} "
            f"(expected 'agent_group', got {declared_type!r})"
        )
    if manifest.get("name") != safe_name:
        raise ValueError(
            f"agent_group package name mismatch: directory={safe_name!r}, "
            f"manifest={manifest.get('name')!r}"
        )
    return candidate


def _safe_avatar_reference(raw: Any, *, package_dir: Path) -> str:
    """Resolve one member avatar without allowing arbitrary browser URLs."""
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    if not value or any(ord(char) < 0x20 for char in value):
        return ""
    if value.lower().startswith("data:image/"):
        return value
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
            return value
    except ValueError:
        return ""
    return _resolve_package_avatar(package_dir, {"avatar": value})


def normalize_agent_group_display_identity(
    value: Any,
    *,
    binding_name: str | None = None,
) -> dict[str, Any] | None:
    """Normalize an AgentGroup display snapshot for session metadata."""
    if not isinstance(value, dict):
        return None
    raw_name = value.get("name", value.get("package_name"))
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    expected_name = binding_name.strip() if isinstance(binding_name, str) else ""
    if expected_name:
        if name and name != expected_name:
            return None
        name = expected_name
    raw_id = value.get("id", value.get("asset_id"))
    identity_id = raw_id.strip() if isinstance(raw_id, str) else ""
    raw_display_name = value.get("display_name", value.get("displayName"))
    fallback_display_name = (
        raw_display_name.strip() if isinstance(raw_display_name, str) else ""
    )
    raw_display_name_i18n = value.get(
        "display_name_i18n", value.get("displayNameI18n")
    )
    localized_display_name = None
    if isinstance(raw_display_name_i18n, dict):
        localized_display_name = _i18n(
            raw_display_name_i18n,
            fallback_display_name,
        )
    elif isinstance(raw_display_name, dict):
        localized_display_name = _i18n(raw_display_name, fallback_display_name)
    if localized_display_name is not None:
        localized_display_name = {
            key: str(localized_display_name.get(key) or "").strip()
            for key in ("zh", "en")
        }
        display_name = localized_display_name["zh"]
    else:
        display_name = fallback_display_name
    if not name or not display_name:
        return None
    raw_avatar = value.get("avatar", value.get("avatarUrl"))
    avatar = raw_avatar.strip() if isinstance(raw_avatar, str) else ""
    if avatar and any(ord(char) < 0x20 for char in avatar):
        avatar = ""
    elif avatar:
        try:
            parsed = urlsplit(avatar)
            is_external = (
                parsed.scheme.lower() in {"http", "https"}
                and bool(parsed.netloc)
                and not any(char.isspace() for char in avatar)
            )
        except ValueError:
            is_external = False
        if not (avatar.lower().startswith("data:image/") or is_external):
            avatar = ""
    identity: dict[str, Any] = {
        "id": identity_id or name,
        "name": name,
        "display_name": display_name,
        "avatar": avatar,
    }
    if localized_display_name is not None:
        identity["display_name_i18n"] = localized_display_name
    return identity


def resolve_agent_group_display_identity(name: Any) -> dict[str, Any] | None:
    """Resolve the stable catalog identity of an installed AgentGroup."""
    package_dir = resolve_agent_group_dir(name)
    return _agent_group_display_identity_from_dir(package_dir)


def _agent_group_display_identity_from_dir(package_dir: Path) -> dict[str, Any] | None:
    """Read the display snapshot while the package body is still available."""
    manifest = read_package_manifest(package_dir)
    if manifest is None:
        return None
    package_name = package_dir.name
    install_record = hub_install_state_store(_AGENT_GROUP_KIND).get_by_package_id(
        package_name
    )
    display_name_i18n = _i18n(manifest.get("display_name"), package_name)
    identity = {
        "id": install_record.asset_id if install_record is not None else package_name,
        "name": package_name,
        "display_name": display_name_i18n["zh"],
        "display_name_i18n": display_name_i18n,
        "avatar": _safe_avatar_reference(
            manifest.get("avatar"),
            package_dir=package_dir,
        ),
    }
    return normalize_agent_group_display_identity(
        identity,
        binding_name=package_name,
    )


def normalize_agent_group_leader_identity(value: Any) -> dict[str, Any] | None:
    """Normalize a persisted leader snapshot while retaining name-only identity."""
    if not isinstance(value, dict):
        return None
    raw_template_id = value.get("agent_template_id", value.get("agentTemplateId"))
    raw_display_name = value.get("display_name", value.get("displayName"))
    template_id = raw_template_id.strip() if isinstance(raw_template_id, str) else ""
    fallback_display_name = (
        raw_display_name.strip() if isinstance(raw_display_name, str) else ""
    )
    raw_display_name_i18n = value.get(
        "display_name_i18n", value.get("displayNameI18n")
    )
    localized_display_name = None
    if isinstance(raw_display_name_i18n, dict):
        localized_display_name = _i18n(
            raw_display_name_i18n,
            fallback_display_name,
        )
    elif isinstance(raw_display_name, dict):
        localized_display_name = _i18n(raw_display_name, fallback_display_name)
    if localized_display_name is not None:
        localized_display_name = {
            key: str(localized_display_name.get(key) or "").strip()
            for key in ("zh", "en")
        }
        display_name = localized_display_name["zh"]
    else:
        display_name = fallback_display_name
    if not template_id or not display_name:
        return None
    avatar = value.get("avatar")
    normalized_avatar = ""
    if isinstance(avatar, str):
        normalized_avatar = avatar.strip()
        if normalized_avatar and any(ord(char) < 0x20 for char in normalized_avatar):
            normalized_avatar = ""
        elif normalized_avatar:
            try:
                parsed = urlsplit(normalized_avatar)
                is_external = (
                    parsed.scheme.lower() in {"http", "https"}
                    and bool(parsed.netloc)
                    and not any(char.isspace() for char in normalized_avatar)
                )
            except ValueError:
                is_external = False
            if not (
                normalized_avatar.lower().startswith("data:image/")
                or is_external
            ):
                normalized_avatar = ""
    identity: dict[str, Any] = {
        "agent_template_id": template_id,
        "display_name": display_name,
        "avatar": normalized_avatar,
    }
    if localized_display_name is not None:
        identity["display_name_i18n"] = localized_display_name
    return identity


def resolve_agent_group_leader_identity(name: Any) -> dict[str, Any] | None:
    """Read the installed AgentGroup leader identity from its parsed member package."""
    from openjiuwen.agent_teams.experts import load_agent_group_package

    package_dir = resolve_agent_group_dir(name)
    manifest = read_package_manifest(package_dir)
    if manifest is None:
        return None
    templates = load_agent_group_package(package_dir)
    leader_template = templates.get("leader")
    if leader_template is None:
        return None
    member_templates = manifest.get("member_templates")
    member_templates = member_templates if isinstance(member_templates, dict) else {}
    raw_template_id = member_templates.get("leader")
    agent_template_id = (
        raw_template_id.strip()
        if isinstance(raw_template_id, str) and raw_template_id.strip()
        else "leader"
    )
    display_name_i18n = _resolve_agent_group_member_display_name_i18n(
        package_dir,
        "leader",
        fallback=_i18n(leader_template.agent_card.name, "leader"),
    )
    display_name_i18n = {
        key: value.strip() for key, value in display_name_i18n.items()
    }
    display_name = display_name_i18n.get("zh", "")
    if not display_name:
        return None
    leader_card = _agent_group_member_card(package_dir, "leader")
    identity = {
        "agent_template_id": agent_template_id,
        "display_name": display_name,
        "display_name_i18n": display_name_i18n,
        "avatar": _safe_avatar_reference(
            leader_card.avatar if leader_card is not None else None,
            package_dir=package_dir / "agents" / "leader",
        ),
    }
    return normalize_agent_group_leader_identity(identity)


def _resolve_agent_group_definition_dir(name: Any) -> tuple[Path, str] | None:
    """Resolve an AgentGroup definition for catalog and preview operations."""
    if not _agent_group_catalog_bound():
        return None
    return _resolve_show_package_dir(
        str(name or ""),
        kind_label="agent_group",
        local_root=get_local_root(_AGENT_GROUP_KIND),
        built_in_root=_built_in_root(_AGENT_GROUP_KIND),
        resources_root=_resources_root(_AGENT_GROUP_KIND),
    )


def resolve_agent_group_publish_dir(name: Any) -> Path:
    """Resolve a local, built-in or bundled AgentGroup for publication."""
    resolved = _resolve_agent_group_definition_dir(name)
    if resolved is None:
        raise ValueError(f"agent_group package not found: {name}")
    return resolved[0]


def _resolve_agent_template_definition_dir(name: Any) -> tuple[Path, str] | None:
    """Resolve an expert definition, including an uninstalled resource item."""
    return _resolve_show_package_dir(
        str(name or ""),
        kind_label="agent_template",
        local_root=get_local_root(_AGENT_TEMPLATE_KIND),
        built_in_root=_built_in_root(_AGENT_TEMPLATE_KIND),
        resources_root=_resources_root(_AGENT_TEMPLATE_KIND),
    )


_RETIRED_AGENT_PLUGINS = frozenset({"agent-memory-plugin"})


def is_retired_agent_plugin(name: str) -> bool:
    """Return whether a legacy plugin selection has been retired."""
    return name in _RETIRED_AGENT_PLUGINS


def resolve_plugin_dir(name: Any) -> Path:
    """Resolve an installed plugin package directory."""
    return _resolve_package_dir(
        name,
        kind=_PLUGIN_PACKAGE_KIND,
        kind_label="plugin",
        package_type="plugin",
    )


def resolve_plugin_runtime_dir(name: str) -> Path:
    """Reject old installed copies even if a client still requests them."""
    if name in _RETIRED_AGENT_PLUGINS:
        raise ValueError(f"Retired plugin: {name}")
    return resolve_plugin_dir(name)


def plugin_package_exists(name: Any) -> bool:
    """Whether a plugin package directory of this name is installed, valid or not."""
    safe_name = reject_package_name(name, "plugin")
    return any(
        _package_dir_if_present(root, safe_name) is not None
        for root in (get_local_root(_PLUGIN_PACKAGE_KIND), _built_in_root(_PLUGIN_PACKAGE_KIND))
    )


def read_manifest_version(pkg_dir: Path) -> str:
    """Return stripped manifest.json version, or empty string if missing/invalid."""
    manifest = read_package_manifest(pkg_dir)
    if manifest is None:
        return ""
    version = manifest.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return ""


def _build_file_tree(directory: Path, root: Path) -> list[dict]:
    """Build a file tree under root, excluding hidden files and symlinks."""
    result: list[dict] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name))
    except OSError:
        # PermissionError is an OSError subclass — do not list both (G.ERR.09).
        return result
    for entry in entries:
        if entry.name.startswith(".") or entry.name == "__pycache__" or entry.is_symlink():
            continue
        rel = entry.relative_to(root).as_posix()
        if entry.is_dir():
            children = _build_file_tree(entry, root)
            if children:
                result.append({"path": rel + "/", "type": "dir", "children": children})
        else:
            result.append(
                {
                    "path": rel,
                    "type": "file",
                    "size": entry.stat().st_size,
                    "previewable": _is_previewable_file(rel),
                }
            )
    return result


def _nest_preview_tree(entries: list[tuple[str, int]]) -> list[dict]:
    """Build the file tree JSON from package-relative files."""
    root: dict[str, Any] = {}
    for rel, size in entries:
        if any(part.startswith(".") for part in rel.split("/")):
            continue
        node = root
        parts = rel.split("/")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = size

    def walk(node: dict[str, Any], prefix: str) -> list[dict]:
        dirs: list[dict] = []
        files: list[dict] = []
        for name in sorted(node):
            value = node[name]
            path = f"{prefix}{name}"
            if isinstance(value, dict):
                children = walk(value, path + "/")
                if children:
                    dirs.append({"path": path + "/", "type": "dir", "children": children})
            else:
                files.append(
                    {
                        "path": path,
                        "type": "file",
                        "size": value,
                        "previewable": _is_previewable_file(path),
                    }
                )
        return dirs + files

    return walk(root, "")


def preview_file_tree(entries: list[tuple[str, int]]) -> list[dict]:
    """Build the preview tree JSON from package-relative (path, size) entries."""
    return _nest_preview_tree(entries)


def _reject_preview_path_symlink(pkg_dir: Path, rel: str) -> Path:
    """Resolve a package-relative path, rejecting any symlink segment."""
    pkg_resolved = pkg_dir.resolve()
    cursor = pkg_dir
    for part in Path(rel).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"symlink not allowed: {rel}")
    full_path = cursor.resolve()
    if not full_path.is_relative_to(pkg_resolved):
        raise ValueError(f"path escapes package: {rel}")
    if full_path.is_symlink():
        raise ValueError(f"symlink not allowed: {rel}")
    if not full_path.is_file():
        raise ValueError(f"file not found: {rel}")
    return full_path


# ---------------------------------------------------------------------------
# Lifecycle: create / import / install / uninstall
# ---------------------------------------------------------------------------


def _require_nonempty_str(params: dict, key: str) -> str:
    """Return a required non-empty string param."""
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing or invalid {key}")
    return value.strip()


def _parse_skill_names(params: dict) -> list[str]:
    """Validate params.skills shape only; existence is up to the caller's roots."""
    skills = params.get("skills")
    if not isinstance(skills, list):
        raise ValueError("missing or invalid skills")
    names: list[str] = []
    for item in skills:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("invalid skill name: empty")
        names.append(reject_package_name(item.strip(), "skill"))
    return names


def _require_skill_names(params: dict) -> list[str]:
    """Validate params.skills is a list of existing workspace skill directory names."""
    skills_root = Path(extended_path(get_agent_skills_dir()))
    names: list[str] = []
    for skill_name in _parse_skill_names(params):
        if not (skills_root / skill_name).is_dir():
            raise ValueError(f"skill not found: {skill_name}")
        names.append(skill_name)
    return names


def _require_mcp_names(params: dict) -> list[str]:
    """Validate optional params.mcps is a list of connector names."""
    mcps = params.get("mcps")
    if mcps is None:
        return []
    if not isinstance(mcps, list):
        raise ValueError("missing or invalid mcps")
    names: list[str] = []
    seen: set[str] = set()
    for item in mcps:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("invalid mcp name: empty")
        name = reject_package_name(item.strip(), "mcp")
        if name in seen:
            continue
        names.append(name)
        seen.add(name)
    return names


def _require_quick_inputs(params: dict) -> list[dict[str, str]]:
    """Validate and localize optional Agent quick inputs for the manifest."""
    quick_inputs = params.get("quickInputs")
    if quick_inputs is None:
        return []
    if not isinstance(quick_inputs, list):
        raise ValueError("missing or invalid quickInputs")
    entries: list[dict[str, str]] = []
    for item in quick_inputs:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("invalid quick input: empty")
        prompt = item.strip()
        entries.append({"zh": prompt, "en": prompt})
    return entries


def _require_tags(params: dict) -> list[dict[str, str]]:
    """Validate optional bilingual Agent tags and remove duplicates."""
    tags = params.get("tags")
    if tags is None:
        return []
    if not isinstance(tags, list):
        raise ValueError("missing or invalid tags")
    entries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in tags:
        if not isinstance(item, dict):
            raise ValueError("invalid tag")
        zh = item.get("zh")
        en = item.get("en")
        if not isinstance(zh, str) or not zh.strip():
            raise ValueError("invalid tag: zh/en must be non-empty strings")
        if not isinstance(en, str) or not en.strip():
            raise ValueError("invalid tag: zh/en must be non-empty strings")
        entry = {"zh": zh.strip(), "en": en.strip()}
        key = (entry["zh"], entry["en"])
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    return entries


# update only: an absent runtime key keeps the stored harness config (§3.7⑥).
_RUNTIME_PRESERVE = object()


def _require_form_runtime(
    params: dict, *, preserve_when_absent: bool = False
) -> dict[str, Any] | None:
    """Parse the create/edit form runtime, or None when the switch is off.

    With ``preserve_when_absent`` an absent ``runtime`` key yields
    ``_RUNTIME_PRESERVE`` so old clients that never send the field cannot
    wipe a stored harness config; an explicit null still clears it.
    """
    if "runtime" not in params:
        return _RUNTIME_PRESERVE if preserve_when_absent else None
    runtime = params.get("runtime")
    if runtime is None:
        return None
    if not isinstance(runtime, dict):
        raise ValueError("missing or invalid runtime")
    provider_name = runtime.get("provider_name")
    if provider_name not in _EXTERNAL_HARNESS_PROVIDERS:
        allowed = ", ".join(sorted(_EXTERNAL_HARNESS_PROVIDERS))
        raise ValueError(
            f"runtime.provider_name must be one of: {allowed}; got {provider_name!r}"
        )
    config = runtime.get("config", {})
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("invalid runtime.config")
    return {"provider_name": provider_name, "config": config}


def _apply_form_runtime(
    tags: list[dict[str, str]],
    mcp_names: list[str],
    runtime: dict[str, Any] | None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Attach the fixed harness tag and reject connectors when runtime is set."""
    if runtime is None:
        return tags, mcp_names
    if mcp_names:
        raise ValueError("external harness agent_template does not support connectors")
    if _EXTERNAL_HARNESS_TAG not in tags:
        tags = [*tags, dict(_EXTERNAL_HARNESS_TAG)]
    return tags, mcp_names


def _require_agent_group_tags(params: dict) -> list[dict[str, str]]:
    """Validate AgentGroup tags while preserving the optional frontend id."""
    tags = params.get("tags")
    if tags is None:
        return []
    if not isinstance(tags, list):
        raise ValueError("missing or invalid tags")
    entries: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in tags:
        if not isinstance(item, dict):
            raise ValueError("invalid tag")
        tag_id = item.get("id", "")
        zh = item.get("zh")
        en = item.get("en")
        if not isinstance(tag_id, str):
            raise ValueError("invalid tag: id must be a string")
        if not isinstance(zh, str) or not zh.strip():
            raise ValueError("invalid tag: zh/en must be non-empty strings")
        if not isinstance(en, str) or not en.strip():
            raise ValueError("invalid tag: zh/en must be non-empty strings")
        zh_value = zh.strip()
        en_value = en.strip()
        entry = {"zh": zh_value, "en": en_value}
        if tag_id.strip():
            entry["id"] = tag_id.strip()
        key = (entry.get("id", ""), zh_value, en_value)
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
    return entries


def _assert_package_id_available(
    package_id: str,
    *,
    local_root: Path,
    built_in_root: Path,
    kind: str,
    resources_root: Path | None = None,
) -> None:
    """Reject create when local/built_in/resources already has the same id."""
    for root, label in ((local_root, "local"), (built_in_root, "built_in")):
        if Path(extended_path(root / package_id)).exists():
            message = f"{kind} package already exists in {label}: {package_id}"
            if kind == "agent_group":
                raise AgentGroupPackageError(message, "AGENT_GROUP_DUPLICATE")
            raise ValueError(message)
    if resources_root is not None and Path(extended_path(resources_root / package_id)).is_dir():
        message = f"{kind} package already exists in resources: {package_id}"
        if kind == "agent_group":
            raise AgentGroupPackageError(message, "AGENT_GROUP_DUPLICATE")
        raise ValueError(message)


def _discard_orphaned_built_in_copy(kind: str, package_id: str) -> None:
    """Drop a built_in/ install copy whose resources shelf package was removed.

    built_in/ only holds installed copies of shelf packages, and listing only
    reads the shelf, so once a package moves from the shelf to the Hub its old
    copy is invisible yet still blocks installing the Hub package of that id.
    Removing it is the uninstall the user can no longer reach from the UI.
    """
    built_in_dir = _built_in_root(kind) / package_id
    resources_root = _resources_root(kind)
    if not built_in_dir.is_dir():
        return
    if resources_root is not None and (resources_root / package_id).is_dir():
        return
    logger.info("discarding orphaned built_in %s package before Hub install: %s", kind, package_id)
    _rmtree(built_in_dir)
    _remove_marketplace_entry(kind, package_id)


def _assert_agent_group_name_available(
    name: str, *, exclude_package_id: str = ""
) -> None:
    """Reject create/import/rename when an AgentGroup has the same display name."""
    normalized_name = name.casefold()
    package_dirs = [
        *_iter_resource_package_dirs(_AGENT_GROUP_KIND),
        *_iter_local_package_dirs(_built_in_root(_AGENT_GROUP_KIND)),
        *_iter_local_package_dirs(get_local_root(_AGENT_GROUP_KIND)),
    ]
    for package_dir in package_dirs:
        if exclude_package_id and package_dir.name == exclude_package_id:
            continue
        manifest = read_package_manifest(package_dir)
        if manifest is None:
            continue
        display_names = _i18n(manifest.get("display_name"), package_dir.name)
        if any(
            value.strip().casefold() == normalized_name
            for value in display_names.values()
        ):
            raise AgentGroupPackageError(
                f"agent_group display name already exists: {name} ({package_dir.name})",
                "AGENT_GROUP_DUPLICATE",
            )


def _assert_agent_template_name_available(
    name: str, *, exclude_package_id: str = ""
) -> None:
    """Reject create/import/update when an installed expert shows the same display name.

    Mirrors the agent_group rule above. Creation packages live under a
    uuid-suffixed directory id that differs from the manifest name, so without
    this check an exported package slips past the id-based conflict check on
    reimport and installs a second expert under the same display name. The
    message keeps the "already exists in ..." shape consumed by the frontend
    duplicate-name mapping and by import error classification.

    ``exclude_package_id`` skips the package being updated so keeping or
    re-casing its own name never conflicts with itself.
    """
    normalized_name = name.strip().casefold()
    if not normalized_name:
        return
    roots = (
        ("resources", _iter_resource_package_dirs(_AGENT_TEMPLATE_KIND)),
        ("built_in", _iter_local_package_dirs(_built_in_root(_AGENT_TEMPLATE_KIND))),
        ("local", _iter_local_package_dirs(get_local_root(_AGENT_TEMPLATE_KIND))),
    )
    for label, package_dirs in roots:
        for package_dir in package_dirs:
            if exclude_package_id and package_dir.name == exclude_package_id:
                continue
            manifest = read_package_manifest(package_dir)
            if manifest is None:
                continue
            # Expert directory ids may carry a uuid suffix, so a missing
            # display_name falls back to the manifest name, not the directory.
            raw_name = manifest.get("name")
            fallback = (
                raw_name
                if isinstance(raw_name, str) and raw_name.strip()
                else package_dir.name
            )
            display_names = _i18n(manifest.get("display_name"), fallback)
            if any(
                value.strip().casefold() == normalized_name
                for value in display_names.values()
            ):
                raise ValueError(
                    f"agent_template package already exists in {label}: "
                    f"{name.strip()} (display name conflict with {package_dir.name})"
                )


def _package_id_claimed(kind: str, package_id: str) -> bool:
    """Report whether a local, built-in or shelf package owns this directory name.

    Built-in copies stay in place (no orphan cleanup), so any built_in hit
    blocks the name and the caller takes the next suffix.
    """
    if (get_local_root(kind) / package_id).exists():
        return True
    resources_root = _resources_root(kind)
    if resources_root is not None and (resources_root / package_id).is_dir():
        return True
    return (_built_in_root(kind) / package_id).exists()


def _hub_package_id_resolver(kind: str) -> Callable[[str, str], str]:
    """Pick a free local id when several Hub assets share one package name.

    Hub keys assets by asset_id, so two publishers can both own
    ``business-planning``. Local packages are keyed by directory name, which is
    why the second asset used to fail with a duplicate error. Resolve it to
    ``business-planning-2`` instead: the display name stays the same and both
    copies keep an independent lifecycle. Reinstalling the same asset reuses
    its recorded id so retries stay idempotent instead of piling up suffixes.
    """
    store = hub_install_state_store(kind)

    def resolve(hub_package_id: str, asset_id: str) -> str:
        recorded = store.get(asset_id)
        if recorded is not None and recorded.package_id:
            return recorded.package_id
        if not _package_id_claimed(kind, hub_package_id):
            return hub_package_id
        for index in range(2, 100):
            candidate = f"{hub_package_id}-{index}"
            if not _package_id_claimed(kind, candidate):
                logger.info(
                    "[extension_package_manager] Hub %s package %r is taken; "
                    "installing as %r",
                    kind,
                    hub_package_id,
                    candidate,
                )
                return candidate
        raise ValueError(
            f"too many Hub packages share the name {hub_package_id!r}"
        )

    return resolve


def _rename_hub_package_identity(
    package_root: Path, package_id: str, package_type: str
) -> None:
    """Rewrite only the identity field so an aliased package loads under its own id.

    agent_template and agent_group key on ``manifest["name"]``; plugin keys on
    ``manifest["id"]``. ``display_name`` stays untouched on purpose: the two
    copies must keep showing the same product name.

    Only an alias may rename: the resolver appends ``-<n>`` and keeps the Hub
    package name as the stem. Any other mismatch is a Hub packaging error that
    the id check must report instead of silently rewriting it.
    """
    manifest = read_package_manifest(package_root)
    if manifest is None:
        return  # the package validator reports the precise manifest error
    key = "id" if package_type == "plugin" else "name"
    current = manifest.get(key)
    if not isinstance(current, str) or not current.strip():
        return  # missing identity, let _package_id_from_manifest reject it
    if current == package_id:
        return
    stem, separator, suffix = package_id.rpartition("-")
    if not separator or not suffix.isdigit() or stem != current:
        return  # not an alias of this package, keep it for the id check
    manifest[key] = package_id
    _write_json(package_root / "manifest.json", manifest)


def _skills_manifest_entries(skill_names: list[str]) -> list[dict[str, str]]:
    """Build loader-shaped skills entries with mode fixed to all."""
    return [{"dir": f"./skills/{name}", "mode": "all"} for name in skill_names]


def _copy_workspace_skills(pkg_dir: Path, skill_names: list[str]) -> None:
    """Copy workspace/skills/{name}/ into the package skills/ tree.

    Overwrites the package skills/ tree so update flows replace removed or
    changed skills instead of leaving stale copies behind. An empty
    ``skill_names`` still clears a pre-existing skills/ dir so an update that
    drops all skills leaves no stale copies.

    写入是原子的：先把所有 skill copytree 到临时目录 ``.skills.tmp``，全部
    成功后再替换旧 skills 目录（rmtree 旧 → rename 临时）。这样 copytree 中途
    失败不会留下半空 skills 目录，旧 skills 保持完好由调用方决定回滚。

    Windows 下文件可能被杀毒/索引器占用，rmtree 用带重试的 ``_rmtree``；rename
    失败时把临时目录保留为 ``.skills.bak`` 供排查，避免包处于无 skills 目录的
    半损坏状态。
    """
    pkg_dir = Path(extended_path(pkg_dir))
    skills_dir = pkg_dir / "skills"
    if not skill_names:
        if skills_dir.exists():
            _rmtree(skills_dir)
        return
    skills_root = Path(extended_path(get_agent_skills_dir()))
    tmp_dir = pkg_dir / ".skills.tmp"
    if tmp_dir.exists():
        _rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True)
    try:
        for name in skill_names:
            src = skills_root / name
            _copytree_without_symlinks(src, tmp_dir / name)
    except Exception:
        # 清理临时目录时不抛新异常掩盖原异常（ignore_errors）。
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    # 替换旧 skills：先 rmtree 旧目录（带重试），再 rename 临时目录。
    # 若 rename 失败（Windows 文件占用等），保留 tmp 为 .skills.bak 供排查，
    # 而非让包处于无 skills 目录的半损坏状态。
    if skills_dir.exists():
        _rmtree(skills_dir)
    try:
        tmp_dir.rename(skills_dir)
    except OSError:
        bak_dir = pkg_dir / ".skills.bak"
        if bak_dir.exists():
            _rmtree(bak_dir)
        try:
            tmp_dir.rename(bak_dir)
        except OSError:
            pass
        raise


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def assert_no_symlinks(src: Path) -> None:
    """Reject a package subtree containing any symbolic link."""
    src = Path(extended_path(src))
    if src.is_symlink():
        raise ValueError(f"symbolic links are not allowed in package: {src.name}")
    try:
        entries = list(src.rglob("*"))
    except OSError as exc:
        raise ValueError(f"failed to inspect package: {src.name}") from exc
    if any(entry.is_symlink() for entry in entries):
        raise ValueError(f"symbolic links are not allowed in package: {src.name}")


def _copytree_without_symlinks(src: Path, dst: Path) -> None:
    """Copy a package subtree after rejecting every symbolic link."""
    assert_no_symlinks(src)
    shutil.copytree(extended_path(src), extended_path(dst))


def lifecycle_package_id(params: dict, kind: str) -> str:
    """Extract and validate params.id for lifecycle RPCs."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    return reject_package_name(params.get("id"), kind)


def _apply_list_source_filter(
    cards: list[dict],
    params: dict | None,
    *,
    package_kind: str | None = None,
) -> list[dict]:
    """Filter list cards by the catalog/mine source contract.
    local: source is local or builtin/hub and installed
    builtin: source is builtin
    mine: installed packages plus local drafts
    """
    if not isinstance(params, dict):
        return cards
    raw = params.get("filter")
    # Unified contract: plaza = builtin + hub; legacy builtin+hub remains accepted.
    if raw == "plaza":
        raw = "builtin+hub"
    if raw not in ("builtin", "local", "builtin+hub", "mine"):
        return cards
    if raw == "builtin":
        return [card for card in cards if card.get("source") == "builtin"]
    if raw == "builtin+hub":
        return [card for card in cards if card.get("source") in {"builtin", "hub"}]
    if raw == "mine":
        mine_cards: list[dict] = []
        for card in cards:
            if bool(card.get("installed")) or card.get("source") == "local":
                mine_cards.append(card)
        return mine_cards
    filtered: list[dict] = []
    for card in cards:
        source = card.get("source")
        if source == "local" or (
            source in {"builtin", "hub"} and bool(card.get("installed"))
        ):
            filtered.append(card)
    return filtered


async def list_agent_templates(params: dict | None = None) -> list[dict]:
    """List agent_template cards from resources shelf + user local/.

    Display fields come from openjiuwen's manifest cards, read concurrently.
    """
    market = _marketplace_index(read_agent_template_marketplace_entries())
    include_team_compatibility = (
        isinstance(params, dict)
        and params.get("include_team_compatibility") is True
    )
    package_dirs = _equipment_package_dirs(
        kind=_AGENT_TEMPLATE_KIND,
        package_type="agent_template",
        local_root=get_local_root(_AGENT_TEMPLATE_KIND),
        built_in_root=_built_in_root(_AGENT_TEMPLATE_KIND),
    )
    built = await asyncio.gather(
        *(
            _build_agent_template_list_card(
                pkg_dir,
                source=source,
                marketplace=market.get(pkg_dir.name),
                include_team_compatibility=include_team_compatibility,
            )
            for pkg_dir, source in package_dirs
        )
    )
    cards = [card for card in built if card is not None]
    return _apply_list_source_filter(cards, params)


def hub_install_state_store(kind: str) -> HubInstallStateStore:
    """Return the Hub provenance store for an equipment kind."""
    return HubInstallStateStore(_kind_root(kind))


def _hub_asset_kind(kind: str) -> HubAssetKind:
    if kind == _AGENT_TEMPLATE_KIND:
        return "agent_template"
    if kind == _AGENT_GROUP_KIND:
        return "agent_group"
    if kind == _PLUGIN_PACKAGE_KIND:
        return "plugin"
    raise ValueError(f"unknown Hub asset kind: {kind}")


def _hub_metric_fields(item: Any) -> dict[str, Any]:
    """Hub popularity fields kept on cards for future UI use."""
    return {
        "publisher_name": str(getattr(item, "publisher_name", "") or ""),
        "install_count": int(getattr(item, "install_count", 0) or 0),
        "view_count": int(getattr(item, "view_count", 0) or 0),
        "like_count": int(getattr(item, "like_count", 0) or 0),
        "star_count": int(getattr(item, "star_count", 0) or 0),
        "hot_score": float(getattr(item, "hot_score", 0.0) or 0.0),
    }


def _hub_list_card(item: HubAssetSummary) -> dict[str, Any]:
    package_name = item.package_name or item.asset_id
    return {
        "id": item.asset_id,
        "packageName": package_name,
        "displayName": _i18n(item.display_name, package_name),
        "displayDescription": _i18n(item.short_description),
        "category": item.category_name,
        "source": "hub",
        "editable": False,
        "installed": False,
        "connection_state": "disconnected",
        "avatar": item.icon_uri,
        "tags": [_i18n(tag, tag) for tag in item.tags],
        "version": item.public_latest_version,
        "update_time": item.update_time,
        **_hub_metric_fields(item),
    }


def _matches_market_search(card: dict, query: str) -> bool:
    """Match local market cards using the same user-visible fields as Hub."""
    values: list[str] = []
    for key in (
        "name",
        "packageName",
        "displayName",
        "description",
        "displayDescription",
        "category",
        "tags",
    ):
        value = card.get(key)
        if isinstance(value, dict):
            values.extend(str(item) for item in value.values())
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                if isinstance(item, dict):
                    values.extend(str(part) for part in item.values())
                else:
                    values.append(str(item))
        elif value is not None:
            values.append(str(value))
    visible_text = " ".join(values).casefold()
    return all(term in visible_text for term in query.casefold().split())


def _finalize_equipment_list(
    cards: list[dict],
    params: dict | None,
    *,
    total: int | None = None,
    degraded: bool = False,
    truncated: bool = False,
    cache: Any = None,
) -> CatalogResult:
    """Apply source/category/sort/paging to a merged equipment card list."""
    params = params or {}
    validate_list_params(params)
    sources = normalize_sources(params.get("source"))
    category = resolve_category(params.get("category"))
    category_id = str(params.get("category_id") or "").strip()
    if not category and category_id:
        category = resolve_category(category_id)
    installed = params.get("installed")
    installed = installed if isinstance(installed, bool) else None
    query = str(params.get("query") or "").strip()
    facets = build_category_facets(
        filter_cards(cards, sources=sources, query=query, installed=installed)
    )
    filtered = filter_cards(
        cards,
        sources=sources,
        category=category,
        query=query,
        installed=installed,
    )
    ordered = sort_cards(
        filtered,
        str(params.get("sort_by") or ""),
        str(params.get("order") or "desc"),
    )
    page_result = paginate(ordered, params.get("page"), params.get("page_size"))
    has_no_page = page_result.page is None
    has_filter = sources or category or installed is not None

    if has_no_page or has_filter:
        resolved_total = len(ordered)
    else:
        resolved_total = max(
            len(ordered), total if total is not None else len(ordered)
        )
    result = CatalogResult(
        page_result.items,
        total=resolved_total,
        degraded=degraded,
        truncated=truncated,
        cache=cache,
    )
    result.categories = facets
    result.page = page_result.page or 1
    result.page_size = page_result.page_size
    result.has_more = page_result.has_more
    return result


async def _list_equipment_with_hub(
    kind: str,
    params: dict | None,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> list[dict]:
    hub_asset_kind = _hub_asset_kind(kind)
    local_cards = (
        # Resolve Hub provenance before source filtering: local directories can
        # contain installed Hub assets whose display source is assigned below.
        await list_agent_templates({k: v for k, v in (params or {}).items() if k != "filter"})
        if kind == _AGENT_TEMPLATE_KIND
        else list_plugin_packages(None)
    )
    cards_by_id: dict[str, dict] = {}
    local_package_ids: set[str] = set()
    for card in local_cards:
        package_id = str(card.get("id") or "")
        local_package_ids.add(package_id)
        record = hub_install_state_store(kind).get_by_package_id(package_id)
        if record is not None and record.kind == hub_asset_kind:
            card = {
                **card,
                "id": record.asset_id,
                "packageName": package_id,
                "source": "hub",
                "editable": False,
                "version": card.get("version") or record.version,
                "installedVersion": record.version,
            }
            cards_by_id[record.asset_id] = card
        else:
            cards_by_id[package_id] = card

    source_filter = params.get("filter") if isinstance(params, dict) else None
    if source_filter in {"local", "mine"}:
        return _finalize_equipment_list(
            _apply_list_source_filter(
                list(cards_by_id.values()), params, package_kind=kind
            ),
            params,
        )

    query = str((params or {}).get("query") or "").strip()
    if query:
        cards_by_id = {
            card_id: card
            for card_id, card in cards_by_id.items()
            if _matches_market_search(card, query)
        }

    port = hub_port or create_package_hub_port(hub_asset_kind)
    cache_state = None
    hub_total = 0
    if (
        not query
        and isinstance(params, dict)
        and params.get("cache_mode") == "prefer_cache"
    ):
        from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import cached_asset_catalog
        remote_items, cache_state = await cached_asset_catalog(
            port,
            hub_asset_kind,
            refresh=bool(params.get("refresh")),
        )
        hub_total = len(remote_items)
    else:
        try:
            remote_items: list[HubAssetSummary] = []
            page_number = 1
            while page_number <= 100:
                page = await port.search_assets(
                    HubSearchRequest(
                        kind=hub_asset_kind,
                        query=query,
                        page=page_number,
                        page_size=100,
                    )
                )
                hub_total = max(hub_total, int(page.total or 0))
                remote_items.extend(page.items)
                if not page.items or len(remote_items) >= page.total:
                    break
                page_number += 1
        except Exception:
            logger.warning(
                "[extension_package_manager] failed to list Hub %s packages",
                hub_asset_kind,
                exc_info=True,
            )
            return _finalize_equipment_list(
                _apply_list_source_filter(
                    list(cards_by_id.values()), params, package_kind=kind
                ),
                params,
                degraded=True,
            )
    fetched_remote = len(remote_items)
    if query:
        remote_items = [
            item
            for item in remote_items
            if hub_asset_matches_visible_query(item, query)
        ]
    hub_icons: dict[str, str] = {}
    for item in remote_items:
        if item.kind != hub_asset_kind or not item.icon_uri:
            continue
        hub_icons[item.asset_id] = item.icon_uri
        hub_icons.setdefault(item.package_name or item.asset_id, item.icon_uri)
    for card in cards_by_id.values():
        if card.get("avatar"):
            continue
        icon = hub_icons.get(str(card.get("id") or "")) or hub_icons.get(
            str(card.get("packageName") or card.get("id") or "")
        )
        if icon:
            card["avatar"] = icon
    for item in remote_items:
        if item.kind != hub_asset_kind:
            continue
        existing = cards_by_id.get(item.asset_id)
        if kind == _AGENT_TEMPLATE_KIND and existing and existing.get("source") == "hub":
            remote_card = _hub_list_card(item)
            updated_card = dict(existing)
            for key in (
                "displayName",
                "displayDescription",
                "category",
                "avatar",
                "tags",
                "version",
            ):
                updated_card[key] = remote_card[key]
            updated_card.update(_hub_metric_fields(item))
            cards_by_id[item.asset_id] = updated_card
            continue
        if item.asset_id in cards_by_id:
            cards_by_id[item.asset_id].update(_hub_metric_fields(item))
            continue
        name_taken = (item.package_name or item.asset_id) in local_package_ids
        # Catalog tabs drop source=local. Keep the Hub card so plaza still
        # shows the remote package (and its catalog icon) when a same-named
        # local copy exists. Experts retain their distinct Hub identity.
        if kind != _AGENT_TEMPLATE_KIND and name_taken and source_filter not in {"builtin", "builtin+hub", "plaza"}:
            continue
        cards_by_id[item.asset_id] = _hub_list_card(item)
    cards = [cards_by_id[key] for key in sorted(cards_by_id)]
    result = _apply_list_source_filter(cards, params, package_kind=kind)
    total_hint = None
    if not source_filter or source_filter in {"plaza", "builtin+hub"}:
        # Closed-set totals still need the unfetched Hub tail when the catalogue was truncated.
        total_hint = len(result) + max(0, hub_total - fetched_remote)
    return _finalize_equipment_list(
        result,
        params,
        total=total_hint,
        truncated=hub_total > fetched_remote,
        cache=cache_state,
    )


async def list_agent_templates_with_hub(
    params: dict | None = None,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> list[dict]:
    cards = await _list_equipment_with_hub(
        _AGENT_TEMPLATE_KIND, params, hub_port=hub_port, downloader=downloader
    )
    for card in cards:
        avatar = card.get("avatar")
        if isinstance(avatar, str) and avatar.lower().startswith("data:image/"):
            card["avatar"] = resolve_package_avatar_url(avatar)
    return _filter_allowed_cards("agent_template", cards)


async def list_plugin_packages_with_hub(
    params: dict | None = None,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> list[dict]:
    return await _list_equipment_with_hub(
        _PLUGIN_PACKAGE_KIND, params, hub_port=hub_port, downloader=downloader
    )


def list_agent_groups(params: dict | None = None) -> list[dict]:
    """List AgentGroup definitions from resources shelf and user storage."""
    if not _agent_group_catalog_bound():
        return []
    from openjiuwen.agent_teams.experts import load_agent_group_package

    resources = {path.name: path for path in _iter_resource_package_dirs(_AGENT_GROUP_KIND)}
    local = {
        path.name: path
        for path in _iter_local_package_dirs(get_local_root(_AGENT_GROUP_KIND))
    }
    built_in = {
        path.name: path
        for path in _iter_local_package_dirs(_built_in_root(_AGENT_GROUP_KIND))
    }
    for package_id in sorted(local):
        if package_id in resources:
            raise ValueError(
                f"agent_group package conflict: {package_id} exists in local and resources"
            )
        if package_id in built_in:
            raise ValueError(
                f"agent_group package conflict: {package_id} exists in local and built_in"
            )

    candidates: list[tuple[str, Path]] = [
        ("builtin", package_dir) for package_dir in resources.values()
    ]
    candidates.extend(
        ("builtin", package_dir)
        for package_id, package_dir in built_in.items()
        if package_id not in resources
    )
    candidates.extend(("local", package_dir) for package_dir in local.values())

    market = _marketplace_index(read_agent_group_marketplace_entries())

    def newest_first(item: tuple[str, Path]) -> tuple[int, str]:
        package_dir = item[1]
        updated_at_ns = (market.get(package_dir.name) or {}).get("updated_at_ns")
        if not isinstance(updated_at_ns, int):
            try:
                updated_at_ns = (package_dir / "manifest.json").stat().st_mtime_ns
            except OSError:
                updated_at_ns = 0
        return -updated_at_ns, package_dir.name

    cards: list[dict] = []
    for source, package_dir in sorted(candidates, key=newest_first):
        try:
            card = _build_agent_group_card(
                package_dir,
                source=source,
                marketplace=market.get(package_dir.name),
                load_package=load_agent_group_package,
            )
        except (OSError, ValueError):
            logger.warning(
                "Skipping unloadable agent_group package: %s",
                package_dir,
                exc_info=True,
            )
            continue
        cards.append(card)
    return _apply_list_source_filter(cards, params)


async def list_agent_groups_with_hub(
    params: dict | None = None, *, hub_port: HubAssetPort | None = None
) -> list[dict]:
    """Combine local groups with the separately typed Hub group catalog."""
    if not _agent_group_catalog_bound():
        return []
    cards = list_agent_groups(None)
    by_id: dict[str, dict] = {}
    for card in cards:
        package_id = card["id"]
        record = hub_install_state_store(_AGENT_GROUP_KIND).get_by_package_id(package_id)
        if record is not None and record.kind == "agent_group":
            card = {**card, "id": record.asset_id, "name": package_id, "source": "hub"}
        by_id[card["id"]] = card
    source_filter = params.get("filter") if isinstance(params, dict) else None
    if source_filter in {"local", "mine"}:
        return _filter_allowed_cards(
            "agent_group",
            _apply_list_source_filter(list(by_id.values()), params),
        )

    query = str((params or {}).get("query") or "").strip()
    if query:
        by_id = {
            card_id: card
            for card_id, card in by_id.items()
            if _matches_market_search(card, query)
        }

    port = hub_port or create_package_hub_port("agent_group")
    cache_state = None
    if (
        not query
        and isinstance(params, dict)
        and params.get("cache_mode") == "prefer_cache"
    ):
        from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import cached_asset_catalog
        remote, cache_state = await cached_asset_catalog(
            port,
            "agent_group",
            refresh=bool(params.get("refresh")),
        )
    else:
        try:
            remote = []
            for page_no in range(1, 101):
                page = await port.search_assets(
                    HubSearchRequest(kind="agent_group", query=query, page=page_no)
                )
                remote.extend(page.items)
                if not page.items or len(remote) >= page.total:
                    break
        except Exception:
            logger.warning("Failed to list Hub agent groups", exc_info=True)
            remote = []
    if query:
        remote = [
            item for item in remote if hub_asset_matches_visible_query(item, query)
        ]
    for item in remote:
        if item.kind != "agent_group":
            continue
        existing = by_id.get(item.asset_id)
        if existing is not None:
            by_id[item.asset_id] = {
                **existing,
                "displayName": _i18n(item.display_name, item.package_name or item.asset_id),
                "displayDescription": _i18n(item.short_description),
                "category": item.category_name or existing.get("category", ""),
                "avatar": resolve_package_avatar_url(item.icon_uri),
                "tags": [_i18n(tag, tag) for tag in item.tags],
                "version": item.public_latest_version,
            }
            continue
        by_id[item.asset_id] = {
            "id": item.asset_id,
            "name": item.package_name or item.asset_id,
            "displayName": _i18n(item.display_name, item.package_name or item.asset_id),
            "displayDescription": _i18n(item.short_description),
            "category": item.category_name,
            "source": "hub",
            "installed": False,
            "avatar": resolve_package_avatar_url(item.icon_uri),
            "tags": [_i18n(tag, tag) for tag in item.tags],
            "version": item.public_latest_version,
            "memberCount": 0,
            "members": [],
            "skills": [],
            "capabilities": {"canUse": False, "canInstall": True, "canUninstall": False,
                             "canPreviewFiles": True, "canEdit": False, "canPublish": False},
        }
    result = _apply_list_source_filter(list(by_id.values()), params)
    if cache_state is not None:
        from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import CatalogCards
        result = CatalogCards(result, cache_state)
    return _filter_allowed_cards("agent_group", result)


def _filter_allowed_cards(kind: str, cards: list[dict]) -> list[dict]:
    """企业版按允许名单收目录。保留 Hub 缓存标记。"""
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
        filter_cards as filter_allowed_cards,
    )

    filtered = filter_allowed_cards(kind, list(cards))
    cache = getattr(cards, "cache", None)
    if cache is None:
        return filtered
    from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import CatalogCards

    return CatalogCards(filtered, cache)


def _require_package_allowed(kind: str, package_id: str) -> None:
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import require_allowed

    require_allowed(kind, package_id)


def _package_allowed(kind: str, package_id: str) -> bool:
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import allows

    return allows(kind, package_id)


def _build_agent_group_card(
    package_dir: Path,
    *,
    source: str,
    marketplace: dict | None,
    load_package: Any,
    include_details: bool = False,
) -> dict:
    """Build the public AgentGroup card without leaking paths or prompts.

    AgentGroup MCP configuration is intentionally not part of the Web contract
    in this release.  Only members and Skills are exposed for selection and
    inspection.
    """
    manifest = read_package_manifest(package_dir)
    if manifest is None:
        raise ValueError(
            f"agent_group package missing/corrupt manifest.json: {package_dir.name}"
        )
    templates = load_package(package_dir)
    member_templates = manifest.get("member_templates")
    member_templates = member_templates if isinstance(member_templates, dict) else {}
    members: list[dict[str, Any]] = []
    for member_id, template in templates.items():
        member_card = _agent_group_member_card(package_dir, member_id)
        raw_template_id = member_templates.get(member_id)
        agent_template_id = (
            raw_template_id.strip()
            if isinstance(raw_template_id, str) and raw_template_id.strip()
            else member_id
        )
        raw_display_name = member_card.display_name if member_card is not None else ""
        if raw_display_name in ("", {}):
            raw_display_name = member_card.name if member_card is not None else ""
        display_name_fallback = str(getattr(template.agent_card, "name", "") or member_id)
        members.append(
            {
                "id": member_id,
                "agentTemplateId": agent_template_id,
                "displayName": _i18n(raw_display_name, display_name_fallback),
                "displayDescription": _i18n(template.agent_card.description),
                "role": "leader" if member_id == "leader" else "member",
                "avatar": resolve_package_avatar_url(
                    member_card.avatar if member_card is not None else None,
                    package_dir=package_dir / "agents" / member_id,
                ),
            }
        )

    skill_dirs: dict[str, Path] = {}
    for template in templates.values():
        for skill in template.skills:
            skill_dir = Path(skill.dir)
            skill_dirs.setdefault(skill_dir.name, skill_dir)
    skills: list[dict] = []
    for skill_id, skill_dir in sorted(skill_dirs.items()):
        metadata = _parse_skill_frontmatter(skill_dir / "SKILL.md")
        skills.append(
            {
                "id": skill_id,
                "displayName": _i18n(metadata.get("name"), skill_id),
                "displayDescription": _i18n(metadata.get("description")),
                "avatar": "",
            }
        )

    package_id = package_dir.name
    installed = bool(marketplace and marketplace.get("installed", False))
    category = manifest.get("category")
    tags = manifest.get("tags")
    card: dict[str, Any] = {
        "id": package_id,
        "name": package_id,
        "displayName": _i18n(manifest.get("display_name"), package_id),
        "displayDescription": _i18n(
            manifest.get("display_description"),
            str(manifest.get("description") or ""),
        ),
        "category": category if isinstance(category, str) else "",
        "tags": tags if isinstance(tags, list) else [],
        "source": source,
        "installed": installed,
        "avatar": resolve_package_avatar_url(manifest.get("avatar"), package_dir=package_dir),
        "memberCount": len(members),
        "members": members,
        "skills": skills,
        "capabilities": {
            "canUse": installed,
            "canInstall": not installed,
            "canUninstall": installed or source == "local",
            "canPreviewFiles": True,
            "canEdit": False,
            "canPublish": installed,
        },
    }
    if include_details:
        version = manifest.get("version")
        quick_inputs = manifest.get("quick_inputs")
        instruction = manifest.get("instruction")
        try:
            updated_at = datetime.fromtimestamp(
                (package_dir / "manifest.json").stat().st_mtime,
                tz=timezone.utc,
            ).isoformat().replace("+00:00", "Z")
        except OSError:
            updated_at = ""
        persona_text, persona_language = _persona_face(instruction)
        card.update(
            {
                "version": version if isinstance(version, str) else "",
                "updatedAt": updated_at,
                "details": _read_readme_details(package_dir)
                or str(manifest.get("description") or ""),
                "persona": persona_text,
                # Face the persona text came from; the editor sends it back as
                # update's language so an EN UI never writes the backfilled zh
                # text into the en face (CR-004).
                "personaLanguage": persona_language,
                "leaderId": "leader",
                "quickInputs": quick_inputs if isinstance(quick_inputs, list) else [],
                # "skills" is the display union (group-level + member-owned);
                # the editor must echo only the manifest's own group-level
                # skills, or saving sends member-private names that update
                # validation rejects.
                "groupSkills": _map_skills(package_dir, manifest),
            }
        )
    return card


def disabled_agent_group_runtimes(package: Any) -> list[str]:
    """Read current switches before selecting an expert team."""
    from openjiuwen.agent_teams.external import external_cli_agent_spec_from_template
    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.common.config_panel.external_cli_read import flatten_external_cli_agents_for_config_panel

    switches = flatten_external_cli_agents_for_config_panel(get_config())
    disabled: list[str] = []
    for template in package.templates.values():
        external = external_cli_agent_spec_from_template(template)
        if external is None:
            continue
        name = external.cli_agent
        if switches.get(f"external_cli_agent_{name}_enabled") != "true" and name not in disabled:
            disabled.append(name)
    return disabled


def show_agent_group(name: str) -> dict | None:
    """Return one valid AgentGroup detail card, or ``None`` when absent."""
    from openjiuwen.agent_teams.experts import load_agent_group_package

    resolved = _resolve_agent_group_definition_dir(name)
    if resolved is None:
        return None
    package_dir, source = resolved
    market = _marketplace_index(read_agent_group_marketplace_entries())
    # Keep show as strict as Team assembly and list: a corrupt/unloadable group
    # must never be presented as selectable detail data.
    card = _build_agent_group_card(
        package_dir,
        source=source,
        marketplace=market.get(package_dir.name),
        load_package=load_agent_group_package,
        include_details=True,
    )

    if card is not None:
        from openjiuwen.agent_teams.experts import load_agent_group_package_bundle

        package = load_agent_group_package_bundle(package_dir)
        card["disabledRuntimes"] = disabled_agent_group_runtimes(package)
    return card


async def show_agent_group_with_hub(
    name: str, *, hub_port: HubAssetPort | None = None
) -> dict | None:
    """Return local group details or public Hub metadata before installation."""
    if not _package_allowed("agent_group", name):
        return None
    store = hub_install_state_store(_AGENT_GROUP_KIND)
    record = store.get(name)
    if record is not None and record.kind == "agent_group":
        local = show_agent_group(record.package_id)
        if local is not None:
            return {**local, "id": record.asset_id, "source": "hub"}
    local = show_agent_group(name)
    if local is not None:
        return local
    port = hub_port or create_package_hub_port("agent_group")
    detail = await port.query_asset(HubAssetQuery(kind="agent_group", asset_id=name))
    if detail.kind != "agent_group" or detail.asset_id != name:
        raise ValueError("Hub agent group identity mismatch")
    return {
        "id": detail.asset_id,
        "name": detail.package_name or detail.asset_id,
        "displayName": _i18n(detail.display_name, detail.package_name or detail.asset_id),
        "displayDescription": _i18n(detail.short_description),
        "details": detail.detail_description,
        "category": "",
        "source": "hub",
        "installed": False,
        "avatar": resolve_package_avatar_url(detail.icon_uri),
        "tags": [_i18n(tag, tag) for tag in detail.tags],
        "version": detail.version,
        "memberCount": 0,
        "members": [],
        "skills": [],
        "capabilities": {"canUse": False, "canInstall": True, "canUninstall": False,
                         "canPreviewFiles": True, "canEdit": False, "canPublish": False},
    }


def list_plugin_packages(params: dict | None = None) -> list[dict]:
    """List plugin cards from resources shelf + user local/."""
    market = _marketplace_index(read_plugin_marketplace_entries())
    cards = _list_equipment_cards(
        kind=_PLUGIN_PACKAGE_KIND,
        package_type="plugin",
        local_root=get_local_root(_PLUGIN_PACKAGE_KIND),
        built_in_root=_built_in_root(_PLUGIN_PACKAGE_KIND),
        marketplace_by_id=market,
    )
    cards = [card for card in cards if card["id"] not in _RETIRED_AGENT_PLUGINS]
    return _apply_list_source_filter(cards, params, package_kind=_PLUGIN_PACKAGE_KIND)


def show_agent_template(name: str) -> dict | None:
    """Return one agent_template detail card, or None if missing/bad."""
    resolved = _resolve_show_package_dir(
        name,
        kind_label="agent_template",
        local_root=get_local_root(_AGENT_TEMPLATE_KIND),
        built_in_root=_built_in_root(_AGENT_TEMPLATE_KIND),
        resources_root=_resources_root(_AGENT_TEMPLATE_KIND),
    )
    if resolved is None:
        return None
    pkg_dir, source = resolved
    market = _marketplace_index(read_agent_template_marketplace_entries())
    marketplace = market.get(pkg_dir.name)
    return _build_show_card(
        pkg_dir,
        package_type="agent_template",
        marketplace=marketplace,
        source=source,
    )


def _resolve_plugin_show_dir(name: str) -> tuple[Path, str] | None:
    resolved = _resolve_show_package_dir(
        name,
        kind_label="plugin",
        local_root=get_local_root(_PLUGIN_PACKAGE_KIND),
        built_in_root=_built_in_root(_PLUGIN_PACKAGE_KIND),
        resources_root=_resources_root(_PLUGIN_PACKAGE_KIND),
    )
    return None if name in _RETIRED_AGENT_PLUGINS else resolved



def show_plugin_package(name: str) -> dict | None:
    """Return one plugin detail card, or None if missing/bad."""
    resolved = _resolve_plugin_show_dir(name)
    if resolved is None:
        return None
    pkg_dir, source = resolved
    market = _marketplace_index(read_plugin_marketplace_entries())
    marketplace = market.get(pkg_dir.name)
    card = _build_show_card(
        pkg_dir,
        package_type="plugin",
        marketplace=marketplace,
        source=source,
    )
    return card


def _hub_detail_card(
    detail: HubAssetDetail,
) -> dict[str, Any]:
    return {
        "id": detail.asset_id,
        "packageName": detail.package_name or detail.asset_id,
        "displayName": _i18n(
            detail.display_name, detail.package_name or detail.asset_id
        ),
        "displayDescription": _i18n(detail.short_description),
        "source": "hub",
        "avatar": detail.icon_uri,
        "version": detail.version,
        "details": detail.detail_description or detail.short_description,
        "tags": [_i18n(tag, tag) for tag in detail.tags],
        "skills": [],
        "tools": [],
        "rails": [],
        "mcps": [],
        "installed": False,
        "update_time": detail.update_time,
        **_hub_metric_fields(detail),
        "connection_state": "disconnected",
        "pending_connectors": [],
        "quickInputs": [],
    }


_CAPABILITY_FIELDS = {
    "skill": "skills",
    "tool": "tools",
    "rail": "rails",
    "mcp": "mcps",
}


def _hub_card_with_capabilities(detail: HubAssetDetail) -> dict[str, Any]:
    """Render a detail card from Hub metadata plus the published package profile.

    The version endpoint already returns ``agent_package_profile``, so skills/tools/rails/
    connectors and quick inputs can be shown without downloading the package archive.
    """
    card = _hub_detail_card(detail)
    profile = detail.package_profile if isinstance(detail.package_profile, dict) else {}
    capabilities = profile.get("capabilities")
    if isinstance(capabilities, list):
        for entry in capabilities:
            if not isinstance(entry, dict):
                continue
            field = _CAPABILITY_FIELDS.get(str(entry.get("kind") or "").strip())
            if field is None:
                continue
            identifier = str(entry.get("id") or "").strip()
            if not identifier:
                continue
            card[field].append(
                {
                    "id": identifier,
                    "displayName": _i18n(entry.get("name"), identifier),
                    "displayDescription": _i18n(entry.get("description")),
                }
            )
    quick_inputs = profile.get("quick_inputs")
    if isinstance(quick_inputs, list):
        card["quickInputs"] = [item for item in quick_inputs if isinstance(item, str)]
    persona = profile.get("persona_markdown")
    if isinstance(persona, str) and persona.strip():
        card["persona"] = persona
    manifest_tags = profile.get("manifest_tags")
    if isinstance(manifest_tags, list) and manifest_tags and not card["tags"]:
        card["tags"] = [_i18n(tag, str(tag)) for tag in manifest_tags]
    return card


def _apply_hub_identity(card: dict[str, Any], detail: HubAssetDetail) -> dict[str, Any]:
    card["id"] = detail.asset_id
    card["packageName"] = detail.package_name or detail.asset_id
    card["source"] = "hub"
    card["editable"] = False
    if not card.get("avatar"):
        card["avatar"] = detail.icon_uri
    if not card.get("version"):
        card["version"] = detail.version
    return card


def _build_show_card_from_zip(
    body: bytes,
    package_root: str,
    *,
    package_type: str,
    package_id: str,
) -> dict | None:
    """Build a show card from a Hub ZIP without extracting it to disk."""
    text = _zip_member_text(body, package_root, "manifest.json")
    if text is None:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    manifest, _changed = _canonical_hub_manifest(parsed, package_type=package_type)
    if manifest.get("package_type") != package_type:
        return None

    def read_text(rel: str) -> str | None:
        return _zip_member_text(body, package_root, rel)

    version = manifest.get("version")
    tags = manifest.get("tags")
    details = read_text("README.md") or ""
    if package_type == "agent_template":
        description = manifest.get("description")
        details = description if isinstance(description, str) else ""
    display_description = (
        _manifest_display_description(manifest)
        if package_type == "agent_template"
        else (manifest.get("display_description") or {})
    )
    card: dict[str, Any] = {
        "id": package_id,
        "displayName": manifest.get("display_name") or package_id,
        "displayDescription": display_description,
        "source": "hub",
        "avatar": _resolve_zip_avatar(body, package_root, manifest),
        "version": version if isinstance(version, str) else "",
        "details": details,
        "tags": tags if isinstance(tags, list) else [],
        "skills": _map_skills_with_reader(manifest, read_text),
        "tools": _map_class_entries(manifest, "tools"),
        "rails": _map_class_entries(manifest, "rails"),
        "mcps": _map_mcps_with_reader(manifest, read_text),
        "installed": False,
    }
    card["connection_state"] = _package_connection_state(manifest, installed=False)
    card["pending_connectors"] = unready_connectors(
        _connector_names_from_manifest(manifest)
    )
    quick = manifest.get("quick_inputs")
    card["quickInputs"] = quick if isinstance(quick, list) else []
    return card


async def _show_equipment_with_hub(
    kind: str,
    name: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> dict | None:
    hub_asset_kind = _hub_asset_kind(kind)
    state_store = hub_install_state_store(kind)
    record = state_store.get(name) or state_store.get_by_package_id(name)
    local_name = record.package_id if record is not None else name
    local_card = (
        show_agent_template(local_name)
        if kind == _AGENT_TEMPLATE_KIND
        else show_plugin_package(local_name)
    )
    if local_card is not None:
        if record is not None and record.kind == hub_asset_kind:
            local_card.update(
                {
                    "id": record.asset_id,
                    "packageName": record.package_id,
                    "source": "hub",
                    "installedVersion": record.version,
                }
            )
            if not local_card.get("version"):
                local_card["version"] = record.version
            if not local_card.get("avatar"):
                port = hub_port or create_package_hub_port(hub_asset_kind)
                try:
                    remote = await port.query_asset(
                        HubAssetQuery(
                            kind=hub_asset_kind, asset_id=record.asset_id
                        )
                    )
                except Exception:
                    logger.warning(
                        "[extension_package_manager] failed to query Hub icon for %s",
                        record.asset_id,
                        exc_info=True,
                    )
                else:
                    local_card = _apply_hub_identity(local_card, remote)
        return local_card
    port = hub_port or create_package_hub_port(hub_asset_kind)
    remote_asset_id = record.asset_id if record is not None else name
    remote = await port.query_asset(
        HubAssetQuery(kind=hub_asset_kind, asset_id=remote_asset_id)
    )
    if remote.kind != hub_asset_kind:
        raise ValueError(f"Hub package type mismatch: {name}")
    if remote.asset_id != remote_asset_id:
        raise ValueError(
            f"Hub asset id mismatch: expected {remote_asset_id!r}, "
            f"got {remote.asset_id!r}"
        )
    # Return the Hub metadata card immediately instead of downloading the package.
    # The ZIP is only required for the files tab and for installing, and both of those
    # paths load it on demand, so opening a detail page never waits for a download.
    card = _hub_card_with_capabilities(remote)
    if not card["details"]:
        # Packages imported from outside the app may carry no description at all; read the
        # README instead of leaving the detail page empty. This never downloads the archive.
        reader = getattr(port, "read_public_readme", None)
        if callable(reader):
            readme = await reader(remote.asset_id, remote.version)
            if readme:
                card["details"] = readme
    return card


async def show_agent_template_with_hub(
    name: str, *, hub_port: HubAssetPort | None = None, downloader: Any = None
) -> dict | None:
    if not _package_allowed("agent_template", name):
        return None
    card = await _show_equipment_with_hub(
        _AGENT_TEMPLATE_KIND, name, hub_port=hub_port, downloader=downloader
    )
    if card is not None:
        avatar = card.get("avatar")
        if isinstance(avatar, str) and avatar.lower().startswith("data:image/"):
            card["avatar"] = resolve_package_avatar_url(avatar)
    return card


async def show_plugin_package_with_hub(
    name: str, *, hub_port: HubAssetPort | None = None, downloader: Any = None
) -> dict | None:
    return await _show_equipment_with_hub(
        _PLUGIN_PACKAGE_KIND, name, hub_port=hub_port, downloader=downloader
    )


def manifest_connector_names(kind: str, package_id: str) -> list[str]:
    """Return deduplicated connector names from a package manifest (read-only).

    Resolves local → built_in → resources (same as show). Does not write disk.
    """
    if kind == _AGENT_TEMPLATE_KIND:
        kind_label = "agent_template"
    elif kind == _PLUGIN_PACKAGE_KIND:
        kind_label = "plugin"
    else:
        raise ValueError(f"unknown package kind: {kind}")

    resolved = _resolve_show_package_dir(
        package_id,
        kind_label=kind_label,
        local_root=get_local_root(kind),
        built_in_root=_built_in_root(kind),
        resources_root=_resources_root(kind),
    )
    if resolved is None:
        raise ValueError(f"{kind_label} package not found: {package_id}")
    pkg_dir, _source = resolved
    manifest = read_package_manifest(pkg_dir)
    if manifest is None:
        raise ValueError(
            f"{kind_label} package missing/corrupt manifest.json: {pkg_dir.name}"
        )

    specs = manifest.get("mcps")
    if specs is None:
        return []
    if not isinstance(specs, list):
        raise ValueError(
            f"{kind_label} package invalid mcps in manifest.json: {pkg_dir.name}"
        )

    names: list[str] = []
    seen: set[str] = set()
    for spec in specs:
        if not isinstance(spec, dict) or "connector" not in spec:
            continue
        connector = spec.get("connector")
        if not isinstance(connector, str) or not connector.strip():
            raise ValueError(
                f"mcp connector entry must be {{'connector': <non-empty str>}}: {spec!r}"
            )
        name = connector.strip()
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def collect_connectors_for_packages(
    *,
    agent_template_id: str | None = None,
    plugin_ids: list[str] | None = None,
    skip_missing: bool = False,
) -> list[str]:
    """Deduplicate connector names across one expert and/or many plugins.

    When ``skip_missing`` is True, packages that raise from
    ``manifest_connector_names`` are skipped (chat.send reconcile). When False,
    errors propagate (install / send gates).
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(kind: str, package_id: str) -> None:
        try:
            names = manifest_connector_names(kind, package_id)
        except (ValueError, RuntimeError, TypeError, OSError):
            if skip_missing:
                return
            raise
        for name in names:
            if name not in seen:
                seen.add(name)
                out.append(name)

    if isinstance(agent_template_id, str) and agent_template_id.strip():
        _add(_AGENT_TEMPLATE_KIND, agent_template_id.strip())
    for raw in plugin_ids or []:
        if isinstance(raw, str) and raw.strip():
            _add(_PLUGIN_PACKAGE_KIND, raw.strip())
    return out


def unready_connectors(names: list[str]) -> list[str]:
    """Return connector names that are not fully connected (read-only).

    Ready means ``state == "connected"`` only. Missing records, ``connecting``,
    and any other state are unready. Does not call ``connect_mcp`` and does not
    consult ``list_connected_mcps`` (which treats ``connecting`` as live).
    ``enabled=false`` does not make a connected connector unready.
    """
    unready: list[str] = []
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        rec = get_mcp_record(name)
        if not isinstance(rec, dict) or rec.get("state") != "connected":
            unready.append(name)
    return unready


def pending_agent_group_connectors(package_dir: Path) -> list[str]:
    """Check the group manifest and its declared members in roster order."""
    from openjiuwen.agent_teams.experts import load_agent_group_card

    root = Path(extended_path(package_dir))
    manifest = read_package_manifest(root)
    if manifest is None:
        raise ValueError(f"agent_group package missing/corrupt manifest.json: {package_dir.name}")
    names = _connector_names_from_manifest(manifest)
    for member in load_agent_group_card(root).members:
        names.extend(member.card.connectors)
    return unready_connectors(list(dict.fromkeys(names)))


def install_equipment_gated(kind: str, params: dict) -> tuple[bool, dict[str, Any]]:
    """Gate connector readiness then install. Returns ``(ok, payload)``.

    Pure-read until install: does not call ``connect_mcp``. Unready connectors
    yield ``ok=False`` with ``pending_connectors`` and do not write marketplace.
    """
    if kind == _AGENT_TEMPLATE_KIND:
        kind_label = "agent_template"
        install_fn = install_agent_template
    elif kind == _PLUGIN_PACKAGE_KIND:
        kind_label = "plugin"
        install_fn = install_plugin_package
    else:
        raise ValueError(f"unknown package kind: {kind}")

    package_id = lifecycle_package_id(params, kind_label)
    pending = unready_connectors(manifest_connector_names(kind, package_id))
    if pending:
        return False, {
            "error": f"connector not connected: {', '.join(pending)}",
            "pending_connectors": list(pending),
        }
    install_fn(params)
    return True, {}


def _equipment_definition_exists(kind: str, package_id: str) -> bool:
    resources = _resources_root(kind)
    candidates = [
        get_local_root(kind) / package_id,
        _built_in_root(kind) / package_id,
    ]
    if resources is not None:
        candidates.append(resources / package_id)
    return any(candidate.is_dir() for candidate in candidates)


async def prepare_hub_equipment(
    kind: str,
    package_id: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
    staging_root: Path | None = None,
) -> str:
    """Download and validate Hub equipment, optionally into a staging root."""
    hub_asset_kind = _hub_asset_kind(kind)
    kind_label = hub_asset_kind
    package_type = hub_asset_kind

    def validate_package(package_root: Path, expected_package_id: str) -> None:
        _normalize_hub_equipment_manifest(package_root, package_type=package_type)
        # An aliased install must answer to its own directory id, otherwise the
        # id check below and the runtime loader still see the Hub package name.
        _rename_hub_package_identity(package_root, expected_package_id, package_type)
        _validate_package_manifest(package_root, kind_label, package_type)
        manifest = read_package_manifest(package_root)
        if manifest is None:
            raise ValueError(f"{kind_label} package missing/corrupt manifest.json")
        manifest_id = _package_id_from_manifest(
            manifest, package_type=package_type, kind_label=kind_label
        )
        if manifest_id != expected_package_id:
            raise ValueError(
                f"Hub {kind_label} package id mismatch: expected "
                f"{expected_package_id!r}, "
                f"got {manifest_id!r}"
            )

    def reject_conflict(runtime_package_id: str) -> None:
        _discard_orphaned_built_in_copy(kind, runtime_package_id)
        _assert_package_id_available(
            runtime_package_id,
            local_root=get_local_root(kind),
            built_in_root=_built_in_root(kind),
            kind=kind_label,
            resources_root=_resources_root(kind),
        )

    def write_marketplace(record: Any) -> None:
        if kind == _PLUGIN_PACKAGE_KIND:
            upsert_plugin_marketplace_entry(
                record.package_id,
                installed=False,
                source="hub",
                update_time=record.update_time,
            )
        else:
            upsert_agent_template_marketplace_entry(
                record.package_id,
                installed=False,
                source="hub",
                update_time=record.update_time,
            )

    result = await install_hub_asset_package(
        kind=hub_asset_kind,
        asset_id=package_id,
        destination_root=staging_root if staging_root is not None else get_local_root(kind),
        state_store=HubInstallStateStore(staging_root) if staging_root is not None else hub_install_state_store(kind),
        package_name_validator=lambda value: reject_package_name(
            value, f"Hub {kind_label} package"
        ),
        package_validator=validate_package,
        package_id_resolver=None if staging_root is not None else _hub_package_id_resolver(kind),
        conflict_validator=None if staging_root is not None else reject_conflict,
        on_committed=None if staging_root is not None else write_marketplace,
        on_rollback=None if staging_root is not None else lambda runtime_package_id: _remove_marketplace_entry(
            kind, runtime_package_id
        ),
        hub_port=hub_port or create_package_hub_port(hub_asset_kind),
        downloader=downloader or _create_package_hub_downloader(hub_asset_kind),
    )
    return result.package_id


async def install_equipment_from_hub_gated(
    kind: str,
    params: dict,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
    before_replace: Any = None,
) -> tuple[bool, dict[str, Any]]:
    kind_label = _hub_asset_kind(kind)
    requested_id = lifecycle_package_id(params, kind_label)
    if kind == _AGENT_TEMPLATE_KIND and not _package_allowed(kind_label, requested_id):
        return False, {"error": f"package not allowed: {kind_label} {requested_id}"}
    state_store = hub_install_state_store(kind)
    if kind == _PLUGIN_PACKAGE_KIND:
        if (params.get("from_hub") or params.get("replace_local")
                or not _equipment_definition_exists(kind, requested_id)):
            from jiuwenswarm.server.runtime.plugin_package_replacement import handle_local_conflict

            conflict_result = await handle_local_conflict(
                params, hub_port=hub_port, downloader=downloader, before_replace=before_replace,
            )
            if conflict_result is not None:
                return conflict_result
    record = state_store.get(requested_id) or state_store.get_by_package_id(
        requested_id
    )
    runtime_package_id = record.package_id if record is not None else requested_id
    if not _equipment_definition_exists(kind, runtime_package_id):
        runtime_package_id = await prepare_hub_equipment(
            kind,
            requested_id,
            hub_port=hub_port,
            downloader=downloader,
        )
    ok, payload = install_equipment_gated(kind, {"id": runtime_package_id})
    record = state_store.get(requested_id) or state_store.get_by_package_id(
        runtime_package_id
    )
    if record is not None:
        _upsert_marketplace_entry(
            kind,
            runtime_package_id,
            fields={"installed": ok, "source": "hub"},
            update_time=record.update_time,
        )
    return ok, payload


_CONNECTOR_UNINSTALL_NOTICE = (
    "本装备依赖的 connector 仍保持连接，可在 MCP 管理页断开"
)


def uninstall_equipment_with_notice(kind: str, params: dict) -> dict[str, Any]:
    """Uninstall a package; return success payload (connector notice if any).

    Connector MCP records are not recycled on uninstall. When the package
    declared connectors, the success payload includes a ``notice`` tip.
    """
    if kind == _AGENT_TEMPLATE_KIND:
        uninstall_fn = uninstall_agent_template
    elif kind == _PLUGIN_PACKAGE_KIND:
        uninstall_fn = uninstall_plugin_package
    else:
        raise ValueError(f"unknown package kind: {kind}")

    package_id = resolve_equipment_runtime_id(kind, params.get("id"))
    connectors = manifest_connector_names(kind, package_id)
    uninstall_fn(params)
    if connectors:
        return {"notice": _CONNECTOR_UNINSTALL_NOTICE}
    return {}


def resolve_equipment_runtime_id(kind: str, identifier: Any) -> str:
    """Translate a Hub asset UUID to its local runtime package identifier."""
    package_id = lifecycle_package_id({"id": identifier}, _hub_asset_kind(kind))
    store = hub_install_state_store(kind)
    record = store.get(package_id) or store.get_by_package_id(package_id)
    return record.package_id if record is not None else package_id


def _agent_template_preview_dir(name: str) -> Path:
    """Resolve an expert package dir for file preview, including uninstalled shelf items."""
    package_id = resolve_equipment_runtime_id(_AGENT_TEMPLATE_KIND, name)
    resolved = _resolve_agent_template_definition_dir(package_id)
    if resolved is None:
        raise ValueError(f"agent_template package not found: {package_id}")
    pkg_dir, _ = resolved
    return pkg_dir


def _clear_hub_preview_archives() -> None:
    """Drop the in-process Hub preview ZIP cache."""
    _HUB_PREVIEW_ARCHIVES.clear()


def _store_hub_preview_archive(
    key: tuple[str, str, str, bool], archive: _HubPreviewArchive
) -> _HubPreviewArchive:
    _HUB_PREVIEW_ARCHIVES.pop(key, None)
    _HUB_PREVIEW_ARCHIVES[key] = archive
    while len(_HUB_PREVIEW_ARCHIVES) > _HUB_PREVIEW_ARCHIVE_LIMIT:
        _HUB_PREVIEW_ARCHIVES.popitem(last=False)
    return archive


def _zip_package_root(file_paths: list[PurePosixPath], kind_label: str) -> PurePosixPath:
    """Return the package root inside a ZIP: this archive, or exactly one child folder."""
    if any(path == PurePosixPath("manifest.json") for path in file_paths):
        return PurePosixPath()
    candidates = [
        path.parts[0]
        for path in file_paths
        if len(path.parts) == 2 and path.name == "manifest.json"
    ]
    unique = list(dict.fromkeys(candidates))
    if len(unique) != 1:
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json")
    return PurePosixPath(unique[0])


def _zip_info_for_relative(
    members: list[tuple[zipfile.ZipInfo, PurePosixPath]], relative: PurePosixPath
) -> zipfile.ZipInfo:
    wanted = relative.as_posix()
    for info, path in members:
        if path.as_posix() == wanted and not info.is_dir():
            return info
    raise ValueError(f"file not found: {wanted}")


def _zip_member_bytes(body: bytes, package_root: str, rel: str) -> bytes | None:
    relative = PurePosixPath(str(rel or "").strip().replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        return None
    root = PurePosixPath(package_root) if package_root else PurePosixPath()
    member = root / relative if root.parts else relative
    try:
        with zipfile.ZipFile(io.BytesIO(body), "r") as archive:
            members = HubPackageDownloader.validated_members(archive)
            info = _zip_info_for_relative(members, member)
            if stat.S_ISLNK(info.external_attr >> 16):
                return None
            return archive.read(info)
    except (ValueError, zipfile.BadZipFile):
        return None


def _zip_member_text(body: bytes, package_root: str, rel: str) -> str | None:
    data = _zip_member_bytes(body, package_root, rel)
    if data is None:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _resolve_zip_avatar(body: bytes, package_root: str, manifest: dict) -> str:
    raw = manifest.get("avatar")
    if not isinstance(raw, str):
        return ""
    rel = raw.strip().replace("\\", "/")
    if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
        return ""
    mime = _AVATAR_MIME.get(Path(rel).suffix.lower())
    if mime is None:
        return ""
    data = _zip_member_bytes(body, package_root, rel)
    if not data:
        return ""
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _inspect_hub_preview_zip(
    body: bytes, *, kind_label: str, package_type: str
) -> str:
    """Validate a Hub ZIP and return the package-root prefix inside it."""
    if not body.startswith(b"PK"):
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json")
    try:
        with zipfile.ZipFile(io.BytesIO(body), "r") as archive:
            members = HubPackageDownloader.validated_members(archive)
            files = [relative for info, relative in members if not info.is_dir()]
            package_root = _zip_package_root(files, kind_label)
            manifest_path = (
                package_root / "manifest.json"
                if package_root.parts
                else PurePosixPath("manifest.json")
            )
            info = _zip_info_for_relative(members, manifest_path)
            raw = archive.read(info)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json") from exc
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise ValueError(
            f"{kind_label} package missing/corrupt manifest.json"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json")
    canonical, _changed = _canonical_hub_manifest(parsed, package_type=package_type)
    declared = canonical.get("package_type")
    if declared != package_type:
        label = package_root.name if package_root.parts else kind_label
        raise ValueError(
            f"{kind_label} package wrong package_type: {label} "
            f"(expected {package_type}, got {declared!r})"
        )
    return "" if not package_root.parts else package_root.as_posix()


def _package_relative_from_zip(
    relative: PurePosixPath, package_root: PurePosixPath
) -> str | None:
    if not package_root.parts:
        rel = relative.as_posix()
        return None if rel in {".", ""} else rel
    try:
        stripped = relative.relative_to(package_root)
    except ValueError:
        return None
    rel = stripped.as_posix()
    if rel in {".", ""}:
        return None
    return rel


def _build_file_tree_from_zip(body: bytes, package_root: str) -> list[dict]:
    root = PurePosixPath(package_root) if package_root else PurePosixPath()
    with zipfile.ZipFile(io.BytesIO(body), "r") as archive:
        members = HubPackageDownloader.validated_members(archive)
        entries: list[tuple[str, int]] = []
        for info, relative in members:
            if info.is_dir():
                continue
            rel = _package_relative_from_zip(relative, root)
            if rel is None:
                continue
            entries.append((rel, info.file_size))
    return _nest_preview_tree(entries)


def _read_previewable_file_from_zip(
    body: bytes, package_root: str, rel_path: str
) -> dict:
    rel = str(rel_path or "").strip().replace("\\", "/")
    if not _is_previewable_file(rel):
        raise ValueError(f"file not previewable: {rel}")
    relative = PurePosixPath(rel)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError(f"path escapes package: {rel}")
    root = PurePosixPath(package_root) if package_root else PurePosixPath()
    member = root / relative if root.parts else relative
    with zipfile.ZipFile(io.BytesIO(body), "r") as archive:
        members = HubPackageDownloader.validated_members(archive)
        try:
            info = _zip_info_for_relative(members, member)
        except ValueError as exc:
            raise ValueError(f"file not found: {rel}") from exc
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError(f"symlink not allowed: {rel}")
        if info.file_size > _MAX_PREVIEW_FILE_BYTES:
            raise ValueError(f"file too large: {rel} ({info.file_size} bytes)")
        data = archive.read(info)
    size = len(data)
    if size > _MAX_PREVIEW_FILE_BYTES:
        raise ValueError(f"file too large: {rel} ({size} bytes)")
    if Path(rel).suffix.lower() == ".pdf":
        encoded = base64.b64encode(data).decode("ascii")
        return {
            "path": rel,
            "content": None,
            "download_url": f"data:application/pdf;base64,{encoded}",
        }
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = f"[二进制文件，大小 {size} bytes]"
    return {"path": rel, "content": _redact_preview_content(content, Path(rel).suffix)}


async def _download_hub_preview_bytes(downloader: Any, artifact: Any) -> bytes:
    download_bytes = getattr(downloader, "download_bytes", None)
    if not callable(download_bytes):
        raise ValueError("Hub preview downloader cannot provide ZIP bytes")
    body = await download_bytes(artifact)
    if not isinstance(body, (bytes, bytearray)):
        raise ValueError("Hub preview download did not return bytes")
    return bytes(body)


async def _load_hub_preview_archive(
    kind: str,
    identifier: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
    detail: HubAssetDetail | None = None,
) -> _HubPreviewArchive:
    """Download a Hub package ZIP for preview without installing or extracting it."""
    hub_asset_kind = _hub_asset_kind(kind)
    kind_label = hub_asset_kind
    package_type = hub_asset_kind
    asset_id = reject_package_name(identifier, kind_label)
    port = hub_port or create_package_hub_port(hub_asset_kind)
    if detail is None:
        detail = await port.query_asset(
            HubAssetQuery(kind=hub_asset_kind, asset_id=asset_id)
        )
    if detail.kind != hub_asset_kind:
        raise ValueError(f"Hub package type mismatch: {asset_id}")
    if detail.asset_id != asset_id:
        raise ValueError(
            f"Hub asset id mismatch: expected {asset_id!r}, got {detail.asset_id!r}"
        )
    version = str(detail.version or "").strip()
    if not version:
        raise ValueError(f"Hub package has no public version: {asset_id}")
    package_downloader = downloader or _create_package_hub_downloader(
        hub_asset_kind, retry_transient_errors=True
    )
    transport = getattr(port, "transport", None)
    verified = (
        getattr(transport, "verify", True) is not False
        and getattr(package_downloader, "verify", True) is not False
    )
    cache_key = (kind, asset_id, version, verified)
    cached = _HUB_PREVIEW_ARCHIVES.get(cache_key)
    if cached is not None:
        _HUB_PREVIEW_ARCHIVES.move_to_end(cache_key)
        return cached

    artifact = await port.resolve_download(
        HubDownloadRequest(kind=hub_asset_kind, asset_id=asset_id, version=version)
    )
    if artifact.kind != hub_asset_kind:
        raise ValueError(f"Hub artifact type mismatch: {asset_id}")
    if artifact.asset_id != asset_id:
        raise ValueError(
            f"Hub artifact asset id mismatch: expected {asset_id!r}, "
            f"got {artifact.asset_id!r}"
        )
    if artifact.version != version:
        raise ValueError(
            f"Hub artifact version mismatch: expected {version!r}, "
            f"got {artifact.version!r}"
        )

    body = await _download_hub_preview_bytes(package_downloader, artifact)
    package_root = _inspect_hub_preview_zip(
        body, kind_label=kind_label, package_type=package_type
    )
    return _store_hub_preview_archive(
        cache_key, _HubPreviewArchive(body=body, package_root=package_root)
    )


async def _resolve_agent_template_preview_with_hub(
    name: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> tuple[Path | None, _HubPreviewArchive | None]:
    """Resolve local expert files, or a Hub preview ZIP if the package is not installed."""
    try:
        return _agent_template_preview_dir(name), None
    except ValueError as exc:
        if "package not found" not in str(exc):
            raise
        archive = await _load_hub_preview_archive(
            _AGENT_TEMPLATE_KIND,
            name,
            hub_port=hub_port,
            downloader=downloader,
        )
        return None, archive


def _is_hidden_package_path(rel_posix: str) -> bool:
    """Hidden entries stay inside the package: preview and download both reject them."""
    if not rel_posix:
        return True
    return any(
        part.startswith(".") or part == "__pycache__"
        for part in rel_posix.split("/")
    )


def _read_previewable_file(pkg_dir: Path, rel_path: str) -> dict:
    rel = str(rel_path or "").strip().replace("\\", "/")
    if _is_hidden_package_path(rel):
        raise ValueError(f"file not previewable: {rel}")
    full_path = _reject_preview_path_symlink(pkg_dir, rel)
    size = full_path.stat().st_size
    if not _is_previewable_file(rel):
        # 无法在前端预览的类型仍提供下载地址，兑现“请下载后查看”的提示。
        # 不设过期时间：详情页长期停留后再点下载仍可用（与交付产物令牌一致）。
        from jiuwenswarm.agents.harness.common.tools.web_file_download import (
            WebFileDownloadManager,
            generate_file_download_token,
        )

        token = generate_file_download_token(str(full_path), session_id="package-file-preview")
        return {
            "path": rel,
            "content": None,
            "download_url": WebFileDownloadManager.generate_download_url(token),
        }
    if full_path.suffix.lower() == ".pdf":
        from jiuwenswarm.agents.harness.common.tools.web_file_download import build_file_download_info

        download = build_file_download_info(
            str(full_path), full_path.name, expires_in=600
        )
        return {
            "path": rel,
            "content": None,
            "download_url": download["download_url"],
        }
    if size > _MAX_PREVIEW_FILE_BYTES:
        raise ValueError(f"file too large: {rel} ({size} bytes)")
    try:
        content = full_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        content = f"[二进制文件，大小 {size} bytes]"
    return {
        "path": rel,
        "content": _redact_preview_content(content, full_path.suffix),
    }


def list_package_files(pkg_dir: Path) -> list[dict]:
    """Return the previewable file tree of one package directory."""
    return _build_file_tree(pkg_dir, pkg_dir)


def read_package_file(pkg_dir: Path, rel_path: str) -> dict:
    """Read one previewable file from a package directory."""
    return _read_previewable_file(pkg_dir, rel_path)


def list_agent_template_files(name: str) -> list[dict]:
    """Return the file tree for one agent_template package."""
    return list_package_files(_agent_template_preview_dir(name))


def read_agent_template_file(name: str, rel_path: str) -> dict:
    """Read one previewable file from an agent_template package."""
    return read_package_file(_agent_template_preview_dir(name), rel_path)


async def list_agent_template_files_with_hub(
    name: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> list[dict]:
    """List files, downloading an uninstalled Hub expert if needed."""
    _require_package_allowed("agent_template", name)
    pkg_dir, archive = await _resolve_agent_template_preview_with_hub(
        name, hub_port=hub_port, downloader=downloader
    )
    if archive is not None:
        return _build_file_tree_from_zip(archive.body, archive.package_root)
    if pkg_dir is None:
        raise ValueError(f"agent_template package not found: {name}")
    return _build_file_tree(pkg_dir, pkg_dir)


async def read_agent_template_file_with_hub(
    name: str,
    rel_path: str,
    *,
    hub_port: HubAssetPort | None = None,
    downloader: Any = None,
) -> dict:
    """Read one previewable file, downloading an uninstalled Hub expert if needed."""
    _require_package_allowed("agent_template", name)
    pkg_dir, archive = await _resolve_agent_template_preview_with_hub(
        name, hub_port=hub_port, downloader=downloader
    )
    if archive is not None:
        return _read_previewable_file_from_zip(
            archive.body, archive.package_root, rel_path
        )
    if pkg_dir is None:
        raise ValueError(f"agent_template package not found: {name}")
    return _read_previewable_file(pkg_dir, rel_path)


def list_agent_group_files(name: str) -> list[dict]:
    """Return the file tree for one AgentGroup definition."""
    record = hub_install_state_store(_AGENT_GROUP_KIND).get(name)
    if record is not None and record.kind == "agent_group":
        name = record.package_id
    resolved = _resolve_agent_group_definition_dir(name)
    if resolved is None:
        raise ValueError(f"agent_group not found: {name!r}")
    pkg_dir, _ = resolved
    return _build_file_tree(pkg_dir, pkg_dir)


def read_agent_group_file(name: str, rel_path: str) -> dict:
    """Read one previewable file from an AgentGroup definition."""
    record = hub_install_state_store(_AGENT_GROUP_KIND).get(name)
    if record is not None and record.kind == "agent_group":
        name = record.package_id
    resolved = _resolve_agent_group_definition_dir(name)
    if resolved is None:
        raise ValueError(f"agent_group not found: {name!r}")
    pkg_dir, _ = resolved
    return _read_previewable_file(pkg_dir, rel_path)


async def list_agent_group_files_with_hub(
    name: str, *, hub_port: HubAssetPort | None = None, downloader: Any = None
) -> list[dict]:
    _require_package_allowed("agent_group", name)
    record = hub_install_state_store(_AGENT_GROUP_KIND).get(name)
    package_id = record.package_id if record is not None else name
    if _resolve_agent_group_definition_dir(package_id) is not None:
        return list_agent_group_files(package_id)
    archive = await _load_hub_preview_archive(
        _AGENT_GROUP_KIND, name, hub_port=hub_port, downloader=downloader
    )
    return _build_file_tree_from_zip(archive.body, archive.package_root)


async def read_agent_group_file_with_hub(
    name: str, rel_path: str, *, hub_port: HubAssetPort | None = None, downloader: Any = None
) -> dict:
    _require_package_allowed("agent_group", name)
    record = hub_install_state_store(_AGENT_GROUP_KIND).get(name)
    package_id = record.package_id if record is not None else name
    if _resolve_agent_group_definition_dir(package_id) is not None:
        return read_agent_group_file(package_id, rel_path)
    archive = await _load_hub_preview_archive(
        _AGENT_GROUP_KIND, name, hub_port=hub_port, downloader=downloader
    )
    return _read_previewable_file_from_zip(archive.body, archive.package_root, rel_path)


_PERSONA_LANG_ORDER = ("zh", "cn", "en")


def _persona_slot_target(persona_dir: Path, package_id: str) -> Path:
    """Persona write target following the package's existing layout (§3.7③).

    Lang dirs → suffixed files → flat, in the same priority the reader
    (_read_agent_template_persona) uses, and in every layout reusing the
    exact file the reader echoes: imports keep the original persona filename
    while re-deriving the package id, so writing <id>.md beside it would
    double the runtime persona and leave the editor echoing the stale face.
    """
    if persona_dir.is_dir():
        for lang in _PERSONA_LANG_ORDER:
            lang_dir = persona_dir / lang
            if not lang_dir.is_dir():
                continue
            existing = _sorted_persona_markdown(lang_dir.iterdir())
            if existing:
                return existing[0]
            # An empty lang dir is not a face: the reader falls through to the
            # next layout, so the writer must not seed a file into it either.
        for token in _PERSONA_LANG_ORDER:
            suffixed = _sorted_persona_markdown(persona_dir.glob(f"*.{token}.md"))
            if suffixed:
                return suffixed[0]
        bare = _sorted_bare_persona_files(persona_dir)
        if bare:
            return bare[0]
    return persona_dir / f"{package_id}.md"


def _is_readable_text(path: Path) -> bool:
    """True when ``read_text`` succeeds — mirrors the reader's file skip."""
    try:
        path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return True


def _sorted_persona_markdown(paths) -> list[Path]:
    """Existing readable ``*.md`` files sorted by name — the reader skips
    files it cannot decode, so the write target must skip them too.
    """
    kept: list[Path] = []
    for path in paths:
        if path.is_file() and path.suffix.lower() == ".md" and _is_readable_text(path):
            kept.append(path)
    return sorted(kept, key=lambda path: path.name)


def _persona_lang_slot(token: str) -> str | None:
    """Package language token → runtime prompt slot (the loader maps ``zh``
    and ``cn`` into one slot; unknown tokens have no slot).
    """
    if token in ("zh", "cn"):
        return "cn"
    if token == "en":
        return "en"
    return None


def _persona_suffix_token(path: Path) -> str:
    """``agent.zh.md`` → ``zh``; a bare ``agent.md`` has no token."""
    stem = path.stem
    return stem.rsplit(".", 1)[-1].lower() if "." in stem else ""


def _unlink_persona_markdown(root: Path, keep: Path | None = None) -> None:
    """Delete every markdown file under ``root`` recursively except ``keep``."""
    for path in sorted(root.rglob("*.md")):
        if path.is_file() and path != keep:
            path.unlink(missing_ok=True)


def _prune_persona_face_duplicates(persona_dir: Path, persona_target: Path) -> None:
    """Drop stale markdown the runtime loader would mix into the written face (§3.7③).

    The loader joins a face recursively, maps zh and cn into one slot and
    prefers lang dirs over suffixed files over bare ones, so pruning only
    literal top-level name siblings lets a legacy ``*.cn.md`` beside a
    ``*.zh.md`` target, nested files or a dir-priority shadow leak stale text
    into the runtime persona. Faces of other languages are never touched.
    """
    target_dir = persona_target.parent
    if target_dir != persona_dir:
        # Lang-dir face: a same-slot dir registered ahead of the target's
        # (zh/ wins over cn/) would shadow it in the loader, so empty it; an
        # emptied dir that holds no other files goes away entirely, since the
        # loader consults a registered dir before any suffix or bare file.
        dir_token = target_dir.name.lower()
        if dir_token in _PERSONA_LANG_ORDER:
            slot = _persona_lang_slot(dir_token)
            for token in _PERSONA_LANG_ORDER[: _PERSONA_LANG_ORDER.index(dir_token)]:
                ahead = persona_dir / token
                if ahead.is_dir() and _persona_lang_slot(token) == slot:
                    _unlink_persona_markdown(ahead)
                    if not any(path.is_file() for path in ahead.rglob("*")):
                        shutil.rmtree(ahead, ignore_errors=True)
        _unlink_persona_markdown(target_dir, keep=persona_target)
        return
    slot = _persona_lang_slot(_persona_suffix_token(persona_target))
    if slot is not None:
        # Suffixed face: any lang dir holding markdown outranks suffixes in
        # the loader (this branch only runs when no dir has a direct file the
        # reader could echo, so dir content here is invisible stale text),
        # and the loader joins same-slot suffixes (zh + cn) recursively.
        for token in _PERSONA_LANG_ORDER:
            lang_dir = persona_dir / token
            if lang_dir.is_dir():
                _unlink_persona_markdown(lang_dir)
        for path in sorted(persona_dir.rglob("*.md")):
            if (
                path.is_file()
                and path != persona_target
                and _persona_lang_slot(_persona_suffix_token(path)) == slot
            ):
                path.unlink(missing_ok=True)
        return
    # Bare face: suffixed or nested markdown anywhere would outrank or join
    # the single-slot persona the loader builds from bare files, so the whole
    # tree converges to the one echoed file.
    _unlink_persona_markdown(persona_dir, keep=persona_target)


def _sorted_bare_persona_files(persona_dir: Path) -> list[Path]:
    """Top-level bare ``*.md`` files by name; language-suffixed stems excluded."""
    files: list[Path] = []
    for entry in sorted(persona_dir.iterdir(), key=lambda p: p.name):
        if not (entry.is_file() and entry.suffix.lower() == ".md"):
            continue
        stem = entry.stem
        if "." in stem and stem.rsplit(".", 1)[-1].lower() in _AGENT_RULE_LANG_SLOTS:
            continue
        if not _is_readable_text(entry):
            continue
        files.append(entry)
    return files


def _legacy_skill_dirs(pkg_dir: Path, old_manifest: dict) -> dict[str, Path]:
    """Editor id → packaged dir for manifest skills outside the flat root.

    Imported manifests may carry dict entries whose ``dir`` points elsewhere
    in the package (e.g. ``agents/<m>/skills/<x>``); the detail card exposes
    them by basename and the editor round-trips that basename, so an update
    must map it back to the packaged dir instead of failing or taking a
    same-named workspace skill. Mirrors the loader's rules: package-relative,
    inside the package, existing dir.
    """
    legacy: dict[str, Path] = {}
    raw = old_manifest.get("skills")
    if not isinstance(raw, list):
        return legacy
    root = pkg_dir.resolve()
    for spec in raw:
        if not isinstance(spec, dict):
            continue
        raw_dir = spec.get("dir")
        skill_id = _skill_id_from_spec(spec)
        if not (isinstance(raw_dir, str) and raw_dir.strip() and skill_id):
            continue
        rel = PurePosixPath(raw_dir.strip())
        if rel.is_absolute():
            continue
        candidate = pkg_dir.joinpath(*rel.parts)
        if candidate == pkg_dir / "skills" / skill_id:
            continue  # flat entry: the skills-root lookup already covers it
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_dir() and resolved.is_relative_to(root):
            legacy.setdefault(skill_id, resolved)
    return legacy


def _resolve_skill_source(
    pkg_dir: Path, skill_name: str, legacy_skills: dict[str, Path] | None = None
) -> Path:
    """Package-owned skill first, workspace fallback (§3.7②).

    Imported experts often carry skills only inside the package; preferring
    the in-package copy stops the global dir from silently replacing it and
    stops missing-from-global names from failing the save. ``legacy_skills``
    covers imported manifests keeping skills outside the flat ``skills/``
    root (see _legacy_skill_dirs).
    """
    in_package = pkg_dir / "skills" / skill_name
    if in_package.is_dir():
        return in_package
    legacy = (legacy_skills or {}).get(skill_name)
    if legacy is not None and legacy.is_dir():
        return legacy
    workspace = Path(extended_path(get_agent_skills_dir())) / skill_name
    if workspace.is_dir():
        return workspace
    # Same prefix as the create/group-update rejections so the frontend
    # friendly-error mapping recognizes it instead of the generic fallback.
    raise ValueError(f"skill not found: {skill_name}")


def _write_agent_template_package(
    pkg_dir: Path,
    *,
    package_id: str,
    name: str,
    description: str,
    persona: str,
    skill_names: list[str],
    mcp_names: list[str],
    quick_inputs: list[dict[str, str]],
    tags: list[dict[str, str]],
    runtime: dict[str, Any] | None = None,
) -> None:
    """(Re)write an agent_template package directory under an existing pkg_dir.

    Overwrites persona + skills + manifest in place. Any failure leaves the
    caller to decide rollback; this helper does not touch the marketplace.
    """
    pkg_dir = Path(extended_path(pkg_dir))
    persona_dir = pkg_dir / "persona"
    persona_dir.mkdir(parents=True, exist_ok=True)
    (persona_dir / f"{package_id}.md").write_text(persona, encoding="utf-8")
    _copy_workspace_skills(pkg_dir, skill_names)
    # ``name`` is the package identity and must match the package directory;
    # the user-facing label lives in ``display_name`` only.
    manifest = {
        "package_type": "agent_template",
        "name": package_id,
        "description": description,
        "persona": {"dir": "./persona"},
        "display_name": {"zh": name, "en": name},
        "display_description": {"zh": description, "en": description},
        "skills": _skills_manifest_entries(skill_names),
    }
    if mcp_names:
        manifest["mcps"] = [{"connector": n} for n in mcp_names]
    if quick_inputs:
        manifest["quick_inputs"] = quick_inputs
    if tags:
        manifest["tags"] = tags
    if runtime is not None:
        manifest["runtime"] = runtime
    _write_json(pkg_dir / "manifest.json", manifest)


def create_agent_template(params: dict) -> None:
    """Create a local expert package."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    package_id = reject_package_name(params.get("id"), "agent_template")
    name = _require_nonempty_str(params, "name")
    description = _require_nonempty_str(params, "description")
    persona = _require_nonempty_str(params, "persona")
    skill_names = _require_skill_names(params)
    mcp_names = _require_mcp_names(params)
    quick_inputs = _require_quick_inputs(params)
    tags = _require_tags(params)
    runtime = _require_form_runtime(params)
    tags, mcp_names = _apply_form_runtime(tags, mcp_names, runtime)

    local_root = get_local_root(_AGENT_TEMPLATE_KIND)
    built_in_root = _built_in_root(_AGENT_TEMPLATE_KIND)
    _assert_package_id_available(
        package_id,
        local_root=local_root,
        built_in_root=built_in_root,
        kind="agent_template",
        resources_root=_resources_root(_AGENT_TEMPLATE_KIND),
    )
    _assert_agent_template_name_available(name)

    local_root = Path(extended_path(local_root))
    pkg_dir = local_root / package_id
    local_root.mkdir(parents=True, exist_ok=True)
    try:
        pkg_dir.mkdir(parents=False, exist_ok=False)
        _write_agent_template_package(
            pkg_dir,
            package_id=package_id,
            name=name,
            description=description,
            persona=persona,
            skill_names=skill_names,
            mcp_names=mcp_names,
            quick_inputs=quick_inputs,
            tags=tags,
            runtime=runtime,
        )
    except Exception:
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir, ignore_errors=True)
        raise
    upsert_agent_template_marketplace_entry(
        package_id, installed=False, source="local", update_time=_current_time_ms()
    )


def update_agent_template(params: dict) -> None:
    """Update a user-created (local) expert package in place.

    Reuses the create field validation and rebuilds the package through the
    shared stage→validate→two-step-rename-swap pipeline (§3.7④), so an
    interrupted edit never leaves a half package and startup reconciliation
    heals any backup left behind. The manifest is merged preserving: form
    owned fields overwrite, imported extras (version/category/avatar/tools/
    rails/unknown keys) survive (§3.7①). Persona writes back into the
    package's existing layout slot (§3.7③) and skills resolve package-first
    (§3.7②). Only ``local`` packages are editable; built_in/resources are
    read-only, and hub-installed packages are rejected so the hub install
    state and upgrade semantics stay intact.
    """
    from openjiuwen.harness.resources import load_agent_template_package

    if not isinstance(params, dict):
        raise ValueError("invalid params")
    package_id = reject_package_name(params.get("id"), "agent_template")
    name = _require_nonempty_str(params, "name")
    description = _require_nonempty_str(params, "description")
    persona = _require_nonempty_str(params, "persona")
    mcp_names = _require_mcp_names(params)
    quick_inputs = _require_quick_inputs(params)
    tags = _require_tags(params)

    local_root = Path(extended_path(get_local_root(_AGENT_TEMPLATE_KIND)))
    pkg_dir = local_root / package_id
    if not pkg_dir.is_dir():
        raise ValueError(f"agent_template not found: {package_id}")
    # In-package skills are valid too (§3.7②): resolve against the package
    # (flat skills root, plus imported non-flat manifest dirs) before the
    # workspace, raising the same "skill not found" when neither has it.
    skill_names = list(dict.fromkeys(_parse_skill_names(params)))
    prelock_legacy = _legacy_skill_dirs(pkg_dir, read_package_manifest(pkg_dir) or {})
    for skill_name in skill_names:
        _resolve_skill_source(pkg_dir, skill_name, legacy_skills=prelock_legacy)

    # 校验来源：只有 local 包可编辑。hub/builtin 包拒绝，避免覆写 hub 资产
    # 或把 source 篡改为 local 导致 hub 升级语义破坏。无 marketplace 条目
    # （创建后未 install）允许编辑。
    existing = next(
        (entry for entry in read_agent_template_marketplace_entries() if entry.get("id") == package_id),
        None,
    )
    if existing is not None and existing.get("source") != "local":
        raise ValueError(
            f"only local packages can be edited: {package_id} (source={existing.get('source')!r})"
        )
    # 判重只拦截改名：显示名与自身 manifest 现值一致（含仅大小写变化）时跳过
    # 校验。存量同名数据（本判重不追溯）不应导致「仅改描述/技能」无法保存。
    own_manifest = read_package_manifest(pkg_dir)
    own_names: set[str] = set()
    if own_manifest is not None:
        raw_name = own_manifest.get("name")
        fallback = (
            raw_name if isinstance(raw_name, str) and raw_name.strip() else package_id
        )
        own_names = {
            value.strip().casefold()
            for value in _i18n(own_manifest.get("display_name"), fallback).values()
        }
    if name.strip().casefold() not in own_names:
        _assert_agent_template_name_available(name, exclude_package_id=package_id)

    # Staging + two-step rename swap shared with agent_group update (§3.7④):
    # an interrupted edit never leaves a half-written package behind, and
    # reconcile_interrupted_package_swaps heals the backup at next startup.
    with package_lock(_AGENT_TEMPLATE_KIND, package_id):
        old_manifest = read_package_manifest(pkg_dir) or {}
        form_runtime = _require_form_runtime(params, preserve_when_absent=True)
        if form_runtime is _RUNTIME_PRESERVE:
            stored = old_manifest.get("runtime")
            eff_runtime = stored if isinstance(stored, dict) else None
            runtime_action = "keep"
        else:
            eff_runtime = form_runtime
            runtime_action = "set" if form_runtime is not None else "pop"
        tags, mcp_names = _apply_form_runtime(tags, mcp_names, eff_runtime)
        # Unconnected connectors only warn, never block the save (§3.7⑦).
        for mcp_name in mcp_names:
            if not _connector_installed(mcp_name):
                logger.warning(
                    "agent_template %s saved with unconnected connector %s",
                    package_id,
                    mcp_name,
                )

        container = Path(tempfile.mkdtemp(prefix=".at_", dir=local_root))
        stage = container / package_id
        backup = _package_swap_backup(local_root, package_id)
        try:
            _copytree_without_symlinks(pkg_dir, stage)

            persona_dir = stage / "persona"
            persona_dir.mkdir(parents=True, exist_ok=True)
            persona_target = _persona_slot_target(persona_dir, package_id)
            persona_target.write_text(persona, encoding="utf-8")
            # The written face must stay exactly what the editor echoed: drop
            # siblings the runtime loader would otherwise join in.
            _prune_persona_face_duplicates(persona_dir, persona_target)

            skills_dir = stage / "skills"
            if skills_dir.exists():
                _rmtree(skills_dir)
            if skill_names:
                legacy_skills = _legacy_skill_dirs(pkg_dir, old_manifest)
                skills_dir.mkdir()
                for skill_name in skill_names:
                    _copytree_without_symlinks(
                        _resolve_skill_source(
                            pkg_dir, skill_name, legacy_skills=legacy_skills
                        ),
                        skills_dir / skill_name,
                    )

            # Preserving merge: form fields overwrite, imported extras
            # (version/category/icon/tools/rails/unknown keys) survive (§3.7①).
            # ``name`` is the package identity and must match the directory id
            # (same contract as create and import); the form label only goes
            # into display_name.
            manifest: dict[str, Any] = dict(old_manifest)
            manifest.update(
                {
                    "package_type": "agent_template",
                    "name": package_id,
                    "description": description,
                    "display_name": {"zh": name, "en": name},
                    "display_description": {"zh": description, "en": description},
                    "persona": {"dir": "./persona"},
                    "skills": _skills_manifest_entries(skill_names),
                }
            )
            if mcp_names:
                manifest["mcps"] = [{"connector": n} for n in mcp_names]
            else:
                manifest.pop("mcps", None)
            if quick_inputs:
                manifest["quick_inputs"] = quick_inputs
            else:
                manifest.pop("quick_inputs", None)
            if tags:
                manifest["tags"] = tags
            else:
                manifest.pop("tags", None)
            if runtime_action == "set":
                manifest["runtime"] = eff_runtime
            elif runtime_action == "pop":
                manifest.pop("runtime", None)
            old_version = old_manifest.get("version")
            if isinstance(old_version, str) and old_version.strip():
                manifest["version"] = _bump_patch_version(old_version)
            _write_json(stage / "manifest.json", manifest)

            try:
                load_agent_template_package(stage / "manifest.json")
            except (OSError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"updated agent_template package invalid: {package_id}: {exc}"
                ) from exc
            _swap_package_dir(stage, pkg_dir, backup)
        finally:
            shutil.rmtree(container, ignore_errors=True)

    # Preserve existing marketplace installed/source state; default local/uninstalled
    # when the entry is missing (e.g. edited before first install).
    installed = bool(existing.get("installed", False)) if existing else False
    try:
        upsert_agent_template_marketplace_entry(
            package_id, installed=installed, source="local", update_time=_current_time_ms()
        )
    except Exception as exc:  # noqa: BLE001 - package already swapped (§3.7⑦)
        logger.warning(
            "agent_template %s edited but marketplace record refresh failed: %s",
            package_id,
            exc,
        )


def delete_agent_template(params: dict) -> None:
    """Permanently delete a user-created (local) expert package.

    Removes the local package directory and its marketplace entry
    irreversibly. Only ``local`` packages may be deleted; hub/builtin
    packages are rejected (use ``uninstall_agent_template`` for those,
    which locates the package via ``_locate_user_package_dir`` and also
    clears the hub install state store).
    """
    package_id = lifecycle_package_id(params, "agent_template")
    pkg_dir = Path(extended_path(get_local_root(_AGENT_TEMPLATE_KIND) / package_id))
    if not pkg_dir.is_dir():
        raise ValueError(f"agent_template not found: {package_id}")
    # 校验来源：只有 local 包可删除。hub/builtin 包走 uninstall_agent_template。
    existing = next(
        (entry for entry in read_agent_template_marketplace_entries() if entry.get("id") == package_id),
        None,
    )
    if existing is not None and existing.get("source") != "local":
        raise ValueError(
            f"only local packages can be deleted: {package_id} (source={existing.get('source')!r})"
        )
    _rmtree(pkg_dir)
    _sweep_swap_backup(pkg_dir)
    remove_agent_template_marketplace_entry(package_id)


def _require_agent_group_members(params: dict) -> tuple[str, list[str]]:
    """Validate AgentGroup leader/member expert IDs."""
    raw_leader = params.get("leaderId")
    if not isinstance(raw_leader, str) or not raw_leader.strip():
        raise AgentGroupPackageError("missing or invalid leaderId", "AGENT_GROUP_LEADER_REQUIRED")
    leader_id = reject_package_name(raw_leader, "leaderId")
    raw_members = params.get("memberIds")
    if not isinstance(raw_members, list):
        raise AgentGroupPackageError("missing or invalid memberIds", "AGENT_GROUP_MEMBERS_REQUIRED")
    members: list[str] = []
    seen: set[str] = set()
    for raw_member in raw_members:
        if not isinstance(raw_member, str) or not raw_member.strip():
            raise AgentGroupPackageError("invalid memberId", "AGENT_GROUP_MEMBER_INVALID")
        member_id = reject_package_name(raw_member, "memberId")
        if member_id == leader_id:
            raise AgentGroupPackageError("leaderId must not appear in memberIds", "AGENT_GROUP_LEADER_MEMBER_CONFLICT")
        if member_id == "leader":
            raise AgentGroupPackageError("memberId 'leader' is reserved", "AGENT_GROUP_MEMBER_RESERVED")
        if member_id in seen:
            raise AgentGroupPackageError(f"duplicate memberId: {member_id}", "AGENT_GROUP_MEMBER_DUPLICATE")
        seen.add(member_id)
        members.append(member_id)
    return leader_id, members


def _agent_template_source(package_id: str, *, role: str) -> Path:
    """Resolve and validate one expert definition selected for an AgentGroup."""
    from openjiuwen.harness.resources import load_agent_template_package

    resolved = _resolve_agent_template_definition_dir(package_id)
    if resolved is None:
        # Older clients may still submit the Hub asset id. Installed Hub
        # packages retain the runtime package id in the local provenance store;
        # use it only as a compatibility fallback and keep runtime ids
        # canonical for new selections.
        record = hub_install_state_store(_AGENT_TEMPLATE_KIND).get(package_id)
        if record is not None:
            resolved = _resolve_agent_template_definition_dir(record.package_id)
    if resolved is None:
        raise AgentGroupPackageError(f"{role} agent_template not found: {package_id}", "AGENT_GROUP_MEMBER_NOT_FOUND")
    package_dir, _ = resolved
    package_dir = Path(extended_path(package_dir))
    manifest = read_package_manifest(package_dir)
    if manifest is None or manifest.get("package_type") != "agent_template":
        raise AgentGroupPackageError(f"{role} agent_template is invalid: {package_id}", "AGENT_GROUP_TEMPLATE_INVALID")
    try:
        load_agent_template_package(package_dir / "manifest.json")
    except (OSError, TypeError, ValueError) as exc:
        raise AgentGroupPackageError(
            f"{role} agent_template is not Team-compatible: {package_id}",
            "AGENT_GROUP_MEMBER_INCOMPATIBLE",
        ) from exc
    if role == "member" and _agent_rule_markdown_paths(package_dir):
        raise AgentGroupPackageError(
            f"member agent_template contains unsupported AGENT.md / AGENT.*.md: {package_id}",
            "AGENT_GROUP_MEMBER_AGENT_MD",
        )
    return package_dir


def create_agent_group(params: dict) -> dict:
    """Create an uninstalled AgentGroup definition under .agent_teams."""
    from openjiuwen.agent_teams.experts import load_agent_group_package

    if not isinstance(params, dict):
        raise ValueError("invalid params")
    for forbidden in ("model", "mcps", "pluginNames", "apiKey", "apiBase", "path"):
        if forbidden in params:
            raise ValueError(f"unsupported agent_group field: {forbidden}")

    package_id = reject_package_name(params.get("id"), "agent_group")
    name = _require_nonempty_str(params, "name")
    description = _require_nonempty_str(params, "description")
    persona = _require_nonempty_str(params, "persona")
    leader_id, member_ids = _require_agent_group_members(params)
    skill_names = list(dict.fromkeys(_require_skill_names(params)))
    quick_inputs = _require_quick_inputs(params)
    tags = _require_agent_group_tags(params)
    category = params.get("category", "")
    if not isinstance(category, str):
        raise ValueError("invalid category")
    category = category.strip()

    sources: dict[str, Path] = {
        "leader": _agent_template_source(leader_id, role="leader")
    }
    for member_id in member_ids:
        sources[member_id] = _agent_template_source(member_id, role="member")

    local_root = get_local_root(_AGENT_GROUP_KIND)
    built_in_root = _built_in_root(_AGENT_GROUP_KIND)
    _assert_package_id_available(
        package_id,
        local_root=local_root,
        built_in_root=built_in_root,
        kind="agent_group",
        resources_root=_resources_root(_AGENT_GROUP_KIND),
    )
    _assert_agent_group_name_available(name)

    # Keep the prefix through validation, atomic commit and rollback, not just copytree.
    local_root = Path(extended_path(local_root))
    local_root.mkdir(parents=True, exist_ok=True)
    container = Path(tempfile.mkdtemp(prefix=".ag_", dir=local_root))
    stage = container / package_id
    destination = local_root / package_id
    try:
        stage.mkdir()
        agents_dir = stage / "agents"
        agents_dir.mkdir()
        for member_name, source in sources.items():
            _copytree_without_symlinks(source, agents_dir / member_name)

        leader_rules_zh = (
            f"# {name}\n\n"
            "你是专家团 Leader。负责理解目标、拆解任务、协调成员、核验结论，"
            "并向用户提交完整的综合结果。\n"
        )
        leader_rules_en = (
            f"# {name}\n\n"
            "You are the expert-group Leader. Clarify goals, break down work, "
            "coordinate members, verify conclusions, and deliver the combined result.\n"
        )
        leader_dir = agents_dir / "leader"
        # Seed bilingual leader rules when the template brought none; skip when any
        # AGENT*.md already came from the leader template.
        if not _agent_rule_markdown_paths(leader_dir):
            (leader_dir / "AGENT.zh.md").write_text(leader_rules_zh, encoding="utf-8")
            (leader_dir / "AGENT.en.md").write_text(leader_rules_en, encoding="utf-8")
        if skill_names:
            (stage / "skills").mkdir()
            for skill_name in skill_names:
                _copytree_without_symlinks(
                    get_agent_skills_dir() / skill_name,
                    stage / "skills" / skill_name,
                )

        member_templates = {"leader": leader_id}
        member_templates.update({member_id: member_id for member_id in member_ids})
        manifest: dict[str, Any] = {
            "name": package_id,
            "package_type": "agent_group",
            "description": description,
            "display_name": {"zh": name, "en": name},
            "display_description": {"zh": description, "en": description},
            "instruction": persona,
            "agents": ["leader", *member_ids],
            "member_templates": member_templates,
            "skills": skill_names,
        }
        if category:
            manifest["category"] = category
        if tags:
            manifest["tags"] = tags
        if quick_inputs:
            manifest["quick_inputs"] = quick_inputs
        _write_json(stage / "manifest.json", manifest)
        (stage / "README.md").write_text(
            f"# {name}\n\n{description}\n",
            encoding="utf-8",
        )

        load_agent_group_package(stage)
        stage.replace(destination)
        try:
            upsert_agent_group_marketplace_entry(
                package_id,
                installed=False,
                source="local",
            )
        except Exception:
            _rmtree(destination)
            raise
    finally:
        shutil.rmtree(container, ignore_errors=True)
    return {"id": package_id}


# ---------------------------------------------------------------------------
# Atomic swap / startup reconcile / per-id lock (introduced by group editing;
# expert-edit hardening reuses the same machinery).
# ---------------------------------------------------------------------------

_PACKAGE_SWAP_SUFFIX = ".swapbak"

# Startup sweep only touches staging containers older than this, so a live
# operation in another writer process is never pulled out from under it.
_STAGING_SWEEP_MAX_AGE_S = 3600

_PACKAGE_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_PACKAGE_LOCKS_GUARD = threading.Lock()


@contextmanager
def package_lock(kind: str, package_id: str):
    """Serialize concurrent updates of one (kind, package_id).

    Only the update flows take this lock; delete/install/uninstall stay
    lock-free because the two-step rename swap gives readers a consistent
    whole-old-or-whole-new package view and startup reconciliation heals a
    crash-left backup. Keys differ per kind, so cross-kind races (e.g.
    editing an expert while a group snapshots it) are NOT ordered here; each
    flow's own atomic swap bounds what a reader can observe. Process-local
    by design: the WS handler calls package_manager synchronously on the
    event-loop thread pool boundary, so a threading lock is the right tool.
    """
    key = (kind, str(package_id))
    with _PACKAGE_LOCKS_GUARD:
        lock = _PACKAGE_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


def _package_swap_backup(local_root: Path, package_id: str) -> Path:
    """Dot-prefixed so listers/enumerations ignore it (see reconcile)."""
    return local_root / f".{package_id}{_PACKAGE_SWAP_SUFFIX}"


def _sweep_swap_backup(pkg_dir: Path) -> None:
    """Remove the swap backup beside a package dir being deleted.

    Startup reconcile rolls a leftover backup back into place when the live
    dir is missing, so a delete/uninstall that skips this sweep can
    resurrect a package whose earlier edit crashed after the first rename.
    """
    backup = pkg_dir.parent / f".{pkg_dir.name}{_PACKAGE_SWAP_SUFFIX}"
    if backup.is_dir():
        _rmtree(backup)


def _swap_package_dir(stage: Path, destination: Path, backup: Path) -> None:
    """Two-step rename swap: target→backup, stage→target, then clear backup.

    A crash between the two renames leaves backup present with target missing
    or stale; ``reconcile_interrupted_package_swaps`` resolves that at next
    startup. In-process failures roll back immediately so callers never see a
    missing target.
    """
    if backup.exists():
        _rmtree(backup)
    destination.rename(backup)
    try:
        stage.replace(destination)
    except OSError:
        if not destination.exists() and backup.exists():
            backup.rename(destination)
        raise
    try:
        _rmtree(backup)
    except Exception:  # noqa: BLE001 - the swap has already committed
        logger.warning(
            "swap backup %s left behind after a successful edit; "
            "startup reconcile will clear it",
            backup,
        )


def _package_validator(kind: str) -> Callable[[Path], Any]:
    if kind == _AGENT_GROUP_KIND:
        from openjiuwen.agent_teams.experts import load_agent_group_package

        return lambda pkg_dir: load_agent_group_package(pkg_dir)
    from openjiuwen.harness.resources import load_agent_template_package

    return lambda pkg_dir: load_agent_template_package(pkg_dir / "manifest.json")


def reconcile_interrupted_package_swaps(kind: str) -> list[str]:
    """Heal swap backups left by an interrupted edit (crash / power loss).

    Rule: backup present and target missing or failing whole-package
    validation → roll back from backup; target validates → the swap had
    completed, clear the backup. Stale staging containers are swept. Runs at
    service start; never raises so one bad package cannot block startup.
    """
    local_root = Path(extended_path(get_local_root(kind)))
    if not local_root.is_dir():
        return []
    validate = _package_validator(kind)
    handled: list[str] = []
    suffix_len = len(_PACKAGE_SWAP_SUFFIX)
    for backup in sorted(local_root.glob(f".*{_PACKAGE_SWAP_SUFFIX}")):
        package_id = backup.name[1:-suffix_len]
        destination = local_root / package_id
        target_ok = False
        if destination.is_dir():
            try:
                validate(destination)
                target_ok = True
            except Exception:  # noqa: BLE001 - invalid target means roll back
                target_ok = False
        try:
            if target_ok:
                _rmtree(backup)
            else:
                if destination.exists():
                    _rmtree(destination)
                backup.rename(destination)
            handled.append(package_id)
            logger.info(
                "reconciled interrupted %s swap for %s (rolled_back=%s)",
                kind,
                package_id,
                not target_ok,
            )
        except OSError as exc:
            logger.warning(
                "failed to reconcile interrupted %s swap for %s: %s",
                kind,
                package_id,
                exc,
            )
    # .ag_/.at_ = create/update staging containers; .{id}.staging-* =
    # interrupted import scratch dirs (see import_local_package). Only stale
    # ones are swept: another writer (e.g. pods on a shared profile volume)
    # may hold a live container, and its own mtime tells the two apart.
    staging_prefix = ".ag_" if kind == _AGENT_GROUP_KIND else ".at_"
    cutoff = time.time() - _STAGING_SWEEP_MAX_AGE_S
    for pattern in (f"{staging_prefix}*", ".*.staging-*"):
        for leftover in local_root.glob(pattern):
            try:
                if leftover.lstat().st_mtime > cutoff:
                    continue
            except OSError:
                pass  # raced away; rmtree below is a no-op then
            shutil.rmtree(leftover, ignore_errors=True)
    return handled


def _dir_content_hash(path: Path, skip_names: frozenset[str] = frozenset()) -> str:
    """Content hash of a package subtree for snapshot-drift detection.

    skip_names matches ROOT-level entries only: a deep file that happens to
    share a seeded rule name (e.g. skills/AGENT.zh.md) is real content.
    """
    digest = hashlib.sha256()
    for entry in sorted(path.rglob("*"), key=lambda p: p.as_posix()):
        rel = entry.relative_to(path).as_posix()
        if rel in skip_names:
            continue
        digest.update(rel.encode("utf-8"))
        if entry.is_symlink() or not entry.is_file():
            digest.update(b"<nonfile>")
            continue
        digest.update(entry.read_bytes())
    return digest.hexdigest()


def _merge_bilingual_instruction(old: Any, persona: str, language: str) -> Any:
    """Keep a bilingual instruction map's other language face intact."""
    if isinstance(old, dict):
        merged = {key: value for key, value in old.items() if isinstance(value, str)}
        merged[language] = persona
        return merged
    return persona


def _bump_patch_version(version: str) -> str:
    """Increment the last numeric segment: "1.2.3"→"1.2.4", "1.0"→"1.1".

    Non-numeric versions pass through unchanged.
    """
    parts = version.strip().split(".")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return version
    if not numbers:
        return version
    numbers[-1] += 1
    return ".".join(str(part) for part in numbers)


_SEEDED_LEADER_RULE_NAMES = frozenset({"AGENT.zh.md", "AGENT.en.md"})


def update_agent_group(params: dict) -> dict:
    """Update a user-created (local) AgentGroup package in place.

    Reuses create's stage→validate→commit pipeline with a two-step rename
    swap so an interrupted edit never leaves a half package (§3.3). Only
    ``local`` packages are editable. Marketplace installed/source are
    preserved. Member snapshots are always refreshed from source experts
    (decision-1 A); without ``forceMemberSync`` a detected source drift makes
    this return ``{"needsMemberSync": [...]}`` without writing anything so the
    frontend can confirm first.
    """
    from openjiuwen.agent_teams.experts import load_agent_group_package

    if not isinstance(params, dict):
        raise ValueError("invalid params")
    for forbidden in ("model", "mcps", "pluginNames", "apiKey", "apiBase", "path"):
        if forbidden in params:
            raise ValueError(f"unsupported agent_group field: {forbidden}")

    package_id = reject_package_name(params.get("id"), "agent_group")
    name = _require_nonempty_str(params, "name")
    description = _require_nonempty_str(params, "description")
    persona = _require_nonempty_str(params, "persona")
    language = params.get("language") or "zh"
    if language not in ("zh", "en"):
        raise ValueError("invalid language")
    force_sync = bool(params.get("forceMemberSync"))
    leader_id, member_ids = _require_agent_group_members(params)
    # Existence is checked under the lock against BOTH roots: an imported group
    # may carry skills only inside its own package (CR-005).
    skill_names = list(dict.fromkeys(_parse_skill_names(params)))
    quick_inputs = _require_quick_inputs(params)
    tags = _require_agent_group_tags(params)
    category = params.get("category", "")
    if not isinstance(category, str):
        raise ValueError("invalid category")
    category = category.strip()

    local_root = Path(extended_path(get_local_root(_AGENT_GROUP_KIND)))
    pkg_dir = local_root / package_id
    # Whole read-modify-write under one lock: the manifest read, guards and
    # drift check must see the same package state the staged build commits
    # from, or two concurrent edits of one group silently overwrite.
    with package_lock(_AGENT_GROUP_KIND, package_id):
        if not pkg_dir.is_dir():
            raise AgentGroupPackageError(
                f"agent_group not found: {package_id}", "AGENT_GROUP_NOT_FOUND"
            )
        old_manifest = read_package_manifest(pkg_dir)
        if old_manifest is None or old_manifest.get("package_type") != "agent_group":
            raise AgentGroupPackageError(
                f"agent_group package invalid: {package_id}", "AGENT_GROUP_NOT_FOUND"
            )
        existing_entry = next(
            (
                entry
                for entry in read_agent_group_marketplace_entries()
                if entry.get("id") == package_id
            ),
            None,
        )
        if existing_entry is not None and existing_entry.get("source") != "local":
            raise AgentGroupPackageError(
                f"only local agent_group packages can be edited: {package_id} "
                f"(source={existing_entry.get('source')!r})",
                "AGENT_GROUP_NOT_EDITABLE",
            )

        own_names = {
            value.strip().casefold()
            for value in _i18n(old_manifest.get("display_name"), package_id).values()
        }
        if name.strip().casefold() not in own_names:
            _assert_agent_group_name_available(name, exclude_package_id=package_id)

        # Package-first skills (CR-005): reuse skills already inside the
        # edited package (flat root, or imported non-flat manifest dirs); a
        # same-named workspace skill must not replace packaged content.
        # Only additions come from the workspace.
        legacy_skills = _legacy_skill_dirs(pkg_dir, old_manifest)
        for skill_name in skill_names:
            _resolve_skill_source(pkg_dir, skill_name, legacy_skills=legacy_skills)

        sources: dict[str, Path] = {"leader": _agent_template_source(leader_id, role="leader")}
        for member_id in member_ids:
            sources[member_id] = _agent_template_source(member_id, role="member")

        # Drift detection for the member-sync confirmation: a retained member whose
        # source expert content differs from the stored snapshot means the source
        # changed since the last save. Leader rule files seeded by create/update
        # (source brought none) are excluded on both sides to avoid false positives.
        if not force_sync:
            old_templates = old_manifest.get("member_templates")
            old_templates = old_templates if isinstance(old_templates, dict) else {}
            changed: list[str] = []
            for member_name, source in sources.items():
                expected_source = leader_id if member_name == "leader" else member_name
                if old_templates.get(member_name) != expected_source:
                    continue  # new member or re-role: fresh snapshot, nothing to confirm
                member_dir = pkg_dir / "agents" / member_name
                if not member_dir.is_dir():
                    continue
                skip = (
                    _SEEDED_LEADER_RULE_NAMES
                    if member_name == "leader" and not _agent_rule_markdown_paths(source)
                    else frozenset()
                )
                if _dir_content_hash(member_dir, skip) != _dir_content_hash(source, skip):
                    changed.append(member_name)
            if changed:
                return {"needsMemberSync": changed}

        container = Path(tempfile.mkdtemp(prefix=".ag_", dir=local_root))
        stage = container / package_id
        destination = local_root / package_id
        backup = _package_swap_backup(local_root, package_id)
        try:
            stage.mkdir()
            agents_dir = stage / "agents"
            agents_dir.mkdir()
            for member_name, source in sources.items():
                _copytree_without_symlinks(source, agents_dir / member_name)

            leader_rules_zh = (
                f"# {name}\n\n"
                "你是专家团 Leader。负责理解目标、拆解任务、协调成员、核验结论，"
                "并向用户提交完整的综合结果。\n"
            )
            leader_rules_en = (
                f"# {name}\n\n"
                "You are the expert-group Leader. Clarify goals, break down work, "
                "coordinate members, verify conclusions, and deliver the combined result.\n"
            )
            leader_dir = agents_dir / "leader"
            if not _agent_rule_markdown_paths(leader_dir):
                (leader_dir / "AGENT.zh.md").write_text(leader_rules_zh, encoding="utf-8")
                (leader_dir / "AGENT.en.md").write_text(leader_rules_en, encoding="utf-8")
            if skill_names:
                (stage / "skills").mkdir()
                for skill_name in skill_names:
                    _copytree_without_symlinks(
                        _resolve_skill_source(
                            pkg_dir, skill_name, legacy_skills=legacy_skills
                        ),
                        stage / "skills" / skill_name,
                    )

            member_templates = {"leader": leader_id}
            member_templates.update({member_id: member_id for member_id in member_ids})
            # Preserving merge: unknown/extra keys of the existing manifest
            # (imported packages may carry version/tools/etc.) survive; form
            # owned fields are overwritten.
            manifest: dict[str, Any] = dict(old_manifest)
            manifest.update(
                {
                    "name": package_id,
                    "package_type": "agent_group",
                    "description": description,
                    "display_name": {"zh": name, "en": name},
                    "display_description": {"zh": description, "en": description},
                    "instruction": _merge_bilingual_instruction(
                        old_manifest.get("instruction"), persona, language
                    ),
                    "agents": ["leader", *member_ids],
                    "member_templates": member_templates,
                    "skills": skill_names,
                }
            )
            # create only writes tags/quick_inputs when non-empty; an edit
            # that clears them must drop the keys from the preserved-merge
            # manifest so both entry points produce the same shape.
            if tags:
                manifest["tags"] = tags
            else:
                manifest.pop("tags", None)
            if quick_inputs:
                manifest["quick_inputs"] = quick_inputs
            else:
                manifest.pop("quick_inputs", None)
            if category:
                manifest["category"] = category
            else:
                manifest.pop("category", None)
            old_version = old_manifest.get("version")
            if isinstance(old_version, str) and old_version.strip():
                manifest["version"] = _bump_patch_version(old_version)
            _write_json(stage / "manifest.json", manifest)
            (stage / "README.md").write_text(
                f"# {name}\n\n{description}\n",
                encoding="utf-8",
            )

            try:
                load_agent_group_package(stage)
            except (OSError, TypeError, ValueError) as exc:
                # Stable error code for the frontend (§3.1); the staged copy
                # dies in finally, the old package stays untouched.
                raise AgentGroupPackageError(
                    f"updated agent_group package invalid: {package_id}: {exc}",
                    "AGENT_GROUP_INVALID_PACKAGE",
                ) from exc
            _swap_package_dir(stage, destination, backup)
            installed = bool(existing_entry.get("installed", False)) if existing_entry else False
            try:
                upsert_agent_group_marketplace_entry(
                    package_id,
                    installed=installed,
                    source="local",
                )
            except Exception as exc:  # noqa: BLE001 - package already swapped
                # installed/source are preserved values; only update_time can
                # lag. Warn and keep the edit instead of failing post-swap.
                logger.warning(
                    "agent_group %s edited but marketplace record refresh failed: %s",
                    package_id,
                    exc,
                )
        finally:
            shutil.rmtree(container, ignore_errors=True)
    return {"id": package_id}


class PluginNotEditableError(ValueError):
    """Raised when a plugin package is not a user-editable local package."""


class PluginConnectorNotReadyError(RuntimeError):
    """Raised when connectors added by an edit are not connected yet.

    Nothing has been written when this is raised; the caller reports the
    failure and the user connects them from the connector picker first.
    """

    def __init__(self, pending_connectors: list[str]) -> None:
        self.pending_connectors = list(pending_connectors)
        super().__init__(f"connector not connected: {', '.join(pending_connectors)}")


def _normalized_display_names(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {
            str(part).strip().casefold()
            for part in value.values()
            if isinstance(part, str) and part.strip()
        }
    if isinstance(value, str) and value.strip():
        return {value.strip().casefold()}
    return set()


def _plugin_display_name_conflict(value: Any, *, exclude_id: str = "") -> bool:
    wanted = _normalized_display_names(value)
    if not wanted:
        return False
    for card in list_plugin_packages(None):
        if str(card.get("id") or "") == exclude_id:
            continue
        if wanted & _normalized_display_names(card.get("displayName")):
            return True
    return False


def _connector_installed(name: str) -> bool:
    from jiuwenswarm.server.runtime.mcp.registry import resolve_package

    return resolve_package(name) is not None or get_mcp_record(name) is not None


def _write_json_atomic(path: Path, payload: dict) -> None:
    temp_path = path.with_name(f".{path.name}.tmp")
    try:
        _write_json(temp_path, payload)
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _replace_plugin_skills(pkg_dir: Path, skill_names: list[str]) -> None:
    """Rebuild the package skills tree from workspace, keeping package-only skills."""
    workspace_root = Path(extended_path(get_agent_skills_dir()))
    skills_dir = Path(extended_path(pkg_dir)) / "skills"
    staging = Path(extended_path(pkg_dir)) / ".skills.update"
    backup = Path(extended_path(pkg_dir)) / ".skills.previous"
    if staging.exists():
        _rmtree(staging)
    if backup.exists():
        if skills_dir.exists():
            _rmtree(backup)
        else:
            backup.rename(skills_dir)
    staging.mkdir(parents=True, exist_ok=False)
    try:
        for name in skill_names:
            workspace_skill = workspace_root / name
            package_skill = skills_dir / name
            source = workspace_skill if workspace_skill.is_dir() else package_skill
            if not source.is_dir():
                raise ValueError(f"skill not found: {name}")
            shutil.copytree(extended_path(source), extended_path(staging / name))
    except Exception:
        _rmtree(staging)
        raise

    if skills_dir.exists():
        skills_dir.rename(backup)
    try:
        staging.rename(skills_dir)
    except Exception:
        if skills_dir.exists():
            _rmtree(skills_dir)
        if backup.exists():
            backup.rename(skills_dir)
        _rmtree(staging)
        raise
    if backup.exists():
        _rmtree(backup)


def update_plugin_package(params: dict) -> dict[str, Any]:
    """Edit identity, skills or connectors of a user local plugin package."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    package_id = reject_package_name(params.get("id"), "plugin")
    resolved = _resolve_show_package_dir(
        package_id,
        kind_label="plugin",
        local_root=get_local_root(_PLUGIN_PACKAGE_KIND),
        built_in_root=_built_in_root(_PLUGIN_PACKAGE_KIND),
        resources_root=_resources_root(_PLUGIN_PACKAGE_KIND),
    )
    if resolved is None:
        raise KeyError(f"plugin package not found: {package_id}")
    pkg_dir, source = resolved
    record = hub_install_state_store(_PLUGIN_PACKAGE_KIND).get_by_package_id(package_id)
    if source != "local" or record is not None:
        raise PluginNotEditableError(f"plugin package is not editable: {package_id}")
    manifest = read_package_manifest(pkg_dir)
    if manifest is None:
        raise ValueError(f"plugin package manifest is missing/corrupt: {package_id}")
    original_manifest = dict(manifest)
    has_skills = "skills" in params
    has_mcps = "mcps" in params
    has_identity = any(key in params for key in ("name", "description", "new_id"))
    if not has_skills and not has_mcps and not has_identity:
        raise ValueError("name, description, new_id, skills or mcps is required")

    name = _require_nonempty_str(params, "name") if "name" in params else ""
    description = (
        _require_nonempty_str(params, "description") if "description" in params else ""
    )
    new_id = package_id
    if "new_id" in params:
        new_id = reject_package_name(params.get("new_id"), "plugin")
        if new_id != package_id:
            _assert_package_id_available(
                new_id,
                local_root=get_local_root(_PLUGIN_PACKAGE_KIND),
                built_in_root=_built_in_root(_PLUGIN_PACKAGE_KIND),
                kind="plugin",
                resources_root=_resources_root(_PLUGIN_PACKAGE_KIND),
            )
    if name and _plugin_display_name_conflict(name, exclude_id=package_id):
        raise ValueError(f"plugin display name already exists: {name}")

    # Validate every input before touching the package: a bad connector name must
    # not leave skills/ replaced while manifest.json still describes the old set.
    mcp_names: list[str] | None = None
    if has_mcps:
        mcp_names = _require_mcp_names(params)
        for mcp_name in mcp_names:
            if not _connector_installed(mcp_name):
                raise ValueError(f"connector is not installed: {mcp_name}")
        # A newly added connector must finish its authentication before the edit is
        # saved; bindings that were already there stay editable while offline. The
        # connectors themselves (records, credentials) are never touched here, so
        # removing one only drops the reference in this package's manifest.
        bound = {
            str(spec.get("connector", "")).strip()
            for spec in manifest.get("mcps") or []
            if isinstance(spec, dict) and isinstance(spec.get("connector"), str)
        }
        pending = unready_connectors([n for n in mcp_names if n not in bound])
        if pending:
            raise PluginConnectorNotReadyError(pending)
    if has_skills:
        raw_skills = params.get("skills")
        if not isinstance(raw_skills, list):
            raise ValueError("missing or invalid skills")
        skill_names: list[str] = []
        for item in raw_skills:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("invalid skill name: empty")
            skill_names.append(reject_package_name(item.strip(), "skill"))
        skill_names = list(dict.fromkeys(skill_names))
        manifest["skills"] = _skills_manifest_entries(skill_names)
    if mcp_names is not None:
        existing_mcps = manifest.get("mcps")
        kept = (
            [
                spec
                for spec in existing_mcps
                if not (isinstance(spec, dict) and "connector" in spec)
            ]
            if isinstance(existing_mcps, list)
            else []
        )
        merged_mcps = kept + [{"connector": mcp_name} for mcp_name in mcp_names]
        if merged_mcps:
            manifest["mcps"] = merged_mcps
        else:
            manifest.pop("mcps", None)
    if name:
        manifest["name"] = name
        manifest["display_name"] = {"zh": name, "en": name}
    if description:
        manifest["description"] = description
        manifest["display_description"] = {"zh": description, "en": description}
    if new_id != package_id:
        manifest["id"] = new_id

    marketplace_entry = next(
        (
            entry
            for entry in read_plugin_marketplace_entries()
            if entry.get("id") == package_id
        ),
        None,
    )
    installed = bool(marketplace_entry.get("installed", False)) if marketplace_entry else False

    def _rollback_ledger_rename() -> None:
        try:
            _rename_marketplace_entry(
                _PLUGIN_PACKAGE_KIND,
                new_id,
                package_id,
                fields={"installed": installed, "source": "local"},
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[extension_package_manager] failed to roll back marketplace entry: %s",
                package_id,
                exc_info=True,
            )

    # Move the marketplace entry before touching the package so a ledger failure
    # cannot leave the files under a new id while the ledger still names the old one.
    if new_id != package_id:
        _rename_marketplace_entry(
            _PLUGIN_PACKAGE_KIND,
            package_id,
            new_id,
            fields={"installed": installed, "source": "local"},
            update_time=_current_time_ms(),
        )
    target_dir = pkg_dir
    renamed = False
    if new_id != package_id:
        target_dir = pkg_dir.parent / new_id
        try:
            pkg_dir.rename(target_dir)
            renamed = True
        except OSError as exc:
            _rollback_ledger_rename()
            raise ValueError(f"failed to rename plugin package: {package_id} -> {new_id}") from exc
    manifest_written = False
    try:
        _write_json_atomic(target_dir / "manifest.json", manifest)
        manifest_written = True
        if has_skills:
            _replace_plugin_skills(target_dir, skill_names)
    except Exception:
        if manifest_written:
            try:
                _write_json_atomic(target_dir / "manifest.json", original_manifest)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[extension_package_manager] failed to roll back manifest: %s",
                    package_id,
                    exc_info=True,
                )
        if renamed:
            try:
                target_dir.rename(pkg_dir)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[extension_package_manager] failed to roll back package rename: %s",
                    package_id,
                    exc_info=True,
                )
        if new_id != package_id:
            _rollback_ledger_rename()
        raise

    if new_id == package_id:
        try:
            upsert_plugin_marketplace_entry(
                new_id, installed=installed, source="local", update_time=_current_time_ms()
            )
        except Exception:  # noqa: BLE001
            # The package itself is already updated; only its content timestamp is
            # stale, which must not fail the request.
            logger.warning(
                "[extension_package_manager] failed to refresh marketplace entry: %s",
                package_id,
                exc_info=True,
            )
    entry = next(
        (
            item
            for item in read_plugin_marketplace_entries()
            if item.get("id") == new_id
        ),
        {},
    )
    item: dict[str, Any] = {"id": new_id, "update_time": entry.get("update_time", 0)}
    if new_id != package_id:
        item["previous_id"] = package_id
    return {"type": "updated", "item": item}


def uninstall_plugin_packages_bulk(params: dict) -> dict[str, Any]:
    """Uninstall several plugin packages, returning per-id results."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    raw_ids = params.get("ids")
    if raw_ids is None:
        raw_ids = params.get("names")
    if raw_ids is None and params.get("id"):
        raw_ids = [params.get("id")]
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    if not isinstance(raw_ids, (list, tuple)) or not raw_ids:
        raise ValueError("ids is required")
    store = hub_install_state_store(_PLUGIN_PACKAGE_KIND)
    results: list[dict[str, Any]] = []
    notice = False
    for identifier in raw_ids:
        try:
            package_id = resolve_equipment_runtime_id(_PLUGIN_PACKAGE_KIND, identifier)
            record = store.get(package_id) or store.get_by_package_id(package_id)
            local_present = (
                _package_dir_if_present(get_local_root(_PLUGIN_PACKAGE_KIND), package_id)
                is not None
            )
            source = "hub" if record is not None else ("local" if local_present else "builtin")
            try:
                connectors = manifest_connector_names(_PLUGIN_PACKAGE_KIND, package_id)
            except Exception:  # noqa: BLE001
                connectors = []
            uninstall_plugin_package({"id": identifier})
            results.append(
                {
                    "id": str(identifier),
                    "package_name": package_id,
                    "source": source,
                    "ok": True,
                }
            )
            notice = notice or bool(connectors)
        except Exception as exc:  # noqa: BLE001
            results.append(
                {
                    "id": str(identifier),
                    "ok": False,
                    "code": "PLUGIN_BAD_REQUEST"
                    if isinstance(exc, (KeyError, ValueError))
                    else "PLUGIN_INTERNAL",
                    "error": str(exc),
                }
            )
    payload: dict[str, Any] = {"type": "uninstalled", "results": results}
    if notice:
        payload["notice"] = _CONNECTOR_UNINSTALL_NOTICE
    return payload


def create_plugin_package(params: dict) -> None:
    """Create a local plugin package."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    package_id = reject_package_name(params.get("id"), "plugin")
    name = _require_nonempty_str(params, "name")
    description = _require_nonempty_str(params, "description")
    if _plugin_display_name_conflict(name, exclude_id=package_id):
        raise ValueError(f"plugin display name already exists: {name}")
    skill_names = _require_skill_names(params)
    mcp_names = _require_mcp_names(params)

    local_root = get_local_root(_PLUGIN_PACKAGE_KIND)
    built_in_root = _built_in_root(_PLUGIN_PACKAGE_KIND)
    _assert_package_id_available(
        package_id,
        local_root=local_root,
        built_in_root=built_in_root,
        kind="plugin",
        resources_root=_resources_root(_PLUGIN_PACKAGE_KIND),
    )

    pkg_dir = local_root / package_id
    local_root.mkdir(parents=True, exist_ok=True)
    try:
        pkg_dir.mkdir(parents=False, exist_ok=False)
        _copy_workspace_skills(pkg_dir, skill_names)
        manifest = {
            "package_type": "plugin",
            "id": package_id,
            "name": name,
            "description": description,
            "display_name": {"zh": name, "en": name},
            "display_description": {"zh": description, "en": description},
            "skills": _skills_manifest_entries(skill_names),
        }
        if mcp_names:
            manifest["mcps"] = [{"connector": n} for n in mcp_names]
        _write_json(pkg_dir / "manifest.json", manifest)
    except Exception:
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir, ignore_errors=True)
        raise
    upsert_plugin_marketplace_entry(
        package_id, installed=False, source="local", update_time=_current_time_ms()
    )


def _reject_archive_member_name(name: str) -> None:
    """Reject zip/tar members that are absolute or contain ``..``."""
    raw = (name or "").replace("\\", "/")
    if not raw:
        return
    posix = PurePosixPath(raw)
    if posix.is_absolute() or ".." in posix.parts:
        raise ValueError("archive member contains illegal path")
    if PureWindowsPath(raw).is_absolute():
        raise ValueError("archive member contains illegal path")
    if len(posix.parts) > _MAX_IMPORT_PATH_DEPTH:
        raise ValueError("archive member path is too deep")


def _check_archive_limits(file_count: int, total_bytes: int) -> None:
    """Reject archives that are too large to import safely."""
    if file_count > _MAX_IMPORT_FILE_COUNT:
        raise ValueError("archive contains too many files")
    if total_bytes > _MAX_IMPORT_TOTAL_BYTES:
        raise ValueError("archive uncompressed size is too large")


def _extract_archive(src: Path, dest: Path) -> None:
    """Extract a zip/tar/tar.gz archive into dest after member-path checks."""
    dest.mkdir(parents=True, exist_ok=True)
    name = src.name.lower()
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(src, "r") as zf:
                infos = zf.infolist()
                total_bytes = 0
                file_count = 0
                for info in infos:
                    _reject_archive_member_name(info.filename)
                    unix_mode = (info.external_attr >> 16) & 0xFFFF
                    if stat.S_IFMT(unix_mode) == stat.S_IFLNK:
                        raise ValueError("archive symbolic links are not allowed")
                    if not info.is_dir():
                        file_count += 1
                        total_bytes += info.file_size
                    _check_archive_limits(file_count, total_bytes)
                zf.extractall(dest)
            return
        if name.endswith(".tar.gz") or name.endswith(".tar"):
            with tarfile.open(src, "r:*") as tf:
                members = tf.getmembers()
                total_bytes = 0
                file_count = 0
                for member in members:
                    _reject_archive_member_name(member.name)
                    if member.issym() or member.islnk():
                        raise ValueError("archive links are not allowed")
                    if not (member.isfile() or member.isdir()):
                        raise ValueError("archive contains unsupported special file")
                    if member.isfile():
                        file_count += 1
                        total_bytes += member.size
                    _check_archive_limits(file_count, total_bytes)
                tf.extractall(dest)
            return
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
        raise ValueError(f"failed to extract archive: {src.name}") from exc
    raise ValueError("unsupported archive format")


def _resolve_import_source_path(params: dict) -> Path:
    """Validate params.path: local absolute path, no URL, no symlink."""
    if not isinstance(params, dict):
        raise ValueError("invalid params")
    raw = str(params.get("path") or "").strip()
    if not raw:
        raise ValueError("缺少参数: path")
    if "://" in raw.lower():
        raise ValueError("仅支持本地文件路径，不支持 URL 协议")
    if "\0" in raw:
        raise ValueError("path 包含非法字符")
    src = Path(raw).expanduser()
    if not src.is_absolute():
        raise ValueError("path 仅支持绝对路径")
    if not src.exists():
        raise ValueError(f"路径不存在: {raw}")
    if src.is_symlink():
        raise ValueError(f"path 不支持符号链接: {raw}")
    return src


def _find_package_root(base: Path, kind_label: str) -> Path:
    """Return the package root: this dir, or exactly one child with manifest.json."""
    if (base / "manifest.json").is_file():
        return base
    try:
        children = [entry for entry in base.iterdir() if entry.is_dir()]
    except OSError as exc:
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json") from exc
    candidates = [child for child in children if (child / "manifest.json").is_file()]
    if len(candidates) != 1:
        raise ValueError(f"{kind_label} package missing/corrupt manifest.json")
    return candidates[0]


def _package_id_from_manifest(
    manifest: dict, *, package_type: str, kind_label: str
) -> str:
    """Read the package identifier and reject unsafe directory names."""
    if package_type == "plugin":
        raw = manifest.get("id")
    else:
        raw = manifest.get("name")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{kind_label} package missing id")
    return reject_package_name(raw.strip(), kind_label)


def _agent_template_import_package_id(
    manifest: dict, *, package_id_hint: str | None
) -> str:
    """Return the directory id an imported agent_template package is stored under.

    Expert packages live in ``local/{id}/`` and their manifest ``name`` must
    match that directory. Exports keep the original package id as the archive
    root directory, so the source directory name is the most reliable
    identity. Packages written by older versions stored the display name in
    ``name`` instead, which is why the hint takes precedence over the manifest
    value. Flat archives have no package directory; they fall back to the
    manifest value.

    When the hint wins, the manifest name only has to be a usable string:
    legacy packages may carry display names with separators or a leading dot,
    which are legal labels but invalid directory names. The import commit
    rewrites ``name`` to the directory id, so those characters never reach a
    path. Without a hint the manifest value becomes the directory name and is
    fully validated.
    """
    if package_id_hint is None:
        return _package_id_from_manifest(
            manifest, package_type="agent_template", kind_label="agent_template"
        )
    raw_name = manifest.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("agent_template package missing id")
    return reject_package_name(package_id_hint, "agent_template")


def _agent_template_import_manifest(manifest: dict, *, package_id: str) -> dict:
    """Return the manifest to store for an imported expert package.

    The stored identity is ``local/{package_id}/``; a legacy display name left
    in ``name`` would disagree with the directory and the marketplace entry.
    When the manifest had no usable display name, the old value was the only
    label, so it is kept in ``display_name``. The input object is returned
    unchanged when the identity already agrees with the directory.
    """
    if manifest.get("name") == package_id:
        return manifest
    updated = dict(manifest)
    legacy_name = updated.get("name")
    updated["name"] = package_id
    label = legacy_name.strip() if isinstance(legacy_name, str) else ""
    # Match ``_i18n``: a display name that resolves to only blanks counts as
    # unusable, so the legacy name remains the only label worth keeping.
    usable_display = any(
        value.strip() for value in _i18n(updated.get("display_name"), "").values()
    )
    if label and not usable_display:
        updated["display_name"] = {"zh": label, "en": label}
    return updated


def _require_import_readme(pkg_root: Path, kind_label: str) -> None:
    """Reject an imported package that lacks README.md before it is copied to local/."""
    if not (pkg_root / "README.md").is_file():
        raise ValueError(f"{kind_label} package missing README.md")


def _validate_agent_template_import_layout(pkg_root: Path, manifest: dict) -> None:
    """Reject an imported expert package that lacks persona markdown."""
    persona = manifest.get("persona")
    if not isinstance(persona, dict) or "dir" not in persona:
        raise ValueError(
            'agent_template package missing persona (expected {"dir": "./persona"})'
        )
    raw_dir = persona.get("dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError("agent_template package missing persona.dir")
    rel = raw_dir.strip().replace("\\", "/")
    posix = PurePosixPath(rel)
    if posix.is_absolute() or ".." in rel.split("/") or PureWindowsPath(raw_dir).is_absolute():
        raise ValueError("agent_template package persona dir escapes package root")
    pkg_root_resolved = pkg_root.resolve()
    persona_dir = (pkg_root / rel).resolve()
    if persona_dir == pkg_root_resolved or not persona_dir.is_relative_to(pkg_root_resolved):
        raise ValueError("agent_template package persona dir escapes package root")
    if not persona_dir.is_dir():
        raise ValueError(f"agent_template package persona dir not found: {raw_dir}")
    if not any(path.is_file() for path in persona_dir.rglob("*.md")):
        raise ValueError(
            f"agent_template package persona dir has no markdown files: {raw_dir}"
        )


def _validate_manifest_import_skill_paths(
    manifest: dict,
    pkg_root: Path,
    *,
    kind_label: str,
) -> None:
    """Reject host-specific skill paths before the core package loader runs."""
    skills = manifest.get("skills", [])
    if not isinstance(skills, list):
        return
    pkg_root_resolved = pkg_root.resolve()
    for skill in skills:
        raw_dir = skill.get("dir") if isinstance(skill, dict) else skill
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            continue
        if Path(raw_dir).expanduser().is_absolute():
            raise ValueError(f"{kind_label} skill dir must be package-relative")
        windows_path = PureWindowsPath(raw_dir)
        if windows_path.drive or windows_path.root:
            raise ValueError(f"{kind_label} skill dir must be package-relative")
        rel = raw_dir.strip().replace("\\", "/")
        posix = PurePosixPath(rel)
        if posix.is_absolute() or ".." in rel.split("/") or PureWindowsPath(raw_dir).is_absolute():
            raise ValueError(f"{kind_label} skill dir must be package-relative")
        skill_dir = (pkg_root / rel).resolve()
        if skill_dir == pkg_root_resolved or not skill_dir.is_relative_to(pkg_root_resolved):
            raise ValueError(f"{kind_label} skill dir must be package-relative")


def _validate_agent_group_import_skill_paths(manifest: dict, pkg_root: Path) -> None:
    """Reject host-specific skill paths before the core package loader runs."""
    _validate_manifest_import_skill_paths(manifest, pkg_root, kind_label="agent_group")


def _commit_imported_package(
    pkg_root: Path,
    *,
    kind: str,
    kind_label: str,
    package_type: str,
    package_id_hint: str | None = None,
) -> dict:
    """Validate, copy into local/{id}/, and upsert marketplace installed=false."""
    _validate_package_manifest(pkg_root, kind_label, package_type)
    manifest = read_package_manifest(pkg_root)
    if manifest is None:
        raise ValueError(
            f"{kind_label} package missing/corrupt manifest.json: {pkg_root.name}"
        )
    rewrite_manifest = False
    if kind == _AGENT_TEMPLATE_KIND:
        package_id = _agent_template_import_package_id(
            manifest, package_id_hint=package_id_hint
        )
        aligned = _agent_template_import_manifest(manifest, package_id=package_id)
        rewrite_manifest = aligned is not manifest
        manifest = aligned
    else:
        package_id = _package_id_from_manifest(
            manifest, package_type=package_type, kind_label=kind_label
        )
    if kind in (_AGENT_TEMPLATE_KIND, _PLUGIN_PACKAGE_KIND):
        _require_import_readme(pkg_root, kind_label)
    if kind == _AGENT_TEMPLATE_KIND:
        _validate_agent_template_import_layout(pkg_root, manifest)
        _validate_manifest_import_skill_paths(manifest, pkg_root, kind_label="agent_template")
    if kind == _PLUGIN_PACKAGE_KIND:
        _validate_manifest_import_skill_paths(manifest, pkg_root, kind_label="plugin")
        if _plugin_display_name_conflict(
            manifest.get("display_name"), exclude_id=package_id
        ):
            raise ValueError(
                f"plugin display name already exists: {manifest.get('display_name')}"
            )
    if kind == _AGENT_GROUP_KIND:
        from openjiuwen.agent_teams.experts import load_agent_group_package

        if pkg_root.name != package_id:
            raise ValueError(
                "agent_group manifest name must match its package directory"
            )
        assert_no_symlinks(pkg_root)
        _validate_agent_group_import_skill_paths(manifest, pkg_root)
        load_agent_group_package(pkg_root)
    local_root = get_local_root(kind)
    _assert_package_id_available(
        package_id,
        local_root=local_root,
        built_in_root=_built_in_root(kind),
        kind=kind_label,
        resources_root=_resources_root(kind),
    )
    if kind == _AGENT_GROUP_KIND:
        # Display-name check runs after the id check, matching the expert path:
        # re-importing a built-in group by its id reports BUILTIN_READ_ONLY
        # instead of a misleading display-name conflict.
        for display_name in dict.fromkeys(
            _i18n(manifest.get("display_name"), package_id).values()
        ):
            _assert_agent_group_name_available(display_name.strip())
    if kind == _AGENT_TEMPLATE_KIND:
        # 显示名判重放在 id 判重之后：同 id 重导入应报 id 冲突，而不是
        # 「显示名与自己冲突」；同名不同 id 的导出副本仍在此拦截。
        for display_name in dict.fromkeys(
            _i18n(manifest.get("display_name"), package_id).values()
        ):
            _assert_agent_template_name_available(display_name.strip())
    dest = local_root / package_id
    local_root.mkdir(parents=True, exist_ok=True)
    staging_parent = Path(
        tempfile.mkdtemp(prefix=f".{package_id}.staging-", dir=local_root)
    )
    staged = staging_parent / package_id
    try:
        shutil.copytree(pkg_root, staged)
        if rewrite_manifest:
            _write_json(staged / "manifest.json", manifest)
        staged.replace(dest)
        if kind == _PLUGIN_PACKAGE_KIND:
            upsert_plugin_marketplace_entry(
                package_id, installed=False, source="local", update_time=_current_time_ms()
            )
        elif kind == _AGENT_GROUP_KIND:
            upsert_agent_group_marketplace_entry(
                package_id, installed=False, source="local", update_time=_current_time_ms()
            )
        else:
            upsert_agent_template_marketplace_entry(
                package_id, installed=False, source="local", update_time=_current_time_ms()
            )
    except Exception:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        try:
            _remove_marketplace_entry(kind, package_id)
        except Exception:
            logger.warning(
                "[extension_package_manager] failed to roll back marketplace entry: %s/%s",
                kind,
                package_id,
                exc_info=True,
            )
        raise
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)
    return {"id": package_id}


def _import_package_from_path(
    params: dict, *, kind: str, kind_label: str, package_type: str
) -> dict:
    """Import a zip/tar/dir package into local/{id}/. Raises ValueError on failure."""
    src = _resolve_import_source_path(params)
    if src.is_dir():
        pkg_root = _find_package_root(src, kind_label)
        return _commit_imported_package(
            pkg_root,
            kind=kind,
            kind_label=kind_label,
            package_type=package_type,
            package_id_hint=pkg_root.name,
        )
    if src.is_file():
        with tempfile.TemporaryDirectory(prefix="jiuwenswarm_pkg_import_") as tmp:
            extract_dir = Path(tmp) / "contents"
            _extract_archive(src, extract_dir)
            pkg_root = _find_package_root(extract_dir, kind_label)
            if kind == _AGENT_GROUP_KIND and pkg_root == extract_dir:
                manifest = read_package_manifest(pkg_root)
                if manifest is None:
                    raise ValueError(
                        f"{kind_label} package missing/corrupt manifest.json"
                    )
                package_id = _package_id_from_manifest(
                    manifest, package_type=package_type, kind_label=kind_label
                )
                if pkg_root.name != package_id:
                    canonical_root = Path(tmp) / package_id
                    pkg_root.rename(canonical_root)
                    pkg_root = canonical_root
            return _commit_imported_package(
                pkg_root,
                kind=kind,
                kind_label=kind_label,
                package_type=package_type,
                # Flat archives have no package directory to derive the id
                # from; keep the manifest value for those.
                package_id_hint=None if pkg_root == extract_dir else pkg_root.name,
            )
    raise ValueError(f"不支持的路径类型: {src}")


def import_agent_template(params: dict) -> dict:
    """params['path'] -> {'id': package_id}. Raises ValueError on failure."""
    return _import_package_from_path(
        params,
        kind=_AGENT_TEMPLATE_KIND,
        kind_label="agent_template",
        package_type="agent_template",
    )


def import_agent_group_definition(params: dict) -> dict:
    """Store a local AgentGroup definition without installing it."""
    return _import_package_from_path(
        params,
        kind=_AGENT_GROUP_KIND,
        kind_label="agent_group",
        package_type="agent_group",
    )


def import_agent_group(params: dict) -> dict:
    """Import and install one AgentGroup definition for legacy callers."""
    result = import_agent_group_definition(params)
    install_agent_group(result)
    return result


def import_plugin_package(params: dict) -> dict:
    """params['path'] -> {'id': package_id}. Raises ValueError on failure."""
    return _import_package_from_path(
        params,
        kind=_PLUGIN_PACKAGE_KIND,
        kind_label="plugin",
        package_type="plugin",
    )


# Leave headroom inside the web client's 15s RPC timeout for copy + round trip.
_CONNECTOR_PROBE_BUDGET_S = 8.0


async def import_plugin_package_checked(params: dict) -> dict:
    """Import a plugin package, rolling the copy back when a connector is unknown.

    The upload flow imports first and installs right after. An install blocked
    by a connector no catalog can resolve would leave a package that
    ``filter=mine`` hides while its id stays occupied, so the user could neither
    use it nor upload it again. Validate the declared host connectors as soon as
    the copy lands and drop the import instead.
    """
    result = import_plugin_package(params)
    package_id = result.get("id")
    if not isinstance(package_id, str) or not package_id:
        return result
    try:
        names = manifest_connector_names(_PLUGIN_PACKAGE_KIND, package_id)
    except Exception:  # noqa: BLE001 - the install gate would fail on the same manifest
        _discard_imported_plugin(package_id)
        raise
    try:
        missing = await _unknown_plugin_connectors(names)
    except asyncio.CancelledError:
        # A dropped client or shutdown cancels this RPC task at its only suspension
        # point; the caller will never run the install, so the copy must not stay.
        _discard_imported_plugin(package_id)
        raise
    except Exception:  # noqa: BLE001 - dependency probing must not fail the import
        logger.warning(
            "[extension_package_manager] connector check failed for %s",
            package_id,
            exc_info=True,
        )
        return result
    if not missing:
        return result
    _discard_imported_plugin(package_id)
    raise ValueError(f"mcp '{missing[0]}' not found")


async def _unknown_plugin_connectors(names: list[str]) -> list[str]:
    """Return declared connectors that neither the registry nor the Hub resolves.

    Only a definitive not-found counts: a registry/Hub failure, or an enterprise
    catalog that needs a source_id this RPC does not carry, stays
    unresolved-but-unknown so a flaky catalogue cannot delete a valid import.
    The Hub probe is bounded by ``_CONNECTOR_PROBE_BUDGET_S`` so a slow Hub
    cannot push the import past the web client's RPC timeout.
    """
    if not names:
        return []
    from jiuwenswarm.server.runtime.marketplace.hub_client import HubNotFoundError
    from jiuwenswarm.server.runtime.mcp.marketplace import show_mcp_with_hub
    from jiuwenswarm.server.runtime.mcp.registry import get_mcp

    missing: list[str] = []
    deadline = time.monotonic() + _CONNECTOR_PROBE_BUDGET_S
    for name in names:
        if get_mcp(name) is not None:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning(
                "[extension_package_manager] connector probe budget exhausted before %r; keeping the import",
                name,
            )
            break
        try:
            item = await asyncio.wait_for(show_mcp_with_hub(name), timeout=remaining)
        except TimeoutError:
            logger.warning(
                "[extension_package_manager] connector probe for %r timed out; keeping the import",
                name,
            )
            break
        except HubNotFoundError:
            missing.append(name)
            continue
        except Exception:  # noqa: BLE001 - unresolved is not the same as not-found
            logger.warning(
                "[extension_package_manager] connector %r could not be resolved; keeping the import",
                name,
                exc_info=True,
            )
            continue
        if item is None:
            missing.append(name)
    return missing


def _discard_imported_plugin(package_id: str) -> None:
    """Remove a just-imported plugin copy whose connectors cannot be resolved."""
    local_dir = Path(extended_path(get_local_root(_PLUGIN_PACKAGE_KIND))) / package_id
    try:
        if local_dir.is_dir():
            _rmtree(local_dir)
        remove_plugin_marketplace_entry(package_id)
    except Exception:  # noqa: BLE001 - the connector error stays the user-facing one
        logger.warning(
            "[extension_package_manager] failed to roll back imported plugin %s",
            package_id,
            exc_info=True,
        )


def _install_package(
    package_id: str,
    *,
    kind: str,
    kind_label: str,
    package_type: str,
    is_plugin: bool,
) -> None:
    built_in_root = Path(extended_path(_built_in_root(kind)))
    local_root = Path(extended_path(get_local_root(kind)))
    built_in_dir = built_in_root / package_id
    local_dir = local_root / package_id
    resources_root = _resources_root(kind)
    resource_dir = Path(extended_path(resources_root / package_id)) if resources_root is not None else None

    if built_in_dir.is_dir() and local_dir.is_dir():
        raise ValueError(
            f"{kind_label} package conflict: {package_id} exists in both local and built_in"
        )
    created_built_in = False
    if built_in_dir.is_dir() or local_dir.is_dir():
        source = "builtin" if built_in_dir.is_dir() else "local"
    else:
        if resource_dir is None or not resource_dir.is_dir():
            raise ValueError(f"{kind_label} package not found: {package_id}")
        _validate_package_manifest(resource_dir, kind_label, package_type)
        built_in_root.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(resource_dir, built_in_dir)
        except Exception:
            if built_in_dir.exists():
                shutil.rmtree(built_in_dir, ignore_errors=True)
            raise
        source = "builtin"
        created_built_in = True

    try:
        if kind == _AGENT_GROUP_KIND:
            upsert_agent_group_marketplace_entry(
                package_id, installed=True, source=source
            )
        elif is_plugin:
            upsert_plugin_marketplace_entry(
                package_id, installed=True, source=source
            )
        else:
            upsert_agent_template_marketplace_entry(
                package_id, installed=True, source=source
            )
    except Exception:
        if created_built_in:
            shutil.rmtree(built_in_dir, ignore_errors=True)
        raise


def install_agent_template(params: dict) -> None:
    """Install an expert package."""
    package_id = lifecycle_package_id(params, "agent_template")
    _require_package_allowed("agent_template", package_id)
    resolved = _resolve_agent_template_definition_dir(package_id)
    if resolved is not None:
        _validate_agent_template_runtime_package(resolved[0])
    _install_package(
        package_id,
        kind=_AGENT_TEMPLATE_KIND,
        kind_label="agent_template",
        package_type="agent_template",
        is_plugin=False,
    )


def install_agent_group(params: dict) -> None:
    """Install a validated AgentGroup definition."""
    from openjiuwen.agent_teams.experts import load_agent_group_package

    package_id = lifecycle_package_id(params, "agent_group")
    _require_package_allowed("agent_group", package_id)
    resolved = _resolve_agent_group_definition_dir(package_id)
    if resolved is None:
        raise ValueError(f"agent_group package not found: {package_id}")
    package_dir, source = resolved
    assert_no_symlinks(package_dir)
    templates = load_agent_group_package(Path(extended_path(package_dir)))
    pending = pending_agent_group_connectors(package_dir)
    if pending:
        raise AgentGroupConnectorsPending(pending)
    already_installed = is_agent_group_installed(package_id)
    _install_package(
        package_id,
        kind=_AGENT_GROUP_KIND,
        kind_label="agent_group",
        package_type="agent_group",
        is_plugin=False,
    )
    # A deferred shelf item may be installed and uninstalled manually before the next startup.
    if source == "builtin":
        try:
            mark_builtin_package_seeded(_AGENT_GROUP_KIND, package_id)
        except OSError as exc:
            logger.warning("Installed builtin agent_group %r but could not record its seed marker: %s", package_id, exc)
    if not already_installed:
        try:
            from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

            managed_memory_http.restore_group_members(package_id, templates)
        except Exception as exc:
            logger.warning(
                "Installed agent group %s, but could not schedule memory restoration (%s). "
                "After resolving the memory error, uninstall and reinstall the group to retry.",
                package_id, type(exc).__name__,
            )


def ensure_builtin_agent_groups_installed() -> list[str]:
    """Install every AgentGroup shipped on the packaged shelf that was never seeded.

    Runs at service start so a shipped group is selectable without a manual
    install. A shelf package is seeded once per home (recorded in
    ``.builtin_seeded``); an explicit uninstall is respected on later starts
    instead of being undone by the next startup. A broken shelf entry is
    logged, never raised, so one bad package cannot block startup; a local
    package of the same name wins. Enterprise has no tenant at process start,
    so that call returns without touching the shared data root. Seeding still
    runs once a tenant is bound.
    """
    if not _agent_group_catalog_bound():
        return []
    installed: list[str] = []
    seeded = builtin_package_seed_ids(_AGENT_GROUP_KIND)
    for resource_dir in _iter_resource_package_dirs(_AGENT_GROUP_KIND):
        package_id = resource_dir.name
        if package_id in seeded:
            continue
        try:
            if _package_dir_if_present(get_local_root(_AGENT_GROUP_KIND), package_id):
                continue
            if is_agent_group_installed(package_id):
                mark_builtin_package_seeded(_AGENT_GROUP_KIND, package_id)
            else:
                install_agent_group({"id": package_id})
                installed.append(package_id)
            seeded.add(package_id)
        except AgentGroupConnectorsPending as exc:
            logger.info("Deferring builtin agent_group %r until connectors are ready: %s", package_id, exc)
        except Exception as exc:  # noqa: BLE001 - one bad shelf package must not block startup
            logger.warning("builtin agent_group %r not installed: %s", package_id, exc)
            continue
    return installed


async def install_agent_group_with_hub(
    params: dict, *, hub_port: HubAssetPort | None = None, downloader: Any = None
) -> None:
    """Acquire a Hub group by its asset ID, then install its local runtime package."""
    requested_id = lifecycle_package_id(params, "agent_group")
    from openjiuwen.agent_teams.experts import load_agent_group_package

    _require_package_allowed("agent_group", requested_id)
    store = hub_install_state_store(_AGENT_GROUP_KIND)
    record = store.get(requested_id) or store.get_by_package_id(requested_id)
    package_id = record.package_id if record is not None else requested_id
    if _resolve_agent_group_definition_dir(package_id) is None:
        def validate(package_root: Path, expected_name: str) -> None:
            _rename_hub_package_identity(package_root, expected_name, "agent_group")
            _validate_package_manifest(package_root, "agent_group", "agent_group")
            manifest = read_package_manifest(package_root)
            if (
                _package_id_from_manifest(manifest, package_type="agent_group", kind_label="agent_group")
                != expected_name
            ):
                raise ValueError("Hub agent_group package name mismatch")
            load_agent_group_package(package_root)

        def reject_conflict(value: str) -> None:
            _discard_orphaned_built_in_copy(_AGENT_GROUP_KIND, value)
            _assert_package_id_available(
                value, local_root=get_local_root(_AGENT_GROUP_KIND),
                built_in_root=_built_in_root(_AGENT_GROUP_KIND),
                resources_root=_resources_root(_AGENT_GROUP_KIND), kind="agent_group"
            )

        result = await install_hub_asset_package(
            kind="agent_group",
            asset_id=requested_id,
            destination_root=get_local_root(_AGENT_GROUP_KIND),
            state_store=store,
            package_name_validator=lambda value: reject_package_name(value, "agent_group"),
            package_validator=validate,
            package_id_resolver=_hub_package_id_resolver(_AGENT_GROUP_KIND),
            conflict_validator=reject_conflict,
            on_committed=lambda value: upsert_agent_group_marketplace_entry(
                value.package_id,
                installed=False,
                source="hub",
                update_time=value.update_time,
            ),
            on_rollback=remove_agent_group_marketplace_entry,
            hub_port=hub_port or create_package_hub_port("agent_group"),
            downloader=downloader or _create_package_hub_downloader("agent_group"),
        )
        package_id = result.package_id
    install_agent_group({"id": package_id})
    if store.get(requested_id) or store.get_by_package_id(package_id):
        upsert_agent_group_marketplace_entry(package_id, installed=True, source="hub")


def install_plugin_package(params: dict) -> None:
    """Install a plugin package."""
    package_id = lifecycle_package_id(params, "plugin")
    _install_package(
        package_id,
        kind=_PLUGIN_PACKAGE_KIND,
        kind_label="plugin",
        package_type="plugin",
        is_plugin=True,
    )


def _locate_user_package_dir(
    package_id: str, *, kind: str, kind_label: str
) -> Path:
    local_dir = Path(extended_path(get_local_root(kind) / package_id))
    built_in_dir = Path(extended_path(_built_in_root(kind) / package_id))
    local_exists = local_dir.is_dir()
    built_in_exists = built_in_dir.is_dir()
    if local_exists and built_in_exists:
        raise ValueError(
            f"{kind_label} package conflict: {package_id} exists in both local and built_in"
        )
    if local_exists:
        return local_dir
    if built_in_exists:
        return built_in_dir
    raise ValueError(f"{kind_label} package not found: {package_id}")


def _rmtree(path: Path, *, retries: int = 6, delay: float = 0.5) -> None:
    """Delete directory; retry on transient file lock."""
    path = Path(extended_path(path))
    for attempt in range(retries):
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            locked = getattr(exc, "winerror", None) == 32 or isinstance(exc, PermissionError)
            if not locked or attempt + 1 >= retries:
                raise
            time.sleep(delay)


def uninstall_agent_template(params: dict) -> None:
    """Uninstall an expert package."""
    requested_id = lifecycle_package_id(params, "agent_template")
    store = hub_install_state_store(_AGENT_TEMPLATE_KIND)
    record = store.get(requested_id) or store.get_by_package_id(requested_id)
    package_id = record.package_id if record is not None else requested_id
    pkg_dir = _locate_user_package_dir(
        package_id, kind=_AGENT_TEMPLATE_KIND, kind_label="agent_template"
    )
    _rmtree(pkg_dir)
    _sweep_swap_backup(pkg_dir)
    remove_agent_template_marketplace_entry(package_id)
    store.remove(record.asset_id if record is not None else requested_id)


def uninstall_agent_group(params: dict) -> None:
    """Uninstall an AgentGroup definition without touching runtime Teams."""
    requested_id = lifecycle_package_id(params, "agent_group")
    store = hub_install_state_store(_AGENT_GROUP_KIND)
    record = store.get(requested_id) or store.get_by_package_id(requested_id)
    package_id = record.package_id if record is not None else requested_id
    pkg_dir = _locate_user_package_dir(
        package_id,
        kind=_AGENT_GROUP_KIND,
        kind_label="agent_group",
    )
    from jiuwenswarm.server.runtime.session.session_metadata import (
        preserve_agent_group_display_identity,
    )

    identity = _agent_group_display_identity_from_dir(pkg_dir)
    if identity is not None:
        preserve_agent_group_display_identity(package_id, identity)
    _rmtree(pkg_dir)
    _sweep_swap_backup(pkg_dir)
    remove_agent_group_marketplace_entry(package_id)
    if record is not None:
        store.remove(record.asset_id)


def uninstall_plugin_package(params: dict) -> None:
    """Uninstall a plugin package."""
    requested_id = lifecycle_package_id(params, "plugin")
    store = hub_install_state_store(_PLUGIN_PACKAGE_KIND)
    record = store.get(requested_id) or store.get_by_package_id(requested_id)
    package_id = record.package_id if record is not None else requested_id
    pkg_dir = _locate_user_package_dir(
        package_id, kind=_PLUGIN_PACKAGE_KIND, kind_label="plugin"
    )
    _rmtree(pkg_dir)
    remove_plugin_marketplace_entry(package_id)
    store.remove(record.asset_id if record is not None else requested_id)


def is_agent_template_installed(package_id: str) -> bool:
    """Return whether an expert package is installed."""
    for entry in read_agent_template_marketplace_entries():
        if entry.get("id") == package_id:
            return bool(entry.get("installed", False))
    return False


def is_agent_group_installed(package_id: str) -> bool:
    """Return whether an AgentGroup definition is installed."""
    for entry in read_agent_group_marketplace_entries():
        if entry.get("id") == package_id:
            return bool(entry.get("installed", False))
    return False


def is_plugin_allowed(package_id: str) -> bool:
    """Return whether a plugin package is installed (legacy ``enabled`` ignored)."""
    if package_id in _RETIRED_AGENT_PLUGINS:
        return False
    for entry in read_plugin_marketplace_entries():
        if entry.get("id") == package_id:
            return bool(entry.get("installed", False))
    return False
