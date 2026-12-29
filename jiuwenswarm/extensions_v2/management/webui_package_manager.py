# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Publish approved WebUI packages without importing their entry modules."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

from agent_gateway.extensions_v2.webui.appearance import (
    validate_colors,
    validate_welcome,
)
from agent_gateway.extensions_v2.webui.bridge import BrowserBridge, SPLASH_SLOT
from agent_gateway.extensions_v2.webui.models import valid_instance_key
from openjiuwen.core.extension.manifest import parse_manifest_mapping
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.selection import resolve_install_set

from jiuwenswarm.channels.web.webui_startup import (
    _read_scoped_file,
    desktop_publication_session,
    publication_lock,
    read_current_publication,
    read_publication_entries,
)
from jiuwenswarm.common.extension_config import resolve_install_dir
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI
from jiuwenswarm.extensions_v2.webui.constants import SLOT_CATALOG
from jiuwenswarm.extensions_v2.webui.settings import SETTINGS_SLOT, parse_settings

PUBLIC_PREFIX = "/webui/releases/"
_IDENTITY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_PATH_PART = re.compile(r"[a-zA-Z0-9._-]+")
_BINDING_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_BINDING_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}")
_BINDING_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,=:@/-]{0,511}")
_RESERVED_HTTP_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "content-type",
        "cookie",
        "expect",
        "forwarded",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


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
    if set(item) != {"zh", "en"} or any(
        not isinstance(text, str) or not text.strip() or len(text) > 200
        for text in item.values()
    ):
        raise WebUIPackageError("Expected nonempty zh and en text")
    return item


def _asset(
    value: object, resources: tuple[str, ...], suffixes: set[str] | None = None
) -> str:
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


_IMAGES = {".svg", ".png", ".webp", ".gif"}
_STATIC_PARTS = {
    "colors",
    "identity",
    "welcome",
    "mascot",
    "replyAvatar",
    "subagentAvatar",
    "teamMemberAvatars",
}


_AVATAR_STATES = {
    "replyAvatar": {"default", "generating", "done", "error", "question", "cancelled"},
    "subagentAvatar": {"default", "running", "done", "error", "cancelled"},
    "teamMemberAvatars": {
        "default",
        "running",
        "done",
        "error",
        "question",
        "cancelled",
        "restarting",
        "dormant",
        "shutdown",
    },
}
_SURFACE_FIELDS = {
    "backgroundColor",
    "backgroundImage",
    "backgroundPosition",
    "backgroundSize",
    "backgroundRepeat",
}
_IMAGE_URL = re.compile(r"""url\(\s*(['"]?)(assets/[^'"()\\\s]+)\1\s*\)""")
_GRADIENT = re.compile(
    r"(?:repeating-)?(?:linear|radial|conic)-gradient", re.IGNORECASE
)
_GRADIENT_VALUE = re.compile(
    r"rgba?|hsla?|hwb|(?:ok)?l(?:ab|ch)|color(?:-mix)?|calc|min|max|clamp",
    re.IGNORECASE,
)


def _valid_gradient(image: str) -> bool:
    name, opening, _ = image.partition("(")
    if not opening or not _GRADIENT.fullmatch(name) or not image.endswith(")"):
        return False
    if re.search(r"""[\\;{}'"@]|/\*""", image):
        return False
    for function in re.findall(r"([-\w]+)\(", image):
        if not _GRADIENT.fullmatch(function) and not _GRADIENT_VALUE.fullmatch(
            function
        ):
            return False
    return True


def _validate_surfaces(value: object, resources: tuple[str, ...]) -> None:
    surfaces = _mapping(value, "colors.surfaces")
    if not surfaces or set(surfaces) - {"sidebar", "newConversation"}:
        raise WebUIPackageError("Invalid WebUI surface")
    for region in surfaces.values():
        style = _mapping(region, "surface style")
        if (
            not style
            or set(style) - _SURFACE_FIELDS
            or any(
                not isinstance(field, str) or not field.strip()
                for field in style.values()
            )
        ):
            raise WebUIPackageError("Invalid WebUI surface style")
        image = style.get("backgroundImage", "none").strip()
        if image == "none":
            continue
        match = _IMAGE_URL.fullmatch(image)
        if match:
            _asset(match[2], resources, _IMAGES)
            continue
        if not _valid_gradient(image):
            raise WebUIPackageError("Invalid WebUI background image")


def _validate_avatars(part: str, value: object, resources: tuple[str, ...]) -> None:
    members = part == "teamMemberAvatars"
    values = value if members else [value]
    if not isinstance(values, list) or not values:
        raise WebUIPackageError("Missing WebUI avatar states")
    identifiers = set()
    for item in values:
        fields = dict(_mapping(item, part))
        if members and ("role" in fields or "memberId" in fields):
            key = "role" if "role" in fields else "memberId"
            name = fields.pop(key)
            if not isinstance(name, str) or not name or name != name.strip():
                raise WebUIPackageError("Invalid WebUI member avatar selector")
            if (key, name) in identifiers or (key == "role" and name != "leader"):
                raise WebUIPackageError("Invalid WebUI member avatar selector")
            identifiers.add((key, name))
        if not fields or fields.keys() - _AVATAR_STATES[part]:
            raise WebUIPackageError("Unknown WebUI avatar state")
        for path in fields.values():
            _asset(path, resources, _IMAGES)


def _validate_static_parts(appearance: dict, resources: tuple[str, ...]) -> None:
    """Use shared wire validators for shared vocabulary and enforce page-specific resources here."""
    if "colors" in appearance:
        colors = dict(_mapping(appearance["colors"], "colors"))
        if "surfaces" in colors:
            _validate_surfaces(colors.pop("surfaces"), resources)
        if colors or "surfaces" not in appearance["colors"]:
            validate_colors(colors)
    if "welcome" in appearance:
        welcome = _mapping(appearance["welcome"], "welcome")
        # Empty text is allowed in page contributions, including localized welcome lines.
        for key, text in welcome.items():
            if key == "default":
                _welcome_line(text)
            elif key == "modes":
                modes = _mapping(text, "welcome.modes")
                if not modes or modes.keys() - {"work", "code", "design"}:
                    raise WebUIPackageError("Invalid WebUI welcome modes")
                for line in modes.values():
                    _welcome_line(line)
        shared = {
            key: item
            for key, item in welcome.items()
            if key not in {"default", "modes"}
        }
        if shared or not welcome:
            validate_welcome(shared)
    if "mascot" in appearance:
        mascot = _mapping(appearance["mascot"], "mascot")
        has_animation = "hoverSrc" in mascot
        hover_ms = mascot.get("hoverMs")
        if mascot.keys() - {
            "src",
            "hoverSrc",
            "hoverMs",
            "playOn",
        } or has_animation != ("hoverMs" in mascot):
            raise WebUIPackageError("Invalid WebUI mascot")
        if "playOn" in mascot and (
            not has_animation or mascot.get("playOn") not in ("hover", "enter")
        ):
            raise WebUIPackageError("Invalid WebUI mascot")
        _asset(mascot.get("src"), resources, _IMAGES)
        if has_animation:
            _asset(mascot.get("hoverSrc"), resources, _IMAGES)
            if type(hover_ms) is not int or not 500 <= hover_ms <= 30000:
                raise WebUIPackageError("Invalid WebUI mascot duration")
    for part in appearance.keys() & _AVATAR_STATES.keys():
        _validate_avatars(part, appearance[part], resources)


def _welcome_line(value: object) -> None:
    line = _mapping(value, "welcome line")
    if (
        not line
        or line.keys() - {"en", "zh"}
        or any(
            not isinstance(text, str)
            or len(text.strip()) > 64
            or any(
                unicodedata.category(char) in ("Cc", "Zl", "Zp")
                for char in text.strip()
            )
            for text in line.values()
        )
    ):
        raise WebUIPackageError("Invalid localized WebUI welcome line")


def _static_appearance(value: object, resources: tuple[str, ...]) -> dict:
    appearance = _mapping(value, "appearance")
    if not appearance or set(appearance) - _STATIC_PARTS:
        raise WebUIPackageError("Invalid WebUI appearance parts")
    try:
        _validate_static_parts(appearance, resources)
    except (ValueError, TypeError) as exc:
        raise WebUIPackageError("Invalid static WebUI appearance") from exc
    if "identity" not in appearance:
        return appearance
    identity = _mapping(appearance["identity"], "identity")
    if not identity or set(identity) - {
        "name",
        "logo",
        "sidebarLogo",
        "favicon",
        "splash",
        "appIcon",
    }:
        raise WebUIPackageError("Invalid WebUI identity")
    if "name" in identity:
        name = identity["name"]
        names = [name] if isinstance(name, str) else _localized(name).values()
        for text in names:
            if len(text) > 32 or any(
                unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in text
            ):
                raise WebUIPackageError("Invalid WebUI name")
    for field in {"logo", "sidebarLogo", "favicon"} & identity.keys():
        _asset(identity[field], resources, _IMAGES)
    if "appIcon" in identity:
        icons = _mapping(identity["appIcon"], "identity.appIcon")
        formats = {"macos": ".icns", "windows": ".ico", "linux": ".png"}
        if not icons:
            raise WebUIPackageError("Invalid WebUI icon platforms")
        for platform, path in icons.items():
            suffix = formats.get(platform)
            if suffix is None:
                raise WebUIPackageError("Invalid WebUI icon platforms")
            _asset(path, resources, {suffix})
    if "splash" in identity:
        splash = _mapping(identity["splash"], "identity.splash")
        if (
            set(splash) - {"kind", "src", "layout", "label", "poster"}
            or splash.get("kind") not in ("image", "html")
            or splash.get("layout", "center") not in ("center", "viewport")
        ):
            raise WebUIPackageError("Invalid WebUI waiting screen")
        _asset(
            splash.get("src"),
            resources,
            _IMAGES if splash["kind"] == "image" else {".html"},
        )
        if "label" in splash:
            _localized(splash["label"])
        if "poster" in splash:
            _asset(splash["poster"], resources, _IMAGES)
    return appearance


def _startup_media(items: object, resources: tuple[str, ...]) -> list[dict]:
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise WebUIPackageError("Invalid WebUI startup list")
    choices = [_mapping(item, "startup") for item in items]
    _ids([item.get("id") for item in choices])
    for item in choices:
        if set(item) - {"id", "src", "poster", "audio", "policy"} or item.get(
            "policy"
        ) not in ("session", "daily", "version"):
            raise WebUIPackageError("Invalid WebUI playback option")
        _asset(item.get("src"), resources, {".html"})
        if "poster" in item:
            _asset(item["poster"], resources, _IMAGES | {".jpg", ".jpeg"})
        if "audio" in item:
            _asset(item["audio"], resources, {".m4a", ".mp3", ".ogg", ".wav"})
    return choices


def _services(value: object) -> dict:
    services = _mapping(value, "frontend.services")
    if not 1 <= len(services) <= 16:
        raise WebUIPackageError("Expected 1 to 16 WebUI services")
    result = {}
    for key, declaration in services.items():
        service_id = _identity(key)
        rule = _mapping(declaration, "WebUI service")
        if set(rule) - {"http", "requestBindings"}:
            raise WebUIPackageError("Unknown WebUI service field")
        target = _http_target(rule.get("http"))
        service = {"http": target}
        if "requestBindings" in rule:
            service["requestBindings"] = _request_bindings(
                rule["requestBindings"], target["routes"]
            )
        result[service_id] = service
    return result


def _valid_service_route(value: object) -> bool:
    return bool(
        isinstance(value, str)
        and _BINDING_PATH.fullmatch(value)
        and "//" not in value
        and not {".", ".."}.intersection(value.split("/"))
    )


def _http_target(value: object) -> dict:
    """Validate the HTTP target and its allowed path prefixes."""
    rule = _mapping(value, "WebUI service HTTP target")
    if set(rule) != {"transport", "port", "routes"} or rule.get("transport") not in (
        "http",
        "https",
    ):
        raise WebUIPackageError("Invalid WebUI service HTTP target")
    port = rule.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise WebUIPackageError("Invalid WebUI service HTTP target")
    routes = rule.get("routes")
    if not isinstance(routes, list) or not 1 <= len(routes) <= 32:
        raise WebUIPackageError("Invalid WebUI service HTTP target")
    if any(not _valid_service_route(route) for route in routes) or len(
        set(routes)
    ) != len(routes):
        raise WebUIPackageError("Invalid WebUI service HTTP target")
    return dict(rule)


def _request_bindings(value: object, routes: list[str]) -> list[dict]:
    """Reject ambiguous credential destinations before publishing the service."""
    if not isinstance(value, list) or len(value) > 32:
        raise WebUIPackageError("Invalid WebUI request bindings")
    destinations: dict[tuple[str, str], set[str]] = {}
    for item in value:
        rule = _mapping(item, "WebUI request binding")
        if (
            set(rule) != {"phase", "in", "auth", "name", "path"}
            or rule["phase"] != "http"
        ):
            raise WebUIPackageError("Invalid WebUI request binding fields")
        position = rule["in"]
        if position not in ("header", "query", "body"):
            raise WebUIPackageError("Invalid WebUI request binding position")
        key, name = rule["auth"], rule["name"]
        if not isinstance(key, str) or not _BINDING_KEY.fullmatch(key):
            raise WebUIPackageError("Invalid WebUI request binding key or name")
        if not isinstance(name, str) or not _BINDING_NAME.fullmatch(name):
            raise WebUIPackageError("Invalid WebUI request binding key or name")
        target = rule["path"]
        if not _valid_service_route(target) or not any(
            target.startswith(route) for route in routes
        ):
            raise WebUIPackageError(
                "WebUI request binding path is outside the HTTP routes"
            )
        if position == "header":
            name = name.lower()
            if name in _RESERVED_HTTP_HEADERS or name.startswith(
                ("proxy-", "sec-", "x-forwarded-")
            ):
                raise WebUIPackageError("Reserved WebUI service header")
        previous = destinations.setdefault((position, name), set())
        if any(target.startswith(path) or path.startswith(target) for path in previous):
            raise WebUIPackageError("Overlapping WebUI request bindings")
        previous.add(target)
    return [dict(rule) for rule in value]


def read_webui_package(root: Path) -> WebUIPackage:
    """Read one manifest and validate it for both Core and WebUI."""
    root = root.expanduser().resolve()
    raw = _mapping(
        json.loads((root / "manifest.json").read_text(encoding="utf-8")), "manifest"
    )
    manifest = parse_manifest_mapping(raw, root, require_domain=True)
    if manifest.domain != DOMAIN_WEBUI or manifest.extensions:
        raise WebUIPackageError("WebUI packages may contain browser modules only")
    assets = root / "assets"
    resources = tuple(
        sorted(
            path.relative_to(root).as_posix()
            for path in assets.rglob("*")
            if path.is_file()
        )
    )
    if len(resources) > 1024 or any(
        len(path) > 512
        or not all(
            _PATH_PART.fullmatch(part) and not part.startswith(".")
            for part in path.split("/")
        )
        for path in resources
    ):
        raise WebUIPackageError("Invalid WebUI package resource paths")
    frontend = _mapping(raw.get("frontend", {}), "frontend")
    if set(frontend) - {"entry", "services"}:
        raise WebUIPackageError("Unknown WebUI frontend field")
    declared = {}
    if "appearance" in raw:
        declared["appearance"] = _static_appearance(raw["appearance"], resources)
    if "entry" in frontend:
        declared["entry"] = _asset(frontend["entry"], resources, {".js", ".mjs"})
    if "services" in frontend:
        if "entry" not in declared:
            raise WebUIPackageError("Services require a WebUI module")
        declared["services"] = _services(frontend["services"])
    raw_ui = _mapping(raw.get("ui", {"apiVersion": 1, "items": []}), "ui")
    if raw_ui.get("apiVersion") != 1 or not isinstance(raw_ui.get("items"), list):
        raise WebUIPackageError("Unsupported WebUI contributions")
    if "entry" not in declared and (not declared or raw_ui["items"]):
        raise WebUIPackageError(
            "An interactive WebUI package requires a frontend entry"
        )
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
        if "entryMode" in item and (
            slot != "application.entry"
            or item["entryMode"] not in ("beforeWorkspace", "overlay")
        ):
            raise WebUIPackageError("Invalid WebUI entry mode")
        if "startup" in item and slot != SPLASH_SLOT:
            raise WebUIPackageError("Startup media requires application.splash")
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
        view = {"id": item_id, "slot": slot, "scope": scope, "order": order}
        if "entryMode" in item:
            view["entryMode"] = item["entryMode"]
        if "startup" in item:
            view["startup"] = _startup_media(item["startup"], resources)
        if slot == SPLASH_SLOT and splash:
            view["splash"] = {
                "skippable": splash["skippable"],
                "maxDurationMs": splash["max_duration_ms"],
            }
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
    return WebUIPackage(
        manifest, raw, root, declared, resources, tuple(views), tuple(settings)
    )


def prepare_webui_package(root: Path) -> PreparedWebUIPackage:
    """Validate a package and read every published resource before committing a release."""
    package = read_webui_package(root)
    return PreparedWebUIPackage(
        package,
        {
            path: hashlib.sha256((package.root / path).read_bytes()).hexdigest()
            for path in package.resources
        },
    )


def _json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def published_package(
    publication: Path,
    package_id: str,
    package_version: str,
    *,
    activation: str | None = None,
) -> dict | None:
    """Return the package version's entry in the committed WebUI release."""
    if not publication.is_dir():
        return None
    with publication_lock(publication):
        current = read_current_publication(publication)
        if activation is not None:
            session = desktop_publication_session()
            if session and current.get("_desktopSession") != session:
                return None
        for pkg in _published_entries(publication, current):
            if pkg.get("id") != package_id or pkg.get("version") != package_version:
                continue
            if activation is None or pkg.get("activation") == activation:
                return pkg
        return None


def _published_entries(publication: Path, current: dict) -> list[dict]:
    if not current:
        return []
    return read_publication_entries(
        publication, Path(current["indexUrl"].removeprefix("/webui/"))
    )


def _needs_desktop_assets(package: WebUIPackage) -> bool:
    """Only authorized offline surfaces need a copy of a custom installation."""
    identity = package.frontend.get("appearance", {}).get("identity", {})
    if any(identity.get(key) for key in ("logo", "favicon", "sidebarLogo", "splash")):
        return True
    # A dynamic identity may choose any published HTML and its relative imports.
    return any(
        view.get("startup") or view.get("slot") == "application.appearance"
        for view in package.views
    )


def _desktop_source(
    publication: Path,
    installed_root: Path,
    prepared: PreparedWebUIPackage,
    activation: str,
    created: set[str],
) -> str | None:
    """Use managed roots directly and project offline assets only for custom installations."""
    workspace = publication.parent
    package = prepared.package
    version_path = Path(package.manifest.package_id, package.manifest.version)
    installed = package.root == installed_root / version_path
    if package.root.is_relative_to(workspace):
        relative = package.root.relative_to(workspace)
        builtin = relative.parts[:1] == ("builtin_extension_pkgs",) and not installed
        if relative == Path("extension_pkgs") / version_path or builtin:
            return relative.as_posix()
    if installed and _needs_desktop_assets(package):
        return _project_desktop_assets(publication, prepared, activation, created)
    return None


def _project_desktop_assets(
    publication: Path,
    package: PreparedWebUIPackage,
    activation: str,
    created: set[str],
) -> str:
    """Project a custom install into an activation-scoped offline directory without exposing its path."""
    if not re.fullmatch(r"[0-9a-f]{32}", activation):
        raise WebUIPackageError("Invalid WebUI activation")
    store = publication / "desktop-assets"
    store.mkdir(exist_ok=True)
    target = store / activation
    if target.resolve() != target:
        raise WebUIPackageError("Redirected WebUI projection")
    if not target.exists():
        staging = Path(tempfile.mkdtemp(dir=store, prefix=".publish-"))
        try:
            for resource, digest in package.hashes.items():
                data = _read_scoped_file(package.package.root, Path(resource))
                if hashlib.sha256(data).hexdigest() != digest:
                    raise WebUIPackageError("WebUI resource changed during publication")
                dest = staging / resource
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            staging.rename(target)
            created.add(target.relative_to(publication.parent).as_posix())
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return target.relative_to(publication.parent).as_posix()


def _retire_projections(publication: Path, candidates: set[str], current: dict) -> None:
    """Retire only generated directories that the committed pointer no longer references."""
    after = set(current.get("_desktopRoots", {}).values())
    for name in candidates - after:
        if not re.fullmatch(r"webui/desktop-assets/[0-9a-f]{32}", name):
            continue
        target = publication.parent / name
        if target.resolve() == target and target.is_dir():
            try:
                shutil.rmtree(target)
            except OSError:
                logging.getLogger(__name__).warning(
                    "Could not retire WebUI desktop projection %s", name
                )


class WebUIPackageManager:
    """Publish the WebUI roots selected by V2 without executing their entries."""

    def __init__(
        self, workspace: Path | None = None, *, host_version: str | None = None
    ) -> None:
        self.publication = (workspace or get_user_workspace_dir()).resolve() / "webui"
        self.host_version = (
            get_runtime_version() if host_version is None else host_version
        )

    @staticmethod
    def validate_source(root: Path) -> None:
        """Validate the frontend declaration without importing its JavaScript."""
        read_webui_package(root)

    def publish_managed(
        self,
        selected: dict[str, Path],
        *,
        commit: Callable[[], None],
        installed: Sequence[str] = (),
        reactivate: str | None = None,
    ) -> bool:
        """Publish the V2-selected roots and commit their management records."""
        packages = {
            package_id: prepare_webui_package(root)
            for package_id, root in selected.items()
        }
        return self.publish_prepared(
            packages, commit=commit, installed=installed, reactivate=reactivate
        )

    def publish_prepared(
        self,
        packages: dict[str, PreparedWebUIPackage],
        *,
        commit: Callable[[], None],
        installed: Sequence[str] = (),
        reactivate: str | None = None,
    ) -> bool:
        """Commit one release from the validated candidates and their asset hashes."""
        if any(
            package.package.manifest.package_id != package_id
            for package_id, package in packages.items()
        ):
            raise WebUIPackageError("WebUI selected root does not match the V2 record")
        self.publication.mkdir(parents=True, exist_ok=True)
        with publication_lock(self.publication):
            current = read_current_publication(self.publication)
            created: set[str] = set()
            try:
                updated = self._publish(
                    packages, current, installed, created, reactivate=reactivate
                )
                commit()
            except BaseException:
                # Keep the publication lock through pointer recovery. A failed rollback
                # must never retire a projection still named by the live pointer.
                try:
                    if read_current_publication(self.publication) != current:
                        if current:
                            self._write_current(current)
                        else:
                            (self.publication / "current.json").unlink(missing_ok=True)
                finally:
                    _retire_projections(
                        self.publication,
                        created,
                        read_current_publication(self.publication),
                    )
                raise
            _retire_projections(
                self.publication,
                set(current.get("_desktopRoots", {}).values()),
                updated,
            )
            return updated != current

    def order_packages(self, selected: dict[str, WebUIPackage]) -> list[WebUIPackage]:
        result = resolve_install_set(
            tuple(pkg.manifest for pkg in selected.values()), (), self.host_version
        )
        if result.fatal:
            raise WebUIPackageError(result.fatal.message)
        if result.rejected:
            raise WebUIPackageError(result.rejected[0].error.message)
        return [selected[item.package_id] for item in result.ordered]

    def _publish(
        self,
        prepared: dict[str, PreparedWebUIPackage],
        current: dict,
        installed: Sequence[str],
        created: set[str],
        *,
        reactivate: str | None = None,
    ) -> dict:
        packages = {package_id: item.package for package_id, item in prepared.items()}
        ordered = self.order_packages(packages)
        startup_fields = {}
        session = desktop_publication_session()
        sources = {}
        installed_root = resolve_install_dir().resolve() if session else None
        previous = {
            item["id"]: item for item in _published_entries(self.publication, current)
        }
        changed = set()
        items = []
        for pkg in ordered:
            manifest = pkg.manifest
            package_id = manifest.package_id
            dependencies = [
                {
                    "id": dep.package_id,
                    "version": packages[dep.package_id].manifest.version,
                }
                for dep in manifest.requires_packages
            ]
            item = {
                "id": package_id,
                "version": manifest.version,
                "domain": DOMAIN_WEBUI,
                **pkg.frontend,
                "views": list(pkg.views),
                "resources": list(pkg.resources),
                "dependencies": dependencies,
                "hashes": prepared[package_id].hashes,
            }
            if any(view.get("entryMode") == "beforeWorkspace" for view in pkg.views):
                startup_fields["beforeWorkspace"] = True
            if "appearance" in pkg.frontend:
                startup_fields["staticAppearance"] = True
            if pkg.settings:
                item["settings"] = list(pkg.settings)
            before = previous.get(package_id, {})
            activation = before.pop("activation", None)
            if (
                before != item
                or package_id == reactivate
                or any(dep["id"] in changed for dep in dependencies)
            ):
                activation = uuid4().hex
                changed.add(package_id)
            if installed_root is not None:
                source = _desktop_source(
                    self.publication,
                    installed_root,
                    prepared[package_id],
                    activation,
                    created,
                )
                if source is not None:
                    sources[package_id] = source
            items.append({**item, "activation": activation})
        index = _json({"schemaVersion": 1, "packages": items, **startup_fields})
        revision = hashlib.sha256(index).hexdigest()
        descriptor = {
            "schemaVersion": 1,
            "indexUrl": f"{PUBLIC_PREFIX}{revision}/index.json",
            **startup_fields,
        }
        if session:
            descriptor["_desktopSession"] = session
            descriptor["_desktopRoots"] = sources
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
        with tempfile.NamedTemporaryFile(
            dir=self.publication, prefix=".current-", delete=False
        ) as file:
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
