# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Build external Computer Use resources for desktop installers only."""

from __future__ import annotations

import hashlib
import json
import logging
import importlib.metadata
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


RESOURCE_DESTINATION = Path("computer_use/_resources")


def bundle_data(project_root: Path) -> list[tuple[str, str]]:
    """Ship the external SDK's native runtime, without its build inputs."""
    if sys.platform not in ("darwin", "win32"):
        return []

    if sys.platform == "darwin":
        sdk = importlib.metadata.distribution("openjiuwen-computeruse")
        origin = json.loads(sdk.read_text("direct_url.json") or "{}")
        with tempfile.TemporaryDirectory(prefix="workswarm-computer-use-") as temporary:
            root = Path(temporary) / "source"
            shutil.copytree(sdk.locate_file("computer_use/_resources"), root)
            # This locked SDK calls a main-actor AppKit method through an unsafe async overload.
            if origin.get("vcs_info", {}).get("commit_id") == "c0e29a0fa0e1026934589b68564ac67c38a4c4e3":
                patch = project_root / "scripts" / "computer-use-appkit-actor.patch"
                with patch.open("rb") as input_file:
                    subprocess.run(["patch", "-p1"], cwd=root, stdin=input_file, check=True)
            return _collect_native_resources(project_root, root)

    from computer_use.paths import repository_root

    return _collect_native_resources(project_root, repository_root())


def _collect_native_resources(project_root: Path, root: Path) -> list[tuple[str, str]]:
    from computer_use_native_tools.native import build_native

    executable = build_native(root=root)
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
        for source in (executable, executable.with_name("computer-use-capture.exe"),
                       executable.with_name("Interop.NativeUIA.dll")):
            destination = stage / source.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    assets = root / "os_adapter/assets"
    # Windows wheels can ship only the prebuilt driver bundle and its metadata.
    backend_manifest = root / "backend.json"
    prebuilt_windows = sys.platform == "win32" and backend_manifest.is_file()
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


def finalize_macos_bundle(project_root: Path, collection_root: Path, app_bundle: Path | None) -> None:
    """Preserve the signed helper bundle after PyInstaller resource relocation."""
    stage = project_root / "build/computer-use/resources"
    relative = macos_bundle_relative_path(stage)
    source = stage / relative
    runtime_roots = [collection_root]
    if app_bundle is not None:
        runtime_roots.append(app_bundle / "Contents/Resources")
    for runtime_root in runtime_roots:
        destination = runtime_root / RESOURCE_DESTINATION / relative
        if destination.is_symlink():
            destination.unlink()
        elif destination.exists():
            shutil.rmtree(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination, symlinks=True)
    if app_bundle is not None:
        subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app_bundle)], check=True)


if __name__ == "__main__":
    stage = Path(__file__).resolve().parents[1] / "build/computer-use/resources"
    name = macos_bundle_relative_path(stage).name
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    logging.getLogger(__name__).info("%s", name)
