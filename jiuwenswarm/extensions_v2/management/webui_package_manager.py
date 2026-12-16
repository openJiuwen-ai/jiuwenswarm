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
from openjiuwen.core.extension.manifest import parse_manifest_mapping
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.selection import resolve_install_set

from jiuwenswarm.channels.web.webui_startup import (
    desktop_product_root,
    desktop_publication_session,
    webui_publication_dir,
    publication_lock,
    read_current_publication,
    read_publication_entries,
)
from jiuwenswarm.common.utils import get_user_workspace_dir
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI
from jiuwenswarm.extensions_v2.webui.constants import SLOT_CATALOG
from jiuwenswarm.extensions_v2.webui.entry_windows import valid_entry_windows
from jiuwenswarm.extensions_v2.webui.settings import SETTINGS_SLOT, parse_settings

PUBLIC_PREFIX = "/webui/releases/"
_IDENTITY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_PATH_PART = re.compile(r"[a-zA-Z0-9._-]+")
_BINDING_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_BINDING_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}")
_BINDING_METHOD = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")
_BINDING_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,511}")
# For each phase and write position, the field that selects the requests a binding applies to.
_BINDING_POSITIONS = {
    "ws": {"header": None, "query": None, "params": "method"},
    "http": {"header": "path", "query": "path", "body": "path"},
}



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
    brand: dict | None
    entry_windows: dict | None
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
    if not isinstance(value, str) or value not in resources:
        raise WebUIPackageError("WebUI asset is missing or has an unsupported format")
    if suffixes and Path(value).suffix not in suffixes:
        raise WebUIPackageError("WebUI asset is missing or has an unsupported format")
    return value


def _ids(value: object) -> list[str]:
    if not isinstance(value, list):
        raise WebUIPackageError("Expected a list of WebUI identifiers")
    items = [_identity(item) for item in value]
    if len(set(items)) != len(items):
        raise WebUIPackageError("Duplicate WebUI identifiers")
    return items


def _native_services(value: object) -> dict:
    services = _mapping(value, "frontend.nativeServices")
    if len(services) > 16:
        raise WebUIPackageError("Too many WebUI native services")
    result = {}
    for key, declaration in services.items():
        service_id = _identity(key)
        rule = _mapping(declaration, "WebUI native service")
        if set(rule) - {"transport", "port", "http", "requestBindings", "errorMappings"}:
            raise WebUIPackageError("Unknown WebUI native service field")
        transport = rule.get("transport")
        local = service_id == "local"
        if "transport" in rule:
            if transport not in (("local",) if local else ("ws", "wss")):
                raise WebUIPackageError("Invalid WebUI native service transport")
            if local and set(rule) & {"port", "http"}:
                raise WebUIPackageError("Local service uses the host transport")
            if not local:
                port = rule.get("port", 19000)
                if type(port) is not int or not 1 <= port <= 65535:
                    raise WebUIPackageError("Invalid WebUI remote service port")
        elif local or "http" not in rule or "port" in rule:
            # A service without a transport serves HTTP only.
            raise WebUIPackageError("Invalid WebUI native service transport")
        if "http" in rule:
            rule = {**rule, "http": _http_target(rule["http"])}
        if "requestBindings" in rule:
            rule = {**rule, "requestBindings": _request_bindings(
                rule["requestBindings"], local=local, routes=tuple(rule.get("http", {}).get("routes", ())))}
        if "errorMappings" in rule:
            _validate_error_mappings(rule)
        result[service_id] = dict(rule)
    return result


def _validate_error_mappings(service: dict) -> None:
    rules = service["errorMappings"]
    if not isinstance(rules, list):
        raise WebUIPackageError("WebUI native service errorMappings must be an array")
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"source", "code", "to"}:
            raise WebUIPackageError("Invalid WebUI native service error mapping")
        source, code = rule["source"], rule["code"]
        _identity(rule["to"])
        if source == "http.status":
            valid = "http" in service and type(code) is int and 400 <= code <= 599
        elif "transport" not in service:
            valid = False
        elif source == "ws.handshake":
            valid = type(code) is int and 100 <= code <= 599 and code != 101
        elif source == "ws.close":
            valid = type(code) is int and (code in (1002, 1003) or 1007 <= code <= 1014 or 3000 <= code <= 4999)
        elif source in ("ws.response", "ws.event"):
            valid = isinstance(code, str) and bool(code)
        else:
            valid = False
        if not valid:
            raise WebUIPackageError("Invalid WebUI native service error source or code")
        if (source, code) in seen:
            raise WebUIPackageError("Duplicate WebUI native service error mapping")
        seen.add((source, code))


def _http_target(value: object) -> dict:
    """Validate the HTTP endpoint a remote service also serves."""
    rule = _mapping(value, "WebUI native service HTTP target")
    routes = rule.get("routes")
    if (set(rule) != {"transport", "port", "routes"} or rule["transport"] not in ("http", "https")
            or type(rule["port"]) is not int or not 1 <= rule["port"] <= 65535
            or not isinstance(routes, list) or not 1 <= len(routes) <= 32
            or any(not isinstance(route, str) or not _BINDING_PATH.fullmatch(route) for route in routes)
            or len(set(routes)) != len(routes)):
        raise WebUIPackageError("Invalid WebUI native service HTTP target")
    return dict(rule)


def _request_bindings(value: object, *, local: bool, routes: tuple[str, ...]) -> list[dict]:
    """Validate where the web server writes a connection's credentials on outbound requests."""
    if not isinstance(value, list) or len(value) > 32:
        raise WebUIPackageError("Invalid WebUI request bindings")
    result, seen = [], set()
    for item in value:
        rule = _mapping(item, "WebUI request binding")
        phase, position = rule.get("phase"), rule.get("in")
        if (not isinstance(phase, str) or not isinstance(position, str)
                or position not in _BINDING_POSITIONS.get(phase, {})):
            raise WebUIPackageError("Invalid WebUI request binding phase or position")
        matcher = _BINDING_POSITIONS[phase][position]
        if (set(rule) != {"phase", "in", "auth", "name"} | ({matcher} if matcher else set())
                or local and phase == "http"):
            raise WebUIPackageError("Invalid WebUI request binding fields")
        key, name = rule["auth"], rule["name"]
        if (not isinstance(key, str) or not _BINDING_KEY.fullmatch(key)
                or not isinstance(name, str) or not _BINDING_NAME.fullmatch(name)):
            raise WebUIPackageError("Invalid WebUI request binding key or name")
        target = ""
        if matcher:
            target = rule[matcher]
            pattern = _BINDING_METHOD if matcher == "method" else _BINDING_PATH
            if not isinstance(target, str) or not pattern.fullmatch(target):
                raise WebUIPackageError("Invalid WebUI request binding matcher")
        if (phase, position, name, target) in seen:
            raise WebUIPackageError("Duplicate WebUI request binding")
        seen.add((phase, position, name, target))
        if matcher == "path" and not any(target.startswith(route) for route in routes):
            raise WebUIPackageError("WebUI request binding path is outside the HTTP routes")
        result.append(dict(rule))
    return result


def _brand(value: object, resources: tuple[str, ...]) -> dict:
    raw = _mapping(value, "brand")
    image_types = {".svg", ".png", ".webp", ".gif", ".jpg", ".jpeg"}
    result = {
        "title": _localized(raw.get("title")),
        "logo": _asset(raw.get("logo"), resources, image_types),
        "splash": _asset(raw.get("splash"), resources, image_types),
        "splashLabel": _localized(raw.get("splashLabel")),
    }
    if "splashLayout" in raw:
        if raw["splashLayout"] != "viewport" or Path(result["splash"]).suffix != ".svg":
            raise WebUIPackageError("brand.splashLayout must be viewport and requires an SVG splash")
        result["splashLayout"] = raw["splashLayout"]
    icons = _mapping(raw.get("appIcon", {}), "brand.appIcon")
    format_by_platform = {"windows": {".ico"}, "macos": {".icns"}, "linux": {".png"}}
    if not icons.keys() <= format_by_platform.keys():
        raise WebUIPackageError("Unsupported icon platform")
    if icons:
        result["appIcon"] = {key: _asset(value, resources, format_by_platform[key]) for key, value in icons.items()}
    appearances = raw.get("sourceAppearance", [])
    if not isinstance(appearances, list):
        raise WebUIPackageError("brand.sourceAppearance must be an array")
    overrides = []
    seen = set()
    for appearance in appearances:
        item = _mapping(appearance, "Source appearance")
        source = _mapping(item.get("source"), "Source reference")
        package_id, source_id = _identity(source.get("packageId")), _identity(source.get("sourceId"))
        if (package_id, source_id) in seen:
            raise WebUIPackageError("Duplicate source appearance")
        seen.add((package_id, source_id))
        overrides.append({
            "source": {"packageId": package_id, "sourceId": source_id},
            "icon": _asset(item.get("icon"), resources, image_types),
            "label": _localized(item.get("label")),
        })
    if overrides:
        result["sourceAppearance"] = overrides
    return result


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
    if set(frontend) - {"entry", "entryGate", "nativeServices", "entryWindows"}:
        raise WebUIPackageError("Unknown WebUI frontend field")
    declared = {"entry": _asset(frontend.get("entry"), resources, {".js", ".mjs"})}
    if "entryGate" in frontend:
        declared["entryGate"] = _identity(frontend["entryGate"])
    if "nativeServices" in frontend:
        if "entryGate" not in declared:
            raise WebUIPackageError("Native services require a login entry")
        declared["nativeServices"] = _native_services(frontend["nativeServices"])

    entry_windows = None
    if "entryWindows" in frontend:
        if "entryGate" not in declared:
            raise WebUIPackageError("entryWindows requires a frontend.entryGate declaration")
        entry_windows = frontend["entryWindows"]
        if not valid_entry_windows(entry_windows):
            raise WebUIPackageError("Invalid frontend.entryWindows declaration")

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
        if item.get("type") != "web.slot.contribution" or spec is None:
            raise WebUIPackageError("Invalid WebUI slot contribution")
        if type(order) is not int or abs(order) > 1_000_000:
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
    brand = _brand(raw["brand"], resources) if "brand" in raw else None
    return WebUIPackage(manifest, raw, root, declared, resources, tuple(views), brand, entry_windows, tuple(settings))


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


def published_native_service(
    publication: Path, package_id: str, version: str, activation: str, service_id: str,
) -> dict | None:
    """Resolve a service declaration in the publication whose login entry the workspace serves."""
    if not publication.is_dir():
        return None
    with publication_lock(publication):
        current = read_current_publication(publication)
        session = desktop_publication_session()
        if session and session != current.get("_desktopSession"):
            return None
        entry = current.get("requiredEntry", {})
        if (entry.get("packageId"), entry.get("version"), entry.get("activation")) != (package_id, version, activation):
            return None
        package = next((item for item in _published_entries(publication, current)
                        if (item["id"], item["version"], item["activation"]) == (package_id, version, activation)), None)
        return package.get("nativeServices", {}).get(service_id) if package else None


def _published_entries(publication: Path, current: dict) -> list[dict]:
    if not current:
        return []
    return read_publication_entries(publication, Path(current["indexUrl"].removeprefix("/webui/")))


class WebUIPackageManager:
    """Publish the WebUI roots selected by V2 without executing their entries."""

    def __init__(self, workspace: Path | None = None, *, host_version: str | None = None) -> None:
        self.publication = webui_publication_dir(workspace or get_user_workspace_dir())
        self.host_version = get_runtime_version() if host_version is None else host_version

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
        # Project the read-only product into every release, including after a user package changes.
        # Never insert it into the managed install records or mutate the caller's selected packages.
        product = desktop_product_root()
        product_id = None
        if product is not None:
            bundled = prepare_webui_package(product)
            if not bundled.package.brand:
                raise WebUIPackageError("Desktop product requires a brand")
            product_id = bundled.package.manifest.package_id
            prepared = {**prepared, product_id: bundled}
        packages = {package_id: item.package for package_id, item in prepared.items()}
        ordered = self.order_packages(packages)
        # Keep package positions across upgrades, disable and removal of an old version.
        # Only a full uninstall forgets a position. Existing workspaces seed them
        # from V2 install records before appending newly discovered packages.
        present = dict.fromkeys([*installed, *packages])
        appearance_order = dict.fromkeys(key for key in current.get("_appearanceOrder", []) if key in present)
        appearance_order.update(dict.fromkeys(key for key in present if key in packages))
        brand_id = product_id or next((key for key in reversed(appearance_order) if key in packages and packages[key].brand), None)
        brand = packages.get(brand_id)
        entries = [pkg for pkg in ordered if pkg.frontend.get("entryGate")]
        entry = entries[0] if len(entries) == 1 else None
        if product_id and packages[product_id].frontend.get("entryGate"):
            entry = packages[product_id]
        startup_fields = {}
        if entry is not None:
            required = {"packageId": entry.manifest.package_id, "id": entry.frontend["entryGate"],
                        "version": entry.manifest.version}
            if entry.entry_windows is not None:
                startup_fields["entryWindows"] = entry.entry_windows
        else:
            required = None
        previous = {item["id"]: item for item in _published_entries(self.publication, current)}
        previous_entry = current.get("requiredEntry", {})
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
            windows_changed = (required is not None and required["packageId"] == package_id
                               and previous_entry.get("packageId") == package_id
                               and current.get("entryWindows") != pkg.entry_windows)
            if (before != item or windows_changed or package_id == reactivate
                    or any(dep["id"] in changed for dep in dependencies)):
                activation = uuid4().hex
                changed.add(package_id)
            items.append({**item, "activation": activation})
        index = _json({"schemaVersion": 1, "packages": items, **startup_fields})
        revision = hashlib.sha256(index + _json([brand_id, brand.brand if brand else None, required])).hexdigest()
        descriptor = {"schemaVersion": 1, "indexUrl": f"{PUBLIC_PREFIX}{revision}/index.json", **startup_fields}
        if appearance_order:
            descriptor["_appearanceOrder"] = list(appearance_order)
        session = desktop_publication_session()
        if session:
            descriptor["_desktopSession"] = session
        if required is not None:
            required = {**required, "activation": next(item["activation"] for item in items if item["id"] == required["packageId"])}
            descriptor["requiredEntry"] = required
        if brand and brand.brand:
            descriptor["brandPackage"] = brand_id
            descriptor["brand"] = self._brand_urls(revision, brand)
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

    @staticmethod
    def _brand_urls(revision: str, pkg: WebUIPackage) -> dict:
        item = dict(pkg.brand)
        base = f"{PUBLIC_PREFIX}{revision}/packages/{pkg.manifest.package_id}/{quote(pkg.manifest.version, safe='')}/"
        item["logo"], item["splash"] = base + item["logo"], base + item["splash"]
        if "appIcon" in item:
            item["appIcon"] = {key: base + path for key, path in item["appIcon"].items()}
        if "sourceAppearance" in item:
            item["sourceAppearance"] = [{**value, "icon": base + value["icon"]} for value in item["sourceAppearance"]]
        return item
