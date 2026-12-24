# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Instance/claim state: exclusivity and startup reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
)


def test_switching_claim_demotes_every_other_instance(tmp_path: Path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="1.0.0", origin="user",
            active=False, enabled=True, domain="agentserver", status="standby",
        )
    )
    store.upsert_bundle(
        ExtensionBundleRecord(
            bundle_id="demo.bundle",
            version="1.0.0",
            origin="user",
            members=(),
            member_records=(),
            status="disabled",
            active=True,
        )
    )

    store.switch_active_instance(
        ActiveInstance(package_id="demo.pkg", version="1.0.0", kind="standalone")
    )

    assert store.get("demo.pkg", "1.0.0").active is True
    assert store.active_instance("demo.pkg").kind == "standalone"
    store.disable_instance("demo.pkg", kind="standalone", version="1.0.0")
    assert store.get("demo.pkg", "1.0.0").enabled is False
    assert store.active_instance("demo.pkg") is None


def test_get_prefers_the_newest_version_when_no_copy_is_loaded(tmp_path: Path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="1.8.4", origin="user",
            active=False, enabled=False, domain="gateway", status="disabled",
            installed_at="2026-12-02T00:03:00+00:00",
        )
    )
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="1.8.9", origin="user",
            active=False, enabled=False, domain="gateway", status="disabled",
            installed_at="2026-12-02T00:00:00+00:00",
        )
    )

    assert store.get("demo.pkg").version == "1.8.9"


def test_reconcile_claims_keeps_one_active_instance(tmp_path: Path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="1.0.0", origin="user",
            active=True, enabled=True, domain="agentserver", status="active",
        )
    )
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="2.0.0", origin="user",
            active=True, enabled=True, domain="agentserver", status="active",
        )
    )

    store.reconcile_claims()

    active = [record for record in store.packages() if record.active]
    assert len(active) == 1
    assert store.active_instance("demo.pkg") is not None


def test_bundle_status_update_clears_the_previous_error(tmp_path: Path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert_bundle(
        ExtensionBundleRecord("demo.bundle", "1.0.0", "user", status="failed", error="boom")
    )

    store.upsert_bundle(
        ExtensionBundleRecord("demo.bundle", "1.0.0", "user", status="active", error="")
    )

    record = store.get_bundle("demo.bundle", "1.0.0")
    assert record is not None and record.status == "active" and record.error == ""


@pytest.mark.parametrize("domain", ["agentserver", "gateway"])
def test_get_returns_the_last_active_version_after_disable(
    tmp_path: Path, domain: str,
) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    for version in ("1.8.8", "1.8.9"):
        store.upsert(ExtensionInstallRecord(
            package_id="demo.pkg", version=version, origin="user",
            active=False, enabled=False, domain=domain, status="disabled",
        ))
    store.switch_active_instance(ActiveInstance("demo.pkg", "1.8.8", "standalone"))
    store.disable_instance("demo.pkg", kind="standalone")

    record = store.get("demo.pkg")

    assert record is not None and record.version == "1.8.8"
    assert store.last_active_version("demo.pkg") == "1.8.8"


def test_last_active_hint_failure_does_not_fail_the_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.marketplace import extension_install_state as state_module

    store = ExtensionInstallState.for_install_dir(tmp_path / "extension_pkgs")
    store.upsert(ExtensionInstallRecord(
        package_id="demo.pkg", version="1.0.0", origin="user",
        active=False, enabled=False, domain="gateway", status="disabled",
    ))

    real_lock = state_module.portalocker.Lock

    def busy(path: object, *args: object, **kwargs: object) -> object:
        if "system_plugin_last_active" in str(path):
            raise state_module.portalocker.exceptions.LockException("busy")
        return real_lock(path, *args, **kwargs)

    monkeypatch.setattr(state_module.portalocker, "Lock", busy)

    store.switch_active_instance(ActiveInstance("demo.pkg", "1.0.0", "standalone"))

    record = store.get("demo.pkg")
    assert record is not None and record.active is True


def test_active_instance_fallback_uses_install_dir(tmp_path: Path) -> None:
    install_dir = tmp_path / "extension_pkgs"
    target = install_dir / "demo.pkg" / "1.0.0"
    target.mkdir(parents=True)
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(
        ExtensionInstallRecord(
            package_id="demo.pkg", version="1.0.0", origin="user",
            active=True, enabled=True, domain="agentserver", status="active",
        )
    )

    claim = store.active_instance("demo.pkg")

    assert claim is not None
    assert Path(claim.root) == target
    assert Path(claim.root).is_dir()
