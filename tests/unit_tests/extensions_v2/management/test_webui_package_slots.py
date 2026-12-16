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
