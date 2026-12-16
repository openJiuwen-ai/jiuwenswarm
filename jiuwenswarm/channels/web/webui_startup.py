# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read WebUI publication manifests and serve authorized package resources."""

import hashlib
import json
import mimetypes
import os
import re
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from html import escape
from pathlib import Path
from threading import Event
from urllib.parse import unquote

from filelock import FileLock

from jiuwenswarm.common.extension_config import resolve_install_dir
from jiuwenswarm.dotenv_early import ELECTRON_ENV_FLAG
from jiuwenswarm.extensions_v2.webui.entry_windows import valid_entry_windows

_STARTUP_ELEMENT = "workswarm-webui-startup"
_STARTUP_MARKER = "<!-- workswarm-webui-startup -->"
_INDEX = re.compile(r"/webui/releases/[a-f0-9]{64}/index\.json")
_DEPLOYMENT_PATH = re.compile(r"(?:/(?!\.{1,2}(?:/|$))[a-zA-Z0-9._~-]+)*")
_ASSET = re.compile(r"/webui/releases/([a-f0-9]{64})/(index\.json|packages/[a-zA-Z0-9._-]+/"
                    r"[a-zA-Z0-9.+-]+/assets/[a-zA-Z0-9./_-]+)")
_OVERLAY = re.compile(r"<!-- workswarm-startup-begin -->.*?<!-- workswarm-startup-end -->", re.S)


def _valid_url(value: object, index: str) -> bool:
    return (isinstance(value, str) and value.startswith(index.removesuffix("index.json"))
            and resolve_release_path(value) is not None)



def resolve_release_path(url: str) -> Path | None:
    """Match a published resource, rejecting decoded traversal and internal paths."""
    matched = _ASSET.fullmatch(unquote(url))
    if not matched or any(part in ("", ".", "..") or part.startswith(".") for part in matched[2].split("/")):
        return None
    return Path("releases", matched[1], *matched[2].split("/"))


def is_release_index(url: str) -> bool:
    """Distinguish immutable indexes from resources that require reauthorization."""
    return _INDEX.fullmatch(unquote(url)) is not None


def desktop_product_root() -> Path | None:
    """Use the product shipped beside this frozen Electron backend, never the user's install store."""
    if os.environ.get(ELECTRON_ENV_FLAG) != "1" or not getattr(sys, "frozen", False):
        return None
    root = Path(sys.executable).resolve().parent.parent / "app/webui-launch/product"
    return root if root.is_dir() else None


def webui_publication_dir(workspace: Path) -> Path:
    """A desktop product must not publish its login entry to a stock client using the same workspace."""
    product = desktop_product_root()
    if product is None:
        return workspace.resolve() / "webui"
    identity = json.loads(_read_scoped_file(product, Path("manifest.json")))["package"]["id"]
    if not isinstance(identity, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", identity):
        raise ValueError("Invalid desktop product identity")
    return workspace.resolve() / "webui-products" / identity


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
    if "entryWindows" in value and (not value.get("requiredEntry") or not valid_entry_windows(value["entryWindows"])):
        raise ValueError("Invalid published WebUI entry window declaration")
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


def _read_package_asset(publication: Path, relative: Path) -> bytes | None:
    index = Path(*relative.parts[:2], "index.json")
    package_id, version = relative.parts[3:5]
    resource = Path(*relative.parts[5:])
    key = resource.as_posix()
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
        product = desktop_product_root()
        if product is not None and current.get("brandPackage") == package_id:
            data = _read_scoped_file(product, resource)
        else:
            data = _read_scoped_file(resolve_install_dir(), Path(package_id, version) / resource)
        return data if hashlib.sha256(data).hexdigest() == digest else None


def published_resource(root: Path, url: str) -> tuple[bytes, str] | None:
    """Read an index or the verified bytes of an enabled installation resource."""
    relative = resolve_release_path(url)
    if relative is None:
        return None
    publication = webui_publication_dir(root)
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


def _startup_html(data: dict, locale: str) -> str:
    image = escape(data["splash"], quote=True)
    label = escape(data["splashLabel"][locale])
    if data.get("splashLayout") == "viewport":
        return (
            '<div id="workswarm-neutral" data-customer-brand="true" class="webui-splash-viewport" '
            f'data-testid="web-extensions-first-paint" role="status" lang="{locale}"><picture>'
            f'<source media="(prefers-reduced-motion: reduce)" srcset="{image}#{locale}-reduced-motion">'
            f'<img src="{image}#{locale}" alt="{label}"></picture></div>'
        )
    title = escape(data["title"][locale])
    return (
        '<div id="workswarm-neutral" data-customer-brand="true" data-testid="web-extensions-first-paint" role="status">'
        f'<img src="{image}" alt=""><strong>{title}</strong><span>{label}</span></div>'
    )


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
    publication = webui_publication_dir(root)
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

    pointer = webui_publication_dir(root) / "current.json"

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
    """Read only manifests. Core and the publisher validate assets and dependencies at activation."""
    from types import SimpleNamespace

    from agent_gateway.extensions_v2.webui.bridge import BrowserBridge
    from openjiuwen.core.extension import ExtensionFailure, PackageManager
    from openjiuwen.core.extension.manifest import parse_manifest_mapping

    from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI, WebUIStartupCandidates
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState

    choices = WebUIStartupCandidates(ExtensionInstallState.for_install_dir(install_dir).packages())
    for root in PackageManager(install_dir).list_installed():
        if root.parent.parent != install_dir:
            continue
        try:
            raw = json.loads(_read_scoped_file(install_dir, root.relative_to(install_dir) / "manifest.json"))
            package = raw.get("package") if isinstance(raw, dict) else None
            if not isinstance(package, dict) or package.get("domain") != DOMAIN_WEBUI or raw.get("extensions"):
                continue
            manifest = parse_manifest_mapping(raw, root, require_domain=True)
            if root != install_dir / manifest.package_id / manifest.version or not choices.eligible(manifest):
                continue
            if BrowserBridge.splash_declaration(SimpleNamespace(ui=raw.get("ui"))) is not None:
                return True
        except (ExtensionFailure, ValueError):
            continue
    return False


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
            packages = read_publication_entries(webui_publication_dir(root), index)
            return any(view.get("splash") for package in packages for view in package["views"])
        install_dir = resolve_install_dir()
        if not install_dir.is_dir():
            return False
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
    if value.get("brand") is not None:
        brand = dict(value["brand"])
        for key in ("logo", "splash"):
            brand[key] = deployment_path + brand[key]
        if "appIcon" in brand:
            brand["appIcon"] = {key: deployment_path + url for key, url in brand["appIcon"].items()}
        if "sourceAppearance" in brand:
            brand["sourceAppearance"] = [
                {**item, "icon": deployment_path + item["icon"]} for item in brand["sourceAppearance"]
            ]
        result["brand"] = brand
    return result


def inject_webui_startup(
    document: str, root: Path, locale: str = "zh", *, deployment_path: str = "",
) -> str:
    """Insert the same descriptor used by the browser Registry into the first HTML."""
    if _STARTUP_MARKER not in document:
        return document
    try:
        value = read_webui_startup(root)
    except (OSError, ValueError):
        value = {}
    brand = value.get("brand")
    if brand is not None:
        try:
            if not isinstance(brand, dict) or not all(_valid_url(brand[key], value["indexUrl"])
                                                     for key in ("logo", "splash")):
                raise ValueError("Invalid brand")
        except (AttributeError, KeyError, TypeError, ValueError):
            brand = None
            value = {}
    if brand is not None:
        try:
            if locale not in {"zh", "en"}:
                locale = "zh"
            overlay = _startup_html({**brand, "splash": deployment_path + brand["splash"]}, locale)
            title = escape(brand["title"][locale])
            document = _OVERLAY.sub(lambda _: overlay, document, count=1)
            document = re.sub(r"<title>[^<]*</title>", lambda _: f"<title>{title}</title>", document, count=1)
        except (AttributeError, KeyError, TypeError, ValueError):
            if "brand" in value:
                value = {}
    # A missing pointer on first startup is not an authoritative empty publication.
    if value.get("indexUrl"):
        value = public_webui_startup(value, deployment_path)
    else:
        value = {}
    safe_json = json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    script = f'<script id="{_STARTUP_ELEMENT}" type="application/json">{safe_json}</script>'
    return document.replace(_STARTUP_MARKER, script, 1)
