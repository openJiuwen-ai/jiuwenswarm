"""Targeted tests for monitor-mode asset scan ledger/reconciler (Phase 1)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from jiuwenswarm.common import asset_scan as mod
from jiuwenswarm.common.asset_scan import (
    ASSET_KIND_AGENT_MCP,
    ASSET_KIND_SKILL,
    ASSET_KIND_SWARMSKILL,
    AssetScanService,
    DiscoveredAsset,
    RootSpec,
    ScanConfig,
    ScanLedger,
    ScanLimitError,
    ScannerOutcome,
    SkillScanChannel,
    SymlinkRejectedError,
    attach_asset_scan_fields,
    build_scan_zip_from_dir,
    classify_scan_outcome,
    compute_normalized_hash,
    compute_zip_normalized_hash,
    create_snapshot,
    discover_assets,
    set_scan_service,
    has_no_llm_warning,
)


def _cfg(**overrides) -> ScanConfig:
    base = dict(
        requested=True,
        enabled=True,
        effective="monitor",
        skillscan_url="",
        skillscan_token="",
        interval_seconds=0.05,
        poll_interval_seconds=0.01,
        timeout_seconds=2.0,
        max_archive_bytes=1024 * 1024,
        max_members=100,
    )
    base.update(overrides)
    return ScanConfig(**base)


def _skill_asset(tmp_path: Path, name: str = "demo-skill", kind: str = ASSET_KIND_SKILL) -> DiscoveredAsset:
    root = tmp_path / "skills"
    skill_dir = root / name
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo\ndescription: test\n---\n# demo\n", encoding="utf-8")
    (skill_dir / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    return DiscoveredAsset(
        asset_kind=kind,
        root_id="agent_skills",
        asset_id=name,
        name=name,
        path=skill_dir,
        scan_profile=mod.PROFILE_SKILL_V1,
        target_kind="skill",
    )


def _mcp_asset(tmp_path: Path, name: str = "demo-mcp") -> DiscoveredAsset:
    root = tmp_path / "mcp_local"
    pkg = root / name
    pkg.mkdir(parents=True)
    (pkg / "manifest.json").write_text(json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8")
    (pkg / "mcp.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (pkg / "README.md").write_text("# demo\n", encoding="utf-8")
    return DiscoveredAsset(
        asset_kind=ASSET_KIND_AGENT_MCP,
        root_id="mcp.local",
        asset_id=name,
        name=name,
        path=pkg,
        scan_profile=mod.PROFILE_PACKAGE_GENERIC_V1,
        target_kind="package",
    )


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ── Hashing / snapshots / limits ────────────────────────────────────────────


def test_hash_deterministic_and_excludes_generated_dirs(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    before = compute_normalized_hash(asset.path)
    assert before == compute_normalized_hash(asset.path)
    # Generated/transient directories and files are not part of the content hash.
    (asset.path / "__pycache__").mkdir()
    (asset.path / "__pycache__" / "x.pyc").write_bytes(b"cache")
    (asset.path / ".archive").mkdir()
    (asset.path / ".archive" / "v1.zip").write_bytes(b"old")
    (asset.path / "scripts" / "run.pyc").write_bytes(b"pyc")
    assert compute_normalized_hash(asset.path) == before
    # Changing a real content file changes the hash.
    (asset.path / "SKILL.md").write_text("changed\n", encoding="utf-8")
    assert compute_normalized_hash(asset.path) != before


def test_hash_rejects_symlink(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    (asset.path / "link.txt").symlink_to(asset.path / "SKILL.md")
    with pytest.raises(SymlinkRejectedError):
        compute_normalized_hash(asset.path)


def test_snapshot_isolated_from_source_changes_and_cleanup(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    snapshot = create_snapshot(asset.path, tmp_path / "snaps")
    try:
        (asset.path / "SKILL.md").write_text("mutated after snapshot\n", encoding="utf-8")
        (asset.path / "scripts" / "run.py").unlink()
        data = build_scan_zip_from_dir(snapshot)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            assert "SKILL.md" in names
            assert "scripts/run.py" in names
            assert zf.read("SKILL.md") == b"---\nname: demo\ndescription: test\n---\n# demo\n"
    finally:
        import shutil

        shutil.rmtree(snapshot, ignore_errors=True)


def test_archive_limits_enforced(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    with pytest.raises(ScanLimitError):
        build_scan_zip_from_dir(asset.path, max_members=1)
    with pytest.raises(ScanLimitError):
        build_scan_zip_from_dir(asset.path, max_archive_bytes=10)


def test_zip_normalized_hash_equivalence_and_symlink_rejection():
    a = _make_zip({"SKILL.md": b"hello", "sub/x.py": b"x"})
    b = _make_zip({"sub/x.py": b"x", "SKILL.md": b"hello"})
    assert compute_zip_normalized_hash(a) == compute_zip_normalized_hash(b)
    # Symlink entry in zip is rejected.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, b"SKILL.md")
    with pytest.raises(SymlinkRejectedError):
        compute_zip_normalized_hash(buf.getvalue())


# ── Discovery (narrowed scope) ───────────────────────────────────────────────


def test_discover_assets_only_skill_swarmskill_and_mcp(tmp_path: Path):
    skills_root = tmp_path / "skills"
    (skills_root / "plain").mkdir(parents=True)
    (skills_root / "plain" / "SKILL.md").write_text("plain", encoding="utf-8")
    swarm = skills_root / "team"
    (swarm / ".codex" / "skills" / "member").mkdir(parents=True)
    (swarm / "SKILL.md").write_text("---\nname: team\nkind: swarm-skill\n---\n", encoding="utf-8")
    (swarm / ".codex" / "skills" / "member" / "SKILL.md").write_text("m", encoding="utf-8")
    (skills_root / "not-a-skill").mkdir()
    (skills_root / "not-a-skill" / "README.md").write_text("x", encoding="utf-8")
    discovered = discover_assets(RootSpec("agent_skills", skills_root, "skill_dirs"))
    kinds = {a.asset_id: a.asset_kind for a in discovered}
    assert kinds == {"plain": ASSET_KIND_SKILL, "team": ASSET_KIND_SWARMSKILL}

    mcp_root = tmp_path / "mcp_local"
    for name in ("pkg-a", "empty"):
        (mcp_root / name).mkdir(parents=True)
    (mcp_root / "pkg-a" / "manifest.json").write_text("{}", encoding="utf-8")
    mcp_assets = discover_assets(RootSpec("mcp.local", mcp_root, "mcp_package_dirs"))
    assert [(a.asset_id, a.asset_kind, a.target_kind) for a in mcp_assets] == [
        ("pkg-a", ASSET_KIND_AGENT_MCP, "package")
    ]

    # MCP bundled skills are scanned as skills and carry parent agent-mcp.
    bundled_root = tmp_path / "mcp" / "skills"
    (bundled_root / "mcp-a" / "helper").mkdir(parents=True)
    (bundled_root / "mcp-a" / "helper" / "SKILL.md").write_text("h", encoding="utf-8")
    bundled = discover_assets(RootSpec("mcp_bundled_skills", bundled_root, "mcp_skill_dirs"))
    assert [(a.asset_kind, a.asset_id, a.parent_asset_id) for a in bundled] == [
        (ASSET_KIND_SKILL, "mcp-a:helper", "mcp-a")
    ]


def test_supported_kinds_exclude_other_plugin_assets():
    assert mod.SUPPORTED_ASSET_KINDS == frozenset({"skill", "swarmskill", "agent-mcp"})
    assert "agent-plugin" not in mod.SUPPORTED_ASSET_KINDS
    assert "agent-template" not in mod.SUPPORTED_ASSET_KINDS
    assert "agent-group" not in mod.SUPPORTED_ASSET_KINDS
    assert "system-plugin" not in mod.SUPPORTED_ASSET_KINDS
    assert "app" not in mod.SUPPORTED_ASSET_KINDS


# ── Fail-closed classification ───────────────────────────────────────────────


def test_no_llm_warning_is_degraded_not_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {
        "scan_id": "s-1",
        "status": "completed",
        "overall_risk_level": "none",
        "risks": [],
        "audit_log": [
            {"stage": "llm_discovery", "level": "warning", "message": "no LLM client configured; skipping discovery"},
            {"stage": "llm_tp4", "level": "warning", "message": "no LLM client configured; skipping TP4 check"},
        ],
    }
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload, scan_id="s-1"), _cfg())
    assert fields["status"] == "degraded"
    assert fields["status"] != "passed"
    assert fields["scan_reason"] == "llm_degraded_no_llm_warning"
    assert fields["coverage_level"] == "partial"
    assert has_no_llm_warning(payload)


def test_clean_completed_skill_v1_is_passed_but_package_generic_is_observed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {
        "scan_id": "s-2",
        "status": "completed",
        "overall_risk_level": "none",
        "risks": [],
        "audit_log": [],
        "flow_used": "skill_flow",
    }
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
    assert fields["status"] == "passed"
    assert fields["scan_reason"] == "scanner_explicit_passed"
    assert fields["risk_level"] == "none"
    assert fields["coverage_level"] == "full_for_profile"
    assert fields["flow_used"] == "skill_flow"

    package = _mcp_asset(tmp_path)
    pkg_fields = classify_scan_outcome(package, ScannerOutcome(source="rest", payload=payload), _cfg())
    assert pkg_fields["status"] == "generic_observed"
    assert pkg_fields["scan_reason"] == "overall_risk_none_not_passed"
    assert pkg_fields["coverage_level"] == "partial"


def test_missing_unknown_or_failed_never_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    cfg = _cfg()
    for payload, expected in [
        ({"status": "completed", "risks": []}, "degraded"),
        ({"status": "completed", "overall_risk_level": "unknown", "risks": []}, "degraded"),
        ({"status": "failed", "error": "boom"}, "failed"),
    ]:
        fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), cfg)
        assert fields["status"] == expected
        assert fields["status"] != "passed"
    unavailable = classify_scan_outcome(
        asset, ScannerOutcome(source="none", unavailable=True, error="skillscan_not_configured"), cfg
    )
    assert unavailable["status"] == "unavailable"
    failed = classify_scan_outcome(asset, ScannerOutcome(source="none", unavailable=False, error="http_413"), cfg)
    assert failed["status"] == "failed"


def test_findings_preserved_with_risk_level_and_summary(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {
        "scan_id": "s-3",
        "status": "completed",
        "overall_risk_level": "high",
        "risks": [
            {"rule_id": "R1", "severity": "high", "risk_point": "suspicious script", "file_path": "scripts/run.py"},
            {"rule_id": "R2", "severity": "low", "risk_point": "info leak", "file_path": "SKILL.md"},
        ],
    }
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload, scan_id="s-3"), _cfg())
    assert fields["status"] == "finding_present"
    assert fields["risk_level"] == "high"
    assert fields["findings_summary"]["count"] == 2
    assert fields["findings_summary"]["by_severity"] == {"high": 1, "low": 1}
    assert fields["audit_ref"] == "s-3"


def test_warning_with_findings_still_degrades_coverage(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {
        "status": "completed",
        "overall_risk_level": "medium",
        "risks": [{"rule_id": "R", "severity": "medium"}],
        "audit_log": [{"message": "no LLM client configured; skipping discovery"}],
    }
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
    assert fields["status"] == "finding_present"
    assert fields["coverage_level"] == "partial"


def test_real_skillscan_completed_clean_is_passed_and_fake_passed_status_fails_closed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    real_payload = {
        "scan_id": "s-real",
        "status": "completed",
        "overall_risk_level": "none",
        "risks": [],
        "audit_log": [{"stage": "regex_txt", "level": "info", "message": "ok"}],
        "flow_used": "skill_v1_flow",
    }
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=real_payload), _cfg())
    assert fields["status"] == "passed"
    assert fields["risk_level"] == "none"

    # The real ScanResult contract has no "passed" status; unknown statuses are
    # fail-closed rather than promoted.
    fake_payload = {"status": "passed", "overall_risk_level": "none", "risks": []}
    fake_fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=fake_payload), _cfg())
    assert fake_fields["status"] == "degraded"
    assert fake_fields["scan_reason"] == "scanner_status_unrecognized:passed"


# ── Config gating: only AgentOS deployment ───────────────────────────────────


def test_config_defaults_off_outside_agentos_and_on_inside_agentos(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: False)
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_MODE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    cfg = mod.resolve_scan_config()
    assert cfg.requested is False and cfg.enabled is False and cfg.effective == "off"

    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_MODE", "monitor")
    cfg = mod.resolve_scan_config()
    assert cfg.requested is True and cfg.enabled is False and cfg.effective == "off"

    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: True)
    cfg = mod.resolve_scan_config()
    assert cfg.requested is True and cfg.enabled is True and cfg.effective == "monitor"

    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_MODE", "off")
    cfg = mod.resolve_scan_config()
    assert cfg.enabled is False and cfg.effective == "off"


# ── Reconciler state machine ─────────────────────────────────────────────────


def _service(tmp_path: Path, roots: list[RootSpec], scanner, cfg: ScanConfig | None = None):
    cfg = cfg or _cfg()
    return AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        roots_provider=lambda: roots,
        config_resolver=lambda: cfg,
        scanner=scanner,
    )


def test_reconcile_disabled_does_nothing(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    calls = []
    svc = _service(
        tmp_path,
        [RootSpec("agent_skills", asset.path.parent, "skill_dirs")],
        lambda *_: calls.append(1) or {"status": "passed", "overall_risk_level": "none", "risks": []},
        cfg=_cfg(requested=True, enabled=False, effective="off"),
    )
    counts = asyncio.run(svc.reconcile("manual", wait=True))
    assert counts["enabled"] is False
    assert calls == []
    assert svc.ledger.snapshot()["records"] == {}


def test_baseline_then_new_asset_scan_then_hash_change_scan(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return {"status": "completed", "overall_risk_level": "none", "risks": [], "scan_id": f"id-{len(calls)}"}

    svc = _service(tmp_path, [root], scanner)
    first = asyncio.run(svc.reconcile("startup", wait=True))
    assert first["baseline"] == 1 and first["scheduled"] == 0
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["status"] == "untracked"
    assert rec["risk_level"] == "unknown"
    assert calls == []

    # Existing stock asset unchanged: never scanned.
    second = asyncio.run(svc.reconcile("operation", wait=True))
    assert second["unchanged"] == 1 and second["scheduled"] == 0 and calls == []

    # New asset after baseline is pending -> scanned (monitor only, not passed).
    _skill_asset(tmp_path, name="new-skill")
    # _skill_asset already wrote new-skill under same root; reconcile
    third = asyncio.run(svc.reconcile("operation", wait=True))
    assert third["scheduled"] == 1 and calls == ["new-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
    assert rec["status"] == "passed"
    assert rec["risk_level"] == "none"

    # Content hash change on baseline stock asset triggers scan.
    (asset.path / "SKILL.md").write_text("changed", encoding="utf-8")
    fourth = asyncio.run(svc.reconcile("operation", wait=True))
    assert fourth["scheduled"] == 1
    assert calls == ["new-skill", "demo-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["status"] == "passed"
    assert rec["content_hash"] == compute_normalized_hash(asset.path)


def test_reconcile_scans_swarm_skill_and_mcp_package_end_to_end(tmp_path: Path):
    llama = _skill_asset(tmp_path, name="llama", kind=ASSET_KIND_SWARMSKILL)
    (llama.path / "SKILL.md").write_text("---\nname: llama\nkind: swarm-skill\n---\n", encoding="utf-8")
    mcp = _mcp_asset(tmp_path)
    roots = [
        RootSpec("agent_skills", llama.path.parent, "skill_dirs"),
        RootSpec("mcp.local", mcp.path.parent, "mcp_package_dirs"),
    ]
    seen: list[tuple[str, str, str]] = []

    async def scanner(asset, archive_bytes, cfg):
        seen.append((asset.asset_kind, asset.asset_id, asset.target_kind))
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            assert "SKILL.md" in zf.namelist() or "manifest.json" in zf.namelist()
        return {
            "status": "completed",
            "overall_risk_level": "high",
            "risks": [{"rule_id": "R", "severity": "high", "risk_point": "x"}],
        }

    svc = _service(tmp_path, roots, scanner)
    asyncio.run(svc.reconcile("startup", wait=True))  # baseline both
    # Add a second MCP package (new asset) then scan both new assets in one go.
    _mcp_asset(tmp_path, name="b-mcp")
    (llama.path / "SKILL.md").write_text("---\nname: llama\nkind: swarm-skill\nversion: 2\n---\n", encoding="utf-8")
    counts = asyncio.run(svc.reconcile("operation", wait=True))
    assert counts["scheduled"] == 2
    assert set(seen) == {
        (ASSET_KIND_SWARMSKILL, "llama", "skill"),
        (ASSET_KIND_AGENT_MCP, "b-mcp", "package"),
    }
    rec = svc.ledger.get_record(ASSET_KIND_AGENT_MCP, "mcp.local", "b-mcp")
    assert rec["status"] == "finding_present" and rec["risk_level"] == "high"


def test_reconcile_symlink_rejected_no_scan(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    (asset.path / "bad-link").symlink_to(asset.path / "SKILL.md")
    calls = []
    svc = _service(
        tmp_path,
        [RootSpec("agent_skills", asset.path.parent, "skill_dirs")],
        lambda *_: calls.append(1) or {"status": "passed", "overall_risk_level": "none", "risks": []},
    )
    counts = asyncio.run(svc.reconcile("startup", wait=True))
    assert counts["rejected"] == 1
    assert calls == []
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["status"] == "failed"
    assert rec["scan_reason"].startswith("symlink_rejected")


def test_scan_limit_failure_recorded_not_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(
        tmp_path,
        [root],
        lambda *_: {"status": "passed", "overall_risk_level": "none", "risks": []},
        cfg=_cfg(max_members=1),
    )
    asyncio.run(svc.reconcile("startup", wait=True))
    # Trigger scan via new asset.
    _skill_asset(tmp_path, name="too-big")
    asyncio.run(svc.reconcile("operation", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "too-big")
    assert rec["status"] == "failed"
    assert rec["scan_reason"] == "too_many_members"


def test_unavailable_scanner_recorded_and_no_exception(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    cfg = _cfg(skillscan_url="")
    channel = SkillScanChannel(cli_probe=lambda: False)
    svc = AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        channel=channel,
        roots_provider=lambda: [root],
        config_resolver=lambda: cfg,
    )
    asyncio.run(svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="fresh")
    asyncio.run(svc.reconcile("operation", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["status"] == "unavailable"
    assert rec["scanner_source"] == "none"


def test_concurrent_reconcile_is_single_flight_and_ledger_atomic(tmp_path: Path):
    assets = [_skill_asset(tmp_path, name=f"s{i}") for i in range(3)]
    root = RootSpec("agent_skills", assets[0].path.parent, "skill_dirs")
    calls = []

    async def scanner(asset, archive_bytes, cfg):
        calls.append(asset.asset_id)
        await asyncio.sleep(0.05)
        return {"status": "completed", "overall_risk_level": "none", "risks": []}

    svc = _service(tmp_path, [root], scanner)

    async def run():
        await svc.reconcile("startup", wait=True)
        _skill_asset(tmp_path, name="new-a")
        _skill_asset(tmp_path, name="new-b")
        results = await asyncio.gather(
            svc.reconcile("operation"),
            svc.reconcile("operation"),
            svc.reconcile("operation"),
        )
        await svc.wait_idle()
        return results

    counts = asyncio.run(run())
    assert sum(item["scheduled"] for item in counts) == 2
    assert sorted(calls) == ["new-a", "new-b"]
    raw = json.loads(svc.ledger.path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert len(raw["records"]) == 5


# ── REST / CLI channel ───────────────────────────────────────────────────────


def test_rest_channel_uploads_polls_and_maps_none_to_generic_observed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    archive = _make_zip({"SKILL.md": b"hello"})
    requests: list[tuple[str, str]] = []
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-42", "status": "running"})
        assert request.url.path == "/scans/scan-42"
        polls["n"] += 1
        if polls["n"] == 1:
            return httpx.Response(200, json={"scan_id": "scan-42", "status": "running", "risks": None})
        return httpx.Response(
            200,
            json={
                "scan_id": "scan-42",
                "status": "completed",
                "overall_risk_level": "none",
                "risks": [],
                "audit_log": [{"message": "no LLM client configured; skipping discovery"}],
            },
        )

    channel = SkillScanChannel(
        http_transport=httpx.MockTransport(handler), cli_probe=lambda: False
    )
    outcome = asyncio.run(channel.scan(asset, archive, _cfg(skillscan_url="http://scanner.local")))
    assert outcome.source == "rest"
    assert outcome.scan_id == "scan-42"
    assert requests[0] == ("POST", "/scans")
    assert ("GET", "/scans/scan-42") in requests
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "degraded"


def test_rest_package_endpoint_and_fatal_http_status(tmp_path: Path):
    asset = _mcp_asset(tmp_path)
    archive = _make_zip({"manifest.json": b"{}", "mcp.json": b"{}"})
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(413, json={"detail": "too large"})

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler), cli_probe=lambda: False)
    outcome = asyncio.run(channel.scan(asset, archive, _cfg(skillscan_url="http://scanner.local")))
    assert seen_paths == ["/package-scans"]
    assert outcome.source == "none"
    assert outcome.unavailable is False
    assert "http_413" in (outcome.error or "")
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "failed"


def test_rest_connection_error_without_cli_is_unavailable(tmp_path: Path):
    asset = _skill_asset(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler), cli_probe=lambda: False)
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    assert outcome.source == "none"
    assert outcome.unavailable is True
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "unavailable"


def test_cli_fallback_probe_sanitizes_env_and_parses_json(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    marker = tmp_path / "marker.json"
    script = tmp_path / "fake_cli.py"
    script.write_text(
        "import json, os, sys\n"
        f"MARKER = {str(marker)!r}\n"
        "if '--version' in sys.argv:\n"
        "    print('fake 0.1'); raise SystemExit(0)\n"
        "leaked = any(k in os.environ for k in ('JIUWENSWARM_SKILLSCAN_TOKEN', 'API_KEY', 'OPENAI_API_KEY'))\n"
        "print(json.dumps({'status': 'completed', 'overall_risk_level': 'critical' if leaked else 'none',"
        " 'risks': ([{'rule_id': 'LEAK', 'severity': 'critical'}] if leaked else []),"
        " 'args': sys.argv[1:3]}))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JIUWENSWARM_SKILLSCAN_TOKEN", "supersecret")
    monkeypatch.setenv("API_KEY", "plainsecret")
    channel = SkillScanChannel(
        cli_probe=lambda: True,
        cli_command=[sys.executable, str(script)],
    )
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="")))
    assert outcome.source == "cli"
    assert outcome.payload["overall_risk_level"] == "none"
    assert outcome.payload["args"][0] == "skill"


def test_rest_failure_falls_back_to_cli_when_available(tmp_path: Path):
    asset = _skill_asset(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "down"})

    script = tmp_path / "fake_cli.py"
    script.write_text(
        "import json, sys\n"
        "if '--version' in sys.argv: print('v'); raise SystemExit(0)\n"
        "print(json.dumps({'status':'completed','overall_risk_level':'low',"
        "'risks':[{'rule_id':'L','severity':'low'}]}))\n",
        encoding="utf-8",
    )
    channel = SkillScanChannel(
        http_transport=httpx.MockTransport(handler),
        cli_probe=lambda: True,
        cli_command=[sys.executable, str(script)],
    )
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    assert outcome.source == "cli"
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "finding_present"


# ── Publish artifact scanning ────────────────────────────────────────────────


def test_publish_artifact_scan_uses_actual_zip_hash_and_monitor_status(tmp_path: Path):
    seen_bytes: list[bytes] = []

    async def scanner(asset, archive_bytes, cfg):
        seen_bytes.append(archive_bytes)
        return {"status": "completed", "overall_risk_level": "none", "risks": []}

    svc = _service(tmp_path, [], scanner)
    artifact = _make_zip({"SKILL.md": b"publish me", "extra/file.txt": b"data"})
    summary = asyncio.run(
        svc.scan_artifact(
            asset_kind="skill",
            asset_id="pub-skill@1.0.0",
            name="pub-skill",
            artifact_bytes=artifact,
            source_artifact_sha256="abc123",
            version="1.0.0",
        )
    )
    assert seen_bytes == [artifact]
    assert summary["scan_status"] == "passed"
    assert summary["risk_level"] == "none"
    rec = svc.ledger.get_record("skill", "publish", "pub-skill@1.0.0")
    assert rec["source_artifact_sha256"] == "abc123"
    assert rec["content_hash"] == compute_zip_normalized_hash(artifact)
    assert rec["version"] == "1.0.0"


def test_publish_artifact_scan_rejects_oversize_and_unsupported_kind(tmp_path: Path):
    calls = []

    async def scanner(asset, archive_bytes, cfg):
        calls.append(asset.asset_kind)
        return {"status": "passed", "overall_risk_level": "none", "risks": []}

    svc = _service(tmp_path, [], scanner, cfg=_cfg(max_archive_bytes=8))
    summary = asyncio.run(
        svc.scan_artifact(
            asset_kind="skill",
            asset_id="big@1",
            name="big",
            artifact_bytes=b"0123456789",
            source_artifact_sha256="h",
        )
    )
    assert summary["scan_status"] == "failed"
    assert summary["scan_reason"] == "archive_too_large"
    assert calls == []

    # Unsupported asset kinds are never scanned (narrowed scope).
    svc2 = _service(tmp_path, [], scanner)
    out = asyncio.run(
        svc2.scan_artifact(
            asset_kind="app",
            asset_id="x@1",
            name="x",
            artifact_bytes=_make_zip({"a": b"b"}),
            source_artifact_sha256="h",
        )
    )
    assert out["scan_status"] == "untracked"
    assert calls == []


# ── API attachment helper ────────────────────────────────────────────────────


def test_attach_scan_fields_and_disabled_shape(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    cfg = _cfg(requested=True, enabled=False, effective="off")
    svc = _service(tmp_path, [root], lambda *_: None, cfg=cfg)
    set_scan_service(svc)
    try:
        payload = {"name": "demo-skill", "skill_type": "normal"}
        attach_asset_scan_fields(payload, "skill", "demo-skill", root_ids=("agent_skills",))
        assert payload["scan"]["requested"] is True
        assert payload["scan"]["enabled"] is False
        assert payload["scan"]["effective"] == "off"
        assert payload["scan"]["scan_status"] == "untracked"
        assert payload["scan_status"] == "untracked"
        assert payload["scan_reason"] == "scan_monitor_disabled"
        assert payload["scan_risk_level"] == "unknown"
    finally:
        set_scan_service(None)


# ── Review P1 regression coverage ────────────────────────────────────────────


def _clean_payload(scan_id: str = "scan-clean") -> dict:
    return {
        "scan_id": scan_id,
        "status": "completed",
        "overall_risk_level": "none",
        "risks": [],
        "audit_log": [{"stage": "regex_txt", "level": "info", "message": "ok"}],
        "flow_used": "skill_v1_clean_flow",
    }


def test_rest_and_cli_real_contract_clean_skill_is_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-real", "status": "running"})
        return httpx.Response(200, json=_clean_payload("scan-real"))

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler), cli_probe=lambda: False)
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local")))
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "passed"
    assert fields["flow_used"] == "skill_v1_clean_flow"

    script = tmp_path / "clean_cli.py"
    script.write_text(
        "import json, sys\n"
        "if '--version' in sys.argv: print('v'); raise SystemExit(0)\n"
        "print(json.dumps({'scan_id':'cli-real','status':'completed','overall_risk_level':'none',"
        "'risks':[],'audit_log':[{'stage':'regex_txt','level':'info','message':'ok'}],"
        "'flow_used':'skill_cli_clean'}))\n",
        encoding="utf-8",
    )
    cli_channel = SkillScanChannel(cli_probe=lambda: True, cli_command=[sys.executable, str(script)])
    cli_outcome = asyncio.run(cli_channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="")))
    cli_fields = classify_scan_outcome(asset, cli_outcome, _cfg())
    assert cli_outcome.source == "cli"
    assert cli_fields["status"] == "passed"
    assert cli_fields["flow_used"] == "skill_cli_clean"

    package = _mcp_asset(tmp_path)
    pkg_outcome = asyncio.run(channel.scan(package, _make_zip({"manifest.json": b"{}"}), _cfg(skillscan_url="http://scanner.local")))
    assert classify_scan_outcome(package, pkg_outcome, _cfg())["status"] == "generic_observed"


def test_mcp_registry_scan_guard_exception_does_not_break_api(monkeypatch):
    import types

    # Unit env lacks the optional e2a dependency; provide the provider domain
    # constant needed only for registry's common-provider self-registration.
    if "e2a" not in sys.modules:
        e2a_pkg = types.ModuleType("e2a")
        provider_domains = types.ModuleType("e2a.provider_domains")
        provider_domains.PROVIDER_DOMAIN_MCP_REGISTRY = "mcp_registry_test"
        sys.modules["e2a"] = e2a_pkg
        sys.modules["e2a.provider_domains"] = provider_domains
    from jiuwenswarm.server.runtime.mcp import registry

    def boom(*args, **kwargs):
        raise RuntimeError("scan ledger broken")

    monkeypatch.setattr(mod, "attach_asset_scan_fields", boom)
    payload = {"name": "demo-mcp", "display_name": "Demo"}
    result = registry._attach_mcp_scan_fields(payload, "demo-mcp")
    assert result is payload
    assert result == {"name": "demo-mcp", "display_name": "Demo"}


def test_nested_metadata_dirs_are_hashed_and_snapshotted_but_root_metadata_is_ignored(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    before = compute_normalized_hash(asset.path)
    (asset.path / "node_modules").mkdir()
    (asset.path / "node_modules" / "root-only.js").write_text("ignored\n", encoding="utf-8")
    assert compute_normalized_hash(asset.path) == before

    nested = asset.path / "scripts" / "node_modules" / "pkg"
    nested.mkdir(parents=True)
    (nested / "index.js").write_text("console.log('nested')\n", encoding="utf-8")
    after_nested = compute_normalized_hash(asset.path)
    assert after_nested != before

    (asset.path / "scripts" / ".venv" / "bin").mkdir(parents=True)
    (asset.path / "scripts" / ".venv" / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (asset.path / "scripts" / "staging" / "nested").mkdir(parents=True)
    (asset.path / "scripts" / "staging" / "nested" / "payload.sh").write_text("echo hi\n", encoding="utf-8")
    after_more = compute_normalized_hash(asset.path)
    assert after_more != after_nested
    # Root-level staging is metadata and excluded.
    root_staging = asset.path / "staging" / "root-only.txt"
    root_staging.parent.mkdir(parents=True)
    root_staging.write_text("ignored\n", encoding="utf-8")
    assert compute_normalized_hash(asset.path) == after_more

    snapshot = create_snapshot(asset.path, tmp_path / "snaps")
    try:
        data = build_scan_zip_from_dir(snapshot)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
        assert "scripts/node_modules/pkg/index.js" in names
        assert "scripts/.venv/bin/tool" in names
        assert "scripts/staging/nested/payload.sh" in names
        assert "node_modules/root-only.js" not in names  # root-level metadata is excluded
        assert "staging/root-only.txt" not in names
    finally:
        import shutil

        shutil.rmtree(snapshot, ignore_errors=True)


def test_reconcile_binds_result_hash_to_immutable_snapshot_not_active_dir(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    asyncio.run(svc.reconcile("startup", wait=True))

    # Change source to B (hash triggers a scan), but mutate it to C right
    # before snapshot copy: the scan and record must bind to snapshot C.
    (asset.path / "SKILL.md").write_text("content B\n", encoding="utf-8")
    original_snapshot = mod.create_snapshot

    def racing_snapshot(source_dir: Path, snapshot_root: Path) -> Path:
        (asset.path / "SKILL.md").write_text("content C\n", encoding="utf-8")
        return original_snapshot(source_dir, snapshot_root)

    monkeypatch.setattr(mod, "create_snapshot", racing_snapshot)
    counts = asyncio.run(svc.reconcile("operation", wait=True))
    assert counts["scheduled"] == 1
    expected_c = compute_normalized_hash(asset.path)
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["content_hash"] == expected_c
    assert rec["status"] == "passed"


def test_reconcile_scan_mutation_a_to_b_to_a_does_not_attach_old_hash(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []
    state = {"n": 0}

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        state["n"] += 1
        if state["n"] == 1:
            # Scan snapshot is content B; mutate source B -> A during scan.
            (asset.path / "SKILL.md").write_text("---\nname: demo\ndescription: test\n---\n# demo\n", encoding="utf-8")
        return _clean_payload(f"s-{state['n']}")

    svc = _service(tmp_path, [root], scanner)
    asyncio.run(svc.reconcile("startup", wait=True))
    (asset.path / "SKILL.md").write_text("content B\n", encoding="utf-8")
    hash_b = compute_normalized_hash(asset.path)
    counts = asyncio.run(svc.reconcile("operation", wait=True))
    assert counts["scheduled"] == 1 and calls == ["demo-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["content_hash"] == hash_b
    # Source is now A again; B's scan result must not be reused for A.
    next_counts = asyncio.run(svc.reconcile("operation", wait=True))
    assert next_counts["scheduled"] == 1
    assert calls == ["demo-skill", "demo-skill"]
    rec2 = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec2["content_hash"] == compute_normalized_hash(asset.path)


def test_failed_scan_retries_with_backoff_and_cap(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[int] = []
    outcomes = [
        {"status": "failed", "error": "temporary-1"},
        {"status": "failed", "error": "temporary-2"},
        {"status": "failed", "error": "temporary-3"},
    ]

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(1)
        return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

    cfg = _cfg(retry_base_seconds=10.0, retry_max_seconds=25.0, retry_max_attempts=3, timeout_seconds=2.0)
    svc = _service(tmp_path, [root], scanner, cfg=cfg)
    asyncio.run(svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="fresh")
    first = asyncio.run(svc.reconcile("operation", wait=True))
    assert first["scheduled"] == 1 and calls == [1]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["status"] == "failed"
    assert rec["retry_count"] == 1 and rec["retry_exhausted"] is False
    assert rec["next_retry_at"]
    delay1 = float(rec["next_retry_at_ts"]) - time.time()
    assert 5.0 < delay1 <= 10.5

    # Not due yet: unchanged without a scan call.
    not_due = asyncio.run(svc.reconcile("operation", wait=True))
    assert not_due["scheduled"] == 0 and calls == [1]

    # Force due -> retry #2 gets 20s backoff.
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "fresh", {"next_retry_at_ts": time.time() - 1})
    second = asyncio.run(svc.reconcile("operation", wait=True))
    assert second["scheduled"] == 1 and calls == [1, 1]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["retry_count"] == 2
    delay2 = float(rec["next_retry_at_ts"]) - time.time()
    assert 15.0 < delay2 <= 20.5

    # Retry #3 hits max attempts and caps the backoff at retry_max_seconds (25).
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "fresh", {"next_retry_at_ts": time.time() - 1})
    third = asyncio.run(svc.reconcile("operation", wait=True))
    assert third["scheduled"] == 1 and calls == [1, 1, 1]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["retry_count"] == 3 and rec["retry_exhausted"] is True
    assert rec["next_retry_at"] == "" and rec["next_retry_at_ts"] == 0.0

    # Exhausted: unchanged content is not retried forever.
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "fresh", {"retry_exhausted": False, "next_retry_at_ts": time.time() - 1})
    fourth = asyncio.run(svc.reconcile("operation", wait=True))
    assert fourth["scheduled"] == 0 and calls == [1, 1, 1]


def test_degraded_and_unavailable_scans_are_retried(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")

    degraded_svc = _service(
        tmp_path / "deg",
        [root],
        lambda *_: {"status": "completed", "overall_risk_level": "none", "risks": [],
                    "audit_log": [{"message": "no LLM client configured"}]},
        cfg=_cfg(retry_base_seconds=0.0, retry_max_attempts=3),
    )
    asyncio.run(degraded_svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="deg-new")
    asyncio.run(degraded_svc.reconcile("operation", wait=True))
    rec = degraded_svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "deg-new")
    assert rec["status"] == "degraded" and rec["retry_count"] == 1 and not rec["retry_exhausted"]
    # retry_base=0 => next retry is immediately due (same content is retried)
    counts = asyncio.run(degraded_svc.reconcile("operation", wait=True))
    assert counts["scheduled"] == 1

    unavailable_svc = AssetScanService(
        ledger=ScanLedger(tmp_path / "unavail"),
        channel=SkillScanChannel(cli_probe=lambda: False),
        roots_provider=lambda: [RootSpec("agent_skills", asset.path.parent, "skill_dirs")],
        config_resolver=lambda: _cfg(retry_base_seconds=0.0, retry_max_attempts=3),
    )
    asyncio.run(unavailable_svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="unavail-new")
    asyncio.run(unavailable_svc.reconcile("operation", wait=True))
    rec = unavailable_svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "unavail-new")
    assert rec["status"] == "unavailable" and rec["retry_count"] == 1 and not rec["retry_exhausted"]


def test_publish_scan_is_queued_pending_and_returns_immediately(tmp_path: Path):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_scanner(asset, archive_bytes, cfg):
        started.set()
        await release.wait()
        return _clean_payload("pub-bg")

    svc = _service(tmp_path, [], slow_scanner)

    async def run():
        t0 = time.monotonic()
        summary = await svc.enqueue_publish_artifact_scan(
            asset_kind="skill",
            asset_id="pub-bg@1.0.0",
            name="pub-bg",
            artifact_bytes=_make_zip({"SKILL.md": b"bg"}),
            source_artifact_sha256="bg-sha",
            version="1.0.0",
        )
        elapsed = time.monotonic() - t0
        await asyncio.wait_for(started.wait(), timeout=1.0)
        pending_summary = svc.get_summary("skill", "pub-bg@1.0.0", root_ids=["publish"])
        release.set()
        await svc.wait_idle(timeout=2.0)
        final_summary = svc.get_summary("skill", "pub-bg@1.0.0", root_ids=["publish"])
        return summary, elapsed, pending_summary, final_summary

    summary, elapsed, pending_summary, final_summary = asyncio.run(run())
    assert elapsed < 0.3
    assert summary["scan_status"] == "pending"
    assert summary["scan_reason"] == "publish_artifact_pending"
    assert pending_summary["scan_status"] == "pending"
    assert final_summary["scan_status"] == "passed"
    assert final_summary["risk_level"] == "none"


def test_reconcile_keeps_event_loop_heartbeat_and_batches_ledger_writes(tmp_path: Path, monkeypatch):
    assets = [_skill_asset(tmp_path, name=f"hb-{i}") for i in range(4)]
    root = RootSpec("agent_skills", assets[0].path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    svc.ledger.mark_root_initialized("agent_skills")
    writes = {"n": 0}
    original_write = svc.ledger._write_locked

    def counting_write(data):
        writes["n"] += 1
        return original_write(data)

    monkeypatch.setattr(svc.ledger, "_write_locked", counting_write)
    original_hash = mod.compute_normalized_hash

    def slow_hash(path):
        time.sleep(0.04)
        return original_hash(path)

    monkeypatch.setattr(mod, "compute_normalized_hash", slow_hash)

    async def run():
        ticks = {"n": 0}
        stop = asyncio.Event()

        async def heartbeat():
            while not stop.is_set():
                ticks["n"] += 1
                await asyncio.sleep(0.01)

        hb = asyncio.create_task(heartbeat())
        try:
            counts = await svc.reconcile("operation", wait=True)
            await svc.wait_idle()
        finally:
            stop.set()
            await hb
        return counts, ticks["n"]

    counts, ticks = asyncio.run(run())
    assert counts["scheduled"] == 4
    assert ticks >= 10, f"event loop was blocked during reconcile: ticks={ticks}"
    # One batch write for all pending records in reconcile + one coalesced
    # completion flush, not O(N) whole-ledger rewrites.
    assert writes["n"] <= 2, writes


def test_schedule_reconcile_coalesces_burst_and_works_from_worker_thread(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())

    async def run():
        await svc.reconcile("startup", wait=True)
        await svc.wait_idle()
        calls: list[str] = []
        started = asyncio.Event()
        release = asyncio.Event()
        original = svc.reconcile

        async def wrapped(trigger: str = "manual", **kwargs):
            calls.append(trigger)
            if len(calls) == 1:
                started.set()
                await release.wait()
            return await original(trigger, **kwargs)

        svc.reconcile = wrapped  # type: ignore[method-assign]
        svc.schedule_reconcile("operation")
        await asyncio.wait_for(started.wait(), timeout=1.0)
        for _ in range(5):
            svc.schedule_reconcile("operation")
        release.set()
        await svc.wait_idle(timeout=2.0)
        merged_calls = list(calls)

        # Worker-thread trigger uses the stored loop via call_soon_threadsafe.
        await asyncio.to_thread(svc.schedule_reconcile, "thread-op")
        await svc.wait_idle(timeout=2.0)
        return merged_calls, calls

    merged_calls, all_calls = asyncio.run(run())
    assert len(merged_calls) == 2, merged_calls
    assert all_calls[-1] == "thread-op"


def test_baseline_hash_failure_does_not_initialize_root_and_recovers(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls = []
    svc = _service(tmp_path, [root], lambda *_: calls.append(1) or _clean_payload())
    original_hash = mod.compute_normalized_hash

    def deny_once(path):
        if Path(path) == asset.path:
            raise PermissionError("temporarily denied")
        return original_hash(path)

    monkeypatch.setattr(mod, "compute_normalized_hash", deny_once)
    counts = asyncio.run(svc.reconcile("startup", wait=True))
    assert counts["baseline"] == 0
    assert svc.ledger.root_initialized("agent_skills") is False
    assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill") is None

    monkeypatch.setattr(mod, "compute_normalized_hash", original_hash)
    recovered = asyncio.run(svc.reconcile("startup", wait=True))
    assert recovered["baseline"] == 1 and recovered["scheduled"] == 0
    assert svc.ledger.root_initialized("agent_skills") is True
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["status"] == "untracked"
    assert rec["risk_level"] == "unknown"
    assert calls == []  # stock baseline recovered without scanning


def test_project_roots_include_registered_project_dirs(tmp_path: Path, monkeypatch):
    from jiuwenswarm.server.runtime.session import project_store

    project_dir = tmp_path / "registered-proj"
    extra_dir = tmp_path / "registered-extra"
    monkeypatch.setattr(
        project_store,
        "list_projects",
        lambda *args, **kwargs: [
            SimpleNamespace(
                project_id="p-test",
                project_dir=str(project_dir),
                additional_dirs=[str(extra_dir)],
            )
        ],
    )
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_PROJECT_DIRS", raising=False)
    roots = mod._project_roots()
    paths = {root.path for root in roots}
    assert project_dir / ".agents" / "skills" in paths
    assert project_dir / ".claude" / "skills" in paths
    assert extra_dir / ".agents" / "skills" in paths
    assert any(root.root_id.startswith("project_skills:project:p-test:0:") for root in roots)
    assert any(root.root_id.startswith("project_skills:project:p-test:1:") for root in roots)


def test_cli_timeout_terminates_and_reaps_child_and_probe_timeout(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    pid_file = tmp_path / "cli_scan.pid"
    script = tmp_path / "hang_cli.py"
    script.write_text(
        "import os, sys, time\n"
        "if '--version' in sys.argv:\n"
        f"    open({str(tmp_path / 'probe.pid')!r}, 'w').write(str(os.getpid()))\n"
        "    time.sleep(30)\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    channel = SkillScanChannel(
        cli_probe=lambda: True,
        cli_command=[sys.executable, str(script)],
        cli_probe_timeout=0.2,
    )
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="", timeout_seconds=0.25)))
    assert outcome.source == "none"
    assert outcome.error and "cli_timeout" in outcome.error
    pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive, "scanner child process survived CLI timeout"

    # Probe timeout also reaps the hanging --version child.
    probe_channel = SkillScanChannel(
        cli_command=[sys.executable, str(script)],
        cli_probe_timeout=0.2,
    )
    assert asyncio.run(probe_channel.probe_cli()) is None
    probe_pid_path = tmp_path / "probe.pid"
    if probe_pid_path.exists():
        probe_pid = int(probe_pid_path.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(probe_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, "probe child process survived --version timeout"


def test_crash_residual_snapshots_cleaned_on_startup(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    snap_root = svc.ledger.snapshot_root
    stale = snap_root / "snap-stale"
    stale.mkdir(parents=True)
    (stale / "x").write_text("old", encoding="utf-8")
    old = time.time() - 7200
    os.utime(stale, (old, old))
    fresh = snap_root / "snap-fresh"
    fresh.mkdir(parents=True)
    asyncio.run(svc.reconcile("startup", wait=True))
    assert not stale.exists()
    assert fresh.exists()


def test_asset_publish_service_returns_pending_fast_when_scan_hangs(tmp_path: Path):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_service import (
        AssetPublishService,
        PublishIdentity,
    )

    started = asyncio.Event()
    release = asyncio.Event()

    async def hanging_scanner(asset, archive_bytes, cfg):
        started.set()
        await release.wait()
        return _clean_payload("publish-svc")

    svc = _service(tmp_path, [], hanging_scanner)
    artifact = tmp_path / "artifact.zip"
    artifact.write_bytes(_make_zip({"SKILL.md": b"publish svc"}))
    identity = PublishIdentity(
        kind="skill",
        package_name="svc-skill",
        version="1.0.0",
        target_asset_id=None,
    )
    package = SimpleNamespace(artifact_path=str(artifact), artifact_sha256="sha-svc")
    publisher = object.__new__(AssetPublishService)
    set_scan_service(svc)
    try:
        async def run():
            t0 = time.monotonic()
            summary = await publisher._scan_publish_artifact(identity, package)
            elapsed = time.monotonic() - t0
            await asyncio.wait_for(started.wait(), timeout=1.0)
            pending = svc.get_summary("skill", "svc-skill@1.0.0", root_ids=["publish"])
            release.set()
            await svc.wait_idle(timeout=2.0)
            final = svc.get_summary("skill", "svc-skill@1.0.0", root_ids=["publish"])
            return summary, elapsed, pending, final

        summary, elapsed, pending, final = asyncio.run(run())
    finally:
        set_scan_service(None)
    assert elapsed < 0.3
    assert summary["scan_status"] == "pending"
    assert pending["scan_status"] == "pending"
    assert final["scan_status"] == "passed"


def test_import_local_mcp_triggers_scan_from_main_loop(monkeypatch):
    from jiuwenswarm.server.runtime.mcp import marketplace_ops

    triggers: list[bool] = []

    def fake_notify() -> None:
        # This must run on the event loop, not inside the import worker thread.
        asyncio.get_running_loop()
        triggers.append(True)

    fake_marketplace = SimpleNamespace(
        import_local_mcp=lambda path: {"id": "mcp-ok", "package_name": "mcp-ok"},
        _notify_asset_scan_operation=fake_notify,
    )
    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.runtime.mcp.marketplace",
        fake_marketplace,
    )
    ok, payload = asyncio.run(marketplace_ops.execute_import_local({"path": "some-path"}))
    assert ok is True and payload["id"] == "mcp-ok"
    assert triggers == [True]


def test_mcp_bundled_skill_install_triggers_reconcile(monkeypatch):
    if "e2a" not in sys.modules:
        import types

        sys.modules["e2a"] = types.ModuleType("e2a")
        pd = types.ModuleType("e2a.provider_domains")
        pd.PROVIDER_DOMAIN_MCP_REGISTRY = "mcp_registry_test"
        sys.modules["e2a.provider_domains"] = pd
    from jiuwenswarm.server.runtime.mcp import registry

    imports = []
    fake_installer = SimpleNamespace(
        install_mcp_skills=lambda name: imports.append(name) or {"installed": ["helper"]}
    )
    monkeypatch.setitem(sys.modules, "jiuwenswarm.server.runtime.mcp.skill_installer", fake_installer)
    triggers: list[str] = []
    monkeypatch.setattr(registry, "_notify_asset_scan_operation", lambda: triggers.append("scan"))
    assert registry._install_bundled_skills_safe("demo-mcp") == ["helper"]
    assert imports == ["demo-mcp"]
    assert triggers == ["scan"]


def test_publish_enqueue_does_not_touch_ledger_lock_on_caller_path(tmp_path: Path):
    import threading

    svc = _service(tmp_path, [], lambda *_: _clean_payload("pub-lock"))
    holder_started = threading.Event()
    holder_release = threading.Event()

    def hold_writer_lock() -> None:
        with svc.ledger._write_lock:
            holder_started.set()
            holder_release.wait(timeout=5.0)

    async def run():
        holder = asyncio.create_task(asyncio.to_thread(hold_writer_lock))
        await asyncio.to_thread(holder_started.wait, 2.0)
        try:
            t0 = time.monotonic()
            summary = await svc.enqueue_publish_artifact_scan(
                asset_kind="skill",
                asset_id="pub-lock@1.0.0",
                name="pub-lock",
                artifact_bytes=_make_zip({"SKILL.md": b"lock"}),
                source_artifact_sha256="lock-sha",
                version="1.0.0",
            )
            elapsed = time.monotonic() - t0
            # While the writer lock is still held by the background task, a
            # read-path summary lookup must also stay responsive.
            t1 = time.monotonic()
            _ = svc.get_summary("skill", "existing@1", root_ids=["publish"])
            read_elapsed = time.monotonic() - t1
        finally:
            holder_release.set()
            await holder
        await svc.wait_idle(timeout=3.0)
        final = svc.get_summary("skill", "pub-lock@1.0.0", root_ids=["publish"])
        return summary, elapsed, read_elapsed, final

    summary, elapsed, read_elapsed, final = asyncio.run(run())
    assert elapsed < 0.1, elapsed
    assert read_elapsed < 0.1, read_elapsed
    assert summary["scan_status"] == "pending"
    assert final["scan_status"] == "passed"


def test_ledger_summary_reads_skip_writer_lock_via_cache(tmp_path: Path):
    import threading

    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    svc.ledger.upsert_record(
        "skill", "agent_skills", "cached",
        {"status": "passed", "risk_level": "none", "content_hash": "h", "scan_profile": mod.PROFILE_SKILL_V1},
    )
    started = threading.Event()
    release = threading.Event()

    def hold_writer_lock() -> None:
        with svc.ledger._write_lock:
            started.set()
            release.wait(timeout=5.0)

    holder = threading.Thread(target=hold_writer_lock)
    holder.start()
    try:
        assert started.wait(2.0)
        t0 = time.monotonic()
        summary = svc.get_summary("skill", "cached", root_ids=["agent_skills"])
        elapsed = time.monotonic() - t0
    finally:
        release.set()
        holder.join(timeout=2.0)
    assert elapsed < 0.1
    assert summary["scan_status"] == "passed"


def test_registered_project_skill_record_reaches_skill_api_root_lookup(tmp_path: Path, monkeypatch):
    from jiuwenswarm.server.runtime.session import project_store

    project_dir = tmp_path / "proj-api"
    (project_dir / ".agents" / "skills" / "project-skill").mkdir(parents=True)
    (project_dir / ".agents" / "skills" / "project-skill" / "SKILL.md").write_text("# p\n", encoding="utf-8")
    monkeypatch.setattr(
        project_store,
        "list_projects",
        lambda *args, **kwargs: [
            SimpleNamespace(project_id="p-api", project_dir=str(project_dir), additional_dirs=[])
        ],
    )
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_PROJECT_DIRS", raising=False)
    roots = mod._project_roots()
    project_root = next(root for root in roots if root.path == project_dir / ".agents" / "skills")
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL, project_root.root_id, "project-skill",
        {"status": "passed", "risk_level": "none", "coverage_level": "full_for_profile",
         "content_hash": "h", "scan_profile": mod.PROFILE_SKILL_V1},
    )
    set_scan_service(svc)
    try:
        root_ids = mod.skill_scan_root_ids()
        assert project_root.root_id in root_ids
        payload = {"name": "project-skill"}
        attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "project-skill", root_ids=root_ids)
        assert payload["scan_status"] == "passed"
        assert payload["scan"]["risk_level"] == "none"
    finally:
        set_scan_service(None)


def test_root_missing_or_symlink_delays_baseline_until_directory_appears(tmp_path: Path):
    root_dir = tmp_path / "late-skills"
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    calls: list[str] = []
    svc = _service(tmp_path, [root], lambda *_: calls.append("scan") or _clean_payload())
    first = asyncio.run(svc.reconcile("startup", wait=True))
    assert first["baseline"] == 0 and first["scheduled"] == 0
    assert svc.ledger.root_initialized("agent_skills") is False

    root_dir.mkdir()
    skill = root_dir / "stock-skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# stock\n", encoding="utf-8")
    second = asyncio.run(svc.reconcile("startup", wait=True))
    assert second["baseline"] == 1 and second["scheduled"] == 0
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "stock-skill")
    assert rec["status"] == "untracked" and rec["risk_level"] == "unknown"
    assert calls == []
    assert svc.ledger.root_initialized("agent_skills") is True
