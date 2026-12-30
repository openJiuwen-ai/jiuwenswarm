# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read WebUI publication manifests and serve authorized package resources."""

import hashlib
import json
import mimetypes
import os
import re
import stat
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from html import escape
from pathlib import Path
from threading import Event
from urllib.parse import quote, unquote

from filelock import FileLock

from jiuwenswarm.common.extension_config import resolve_install_dir
from jiuwenswarm.dotenv_early import ELECTRON_ENV_FLAG

_STARTUP_ELEMENT = "workswarm-webui-startup"
_STARTUP_MARKER = "<!-- workswarm-webui-startup -->"
_INDEX = re.compile(r"/webui/releases/[a-f0-9]{64}/index\.json")
_DEPLOYMENT_PATH = re.compile(r"(?:/(?!\.{1,2}(?:/|$))[a-zA-Z0-9._~-]+)*")
_ASSET = re.compile(r"/webui/releases/([a-f0-9]{64})/(index\.json|packages/[a-zA-Z0-9._-]+/"
                    r"[a-zA-Z0-9.+-]+/assets/[a-zA-Z0-9./_-]+)")


def resolve_release_path(url: str) -> Path | None:
    """Match a published resource, rejecting decoded traversal and internal paths."""
    matched = _ASSET.fullmatch(unquote(url))
    if not matched or any(part in ("", ".", "..") or part.startswith(".") for part in matched[2].split("/")):
        return None
    return Path("releases", matched[1], *matched[2].split("/"))


def is_release_index(url: str) -> bool:
    """Distinguish immutable indexes from resources that require reauthorization."""
    return _INDEX.fullmatch(unquote(url)) is not None


def publication_lock(publication: Path) -> FileLock:
    """Use the same transaction lock for publication and readers."""
    return FileLock(str(publication / ".publish.lock"), timeout=30)


def read_current_publication(publication: Path) -> dict:
    """Read the committed descriptor while the caller holds the publication lock."""
    try:
        value = json.loads(_read_scoped_file(publication, Path("current.json")))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict) or value.get("schemaVersion") != 1:
        raise ValueError("Invalid published WebUI startup descriptor")
    index_url = value.get("indexUrl")
    if not isinstance(index_url, str) or not _INDEX.fullmatch(index_url):
        raise ValueError("Invalid published WebUI startup descriptor")
    return value


def read_publication_entries(publication: Path, index: Path) -> list[dict]:
    """Read package entries at a publication-relative index path."""
    value = json.loads(_read_scoped_file(publication, index))
    packages = value.get("packages") if isinstance(value, dict) and value.get("schemaVersion") == 1 else None
    if not isinstance(packages, list) or any(not isinstance(package, dict) for package in packages):
        raise ValueError("Invalid published WebUI index")
    return [{"activation": index.parent.name, **package} for package in packages]


@contextmanager
def _open_readonly(path: Path | str, *, directory: bool, dir_fd: int | None = None) -> Iterator[int]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else os.O_NONBLOCK)
    descriptor = os.open(path, flags, mode=0o600, dir_fd=dir_fd)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _read_scoped_file(root: Path, relative: Path) -> bytes:
    path = root / relative
    with ExitStack() as opened:
        if os.open in os.supports_dir_fd:
            directory = opened.enter_context(_open_readonly(root, directory=True))
            for part in relative.parts[:-1]:
                directory = opened.enter_context(_open_readonly(part, directory=True, dir_fd=directory))
            descriptor = opened.enter_context(_open_readonly(path.name, directory=False, dir_fd=directory))
            stream = opened.enter_context(os.fdopen(descriptor, "rb", closefd=False))
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError("WebUI resource is not a regular file")
        else:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or path.resolve(strict=True) != path:
                raise OSError("WebUI resource is outside its managed directory")
            stream = opened.enter_context(path.open("rb"))
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise OSError("WebUI resource changed while opening")
        return stream.read()


def _resource_hash(entry: dict, path: str) -> str | None:
    resources, hashes = entry.get("resources"), entry.get("hashes")
    if isinstance(resources, list) and path in resources and isinstance(hashes, dict):
        digest = hashes.get(path)
        return digest if isinstance(digest, str) else None
    return None


def _asset_location(install_dir: Path, package_id: str, version: str) -> tuple[Path, Path] | None:
    """A reserved ID must never fall back to a same-named ordinary asset."""
    from agent_gateway.common.extension_packages import PreparedPackages
    from jiuwenswarm.common.paths import get_builtin_extension_pkgs_dir

    selection = PreparedPackages(install_dir)
    if package_id not in selection.reserved:
        return install_dir, Path(package_id, version)
    store = get_builtin_extension_pkgs_dir().absolute()
    for root, member in selection.roots:
        if (member["package_id"], member["version"], member["domain"]) != (package_id, version, "webui"):
            continue
        if root.resolve() == root and root.is_relative_to(store):
            return store, root.relative_to(store)
    return None


def _read_package_asset(publication: Path, relative: Path) -> bytes | None:
    index = Path(*relative.parts[:2], "index.json")
    package_id, version = relative.parts[3:5]
    resource = Path(*relative.parts[5:])
    key = resource.as_posix()
    install_dir = resolve_install_dir()
    with publication_lock(publication):
        current = read_current_publication(publication)
        if not current:
            return None
        current_index = Path(current["indexUrl"].removeprefix("/webui/"))
        entries = read_publication_entries(publication, index)
        active_entries = entries if index == current_index else read_publication_entries(publication, current_index)
        requested = next((item for item in entries
                          if (item.get("id"), item.get("version")) == (package_id, version)), {})
        active = next((item for item in active_entries if item.get("id") == package_id), {})
        activation = requested.get("activation")
        if not activation or active.get("version") != version or active.get("activation") != activation:
            return None
        digest = _resource_hash(requested, key)
        if not digest or digest != _resource_hash(active, key):
            return None
        location = _asset_location(install_dir, package_id, version)
        if location is None:
            return None
        store, root = location
        data = _read_scoped_file(store, root / resource)
        return data if hashlib.sha256(data).hexdigest() == digest else None


def published_resource(root: Path, url: str) -> tuple[bytes, str] | None:
    """Read an index or the verified bytes of an enabled installation resource."""
    relative = resolve_release_path(url)
    if relative is None:
        return None
    publication = root.resolve() / "webui"
    try:
        if len(relative.parts) == 3:
            return _read_scoped_file(publication, relative), "application/json"
        if not publication.is_dir():
            return None
        data = _read_package_asset(publication, relative)
    except (OSError, ValueError):
        return None
    if data is None:
        return None
    content_type = "text/javascript" if relative.suffix in {".js", ".mjs"} else mimetypes.guess_type(relative)[0]
    return data, content_type or "application/octet-stream"



def desktop_publication_session() -> str | None:
    """Return the launch shared by the desktop Web server and its publisher."""
    if os.environ.get(ELECTRON_ENV_FLAG) != "1":
        return None
    session = os.environ.get("JIUWENSWARM_RECOVERY_SESSION_ID", "").strip()
    if not session:
        raise OSError("Missing desktop launch session")
    return session


def read_webui_startup(root: Path) -> dict:
    """Read the complete startup descriptor from the committed WebUI publication."""
    publication = root.resolve() / "webui"
    try:
        if not publication.is_dir():
            raise FileNotFoundError(publication)
        # The publisher holds this lock until the V2 state write is committed
        # or the previous pointer has been restored.
        with publication_lock(publication):
            value = read_current_publication(publication)
    except FileNotFoundError:
        value = {}
    if not value:
        value = {"schemaVersion": 1, "indexUrl": None}
    published_session = value.pop("_desktopSession", None)
    session = desktop_publication_session()
    if session and published_session != session:
        raise FileNotFoundError("WebUI publication pending for this desktop launch")
    value.pop("_appearanceOrder", None)
    value.pop("_desktopRoots", None)
    return value


def wait_for_webui_startup(root: Path, timeout: float) -> dict | None:
    """Wait for a committed publication, including an empty release."""
    deadline = time.monotonic() + timeout

    def read_ready() -> dict | None:
        try:
            value = read_webui_startup(root)
        except FileNotFoundError:
            return None
        return value if value["indexUrl"] else None

    startup = read_ready()
    if startup is not None or time.monotonic() >= deadline:
        return startup

    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.observers import Observer

    pointer = root.resolve() / "webui" / "current.json"

    class PublicationChange(FileSystemEventHandler):
        def __init__(self, entry: Path, changed: Event) -> None:
            self.entry = entry
            self.changed = changed

        def on_any_event(self, event: FileSystemEvent) -> None:
            if event.event_type not in {"created", "modified", "moved", "deleted"}:
                return
            paths = (event.src_path, event.dest_path)
            # FSEvents can report only the containing directory for a newly created subtree.
            if str(self.entry) in paths:
                self.changed.set()
            elif self.entry != pointer and str(self.entry.parent) in paths and self.entry.is_dir():
                self.changed.set()

    while True:
        # On first install neither the workspace nor the publication directory may exist yet.
        directory = next(parent for parent in pointer.parents if parent.is_dir())
        entry = directory / pointer.relative_to(directory).parts[0]
        changed = Event()
        observer = Observer()
        observer.schedule(PublicationChange(entry, changed), str(directory), recursive=False)
        observer.start()
        try:
            while True:
                changed.clear()
                # Read after subscribing so a publication concurrent with subscription cannot be lost.
                startup = read_ready()
                remaining = deadline - time.monotonic()
                if startup is not None or remaining <= 0:
                    return startup
                if entry != pointer and entry.is_dir():
                    break
                changed.wait(remaining)
        finally:
            observer.stop()
            observer.join()


def _installed_splash_candidate(install_dir: Path) -> bool:
    """Select splash providers from scoped manifests without opening package assets."""
    from types import SimpleNamespace

    from agent_gateway.common.extension_packages import PreparedPackages
    from agent_gateway.extensions_v2.webui.bridge import BrowserBridge
    from openjiuwen.core.extension import ExtensionFailure, PackageManager
    from openjiuwen.core.extension.manifest import parse_manifest_mapping

    from jiuwenswarm.common.version import get_runtime_version
    from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI, legacy_webui_enabled
    from jiuwenswarm.extensions_v2.webui_loading import select_webui_roots, webui_startup_plan

    selection = PreparedPackages(install_dir)
    legacy_enabled = None
    if selection.prepared:
        roots = select_webui_roots(selection, selection.state.read())
    else:
        from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState

        legacy_enabled = legacy_webui_enabled(ExtensionInstallState.for_install_dir(install_dir).packages())
        roots = tuple(PackageManager(install_dir).list_installed())
    manifests = []
    providers = set()
    for root in roots:
        try:
            raw = json.loads(_read_scoped_file(root, Path("manifest.json")))
            package = raw.get("package") if isinstance(raw, dict) else None
            if not isinstance(package, dict) or package.get("domain") != DOMAIN_WEBUI or raw.get("extensions"):
                continue
            manifest = parse_manifest_mapping(raw, root, require_domain=True)
            if manifest.package_id in selection.reserved:
                enabled = True
            else:
                if root != install_dir / manifest.package_id / manifest.version:
                    continue
                enabled = legacy_enabled(manifest) if legacy_enabled else selection.enabled(root, manifest)
                if not isinstance(enabled, bool):
                    continue
            if legacy_enabled and not enabled:
                continue
            manifests.append(replace(manifest, enable=enabled))
            if BrowserBridge.splash_declaration(SimpleNamespace(ui=raw.get("ui"))) is not None:
                providers.add((manifest.package_id, manifest.version))
        except (ExtensionFailure, FileNotFoundError, ValueError):
            continue
    if not providers:
        return False
    plan = webui_startup_plan(manifests, get_runtime_version())
    return any((item.package_id, item.version) in providers for item in plan.ordered)


def webui_splash_candidates(root: Path) -> bool | None:
    """Prefer the committed index. Before desktop publication only hint at installed candidates."""
    try:
        try:
            current = read_webui_startup(root)
        except FileNotFoundError:
            current = {}
        index_url = current.get("indexUrl")
        if index_url:
            index = Path(index_url.removeprefix("/webui/"))
            packages = read_publication_entries(root.resolve() / "webui", index)
            return any(view.get("splash") for package in packages for view in package["views"])
        from jiuwenswarm.common.config import get_config_without_symphony

        install_dir = resolve_install_dir(get_config_without_symphony())
        return _installed_splash_candidate(install_dir)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def webui_deployment_path() -> str:
    """Return the configured public path for the WebUI site."""
    path = os.getenv("JIUWENSWARM_WEBUI_BASE_PATH", "").rstrip("/")
    if not _DEPLOYMENT_PATH.fullmatch(path):
        raise ValueError("Invalid WebUI deployment base path")
    return path


def public_webui_startup(value: dict, deployment_path: str) -> dict:
    """Project on-disk release URLs into the configured public site path."""
    if not deployment_path:
        return value
    result = {**value, "deploymentPath": deployment_path}
    if value.get("indexUrl") is not None:
        result["indexUrl"] = deployment_path + value["indexUrl"]
    return result


def _startup_identities(root: Path, value: dict, deployment_path: str) -> list[dict]:
    """Expose only static display fields from the release referenced by this HTML."""
    index_url = value["indexUrl"]
    if not value.get("staticAppearance") or not is_release_index(index_url):
        return []
    index = Path(index_url.removeprefix("/webui/"))
    packages = read_publication_entries(root.resolve() / "webui", index)
    identities = []
    for package in packages:
        identity = package.get("appearance", {}).get("identity")
        if not identity:
            continue
        base = f'{deployment_path}{index_url.removesuffix("index.json")}packages/'
        base += f'{package["id"]}/{quote(package["version"], safe="")}/'
        fields = {"name": identity["name"]} if "name" in identity else {}
        for key in ("logo", "sidebarLogo", "favicon"):
            if key in identity and _resource_hash(package, identity[key]):
                fields[key] = base + identity[key]
        if "splash" in identity and _resource_hash(package, identity["splash"].get("src", "")):
            media = identity["splash"]
            fields["splash"] = {**media, "src": base + media["src"]}
            if media.get("poster"):
                fields["splash"]["poster"] = base + media["poster"]
        if fields:
            order = next((v["order"] for v in package["views"] if v["slot"] == "application.appearance"), 0)
            identities.append({"id": package["id"], "order": order, "identity": fields})
    return identities


def webui_startup_for_html(
    root: Path, *, deployment_path: str = "",
    builtin_conflicts: tuple[dict[str, str], ...] = (),
) -> dict:
    """Provide the first-paint descriptor for both the static server and Vite."""
    try:
        value = read_webui_startup(root)
    except (OSError, ValueError):
        value = {}
    # A missing pointer on first startup is not an authoritative empty publication.
    if value.get("indexUrl"):
        if not builtin_conflicts and value.get("staticAppearance"):
            try:
                value["identities"] = _startup_identities(root, value, deployment_path)
            except (OSError, ValueError, TypeError, KeyError):
                # The page loader still owns release discovery and failure handling.
                pass
    else:
        # Pending publication still needs the site prefix for discovery.
        value = {}
    value = public_webui_startup(value, deployment_path)
    if builtin_conflicts:
        value = {"schemaVersion": 1, "indexUrl": None, **value, "builtin_conflicts": builtin_conflicts}
    return value


def inject_webui_startup(
    document: str, root: Path, locale: str = "zh", *, deployment_path: str = "",
    builtin_conflicts: tuple[dict[str, str], ...] = (),
) -> str:
    """Insert the same descriptor used by the browser Registry into the first HTML."""
    if _STARTUP_MARKER not in document:
        return document
    value = webui_startup_for_html(root, deployment_path=deployment_path, builtin_conflicts=builtin_conflicts)
    safe_json = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    script = f'<script id="{_STARTUP_ELEMENT}" type="application/json">{safe_json}</script>'
    return document.replace(_STARTUP_MARKER, script, 1)
