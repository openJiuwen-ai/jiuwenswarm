# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Build external Computer Use resources for desktop installers only."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys


RESOURCE_DESTINATION = Path("computer_use/_resources")


def bundle_data(project_root: Path) -> list[tuple[str, str]]:
    """Ship the external SDK's native runtime, without its build inputs."""
    if sys.platform not in ("darwin", "win32"):
        return []

    from computer_use.paths import repository_root
    from computer_use_native_tools.native import build_native

    root = repository_root()
    executable = build_native(root=root)
    backend_manifest = root / "backend.json"
    prebuilt_windows = sys.platform == "win32" and backend_manifest.is_file()
    stage = project_root / "build/computer-use/resources"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    macos_bundle: Path | None = None
    if sys.platform == "darwin":
        source = executable.parents[2]
        macos_bundle = stage / source.relative_to(root)
        macos_bundle.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, macos_bundle, symlinks=True)
    else:
        sources = [executable, executable.with_name("computer-use-capture.exe"),
                   executable.with_name("Interop.NativeUIA.dll")]
        child_session = executable.with_name("computer-use-child-session.exe")
        if prebuilt_windows:
            backend_files = json.loads(backend_manifest.read_bytes()).get("files", {})
        else:
            backend_files = {}
        if child_session.is_file() or child_session.relative_to(root).as_posix() in backend_files:
            sources.append(child_session)
        for source in sources:
            destination = stage / source.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    assets = root / "os_adapter/assets"
    # Windows wheels can ship only the prebuilt driver bundle and its metadata.
    if not prebuilt_windows or assets.exists():
        shutil.copytree(assets, stage / "os_adapter/assets")
    if prebuilt_windows:
        shutil.copy2(backend_manifest, stage / backend_manifest.name)
    # The external SDK materializes these immutable resources by manifest hash.
    # Include native binaries in the identity so upgrades cannot reuse an old driver.
    manifest = {path.relative_to(stage).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(stage.rglob("*")) if path.is_file()}
    (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    # PyInstaller separates binaries from data on macOS. Restore the signed app
    # as a whole during finalization, keeping its staged files in the manifest.
    return [
        (str(path), str(RESOURCE_DESTINATION / path.relative_to(stage).parent))
        for path in sorted(stage.rglob("*"))
        if path.is_file() and (macos_bundle is None or not path.is_relative_to(macos_bundle))
    ]


def macos_bundle_relative_path(root: Path) -> Path:
    """Return the macOS app path relative to the SDK resource root."""
    from computer_use.paths import native_driver

    root = root.resolve()
    executable = Path(native_driver(platform="darwin", root=root)["command"])
    return (root / executable).resolve().relative_to(root).parents[2]


def finalize_macos_bundle(project_root: Path, collection_root: Path, app_bundle: Path) -> None:
    """Preserve the signed helper bundle after PyInstaller resource relocation."""
    stage = project_root / "build/computer-use/resources"
    relative = macos_bundle_relative_path(stage)
    source = stage / relative
    for runtime_root in (collection_root, app_bundle / "Contents/Resources"):
        destination = runtime_root / RESOURCE_DESTINATION / relative
        if destination.is_symlink():
            destination.unlink()
        elif destination.exists():
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination, symlinks=True)
    subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app_bundle)], check=True)


if __name__ == "__main__":
    stage = Path(__file__).resolve().parents[1] / "build/computer-use/resources"
    name = macos_bundle_relative_path(stage).name
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    logging.getLogger(__name__).info("%s", name)
