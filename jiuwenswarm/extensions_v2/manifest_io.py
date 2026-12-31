# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read package manifests."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any

from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.manifest import MANIFEST_NAME, parse_manifest_mapping

if TYPE_CHECKING:
    from openjiuwen.core.extension.schema.manifest import Manifest
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallRecord

DOMAIN_AGENT_SERVER = "agentserver"
DOMAIN_GATEWAY = "gateway"
DOMAIN_WEBUI = "webui"


def legacy_webui_enabled(records: Sequence[ExtensionInstallRecord]) -> Callable[[Manifest], bool]:
    """Only direct hosts without installation preparation still need the old WebUI switches."""
    copies = {(row.package_id, row.version): row for row in records if row.domain == DOMAIN_WEBUI}
    known = {package_id for package_id, _ in copies}
    active = {row.package_id: row.version for row in copies.values() if row.active and row.enabled}

    def legacy_enabled(manifest: Manifest) -> bool:
        package_id = manifest.package_id
        if package_id in active:
            return active[package_id] == manifest.version
        record = copies.get((package_id, manifest.version))
        return record.enabled if record is not None else package_id not in known and manifest.enable

    return legacy_enabled


def has_manifest(root: Path) -> bool:
    """Return True when the directory holds a manifest.json."""

    return (Path(root) / MANIFEST_NAME).is_file()


def package_domain(document: Mapping[str, Any]) -> str:
    """Return ``package.domain``; a missing value means AgentServer."""

    package = document.get("package")
    raw = package.get("domain") if isinstance(package, Mapping) else None
    if isinstance(raw, str) and raw.strip():
        return raw
    return DOMAIN_AGENT_SERVER


def read_manifest_document(root: Path) -> dict[str, Any]:
    """Return the raw manifest mapping after the Core rules accept it."""

    path = Path(root) / MANIFEST_NAME
    try:
        # Unlike is_file(), stat preserves the distinction between missing and inaccessible manifests.
        if not S_ISREG(path.stat().st_mode):
            raise ValueError(f"{MANIFEST_NAME} is missing under {Path(root)}")
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ValueError(f"{MANIFEST_NAME} is missing under {Path(root)}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path.name} top level must be a mapping")
    try:
        parse_manifest_mapping(raw, Path(root))
    except ExtensionFailure as exc:
        raise ValueError(f"{path.name} is invalid: {exc.message}") from exc
    return dict(raw)
