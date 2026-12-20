# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for #8560: preserving session state across same-ID plugin upgrades."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from zipfile import ZipFile

import pytest

from openjiuwen.core.events import Event, SessionContext

from jiuwenswarm.extensions_v2.event_types.context_usage import (
    ContextUsageUpdate,
    register_context_usage_events,
)
from jiuwenswarm.extensions_v2.management import ExtensionManager, containers
from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState
from tests.unit_tests.extensions_v2.core_compat import requires_rooted_startup
from tests.unit_tests.extensions_v2.management.support import make_bus

BUNDLE_ID = "example.upgrade-bundle"
PACKAGE_ID = "example.upgrade-probe"

_PROBE_EXTENSION_PY = """\
import json
import logging
from pathlib import Path

import pytest
from openjiuwen.core.events import Event, EventHandlerOps, EventNext
from openjiuwen.core.extension import ExtensionRegistrar
from openjiuwen.core.extension.data import StateRef


class UpgradeProbe:
    def register(self, registrar: ExtensionRegistrar) -> None:
        registrar.register_event_handler("context.usage.updated", self.on_usage, {})

    async def on_usage(self, event: Event, ops: EventHandlerOps, next_handler: EventNext) -> object:
        ref = StateRef(ops.package_metadata.package_id, "upgrade_probe", scope="session")
        old = await ops.state.get(ref)
        out_path, action = event.event_input.request_id.split("|", 1)
        if action.startswith("write:") and not old.exists:
            value = action.split(":", 1)[1]
            await ops.state.set(ref, {"marker": value}, expected_version=old.version)
            await ops.store.set("pkg_marker", value)
        current = await ops.state.get(ref)
        stored = await ops.store.get("pkg_marker")
        Path(out_path).write_text(
            json.dumps({
                "exists": current.exists,
                "version": current.version,
                "value": current.value,
                "store": stored,
                "pkg_version": PKG_VERSION,
            }),
            encoding="utf-8",
        )
        return await next_handler(event)


def create_extension() -> UpgradeProbe:
    return UpgradeProbe()
"""

_BROKEN_EXTENSION_PY = """\
def create_extension():
    raise RuntimeError("intentional upgrade load failure")
"""


def _write_member_dir(
    root: Path,
    package_id: str,
    version: str,
    *,
    broken: bool = False,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {
            "id": package_id,
            "version": version,
            "domain": "agentserver",
            "displayName": f"Upgrade Probe {version}",
            "description": "Probe durable session state across upgrades.",
        },
        "extensions": [{"id": "upgrade-probe", "runtime": "backend", "module": "extension.py"}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "extension.py").write_text(
        _BROKEN_EXTENSION_PY if broken else f'PKG_VERSION = {version!r}\n' + _PROBE_EXTENSION_PY,
        encoding="utf-8",
    )
    return root


def _zip_dir(source_dir: Path, archive_path: Path) -> Path:
    with ZipFile(archive_path, "w") as target:
        for path in sorted(source_dir.rglob("*")):
            if path.is_file():
                target.write(path, path.relative_to(source_dir).as_posix())
    return archive_path


def _bundle_archive(
    tmp_path: Path,
    bundle_version: str,
    member_version: str,
    *,
    broken: bool = False,
) -> Path:
    root = tmp_path / f"bundle_{bundle_version}_{member_version}"
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": BUNDLE_ID, "version": bundle_version},
        "display": {"name": f"Upgrade Bundle {bundle_version}"},
        "members": [{"path": f"plugins/{PACKAGE_ID}"}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _write_member_dir(root / "plugins" / PACKAGE_ID, PACKAGE_ID, member_version, broken=broken)
    return _zip_dir(root, tmp_path / f"bundle_{bundle_version}_{member_version}.zip")


def _standalone_archive(tmp_path: Path, version: str) -> Path:
    root = tmp_path / f"standalone_{version}"
    _write_member_dir(root, PACKAGE_ID, version)
    return _zip_dir(root, tmp_path / f"standalone_{version}.zip")


def _session_state_path(state_dir: Path, session_id: str) -> Path:
    return state_dir / PACKAGE_ID / "sessions" / f"{session_id}.json"


async def _manager(tmp_path: Path) -> tuple[ExtensionManager, object]:
    bus = make_bus()
    register_context_usage_events(bus)
    manager = ExtensionManager(
        tmp_path / "installed",
        store_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        report_path=tmp_path / "report.yaml",
    )
    await manager.init(bus)
    return manager, bus


async def _probe(bus, tmp_path: Path, session_id: str, action: str = "read") -> dict:
    out_file = tmp_path / "probe_result.json"
    if out_file.exists():
        out_file.unlink()
    result = await bus.trigger(
        Event(
            "context.usage.updated",
            ContextUsageUpdate(session_id=session_id, request_id=f"{out_file}|{action}"),
        ),
        SessionContext(session_id),
    )
    assert result.accepted
    return json.loads(out_file.read_text(encoding="utf-8"))


@requires_rooted_startup
async def test_bundle_same_id_upgrade_preserves_session_state_and_uninstall_cleans_up(tmp_path: Path) -> None:
    """Reproduce #8560: overwriting a same-ID bundle preserves isolated session state."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    bundle_a = _bundle_archive(tmp_path, "0.9.57", "0.9.57")
    bundle_b = _bundle_archive(tmp_path, "0.9.58", "0.9.58")

    outcomes = await containers.install_sources(
        manager, store, [bundle_a], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"

    r1 = await _probe(bus, tmp_path, "session-a", "write:A1")
    r2 = await _probe(bus, tmp_path, "session-b", "write:A2")
    assert r1["value"] == {"marker": "A1"}
    assert r2["value"] == {"marker": "A2"}
    assert r1["pkg_version"] == "0.9.57"

    state_a = _session_state_path(tmp_path / "state", "session-a")
    state_b = _session_state_path(tmp_path / "state", "session-b")
    assert state_a.exists()
    assert state_b.exists()

    # Restart and confirm state persists before upgrade.
    await manager.shutdown()
    manager, bus = await _manager(tmp_path)
    containers.register_active_managed_roots(manager)
    await manager.load_installed()
    await containers.recover_containers(manager)
    assert any(pkg.package_id == PACKAGE_ID for pkg in manager.active_packages())
    assert (await _probe(bus, tmp_path, "session-a"))["value"] == {"marker": "A1"}
    assert (await _probe(bus, tmp_path, "session-b"))["value"] == {"marker": "A2"}

    # Upgrade to 0.9.58 without manually disabling or uninstalling 0.9.57.
    outcomes = await containers.install_sources(
        manager, store, [bundle_b], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"

    # Files must still exist on disk BEFORE any session is opened.
    assert state_a.exists()
    assert state_b.exists()

    # Read-only check in both sessions after upgrade.
    after_a = await _probe(bus, tmp_path, "session-a")
    after_b = await _probe(bus, tmp_path, "session-b")
    assert after_a["exists"] is True
    assert after_a["version"] == r1["version"]
    assert after_a["value"] == {"marker": "A1"}
    assert after_a["pkg_version"] == "0.9.58"
    assert after_a["store"] == "A2"
    assert after_b["exists"] is True
    assert after_b["version"] == r2["version"]
    assert after_b["value"] == {"marker": "A2"}
    assert after_b["pkg_version"] == "0.9.58"

    # Restart again and confirm state still survives.
    await manager.shutdown()
    manager, bus = await _manager(tmp_path)
    containers.register_active_managed_roots(manager)
    await manager.load_installed()
    await containers.recover_containers(manager)
    assert any(pkg.package_id == PACKAGE_ID for pkg in manager.active_packages())
    assert (await _probe(bus, tmp_path, "session-a"))["value"] == {"marker": "A1"}
    assert (await _probe(bus, tmp_path, "session-b"))["value"] == {"marker": "A2"}

    # Uninstalling the old 0.9.57 bundle while 0.9.58 is still installed keeps state.
    old_bundle = store.get_bundle(BUNDLE_ID, "0.9.57")
    assert old_bundle is not None
    await containers.uninstall_container(manager, store, old_bundle)
    assert state_a.exists()
    assert state_b.exists()
    assert (await _probe(bus, tmp_path, "session-a"))["value"] == {"marker": "A1"}

    # Uninstalling the last remaining bundle (0.9.58) cleans up package state and store.
    active_bundle = store.get_bundle(BUNDLE_ID, "0.9.58")
    assert active_bundle is not None
    await containers.uninstall_container(manager, store, active_bundle)
    assert not (tmp_path / "state" / PACKAGE_ID).exists()
    assert not (tmp_path / "data" / f"{PACKAGE_ID}.json").exists()
    await manager.shutdown()


@requires_rooted_startup
async def test_bundle_upgrade_with_unchanged_member_version_preserves_state(tmp_path: Path) -> None:
    """Upgrading a bundle whose member keeps the same version (new root) preserves state."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    bundle_v1 = _bundle_archive(tmp_path, "1.0.0", "1.0.0")
    bundle_v2 = _bundle_archive(tmp_path, "2.0.0", "1.0.0")

    outcomes = await containers.install_sources(
        manager, store, [bundle_v1], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert (await _probe(bus, tmp_path, "s-same", "write:KEEP"))["value"] == {"marker": "KEEP"}

    outcomes = await containers.install_sources(
        manager, store, [bundle_v2], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert _session_state_path(tmp_path / "state", "s-same").exists()
    assert (await _probe(bus, tmp_path, "s-same"))["value"] == {"marker": "KEEP"}
    await manager.shutdown()


@requires_rooted_startup
async def test_failed_bundle_upgrade_rollback_preserves_session_state(tmp_path: Path) -> None:
    """A failed upgrade that rolls back to the previous version keeps session state readable."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    bundle_ok = _bundle_archive(tmp_path, "1.0.0", "1.0.0")
    bundle_bad = _bundle_archive(tmp_path, "2.0.0", "2.0.0", broken=True)

    outcomes = await containers.install_sources(
        manager, store, [bundle_ok], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert (await _probe(bus, tmp_path, "s-rollback", "write:SAFE"))["value"] == {"marker": "SAFE"}

    failed = await containers.install_sources(
        manager, store, [bundle_bad], origin="user", reject_installed=True,
    )
    assert failed[0].overall_status == "failed"
    assert _session_state_path(tmp_path / "state", "s-rollback").exists()
    restored = await _probe(bus, tmp_path, "s-rollback")
    assert restored["exists"] is True
    assert restored["value"] == {"marker": "SAFE"}
    assert restored["pkg_version"] == "1.0.0"
    await manager.shutdown()


@requires_rooted_startup
async def test_standalone_upgrade_disable_and_version_uninstall(tmp_path: Path) -> None:
    """Standalone upgrade, disable/re-enable, and partial version uninstall preserve state; final uninstall cleans up."""
    manager, bus = await _manager(tmp_path)
    pkg_v1 = _standalone_archive(tmp_path, "1.0.0")
    pkg_v2 = _standalone_archive(tmp_path, "2.0.0")

    assert (await manager.install([pkg_v1]))[0].status == "SUCCESS"
    assert (await _probe(bus, tmp_path, "s1", "write:M1"))["value"] == {"marker": "M1"}
    assert (await _probe(bus, tmp_path, "s2", "write:M2"))["value"] == {"marker": "M2"}

    # Disable and re-enable must preserve state.
    assert (await manager.set_enabled(PACKAGE_ID, False)).status == "SUCCESS"
    assert _session_state_path(tmp_path / "state", "s1").exists()
    assert (await manager.set_enabled(PACKAGE_ID, True)).status == "SUCCESS"
    assert (await _probe(bus, tmp_path, "s1"))["value"] == {"marker": "M1"}

    # Upgrade to v2.0.0 must preserve both sessions.
    assert (await manager.install([pkg_v2]))[0].status == "SUCCESS"
    assert _session_state_path(tmp_path / "state", "s1").exists()
    assert _session_state_path(tmp_path / "state", "s2").exists()
    after_s1 = await _probe(bus, tmp_path, "s1")
    after_s2 = await _probe(bus, tmp_path, "s2")
    assert after_s1["value"] == {"marker": "M1"}
    assert after_s1["pkg_version"] == "2.0.0"
    assert after_s2["value"] == {"marker": "M2"}

    # Uninstalling old v1.0.0 while v2.0.0 remains preserves state.
    assert (await manager.uninstall(PACKAGE_ID, "1.0.0")).status == "SUCCESS"
    assert _session_state_path(tmp_path / "state", "s1").exists()
    assert (await _probe(bus, tmp_path, "s1"))["value"] == {"marker": "M1"}

    # Disabling v2.0.0 then uninstalling the last remaining version cleans up state and store.
    assert (await manager.disable_version(PACKAGE_ID, "2.0.0")).status == "SUCCESS"
    assert _session_state_path(tmp_path / "state", "s1").exists()
    assert (await manager.uninstall(PACKAGE_ID, "2.0.0")).status == "SUCCESS"
    assert not (tmp_path / "state" / PACKAGE_ID).exists()
    assert not (tmp_path / "data" / f"{PACKAGE_ID}.json").exists()
    await manager.shutdown()


GATEWAY_MEMBER_ID = "example.upgrade-gateway"


def _gateway_bundle_archive(
    tmp_path: Path,
    bundle_id: str,
    bundle_version: str,
    member_version: str,
) -> Path:
    """Build a bundle with one AgentServer probe member and one Gateway member."""
    root = tmp_path / f"gw_{bundle_id}_{bundle_version}"
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "package_type": "extension",
        "schemaVersion": 1,
        "is_bundle": True,
        "package": {"id": bundle_id, "version": bundle_version},
        "display": {"name": bundle_id},
        "members": [{"path": f"plugins/{PACKAGE_ID}"}, {"path": f"plugins/{GATEWAY_MEMBER_ID}"}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _write_member_dir(root / "plugins" / PACKAGE_ID, PACKAGE_ID, member_version)
    gateway_dir = root / "plugins" / GATEWAY_MEMBER_ID
    gateway_dir.mkdir(parents=True, exist_ok=True)
    (gateway_dir / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "extension",
                "schemaVersion": 1,
                "package": {"id": GATEWAY_MEMBER_ID, "version": member_version, "domain": "gateway"},
                "display": {"name": GATEWAY_MEMBER_ID},
                "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
            }
        ),
        encoding="utf-8",
    )
    (gateway_dir / "extension.py").write_text("def create_extension():\n    return None\n", encoding="utf-8")
    return _zip_dir(root, tmp_path / f"gw_{bundle_id}_{bundle_version}.zip")


def _store_file(tmp_path: Path) -> Path:
    return tmp_path / "data" / f"{PACKAGE_ID}.json"


@requires_rooted_startup
async def test_bundle_uninstall_keeps_state_of_failed_standalone_copy_on_disk(tmp_path: Path) -> None:
    """A failed standalone copy that still exists on disk keeps the package's durable data."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(
        manager, store, [_bundle_archive(tmp_path, "0.9.57", "0.9.57")], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert (await _probe(bus, tmp_path, "s-failed", "write:KEEP"))["value"] == {"marker": "KEEP"}
    outcomes = await containers.install_sources(
        manager, store, [_standalone_archive(tmp_path, "1.0.0")], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"

    # The standalone copy failed to load but is kept on disk for a later retry.
    containers._mark_failed(store, PACKAGE_ID, "1.0.0", "simulated load failure")
    standalone_record = store.get(PACKAGE_ID, "1.0.0")
    assert standalone_record is not None and standalone_record.status == "failed"
    assert (manager.install_dir / PACKAGE_ID / "1.0.0" / "manifest.json").is_file()

    bundle = store.get_bundle(BUNDLE_ID, "0.9.57")
    assert bundle is not None
    await containers.uninstall_container(manager, store, bundle)

    assert (manager.install_dir / PACKAGE_ID / "1.0.0").is_dir()
    assert _session_state_path(tmp_path / "state", "s-failed").exists()
    assert _store_file(tmp_path).exists()

    # Once the failed copy itself is removed and no copy remains, the data is cleaned up.
    assert (await manager.uninstall(PACKAGE_ID, "1.0.0")).status == "SUCCESS"
    assert not (tmp_path / "state" / PACKAGE_ID).exists()
    assert not _store_file(tmp_path).exists()
    await manager.shutdown()


@requires_rooted_startup
async def test_bundle_uninstall_keeps_state_of_materialized_copy_without_store_record(tmp_path: Path) -> None:
    """A host-materialized standalone copy without a ledger row still counts as a remaining copy."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(
        manager, store, [_bundle_archive(tmp_path, "0.9.57", "0.9.57")], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert (await _probe(bus, tmp_path, "s-materialized", "write:KEEP"))["value"] == {"marker": "KEEP"}

    assert (await manager.install([_standalone_archive(tmp_path, "1.0.0")]))[0].status == "SUCCESS"
    assert all(record.package_id != PACKAGE_ID for record in store.packages())
    assert (manager.install_dir / PACKAGE_ID / "1.0.0" / "manifest.json").is_file()

    bundle = store.get_bundle(BUNDLE_ID, "0.9.57")
    assert bundle is not None
    await containers.uninstall_container(manager, store, bundle)

    assert _session_state_path(tmp_path / "state", "s-materialized").exists()
    assert _store_file(tmp_path).exists()
    await manager.shutdown()


@requires_rooted_startup
async def test_standalone_uninstall_cleanup_failure_keeps_success_and_logs_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """A durable cleanup error after a completed standalone uninstall must not fail the uninstall."""
    manager, _bus = await _manager(tmp_path)
    assert (await manager.install([_standalone_archive(tmp_path, "1.0.0")]))[0].status == "SUCCESS"
    assert (await manager.disable_version(PACKAGE_ID, "1.0.0")).status == "SUCCESS"

    async def broken_cleanup(package_id: str) -> None:
        raise OSError("simulated durable cleanup failure")

    monkeypatch.setattr(manager, "cleanup_package_data", broken_cleanup)
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.extensions_v2.management.registry"):
        report = await manager.uninstall(PACKAGE_ID, "1.0.0")

    assert report.status == "SUCCESS"
    assert not (manager.install_dir / PACKAGE_ID / "1.0.0").exists()
    assert any(
        record.levelno == logging.WARNING
        and "durable state/store cleanup failed" in record.getMessage()
        and PACKAGE_ID in record.getMessage()
        for record in caplog.records
    )
    await manager.shutdown()


@requires_rooted_startup
async def test_bundle_uninstall_cleanup_failure_keeps_success_and_logs_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """A durable cleanup error after a completed bundle uninstall must not fail the uninstall."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(
        manager, store, [_bundle_archive(tmp_path, "0.9.57", "0.9.57")], origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "enabled"
    assert (await _probe(bus, tmp_path, "s-cleanup", "write:KEEP"))["value"] == {"marker": "KEEP"}

    async def broken_cleanup(package_id: str) -> None:
        raise OSError("simulated durable cleanup failure")

    monkeypatch.setattr(manager, "cleanup_package_data", broken_cleanup)
    bundle = store.get_bundle(BUNDLE_ID, "0.9.57")
    assert bundle is not None
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.extensions_v2.management.containers"):
        result = await containers.uninstall_container(manager, store, bundle)

    assert [report.status for report in result["reports"]] == ["SUCCESS"]
    assert store.get_bundle(BUNDLE_ID, "0.9.57") is None
    assert any(
        record.levelno == logging.WARNING
        and "durable state/store cleanup failed" in record.getMessage()
        and PACKAGE_ID in record.getMessage()
        for record in caplog.records
    )
    await manager.shutdown()


@requires_rooted_startup
async def test_gateway_bundle_tombstone_uninstall_preserves_then_cleans_state(tmp_path: Path) -> None:
    """Gateway-domain bundles are tombstoned on uninstall; durable data follows the remaining copies."""
    manager, bus = await _manager(tmp_path)
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    outcomes = await containers.install_sources(
        manager, store, [_gateway_bundle_archive(tmp_path, "example.gw-a", "1.0.0", "1.0.0")],
        origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "partial"
    assert (await _probe(bus, tmp_path, "s-gw", "write:GW"))["value"] == {"marker": "GW"}
    outcomes = await containers.install_sources(
        manager, store, [_gateway_bundle_archive(tmp_path, "example.gw-b", "1.0.0", "1.0.0")],
        origin="user", reject_installed=True,
    )
    assert outcomes[0].overall_status == "partial"

    # Uninstalling the standby bundle tombstones it and keeps the other bundle's member state.
    bundle_b = store.get_bundle("example.gw-b", "1.0.0")
    assert bundle_b is not None
    await containers.uninstall_container(manager, store, bundle_b)
    tombstone_b = store.get_bundle("example.gw-b", "1.0.0")
    assert tombstone_b is not None and tombstone_b.status == "uninstalling"
    assert _session_state_path(tmp_path / "state", "s-gw").exists()
    assert (await _probe(bus, tmp_path, "s-gw"))["value"] == {"marker": "GW"}

    # Uninstalling the last live bundle tombstones it; the earlier tombstone is not a
    # remaining copy, so the durable state and store data are cleaned up.
    bundle_a = store.get_bundle("example.gw-a", "1.0.0")
    assert bundle_a is not None
    await containers.uninstall_container(manager, store, bundle_a)
    tombstone_a = store.get_bundle("example.gw-a", "1.0.0")
    assert tombstone_a is not None and tombstone_a.status == "uninstalling"
    assert not (tmp_path / "state" / PACKAGE_ID).exists()
    assert not _store_file(tmp_path).exists()
    await manager.shutdown()
