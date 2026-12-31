# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from shutil import copytree, rmtree
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.events import Event
from openjiuwen.core.extension import (
    ActivationReport,
    ActivePackageRecord,
    ExtensionFailure,
    Manifest,
    PackageInstallState,
    PackageManager,
)
from openjiuwen.core.extension.conflicts import ConflictDiagnostics
from openjiuwen.core.extension.management import QueryResult, context_for

from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from e2a.models import E2AEnvelope
from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.management import adapter as adapter_module
from jiuwenswarm.extensions_v2.management import catalog as catalog_module
from jiuwenswarm.extensions_v2.management import containers as containers_module
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    ExtensionInstallRecord,
    ExtensionInstallState,
)
from jiuwenswarm.server.runtime.marketplace.hub_client import HubNotFoundError
from tests.unit_tests.extensions_v2.core_compat import requires_rooted_startup

from .support import EMPTY_EXTENSION, METADATA_EXTENSION, archive_package, make_bus, write_package


def _request(method: ReqMethod, params: Any) -> AgentRequest:
    return AgentRequest(
        request_id="manage-1",
        channel_id="web",
        req_method=method,
        params=params,
        metadata={"trace": "trace-1"},
        agent_ref=AgentRef.default(),
    )


async def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ExtensionManager:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus(), host_version="0.2.10")
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    return manager


async def test_enable_disabled_missing_dependency_returns_pending_conflict(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = write_package(tmp_path / "source", package_id="test.app", enable=False,
                           requires=(("test.missing", ">=1.0.0"),))
    outcomes = await containers_module.install_sources(
        manager, ExtensionInstallState.for_install_dir(manager.install_dir), [source], origin="user",
    )
    assert outcomes[0].overall_status == "disabled"

    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "test.app", "enable": True},
    ))

    assert response.ok and response.payload["pending_conflict"] is True
    issues = await manager.conflict_snapshot()
    assert issues[0]["options"] == ["test.app"]
    await manager.resolve_conflict(issues[0]["id"], "test.app")
    assert not (await manager.query()).active
    await manager.shutdown()


async def test_enable_startup_copy_without_ledger_checks_dependencies(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = write_package(tmp_path / "source", enable=False, requires=(("test.missing", ">=1.0.0"),))
    PackageManager(manager.install_dir).copy_into_store(source, containers_module.load_manifest(source))
    await manager.load_installed()
    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "test.pkg", "enable": True},
    ))
    assert response.ok and response.payload["pending_conflict"]
    assert (await manager.conflict_snapshot())[0]["options"] == ["test.pkg"]
    await manager.shutdown()


@pytest.mark.parametrize("locale, message", [
    ("zh", "请先处理启动时发现的插件冲突。"),
    ("en", "Please resolve the plugin conflicts found at startup first."),
])
@pytest.mark.parametrize("method, params", [
    (ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["test.new"]}),
    (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": ["C:/packages/new.zip"]}),
    (ReqMethod.EXTENSIONS_V2_IMPORT, {"path": "C:/packages/new.zip"}),
])
async def test_startup_rejects_install_before_resolving_sources(
    tmp_path, monkeypatch, locale, message, method, params,
):
    manager = await _manager(tmp_path, monkeypatch)
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.set_startup_pending("gateway", True)
    archive = archive_package(write_package(tmp_path / "source"))
    params = dict(params)
    if "paths" in params:
        params["paths"] = [str(archive)]
    if "path" in params:
        params["path"] = str(archive)
    reconcile = AsyncMock()
    resolve = AsyncMock()
    monkeypatch.setattr(adapter_module, "_reconcile_missing_copies", reconcile)
    monkeypatch.setattr(adapter_module, "_resolve_container_source", resolve)

    response = await PackageManagementAdapter().handle(_request(method, {**params, "locale": locale}))

    assert not response.ok
    assert response.payload["error"] == message
    assert "code" not in response.payload
    reconcile.assert_not_awaited()
    resolve.assert_not_awaited()
    assert diagnostics.candidates("agentserver") == ()
    await manager.shutdown()


async def test_package_id_batch_cycle_is_staged_together(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    first = write_package(tmp_path / "sources", package_id="test.a", requires=(("test.b", ">=1.0.0"),))
    second = write_package(tmp_path / "sources", package_id="test.b", requires=(("test.a", ">=1.0.0"),))
    monkeypatch.setattr(adapter_module, "_resolve_container_source", AsyncMock(side_effect=[
        SimpleNamespace(source=first, origin="preset", asset_id=""),
        SimpleNamespace(source=second, origin="hub", asset_id="asset-b"),
    ]))

    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["test.a", "test.b"]},
    ))

    assert response.ok and response.payload["pending_conflict"]
    assert len(response.payload["pending_packages"]) == 2
    assert not (manager.install_dir / "test.a").exists()
    assert not (manager.install_dir / "test.b").exists()
    assert set((await manager.conflict_snapshot())[0]["options"]) == {"test.a", "test.b"}
    rows = ConflictDiagnostics(manager.report_path).candidate_containers("agentserver")
    assert {row["asset_id"] for _, row in rows} == {"", "asset-b"}
    assert response.payload["pending_packages"] == [
        {"package_id": "test.a", "version": "1.0.0", "operation_id": rows[0][0].name},
        {"package_id": "test.b", "version": "1.0.0", "operation_id": rows[1][0].name},
    ]
    await manager.shutdown()


async def test_stale_conflict_response_contains_no_error_code(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)

    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
        {"package_id": "test.a", "enable": False, "issue_id": "stale", "locale": "zh"},
    ))

    assert not response.ok
    assert "code" not in response.payload
    assert response.payload["error"] == "冲突内容已变化，请重新选择。"
    await manager.shutdown()


@pytest.mark.parametrize("locale", ["zh", "en"])
@pytest.mark.parametrize("query", [True, False])
async def test_conflict_errors_are_localized_without_internal_details(tmp_path, monkeypatch, locale, query):
    manager = await _manager(tmp_path, monkeypatch)
    try:
        if query:
            method = ReqMethod.EXTENSIONS_V2_QUERY
            params = {"conflicts": True, "locale": locale}
            monkeypatch.setattr(manager, "conflict_snapshot", AsyncMock(side_effect=ValueError("private-path")))
        else:
            method = ReqMethod.EXTENSIONS_V2_SET_ENABLED
            params = {"package_id": "test.a", "enable": False, "issue_id": "issue", "locale": locale}
            failure = ExtensionFailure(StatusCode.EXTENSION_MANIFEST_INVALID, reason="private-path")
            monkeypatch.setattr(manager, "resolve_conflict", AsyncMock(side_effect=failure))

        response = await PackageManagementAdapter().handle(_request(method, params))
        assert not response.ok and "code" not in response.payload
        assert "private-path" not in response.payload["error"]
        assert ("Please try again" if locale == "en" else "请重试") in response.payload["error"]
    finally:
        await manager.shutdown()


async def test_conflict_preserves_the_instruction_to_disable_a_dependent_first(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    try:
        failure = ExtensionFailure(StatusCode.EXTENSION_PACKAGE_IN_USE, package_id="test.a", dependents="test.b")
        monkeypatch.setattr(manager, "resolve_conflict", AsyncMock(side_effect=failure))
        response = await PackageManagementAdapter().handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "test.a", "enable": False, "issue_id": "issue", "locale": "zh"},
        ))
        assert not response.ok and "code" not in response.payload
        assert response.payload["error"] == "请先关闭「test.b」，它正在使用此插件。"
    finally:
        await manager.shutdown()


async def test_request_install_query_reload_and_uninstall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    source = write_package(tmp_path / "source", module_source=METADATA_EXTENSION)
    adapter = PackageManagementAdapter()
    request = _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(source))]})

    installed = await adapter.handle(request)

    assert installed.ok
    assert installed.payload["reports"][0]["status"] == "SUCCESS"
    assert (installed.request_id, installed.metadata, installed.agent_ref) == (
        request.request_id, request.metadata, request.agent_ref,
    )
    state = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))
    assert state.payload["state"]["active"][0]["generation"] == 1
    assert state.payload["state"]["published"]["test.pkg"]
    json.dumps(state.payload)

    installed_package = installed.payload["installed_packages"][0]
    assert installed_package["version"] == "1.0.0"
    assert installed_package["generation"] == 1
    entry = Path(installed_package["install_path"]) / "extension.py"
    assert entry.parent == manager.install_dir / "test.pkg" / "1.0.0"
    entry.write_text(
        METADATA_EXTENSION.replace(
            "return (metadata.package_id, metadata.package_version, str(metadata.root))", 'return "new code"',
        ),
        encoding="utf-8",
    )
    reloaded = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "test.pkg"}))
    assert reloaded.payload["reports"][0]["current_generation"] == 2
    assert await manager.registry.context.bus.trigger(Event("test.event", {})) == "new code"

    removed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "test.pkg"}))
    assert removed.payload["reports"][0]["status"] == "SUCCESS"
    assert (await manager.query()).active == ()
    assert not entry.exists()


async def test_request_set_enabled_keeps_the_installed_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source", module_source=METADATA_EXTENSION)])
    adapter = PackageManagementAdapter()

    disabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "test.pkg", "enable": False})
    )

    assert disabled.ok and disabled.payload["reports"][0]["operation"] == "disable"
    assert (await manager.query()).active == ()
    assert (manager.install_dir / "test.pkg" / "1.0.0").is_dir()


@pytest.mark.parametrize("locale, message", [
    ("zh", "请先关闭「demo.app」，它正在使用此插件。"),
    ("en", "Disable demo.app first. It is using this plugin."),
])
async def test_gateway_disable_keeps_the_active_claim_when_a_dependent_blocks_it(
    tmp_path, monkeypatch, locale, message,
):
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id="demo.base", version="1.0.0", origin="user",
        active=True, enabled=True, domain="gateway", status="active",
    ))

    async def blocked(package_id, version):
        assert (package_id, version) == ("demo.base", "1.0.0")
        raise ExtensionFailure(StatusCode.EXTENSION_PACKAGE_IN_USE, package_id=package_id, dependents="demo.app")

    monkeypatch.setattr(manager.registry.context.install_report, "check_disable", blocked)
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.base", "enable": False, "locale": locale})
    )
    assert not response.ok
    assert response.payload["error"] == message
    assert "code" not in response.payload
    record = store.get("demo.base")
    assert record.active and record.enabled and record.status == "active"
    await manager.shutdown()


async def test_gateway_enable_targets_the_newest_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    for version, installed_at in (
        ("1.8.9", "2026-12-02T00:00:00+00:00"),
        ("1.8.4", "2026-12-02T00:03:00+00:00"),
    ):
        store.upsert(ExtensionInstallRecord(
            package_id="webui.application-forms", version=version, origin="user",
            active=False, enabled=False, domain="gateway", status="disabled",
            installed_at=installed_at,
        ))

    enabled = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "webui.application-forms", "enable": True},
        )
    )

    assert enabled.ok
    record = store.get("webui.application-forms")
    assert record.version == "1.8.9"
    assert record.active is True


async def test_request_enable_notifies_ready_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source", module_source=METADATA_EXTENSION)])
    adapter = PackageManagementAdapter()
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
        lambda: SimpleNamespace(notify_packages_changed=notify),
    )

    disabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "test.pkg", "enable": False})
    )
    enabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "test.pkg", "enable": True})
    )

    assert disabled.ok and "ui_notified" not in disabled.payload
    assert enabled.ok and enabled.payload["reports"][0]["operation"] == "enable"
    assert enabled.payload["ui_notified"] is True
    notify.assert_awaited_once_with(["test.pkg"])


async def test_install_switches_to_a_new_version_and_rejects_the_same_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    first = archive_package(write_package(tmp_path / "v1", version="1.0.0"))
    second = archive_package(write_package(tmp_path / "v2", version="1.1.0"))

    installed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(first)]})
    )
    upgraded = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(second)]})
    )

    assert installed.payload["reports"][0]["status"] == "SUCCESS"
    assert upgraded.payload["reports"][0]["status"] == "SUCCESS"
    assert (manager.install_dir / "test.pkg" / "1.0.0").is_dir()
    assert (manager.install_dir / "test.pkg" / "1.1.0").is_dir()
    assert [record.version for record in (await manager.query()).active] == ["1.1.0"]

    duplicate = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(second)]})
    )

    assert duplicate.payload["reports"][0]["status"] == "FAILED"
    assert duplicate.payload["reports"][0]["error"]["code"] == "EXTENSION_PACKAGE_EXISTS"


async def test_catalog_lists_disabled_installed_agentserver_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source", enable=False)])
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"})
    )
    listed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_CATALOG,
            {"scope": "mine", "filter": "mine", "page": 1, "page_size": 20},
        )
    )

    assert response.ok
    assert listed.ok
    assert listed.payload["packages"] == response.payload["packages"]
    assert len(response.payload["packages"]) == 1
    card = response.payload["packages"][0]
    assert card.pop("update_time") > 0
    assert card == {
        "id": "test.pkg",
        "packageId": "test.pkg",
        "assetId": "",
        "version": "1.0.0",
        "installedVersion": "1.0.0",
        "versions": ["1.0.0"],
        "displayName": {"zh": "test.pkg", "en": "test.pkg"},
        "displayDescription": {"zh": "", "en": ""},
        "tags": [],
        "category": "",
        "avatar": None,
        "source": "local",
        "origin": "user",
        "kind": "plugin",
        "membersCount": 1,
        "overallStatus": "disabled",
        "installed": True,
        "active": False,
        "enabled": False,
    }


async def test_catalog_prefers_hub_update_time_from_install_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    adapter = PackageManagementAdapter()
    source = write_package(tmp_path / "source")
    installed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(source))]})
    )
    assert installed.payload["reports"][0]["status"] == "SUCCESS"

    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    record = store.get("test.pkg")
    assert record is not None
    store.upsert(replace(record, update_time=1_700_000_000_000))

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"})
    )

    assert response.ok
    assert response.payload["packages"][0]["update_time"] == 1_700_000_000_000


async def test_failed_reload_returns_report_and_preserves_old_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source", module_source=METADATA_EXTENSION)])
    entry = manager.install_dir / "test.pkg" / "1.0.0" / "extension.py"
    entry.write_text('raise RuntimeError("bad replacement")\n', encoding="utf-8")

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "test.pkg"})
    )

    report = response.payload["reports"][0]
    assert response.ok and report["status"] == "FAILED"
    assert report["error"]["code"] == "EXTENSION_LOAD_FAILED"
    assert (await manager.query()).active[0].generation == 1
    assert (await manager.registry.context.bus.trigger(Event("test.event", {})))[0] == "test.pkg"
    json.dumps(response.payload)


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (ReqMethod.EXTENSIONS_V2_INSTALL, {}),
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": []}),
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": "source"}),
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": ["relative/path"]}),
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [False]}),
        (ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": ""}),
        (ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "bad name"}),
        (ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "pkg..name"}),
        (ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "../pkg"}),
        (ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "x" * 129}),
        (ReqMethod.EXTENSIONS_V2_QUERY, {"extra": "ignored"}),
        (ReqMethod.EXTENSIONS_V2_QUERY, []),
        (ReqMethod.EXTENSIONS_V2_UNINSTALL, {}),
        (ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": 42}),
        (ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "asset-1", "version": 1}),
        (ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "asset-1", "version": "1 0"}),
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["asset-1"], "version": "1/0"}),
        (ReqMethod.WEBUI_DISPATCH, {}),
    ],
)
async def test_invalid_request_is_rejected_before_resolving_runtime(
    method: ReqMethod, params: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_runtime_lookup() -> None:
        raise AssertionError("invalid request reached the runtime")

    monkeypatch.setattr(adapter_module, "get_extension_manager", unexpected_runtime_lookup)
    request = _request(method, params)
    response = await PackageManagementAdapter().handle(request)

    assert not response.ok and response.payload["code"] == "INVALID_PARAMS"
    assert response.agent_ref == request.agent_ref


@pytest.mark.parametrize("uninitialized", [False, True])
async def test_unavailable_manager_is_not_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uninitialized: bool,
) -> None:
    manager = None
    if uninitialized:
        manager = ExtensionManager(
            tmp_path,
            report_path=tmp_path.parent / (tmp_path.name + "-report.yaml"),
        )
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    response = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))
    assert not response.ok
    assert response.payload["code"] == "EXTENSION_MANAGER_NOT_INITIALIZED"
    assert manager is None or not manager.initialized


async def test_gateway_proxies_preserve_method_and_request_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.channel_manager.web import extension_package_handlers as proxy_module
    handlers: dict[str, Any] = {}
    channel = SimpleNamespace(register_method=lambda method, handler: handlers.setdefault(method, handler))
    proxy = AsyncMock()
    client = object()
    monkeypatch.setattr(proxy_module, "proxy_unary_request", proxy)
    monkeypatch.setattr(proxy_module, "_sync_gateway_members", AsyncMock())
    proxy_module.register_extension_package_handlers(channel, lambda: client)

    assert set(handlers) == PackageManagementAdapter.methods
    for method, handler in handlers.items():
        params = {"package_id": "test.pkg"}
        await handler("socket", "req-1", params, "session-1", user_id="user-1")
        call = proxy.await_args.kwargs
        assert call["req_method"].value == method
        assert call["params"] is params
        assert call["agent_client"] is client
        assert call["drop_params"] == ("session_id",)
        assert call["preserve_error_payload"] is True
        assert (call["req_id"], call["session_id"], call["user_id"]) == ("req-1", "session-1", "user-1")


@pytest.mark.parametrize("suffix", [".zip", ".ZIP"])
async def test_install_returns_actual_store_path_without_extra_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    source = write_package(tmp_path / "source with spaces" / "扩展包")
    source = archive_package(source, suffix=suffix)
    query = AsyncMock(wraps=manager.query)
    monkeypatch.setattr(manager, "query", query)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )

    assert response.ok and response.payload["reports"][0]["status"] == "SUCCESS"
    installed = response.payload["installed_packages"]
    assert installed == [{
        "package_id": "test.pkg", "version": "1.0.0", "generation": 1,
        "install_path": str((manager.install_dir / "test.pkg" / "1.0.0").resolve()),
    }]
    assert Path(installed[0]["install_path"]).is_absolute()
    assert (Path(installed[0]["install_path"]) / "manifest.json").is_file()
    assert installed[0]["install_path"] != str(source)
    query.assert_not_awaited()
    json.dumps(response.payload)


def _write_bundle_member(
    root: Path, package_id: str, domain: str, *, requires_host: str | None = None,
) -> None:
    root.mkdir(parents=True)
    manifest: dict[str, object] = {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": package_id, "version": "1.0.0", "domain": domain},
        "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
    }
    if requires_host is not None:
        manifest["requires"] = {"host": requires_host}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "extension.py").write_text(EMPTY_EXTENSION, encoding="utf-8")


def _write_bundle(
    root: Path,
    bundle_id: str,
    version: str,
    *,
    member_requires_host: str | None = None,
) -> None:
    """Write a one-member bundle root whose member is an AgentServer package."""

    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": bundle_id, "version": version},
                "members": [{"path": "plugins/demo.agentserver"}],
            }
        ),
        encoding="utf-8",
    )
    _write_bundle_member(
        root / "plugins" / "demo.agentserver",
        "demo.agentserver",
        "agentserver",
        requires_host=member_requires_host,
    )


async def test_import_installs_a_package_from_a_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = archive_package(write_package(tmp_path / "source"))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)})
    )

    assert response.ok
    assert response.payload["reports"][0]["status"] == "SUCCESS"
    assert (manager.install_dir / "test.pkg" / "1.0.0" / "manifest.json").is_file()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert store.get("test.pkg", "1.0.0") is not None


async def test_import_inspection_identifies_zip_without_installing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
        lambda: SimpleNamespace(notify_packages_changed=notify),
    )
    source = archive_package(write_package(tmp_path / "source"))
    adapter = PackageManagementAdapter()

    inspected = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source), "inspect": True})
    )

    assert inspected.ok
    assert inspected.payload == {"package_id": "test.pkg", "enabled": True}
    assert (await manager.query()).active == ()
    assert not (manager.install_dir / "test.pkg").exists()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert store.get("test.pkg", "1.0.0") is None
    notify.assert_not_awaited()

    imported = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)}))

    assert imported.ok
    assert imported.payload["reports"][0]["status"] == "SUCCESS"
    notify.assert_awaited_once_with(["test.pkg"])


async def test_inspection_of_disabled_package_does_not_check_missing_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    source = archive_package(
        write_package(tmp_path / "source", enable=False, requires=[("missing.dep", ">=1.0.0")])
    )

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source), "inspect": True})
    )

    assert response.ok
    assert response.payload == {"package_id": "test.pkg", "enabled": False}
    assert not (manager.install_dir / "test.pkg").exists()


@pytest.mark.parametrize("gateway_enabled", [False, True, None])
async def test_import_preview_uses_member_switches_for_bundles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway_enabled: bool | None,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0")
    manifest = root / "manifest.json"
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    spec["members"].append({"path": "plugins/demo.gateway"})
    manifest.write_text(json.dumps(spec), encoding="utf-8")
    if gateway_enabled is not None:
        _write_bundle_member(root / "plugins/demo.gateway", "demo.gateway", "gateway")
    for member, enabled in (("demo.agentserver", False), ("demo.gateway", gateway_enabled)):
        if enabled is None:  # Broken member must still route to the system importer.
            continue
        path = root / "plugins" / member / "manifest.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["enable"] = enabled
        path.write_text(json.dumps(document), encoding="utf-8")

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root)), "inspect": True})
    )

    assert response.ok
    assert response.payload == {"package_id": "demo.suite", "enabled": bool(gateway_enabled)}
    assert not (manager.install_dir / "demo.suite").exists()


async def test_import_defers_gateway_ui_notification_to_its_activation_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr("jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
                        lambda: SimpleNamespace(notify_packages_changed=notify))
    root = tmp_path / "theme"
    _write_bundle_member(root, "theme.test", "gateway")
    source = archive_package(root)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)})
    )

    assert response.ok
    assert response.payload["reports"][0]["status"] == "SUCCESS"
    assert response.payload["bundle"]["overallStatus"] == "pending"
    assert response.payload["ui_notified"] is False
    notify.assert_not_awaited()


async def test_import_installs_a_bundle_and_writes_container_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": "demo.suite", "version": "1.0.0"},
                "members": [
                    {"path": "plugins/demo.agentserver"},
                    {"path": "plugins/demo.gateway"},
                ],
            }
        ),
        encoding="utf-8",
    )
    _write_bundle_member(root / "plugins" / "demo.agentserver", "demo.agentserver", "agentserver")
    _write_bundle_member(root / "plugins" / "demo.gateway", "demo.gateway", "gateway")
    archive = archive_package(root)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)})
    )

    assert response.ok
    assert response.payload["bundle"]["bundleId"] == "demo.suite"
    reports = {item["package_id"]: item["status"] for item in response.payload["reports"]}
    assert reports["demo.agentserver"] == "SUCCESS"
    bundle_root = manager.install_dir / "demo.suite" / "1.0.0"
    for package_id in ("demo.agentserver", "demo.gateway"):
        assert (bundle_root / "plugins" / package_id / "manifest.json").is_file()
        assert not (manager.install_dir / package_id).exists()
    assert (bundle_root / "manifest.json").is_file()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    container = store.get_bundle("demo.suite")
    assert container is not None
    assert container.status in {"active", "partial"}
    gateway = store.get_bundle_member("demo.suite", "1.0.0", "demo.gateway")
    assert gateway is not None and gateway.status in {"pending", "active"}


async def test_install_package_ids_selects_the_requested_market_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    # The older version sorts first; a resolver that ignores the version picks it.
    _write_bundle(examples / "bundle-1.0.0", "demo.suite", "1.0.0")
    _write_bundle(examples / "bundle-1.1.0", "demo.suite", "1.1.0")
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    adapter = PackageManagementAdapter()

    current = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["demo.suite"]})
    )
    assert current.ok
    assert current.payload["reports"][0]["status"] == "SUCCESS"

    switched = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_INSTALL,
            {"package_ids": ["demo.suite"], "version": "1.1.0"},
        )
    )

    assert switched.ok
    assert switched.payload["reports"][0]["status"] == "SUCCESS"
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert store.get_bundle("demo.suite", "1.0.0") is not None
    assert store.get_bundle("demo.suite", "1.1.0") is not None
    assert store.active_bundle("demo.suite").version == "1.1.0"
    assert (manager.install_dir / "demo.suite" / "1.0.0").is_dir()
    assert (manager.install_dir / "demo.suite" / "1.1.0").is_dir()


async def test_install_of_a_missing_market_version_reports_package_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    _write_bundle(examples / "bundle-1.0.0", "demo.suite", "1.0.0")
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(
        adapter_module, "get_hub_system_plugin", AsyncMock(side_effect=HubNotFoundError("asset not found")),
    )

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_INSTALL,
            {"package_ids": ["demo.suite"], "version": "0.9.0"},
        )
    )

    assert not response.ok
    assert response.payload["code"] == "PACKAGE_NOT_FOUND"
    assert not (manager.install_dir / "demo.suite").exists()


async def test_query_reports_bundle_member_identity_from_its_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0")
    adapter = PackageManagementAdapter()

    installed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )
    assert installed.ok

    state = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))

    assert state.ok
    members = {
        item["package_id"]: item
        for item in state.payload["state"]["installed_packages"]
        if item["package_id"] != "demo.suite"
    }
    member = members["demo.agentserver"]
    assert member["version"] == "1.0.0"
    assert member["domain"] == "agentserver"
    assert Path(member["install_path"]) == (
        manager.install_dir / "demo.suite" / "1.0.0" / "plugins" / "demo.agentserver"
    )
    assert "plugins" not in members


async def test_show_of_a_bundle_member_reports_its_installed_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0")
    adapter = PackageManagementAdapter()
    installed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )
    assert installed.ok

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "demo.agentserver"})
    )

    assert response.ok
    package = response.payload["package"]
    assert package["kind"] == "plugin"
    assert package["installed"] is True
    assert package["installedVersion"] == "1.0.0"
    assert package["active"] is True
    assert package["enabled"] is True
    assert package["overallStatus"] == "enabled"


async def test_show_of_a_standalone_copy_is_not_overridden_by_a_member_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    adapter = PackageManagementAdapter()
    standalone = archive_package(
        write_package(tmp_path / "standalone", package_id="demo.agentserver")
    )
    installed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(standalone)]})
    )
    assert installed.ok
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0")
    imported = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )
    assert imported.ok
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    member = store.get_bundle_member("demo.suite", "1.0.0", "demo.agentserver")
    assert member is not None and member.active is False

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "demo.agentserver"})
    )

    assert response.ok
    package = response.payload["package"]
    assert package["installed"] is True
    assert package["active"] is True
    assert package["installedVersion"] == "1.0.0"


async def test_import_stages_a_bundle_member_requiring_a_newer_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(containers_module, "get_runtime_version", lambda: "0.2.10")
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0", member_requires_host=">=999.0.0")

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )

    assert response.ok
    assert response.payload["pending_conflict"]
    pending = response.payload["pending_packages"]
    assert len(pending) == 1
    assert (pending[0]["package_id"], pending[0]["version"]) == ("demo.suite", "1.0.0")
    assert pending[0]["operation_id"]
    issues = await manager.conflict_snapshot()
    assert issues and "message" in issues[0] and "code" not in issues[0]
    assert not (manager.install_dir / "demo.suite").exists()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert store.get_bundle("demo.suite") is None


async def test_import_accepts_a_bundle_member_requiring_the_current_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(containers_module, "get_runtime_version", lambda: "0.2.10")
    root = tmp_path / "bundle"
    _write_bundle(root, "demo.suite", "1.0.0", member_requires_host=">=0.2.0")

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )

    assert response.ok
    assert response.payload["reports"][0]["status"] == "SUCCESS"
    assert (manager.install_dir / "demo.suite" / "1.0.0").is_dir()


async def test_import_requires_one_absolute_zip_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"paths": []})
    )

    assert not response.ok
    assert response.payload["code"] == "INVALID_PARAMS"


async def test_install_paths_only_describe_successful_reports_from_this_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr("jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
                        lambda: SimpleNamespace(notify_packages_changed=notify))
    await manager.install([write_package(tmp_path / "old", package_id="existing.pkg")])
    good = write_package(tmp_path / "good", package_id="new.pkg")
    bad = write_package(tmp_path / "bad", package_id="broken.pkg", module_source='raise RuntimeError("broken")')

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(good)), str(archive_package(bad))]})
    )

    assert response.ok
    assert {report["package_id"]: report["status"] for report in response.payload["reports"]} == {
        "new.pkg": "SUCCESS", "broken.pkg": "FAILED",
    }
    assert [item["package_id"] for item in response.payload["installed_packages"]] == ["new.pkg"]
    assert response.payload["ui_notified"] is True
    notify.assert_awaited_once_with(["new.pkg"])


@pytest.mark.parametrize("notification", [None, False, OSError("connection closed")])
async def test_install_notification_failure_preserves_successful_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notification: object,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    notify = AsyncMock(return_value=False, side_effect=notification if isinstance(notification, OSError) else None)
    runtime = None if notification is None else SimpleNamespace(notify_packages_changed=notify)
    monkeypatch.setattr("jiuwenswarm.extensions_v2.assembly.get_webui_runtime", lambda: runtime)
    source = archive_package(write_package(tmp_path / "source"))

    response = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]}))

    assert response.ok and response.payload["reports"][0]["status"] == "SUCCESS"
    assert response.payload["ui_notified"] is False
    assert (await manager.query("test.pkg")).active[0].package_id == "test.pkg"


@pytest.mark.asyncio
async def test_notification_side_failure_keeps_the_install_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)

    async def unavailable(*args: Any, **kwargs: Any) -> bool:
        raise OSError("state store unavailable")

    monkeypatch.setattr(adapter_module, "_notify_installed_packages", unavailable)
    source = archive_package(write_package(tmp_path / "source"))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )

    assert response.ok and response.payload["reports"][0]["status"] == "SUCCESS"
    assert response.payload["ui_notified"] is False
    assert (await manager.query("test.pkg")).active[0].package_id == "test.pkg"


async def test_failed_install_does_not_notify_ready_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr("jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
                        lambda: SimpleNamespace(notify_packages_changed=notify))
    source = archive_package(write_package(tmp_path / "source", module_source='raise RuntimeError("broken")'))

    response = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]}))

    assert response.ok and response.payload["reports"][0]["status"] == "FAILED"
    assert response.payload["ui_notified"] is False
    notify.assert_not_awaited()


async def test_web_install_notifies_mounted_slot_and_renders_on_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.channel_manager.web import extension_package_handlers as proxy_module
    from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
    from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
    from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
    from jiuwenswarm.extensions_v2.webui.transport import RenderTransport
    from agent_gateway.channel_manager.web.web_connect import WebChannel
    from agent_gateway.message_handler.message_handler import MessageHandler

    source = write_package(tmp_path / "source", module_source='''\
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderTarget, UiRenderInput

class Extension:
    def register(self, registrar):
        registrar.register_event_handler("ui.ready", self.ready, {"target.slot_id": "conversation.input.below"})

    async def ready(self, event, ops, next_handler):
        receipt = await next_handler(event)
        target = RenderTarget(ops.session_context.session_id, "conversation.input.below", "test.pkg", "panel")
        await ops.ui.render(UiRenderInput(target, root=RenderNode("Text", {"value": "Installed without a page reload"})))
        return receipt

def create_extension():
    return Extension()
''')
    manifest = source / "manifest.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["ui"] = {
        "apiVersion": 1,
        "items": [
            {
                "type": "web.slot.contribution",
                "id": "panel",
                "slot": "conversation.input.below",
                "renderer": {"kind": "webui-tree"},
            }
        ],
    }
    manifest.write_text(json.dumps(document, indent=2), encoding="utf-8")
    manager = ExtensionManager(
        tmp_path / "installed",
        report_path=tmp_path / "report.yaml",
        store_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
    )
    bus = make_bus()
    push = SimpleNamespace(send_push=AsyncMock(return_value=True))
    runtime = WebUIRuntime(bus=bus, transport=RenderTransport(push=push), catalog=WebUICatalogService(manager.active_packages))
    await manager.init(bus, host_event_types=runtime.register_event_types, host_handlers=runtime.register_handlers)
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    monkeypatch.setattr("jiuwenswarm.extensions_v2.assembly.get_webui_runtime", lambda: runtime)
    ready = AgentRequest(
        request_id="ready-before-install", channel_id="web", session_id="session-1", req_method=ReqMethod.WEBUI_DISPATCH,
        metadata={"ws_id": "ws-1"}, params={"event": "ui.ready", "payload": {},
            "target": {"slot_id": "conversation.input.below", "package_id": "", "instance_key": ""}},
    )
    try:
        assert (await WebUIDispatchAdapter().handle(ready)).payload["code"] == "NO_CONTRIBUTION"
        push.send_push.assert_not_awaited()
        handlers: dict[str, Any] = {}
        async def send_request(envelope: E2AEnvelope) -> AgentResponse:
            return await PackageManagementAdapter().handle(e2a_to_agent_request(envelope))
        channel = SimpleNamespace(channel_id="web", send_response=AsyncMock(),
                                  register_method=lambda method, handler: handlers.setdefault(method, handler))
        proxy_module.register_extension_package_handlers(channel, lambda: SimpleNamespace(send_request=send_request))

        await handlers[ReqMethod.EXTENSIONS_V2_INSTALL.value](
            "socket", "web-install", {"paths": [str(archive_package(source))]}, "session-1", user_id="web-user",
        )

        assert channel.send_response.await_args.kwargs["payload"]["ui_notified"] is True
        push.send_push.assert_awaited_once()
        notification = push.send_push.await_args.args[0]
        assert notification["metadata"] == {"ws_id": "ws-1"}
        assert notification["payload"] == {"event_type": "extensions.v2.installed",
                                           "package_ids": ["test.pkg"], "session_id": "session-1"}
        web_channel = object.__new__(WebChannel)
        web_channel._session_busy = {}
        web_channel._clients_by_key = {}
        web_channel._ws_by_id = {"ws-1": object()}
        web_channel._a4p_rebound_ws = {}
        web_channel._broadcast_to = AsyncMock()
        chunk = SimpleNamespace(request_id=notification["request_id"], channel_id="web",
                                payload=notification["payload"], metadata=notification["metadata"])
        message = MessageHandler._chunk_to_message(chunk, session_id="session-1")
        await web_channel.send(message)
        web_channel._broadcast_to.assert_awaited_once()
        wire_frame = web_channel._broadcast_to.await_args.args[0]
        assert wire_frame["event"] == "extensions.v2.installed"
        assert wire_frame["payload"]["package_ids"] == ["test.pkg"]
        # The mounted frontend slot responds to the notification on the same connection.
        ready.params["target"]["package_id"] = wire_frame["payload"]["package_ids"][0]
        assert (await WebUIDispatchAdapter().handle(ready)).payload["accepted"] is True
        frame = push.send_push.await_args.args[0]["payload"]
        assert frame["event_type"] == "webui.render"
        assert frame["root"]["props"]["value"] == "Installed without a page reload"
    finally:
        await manager.shutdown()


async def test_install_does_not_guess_a_path_for_a_different_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    active_packages = manager.active_packages

    def different_generation() -> tuple[ActivePackageRecord, ...]:
        return tuple(replace(record, generation=record.generation + 1) for record in active_packages())

    monkeypatch.setattr(manager, "active_packages", different_generation)
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(write_package(tmp_path / "source")))]})
    )

    assert response.ok and response.payload["reports"][0]["status"] == "SUCCESS"
    assert response.payload["installed_packages"] == []


@pytest.mark.parametrize("session_id", [None, "web-session"])
async def test_web_command_parameters_cross_the_real_gateway_proxy_and_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_id: str | None,
) -> None:
    from agent_gateway.channel_manager.web import extension_package_handlers as proxy_module
    await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    envelopes: list[E2AEnvelope] = []
    handlers: dict[str, Any] = {}

    async def send_request(envelope: E2AEnvelope) -> AgentResponse:
        envelopes.append(envelope)
        return await adapter.handle(e2a_to_agent_request(envelope))

    client = SimpleNamespace(send_request=send_request)
    channel = SimpleNamespace(
        channel_id="web", send_response=AsyncMock(),
        register_method=lambda method, handler: handlers.setdefault(method, handler),
    )
    proxy_module.register_extension_package_handlers(channel, lambda: client)
    source = write_package(tmp_path / "source")
    for method, args in (
        (ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(source))]}),
        (ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "test.pkg"}),
        (ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "test.pkg"}),
        (ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "test.pkg"}),
    ):
        params = {**args} if session_id is None else {"session_id": session_id, **args}
        await handlers[method.value]("socket", method.value, params, session_id, user_id="web-user")
        response = channel.send_response.await_args.kwargs
        assert response["ok"] is True
        if method == ReqMethod.EXTENSIONS_V2_QUERY:
            assert response["payload"]["state"]["active"][0]["root"]
        else:
            assert response["payload"]["reports"][0]["status"] == "SUCCESS"
        assert envelopes[-1].params == args
        assert envelopes[-1].session_id == session_id
        assert envelopes[-1].user_id == "web-user"
        if session_id is None:
            assert "session_id" not in params
        else:
            assert params["session_id"] == session_id
    assert len(envelopes) == 4


async def test_gateway_preserves_unknown_outcome_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.channel_manager.web import extension_package_handlers as proxy_module
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "install", AsyncMock(side_effect=RuntimeError("lost report")))
    adapter = PackageManagementAdapter()
    handlers: dict[str, Any] = {}

    async def send_request(envelope: E2AEnvelope) -> AgentResponse:
        return await adapter.handle(e2a_to_agent_request(envelope))

    channel = SimpleNamespace(
        channel_id="web", send_response=AsyncMock(),
        register_method=lambda method, handler: handlers.setdefault(method, handler),
    )
    proxy_module.register_extension_package_handlers(channel, lambda: SimpleNamespace(send_request=send_request))
    source = archive_package(write_package(tmp_path / "source"))
    await handlers[ReqMethod.EXTENSIONS_V2_INSTALL.value](
        "socket", "install-unknown", {"session_id": "session", "paths": [str(source)]}, "session",
    )

    response = channel.send_response.await_args.kwargs
    assert response["ok"] is False
    assert response["payload"]["outcome"] == "unknown"
    assert response["payload"]["state"]["active"] == []
    manager.install.assert_awaited_once()


@pytest.mark.parametrize("source_kind", ["directory", "zip_directory", "text_file", "missing_zip"])
async def test_external_install_rejects_non_zip_files_before_runtime_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source_kind: str,
) -> None:
    source = tmp_path / ("package.zip" if source_kind in {"zip_directory", "missing_zip"} else "package")
    if source_kind in {"directory", "zip_directory"}:
        source.mkdir()
    elif source_kind == "text_file":
        source.write_text("not a zip", encoding="utf-8")

    def unexpected_runtime_lookup() -> None:
        raise AssertionError("invalid install source reached the runtime")

    monkeypatch.setattr(adapter_module, "get_extension_manager", unexpected_runtime_lookup)
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )
    assert not response.ok and response.payload["code"] == "INVALID_PARAMS"
    assert "zip" in response.payload["error"]


async def test_zip_module_error_is_reported_after_source_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    source = write_package(tmp_path / "source", module_source="import definitely_missing_extension_module")
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(source))]})
    )
    assert response.ok
    report = response.payload["reports"][0]
    assert report["status"] == "FAILED"
    assert report["error"]["code"] == "EXTENSION_LOAD_FAILED"
    assert "definitely_missing_extension_module" in report["error"]["message"]


async def test_query_includes_ids_for_installed_but_inactive_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    source = write_package(tmp_path / "source", package_id="inactive.pkg", enable=False)
    installed = manager.install_dir / "inactive.pkg" / "1.0.0"
    assert (await manager.install([source]))[0].status == "SUCCESS"
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "inactive.pkg"})
    )
    assert response.ok and response.payload["state"]["active"] == []
    assert response.payload["state"]["installed_packages"] == [{
        "package_id": "inactive.pkg", "version": "1.0.0", "domain": "agentserver", "install_path": str(installed),
    }]


async def test_query_projects_the_shared_report_to_agentserver_domain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_root = write_package(tmp_path / "agent", package_id="agent.pkg")
    inactive_root = write_package(tmp_path / "inactive", package_id="inactive.pkg")
    state = QueryResult(
        active=(ActivePackageRecord("agent.pkg", "1.0.0", agent_root, 1, (), "agentserver"),),
        installed=(agent_root, inactive_root),
        inflight={"agent.pkg": 1, "inactive.pkg": 2, "gateway.pkg": 3},
        published={"agent.pkg": ("agent-handler",), "gateway.pkg": ("gateway-handler",)},
        packages=(
            PackageInstallState("agent.pkg", "agentserver", "agent", "1.0.0", {}, "success", None, None),
            PackageInstallState(
                "inactive.pkg", "agentserver", "inactive", "1.0.0", {}, "success", None, None,
            ),
            PackageInstallState("gateway.pkg", "gateway", "gateway", "1.0.0", {}, "success", None, None),
        ),
    )
    manager = SimpleNamespace(initialized=True, query=AsyncMock(return_value=state))
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)

    response = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))

    assert response.ok
    assert response.payload["state"]["package_ids"] == ["agent.pkg", "inactive.pkg"]
    assert [item["package_id"] for item in response.payload["state"]["active"]] == ["agent.pkg"]
    assert response.payload["state"]["installed"] == [str(agent_root), str(inactive_root)]
    assert response.payload["state"]["inflight"] == {"agent.pkg": 1, "inactive.pkg": 2}
    assert list(response.payload["state"]["published"]) == ["agent.pkg"]


def test_installed_package_entry_falls_back_to_path_for_an_unreadable_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "broken-package" / "1.0.0"
    root.mkdir(parents=True)

    def unreadable_manifest(_root: Path) -> dict[str, object]:
        raise UnicodeError("manifest cannot be decoded")

    monkeypatch.setattr(adapter_module, "read_manifest_document", unreadable_manifest)

    assert adapter_module._installed_package_entry(root) == {
        "package_id": "broken-package",
        "version": "1.0.0",
        "domain": None,
        "install_path": str(root),
    }


def test_catalog_uses_active_version_for_enabled_state(tmp_path: Path) -> None:
    active_root = write_package(tmp_path / "active", version="1.0.0", enable=True)
    installed_root = write_package(tmp_path / "installed", version="2.0.0", enable=False)
    entry = catalog_module.entry_from_root(active_root)
    assert entry is not None
    index = catalog_module.StateIndex(
        active={"test.pkg": SimpleNamespace(root=active_root)},
        installed={"test.pkg": installed_root},
    )

    assert catalog_module._summary(entry, index)["enabled"] is True


async def test_file_preview_serves_both_domains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    package = examples / "gateway-demo"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "package": {"id": "gw.pkg", "version": "1.0.0", "domain": "gateway"},
                "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
            }
        ),
        encoding="utf-8",
    )
    (package / "extension.py").write_text("def create_extension():\n    return None\n", encoding="utf-8")
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    adapter = PackageManagementAdapter()

    tree = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": "gw.pkg"}))

    assert tree.ok
    assert "manifest.json" in [node["path"] for node in tree.payload["tree"]]

    content = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_READ, {"package_id": "gw.pkg", "path": "manifest.json"})
    )
    assert content.ok
    assert content.payload["path"] == "manifest.json"


@requires_rooted_startup
async def test_file_preview_resolves_an_installed_package_outside_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    installed = manager.install_dir / "gw.uploaded" / "1.0.0"
    installed.mkdir(parents=True)
    (installed / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "package": {"id": "gw.uploaded", "version": "1.0.0", "domain": "gateway"},
                "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
            }
        ),
        encoding="utf-8",
    )
    (installed / "extension.py").write_text("def create_extension():\n    return None\n", encoding="utf-8")
    await manager.load_installed()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": "gw.uploaded"})
    )

    assert response.ok
    assert {node["path"] for node in response.payload["tree"]} == {"manifest.json", "extension.py"}


@requires_rooted_startup
async def test_hub_installed_package_previews_its_local_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    installed = manager.install_dir / "webui.demo" / "1.0.1"
    installed.mkdir(parents=True)
    (installed / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "package": {"id": "webui.demo", "version": "1.0.1", "domain": "agentserver"},
                "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
            }
        ),
        encoding="utf-8",
    )
    (installed / "extension.py").write_text("def create_extension():\n    return None\n", encoding="utf-8")
    await manager.load_installed()
    ExtensionInstallState.for_install_dir(manager.install_dir).activate(
        ExtensionInstallRecord(
            package_id="webui.demo",
            version="1.0.1",
            origin="hub",
            asset_id="8c64541f99f540949a70d9d69ec08c92",
            install_path=str(installed),
        )
    )
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    hub_tree = AsyncMock(return_value=[])
    monkeypatch.setattr(adapter_module, "hub_file_tree", hub_tree)

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_FILE_LIST,
            {"package_id": "webui.demo", "version": "1.0.1"},
        )
    )

    assert response.ok
    assert {node["path"] for node in response.payload["tree"]} == {"manifest.json", "extension.py"}
    hub_tree.assert_not_awaited()


async def test_file_preview_falls_back_to_hub_for_uninstalled_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: tmp_path / "installed")
    tree_mock = AsyncMock(return_value=[
        {"path": "manifest.json", "type": "file", "size": 2, "previewable": True},
    ])
    content_mock = AsyncMock(return_value={"path": "manifest.json", "content": "{}"})
    monkeypatch.setattr(adapter_module, "hub_file_tree", tree_mock)
    monkeypatch.setattr(adapter_module, "hub_file_content", content_mock)
    asset_id = "8c64541f99f540949a70d9d69ec08c92"
    adapter = PackageManagementAdapter()

    tree = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": asset_id}))
    content = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_READ, {"package_id": asset_id, "path": "manifest.json"})
    )

    assert tree.ok and tree.payload["tree"][0]["path"] == "manifest.json"
    assert content.ok and content.payload["content"] == "{}"
    tree_mock.assert_awaited_once_with(asset_id, version="")
    content_mock.assert_awaited_once_with(asset_id, "manifest.json", version="")


async def test_hub_file_preview_degrades_to_an_empty_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "hub_file_tree", AsyncMock(side_effect=RuntimeError("offline")))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": "8c64541f99f540949a70d9d69ec08c92"})
    )

    assert response.ok and response.payload == {"tree": []}


async def test_show_forwards_requested_version_to_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: tmp_path / "installed")
    detail = SimpleNamespace(asset_id="asset-1", package_name="demo.asset")
    query = AsyncMock(return_value=detail)
    monkeypatch.setattr(adapter_module, "get_hub_system_plugin", query)
    monkeypatch.setattr(
        adapter_module,
        "hub_detail",
        lambda item, state, store=None, install_dir=None: {"id": item.asset_id},
    )

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "asset-1", "version": "0.9.0"})
    )

    assert response.ok and response.payload["package"] == {"id": "asset-1"}
    query.assert_awaited_once_with("asset-1", "0.9.0")


async def test_show_by_asset_id_reuses_the_installed_bundle_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": "demo.suite", "version": "1.0.0"},
        "display": {
            "name": {"zh": "组合", "en": "Suite"},
            "details": {"zh": "## 组合详情", "en": "## Details"},
        },
        "members": [{"path": "plugins/demo.member"}],
    }), encoding="utf-8")
    member = root / "plugins" / "demo.member"
    member.mkdir(parents=True)
    (member / "manifest.json").write_text(json.dumps({
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": "demo.member", "version": "1.0.0", "domain": "agentserver"},
        "display": {"name": {"zh": "成员插件", "en": "Member plugin"}},
        "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
    }), encoding="utf-8")
    (member / "extension.py").write_text(EMPTY_EXTENSION, encoding="utf-8")
    imported = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(root))})
    )
    assert imported.ok
    hub = AsyncMock(return_value=SimpleNamespace(
        asset_id="asset-1", package_name="demo.suite", version="1.0.0",
    ))
    monkeypatch.setattr(adapter_module, "get_hub_system_plugin", hub)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "asset-1"})
    )

    assert response.ok
    package = response.payload["package"]
    assert package["packageId"] == "demo.suite"
    assert package["kind"] == "bundle"
    assert package["details"]["zh"].startswith("## 组合详情")
    assert package["systemPlugins"][0]["displayName"] == {"zh": "成员插件", "en": "Member plugin"}


async def test_install_forwards_requested_version_to_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: tmp_path / "installed")
    detail = SimpleNamespace(asset_id="asset-1", package_name="webui.demo", version="0.9.0")
    monkeypatch.setattr(adapter_module, "get_hub_system_plugin", AsyncMock(return_value=detail))
    source = archive_package(write_package(tmp_path / "hub", package_id="webui.demo", version="0.9.0"))

    async def download(_detail, destination):
        destination.write_bytes(source.read_bytes())
        return destination

    monkeypatch.setattr(adapter_module, "download_system_plugin_archive", download)

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_INSTALL,
            {"package_ids": ["asset-1"], "version": "0.9.0"},
        )
    )

    assert response.ok
    assert response.payload["reports"][0]["status"] == "SUCCESS"
    assert (manager.install_dir / "webui.demo" / "0.9.0").is_dir()


async def test_install_missing_hub_package_reports_package_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = AsyncMock(return_value=QueryResult())
    manager = SimpleNamespace(initialized=True, query=query, require_install_ready=lambda: None)
    lookup = AsyncMock(side_effect=HubNotFoundError("asset not found"))
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(adapter_module, "get_hub_system_plugin", lookup)

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["asset-1"], "version": "0.9.0"})
    )

    assert not response.ok
    assert response.payload["code"] == "PACKAGE_NOT_FOUND"
    assert response.payload["error"] == "asset not found"
    assert "outcome" not in response.payload
    lookup.assert_awaited_once_with("asset-1", "0.9.0")
    query.assert_not_awaited()


async def test_switch_version_of_an_installed_hub_package_uses_its_asset_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mine tab addresses packages by directory name, not by Hub asset id."""

    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source-1", package_id="webui.demo", version="1.0.0")])
    examples = tmp_path / "examples"
    examples.mkdir()
    installed = manager.install_dir
    older = write_package(tmp_path / "source-09", package_id="webui.demo", version="0.9.0")
    copytree(older, installed / "webui.demo" / "0.9.0")
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: installed)
    store = ExtensionInstallState.for_install_dir(installed)
    store.upsert(
        ExtensionInstallRecord(
            package_id="webui.demo", version="1.0.0", origin="hub", asset_id="asset-1",
        )
    )
    query = AsyncMock()
    monkeypatch.setattr(adapter_module, "get_hub_system_plugin", query)

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_INSTALL,
            {"package_ids": ["webui.demo"], "version": "0.9.0"},
        )
    )

    assert response.ok
    query.assert_not_awaited()
    assert [record.version for record in (await manager.query()).active] == ["0.9.0"]
    assert (installed / "webui.demo" / "0.9.0").is_dir()
    assert (installed / "webui.demo" / "1.0.0").is_dir()
    assert store.get("webui.demo", "0.9.0").active is True
    assert store.get("webui.demo", "1.0.0").active is False

    switched_back = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["webui.demo"], "version": "1.0.0"})
    )

    assert switched_back.ok
    assert [record.version for record in (await manager.query()).active] == ["1.0.0"]
    assert (installed / "webui.demo" / "0.9.0").is_dir()


async def test_uninstall_removes_every_stored_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source-1", package_id="webui.demo", version="1.0.0")])
    older = write_package(tmp_path / "source-09", package_id="webui.demo", version="0.9.0")
    copytree(older, manager.install_dir / "webui.demo" / "0.9.0")

    removed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "webui.demo"})
    )

    assert removed.ok
    assert not (manager.install_dir / "webui.demo").exists()


async def test_uninstall_last_local_version_removes_package_from_mine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: tmp_path / "examples")
    monkeypatch.setattr(
        adapter_module, "get_hub_system_plugin", AsyncMock(side_effect=HubNotFoundError("asset not found")),
    )
    adapter = PackageManagementAdapter()
    package_id = "webui.demo"
    version = "1.0.0"
    source = archive_package(write_package(tmp_path / "source", package_id=package_id, version=version))
    installed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]}))
    assert installed.ok and installed.payload["reports"][0]["status"] == "SUCCESS"

    removed = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": package_id, "version": version})
    )

    assert removed.ok and removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / package_id).exists()
    assert (await manager.query()).active == ()
    assert ExtensionInstallState.for_install_dir(manager.install_dir).get(package_id) is None
    mine = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"}))
    assert mine.ok and mine.payload["packages"] == []
    detail = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": package_id}))
    assert not detail.ok and detail.payload["code"] == "PACKAGE_NOT_FOUND"
    assert "outcome" not in detail.payload


async def test_uninstall_one_version_keeps_the_other_stored_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source-1", package_id="webui.demo", version="1.0.0")])
    older = write_package(tmp_path / "source-09", package_id="webui.demo", version="0.9.0")
    copytree(older, manager.install_dir / "webui.demo" / "0.9.0")

    removed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "webui.demo", "version": "1.0.0"},
        )
    )

    assert removed.ok
    assert removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / "webui.demo" / "1.0.0").exists()
    assert (manager.install_dir / "webui.demo" / "0.9.0").is_dir()
    assert (await manager.query()).active == ()


async def test_uninstall_one_version_keeps_local_success_when_report_commit_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source-1", package_id="webui.demo", version="1.0.0")])
    older = write_package(tmp_path / "source-09", package_id="webui.demo", version="0.9.0")
    copytree(older, manager.install_dir / "webui.demo" / "0.9.0")
    finish_operation = AsyncMock(
        side_effect=ExtensionFailure(
            StatusCode.EXTENSION_REPORT_FAILED,
            reason="report lock timeout",
        )
    )
    monkeypatch.setattr(manager.registry.context.install_report, "finish_operation", finish_operation)

    removed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "webui.demo", "version": "1.0.0"},
        )
    )

    assert removed.ok
    assert removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / "webui.demo" / "1.0.0").exists()
    assert (manager.install_dir / "webui.demo" / "0.9.0").is_dir()
    assert manager.registry.runtime.get_active("webui.demo") is None
    finish_operation.assert_awaited_once()


async def test_uninstall_a_stored_version_keeps_the_active_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    await manager.install([write_package(tmp_path / "source-1", package_id="webui.demo", version="1.0.0")])
    older = write_package(tmp_path / "source-09", package_id="webui.demo", version="0.9.0")
    assert (await manager.install([older]))[0].status == "SUCCESS"
    assert (await manager.enable_version("webui.demo", "1.0.0")).status == "SUCCESS"

    removed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "webui.demo", "version": "0.9.0"},
        )
    )

    assert removed.ok
    assert removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / "webui.demo" / "0.9.0").exists()
    assert [record.version for record in (await manager.query()).active] == ["1.0.0"]


@pytest.mark.asyncio
async def test_failed_install_notifies_the_restored_active_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(tmp_path / "store")
    store.upsert(ExtensionInstallRecord(
        package_id="demo.gw", version="1.0.0", origin="user",
        active=True, enabled=True, domain="gateway", status="active",
        installed_at="2026-11-27T00:00:00+00:00",
    ))
    # The failed target is written last and must not hide the live version.
    store.upsert(ExtensionInstallRecord(
        package_id="demo.gw", version="2.0.0", origin="user",
        active=False, enabled=False, domain="gateway", status="failed",
        error="extension load failed", installed_at="2026-11-27T00:00:01+00:00",
    ))
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
        lambda: SimpleNamespace(notify_packages_changed=notify),
    )
    failed = ActivationReport("", "demo.gw", "install", "FAILED", None, None)

    delivered = await adapter_module._notify_installed_packages([failed], store)

    assert delivered is True
    notify.assert_awaited_once_with(["demo.gw"])


@pytest.mark.asyncio
async def test_failed_first_install_does_not_notify_without_an_active_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(tmp_path / "store")
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "jiuwenswarm.extensions_v2.assembly.get_webui_runtime",
        lambda: SimpleNamespace(notify_packages_changed=notify),
    )
    failed = ActivationReport("", "demo.gw", "install", "FAILED", None, None)

    assert await adapter_module._notify_installed_packages([failed], store) is False
    notify.assert_not_awaited()


async def test_import_recovers_from_a_manually_deleted_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id="demo.ghost", version="1.0.0", origin="user",
        active=True, enabled=True, domain="agentserver", status="active",
        install_path=str(manager.install_dir / "demo.ghost" / "1.0.0"),
    ))
    source = archive_package(write_package(tmp_path / "source", package_id="demo.ghost"))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)})
    )

    assert response.ok
    assert (manager.install_dir / "demo.ghost" / "1.0.0").is_dir()
    assert store.get("demo.ghost").active is True


async def test_reconcile_releases_a_loaded_copy_that_was_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions_v2.management.adapter import _reconcile_missing_copies

    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: tmp_path / "installed")

    class _Manager:
        def __init__(self) -> None:
            self.install_dir = tmp_path / "installed"
            self.install_dir.mkdir()
            self.released: list[tuple[str, str]] = []

        def active_packages(self) -> list[Any]:
            return [
                SimpleNamespace(
                    package_id="demo.gone",
                    version="1.0.0",
                    root=self.install_dir / "demo.gone" / "1.0.0",
                )
            ]

        async def release_missing_version(self, package_id: str, version: str) -> bool:
            self.released.append((package_id, version))
            return True

    manager = _Manager()

    await _reconcile_missing_copies(manager)

    assert manager.released == [("demo.gone", "1.0.0")]


async def test_uninstalling_the_active_version_keeps_the_others_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    package_id = "webui.application-forms"
    install_dir = manager.install_dir
    for version in ("1.8.8", "1.8.9"):
        source = write_package(tmp_path / version, package_id=package_id, version=version)
        document = json.loads((source / "manifest.json").read_text())
        document["package"]["domain"] = "gateway"
        (source / "manifest.json").write_text(json.dumps(document))
        copytree(source, install_dir / package_id / version)
    store = ExtensionInstallState.for_install_dir(install_dir)
    for version in ("1.8.8", "1.8.9"):
        store.upsert(ExtensionInstallRecord(
            package_id=package_id, version=version, origin="hub",
            active=True, enabled=True, domain="gateway", status="active",
            install_path=str(install_dir / package_id / version),
        ))
    # Installing 1.8.8 takes over; 1.8.9 stays on standby with its old flag.
    store.switch_active_instance(ActiveInstance(package_id, "1.8.8", "standalone"))
    assert store.get(package_id, "1.8.9").enabled is True
    assert store.get(package_id, "1.8.9").status == "standby"

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": package_id, "version": "1.8.8"},
        )
    )

    assert response.ok
    assert store.active_instance(package_id) is None
    remaining = store.get(package_id, "1.8.9")
    assert (remaining.active, remaining.enabled, remaining.status) == (False, False, "disabled")


async def test_reconcile_releases_a_loaded_copy_from_a_real_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = write_package(tmp_path / "source", package_id="demo.gone")
    archive = archive_package(source)
    reports = await manager.install([source])
    assert reports and reports[0].status == "SUCCESS"
    assert any(record.package_id == "demo.gone" for record in manager.active_packages())
    rmtree(manager.install_dir / "demo.gone")

    await adapter_module._reconcile_missing_copies(manager)

    assert not any(record.package_id == "demo.gone" for record in manager.active_packages())
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert store.get("demo.gone") is None
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)})
    )
    assert response.ok
    assert any(record.package_id == "demo.gone" for record in manager.active_packages())


async def test_uninstall_keeps_a_failed_version_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id="demo.pkg", version="2.0.0", origin="user",
        active=True, enabled=True, domain="gateway", status="active",
        install_path=str(manager.install_dir / "demo.pkg" / "2.0.0"),
    ))
    store.upsert(ExtensionInstallRecord(
        package_id="demo.pkg", version="1.0.0", origin="user",
        active=False, enabled=False, domain="gateway", status="failed",
        error="module import failed",
        install_path=str(manager.install_dir / "demo.pkg" / "1.0.0"),
    ))

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "demo.pkg", "version": "2.0.0"},
        )
    )

    assert response.ok
    failed = store.get("demo.pkg", "1.0.0")
    assert (failed.status, failed.error, failed.enabled) == ("failed", "module import failed", False)
    assert store.active_instance("demo.pkg") is None


async def test_uninstall_retry_removes_a_half_deleted_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    package_id, version = "webui.demo", "1.0.0"
    source = archive_package(write_package(tmp_path / "source", package_id=package_id, version=version))
    installed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )
    assert installed.ok and installed.payload["reports"][0]["status"] == "SUCCESS"
    root = manager.install_dir / package_id / version
    remove_installed = manager.registry.package_manager.remove_installed
    calls = {"count": 0}

    def half_delete(*args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            # A failed rmtree removes the manifest but leaves the locked file.
            (root / "manifest.json").unlink()
        if calls["count"] <= 5:
            raise ExtensionFailure(StatusCode.EXTENSION_INSTALL_COPY_FAILED, reason="file is locked")
        return remove_installed(*args, **kwargs)

    monkeypatch.setattr(manager.registry.package_manager, "remove_installed", half_delete)
    failed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": package_id, "version": version},
        )
    )
    assert failed.payload["reports"][0]["status"] == "FAILED"

    removed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": package_id, "version": version},
        )
    )

    assert removed.ok and removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / package_id).exists()
    service = context_for(manager._bus).install_report
    assert await service.read_packages(package_id) == {}
    assert ExtensionInstallState.for_install_dir(manager.install_dir).get(package_id) is None


async def test_uninstall_after_manual_delete_clears_the_stale_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id="demo.gone", version="1.0.0", origin="user",
        active=True, enabled=True, domain="agentserver", status="active",
        install_path=str(manager.install_dir / "demo.gone" / "1.0.0"),
    ))

    removed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.gone", "version": "1.0.0"})
    )

    assert removed.ok and removed.payload["reports"][0]["status"] == "SUCCESS"
    assert store.get("demo.gone") is None


async def test_failed_uninstall_keeps_the_report_pending_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    package_id, version = "webui.demo", "1.0.0"
    source = archive_package(write_package(tmp_path / "source", package_id=package_id, version=version))
    installed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )
    assert installed.ok and installed.payload["reports"][0]["status"] == "SUCCESS"
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    service = context_for(manager._bus).install_report
    remove_installed = manager.registry.package_manager.remove_installed
    calls = {"count": 0}

    def locked(*args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] <= 5:
            raise ExtensionFailure(StatusCode.EXTENSION_INSTALL_COPY_FAILED, reason="file is locked")
        return remove_installed(*args, **kwargs)

    monkeypatch.setattr(manager.registry.package_manager, "remove_installed", locked)

    failed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": package_id, "version": version},
        )
    )

    assert failed.ok
    report = failed.payload["reports"][0]
    assert report["status"] == "FAILED"
    assert report["operation"] == "uninstall"
    assert report["error"]["code"] == "EXTENSION_INSTALL_COPY_FAILED"
    state = (await service.read_packages(package_id))[package_id]
    assert (state.status, state.active_version) == ("failed", None)
    assert state.pending is not None
    record = store.get(package_id, version)
    assert (record.status, record.active, record.enabled) == ("failed", False, False)

    removed = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": package_id, "version": version},
        )
    )

    assert removed.ok and removed.payload["reports"][0]["status"] == "SUCCESS"
    assert not (manager.install_dir / package_id).exists()
    assert await service.read_packages(package_id) == {}
    assert store.get(package_id) is None


async def test_uninstall_clears_an_old_failed_row_without_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.extension.schema.manifest import PackageDependency

    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    service = context_for(manager._bus).install_report
    package_id = "webui.gone"
    manifest = Manifest(
        1, package_id, "1.0.0", None, None, None,
        (PackageDependency("dep.pkg", "^1.0.0"),), (), domain="agentserver",
    )
    token = await service.begin_operation(manifest, "install")
    await service.finish_operation(
        token,
        report=ActivationReport("", package_id, "install", "FAILED", None, None),
        active=None,
        cleanup_pending=False,
    )
    assert (await service.read_packages(package_id))[package_id].pending is None

    removed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": package_id, "version": "1.0.0"})
    )

    assert removed.ok and removed.payload["reports"][0]["status"] == "SUCCESS"
    assert await service.read_packages(package_id) == {}


async def test_uninstall_rejects_a_dot_segment_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = archive_package(write_package(tmp_path / "source", package_id="webui.demo"))
    installed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )
    assert installed.ok

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "webui.demo", "version": ".."})
    )

    assert not response.ok
    assert (manager.install_dir / "webui.demo" / "1.0.0").is_dir()


@pytest.mark.parametrize("version", [".", ".."])
async def test_uninstall_never_deletes_outside_the_package_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    keep = await manager.install([write_package(tmp_path / "keep", package_id="demo.keep")])
    assert keep[0].status == "SUCCESS"
    service = context_for(manager._bus).install_report
    package_id = "webui.demo"
    manifest = Manifest(1, package_id, "1.0.0", None, None, None, (), (), domain="agentserver")
    token = await service.begin_operation(manifest, "install")
    await service.finish_operation(
        token,
        report=ActivationReport("", package_id, "install", "FAILED", None, None),
        active=None,
        cleanup_pending=False,
    )
    residue = manager.install_dir / package_id / "1.0.0"
    residue.mkdir(parents=True)

    report = await manager.uninstall(package_id, version)

    assert report.status == "FAILED"
    assert (manager.install_dir / "demo.keep" / "1.0.0").is_dir()
    assert residue.is_dir()


async def test_whole_package_uninstall_scans_siblings_when_the_target_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    service = context_for(manager._bus).install_report
    package_id = "webui.demo"
    root = manager.install_dir / package_id / "2.0.0"
    manifest = Manifest(1, package_id, "2.0.0", None, None, None, (), (), domain="agentserver")
    token = await service.begin_operation(manifest, "install")
    active = ActivePackageRecord(package_id, "2.0.0", root, 1, (), "agentserver")
    await service.finish_operation(
        token,
        report=ActivationReport("", package_id, "install", "SUCCESS", None, 1),
        active=active,
        cleanup_pending=False,
    )
    (manager.install_dir / package_id / "1.0.0").mkdir(parents=True)  # residue sibling

    report = await manager.uninstall(package_id)

    assert report.status == "SUCCESS"
    assert not (manager.install_dir / package_id).exists()
    assert await service.read_packages(package_id) == {}


async def test_not_installed_uninstall_keeps_the_ledger_while_the_instance_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.extension.errors import operation_error

    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    source = archive_package(write_package(tmp_path / "source", package_id="webui.demo"))
    installed = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(source)]})
    )
    assert installed.ok
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    rmtree(manager.install_dir / "webui.demo")
    failure = ActivationReport(
        "", "webui.demo", "uninstall", "FAILED", None, None,
        operation_error(StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED, package_id="webui.demo"),
    )
    monkeypatch.setattr(manager, "uninstall", AsyncMock(return_value=failure))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "webui.demo", "version": "1.0.0"})
    )

    assert response.ok
    assert response.payload["reports"][0]["status"] == "FAILED"
    assert store.get("webui.demo") is not None


async def test_reconcile_drops_an_agentserver_report_row_without_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    service = context_for(manager._bus).install_report
    package_id = "webui.token-weather-glass"
    manifest = Manifest(
        1, package_id, "1.2.1", "TokenWeather", None, None, (), (), domain="agentserver",
    )
    token = await service.begin_operation(manifest, "install")
    active = ActivePackageRecord(
        package_id, "1.2.1", manager.install_dir / package_id / "1.2.1", 1, (), "agentserver",
    )
    await service.finish_operation(
        token,
        report=ActivationReport("", package_id, "install", "SUCCESS", None, 1),
        active=active,
        cleanup_pending=False,
    )
    assert (await service.read_packages(package_id))[package_id].active_version == "1.2.1"

    await adapter_module._reconcile_missing_copies(manager)

    assert await service.read_packages(package_id) == {}
    source = archive_package(
        write_package(tmp_path / "source", package_id=package_id, version="1.2.1")
    )
    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)})
    )
    assert response.ok
    state = (await service.read_packages(package_id)).get(package_id)
    assert state is not None and state.active_version == "1.2.1"


async def test_reconcile_failure_does_not_block_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    stale = write_package(tmp_path / "stale", package_id="demo.stale")
    reports = await manager.install([stale])
    assert reports and reports[0].status == "SUCCESS"
    rmtree(manager.install_dir / "demo.stale")

    async def boom(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("report lock broke")

    monkeypatch.setattr(manager, "release_missing_version", boom)
    monkeypatch.setattr(manager, "prune_missing_report_rows", boom)
    source = archive_package(write_package(tmp_path / "fresh", package_id="demo.fresh"))

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)})
    )

    assert response.ok
    assert (manager.install_dir / "demo.fresh" / "1.0.0").is_dir()


@pytest.mark.asyncio
async def test_batch_uninstall_stops_an_item_whose_disable_failed(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_cards(_manager):
        return {"demo.pkg": {"enabled": True}}

    async def fake_dispatch(_manager, method, _parsed, **_kwargs):
        calls.append(method)
        if method == ReqMethod.EXTENSIONS_V2_SET_ENABLED.value:
            return {
                "reports": [
                    ActivationReport("", "demo.pkg", "set_enabled", "FAILED", None, None)
                ]
            }
        return {"reports": []}

    monkeypatch.setattr(adapter_module, "_system_cards", fake_cards)
    monkeypatch.setattr(adapter_module, "_dispatch", fake_dispatch)

    payload = await adapter_module._batch_uninstall(
        SimpleNamespace(),
        adapter_module._Request(package_ids=("demo.pkg",)),
        require_all_members=False,
    )

    assert payload["results"][0]["ok"] is False
    assert ReqMethod.EXTENSIONS_V2_UNINSTALL.value not in calls


@pytest.mark.asyncio
async def test_batch_enable_does_not_skip_failed_package(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_cards(_manager):
        return {
            "demo.failed": {"enabled": True, "overallStatus": "failed"},
            "demo.ready": {"enabled": True, "overallStatus": "enabled"},
        }

    async def fake_dispatch(_manager, _method, parsed, **_kwargs):
        calls.append(parsed.package_id)
        from openjiuwen.core.extension.errors import operation_error

        return {
            "reports": [
                ActivationReport(
                    "",
                    "demo.failed",
                    "enable",
                    "FAILED",
                    None,
                    None,
                    operation_error(
                        StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED,
                        package_id="demo.failed",
                        reason="install store has no demo.failed 1.0.0",
                    ),
                )
            ]
        }

    monkeypatch.setattr(adapter_module, "_system_cards", fake_cards)
    monkeypatch.setattr(adapter_module, "_dispatch", fake_dispatch)

    payload = await adapter_module._batch_set_enabled(
        SimpleNamespace(),
        adapter_module._Request(package_ids=("demo.failed", "demo.ready"), enable=True),
        require_all_members=False,
    )

    assert calls == ["demo.failed"]
    failed, ready = payload["results"]
    assert failed["ok"] is False
    assert failed["code"] == "EXTENSION_PACKAGE_NOT_INSTALLED"
    assert "install store has no demo.failed 1.0.0" in failed["error"]
    assert ready == {"package_id": "demo.ready", "ok": True, "skipped": True}


def test_package_ids_are_deduplicated_in_order() -> None:
    assert adapter_module._package_ids(["b", "a", "b"]) == ["b", "a"]
