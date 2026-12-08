# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Publish approved WebUI packages without importing their entry modules."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

from agent_gateway.extensions_v2.webui.bridge import BrowserBridge, SPLASH_SLOT
from agent_gateway.extensions_v2.webui.models import valid_instance_key
from packaging.version import Version
from openjiuwen.core.extension.manifest import parse_manifest_mapping
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.selection import resolve_install_set

from jiuwenswarm.channels.web.webui_startup import (
    desktop_publication_session,
    publication_lock,
    read_current_publication,
    read_publication_entries,
)
from jiuwenswarm.common.utils import get_user_workspace_dir
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI
from jiuwenswarm.extensions_v2.webui.constants import SLOT_CATALOG
from jiuwenswarm.extensions_v2.webui.settings import SETTINGS_SLOT, parse_settings

PUBLIC_PREFIX = "/webui/releases/"
_IDENTITY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_PATH_PART = re.compile(r"[a-zA-Z0-9._-]+")



class WebUIPackageError(ValueError):
    """A package or publication descriptor violates the WebUI contract."""


@dataclass(frozen=True, slots=True)
class WebUIPackage:
    manifest: Manifest
    document: dict
    root: Path
    frontend: dict
    resources: tuple[str, ...]
    views: tuple[dict, ...]
    settings: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class PreparedWebUIPackage:
    package: WebUIPackage
    hashes: dict[str, str]


def _mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise WebUIPackageError(f"{label} must be an object")
    return value


def _identity(value: object) -> str:
    if not isinstance(value, str) or not _IDENTITY.fullmatch(value):
        raise WebUIPackageError("Invalid WebUI contribution identifier")
    return value


def _localized(value: object) -> dict[str, str]:
    item = _mapping(value, "Localized text")
    if set(item) != {"zh", "en"} or any(not isinstance(text, str) or not text.strip() or len(text) > 200
                                       for text in item.values()):
        raise WebUIPackageError("Expected nonempty zh and en text")
    return item


def _asset(value: object, resources: tuple[str, ...], suffixes: set[str] | None = None) -> str:
    if not isinstance(value, str) or value not in resources or (suffixes and Path(value).suffix not in suffixes):
        raise WebUIPackageError("WebUI asset is missing or has an unsupported format")
    return value


def _ids(value: object) -> list[str]:
    if not isinstance(value, list):
        raise WebUIPackageError("Expected a list of WebUI identifiers")
    items = [_identity(item) for item in value]
    if len(set(items)) != len(items):
        raise WebUIPackageError("Duplicate WebUI identifiers")
    return items


def read_webui_package(root: Path) -> WebUIPackage:
    """Read one manifest and validate it for both Core and WebUI."""
    root = root.expanduser().resolve()
    raw = _mapping(json.loads((root / "manifest.json").read_text(encoding="utf-8")), "manifest")
    manifest = parse_manifest_mapping(raw, root, require_domain=True)
    if manifest.domain != DOMAIN_WEBUI or manifest.extensions:
        raise WebUIPackageError("WebUI packages may contain browser modules only")
    assets = root / "assets"
    resources = tuple(sorted(path.relative_to(root).as_posix() for path in assets.rglob("*") if path.is_file()))
    if len(resources) > 1024 or any(len(path) > 512 or not all(_PATH_PART.fullmatch(part) and not part.startswith(".")
                                                             for part in path.split("/")) for path in resources):
        raise WebUIPackageError("Invalid WebUI package resource paths")
    frontend = _mapping(raw.get("frontend"), "frontend")
    if set(frontend) - {"entry"}:
        raise WebUIPackageError("Unknown WebUI frontend field")
    declared = {"entry": _asset(frontend.get("entry"), resources, {".js", ".mjs"})}
    raw_ui = _mapping(raw.get("ui", {"apiVersion": 1, "items": []}), "ui")
    if raw_ui.get("apiVersion") != 1 or not isinstance(raw_ui.get("items"), list):
        raise WebUIPackageError("Unsupported WebUI contributions")
    views = []
    settings = []
    ids = []
    settings_targets = set()
    view_targets = set()
    ui_package = SimpleNamespace(ui=raw_ui)
    BrowserBridge.appearance_declaration(ui_package)
    splash = BrowserBridge.splash_declaration(ui_package)
    for rule in raw_ui["items"]:
        item = _mapping(rule, "WebUI contribution")
        scope, slot = item.get("scope"), item.get("slot")
        spec = SLOT_CATALOG.get(slot) if isinstance(slot, str) else None
        order = item.get("order", 0)
        if (item.get("type") != "web.slot.contribution" or spec is None
                or type(order) is not int or abs(order) > 1_000_000):
            raise WebUIPackageError("Invalid WebUI slot contribution")
        item_id = _identity(item.get("id"))
        ids.append(item_id)
        if slot == SETTINGS_SLOT:
            metadata = parse_settings(item)
            if metadata["kind"] == "item":
                if metadata["scope"] not in spec["scopes"]:
                    raise WebUIPackageError("Invalid WebUI settings scope")
                target = (metadata["scope"], metadata["instance_key"])
                if target in settings_targets:
                    raise WebUIPackageError("Duplicate WebUI settings target")
                settings_targets.add(target)
            settings.append(dict(id=item_id, **metadata))
            continue
        if spec.get("declarationOnly"):
            scope = item.get("scope", spec["scopes"][0])
        elif item.get("renderer") != {"kind": "webui-tree"}:
            raise WebUIPackageError("Invalid WebUI slot renderer")
        if not isinstance(scope, str) or scope not in spec["scopes"]:
            raise WebUIPackageError("Invalid WebUI slot scope")
        view = dict(id=item_id, slot=slot, scope=scope, order=order)
        if slot == SPLASH_SLOT and splash:
            view["splash"] = {"skippable": splash["skippable"], "maxDurationMs": splash["max_duration_ms"]}
        if "instanceKey" in item:
            instance_key = item["instanceKey"]
            if not valid_instance_key(instance_key, required=True):
                raise WebUIPackageError("Invalid WebUI instance key")
            view["instanceKey"] = instance_key
        target = (slot, scope, view.get("instanceKey", item_id))
        if target in view_targets:
            raise WebUIPackageError("Duplicate WebUI render target")
        view_targets.add(target)
        views.append(view)
    _ids(ids)
    return WebUIPackage(manifest, raw, root, declared, resources, tuple(views), tuple(settings))


def prepare_webui_package(root: Path) -> PreparedWebUIPackage:
    """Validate a package and read every published resource before committing a release."""
    package = read_webui_package(root)
    return PreparedWebUIPackage(package, {
        path: hashlib.sha256((package.root / path).read_bytes()).hexdigest() for path in package.resources
    })


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def published_package(publication: Path, package_id: str, package_version: str) -> dict | None:
    """Return the package version's entry in the committed WebUI release."""
    if not publication.is_dir():
        return None
    with publication_lock(publication):
        current = read_current_publication(publication)
        return next((pkg for pkg in _published_entries(publication, current)
                     if pkg["id"] == package_id and pkg["version"] == package_version), None)


def _published_entries(publication: Path, current: dict) -> list[dict]:
    if not current:
        return []
    return read_publication_entries(publication, Path(current["indexUrl"].removeprefix("/webui/")))


class WebUIPackageManager:
    """Publish the WebUI roots selected by V2 without executing their entries."""

    def __init__(self, workspace: Path | None = None, *, host_version: str | None = None) -> None:
        self.publication = (workspace or get_user_workspace_dir()).resolve() / "webui"
        if host_version is None:
            release = Version(get_runtime_version())
            host_version = f"{release.major}.{release.minor}.{release.micro}"
        self.host_version = host_version

    @staticmethod
    def validate_source(root: Path) -> None:
        """Validate the frontend declaration without importing its JavaScript."""
        read_webui_package(root)

    def publish_managed(
        self, selected: dict[str, Path], *, commit: Callable[[], None],
        installed: Sequence[str] = (), reactivate: str | None = None,
    ) -> bool:
        """Publish the V2-selected roots and commit their management records."""
        packages = {package_id: prepare_webui_package(root) for package_id, root in selected.items()}
        return self.publish_prepared(packages, commit=commit, installed=installed, reactivate=reactivate)

    def publish_prepared(
        self, packages: dict[str, PreparedWebUIPackage], *, commit: Callable[[], None],
        installed: Sequence[str] = (), reactivate: str | None = None,
    ) -> bool:
        """Commit one release from the validated candidates and their asset hashes."""
        if any(package.package.manifest.package_id != package_id for package_id, package in packages.items()):
            raise WebUIPackageError("WebUI selected root does not match the V2 record")
        self.publication.mkdir(parents=True, exist_ok=True)
        with publication_lock(self.publication):
            current = read_current_publication(self.publication)
            updated = self._publish(packages, current, installed, reactivate=reactivate)
            try:
                commit()
            except BaseException:
                if updated != current:
                    if current:
                        self._write_current(current)
                    else:
                        (self.publication / "current.json").unlink(missing_ok=True)
                raise
            return updated != current

    def order_packages(self, selected: dict[str, WebUIPackage]) -> list[WebUIPackage]:
        result = resolve_install_set(tuple(pkg.manifest for pkg in selected.values()), (), self.host_version)
        if result.fatal:
            raise WebUIPackageError(result.fatal.message)
        if result.rejected:
            raise WebUIPackageError(result.rejected[0].error.message)
        return [selected[item.package_id] for item in result.ordered]

    def _publish(
        self, prepared: dict[str, PreparedWebUIPackage], current: dict, installed: Sequence[str],
        *, reactivate: str | None = None,
    ) -> dict:
        packages = {package_id: item.package for package_id, item in prepared.items()}
        ordered = self.order_packages(packages)
        startup_fields = {}
        previous = {item["id"]: item for item in _published_entries(self.publication, current)}
        changed = set()
        items = []
        for pkg in ordered:
            manifest = pkg.manifest
            package_id = manifest.package_id
            dependencies = [
                {"id": dep.package_id, "version": packages[dep.package_id].manifest.version}
                for dep in manifest.requires_packages
            ]
            item = {
                "id": package_id, "version": manifest.version, "domain": DOMAIN_WEBUI,
                **pkg.frontend, "views": list(pkg.views), "resources": list(pkg.resources),
                "dependencies": dependencies,
                "hashes": prepared[package_id].hashes,
            }
            if pkg.settings:
                item["settings"] = list(pkg.settings)
            before = previous.get(package_id, {})
            activation = before.pop("activation", None)
            if (before != item or package_id == reactivate
                    or any(dep["id"] in changed for dep in dependencies)):
                activation = uuid4().hex
                changed.add(package_id)
            items.append({**item, "activation": activation})
        index = _json({"schemaVersion": 1, "packages": items, **startup_fields})
        revision = hashlib.sha256(index).hexdigest()
        descriptor = {"schemaVersion": 1, "indexUrl": f"{PUBLIC_PREFIX}{revision}/index.json", **startup_fields}
        session = desktop_publication_session()
        if session:
            descriptor["_desktopSession"] = session
        releases = self.publication / "releases"
        releases.mkdir(exist_ok=True)
        release = releases / revision
        if not release.exists():
            staging = Path(tempfile.mkdtemp(prefix=".release-", dir=releases))
            try:
                (staging / "index.json").write_bytes(index)
                staging.rename(release)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        if descriptor != current:
            self._write_current(descriptor)
        return descriptor

    def _write_current(self, descriptor: dict) -> None:
        with tempfile.NamedTemporaryFile(dir=self.publication, prefix=".current-", delete=False) as file:
            path = Path(file.name)
            try:
                file.write(_json(descriptor))
                file.flush()
                os.fsync(file.fileno())
            except BaseException:
                file.close()
                path.unlink(missing_ok=True)
                raise
        try:
            path.replace(self.publication / "current.json")
        finally:
            path.unlink(missing_ok=True)

