# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebUI package publication and the startup descriptor consumed by the browser."""

import json
from importlib.resources import files
from pathlib import Path

import pytest

from jiuwenswarm.channels.web.webui_startup import inject_webui_startup, published_resource, read_webui_startup
from jiuwenswarm.extensions_v2.management import webui_package_manager
from jiuwenswarm.extensions_v2.management.webui_package_manager import (
    WebUIPackageError,
    WebUIPackageManager,
    published_package,
)


CATALOG = json.loads(
    files("jiuwenswarm").joinpath("resources", "extensions_v2", "webui", "slots.json").read_text(encoding="utf-8")
)
PACKAGE_ID = "example.browser-slots"


def contribution(slot: str, scope: str) -> dict:
    item = {"type": "web.slot.contribution", "id": f"{slot}.{scope}", "slot": slot}
    if slot == "application.appearance":
        if scope != "application":
            item["scope"] = scope
        return item
    item["scope"] = scope
    item["renderer"] = {"kind": "webui-tree"}
    if slot == "application.settings":
        item["location"] = {"menu": "general", "section": "main"}
    if slot == "application.splash":
        item["splash"] = {"skippable": True, "maxDurationMs": 2000}
    return item


def write_package(root: Path, items: list[dict]) -> dict:
    assets = root / "assets"
    assets.mkdir(parents=True)
    (assets / "main.mjs").write_text("export function register() {}", encoding="utf-8")
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": PACKAGE_ID, "version": "1.0.0", "domain": "webui"},
        "frontend": {"entry": "assets/main.mjs"}, "ui": {"apiVersion": 1, "items": items},
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


@pytest.mark.parametrize(("runtime_version", "requirement", "compatible"), [
    ("0.2.10rc1", ">=0.2.10", False),
    ("0.2.10", ">=0.2.10", True),
    ("0.2.10.post1", ">0.2.10", True),
])
def test_publication_checks_full_runtime_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime_version: str, requirement: str, compatible: bool,
) -> None:
    monkeypatch.setattr(webui_package_manager, "get_runtime_version", lambda: runtime_version)
    source = tmp_path / "package"
    manifest = write_package(source, [])
    manifest["requires"] = {"host": requirement}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    publisher = WebUIPackageManager(tmp_path / "workspace")

    if compatible:
        publisher.publish_managed({PACKAGE_ID: source}, commit=lambda: None)
        assert published_package(publisher.publication, PACKAGE_ID, "1.0.0") is not None
    else:
        with pytest.raises(WebUIPackageError, match="requires.host"):
            publisher.publish_managed({PACKAGE_ID: source}, commit=lambda: None)
        assert not (publisher.publication / "current.json").exists()


def test_published_views_and_settings_cover_the_browser_slot_contexts(tmp_path: Path) -> None:
    contexts = {(row["id"], scope) for row in CATALOG for scope in row["scopes"]}
    source = tmp_path / "package"
    write_package(source, [contribution(slot, scope) for slot, scope in sorted(contexts)])
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.10")

    publisher.publish_managed({PACKAGE_ID: source}, commit=lambda: None)

    package = published_package(publisher.publication, PACKAGE_ID, "1.0.0")
    assert package is not None
    actual = {(view["slot"], view["scope"]) for view in package["views"]}
    actual.update(("application.settings", item["scope"]) for item in package["settings"])
    assert actual == contexts
    splash = next(view for view in package["views"] if view["slot"] == "application.splash")
    assert splash["splash"] == {"skippable": True, "maxDurationMs": 2000}


@pytest.mark.parametrize(("slot", "scope"), [
    (row["id"], scope) for row in CATALOG for scope in ("application", "session", "draft") if scope not in row["scopes"]
])
def test_publication_rejects_an_unsupported_browser_slot_context(tmp_path: Path, slot: str, scope: str) -> None:
    source = tmp_path / "package"
    write_package(source, [contribution(slot, scope)])
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.10")

    with pytest.raises(ValueError):
        publisher.publish_managed({PACKAGE_ID: source}, commit=lambda: None)
    assert not (publisher.publication / "current.json").exists()


def test_static_package_and_startup_declarations(tmp_path: Path) -> None:
    root = tmp_path / "package"
    document = write_package(root, [])
    del document["frontend"]
    (root / "assets/main.mjs").unlink()
    (root / "assets/start.html").write_text("<main>Ready</main>", encoding="utf-8")
    document["appearance"] = {"identity": {"name": "Example", "splash": {"kind": "html", "src": "assets/start.html"}}}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    publisher = WebUIPackageManager(tmp_path / "workspace")
    publisher.publish_managed({PACKAGE_ID: root}, commit=lambda: None)
    item = published_package(publisher.publication, PACKAGE_ID, "1.0.0")
    assert "entry" not in item and item["appearance"] == document["appearance"]
    assert read_webui_startup(tmp_path / "workspace")["staticAppearance"]
    document["ui"]["items"] = [
        dict(contribution("application.entry", "application"), entryMode="beforeWorkspace"),
        dict(contribution("application.splash", "application"),
             startup=[{"id": "test", "src": "assets/start.html", "policy": "daily"}]),
    ]
    manifest.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(WebUIPackageError, match="interactive"):
        publisher.validate_source(root)
    (root / "assets/main.mjs").write_text("export function register() {}", encoding="utf-8")
    document["frontend"] = {"entry": "assets/main.mjs"}
    manifest.write_text(json.dumps(document), encoding="utf-8")
    publisher.publish_managed({PACKAGE_ID: root}, commit=lambda: None)
    assert read_webui_startup(tmp_path / "workspace")["beforeWorkspace"]
    current = published_package(publisher.publication, PACKAGE_ID, "1.0.0")
    assert current["views"][1]["startup"] == document["ui"]["items"][1]["startup"]
    document["ui"]["items"][1]["startup"][0]["src"] = "../other.html"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(WebUIPackageError, match="asset"):
        publisher.publish_managed({PACKAGE_ID: root}, commit=lambda: None)
    assert published_package(publisher.publication, PACKAGE_ID, "1.0.0") == current


def test_pending_publication_keeps_the_deployment_prefix_without_claiming_an_empty_release(tmp_path: Path) -> None:
    body = inject_webui_startup("<!-- workswarm-webui-startup -->", tmp_path, deployment_path="/swarm")
    assert json.loads(body.split(">", 1)[1].split("<", 1)[0]) == {"deploymentPath": "/swarm"}


def test_static_identity_locale_and_initial_html(tmp_path: Path) -> None:
    root = tmp_path / "package"
    document = write_package(root, [])
    del document["frontend"]
    (root / "assets/logo.svg").write_bytes(b"<svg/>")
    (root / "assets/logo.icns").write_bytes(b"icns")
    identity = {
        "name": {"zh": "冷启动", "en": "Cold start"},
        "logo": "assets/logo.svg", "appIcon": {"macos": "assets/logo.icns"},
        "splash": {"kind": "image", "src": "assets/logo.svg"},
    }
    document["appearance"] = {"identity": identity}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    workspace = tmp_path / "web"
    publisher = WebUIPackageManager(workspace)
    publisher.publish_managed({PACKAGE_ID: root}, commit=lambda: None)
    body = inject_webui_startup("<!-- workswarm-webui-startup -->", workspace, deployment_path="/demo")
    data = json.loads(body.split(">", 1)[1].split("<", 1)[0])
    first = data["identities"][0]["identity"]
    assert first["name"] == identity["name"]
    assert first["splash"]["src"] == data["indexUrl"].replace("index.json", f"packages/{PACKAGE_ID}/1.0.0/assets/logo.svg")
    assert "appIcon" not in first
    publisher.publish_managed({}, commit=lambda: None)
    assert "Cold start" not in inject_webui_startup("<!-- workswarm-webui-startup -->", workspace)
    for invalid in [{"name": {"zh": "不完整"}}, {"appIcon": {"mac": "assets/logo.icns"}}]:
        document["appearance"] = {"identity": invalid}
        manifest.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(WebUIPackageError):
            publisher.validate_source(root)


@pytest.mark.parametrize("invalid", [
    {"colors": {"surface": "translucent", "surfaceOpacity": 7}},
    {"colors": {"surfaces": {"sidebar": {"backgroundImage": "url(assets/unknown.png)"}}}},
    {"colors": {"surfaces": {"sidebar": {"backgroundImage": "linear-gradient(red, url(assets/icon.png))"}}}},
    {"welcome": {"unknown": "not supported"}},
    {"replyAvatar": {"default": "assets/missing.png"}},
    {"subagentAvatar": {"generating": "assets/icon.png"}},
    {"mascot": {"src": "assets/icon.png", "playOn": "hover"}},
    {"mascot": {"src": "assets/icon.png", "hoverSrc": "assets/icon.png", "hoverMs": True}},
    {"mascot": {"src": "assets/icon.png", "hoverSrc": "assets/icon.png", "hoverMs": 500, "playOn": None}},
    {"teamMemberAvatars": [{"memberId": "duplicate", "default": "assets/icon.png"}] * 2},
])
def test_invalid_static_appearance_is_rejected_before_publication(tmp_path: Path, invalid: dict) -> None:
    package = tmp_path / "source"
    document = write_package(package, [contribution("application.entry", "application")])
    (package / "assets/icon.png").write_bytes(b"fixture")
    document["appearance"] = invalid
    (package / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(WebUIPackageError):
        WebUIPackageManager.validate_source(package)


@pytest.mark.parametrize("directory", ["extension_pkgs", "builtin_extension_pkgs"])
def test_desktop_uses_managed_roots_without_copying_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: str,
) -> None:
    monkeypatch.setattr(webui_package_manager, "desktop_publication_session", lambda: "launch")
    monkeypatch.setattr(webui_package_manager, "resolve_install_dir", lambda: tmp_path / "extension_pkgs")
    root = tmp_path / directory / PACKAGE_ID / "1.0.0"
    write_package(root, [contribution("application.appearance", "application")])
    publisher = WebUIPackageManager(tmp_path)
    publisher.publish_managed({PACKAGE_ID: root}, commit=lambda: None)
    current = json.loads((publisher.publication / "current.json").read_text(encoding="utf-8"))
    assert current["_desktopRoots"] == {PACKAGE_ID: root.relative_to(tmp_path).as_posix()}
    assert not (publisher.publication / "desktop-assets").exists()


@pytest.mark.parametrize("location", ["plugins-custom", "extension_pkgs/nested", "external"])
def test_desktop_projects_configured_install_assets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str) -> None:
    from jiuwenswarm.common import config, paths
    from jiuwenswarm.dotenv_early import ELECTRON_ENV_FLAG

    workspace = tmp_path / "workspace"
    root = workspace / location if location != "external" else tmp_path / location
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    monkeypatch.setattr(paths, "_workspace_base_dir", None)
    monkeypatch.setenv(ELECTRON_ENV_FLAG, "1")
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "qa")
    if location == "external":
        monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(root))
    settings = {} if location == "external" else {"extensions": {"install_dir": location}}
    monkeypatch.setattr(config, "get_config_without_symphony", lambda: settings)
    publisher = WebUIPackageManager(workspace)
    package = root / PACKAGE_ID / "1.0.0"
    manifest = write_package(package, [contribution("application.settings", "application")])
    publisher.publish_managed({PACKAGE_ID: package}, commit=lambda: None)
    settings_only = json.loads((publisher.publication / "current.json").read_text())
    assert PACKAGE_ID not in settings_only["_desktopRoots"]
    assert not (publisher.publication / "desktop-assets").exists()
    manifest["appearance"] = {"identity": {"name": {"zh": "示例", "en": "Example"}}}
    (package / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    publisher.publish_managed({PACKAGE_ID: package}, commit=lambda: None)
    assert not (publisher.publication / "desktop-assets").exists()
    manifest["appearance"]["identity"]["splash"] = {"kind": "html", "src": "assets/wait.html"}
    (package / "assets/wait.html").write_text('<script src="main.mjs"></script>', encoding="utf-8")
    (package / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    publisher.publish_managed({PACKAGE_ID: package}, commit=lambda: None)
    current = json.loads((publisher.publication / "current.json").read_text())
    relative = current["_desktopRoots"][PACKAGE_ID]
    assert relative.startswith("webui/desktop-assets/")
    assert str(root) not in json.dumps(current)
    assert "_desktopRoots" not in read_webui_startup(workspace)
    projection = workspace / relative
    assert (projection / "assets/main.mjs").read_bytes() == (package / "assets/main.mjs").read_bytes()
    publisher.publish_managed({}, commit=lambda: None)
    assert not projection.exists()


def test_desktop_projection_rolls_back_only_new_assets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.dotenv_early import ELECTRON_ENV_FLAG

    install = tmp_path / "managed"
    monkeypatch.setattr(webui_package_manager, "resolve_install_dir", lambda: install)
    monkeypatch.setenv(ELECTRON_ENV_FLAG, "1")
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "test")
    publisher = WebUIPackageManager(tmp_path / "workspace")
    roots = {}
    for name in ("existing", "alpha", "beta"):
        root = install / name / "1.0.0"
        manifest = write_package(root, [contribution("application.appearance", "application")])
        manifest["package"]["id"] = name
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        roots[name] = root
    publisher.publish_managed({"existing": roots["existing"]}, commit=lambda: None)
    directory = publisher.publication / "desktop-assets"
    sibling = directory / ("a" * 32)
    sibling.mkdir()
    before = set(directory.iterdir())
    pointer = publisher.publication / "current.json"
    baseline = pointer.read_bytes()
    prepared = {name: webui_package_manager.prepare_webui_package(path) for name, path in roots.items()}

    def fail() -> None:
        raise OSError("controlled commit failure")

    for _ in range(2):
        resource = roots["beta"] / "assets/main.mjs"
        contents = resource.read_bytes()
        resource.write_bytes(b"changed")
        with pytest.raises(WebUIPackageError, match="changed"):
            publisher.publish_prepared(prepared, commit=lambda: None)
        resource.write_bytes(contents)
        assert set(directory.iterdir()) == before
        with monkeypatch.context() as scoped:
            scoped.setattr(publisher, "_write_current", lambda _: fail())
            with pytest.raises(OSError, match="controlled"):
                publisher.publish_prepared(prepared, commit=lambda: None)
        assert set(directory.iterdir()) == before
        with pytest.raises(OSError, match="controlled"):
            publisher.publish_prepared(prepared, commit=fail)
        assert set(directory.iterdir()) == before
        assert pointer.read_bytes() == baseline

    publisher.publish_prepared(prepared, commit=lambda: None)
    assert len(set(directory.iterdir()) - before) == 2
    assert sibling.is_dir()
