"""Stage the approved desktop release for either packager."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import tempfile
from pathlib import Path

from openjiuwen.core.extension.package_manager import PackageManager

from jiuwenswarm.extensions_v2.management.webui_package_manager import read_webui_package
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI
from scripts.build_config import PROJECT_ROOT, load_build_config


def prepare_release(release: dict, extensions: Path, output: Path) -> dict:
    """Stage the native brand and optionally its complete WebUI product."""
    if not isinstance(release, dict) or release.keys() - {"brand", "installationId", "builtin"}:
        raise ValueError("Unexpected desktop release field")
    builtin = release.get("builtin", False)
    if not isinstance(builtin, bool) or (builtin and not {"installationId", "brand"} <= release.keys()):
        raise ValueError("A built-in product requires a brand and installation identity")
    if builtin and (
        not isinstance(release["installationId"], str)
        or len(release["installationId"]) > 127
        or not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*", release["installationId"])
    ):
        raise ValueError("Invalid desktop product installation identity")
    config = load_build_config()
    icons = PROJECT_ROOT / "jiuwenswarm/channels/web/frontend/public"
    metadata = {
        "name": config.display_name,
        "version": config.version,
        "macosIcon": str(icons / "logo.icns"),
        "windowsIcon": str(icons / "logo.ico"),
        "archives": [],
    }
    if "installationId" in release:
        metadata["installationId"] = release["installationId"]
    if "brand" not in release:
        return metadata

    source = release["brand"]
    if not isinstance(source, dict) or set(source) != {"id", "version", "sha256"}:
        raise ValueError("A desktop brand must specify its id, version and sha256")
    package_id, version = source["id"], source["version"]
    if not all(isinstance(value, str) and value for value in source.values()):
        raise ValueError("A desktop brand must have nonempty identifiers and digest")
    filename = f"{package_id}-{version}.zip"
    plugins = (extensions / "plugins").resolve()
    archive = (plugins / package_id / version / "packages" / filename).resolve()
    if not archive.is_relative_to(plugins) or Path(filename).name != filename:
        raise ValueError("Invalid desktop brand package path")
    if output.exists():
        raise ValueError("Desktop brand output must be a new directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "brand"
        launch = stage / "webui-launch"
        launch.mkdir(parents=True)
        approved = stage / filename
        shutil.copyfile(archive, approved)
        with approved.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != source["sha256"]:
                raise ValueError(f"Unexpected SHA-256 for {archive}")
        with PackageManager(stage, domain=DOMAIN_WEBUI).open_source(approved) as opened:
            package = read_webui_package(opened.root)
            brand = package.brand
            if (package.manifest.package_id, package.manifest.version) != (package_id, version) or not brand:
                raise ValueError("The selected ZIP must contain the specified WebUI brand")
            if builtin:
                if package.manifest.requires_packages or not package.manifest.enable:
                    raise ValueError("The built-in WebUI product must be enabled and self-contained")
                product = launch / "product"
                product.mkdir()
                shutil.copyfile(opened.root / "manifest.json", product / "manifest.json")
                for resource in package.resources:
                    target = product / resource
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(opened.root / resource, target)
            app_icons = brand.get("appIcon", {})
            if not {"macos", "windows"} <= app_icons.keys():
                raise ValueError("Desktop brands require both macOS and Windows app icons")
            shutil.copyfile(opened.root / app_icons["macos"], stage / "app.icns")
            shutil.copyfile(opened.root / app_icons["windows"], stage / "app.ico")
            splash = opened.root / brand["splash"]
            splash_name = "splash" + splash.suffix.lower()
            shutil.copyfile(splash, launch / splash_name)
            descriptor = {key: brand[key] for key in ("title", "splashLabel", "splashLayout") if key in brand}
            descriptor["splash"] = splash_name
            (launch / "brand.json").write_text(json.dumps(descriptor, ensure_ascii=False), encoding="utf-8")
        stage.rename(output)
    metadata.update(
        name=brand["title"]["zh"],
        macosIcon=str(output / "app.icns"),
        windowsIcon=str(output / "app.ico"),
        launchDirectory=str(output / "webui-launch"),
        archives=[] if builtin else [str(output / filename)],
    )
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extensions", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--release", type=Path, required=True, help="Desktop release manifest.")
    parser.add_argument("--emit-shell", action="store_true")
    args = parser.parse_args()

    release = json.loads(args.release.read_text(encoding="utf-8"))
    metadata = prepare_release(release, args.extensions.resolve(), args.output.resolve())
    if args.emit_shell:
        installation_id = (
            metadata["installationId"] if "installationId" in metadata else load_build_config().bundle_identifier
        )
        print(f"app_name={shlex.quote(metadata['name'])}")
        print(f"installation_id={shlex.quote(installation_id)}")
        print(f"macos_icon={shlex.quote(metadata['macosIcon'])}")
        print(f"launch_dir={shlex.quote(metadata.get('launchDirectory', ''))}")
        print("archives=(" + " ".join(shlex.quote(archive) for archive in metadata["archives"]) + ")")
    else:
        print(json.dumps(metadata))


if __name__ == "__main__":
    main()
