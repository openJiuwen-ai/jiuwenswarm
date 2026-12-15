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


CATALOG = json.loads(files("jiuwenswarm").joinpath("resources", "webui", "slots.json").read_text(encoding="utf-8"))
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


WINDOW_SIZE = {"width": 800, "height": 666, "minWidth": 640, "minHeight": 560}
SIGN_IN = {**WINDOW_SIZE, "frame": True, "controls": ["close", "minimize"]}


def test_entry_window_change_reactivates_the_installed_login(tmp_path):
    source = tmp_path / "package"
    manifest = write_package(source, [])
    publisher = WebUIPackageManager(tmp_path)
    activations = []
    for windows in ({"sign-in": SIGN_IN}, {"sign-in": {**SIGN_IN, "controls": ["close"]}}):
        manifest["frontend"].update({"entryGate": "account", "entryWindows": windows})
        (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        publisher.publish_managed({PACKAGE_ID: source}, commit=lambda: None)
        startup = read_webui_startup(tmp_path)
        index = json.loads((tmp_path / startup["indexUrl"].lstrip("/")).read_bytes())
        assert index["entryWindows"] == startup["entryWindows"] == windows
        activations.append(startup["requiredEntry"]["activation"])
    assert activations[0] != activations[1]


@pytest.mark.parametrize("windows", [
    {}, {"workspace": SIGN_IN}, {"compact": WINDOW_SIZE, "standard": WINDOW_SIZE},
    {"sign-in": {**SIGN_IN, "controls": ["minimize", "minimize"]}},
    {"sign-in": {**SIGN_IN, "frame": 1}},
    {"sign-in": {**SIGN_IN, "minWidth": 801}},
])
def test_invalid_entry_windows_are_rejected_in_manifest_and_startup(tmp_path, windows):
    source = tmp_path / "package"
    manifest = write_package(source, [])
    manifest["frontend"].update({"entryGate": "account", "entryWindows": windows})
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    publisher = WebUIPackageManager(tmp_path)
    with pytest.raises(WebUIPackageError, match="entryWindows"):
        publisher.validate_source(source)

    publisher.publication.mkdir()
    (publisher.publication / "current.json").write_text(json.dumps({
        "schemaVersion": 1, "indexUrl": "/webui/releases/" + "a" * 64 + "/index.json",
        "requiredEntry": {"packageId": PACKAGE_ID, "id": "account"}, "entryWindows": windows,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="entry window declaration"):
        read_webui_startup(tmp_path)


def test_first_html_uses_the_installed_viewport_image(tmp_path, monkeypatch):
    install_dir = tmp_path / "install"
    monkeypatch.setattr("jiuwenswarm.channels.web.webui_startup.resolve_install_dir", lambda: install_dir)
    source = install_dir / PACKAGE_ID / "1.0.0"
    manifest = write_package(source, [])
    image = source / "assets/startup.svg"
    image.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    manifest["brand"] = {
        "title": {"zh": "工作台", "en": "Client & Co"},
        "splashLabel": {"zh": "正在启动", "en": "Launching"},
        "logo": "assets/startup.svg", "splash": "assets/startup.svg", "splashLayout": "viewport",
    }
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    WebUIPackageManager(tmp_path).publish_managed({PACKAGE_ID: source}, commit=lambda: None)
    startup = read_webui_startup(tmp_path)
    assert "requiredEntry" not in startup
    url = startup["brand"]["splash"]
    asset, mime_type = published_resource(tmp_path, url)
    assert mime_type == "image/svg+xml" and asset == image.read_bytes()
    document = ("<title>WorkSwarm</title><!-- workswarm-webui-startup -->"
                "<!-- workswarm-startup-begin -->Default splash<!-- workswarm-startup-end -->")
    html = inject_webui_startup(document, tmp_path, "en", deployment_path="/portal")
    assert "<title>Client &amp; Co</title>" in html
    assert f'src="/portal{url}#en" alt="Launching"' in html
    assert f'srcset="/portal{url}#en-reduced-motion"' in html
    assert f'"splash":"/portal{url}"' in html
    assert "Default splash" not in html


@pytest.mark.parametrize(("width", "valid"), [(800, True), (800.0, True), (800.5, False), (True, False)])
def test_entry_window_dimensions_match_the_native_json_contract(tmp_path: Path, width: int | float, valid: bool) -> None:
    source = tmp_path / "package"
    manifest = write_package(source, [])
    manifest["frontend"].update({
        "entryGate": "account",
        "entryWindows": {"sign-in": {**SIGN_IN, "width": width}},
    })
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    publisher = WebUIPackageManager(tmp_path)
    if valid:
        publisher.validate_source(source)
    else:
        with pytest.raises(WebUIPackageError, match="entryWindows"):
            publisher.validate_source(source)
