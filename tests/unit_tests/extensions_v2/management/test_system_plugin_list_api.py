# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import pytest

from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.management import adapter as adapter_module
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter
from tests.unit_tests.extensions_v2.management.support import make_bus, write_package
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager


def _request(method: ReqMethod, params: object) -> AgentRequest:
    return AgentRequest(
        request_id="system-list-1",
        channel_id="web",
        req_method=method,
        params=params,
        metadata={},
        agent_ref=AgentRef.default(),
    )


async def _manager(tmp_path, monkeypatch: pytest.MonkeyPatch) -> ExtensionManager:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    return manager


def test_catalog_parser_accepts_list_contract_and_rejects_conflicts() -> None:
    parsed = adapter_module._parse_request(
        ReqMethod.EXTENSIONS_V2_CATALOG.value,
        {
            "filter": "plaza",
            "source": ["hub", "preset"],
            "category": "other",
            "query": "demo",
            "page": 2,
            "page_size": 10,
            "sort_by": "name",
            "order": "asc",
        },
    )

    assert parsed.scope == "catalog"
    assert parsed.sources == ("hub", "enterprise")
    assert (parsed.category, parsed.query, parsed.page, parsed.page_size) == ("other", "demo", 2, 10)
    assert (parsed.sort_by, parsed.order) == ("name", "asc")

    with pytest.raises(ValueError):
        adapter_module._parse_request(
            ReqMethod.EXTENSIONS_V2_CATALOG.value,
            {"scope": "mine", "filter": "plaza"},
        )
    with pytest.raises(ValueError):
        adapter_module._parse_request(
            ReqMethod.EXTENSIONS_V2_CATALOG.value,
            {"page_size": 101},
        )


def test_catalog_pipeline_filters_sorts_and_builds_facets() -> None:
    cards = [
        {
            "id": "b",
            "packageId": "b",
            "displayName": {"zh": "Beta", "en": "Beta"},
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "source": "hub",
            "category": "Office & Productivity",
            "update_time": 300,
        },
        {
            "id": "a",
            "packageId": "a",
            "displayName": {"zh": "Alpha", "en": "Alpha"},
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "source": "builtin",
            "category": "Software Development",
            "update_time": 100,
        },
        {
            "id": "c",
            "packageId": "c",
            "displayName": {"zh": "Gamma", "en": "Gamma"},
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "source": "local",
            "category": "",
            "update_time": 200,
        },
    ]
    parsed = adapter_module._parse_request(
        ReqMethod.EXTENSIONS_V2_CATALOG.value,
        {"filter": "plaza", "page": 1, "sort_by": "update_time", "order": "desc", "page_size": 2},
    )

    payload = adapter_module._finalize_system_catalog(cards, parsed)

    assert [card["id"] for card in payload["items"]] == ["b", "c"]
    assert payload["total"] == 3
    assert payload["has_more"] is True
    assert payload["categories"] == [
        {"category": "", "count": 1},
        {"category": "Office & Productivity", "count": 1},
        {"category": "Software Development", "count": 1},
    ]
    assert payload["packages"] == payload["items"]


def test_catalog_pipeline_filters_mine_by_source() -> None:
    cards = [
        {
            "id": "hub.pkg",
            "packageId": "hub.pkg",
            "displayName": {"zh": "Hub", "en": "Hub"},
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "source": "hub",
            "category": "",
            "update_time": 1,
        },
        {
            "id": "local.pkg",
            "packageId": "local.pkg",
            "displayName": {"zh": "Local", "en": "Local"},
            "displayDescription": {"zh": "", "en": ""},
            "tags": [],
            "source": "local",
            "category": "",
            "update_time": 1,
        },
    ]

    local = adapter_module._parse_request(
        ReqMethod.EXTENSIONS_V2_CATALOG.value,
        {"scope": "mine", "source": ["local"]},
    )
    hub = adapter_module._parse_request(
        ReqMethod.EXTENSIONS_V2_CATALOG.value,
        {"scope": "mine", "source": ["hub"]},
    )

    assert [card["id"] for card in adapter_module._finalize_system_catalog(cards, local)["items"]] == [
        "local.pkg"
    ]
    assert [card["id"] for card in adapter_module._finalize_system_catalog(cards, hub)["items"]] == [
        "hub.pkg"
    ]


def test_catalog_pipeline_maps_preset_source_to_builtin() -> None:
    cards = [{
        "id": "preset.pkg",
        "packageId": "preset.pkg",
        "displayName": {"zh": "Preset", "en": "Preset"},
        "displayDescription": {"zh": "", "en": ""},
        "tags": [],
        "source": "builtin",
        "category": "",
        "update_time": 0,
    }]
    parsed = adapter_module._parse_request(
        ReqMethod.EXTENSIONS_V2_CATALOG.value,
        {"filter": "plaza", "source": "preset"},
    )

    payload = adapter_module._finalize_system_catalog(cards, parsed)

    assert [card["id"] for card in payload["items"]] == ["preset.pkg"]


async def test_batch_uninstall_disables_then_removes_every_version(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    for package_id in ("demo.one", "demo.two"):
        await manager.install([write_package(tmp_path / package_id, package_id=package_id)])

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_ids": ["demo.one", "missing.pkg"]})
    )

    assert response.ok
    results = {item["package_id"]: item for item in response.payload["results"]}
    assert results["demo.one"]["ok"] is True
    assert results["missing.pkg"]["ok"] is False
    assert results["missing.pkg"]["code"] == "PACKAGE_NOT_FOUND"
    assert not (manager.install_dir / "demo.one").exists()
    assert (manager.install_dir / "demo.two").is_dir()


async def test_batch_set_enabled_skips_items_already_in_target_state(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    for package_id in ("demo.one", "demo.two"):
        await manager.install([write_package(tmp_path / package_id, package_id=package_id)])
    adapter = PackageManagementAdapter()
    disabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.one", "enable": False})
    )
    assert disabled.ok

    response = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_ids": ["demo.one", "demo.two"], "enable": True},
        )
    )

    assert response.ok
    results = {item["package_id"]: item for item in response.payload["results"]}
    assert results["demo.one"] == {"package_id": "demo.one", "ok": True}
    assert results["demo.two"] == {"package_id": "demo.two", "ok": True, "skipped": True}


def test_summary_ignores_a_ledger_row_without_its_copy(tmp_path) -> None:
    from jiuwenswarm.extensions_v2.management.catalog import MarketEntry, StateIndex, _summary
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
        ExtensionInstallRecord,
        ExtensionInstallState,
    )

    install_dir = tmp_path / "store"
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id="webui.demo", version="1.0.0", origin="user",
        active=True, enabled=True, domain="agentserver", status="active",
        install_path=str(install_dir / "webui.demo" / "1.0.0"),
    ))
    entry = MarketEntry(
        package_id="webui.demo", version="1.0.0", root=tmp_path,
        domain="agentserver", document={"display": {}},
    )

    card = _summary(entry, StateIndex({}, {}, {}), store=store, install_dir=install_dir)

    assert card["installed"] is False
