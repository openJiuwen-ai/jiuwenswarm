# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Container materialization, local level loading and record projection."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from agent_gateway.extensions_v2.management.install_state import ExtensionInstallState as GatewayState
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.events import Event
from openjiuwen.core.extension import ExtensionFailure
from openjiuwen.core.extension.bundle import bundle_version_dir
from openjiuwen.core.extension.conflicts import ConflictDiagnostics
from openjiuwen.core.extension.install_state import InstallState
from openjiuwen.core.extension.package_manager import PackageManager
from openjiuwen.core.extension.schema.manifest import Manifest

from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.management import adapter as adapter_module
from jiuwenswarm.extensions_v2.management import catalog, containers
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
)

from .support import EMPTY_EXTENSION, METADATA_EXTENSION, archive_package, make_bus, wait_for_state, write_package


@pytest.fixture(autouse=True)
def _isolate_webui_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """A contended lock belongs to its test's event loop, even after it is released."""
    monkeypatch.setattr(containers, "_WEBUI_LIFECYCLE", asyncio.Lock())


def _request(method: ReqMethod, params: Any) -> AgentRequest:
    return AgentRequest(
        request_id="container-1",
        channel_id="web",
        req_method=method,
        params=params,
        metadata={},
        agent_ref=AgentRef.default(),
    )


def _write_member(
    root: Path, package_id: str, domain: str, requires=None, version: str = "1.0.0",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    document = {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": package_id, "version": version, "domain": domain},
        "display": {"name": package_id},
        "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
    }
    if requires:
        document["requires"] = {
            "packages": [{"id": dep, "version": spec} for dep, spec in requires],
        }
    (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    (root / "extension.py").write_text(METADATA_EXTENSION, encoding="utf-8")
    return root


def _build_bundle(root: Path, *, cross_domain_dependency: bool = False) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": "demo.bundle", "version": "2.0.0"},
        "display": {"name": "Demo bundle"},
        "members": [{"path": "plugins/demo.base"}, {"path": "plugins/demo.top"}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _write_member(
        root / "plugins/demo.base", "demo.base", "agentserver",
        requires=[("demo.top", ">=1.0.0")] if cross_domain_dependency else None,
    )
    _write_member(root / "plugins/demo.top", "demo.top", "gateway")
    return root


def _build_bundle_version(root: Path, version: str, member_version: str = "1.0.0") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": "demo.bundle", "version": version},
        "display": {"name": "Demo bundle"},
        "members": [{"path": "plugins/demo.base"}, {"path": "plugins/demo.top"}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _write_member(root / "plugins/demo.base", "demo.base", "agentserver", version=member_version)
    _write_member(root / "plugins/demo.top", "demo.top", "gateway", version=member_version)
    return root


def _build_bundle_with_members(
    root: Path, version: str, members: list[tuple[str, list[tuple[str, str]] | None]],
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": "demo.bundle", "version": version},
        "display": {"name": "Demo bundle"},
        "members": [{"path": f"plugins/{package_id}"} for package_id, _ in members],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for package_id, requires in members:
        _write_member(
            root / "plugins" / package_id, package_id, "agentserver", requires=requires,
        )
    return root


async def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ExtensionManager:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    examples = tmp_path / "examples"
    examples.mkdir(exist_ok=True)
    monkeypatch.setattr(adapter_module, "resolve_examples_dir", lambda: examples)
    return manager


@pytest.mark.asyncio
async def test_enabling_bundle_detects_gateway_member_conflict(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _build_bundle(tmp_path / "source")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [source], origin="user")
    await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle", "2.0.0"),
                                            "set_enabled", enable=False)
    installed = bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0")
    member = installed / "plugins" / "demo.top" / "manifest.json"
    document = json.loads(member.read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
    member.write_text(json.dumps(document), encoding="utf-8")

    result = await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle", "2.0.0"),
                                                      "set_enabled", enable=True)

    assert result["pending_conflict"]
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["demo.top"]
    assert issue["domain"] == "gateway"
    assert issue["bundles"]["demo.top"] == {
        "id": "demo.bundle", "version": "2.0.0", "name": "Demo bundle", "staged": False,
    }
    await manager.resolve_conflict(issue["id"], "demo.top")
    assert json.loads(member.read_text(encoding="utf-8"))["enable"] is False
    assert {item.package_id for item in manager.active_packages()} == {"demo.base"}
    await manager.shutdown()


@pytest.mark.asyncio
async def test_uninstall_bundle_while_enabling_removes_original_copy(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [("demo.problem", None)])
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [source], origin="user")
    await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle", "1.0.0"),
                                            "set_enabled", enable=False)
    installed = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0")
    member = installed / "plugins" / "demo.problem" / "manifest.json"
    document = json.loads(member.read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
    member.write_text(json.dumps(document), encoding="utf-8")
    result = await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle", "1.0.0"),
                                                      "set_enabled", enable=True)
    assert result["pending_conflict"]
    issue = (await manager.conflict_snapshot())[0]

    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
        {"issue_id": issue["id"], "package_id": "demo.problem", "enable": False,
         "conflict_action": "uninstall"},
    ))

    assert response.ok
    assert not installed.exists()
    assert store.get_bundle("demo.bundle", "1.0.0") is None
    assert ConflictDiagnostics(manager.report_path).candidates("agentserver") == ()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_enabling_bundle_stages_conflict_and_keeps_only_selected_member_disabled(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
        ("demo.problem", None), ("demo.other", None),
    ])
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert (await containers.install_sources(manager, store, [source], origin="user"))[0].overall_status == "enabled"
    record = store.get_bundle("demo.bundle", "1.0.0")
    await containers.apply_container_action(manager, store, record, "set_enabled", enable=False)
    member = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.problem"
    document = json.loads((member / "manifest.json").read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
    (member / "manifest.json").write_text(json.dumps(document), encoding="utf-8")

    result = await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle", "1.0.0"),
                                                      "set_enabled", enable=True)
    assert result["pending_conflict"] is True
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["demo.problem"]
    assert json.loads((member / "manifest.json").read_text(encoding="utf-8"))["enable"] is False
    await manager.resolve_conflict(issue["id"], "demo.problem")
    assert {item.package_id for item in manager.active_packages()} == {"demo.other"}
    record = store.get_bundle("demo.bundle", "1.0.0")
    assert record.status == "partial"
    assert containers.bundle_overall_status(record, store) == "partial"
    assert json.loads((member / "manifest.json").read_text(encoding="utf-8"))["enable"] is False
    assert ConflictDiagnostics(manager.report_path).candidates("agentserver") == ()
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("prepared", [False, True])
async def test_enabling_bundle_reports_failure_when_conflict_disables_last_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepared: bool,
) -> None:
    if prepared:
        _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    try:
        await manager.load_installed()
        source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [("demo.only", None)])
        await containers.install_sources(manager, store, [source], origin="user")
        record = store.get_bundle("demo.bundle", "1.0.0")
        await containers.apply_container_action(manager, store, record, "set_enabled", enable=False)
        root = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0")
        manifest = root / "plugins/demo.only/manifest.json"
        original = manifest.read_bytes()
        document = json.loads(original)
        document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
        blocked = json.dumps(document).encode()
        manifest.write_bytes(blocked)
        before = store.get_bundle_member("demo.bundle", "1.0.0", "demo.only")

        enable = {"package_id": "demo.bundle", "enable": True}
        pending = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, enable))
        assert pending.ok and pending.payload["pending_conflict"]
        issue, = await manager.conflict_snapshot()
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "issue_id": issue["id"], "package_id": "demo.only", "enable": False, "locale": "en",
        }))
        assert result.ok and result.payload["resolved"]
        report, = result.payload["reports"]
        assert (report["package_id"], report["operation"], report["status"]) == ("demo.bundle", "enable", "FAILED")
        assert "all its plugins are disabled" in report["error"]["message"]
        assert not ConflictDiagnostics(manager.report_path).candidates("agentserver")
        assert not await manager.conflict_snapshot()
        assert not manager.active_packages()
        assert manifest.read_bytes() == blocked
        assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.only").enabled == before.enabled

        manifest.write_bytes(original)
        retry = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, enable))
        assert retry.ok and retry.payload["bundle"]["overallStatus"] == "enabled"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_enabling_bundle_reports_one_failure_when_cycle_disables_both_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        await manager.load_installed()
        source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [("demo.a", None), ("demo.b", None)])
        await containers.install_sources(manager, store, [source], origin="user")
        record = store.get_bundle("demo.bundle", "1.0.0")
        await containers.apply_container_action(manager, store, record, "set_enabled", enable=False)
        root = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0")
        for name, peer in (("demo.a", "demo.b"), ("demo.b", "demo.a")):
            _write_member(root / "plugins" / name, name, "agentserver", requires=[(peer, ">=1.0.0")])
        pending = await containers.apply_container_action(manager, store, record, "set_enabled", enable=True)
        assert pending["pending_conflict"]
        group, = await manager.grouped_conflicts()
        result = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "cycle_id": group["id"], "uninstall_ids": [], "enable": False,
        }))
        assert result.ok and result.payload["resolved"]
        report, = result.payload["reports"]
        assert (report["package_id"], report["status"]) == ("demo.bundle", "FAILED")
        assert not result.payload["cancelled_packages"]
        assert not await manager.conflict_snapshot()
        assert not manager.active_packages()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [ReqMethod.EXTENSIONS_V2_INSTALL, ReqMethod.EXTENSIONS_V2_IMPORT])
async def test_disabled_bundle_upload_reports_no_activation_and_keeps_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: ReqMethod,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    try:
        await manager.load_installed()
        source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [("demo.only", None)])
        containers.set_manifest_enable(source / "plugins/demo.only", False)
        path = str(archive_package(source))
        params = {"paths": [path]} if method == ReqMethod.EXTENSIONS_V2_INSTALL else {"path": path}
        result = await PackageManagementAdapter().handle(_request(method, params))
        assert result.ok and result.payload["bundle"]["overallStatus"] == "disabled"
        report, = result.payload["reports"]
        assert (report["package_id"], report["operation"], report["status"]) == ("demo.bundle", "install", "FAILED")
        assert "均已关闭" in report["error"]["message"]
        assert not result.payload["installed_packages"]
        assert not manager.active_packages()
        assert (bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "manifest.json").is_file()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_bundle_conflict_keeps_successful_install_in_same_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    manager = await _manager(tmp_path, monkeypatch)
    reload_agents = AsyncMock()
    adapter = PackageManagementAdapter(on_packages_changed=reload_agents)
    try:
        await manager.load_installed()
        bundle = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [
            ("demo.problem", [("missing", ">=1.0.0")]),
        ])
        healthy = _write_member(tmp_path / "healthy", "demo.healthy", "agentserver")
        paths = [str(archive_package(root)) for root in (bundle, healthy)]
        pending = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": paths}))
        assert pending.ok and pending.payload["pending_conflict"]
        issue, = await manager.conflict_snapshot()
        reload_agents.reset_mock()
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "issue_id": issue["id"], "package_id": "demo.problem", "enable": False,
        }))
        assert result.ok and result.payload["resolved"]
        assert sorted((item["package_id"], item["status"]) for item in result.payload["reports"]) == [
            ("demo.bundle", "FAILED"), ("demo.healthy", "SUCCESS"),
        ]
        assert [item.package_id for item in manager.active_packages()] == ["demo.healthy"]
        reload_agents.assert_awaited_once()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_bundle_import_reports_failure_after_cycle_disables_all_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    try:
        await manager.load_installed()
        source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
            ("demo.a", [("demo.b", ">=1.0.0")]), ("demo.b", [("demo.a", ">=1.0.0")]),
        ])
        pending = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive_package(source))},
        ))
        assert pending.ok and pending.payload["pending_conflict"]
        assert not pending.payload["reports"]
        group, = await manager.grouped_conflicts()
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "cycle_id": group["id"], "uninstall_ids": [], "enable": False,
        }))
        assert result.ok and result.payload["resolved"]
        report, = result.payload["reports"]
        assert (report["package_id"], report["operation"], report["status"]) == ("demo.bundle", "install", "FAILED")
        assert "均已关闭" in report["error"]["message"]
        assert not result.payload["cancelled_packages"]
        assert not await manager.conflict_snapshot()
        assert not manager.active_packages()
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        assert store.get_bundle("demo.bundle", "1.0.0").status == "disabled"
        assert (bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "manifest.json").is_file()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupted", [False, True])
async def test_bundle_replay_restores_disabled_flags_on_failure_or_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupted: bool,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    try:
        candidate = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
            ("demo.base", None), ("demo.other", None),
        ])
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        await containers.install_sources(manager, store, [candidate], origin="user")
        record = store.get_bundle("demo.bundle", "1.0.0")
        await containers.apply_container_action(manager, store, record, "set_enabled", enable=False)
        installed = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0")

        def enabled_flags() -> list[bool]:
            manifests = sorted((installed / "plugins").glob("*/manifest.json"))
            return [json.loads(path.read_text(encoding="utf-8"))["enable"] for path in manifests]

        async def interrupt(*args, **kwargs):
            assert enabled_flags() == [True, True]
            if interrupted:
                raise asyncio.CancelledError()
            return containers.ContainerOutcome("demo.bundle", "1.0.0", "bundle", [], [], "failed")

        assert enabled_flags() == [False, False]
        monkeypatch.setattr(containers, "_install_bundle", interrupt)
        with pytest.raises(asyncio.CancelledError if interrupted else ValueError):
            await containers.resume_bundle_enable(manager, store, candidate)
        assert enabled_flags() == [False, False]
        assert not manager.active_packages()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_uninstall_installed_bundle_conflict_removes_whole_bundle(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    await manager.load_installed()
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
        ("demo.problem", None), ("demo.other", None),
    ])
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(manager, store, [source], origin="user")
    assert outcomes[0].overall_status == "enabled"
    member = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.problem"
    document = json.loads((member / "manifest.json").read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
    (member / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    issue = (await manager.conflict_snapshot())[0]
    assert issue["bundles"]["demo.problem"] == {
        "id": "demo.bundle", "version": "1.0.0", "name": "Demo bundle", "staged": False,
    }

    result = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
        {"issue_id": issue["id"], "package_id": "demo.problem", "enable": False,
         "conflict_action": "uninstall"},
    ))

    assert result.ok
    assert store.get_bundle("demo.bundle", "1.0.0") is None
    assert not bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").exists()
    assert not manager.active_packages()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_uninstall_conflict_keeps_bundle_when_member_is_in_use(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    await manager.load_installed()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [("demo.base", None)])
    await containers.install_sources(manager, store, [source], origin="user")
    dependent = _write_member(tmp_path / "other", "demo.other", "agentserver", [("demo.base", ">=1.0.0")])
    await containers.install_sources(manager, store, [dependent], origin="user")
    root = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0")
    member = root / "plugins" / "demo.base" / "manifest.json"
    document = json.loads(member.read_text(encoding="utf-8"))
    document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
    member.write_text(json.dumps(document), encoding="utf-8")
    issue = (await manager.conflict_snapshot())[0]

    with pytest.raises(ValueError, match="未能卸载组合包"):
        await manager.resolve_conflict(issue["id"], "demo.base", action="uninstall")

    assert root.is_dir()
    assert store.get_bundle("demo.bundle", "1.0.0").active
    assert {item.package_id for item in manager.active_packages()} == {"demo.base", "demo.other"}
    await manager.shutdown()


@pytest.mark.asyncio
async def test_bundle_container_requirement_is_checked_before_staging_members(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
        ("demo.problem", [("demo.missing", ">=1.0.0")]),
    ])
    manifest = source / "manifest.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["requires"] = {"host": ">=9999.0.0"}
    manifest.write_text(json.dumps(document), encoding="utf-8")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)

    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [source], origin="user")

    assert error.value.status == StatusCode.EXTENSION_HOST_VERSION_TOO_LOW
    assert ConflictDiagnostics(manager.report_path).candidates("agentserver") == ()
    assert not await manager.conflict_snapshot()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_uninstall_conflicting_staged_bundle_discards_whole_candidate(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _build_bundle_with_members(tmp_path / "source", "1.0.0", [
        ("demo.problem", [("demo.missing", ">=1.0.0")]), ("demo.other", None),
    ])
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(manager, store, [source], origin="user")
    assert outcomes[0].conflict_pending
    operation_id = outcomes[0].conflict_operation_id
    assert operation_id
    issue = (await manager.conflict_snapshot())[0]
    assert issue["bundles"]["demo.problem"] == {
        "id": "demo.bundle", "version": "1.0.0", "name": "Demo bundle", "staged": True,
    }

    result = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED,
        {"issue_id": issue["id"], "package_id": "demo.problem", "enable": False,
         "conflict_action": "uninstall"},
    ))

    assert result.ok
    assert ConflictDiagnostics(manager.report_path).candidates("agentserver") == ()
    assert operation_id in manager.cancelled_conflict_operations()
    assert store.get_bundle("demo.bundle") is None
    assert source.is_dir()
    await manager.shutdown()


@pytest.mark.asyncio
async def test_invalid_domain_with_missing_dependency_is_not_staged(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    source = _write_member(tmp_path / "source", "demo.invalid", "unknown", requires=[("missing", ">=1.0.0")])
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    with pytest.raises(ExtensionFailure):
        await containers.install_sources(manager, store, [source], origin="user")
    assert ConflictDiagnostics(manager.report_path).candidates("agentserver") == ()
    assert await manager.conflict_snapshot() == []
    await manager.shutdown()


@pytest.mark.asyncio
async def test_paused_startup_does_not_mark_existing_bundle_members_failed(tmp_path, monkeypatch):
    from openjiuwen.core.extension import PackageManager
    from openjiuwen.core.extension.manifest import load_manifest

    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_with_members(tmp_path / "bundle", "1.0.0", [("demo.base", None)])],
        origin="user",
    )
    await manager.shutdown()
    broken = _write_member(tmp_path / "broken", "demo.broken", "agentserver", requires=[("missing", ">=1.0.0")])
    PackageManager(manager.install_dir).copy_into_store(broken, load_manifest(broken))
    restarted = ExtensionManager(manager.install_dir, report_path=tmp_path / "report.yaml")
    await restarted.init(make_bus())
    containers.register_active_managed_roots(restarted)
    await restarted.load_installed()

    await containers.recover_containers(restarted)

    assert restarted.startup_pending
    assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.base").status == "active"
    assert restarted.active_packages() == ()
    await restarted.shutdown()


def _member(store: ExtensionInstallState, bundle_id: str, bundle_version: str, package_id: str):
    return store.get_bundle_member(bundle_id, bundle_version, package_id)


def _simulate_gateway(store: ExtensionInstallState, package_id: str, version: str = "1.0.0") -> None:
    """Stand in for the Gateway's independent member load."""

    for bundle in store.bundles():
        for member in bundle.member_records:
            if member.package_id == package_id and member.version == version:
                store.mark_bundle_member(
                    bundle.bundle_id, bundle.version, package_id,
                    enabled=True, active=True, status="active",
                )
                store.switch_active_instance(
                    ActiveInstance(
                        package_id=package_id,
                        version=version,
                        kind="bundle",
                        bundle_id=bundle.bundle_id,
                        bundle_version=bundle.version,
                        root=member.root,
                    )
                )
                return
    store.activate(
        ExtensionInstallRecord(
            package_id=package_id,
            version=version,
            origin="user",
            active=True,
            enabled=True,
            domain="gateway",
            status="active",
        )
    )
    store.switch_active_instance(
        ActiveInstance(package_id=package_id, version=version, kind="standalone"),
    )


@pytest.mark.asyncio
async def test_bundle_materializes_both_domains_and_loads_local_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)

    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )

    assert outcomes[0].overall_status == "partial"
    assert [record.package_id for record in manager.active_packages()] == ["demo.base"]
    record = store.get_bundle("demo.bundle")
    assert record is not None and record.status == "partial"
    assert _member(store, "demo.bundle", "2.0.0", "demo.base").status == "active"
    assert _member(store, "demo.bundle", "2.0.0", "demo.top").status == "pending"
    bundle_root = bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0")
    assert (bundle_root / "plugins" / "demo.base").is_dir()
    assert (bundle_root / "plugins" / "demo.top").is_dir()
    assert not (manager.install_dir / "demo.base").exists()
    assert not (manager.install_dir / "demo.top").exists()
    assert store.path == (
        manager.install_dir.parent / "extension" / "system_plugin_install_state.json"
    )


@pytest.mark.asyncio
async def test_bundle_member_stands_by_when_standalone_is_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.activate(
        ExtensionInstallRecord(
            package_id="demo.top", version="1.0.0", origin="user",
            active=True, enabled=True, domain="gateway", status="active",
        )
    )
    store.switch_active_instance(
        ActiveInstance(package_id="demo.top", version="1.0.0", kind="standalone"),
    )

    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )

    assert outcomes[0].overall_status == "partial"
    member = _member(store, "demo.bundle", "2.0.0", "demo.top")
    assert member is not None and member.status == "standby"
    assert store.get("demo.top").active is True
    assert store.active_instance("demo.top").kind == "standalone"
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0").is_dir()


@pytest.mark.asyncio
async def test_single_import_stands_by_when_a_bundle_member_is_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )
    single = _write_member(tmp_path / "single", "demo.base", "agentserver")

    outcomes = await containers.install_sources(manager, store, [single], origin="user")

    assert outcomes[0].overall_status == "partial"
    record = store.get("demo.base", "1.0.0")
    assert record is not None and record.status == "standby"
    member = _member(store, "demo.bundle", "2.0.0", "demo.base")
    assert member is not None and member.active is True
    assert [item.package_id for item in manager.active_packages()] == ["demo.base"]


@pytest.mark.asyncio
async def test_bundle_rejects_its_root_id_installed_as_a_single_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.activate(
        ExtensionInstallRecord(
            package_id="demo.bundle", version="1.0.0", origin="user",
            active=True, enabled=True, domain="agentserver", status="active",
        )
    )

    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(
            manager, store, [_build_bundle(tmp_path / "source")], origin="user",
        )

    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS


@pytest.mark.asyncio
async def test_single_import_rejects_an_installed_bundle_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )
    single = _write_member(tmp_path / "single", "demo.bundle", "agentserver")

    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [single], origin="user")

    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS


@pytest.mark.asyncio
async def test_two_bundles_may_share_a_member_id_with_one_active_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )
    other = tmp_path / "other"
    other.mkdir()
    (other / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": "demo.other", "version": "1.0.0"},
                "members": [{"path": "plugins/demo.base"}],
            }
        ),
        encoding="utf-8",
    )
    _write_member(other / "plugins/demo.base", "demo.base", "agentserver")

    outcomes = await containers.install_sources(manager, store, [other], origin="user")

    assert outcomes[0].overall_status == "partial"
    first = _member(store, "demo.bundle", "2.0.0", "demo.base")
    second = _member(store, "demo.other", "1.0.0", "demo.base")
    assert first is not None and first.active is True
    assert second is not None and second.status == "standby"
    assert store.active_instance("demo.base").bundle_id == "demo.bundle"


@pytest.mark.asyncio
async def test_bundle_rejects_a_member_id_equal_to_another_bundle_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = tmp_path / "first"
    first.mkdir()
    (first / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": "demo.other", "version": "1.0.0"},
                "members": [{"path": "plugins/member"}],
            }
        ),
        encoding="utf-8",
    )
    _write_member(first / "plugins/member", "demo.other-member", "agentserver")
    await containers.install_sources(manager, store, [first], origin="user")
    second = tmp_path / "second"
    second.mkdir()
    (second / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": "demo.other-suite", "version": "1.0.0"},
                "members": [{"path": "plugins/root"}],
            }
        ),
        encoding="utf-8",
    )
    _write_member(second / "plugins/root", "demo.other", "agentserver")

    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [second], origin="user")

    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS


@pytest.mark.asyncio
async def test_dependency_state_reads_persisted_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    requires = (("demo.top", ">=1.0.0"),)

    assert containers._dependency_state(requires, store) == "waiting"  # noqa: SLF001

    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.top", version="1.0.0", origin="user",
            active=False, enabled=True, domain="gateway", status="failed",
        )
    )
    assert containers._dependency_state(requires, store) == "failed"  # noqa: SLF001
    store.remove("demo.top", "1.0.0")

    _simulate_gateway(store, "demo.top")
    assert containers._dependency_state(requires, store) == "ready"  # noqa: SLF001

@pytest.mark.asyncio
async def test_cross_domain_dependency_keeps_the_member_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle(tmp_path / "source", cross_domain_dependency=True)

    try:
        outcomes = await containers.install_sources(manager, store, [source], origin="user")

        assert outcomes[0].overall_status == "partial"
        assert manager.active_packages() == ()
        assert _member(store, "demo.bundle", "2.0.0", "demo.base").status == "pending"
        record = store.get_bundle("demo.bundle")
        assert record is not None and record.status == "partial"
    finally:
        containers._cancel_retry("demo.bundle@2.0.0")  # noqa: SLF001 - stop the background retry


@pytest.mark.asyncio
async def test_local_failure_does_not_mark_the_other_domain_member_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)

    async def fail(*args, **kwargs):
        raise RuntimeError("load failed")

    monkeypatch.setattr(manager, "enable_version", fail)
    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
    )

    assert outcomes[0].overall_status == "failed"
    assert {member["packageId"]: member["status"] for member in outcomes[0].members} == {
        "demo.base": "failed",
        "demo.top": "pending",
    }
    record = store.get_bundle("demo.bundle")
    assert record is not None and record.status == "uninstalling" and record.active is False
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0").is_dir()


@pytest.mark.asyncio
async def test_single_package_batch_stages_a_cross_domain_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _write_member(
        tmp_path / "source-a", "demo.a", "agentserver", requires=[("demo.b", ">=1.0.0")],
    )
    second = _write_member(
        tmp_path / "source-b", "demo.b", "gateway", requires=[("demo.a", ">=1.0.0")],
    )

    outcomes = await containers.install_sources(manager, store, [first, second], origin="user")

    assert all(outcome.conflict_pending for outcome in outcomes)
    assert store.get("demo.a") is None
    assert store.get("demo.b") is None
    assert not (manager.install_dir / "demo.a").exists()
    assert not (manager.install_dir / "demo.b").exists()
    issue = (await manager.conflict_snapshot())[0]
    assert set(issue["options"]) == {"demo.a", "demo.b"}


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_resolve_cross_host_cycle_in_one_staged_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remove: bool,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        await manager.load_installed()
        first = _write_member(
            tmp_path / "a", "demo.a", "agentserver", requires=[("demo.b", ">=1.0.0")],
        )
        second = _write_member(
            tmp_path / "b", "demo.b", "gateway", requires=[("demo.a", ">=1.0.0")],
        )
        outcomes = await containers.install_sources(manager, store, [first, second], origin="user")
        group, = await manager.grouped_conflicts()
        assert group["options"] == ["demo.a", "demo.b"]
        await manager.resolve_cycle(group["id"], ["demo.b"] if remove else [])
        assert not await manager.conflict_snapshot()
        assert not manager.active_packages() and not store.get("demo.a").enabled
        if remove:
            assert not store.get("demo.b")
            assert outcomes[1].conflict_operation_id in manager.cancelled_conflict_operations()
        else:
            assert not store.get("demo.b").enabled
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_cycle_in_one_bundle_only_removes_the_container_on_explicit_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remove: bool,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [
        ("demo.a", [("demo.b", ">=1.0.0")]), ("demo.b", [("demo.a", ">=1.0.0")]), ("demo.ok", None),
    ])
    try:
        await manager.load_installed()
        outcomes = await containers.install_sources(manager, store, [source], origin="user")
        group, = await manager.grouped_conflicts()
        assert group["options"] == ["demo.a", "demo.b"]
        assert group["bundles"]["demo.a"] == group["bundles"]["demo.b"]
        await manager.resolve_cycle(group["id"], ["demo.b"] if remove else [])
        assert not await manager.conflict_snapshot()
        if remove:
            assert not store.get_bundle("demo.bundle")
            assert outcomes[0].conflict_operation_id in manager.cancelled_conflict_operations()
        else:
            assert {item.package_id for item in manager.active_packages()} == {"demo.ok"}
            for key in group["options"]:
                assert not store.get_bundle_member("demo.bundle", "1.0.0", key).enabled
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_startup_cycle_across_hosts_keeps_unrelated_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remove: bool,
) -> None:
    for key, domain, peer in (("a", "agentserver", "b"), ("b", "gateway", "a"), ("panel", "agentserver", "a")):
        _write_member(
            tmp_path / "store" / key / "1.0.0", key, domain, requires=[(peer, ">=1.0.0")],
        )
    _write_member(tmp_path / "store" / "ok" / "1.0.0", "ok", "agentserver")
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        await manager.load_installed()
        group, = await manager.grouped_conflicts()
        assert group["options"] == ["a", "b", "panel"]
        await manager.resolve_cycle(group["id"], ["b"] if remove else [])
        assert not manager.startup_pending and not await manager.conflict_snapshot()
        assert {item.package_id for item in manager.active_packages()} == {"ok"}
        assert store.get("b").status == ("uninstalling" if remove else "disabled")
        assert not store.get("panel").enabled and not store.get("a").enabled
    finally:
        await manager.shutdown()


def _prepare_gateway_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, keep_running: bool,
) -> ExtensionInstallState:
    """Only b@2 depends on a. The original b@1 can run independently."""
    install = tmp_path / "store"
    _write_member(install / "a" / "1.0.0", "a", "agentserver", requires=[("b", ">=2.0.0")])
    older = _write_member(install / "b" / "1.0.0", "b", "gateway")
    newer = _write_member(
        install / "b" / "2.0.0", "b", "gateway", requires=[("a", ">=1.0.0")], version="2.0.0",
    )
    for root in (older, newer):
        (root / "extension.py").write_text(EMPTY_EXTENSION, encoding="utf-8")
    _prepare_workspace(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(install)
    store.switch_active_instance(ActiveInstance("b", "1.0.0", "standalone"))
    if keep_running:
        store.mark("a", version="1.0.0", active=False, enabled=False, status="disabled")
        store.mark("b", version="2.0.0", active=False, enabled=False, status="disabled")
    else:
        store.switch_active_instance(ActiveInstance("b", "2.0.0", "standalone"))
    _prepare_workspace(tmp_path, monkeypatch)
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True], ids=["disable", "uninstall"])
@pytest.mark.parametrize("keep_running", [False, True], ids=["startup", "switch"])
async def test_gateway_cycle_only_keeps_the_older_version_if_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remove: bool, keep_running: bool,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent_gateway.extensions_v2.config import GatewayExtensionConfig
    from agent_gateway.extensions_v2.runtime import GatewayRuntime

    monkeypatch.setattr("agent_gateway.common.paths.get_user_workspace_dir", lambda: tmp_path)
    store = _prepare_gateway_cycle(tmp_path, monkeypatch, keep_running=keep_running)
    manager = await _manager(tmp_path, monkeypatch)
    config = GatewayExtensionConfig(
        install_dir=manager.install_dir, report_path=tmp_path / "report.yaml", recovery_data_dir=tmp_path,
        data_dir=tmp_path / "gateway",
    )
    runtime = GatewayRuntime(channel=SimpleNamespace(broadcast_event=AsyncMock()), config=config)
    try:
        await manager.load_installed()
        await runtime.start()
        original = runtime.active_record("b")
        if keep_running:
            assert original is not None and original.version == "1.0.0"
            assert await manager.preflight_enable("b", "2.0.0", "gateway")
        else:
            standby = store.get("b", "1.0.0")
            assert standby is not None and standby.enabled and standby.status == "standby"
            assert original is None
        group, = await manager.grouped_conflicts()
        assert group["options"] == (["b"] if keep_running else ["a", "b"])
        await manager.resolve_cycle(group["id"], ["b"] if remove else [])
        await runtime.packages.conflict_snapshot()
        await manager.conflict_snapshot()
        await runtime.sync_container_members(schedule=False)
        assert not runtime.packages.startup_pending and not manager.startup_pending
        assert runtime.active_record("b") == original
        previous = store.get("b", "1.0.0")
        assert previous is not None and previous.enabled is keep_running
        assert previous.status == ("active" if keep_running else "disabled")
        assert (manager.install_dir / "b" / "1.0.0").is_dir()
        assert (manager.install_dir / "b" / "2.0.0").exists() is not remove
    finally:
        await runtime.shutdown()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_gateway_handover_preserves_the_standalone_uninstall_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        standalone = _write_member(tmp_path / "standalone", "demo.top", "gateway")
        await containers.install_sources(manager, store, [standalone], origin="user")
        _simulate_gateway(store, "demo.top")
        bundle = _build_bundle_version(tmp_path / "bundle", "1.0.0")
        await containers.install_sources(manager, store, [bundle], origin="user")
        member = _member(store, "demo.bundle", "1.0.0", "demo.top")
        assert member is not None and member.status == "standby"

        response = await PackageManagementAdapter().handle(
            _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.top", "version": "1.0.0"})
        )

        assert response.ok
        claim = store.active_instance("demo.top")
        assert claim is not None and claim.kind == "bundle" and claim.version == "1.0.0"
        removed = store.get("demo.top", "1.0.0")
        assert removed is not None and removed.status == "uninstalling"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_notify_ui_reaches_the_webui_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from jiuwenswarm.extensions_v2 import assembly

    calls: list[list[str]] = []

    async def notify(package_ids):
        calls.append(list(package_ids))

    monkeypatch.setattr(
        assembly, "get_webui_runtime", lambda: SimpleNamespace(notify_packages_changed=notify),
    )
    await containers.notify_ui(["demo.base"])

    assert calls == [["demo.base"]]


@pytest.mark.asyncio
async def test_bundle_cycle_stays_outside_the_install_store_until_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    root = tmp_path / "source"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "is_bundle": True,
                "package": {"id": "demo.bundle", "version": "2.0.0"},
                "members": [{"path": "plugins/a"}, {"path": "plugins/b"}],
            }
        ),
        encoding="utf-8",
    )
    _write_member(root / "plugins/a", "demo.a", "agentserver", requires=[("demo.b", ">=1.0.0")])
    _write_member(root / "plugins/b", "demo.b", "agentserver", requires=[("demo.a", ">=1.0.0")])

    outcomes = await containers.install_sources(manager, store, [root], origin="user")

    assert outcomes[0].conflict_pending
    assert store.get_bundle("demo.bundle") is None
    assert not bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0").exists()
    assert (await manager.query()).active == ()
    first_issue = (await manager.conflict_snapshot())[0]
    next_issue = await manager.resolve_conflict(first_issue["id"], "demo.a")
    assert next_issue["conflicts"][0]["options"] == ["demo.b"]
    await manager.resolve_conflict(next_issue["conflicts"][0]["id"], "demo.b")
    assert store.get_bundle("demo.bundle") is not None


@pytest.mark.asyncio
async def test_startup_recovery_marks_loaded_members_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle(tmp_path / "source")], origin="user")
    store.mark_bundle_member(
        "demo.bundle", "2.0.0", "demo.base", active=False, enabled=True, status="pending",
    )

    await containers.recover_containers(manager)

    record = _member(store, "demo.bundle", "2.0.0", "demo.base")
    assert record is not None and record.status == "active" and record.active is True


@pytest.mark.asyncio
async def test_bundle_detail_and_mine_project_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle(tmp_path / "source")], origin="user")
    _simulate_gateway(store, "demo.top")
    adapter = PackageManagementAdapter()

    detail = await adapter.handle(
        AgentRequest(
            request_id="bundle-show",
            channel_id="web",
            req_method=ReqMethod.EXTENSIONS_V2_SHOW,
            params={"package_id": "demo.bundle"},
            metadata={},
            agent_ref=AgentRef.default(),
        )
    )
    mine = await adapter.handle(
        AgentRequest(
            request_id="bundle-mine",
            channel_id="web",
            req_method=ReqMethod.EXTENSIONS_V2_CATALOG,
            params={"scope": "mine"},
            metadata={},
            agent_ref=AgentRef.default(),
        )
    )

    assert detail.ok
    package = detail.payload["package"]
    assert package["kind"] == "bundle"
    assert package["membersCount"] == 2
    assert package["overallStatus"] == "enabled"
    assert package["events"] == []
    assert [member["packageId"] for member in package["systemPlugins"]] == ["demo.base", "demo.top"]
    assert mine.ok
    assert [item["id"] for item in mine.payload["packages"]] == ["demo.bundle"]


@pytest.mark.asyncio
async def test_gateway_single_package_is_recorded_and_projectable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = tmp_path / "source-gw"
    _write_member(source, "demo.gw", "gateway")
    await containers.install_sources(manager, store, [source], origin="user")
    assert store.get("demo.gw").status == "pending"
    _simulate_gateway(store, "demo.gw")
    adapter = PackageManagementAdapter()

    mine = await adapter.handle(
        AgentRequest(
            request_id="gw-mine",
            channel_id="web",
            req_method=ReqMethod.EXTENSIONS_V2_CATALOG,
            params={"scope": "mine"},
            metadata={},
            agent_ref=AgentRef.default(),
        )
    )
    detail = await adapter.handle(
        AgentRequest(
            request_id="gw-show",
            channel_id="web",
            req_method=ReqMethod.EXTENSIONS_V2_SHOW,
            params={"package_id": "demo.gw"},
            metadata={},
            agent_ref=AgentRef.default(),
        )
    )

    assert mine.ok
    card = next(item for item in mine.payload["packages"] if item["id"] == "demo.gw")
    assert (card["installed"], card["active"], card["kind"]) == (True, True, "plugin")
    assert detail.ok
    package = detail.payload["package"]
    assert (package["id"], package["active"], package["overallStatus"]) == ("demo.gw", True, "enabled")


@pytest.mark.asyncio
async def test_two_bundle_versions_stay_installed_with_one_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")

    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")

    inactive = store.get_bundle("demo.bundle", "1.0.0")
    active = store.get_bundle("demo.bundle", "1.0.1")
    assert inactive is not None and inactive.active is False and inactive.status == "disabled"
    assert active is not None and active.active is True
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.1").is_dir()
    assert store.active_bundle("demo.bundle").version == "1.0.1"


@pytest.mark.asyncio
async def test_switching_back_to_an_installed_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")
    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")

    await containers.install_sources(manager, store, [first], origin="user")

    assert store.active_bundle("demo.bundle").version == "1.0.0"
    assert store.get_bundle("demo.bundle", "1.0.1").active is False
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True
    assert _member(store, "demo.bundle", "1.0.1", "demo.base").active is False
    assert [record.version for record in manager.active_packages()] == ["1.0.0"]


@pytest.mark.asyncio
async def test_prepared_bundle_switch_by_id_restores_both_hosts_and_releases_newer_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_with_members(tmp_path / "v2", "1.1.0", [
        ("demo.base", None), ("demo.top", None), ("demo.extra", None),
    ])
    _write_member(second / "plugins/demo.top", "demo.top", "gateway", version="1.1.0")

    # Reconcile from the other host just before each version becomes active.
    gateway = GatewayState.for_install_dir(manager.install_dir)
    activate = ExtensionInstallState.activate_bundle

    def reconcile_then_activate(
        state: ExtensionInstallState, bundle_id: str, version: str,
    ) -> ExtensionBundleRecord | None:
        gateway.clear_stale_member_claim(bundle_id, version, "demo.top")
        return activate(state, bundle_id, version)

    monkeypatch.setattr(ExtensionInstallState, "activate_bundle", reconcile_then_activate)
    try:
        await manager.load_installed()
        for params, count in (
            ({"paths": [str(archive_package(first))]}, 2),
            ({"paths": [str(archive_package(second))]}, 3),
            ({"package_ids": ["demo.bundle"], "version": "1.0.0"}, 2),
        ):
            request = _request(ReqMethod.EXTENSIONS_V2_INSTALL, params)
            request.metadata["extensions_v2_require_all_members"] = True
            answer = asyncio.create_task(_answer_gateway_member(store, "demo.top"))
            try:
                result = await adapter.handle(request)
                assert result.ok, result.payload
                assert result.payload["bundle"]["overallStatus"] == "enabled"
                assert len(result.payload["reports"]) == count
                assert all(report["status"] == "SUCCESS" for report in result.payload["reports"])
                await answer
            finally:
                answer.cancel()
                await asyncio.gather(answer, return_exceptions=True)

        detail = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "demo.bundle"}))
        assert detail.ok, detail.payload
        package = detail.payload["package"]
        assert package["installedVersion"] == "1.0.0"
        assert package["overallStatus"] == "enabled"
        assert {item["version"]: item["status"] for item in package["versionStates"]} == {
            "1.0.0": "active", "1.1.0": "disabled",
        }
        assert {item["packageId"]: item["status"] for item in package["systemPlugins"]} == {
            "demo.base": "active", "demo.top": "active",
        }
        assert store.active_instance("demo.top").bundle_version == "1.0.0"
        assert store.active_instance("demo.extra") is None
        base, = manager.active_packages()
        assert base.root == manager.install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.base"
        assert all(item.enabled and not item.active for item in store.bundle_members("demo.bundle", "1.1.0"))
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_healthy", [False, True])
async def test_prepared_bundle_switch_respects_members_disabled_in_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keep_healthy: bool,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    members = [("demo.problem", [("missing", ">=1.0.0")])]
    if keep_healthy:
        members.append(("demo.healthy", None))
    first = _build_bundle_with_members(tmp_path / "v1", "1.0.0", members)
    second = _build_bundle_with_members(tmp_path / "v2", "1.1.0", [("demo.current", None)])
    try:
        await manager.load_installed()
        pending = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(first))]},
        ))
        assert pending.ok and pending.payload["pending_conflict"]
        issue, = await manager.conflict_snapshot()
        resolved = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "issue_id": issue["id"], "package_id": "demo.problem", "enable": False, "locale": "en",
        }))
        assert resolved.ok and resolved.payload["resolved"]
        if keep_healthy:
            assert not resolved.payload.get("reports")
        else:
            failure, = resolved.payload["reports"]
            assert failure["package_id"] == "demo.bundle"
            assert (failure["operation"], failure["status"]) == ("install", "FAILED")
            assert "all its plugins are disabled" in failure["error"]["message"]
        assert not await manager.conflict_snapshot()
        current = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive_package(second))]},
        ))
        assert current.ok and current.payload["bundle"]["overallStatus"] == "enabled"

        result = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["demo.bundle"], "version": "1.0.0"},
        ))
        assert result.ok, result.payload
        assert not result.payload.get("pending_conflict")
        assert not store.get_bundle_member("demo.bundle", "1.0.0", "demo.problem").enabled
        reports = result.payload["reports"]
        if keep_healthy:
            assert [(report["package_id"], report["status"]) for report in reports] == [("demo.healthy", "SUCCESS")]
            assert result.payload["bundle"]["overallStatus"] == "partial"
            assert store.active_bundle("demo.bundle").version == "1.0.0"
            assert [item.package_id for item in manager.active_packages()] == ["demo.healthy"]
        else:
            report, = reports
            assert (report["package_id"], report["status"]) == ("demo.bundle", "FAILED")
            assert "均已关闭" in report["error"]["message"]
            enabled = await adapter.handle(_request(
                ReqMethod.EXTENSIONS_V2_SET_ENABLED,
                {"package_id": "demo.bundle", "version": "1.0.0", "enable": True, "locale": "en"},
            ))
            assert enabled.ok, enabled.payload
            report, = enabled.payload["reports"]
            assert (report["package_id"], report["status"]) == ("demo.bundle", "FAILED")
            assert "all its plugins are disabled" in report["error"]["message"]
            assert store.active_bundle("demo.bundle").version == "1.1.0"
            assert [item.package_id for item in manager.active_packages()] == ["demo.current"]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_failed_prepared_bundle_switch_keeps_installed_copy_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    target = {"package_ids": ["demo.bundle"], "version": "1.0.0"}
    try:
        await manager.load_installed()
        for version in ("1.0.0", "1.1.0"):
            source = _build_bundle_with_members(tmp_path / version, version, [("demo.base", None)])
            result, = await containers.install_sources(manager, store, [archive_package(source)], origin="user")
            assert result.overall_status == "enabled"

        entry = manager.install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.base" / "extension.py"
        entry.write_text('raise RuntimeError("cannot load member")', encoding="utf-8")
        failed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, target))
        assert failed.ok and failed.payload["reports"][0]["status"] == "FAILED"
        assert store.active_bundle("demo.bundle").version == "1.1.0"
        active, = manager.active_packages()
        assert active.root == manager.install_dir / "demo.bundle" / "1.1.0" / "plugins" / "demo.base"
        assert entry.is_file()
        assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.base").enabled

        entry.write_text(METADATA_EXTENSION, encoding="utf-8")
        retried = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, target))
        assert retried.ok and retried.payload["bundle"]["overallStatus"] == "enabled"
        active, = manager.active_packages()
        assert active.root == entry.parent
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_failed_prepared_bundle_switch_after_conflict_keeps_installed_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_with_members(tmp_path / "v1", "1.0.0", [("demo.base", None), ("demo.problem", None)])
    second = _build_bundle_with_members(tmp_path / "v2", "1.1.0", [("demo.current", None)])
    try:
        await manager.load_installed()
        for source in (first, second):
            result, = await containers.install_sources(manager, store, [archive_package(source)], origin="user")
            assert result.overall_status == "enabled"

        plugins = bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins"
        _write_member(plugins / "demo.problem", "demo.problem", "agentserver", requires=[("missing", ">=1.0.0")])
        entry = plugins / "demo.base" / "extension.py"
        entry.write_text('raise RuntimeError("cannot load member")', encoding="utf-8")
        result = await PackageManagementAdapter().handle(_request(
            ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": ["demo.bundle"], "version": "1.0.0"},
        ))
        assert result.ok and result.payload["pending_conflict"]
        issue, = await manager.conflict_snapshot()
        await manager.resolve_conflict(issue["id"], "demo.problem")
        assert not await manager.conflict_snapshot()

        assert entry.is_file()
        assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.base").enabled
        assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.problem").enabled
        assert store.active_bundle("demo.bundle").version == "1.1.0"
        assert [item.package_id for item in manager.active_packages()] == ["demo.current"]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_uninstalling_one_bundle_version_keeps_the_other_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")
    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")

    await containers.uninstall_container(manager, store, store.get_bundle("demo.bundle", "1.0.1"))

    removed = store.get_bundle("demo.bundle", "1.0.1")
    assert removed is not None and removed.status == "uninstalling" and removed.active is False
    assert store.get_bundle("demo.bundle", "1.0.0") is not None
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.1").is_dir()
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()
    assert _member(store, "demo.bundle", "1.0.1", "demo.base") is not None
    assert _member(store, "demo.bundle", "1.0.0", "demo.base") is not None

    await containers.install_sources(manager, store, [first], origin="user")
    assert store.active_bundle("demo.bundle").version == "1.0.0"
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True


@pytest.mark.asyncio
async def test_catalog_lists_every_installed_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v1", "1.0.0")], origin="user")
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v2", "1.0.1")], origin="user")

    cards = catalog.list_mine(
        tmp_path / "examples", await manager.query(), install_dir=manager.install_dir,
    )

    card = next(item for item in cards if item["id"] == "demo.bundle")
    assert card["versions"] == ["1.0.0", "1.0.1"]
    assert card["installedVersion"] == "1.0.1"
    assert card["overallStatus"] == "partial"


@pytest.mark.asyncio
async def test_show_returns_the_requested_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v1", "1.0.0")], origin="user")
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v2", "1.0.1")], origin="user")
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": "demo.bundle", "version": "1.0.0"})
    )

    assert response.ok
    package = response.payload["package"]
    assert package["version"] == "1.0.0"
    assert package["installedVersion"] == "1.0.1"
    assert package["overallStatus"] == "disabled"
    assert all(member["status"] == "disabled" for member in package["systemPlugins"])


@pytest.mark.asyncio
async def test_uninstall_request_tombstones_only_the_selected_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v1", "1.0.0")], origin="user")
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v2", "1.0.1")], origin="user")
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.bundle", "version": "1.0.0"})
    )

    assert response.ok
    removed = store.get_bundle("demo.bundle", "1.0.0")
    assert removed is not None and removed.status == "uninstalling"
    assert store.get_bundle("demo.bundle", "1.0.1") is not None
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()
    assert _member(store, "demo.bundle", "1.0.1", "demo.base") is not None


@pytest.mark.asyncio
async def test_new_bundle_version_replaces_member_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0", member_version="1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1", member_version="1.1.0")

    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")

    assert store.active_bundle("demo.bundle").version == "1.0.1"
    assert [record.version for record in manager.active_packages()] == ["1.1.0"]
    assert _member(store, "demo.bundle", "1.0.1", "demo.base").active is True
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is False
    assert manager.active_packages()[0].root == (
        bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.1") / "plugins" / "demo.base"
    )
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").enabled is False
    assert store.get_bundle("demo.bundle", "1.0.0").active is False


@pytest.mark.asyncio
async def test_uninstall_without_version_tombstones_every_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v1", "1.0.0")], origin="user")
    await containers.install_sources(manager, store, [_build_bundle_version(tmp_path / "v2", "1.0.1")], origin="user")
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.bundle"})
    )

    assert response.ok
    records = [record for record in store.bundles() if record.bundle_id == "demo.bundle"]
    assert len(records) == 2 and all(record.status == "uninstalling" for record in records)
    assert [member for member in store.bundle_members("demo.bundle")] != []
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.1").is_dir()


@pytest.mark.asyncio
async def test_failed_switch_restores_the_previous_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0", member_version="1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1", member_version="1.1.0")
    await containers.install_sources(manager, store, [first], origin="user")

    original_enable = manager.enable_version

    async def fail(package_id: str, version: str, **kwargs):
        if version == "1.1.0":
            raise RuntimeError("load failed")
        return await original_enable(package_id, version, **kwargs)

    monkeypatch.setattr(manager, "enable_version", fail)
    outcomes = await containers.install_sources(manager, store, [second], origin="user")

    assert outcomes[0].overall_status == "failed"
    assert store.active_bundle("demo.bundle").version == "1.0.0"
    tombstone = store.get_bundle("demo.bundle", "1.0.1")
    assert tombstone is not None and tombstone.status == "uninstalling"
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.1").is_dir()
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True


@pytest.mark.asyncio
async def test_standalone_and_bundle_member_coexist_with_one_active_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    bundle = _build_bundle_version(tmp_path / "bundle", "1.0.0")
    await containers.install_sources(manager, store, [bundle], origin="user")
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")

    first = await containers.install_sources(manager, store, [standalone], origin="user")

    assert first[0].overall_status == "partial"
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True
    assert store.get("demo.base", "1.0.0").status == "standby"
    assert store.active_instance("demo.base").kind == "bundle"

    # Installing the identical version again keeps the soft standby record
    # instead of preempting the instance that already owns the id.
    repeated = await containers.install_sources(manager, store, [standalone], origin="user")

    assert repeated[0].overall_status == "partial"
    assert store.get("demo.base", "1.0.0").active is False
    assert store.get("demo.base", "1.0.0").status == "standby"
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True
    assert store.active_instance("demo.base").kind == "bundle"

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    disabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": False})
    )

    assert disabled.ok
    record = store.get("demo.base", "1.0.0")
    assert record is not None and record.active is True and record.status == "active"
    assert store.active_instance("demo.base").kind == "standalone"
    assert manager.active_packages()[0].root == manager.install_dir / "demo.base" / "1.0.0"

    reenabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": True})
    )

    assert reenabled.ok
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True
    assert store.get("demo.base", "1.0.0").status == "standby"
    assert store.active_instance("demo.base").kind == "bundle"
    assert manager.active_packages()[0].root == (
        bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.base"
    )


@pytest.mark.asyncio
async def test_bundle_install_ignores_member_content_of_other_owners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    (standalone / "extension.py").write_text(
        (standalone / "extension.py").read_text(encoding="utf-8") + "\n# different build\n",
        encoding="utf-8",
    )
    await containers.install_sources(manager, store, [standalone], origin="user")

    outcome = await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )

    assert outcome[0].container_id == "demo.bundle"
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.status == "standby" and member.active is False
    assert store.get("demo.base", "1.0.0").active is True
    assert store.active_instance("demo.base").kind == "standalone"


@pytest.mark.asyncio
async def test_bundle_upgrade_accepts_unchanged_member_version_with_new_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    old_root = _member(store, "demo.bundle", "1.0.0", "demo.base").root

    newer = _build_bundle_version(tmp_path / "bundle-next", "1.0.1")
    (newer / "plugins/demo.base/extension.py").write_text(
        METADATA_EXTENSION + "\n# converted build\n", encoding="utf-8",
    )
    outcome = await containers.install_sources(manager, store, [newer], origin="user")

    assert outcome[0].overall_status == "partial"
    member = _member(store, "demo.bundle", "1.0.1", "demo.base")
    assert member is not None and member.active is True
    claim = store.active_instance("demo.base")
    assert claim is not None and claim.bundle_version == "1.0.1"
    assert Path(claim.root) != Path(old_root)
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").status == "disabled"


@pytest.mark.asyncio
async def test_standalone_newer_version_takes_over_a_bundle_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    assert store.active_instance("demo.base").kind == "bundle"

    standalone = _write_member(
        tmp_path / "standalone", "demo.base", "agentserver", version="1.0.1",
    )
    outcome = await containers.install_sources(manager, store, [standalone], origin="user")

    assert outcome[0].overall_status == "enabled"
    assert store.get("demo.base", "1.0.1").active is True
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.status == "standby" and member.active is False
    assert store.active_instance("demo.base").kind == "standalone"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("domain", "reload_active"),
    [("agentserver", False), ("agentserver", True), ("gateway", False)],
)
async def test_standalone_version_switch_reuses_installed_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, domain: str, reload_active: bool,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    package_id = "probe.dev-version"
    digests = {}
    sources = {"0.0.3": ("hub", "probe-asset"), "0.0.4": ("user", "")}
    for version, (origin, asset_id) in sources.items():
        source = _write_member(tmp_path / version, package_id, domain, version=version)
        await containers.install_sources(manager, store, [source], origin=origin, asset_id=asset_id)
        digests[version] = store.get(package_id, version).digest
        if domain == "gateway":
            store.mark(package_id, version=version, active=True, enabled=True, status="active")
    adapter = PackageManagementAdapter()
    installed = manager.install_dir / package_id
    if reload_active:
        module = installed / "0.0.4" / "extension.py"
        module.write_text(METADATA_EXTENSION + "\n# reviewed feedback\n", encoding="utf-8")
        response = await adapter.handle(
            _request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": package_id}),
        )
        assert response.ok

    for version in ("0.0.3", "0.0.4", "0.0.3"):
        response = await adapter.handle(
            _request(
                ReqMethod.EXTENSIONS_V2_INSTALL,
                {"package_ids": [package_id], "version": version},
            ),
        )
        assert response.ok, response
        assert store.active_instance(package_id).version == version
        record = store.get(package_id, version)
        assert record.digest == digests[version]
        assert (record.origin, record.asset_id) == sources[version]
        if domain == "agentserver":
            assert [record.version for record in manager.active_packages()] == [version]
            other = "0.0.4" if version == "0.0.3" else "0.0.3"
            assert json.loads((installed / version / "manifest.json").read_bytes())["enable"] is True
            assert json.loads((installed / other / "manifest.json").read_bytes())["enable"] is False
        else:
            store.mark(package_id, version=version, active=True, enabled=True, status="active")
    assert (installed / "0.0.3").is_dir()
    assert (installed / "0.0.4").is_dir()
    if reload_active:
        assert "# reviewed feedback" in (installed / "0.0.4" / "extension.py").read_text(encoding="utf-8")

    changed = _write_member(
        tmp_path / "store-copy" / package_id / "0.0.3", package_id, domain, version="0.0.3",
    )
    (changed / "extension.py").write_text(METADATA_EXTENSION + "\n# different build\n", encoding="utf-8")
    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [changed], origin="user")
    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS
    assert store.active_instance(package_id).version == "0.0.3"


@pytest.mark.asyncio
async def test_switching_legacy_standalone_does_not_create_an_original_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    package_id = "probe.legacy-version"
    old_root = _write_member(manager.install_dir / package_id / "1.0.0", package_id, "agentserver")
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.0.0", domain="agentserver",
        origin="user", install_path=str(old_root),
    ))
    (old_root / "extension.py").write_text(METADATA_EXTENSION + "\n# user adjustment\n", encoding="utf-8")
    newer = _write_member(tmp_path / "new", package_id, "agentserver", version="1.0.1")
    await containers.install_sources(manager, store, [newer], origin="user")

    response = await PackageManagementAdapter().handle(_request(
        ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": [package_id], "version": "1.0.0"},
    ))

    assert response.ok, response
    assert store.active_instance(package_id).version == "1.0.0"
    assert store.get(package_id, "1.0.0").digest == ""
    assert "# user adjustment" in (old_root / "extension.py").read_text(encoding="utf-8")
    assert (await manager.registry.context.bus.trigger(Event("test.event", {})))[:2] == (package_id, "1.0.0")

    original = _write_member(tmp_path / "original", package_id, "agentserver")
    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [original], origin="user")
    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS
    assert "different content" in error.value.message
    assert store.get(package_id, "1.0.0").digest == ""


@pytest.mark.asyncio
async def test_standalone_same_id_and_version_with_different_content_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")
    await asyncio.to_thread(
        store.disable_instance, "demo.base", kind="standalone", version="1.0.0",
    )
    changed = _write_member(tmp_path / "standalone-2", "demo.base", "agentserver")
    (changed / "extension.py").write_text(
        METADATA_EXTENSION + "\n# different build\n", encoding="utf-8",
    )

    with pytest.raises(ExtensionFailure) as error:
        await containers.install_sources(manager, store, [changed], origin="user")

    assert error.value.status is StatusCode.EXTENSION_PACKAGE_EXISTS
    assert "different content" in error.value.message


@pytest.mark.asyncio
async def test_restart_scan_skips_bundle_roots_and_loads_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle(tmp_path / "source")], origin="user")

    restarted = ExtensionManager(manager.install_dir, report_path=tmp_path / "report-restart.yaml")
    await restarted.init(make_bus())
    containers.register_active_managed_roots(restarted)
    reports = await restarted.load_installed()

    assert not [report for report in reports if report.package_id == "demo.bundle" and report.status != "SUCCESS"]
    assert [record.package_id for record in restarted.active_packages()] == ["demo.base"]


@pytest.mark.asyncio
async def test_enabling_an_active_bundle_reactivates_a_failed_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    store.mark_bundle_member(
        "demo.bundle", "1.0.0", "demo.base", active=False, status="failed",
    )
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "demo.bundle", "enable": True},
        )
    )

    assert response.ok
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True and member.status == "active"


@pytest.mark.asyncio
async def test_pending_standalone_newer_version_takes_over_a_bundle_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(containers, "_retry_timeout", lambda: 5.0)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        store = ExtensionInstallState.for_install_dir(manager.install_dir)
        await containers.install_sources(
            manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
        )
        standalone = _write_member(
            tmp_path / "standalone", "demo.base", "agentserver",
            requires=[("demo.dep", ">=1.0.0")], version="1.0.1",
        )
        pending = await containers.install_sources(manager, store, [standalone], origin="user")
        assert pending[0].conflict_pending
        assert store.get("demo.base", "1.0.1") is None
        assert (await manager.conflict_snapshot())[0]["id"]

        dep_pending = await containers.install_sources(
            manager, store, [_write_member(tmp_path / "dep", "demo.dep", "agentserver")], origin="user",
        )
        assert dep_pending[0].conflict_pending
        assert pending[0].conflict_operation_id and dep_pending[0].conflict_operation_id
        assert pending[0].conflict_operation_id != dep_pending[0].conflict_operation_id
        diagnostics = ConflictDiagnostics(manager.report_path)

        def standalone_active() -> bool:
            claim = store.active_instance("demo.base")
            if claim is None or claim.kind != "standalone" or claim.version != "1.0.1":
                return False
            return store.get("demo.dep") is not None and not diagnostics.candidates("agentserver")

        await wait_for_state(standalone_active, "demo.dep to install and demo.base@1.0.1 to take over")
        assert store.get("demo.dep") is not None
        claim = store.active_instance("demo.base")
        assert claim is not None and claim.kind == "standalone" and claim.version == "1.0.1"
        member = _member(store, "demo.bundle", "1.0.0", "demo.base")
        assert member is not None and member.status == "standby" and member.active is False
        assert [record.version for record in manager.active_packages() if record.package_id == "demo.base"] == ["1.0.1"]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_reload_keeps_a_standby_member_out_of_the_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "demo.bundle"})
    )

    assert response.ok
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.status == "standby" and member.active is False
    claim = store.active_instance("demo.base")
    assert claim is not None and claim.kind == "standalone"
    assert store.get("demo.base", "1.0.0").active is True


@pytest.mark.asyncio
async def test_startup_recovery_keeps_a_standby_member_out_of_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_write_member(tmp_path / "standalone", "demo.base", "agentserver")],
        origin="user",
    )
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )

    await containers.recover_containers(manager)

    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.status == "standby" and member.active is False
    claim = store.active_instance("demo.base")
    assert claim is not None and claim.kind == "standalone"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("domain", "status"),
    [("agentserver", "active"), ("gateway", "active"), ("gateway", "pending"), ("webui", "active")],
    ids=["agentserver", "gateway", "gateway-pending", "webui"],
)
async def test_reselecting_a_standalone_version_by_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, domain: str, status: str,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    package_id = "demo.reselect"
    version = "1.0.0"
    current = None
    try:
        if domain == "webui":
            from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

            publisher = WebUIPackageManager(tmp_path / "workspace")
            monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
            current = publisher.publication / "current.json"
            archive = _webui_zip(tmp_path, version, package_id=package_id)
        else:
            archive = archive_package(_write_member(tmp_path / "source", package_id, domain, version=version))
        request = _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive)]})
        installed = await adapter.handle(request)
        assert installed.ok and installed.payload["reports"][0]["status"] == "SUCCESS"
        if domain == "gateway" and status == "active":
            # The Gateway's own runtime commits this state after loading.
            store.mark(package_id, version=version, status="active")
        record = store.get(package_id, version)
        assert record is not None and record.active and record.enabled and record.status == status
        original_state = store.path.read_bytes()
        original_activation = manager.active_packages()
        original_release = current.read_bytes() if current is not None else None

        selected = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": [package_id], "version": version},
        ))
        assert selected.ok
        report = selected.payload["reports"][0]
        if status == "active":
            assert report["status"] == "SUCCESS"
        else:
            assert report["status"] == "FAILED"
            assert report["error"]["code"] == "EXTENSION_PACKAGE_EXISTS"
        assert report["current_generation"] is None
        assert selected.payload["ui_notified"] is False

        duplicate = await adapter.handle(request)
        assert duplicate.ok
        assert duplicate.payload["reports"][0]["status"] == "FAILED"
        assert duplicate.payload["reports"][0]["error"]["code"] == "EXTENSION_PACKAGE_EXISTS"
        assert store.path.read_bytes() == original_state
        assert manager.active_packages() == original_activation
        if current is not None:
            assert current.read_bytes() == original_release
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_gateway_standalone_waiting_dependency_stays_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        gateway = _write_member(
            tmp_path / "gateway", "demo.gw", "gateway", requires=[("demo.dep", ">=1.0.0")],
        )
        pending = await containers.install_sources(manager, store, [gateway], origin="user", timeout=5)
        assert pending[0].conflict_pending
        assert store.get("demo.gw") is None

        await containers.install_sources(
            manager, store, [_write_member(tmp_path / "dep", "demo.dep", "agentserver")], origin="user",
        )
        diagnostics = ConflictDiagnostics(manager.report_path)

        def gateway_registered() -> bool:
            record = store.get("demo.gw", "1.0.0")
            if record is None or record.status != "pending":
                return False
            return store.active_instance("demo.gw") is not None and not diagnostics.candidates("agentserver")

        await wait_for_state(gateway_registered, "demo.gw@1.0.0 to be registered as pending for Gateway")
        record = store.get("demo.gw", "1.0.0")
        assert record is not None and record.status == "pending"
        claim = store.active_instance("demo.gw")
        assert claim is not None and claim.kind == "standalone" and claim.version == "1.0.0"
    finally:
        await manager.shutdown()


async def _answer_gateway_package(
    store: ExtensionInstallState,
    package_id: str,
    version: str,
    *,
    error: str = "",
) -> None:
    """Stand in for the Gateway loading a pending standalone copy."""

    for _ in range(1000):
        await asyncio.sleep(0.01)
        claim = store.active_instance(package_id)
        if claim is None or claim.kind != "standalone" or claim.version != version:
            continue
        record = store.get(package_id, version)
        if record is None or record.status != "pending":
            continue
        if error:
            store.mark(
                package_id, version=version, active=False, enabled=False,
                status="failed", error=error,
            )
            return
        store.mark(package_id, version=version, active=True, enabled=True, status="active")
        store.switch_active_instance(
            ActiveInstance(package_id=package_id, version=version, kind="standalone"),
        )
        return
    raise AssertionError(f"gateway package {package_id}@{version} never became pending")


@pytest.mark.asyncio
async def test_gateway_standalone_switch_reports_a_failed_load_and_restores_the_previous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store,
        [_write_member(tmp_path / "v1", "demo.gw", "gateway", version="1.0.0")],
        origin="user", timeout=5,
    )
    _simulate_gateway(store, "demo.gw", "1.0.0")

    answer = asyncio.create_task(
        _answer_gateway_package(
            store, "demo.gw", "2.0.0", error="extension load failed, reason='No module named demo'",
        ),
    )
    outcomes = await containers.install_sources(
        manager, store,
        [_write_member(tmp_path / "v2", "demo.gw", "gateway", version="2.0.0")],
        origin="user", timeout=5, require_all_members=True,
    )
    await answer

    assert outcomes[0].overall_status == "failed"
    assert [report.status for report in outcomes[0].reports] == ["FAILED"]
    assert outcomes[0].reports[0].error.message == "No module named demo"
    assert store.get("demo.gw", "2.0.0").status == "failed"
    assert (manager.install_dir / "demo.gw" / "2.0.0").is_dir()
    previous = store.get("demo.gw", "1.0.0")
    assert previous is not None and previous.active is True and previous.status == "active"
    claim = store.active_instance("demo.gw")
    assert claim is not None and claim.version == "1.0.0"


@pytest.mark.asyncio
async def test_gateway_first_install_failure_removes_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    answer = asyncio.create_task(
        _answer_gateway_package(store, "demo.gw", "1.0.0", error="extension load failed, reason='No module named demo'"),
    )
    outcomes = await containers.install_sources(
        manager, store,
        [_write_member(tmp_path / "gateway", "demo.gw", "gateway")],
        origin="user", timeout=5, require_all_members=True,
    )
    await answer

    assert outcomes[0].overall_status == "failed"
    assert outcomes[0].reports[0].error.message == "No module named demo"
    assert store.get("demo.gw", "1.0.0") is None
    assert store.active_instance("demo.gw") is None
    assert not (manager.install_dir / "demo.gw" / "1.0.0").exists()


@pytest.mark.asyncio
async def test_gateway_standalone_switch_waits_for_the_gateway_to_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store,
        [_write_member(tmp_path / "v1", "demo.gw", "gateway", version="1.0.0")],
        origin="user", timeout=5,
    )
    _simulate_gateway(store, "demo.gw", "1.0.0")

    answer = asyncio.create_task(_answer_gateway_package(store, "demo.gw", "2.0.0"))
    outcomes = await containers.install_sources(
        manager, store,
        [_write_member(tmp_path / "v2", "demo.gw", "gateway", version="2.0.0")],
        origin="user", timeout=5, require_all_members=True,
    )
    await answer

    assert outcomes[0].overall_status == "enabled"
    assert [report.status for report in outcomes[0].reports] == ["SUCCESS"]
    record = store.get("demo.gw", "2.0.0")
    assert record is not None and record.active is True and record.status == "active"


@pytest.mark.asyncio
async def test_uninstalling_a_gateway_standalone_marks_the_copy_for_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_write_member(tmp_path / "gateway", "demo.gw", "gateway")], origin="user",
    )
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "demo.gw", "version": "1.0.0"},
        )
    )

    assert response.ok
    record = store.get("demo.gw", "1.0.0")
    assert record is not None and record.status == "uninstalling"
    assert record.enabled is False and record.active is False


@pytest.mark.asyncio
async def test_reinstalling_a_bundle_version_drops_removed_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_with_members(
        tmp_path / "v1", "1.0.0",
        [("demo.base", None), ("demo.old", None)],
    )
    await containers.install_sources(manager, store, [first], origin="user")
    assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.old") is not None

    second = _build_bundle_with_members(
        tmp_path / "v2", "1.0.0",
        [("demo.base", None)],
    )
    outcome = await containers.install_sources(manager, store, [second], origin="user")

    assert outcome[0].overall_status == "enabled"
    assert store.get_bundle_member("demo.bundle", "1.0.0", "demo.old") is None
    assert store.active_instance("demo.old") is None


@pytest.mark.asyncio
async def test_batch_rejects_a_cycle_across_two_bundles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_with_members(
        tmp_path / "one", "1.0.0", [("demo.one", [("demo.two", ">=1.0.0")])],
    )
    second = _build_bundle_with_members(
        tmp_path / "two", "1.0.0", [("demo.two", [("demo.one", ">=1.0.0")])],
    )
    for root, bundle_id in ((first, "demo.one.bundle"), (second, "demo.two.bundle")):
        document = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        document["package"]["id"] = bundle_id
        (root / "manifest.json").write_text(json.dumps(document), encoding="utf-8")

    pending = await containers.install_sources(manager, store, [first, second], origin="user")

    assert all(item.conflict_pending for item in pending)
    assert (await manager.conflict_snapshot())[0]["id"]
    assert not bundle_version_dir(manager.install_dir, "demo.one.bundle", "1.0.0").exists()


@pytest.mark.asyncio
async def test_show_resolves_a_bundle_member_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    adapter = PackageManagementAdapter()

    response = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SHOW,
            {"package_id": "demo.base", "version": "1.0.0"},
        )
    )

    assert response.ok
    assert response.payload["package"]["packageId"] == "demo.base"


async def _answer_gateway_member(
    store: ExtensionInstallState,
    package_id: str,
    *,
    error: str = "",
) -> None:
    """Stand in for the Gateway loading a pending bundle member."""

    for _ in range(1000):
        await asyncio.sleep(0.01)
        for bundle in store.bundles():
            for member in bundle.member_records:
                if member.package_id != package_id or member.status != "pending":
                    continue
                if error:
                    store.mark_bundle_member(
                        bundle.bundle_id, bundle.version, package_id,
                        enabled=False, active=False, status="failed", error=error,
                    )
                    return
                store.mark_bundle_member(
                    bundle.bundle_id, bundle.version, package_id,
                    enabled=True, active=True, status="active",
                )
                store.switch_active_instance(
                    ActiveInstance(
                        package_id=package_id,
                        version=member.version,
                        kind="bundle",
                        bundle_id=bundle.bundle_id,
                        bundle_version=bundle.version,
                        root=member.root,
                    )
                )
                return
    raise AssertionError(f"gateway member {package_id} never became pending")


@pytest.mark.asyncio
@pytest.mark.parametrize("miss_first_read", [False, True])
async def test_require_all_members_succeeds_after_the_gateway_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, miss_first_read: bool,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    read_member = store.get_bundle_member
    missed = False

    def read_during_replace(bundle_id: str, version: str, package_id: str):
        nonlocal missed
        member = read_member(bundle_id, version, package_id)
        simulate_miss = miss_first_read and not missed and package_id == "demo.top"
        if simulate_miss and member is not None and member.enabled:
            missed = True
            return None
        return member

    monkeypatch.setattr(store, "get_bundle_member", read_during_replace)
    answer = asyncio.create_task(_answer_gateway_member(store, "demo.top"))

    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
        require_all_members=True,
    )
    await answer

    assert missed is miss_first_read
    assert outcomes[0].overall_status == "enabled"
    assert _member(store, "demo.bundle", "2.0.0", "demo.base").active is True
    assert _member(store, "demo.bundle", "2.0.0", "demo.top").active is True
    record = store.get_bundle("demo.bundle")
    assert record is not None and record.active is True


@pytest.mark.asyncio
async def test_require_all_members_fails_and_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    answer = asyncio.create_task(
        _answer_gateway_member(store, "demo.top", error="member load failed"),
    )

    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
        require_all_members=True,
    )
    await answer

    assert outcomes[0].overall_status == "failed"
    assert [report.status for report in outcomes[0].reports] == ["SUCCESS", "FAILED"]
    assert {member["packageId"]: member["status"] for member in outcomes[0].members} == {
        "demo.base": "failed",
        "demo.top": "failed",
    }
    record = store.get_bundle("demo.bundle")
    assert record is not None and record.status == "uninstalling" and record.active is False
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0").is_dir()
    assert store.active_instance("demo.base") is None
    assert store.active_instance("demo.top") is None


@pytest.mark.asyncio
async def test_bundle_member_never_projects_as_a_standalone_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetSummary

    from jiuwenswarm.extensions_v2.management.hub_catalog import hub_card

    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle(tmp_path / "source")], origin="user")
    _simulate_gateway(store, "demo.top")
    member = _member(store, "demo.bundle", "2.0.0", "demo.top")
    assert member is not None
    member_root = Path(member.root)
    state = SimpleNamespace(
        active=[SimpleNamespace(package_id="demo.top", version="1.0.0", root=member_root)],
        installed=[member_root],
    )

    index = catalog.build_state_index(state, store)
    assert "demo.top" not in index.active
    assert "demo.top" not in index.installed

    cards = catalog.list_mine(tmp_path / "examples", state, install_dir=manager.install_dir)
    assert [card["id"] for card in cards] == ["demo.bundle"]

    card = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-top",
            display_name="Top",
            short_description="",
            public_latest_version="1.0.0",
            icon_uri="",
            tags=(),
            package_name="demo.top",
        ),
        index,
        store,
    )
    assert (card["installed"], card["active"], card["enabled"]) == (False, False, True)


@pytest.mark.asyncio
async def test_reload_accepts_a_managed_bundle_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(manager, store, [_build_bundle(tmp_path / "source")], origin="user")

    report = await manager.reload("demo.base")

    assert report.status == "SUCCESS"
    assert _member(store, "demo.bundle", "2.0.0", "demo.base").status == "active"


@pytest.mark.asyncio
async def test_require_all_members_keeps_a_same_version_conflict_as_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    store.activate(
        ExtensionInstallRecord(
            package_id="demo.top", version="1.0.0", origin="user",
            active=True, enabled=True, domain="gateway", status="active",
        )
    )
    store.switch_active_instance(
        ActiveInstance(package_id="demo.top", version="1.0.0", kind="standalone"),
    )

    outcomes = await containers.install_sources(
        manager, store, [_build_bundle(tmp_path / "source")], origin="user",
        require_all_members=True,
    )

    assert outcomes[0].overall_status == "partial"
    assert store.get("demo.top").active is True
    assert store.active_instance("demo.top").kind == "standalone"
    record = store.get_bundle("demo.bundle")
    assert record is not None and record.active is True
    member = _member(store, "demo.bundle", "2.0.0", "demo.top")
    assert member is not None and member.status == "standby" and member.active is False
    base = _member(store, "demo.bundle", "2.0.0", "demo.base")
    assert base is not None and base.active is True


@pytest.mark.asyncio
async def test_failed_reinstall_keeps_the_healthy_active_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle(tmp_path / "source")
    await containers.install_sources(manager, store, [source], origin="user")
    _simulate_gateway(store, "demo.top")

    original_enable = manager.enable_version
    calls = 0

    async def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("load failed")
        return await original_enable(*args, **kwargs)

    monkeypatch.setattr(manager, "enable_version", fail)
    outcomes = await containers.install_sources(manager, store, [source], origin="user")

    assert outcomes[0].overall_status == "failed"
    assert store.get_bundle("demo.bundle", "2.0.0") is not None
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "2.0.0").is_dir()


@pytest.mark.asyncio
async def test_same_version_standalone_install_is_a_standby_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")

    outcomes = await containers.install_sources(manager, store, [standalone], origin="user")

    assert outcomes[0].overall_status == "partial"
    record = store.get("demo.base", "1.0.0")
    assert record.status == "standby" and record.active is False
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True

    state = await manager.query()
    cards = catalog.list_mine(tmp_path / "examples", state, install_dir=manager.install_dir)
    card = next(item for item in cards if item["id"] == "demo.base")
    assert (card["installed"], card["active"], card["enabled"], card["overallStatus"]) == (
        True, False, True, "enabled",
    )
    assert any(item["id"] == "demo.bundle" for item in cards)


@pytest.mark.asyncio
async def test_startup_turns_a_shadowed_failed_standalone_into_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.base",
            version="1.0.0",
            origin="hub",
            install_path=str(manager.install_dir / "demo.base" / "1.0.0"),
            active=False,
            enabled=True,
            domain="agentserver",
            status="failed",
            error="install store has no workswarm-theme 2.0.0",
        )
    )

    await containers.recover_containers(manager)

    record = store.get("demo.base", "1.0.0")
    assert record is not None
    assert (record.status, record.active, record.enabled, record.error) == (
        "standby", False, True, "",
    )
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").active is True


@pytest.mark.asyncio
async def test_disabling_a_bundle_promotes_the_same_version_standalone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": False})
    )

    assert response.ok
    record = store.get("demo.base", "1.0.0")
    assert record is not None and record.active is True and record.status == "active"
    assert store.active_instance("demo.base").kind == "standalone"
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is False
    assert manager.active_packages()[0].root == manager.install_dir / "demo.base" / "1.0.0"


@pytest.mark.asyncio
async def test_disabling_a_standalone_promotes_the_standby_bundle_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": False})
    )
    await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": True})
    )
    enabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.base", "enable": True})
    )
    assert enabled.payload["reports"][0]["status"] == "SUCCESS"
    assert store.active_instance("demo.base").kind == "standalone"
    assert _member(store, "demo.bundle", "1.0.0", "demo.base").status == "standby"
    state = await manager.query()
    cards = catalog.list_mine(tmp_path / "examples", state, install_dir=manager.install_dir)
    card = next(item for item in cards if item["id"] == "demo.base")
    assert card["enabled"] is True
    manifest = manager.install_dir / "demo.base" / "1.0.0" / "manifest.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["enable"] is True

    disabled = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.base", "enable": False})
    )

    assert disabled.ok
    assert store.get("demo.base", "1.0.0").status == "disabled"
    assert json.loads(manifest.read_text(encoding="utf-8"))["enable"] is False
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True and member.status == "active"
    assert store.active_instance("demo.base").kind == "bundle"
    assert manager.active_packages()[0].root == (
        bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.base"
    )


@pytest.mark.asyncio
async def test_disabling_a_bundle_promotes_a_gateway_standalone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.top", "gateway")
    await containers.install_sources(manager, store, [standalone], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.bundle", "enable": False})
    )

    assert response.ok
    record = store.get("demo.top", "1.0.0")
    assert record is not None and record.active is True and record.status == "pending"
    assert store.active_instance("demo.top").kind == "standalone"
    member = _member(store, "demo.bundle", "1.0.0", "demo.top")
    assert member is not None and member.active is False


@pytest.mark.asyncio
async def test_uninstalling_a_bundle_promotes_the_standalone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.bundle"})
    )

    assert response.ok
    removed = store.get_bundle("demo.bundle")
    assert removed is not None and removed.status == "uninstalling"
    record = store.get("demo.base", "1.0.0")
    assert record is not None and record.active is True and record.status == "active"
    assert store.active_instance("demo.base").kind == "standalone"
    assert manager.active_packages()[0].root == manager.install_dir / "demo.base" / "1.0.0"


@pytest.mark.asyncio
async def test_uninstalling_an_agentserver_only_bundle_removes_it_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [("demo.one", None)])
    await containers.install_sources(manager, store, [source], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.bundle"})
    )

    assert response.ok
    assert store.get_bundle("demo.bundle") is None
    assert store.bundle_members("demo.bundle") == []
    assert not bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").exists()


@pytest.mark.asyncio
async def test_uninstalling_a_standalone_copy_keeps_a_same_version_member_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")
    standalone_root = manager.install_dir / "demo.base" / "1.0.0"
    member_root = (
        bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.base"
    )
    assert standalone_root.is_dir()
    assert store.get("demo.base", "1.0.0").status == "standby"
    assert store.active_instance("demo.base").kind == "bundle"

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(
            ReqMethod.EXTENSIONS_V2_UNINSTALL,
            {"package_id": "demo.base", "version": "1.0.0"},
        )
    )

    assert response.ok
    assert not standalone_root.exists()
    assert member_root.is_dir()
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True and member.status == "active"
    assert store.active_instance("demo.base").kind == "bundle"
    assert manager.active_packages()[0].root == member_root
    assert store.get("demo.base", "1.0.0") is None


@pytest.mark.asyncio
async def test_set_enabled_with_version_targets_that_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")
    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")
    await containers.install_sources(manager, store, [first], origin="user")
    assert store.active_bundle("demo.bundle").version == "1.0.0"

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    disabled = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "demo.bundle", "enable": False, "version": "1.0.0"},
        )
    )
    assert disabled.ok
    assert store.get_bundle("demo.bundle", "1.0.0").active is False
    assert store.get_bundle("demo.bundle", "1.0.1").active is False

    enabled = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "demo.bundle", "enable": True, "version": "1.0.0"},
        )
    )

    assert enabled.ok
    assert store.active_bundle("demo.bundle").version == "1.0.0"
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True
    assert [record.version for record in manager.active_packages()] == ["1.0.0"]

    missing = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "demo.bundle", "enable": True, "version": "9.9.9"},
        )
    )
    assert not missing.ok
    assert missing.payload["code"] == "PACKAGE_NOT_FOUND"


@pytest.mark.asyncio
async def test_reimporting_an_installed_bundle_version_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    archive = archive_package(_build_bundle_version(tmp_path / "bundle", "1.0.0"))

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    first = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive)]})
    )
    again = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_INSTALL, {"paths": [str(archive)]})
    )

    assert first.ok
    assert again.ok
    failed = again.payload["reports"][0]
    assert failed["status"] == "FAILED"
    assert failed["error"]["code"] == StatusCode.EXTENSION_PACKAGE_EXISTS.name
    assert "already installed" in failed["error"]["message"]
    assert manager.active_packages()[0].version == "1.0.0"


@pytest.mark.asyncio
async def test_restart_show_follows_the_loaded_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")
    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")
    await containers.install_sources(manager, store, [first], origin="user")

    restarted = ExtensionManager(manager.install_dir, report_path=tmp_path / "report-restart.yaml")
    await restarted.init(make_bus())
    containers.register_active_managed_roots(restarted)
    await restarted.load_installed()
    state = await restarted.query()

    entry = catalog.find_entry(
        "demo.bundle",
        tmp_path / "examples",
        state,
        install_dir=restarted.install_dir,
        accepted_roots=restarted.accepted_roots("demo.bundle"),
    )
    detail = catalog.project_detail(entry, state, install_dir=restarted.install_dir)

    assert entry.version == "1.0.0"
    assert detail["version"] == "1.0.0"
    assert detail["installedVersion"] == "1.0.0"
    assert detail["overallStatus"] != "disabled"


@pytest.mark.asyncio
async def test_uninstalling_every_standalone_version_keeps_the_member_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")
    older = _write_member(tmp_path / "standalone-old", "demo.base", "agentserver", version="0.9.0")
    older_root = manager.install_dir / "demo.base" / "0.9.0"
    older_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(older, older_root)

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.base"})
    )

    assert response.ok
    assert not (manager.install_dir / "demo.base").exists()
    member_root = (
        bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0") / "plugins" / "demo.base"
    )
    assert member_root.is_dir()
    assert member_root.resolve() in manager.accepted_roots("demo.base")
    assert store.active_instance("demo.base").kind == "bundle"
    assert manager.active_packages()[0].root == member_root


@pytest.mark.asyncio
async def test_file_preview_reads_the_requested_bundle_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    first = _build_bundle_version(tmp_path / "v1", "1.0.0")
    (first / "only_v1.py").write_text("VERSION = 1\n", encoding="utf-8")
    second = _build_bundle_version(tmp_path / "v2", "1.0.1")
    (second / "only_v2.py").write_text("VERSION = 2\n", encoding="utf-8")
    await containers.install_sources(manager, store, [first], origin="user")
    await containers.install_sources(manager, store, [second], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    older_tree = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": "demo.bundle", "version": "1.0.0"})
    )
    newer_tree = await adapter.handle(
        _request(ReqMethod.EXTENSIONS_V2_FILE_LIST, {"package_id": "demo.bundle", "version": "1.0.1"})
    )
    older_read = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_FILE_READ,
            {"package_id": "demo.bundle", "path": "only_v1.py", "version": "1.0.0"},
        )
    )
    wrong_read = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_FILE_READ,
            {"package_id": "demo.bundle", "path": "only_v1.py", "version": "1.0.1"},
        )
    )

    assert older_tree.ok and "only_v1.py" in json.dumps(older_tree.payload)
    assert newer_tree.ok and "only_v2.py" in json.dumps(newer_tree.payload)
    assert "only_v1.py" not in json.dumps(newer_tree.payload)
    assert older_read.ok and "VERSION = 1" in json.dumps(older_read.payload)
    assert not wrong_read.ok


@pytest.mark.asyncio
async def test_uninstalling_a_member_only_id_reports_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    await containers.install_sources(
        manager, store, [_build_bundle_version(tmp_path / "bundle", "1.0.0")], origin="user",
    )

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    response = await PackageManagementAdapter().handle(
        _request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.base"})
    )

    assert response.ok
    failed = response.payload["reports"][0]
    assert failed["status"] == "FAILED"
    assert failed["error"]["code"] == StatusCode.EXTENSION_PACKAGE_NOT_INSTALLED.name
    member = _member(store, "demo.bundle", "1.0.0", "demo.base")
    assert member is not None and member.active is True
    assert bundle_version_dir(manager.install_dir, "demo.bundle", "1.0.0").is_dir()


@pytest.mark.asyncio
async def test_versioned_enable_is_rejected_for_a_standalone_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    standalone = _write_member(tmp_path / "standalone", "demo.base", "agentserver")
    await containers.install_sources(manager, store, [standalone], origin="user")

    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter

    adapter = PackageManagementAdapter()
    enabled = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED,
            {"package_id": "demo.base", "enable": False, "version": "1.0.0"},
        )
    )
    reloaded = await adapter.handle(
        _request(
            ReqMethod.EXTENSIONS_V2_RELOAD,
            {"package_id": "demo.base", "version": "1.0.0"},
        )
    )

    assert not enabled.ok and enabled.payload["code"] == "INVALID_PARAMS"
    assert not reloaded.ok and reloaded.payload["code"] == "INVALID_PARAMS"
    assert store.get("demo.base", "1.0.0").active is True


def _webui_zip(
    tmp_path: Path, version: str = "1.0.0", *, with_entry: bool = True, enabled: bool = True,
    package_id: str = "demo.browser", dependency: str = "", script: str = "export function register() {}",
    brand: bool = False, login: bool = False,
) -> Path:
    from zipfile import ZipFile

    path = tmp_path / f"{package_id}-{version}.zip"
    manifest = {
        "schemaVersion": 1,
        "enable": enabled,
        "package_type": "extension",
        "package": {"id": package_id, "version": version, "domain": "webui"},
        "frontend": {"entry": "assets/index.js"},
    }
    if dependency:
        manifest["requires"] = {"packages": [{"id": dependency, "version": "==1.0.0"}]}
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        if with_entry:
            archive.writestr("assets/index.js", script)
    return path


def _loading_webui_provider(tmp_path: Path, manager: ExtensionManager, store: ExtensionInstallState) -> None:
    """A matching version was selected at startup, but its publication has not committed yet."""
    root = manager.install_dir / "demo.base" / "1.0.0"
    shutil.unpack_archive(_webui_zip(tmp_path, package_id="demo.base"), root)
    store.upsert(ExtensionInstallRecord(
        "demo.base", "1.0.0", "user", install_path=str(root), domain="webui", active=True, status="pending",
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "dependency", "outcome"),
    [(True, "", "enabled"), (True, "demo.base", "pending"), (False, "", "disabled")],
    ids=["ready", "waiting", "disabled"],
)
async def test_webui_import_copies_into_the_core_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool, dependency: str, outcome: str,
) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    target = manager.install_dir / "demo.browser" / "1.0.0"
    copies: list[tuple[Path, bool]] = []
    copy_into_store = PackageManager.copy_into_store

    def record_copy(package_store: PackageManager, source: Path, manifest: Manifest) -> Path:
        copied = copy_into_store(package_store, source, manifest)
        copies.append((copied, manifest.enable))
        return copied

    monkeypatch.setattr(PackageManager, "copy_into_store", record_copy)

    async def import_zip(path: Path) -> dict[str, Any]:
        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(path)}))
        assert response.ok, response
        return response.payload

    try:
        if dependency:
            _loading_webui_provider(tmp_path, manager, store)
        archive = _webui_zip(tmp_path, enabled=enabled, dependency=dependency)
        imported = await import_zip(archive)
        assert imported["bundle"]["overallStatus"] == outcome
        assert copies == [(target, enabled)]
        assert (target / "assets/index.js").read_text(encoding="utf-8") == "export function register() {}"
        assert json.loads((target / "manifest.json").read_text(encoding="utf-8"))["enable"] is enabled

        catalog = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"}))
        assert catalog.ok
        extension, = (item for item in catalog.payload["packages"] if item["id"] == "demo.browser")
        assert extension["installedVersion"] == "1.0.0"
        assert extension["installed"] and extension["active"] is (outcome == "enabled")
        record = store.get("demo.browser", "1.0.0")
        assert record.enabled is enabled
        assert record.status == ("active" if outcome == "enabled" else outcome)
        assert bool(published_package(publisher.publication, "demo.browser", "1.0.0")) is (outcome == "enabled")

        if dependency:
            reload_result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "demo.browser"}))
            assert not reload_result.ok and reload_result.payload["code"] == "EXTENSION_LOAD_FAILED"
            assert store.get("demo.browser") == record
            store.mark(dependency, status="active")
            await wait_for_state(lambda: store.get("demo.browser").active, "browser package to become active")
            assert store.get("demo.browser", "1.0.0").status == "active"
            assert published_package(publisher.publication, "demo.browser", "1.0.0")
            assert copies == [(target, True)]
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_detail_lists_only_managed_copies_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    manager = await _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: WebUIPackageManager(tmp_path / "workspace"))
    adapter = PackageManagementAdapter()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    package_id = "demo.browser"
    try:
        for version in ("1.0.0", "2.0.0"):
            archive = _webui_zip(tmp_path, version, package_id=package_id)
            response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
            assert response.ok
            assert response.payload["reports"][0]["status"] == "SUCCESS"

        async def show() -> dict[str, Any]:
            response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": package_id}))
            assert response.ok
            return response.payload["package"]

        detail = await show()
        assert detail["installedVersion"] == "2.0.0"
        assert detail["versions"] == ["1.0.0", "2.0.0"]

        # A failed copy on disk stays visible, so the selector can disable it.
        store.mark(package_id, version="1.0.0", status="failed", error="publish failed")
        detail = await show()
        assert detail["versions"] == ["1.0.0", "2.0.0"]
        assert {item["version"]: item["status"] for item in detail["versionStates"]} == {
            "1.0.0": "failed", "2.0.0": "active",
        }

        shutil.rmtree(manager.install_dir / package_id / "1.0.0")
        detail = await show()
        assert detail["versions"] == ["2.0.0"]
        assert detail["versionStates"] == [{"version": "2.0.0", "status": "active", "error": ""}]
        assert store.get(package_id, "1.0.0") is not None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_reimport_checks_the_installed_assets_before_reusing_a_disabled_version(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()

    async def import_script(script):
        archive = _webui_zip(tmp_path, enabled=False, script=script)
        return await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))

    original = "export function register() { /* first */ }"
    assert (await import_script(original)).ok
    failed = await import_script("export function register() { /* second */ }")
    assert not failed.ok and failed.payload["code"] == "EXTENSION_PACKAGE_EXISTS"
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert not store.get("demo.browser").enabled
    assert not (publisher.publication / "current.json").exists()

    assert (await import_script(original)).ok
    assert store.get("demo.browser").active
    from jiuwenswarm.channels.web.webui_startup import published_resource, read_webui_startup

    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(manager.install_dir))
    index = read_webui_startup(publisher.publication.parent)["indexUrl"]
    url = index.removesuffix("index.json") + "packages/demo.browser/1.0.0/assets/index.js"
    assert published_resource(publisher.publication.parent, url) == (original.encode(), "text/javascript")
    assert not (publisher.publication.parent / url.lstrip("/")).exists()
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["published", "incompatible", "commit-failed"])
async def test_webui_background_publication_notifies_registered_connections_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package
    from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
    from jiuwenswarm.extensions_v2.webui.transport import RenderTransport

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    deliveries = []

    class Push:
        async def send_push(self, message: dict[str, Any]) -> bool:
            deliveries.append((
                message["metadata"]["ws_id"], message["session_id"], message["payload"],
                store.get("demo.child", "1.0.0").status,
                bool(published_package(publisher.publication, "demo.child", "1.0.0")),
                containers._WEBUI_LIFECYCLE.locked(),
            ))
            return True

    runtime = WebUIRuntime(bus=make_bus(), transport=RenderTransport(push=Push()))
    runtime.remember_ready_client("first", "")
    runtime.remember_ready_client("first", "chat-1")
    runtime.remember_ready_client("second", "chat-2")
    runtime.remember_ready_client("closed", "")
    await runtime.drop_connection("closed")
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    adapter = PackageManagementAdapter()
    activate = ExtensionInstallState.activate_with_updates

    def commit(state: ExtensionInstallState, record: ExtensionInstallRecord, related_updates) -> None:
        if outcome == "commit-failed" and record.package_id == "demo.child":
            raise OSError("cannot commit the WebUI package activation")
        activate(state, record, related_updates)

    monkeypatch.setattr(ExtensionInstallState, "activate_with_updates", commit)
    try:
        _loading_webui_provider(tmp_path, manager, store)
        child = _webui_zip(tmp_path, package_id="demo.child", dependency="demo.base")
        imported = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(child)}))
        assert imported.ok and imported.payload["bundle"]["overallStatus"] == "pending"
        assert not deliveries
        assert not published_package(publisher.publication, "demo.child", "1.0.0")
        if outcome == "incompatible":
            dependency = _webui_zip(tmp_path, version="2.0.0", package_id="demo.base")
            imported = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(dependency)}))
            assert imported.ok and imported.payload["bundle"]["overallStatus"] == "enabled"
            # The provider was published immediately. The incompatible child
            # must never be in its release or trigger another notification.
            assert published_package(publisher.publication, "demo.base", "2.0.0")
            provider_notices = [
                (cid, session, payload, active, locked) for cid, session, payload, _, active, locked in deliveries
            ]
            assert provider_notices == [
                (connection_id, "", {"event_type": "webui.publication.changed"}, False, False)
                for connection_id in ("first", "second")
            ]
            deliveries.clear()
        else:
            store.mark("demo.base", status="active")
        await wait_for_state(
            lambda: len(deliveries) == 2 or store.get("demo.child").status == "failed",
            "publication notification or failure",
        )

        if outcome == "published":
            assert deliveries == [
                (connection_id, "", {"event_type": "webui.publication.changed"}, "active", True, False)
                for connection_id in ("first", "second")
            ]
        else:
            assert not deliveries
            assert store.get("demo.child", "1.0.0").status == "failed"
            assert not published_package(publisher.publication, "demo.child", "1.0.0")
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "uninstall"])
async def test_webui_missing_dependency_survives_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str,
) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    try:
        child = _webui_zip(tmp_path, package_id="demo.child", dependency="demo.base")
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(child)}))
        assert result.ok and result.payload["pending_conflict"]
        assert store.get("demo.child") is None
        issue, = await manager.conflict_snapshot()
        assert issue["domain"] == "webui"
        assert issue["options"] == ["demo.child"]
        assert "demo.base" in issue["message"]
        await manager.shutdown()
        manager = await _manager(tmp_path, monkeypatch)
        await manager.load_installed()
        assert await manager.conflict_snapshot() == [issue]
        await manager.resolve_conflict(issue["id"], "demo.child", action=action)
        assert await manager.conflict_snapshot() == []
        base = _webui_zip(tmp_path, package_id="demo.base")
        assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(base)}))).ok
        assert not published_package(publisher.publication, "demo.child", "1.0.0")
        if action == "disable":
            assert store.get("demo.child").status == "disabled"
            response = await adapter.handle(_request(
                ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.child", "enable": True},
            ))
            assert response.ok
            assert published_package(publisher.publication, "demo.child", "1.0.0")
        else:
            operation, = result.payload["pending_packages"]
            assert operation["operation_id"] in manager.cancelled_conflict_operations()
            assert store.get("demo.child") is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cold_start_finishes_the_pending_install_once_its_dependency_is_on_disk(tmp_path, monkeypatch):
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    history = SystemPluginRecovery(manager.install_dir, manager.report_path.parent)
    child = _webui_zip(tmp_path, package_id="demo.child", dependency="demo.base")

    try:
        _loading_webui_provider(tmp_path, manager, store)
        pending, = await containers.install_sources(manager, store, [child], origin="user")
        assert pending.overall_status == "pending"
        await containers.cancel_retries()
        store.mark("demo.base", status="active")
        assert store.get("demo.child").status == "pending"

        for _ in range(2):
            await manager.shutdown()
            manager = await _manager(tmp_path, monkeypatch)
            await manager.load_installed()
            assert published_package(publisher.publication, "demo.child", "1.0.0")
            assert store.get("demo.child").status == "active"
            child_actions = [entry["action"] for entry in history.records() if entry["package_ids"] == ["demo.child"]]
            assert child_actions == ["install"]
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_management_actions_record_restorable_enabled_states(tmp_path, monkeypatch):
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery
    from jiuwenswarm.extensions_v2.assembly import _activate_installed
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    install_dir = tmp_path / "extension_pkgs"
    report_path = tmp_path / "extension" / "report.yaml"
    recovery = SystemPluginRecovery(install_dir, report_path.parent)
    recovery.begin_session("webui-session")
    publisher = WebUIPackageManager(tmp_path)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: install_dir)
    adapter = PackageManagementAdapter()
    package_id = "demo.browser"

    async def boot():
        manager = ExtensionManager(install_dir, report_path=report_path)
        await manager.init(make_bus())
        monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
        await _activate_installed(manager, install_dir=install_dir, report_path=report_path)
        return manager

    manager = await boot()
    try:
        source = _webui_zip(tmp_path)
        assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(source)}))).ok
        for enabled in (False, True):
            assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
                "package_id": package_id, "enable": enabled,
            }))).ok
        history = recovery.records()
        assert [entry["action"] for entry in history][:3] == ["enable", "disable", "install"]
        for snapshot, enabled in ((history[1], False), (history[0], True)):
            recovery.restore(snapshot["id"])
            await manager.shutdown()
            manager = await boot()
            assert ExtensionInstallState.for_install_dir(install_dir).get(package_id).enabled == enabled
            assert bool(published_package(publisher.publication, package_id, "1.0.0")) == enabled
        assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": package_id}))).ok
        assert recovery.records()[0]["action"] == "uninstall"
        assert recovery.records()[0]["package_ids"] == [package_id]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_standalone_uses_v2_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from agent_gateway.channel_manager.web import extension_package_handlers
    from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
    from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.9")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(WebSocketGatewayPushTransport, "send_push", push)

    handlers = {}

    async def send_request(envelope):
        return await adapter.handle(e2a_to_agent_request(envelope))

    channel = SimpleNamespace(
        channel_id="web", send_response=AsyncMock(), broadcast_event=AsyncMock(),
        register_method=lambda method, handler: handlers.setdefault(method, handler),
    )
    extension_package_handlers.register_extension_package_handlers(
        channel, lambda: SimpleNamespace(send_request=send_request),
    )

    async def handle(method, **params):
        await handlers[method.value]("socket", method.value, params, None)
        response = channel.send_response.await_args.kwargs
        assert response["ok"], response
        return response["payload"]

    imported = await handle(ReqMethod.EXTENSIONS_V2_IMPORT, path=str(_webui_zip(tmp_path)))
    assert imported["installed_packages"][0]["package_id"] == "demo.browser"
    assert imported["installed_packages"][0]["domain"] == "webui"
    assert imported["reports"][0]["current_generation"] is None
    assert imported["ui_notified"] is False
    push.assert_not_awaited()
    channel.broadcast_event.assert_not_awaited()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    original = store.get("demo.browser")
    assert original.domain == "webui" and original.active
    assert Path(original.install_path) == manager.install_dir / "demo.browser" / "1.0.0"
    assert not (publisher.publication.parent / "webui_pkgs").exists()
    assert not manager.active_packages()
    published = published_package(publisher.publication, "demo.browser", "1.0.0")
    assert published
    from jiuwenswarm.channels.web.webui_startup import published_resource, read_webui_startup
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(manager.install_dir))
    startup = read_webui_startup(tmp_path / "workspace")
    asset = startup["indexUrl"].removesuffix("index.json") + "packages/demo.browser/1.0.0/assets/index.js"
    assert published_resource(tmp_path / "workspace", asset) == (b"export function register() {}", "text/javascript")
    detail = await handle(ReqMethod.EXTENSIONS_V2_SHOW, package_id="demo.browser")
    assert detail["package"]["active"]
    catalog = await handle(ReqMethod.EXTENSIONS_V2_CATALOG, scope="mine", source="local")
    assert [package["id"] for package in catalog["packages"]] == ["demo.browser"]
    state = (await handle(ReqMethod.EXTENSIONS_V2_QUERY, package_id="demo.browser"))["state"]
    assert state["packages"][0]["active_version"] == "1.0.0"

    await handle(ReqMethod.EXTENSIONS_V2_SET_ENABLED, package_id="demo.browser", enable=False)
    disabled = store.get("demo.browser")
    assert not disabled.active and not disabled.enabled and disabled.status == "disabled"
    assert not published_package(publisher.publication, "demo.browser", "1.0.0")
    with patch.object(publisher, "publish_prepared") as publish:
        result = await handle(ReqMethod.EXTENSIONS_V2_RELOAD, package_id="demo.browser")
        publish.assert_not_called()
    assert result["reports"][0]["operation"] == "reload"
    assert result["reports"][0]["status"] == "SUCCESS"
    assert store.get("demo.browser") == disabled
    assert published_resource(tmp_path / "workspace", asset) is None
    await handle(ReqMethod.EXTENSIONS_V2_SET_ENABLED, package_id="demo.browser", enable=True)
    before = published_package(publisher.publication, "demo.browser", "1.0.0")["activation"]
    await handle(ReqMethod.EXTENSIONS_V2_RELOAD, package_id="demo.browser")
    assert published_package(publisher.publication, "demo.browser", "1.0.0")["activation"] != before

    await handle(ReqMethod.EXTENSIONS_V2_INSTALL, paths=[str(_webui_zip(tmp_path, "2.0.0"))])
    assert store.get("demo.browser").version == "2.0.0"
    detail = await handle(ReqMethod.EXTENSIONS_V2_SHOW, package_id="demo.browser")
    assert detail["package"]["versions"] == ["1.0.0", "2.0.0"]
    assert published_package(publisher.publication, "demo.browser", "2.0.0")
    push.assert_not_awaited()
    await handle(ReqMethod.EXTENSIONS_V2_UNINSTALL, package_id="demo.browser", version="1.0.0")
    assert published_package(publisher.publication, "demo.browser", "2.0.0")
    assert not Path(original.install_path).exists()
    assert (manager.install_dir / "demo.browser" / "2.0.0" / "manifest.json").is_file()
    push.assert_not_awaited()
    await handle(ReqMethod.EXTENSIONS_V2_UNINSTALL, package_id="demo.browser")
    push.assert_not_awaited()
    assert not (manager.install_dir / "demo.browser").exists()
    assert store.get("demo.browser") is None
    assert not published_package(publisher.publication, "demo.browser", "2.0.0")


@pytest.mark.asyncio
async def test_webui_query_returns_the_selected_versions_requirements(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    for package_id, version, dependency in (
        ("demo.other", "1.0.0", ""),
        ("demo.base", "1.0.0", "demo.other"),
        ("demo.child", "1.0.0", "demo.base"),
        ("demo.child", "2.0.0", "demo.other"),
    ):
        archive = _webui_zip(tmp_path, version, package_id=package_id, dependency=dependency)
        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
        assert response.ok and response.payload["reports"][0]["status"] == "SUCCESS"

    target = {"package_id": "demo.child"}
    query = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, target))
    assert query.payload["state"]["packages"][0]["requires"] == {"demo.other": "==1.0.0"}
    switch = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_INSTALL, {
        "package_ids": ["demo.child"], "version": "1.0.0",
    }))
    assert switch.ok and switch.payload["reports"][0]["status"] == "SUCCESS"
    query = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))
    packages = {item["package_id"]: item for item in query.payload["state"]["packages"]}
    assert packages["demo.child"]["active_version"] == "1.0.0"
    assert packages["demo.child"]["requires"] == {"demo.base": "==1.0.0"}
    assert packages["demo.other"]["requires"] == {}
    assert packages["demo.other"]["reason"] is None
    assert {(item["package_id"], item["version"]) for item in query.payload["state"]["installed_packages"]} == {
        ("demo.base", "1.0.0"), ("demo.child", "1.0.0"), ("demo.child", "2.0.0"), ("demo.other", "1.0.0"),
    }

    failed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
        "package_id": "demo.base", "enable": False,
    }))
    assert not failed.ok
    assert failed.payload["state"]["packages"][0]["requires"] == {"demo.other": "==1.0.0"}
    assert failed.payload["state"]["package_ids"] == ["demo.base"]
    (manager.install_dir / "demo.child" / "1.0.0" / "manifest.json").unlink()
    query = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))
    packages = {item["package_id"]: item for item in query.payload["state"]["packages"]}
    assert "manifest.json" in packages["demo.child"]["reason"]["message"]
    assert packages["demo.child"]["requires"] is None
    assert packages["demo.base"]["reason"] is None
    assert packages["demo.base"]["requires"] == {"demo.other": "==1.0.0"}
    assert query.payload["state"]["package_ids"] == ["demo.base", "demo.child", "demo.other"]
    reloaded = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_RELOAD, target))
    assert not reloaded.ok
    state = reloaded.payload["state"]
    assert state["packages"][0]["requires"] is None
    assert "manifest.json" in state["packages"][0]["reason"]["message"]
    assert state["package_ids"] == ["demo.child"]
    assert {item["version"]: item["domain"] for item in state["installed_packages"]} == {
        "1.0.0": None, "2.0.0": "webui",
    }
    await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_query_keeps_an_agentserver_row_that_shares_the_unreadable_package_id(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.manifest_io import DOMAIN_AGENT_SERVER, DOMAIN_WEBUI

    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    try:
        source = write_package(tmp_path / "agent", "demo.shared", "0.9.0")
        await manager.install([source])
        imported = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(_webui_zip(tmp_path, package_id="demo.shared"))},
        ))
        assert imported.ok, imported.payload
        (manager.install_dir / "demo.shared" / "1.0.0" / "manifest.json").unlink()
        query = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {}))
        assert [(item["package_id"], item["domain"], item["active_version"], item["requires"])
                for item in query.payload["state"]["packages"]] == [
            ("demo.shared", DOMAIN_AGENT_SERVER, "0.9.0", {}),
            ("demo.shared", DOMAIN_WEBUI, "1.0.0", None),
        ]
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_reload_preserves_a_pending_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()

    async def install(package_id: str, version: str, dependency: str = "") -> None:
        archive = _webui_zip(tmp_path, version, package_id=package_id, dependency=dependency)
        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
        assert response.ok, response

    try:
        await install("demo.child", "1.0.0")
        _loading_webui_provider(tmp_path, manager, store)
        await install("demo.child", "2.0.0", "demo.base")
        pending = store.get("demo.child", "2.0.0")
        assert pending.enabled and pending.status == "pending"
        before = published_package(publisher.publication, "demo.child", "1.0.0")["activation"]

        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "demo.child"}))
        assert response.ok, response
        assert published_package(publisher.publication, "demo.child", "1.0.0")["activation"] != before
        assert store.get("demo.child", "2.0.0") == pending

        store.mark("demo.base", status="active")
        await wait_for_state(lambda: store.get("demo.child", "2.0.0").active, "pending upgrade to publish")
        assert published_package(publisher.publication, "demo.child", "2.0.0")
        assert not published_package(publisher.publication, "demo.child", "1.0.0")
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_disable_prevents_pending_upgrades_from_enabling_the_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions_v2.assembly import _activate_installed
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()

    async def install(package_id: str, version: str, dependency: str = "") -> None:
        archive = _webui_zip(tmp_path, version, package_id=package_id, dependency=dependency)
        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
        assert response.ok, response

    async def set_enabled(enable: bool) -> None:
        response = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.child", "enable": enable},
        ))
        assert response.ok, response
        assert response.payload["reports"][0]["status"] == "SUCCESS"

    try:
        await install("demo.child", "1.0.0")
        _loading_webui_provider(tmp_path, manager, store)
        for version in ("3.0.0", "2.0.0"):
            await install("demo.child", version, "demo.base")

        await set_enabled(True)
        assert all(store.get("demo.child", version).status == "pending" for version in ("3.0.0", "2.0.0"))
        assert store.get("demo.child").version == "1.0.0"
        assert published_package(publisher.publication, "demo.child", "1.0.0")
        await set_enabled(False)
        assert not any(
            record.active or record.enabled for record in store.packages() if record.package_id == "demo.child"
        )
        assert all(published_package(publisher.publication, "demo.child", version) is None
                   for version in ("1.0.0", "2.0.0", "3.0.0"))
        # The same provider must wake a live consumer without re-enabling either disabled upgrade.
        await install("demo.live", "1.0.0", "demo.base")
        assert store.get("demo.live").status == "pending"
        store.mark("demo.base", status="active")
        await wait_for_state(lambda: store.get("demo.live").active, "the waiting consumer to publish")
        copies = [store.get("demo.child", version) for version in ("1.0.0", "2.0.0", "3.0.0")]
        for record in copies:
            assert record.status == "disabled"
            assert not record.enabled and not record.active
            assert Path(record.install_path).is_dir()
            assert published_package(publisher.publication, "demo.child", record.version) is None

        await manager.shutdown()
        manager = await _manager(tmp_path, monkeypatch)
        await _activate_installed(manager, install_dir=manager.install_dir, report_path=manager.report_path)
        assert published_package(publisher.publication, "demo.live", "1.0.0")
        for record in copies:
            assert store.get("demo.child", record.version) == record
            assert published_package(publisher.publication, "demo.child", record.version) is None

        assert store.last_active_version("demo.child") == "1.0.0"
        await set_enabled(True)
        for version in ("1.0.0", "2.0.0", "3.0.0"):
            expected = version == "2.0.0"
            record = store.get("demo.child", version)
            assert (record.active, record.enabled) == (expected, expected)
            assert bool(published_package(publisher.publication, "demo.child", version)) == expected
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_reload_republishes_transitive_dependents_without_changing_versions(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    package_ids = ("demo.base", "demo.child", "demo.leaf", "demo.independent")
    for package_id, dependency in zip(package_ids, ("", "demo.base", "demo.child", "")):
        archive = _webui_zip(tmp_path, package_id=package_id, dependency=dependency)
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
        assert result.ok, result

    def activations():
        return {
            package_id: published_package(publisher.publication, package_id, "1.0.0")["activation"]
            for package_id in package_ids
        }

    before = activations()
    current = publisher.publication / "current.json"
    original = current.read_bytes()
    result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_RELOAD, {"package_id": "demo.base"}))
    assert result.ok, result
    after = activations()
    assert {package_id for package_id in package_ids if before[package_id] != after[package_id]} == set(package_ids[:3])
    assert current.read_bytes() != original
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["enable", "disable", "reload", "uninstall"])
@pytest.mark.parametrize("commit_fails", [False, True])
async def test_webui_management_isolates_corrupt_packages_and_their_dependents(
    tmp_path, monkeypatch, operation, commit_fails,
):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.10")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()

    async def install(package_id, *, dependency="", enabled=True):
        path = _webui_zip(tmp_path, package_id=package_id, dependency=dependency, enabled=enabled)
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(path)}))
        assert result.ok, result.payload

    try:
        await install("demo.broken")
        await install("demo.dependent", dependency="demo.broken")
        await install("demo.leaf", dependency="demo.dependent")
        await install("demo.optional", dependency="demo.leaf", enabled=False)
        await install("demo.healthy", enabled=operation != "enable")
        broken = store.get("demo.broken")
        root = Path(broken.install_path)
        (root / "manifest.json").write_text("{}", encoding="utf-8")

        # Explicitly publishing a dependent while its active dependency is
        # damaged must fail and leave the committed release untouched.
        before = (publisher.publication / "current.json").read_bytes()
        dependent = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.optional", "enable": True},
        ))
        assert not dependent.ok
        assert dependent.payload["code"] == "EXTENSION_DEPENDENCY_NOT_MET"
        assert "demo.leaf" in dependent.payload["error"]
        assert (publisher.publication / "current.json").read_bytes() == before
        assert not store.get("demo.optional").active
        assert store.get("demo.broken").active

        method, extra = {
            "enable": (ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"enable": True}),
            "disable": (ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"enable": False}),
            "reload": (ReqMethod.EXTENSIONS_V2_RELOAD, {}),
            "uninstall": (ReqMethod.EXTENSIONS_V2_UNINSTALL, {}),
        }[operation]
        if commit_fails:
            healthy_before = store.get("demo.healthy")

            def fail_write(state, document):
                packages = {row["package_id"]: row for row in document["packages"]}
                assert packages["demo.broken"]["status"] == "failed"
                healthy = packages.get("demo.healthy")
                if operation == "uninstall":
                    assert healthy is None
                else:
                    assert healthy["active"] == (operation in {"enable", "reload"})
                raise OSError("simulated package state commit failure")

            with monkeypatch.context() as transaction:
                transaction.setattr(InstallState, "_replace", fail_write)
                result = await adapter.handle(_request(method, {"package_id": "demo.healthy", **extra}))
            assert not result.ok
            assert "simulated package state commit failure" in result.payload["error"]
            assert (publisher.publication / "current.json").read_bytes() == before
            assert store.get("demo.broken") == broken
            assert store.get("demo.healthy") == healthy_before
            assert Path(healthy_before.install_path).is_dir()
            assert store.get("demo.dependent").active
            return

        result = await adapter.handle(_request(method, {"package_id": "demo.healthy", **extra}))
        assert result.ok, result.payload
        assert [item["package_id"] for item in result.payload["reports"]] == ["demo.healthy"]
        expected_active = operation in {"enable", "reload"}
        assert bool(published_package(publisher.publication, "demo.healthy", "1.0.0")) == expected_active
        healthy = store.get("demo.healthy")
        if operation == "uninstall":
            assert healthy is None
        else:
            assert healthy.active == expected_active

        for package_id, dependency in (
            ("demo.broken", "package_type"),
            ("demo.dependent", "demo.broken"),
            ("demo.leaf", "demo.dependent"),
        ):
            record = store.get(package_id)
            assert record.status == "failed" and record.enabled and not record.active
            assert dependency in record.error
            assert Path(record.install_path).is_dir()
            assert not published_package(publisher.publication, package_id, "1.0.0")

        queried = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "demo.broken"}))
        assert queried.ok and queried.payload["state"]["packages"][0]["status"] == "failed"
        disabled = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.broken", "enable": False},
        ))
        assert disabled.ok
        assert not store.get("demo.broken").enabled
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_disabled_manifest_uses_existing_enable_action(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.9")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    archive = _webui_zip(tmp_path, enabled=False)
    installed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
    assert installed.ok
    record = ExtensionInstallState.for_install_dir(manager.install_dir).get("demo.browser")
    assert not record.enabled and not record.active and Path(record.install_path).is_dir()
    assert not (publisher.publication / "current.json").exists()
    enabled = await adapter.handle(_request(
        ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.browser", "enable": True},
    ))
    assert enabled.ok
    assert published_package(publisher.publication, "demo.browser", "1.0.0")


@pytest.mark.asyncio
async def test_webui_failed_publish_keeps_previous_v2_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    from unittest.mock import AsyncMock

    from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

    push = AsyncMock(return_value=True)
    monkeypatch.setattr(WebSocketGatewayPushTransport, "send_push", push)
    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace", host_version="0.2.9")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    good = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(_webui_zip(tmp_path))}))
    assert good.ok, good
    current = publisher.publication / "current.json"
    before = current.read_bytes()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)

    bad = _webui_zip(tmp_path, "2.0.0", with_entry=False)
    result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(bad)}))
    assert not result.ok
    assert not (manager.install_dir / "demo.browser" / "2.0.0").exists()

    def fail(*args, **kwargs):
        raise OSError("simulated publication failure")

    monkeypatch.setattr(publisher, "_write_current", fail)
    result = await adapter.handle(_request(
        ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(_webui_zip(tmp_path, "3.0.0"))},
    ))
    assert not result.ok
    assert current.read_bytes() == before
    assert store.get("demo.browser").version == "1.0.0"
    assert store.get("demo.browser", "3.0.0") is None
    assert not (manager.install_dir / "demo.browser" / "3.0.0").exists()
    push.assert_not_awaited()


@pytest.mark.asyncio
async def test_webui_cold_start_uses_install_snapshot_and_persisted_choices(tmp_path, monkeypatch):
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    state = ExtensionInstallState.for_install_dir(manager.install_dir)

    def unpack(source, version):
        with ZipFile(source) as archive:
            archive.extractall(manager.install_dir / "demo.browser" / version)

    older = _webui_zip(tmp_path, "1.0.0")
    latest = _webui_zip(tmp_path, "2.0.0")
    unpack(older, "1.0.0")
    assert (await manager.load_installed())[0].status == "SUCCESS"
    assert published_package(publisher.publication, "demo.browser", "1.0.0")
    assert not manager.active_packages()
    # Neither ZIPs in the workspace nor a second scan in the same process enter the V2 snapshot.
    unpack(latest, "2.0.0")
    assert await manager.load_installed() == []
    assert state.get("demo.browser", "2.0.0") is None
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    await manager.load_installed()
    assert state.get("demo.browser").version == "1.0.0"
    assert not state.get("demo.browser", "2.0.0").active
    assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(latest)}))).ok
    assert state.get("demo.browser").version == "2.0.0"
    older = state.get("demo.browser", "1.0.0")
    assert (older.active, older.enabled, older.status) == (False, False, "disabled")
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    await manager.load_installed()
    assert state.get("demo.browser").version == "2.0.0"
    assert published_package(publisher.publication, "demo.browser", "2.0.0")
    assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
        "package_id": "demo.browser", "enable": False,
    }))).ok
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    await manager.load_installed()
    assert all(not record.active and not record.enabled for record in state.packages())
    assert not published_package(publisher.publication, "demo.browser", "1.0.0")
    assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {
        "package_id": "demo.browser",
    }))).ok
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    assert await manager.load_installed() == []
    assert not state.packages()
    assert not published_package(publisher.publication, "demo.browser", "1.0.0")
    await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_publication_resumes_after_backend_startup_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    _write_member(
        manager.install_dir / "demo.backend" / "1.0.0", "demo.backend", "agentserver",
        requires=[("demo.missing", ">=1.0.0")],
    )
    with ZipFile(_webui_zip(tmp_path)) as archive:
        archive.extractall(manager.install_dir / "demo.browser" / "1.0.0")
    try:
        assert await manager.load_installed() == []
        issue, = await manager.conflict_snapshot()
        assert issue["options"] == ["demo.backend"]
        assert not (publisher.publication / "current.json").exists()
        await manager.resolve_conflict(issue["id"], "demo.backend")
        assert not manager.startup_pending
        assert published_package(publisher.publication, "demo.browser", "1.0.0")
        assert not manager.active_packages()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_mixed_conflict_replay_notifies_webui_after_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    runtime = AsyncMock()
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: runtime)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    backend = _write_member(
        tmp_path / "backend", "demo.backend", "agentserver", requires=[("demo.missing", ">=1.0.0")],
    )
    try:
        outcomes = await containers.install_sources(manager, store, [backend, _webui_zip(tmp_path)], origin="user")
        assert len(outcomes) == 2 and all(outcome.conflict_pending for outcome in outcomes)
        assert store.get("demo.browser") is None
        runtime.notify_publication_changed.assert_not_awaited()
        issue, = await manager.conflict_snapshot()
        await manager.resolve_conflict(issue["id"], "demo.backend")
        assert published_package(publisher.publication, "demo.browser", "1.0.0")
        runtime.notify_publication_changed.assert_awaited_once_with()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_cold_failure_retains_existing_release_and_backend_startup(tmp_path, monkeypatch):
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    _write_member(manager.install_dir / "sample.backend" / "1.0.0", "sample.backend", "agentserver")
    with ZipFile(_webui_zip(tmp_path)) as archive:
        archive.extractall(manager.install_dir / "demo.browser" / "1.0.0")
    assert all(report.status == "SUCCESS" for report in await manager.load_installed())
    assert manager.active_packages()[0].package_id == "sample.backend"
    current = publisher.publication / "current.json"
    before = current.read_bytes()

    bad_root = manager.install_dir / "demo.failed" / "1.0.0"
    with ZipFile(_webui_zip(tmp_path, with_entry=False)) as archive:
        archive.extractall(bad_root)
    manifest_file = bad_root / "manifest.json"
    document = json.loads(manifest_file.read_bytes())
    document["package"]["id"] = "demo.failed"
    manifest_file.write_text(json.dumps(document), encoding="utf-8")
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    reports = await manager.load_installed()
    assert any(report.package_id == "demo.failed" and report.status == "FAILED" for report in reports)
    assert manager.active_packages()[0].package_id == "sample.backend"
    assert store.get("demo.failed").status == "failed" and not store.get("demo.failed").active
    assert current.read_bytes() == before
    assert published_package(publisher.publication, "demo.browser", "1.0.0")
    await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_cold_start_publishes_the_successful_dependency_set_once(tmp_path, monkeypatch):
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    roots = (
        ("demo.base", "", True),
        ("demo.child", "demo.base", True),
        ("demo.bad", "", False),
        ("demo.blocked", "demo.bad", True),
        ("demo.transitive", "demo.blocked", True),
        ("demo.independent", "", True),
    )
    for package_id, dependency, with_entry in roots:
        archive = _webui_zip(tmp_path, package_id=package_id, dependency=dependency, with_entry=with_entry)
        with ZipFile(archive) as source:
            source.extractall(manager.install_dir / package_id / "1.0.0")

    reports = {report.package_id: report.status for report in await manager.load_installed()}
    assert reports == {
        "demo.base": "SUCCESS", "demo.child": "SUCCESS", "demo.independent": "SUCCESS",
        "demo.bad": "FAILED", "demo.blocked": "FAILED", "demo.transitive": "FAILED",
    }
    releases = list((publisher.publication / "releases").iterdir())
    assert len(releases) == 1
    index = json.loads((releases[0] / "index.json").read_bytes())
    assert {package["id"] for package in index["packages"]} == {"demo.base", "demo.child", "demo.independent"}
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    assert {record.package_id for record in store.packages() if record.active} == {
        "demo.base", "demo.child", "demo.independent",
    }
    assert {record.package_id for record in store.packages() if record.status == "failed"} == {
        "demo.bad", "demo.blocked", "demo.transitive",
    }
    await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_cold_start_rolls_back_publication_when_state_commit_fails(tmp_path, monkeypatch):
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    with ZipFile(_webui_zip(tmp_path)) as source:
        source.extractall(manager.install_dir / "demo.browser" / "1.0.0")
    assert (await manager.load_installed())[0].status == "SUCCESS"
    current = publisher.publication / "current.json"
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    original = current.read_bytes(), store.packages()
    await manager.shutdown()

    manager = await _manager(tmp_path, monkeypatch)
    with ZipFile(_webui_zip(tmp_path, package_id="demo.added")) as source:
        source.extractall(manager.install_dir / "demo.added" / "1.0.0")

    def fail(self, records):
        assert {record.package_id for record in records if record.active} == {"demo.browser", "demo.added"}
        assert current.read_bytes() != original[0]
        raise OSError("simulated install state write failure")

    monkeypatch.setattr(ExtensionInstallState, "upsert_many", fail)
    reports = await manager.load_installed()
    assert {report.package_id: report.status for report in reports} == {"demo.browser": "FAILED", "demo.added": "FAILED"}
    assert (current.read_bytes(), store.packages()) == original
    await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error", "retired"),
    [
        ("failed", "dependency not met", ("failed", "dependency not met")),
        ("standby", "", ("disabled", "")),
    ],
    ids=["failed", "standby"],
)
async def test_webui_cold_start_retires_a_shadowed_version_with_a_consistent_state(
    tmp_path, monkeypatch, status, error, retired,
):
    from zipfile import ZipFile

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    roots = {version: manager.install_dir / "demo.browser" / version for version in ("1.0.0", "2.0.0")}
    for version, root in roots.items():
        with ZipFile(_webui_zip(tmp_path, version)) as source:
            source.extractall(root)
    # The newer version is the active one; the older copy is still enabled but no longer selected.
    store.upsert_many((
        ExtensionInstallRecord(
            package_id="demo.browser", version="1.0.0", origin="user", install_path=str(roots["1.0.0"]),
            active=False, enabled=True, domain="webui", status=status, error=error,
        ),
        ExtensionInstallRecord(
            package_id="demo.browser", version="2.0.0", origin="user", install_path=str(roots["2.0.0"]),
            active=True, enabled=True, domain="webui", status="active",
        ),
    ))

    assert [report.status for report in await manager.load_installed()] == ["SUCCESS"]

    older = store.get("demo.browser", "1.0.0")
    assert (older.active, older.enabled, older.status, older.error) == (False, False, *retired)
    assert published_package(publisher.publication, "demo.browser", "2.0.0")
    assert not published_package(publisher.publication, "demo.browser", "1.0.0")
    await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_uninstall_restores_every_copy_when_the_state_commit_fails(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    copies = manager.install_dir / "demo.browser"
    try:
        for version in ("1.0.0", "2.0.0"):
            imported = await adapter.handle(_request(
                ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(_webui_zip(tmp_path, version))},
            ))
            assert imported.ok, imported
        current = (publisher.publication / "current.json").read_bytes()
        versions = {"1.0.0", "2.0.0"}

        def fail(self, package_id, version, related_updates):
            raise OSError("simulated install state write failure")

        rename = Path.rename
        unrestored: list[tuple[Path, Path]] = []

        def fail_first_restore(self: Path, target: Path) -> Path:
            if self.name.startswith(".removing-") and not unrestored:
                unrestored.append((self, target))
                raise OSError("simulated restore failure")
            return rename(self, target)

        monkeypatch.setattr(ExtensionInstallState, "remove_with_updates", fail)
        monkeypatch.setattr(Path, "rename", fail_first_restore)
        with pytest.raises(ExtensionFailure) as error:
            await containers.apply_webui_action(manager, store, "demo.browser", "uninstall", "")
        assert "simulated install state write failure" in error.value.message
        staged, original = unrestored[0]
        assert staged.is_dir() and not original.exists()
        restored, = versions - {original.name}
        assert (copies / restored / "manifest.json").is_file()
        assert {record.version for record in store.packages()} == versions
        assert (publisher.publication / "current.json").read_bytes() == current
        assert published_package(publisher.publication, "demo.browser", "2.0.0")
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_webui_uninstall_reports_a_staged_copy_it_could_not_remove(tmp_path, monkeypatch, caplog):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager, published_package

    manager = await _manager(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path / "workspace")
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    adapter = PackageManagementAdapter()
    imported = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(_webui_zip(tmp_path))}))
    assert imported.ok, imported
    try:
        def fail(path):
            raise OSError("simulated cleanup failure")

        with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
            patch.setattr(shutil, "rmtree", fail)
            uninstalled = await adapter.handle(_request(
                ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": "demo.browser"},
            ))
        assert uninstalled.ok, uninstalled
        staged, = [item for item in (manager.install_dir / "demo.browser").iterdir() if item.name.startswith(".removing-")]
        assert (staged / "manifest.json").is_file()
        assert not ExtensionInstallState.for_install_dir(manager.install_dir).packages()
        assert not published_package(publisher.publication, "demo.browser", "1.0.0")
        assert any(
            staged.name in record.getMessage() and "simulated cleanup failure" in record.getMessage()
            for record in caplog.records
        )
    finally:
        await manager.shutdown()


def _publication_workspace(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace = tmp_path / "workspace"
    publisher = WebUIPackageManager(workspace)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    return workspace, publisher


def _unpacked_webui(root: Path, archive: Path) -> Path:
    from zipfile import ZipFile

    with ZipFile(archive) as source:
        source.extractall(root)
    return root


def _release_packages(workspace: Path, startup: dict) -> list:
    return json.loads((workspace / startup["indexUrl"].lstrip("/")).read_text())["packages"]


@pytest.mark.asyncio
async def test_cold_start_publishes_an_empty_store_once(tmp_path, monkeypatch):
    from jiuwenswarm.channels.web.webui_startup import read_webui_startup
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace, publisher = _publication_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    assert not await manager.load_installed()
    startup = read_webui_startup(workspace)
    assert "brand" not in startup and "requiredEntry" not in startup
    assert _release_packages(workspace, startup) == []
    before = (publisher.publication / "current.json").read_bytes()
    await manager.shutdown()

    # The same conditions yield the same descriptor: the real publication runs again and writes nothing.
    original_publish, original_write = WebUIPackageManager.publish_prepared, WebUIPackageManager._write_current
    published, writes = [], []

    def counted_publish(self, prepared, *, commit, installed=(), reactivate=None):
        changed = original_publish(self, prepared, commit=commit, installed=installed, reactivate=reactivate)
        published.append(changed)
        return changed

    def counted_write(self, descriptor):
        writes.append(descriptor)
        return original_write(self, descriptor)

    monkeypatch.setattr(WebUIPackageManager, "publish_prepared", counted_publish)
    monkeypatch.setattr(WebUIPackageManager, "_write_current", counted_write)
    manager = await _manager(tmp_path, monkeypatch)
    assert not await manager.load_installed()
    # One unchanged release: a skipped or repeated publication fails one of these.
    assert published == [False] and writes == []
    assert (publisher.publication / "current.json").read_bytes() == before
    await manager.shutdown()


def _prepare_workspace(tmp_path, monkeypatch, *, exclude=frozenset()):
    from jiuwenswarm.common import extension_config, paths
    from jiuwenswarm.extensions_v2.installation import _prepare_once

    install = tmp_path / "store"
    shipped = tmp_path / "shipped"
    shipped.mkdir(exist_ok=True)
    monkeypatch.setattr(extension_config, "get_builtin_package_dirs", lambda: (shipped, None))
    monkeypatch.setattr(extension_config, "builtin_exclusions", lambda: exclude)
    monkeypatch.setattr(paths, "get_builtin_extension_pkgs_dir", lambda: tmp_path / "builtin_extension_pkgs")
    state = ExtensionInstallState.for_install_dir(install)
    return _prepare_once(install, tmp_path / "report.yaml", state.shared, "test")


def test_builtin_bundle_exclusion_and_member_conflicts_are_package_wide(tmp_path, monkeypatch):
    from agent_gateway.common.extension_packages import builtin_ids

    shipped = tmp_path / "shipped"
    _build_bundle(shipped / "bundle")
    write_package(shipped, "demo.base", "3.0.0")
    conflict = _prepare_workspace(tmp_path, monkeypatch, exclude={"demo.top"})
    assert not conflict["builtins"]
    assert builtin_ids(conflict) == {"demo.bundle", "demo.base", "demo.top"}
    excluded = _prepare_workspace(tmp_path, monkeypatch, exclude={"demo.bundle"})
    assert not excluded["builtin_conflicts"]
    assert builtin_ids(excluded) == {"demo.base"}


@pytest.mark.asyncio
async def test_reserved_id_does_not_abort_an_independent_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_package(tmp_path / "shipped", "demo.login")
    archive = archive_package(write_package(tmp_path / "user", "demo.login"))
    valid = write_package(tmp_path / "user", "demo.notes")
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        await manager.load_installed()
        reports = {report.package_id: report for report in await manager.install([valid, archive])}
        assert reports["demo.login"].status == "FAILED"
        assert reports["demo.login"].error.status is StatusCode.EXTENSION_DUPLICATE_PACKAGE_ID
        assert reports["demo.notes"].status == "SUCCESS"
        assert not (manager.install_dir / "demo.login").exists()
        assert {item.package_id for item in manager.active_packages()} == {"demo.login", "demo.notes"}
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_invalid_builtin_version_is_a_dependency_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_package(tmp_path / "shipped", "demo.base")
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    dependent = write_package(tmp_path / "user", "demo.child", requires=[("demo.base", ">=1.0.0")])

    def corrupt_version(data: dict) -> None:
        data["builtins"][0]["version"] = "broken"

    try:
        store.shared.update(corrupt_version)
        with pytest.raises(ExtensionFailure) as error:
            await containers.install_sources(manager, store, [dependent], origin="user", resume=True)
        assert error.value.status is StatusCode.EXTENSION_DEPENDENCY_NOT_MET
        assert not (manager.install_dir / "demo.child").exists()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_hidden_builtin_owns_the_runtime_when_an_old_user_copy_collides(tmp_path, monkeypatch):
    package_id = "demo.login"
    source = write_package(tmp_path / "shipped", package_id, enable=False)
    archive = archive_package(source).replace(tmp_path / "user-upload.zip")
    user = tmp_path / "store" / package_id / "1.0.0"
    shutil.copytree(source, user)
    other = _write_member(user.parent / "2.0.0", package_id, "agentserver", version="2.0.0")
    data = _prepare_workspace(tmp_path, monkeypatch)
    builtin = Path(data["builtins"][0]["install_path"])
    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    try:
        await manager.load_installed()
        assert [item.root for item in manager.active_packages()] == [builtin]
        assert not (await manager.query()).active
        assert not (await manager.query(package_id)).installed
        result = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))
        assert not result.ok
        assert not (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
            "package_id": package_id, "enable": False,
        }))).ok
        removed = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {
            "package_id": package_id, "version": "2.0.0",
        }))
        assert removed.ok and not other.exists()
        assert (user / "manifest.json").is_file()
        assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": package_id}))).ok
        assert not user.parent.exists() and builtin.is_dir()
        assert [item.root for item in manager.active_packages()] == [builtin]
        assert not (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_UNINSTALL, {"package_id": package_id}))).ok
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_new_import_is_on_and_switches_never_change_manifest(tmp_path, monkeypatch):
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    adapter = PackageManagementAdapter()
    source = write_package(tmp_path / "source", "demo.notes", enable=False)
    archive = archive_package(source)
    installed = manager.install_dir / "demo.notes" / "1.0.0" / "manifest.json"
    try:
        await manager.load_installed()
        assert (await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_IMPORT, {"path": str(archive)}))).ok
        assert store.get("demo.notes").enabled
        for enabled in (False, True, False):
            response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SET_ENABLED, {
                "package_id": "demo.notes", "enable": enabled,
            }))
            assert response.ok
            assert bool(manager.active_packages()) == enabled
            assert store.get("demo.notes").enabled == enabled
            assert installed.read_bytes() == (source / "manifest.json").read_bytes()
    finally:
        await manager.shutdown()
    data = _prepare_workspace(tmp_path, monkeypatch)
    assert not data["packages"][0]["enabled"]
    assert data["last_active_version"]["demo.notes"] == "1.0.0"
    assert not store.path.with_name("system_plugin_last_active.json").exists()


def _add_splash(root: Path) -> None:
    path = root / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["ui"] = {"apiVersion": 1, "items": [{
        "id": "intro", "type": "web.slot.contribution", "slot": "application.splash",
        "scope": "application", "renderer": {"kind": "webui-tree"},
    }]}
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_webui_splash_hint_ignores_copies_added_after_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.channels.web import webui_startup

    install = tmp_path / "store"
    monkeypatch.setattr(webui_startup, "resolve_install_dir", lambda *_: install)
    _prepare_workspace(tmp_path, monkeypatch)
    root = _unpacked_webui(install / "demo.browser" / "1.0.0", _webui_zip(tmp_path))
    _add_splash(root)
    assert webui_startup.webui_splash_candidates(tmp_path) is False
    _prepare_workspace(tmp_path, monkeypatch)
    assert webui_startup.webui_splash_candidates(tmp_path) is True


def _prepared_webui_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, ExtensionInstallState]:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    workspace, _ = _publication_workspace(tmp_path, monkeypatch)
    _prepare_workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(webui_loading, "resolve_install_dir", lambda: install)
    monkeypatch.setattr(webui_loading, "resolve_extension_data_dir", lambda: tmp_path / "extension")
    monkeypatch.setattr(webui_startup, "resolve_install_dir", lambda *_: install)
    return workspace, ExtensionInstallState.for_install_dir(install)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "splash_version", "expect_splash"),
    [(True, "1.0.0", True), (True, "2.0.0", False), (False, "2.0.0", False)],
    ids=["enabled-by-user", "standby-has-splash", "selected-disabled"],
)
async def test_webui_hint_and_publication_follow_last_selected_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool, splash_version: str, expect_splash: bool,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    for version in ("1.0.0", "2.0.0"):
        archive = _webui_zip(tmp_path, version, enabled=version == "2.0.0")
        root = _unpacked_webui(install / "demo.browser" / version, archive)
        if version == splash_version:
            _add_splash(root)

    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    # A Web restart can reuse the installation while no copy is active.
    preferred = store.get("demo.browser", "1.0.0")
    assert preferred is not None
    store.activate(preferred)
    store.mark(
        "demo.browser", version="1.0.0", active=False, enabled=enabled, status="failed" if enabled else "disabled",
    )
    store.mark("demo.browser", version="2.0.0", active=False, enabled=True, status="standby")
    hint = webui_startup.webui_splash_candidates(workspace)
    await webui_loading.publish_webui_packages(store.shared.read())
    packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
    assert [item["version"] for item in packages] == (["1.0.0"] if enabled else [])
    assert hint is expect_splash
    assert webui_startup.webui_splash_candidates(workspace) is expect_splash


@pytest.mark.asyncio
@pytest.mark.parametrize("web_first", [True, False], ids=["web-first", "agentserver-first"])
@pytest.mark.parametrize("action", ["enable-dependency", "disable", "incompatible"])
async def test_prepared_webui_recovers_waiting_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, web_first: bool, action: str,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.assembly import _activate_installed

    install = tmp_path / "store"
    for version in ("1.0.0", "2.0.0"):
        archive = _webui_zip(tmp_path, version, package_id="demo.base")
        _unpacked_webui(install / "demo.base" / version, archive)
    _unpacked_webui(install / "demo.browser" / "1.0.0", _webui_zip(tmp_path, dependency="demo.base"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    store.mark("demo.base", version="2.0.0", enabled=False, active=False, status="disabled")
    store.mark("demo.base", version="1.0.0", enabled=True, active=False, status="standby")
    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    notices = []

    async def notified(package_ids, *, domain):
        notices.append((list(package_ids), domain))

    monkeypatch.setattr(containers, "notify_ui", notified)
    try:
        if web_first:
            await webui_loading.publish_webui_packages(store.shared.read())
        await _activate_installed(manager, install_dir=install, report_path=manager.report_path)
        if not web_first:
            await webui_loading.publish_webui_packages(store.shared.read())
        pending = store.get("demo.browser")
        assert pending.enabled and not pending.active and pending.status == "pending"
        assert not _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        query = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "demo.browser"}))
        item, = query.payload["state"]["packages"]
        assert item["status"] == "pending" and item["active_version"] is None
        mine = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"}))
        assert not next(row for row in mine.payload["packages"] if row["id"] == "demo.browser")["active"]
        # A disabled dependency now requires a user decision, even after a restart.
        assert "single:demo.browser@1.0.0" not in containers._RETRY_TASKS
        issue, = await manager.conflict_snapshot()
        assert issue["options"] == ["demo.browser"]
        await manager.resolve_conflict(issue["id"], "demo.browser", action="disable")
        assert not store.get("demo.browser").enabled

        # Retry only after explicit enable with a selected provider still loading.
        store.mark("demo.base", version="1.0.0", enabled=True, active=True, status="pending")
        response = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.browser", "enable": True},
        ))
        assert response.ok and not response.payload.get("pending_conflict")
        retry = containers._RETRY_TASKS["single:demo.browser@1.0.0"]
        if action == "disable":
            response = await adapter.handle(_request(
                ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": "demo.browser", "enable": False},
            ))
            assert response.ok
        notices.clear()
        version = "2.0.0" if action == "incompatible" else "1.0.0"
        store.activate(store.get("demo.base", version))
        await asyncio.wait_for(retry, timeout=5)
        expected = {"enable-dependency": "active", "disable": "disabled", "incompatible": "failed"}[action]
        record = store.get("demo.browser")
        assert record.status == expected and record.active is (expected == "active")
        packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        assert any(item["id"] == "demo.browser" for item in packages) is (expected == "active")
        assert notices == ([(["demo.browser"], "webui")] if expected == "active" else [])
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_prepared_webui_retry_respects_disable_during_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.assembly import _activate_installed

    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    await webui_loading.publish_webui_packages(store.shared.read())
    manager = await _manager(tmp_path, monkeypatch)
    publisher = containers._webui_publisher()
    publish = publisher.publish_prepared
    disabled = []

    def disable_before_commit(packages, *, commit, installed, reactivate=None):
        if "demo.browser" in packages and not disabled:
            store.mark("demo.browser", active=False, enabled=False, status="disabled")
            disabled.append(webui_startup.read_webui_startup(workspace))
        return publish(packages, commit=commit, installed=installed, reactivate=reactivate)

    monkeypatch.setattr(publisher, "publish_prepared", disable_before_commit)
    try:
        await _activate_installed(manager, install_dir=manager.install_dir, report_path=manager.report_path)
        _loading_webui_provider(tmp_path, manager, store)
        child = _webui_zip(tmp_path, dependency="demo.base")
        pending, = await containers.install_sources(manager, store, [child], origin="user")
        assert pending.overall_status == "pending"
        retry = containers._RETRY_TASKS["single:demo.browser@1.0.0"]
        store.mark("demo.base", status="active")
        await containers.apply_webui_action(manager, store, "demo.base", "reload", "1.0.0")
        await asyncio.wait_for(retry, timeout=5)
        assert disabled == [webui_startup.read_webui_startup(workspace)]
        assert [row["id"] for row in _release_packages(workspace, disabled[0])] == ["demo.base"]
        assert store.get("demo.browser").status == "disabled"
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_prepared_webui_retry_waits_for_web_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.assembly import _activate_installed

    root = tmp_path / "store" / "demo.browser" / "1.0.0"
    _unpacked_webui(root, _webui_zip(tmp_path, dependency="demo.base"))
    base = tmp_path / "store" / "demo.base" / "1.0.0"
    _unpacked_webui(base, _webui_zip(tmp_path, package_id="demo.base"))
    other = tmp_path / "store" / "demo.other" / "1.0.0"
    _unpacked_webui(other, _webui_zip(tmp_path, package_id="demo.other"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def reject_other(data: dict) -> None:
        next(row for row in data["packages"] if row["package_id"] == "demo.other")["enabled"] = "false"

    store.shared.update(reject_other)
    monkeypatch.setattr(containers, "_retry_timeout", lambda: 0.1)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        await _activate_installed(manager, install_dir=manager.install_dir, report_path=manager.report_path)
        retry = containers._RETRY_TASKS["single:demo.browser@1.0.0"]
        # Let the first retry tick run before Python Web has checked the package.
        await asyncio.sleep(0.65)
        assert not retry.done() and not (workspace / "webui/current.json").exists()
        adapter = PackageManagementAdapter()
        response = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": "demo.browser"}))
        row, = response.payload["state"]["packages"]
        assert row["status"] == "pending" and row["active_version"] is None
        mine = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_CATALOG, {"scope": "mine"}))
        card = next(row for row in mine.payload["packages"] if row["id"] == "demo.browser")
        assert not card["active"]
        await webui_loading.publish_webui_packages(store.shared.read())
        await asyncio.wait_for(retry, timeout=5)
        published = store.get("demo.browser")
        assert published.active and published.status == "active"
        other_row = next(row for row in store.shared.read()["packages"] if row["package_id"] == "demo.other")
        assert other_row["enabled"] == "false" and not other_row["active"]
        # Create a separate online wait. Seed the invalid switch before the retry writes back.
        store.mark("demo.base", active=True, status="pending")
        child = _webui_zip(tmp_path, package_id="demo.waiting", dependency="demo.base")
        await containers.install_sources(manager, store, [child], origin="user", timeout=0.1)
        store.shared.update(reject_other)
        await asyncio.wait_for(containers._RETRY_TASKS["single:demo.waiting@1.0.0"], timeout=5)
        failed = store.get("demo.waiting")
        assert not failed.active and failed.status == "failed" and failed.error == "dependency timeout"
        other_row = next(row for row in store.shared.read()["packages"] if row["package_id"] == "demo.other")
        assert other_row["enabled"] == "false" and not other_row["active"]
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("remembered", [True, False], ids=["last-selected", "highest-version"])
async def test_prepared_webui_query_uses_selected_copy_even_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remembered: bool,
) -> None:
    from jiuwenswarm.extensions_v2 import webui_loading

    selected = "1.0.0" if remembered else "2.0.0"
    for version in ("1.0.0", "2.0.0"):
        archive = _webui_zip(tmp_path, version, dependency="demo.base" if version == selected else "")
        _unpacked_webui(tmp_path / "store" / "demo.browser" / version, archive)
    _, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def configure(data: dict) -> None:
        data["last_active_version"] = {"demo.browser": selected} if remembered else {}
        for row in data["packages"]:
            off = row["version"] == selected
            row.update(active=False, enabled=not off, status="disabled" if off else "standby")

    await webui_loading.publish_webui_packages(store.shared.update(configure))
    manager = await _manager(tmp_path, monkeypatch)
    try:
        for params in ({}, {"package_id": "demo.browser"}):
            response = await PackageManagementAdapter().handle(_request(ReqMethod.EXTENSIONS_V2_QUERY, params))
            assert response.ok, response
            item, = response.payload["state"]["packages"]
            assert item["status"] == "disabled" and item["active_version"] is None
            assert item["requires"] == {"demo.base": "==1.0.0"}
            assert len(response.payload["state"]["installed_packages"]) == 2
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_prepared_webui_keeps_waiting_upgrade_across_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.assembly import _activate_installed

    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        for version, dependency in (("1.0.0", ""), ("2.0.0", "demo.base")):
            if dependency:
                _loading_webui_provider(tmp_path, manager, store)
            archive = _webui_zip(tmp_path, version, dependency=dependency)
            await containers.install_sources(manager, store, [archive], origin="user")
        await containers.cancel_retries()
        await manager.shutdown()
        await webui_loading.publish_webui_packages(_prepare_workspace(tmp_path, monkeypatch))
        manager = await _manager(tmp_path, monkeypatch)
        await _activate_installed(manager, install_dir=manager.install_dir, report_path=manager.report_path)
        assert store.get("demo.browser", "2.0.0").status == "pending"
        initial = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        assert {item["id"]: item["version"] for item in initial} == {"demo.base": "1.0.0", "demo.browser": "1.0.0"}
        assert store.get("demo.browser", "1.0.0").active
        # The registry owns the upgrade after restart. No second retry may compete with it.
        assert "single:demo.browser@2.0.0" not in containers._RETRY_TASKS
        await wait_for_state(lambda: store.get("demo.browser", "2.0.0").active, "pending WebUI upgrade", timeout=5)
        packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        assert [(item["id"], item["version"]) for item in packages] == [("demo.base", "1.0.0"), ("demo.browser", "2.0.0")]
        assert not store.get("demo.browser", "1.0.0").active
    finally:
        await containers.cancel_retries()
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "corrupt", "domain", "reserved-id", "switch"])
async def test_webui_startup_rejection_clears_pending_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    package_id = "demo.browser"
    if failure == "domain":
        _write_member(install / package_id / "1.0.0", package_id, "agentserver")
    elif failure == "reserved-id":
        write_package(tmp_path / "shipped", "demo.reserved")
    root = _unpacked_webui(install / package_id / "2.0.0", _webui_zip(tmp_path, "2.0.0"))
    _unpacked_webui(install / "demo.ok" / "1.0.0", _webui_zip(tmp_path, package_id="demo.ok"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    initial = store.get(package_id, "2.0.0")
    assert initial and initial.active and initial.status == "pending"
    if failure == "missing":
        (root / "manifest.json").unlink()
    elif failure == "corrupt":
        (root / "manifest.json").write_text("{", encoding="utf-8")
    elif failure == "reserved-id":
        builtin, = store.shared.read()["builtins"]
        assert (builtin["package_id"], builtin["domain"]) == ("demo.reserved", "agentserver")
        path = root / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["package"]["id"] = builtin["package_id"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
    elif failure == "switch":
        def corrupt_switch(data: dict) -> None:
            next(row for row in data["packages"] if row["package_id"] == package_id)["enabled"] = "false"

        store.shared.update(corrupt_switch)

    await webui_loading.publish_webui_packages(store.shared.read())
    packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
    assert [item["id"] for item in packages] == ["demo.ok"]
    rejected = store.get(package_id, "2.0.0")
    assert rejected and not rejected.active and rejected.status == "failed" and rejected.error
    if failure != "switch":
        assert rejected.enabled
    manager = await _manager(tmp_path, monkeypatch)
    try:
        response = await PackageManagementAdapter().handle(_request(
            ReqMethod.EXTENSIONS_V2_QUERY, {"package_id": package_id},
        ))
        assert response.ok
        item, = response.payload["state"]["packages"]
        assert item["status"] == "failed" and item["active_version"] is None and item["pending"] is None
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["active", "enabled"])
@pytest.mark.parametrize("domain", ["webui", "agentserver"])
async def test_webui_startup_isolates_missing_flags_across_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, domain: str, field: str,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    package_id = "demo.browser"
    root = install / package_id / "1.0.0"
    if domain == "webui":
        _add_splash(_unpacked_webui(root, _webui_zip(tmp_path)))
        _unpacked_webui(install / package_id / "2.0.0", _webui_zip(tmp_path, "2.0.0"))
    else:
        _write_member(root, package_id, domain)
    _unpacked_webui(install / "demo.ok" / "1.0.0", _webui_zip(tmp_path, package_id="demo.ok"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def remove_flag(data: dict) -> None:
        data["last_active_version"][package_id] = "1.0.0"
        for row in data["packages"]:
            if row["package_id"] != package_id:
                continue
            if row["version"] == "1.0.0":
                row.update(enabled=True, active=True, status="pending")
                del row[field]
            else:
                row.update(enabled=True, active=False, status="standby")

    def preferred(data: dict) -> dict:
        return next(row for row in data["packages"] if row["package_id"] == package_id and row["version"] == "1.0.0")

    before = preferred(store.shared.update(remove_flag))
    expected = {"demo.ok": "1.0.0"}
    if domain == "webui" and field == "active":
        expected[package_id] = "1.0.0"
    assert webui_startup.webui_splash_candidates(workspace) is (package_id in expected)
    for _ in range(2):
        await webui_loading.publish_webui_packages(store.shared.read())
        packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        assert {item["id"]: item["version"] for item in packages} == expected
        assert webui_startup.webui_splash_candidates(workspace) is (package_id in expected)
        after = preferred(store.shared.read())
        if domain != "webui":
            assert after == before
        elif field == "enabled":
            assert "enabled" not in after and not after["active"] and after["status"] == "failed"
        else:
            assert after["active"] and after["status"] == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("preference", ["missing-switch", "pending-upgrade", "disabled"])
async def test_webui_startup_does_not_promote_the_wrong_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preference: str,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store" / "demo.browser"
    _add_splash(_unpacked_webui(install / "1.0.0", _webui_zip(tmp_path)))
    _unpacked_webui(install / "2.0.0", _webui_zip(tmp_path, "2.0.0"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def configure(data: dict) -> None:
        older, newer = sorted(data["packages"], key=lambda row: row["version"])
        older.update(active=False, enabled=True, status="standby")
        if preference == "missing-switch":
            data["last_active_version"].clear()
            del newer["enabled"]
        elif preference == "pending-upgrade":
            data["last_active_version"]["demo.browser"] = "1.0.0"
            older.update(active=True, status="active")
            newer.update(active=False, enabled=True, status="pending")
        else:
            newer.update(enabled=False, status="disabled")
            del newer["active"]

    store.shared.update(configure)
    show_older = preference == "pending-upgrade"
    assert webui_startup.webui_splash_candidates(workspace) is show_older
    await webui_loading.publish_webui_packages(store.shared.read())
    packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
    assert [item["version"] for item in packages] == (["1.0.0"] if show_older else [])
    newer = store.get("demo.browser", "2.0.0")
    expected = {"missing-switch": "failed", "pending-upgrade": "pending", "disabled": "disabled"}
    assert newer and not newer.active and newer.status == expected[preference]


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["false", 1, 0, None])
async def test_rejected_webui_switch_cannot_enable_the_next_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str | int | None,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    _add_splash(_unpacked_webui(install / "demo.browser" / "1.0.0", _webui_zip(tmp_path)))
    _unpacked_webui(install / "demo.ok" / "1.0.0", _webui_zip(tmp_path, package_id="demo.ok"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def corrupt(data: dict) -> None:
        row = next(item for item in data["packages"] if item["package_id"] == "demo.browser")
        row.update(active=True, status="active", enabled=switch)

    store.shared.update(corrupt)
    assert webui_startup.webui_splash_candidates(workspace) is False
    for _ in range(2):
        await webui_loading.publish_webui_packages(store.shared.read())
        packages = _release_packages(workspace, webui_startup.read_webui_startup(workspace))
        assert [item["id"] for item in packages] == ["demo.ok"]
        rejected = next(row for row in store.shared.read()["packages"] if row["package_id"] == "demo.browser")
        assert not rejected["active"] and rejected["status"] == "failed"
        assert type(rejected["enabled"]) is type(switch) and rejected["enabled"] == switch


@pytest.mark.asyncio
async def test_webui_without_a_version_preference_selects_before_applying_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading

    install = tmp_path / "store"
    _add_splash(_unpacked_webui(install / "demo.browser" / "1.0.0", _webui_zip(tmp_path)))
    _unpacked_webui(install / "demo.browser" / "2.0.0", _webui_zip(tmp_path, "2.0.0"))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)

    def clear_choice(data: dict) -> None:
        data["last_active_version"].clear()
        for row in data["packages"]:
            older = row["version"] == "1.0.0"
            row.update(active=False, enabled=older, status="pending" if older else "disabled")

    store.shared.update(clear_choice)
    assert webui_startup.webui_splash_candidates(workspace) is False
    await webui_loading.publish_webui_packages(store.shared.read())
    assert _release_packages(workspace, webui_startup.read_webui_startup(workspace)) == []
    assert store.get("demo.browser", "1.0.0").status == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["switch", "disable"])
@pytest.mark.parametrize("stage", ["selected", "publishing"])
async def test_webui_startup_keeps_a_newer_management_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, operation: str,
) -> None:
    from agent_gateway.common.extension_packages import PreparedPackages
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    install = tmp_path / "store"
    for version in ("1.0.0", "2.0.0"):
        _unpacked_webui(install / "demo.browser" / version, _webui_zip(tmp_path, version))
    workspace, store = _prepared_webui_workspace(tmp_path, monkeypatch)
    old = store.get("demo.browser", "1.0.0")
    new = store.get("demo.browser", "2.0.0")
    assert old and new
    store.activate(old)
    await webui_loading.publish_webui_packages(store.shared.read())
    publisher = WebUIPackageManager(workspace)
    committed = []

    def manage() -> None:
        if committed:
            return
        if operation == "switch":
            publisher.publish_managed(
                {"demo.browser": Path(new.install_path)}, commit=lambda: store.activate(new),
            )
        else:
            publisher.publish_managed({}, commit=lambda: store.mark(
                "demo.browser", active=False, enabled=False, status="disabled",
            ))
        committed.append(webui_startup.read_webui_startup(workspace))

    if stage == "selected":
        enabled = PreparedPackages.enabled

        def switch_before_read(policy, root, manifest):
            manage()
            return enabled(policy, root, manifest)

        monkeypatch.setattr(PreparedPackages, "enabled", switch_before_read)
    else:
        startup_publisher = containers._webui_publisher()
        publish = startup_publisher.publish_prepared

        def switch_before_publish(packages, *, commit, installed):
            manage()
            return publish(packages, commit=commit, installed=installed)

        monkeypatch.setattr(startup_publisher, "publish_prepared", switch_before_publish)

    await webui_loading.publish_webui_packages(store.shared.read())
    assert committed == [webui_startup.read_webui_startup(workspace)]
    expected = ["2.0.0"] if operation == "switch" else []
    assert [item["version"] for item in _release_packages(workspace, committed[0])] == expected
    assert [item.version for item in store.packages() if item.active] == expected
    assert [item.version for item in store.packages() if item.enabled] == expected
    assert store.get("demo.browser", "1.0.0").status == "disabled"


@pytest.mark.asyncio
@pytest.mark.parametrize("as_directory", [True, False], ids=["source", "zip"])
async def test_python_web_can_publish_a_builtin_without_either_backend(tmp_path, monkeypatch, as_directory):
    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.extensions_v2 import webui_loading
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    shipped = tmp_path / "shipped"
    shipped.mkdir()
    archive = _webui_zip(shipped, enabled=False)
    if as_directory:
        shutil.unpack_archive(archive, shipped / "login")
        archive.unlink()
    data = _prepare_workspace(tmp_path, monkeypatch)
    publisher = WebUIPackageManager(tmp_path)
    install = tmp_path / "store"
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    monkeypatch.setattr(webui_loading, "resolve_install_dir", lambda: install)
    monkeypatch.setattr(webui_loading, "resolve_extension_data_dir", lambda: tmp_path / "extension")
    monkeypatch.setattr(webui_startup, "resolve_install_dir", lambda: install)
    await webui_loading.publish_webui_packages(data)
    index = webui_startup.read_webui_startup(tmp_path)["indexUrl"]
    url = index.removesuffix("index.json") + "packages/demo.browser/1.0.0/assets/index.js"
    assert webui_startup.published_resource(tmp_path, url) == (b"export function register() {}", "text/javascript")
    assert not ExtensionInstallState.for_install_dir(install).packages()
    asset = Path(data["builtins"][0]["install_path"]) / "assets" / "index.js"
    asset.write_text("changed")
    assert webui_startup.published_resource(tmp_path, url) is None


@pytest.mark.asyncio
async def test_migrated_disable_preserves_old_version_and_explicit_install_can_select_another(tmp_path, monkeypatch):
    package_id = "demo.versions"
    install = tmp_path / "store"
    state = ExtensionInstallState.for_install_dir(install)
    state.path.parent.mkdir(parents=True, exist_ok=True)
    state.path.with_name("system_plugin_last_active.json").write_text(json.dumps({package_id: "1.0.0"}))
    for version in ("1.0.0", "2.0.0"):
        source = write_package(tmp_path / "source", package_id, version, enable=False)
        shutil.copytree(source, install / package_id / version)
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    adapter = PackageManagementAdapter()
    try:
        await manager.load_installed()
        assert not manager.active_packages()
        for method, params, version in (
            (ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": package_id, "enable": True}, "1.0.0"),
            (ReqMethod.EXTENSIONS_V2_INSTALL, {"package_ids": [package_id], "version": "2.0.0"}, "2.0.0"),
        ):
            response = await adapter.handle(_request(method, params))
            assert response.ok, response.payload
            assert [item.version for item in manager.active_packages()] == [version]
            assert state.last_active_version(package_id) == version
            assert json.loads((install / package_id / version / "manifest.json").read_text())["enable"] is False
    finally:
        await manager.shutdown()
    data = _prepare_workspace(tmp_path, monkeypatch)
    assert [row["version"] for row in data["packages"] if row["active"]] == ["2.0.0"]


@pytest.mark.asyncio
async def test_prepared_bundle_toggle_keeps_member_files_and_choices(tmp_path, monkeypatch):
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [("demo.a", None), ("demo.b", None)])
    try:
        await manager.load_installed()
        await containers.install_sources(manager, store, [archive_package(source)], origin="user")
        root = manager.install_dir / "demo.bundle" / "1.0.0"
        original = {file: file.read_bytes() for file in root.rglob("manifest.json")}
        assert len(original) == 3
        for enabled in (False, True):
            bundle = store.get_bundle("demo.bundle")
            await containers.apply_container_action(manager, store, bundle, "set_enabled", enable=enabled)
            assert bool(manager.active_packages()) == enabled
            assert all(item.enabled for item in store.get_bundle("demo.bundle").member_records)
            assert all(path.read_bytes() == before for path, before in original.items())
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_load_failure_retries_enabled_copy_after_restart(tmp_path, monkeypatch):
    source = write_package(tmp_path / "source", "demo.retry", enable=False, module_source='raise ValueError("broken")')
    root = tmp_path / "store" / "demo.retry" / "1.0.0"
    shutil.copytree(source, root)
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    state = ExtensionInstallState.for_install_dir(manager.install_dir)
    try:
        await manager.load_installed()
        assert state.get("demo.retry").enabled and state.get("demo.retry").status == "failed"
    finally:
        await manager.shutdown()
    (root / "extension.py").write_text(METADATA_EXTENSION, encoding="utf-8")
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        await manager.load_installed()
        assert [item.package_id for item in manager.active_packages()] == ["demo.retry"]
        assert state.get("demo.retry").status == "active"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_migrated_disabled_bundle_can_be_reenabled_without_overwriting_member_manifests(tmp_path, monkeypatch):
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [("demo.a", None), ("demo.b", None)])
    try:
        await containers.install_sources(manager, store, [source], origin="user")
        await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle"), "set_enabled", False)
    finally:
        await manager.shutdown()
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        containers.register_active_managed_roots(manager)
        await manager.load_installed()
        assert not manager.active_packages()
        root = manager.install_dir / "demo.bundle" / "1.0.0"
        original = {file: file.read_bytes() for file in root.rglob("manifest.json")}
        await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle"), "set_enabled", True)
        assert {item.package_id for item in manager.active_packages()} == {"demo.a", "demo.b"}
        assert all(path.read_bytes() == before for path, before in original.items())
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_prepared_bundle_remembers_member_disabled_by_conflict_across_restart(tmp_path, monkeypatch):
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    source = _build_bundle_with_members(tmp_path / "bundle", "1.0.0", [("demo.a", None), ("demo.b", None)])
    try:
        await manager.load_installed()
        await containers.install_sources(manager, store, [source], origin="user")
        await containers.apply_container_action(manager, store, store.get_bundle("demo.bundle"), "set_enabled", False)
        file = manager.install_dir / "demo.bundle" / "1.0.0" / "plugins" / "demo.b" / "manifest.json"
        document = json.loads(file.read_text())
        document["requires"] = {"packages": [{"id": "missing", "version": ">=1.0.0"}]}
        original = json.dumps(document).encode()
        file.write_bytes(original)
        result = await containers.apply_container_action(
            manager, store, store.get_bundle("demo.bundle"), "set_enabled", True,
        )
        assert result["pending_conflict"] is True
        issue = (await manager.conflict_snapshot())[0]
        await manager.resolve_conflict(issue["id"], "demo.b")
        assert {item.package_id for item in manager.active_packages()} == {"demo.a"}
        assert not store.get_bundle_member("demo.bundle", "1.0.0", "demo.b").enabled
        for enabled in (False, True):
            await containers.apply_container_action(
                manager, store, store.get_bundle("demo.bundle"), "set_enabled", enabled,
            )
        assert file.read_bytes() == original
    finally:
        await manager.shutdown()
    _prepare_workspace(tmp_path, monkeypatch)
    manager = await _manager(tmp_path, monkeypatch)
    try:
        containers.register_active_managed_roots(manager)
        await manager.load_installed()
        assert {item.package_id for item in manager.active_packages()} == {"demo.a"}
        assert not await manager.conflict_snapshot()
    finally:
        await manager.shutdown()
