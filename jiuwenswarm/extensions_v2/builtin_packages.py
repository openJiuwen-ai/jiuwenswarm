# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reconcile shipped plugin directories and ZIPs outside the user install store."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import zipfile
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from agent_gateway.extensions_v2.host_version import host_version as gateway_version
from openjiuwen.core.extension.bundle import read_bundle_spec
from openjiuwen.core.extension.conflicts import detect_conflicts
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.manifest import has_manifest, load_manifest
from openjiuwen.core.extension.package_manager import OpenedSource, PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest
from openjiuwen.core.extension.versions import specifier_matches

from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.extensions_v2 import builtin_sources
from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, DOMAIN_WEBUI

logger = logging.getLogger(__name__)
_DOMAINS = {DOMAIN_AGENT_SERVER, DOMAIN_GATEWAY, DOMAIN_WEBUI}
_PACKAGE_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, ExtensionFailure, zipfile.BadZipFile)


@dataclass(frozen=True)
class _Package:
    source: Path
    shipped: bool
    digest: str
    root: Path
    manifest: Manifest
    members: tuple[tuple[str, Manifest], ...]
    verified_files: dict[str, list[int]] | None

    @property
    def ids(self) -> tuple[str, ...]:
        keys = (self.manifest.package_id,)
        if self.manifest.is_bundle:
            keys += tuple(item.package_id for _, item in self.members)
        return keys


def stage_package(source: Path) -> OpenedSource:
    """Open an approved directory or ZIP with Core's package checks."""
    path = Path(source).expanduser().resolve()
    return PackageManager(path.parent).open_source(path)


def _zip_identity(source: Path) -> tuple[str, str]:
    """Read the outer manifest and central directory, without extracting payload files."""
    with zipfile.ZipFile(source) as archive:
        files = sorted((item.filename, item.file_size, item.CRC) for item in archive.infolist() if not item.is_dir())
        names = [
            name for name, _, _ in files
            if PurePosixPath(name).name == "manifest.json" and "__MACOSX" not in PurePosixPath(name).parts
        ]
        if not names:
            raise ValueError("missing manifest")
        name = min(names, key=lambda value: len(PurePosixPath(value).parts))
        if archive.getinfo(name).file_size > 8 * 1024 * 1024:
            raise ValueError("oversized manifest")
        package_id = json.loads(archive.read(name))["package"]["id"]
        if not isinstance(package_id, str) or not package_id:
            raise ValueError("invalid package id")
        digest = hashlib.sha256(json.dumps(files, separators=(",", ":")).encode()).hexdigest()
        return package_id, digest


def _files(root: Path) -> dict[str, list[int]]:
    """Collect installed file metadata and reject links in the same traversal."""
    return {
        path.relative_to(root).as_posix(): [info.st_size, info.st_mtime_ns]
        for path, info in builtin_sources.package_files(root, source=False)
    }


def _directory_id(source: Path) -> str:
    """Read just the outer ID so exclusions apply before scanning a package tree."""
    path = source / "manifest.json"
    builtin_sources.check_source(path)
    if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("invalid built-in manifest")
    package_id = json.loads(path.read_bytes())["package"]["id"]
    if not isinstance(package_id, str) or not package_id:
        raise ValueError("invalid package id")
    return package_id


def _candidate(
    source: Path, shipped: bool, exclude: frozenset[str], previous: dict[str, dict],
    destination: Path, stack: ExitStack, build_digests: dict[str, str],
) -> _Package | None:
    builtin_sources.check_source(source)
    if shipped and source.is_dir():
        package_id = _directory_id(source)
        if package_id in exclude:
            return None
        digest = build_digests.get(source.name) or builtin_sources.directory_digest(source)
    else:
        package_id, digest = _zip_identity(source)
        if shipped and package_id in exclude:
            return None
    old = previous.get(package_id)
    root = None
    verified_files = None
    if old and old.get("source_digest") == digest:
        cached = destination / package_id / old["version"]
        if cached.parent.parent == destination and cached.resolve() == cached and cached.is_dir():
            files = _files(cached)
            if old.get("files") == files:
                root = cached
                verified_files = files
    if root is None:
        root = stack.enter_context(stage_package(source)).root
    manifest = load_manifest(root, require_domain=True)
    if manifest.package_id != package_id:
        raise ValueError("source identity does not match the package")
    if manifest.is_bundle:
        spec = read_bundle_spec(root, validate_dependencies=False)
        members = tuple((item.path, load_manifest(item.root, require_domain=True)) for item in spec.members)
    else:
        members = (("", manifest),)
    if any(item.domain not in _DOMAINS for _, item in members):
        raise ValueError("unsupported domain")
    for path, item in members:
        if item.domain == DOMAIN_WEBUI:
            from jiuwenswarm.extensions_v2.management.webui_package_manager import read_webui_package

            read_webui_package(root / path)
    return _Package(source, shipped, digest, root, manifest, members, verified_files)


def _issue(ids: tuple[str, ...], zh: str, en: str) -> dict[str, Any]:
    return {"ids": sorted(set(ids)), "zh": zh, "en": en}


def _accepted(packages: list[_Package], issues: list[dict]) -> list[_Package]:
    """Check every ID before version selection. Reject a whole bundle when a member is invalid."""
    owners: dict[str, list[_Package]] = defaultdict(list)
    invalid = set()
    for package in packages:
        for key in package.ids:
            owners[os.path.normcase(key)].append(package)
    for key, matches in owners.items():
        if len(matches) < 2:
            continue
        ids = tuple(item for match in matches for item in match.ids)
        invalid.update(ids)
        zh = "、".join(("自带目录/" if p.shipped else "额外目录/") + p.source.name for p in matches)
        en = ", ".join(("built-in/" if p.shipped else "additional/") + p.source.name for p in matches)
        logger.error("Duplicate built-in ID %s in %s", key, [str(p.source) for p in matches])
        issues.append(_issue(
            ids, f"{zh} 包含重复的插件 ID “{key}”，本次均未加载。",
            f"{en} contain the same plugin ID “{key}”. None of these packages was loaded.",
        ))
    version = get_runtime_version()
    versions = {DOMAIN_AGENT_SERVER: version, DOMAIN_GATEWAY: gateway_version(), DOMAIN_WEBUI: version}
    for package in packages:
        host = package.manifest.requires_host
        if not package.manifest.is_bundle or not host:
            continue
        if not version or not specifier_matches(version, host):
            invalid.update(package.ids)
            name = package.source.name
            issues.append(_issue(package.ids, f"{name} 要求宿主版本 {host}。", f"{name} requires host version {host}."))
    # A rejected provider may invalidate another bundle. Backend and UI dependencies
    # have separate loaders, so neither can satisfy a dependency of the other.
    while True:
        accepted = [p for p in packages if p.manifest.package_id not in invalid]
        manifests = [replace(item, enable=True) for p in accepted for _, item in p.members]
        errors = []
        for web in (False, True):
            group = [item for item in manifests if (item.domain == DOMAIN_WEBUI) == web]
            errors.extend(detect_conflicts(group, versions))
        if not errors:
            return accepted
        for error in errors:
            affected = [package for package in accepted if set(package.ids).intersection(error.options)]
            ids = tuple(key for package in affected for key in package.ids)
            invalid.update(ids)
            issues.append(_issue(ids, error.message_zh, error.message_en))


def _install(package: _Package, destination: Path) -> dict[str, Any]:
    manifest = package.manifest
    target = destination / manifest.package_id / manifest.version
    if target.parent.parent != destination or target.resolve() != target:
        raise ValueError("redirected built-in target")
    files = package.verified_files
    if package.root != target:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination, prefix=".install-") as staging:
            copy = Path(staging) / "package"
            if package.root == package.source:
                builtin_sources.copy_source(package.root, copy)
            else:
                shutil.copytree(package.root, copy)
            if target.is_dir():
                shutil.rmtree(target)
            copy.rename(target)
        # A new or repaired copy has its own timestamps at the final location.
        files = _files(target)
    return {
        "package_id": manifest.package_id, "version": manifest.version, "domain": manifest.domain,
        "source": str(package.source), "source_digest": package.digest, "install_path": str(target),
        "files": files,
        "members": [
            {"package_id": member.package_id, "version": member.version, "domain": member.domain, "path": path}
            for path, member in package.members if path
        ],
    }


def _remove_obsolete(destination: Path, installed: list[dict], issues: list[dict]) -> None:
    """Delete only real version directories in the application-owned root."""
    keep = {Path(item["install_path"]) for item in installed}
    protected = {key for issue in issues for key in issue["ids"]}
    if not destination.is_dir():
        return
    for folder in destination.iterdir():
        if folder.name in protected or folder.name.startswith("."):
            continue
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        removed = False
        for root in folder.iterdir():
            if root in keep or not root.is_dir():
                continue
            if root.resolve() != root or not has_manifest(root):
                continue
            try:
                manifest = load_manifest(root)
                if manifest.package_id == folder.name and manifest.version == root.name:
                    shutil.rmtree(root)
                    removed = True
            except (OSError, ExtensionFailure):
                logger.warning("Could not clean obsolete built-in copy %s", root, exc_info=True)
        if removed and not any(folder.iterdir()):
            folder.rmdir()


def sync_builtins(
    dirs: tuple[Path, Path | None], data: dict[str, Any], destination: Path, install_dir: Path,
    *, exclude: frozenset[str],
) -> None:
    """Scan both sources, resolve conflicts, then reconcile just the built-in installation."""
    previous = {item["package_id"]: item for item in data.get("builtins", ())}
    issues: list[dict] = []
    installed: list[dict] = []
    data.update(builtin_install_dir=str(destination), builtins=installed, builtin_conflicts=issues)
    sources = [path for path in (*dirs, install_dir) if path is not None]
    if destination.resolve() != destination or any(
        path.is_relative_to(destination) or destination.is_relative_to(path) for path in sources
    ):
        issues.append(_issue((), "内置安装目录与其他目录重叠或被重定向。", "Overlapping or redirected built-in directory."))
        return
    complete = True
    packages = []
    with ExitStack() as stack:
        for index, directory in enumerate(dirs):
            shipped = index == 0
            if directory is None:
                continue
            if shipped and ("*" in exclude or not directory.exists()):
                continue
            try:
                build_digests = builtin_sources.read_build_digests(directory) if shipped else {}
                candidates = []
                for path in directory.iterdir():
                    if path.suffix.lower() == ".zip" and not path.is_dir():
                        candidates.append(path)
                    elif shipped and builtin_sources.is_source_dir(path):
                        candidates.append(path)
                candidates.sort()
            except OSError:
                complete = False
                logger.exception("Cannot scan built-in directory %s", directory)
                issues.append(_issue(
                    (), "无法读取自带目录。" if shipped else "无法读取 EXTENSION_BUILTIN_DIR 指定的额外目录。",
                    "Cannot read the built-in directory." if shipped else "Cannot read EXTENSION_BUILTIN_DIR.",
                ))
                continue
            for source in candidates:
                try:
                    package = _candidate(source, shipped, exclude, previous, destination, stack, build_digests)
                    if package is not None:
                        packages.append(package)
                except _PACKAGE_ERRORS:
                    complete = False
                    logger.exception("Cannot read built-in package %s", source)
                    issues.append(_issue(
                        (), f"{source.name} 无法读取，请检查插件文件和 manifest.json。",
                        f"Cannot read {source.name}. Check the package files and manifest.json.",
                    ))
        for package in _accepted(packages, issues):
            try:
                installed.append(_install(package, destination))
            except _PACKAGE_ERRORS:
                complete = False
                logger.exception("Cannot install built-in package %s", package.source)
                name = package.source.name
                issues.append(_issue(package.ids, f"{name} 安装失败。", f"Could not install {name}."))
    if complete:
        _remove_obsolete(destination, installed, issues)
