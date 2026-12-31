# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetQuery
from jiuwenswarm.server.runtime.marketplace.hub_asset_type_adapter import (
    get_hub_asset_type_contract,
    resolve_hub_asset_kind,
)
from jiuwenswarm.server.runtime.marketplace.hub_client import (
    HubClient,
    HubNotFoundError,
)
from jiuwenswarm.server.runtime.marketplace.hub_extensions import SYSTEM_PLUGIN_KIND
from jiuwenswarm.server.runtime.marketplace.hub_models import (
    HubCatalogItem,
    HubVersionDetail,
)


def _catalog(
    *,
    plugin_type: str = "agent-plugin",
    public_latest: str = "1.0.0",
    all_versions: tuple[str, ...] = ("1.0.0", "1.2.3"),
) -> HubCatalogItem:
    return HubCatalogItem(
        asset_id="pkg-1",
        asset_type=plugin_type,
        plugin_type=plugin_type,
        name="pkg-1",
        display_name="Package 1",
        short_description="",
        latest_version="2.0.0",
        public_latest_version=public_latest,
        icon_uri="",
        tags=(),
        publisher_id="publisher",
        publisher_name="Publisher",
        install_count=0,
        all_versions=all_versions,
    )


def _version(
    version: str,
    *,
    plugin_type: str = "agent-plugin",
    preview_url: str = "",
    package_profile: dict[str, Any] | None = None,
) -> HubVersionDetail:
    return HubVersionDetail(
        asset_id="pkg-1",
        asset_type=plugin_type,
        plugin_type=plugin_type,
        version=version,
        name="pkg-1",
        display_name="Package 1",
        short_description="",
        detail_description="",
        icon_uri="",
        tags=(),
        publisher_id="publisher",
        publisher_name="Publisher",
        changelog="",
        preview_url=preview_url,
        package_profile=package_profile,
    )


def _client(
    *,
    catalog: HubCatalogItem,
    requested: list[str],
    plugin_types: list[str],
    raise_on_version: Exception | None = None,
) -> HubClient:
    client = HubClient.__new__(HubClient)

    async def get_plugin(asset_id: str, *, plugin_type: str = "") -> HubCatalogItem:
        assert asset_id == "pkg-1"
        plugin_types.append(plugin_type)
        return catalog

    async def get_version(asset_id: str, version: str) -> HubVersionDetail:
        assert asset_id == "pkg-1"
        requested.append(version)
        if raise_on_version is not None:
            raise raise_on_version
        return _version(
            version,
            plugin_type=catalog.plugin_type,
            preview_url="previews/pkg-1.png",
            package_profile={"domain": "gateway"},
        )

    client.get_plugin = get_plugin
    client.get_version = get_version
    client._normalize_icon_uri = lambda value: f"https://hub.test/{value}" if value else ""
    return client


@pytest.mark.asyncio
async def test_query_asset_uses_requested_public_version() -> None:
    requested: list[str] = []
    plugin_types: list[str] = []
    client = _client(
        catalog=_catalog(),
        requested=requested,
        plugin_types=plugin_types,
    )

    detail = await client.query_asset(HubAssetQuery("plugin", "pkg-1", "1.2.3"))

    assert requested == ["1.2.3"]
    assert plugin_types == ["agent-plugin"]
    assert detail.version == "1.2.3"


@pytest.mark.asyncio
async def test_query_asset_defaults_to_public_latest_version() -> None:
    requested: list[str] = []
    client = _client(
        catalog=_catalog(),
        requested=requested,
        plugin_types=[],
    )

    detail = await client.query_asset(HubAssetQuery("plugin", "pkg-1"))

    assert requested == ["1.0.0"]
    assert detail.version == "1.0.0"


@pytest.mark.asyncio
async def test_query_asset_rejects_version_outside_public_versions() -> None:
    requested: list[str] = []
    client = _client(
        catalog=_catalog(),
        requested=requested,
        plugin_types=[],
    )

    with pytest.raises(HubNotFoundError, match="public version"):
        await client.query_asset(HubAssetQuery("plugin", "pkg-1", "2.0.0"))

    assert requested == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_version", "should_pass"),
    [("1.0.0", True), ("1.2.3", False)],
)
async def test_query_asset_without_version_list_accepts_only_public_latest(
    requested_version: str, should_pass: bool
) -> None:
    requested: list[str] = []
    client = _client(
        catalog=_catalog(all_versions=()),
        requested=requested,
        plugin_types=[],
    )

    if should_pass:
        detail = await client.query_asset(
            HubAssetQuery("plugin", "pkg-1", requested_version)
        )
        assert detail.version == requested_version
    else:
        with pytest.raises(HubNotFoundError, match="public version"):
            await client.query_asset(
                HubAssetQuery("plugin", "pkg-1", requested_version)
            )
        assert requested == []


@pytest.mark.asyncio
async def test_query_asset_supports_system_plugin_kind() -> None:
    assert resolve_hub_asset_kind("system-plugin", "system-plugin") == "system_plugin"
    contract = get_hub_asset_type_contract(SYSTEM_PLUGIN_KIND)
    assert contract.hub_plugin_type == "system-plugin"
    assert contract.local_package_type == "extension"

    requested: list[str] = []
    plugin_types: list[str] = []
    client = _client(
        catalog=_catalog(plugin_type="system-plugin"),
        requested=requested,
        plugin_types=plugin_types,
    )

    detail = await client.query_asset(
        HubAssetQuery(SYSTEM_PLUGIN_KIND, "pkg-1", "1.2.3")
    )

    assert plugin_types == ["system-plugin"]
    assert requested == ["1.2.3"]
    assert detail.kind == "system_plugin"
    assert detail.versions == ("1.0.0", "1.2.3")
    assert detail.preview_url == "https://hub.test/previews/pkg-1.png"
    assert detail.package_profile == {"domain": "gateway"}


@pytest.mark.asyncio
async def test_query_asset_propagates_hub_not_found_from_version_lookup() -> None:
    requested: list[str] = []
    client = _client(
        catalog=_catalog(),
        requested=requested,
        plugin_types=[],
        raise_on_version=HubNotFoundError("SkillHub 资源不存在"),
    )

    with pytest.raises(HubNotFoundError):
        await client.query_asset(HubAssetQuery("plugin", "pkg-1", "1.2.3"))


def test_version_detail_parses_preview_url_and_package_profile() -> None:
    detail = HubVersionDetail.from_payload(
        {
            "asset_id": "pkg-1",
            "version": "1.0.0",
            "plugin_type": "system-plugin",
            "asset_type": "system-plugin",
            "name": "pkg-1",
            "preview_url": "https://hub.test/preview.png",
            "agent_package_profile": {"domain": "agentserver"},
        }
    )

    assert detail.preview_url == "https://hub.test/preview.png"
    assert detail.package_profile == {"domain": "agentserver"}


def test_catalog_item_parses_public_versions() -> None:
    item = HubCatalogItem.from_payload(
        {
            "asset_id": "pkg-1",
            "name": "pkg-1",
            "public_latest_version": "1.2.3",
            "all_versions": ["1.0.0", "1.2.3"],
        }
    )

    assert item.all_versions == ("1.0.0", "1.2.3")


@pytest.mark.asyncio
async def test_list_version_files_requests_version_files_endpoint() -> None:
    class RecordingTransport:
        def __init__(self) -> None:
            self.requests: list[tuple[str, dict[str, Any] | None]] = []

        async def get_data(
            self, path: str, *, params: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            self.requests.append((path, params))
            return {"files": [{"path": "README.md", "size": 3}], "content": "abc"}

    transport = RecordingTransport()
    client = HubClient(transport=transport)

    listing = await client.list_version_files(
        "pkg-1", "1.2.3", with_content="README.md"
    )

    assert listing["content"] == "abc"
    assert transport.requests == [
        (
            "/api/v1/plugins/pkg-1/versions/1.2.3/files",
            {"with_content": "README.md"},
        )
    ]
