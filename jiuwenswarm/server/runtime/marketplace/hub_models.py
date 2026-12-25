# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Normalized Team Skills Hub response models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jiuwenswarm.server.runtime.marketplace.listing import normalize_timestamp


class HubPayloadError(ValueError):
    """Raised when Hub data cannot satisfy the public identity contract."""


def _required_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HubPayloadError(f"Hub payload missing {key}")
    return value.strip()


def _optional_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def _optional_icon_uri(payload: dict[str, Any]) -> str:
    """Accept Hub icon fields under the common catalog aliases."""
    for key in ("icon_uri", "icon_url", "icon", "avatar"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            nested = _optional_string(value, "uri") or _optional_string(value, "url")
            if nested:
                return nested
    return ""


def _string_tuple(payload: dict[str, Any], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        return ()
    return tuple(
        item.strip() for item in value if isinstance(item, str) and item.strip()
    )


def _optional_int(payload: dict[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_bool(payload: dict[str, Any], key: str) -> bool | None:
    value = payload.get(key)
    return value if isinstance(value, bool) else None


def _optional_float(payload: dict[str, Any], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True, slots=True)
class HubCatalogItem:
    asset_id: str
    asset_type: str
    plugin_type: str
    name: str
    display_name: str
    short_description: str
    latest_version: str
    public_latest_version: str
    icon_uri: str
    tags: tuple[str, ...]
    publisher_name: str
    install_count: int
    category_name: str = ""
    category_id: str = ""
    update_time: int = 0
    all_versions: tuple[str, ...] = ()
    view_count: int = 0
    like_count: int = 0
    star_count: int = 0
    hot_score: float = 0.0

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HubCatalogItem":
        asset_id = _required_string(payload, "asset_id")
        name = _optional_string(payload, "name") or asset_id
        latest = _optional_string(payload, "latest_version")
        public_latest = _optional_string(payload, "public_latest_version")
        raw_count = payload.get("install_count", 0)
        try:
            install_count = max(0, int(raw_count or 0))
        except (TypeError, ValueError):
            install_count = 0
        return cls(
            asset_id=asset_id,
            asset_type=_optional_string(payload, "asset_type"),
            plugin_type=_optional_string(payload, "plugin_type"),
            name=name,
            display_name=_optional_string(payload, "display_name") or name,
            short_description=_optional_string(payload, "short_desc"),
            latest_version=latest,
            public_latest_version=public_latest,
            icon_uri=_optional_icon_uri(payload),
            tags=_string_tuple(payload, "tags"),
            publisher_name=_optional_string(payload, "publisher_name"),
            install_count=install_count,
            category_name=_optional_string(payload, "category_name"),
            category_id=_optional_string(payload, "category_id"),
            update_time=normalize_timestamp(payload.get("update_time")),
            all_versions=_string_tuple(payload, "all_versions"),
            view_count=_optional_int(payload, "view_count") or 0,
            like_count=_optional_int(payload, "like_count") or 0,
            star_count=_optional_int(payload, "star_count") or 0,
            hot_score=_optional_float(payload, "hot_score"),
        )


@dataclass(frozen=True, slots=True)
class HubVersionDetail:
    asset_id: str
    asset_type: str
    plugin_type: str
    version: str
    name: str
    display_name: str
    short_description: str
    detail_description: str
    icon_uri: str
    tags: tuple[str, ...]
    publisher_name: str
    changelog: str
    preview_url: str = ""
    # Published package profile (capabilities/quick inputs/persona); absent on old versions.
    package_profile: dict[str, Any] | None = None
    # App distribution metadata; absent for other asset kinds.
    file_size: int | None = None
    source_size: int | None = None
    requires_project: bool | None = None
    permissions: tuple[str, ...] = ()
    has_server_script: bool | None = None
    checksum_sha256: str = ""
    update_time: int = 0
    install_count: int = 0
    view_count: int = 0
    like_count: int = 0
    star_count: int = 0
    hot_score: float = 0.0

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HubVersionDetail":
        asset_id = _required_string(payload, "asset_id")
        name = _optional_string(payload, "name") or asset_id
        profile = payload.get("agent_package_profile")
        return cls(
            asset_id=asset_id,
            asset_type=_optional_string(payload, "asset_type"),
            plugin_type=_optional_string(payload, "plugin_type"),
            version=_required_string(payload, "version"),
            name=name,
            display_name=_optional_string(payload, "display_name") or name,
            short_description=_optional_string(payload, "short_desc"),
            detail_description=_optional_string(payload, "detail_desc"),
            icon_uri=_optional_icon_uri(payload),
            tags=_string_tuple(payload, "tags"),
            publisher_name=_optional_string(payload, "publisher_name"),
            changelog=_optional_string(payload, "changelog"),
            preview_url=_optional_string(payload, "preview_url"),
            package_profile=profile if isinstance(profile, dict) else None,
            file_size=_optional_int(payload, "file_size"),
            source_size=_optional_int(payload, "source_size"),
            requires_project=_optional_bool(payload, "requires_project"),
            permissions=_string_tuple(payload, "permissions"),
            has_server_script=_optional_bool(payload, "has_server_script"),
            checksum_sha256=_optional_string(payload, "checksum_sha256").lower(),
            update_time=normalize_timestamp(payload.get("update_time")),
            install_count=_optional_int(payload, "install_count") or 0,
            view_count=_optional_int(payload, "view_count") or 0,
            like_count=_optional_int(payload, "like_count") or 0,
            star_count=_optional_int(payload, "star_count") or 0,
            hot_score=_optional_float(payload, "hot_score"),
        )


@dataclass(frozen=True, slots=True)
class HubArtifact:
    asset_id: str
    plugin_type: str
    version: str
    download_url: str
    checksum_sha256: str
    asset_type: str = ""
    name: str = ""
    file_size: int | None = None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HubArtifact":
        return cls(
            asset_id=_required_string(payload, "asset_id"),
            plugin_type=_optional_string(payload, "plugin_type"),
            version=_required_string(payload, "version"),
            download_url=_required_string(payload, "download_url"),
            checksum_sha256=_optional_string(payload, "checksum_sha256").lower(),
            asset_type=_optional_string(payload, "asset_type"),
            name=_optional_string(payload, "name"),
            file_size=_optional_int(payload, "file_size"),
        )


@dataclass(frozen=True, slots=True)
class HubPage:
    items: tuple[HubCatalogItem, ...]
    total: int
    page: int
    page_size: int

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "HubPage":
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise HubPayloadError("Hub payload missing items")
        items = tuple(
            HubCatalogItem.from_payload(item)
            for item in raw_items
            if isinstance(item, dict)
        )
        return cls(
            items=items,
            total=int(payload.get("total") or len(items)),
            page=int(payload.get("page") or 1),
            page_size=int(payload.get("page_size") or len(items)),
        )
