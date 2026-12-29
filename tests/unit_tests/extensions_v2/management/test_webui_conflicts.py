# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebUI diagnostics through the managed startup, publication and V2 request paths."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from agent_gateway.common.extension_packages import PreparedPackages

from jiuwenswarm.common import extension_config, paths
from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import installation, webui_loading
from jiuwenswarm.extensions_v2.management import adapter, containers
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package
from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetDetail

from .support import archive_package, browser_zip, make_bus, write_package


class Workspace:
    """Use separate Web and AgentServer startup entries sharing a real installation record."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.install = root / "extension_pkgs"
        self.shipped = root / "shipped"
        self.shipped.mkdir()
        self.report = root / "extension" / "report.yaml"
        self.store = ExtensionInstallState.for_install_dir(self.install)
        self.publisher = WebUIPackageManager(root, host_version="1.0.0")
        self.adapter = adapter.PackageManagementAdapter()
        self.manager: ExtensionManager | None = None
        self.locks = {}
        monkeypatch.setattr(installation, "_usage_locks", self.locks)
        monkeypatch.setattr(installation, "get_runtime_version", lambda: "1.0.0")
        monkeypatch.setattr(extension_config, "get_builtin_package_dirs", lambda: (self.shipped, None))
        monkeypatch.setattr(extension_config, "builtin_exclusions", frozenset)
        monkeypatch.setattr(extension_config, "resolve_install_dir", lambda: self.install)
        monkeypatch.setattr(extension_config, "resolve_extension_data_dir", lambda: self.report.parent)
        monkeypatch.setattr(extension_config, "resolve_install_report_path", lambda: self.report)
        monkeypatch.setattr(paths, "get_builtin_extension_pkgs_dir", lambda: root / "builtin_extension_pkgs")
        monkeypatch.setattr(containers, "_webui_publisher", lambda: self.publisher)
        monkeypatch.setattr(containers, "_WEBUI_LIFECYCLE", asyncio.Lock())
        monkeypatch.setattr(webui_loading, "resolve_install_dir", lambda: self.install)
        monkeypatch.setattr(webui_loading, "resolve_extension_data_dir", lambda: self.report.parent)
        monkeypatch.setattr(adapter, "get_extension_manager", lambda: self.manager)
        monkeypatch.setattr(adapter, "resolve_install_dir", lambda: self.install)
        monkeypatch.setattr(adapter, "resolve_examples_dir", lambda: root / "examples")
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
        monkeypatch.setenv(installation.STARTUP_ENV, "")

    async def start(self, *, web_first: bool = True) -> None:
        data = await installation.prepare_packages()
        if web_first:
            await webui_loading.publish_webui_packages(data)
        self.manager = ExtensionManager(self.install, report_path=self.report)
        await self.manager.init(make_bus())
        await self.manager.load_installed()
        if not web_first:
            await webui_loading.publish_webui_packages(data)

    async def stop(self) -> None:
        await containers.cancel_retries()
        if self.manager is not None:
            await self.manager.shutdown()
            self.manager = None
        for lock in self.locks.values():
            lock.release()
        self.locks.clear()

    async def request(self, method: ReqMethod, params: dict[str, Any], *, ok: bool = True) -> dict[str, Any]:
        result = await self.adapter.handle(AgentRequest(
            request_id="test", channel_id="web", req_method=method, params=params, metadata={},
            agent_ref=AgentRef.default(),
        ))
        assert result.ok is ok, result.payload
        return result.payload

    async def upload(self, source: Path, *, ok: bool = True) -> dict[str, Any]:
        return await self.request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)}, ok=ok)

    async def issues(self, locale: str = "zh") -> list[dict[str, Any]]:
        result = await self.request(ReqMethod.EXTENSIONS_V2_QUERY, {"conflicts": True, "locale": locale})
        return result["conflicts"]

    async def groups(self, locale: str = "zh") -> list[dict[str, Any]]:
        result = await self.request(ReqMethod.EXTENSIONS_V2_QUERY, {"conflict_groups": True, "locale": locale})
        return result["conflicts"]

    async def resolve_group(self, group: dict[str, Any], *uninstall: str, ok: bool = True) -> dict[str, Any]:
        return await self.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "cycle_id": group["id"], "enable": False, "uninstall_ids": list(uninstall),
        }, ok=ok)

    async def choose(self, issue: dict[str, Any], key: str, action: str, *, ok: bool = True) -> dict[str, Any]:
        return await self.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "package_id": key, "issue_id": issue["id"], "enable": False, "conflict_action": action,
        }, ok=ok)

    def published(self, key: str, version: str = "1.0.0") -> bool:
        return published_package(self.publisher.publication, key, version) is not None


@pytest.fixture
async def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Workspace]:
    host = Workspace(tmp_path, monkeypatch)
    try:
        yield host
    finally:
        await host.stop()


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, tuple[str, str, Path]]]:
    """Serve real archives while keeping the Hub metadata independent of their contents."""
    assets: dict[str, tuple[str, str, Path]] = {}
    downloads: list[Path] = []

    async def lookup(asset_id: str, version: str) -> HubAssetDetail:
        name, advertised, _ = assets[asset_id]
        return HubAssetDetail(
            kind="system_plugin", asset_id=asset_id, version=advertised, package_name=name, display_name=name,
            short_description="", detail_description="", icon_uri="", tags=(), update_time=123,
        )

    async def download(detail: HubAssetDetail, destination: Path) -> Path:
        downloads.append(destination)
        return shutil.copyfile(assets[detail.asset_id][2], destination)

    monkeypatch.setattr(adapter, "get_hub_system_plugin", lookup)
    monkeypatch.setattr(adapter, "download_system_plugin_archive", download)
    yield assets
    assert not any(path.parent.exists() for path in downloads)


@pytest.mark.asyncio
@pytest.mark.parametrize("web_first", [True, False])
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_startup_conflict_precedes_publication_and_survives_restart(
    workspace: Workspace, web_first: bool, action: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    root = w.install / "calendar" / "1.0.0"
    shutil.unpack_archive(browser_zip(w.root, "calendar", dependency="date"), root)
    shutil.unpack_archive(browser_zip(w.root, "healthy"), w.install / "healthy" / "1.0.0")
    await installation.prepare_packages()
    diagnostics = PreparedPackages(w.install).diagnostics(w.report)
    before, = diagnostics.public_issues("zh")
    assert before["options"] == ["calendar"] and diagnostics.startup_pending()
    await w.start(web_first=web_first)
    assert await w.issues() == [before]
    assert w.published("healthy") and not w.published("calendar")
    assert w.store.get("calendar").status == "pending"
    fresh = browser_zip(w.root, "another")
    rejected = await w.upload(fresh, ok=False)
    assert rejected == {"error": "请先处理启动时发现的插件冲突。"}
    assert not w.store.get("another")
    await w.stop()
    monkeypatch.setenv(installation.STARTUP_ENV, "second-launch")
    await w.start(web_first=not web_first)
    assert await w.issues() == [before]
    await w.choose(before, "calendar", action)
    assert not diagnostics.startup_pending()
    assert await w.issues() == []
    assert root.exists() == (action == "disable")
    if action == "disable":
        assert w.store.get("calendar").status == "disabled"
        assert "enable" not in json.loads((root / "manifest.json").read_text())
    assert w.published("healthy")
    await w.upload(fresh)
    assert w.published("another")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_upgrade_preserves_the_published_version(workspace: Workspace, action: str) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "calendar"))
    target = browser_zip(w.root, "calendar", "2.0.0", dependency="date", enabled=False)
    result = await w.upload(target)
    operation, = result["pending_packages"]
    assert operation["operation_id"]
    assert not (w.install / "calendar" / "2.0.0").exists()
    issue, = await w.issues()
    english, = await w.issues("en")
    assert issue["id"] == english["id"] and issue["domain"] == "webui"
    assert "未找到" in issue["message"] and "not found" in english["message"]
    assert "code" not in issue
    await w.upload(browser_zip(w.root, "independent"))
    assert w.published("independent")
    await w.choose(issue, "calendar", action)
    assert not await w.issues()
    assert w.published("calendar") and not w.published("calendar", "2.0.0")
    assert w.store.get("calendar").version == "1.0.0"
    upgraded = w.store.get("calendar", "2.0.0")
    if action == "disable":
        assert upgraded and not upgraded.enabled and upgraded.status == "disabled"
    else:
        assert upgraded is None
        assert operation["operation_id"] in w.manager.cancelled_conflict_operations()
    await w.choose(issue, "calendar", "uninstall", ok=False)
    assert w.published("calendar")


@pytest.mark.asyncio
@pytest.mark.parametrize("case,reason", [
    ("host", "宿主版本"),
    ("missing", "未找到"),
    ("disabled", "尚未开启"),
    ("version", "0.5.0"),
    ("self", "依赖自身"),
])
async def test_upload_then_enable_checks_every_condition(
    workspace: Workspace, case: str, reason: str,
) -> None:
    w = workspace
    await w.start()
    if case in {"disabled", "version"}:
        await w.upload(browser_zip(w.root, "date", "0.5.0"))
        if case == "disabled":
            await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "date", "enable": False})
    host = ">=2.0.0" if case == "host" else ""
    dependency = {"host": "", "self": "calendar"}.get(case, "date")
    result = await w.upload(browser_zip(w.root, "calendar", dependency=dependency, host=host))
    assert result["pending_conflict"] and not result["reports"]
    assert result["pending_package_ids"] == ["calendar"]
    issue, = await w.issues()
    assert reason in issue["message"]
    assert issue["options"] == ["calendar"]
    await w.choose(issue, "calendar", "disable")
    record = w.store.get("calendar")
    assert record.status == "disabled" and not record.enabled
    assert await w.issues() == []
    request = {"package_id": "calendar", "enable": True}
    attempt = await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, request)
    assert attempt["pending_conflict"] and w.store.get("calendar") == record
    pending, = await w.issues()
    assert reason in pending["message"]
    await w.choose(pending, "calendar", "disable")
    assert w.store.get("calendar") == record
    batch = await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_ids": ["calendar"], "enable": True})
    assert batch["results"][0]["pending_conflict"]
    pending, = await w.issues()
    await w.choose(pending, "calendar", "uninstall")
    assert not await w.issues()
    assert not w.store.get("calendar")
    assert not Path(record.install_path).exists()


@pytest.mark.asyncio
async def test_batch_installs_providers_first_and_reports_in_request_order(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    sources = [
        browser_zip(w.root, "calendar", dependency="date"),
        browser_zip(w.root, "date", dependency="number"),
        browser_zip(w.root, "number"),
    ]
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": list(map(str, sources))})
    assert not result.get("pending_conflict")
    assert [row["package_id"] for row in result["reports"]] == ["calendar", "date", "number"]
    assert all(w.published(name) for name in ("calendar", "date", "number"))
    assert not await w.issues()


@pytest.mark.asyncio
async def test_hub_batch_returns_each_requested_version_after_reordering(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]],
) -> None:
    w = workspace
    await w.start()
    hub["calendar-card"] = ("calendar", "1.0.0", browser_zip(w.root, "calendar", dependency="date"))
    hub["first"] = ("date", "1.0.0", browser_zip(w.root, "date"))
    hub["second"] = ("date", "2.0.0", browser_zip(w.root, "date", "2.0.0"))
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["calendar-card", "first", "second"]})
    assert [(item["bundleId"], item["version"]) for item in result["bundles"]] == [
        ("calendar", "1.0.0"), ("date", "1.0.0"), ("date", "2.0.0"),
    ]
    assert [row["package_id"] for row in result["reports"]] == ["calendar", "date", "date"]
    assert w.store.get("date", "1.0.0").asset_id == "first"
    assert w.store.get("date", "2.0.0").asset_id == "second"
    assert w.published("calendar") and w.published("date", "2.0.0")


@pytest.mark.asyncio
async def test_installed_package_and_market_alias_keep_distinct_request_slots(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    await w.start()
    hub["asset-date"] = ("date", "1.0.0", browser_zip(w.root, "date"))
    hub["asset-calendar"] = ("calendar", "1.0.0", browser_zip(w.root, "calendar", dependency="date"))
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["asset-date"]})
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "date", "enable": False})
    installs = AsyncMock(wraps=containers.install_sources)
    monkeypatch.setattr(containers, "install_sources", installs)
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {
        "package_ids": ["asset-calendar", "date", "asset-date", "date"], "version": "1.0.0",
    })
    assert [call.kwargs["asset_id"] for call in installs.await_args_list] == [
        "asset-date", "asset-date", "asset-calendar",
    ]
    assert [row["package_id"] for row in result["reports"]] == ["calendar", "date", "date"]
    assert all(row["status"] == "SUCCESS" for row in result["reports"])
    assert w.published("calendar") and w.published("date")


@pytest.mark.asyncio
async def test_market_alias_does_not_bypass_a_pending_enable_conflict(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]],
) -> None:
    w = workspace
    await w.start()
    hub["asset-calendar"] = ("calendar", "1.0.0", browser_zip(w.root, "calendar", dependency="date"))
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["asset-calendar"]})
    issue, = await w.issues()
    await w.choose(issue, "calendar", "disable")
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {
        "package_ids": ["calendar", "asset-calendar"], "version": "1.0.0",
    })
    assert result["pending_conflict"] and not result["reports"]
    assert result["pending_package_ids"] == ["calendar", "calendar"]
    assert len(result["pending_packages"]) == 2
    assert len({row["operation_id"] for row in result["pending_packages"]}) == 1
    issue, = await w.issues()
    await w.choose(issue, "calendar", "disable")
    assert not w.store.get("calendar").enabled and not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "version", "locale"), [
    ("stale.name", "1.0.0", "zh"), ("date", "2.0.0", "en"),
])
async def test_hub_identity_mismatch_rejects_entire_batch_before_install(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]], name: str, version: str, locale: str,
) -> None:
    w = workspace
    await w.start()
    hub["consumer"] = ("calendar", "1.0.0", browser_zip(w.root, "calendar", dependency="date"))
    hub["provider"] = (name, version, browser_zip(w.root, "date"))
    result = await w.request(
        ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["consumer", "provider"], "locale": locale}, ok=False,
    )
    assert result["code"] == "EXTENSION_MANIFEST_INVALID"
    assert result["detail_key"] == "connectorMarket.systemPlugin.installIdentityMismatch"
    assert result["detail_params"] == {"id": name}
    assert name in result["error"] and str(w.root) not in result["error"]
    assert ("不一致" if locale == "zh" else "does not match") in result["error"]
    assert w.store.packages() == []
    assert not any((w.install / key).exists() or w.published(key) for key in ("calendar", "date"))
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "advertised", "requested"), [
    ("date", "2.0.0", "1.0.0"), ("date", "invalid", ""), ("bad/name", "1.0.0", ""),
])
async def test_invalid_market_metadata_is_rejected_before_download(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]], monkeypatch: pytest.MonkeyPatch,
    name: str, advertised: str, requested: str,
) -> None:
    w = workspace
    await w.start()
    hub["asset-date"] = (name, advertised, browser_zip(w.root, "date"))
    download = AsyncMock()
    monkeypatch.setattr(adapter, "download_system_plugin_archive", download)
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {
        "package_ids": ["asset-date"], "version": requested,
    }, ok=False)
    download.assert_not_awaited()
    assert result["code"] == "EXTENSION_MANIFEST_INVALID"
    assert w.store.packages() == []
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_id", ["asset-date", "date"])
async def test_cached_version_must_still_match_its_identity(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]], requested_id: str,
) -> None:
    w = workspace
    await w.start()
    source = browser_zip(w.root, "date")
    if requested_id == "date":
        await w.upload(source)
    else:
        hub[requested_id] = ("date", "1.0.0", source)
        await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": [requested_id]})
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "date", "enable": False})
    await w.upload(archive_package(write_package(w.root, package_id="stable")))
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "stable", "enable": False})
    before = w.store.get("stable")
    assert not before.enabled
    cached = w.install / "date" / "1.0.0"
    shutil.unpack_archive(browser_zip(w.root, "different"), cached)
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {
        "package_ids": ["stable", requested_id], "version": "1.0.0",
    }, ok=False)
    assert result["code"] == "EXTENSION_MANIFEST_INVALID"
    assert result["detail_params"] == {"id": "date"}
    assert w.store.get("stable") == before
    assert not (w.install / "different").exists()
    assert not w.store.get("date").enabled
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", ["suite", "member"])
async def test_marketplace_checks_bundle_identity_at_the_root(
    workspace: Workspace, hub: dict[str, tuple[str, str, Path]], advertised: str,
) -> None:
    w = workspace
    await w.start()
    bundle = w.root / "suite"
    member = write_package(bundle / "plugins", package_id="member")
    (bundle / "manifest.json").write_text(json.dumps({
        "package_type": "extension", "schemaVersion": 1, "is_bundle": True,
        "package": {"id": "suite", "version": "1.0.0"},
        "members": [{"path": member.relative_to(bundle).as_posix()}],
    }), encoding="utf-8")
    hub["asset-suite"] = (advertised, "1.0.0", archive_package(bundle))
    result = await w.request(
        ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["asset-suite"]}, ok=advertised == "suite",
    )
    if advertised == "suite":
        assert result["bundle"]["bundleId"] == "suite"
        assert w.store.get_bundle("suite").asset_id == "asset-suite"
    else:
        assert result["code"] == "EXTENSION_MANIFEST_INVALID"
        assert not (w.install / "suite").exists()


@pytest.mark.asyncio
async def test_legacy_single_choice_rechecks_the_remaining_plugin(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    sources = [browser_zip(w.root, "left", dependency="right"), browser_zip(w.root, "right", dependency="left")]
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": list(map(str, sources))})
    assert result["pending_conflict"]
    cycle, = await w.issues()
    assert set(cycle["options"]) == {"left", "right"}
    await w.choose(cycle, "right", "disable")
    remaining, = await w.issues()
    assert remaining["options"] == ["left"] and "尚未开启" in remaining["message"]
    await w.choose(remaining, "left", "uninstall")
    assert not w.store.get("left") and w.store.get("right").status == "disabled"
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("web_first", [True, False])
async def test_cycle_closes_once_and_explains_a_single_switch_without_touching_its_peer(
    workspace: Workspace, web_first: bool,
) -> None:
    w = workspace
    for key, peer in (("chart", "stats"), ("stats", "chart"), ("healthy", "")):
        source = browser_zip(w.root, key, dependency=peer)
        shutil.unpack_archive(source, w.install / key / "1.0.0")
    await w.start(web_first=web_first)
    group, = await w.groups()
    assert group["options"] == ["chart", "stats"]
    assert group["cycle"]["members"] == ["chart", "stats"]
    assert group["cycle"]["states"] == {"chart": "enabled", "stats": "enabled"}
    assert group["cycle"]["dependencies"] == {"chart": ["stats"], "stats": ["chart"]}
    english, = await w.groups("en")
    assert "dependency cycle" in english["message"] and english["id"] == group["id"]
    assert w.published("healthy")
    await w.resolve_group(group)
    assert not await w.issues() and not await w.groups()
    assert all(w.store.get(key).status == "disabled" for key in ("chart", "stats"))
    assert w.published("healthy") and not w.published("chart") and not w.published("stats")
    await w.resolve_group(group, "chart", ok=False)
    for key, peer in (("chart", "stats"), ("stats", "chart")):
        result = await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": key, "enable": True})
        assert result["pending_conflict"]
        current, = await w.groups()
        assert current["options"] == [key] and current["id"] != group["id"]
        assert current["cycle"]["states"] == {key: "enabling", peer: "disabled"}
        assert "循环依赖" in current["message"]
        await w.resolve_group(current, peer, ok=False)
        await w.resolve_group(current, "healthy", ok=False)
        assert await w.groups() == [current]
        await w.resolve_group(current)
        assert not await w.groups()
        assert w.store.get(peer).status == w.store.get(key).status == "disabled"
    assert w.published("healthy")


@pytest.mark.asyncio
async def test_group_uninstall_discards_only_selected_upload_and_closes_transitive_consumers(
    workspace: Workspace,
) -> None:
    w = workspace
    await w.start()
    dependencies = {"a": "c", "c": "b", "b": "a", "report": "b", "panel": "report", "ok": ""}
    sources = [str(browser_zip(w.root, key, dependency=peer)) for key, peer in dependencies.items()]
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": sources})
    group, = await w.groups()
    assert group["cycle"]["members"] == ["a", "b", "c"]
    assert group["cycle"]["dependencies"]["a"] == ["c"]
    assert group["options"] == ["a", "b", "c", "report", "panel"]
    assert all(state == "installing" for state in group["cycle"]["states"].values())
    await w.resolve_group(group, "b", "b", ok=False)
    await w.resolve_group(group, "ok", ok=False)
    assert not w.manager.cancelled_conflict_operations()
    await w.resolve_group(group, "b")
    removed = next(item for item in result["pending_packages"] if item["package_id"] == "b")
    assert removed["operation_id"] in w.manager.cancelled_conflict_operations()
    assert not w.store.get("b") and w.published("ok")
    assert all(w.store.get(key).status == "disabled" for key in ("a", "c", "report", "panel"))
    assert not await w.issues()


@pytest.mark.asyncio
async def test_distinct_cycles_do_not_close_each_other_or_change_one_way_diagnostics(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    dependencies = {"a": "b", "b": "a", "c": "d", "d": "c"}
    sources = [str(browser_zip(w.root, key, dependency=peer)) for key, peer in dependencies.items()]
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": sources})
    first, second = await w.groups()
    assert set(first["options"]).isdisjoint(second["options"])
    await w.resolve_group(first)
    assert await w.groups() == [second]
    await w.resolve_group(second)
    assert not await w.groups()
    await w.upload(browser_zip(w.root, "single", dependency="a"))
    issue, = await w.groups()
    assert "cycle" not in issue and "尚未开启" in issue["message"]
    assert issue["options"] == ["single"]


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [True, False])
async def test_cycle_from_upgrade_keeps_running_provider_and_old_version(workspace: Workspace, remove: bool) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "a"))
    await w.upload(browser_zip(w.root, "b", dependency="a"))
    upgrade = browser_zip(w.root, "a", "2.0.0", dependency="b")
    consumer = browser_zip(w.root, "report", dependency="a")
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(upgrade), str(consumer)]})
    group, = await w.groups()
    assert group["options"] == ["a"] and group["cycle"]["states"]["b"] == "running"
    assert group["cycle"]["retained"] == {"a": "1.0.0"}
    await w.resolve_group(group, "b", ok=False)
    await w.resolve_group(group, *(["a"] if remove else []))
    assert w.published("a") and w.published("b") and not w.published("a", "2.0.0")
    assert w.published("report")
    assert not await w.issues()


@pytest.mark.asyncio
async def test_mixed_switches_and_a_replaced_group_never_authorize_old_removals(workspace: Workspace) -> None:
    w = workspace
    for key, peer in (("a", "b"), ("b", "c"), ("c", "a"), ("panel", "a"), ("off", "a")):
        source = browser_zip(w.root, key, dependency=peer)
        shutil.unpack_archive(source, w.install / key / "1.0.0")
    await installation.prepare_packages()
    for key in ("b", "off"):
        w.store.mark(key, version="1.0.0", active=False, enabled=False, status="disabled")
    await w.start()
    group, = await w.groups()
    assert group["options"] == ["a", "c", "panel"]
    assert group["cycle"]["states"]["b"] == "disabled"
    assert "off" not in group["packages"]
    w.store.mark("panel", version="1.0.0", active=False, enabled=False, status="disabled")
    await w.resolve_group(group, "a", ok=False)
    assert w.store.get("a").enabled and w.store.get("c").enabled
    changed, = await w.groups()
    assert changed["id"] != group["id"] and changed["options"] == ["a", "c"]
    await w.resolve_group(changed, "a")
    assert not w.store.get("a") and not await w.groups()
    assert all(not w.store.get(key).enabled for key in ("b", "c", "panel", "off"))


@pytest.mark.asyncio
async def test_new_upload_of_same_cycle_requires_a_new_decision(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    files = [browser_zip(w.root, "a", dependency="b"), browser_zip(w.root, "b", dependency="a")]
    params = {"paths": list(map(str, files))}
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, params)
    first, = await w.groups()
    await w.resolve_group(first, "a", "b")
    assert not await w.issues() and not w.store.get("a") and not w.store.get("b")
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, params)
    second, = await w.groups()
    assert first["id"] != second["id"]
    await w.resolve_group(first, "a", "b", ok=False)
    assert await w.groups() == [second]
    await w.resolve_group(second)
    assert not await w.issues()


@pytest.mark.asyncio
async def test_incompatible_return_edge_does_not_turn_a_disabled_provider_into_a_cycle(
    workspace: Workspace,
) -> None:
    w = workspace
    for key, peer in (("a", "b"), ("b", "a")):
        target = w.install / key / "1.0.0"
        shutil.unpack_archive(browser_zip(w.root, key, dependency=peer), target)
    path = w.install / "b" / "1.0.0" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["requires"]["packages"][0]["version"] = ">=2.0.0"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    await installation.prepare_packages()
    w.store.mark("b", version="1.0.0", active=False, enabled=False, status="disabled")
    await w.start()
    issue, = await w.groups()
    assert "cycle" not in issue and "尚未开启" in issue["message"]
    await w.choose(issue, "a", "disable")
    assert not await w.groups()


@pytest.mark.asyncio
async def test_mixed_install_does_not_use_a_backend_provider(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    sources = [
        browser_zip(w.root, "calendar", dependency="date"),
        archive_package(write_package(w.root / "back", "date")),
        browser_zip(w.root, "other"),
    ]
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": list(map(str, sources))})
    assert len(result["pending_packages"]) == 3
    issue, = await w.issues()
    assert issue["domain"] == "webui" and issue["options"] == ["calendar"]
    assert not w.manager.active_packages() and not w.published("other")
    await w.choose(issue, "calendar", "disable")
    assert w.store.get("calendar").status == "disabled"
    assert w.published("other") and not w.published("calendar")
    assert [item.package_id for item in w.manager.active_packages()] == ["date"]


@pytest.mark.asyncio
async def test_builtin_provides_a_read_only_browser_dependency(workspace: Workspace) -> None:
    w = workspace
    browser_zip(w.shipped, "date", enabled=False)
    await w.start()
    assert w.published("date")
    await w.upload(browser_zip(w.root, "calendar", dependency="date"))
    assert not await w.issues()
    assert w.published("calendar") and w.store.get("date") is None
    await w.upload(browser_zip(w.root, "broken", dependency="missing", valid=False), ok=False)
    assert not await w.issues()
    assert w.published("date") and not w.store.get("broken")


@pytest.mark.asyncio
async def test_builtin_conflict_stays_out_of_the_user_dialog(workspace: Workspace) -> None:
    w = workspace
    browser_zip(w.shipped, "calendar", dependency="date")
    await w.start()
    issue, = w.store.shared.read()["builtin_conflicts"]
    assert "calendar" in issue["zh"] and "date" in issue["en"]
    assert not await w.issues()
    assert not w.published("calendar")


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, False, True])
async def test_only_the_ledger_controls_webui_after_migration(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, flag: bool | None,
) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    w = workspace
    await w.start()
    recovery = SystemPluginRecovery(w.install, w.report.parent)
    recovery.begin_session("webui")
    source = browser_zip(w.root, "panel", enabled=flag)
    with ZipFile(source) as archive:
        original = archive.read("manifest.json")
    inspect = await w.request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source), "inspect": True})
    assert inspect["enabled"] is True
    await w.upload(source)
    manifest = w.install / "panel" / "1.0.0" / "manifest.json"
    assert manifest.read_bytes() == original
    assert w.published("panel")
    for enabled in (False, True):
        await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": enabled})
        assert w.store.get("panel").enabled is enabled
        assert w.published("panel") is enabled
        assert manifest.read_bytes() == original
        detail = await w.request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "panel"})
        assert detail["package"]["enabled"] is enabled
    history = recovery.records()
    assert [row["action"] for row in history[:2]] == ["enable", "disable"]
    for row, expected in zip(history[:2][::-1], (False, True), strict=True):
        recovery.restore(row["id"])
        await w.stop()
        monkeypatch.setenv(installation.STARTUP_ENV, row["id"])
        await w.start()
        assert manifest.read_bytes() == original
        assert w.store.get("panel").enabled is expected
        assert w.published("panel") is expected


@pytest.mark.asyncio
async def test_backend_restart_after_restore_refreshes_the_live_web_publication(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    w = workspace
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "current")
    await w.start()
    recovery = SystemPluginRecovery(w.install, w.report.parent)
    recovery.begin_session("current")
    await w.upload(browser_zip(w.root, "panel", enabled=False))
    manifest = w.install / "panel" / "1.0.0" / "manifest.json"
    original = manifest.read_bytes()
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": False})
    disabled, enabled = recovery.records()[:2]
    assert not w.published("panel")

    # Only the backends restart after a restore. Keep the Web service's
    # original snapshot and usage lock alive, as both launchers do.
    for point, expected in ((enabled, True), (disabled, False)):
        recovery.restore(point["id"])
        assert w.store.get("panel").enabled is expected
        assert w.published("panel") is not expected
        await installation.prepare_agentserver_packages()
        assert w.published("panel") is expected
        assert manifest.read_bytes() == original


@pytest.mark.asyncio
async def test_restore_rechecks_missing_dependencies_before_publishing(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    w = workspace
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "restore")
    await w.start()
    recovery = SystemPluginRecovery(w.install, w.report.parent)
    recovery.begin_session("restore")
    await w.upload(browser_zip(w.root, "healthy"))
    await w.upload(browser_zip(w.root, "date"))
    await w.upload(browser_zip(w.root, "panel", dependency="date"))
    active = recovery.records()[0]
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": False})
    await w.request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "date"})
    recovery.restore(active["id"])
    await w.manager.shutdown()
    await installation.prepare_agentserver_packages()
    assert not w.published("panel") and not w.published("date")
    assert w.published("healthy")
    w.manager = ExtensionManager(w.install, report_path=w.report)
    await w.manager.init(make_bus())
    await w.manager.load_installed()
    issue, = await w.issues()
    assert issue["options"] == ["panel"] and "date" in issue["message"]
    await w.choose(issue, "panel", "disable")
    assert not await w.issues()
    assert not w.store.get("panel").enabled and w.published("healthy")


@pytest.mark.asyncio
async def test_restored_webui_selection_is_scoped_to_the_personal_launch(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    w = workspace
    await w.start()
    recovery = SystemPluginRecovery(w.install, w.report.parent)
    point = recovery.begin_session("old")
    await w.upload(browser_zip(w.root, "panel"))
    recovery.restore(point["id"])
    publish = AsyncMock()
    monkeypatch.setattr(webui_loading, "publish_webui_packages", publish)
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "old")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    await installation.prepare_agentserver_packages()
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "new")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    await installation.prepare_agentserver_packages()
    recovery.begin_session("new")
    await installation.prepare_agentserver_packages()
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_disabled_candidate_never_gains_an_enable_field(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    source = browser_zip(w.root, "calendar", dependency="date")
    with ZipFile(source) as archive:
        original = archive.read("manifest.json")
    await w.upload(source)
    issue, = await w.issues()
    await w.choose(issue, "calendar", "disable")
    manifest = w.install / "calendar" / "1.0.0" / "manifest.json"
    assert manifest.read_bytes() == original
    await w.upload(browser_zip(w.root, "date"))
    assert not w.published("calendar")
    assert not w.store.get("calendar").enabled
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "calendar", "enable": True})
    assert w.published("calendar")
    assert manifest.read_bytes() == original


@pytest.mark.asyncio
async def test_webui_batch_replay_checks_the_supplied_dependency_before_its_consumer(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    sources = [
        browser_zip(w.root, "calendar", dependency="date"), browser_zip(w.root, "broken", host=">=2.0.0"),
        browser_zip(w.root, "date"),
    ]
    await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": list(map(str, sources))})
    issue, = await w.issues()
    assert issue["options"] == ["broken"]
    await w.choose(issue, "broken", "disable")
    assert w.published("calendar") and w.published("date")
    assert not w.published("broken") and w.store.get("broken").status == "disabled"
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_explicit_installed_version_acts_on_the_original_copy(
    workspace: Workspace, action: str,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "calendar"))
    await w.upload(browser_zip(w.root, "calendar", "2.0.0", host=">=2.0.0"))
    issue, = await w.issues()
    await w.choose(issue, "calendar", "disable")
    path = w.install / "calendar" / "2.0.0" / "manifest.json"
    original = path.read_bytes()
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["calendar"], "version": "2.0.0"})
    assert result["pending_conflict"]
    issue, = await w.issues()
    assert w.published("calendar")
    await w.choose(issue, "calendar", action)
    assert await w.issues() == []
    assert w.published("calendar") and not w.published("calendar", "2.0.0")
    if action == "uninstall":
        assert not path.parent.exists()
        assert w.store.get("calendar", "2.0.0") is None
        assert result["pending_packages"][0]["operation_id"] in w.manager.cancelled_conflict_operations()
    else:
        assert not w.store.get("calendar", "2.0.0").enabled
        assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_rollback_keeps_the_choice_and_healthy_publication(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    root = w.install / "calendar" / "1.0.0"
    shutil.unpack_archive(browser_zip(w.root, "calendar", dependency="date"), root)
    shutil.unpack_archive(browser_zip(w.root, "other"), w.install / "other" / "1.0.0")
    await w.start()
    issue, = await w.issues()

    def fail_write(*args: Any) -> None:
        raise OSError("failed to write private/path")

    with monkeypatch.context() as scoped:
        scoped.setattr(ExtensionInstallState, "remove_with_updates", fail_write)
        error = await w.choose(issue, "calendar", "uninstall", ok=False)
        assert "private/path" not in str(error)
    assert await w.issues() == [issue]
    assert root.is_dir() and w.store.get("calendar")
    assert w.published("other")
    await w.choose(issue, "calendar", "uninstall")
    assert not root.exists()
    assert not await w.issues()


@pytest.mark.asyncio
async def test_old_pending_upgrade_is_checked_without_replacing_the_active_release(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallRecord

    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "calendar"))
    await w.stop()
    path = w.install / "calendar" / "2.0.0"
    shutil.unpack_archive(browser_zip(w.root, "calendar", "2.0.0", dependency="date"), path)
    w.store.upsert(ExtensionInstallRecord(
        "calendar", "2.0.0", "user", install_path=str(path), active=False, enabled=True,
        domain="webui", status="pending",
    ))
    monkeypatch.setenv(installation.STARTUP_ENV, "upgrade")
    await w.start()
    issue, = await w.issues()
    assert "date" in issue["message"] and w.published("calendar")
    await w.choose(issue, "calendar", "disable")
    assert w.published("calendar") and not w.store.get("calendar", "2.0.0").enabled
    assert not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("case,reason", [
    ("host", "宿主版本"),
    ("disabled", "尚未开启"),
    ("version", "0.5.0"),
    ("self", "依赖自身"),
    ("cycle", "循环"),
])
async def test_startup_checks_the_selected_browser_copies(
    workspace: Workspace, case: str, reason: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    if case in {"disabled", "version"}:
        await w.start()
        await w.upload(browser_zip(w.root, "date", "0.5.0"))
        if case == "disabled":
            await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "date", "enable": False})
        await w.stop()
        monkeypatch.setenv(installation.STARTUP_ENV, "next")
    if case == "cycle":
        shutil.unpack_archive(browser_zip(w.root, "date", dependency="panel"), w.install / "date" / "1.0.0")
    host = ">=2.0.0" if case == "host" else ""
    dependency = {"host": "", "self": "panel"}.get(case, "date")
    source = browser_zip(w.root, "panel", dependency=dependency, host=host, enabled=False)
    shutil.unpack_archive(source, w.install / "panel" / "1.0.0")
    await w.start(web_first=False)
    issue, = await w.issues()
    english, = await w.issues("en")
    assert reason in issue["message"] and "panel" in issue["options"]
    assert english["id"] == issue["id"] and english["message"] != issue["message"]
    assert "code" not in english
    assert not w.published("panel")
    await w.choose(issue, "panel", "disable")
    if case == "cycle":
        remaining, = await w.issues()
        assert remaining["options"] == ["date"] and "尚未开启" in remaining["message"]
        await w.choose(remaining, "date", "uninstall")
    assert not await w.issues()
    assert not w.store.get("panel").enabled
    assert w.published("date", "0.5.0") is (case == "version")


def copy_plugin(w: Workspace, key: str, version: str, domain: str) -> None:
    """Simulate copying files into the install directory without a management request."""
    target = w.install / key / version
    if domain == "webui":
        shutil.unpack_archive(browser_zip(w.root, key, version), target)
        return
    shutil.copytree(write_package(w.root, key, version), target)
    path = target / "manifest.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["package"]["domain"] = domain
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", ["agentserver", "gateway", "webui"])
async def test_query_by_id_ignores_loose_copies_even_beside_a_live_version(
    workspace: Workspace, domain: str,
) -> None:
    w = workspace
    await w.start()
    await w.upload(archive_package(write_package(w.root, "running")))
    await w.upload(archive_package(write_package(w.root, "unrelated")))
    for key in ("loose", "running"):
        copy_plugin(w, key, "2.0.0", domain)

    query = ReqMethod.EXTENSIONS_V2_QUERY
    unknown = await w.request(query, {"package_id": "unknown"})
    assert await w.request(query, {"package_id": "loose"}) == unknown
    result = (await w.request(query, {"package_id": "running"}))["state"]
    assert result["package_ids"] == ["running"]
    assert [item["version"] for item in result["active"]] == ["1.0.0"]
    assert result["installed"] == [str(w.install / "running" / "1.0.0")]
    assert [item["package_id"] for item in result["packages"]] == ["running"]
    assert set(result["published"]) <= {"running"}
    assert set(result["inflight"]) <= {"running"}
    assert not await w.issues()


@pytest.mark.asyncio
async def test_agentserver_keeps_domain_error_for_an_accepted_gateway_package(workspace: Workspace) -> None:
    w = workspace
    copy_plugin(w, "gateway-owned", "1.0.0", "gateway")
    await w.start()
    assert w.store.get("gateway-owned").domain == "gateway"
    # Gateway answers this query locally. A direct call to the wrong host still fails.
    query = await w.request(ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "gateway-owned"}, ok=False)
    assert query["code"] == "EXTENSION_DOMAIN_MISMATCH"


@pytest.mark.asyncio
async def test_late_web_startup_uses_current_choices_and_ignores_loose_directories(workspace: Workspace) -> None:
    w = workspace
    shutil.unpack_archive(browser_zip(w.root, "panel", dependency="date"), w.install / "panel" / "1.0.0")
    old = await installation.prepare_packages()
    await w.start()
    issue, = await w.issues()
    await w.choose(issue, "panel", "disable")
    await w.upload(browser_zip(w.root, "healthy"))
    shutil.unpack_archive(browser_zip(w.root, "loose", dependency="date"), w.install / "loose" / "1.0.0")
    await webui_loading.publish_webui_packages(old)
    assert w.published("healthy")
    assert not w.published("panel") and not w.store.get("panel").enabled
    assert not w.published("loose") and w.store.get("loose") is None
    assert not await w.issues()


@pytest.mark.asyncio
async def test_backend_startup_can_finish_while_browser_choice_is_pending(workspace: Workspace) -> None:
    w = workspace
    bad = write_package(w.root, "bad", requires=[("missing", ">=1.0.0")])
    shutil.copytree(bad, w.install / "bad" / "1.0.0")
    shutil.copytree(write_package(w.root, "healthy"), w.install / "healthy" / "1.0.0")
    shutil.unpack_archive(browser_zip(w.root, "panel", dependency="date"), w.install / "panel" / "1.0.0")
    await w.start()
    issues = {item["domain"]: item for item in await w.issues()}
    assert set(issues) == {"agentserver", "webui"}
    await w.choose(issues["agentserver"], "bad", "disable")
    assert [item.package_id for item in w.manager.active_packages()] == ["healthy"]
    assert not w.manager.startup_pending
    assert await w.issues() == [issues["webui"]]
    await w.choose(issues["webui"], "panel", "disable")
    assert not await w.issues()


@pytest.mark.asyncio
async def test_broken_entry_is_a_load_failure_and_never_an_option(workspace: Workspace) -> None:
    w = workspace
    source = browser_zip(w.root, "broken", dependency="missing", valid=False)
    shutil.unpack_archive(source, w.install / "broken" / "1.0.0")
    await w.start()
    assert not await w.issues()
    assert not w.published("broken")
    assert w.store.get("broken").status == "failed"
    malformed = browser_zip(w.root, "invalid", dependency="missing", valid=False)
    await w.upload(malformed, ok=False)
    assert w.store.get("invalid") is None
    assert not await w.issues()


@pytest.mark.asyncio
async def test_open_pages_follow_committed_webui_changes_only(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions_v2 import assembly

    w = workspace
    await w.start()
    runtime = AsyncMock()
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    observed = []

    async def observe() -> None:
        observed.append((w.published("calendar"), containers._WEBUI_LIFECYCLE.locked()))

    runtime.notify_publication_changed.side_effect = observe
    await w.upload(browser_zip(w.root, "calendar"))
    assert observed == [(True, False)]
    await w.upload(browser_zip(w.root, "calendar", "2.0.0", dependency="missing"))
    issue, = await w.issues()
    await w.choose(issue, "calendar", "uninstall")
    assert observed == [(True, False)]

    params = {"package_id": "calendar"}
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {**params, "enable": False})
    await w.request(ReqMethod.EXTENSIONS_V2_RELOAD, params)
    assert observed == [(True, False), (False, False)]
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {**params, "enable": True})
    await w.request(ReqMethod.EXTENSIONS_V2_RELOAD, params)
    await w.request(ReqMethod.EXTENSIONS_V2_UNINSTALL, params)
    assert observed[2:] == [(True, False), (True, False), (False, False)]


@pytest.mark.asyncio
async def test_enable_waits_only_for_a_selected_loading_webui_provider(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "date"))
    await w.upload(browser_zip(w.root, "panel", dependency="date"))
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": False})
    w.store.mark("date", active=False, status="pending")
    request = {"package_id": "panel", "enable": True}
    assert (await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, request))["pending_conflict"]
    issue, = await w.issues()
    await w.choose(issue, "panel", "disable")
    w.store.mark("date", active=True, status="pending")
    published = asyncio.Event()

    async def on_publish(package_ids: list[str], *, domain: str) -> None:
        if domain == "webui" and "panel" in package_ids:
            published.set()

    monkeypatch.setattr(containers, "notify_ui", on_publish)
    response = await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, request)
    assert not response.get("pending_conflict") and not response["reports"]
    assert w.store.get("panel").status == "pending" and not w.published("panel")
    w.store.mark("date", active=True, status="active")
    await asyncio.wait_for(published.wait(), timeout=30)
    assert w.published("panel") and w.store.get("panel").status == "active"
    assert not await w.issues()


@pytest.mark.asyncio
async def test_disabled_dependent_stays_off_across_startup_conflicts(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "date"))
    await w.upload(browser_zip(w.root, "panel", dependency="date"))
    await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": False})
    await w.stop()
    source = browser_zip(w.root, "date", dependency="missing")
    shutil.unpack_archive(source, w.install / "date" / "1.0.0")
    monkeypatch.setenv(installation.STARTUP_ENV, "broken-date")
    await w.start()
    issue, = await w.issues()
    assert issue["options"] == ["date"]
    assert not w.store.get("panel").enabled
    await w.choose(issue, "date", "disable")
    assert not await w.issues()
    assert not w.store.get("panel").enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("startup", [True, False])
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_gateway_reconnect_keeps_browser_issues_and_forwards_the_choice(
    workspace: Workspace, startup: bool, action: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent_gateway.channel_manager.web import extension_package_handlers
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.config import GatewayExtensionConfig
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

    w = workspace
    source = browser_zip(w.root, "panel", dependency="date")
    if startup:
        shutil.unpack_archive(source, w.install / "panel" / "1.0.0")
    await w.start(web_first=False)
    if not startup:
        await w.upload(source)
    config = GatewayExtensionConfig(
        install_dir=w.install, report_path=w.report, recovery_data_dir=w.report.parent, data_dir=w.root / "gateway",
    )
    runtime = GatewayRuntime(channel=SimpleNamespace(), config=config)
    gateway = runtime.packages
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    forwarded = []

    async def forward(**request: Any) -> None:
        forwarded.append(request["req_method"].value)
        await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, request["params"])

    monkeypatch.setattr(extension_package_handlers, "proxy_unary_request", forward)

    async def query(locale: str) -> dict[str, Any]:
        handlers = {}
        channel = SimpleNamespace(register_method=handlers.__setitem__, send_response=AsyncMock())
        extension_package_handlers.register_extension_package_handlers(channel, lambda: w.adapter)
        params = {"conflicts": True, "locale": locale}
        await handlers[ReqMethod.EXTENSIONS_V2_QUERY.value](object(), "query", params, None)
        response = channel.send_response.await_args.kwargs
        assert response["ok"], response
        return response["payload"]

    try:
        await gateway.init()
        await gateway.load_installed()
        first, = (await query("zh"))["conflicts"]
        reopened, = (await query("en"))["conflicts"]
        assert first["id"] == reopened["id"] and reopened["domain"] == "webui"
        assert "date" in first["message"] and "not found" in reopened["message"]
        assert not forwarded
        handlers = {}
        channel = SimpleNamespace(register_method=handlers.__setitem__, send_response=AsyncMock())
        extension_package_handlers.register_extension_package_handlers(channel, lambda: w.adapter)
        params = {
            "package_id": "panel", "issue_id": reopened["id"], "enable": False, "conflict_action": action,
        }
        await handlers[ReqMethod.EXTENSIONS_V2_SET_ENABLED.value](object(), "resolve", params, None)
        assert forwarded == [ReqMethod.EXTENSIONS_V2_SET_ENABLED.value]
        assert not (await query("zh"))["conflicts"]
        if action == "disable":
            assert not w.store.get("panel").enabled
        else:
            assert w.store.get("panel") is None
        assert not w.published("panel")
    finally:
        await gateway.close()


@pytest.mark.asyncio
async def test_deleting_the_switch_target_retires_the_request_and_preserves_the_old_release(
    workspace: Workspace,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "panel"))
    await w.upload(browser_zip(w.root, "panel", "2.0.0", dependency="date"))
    issue, = await w.issues()
    await w.choose(issue, "panel", "disable")
    result = await w.request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["panel"], "version": "2.0.0"})
    stale, = await w.issues()
    await w.request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "panel", "version": "2.0.0"})
    await w.choose(stale, "panel", "uninstall", ok=False)
    assert not await w.issues()
    assert result["pending_packages"][0]["operation_id"] in w.manager.cancelled_conflict_operations()
    assert w.published("panel") and w.store.get("panel").version == "1.0.0"


@pytest.mark.asyncio
async def test_two_pages_cannot_apply_the_same_choice_twice(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "panel", dependency="date"))
    issue, = await w.issues()
    params = {"package_id": "panel", "issue_id": issue["id"], "enable": False, "conflict_action": "disable"}

    async def submit(page: str) -> bool:
        result = await w.adapter.handle(AgentRequest(
            request_id=page, channel_id="web", req_method=ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            params=params, metadata={}, agent_ref=AgentRef.default(),
        ))
        return result.ok

    assert sorted(await asyncio.gather(submit("first"), submit("second"))) == [False, True]
    assert not await w.issues()
    assert not w.store.get("panel").enabled and not w.published("panel")


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "flag", "expected"), [
    (False, True, False),
    (True, False, True),
    (None, False, False),
    (None, None, True),
])
async def test_legacy_browser_migration_preserves_user_choices_and_original_bytes(
    workspace: Workspace, stored: bool | None, flag: bool | None, expected: bool,
) -> None:
    w = workspace
    path = w.install / "panel" / "1.0.0"
    shutil.unpack_archive(browser_zip(w.root, "panel", enabled=flag, dependency="date"), path)
    original = (path / "manifest.json").read_bytes()
    row = {
        "package_id": "panel", "version": "1.0.0", "domain": "webui", "origin": "user",
        "install_path": str(path), "active": False,
    }
    if stored is not None:
        row["enabled"] = stored
    w.store.path.parent.mkdir(parents=True, exist_ok=True)
    w.store.path.write_text(json.dumps({"packages": [row]}), encoding="utf-8")
    await installation.prepare_packages()
    diagnostics = PreparedPackages(w.install).diagnostics(w.report)
    initial = diagnostics.public_issues("zh")
    assert diagnostics.startup_pending() is expected
    await w.start()
    assert w.store.get("panel").enabled is expected
    assert not w.published("panel")
    issues = await w.issues()
    assert issues == initial
    if expected:
        issue, = issues
        assert issue["options"] == ["panel"]
        await w.choose(issue, "panel", "disable")
    else:
        assert not issues
    assert not w.store.get("panel").enabled
    assert (path / "manifest.json").read_bytes() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["installed", "staged", "enabling"])
async def test_enterprise_backend_install_ignores_leftover_browser_packages(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, state: str,
) -> None:
    w = workspace
    root = w.install / "panel" / "1.0.0"
    source = browser_zip(w.root, "panel", dependency="date")
    if state == "installed":
        shutil.unpack_archive(source, root)
    else:
        await w.start()
        await w.upload(source)
        if state == "enabling":
            issue, = await w.issues()
            await w.choose(issue, "panel", "disable")
            await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": True})
        await w.stop()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv(installation.STARTUP_ENV, "enterprise")
    await installation.prepare_packages()
    diagnostics = PreparedPackages(w.install).diagnostics(w.report)
    assert not diagnostics.startup_pending() and not diagnostics.public_issues()
    w.manager = ExtensionManager(w.install, report_path=w.report)
    await w.manager.init(make_bus())
    await w.manager.load_installed()
    result = await w.upload(archive_package(write_package(w.root, package_id="backend")))
    assert result["reports"][0]["status"] == "SUCCESS"
    assert w.store.get("backend").active and not await w.issues()
    broken = write_package(w.root, package_id="consumer", requires=(("missing", ">=1.0.0"),))
    assert (await w.upload(archive_package(broken)))["pending_conflict"]
    backend_issue, = await w.issues()
    assert backend_issue["domain"] == "agentserver" and backend_issue["options"] == ["consumer"]
    await w.choose(backend_issue, "consumer", "disable")
    assert not w.store.get("consumer").enabled and not await w.issues()
    assert not w.published("panel")
    if state == "staged":
        assert not root.exists() and diagnostics.candidates("agentserver")
    else:
        assert w.store.get("panel").enabled is (state == "installed")
        with ZipFile(source) as package:
            assert (root / "manifest.json").read_bytes() == package.read("manifest.json")
    await w.stop()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setenv(installation.STARTUP_ENV, "personal")
    await w.start()
    issue, = await w.issues()
    assert issue["options"] == ["panel"]


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [False, True])
async def test_unfinished_install_and_enable_resume_after_process_restart(
    workspace: Workspace, installed: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "panel", dependency="date"))
    first, = await w.issues()
    if installed:
        await w.choose(first, "panel", "disable")
        await w.request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "panel", "enable": True})
    await w.stop()
    monkeypatch.setenv(installation.STARTUP_ENV, "restore")
    await w.start(web_first=False)
    issue, = await w.issues()
    assert issue["id"] == first["id"] and not w.published("panel")
    await w.choose(issue, "panel", "uninstall")
    assert w.store.get("panel") is None
    assert not await w.issues()


@pytest.mark.asyncio
async def test_required_host_version_must_be_available(workspace: Workspace) -> None:
    w = workspace
    await w.start()
    w.publisher.host_version = None
    response = await w.upload(browser_zip(w.root, "panel", host=">=1.0.0"))
    assert response["pending_conflict"]
    issue, = await w.issues("en")
    assert "unknown" in issue["message"] and issue["options"] == ["panel"]
    await w.choose(issue, "panel", "uninstall")
    assert w.store.get("panel") is None and not await w.issues()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [ReqMethod.EXTENSIONS_V2_SET_ENABLED, ReqMethod.EXTENSIONS_V2_UNINSTALL])
@pytest.mark.parametrize(("locale", "message"), [
    ("zh", "请先关闭「日历面板」，它正在使用此插件。"),
    ("en", "Disable Calendar panel first. It is using this plugin."),
])
async def test_legacy_manifest_flags_cannot_bypass_live_dependents(
    workspace: Workspace, method: ReqMethod, locale: str, message: str,
) -> None:
    w = workspace
    await w.start()
    await w.upload(browser_zip(w.root, "date", enabled=False))
    await w.upload(browser_zip(
        w.root, "panel", enabled=False, dependency="date", display_name={"zh": "日历面板", "en": "Calendar panel"},
    ))
    params: dict[str, Any] = {"locale": locale}
    if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED:
        params["enable"] = False
    rejected = await w.request(method, {**params, "package_id": "date"}, ok=False)
    assert rejected["error"] == message
    assert "code" not in rejected and "outcome" not in rejected
    assert rejected["state"]["package_ids"] == ["date"]
    assert rejected["state"]["packages"][0]["active_version"] == "1.0.0"
    batch = await w.request(method, {**params, "package_ids": ["date"]})
    assert batch["results"] == [
        {"package_id": "date", "ok": False, "code": "EXTENSION_PACKAGE_IN_USE", "error": message},
    ]
    assert w.published("panel") and w.published("date")
    assert w.store.get("date").enabled and w.store.get("panel").active
    assert not await w.issues()
