# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from shutil import rmtree
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.events import Event, EventHandlerOpsBuilder, EventNext, HandlerLevel
from openjiuwen.core.extension import ExtensionFailure, PackageManager
from openjiuwen.core.extension.conflicts import ConflictDiagnostics, StartupConflictPendingError
from openjiuwen.core.extension.manifest import load_manifest

from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from tests.unit_tests.extensions_v2.core_compat import requires_rooted_startup

from .support import METADATA_EXTENSION, make_bus, wait_for_state, write_package


def test_invocation_check_before_initialization_is_false(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    assert not manager.is_active_invocation(EventHandlerOpsBuilder().build())


async def test_cancelled_conflict_replay_keeps_durable_candidate(tmp_path: Path, monkeypatch) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.load_installed()
    source = write_package(tmp_path / "source", enable=False)
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.stage("agentserver", [(load_manifest(source), source)])
    monkeypatch.setattr(manager, "_install_sources", AsyncMock(side_effect=asyncio.CancelledError))

    with pytest.raises(asyncio.CancelledError):
        await manager.conflict_snapshot()

    staged = diagnostics.candidates("agentserver")
    assert len(staged) == 1 and staged[0][1].is_dir()
    await manager.shutdown()


async def test_background_retry_survives_a_temporary_snapshot_error(tmp_path: Path, monkeypatch) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    try:
        source = write_package(tmp_path / "source", version="1.0.0", enable=False)
        assert (await manager.install([source]))[0].status == "SUCCESS"
        diagnostics = ConflictDiagnostics(manager.report_path)
        diagnostics.set_pending_enable("agentserver", "test.pkg", "1.0.0")
        await manager.load_installed()
        read_versions = ConflictDiagnostics.host_versions
        failed = False

        def fail_once(snapshot: ConflictDiagnostics) -> dict[str, str | None]:
            nonlocal failed
            if not failed:
                failed = True
                raise OSError("temporary read failure")
            return read_versions(snapshot)

        monkeypatch.setattr(ConflictDiagnostics, "host_versions", fail_once)
        await wait_for_state(lambda: not diagnostics.pending_enables(), "test.pkg to be retried after a read failure")
        assert failed
        assert diagnostics.pending_enables() == {}
        assert [item.package_id for item in manager.active_packages()] == ["test.pkg"]
    finally:
        await manager.shutdown()


async def test_disabled_upgrade_keeps_new_copy_and_old_running_version(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.install([write_package(tmp_path / "source", version="1.0.0")])
    candidate = write_package(
        tmp_path / "source", version="2.0.0", requires=(("missing", ">=1.0.0"),),
    )
    assert await manager.install([candidate]) == []
    issue = (await manager.conflict_snapshot())[0]
    await manager.resolve_conflict(issue["id"], "test.pkg")

    copied = manager.install_dir / "test.pkg" / "2.0.0"
    assert load_manifest(copied).enable is False
    assert load_manifest(candidate).enable is True
    assert manager.active_packages()[0].version == "1.0.0"
    await manager.shutdown()


async def test_conflict_scan_uses_active_version_over_newer_disabled_copy(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(tmp_path / "source", version="1.0.0")
    await manager.install([source])
    disabled = write_package(tmp_path / "source", version="2.0.0", enable=False)
    PackageManager(manager.install_dir).copy_into_store(disabled, load_manifest(disabled))
    manager.accept_version("test.pkg", "2.0.0")
    dependent = write_package(tmp_path / "source", package_id="test.app", requires=(("test.pkg", "<2.0.0"),))

    assert (await manager.install([dependent]))[0].status == "SUCCESS"
    assert {record.package_id for record in manager.active_packages()} == {"test.pkg", "test.app"}
    await manager.shutdown()


async def test_conflict_scan_recognizes_peer_install_without_rescanning_disk(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
        ExtensionInstallRecord, ExtensionInstallState,
    )

    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.load_installed()
    peer = write_package(tmp_path / "source", package_id="test.gateway")
    path = peer / "manifest.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["package"]["domain"] = "gateway"
    path.write_text(json.dumps(document), encoding="utf-8")
    root = PackageManager(manager.install_dir).copy_into_store(peer, load_manifest(peer))
    candidate = write_package(tmp_path / "source", package_id="test.app", requires=(("test.gateway", ">=1.0.0"),))
    batch = [(candidate, ((load_manifest(candidate), candidate),), {})]
    assert await manager.preflight_containers(batch)
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["test.app"]
    await manager.resolve_conflict(issue["id"], "test.app", action="uninstall")
    ExtensionInstallState.for_install_dir(manager.install_dir).upsert(ExtensionInstallRecord(
        package_id="test.gateway", version="1.0.0", origin="user", domain="gateway",
        install_path=str(root), enabled=True, active=True, status="active",
    ))

    assert await manager.preflight_containers(batch) == ()
    disabled = write_package(tmp_path / "source", package_id="test.gateway", version="2.0.0", enable=False)
    path = disabled / "manifest.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["package"]["domain"] = "gateway"
    path.write_text(json.dumps(document), encoding="utf-8")
    root = PackageManager(manager.install_dir).copy_into_store(disabled, load_manifest(disabled))
    ExtensionInstallState.for_install_dir(manager.install_dir).upsert(ExtensionInstallRecord(
        package_id="test.gateway", version="2.0.0", origin="user", domain="gateway",
        install_path=str(root), enabled=False, active=False, status="disabled",
    ))
    assert await manager.preflight_containers(batch) == ()
    await manager.shutdown()


def _code(report) -> str | None:
    return report.error.code if report.error is not None else None


async def test_init_registers_host_once_and_triggers_ops_build(tmp_path: Path) -> None:
    bus = make_bus()
    builds: list[int] = []

    async def build(event, ops, next_handler: EventNext) -> EventHandlerOpsBuilder:
        builder = await next_handler(event)
        builds.append(1)
        return builder

    bus.register_event_handler("ops.build", build, {}, HandlerLevel.BUILTIN)
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")

    await manager.init(bus)
    await manager.init(bus)

    assert manager.initialized
    assert builds == [1]


async def test_install_query_reload_and_uninstall(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    source = write_package(tmp_path / "source", module_source=METADATA_EXTENSION)

    report = (await manager.install([source]))[0]

    assert (report.status, report.package_id, report.current_generation) == (
        "SUCCESS",
        "test.pkg",
        1,
    )
    result = await manager.query()
    assert [(item.package_id, item.version, item.generation) for item in result.active] == [
        ("test.pkg", "1.0.0", 1)
    ]
    assert (manager.install_dir / "test.pkg" / "1.0.0").is_dir()

    reloaded = await manager.reload("test.pkg")

    assert (reloaded.status, reloaded.current_generation) == ("SUCCESS", 2)
    assert (await manager.query()).active[0].generation == 2

    removed = await manager.uninstall("test.pkg")

    assert removed.status == "SUCCESS"
    assert (await manager.query()).active == ()
    assert not (manager.install_dir / "test.pkg" / "1.0.0").exists()


async def test_invalid_manifest_is_rejected_without_copy(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    source = write_package(
        tmp_path / "source",
        module="../outside.py",
        write_module=False,
    )

    report = (await manager.install([source]))[0]

    assert report.status == "FAILED"
    assert _code(report) == "EXTENSION_MANIFEST_INVALID"
    assert not (manager.install_dir / "test.pkg").exists()


async def test_duplicate_package_id_rejects_whole_batch(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    first = write_package(tmp_path / "first")
    second = write_package(tmp_path / "second")

    reports = await manager.install([first, second])

    assert [report.status for report in reports] == ["FAILED", "FAILED"]
    assert {_code(report) for report in reports} == {"EXTENSION_DUPLICATE_PACKAGE_ID"}
    assert not (manager.install_dir / "test.pkg").exists()


async def test_bad_source_does_not_block_independent_package(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    valid = write_package(tmp_path / "valid")

    reports = await manager.install([tmp_path / "missing", valid])

    assert [report.status for report in reports] == ["FAILED", "SUCCESS"]
    assert _code(reports[0]) == "EXTENSION_SOURCE_INVALID"
    assert reports[1].package_id == "test.pkg"


async def test_missing_dependency_stages_until_the_dependent_is_disabled(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    source = write_package(
        tmp_path / "source",
        package_id="test.app",
        requires=(("test.dep", ">=1.0.0"),),
    )

    reports = await manager.install([source])

    assert reports == []
    assert not (manager.install_dir / "test.app").exists()
    issues = await manager.conflict_snapshot("zh")
    assert len(issues) == 1
    assert issues[0]["options"] == ["test.app"]
    assert "test.dep" in issues[0]["message"]

    result = await manager.resolve_conflict(issues[0]["id"], "test.app")

    assert result["conflicts"] == []
    installed = manager.install_dir / "test.app" / "1.0.0" / "manifest.json"
    assert installed.is_file()
    assert '"enable": false' in installed.read_text(encoding="utf-8")


async def test_enable_disabled_package_detects_conflict_without_waiting(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(
        tmp_path / "source", package_id="test.app", enable=False,
        requires=(("test.missing", ">=1.0.0"),),
    )
    assert (await manager.install([source]))[0].status == "SUCCESS"

    assert await manager.preflight_enable("test.app", "1.0.0", "agentserver")
    issues = await manager.conflict_snapshot()
    assert len(issues) == 1 and issues[0]["options"] == ["test.app"]
    assert not load_manifest(manager.install_dir / "test.app" / "1.0.0").enable

    await manager.resolve_conflict(issues[0]["id"], "test.app")
    assert not load_manifest(manager.install_dir / "test.app" / "1.0.0").enable
    assert ConflictDiagnostics(manager.report_path).pending_enables() == {}
    await manager.shutdown()


async def test_pending_enable_is_rechecked_after_restart(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(tmp_path / "source", package_id="test.app", enable=False,
                           requires=(("test.missing", ">=1.0.0"),))
    assert (await manager.install([source]))[0].status == "SUCCESS"
    assert await manager.preflight_enable("test.app", "1.0.0", "agentserver")
    await manager.shutdown()

    restarted = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await restarted.init(make_bus())
    try:
        await restarted.load_installed()
        issues = await restarted.conflict_snapshot()
        assert len(issues) == 1 and issues[0]["options"] == ["test.app"]
        await restarted.resolve_conflict(issues[0]["id"], "test.app")
        assert ConflictDiagnostics(restarted.report_path).pending_enables() == {}
    finally:
        await restarted.shutdown()


async def test_missing_pending_copy_does_not_block_snapshot_or_other_plugins(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.load_installed()
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.set_pending_enable("agentserver", "test.removed", "1.0.0")
    assert await manager.conflict_snapshot() == []
    assert not diagnostics.pending_enables()
    assert (await manager.install([write_package(tmp_path / "source")]))[0].status == "SUCCESS"
    await manager.shutdown()


async def test_uninstall_conflicting_enable_removes_only_selected_version(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    older = write_package(tmp_path / "old", package_id="test.app", version="1.0.0")
    assert (await manager.install([older]))[0].status == "SUCCESS"
    dependent = write_package(tmp_path / "dependent", package_id="test.consumer",
                              requires=(("test.app", ">=1.0.0"),))
    assert (await manager.install([dependent]))[0].status == "SUCCESS"
    newer = write_package(tmp_path / "new", package_id="test.app", version="2.0.0", enable=False,
                          requires=(("test.missing", ">=1.0.0"),))
    assert (await manager.install([newer]))[0].status == "SUCCESS"
    assert await manager.preflight_enable("test.app", "2.0.0", "agentserver")
    issue = (await manager.conflict_snapshot())[0]

    await manager.resolve_conflict(issue["id"], "test.app", action="uninstall")

    assert not (manager.install_dir / "test.app" / "2.0.0").exists()
    assert (manager.install_dir / "test.app" / "1.0.0").is_dir()
    assert {item.package_id: item.version for item in manager.active_packages()} == {
        "test.app": "1.0.0", "test.consumer": "1.0.0",
    }
    states = await manager.registry.context.install_report.read_packages()
    assert states["test.app"].active_version == "1.0.0"
    await manager.shutdown()


async def test_switch_does_not_load_an_unaccepted_newer_copy(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.load_installed()
    accepted = write_package(tmp_path / "source", version="1.0.0", enable=False)
    assert (await manager.install([accepted]))[0].status == "SUCCESS"
    copied = write_package(tmp_path / "manual", version="2.0.0", enable=False)
    root = PackageManager(manager.install_dir).copy_into_store(copied, load_manifest(copied))

    assert (await manager.set_enabled("test.pkg", True)).status == "SUCCESS"
    assert manager.active_packages()[0].version == "1.0.0"
    assert not load_manifest(root).enable
    await manager.shutdown()


async def test_enable_resumes_after_user_disables_other_conflicting_plugin(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    older = write_package(tmp_path / "old", package_id="test.base", version="1.0.0")
    dependent = write_package(tmp_path / "dep", package_id="test.dep", requires=(("test.base", "<2.0.0"),))
    assert all(report.status == "SUCCESS" for report in await manager.install([older, dependent]))
    newer = write_package(tmp_path / "new", package_id="test.base", version="2.0.0", enable=False)
    assert (await manager.install([newer]))[0].status == "SUCCESS"
    assert await manager.preflight_enable("test.base", "2.0.0", "agentserver")
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["test.dep"]

    await manager.resolve_conflict(issue["id"], "test.dep")

    assert {item.package_id: item.version for item in manager.active_packages()} == {"test.base": "2.0.0"}
    assert ConflictDiagnostics(manager.report_path).pending_enables() == {}
    await manager.shutdown()


async def test_package_cycle_requires_successive_choices(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    first = write_package(
        tmp_path / "first",
        package_id="test.a",
        requires=(("test.b", ">=1.0.0"),),
    )
    second = write_package(
        tmp_path / "second",
        package_id="test.b",
        requires=(("test.a", ">=1.0.0"),),
    )

    reports = await manager.install([first, second])

    assert reports == []
    assert not (manager.install_dir / "test.a").exists()
    assert not (manager.install_dir / "test.b").exists()
    issues = await manager.conflict_snapshot("zh")
    assert len(issues) == 1
    assert set(issues[0]["options"]) == {"test.a", "test.b"}

    after_first = await manager.resolve_conflict(issues[0]["id"], "test.a")
    assert len(after_first["conflicts"]) == 1
    assert after_first["conflicts"][0]["options"] == ["test.b"]
    await manager.resolve_conflict(after_first["conflicts"][0]["id"], "test.b")
    assert (manager.install_dir / "test.a" / "1.0.0").is_dir()
    assert (manager.install_dir / "test.b" / "1.0.0").is_dir()


async def test_existing_store_version_is_not_overwritten(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    source = write_package(tmp_path / "source")
    await manager.install([source])
    await manager.shutdown()

    restarted = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await restarted.init(make_bus())
    report = (await restarted.install([source]))[0]

    assert _code(report) == "EXTENSION_INSTALL_COPY_FAILED"
    assert (restarted.install_dir / "test.pkg" / "1.0.0").is_dir()


async def test_uninstall_rejects_dependent_package(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    dependency = write_package(tmp_path / "dependency", package_id="test.dep")
    application = write_package(
        tmp_path / "application",
        package_id="test.app",
        requires=(("test.dep", ">=1.0.0"),),
    )

    reports = await manager.install([application, dependency])

    assert {report.package_id: report.status for report in reports} == {
        "test.dep": "SUCCESS",
        "test.app": "SUCCESS",
    }
    blocked = await manager.uninstall("test.dep")

    assert _code(blocked) == "EXTENSION_PACKAGE_IN_USE"
    assert {item.package_id for item in (await manager.query()).active} == {
        "test.dep",
        "test.app",
    }

    await manager.uninstall("test.app")
    assert (await manager.uninstall("test.dep")).status == "SUCCESS"


async def test_failed_reload_keeps_old_active_instance(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    await manager.install([write_package(tmp_path / "v1", module_source=METADATA_EXTENSION)])
    installed = manager.install_dir / "test.pkg" / "1.0.0" / "extension.py"
    installed.write_text('raise RuntimeError("boom")\n', encoding="utf-8")

    report = await manager.reload("test.pkg")

    assert report.status == "FAILED"
    assert _code(report) == "EXTENSION_LOAD_FAILED"
    record = (await manager.query()).active[0]
    assert (record.package_id, record.version, record.generation) == ("test.pkg", "1.0.0", 1)
    assert await bus.trigger(Event("test.event", {})) == (
        "test.pkg",
        "1.0.0",
        str((manager.install_dir / "test.pkg" / "1.0.0").resolve()),
    )


async def test_uninstall_inactive_installed_copy(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    source = write_package(tmp_path / "source", enable=False)
    assert (await manager.install([source]))[0].status == "SUCCESS"

    report = await manager.uninstall("test.pkg")

    assert report.status == "SUCCESS"
    assert not (manager.install_dir / "test.pkg" / "1.0.0").exists()


@requires_rooted_startup
async def test_late_store_copy_requires_an_explicit_install(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    assert await manager.load_installed() == []

    source = write_package(tmp_path / "source", module_source=METADATA_EXTENSION)
    copied = PackageManager(manager.install_dir).copy_into_store(source, load_manifest(source))

    assert (await manager.query()).installed == ()
    assert _code(await manager.set_enabled("test.pkg", True)) == "EXTENSION_PACKAGE_NOT_INSTALLED"
    assert _code(await manager.reload("test.pkg")) == "EXTENSION_PACKAGE_NOT_INSTALLED"
    assert _code(await manager.uninstall("test.pkg")) == "EXTENSION_PACKAGE_NOT_INSTALLED"
    assert await manager.load_installed() == []
    assert await bus.trigger(Event("test.event", {})) == ("core", {})

    installed = (await manager.install([copied]))[0]

    assert installed.status == "SUCCESS"
    assert (await manager.query()).installed == (copied.resolve(),)
    assert (await bus.trigger(Event("test.event", {})))[0] == "test.pkg"


@requires_rooted_startup
async def test_startup_conflict_pauses_unrelated_loads_until_choice(tmp_path: Path) -> None:
    install_dir = tmp_path / "store"
    store = PackageManager(install_dir)
    conflicted = write_package(
        tmp_path / "sources", package_id="test.app",
        requires=(("test.missing", ">=1.0.0"),),
    )
    independent = write_package(
        tmp_path / "sources", package_id="test.ok", module_source=METADATA_EXTENSION,
    )
    store.copy_into_store(conflicted, load_manifest(conflicted))
    store.copy_into_store(independent, load_manifest(independent))
    manager = ExtensionManager(install_dir, report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())

    assert await manager.load_installed() == []
    assert (await manager.query()).active == ()
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["test.app"]

    dependency = write_package(tmp_path / "new", package_id="test.missing")
    with pytest.raises(StartupConflictPendingError):
        await manager.install([dependency])
    diagnostics = ConflictDiagnostics(manager.report_path)
    assert diagnostics.candidates("agentserver") == ()
    assert not (install_dir / "test.missing").exists()
    assert diagnostics.startup_pending()

    diagnostics.replace_domain("gateway", diagnostics.issues())
    resolved = await manager.resolve_conflict(issue["id"], "test.app")
    assert resolved["conflicts"] == []
    assert {record.package_id for record in (await manager.query()).active} == {"test.ok"}
    assert '"enable": false' in (
        install_dir / "test.app" / "1.0.0" / "manifest.json"
    ).read_text(encoding="utf-8")
    assert not diagnostics.startup_pending()
    assert (await manager.install([dependency]))[0].status == "SUCCESS"
    await manager.shutdown()


async def test_peer_startup_blocks_new_install_and_candidate_replay(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(tmp_path / "source")
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.stage("agentserver", [(load_manifest(source), source)])
    diagnostics.set_startup_pending("gateway", True)

    await manager.load_installed()
    with pytest.raises(StartupConflictPendingError):
        await manager.install([source])
    with pytest.raises(StartupConflictPendingError):
        await manager.enable_version("test.pkg", "1.0.0", source=source)
    await manager.conflict_snapshot()
    assert manager.active_packages() == ()
    assert diagnostics.candidates("agentserver")

    diagnostics.set_startup_pending("gateway", False)
    await manager.conflict_snapshot()
    assert [item.package_id for item in manager.active_packages()] == ["test.pkg"]
    assert diagnostics.candidates("agentserver") == ()
    await manager.shutdown()


async def test_restart_candidates_cannot_satisfy_startup_dependencies(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    app = write_package(tmp_path / "source", package_id="test.app", requires=(("test.dep", ">=1.0.0"),))
    PackageManager(manager.install_dir).copy_into_store(app, load_manifest(app))
    dependency = write_package(tmp_path / "source", package_id="test.dep")
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.stage("agentserver", [(load_manifest(dependency), dependency)])

    assert await manager.load_installed() == []
    issue = (await manager.conflict_snapshot())[0]
    assert issue["options"] == ["test.app"]
    assert manager.active_packages() == ()

    await manager.resolve_conflict(issue["id"], "test.app")
    assert [item.package_id for item in manager.active_packages()] == ["test.dep"]
    assert not load_manifest(manager.install_dir / "test.app" / "1.0.0").enable
    assert diagnostics.candidates("agentserver") == ()
    await manager.shutdown()


async def test_startup_choice_does_not_disable_same_id_staged_upgrade(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    app = write_package(tmp_path / "source", package_id="test.app", requires=(("test.dep", ">=1.0.0"),))
    PackageManager(manager.install_dir).copy_into_store(app, load_manifest(app))
    upgrade = write_package(tmp_path / "source", package_id="test.app", version="2.0.0")
    diagnostics = ConflictDiagnostics(manager.report_path)
    diagnostics.stage("agentserver", [(load_manifest(upgrade), upgrade)])

    await manager.load_installed()
    issue = (await manager.conflict_snapshot())[0]
    await manager.resolve_conflict(issue["id"], "test.app")

    assert not load_manifest(manager.install_dir / "test.app" / "1.0.0").enable
    assert load_manifest(manager.install_dir / "test.app" / "2.0.0").enable
    assert manager.active_packages()[0].version == "2.0.0"
    await manager.shutdown()


@requires_rooted_startup
async def test_startup_dependency_cycle_can_be_resolved_one_package_at_a_time(tmp_path: Path) -> None:
    install_dir = tmp_path / "store"
    store = PackageManager(install_dir)
    for package_id, dependency in (("test.a", "test.b"), ("test.b", "test.a")):
        source = write_package(
            tmp_path / "sources", package_id=package_id,
            requires=((dependency, ">=1.0.0"),),
        )
        store.copy_into_store(source, load_manifest(source))
    manager = ExtensionManager(install_dir, report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())

    assert await manager.load_installed() == []
    issue = (await manager.conflict_snapshot())[0]
    assert set(issue["options"]) == {"test.a", "test.b"}
    remaining = await manager.resolve_conflict(issue["id"], "test.a")

    assert remaining["conflicts"]
    assert (await manager.query()).active == ()
    assert '"enable": false' in (
        install_dir / "test.a" / "1.0.0" / "manifest.json"
    ).read_text(encoding="utf-8")
    resolved = await manager.resolve_conflict(remaining["conflicts"][0]["id"], "test.b")
    assert resolved["conflicts"] == []
    assert (await manager.query()).active == ()


async def test_set_enabled_keeps_the_copy_and_changes_handler_publication(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    await manager.install([write_package(tmp_path / "source", module_source=METADATA_EXTENSION)])

    disabled = await manager.set_enabled("test.pkg", False)

    assert disabled.status == "SUCCESS"
    assert await bus.trigger(Event("test.event", {})) == ("core", {})
    manifest = manager.install_dir / "test.pkg" / "1.0.0" / "manifest.json"
    assert '"enable": false' in manifest.read_text(encoding="utf-8")

    enabled = await manager.set_enabled("test.pkg", True)

    assert enabled.status == "SUCCESS"
    assert (await bus.trigger(Event("test.event", {})))[0] == "test.pkg"


async def test_shutdown_releases_handlers_and_preserves_copy(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    await manager.install([write_package(tmp_path / "source", module_source=METADATA_EXTENSION)])
    assert await bus.trigger(Event("test.event", {})) == (
        "test.pkg",
        "1.0.0",
        str((manager.install_dir / "test.pkg" / "1.0.0").resolve()),
    )

    await manager.shutdown()

    assert await bus.trigger(Event("test.event", {})) == ("core", {})
    assert (manager.install_dir / "test.pkg" / "1.0.0").is_dir()
    with pytest.raises(ExtensionFailure):
        await manager.query()


@requires_rooted_startup
async def test_load_installed_uses_highest_version(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    await manager.install([write_package(tmp_path / "v1", version="1.0.0")])
    await manager.shutdown()

    newer = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await newer.init(make_bus())
    await newer.install([write_package(tmp_path / "v2", version="2.0.0")])
    await newer.shutdown()

    restarted = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await restarted.init(make_bus())
    reports = await restarted.load_installed()

    assert [(report.package_id, report.current_generation) for report in reports] == [
        ("test.pkg", 1)
    ]
    record = (await restarted.query()).active[0]
    assert (record.package_id, record.version) == ("test.pkg", "2.0.0")


async def test_load_installed_failure_remains_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(tmp_path / "source")
    stored = PackageManager(manager.install_dir).copy_into_store(source, load_manifest(source))
    load_installed = AsyncMock(side_effect=[RuntimeError("startup failed"), []])
    monkeypatch.setattr(manager.registry, "load_installed", load_installed)

    with pytest.raises(RuntimeError, match="startup failed"):
        await manager.load_installed()

    assert manager.accepted_roots() == ()
    assert await manager.load_installed() == []
    assert manager.accepted_roots() == (stored.resolve(),)
    assert load_installed.await_count == 2


async def test_enable_version_accepts_a_new_source_copy(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus())
    source = write_package(tmp_path / "source", module_source=METADATA_EXTENSION)

    report = await manager.enable_version("test.pkg", "1.0.0", source=source)

    stored = (manager.install_dir / "test.pkg" / "1.0.0").resolve()
    assert report.status == "SUCCESS"
    assert manager.accepted_roots() == (stored,)
    assert (await manager.query()).installed == (stored,)


async def test_enable_version_missing_target_restores_previous_active(tmp_path: Path) -> None:
    """enable_version 抛异常的失败路径也必须恢复先前的活动版本。

    基线缺陷：enable_version 先 disable 旧活动版本再加载目标版本；当目标
    版本通过 accepted-roots 门禁但 store 副本缺失（磁盘被外部清理）且
    source 为 None 时，直接 raise ExtensionFailure(EXTENSION_PACKAGE_NOT_INSTALLED)
    ——绕过 FAILED report 走的 ``_restore_version`` 回退分支。旧版本已被
    disable 且永远不会被重新加载，一次失败的切换尝试把用户正在使用的扩展
    留在卸载状态。
    """
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    await manager.install(
        [write_package(tmp_path / "v1", version="1.0.0", module_source=METADATA_EXTENSION)]
    )
    await manager.install(
        [write_package(tmp_path / "v2", version="2.0.0", module_source=METADATA_EXTENSION)]
    )
    assert (await manager.query()).active[0].version == "2.0.0"
    # 1.0.0 的 accepted root 仍在（install 时加入），但磁盘副本消失
    rmtree(manager.install_dir / "test.pkg" / "1.0.0")

    with pytest.raises(ExtensionFailure):
        await manager.enable_version("test.pkg", "1.0.0")

    assert (await bus.trigger(Event("test.event", {}))) == (
        "test.pkg",
        "2.0.0",
        str((manager.install_dir / "test.pkg" / "2.0.0").resolve()),
    )


async def test_enable_version_failure_survives_restore_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """enable 失败且 restore 自身也失败：原始 enable 异常必须原样抛出。

    `_restore_version` 是 best-effort 回退：其函数体整体包在
    ``try/except Exception`` 中（restore 失败仅记 warning 日志）。调用点
    仍需各自兜底——若 restore 逸出异常（实现细节变化、内部守卫被移除），
    except 路径上它会替换掉真正的 enable 失败原因，调用方看到的是
    restore 错误而不是"目标版本缺失/加载失败"。该用例注入 restore 失败，
    锁定"原始异常优先"契约。
    """
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(bus)
    await manager.install(
        [write_package(tmp_path / "v1", version="1.0.0", module_source=METADATA_EXTENSION)]
    )
    await manager.install(
        [write_package(tmp_path / "v2", version="2.0.0", module_source=METADATA_EXTENSION)]
    )
    assert (await manager.query()).active[0].version == "2.0.0"
    rmtree(manager.install_dir / "test.pkg" / "1.0.0")

    async def failing_restore(*args, **kwargs) -> None:
        raise RuntimeError("restore itself exploded")

    monkeypatch.setattr(manager, "_restore_version", failing_restore)

    with pytest.raises(ExtensionFailure):
        await manager.enable_version("test.pkg", "1.0.0")


async def test_load_installed_rejects_before_init(tmp_path: Path) -> None:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")

    with pytest.raises(ExtensionFailure):
        await manager.load_installed()


async def test_inactive_callback_runs_after_uninstall(tmp_path: Path) -> None:
    bus = make_bus()
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    inactive: list[str] = []

    async def record_inactive(package_id: str) -> None:
        inactive.append(package_id)

    manager.set_inactive_callback(record_inactive)
    await manager.init(bus)
    await manager.install([write_package(tmp_path / "source")])

    await manager.uninstall("test.pkg")
    await manager.shutdown()

    assert inactive == ["test.pkg"]
