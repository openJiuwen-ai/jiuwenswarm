# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project SkillHub system plugins into the extension page card shape."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from jiuwenswarm.extensions_v2.management.catalog import (
    StateIndex,
    build_state_index,
    installed_versions,
    installed_version,
    merge_versions,
)
from jiuwenswarm.server.runtime.extension_package_manager import preview_file_tree
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
    bundle_copy_exists,
    record_copy_exists,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubAssetSummary,
    create_default_hub_asset_port,
)
from jiuwenswarm.server.runtime.marketplace.hub_extensions import (
    SYSTEM_PLUGIN_KIND,
    list_system_plugin_files,
    query_system_plugin,
    read_system_plugin_file,
)

logger = logging.getLogger(__name__)


def _localized(value: str) -> dict[str, str]:
    text = str(value or "").strip()
    return {"zh": text, "en": text}


def _localized_value(value: Any) -> dict[str, str]:
    if isinstance(value, Mapping):
        zh = value.get("zh")
        en = value.get("en")
        zh_text = zh.strip() if isinstance(zh, str) and zh.strip() else ""
        en_text = en.strip() if isinstance(en, str) and en.strip() else ""
        return {"zh": zh_text or en_text, "en": en_text or zh_text}
    return _localized(str(value or ""))


def _claim_on_disk(store: ExtensionInstallState | None, package_name: str) -> bool:
    """Return whether the active claim still points at a copy on disk."""

    if store is None:
        return False
    claim = store.active_instance(package_name)
    if claim is None:
        return False
    if not claim.root:
        return True
    return Path(claim.root).expanduser().is_dir()


def _loaded_copy(record: ExtensionInstallRecord, claim_active: bool) -> bool:
    """A pending or loaded copy, or one holding the package claim, counts."""

    return record.status == "pending" or record.active or claim_active


def _record_enabled(record: ExtensionInstallRecord, claim_active: bool) -> bool:
    """Only a loaded (or in-flight) copy counts as enabled.

    A standby or disabled copy keeps the ledger flag from an earlier switch; the
    card switch and the detail page must agree with what actually runs.
    """

    if record.status == "failed":
        return False
    if record.install_path and _loaded_copy(record, claim_active):
        return True
    if record.status in {"standby", "disabled", "uninstalling"}:
        return False
    return bool(record.enabled)


def _live_container(
    store: ExtensionInstallState | None,
    package_name: str,
    version: str,
    install_dir: Path | None = None,
) -> ExtensionBundleRecord | None:
    """Return the bundle record only while its copied version still exists."""

    if store is None or not package_name:
        return None
    container = (
        store.get_bundle(package_name, version) if version else store.active_bundle(package_name)
    )
    if container is None and version:
        container = store.active_bundle(package_name)
    if container is None or not bundle_copy_exists(container, install_dir):
        return None
    return container


HUB_METRIC_FIELDS = (
    "publisher_name",
    "install_count",
    "view_count",
    "like_count",
    "star_count",
    "hot_score",
)


def hub_metric_fields(item: HubAssetSummary) -> dict[str, Any]:
    """Hub popularity fields kept on cards for future UI use."""
    return {
        "publisher_name": str(getattr(item, "publisher_name", "") or ""),
        "install_count": int(getattr(item, "install_count", 0) or 0),
        "view_count": int(getattr(item, "view_count", 0) or 0),
        "like_count": int(getattr(item, "like_count", 0) or 0),
        "star_count": int(getattr(item, "star_count", 0) or 0),
        "hot_score": float(getattr(item, "hot_score", 0.0) or 0.0),
    }


def hub_card(
    item: HubAssetSummary,
    index: StateIndex,
    store: ExtensionInstallState | None = None,
    install_dir: Path | None = None,
) -> dict[str, Any]:
    package_name = item.package_name or item.asset_id
    record = _hub_record(store, item.asset_id, package_name, install_dir)
    container = _live_container(store, package_name, "", install_dir)
    installed = bool(record) or package_name in index.installed or package_name in index.active or container is not None
    active = package_name in index.active or bool(
        container and container.active and container.status in {"active", "partial"}
    )
    # Only a loaded (or in-flight) copy counts as enabled; a standby copy
    # must not light the switch while nothing runs.
    claim_active = _claim_on_disk(store, package_name)
    record_enabled = _record_enabled(record, claim_active) if record else True
    enabled = active or record_enabled
    kind, members_count, overall = _asset_state(
        container, store, installed, active, enabled,
        record_status=record.status if record else "",
    )
    if container is not None:
        # A bundle has no standalone record; its switch follows the container,
        # otherwise a disabled bundle would fall back to the record-less default.
        enabled = active and overall in {"enabled", "partial"}
    installed_version_value = installed_version(index, package_name) or (
        record.version if record is not None else ""
    ) or (container.version if container is not None else "")
    if not active and store is not None:
        last_active = store.last_active_version(package_name)
        candidate = store.get(package_name, last_active) if last_active else None
        if candidate is not None and record_copy_exists(candidate, install_dir):
            installed_version_value = last_active
    return {
        "id": item.asset_id,
        "assetId": item.asset_id,
        "packageId": package_name,
        "packageName": package_name,
        "version": item.public_latest_version,
        "installedVersion": installed_version_value,
        "displayName": _localized(item.display_name),
        "displayDescription": _localized(item.short_description),
        "tags": [_localized(tag) for tag in item.tags],
        "category": item.category_name,
        "update_time": item.update_time,
        **hub_metric_fields(item),
        "avatar": item.icon_uri or None,
        "source": "hub",
        "origin": "hub",
        "kind": kind,
        "membersCount": members_count,
        "overallStatus": overall,
        "installed": installed,
        "active": active,
        "enabled": enabled,
    }


async def list_hub_system_plugins(
    state: Any,
    install_dir: Path | None = None,
    *,
    refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, bool]:
    """Return Hub cards, cache state and whether the Hub degraded to local-only."""

    from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import cached_asset_catalog

    port = create_default_hub_asset_port()
    try:
        items, cache = await cached_asset_catalog(port, SYSTEM_PLUGIN_KIND, refresh=refresh)
    except Exception:  # noqa: BLE001 - the local catalog must stay usable offline
        logger.warning("[ExtensionsV2] failed to list Hub system plugins", exc_info=True)
        return [], None, True
    if install_dir is not None:
        store = ExtensionInstallState.for_install_dir(install_dir)
        index = build_state_index(state, store)
    else:
        index = build_state_index(state)
        store = _install_state(index)
    return [hub_card(item, index, store, install_dir) for item in items], cache, False


async def get_hub_system_plugin(asset_id: str, version: str = "") -> HubAssetDetail:
    return await query_system_plugin(asset_id, version)


def hub_detail(
    detail: HubAssetDetail,
    state: Any,
    store: ExtensionInstallState | None = None,
    install_dir: Path | None = None,
) -> dict[str, Any]:
    if store is None:
        store = _install_state(build_state_index(state))
    index = build_state_index(state, store)
    package_name = detail.package_name or detail.asset_id
    record = _hub_record(store, detail.asset_id, package_name, install_dir)
    profile = detail.package_profile or {}
    container = _live_container(store, package_name, detail.version, install_dir)
    is_bundle = container is not None or _profile_is_bundle(profile)
    events: list[dict[str, Any]] = []
    raw_events = profile.get("events")
    if isinstance(raw_events, list):
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            events.append(
                {
                    "name": name.strip(),
                    "description": _localized(item.get("description")),
                }
            )
    bundle_versions = [
        record.version
        for record in (store.bundles() if store is not None else ())
        if record.bundle_id == package_name and bundle_copy_exists(record, install_dir)
    ]
    versions = merge_versions(
        list(detail.versions) or ([detail.version] if detail.version else []),
        installed_versions(index, package_name),
        bundle_versions,
    )
    active = package_name in index.active or bool(
        container and container.active and container.status in {"active", "partial"}
    )
    # Only a loaded (or in-flight) copy counts as enabled; a standby copy
    # must not light the switch while nothing runs.
    claim_active = _claim_on_disk(store, package_name)
    record_enabled = _record_enabled(record, claim_active) if record else True
    enabled = active or record_enabled
    installed = (
        bool(record) or package_name in index.installed or package_name in index.active
        or container is not None
    )
    kind, members_count, overall = _asset_state(
        container, store, installed, active, enabled, profile,
        record.status if record else "",
    )
    if container is not None:
        # See hub_card: a disabled bundle must not inherit the record-less default.
        enabled = active and overall in {"enabled", "partial"}
    system_plugins = (
        _profile_system_plugins(profile, store, install_dir)
        if is_bundle and container is None
        else _container_system_plugins(container, store)
        if is_bundle
        else []
    )
    installed_version_value = (
        installed_version(index, package_name)
        or (record.version if record is not None else "")
        or (container.version if container is not None and container.active else "")
    )
    if not active and store is not None:
        last_active = store.last_active_version(package_name)
        candidate = store.get(package_name, last_active) if last_active else None
        if candidate is not None and record_copy_exists(candidate, install_dir):
            installed_version_value = last_active
    return {
        "id": detail.asset_id,
        "assetId": detail.asset_id,
        "packageId": package_name,
        "packageName": package_name,
        "version": detail.version,
        "installedVersion": installed_version_value,
        "versions": versions,
        "displayName": _localized(detail.display_name),
        "displayDescription": _localized(detail.short_description),
        "tags": [_localized(tag) for tag in detail.tags],
        "category": detail.category_name,
        "update_time": detail.update_time,
        **hub_metric_fields(detail),
        "avatar": detail.icon_uri or None,
        "source": "hub",
        "origin": "hub",
        "kind": kind,
        "membersCount": members_count,
        "overallStatus": overall,
        "installed": installed,
        "active": active,
        "enabled": enabled,
        "details": _localized(profile.get("details")),
        "readme": _localized(detail.detail_description),
        "preview": detail.preview_url or None,
        "events": events,
        "systemPlugins": system_plugins,
    }


def _asset_state(
    container: Any,
    store: ExtensionInstallState | None,
    installed: bool,
    active: bool,
    enabled: bool,
    profile: dict[str, Any] | None = None,
    record_status: str = "",
) -> tuple[str, int, str]:
    if container is not None and store is not None:
        from jiuwenswarm.extensions_v2.management.containers import bundle_overall_status

        overall = bundle_overall_status(container, store)
        if not getattr(container, "active", False):
            overall = "disabled"
        return "bundle", len(container.members), overall
    if profile is not None and _profile_is_bundle(profile):
        declared = profile.get("system-plugins")
        count = len(declared) if isinstance(declared, list) else 0
        return "bundle", count, "partial" if installed else "not-installed"
    if not installed:
        return "plugin", 1, "not-installed"
    if record_status == "failed":
        return "plugin", 1, "failed"
    return "plugin", 1, "enabled" if enabled else "disabled"


def _profile_is_bundle(profile: dict[str, Any]) -> bool:
    if profile.get("is_bundle") is True:
        return True
    declared = profile.get("system-plugins")
    return isinstance(declared, list) and bool(declared)


def _profile_system_plugins(
    profile: dict[str, Any],
    store: ExtensionInstallState | None,
    install_dir: Path | None = None,
) -> list[dict[str, Any]]:
    declared = profile.get("system-plugins")
    if not isinstance(declared, list):
        return []
    result: list[dict[str, Any]] = []
    for item in declared:
        if not isinstance(item, dict):
            continue
        package_id = str(item.get("packageId") or "").strip()
        if not package_id:
            continue
        record = store.get(package_id) if store is not None else None
        if record is not None and not record_copy_exists(record, install_dir):
            record = None
        result.append(
            {
                "packageId": package_id,
                "displayName": _localized_value(item.get("name") or package_id),
                "displayDescription": _localized_value(item.get("description")),
                "version": "",
                "domain": "",
                "status": record.status if record is not None else "pending",
                "active": bool(record.active) if record is not None else False,
                "enabled": bool(record.enabled) if record is not None else False,
                "error": record.error if record is not None else "",
                "installedVersion": record.version if record is not None else "",
            }
        )
    return result


def _container_system_plugins(
    container: Any,
    store: ExtensionInstallState | None,
) -> list[dict[str, Any]]:
    if container is None:
        return []
    bundle_active = bool(getattr(container, "active", False))
    result: list[dict[str, Any]] = []
    for member in container.members:
        record = (
            store.get_bundle_member(container.bundle_id, container.version, member.package_id)
            if store is not None
            else None
        )
        if not bundle_active:
            status, active, enabled = "disabled", False, False
        else:
            status = record.status if record is not None else "pending"
            active = bool(record.active) if record is not None else False
            enabled = bool(record.enabled) if record is not None else False
        result.append(
            {
                "packageId": member.package_id,
                "displayName": _localized(member.package_id),
                "displayDescription": _localized(""),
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


def _hub_record(
    store: ExtensionInstallState | None,
    asset_id: str,
    package_name: str,
    install_dir: Path | None = None,
) -> ExtensionInstallRecord | None:
    if store is None:
        return None
    records = [
        record
        for record in (store.by_asset(asset_id), store.get(package_name))
        if record is not None and record_copy_exists(record, install_dir)
    ]
    if not records:
        return None
    return max(records, key=lambda record: (record.active, record.enabled, record.installed_at))


def _install_state(index: StateIndex) -> ExtensionInstallState | None:
    root = next(iter(index.installed.values()), None)
    if root is not None:
        return ExtensionInstallState.for_install_dir(root.parent.parent)
    record = next(iter(index.active.values()), None)
    if record is not None:
        return ExtensionInstallState.for_install_dir(record.root.parent.parent)
    return None


def _package_file_path(path: str) -> str:
    rel = str(path or "").strip().replace("\\", "/")
    relative = PurePosixPath(rel)
    if not rel or relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"invalid package file path: {rel}")
    return rel


async def hub_file_tree(asset_id: str, version: str = "") -> list[dict[str, Any]]:
    detail = await query_system_plugin(asset_id, version)
    return preview_file_tree(await list_system_plugin_files(detail))


async def hub_file_content(
    asset_id: str, path: str, version: str = ""
) -> dict[str, Any]:
    rel = _package_file_path(path)
    detail = await query_system_plugin(asset_id, version)
    return await read_system_plugin_file(detail, rel)
