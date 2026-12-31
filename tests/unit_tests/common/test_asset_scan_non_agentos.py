"""Ensure the asset scan monitor stays inert outside AgentOS deployments."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace

from jiuwenswarm.common import asset_scan as mod
from jiuwenswarm.common.asset_scan import (
    ASSET_KIND_SKILL,
    AssetScanService,
    ScanLedger,
    attach_asset_scan_fields,
    asset_scan_loop,
    schedule_asset_scan_reconcile,
    set_scan_service,
)


def _config(enabled: bool) -> SimpleNamespace:
    return SimpleNamespace(
        requested=enabled,
        enabled=enabled,
        effective="monitor" if enabled else "off",
        interval_seconds=60.0,
    )


class _RecordingService:
    def __init__(self, enabled: bool):
        self._cfg = _config(enabled)
        self.summary_calls = 0

    def config(self) -> SimpleNamespace:
        return self._cfg

    def get_summary(self, *args, **kwargs):
        self.summary_calls += 1
        raise AssertionError("scan summary must not be read when scanning is disabled")


class _SummaryService(_RecordingService):
    def __init__(self):
        super().__init__(enabled=True)

    def get_summary(self, *args, **kwargs):
        self.summary_calls += 1
        return {
            "requested": True,
            "enabled": True,
            "effective": "monitor",
            "scan_status": "untracked",
            "scan_reason": "baseline_not_recorded",
            "risk_level": "unknown",
            "coverage_level": "partial",
            "scanner_source": "none",
            "scan_profile": "",
            "content_hash": "",
            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
        }


def _seed_asset_scan_dir(scan_dir: Path) -> dict[str, bytes]:
    artifact = scan_dir / "publish_artifacts" / "legacy.zip"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"legacy publish artifact")
    snapshot = scan_dir / "snapshots" / "snap-old"
    snapshot.mkdir(parents=True)
    (snapshot / "payload.bin").write_bytes(b"snapshot")
    old = time.time() - 7200
    os.utime(snapshot, (old, old))
    (scan_dir / "ledger.json").write_text(
        '{"schema_version": 1, "roots": {}, "records": {}, "events": []}',
        encoding="utf-8",
    )
    return {str(path.relative_to(scan_dir)): path.read_bytes() for path in scan_dir.rglob("*") if path.is_file()}


def test_attach_disabled_returns_payload_unchanged():
    service = _RecordingService(enabled=False)
    payload = {"name": "demo-skill", "skill_type": "normal", "description": "baseline"}
    before = dict(payload)
    result = attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "demo-skill", service=service)
    assert result is payload
    assert payload == before
    assert service.summary_calls == 0

    enabled_service = _RecordingService(enabled=True)
    explicit_payload = {"name": "demo-skill", "skill_type": "normal"}
    explicit_before = dict(explicit_payload)
    explicit = attach_asset_scan_fields(
        explicit_payload, ASSET_KIND_SKILL, "demo-skill", service=enabled_service, cfg=_config(False)
    )
    assert explicit is explicit_payload
    assert explicit_payload == explicit_before
    assert enabled_service.summary_calls == 0


def test_attach_non_agentos_does_not_instantiate_global_service(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: False)
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_MODE", raising=False)
    set_scan_service(None)
    monkeypatch.setattr(
        mod,
        "get_scan_service",
        lambda: (_ for _ in ()).throw(AssertionError("scan service must not be created")),
    )
    payload = {"name": "demo-skill", "skill_type": "normal"}
    before = dict(payload)
    result = attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "demo-skill")
    assert result is payload
    assert payload == before
    assert not any(key.startswith("scan") for key in payload)


def test_attach_agentos_enabled_still_injects_scan_fields(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: True)
    service = _SummaryService()
    payload = {"name": "demo-skill", "skill_type": "normal"}
    result = attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "demo-skill", service=service)
    assert result is payload
    assert payload["scan"]["enabled"] is True
    assert payload["scan_status"] == "untracked"
    assert payload["scan_reason"] == "baseline_not_recorded"
    assert service.summary_calls == 1


def test_asset_scan_loop_non_agentos_preserves_asset_scan_state(tmp_path, monkeypatch):
    scan_dir = tmp_path / "asset_scan"
    before = _seed_asset_scan_dir(scan_dir)
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_DIR", str(scan_dir))
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: False)
    monkeypatch.setattr(
        mod,
        "get_scan_service",
        lambda: (_ for _ in ()).throw(AssertionError("scan service must not be created")),
    )
    asyncio.run(asset_scan_loop(asyncio.Event()))
    after = {str(path.relative_to(scan_dir)): path.read_bytes() for path in scan_dir.rglob("*") if path.is_file()}
    assert after == before
    assert (scan_dir / "publish_artifacts" / "legacy.zip").is_file()
    assert (scan_dir / "snapshots" / "snap-old" / "payload.bin").is_file()


def test_asset_scan_loop_non_agentos_does_not_create_asset_scan_dir(tmp_path, monkeypatch):
    scan_dir = tmp_path / "asset_scan"
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_DIR", str(scan_dir))
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: False)
    monkeypatch.setattr(
        mod,
        "get_scan_service",
        lambda: (_ for _ in ()).throw(AssertionError("scan service must not be created")),
    )
    asyncio.run(asset_scan_loop(asyncio.Event()))
    assert not scan_dir.exists()


def test_asset_scan_loop_agentos_disabled_still_cleans_legacy_publish_data(tmp_path, monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: True)
    scan_dir = tmp_path / "asset_scan"
    service = AssetScanService(
        ledger=ScanLedger(scan_dir),
        roots_provider=lambda: [],
        config_resolver=lambda: _config(False),
    )
    service.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})
    artifact = scan_dir / "publish_artifacts"
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "legacy.zip").write_bytes(b"legacy")

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(asset_scan_loop(stop, service=service))
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not service._cleanup_done:
                await asyncio.sleep(0.01)
            assert service._cleanup_done is True
            assert service.ledger.has_legacy_publish_records() is False
            assert not artifact.exists()
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())


def test_schedule_asset_scan_reconcile_non_agentos_is_inert(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: False)
    monkeypatch.setattr(
        mod,
        "get_scan_service",
        lambda: (_ for _ in ()).throw(AssertionError("scan service must not be created")),
    )
    schedule_asset_scan_reconcile("operation")
