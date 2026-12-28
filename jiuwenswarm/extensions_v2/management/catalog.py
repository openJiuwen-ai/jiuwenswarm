# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project extension packages into the card shape used by the extension page."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from openjiuwen.core.extension import ActivePackageRecord
from openjiuwen.core.extension.bundle import (
    BundleMember,
    bundle_version_dir,
    is_bundle_document,
    read_bundle_spec,
)
from openjiuwen.core.extension.data.json_values import valid_package_id
from openjiuwen.core.extension.errors import ExtensionFailure
from openjiuwen.core.extension.versions import parse_version

from agent_gateway.common.extension_packages import STATE_VERSION, collision_message, masked_packages
from jiuwenswarm.extensions_v2.management.containers import bundle_overall_status, is_active_record
from jiuwenswarm.extensions_v2.manifest_io import (
    DOMAIN_AGENT_SERVER,
    DOMAIN_GATEWAY,
    DOMAIN_WEBUI,
    has_manifest,
    package_domain,
    read_manifest_document,
)
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
    record_copy_exists,
)

_AVATAR_MIME = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_AVATAR_LIMIT = 1024 * 1024
_PREVIEW_IMAGE = "assets/preview.png"
_PREVIEW_IMAGE_LIMIT = 5 * 1024 * 1024
_README_LIMIT = 64 * 1024


class PackageNotFound(LookupError):
    """Raised when a package id cannot be resolved to a package root."""


@dataclass(frozen=True, slots=True)
class MarketEntry:
    """One package directory with its parsed manifest."""

    package_id: str
    version: str
    root: Path
    domain: str
    document: Mapping[str, Any]
    members: tuple[BundleMember, ...] = ()

    @property
    def is_bundle(self) -> bool:
        return bool(self.members)


@dataclass(frozen=True, slots=True)
class StateIndex:
    """Active and installed facts keyed by package id."""

    active: dict[str, Any]
    installed: dict[str, Path]
    roots: dict[str, tuple[Path, ...]] = field(default_factory=dict)


def build_state_index(state: Any, store: ExtensionInstallState | None = None) -> StateIndex:
    """Return standalone install facts, ignoring roots owned by bundle copies.

    Bundle members live inside a bundle root and are projected through the
    bundle container; they must never make a standalone package with the same
    id look installed or enabled.
    """

    member_roots = _bundle_member_roots(store)
    active: dict[str, Any] = {}
    for record in state.active:
        root = getattr(record, "root", None)
        if not _root_on_disk(root):
            continue
        if not _is_standalone_root(root, member_roots):
            continue
        active[record.package_id] = record
    installed: dict[str, Path] = {}
    installed_keys: dict[str, tuple[int, int, int, str]] = {}
    roots: dict[str, list[Path]] = {}
    for root in state.installed:
        if not _root_on_disk(root):
            continue
        if not _is_standalone_root(root, member_roots):
            continue
        entry = entry_from_root(root)
        package_id = entry.package_id if entry is not None else root.parent.name
        version_key = _root_version_key(root, entry)
        roots.setdefault(package_id, []).append(root)
        current = installed_keys.get(package_id)
        if current is None or version_key > current:
            installed[package_id] = root
            installed_keys[package_id] = version_key
    return StateIndex(
        active=active,
        installed=installed,
        roots={
            package_id: tuple(sorted(items, key=_root_sort_key))
            for package_id, items in roots.items()
        },
    )


def _bundle_member_roots(store: ExtensionInstallState | None) -> set[Path]:
    if store is None:
        return set()
    return {
        Path(member.root).expanduser().resolve()
        for member in store.bundle_members()
        if member.root
    }


def _is_standalone_root(root: Any, member_roots: set[Path]) -> bool:
    if root is None or not member_roots:
        return True
    return Path(root).expanduser().resolve() not in member_roots


def _root_on_disk(root: Any) -> bool:
    """Runtime state can outlive a manually deleted copy; project disk facts."""

    if root is None:
        return False
    try:
        return Path(root).expanduser().is_dir()
    except (OSError, RuntimeError, ValueError):
        return False


def _has_live_claim(record: ExtensionInstallRecord, claim: Any) -> bool:
    """A pending or loaded copy, or one holding the package claim, counts."""

    return record.status == "pending" or record.active or claim is not None


def _root_version_key(root: Path, entry: MarketEntry | None) -> tuple[int, int, int, str]:
    if entry is not None:
        return _version_text_key(entry.version)
    return (*_version_key(root), root.name)


def _root_sort_key(root: Path) -> tuple[int, int, int, str]:
    return _root_version_key(root, entry_from_root(root))


def _matches_domain(entry: MarketEntry, domain: str | None) -> bool:
    """Return True when the entry belongs to the domain or is a bundle."""

    return domain is None or entry.domain == domain or entry.is_bundle


def scan_examples(
    examples_dir: Path,
    *,
    exposed_only: bool = True,
    domain: str | None = None,
) -> list[MarketEntry]:
    """Read example packages, skipping invalid ones."""

    entries: list[MarketEntry] = []
    if not examples_dir.is_dir():
        return entries
    for root in sorted(examples_dir.iterdir(), key=lambda path: path.name):
        if not root.is_dir() or root.name.startswith(".") or not has_manifest(root):
            continue
        entry = entry_from_root(root)
        if entry is None:
            continue
        if exposed_only and entry.document.get("expose") is not True:
            continue
        if domain is not None and not _matches_domain(entry, domain):
            continue
        entries.append(entry)
    return entries


def entry_from_root(root: Path) -> MarketEntry | None:
    """Build an entry from one package root; invalid manifests return None."""

    try:
        document = read_manifest_document(root)
    except (OSError, ValueError):
        return None
    package = document["package"]
    if is_bundle_document(document):
        try:
            spec = read_bundle_spec(root, validate_dependencies=False, conflict_detection=True)
        except ExtensionFailure:
            return None
        return MarketEntry(
            package_id=spec.bundle_id,
            version=spec.version,
            root=root,
            domain="",
            document=document,
            members=spec.members,
        )
    return MarketEntry(
        package_id=package["id"],
        version=package["version"].strip(),
        root=root,
        domain=package_domain(document),
        document=document,
    )


def list_catalog(
    examples_dir: Path,
    state: Any,
    *,
    domain: str | None = None,
    install_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Return the preset packages shown in the market tab, regardless of install state."""

    store = _install_state(install_dir)
    index = build_state_index(state, store)
    result = []
    for entry in scan_examples(examples_dir, domain=domain):
        record = _record(store, entry.package_id, installed_version(index, entry.package_id))
        result.append(
            _summary(
                entry, index, origin=record.origin if record else "preset",
                origin_record=record, store=store, install_dir=install_dir,
            )
        )
    return result


def list_mine(
    examples_dir: Path,
    state: Any,
    *,
    domain: str | None = None,
    install_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Return installed packages, including ones currently kept disabled."""

    store = _install_state(install_dir)
    index = build_state_index(state, store)
    examples = {
        entry.package_id: entry for entry in scan_examples(examples_dir, exposed_only=False, domain=domain)
    }
    packages: list[dict[str, Any]] = []
    package_ids = set(index.active) | set(index.installed)
    if store is not None:
        package_ids.update(record.package_id for record in store.packages())
    for package_id in sorted(package_ids):
        active_record = index.active.get(package_id)
        root = active_record.root if active_record is not None else index.installed.get(package_id)
        if root is None:
            stored = store.get(package_id) if store is not None else None
            if stored is not None:
                root = install_dir / package_id / stored.version if install_dir is not None else None
        entry = (entry_from_root(root) if root is not None else None) or examples.get(package_id)
        if entry is not None and entry.is_bundle:
            # Bundle roots share the store layout with packages but are projected
            # by ``_installed_containers`` as one card per container.
            continue
        if entry is not None and _matches_domain(entry, domain):
            card_index = index
            card_record = _record(store, package_id, installed_version(index, package_id))
            stored = store.get(package_id) if store is not None else None
            if stored is not None and install_dir is not None:
                standalone_root = install_dir / package_id / stored.version
                standalone_entry = (
                    entry_from_root(standalone_root) if standalone_root.is_dir() else None
                )
                if standalone_entry is not None:
                    entry = standalone_entry
                    card_record = stored
                    runtime_record = index.active.get(package_id)
                    standalone_active = (
                        runtime_record is not None
                        and Path(runtime_record.root).resolve() == standalone_root.resolve()
                    )
                    card_index = StateIndex(
                        active=(
                            {package_id: SimpleNamespace(
                                package_id=package_id, version=stored.version, root=standalone_root,
                            )}
                            if standalone_active else {}
                        ),
                        installed={package_id: standalone_root},
                        roots={package_id: (standalone_root,)},
                    )
            origin = card_record.origin if card_record else ("preset" if package_id in examples else "user")
            packages.append(
                _summary(
                    entry, card_index, origin=origin, origin_record=card_record,
                    store=store, install_dir=install_dir,
                )
            )
    if store is not None:
        packages.extend(_installed_containers(store, index, examples, install_dir))
    return packages


def list_builtin_packages(
    roots: Sequence[tuple[Path, Mapping[str, Any]]],
    active_records: Sequence[Any],
    *,
    install_dir: Path,
) -> list[dict[str, Any]]:
    """Project application-managed system packages into the installed list."""

    store = _install_state(install_dir)
    packages = []
    seen: set[str] = set()
    for root, _ in roots:
        entry = entry_from_root(root)
        if entry is None or entry.is_bundle or entry.package_id in seen:
            continue
        seen.add(entry.package_id)
        packages.append(
            _summary(
                entry,
                _builtin_state_index(entry, roots, active_records),
                origin="preset",
                store=store,
                install_dir=install_dir,
            )
        )
    return packages


def _builtin_state_index(
    entry: MarketEntry,
    roots: Sequence[tuple[Path, Mapping[str, Any]]],
    active_records: Sequence[Any],
) -> StateIndex:
    root = next((root for root, _ in roots if root.resolve() == entry.root.resolve()), entry.root)
    record = next((item for item in active_records if item.package_id == entry.package_id), None)
    active = record is not None and Path(record.root).resolve() == root.resolve()
    return StateIndex(
        active={entry.package_id: record} if active else {},
        installed={entry.package_id: root},
        roots={entry.package_id: (root,)},
    )


def find_entry(
    package_id: str,
    examples_dir: Path,
    state: Any,
    *,
    domain: str | None = None,
    install_dir: Path | None = None,
    accepted_roots: Sequence[Path] = (),
    version: str = "",
) -> MarketEntry:
    """Resolve one package, preferring the installed copy over the preset."""

    store = (
        ExtensionInstallState.for_install_dir(install_dir)
        if install_dir is not None
        else None
    )
    index = build_state_index(state, store)
    if install_dir is not None and version:
        bundle = store.get_bundle(package_id, version)
        if bundle is not None:
            root = bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
            resolved = entry_from_root(root) if root.is_dir() else None
            if resolved is not None:
                return resolved
        stored = install_dir / package_id / version
        if stored.is_dir():
            resolved = entry_from_root(stored)
            if resolved is not None and _matches_domain(resolved, domain):
                return resolved
        for bundle in store.bundles():
            for member in bundle.member_records:
                if member.package_id != package_id or member.version != version:
                    continue
                member_root = Path(member.root) if member.root else (
                    bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
                    / "plugins" / package_id
                )
                resolved = entry_from_root(member_root) if member_root.is_dir() else None
                if resolved is not None:
                    return resolved
        examples = {
            entry.package_id: entry for entry in scan_examples(examples_dir, exposed_only=False, domain=domain)
        }
        entry = examples.get(package_id)
        if entry is not None and entry.version == version:
            return entry
        raise PackageNotFound(package_id)
    if install_dir is not None:
        # A bundle id resolves through its active version. Startup also accepts
        # every installed bundle root, so the accepted-root scan below would
        # otherwise return the newest copy even when an older version is loaded.
        bundle_record = store.active_bundle(package_id)
        if bundle_record is not None:
            bundle_root = bundle_version_dir(install_dir, bundle_record.bundle_id, bundle_record.version)
            resolved = entry_from_root(bundle_root) if bundle_root.is_dir() else None
            if resolved is not None:
                return resolved
        standalone = store.get(package_id)
        if standalone is not None:
            standalone_root = install_dir / package_id / standalone.version
            resolved = (
                entry_from_root(standalone_root) if standalone_root.is_dir() else None
            )
            if resolved is not None and _matches_domain(resolved, domain):
                return resolved
    record = index.active.get(package_id)
    roots = [record.root] if record is not None else []
    installed = index.installed.get(package_id)
    if installed is not None:
        roots.append(installed)
    for root in roots:
        resolved = entry_from_root(root)
        if resolved is not None and _matches_domain(resolved, domain):
            return resolved
    accepted = sorted(
        (root for root in accepted_roots if root.parent.name == package_id),
        key=_version_key,
        reverse=True,
    )
    for root in accepted:
        resolved = entry_from_root(root)
        if resolved is None or resolved.package_id != package_id:
            continue
        if domain is not None and not _matches_domain(resolved, domain):
            continue
        return resolved
    if install_dir is not None:
        for bundle in store.bundles():
            for member in bundle.member_records:
                if member.package_id != package_id:
                    continue
                if version and member.version != version:
                    continue
                member_root = Path(member.root) if member.root else (
                    bundle_version_dir(install_dir, bundle.bundle_id, bundle.version)
                    / "plugins" / member.package_id
                )
                resolved = entry_from_root(member_root) if member_root.is_dir() else None
                if resolved is not None:
                    return resolved
        bundle_record = store.active_bundle(package_id)
        if bundle_record is not None:
            bundle_root = bundle_version_dir(install_dir, bundle_record.bundle_id, bundle_record.version)
            resolved = entry_from_root(bundle_root)
            if resolved is not None:
                return resolved
        resolved = _installed_entry(package_id, install_dir)
        if resolved is not None and _matches_domain(resolved, domain):
            return resolved
    examples = {
        entry.package_id: entry for entry in scan_examples(examples_dir, exposed_only=False, domain=domain)
    }
    entry = examples.get(package_id)
    if entry is not None:
        return entry
    raise PackageNotFound(package_id)


def project_detail(
    entry: MarketEntry,
    state: Any,
    *,
    install_dir: Path | None = None,
    builtin_roots: Sequence[tuple[Path, Mapping[str, Any]]] = (),
    active_records: Sequence[Any] = (),
) -> dict[str, Any]:
    """Return the detail payload for one package."""

    store = _install_state(install_dir)
    if store is None:
        store = _install_state(_entry_install_dir(entry, build_state_index(state)))
    index = build_state_index(state, store)
    if any(root.resolve() == entry.root.resolve() for root, _ in builtin_roots):
        index = _builtin_state_index(entry, builtin_roots, active_records)
    display = _display(entry.document)
    installed = installed_version(index, entry.package_id)
    record = _record(store, entry.package_id, installed)
    bundle_record = (
        store.get_bundle(entry.package_id, entry.version)
        if entry.is_bundle and store is not None
        else None
    )
    detail = _summary(
        entry,
        index,
        origin=(
            record.origin if record is not None
            else bundle_record.origin if bundle_record is not None
            else "preset"
        ),
        origin_record=record,
        store=store,
        install_dir=install_dir,
        bundle_record=bundle_record,
    )
    member = (
        _member_detail(entry, store)
        if store is not None and not entry.is_bundle
        else None
    )
    if member is not None:
        # The standalone index excludes member roots; a member shown under its
        # own id takes its installed facts from the container that records it.
        detail.update(member)
    version_states = _version_states(store, entry.package_id, entry.is_bundle)
    if entry.domain == DOMAIN_WEBUI and install_dir is not None:
        # Core does not report these roots. Only offer versions whose managed
        # copy has the expected package id, version, and domain on disk.
        available = []
        for version_state in version_states:
            version = version_state["version"]
            copy = _installed_entry(entry.package_id, install_dir, version)
            if copy is not None and copy.domain == DOMAIN_WEBUI and copy.version == version:
                available.append(version_state)
        version_states = available
        detail["versions"] = merge_versions([entry.version], [state["version"] for state in version_states])
    detail.update(
        {
            "details": _localized(display.get("details"), ""),
            "readme": _readme(entry.root),
            "preview": _preview_image(entry.root),
            "events": _entry_events(entry, display),
            "systemPlugins": _system_plugins(entry, store, bundle_record),
            "versionStates": version_states,
        }
    )
    return detail


def _version_states(
    store: ExtensionInstallState | None,
    package_id: str,
    is_bundle: bool,
) -> list[dict[str, str]]:
    """Return the stored load state of every version the selector offers.

    A version that failed to load stays marked so the detail page can disable
    it instead of offering a switch this copy cannot honour.
    """

    if store is None:
        return []
    if is_bundle:
        records = [record for record in store.bundles() if record.bundle_id == package_id]
    else:
        records = [record for record in store.packages() if record.package_id == package_id]
    return [
        {"version": record.version, "status": record.status, "error": record.error}
        for record in records
    ]


def _member_detail(
    entry: MarketEntry,
    store: ExtensionInstallState,
) -> dict[str, Any] | None:
    """Return the installed facts of the member copy this entry shows."""

    for container in store.bundles():
        for member in container.member_records:
            if member.package_id != entry.package_id or member.version != entry.version:
                continue
            if member.root and Path(member.root).resolve() != entry.root.resolve():
                # The id is also installed standalone; the shown copy owns its facts.
                continue
            bundle_active = bool(container.active)
            enabled = bundle_active and bool(member.enabled) and member.status != "failed"
            if member.status == "failed":
                overall = "failed"
            elif member.status == "pending":
                overall = "partial"
            else:
                overall = "enabled" if enabled else "disabled"
            return {
                "installed": True,
                "active": bundle_active and bool(member.active),
                "enabled": enabled,
                "installedVersion": member.version,
                "overallStatus": overall,
            }
    return None


def resolve_install_source(
    package_id: str,
    *,
    examples_dir: Path,
    install_dir: Path,
    version: str = "",
) -> Path:
    """Resolve a package id to the requested or newest local source directory."""

    if not valid_package_id(package_id):
        raise ValueError("package_id is invalid")
    store = ExtensionInstallState.for_install_dir(install_dir)
    bundle_record = (
        store.get_bundle(package_id, version)
        if version
        else store.active_bundle(package_id)
    )
    if bundle_record is not None:
        root = bundle_version_dir(install_dir, bundle_record.bundle_id, bundle_record.version)
        if root.is_dir():
            return root
    for entry in scan_examples(examples_dir, exposed_only=False):
        # Same-id versions share the market directory; a request for one version
        # must not resolve to whichever copy sorts first.
        if entry.package_id == package_id and (not version or entry.version == version):
            return entry.root
    entry = _installed_entry(package_id, install_dir, version)
    if entry is not None:
        return entry.root
    raise PackageNotFound(package_id)


def _installed_entry(package_id: str, install_dir: Path, version: str = "") -> MarketEntry | None:
    """Return the requested or newest installed copy of a package id, if any."""

    package_dir = install_dir / package_id
    if not package_dir.is_dir():
        return None
    if version:
        root = package_dir / version
        if root.is_dir() and has_manifest(root):
            entry = entry_from_root(root)
            if entry is not None and entry.package_id == package_id:
                return entry
        return None
    roots = sorted(
        (path for path in package_dir.iterdir() if path.is_dir() and has_manifest(path)),
        key=_version_key,
        reverse=True,
    )
    if not roots and has_manifest(package_dir):
        roots = [package_dir]
    for root in roots:
        entry = entry_from_root(root)
        if entry is not None and entry.package_id == package_id:
            return entry
    return None


def _summary(
    entry: MarketEntry,
    index: StateIndex,
    *,
    origin: str = "preset",
    origin_record: ExtensionInstallRecord | None = None,
    store: ExtensionInstallState | None = None,
    install_dir: Path | None = None,
    bundle_record: ExtensionBundleRecord | None = None,
) -> dict[str, Any]:
    document = entry.document
    display = _display(document)
    active_record = index.active.get(entry.package_id)
    installed_root = index.installed.get(entry.package_id)
    managed_root = active_record.root if active_record is not None else installed_root
    installed = active_record is not None or installed_root is not None
    installed_version_value = installed_version(index, entry.package_id)
    versions = installed_versions(index, entry.package_id)
    if entry.version not in versions:
        versions.append(entry.version)
    versions = sort_versions(versions)
    active = active_record is not None
    if active_record is None and store is not None:
        last_active = store.last_active_version(entry.package_id)
        candidate = store.get(entry.package_id, last_active) if last_active else None
        if candidate is not None and record_copy_exists(candidate, install_dir):
            # With every version off, keep showing the one that was enabled last
            # instead of jumping to the newest copy on disk.
            installed_version_value = last_active
    recorded = _record(store, entry.package_id, installed_version_value) if store is not None else None
    if recorded is not None and not record_copy_exists(recorded, install_dir):
        # A failed uninstall or manual delete leaves the row behind; follow the copy.
        recorded = None
    if store is not None and entry.domain == DOMAIN_GATEWAY:
        # The Gateway owns these copies; its record decides which version runs.
        # Trust it only while the copy exists: a manual delete leaves a stale
        # row that must not override the surviving on-disk version.
        candidate = store.get(entry.package_id)
        if candidate is not None and record_copy_exists(candidate, install_dir):
            recorded = candidate
    if recorded is not None:
        installed = True
        if entry.domain == DOMAIN_WEBUI:
            active = is_active_record(recorded)
        elif entry.domain != DOMAIN_AGENT_SERVER:
            # Gateway members are activated by the Gateway runtime, not this one.
            active = bool(recorded.active)
        if entry.domain == DOMAIN_GATEWAY or recorded.active or not installed_version_value:
            installed_version_value = recorded.version
        if recorded.install_path:
            managed_root = Path(recorded.install_path)
        elif managed_root is None and install_dir is not None:
            managed_root = Path(install_dir) / recorded.package_id / recorded.version
        if recorded.version not in versions:
            versions = sort_versions([*versions, recorded.version])
    claim = store.active_instance(entry.package_id) if store is not None else None
    if claim is not None and not _root_on_disk(claim.root):
        # A stale active row can outlive a manually deleted copy.
        claim = None
    data = store.shared.read() if store is not None else {}
    if recorded is not None and data.get("schema_version") == STATE_VERSION:
        enabled = recorded.enabled and recorded.status not in {"standby", "uninstalling"}
    elif recorded is not None:
        if recorded.status == "failed":
            enabled = False
        elif recorded.install_path and _has_live_claim(recorded, claim):
            enabled = True
        elif recorded.status in {"standby", "disabled", "uninstalling"}:
            # Only a loaded copy counts as enabled. A standby copy must not keep
            # the list switch on while the detail page already shows it off.
            enabled = False
        elif entry.domain in {DOMAIN_GATEWAY, DOMAIN_WEBUI}:
            enabled = bool(recorded.enabled)
        else:
            enabled = _enabled(entry, managed_root)
    else:
        enabled = _enabled(entry, managed_root)
    if entry.is_bundle:
        records = (
            [record for record in store.bundles() if record.bundle_id == entry.package_id]
            if store is not None
            else []
        )
        versions = sort_versions([*versions, *(record.version for record in records), entry.version])
        active_record = store.active_bundle(entry.package_id) if store is not None else None
        container = bundle_record or active_record
        if container is None and records:
            container = records[0]
        overall = bundle_overall_status(container, store) if store is not None else "not-installed"
        if container is not None and not container.active:
            overall = "disabled"
        installed = bool(records)
        active = bool(
            container and container.active and container.status in {"active", "partial"}
        )
        enabled = active and overall in {"enabled", "partial"}
        if container is not None:
            installed_version_value = (active_record or container).version
    elif not installed:
        overall = "not-installed"
    elif recorded is not None and recorded.status == "pending":
        overall = "partial"
    elif recorded is not None and recorded.status == "failed":
        overall = "failed"
    elif recorded is not None and recorded.status == "standby":
        overall = "enabled" if enabled else "disabled"
    else:
        overall = "enabled" if enabled else "disabled"
    conflict = masked_packages(data).get(entry.package_id) if installed else None
    description = _localized(display.get("description"), "")
    if conflict:
        active = enabled = False
        overall = "failed"
        description = {language: collision_message(conflict, language) for language in ("zh", "en")}
    return {
        "id": entry.package_id,
        "packageId": entry.package_id,
        "assetId": (
            origin_record.asset_id if origin_record is not None
            else bundle_record.asset_id if bundle_record is not None
            else ""
        ),
        "version": entry.version,
        "installedVersion": installed_version_value,
        "versions": versions,
        "displayName": _localized(display.get("name"), entry.package_id),
        "displayDescription": description,
        "tags": _localized_list(display.get("tags")),
        "category": _category(display),
        "update_time": _update_time(entry, origin_record, bundle_record),
        "avatar": _avatar(entry.root, display),
        "source": _source(origin),
        "origin": origin,
        "kind": "bundle" if entry.is_bundle else "plugin",
        "membersCount": len(entry.members) if entry.is_bundle else 1,
        "overallStatus": overall,
        "installed": installed,
        "active": active,
        "enabled": enabled,
    }


def _source(origin: str) -> str:
    """Map the precise install origin to the public 2.0 source enum."""

    if origin == "hub":
        return "hub"
    if origin == "preset":
        return "builtin"
    return "local"


def _category(display: Mapping[str, Any]) -> str:
    value = display.get("category")
    return value.strip() if isinstance(value, str) else ""


def _update_time(
    entry: MarketEntry,
    origin_record: ExtensionInstallRecord | None = None,
    bundle_record: ExtensionBundleRecord | None = None,
) -> int:
    """Content update time: Hub record first, then manifest value and file mtime."""

    from jiuwenswarm.server.runtime.marketplace.listing import normalize_timestamp

    for record in (origin_record, bundle_record):
        value = getattr(record, "update_time", 0) if record is not None else 0
        if isinstance(value, int) and value > 0:
            return value
    parsed = normalize_timestamp(entry.document.get("update_time"))
    if parsed:
        return parsed
    try:
        return (entry.root / "manifest.json").stat().st_mtime_ns // 1_000_000
    except OSError:
        return 0


def _installed_containers(
    store: ExtensionInstallState,
    index: StateIndex,
    examples: Mapping[str, MarketEntry],
    install_dir: Path | None,
) -> list[dict[str, Any]]:
    """Project one card per installed container, using its active version."""

    packages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in store.bundles():
        if record.bundle_id in seen:
            continue
        seen.add(record.bundle_id)
        selected = store.active_bundle(record.bundle_id) or record
        entry = None
        if install_dir is not None:
            root = bundle_version_dir(install_dir, selected.bundle_id, selected.version)
            entry = entry_from_root(root) if root.is_dir() else None
        if entry is None:
            entry = examples.get(selected.bundle_id)
        if entry is None:
            continue
        card = _summary(
            entry,
            index,
            origin=selected.origin,
            store=store,
            install_dir=install_dir,
            bundle_record=selected,
        )
        card["assetId"] = selected.asset_id
        packages.append(card)
    return packages


def _system_plugins(
    entry: MarketEntry,
    store: ExtensionInstallState | None,
    bundle_record: ExtensionBundleRecord | None = None,
) -> list[dict[str, Any]]:
    """Project bundle members for the detail page."""

    if not entry.is_bundle:
        return []
    if bundle_record is None and store is not None:
        bundle_record = store.get_bundle(entry.package_id, entry.version)
    bundle_active = bool(bundle_record.active) if bundle_record is not None else False
    bundle_installed = bundle_record is not None
    result: list[dict[str, Any]] = []
    for member in entry.members:
        name = {"zh": member.package_id, "en": member.package_id}
        description = {"zh": "", "en": ""}
        try:
            display = _display(read_manifest_document(member.root))
            name = _localized(display.get("name"), member.package_id)
            description = _localized(display.get("description"), "")
        except (OSError, ValueError):
            declared_name, declared_description = _declared_member_display(entry.document, member.package_id)
            if declared_name["zh"] or declared_name["en"]:
                name = declared_name
            description = declared_description
        record = (
            store.get_bundle_member(entry.package_id, entry.version, member.package_id)
            if store is not None
            else None
        )
        if not bundle_installed:
            status, active, enabled = "pending", False, False
        elif not bundle_active:
            status, active, enabled = "disabled", False, False
        else:
            status = record.status if record is not None else "pending"
            active = bool(record.active) if record is not None else False
            enabled = bool(record.enabled) if record is not None else False
        result.append(
            {
                "packageId": member.package_id,
                "displayName": name,
                "displayDescription": description,
                "version": member.version,
                "domain": member.domain,
                "status": status,
                "active": active,
                "enabled": enabled,
                "error": record.error if record is not None else "",
                "installedVersion": record.version if record is not None else "",
            }
        )
    return result


def _declared_member_display(
    document: Mapping[str, Any],
    package_id: str,
) -> tuple[dict[str, str], dict[str, str]]:
    display = document.get("display")
    raw = display.get("system-plugins") if isinstance(display, Mapping) else None
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, Mapping) and str(item.get("packageId") or "").strip() == package_id:
                return _localized(item.get("name"), package_id), _localized(item.get("description"), "")
    return {"zh": "", "en": ""}, {"zh": "", "en": ""}


def installed_version(index: StateIndex, package_id: str) -> str:
    record = index.active.get(package_id)
    if record is not None:
        version = getattr(record, "version", "")
        if version:
            return str(version)
    root = index.installed.get(package_id)
    if root is None:
        return ""
    entry = entry_from_root(root)
    return entry.version if entry is not None else root.name


def installed_versions(index: StateIndex, package_id: str) -> list[str]:
    """Return every package version present in the managed install store."""

    versions: list[str] = []
    for root in index.roots.get(package_id, ()):
        entry = entry_from_root(root)
        versions.append(entry.version if entry is not None else root.name)
    return versions


def sort_versions(versions: Sequence[str]) -> list[str]:
    """Return unique versions in ascending order for the version selector."""

    return sorted({version for version in versions if version}, key=_version_text_key)


def merge_versions(*groups: Sequence[str]) -> list[str]:
    """Merge available and locally installed versions without duplicates."""

    return sort_versions([version for group in groups for version in group])


def _install_state(install_dir: Path | None) -> ExtensionInstallState | None:
    return ExtensionInstallState.for_install_dir(install_dir) if install_dir is not None else None


def _record(
    store: ExtensionInstallState | None,
    package_id: str,
    version: str,
) -> ExtensionInstallRecord | None:
    if store is None:
        return None
    return store.get(package_id, version) or store.get(package_id)


def _entry_install_dir(entry: MarketEntry, index: StateIndex) -> Path | None:
    root = index.installed.get(entry.package_id)
    if root is not None:
        return root.parent.parent
    record = index.active.get(entry.package_id)
    if record is not None:
        return record.root.parent.parent
    return None


def _enabled(entry: MarketEntry, installed_root: Path | None) -> bool:
    """Read the persisted state from the managed copy when one exists."""
    if installed_root is None:
        value = entry.document.get("enable")
    else:
        try:
            value = read_manifest_document(installed_root).get("enable")
        except (OSError, ValueError):
            value = entry.document.get("enable")
    return value if isinstance(value, bool) else True


def _display(document: Mapping[str, Any]) -> Mapping[str, Any]:
    value = document.get("display")
    return value if isinstance(value, Mapping) else {}


def _localized(value: object, fallback: str) -> dict[str, str]:
    if isinstance(value, str):
        text = value.strip()
        return {"zh": text or fallback, "en": text or fallback}
    if isinstance(value, Mapping):
        zh = value.get("zh")
        en = value.get("en")
        zh_text = zh.strip() if isinstance(zh, str) and zh.strip() else ""
        en_text = en.strip() if isinstance(en, str) and en.strip() else ""
        return {"zh": zh_text or en_text or fallback, "en": en_text or zh_text or fallback}
    return {"zh": fallback, "en": fallback}


def _localized_list(value: object) -> list[dict[str, str]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    result: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append({"zh": item.strip(), "en": item.strip()})
        elif isinstance(item, Mapping):
            text = _localized(item, "")
            if text["zh"] or text["en"]:
                result.append(text)
    return result


def _readme(root: Path) -> dict[str, str]:
    """Return both README languages so the client can switch without refetching."""

    zh = _read_limited(root, "README.md")
    en = _read_limited(root, "README_EN.md")
    return {"zh": zh or en, "en": en or zh}


def _read_limited(root: Path, name: str) -> str:
    path = root / name
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        return ""
    try:
        return path.read_text(encoding="utf-8")[:_README_LIMIT].strip()
    except (OSError, UnicodeError):
        return ""


def _data_url(root: Path, path: Path, limit: int) -> str | None:
    """Return a package file as a data URL, or None when unusable."""

    mime = _AVATAR_MIME.get(path.suffix.lower())
    if mime is None or path.is_symlink() or not path.is_file():
        return None
    if not path.resolve().is_relative_to(root.resolve()) or path.stat().st_size > limit:
        return None
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _preview_image(root: Path) -> str | None:
    """Return the fixed package preview image as a data URL."""

    return _data_url(root, root / _PREVIEW_IMAGE, _PREVIEW_IMAGE_LIMIT)


def list_slash_commands(
    active: Sequence[ActivePackageRecord], subscriptions: Sequence[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Use live handlers for discovery and their active manifests only for presentation."""
    roots = {record.package_id: record.root for record in active}
    names: dict[str, list[str]] = {}
    for package_id, name in subscriptions:
        names.setdefault(package_id, []).append(name)
    commands: dict[str, dict[str, Any]] = {}
    described: set[str] = set()
    for package_id, registered in names.items():
        if package_id not in roots:
            continue
        try:
            display = _display(read_manifest_document(roots[package_id]))
        except (OSError, ValueError):
            display = {}
        fallback = _localized(display.get("description"), package_id)
        labels = {
            item["name"]: item["description"] for item in _named_descriptions(display.get("commands"))
            if item["description"]["zh"]
        }
        for name in registered:
            # A policy listener can register before the package that supplies command help.
            if name in described or (name in commands and name not in labels):
                continue
            if name in labels:
                described.add(name)
            label = labels.get(name, fallback)
            commands[name] = {
                "name": name, "package_id": package_id,
                "description": label["zh"], "description_i18n": label,
            }
    return list(commands.values())


def _named_descriptions(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        result.append({"name": name.strip(), "description": _localized(item.get("description"), "")})
    return result


def _entry_events(entry: MarketEntry, display: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Root events, plus each bundle member's events in member order."""

    events = _named_descriptions(display.get("events"))
    if not entry.is_bundle:
        return events
    seen = {item["name"] for item in events}
    for member in entry.members:
        try:
            member_display = _display(read_manifest_document(member.root))
        except (OSError, ValueError):
            continue
        for item in _named_descriptions(member_display.get("events")):
            if item["name"] in seen:
                continue
            seen.add(item["name"])
            events.append(item)
    return events


def _avatar(root: Path, display: Mapping[str, Any]) -> str | None:
    raw = display.get("avatar")
    if not isinstance(raw, str) or not raw.strip():
        return None
    relative = Path(raw.strip())
    if relative.is_absolute() or ".." in relative.parts:
        return None
    return _data_url(root, root / relative, _AVATAR_LIMIT)


def _version_key(root: Path) -> tuple[int, int, int]:
    try:
        version = parse_version(root.name)
    except (TypeError, ValueError):
        return (0, 0, 0)
    return (version.major, version.minor, version.patch)


def _version_text_key(version: str) -> tuple[int, int, int, str]:
    try:
        parsed = parse_version(version)
    except (TypeError, ValueError):
        return (0, 0, 0, version)
    return (parsed.major, parsed.minor, parsed.patch, version)
