# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select browser packages for Core without registering them in a Python runtime."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_gateway.common.extension_packages import STATE_VERSION, builtin_ids, builtin_members
from openjiuwen.core.extension import ExtensionFailure, Manifest
from openjiuwen.core.extension.conflicts import ConflictIssue, detect_conflicts
from openjiuwen.core.extension.versions import parse_version

from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_WEBUI, legacy_webui_enabled
from jiuwenswarm.extensions_v2.webui_loading import selected_webui_versions
from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallRecord


@dataclass(frozen=True)
class WebUISelection:
    """Exact roots offered by the dialog and the dependent subgraph withheld from publication."""

    roots: dict[str, Path]
    issues: tuple[ConflictIssue, ...]
    blocked: set[str]
    manifests: tuple[Manifest, ...] = ()


def _dependents(manifests: Iterable[Manifest], unavailable: set[str]) -> set[str]:
    consumers: dict[str, list[str]] = defaultdict(list)
    for item in manifests:
        if not item.enable:
            continue
        for dependency in item.requires_packages:
            consumers[dependency.package_id].append(item.package_id)
    pending = list(unavailable)
    while pending:
        for package_id in consumers[pending.pop()]:
            if package_id not in unavailable:
                unavailable.add(package_id)
                pending.append(package_id)
    return unavailable


def _read(root: Path, package_id: str, version: str) -> Manifest | None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import read_webui_package

    try:
        manifest = read_webui_package(root).manifest
    except (ExtensionFailure, OSError, ValueError):
        # Bad assets and invalid declarations remain ordinary install/load failures.
        return None
    if manifest.package_id != package_id or manifest.version != version or manifest.is_bundle:
        return None
    return manifest


def installed_webui_manifest(install_dir: Path, record: ExtensionInstallRecord | None) -> Manifest | None:
    """A pending switch is valid only while its original managed version still exists."""
    if not record or record.domain != DOMAIN_WEBUI or record.status == "uninstalling":
        return None
    root = install_dir / record.package_id / record.version
    if root.resolve() != root or root.parent.parent != install_dir or Path(record.install_path) != root:
        return None
    return _read(root, record.package_id, record.version)


def select_webui(
    install_dir: Path,
    data: Mapping[str, Any],
    records: Sequence[ExtensionInstallRecord],
    host_version: str | None,
    *,
    starting: bool,
    candidates: Sequence[tuple[Path, Manifest]] = (),
    enabling: tuple[str, str] | None = None,
) -> WebUISelection:
    """Resolve one effective version per ID before checking only browser dependencies."""
    reserved = builtin_ids(data)
    backend = {item.package_id for item in records if item.domain != DOMAIN_WEBUI}
    for bundle in data.get("bundles", ()):
        backend.add(bundle["bundle_id"])
        backend.update(item["package_id"] for item in bundle.get("member_records", ()))
    existing = {(item.package_id, item.version): item for item in records if item.domain == DOMAIN_WEBUI}
    versions = None
    if starting and existing and data.get("schema_version") == STATE_VERSION:
        versions = selected_webui_versions(install_dir, dict(data))
    eligible = legacy_webui_enabled(records) if starting and versions is None else None
    if enabling and enabling not in existing:
        enabling = None
    selected: dict[str, Manifest] = {}
    roots: dict[str, Path] = {}
    invalid: set[str] = set()
    for root, member in builtin_members(data):
        if member["domain"] != DOMAIN_WEBUI:
            continue
        key = member["package_id"]
        manifest = _read(root, key, member["version"])
        if manifest is None:
            invalid.add(key)
        else:
            # Built-ins provide dependencies but have no user action. Only mutable copies belong in roots.
            selected[key] = replace(manifest, enable=True)

    for (key, version), row in existing.items():
        if versions is not None and versions.get(key) != version:
            continue
        if key in reserved or key in backend or row.status == "uninstalling":
            continue
        if enabling and key == enabling[0] and version != enabling[1]:
            continue
        manifest = installed_webui_manifest(install_dir, row)
        if manifest is None:
            invalid.add(key)
            continue
        if starting:
            enabled = eligible(manifest) if eligible is not None else row.enabled
        else:
            enabled = row.active and row.enabled and row.status in {"active", "pending"}
        if enabling == (key, version):
            enabled = True
        old = selected.get(key)
        if old and (old.enable, parse_version(old.version)) >= (enabled, parse_version(version)):
            continue
        selected[key] = replace(manifest, enable=enabled)
        roots[key] = Path(row.install_path)

    for root, manifest in candidates:
        key = manifest.package_id
        if manifest.domain != DOMAIN_WEBUI or key in reserved or key in backend:
            continue
        if not manifest.enable and key in selected:
            continue
        selected[key] = manifest
        roots[key] = root

    # A corrupt provider and its dependents are handled by the publisher. They
    # must not turn into a new "missing plugin" prompt with no valid action.
    broken = _dependents(selected.values(), invalid.difference(selected))
    valid = [item for key, item in selected.items() if key not in broken]
    issues = detect_conflicts(valid, {DOMAIN_WEBUI: host_version})
    actionable = tuple(issue for issue in issues if set(issue.options).issubset(roots))
    blocked = _dependents(valid, {key for issue in actionable for key in issue.options})
    return WebUISelection(roots, actionable, blocked, tuple(valid))


def snapshot_records(data: Mapping[str, Any]) -> list[ExtensionInstallRecord]:
    """Read the same revision of the switches and package paths as the launch selection."""
    records = []
    for item in data.get("packages", ()):
        record = ExtensionInstallRecord.from_dict(item)
        if record is not None:
            records.append(record)
    return records


def prepare_startup(install_dir: Path, data: dict[str, Any], host_version: str | None) -> None:
    """Include browser diagnostics in the same locked initial write as the launch selection."""
    selection = select_webui(install_dir, data, snapshot_records(data), host_version, starting=True)
    if not selection.issues:
        return
    for row in data["packages"]:
        key = row["package_id"]
        if key in selection.blocked and selection.roots.get(key) == Path(row["install_path"]):
            # Keep the selected version pinned until the Web host publishes its first release.
            row.update(status="pending", error="")
    conflicts = data["conflicts"]
    conflicts["domains"][DOMAIN_WEBUI] = [issue.stored() for issue in selection.issues]
    conflicts["startup_pending"][DOMAIN_WEBUI] = True


def order_source_indices(count: int, webui: Mapping[int, Manifest]) -> list[int]:
    """Reorder browser slots by dependency, retaining each request even for aliases and multiple versions."""
    order = list(range(count))
    if len(webui) < 2:
        return order
    ordered = []
    remaining = dict(webui)
    while remaining:
        providers = {item.package_id for item in remaining.values()}
        ready = []
        for index, manifest in remaining.items():
            if not manifest.enable or not any(dep.package_id in providers for dep in manifest.requires_packages):
                ready.append(index)
        if not ready:
            return order
        ordered.extend(ready)
        for index in ready:
            del remaining[index]
    for slot, index in zip(webui, ordered, strict=True):
        order[slot] = index
    return order
