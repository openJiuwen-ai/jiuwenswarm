"""Exercise the product packager with a brand supplied by an installable WebUI ZIP."""

import hashlib
import json
import shutil
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.desktop_release import prepare_release


ROOT = Path(__file__).resolve().parents[2]
SPLASH = b'<svg xmlns="http://www.w3.org/2000/svg"/>'


def _release(extensions: Path) -> tuple[dict, Path]:
    package_id, version = "example.brand", "1.2.3"
    archive = extensions / "plugins" / package_id / version / "packages" / f"{package_id}-{version}.zip"
    archive.parent.mkdir(parents=True)
    with ZipFile(archive, "w") as package:
        package.writestr("manifest.json", json.dumps({
            "schemaVersion": 1,
            "package_type": "extension",
            "package": {"id": package_id, "version": version, "domain": "webui"},
            "frontend": {"entry": "assets/index.js", "entryGate": "account"},
            "brand": {
                "title": {"en": "Example", "zh": "示例"},
                "splashLabel": {"en": "Starting", "zh": "启动中"},
                "logo": "assets/logo.svg", "splash": "assets/startup.svg", "splashLayout": "viewport",
                "appIcon": {"macos": "assets/app.icns", "windows": "assets/app.ico"},
            },
        }))
        package.writestr("assets/index.js", "export function register() {}")
        package.writestr("assets/logo.svg", SPLASH)
        package.writestr("assets/startup.svg", SPLASH)
        for name in ("app.icns", "app.ico"):
            package.writestr(f"assets/{name}", f"test file {name}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return {"brand": {"id": package_id, "version": version, "sha256": digest}}, archive


def test_product_uses_only_native_launch_assets_from_a_login_plugin(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    release, archive = _release(tmp_path / "extensions")
    metadata = prepare_release(release, tmp_path / "extensions", tmp_path / "build")
    assert metadata["name"] == "示例"
    assert Path(metadata["macosIcon"]).read_bytes() == b"test file app.icns"
    assert Path(metadata["windowsIcon"]).read_bytes() == b"test file app.ico"
    assert Path(metadata["archives"][0]).read_bytes() == archive.read_bytes()
    launch = Path(metadata["launchDirectory"])
    assert {item.name for item in launch.iterdir()} == {"brand.json", "splash.svg"}
    (launch / "extra.js").write_text("export {}", encoding="utf-8")
    resources = tmp_path / "resources"
    app = resources / "app"
    app.mkdir(parents=True)
    subprocess.run(
        ["node", str(ROOT / "scripts/copy-desktop-brand.cjs"), str(launch), str(app / "webui-launch")],
        check=True,
    )
    assert {p.relative_to(resources).as_posix() for p in resources.rglob("*") if p.is_file()} == {
        "app/webui-launch/brand.json", "app/webui-launch/splash.svg",
    }
    descriptor = json.loads((app / "webui-launch/brand.json").read_text(encoding="utf-8"))
    assert descriptor == {
        "title": {"en": "Example", "zh": "示例"}, "splashLabel": {"en": "Starting", "zh": "启动中"},
        "splashLayout": "viewport", "splash": "splash.svg",
    }
    assert (app / "webui-launch/splash.svg").read_bytes() == SPLASH
    assert not (workspace / "extension_pkgs").exists()


def test_plain_release_uses_platform_defaults_without_launch_assets(tmp_path):
    metadata = prepare_release({}, tmp_path, tmp_path / "brand")
    assert metadata["name"] == "WorkSwarm"
    assert "launchDirectory" not in metadata
    assert "installationId" not in metadata
    assert metadata["archives"] == []
    assert not (tmp_path / "brand").exists()


def test_product_rejects_a_modified_brand_zip_before_staging(tmp_path):
    release, archive = _release(tmp_path)
    with ZipFile(archive, "a") as package:
        package.writestr("assets/other.js", "export {}")
    with pytest.raises(ValueError, match="Unexpected SHA-256"):
        prepare_release(release, tmp_path, tmp_path / "brand")
    assert not (tmp_path / "brand").exists()


def test_bundled_product_owns_only_its_desktop_publication(tmp_path, monkeypatch):
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace = tmp_path / "workspace"
    extensions = tmp_path / "extensions"
    release, _ = _release(extensions)
    release.update(builtin=True, installationId="com.example.workbench")
    metadata = prepare_release(release, extensions, tmp_path / "build")
    assert metadata["archives"] == []
    launch = tmp_path / "resources/app/webui-launch"
    launch.parent.mkdir(parents=True)
    subprocess.run(
        ["node", str(ROOT / "scripts/copy-desktop-brand.cjs"), metadata["launchDirectory"], str(launch)],
        check=True,
    )
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(workspace / "extension_pkgs"))
    monkeypatch.setenv("JIUWENSWARM_ELECTRON", "1")
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "test-session")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    stock = str(tmp_path / "plain/backend/workswarm")
    monkeypatch.setattr(sys, "executable", stock)
    ordinary = WebUIPackageManager(workspace)
    ordinary.publish_managed({}, commit=lambda: None)
    original = (ordinary.publication / "current.json").read_bytes()
    monkeypatch.setattr(sys, "executable", str(tmp_path / "resources/backend/workswarm"))
    manager = WebUIPackageManager(workspace)
    assert manager.publication != ordinary.publication
    manager.publish_managed({}, commit=lambda: None)
    startup = webui_startup.read_webui_startup(workspace)
    assert startup["requiredEntry"]["packageId"] == startup["brandPackage"] == "example.brand"
    assert webui_startup.published_resource(workspace, startup["brand"]["splash"])[0] == SPLASH
    assert not (workspace / "extension_pkgs").exists()
    assert (ordinary.publication / "current.json").read_bytes() == original

    # A user-installed entry must not replace the product's gate or disappear from the stock release.
    user = workspace / "extension_pkgs/other.entry/1.2.3"
    shutil.copytree(launch / "product", user)
    manifest = json.loads((user / "manifest.json").read_text())
    manifest["package"]["id"] = "other.entry"
    (user / "manifest.json").write_text(json.dumps(manifest))
    manager.publish_managed({"other.entry": user}, commit=lambda: None)
    updated = webui_startup.read_webui_startup(workspace)
    assert updated["requiredEntry"] == startup["requiredEntry"]
    index = json.loads(webui_startup.published_resource(workspace, updated["indexUrl"])[0])
    assert {entry["id"] for entry in index["packages"]} == {"other.entry", "example.brand"}
    (launch / "product/assets/startup.svg").write_bytes(b"unexpected")
    assert webui_startup.published_resource(workspace, startup["brand"]["splash"]) is None
    manager.publish_managed({"other.entry": user}, commit=lambda: None)
    assert webui_startup.read_webui_startup(workspace)["requiredEntry"] != startup["requiredEntry"]
    assert webui_startup.published_resource(workspace, startup["brand"]["splash"]) is None
    monkeypatch.setattr(sys, "executable", stock)
    assert webui_startup.published_resource(workspace, updated["indexUrl"]) is None
    assert (ordinary.publication / "current.json").read_bytes() == original
    ordinary.publish_managed({"other.entry": user}, commit=lambda: None)
    assert webui_startup.read_webui_startup(workspace)["requiredEntry"]["packageId"] == "other.entry"


@pytest.mark.parametrize("invalid", [
    {"builtin": True},
    {"builtin": "false"},
    {"builtin": True, "brand": {}},
    {"builtin": True, "brand": {}, "installationId": ""},
])
def test_builtin_requires_explicit_product(tmp_path, invalid):
    with pytest.raises(ValueError, match="installation identity"):
        prepare_release(invalid, tmp_path, tmp_path / "build")
