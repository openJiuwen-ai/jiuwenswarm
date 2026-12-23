# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read package manifests."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.manifest import MANIFEST_NAME, parse_manifest_mapping

if TYPE_CHECKING:
    from openjiuwen.core.extension.schema.manifest import Manifest
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallRecord

DOMAIN_AGENT_SERVER = "agentserver"
DOMAIN_GATEWAY = "gateway"
DOMAIN_WEBUI = "webui"


class WebUIStartupCandidates:
    """The installed choices used before Core selects versions and resolves dependencies."""

    def __init__(self, records: Sequence[ExtensionInstallRecord]) -> None:
        self.existing = {(item.package_id, item.version): item for item in records if item.domain == DOMAIN_WEBUI}
        self._known = {key[0] for key in self.existing}
        self._pinned = {
            item.package_id: item.version for item in self.existing.values() if item.active and item.enabled
        }

    def eligible(self, manifest: Manifest) -> bool:
        package_id = manifest.package_id
        if package_id in self._pinned:
            return self._pinned[package_id] == manifest.version
        record = self.existing.get((package_id, manifest.version))
        return record.enabled if record is not None else package_id not in self._known and manifest.enable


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
    if not path.is_file():
        raise ValueError(f"{MANIFEST_NAME} is missing under {Path(root)}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path.name} top level must be a mapping")
    try:
        parse_manifest_mapping(raw, Path(root))
    except ExtensionFailure as exc:
        raise ValueError(f"{path.name} is invalid: {exc.message}") from exc
    return dict(raw)
