# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import base64
import io
import json
import zipfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.file_download_token import WebFileDownloadManager
from jiuwenswarm.server.runtime import extension_package_manager as catalog
from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_request_subject
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubAssetSummary,
    HubResolvedDownload,
    HubSearchPage,
)
from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
    HubInstallRecord,
    HubInstallStateStore,
)
from tests.unit_tests.server.extensions.conftest import AGENT_TEMPLATES, seed_package


def _item(
    asset_id: str = "sales-expert",
    kind: str = "agent_template",
    package_name: str | None = None,
) -> HubAssetSummary:
    return HubAssetSummary(
        kind=kind,
        asset_id=asset_id,
        display_name="销售专家" if kind == "agent_template" else "销售插件",
        short_description="分析销售数据",
        public_latest_version="1.2.3",
        icon_uri="https://example.test/icon.png",
        tags=("sales", "analysis"),
        package_name=package_name or asset_id,
    )


class FakeHubAssetPort:
    def __init__(self, item: HubAssetSummary | None = None) -> None:
        self.item = item or _item()
        self.list_calls: list[str] = []
        self.artifact_calls = 0

    async def search_assets(self, request) -> HubSearchPage:
        self.list_calls.append(request.kind)
        return HubSearchPage(
            items=(self.item,), total=1, page=request.page, page_size=100
        )

    async def query_asset(self, request) -> HubAssetDetail:
        assert request.asset_id == self.item.asset_id
        version = self.item.public_latest_version
        if not version:
            raise ValueError(f"Hub package has no public version: {request.asset_id}")
        return HubAssetDetail(
            kind=self.item.kind,
            asset_id=request.asset_id,
            version=version,
            display_name=self.item.display_name,
            short_description=self.item.short_description,
            detail_description="完整的远端专家详情",
            icon_uri=self.item.icon_uri,
            tags=self.item.tags,
            package_name=self.item.package_name,
            update_time=1_700_000_000_000,
        )

    async def resolve_download(self, request) -> HubResolvedDownload:
        assert request.asset_id == self.item.asset_id
        assert request.version == "1.2.3"
        self.artifact_calls += 1
        return HubResolvedDownload(
            kind=self.item.kind,
            asset_id=request.asset_id,
            version="1.2.3",
            download_url="https://downloads.example.test/package.zip",
            checksum_sha256="a" * 64,
            package_name=self.item.package_name,
        )


class PortOnlyHub:
    def __init__(self) -> None:
        self.requests: list[object] = []

    async def search_assets(self, request) -> HubSearchPage:
        self.requests.append(request)
        item = _item(kind="agent_template")
        return HubSearchPage(
            items=(item,), total=1, page=request.page, page_size=100
        )

    async def query_asset(self, request) -> HubAssetDetail:
        raise AssertionError("list must not query details")

    async def resolve_download(self, request) -> HubResolvedDownload:
        raise AssertionError("list must not resolve downloads")


class QueryRecordingHub(FakeHubAssetPort):
    def __init__(self, kind: str) -> None:
        super().__init__(_item(kind=kind))
        self.requests: list[object] = []

    async def search_assets(self, request) -> HubSearchPage:
        self.requests.append(request)
        return HubSearchPage(
            items=(self.item,), total=1, page=request.page, page_size=request.page_size
        )


class FakeDownloader:
    def __init__(self, *, connectors: tuple[str, ...] = ()) -> None:
        self.calls = 0
        self.connectors = connectors

    def _manifest(self, artifact: HubResolvedDownload) -> dict:
        package_type = artifact.kind
        manifest = {
            "package_type": package_type,
            "version": artifact.version,
            "display_name": {"zh": "销售专家", "en": "Sales Expert"},
            "display_description": {"zh": "分析销售数据", "en": "Analyze sales"},
            "mcps": [{"connector": name} for name in self.connectors],
        }
        if package_type == "agent_template":
            manifest["name"] = artifact.package_name
        else:
            manifest["id"] = artifact.package_name
        return manifest

    async def download_bytes(self, artifact: HubResolvedDownload) -> bytes:
        self.calls += 1
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                f"{artifact.package_name}/manifest.json",
                json.dumps(self._manifest(artifact)),
            )
        return buffer.getvalue()

    async def download_and_extract(
        self, artifact: HubResolvedDownload, destination: Path
    ) -> None:
        body = await self.download_bytes(artifact)
        with zipfile.ZipFile(io.BytesIO(body), "r") as archive:
            archive.extractall(destination)


class CapabilityHubDownloader(FakeDownloader):
    def _manifest(self, artifact: HubResolvedDownload) -> dict:
        manifest = super()._manifest(artifact)
        manifest["skills"] = [{"dir": "./skills/health-planning", "mode": "all"}]
        manifest["tools"] = [
            {
                "class": "HealthProfileTool",
                "display_name": {"zh": "健康档案", "en": "Health profile"},
            }
        ]
        manifest["quick_inputs"] = [{"zh": "帮我规划饮食", "en": "Plan my diet"}]
        if artifact.kind == "agent_template":
            manifest["description"] = "包内专家说明"
        return manifest

    async def download_bytes(self, artifact: HubResolvedDownload) -> bytes:
        self.calls += 1
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                f"{artifact.package_name}/manifest.json",
                json.dumps(self._manifest(artifact)),
            )
            archive.writestr(f"{artifact.package_name}/README.md", "包内 README\n")
            archive.writestr(
                f"{artifact.package_name}/skills/health-planning/SKILL.md",
                "---\nname: 健康生活规划\ndescription: 根据身体数据做计划\n---\n\n# skill\n",
            )
        return buffer.getvalue()


class CamelCaseManifestDownloader(FakeDownloader):
    async def download_and_extract(
        self, artifact: HubResolvedDownload, destination: Path
    ) -> None:
        self.calls += 1
        package_root = destination / artifact.package_name
        package_root.mkdir(parents=True)
        manifest = {
            "packageType": artifact.kind,
            "version": artifact.version,
            "displayName": {"zh": "销售资产", "en": "Sales Asset"},
            "displayDescription": {"zh": "分析销售数据", "en": "Analyze sales"},
            "defaultInitInput": {"zh": "分析数据", "en": "Analyze data"},
            "quickInputs": [{"zh": "生成报告", "en": "Create report"}],
        }
        if artifact.kind == "agent_template":
            manifest["agentCard"] = {
                "id": artifact.package_name,
                "name": "Sales Expert",
                "description": "Analyze sales data",
            }
        else:
            manifest["id"] = artifact.package_name
        (package_root / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )


class PagingHubAssetPort(FakeHubAssetPort):
    async def search_assets(self, request) -> HubSearchPage:
        self.list_calls.append(f"{request.kind}:{request.page}:{request.page_size}")
        item = _item(f"remote-{request.page}", "agent_template")
        return HubSearchPage(
            items=(item,), total=2, page=request.page, page_size=1
        )


class FailingListHubAssetPort(FakeHubAssetPort):
    async def search_assets(self, request) -> HubSearchPage:
        self.list_calls.append(request.kind)
        raise RuntimeError("hub unavailable")


class WrongKindHubAssetPort(FakeHubAssetPort):
    async def query_asset(self, request) -> HubAssetDetail:
        detail = await super().query_asset(request)
        return replace(detail, kind="plugin")


class WrongQueryIdHubAssetPort(FakeHubAssetPort):
    async def query_asset(self, request) -> HubAssetDetail:
        detail = await super().query_asset(request)
        return replace(detail, asset_id="different-expert")


class WrongArtifactIdHubAssetPort(FakeHubAssetPort):
    async def resolve_download(self, request) -> HubResolvedDownload:
        artifact = await super().resolve_download(request)
        return replace(artifact, asset_id="different-expert")


class WrongArtifactVersionHubAssetPort(FakeHubAssetPort):
    async def resolve_download(self, request) -> HubResolvedDownload:
        artifact = await super().resolve_download(request)
        return replace(artifact, version="9.9.9")


class WrongIdDownloader(FakeDownloader):
    async def download_and_extract(
        self, artifact: HubResolvedDownload, destination: Path
    ) -> None:
        await super().download_and_extract(artifact, destination)
        manifest_path = destination / artifact.package_name / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["name"] = "different-expert"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.asyncio
async def test_equipment_catalog_depends_only_on_hub_asset_port(
    extension_workspace: Path,
) -> None:
    hub = PortOnlyHub()

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)

    assert [card["id"] for card in cards] == ["sales-expert"]
    assert len(hub.requests) == 1
    assert hub.requests[0].kind == "agent_template"


@pytest.mark.asyncio
async def test_install_rejects_wrong_kind_port_result_before_download(
    extension_workspace: Path,
) -> None:
    downloader = FakeDownloader()

    with pytest.raises(ValueError, match="package type mismatch"):
        await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": "sales-expert"},
            hub_port=WrongKindHubAssetPort(),
            downloader=downloader,
        )

    assert downloader.calls == 0


@pytest.mark.asyncio
async def test_show_rejects_wrong_asset_id_port_result(
    extension_workspace: Path,
) -> None:
    with pytest.raises(ValueError, match="asset id mismatch"):
        await catalog.show_agent_template_with_hub(
            "sales-expert", hub_port=WrongQueryIdHubAssetPort()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hub_port", "message"),
    [
        (WrongQueryIdHubAssetPort(), "asset id mismatch"),
        (WrongArtifactIdHubAssetPort(), "artifact asset id mismatch"),
        (WrongArtifactVersionHubAssetPort(), "artifact version mismatch"),
    ],
)
async def test_install_rejects_wrong_artifact_identity_before_download(
    extension_workspace: Path,
    hub_port: FakeHubAssetPort,
    message: str,
) -> None:
    downloader = FakeDownloader()

    with pytest.raises(ValueError, match=message):
        await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": "sales-expert"},
            hub_port=hub_port,
            downloader=downloader,
        )

    assert downloader.calls == 0


def test_hub_install_state_migrates_legacy_plugin_type_to_stable_kind(
    extension_workspace: Path,
) -> None:
    kind_root = extension_workspace / "plugins" / "agent_templates"
    kind_root.mkdir(parents=True)
    (kind_root / "hub_state.json").write_text(
        json.dumps(
            {
                "packages": [
                    {
                        "asset_id": "sales-expert",
                        "plugin_type": "agent-template",
                        "version": "1.2.3",
                        "checksum_sha256": "a" * 64,
                        "installed_at": "2026-09-01T00:00:00Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    record = HubInstallStateStore(kind_root).get("sales-expert")

    assert record is not None
    assert record.kind == "agent_template"
    assert record.package_id == "sales-expert"


def test_hub_install_state_indexes_asset_uuid_and_runtime_package_id(
    extension_workspace: Path,
) -> None:
    kind_root = extension_workspace / "plugins" / "agent_templates"
    store = HubInstallStateStore(kind_root)
    store.upsert(
        HubInstallRecord(
            asset_id="482becff9f044ba9bad9caef2e43b539",
            package_id="sales-expert",
            kind="agent_template",
            version="1.2.3",
            checksum_sha256="a" * 64,
            installed_at="2026-09-01T00:00:00Z",
        )
    )

    assert store.get("482becff9f044ba9bad9caef2e43b539").package_id == (
        "sales-expert"
    )
    assert store.get_by_package_id("sales-expert").asset_id == (
        "482becff9f044ba9bad9caef2e43b539"
    )


@pytest.mark.asyncio
async def test_list_merges_remote_card_without_writing_disk(
    extension_workspace: Path,
) -> None:
    hub = FakeHubAssetPort()

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("sales-expert", "hub", False)
    ]
    assert cards[0]["displayName"] == {"zh": "销售专家", "en": "销售专家"}
    assert not (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    ).exists()


@pytest.mark.asyncio
async def test_plugin_plaza_prefer_cache_cold_miss_waits_for_first_snapshot(
    extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache

    cache = hub_catalog_cache.HubCatalogCache(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(hub_catalog_cache, "get_hub_catalog_cache", lambda: cache)
    hub = FakeHubAssetPort(_item("plugin-asset-uuid", "plugin", package_name="sales-plugin"))
    try:
        cards = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
    finally:
        await cache.close()

    assert [card["id"] for card in cards] == ["plugin-asset-uuid"]
    assert cards.cache["state"] == "fresh"
    assert cards.cache["refreshing"] is False
    assert hub.list_calls == ["plugin"]


@pytest.mark.asyncio
async def test_plugin_plaza_prefer_cache_recovers_within_first_request(
    extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache

    class FailOnceHub(FakeHubAssetPort):
        async def search_assets(self, request):
            if not self.list_calls:
                self.list_calls.append(request.kind)
                raise RuntimeError("hub unavailable")
            return await super().search_assets(request)

    cache = hub_catalog_cache.HubCatalogCache(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(hub_catalog_cache, "get_hub_catalog_cache", lambda: cache)
    hub = FailOnceHub(_item("plugin-asset-uuid", "plugin", package_name="sales-plugin"))
    try:
        cards = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
    finally:
        await cache.close()

    assert [card["id"] for card in cards] == ["plugin-asset-uuid"]
    assert cards.cache["state"] == "fresh"
    assert cards.degraded is False
    assert hub.list_calls == ["plugin", "plugin"]


@pytest.mark.asyncio
async def test_plugin_plaza_prefer_cache_respects_failure_backoff_between_requests(
    extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache

    class FailTwiceHub(FakeHubAssetPort):
        async def search_assets(self, request):
            if len(self.list_calls) < 2:
                self.list_calls.append(request.kind)
                raise RuntimeError("hub unavailable")
            return await super().search_assets(request)

    cache = hub_catalog_cache.HubCatalogCache(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(hub_catalog_cache, "get_hub_catalog_cache", lambda: cache)
    hub = FailTwiceHub(_item("plugin-asset-uuid", "plugin", package_name="sales-plugin"))
    try:
        first = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
        assert list(first) == []
        assert first.cache["state"] == "error"
        assert first.degraded is True
        assert hub.list_calls == ["plugin", "plugin"]

        # Inside the failure backoff window a new request returns quickly
        # without probing the failing Hub again.
        second = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
        assert list(second) == []
        assert second.cache["state"] == "error"
        assert second.degraded is True
        assert hub.list_calls == ["plugin", "plugin"]

        # Once the backoff elapses the next request retries and recovers.
        for key, (count, _deadline) in list(cache.failures.items()):
            cache.failures[key] = (count, 0.0)
        third = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
        assert [card["id"] for card in third] == ["plugin-asset-uuid"]
        assert third.cache["state"] == "fresh"
        assert third.degraded is False
        assert hub.list_calls == ["plugin", "plugin", "plugin"]
    finally:
        await cache.close()


@pytest.mark.asyncio
async def test_plugin_plaza_prefer_cache_waits_for_slow_hub_snapshot(
    extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache

    class SlowHub(FakeHubAssetPort):
        async def search_assets(self, request):
            await asyncio.sleep(0.05)
            return await super().search_assets(request)

    cache = hub_catalog_cache.HubCatalogCache(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(hub_catalog_cache, "get_hub_catalog_cache", lambda: cache)
    hub = SlowHub(_item("plugin-asset-uuid", "plugin", package_name="sales-plugin"))
    try:
        cards = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
    finally:
        await cache.close()

    assert [card["id"] for card in cards] == ["plugin-asset-uuid"]
    assert cards.cache["state"] == "fresh"
    assert cards.degraded is False


@pytest.mark.asyncio
async def test_plugin_plaza_prefer_cache_cold_miss_survives_hub_failure(
    extension_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache

    class FailingHub(FakeHubAssetPort):
        async def search_assets(self, request):
            self.list_calls.append(request.kind)
            raise RuntimeError("hub unavailable")

    cache = hub_catalog_cache.HubCatalogCache(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(hub_catalog_cache, "get_hub_catalog_cache", lambda: cache)
    hub = FailingHub(_item("plugin-asset-uuid", "plugin"))
    try:
        cards = await catalog.list_plugin_packages_with_hub(
            {"filter": "builtin+hub", "cache_mode": "prefer_cache"}, hub_port=hub
        )
    finally:
        await cache.close()

    assert list(cards) == []
    assert cards.cache["state"] == "error"
    assert cards.cache["refreshing"] is False


@pytest.mark.asyncio
async def test_remote_list_does_not_create_equipment_directories(
    extension_workspace: Path,
) -> None:
    kind_root = extension_workspace / "plugins" / "agent_templates"

    cards = await catalog.list_agent_templates_with_hub(
        {"filter": "builtin+hub"}, hub_port=FakeHubAssetPort()
    )

    assert [card["id"] for card in cards] == ["sales-expert"]
    assert not kind_root.exists()


@pytest.mark.asyncio
async def test_list_fetches_all_hub_pages(extension_workspace: Path) -> None:
    hub = PagingHubAssetPort()

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)

    assert [card["id"] for card in cards] == ["remote-1", "remote-2"]
    assert hub.list_calls == ["agent_template:1:100", "agent_template:2:100"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "list_catalog"),
    [
        ("agent_template", catalog.list_agent_templates_with_hub),
        ("plugin", catalog.list_plugin_packages_with_hub),
        ("agent_group", catalog.list_agent_groups_with_hub),
    ],
)
async def test_market_search_forwards_visible_keyword_to_hub(
    extension_workspace: Path, kind: str, list_catalog
) -> None:
    hub = QueryRecordingHub(kind)

    await list_catalog(
        {"filter": "builtin+hub", "query": "销售 分析", "cache_mode": "prefer_cache"},
        hub_port=hub,
    )

    assert len(hub.requests) == 1
    request = hub.requests[0]
    assert request.kind == kind
    assert request.query == "销售 分析"


@pytest.mark.asyncio
async def test_my_equipment_search_never_calls_hub(
    extension_workspace: Path,
) -> None:
    hub = QueryRecordingHub("agent_template")

    await catalog.list_agent_templates_with_hub(
        {"filter": "mine", "query": "销售"}, hub_port=hub
    )

    assert hub.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "list_method"),
    [
        ("agent_template", catalog.list_agent_templates_with_hub),
        ("plugin", catalog.list_plugin_packages_with_hub),
        ("agent_group", catalog.list_agent_groups_with_hub),
    ],
)
async def test_market_search_drops_hub_results_matching_only_internal_asset_id(
    extension_workspace: Path,
    kind: str,
    list_method,
) -> None:
    hub = QueryRecordingHub(kind)
    hub.item = replace(hub.item, asset_id="93e6e963-0896-4473-8655-09f611bcddc8")

    cards = await list_method(
        {"filter": "builtin+hub", "query": "6"}, hub_port=hub
    )

    assert cards == []


@pytest.mark.asyncio
async def test_list_hub_failure_keeps_local_catalog(
    extension_workspace: Path,
) -> None:
    local = extension_workspace / "plugins" / "agent_templates" / "local" / "local-one"
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": "local-one"}),
        encoding="utf-8",
    )
    catalog.upsert_agent_template_marketplace_entry(
        "local-one", installed=True, source="local"
    )

    cards = await catalog.list_agent_templates_with_hub(
        {}, hub_port=FailingListHubAssetPort()
    )

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("local-one", "local", True)
    ]


@pytest.mark.asyncio
async def test_same_named_local_package_wins_without_hub_provenance(
    extension_workspace: Path,
) -> None:
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": "sales-expert"}),
        encoding="utf-8",
    )
    catalog.upsert_agent_template_marketplace_entry(
        "sales-expert", installed=True, source="local"
    )

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=FakeHubAssetPort())

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("sales-expert", "local", True)
    ]
    assert cards[0]["avatar"] == "https://example.test/icon.png"


@pytest.mark.asyncio
async def test_catalog_list_keeps_hub_card_when_same_named_local_exists(
    extension_workspace: Path,
) -> None:
    local = (
        extension_workspace / "plugins" / "plugin_packages" / "local" / "sales-plugin"
    )
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "plugin", "id": "sales-plugin"}),
        encoding="utf-8",
    )
    catalog.upsert_plugin_marketplace_entry(
        "sales-plugin", installed=False, source="local"
    )
    hub = FakeHubAssetPort(
        _item("plugin-asset-uuid", "plugin", package_name="sales-plugin")
    )

    cards = await catalog.list_plugin_packages_with_hub(
        {"filter": "builtin+hub"}, hub_port=hub
    )

    assert [(card["id"], card["source"], card["avatar"]) for card in cards] == [
        ("plugin-asset-uuid", "hub", "https://example.test/icon.png")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [None, False, True])
async def test_plugin_mine_includes_local_draft_and_installed_package(
    extension_workspace: Path,
    installed: bool | None,
) -> None:
    local = extension_workspace / "plugins" / "plugin_packages" / "local" / "css-style-editor"
    local.mkdir(parents=True)
    manifest = {
        "package_type": "plugin",
        "id": "css-style-editor",
        "display_name": {"zh": "[TODO: 中文展示名]", "en": "[TODO: EN display name]"},
    }
    (local / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if installed is not None:
        catalog.upsert_plugin_marketplace_entry(
            "css-style-editor", installed=installed, source="local",
        )
    hub = FakeHubAssetPort(_item(kind="plugin"))

    cards = await catalog.list_plugin_packages_with_hub({"filter": "mine"}, hub_port=hub)
    direct_cards = catalog.list_plugin_packages({"filter": "mine"})
    legacy_cards = await catalog.list_plugin_packages_with_hub({"filter": "local"}, hub_port=hub)

    expected_ids = ["css-style-editor"]
    assert [card["id"] for card in cards] == expected_ids
    assert [card["id"] for card in direct_cards] == expected_ids
    assert [(card["id"], card["installed"]) for card in legacy_cards] == [
        ("css-style-editor", bool(installed))
    ]
    assert hub.list_calls == []
    assert json.loads((local / "manifest.json").read_text(encoding="utf-8")) == manifest


@pytest.mark.asyncio
async def test_plugin_mine_query_filters_local_drafts(extension_workspace: Path) -> None:
    local = extension_workspace / "plugins" / "plugin_packages" / "local"
    for package_id, display_name in (
        ("alpha-plugin", {"zh": "销售洞察", "en": "Sales Insights"}),
        ("beta-plugin", {"zh": "天气面板", "en": "Weather Panel"}),
    ):
        package = local / package_id
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(
            json.dumps(
                {
                    "package_type": "plugin",
                    "id": package_id,
                    "display_name": display_name,
                }
            ),
            encoding="utf-8",
        )

    cards = await catalog.list_plugin_packages_with_hub(
        {"filter": "mine", "query": "sales"}
    )

    assert [card["id"] for card in cards] == ["alpha-plugin"]
    assert cards.categories == [{"category": "", "count": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [False, True])
async def test_plugin_mine_preserves_installed_hub_identity(
    extension_workspace: Path,
    installed: bool,
) -> None:
    local = extension_workspace / "plugins" / "plugin_packages" / "local" / "sales-plugin"
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "plugin", "id": "sales-plugin"}), encoding="utf-8",
    )
    catalog.upsert_plugin_marketplace_entry("sales-plugin", installed=installed, source="hub")
    HubInstallStateStore(local.parent.parent).upsert(
        HubInstallRecord(
            asset_id="plugin-asset-uuid",
            package_id="sales-plugin",
            kind="plugin",
            version="1.2.3",
            checksum_sha256="a" * 64,
            installed_at="2026-09-01T00:00:00Z",
        ),
    )
    hub = FakeHubAssetPort(_item("plugin-asset-uuid", "plugin", "sales-plugin"))

    cards = await catalog.list_plugin_packages_with_hub({"filter": "mine"}, hub_port=hub)

    assert [(card["id"], card["packageName"], card["source"], card["installed"]) for card in cards] == (
        [("plugin-asset-uuid", "sales-plugin", "hub", True)] if installed else []
    )
    if installed:
        assert cards[0]["version"] == "1.2.3"
        assert cards[0]["installedVersion"] == "1.2.3"
    assert hub.list_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source_filter", [None, "builtin+hub", "mine"])
async def test_list_uses_provenance_to_return_installed_hub_package_once(
    extension_workspace: Path, source_filter,
) -> None:
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": "sales-expert"}),
        encoding="utf-8",
    )
    catalog.upsert_agent_template_marketplace_entry(
        "sales-expert", installed=True, source="hub"
    )
    HubInstallStateStore(local.parent.parent).upsert(
        HubInstallRecord(
            asset_id="sales-expert",
            kind="agent_template",
            version="1.2.3",
            checksum_sha256="a" * 64,
            installed_at="2026-09-01T00:00:00Z",
        )
    )

    cards = await catalog.list_agent_templates_with_hub({"filter": source_filter}, hub_port=FakeHubAssetPort())

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("sales-expert", "hub", True)
    ]
    if source_filter != "mine":
        assert cards[0]["displayName"]["zh"] == "销售专家"
        assert cards[0]["avatar"] == "https://example.test/icon.png"


@pytest.mark.asyncio
async def test_mine_list_is_local_only_and_does_not_wait_for_hub(
    extension_workspace: Path,
) -> None:
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )
    local.mkdir(parents=True)
    (local / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": "sales-expert"}),
        encoding="utf-8",
    )
    catalog.upsert_agent_template_marketplace_entry(
        "sales-expert", installed=True, source="hub"
    )
    HubInstallStateStore(local.parent.parent).upsert(
        HubInstallRecord(
            asset_id="sales-expert",
            kind="agent_template",
            version="1.2.3",
            checksum_sha256="a" * 64,
            installed_at="2026-09-01T00:00:00Z",
        )
    )
    hub = FakeHubAssetPort()

    cards = await catalog.list_agent_templates_with_hub(
        {"filter": "mine"}, hub_port=hub
    )

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("sales-expert", "hub", True)
    ]
    assert hub.list_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "collection", "show"),
    [
        ("agent_template", "agent_templates", catalog.show_agent_template_with_hub),
        ("plugin", "plugin_packages", catalog.show_plugin_package_with_hub),
    ],
)
async def test_remote_show_returns_metadata_without_downloading(
    extension_workspace: Path,
    kind: str,
    collection: str,
    show,
) -> None:
    hub = FakeHubAssetPort(_item("asset-uuid", kind, package_name="sales-pack"))
    downloader = CapabilityHubDownloader()

    card = await show("asset-uuid", hub_port=hub, downloader=downloader)

    assert card is not None
    assert card["id"] == "asset-uuid"
    assert card["packageName"] == "sales-pack"
    assert card["source"] == "hub"
    assert card["installed"] is False
    # A detail page renders from Hub metadata; the package stays untouched until the
    # files tab or installation asks for it.
    assert card["details"] == "完整的远端专家详情"
    assert card["skills"] == []
    assert card["tools"] == []
    assert card["quickInputs"] == []
    assert downloader.calls == 0
    assert hub.artifact_calls == 0
    assert await catalog.list_agent_templates() == []
    assert not (
        extension_workspace / "plugins" / collection / "hub_preview"
    ).exists()


def test_hub_detail_card_carries_update_time() -> None:
    detail = HubAssetDetail(
        kind="plugin",
        asset_id="sales-pack",
        version="1.0.0",
        display_name="销售插件",
        short_description="",
        detail_description="",
        icon_uri="",
        tags=(),
        update_time=1_700_000_000_000,
    )

    card = catalog._hub_card_with_capabilities(detail)

    assert card["update_time"] == 1_700_000_000_000


@pytest.mark.asyncio
async def test_remote_show_renders_capabilities_from_package_profile(
    extension_workspace: Path,
) -> None:
    class ProfileHub(FakeHubAssetPort):
        async def query_asset(self, request):
            detail = await super().query_asset(request)
            return replace(
                detail,
                package_profile={
                    "capabilities": [
                        {
                            "kind": "skill",
                            "id": "health-planning",
                            "name": "健康生活规划",
                            "description": "规划饮食与运动",
                        },
                        {
                            "kind": "tool",
                            "id": "HealthProfileTool",
                            "name": "健康档案",
                            "description": "记录健康数据",
                        },
                        {"kind": "unknown", "id": "ignored"},
                    ],
                    "quick_inputs": ["帮我规划饮食"],
                    "persona_markdown": "你是一名健康顾问",
                },
            )

    hub = ProfileHub(_item("asset-uuid", "agent_template", package_name="sales-pack"))
    downloader = FakeDownloader()

    card = await catalog.show_agent_template_with_hub(
        "asset-uuid", hub_port=hub, downloader=downloader
    )

    assert downloader.calls == 0
    assert [item["id"] for item in card["skills"]] == ["health-planning"]
    assert card["skills"][0]["displayName"]["zh"] == "健康生活规划"
    assert [item["id"] for item in card["tools"]] == ["HealthProfileTool"]
    assert card["quickInputs"] == ["帮我规划饮食"]
    assert card["persona"] == "你是一名健康顾问"


@pytest.mark.asyncio
async def test_remote_show_falls_back_to_readme_without_description(
    extension_workspace: Path,
) -> None:
    class BareHub(FakeHubAssetPort):
        def __init__(self, item, readme: str) -> None:
            super().__init__(item)
            self.readme = readme

        async def query_asset(self, request):
            detail = await super().query_asset(request)
            return replace(detail, short_description="", detail_description="")

        async def read_public_readme(self, asset_id, version):
            return self.readme

    hub = BareHub(
        _item("asset-uuid", "agent_template", package_name="sales-pack"),
        "# 包内说明\n\n来自 README 的正文",
    )
    downloader = FakeDownloader()

    card = await catalog.show_agent_template_with_hub(
        "asset-uuid", hub_port=hub, downloader=downloader
    )

    assert card["details"].startswith("# 包内说明")
    assert downloader.calls == 0


@pytest.mark.asyncio
async def test_remote_show_keeps_empty_details_when_readme_is_missing(
    extension_workspace: Path,
) -> None:
    class BareHub(FakeHubAssetPort):
        async def query_asset(self, request):
            detail = await super().query_asset(request)
            return replace(detail, short_description="", detail_description="")

        async def read_public_readme(self, asset_id, version):
            return ""

    hub = BareHub(_item("asset-uuid", "plugin", package_name="sales-pack"))
    card = await catalog.show_plugin_package_with_hub(
        "asset-uuid", hub_port=hub, downloader=FakeDownloader()
    )

    assert card["details"] == ""


@pytest.mark.asyncio
async def test_remote_show_keeps_empty_avatar_when_hub_icon_missing(
    extension_workspace: Path,
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    hub = FakeHubAssetPort(
        replace(
            _item(asset_id, "agent_template", package_name=package_name),
            icon_uri="",
        )
    )
    downloader = FakeDownloader()

    card = await catalog.show_agent_template_with_hub(
        asset_id, hub_port=hub, downloader=downloader
    )

    assert card is not None
    assert card["avatar"] == ""
    assert downloader.calls == 0
    assert await catalog.list_agent_templates() == []


@pytest.mark.asyncio
async def test_hub_list_keeps_empty_avatar_when_icon_missing(
    extension_workspace: Path,
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    hub = FakeHubAssetPort(
        replace(
            _item(asset_id, "agent_template", package_name=package_name),
            icon_uri="",
        )
    )
    downloader = FakeDownloader()

    cards = await catalog.list_agent_templates_with_hub(
        {}, hub_port=hub, downloader=downloader
    )
    card = next(item for item in cards if item["id"] == asset_id)

    assert card["avatar"] == ""
    assert downloader.calls == 0
    assert await catalog.list_agent_templates() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("under", ["local", "resources"])
async def test_expert_list_and_show_externalize_package_avatars(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    under: str,
) -> None:
    monkeypatch.setattr(
        WebFileDownloadManager,
        "_instance",
        WebFileDownloadManager(secret="expert-avatar-test"),
    )
    image = b"x" * (1024 * 1024)
    inline = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
    packages: list[Path] = []
    for index in range(5):
        package = seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            f"expert-{index}",
            under=under,
            installed=True,
            extra_manifest={"avatar": "avatar.png"},
        )
        (package / "avatar.png").write_bytes(image)
        packages.append(package)
    if under == "resources":
        monkeypatch.setattr(
            catalog,
            "get_equipment_resources_agent_templates_dir",
            lambda: packages[0].parent,
        )

    cards = await catalog.list_agent_templates_with_hub({"filter": "local"})
    details = [await catalog.show_agent_template_with_hub(card["id"]) for card in cards]

    assert len(cards) == 5
    assert all(detail is not None for detail in details)
    before_bytes = len(json.dumps([dict(card, avatar=inline) for card in cards]).encode())
    after_bytes = len(json.dumps(cards).encode())
    assert before_bytes > 2 * 1024 * 1024
    assert after_bytes < 32 * 1024
    for card in [*cards, *details]:
        assert card["avatar"].startswith("/file-api/download?")
        token = parse_qs(urlsplit(card["avatar"]).query)["token"][0]
        claims = WebFileDownloadManager.get_instance().validate_token(token)
        assert claims is not None
        assert Path(claims["path"]).read_bytes() == image
    assert len(list((extension_workspace / ".cache" / "package-avatars").iterdir())) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("local_copy", [False, True])
@pytest.mark.parametrize("inline_image", [False, True])
async def test_hub_expert_avatars_and_local_fallback(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    local_copy: bool,
    inline_image: bool,
) -> None:
    monkeypatch.setattr(
        WebFileDownloadManager,
        "_instance",
        WebFileDownloadManager(secret="expert-avatar-test"),
    )
    image = b"hub-avatar"
    avatar = "data:image/webp;base64," + base64.b64encode(image).decode("ascii")
    if not inline_image:
        avatar = "https://example.test/avatar.webp"
    if local_copy:
        seed_package(extension_workspace, AGENT_TEMPLATES, "expert")
    hub = FakeHubAssetPort(
        replace(_item("expert", package_name="expert"), icon_uri=avatar)
    )

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)
    # Installed Hub details fill a missing local avatar from the Hub icon.
    if local_copy:
        catalog.hub_install_state_store(AGENT_TEMPLATES).upsert(
            HubInstallRecord(
                asset_id="expert",
                package_id="expert",
                kind="agent_template",
                version="1",
                checksum_sha256="",
                installed_at="2026-12-24T00:00:00Z",
            ),
        )
    detail = await catalog.show_agent_template_with_hub("expert", hub_port=hub)

    assert len(cards) == 1
    assert detail is not None
    for card in [cards[0], detail]:
        if inline_image:
            token = parse_qs(urlsplit(card["avatar"]).query)["token"][0]
            claims = WebFileDownloadManager.get_instance().validate_token(token)
            assert claims is not None
            assert Path(claims["path"]).read_bytes() == image
        else:
            assert card["avatar"] == avatar


@pytest.mark.asyncio
async def test_unpublished_hub_asset_cannot_be_shown_or_installed(
    extension_workspace: Path,
) -> None:
    hub = FakeHubAssetPort(
        replace(_item(), public_latest_version="")
    )
    downloader = FakeDownloader()

    with pytest.raises(ValueError, match="no public version"):
        await catalog.show_agent_template_with_hub("sales-expert", hub_port=hub)
    with pytest.raises(ValueError, match="no public version"):
        await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": "sales-expert"},
            hub_port=hub,
            downloader=downloader,
        )

    assert downloader.calls == 0


@pytest.mark.asyncio
async def test_plugin_package_uses_symmetric_hub_list_show_and_install(
    extension_workspace: Path,
) -> None:
    asset_id = "plugin-asset-uuid"
    hub = FakeHubAssetPort(
        _item(asset_id, "plugin", package_name="sales-plugin")
    )
    downloader = FakeDownloader()

    cards = await catalog.list_plugin_packages_with_hub({}, hub_port=hub)
    detail = await catalog.show_plugin_package_with_hub(
        asset_id, hub_port=hub, downloader=downloader
    )
    ok, payload = await catalog.install_equipment_from_hub_gated(
        "plugin_packages",
        {"id": asset_id},
        hub_port=hub,
        downloader=downloader,
    )

    assert [(card["id"], card["packageName"], card["source"]) for card in cards] == [
        (asset_id, "sales-plugin", "hub")
    ]
    assert detail is not None and detail["source"] == "hub"
    assert (ok, payload) == (True, {})
    assert catalog.is_plugin_allowed("sales-plugin") is True

    catalog.uninstall_plugin_package({"id": asset_id})

    assert catalog.is_plugin_allowed("sales-plugin") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "collection", "asset_id", "package_name"),
    [
        ("agent_template", "agent_templates", "expert-asset-uuid", "sales-expert"),
        ("plugin", "plugin_packages", "plugin-asset-uuid", "sales-plugin"),
    ],
)
async def test_hub_install_normalizes_camel_case_manifest(
    extension_workspace: Path,
    kind: str,
    collection: str,
    asset_id: str,
    package_name: str,
) -> None:
    hub = FakeHubAssetPort(_item(asset_id, kind, package_name=package_name))

    ok, payload = await catalog.install_equipment_from_hub_gated(
        collection,
        {"id": asset_id},
        hub_port=hub,
        downloader=CamelCaseManifestDownloader(),
    )

    assert (ok, payload) == (True, {})
    package_root = extension_workspace / "plugins" / collection / "local" / package_name
    manifest = json.loads((package_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_type"] == kind
    assert manifest["display_name"] == {"zh": "销售资产", "en": "Sales Asset"}
    assert manifest["display_description"] == {
        "zh": "分析销售数据",
        "en": "Analyze sales",
    }
    assert manifest["default_init_input"] == {
        "zh": "分析数据",
        "en": "Analyze data",
    }
    assert manifest["quick_inputs"] == [{"zh": "生成报告", "en": "Create report"}]
    expected_id_field = "name" if kind == "agent_template" else "id"
    assert manifest[expected_id_field] == package_name


@pytest.mark.asyncio
async def test_install_keeps_prepared_package_when_connectors_pending_and_reuses_it(
    monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
) -> None:
    hub = FakeHubAssetPort()
    downloader = FakeDownloader(connectors=("crm",))
    state = {"crm": "disconnected"}
    monkeypatch.setattr(catalog, "get_mcp_record", lambda name: {"state": state[name]})

    ok, payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": "sales-expert"},
        hub_port=hub,
        downloader=downloader,
    )

    assert ok is False
    assert payload["pending_connectors"] == ["crm"]
    assert downloader.calls == 1
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )
    assert local.is_dir()
    market = {
        entry["id"]: entry
        for entry in catalog.read_agent_template_marketplace_entries()
    }
    assert market["sales-expert"]["id"] == "sales-expert"
    assert market["sales-expert"]["source"] == "hub"
    assert market["sales-expert"]["installed"] is False
    assert market["sales-expert"]["update_time"] == 1_700_000_000_000

    state["crm"] = "connected"
    ok, payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": "sales-expert"},
        hub_port=hub,
        downloader=downloader,
    )

    assert (ok, payload) == (True, {})
    assert downloader.calls == 1
    assert hub.artifact_calls == 1
    market = {
        entry["id"]: entry
        for entry in catalog.read_agent_template_marketplace_entries()
    }
    assert market["sales-expert"]["installed"] is True
    assert market["sales-expert"]["source"] == "hub"
    # Installing must not replace the Hub content time with the install time.
    assert market["sales-expert"]["update_time"] == 1_700_000_000_000
    shown = catalog.show_agent_template("sales-expert")
    assert shown is not None
    assert shown["update_time"] == 1_700_000_000_000

    catalog.uninstall_agent_template({"id": "sales-expert"})
    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)

    assert [(card["id"], card["source"], card["installed"]) for card in cards] == [
        ("sales-expert", "hub", False)
    ]
    assert HubInstallStateStore(local.parent.parent).get("sales-expert") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "asset_id", "package_name", "show"),
    [
        (
            "agent_template",
            "expert-asset-uuid",
            "sales-expert",
            catalog.show_agent_template_with_hub,
        ),
        (
            "plugin",
            "plugin-asset-uuid",
            "sales-plugin",
            catalog.show_plugin_package_with_hub,
        ),
    ],
)
async def test_pending_hub_equipment_show_uses_remote_detail(
    monkeypatch: pytest.MonkeyPatch,
    extension_workspace: Path,
    kind: str,
    asset_id: str,
    package_name: str,
    show,
) -> None:
    hub = FakeHubAssetPort(_item(asset_id, kind, package_name=package_name))
    monkeypatch.setattr(catalog, "get_mcp_record", lambda _name: None)
    collection = "agent_templates" if kind == "agent_template" else "plugin_packages"

    ok, payload = await catalog.install_equipment_from_hub_gated(
        collection,
        {"id": asset_id},
        hub_port=hub,
        downloader=FakeDownloader(connectors=("crm",)),
    )

    assert ok is False and payload["pending_connectors"] == ["crm"]
    for identifier in (asset_id, package_name):
        card = await show(identifier, hub_port=hub)
        assert card is not None
        assert card["id"] == asset_id
        assert card["packageName"] == package_name
        assert card["displayName"] == {"zh": "销售专家", "en": "Sales Expert"}
        assert card["installed"] is False


@pytest.mark.asyncio
async def test_pending_hub_expert_files_are_previewable_by_uuid_or_package_name(
    monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    hub = FakeHubAssetPort(
        _item(asset_id, "agent_template", package_name=package_name)
    )
    monkeypatch.setattr(catalog, "get_mcp_record", lambda _name: None)
    ok, _payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": asset_id},
        hub_port=hub,
        downloader=FakeDownloader(connectors=("crm",)),
    )
    assert ok is False

    for identifier in (asset_id, package_name):
        tree = catalog.list_agent_template_files(identifier)
        assert any(entry["path"] == "manifest.json" for entry in tree)
        preview = catalog.read_agent_template_file(identifier, "manifest.json")
        assert preview["path"] == "manifest.json"


@pytest.mark.asyncio
async def test_installed_hub_expert_files_resolve_by_uuid_and_package_name(
    extension_workspace: Path,
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    hub = FakeHubAssetPort(
        _item(asset_id, "agent_template", package_name=package_name)
    )
    ok, payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": asset_id},
        hub_port=hub,
        downloader=FakeDownloader(),
    )
    assert (ok, payload) == (True, {})

    for identifier in (asset_id, package_name):
        tree = catalog.list_agent_template_files(identifier)
        assert any(entry["path"] == "manifest.json" for entry in tree)
        preview = catalog.read_agent_template_file(identifier, "manifest.json")
        assert preview["path"] == "manifest.json"


def test_hub_expert_files_preview_without_marketplace_entry(
    extension_workspace: Path,
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    package = (
        extension_workspace
        / "plugins"
        / "agent_templates"
        / "local"
        / package_name
    )
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": package_name}),
        encoding="utf-8",
    )
    HubInstallStateStore(package.parent.parent).upsert(
        HubInstallRecord(
            asset_id=asset_id,
            package_id=package_name,
            kind="agent_template",
            version="1.0.0",
            checksum_sha256="a" * 64,
            installed_at="2026-09-02T00:00:00Z",
        )
    )

    for identifier in (asset_id, package_name):
        tree = catalog.list_agent_template_files(identifier)
        assert any(entry["path"] == "manifest.json" for entry in tree)
        preview = catalog.read_agent_template_file(identifier, "manifest.json")
        assert preview["path"] == "manifest.json"


@pytest.mark.asyncio
async def test_remote_hub_expert_files_preview_without_installing(
    extension_workspace: Path,
) -> None:
    asset_id = "expert-asset-uuid"
    package_name = "sales-expert"
    hub = FakeHubAssetPort(
        _item(asset_id, "agent_template", package_name=package_name)
    )
    downloader = FakeDownloader()

    tree = await catalog.list_agent_template_files_with_hub(
        asset_id, hub_port=hub, downloader=downloader
    )
    preview = await catalog.read_agent_template_file_with_hub(
        asset_id, "manifest.json", hub_port=hub, downloader=downloader
    )

    assert any(entry["path"] == "manifest.json" for entry in tree)
    assert preview["path"] == "manifest.json"
    assert downloader.calls == 1
    assert hub.artifact_calls == 1
    assert await catalog.list_agent_templates() == []
    local = extension_workspace / "plugins" / "agent_templates" / "local"
    assert not local.exists() or not any(local.iterdir())
    hub_preview = extension_workspace / "plugins" / "agent_templates" / "hub_preview"
    assert not hub_preview.exists()


@pytest.mark.asyncio
async def test_remote_hub_expert_zip_preview_lists_nested_previewable_files(
    extension_workspace: Path,
) -> None:
    class NestedPreviewDownloader(FakeDownloader):
        async def download_bytes(self, artifact: HubResolvedDownload) -> bytes:
            self.calls += 1
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(
                    f"{artifact.package_name}/manifest.json",
                    json.dumps(self._manifest(artifact)),
                )
                archive.writestr(
                    f"{artifact.package_name}/persona/sales.md",
                    "# persona\napi_key: sk-preview-secret-12345678\n",
                )
                archive.writestr(
                    f"{artifact.package_name}/tools/secret.bin",
                    b"\x00\x01",
                )
                archive.writestr(
                    f"{artifact.package_name}/docs/guide.pdf",
                    b"%PDF-1.4",
                )
            return buffer.getvalue()

    asset_id = "expert-asset-uuid"
    hub = FakeHubAssetPort(
        _item(asset_id, "agent_template", package_name="sales-expert")
    )
    downloader = NestedPreviewDownloader()

    tree = await catalog.list_agent_template_files_with_hub(
        asset_id, hub_port=hub, downloader=downloader
    )
    preview = await catalog.read_agent_template_file_with_hub(
        asset_id, "persona/sales.md", hub_port=hub, downloader=downloader
    )
    pdf_preview = await catalog.read_agent_template_file_with_hub(
        asset_id, "docs/guide.pdf", hub_port=hub, downloader=downloader
    )

    assert any(entry["path"] == "manifest.json" for entry in tree)
    persona = next(entry for entry in tree if entry["path"] == "persona/")
    assert any(child["path"] == "persona/sales.md" for child in persona["children"])
    assert preview["content"].startswith("# persona")
    assert "sk-preview-secret-12345678" not in preview["content"]
    assert "******" in preview["content"]
    assert pdf_preview["content"] is None
    assert pdf_preview["download_url"].startswith("data:application/pdf;base64,")
    assert downloader.calls == 1
    assert not (
        extension_workspace / "plugins" / "agent_templates" / "hub_preview"
    ).exists()


@pytest.mark.asyncio
async def test_local_expert_file_preview_does_not_query_hub(
    extension_workspace: Path,
) -> None:
    package = (
        extension_workspace
        / "plugins"
        / "agent_templates"
        / "local"
        / "sales-expert"
    )
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps({"package_type": "agent_template", "name": "sales-expert"}),
        encoding="utf-8",
    )
    hub = PortOnlyHub()
    downloader = FakeDownloader()

    tree = await catalog.list_agent_template_files_with_hub(
        "sales-expert", hub_port=hub, downloader=downloader
    )
    preview = await catalog.read_agent_template_file_with_hub(
        "sales-expert", "manifest.json", hub_port=hub, downloader=downloader
    )

    assert any(entry["path"] == "manifest.json" for entry in tree)
    assert preview["content"]
    assert downloader.calls == 0


@pytest.mark.asyncio
async def test_invalid_hub_manifest_leaves_no_partial_package_or_state(
    extension_workspace: Path,
) -> None:
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )

    with pytest.raises(ValueError, match="package id mismatch"):
        await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": "sales-expert"},
            hub_port=FakeHubAssetPort(),
            downloader=WrongIdDownloader(),
        )

    assert not local.exists()
    assert HubInstallStateStore(local.parent.parent).get("sales-expert") is None
    assert catalog.read_agent_template_marketplace_entries() == []


@pytest.mark.asyncio
async def test_marketplace_write_failure_removes_prepared_hub_package(
    monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
) -> None:
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )

    def fail_marketplace_write(*_args, **_kwargs) -> None:
        raise OSError("marketplace unavailable")

    monkeypatch.setattr(
        catalog, "upsert_agent_template_marketplace_entry", fail_marketplace_write
    )

    with pytest.raises(OSError, match="marketplace unavailable"):
        await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": "sales-expert"},
            hub_port=FakeHubAssetPort(),
            downloader=FakeDownloader(),
        )

    assert not local.exists()
    assert HubInstallStateStore(local.parent.parent).get("sales-expert") is None


@pytest.mark.asyncio
async def test_hub_asset_uuid_remains_external_while_package_name_drives_runtime(
    extension_workspace: Path,
) -> None:
    asset_id = "482becff9f044ba9bad9caef2e43b539"
    hub = FakeHubAssetPort(
        _item(asset_id, "agent_template", package_name="sales-expert")
    )
    local = (
        extension_workspace / "plugins" / "agent_templates" / "local" / "sales-expert"
    )

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)
    ok, payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": asset_id},
        hub_port=hub,
        downloader=FakeDownloader(),
    )
    detail = await catalog.show_agent_template_with_hub(asset_id, hub_port=hub)

    assert cards[0]["id"] == asset_id
    assert cards[0]["packageName"] == "sales-expert"
    assert (ok, payload) == (True, {})
    assert local.is_dir()
    assert detail is not None
    assert detail["id"] == asset_id
    assert detail["packageName"] == "sales-expert"
    assert catalog.is_agent_template_installed("sales-expert") is True
    record = HubInstallStateStore(local.parent.parent).get(asset_id)
    assert record is not None and record.package_id == "sales-expert"

    catalog.uninstall_agent_template({"id": asset_id})

    assert not local.exists()
    assert HubInstallStateStore(local.parent.parent).get(asset_id) is None
    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)
    assert [(card["id"], card["installed"]) for card in cards] == [
        (asset_id, False)
    ]

@pytest.mark.asyncio
@pytest.mark.parametrize("shelf_available", [False, True])
@pytest.mark.parametrize("failure_stage", [None, "resolve", "download", "validation"])
async def test_hub_install_preserves_built_in_copy_when_aliasing(
    extension_workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shelf_available: bool,
    failure_stage: str | None,
) -> None:
    """A same-named Hub install must not delete an existing built_in copy."""
    if shelf_available:
        # A discoverable shelf without this package is still not permission to delete it.
        shelf = tmp_path / "resources" / "agent_templates"
        shelf.mkdir(parents=True)
        monkeypatch.setattr(
            catalog, "get_equipment_resources_agent_templates_dir", lambda: shelf
        )

    asset_id = "8c5a4c8a1bf0484a8027af89e12d13d4"
    hub = FakeHubAssetPort(_item(asset_id, "agent_template", package_name="sales-expert"))
    root = extension_workspace / "plugins" / "agent_templates"
    existing = root / "built_in" / "sales-expert"
    existing.mkdir(parents=True)
    manifest = existing / "manifest.json"
    manifest.write_text(
        json.dumps({"package_type": "agent_template", "name": "sales-expert"}),
        encoding="utf-8",
    )
    sentinel = existing / "user-note.txt"
    sentinel.write_text("Keep the existing package", encoding="utf-8")
    original_manifest = manifest.read_bytes()
    catalog.upsert_agent_template_marketplace_entry("sales-expert", installed=True, source="builtin")
    original_entries = catalog.read_agent_template_marketplace_entries()
    downloader = FakeDownloader()

    if failure_stage == "resolve":
        async def fail_resolve(_request: object) -> HubResolvedDownload:
            raise OSError("resolve failed")

        monkeypatch.setattr(hub, "resolve_download", fail_resolve)
    elif failure_stage == "download":
        async def fail_download(_artifact: HubResolvedDownload, _destination: Path) -> None:
            raise OSError("download failed")

        monkeypatch.setattr(downloader, "download_and_extract", fail_download)
    elif failure_stage == "validation":
        downloader = WrongIdDownloader()

    if failure_stage is None:
        ok, payload = await catalog.install_equipment_from_hub_gated(
            "agent_templates", {"id": asset_id}, hub_port=hub, downloader=downloader
        )
        assert (ok, payload) == (True, {})
        assert (root / "local" / "sales-expert-2").is_dir()
        assert catalog.is_agent_template_installed("sales-expert-2") is True
        record = HubInstallStateStore(root).get(asset_id)
        assert record is not None and record.package_id == "sales-expert-2"
    else:
        message = "package id mismatch" if failure_stage == "validation" else f"{failure_stage} failed"
        with pytest.raises((OSError, ValueError), match=message):
            await catalog.install_equipment_from_hub_gated(
                "agent_templates", {"id": asset_id}, hub_port=hub, downloader=downloader
            )
        assert not (root / "local" / "sales-expert-2").exists()
        assert HubInstallStateStore(root).get(asset_id) is None

    # Read both disk and marketplace state independently of the install result.
    assert manifest.read_bytes() == original_manifest
    assert sentinel.read_text(encoding="utf-8") == "Keep the existing package"
    entries = catalog.read_agent_template_marketplace_entries()
    assert [entry for entry in entries if entry["id"] == "sales-expert"] == original_entries
    assert not (root / "local" / "sales-expert").exists()


@pytest.mark.asyncio
async def test_expert_catalog_keeps_hub_card_with_same_named_local_package(extension_workspace):
    local = extension_workspace / 'plugins' / 'agent_templates' / 'local' / 'sales-expert'
    local.mkdir(parents=True)
    (local / 'manifest.json').write_text(json.dumps({'package_type': 'agent_template', 'name': 'sales-expert'}))
    catalog.upsert_agent_template_marketplace_entry('sales-expert', installed=True, source='local')
    hub = FakeHubAssetPort(_item(asset_id='remote-expert-id', package_name='sales-expert'))
    cards = await catalog.list_agent_templates_with_hub({'filter': 'builtin+hub'}, hub_port=hub)
    assert [(c['id'], c['source']) for c in cards] == [('remote-expert-id', 'hub')]
    assert cards[0]['avatar'] == hub.item.icon_uri
    # A matching name alone does not prove the local copy was installed from Hub.
    assert cards[0]['installed'] is False
    mine = await catalog.list_agent_templates_with_hub({'filter': 'mine'}, hub_port=hub)
    assert [(c['id'], c['source']) for c in mine] == [('sales-expert', 'local')]


_HIDDEN_EXPERT = "794db1bfe8884d6897d62d3584894a59"
_HIDDEN_GROUP = "32c223d69b834c35b40bc3935c6f9f67"


class _CatalogPairHub:
    def __init__(self, kind: str, hidden_id: str) -> None:
        self.kind = kind
        self.hidden_id = hidden_id
        self.artifact_calls = 0
        self.queries = 0
        self.items = (
            _item("sales-expert", kind=kind),
            _item(hidden_id, kind=kind),
        )

    async def search_assets(self, request) -> HubSearchPage:
        return HubSearchPage(
            items=self.items, total=len(self.items), page=request.page, page_size=100
        )

    async def query_asset(self, request) -> HubAssetDetail:
        self.queries += 1
        item = next(entry for entry in self.items if entry.asset_id == request.asset_id)
        return HubAssetDetail(
            kind=item.kind,
            asset_id=item.asset_id,
            version=item.public_latest_version,
            display_name=item.display_name,
            short_description=item.short_description,
            detail_description="远端详情",
            icon_uri=item.icon_uri,
            tags=item.tags,
            package_name=item.package_name,
        )

    async def resolve_download(self, request) -> HubResolvedDownload:
        self.artifact_calls += 1
        item = next(entry for entry in self.items if entry.asset_id == request.asset_id)
        return HubResolvedDownload(
            kind=item.kind,
            asset_id=item.asset_id,
            version=item.public_latest_version,
            download_url="https://downloads.example.test/package.zip",
            checksum_sha256="a" * 64,
            package_name=item.package_name,
        )


def _allow_hidden_and_sales():
    return bind_request_subject(
        {
            "expert_packages": [
                {"kind": "agent_template", "id": "sales-expert"},
                {"kind": "agent_template", "id": _HIDDEN_EXPERT},
                {"kind": "agent_group", "id": "sales-expert"},
                {"kind": "agent_group", "id": _HIDDEN_GROUP},
            ]
        }
    )


@pytest.mark.asyncio
async def test_personal_catalog_keeps_connector_dependent_experts(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    hub = _CatalogPairHub("agent_template", _HIDDEN_EXPERT)

    cards = await catalog.list_agent_templates_with_hub({}, hub_port=hub)

    assert {card["id"] for card in cards} == {"sales-expert", _HIDDEN_EXPERT}


@pytest.mark.asyncio
async def test_enterprise_catalog_omits_connector_dependent_experts(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    template_hub = _CatalogPairHub("agent_template", _HIDDEN_EXPERT)

    with _allow_hidden_and_sales():
        templates = await catalog.list_agent_templates_with_hub({}, hub_port=template_hub)
    groups = catalog._omit_enterprise_hidden_cards(
        [{"id": "sales-expert"}, {"id": _HIDDEN_GROUP}]
    )

    assert [card["id"] for card in templates] == ["sales-expert"]
    assert [card["id"] for card in groups] == ["sales-expert"]


@pytest.mark.asyncio
async def test_enterprise_show_hides_connector_dependent_packages(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    expert_hub = _CatalogPairHub("agent_template", _HIDDEN_EXPERT)
    group_hub = _CatalogPairHub("agent_group", _HIDDEN_GROUP)

    assert await catalog.show_agent_template_with_hub(_HIDDEN_EXPERT, hub_port=expert_hub) is None
    assert await catalog.show_agent_group_with_hub(_HIDDEN_GROUP, hub_port=group_hub) is None
    assert expert_hub.queries == 0
    assert group_hub.queries == 0


@pytest.mark.asyncio
async def test_personal_show_keeps_connector_dependent_packages(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    expert_hub = FakeHubAssetPort(_item(_HIDDEN_EXPERT, "agent_template"))

    expert = await catalog.show_agent_template_with_hub(
        _HIDDEN_EXPERT, hub_port=expert_hub, downloader=FakeDownloader()
    )
    kept = catalog._omit_enterprise_hidden_cards(
        [{"id": "sales-expert"}, {"id": _HIDDEN_GROUP}]
    )

    assert expert is not None and expert["id"] == _HIDDEN_EXPERT
    assert {card["id"] for card in kept} == {"sales-expert", _HIDDEN_GROUP}


@pytest.mark.asyncio
async def test_enterprise_install_rejects_connector_dependent_packages_before_download(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    expert_hub = FakeHubAssetPort(_item(_HIDDEN_EXPERT, "agent_template"))
    group_hub = FakeHubAssetPort(_item(_HIDDEN_GROUP, "agent_group"))
    expert_downloader = FakeDownloader()
    group_downloader = FakeDownloader()

    ok, payload = await catalog.install_equipment_from_hub_gated(
        "agent_templates",
        {"id": _HIDDEN_EXPERT},
        hub_port=expert_hub,
        downloader=expert_downloader,
    )

    with pytest.raises(ValueError, match="package not available"):
        await catalog.install_agent_group_with_hub(
            {"id": _HIDDEN_GROUP},
            hub_port=group_hub,
            downloader=group_downloader,
        )

    assert ok is False
    assert payload["error"] == f"package not available: {_HIDDEN_EXPERT}"
    assert expert_downloader.calls == 0
    assert group_downloader.calls == 0
    assert expert_hub.artifact_calls == 0
    assert group_hub.artifact_calls == 0


@pytest.mark.asyncio
async def test_personal_install_still_downloads_connector_dependent_expert(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del extension_workspace
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    hub = FakeHubAssetPort(_item(_HIDDEN_EXPERT, "agent_template", package_name="harmonyos-app-expert"))
    downloader = FakeDownloader()

    try:
        ok, payload = await catalog.install_equipment_from_hub_gated(
            "agent_templates",
            {"id": _HIDDEN_EXPERT},
            hub_port=hub,
            downloader=downloader,
        )
    except Exception as exc:
        assert "package not available" not in str(exc)
    else:
        assert (ok, payload) == (True, {})
    assert downloader.calls == 1
@pytest.mark.asyncio
async def test_read_public_readme_prefers_package_root() -> None:
    class Transport:
        def __init__(self) -> None:
            self.requests: list[dict | None] = []

        async def get_data(self, path, *, params=None):
            self.requests.append(params)
            if params is None:
                return {
                    "files": [
                        {"path": "docs/README.md"},
                        {"path": "README.md"},
                        {"path": "skills/demo/README.md"},
                    ]
                }
            return {"content": f"content:{params['with_content']}"}

    from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient

    transport = Transport()
    client = HubClient(transport=transport)
    text = await client.read_public_readme("asset-1", "1.0.0")

    # Nested READMEs describe sub-assets; the package-root file wins.
    assert text == "content:README.md"



def _seed_replaceable_plugin() -> Path:
    package = catalog.get_local_root("plugin_packages") / "sales-plugin"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(json.dumps({
        "package_type": "plugin", "id": "sales-plugin", "version": "9.0.0",
    }), encoding="utf-8")
    (package / "local.txt").write_text("user changes", encoding="utf-8")
    catalog.upsert_plugin_marketplace_entry("sales-plugin", installed=True, source="local")
    return package


async def _request_plugin_replacement(options: dict | None = None, **kwargs):
    return await catalog.install_equipment_from_hub_gated(
        "plugin_packages", {"id": "plugin-asset-uuid", **(options or {})},
        hub_port=FakeHubAssetPort(_item("plugin-asset-uuid", "plugin", package_name="sales-plugin")),
        downloader=kwargs.pop("downloader", FakeDownloader()), **kwargs,
    )


@pytest.mark.asyncio
async def test_local_plugin_replacement_requires_confirmation(extension_workspace):
    package = _seed_replaceable_plugin()
    downloader = FakeDownloader()
    ok, payload = await _request_plugin_replacement(downloader=downloader)
    assert not ok and payload["error_code"] == "PLUGIN_LOCAL_CONFLICT"
    assert payload["conflict"]["local_version"] == "9.0.0"
    assert payload["conflict"]["hub_version"] == "1.2.3"
    assert downloader.calls == 0
    assert (package / "local.txt").read_text() == "user changes"
    assert not package.with_name("sales-plugin-2").exists()


@pytest.mark.asyncio
async def test_confirmed_replacement_keeps_identity_and_is_idempotent(extension_workspace):
    package = _seed_replaceable_plugin()
    bank = extension_workspace / ".ttse" / "code" / "bank.json"
    bank.parent.mkdir(parents=True)
    bank.write_text("experience", encoding="utf-8")
    _, response = await _request_plugin_replacement()
    options = {"replace_local": True, "local_fingerprint": response["conflict"]["local_fingerprint"]}
    ok, payload = await _request_plugin_replacement(options)
    assert ok and payload["replaced"]
    assert not (package / "local.txt").exists()
    assert json.loads((package / "manifest.json").read_text())["version"] == "1.2.3"
    assert not package.with_name("sales-plugin-2").exists()
    record = catalog.hub_install_state_store("plugin_packages").get("plugin-asset-uuid")
    assert record.package_id == "sales-plugin"
    assert catalog.is_plugin_allowed("sales-plugin")
    assert bank.read_text() == "experience"
    assert (await _request_plugin_replacement())[0]


@pytest.mark.asyncio
async def test_local_changes_require_new_confirmation(extension_workspace):
    package = _seed_replaceable_plugin()
    _, response = await _request_plugin_replacement()
    (package / "local.txt").write_text("changed", encoding="utf-8")
    ok, payload = await _request_plugin_replacement({
        "replace_local": True, "local_fingerprint": response["conflict"]["local_fingerprint"],
    })
    assert not ok and payload["error_code"] == "PLUGIN_LOCAL_CONFLICT"
    assert payload["conflict"]["local_fingerprint"] != response["conflict"]["local_fingerprint"]
    assert (package / "local.txt").read_text() == "changed"


@pytest.mark.asyncio
async def test_active_plugin_blocks_replacement(extension_workspace):
    from jiuwenswarm.server.runtime.plugin_package_lifecycle import use_plugins

    package = _seed_replaceable_plugin()
    _, response = await _request_plugin_replacement()
    with use_plugins(["sales-plugin"]):
        ok, payload = await _request_plugin_replacement({
            "replace_local": True, "local_fingerprint": response["conflict"]["local_fingerprint"],
        })
    assert not ok and payload["error_code"] == "PLUGIN_REPLACEMENT_BUSY"
    assert (package / "local.txt").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["download", "validation", "commit", "provenance"])
async def test_plugin_replacement_failure_preserves_old_state(extension_workspace, monkeypatch, failure):
    package = _seed_replaceable_plugin()
    _, response = await _request_plugin_replacement()
    marketplace = catalog.marketplace_path("plugin_packages")
    original = marketplace.read_bytes()
    async def fail_download(*args):
        raise RuntimeError("download failed")
    def fail(*args, **kwargs):
        raise RuntimeError("injected failure")
    downloader = FakeDownloader()
    if failure == "download":
        monkeypatch.setattr(downloader, "download_and_extract", fail_download)
    elif failure == "validation":
        monkeypatch.setattr(catalog, "_validate_package_manifest", fail)
    elif failure == "commit":
        monkeypatch.setattr(catalog, "install_equipment_gated", fail)
    else:
        original_upsert = HubInstallStateStore.upsert
        def fail_live_upsert(self, record):
            if self.path == catalog.hub_install_state_store("plugin_packages").path:
                raise RuntimeError("provenance failed")
            original_upsert(self, record)
        monkeypatch.setattr(HubInstallStateStore, "upsert", fail_live_upsert)
    with pytest.raises(RuntimeError):
        await _request_plugin_replacement({
            "replace_local": True, "local_fingerprint": response["conflict"]["local_fingerprint"],
        }, downloader=downloader)
    assert (package / "local.txt").read_text() == "user changes"
    assert marketplace.read_bytes() == original
    assert catalog.hub_install_state_store("plugin_packages").get("plugin-asset-uuid") is None


def test_replacement_reservation_blocks_new_turn_and_releases():
    from jiuwenswarm.server.runtime.plugin_package_lifecycle import (
        PluginPackageBusy, replace_plugin, use_plugins,
    )
    with replace_plugin("replacement-test"):
        with pytest.raises(PluginPackageBusy):
            with use_plugins(["replacement-test"]):
                pytest.fail("a replacement cannot admit a new turn")
    with use_plugins(["replacement-test"]):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["local", "built_in", "resources"])
async def test_existing_plugin_install_does_not_query_hub(extension_workspace, monkeypatch, tmp_path, source):
    _seed_replaceable_plugin()
    if source == "resources":
        root = tmp_path / "resources"
        package = root / "offline-plugin"
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(json.dumps({
            "package_type": "plugin", "id": "offline-plugin", "version": "1.0.0",
        }), encoding="utf-8")
        monkeypatch.setattr(catalog, "get_equipment_resources_plugin_packages_dir", lambda: root)
    else:
        seed_package(extension_workspace, "plugin_packages", "offline-plugin", under=source,
                     extra_manifest={"id": "offline-plugin", "version": "1.0.0"})
    hub = FakeHubAssetPort()
    hub.query_asset = AsyncMock(side_effect=TimeoutError("Hub unavailable"))

    ok, payload = await catalog.install_equipment_from_hub_gated(
        "plugin_packages", {"id": "offline-plugin"}, hub_port=hub,
    )

    assert (ok, payload) == (True, {})
    hub.query_asset.assert_not_awaited()
    assert catalog.is_plugin_allowed("offline-plugin")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["stale", "backup", "exchange", "commit", "provenance", "success"])
async def test_replacement_restores_live_selection_after_failure(extension_workspace, monkeypatch, failure):
    package = _seed_replaceable_plugin()
    _, response = await _request_plugin_replacement()
    live = ["old-plugin"]
    restored = []
    original_replace = Path.replace
    marketplace = catalog.marketplace_path("plugin_packages")
    original_marketplace = marketplace.read_bytes()

    async def before_replace(package_id):
        assert package_id == "sales-plugin"
        live.clear()
        if failure == "stale":
            (package / "local.txt").write_text("edited during detach", encoding="utf-8")

        async def restore():
            restored.append((package / "local.txt").read_text(encoding="utf-8"))
            live.append("old-plugin")
        return restore

    def replace(path, target):
        should_fail = failure == "backup" and path == package
        should_fail = should_fail or (
            failure == "exchange" and target == package and path.parent.name.startswith(".plugin-replacement-")
        )
        if should_fail:
            raise OSError("injected swap failure")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", replace)
    if failure == "commit":
        monkeypatch.setattr(catalog, "install_equipment_gated", lambda *args: (False, {}))
    elif failure == "provenance":
        original_upsert = HubInstallStateStore.upsert

        def fail_live_upsert(store, record):
            if store.path == catalog.hub_install_state_store("plugin_packages").path:
                raise RuntimeError("injected provenance failure")
            return original_upsert(store, record)

        monkeypatch.setattr(HubInstallStateStore, "upsert", fail_live_upsert)
    options = {"replace_local": True, "local_fingerprint": response["conflict"]["local_fingerprint"]}
    if failure in {"stale", "success"}:
        ok, payload = await _request_plugin_replacement(options, before_replace=before_replace)
        assert ok is (failure == "success")
        if not ok:
            assert payload["error_code"] == "PLUGIN_REPLACEMENT_STALE"
    else:
        with pytest.raises((OSError, RuntimeError)):
            await _request_plugin_replacement(options, before_replace=before_replace)
    if failure == "success":
        assert live == []
        assert restored == []
    else:
        expected = "edited during detach" if failure == "stale" else "user changes"
        assert restored == [expected]
        assert live == ["old-plugin"]
        assert marketplace.read_bytes() == original_marketplace
        assert catalog.hub_install_state_store("plugin_packages").get("plugin-asset-uuid") is None


def test_catalog_refresh_timeout_covers_default_transport_timeout() -> None:
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache
    from jiuwenswarm.server.runtime.marketplace.hub_client import _DEFAULT_HUB_TIMEOUT

    assert hub_catalog_cache.HUB_CATALOG_REFRESH_TIMEOUT >= _DEFAULT_HUB_TIMEOUT
