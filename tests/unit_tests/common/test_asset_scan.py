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
    # One batch write for all pending records in reconcile + coalesced
    # completion flushes (a bounded retry can add one more under parallel load),
    # not O(N) whole-ledger rewrites.
    assert writes["n"] <= 4, writes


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


def test_poison_asset_failure_does_not_block_root_and_recovers_with_retry(tmp_path: Path, monkeypatch):
    # A poison asset failing hash must not keep the whole root uninitialized:
    # other new skills installed during the failure window are still scanned,
    # while the poison asset gets its own failed record with retry backoff.
    root_dir = tmp_path / "skills"
    for name in ("good-1", "good-2"):
        d = root_dir / name
        (d / "scripts").mkdir(parents=True)
        (d / "SKILL.md").write_text("# good\n", encoding="utf-8")
        (d / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    poison = root_dir / "poison"
    (poison / "scripts").mkdir(parents=True)
    (poison / "SKILL.md").write_text("# poison\n", encoding="utf-8")
    (poison / "scripts" / "run.py").write_text("print('x')\n", encoding="utf-8")
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    calls: list[str] = []
    cfg = _cfg(retry_base_seconds=0.0, retry_max_attempts=5)
    svc = _service(tmp_path, [root], lambda asset, *_a: calls.append(asset.asset_id) or _clean_payload(), cfg=cfg)
    original_hash = mod.compute_normalized_hash
    poisoned = {"on": True}

    def maybe_deny(path):
        if poisoned["on"] and Path(path) == poison:
            raise PermissionError("poison denied")
        return original_hash(path)

    monkeypatch.setattr(mod, "compute_normalized_hash", maybe_deny)
    first = asyncio.run(svc.reconcile("startup", wait=True))
    assert first["baseline"] == 2
    assert svc.ledger.root_initialized("agent_skills") is True
    poison_rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "poison")
    assert poison_rec["status"] == "failed"
    assert poison_rec["scan_reason"].startswith("asset_read_failed")
    assert poison_rec["hash_failed"] is True and poison_rec["retry_count"] == 1
    assert calls == []

    # A skill installed while the poison asset is still failing must be scanned.
    fresh = root_dir / "fresh"
    (fresh / "scripts").mkdir(parents=True)
    (fresh / "SKILL.md").write_text("# fresh\n", encoding="utf-8")
    (fresh / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    asyncio.run(svc.reconcile("operation", wait=True))
    assert "fresh" in calls
    fresh_rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert fresh_rec["status"] == "passed"
    poison_rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "poison")
    assert poison_rec["status"] == "failed" and poison_rec["retry_count"] == 2

    # After the poison asset recovers it is retried (retry_base=0 => due).
    poisoned["on"] = False
    calls.clear()
    asyncio.run(svc.reconcile("operation", wait=True))
    assert "poison" in calls
    poison_rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "poison")
    assert poison_rec["status"] == "passed"
    assert poison_rec["retry_count"] == 0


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


def test_any_stage_warning_is_fail_closed_degraded(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    real_warnings = [
        {"timestamp": 1.0, "event_type": "stage_warning", "scan_id": "s", "skill_dir_hash": "h", "stage_name": "semgrep", "payload": {"warning": "no static-analysis backend available (opengrep or ast-grep-py)"}},
        {"timestamp": 2.0, "event_type": "stage_warning", "scan_id": "s", "skill_dir_hash": "h", "stage_name": "semgrep", "payload": {"warning": "opengrep scan timed out"}},
        {"timestamp": 3.0, "event_type": "stage_warning", "scan_id": "s", "skill_dir_hash": "h", "stage_name": "llm_discovery", "payload": {"warning": "LLM batch truncated: 5 of 20 chunks skipped"}},
        {"timestamp": 4.0, "event_type": "stage_warning", "scan_id": "s", "skill_dir_hash": "h", "stage_name": "llm_tp4", "payload": {"warning": "no code chunks; skipping TP4"}},
        {"timestamp": 5.0, "event_type": "stage_warning", "scan_id": "s", "skill_dir_hash": "h", "stage_name": "context", "payload": {"warning": "archive.zip: refused member '../evil' (unsafe path)"}},
    ]
    for event in real_warnings:
        payload = {
            "status": "completed",
            "overall_risk_level": "none",
            "risks": [],
            "audit_log": [event],
        }
        fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
        assert fields["status"] == "degraded", event
        assert fields["coverage_level"] == "partial"
        assert fields["risk_level"] == "unknown"
        assert fields["status"] != "passed"
    # top-level warnings / stage_warnings are warnings too
    for top_key in ("warnings", "stage_warnings"):
        payload = {"status": "completed", "overall_risk_level": "none", "risks": [], top_key: ["semgrep fallback"]}
        fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
        assert fields["status"] == "degraded" and fields["coverage_level"] == "partial"


def test_cli_without_audit_log_is_capped_and_warning_with_findings_degrades_coverage(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {"status": "completed", "overall_risk_level": "none", "risks": []}
    fields = classify_scan_outcome(asset, ScannerOutcome(source="cli", payload=payload), _cfg())
    assert fields["status"] == "generic_observed"
    assert fields["scan_reason"] == "cli_missing_audit_log"
    assert fields["coverage_level"] == "partial"
    warning_payload = {
        "status": "completed",
        "overall_risk_level": "medium",
        "risks": [{"rule_id": "R", "severity": "medium"}],
        "audit_log": [{"event_type": "stage_warning", "stage_name": "semgrep", "payload": {"warning": "opengrep error"}}],
    }
    found = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=warning_payload), _cfg())
    assert found["status"] == "finding_present" and found["coverage_level"] == "partial"


def test_publish_result_readable_by_asset_api_and_boundary_safe(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload("pub-api"))

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL,
            asset_id="pub-skill@1.2.0",
            name="pub-skill",
            artifact_bytes=_make_zip({"SKILL.md": b"pub"}),
            source_artifact_sha256="pub-api-sha",
            version="1.2.0",
        )
        await svc.wait_idle(timeout=3.0)

    asyncio.run(run())
    set_scan_service(svc)
    try:
        payload = {"name": "pub-skill"}
        mod.attach_publish_scan_fields(payload, ASSET_KIND_SKILL, "pub-skill")
        assert payload["publish_scan"]["scan_status"] == "passed"
        assert payload["publish_scan"]["risk_level"] == "none"
        other = {"name": "pub"}
        mod.attach_publish_scan_fields(other, ASSET_KIND_SKILL, "pub")
        assert "publish_scan" not in other
        # Exact root lookup does not return a same-named record from another root.
        svc.ledger.upsert_record(ASSET_KIND_SKILL, "project_skills:p:0:agent", "dup", {"status": "finding_present"})
        svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "dup", {"status": "passed"})
        assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_id="project_skills:p:0:agent")["status"] == "finding_present"
        assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_id="agent_skills")["status"] == "passed"
        # Publishing the same asset id under another version reports the newest.
        async def run_more():
            await svc.enqueue_publish_artifact_scan(
                asset_kind=ASSET_KIND_SKILL,
                asset_id="pub-skill@1.3.0",
                name="pub-skill",
                artifact_bytes=_make_zip({"SKILL.md": b"pub2"}),
                source_artifact_sha256="pub-api-sha-2",
                version="1.3.0",
            )
            await svc.wait_idle(timeout=3.0)

        asyncio.run(run_more())
        newest = {"name": "pub-skill"}
        mod.attach_publish_scan_fields(newest, ASSET_KIND_SKILL, "pub-skill")
        assert newest["publish_scan"]["scan_status"] == "passed"
    finally:
        set_scan_service(None)


def test_publish_pending_times_out_and_self_heals_to_retry(tmp_path: Path):
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload("pub-heal"),
        cfg=_cfg(
            publish_pending_timeout_seconds=0.01,
            retry_base_seconds=0.0,
            retry_max_seconds=10.0,
            retry_max_attempts=3,
        ),
    )
    artifact = _make_zip({"SKILL.md": b"heal"})
    token = "heal-sha"
    artifact_path = svc._publish_artifact_path(token)
    svc._write_publish_artifact(artifact_path, artifact)
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL,
        "publish",
        "heal-skill@1.0.0",
        {
            "name": "heal-skill",
            "version": "1.0.0",
            "source_artifact_sha256": token,
            "publish_artifact_path": str(artifact_path),
            "publish_requested_at_ts": time.time() - 10,
            "status": "pending",
            "scan_reason": "publish_artifact_pending",
            "risk_level": "unknown",
            "coverage_level": "partial",
            "scanner_source": "none",
            "engine": "none",
            "content_hash": "",
            "pending_since_ts": time.time() - 10,
            "retry_count": 0,
            "retry_exhausted": False,
            "next_retry_at": "",
            "next_retry_at_ts": 0.0,
            "scanner_config_key": mod._scanner_config_key(svc.config()),
        },
    )
    asyncio.run(svc.reconcile("periodic", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "heal-skill@1.0.0")
    assert rec["status"] == "failed"
    assert rec["scan_reason"] == "publish_artifact_timeout"
    assert rec["retry_count"] == 1 and rec["retry_exhausted"] is False
    asyncio.run(svc.reconcile("periodic", wait=True))
    final = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "heal-skill@1.0.0")
    assert final["status"] == "passed" and final["risk_level"] == "none"
    # Missing bytes cannot be retried: terminal unavailable, not stuck pending.
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL, "publish", "gone@1.0.0",
        {
            "name": "gone", "source_artifact_sha256": "gone-sha",
            "status": "pending", "risk_level": "unknown", "coverage_level": "partial",
            "pending_since_ts": time.time() - 10, "retry_count": 0,
            "retry_exhausted": False, "next_retry_at_ts": 0.0,
        },
    )
    asyncio.run(svc.reconcile("periodic", wait=True))
    gone = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "gone@1.0.0")
    assert gone["status"] == "failed"
    assert gone["scan_reason"] == "publish_artifact_unavailable"
    assert gone["retry_exhausted"] is True


def test_publish_republish_replaces_inflight_and_queued_respects_max_inflight(tmp_path: Path):
    started = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []

    async def scanner(asset, archive_bytes, cfg):
        import zipfile as _zf
        with _zf.ZipFile(io.BytesIO(archive_bytes)) as z:
            body = z.read("SKILL.md").decode()
        seen.append(f"{asset.asset_id}:{body}")
        if body == "first":
            started.set()
            await release.wait()
        return _clean_payload("pub-replace")

    cfg = _cfg(max_inflight_scans=1)
    svc = _service(tmp_path, [], scanner, cfg=cfg)

    async def run():
        s1 = await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="same@1.0.0", name="same",
            artifact_bytes=_make_zip({"SKILL.md": b"first"}), source_artifact_sha256="sha-first", version="1.0.0",
        )
        assert s1["scan_status"] == "pending"
        await asyncio.wait_for(started.wait(), timeout=1.0)
        s2 = await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="same@2.0.0", name="same",
            artifact_bytes=_make_zip({"SKILL.md": b"second"}), source_artifact_sha256="sha-second", version="2.0.0",
        )
        assert s2["scan_status"] == "pending"
        # A different asset while slots are full is queued with an explicit reason.
        s3 = await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="other@1.0.0", name="other",
            artifact_bytes=_make_zip({"SKILL.md": b"other"}), source_artifact_sha256="sha-other", version="1.0.0",
        )
        assert s3["scan_reason"] == "publish_artifact_queued"
        release.set()
        await svc.wait_idle(timeout=5.0)

    asyncio.run(run())
    assert any(item.endswith(":second") for item in seen)
    # The old task was cancelled; even if it saw first bytes before cancellation
    # its token CAS cannot overwrite the new publish record.
    rec_same = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "same@2.0.0")
    assert rec_same["status"] == "passed"
    assert rec_same["source_artifact_sha256"] == "sha-second"
    rec_other = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "other@1.0.0")
    assert rec_other["status"] == "passed"


def test_unavailable_scanner_short_circuits_without_building_zip_and_resets_on_config_change(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    zip_calls: list[int] = []
    monkeypatch.setattr(mod, "build_scan_zip_from_dir", lambda *a, **k: zip_calls.append(1) or b"zip")
    channel = SkillScanChannel(cli_probe=lambda: False)
    svc = AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        channel=channel,
        roots_provider=lambda: [root],
        config_resolver=lambda: _cfg(skillscan_url="", retry_max_attempts=2, retry_unavailable_base_seconds=60.0),
    )
    asyncio.run(svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="fresh")
    asyncio.run(svc.reconcile("operation", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["status"] == "unavailable"
    assert zip_calls == []  # short-circuited before building any ZIP
    delay = float(rec["next_retry_at_ts"]) - time.time()
    assert delay > 30.0  # unavailable uses a longer retry window

    # Exhaust retries, then change scanner config -> retry resets and rescans.
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL, "agent_skills", "fresh",
        {"retry_exhausted": True, "retry_count": 2, "next_retry_at_ts": 0.0},
    )
    new_cfg = _cfg(skillscan_url="http://scanner.local", retry_max_attempts=2)
    svc._config_resolver = lambda: new_cfg
    svc._scanner = lambda *_: _clean_payload("after-config-change")
    counts = asyncio.run(svc.reconcile("operation", wait=True))
    assert counts["scheduled"] == 1
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["status"] == "passed"


def test_max_inflight_config_env_and_queue_drains_beyond_cap(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_MODE", "monitor")
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_MAX_INFLIGHT", "7")
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_UNAVAILABLE_RETRY_BASE", "90")
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: True)
    cfg = mod.resolve_scan_config()
    assert cfg.max_inflight_scans == 7
    assert cfg.retry_unavailable_base_seconds == 90.0

    root_dir = tmp_path / "skills"
    root_dir.mkdir()
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    active = {"now": 0, "peak": 0}

    async def scanner(asset, *_a):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.02)
        active["now"] -= 1
        return _clean_payload(f"q-{asset.asset_id}")

    svc = _service(tmp_path, [root], scanner, cfg=_cfg(max_inflight_scans=2))
    asyncio.run(svc.reconcile("startup", wait=True))
    for i in range(6):
        name = f"s{i}"
        d = root_dir / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"# {name}", encoding="utf-8")
    asyncio.run(svc.reconcile("operation", wait=True))
    records = svc.ledger.snapshot()["records"]
    assert all(rec["status"] == "passed" for rec in records.values())
    assert active["peak"] <= 2


def test_cli_timeout_kills_process_group_grandchild(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    pid_file = tmp_path / "cli_pid.txt"
    grand_pid_file = tmp_path / "grand_pid.txt"
    script = tmp_path / "hang_tree.py"
    script.write_text(
        "import os, subprocess, sys, time\n"
        "if '--version' in sys.argv:\n"
        "    raise SystemExit(0)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(grand_pid_file)!r}, 'w').write(str(child.pid))\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    channel = SkillScanChannel(cli_probe=lambda: True, cli_command=[sys.executable, str(script)])
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="", timeout_seconds=0.4)))
    assert outcome.source == "none" and outcome.error and "cli_timeout" in outcome.error
    pids = [int(pid_file.read_text()), int(grand_pid_file.read_text())]
    deadline = time.monotonic() + 3.0
    alive = set(pids)
    while time.monotonic() < deadline and alive:
        for pid in list(alive):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive.discard(pid)
            else:
                # A zombie is already dead; check /proc state when available.
                try:
                    stat = Path(f"/proc/{pid}/stat").read_text()
                    if ") Z " in stat:
                        alive.discard(pid)
                except OSError:
                    alive.discard(pid)
        if alive:
            time.sleep(0.05)
    for pid in alive:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    assert not alive, f"descendant processes survived CLI timeout: {alive}"


def test_nested_dependency_limit_is_actionable_and_not_retried(tmp_path: Path):
    root = RootSpec("agent_skills", tmp_path / "skills", "skill_dirs")
    (tmp_path / "skills").mkdir()
    calls: list[str] = []
    svc = _service(tmp_path, [root], lambda asset, *_a: calls.append(asset.asset_id) or _clean_payload(), cfg=_cfg(max_members=3))
    asyncio.run(svc.reconcile("startup", wait=True))
    root_dir = tmp_path / "skills" / "heavy"
    (root_dir / "scripts" / "node_modules" / "pkg").mkdir(parents=True)
    (root_dir / "SKILL.md").write_text("heavy", encoding="utf-8")
    for i in range(4):
        (root_dir / "scripts" / "node_modules" / "pkg" / f"f{i}.js").write_text("x", encoding="utf-8")
    asyncio.run(svc.reconcile("operation", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "heavy")
    assert rec["status"] == "failed"
    assert rec["scan_reason"] == "nested_dependency_too_many_members"
    assert rec["retry_exhausted"] is True
    again = asyncio.run(svc.reconcile("operation", wait=True))
    assert again["scheduled"] == 0 and calls == []


def test_ledger_file_lock_timeout_is_effective(tmp_path: Path):
    import fcntl

    ledger = ScanLedger(tmp_path / "ledger")
    ledger.upsert_record(ASSET_KIND_SKILL, "r", "a", {"status": "passed"})
    lock_path = ledger.lock_path
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            with mod._FileLock(lock_path, ledger._write_lock, timeout=0.1):
                pass
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
    # Once released, normal writes work again.
    ledger.upsert_record(ASSET_KIND_SKILL, "r", "b", {"status": "passed"})
    assert ledger.get_record(ASSET_KIND_SKILL, "r", "b")["status"] == "passed"


def test_unavailable_retry_exhausted_resets_after_process_restart(tmp_path: Path):
    root_dir = tmp_path / "skills"
    root_dir.mkdir()
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    cfg = _cfg(retry_base_seconds=0.0, retry_max_attempts=1, retry_unavailable_base_seconds=60.0)
    first = AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        channel=SkillScanChannel(cli_probe=lambda: False),
        roots_provider=lambda: [root],
        config_resolver=lambda: cfg,
    )
    asyncio.run(first.reconcile("startup", wait=True))
    d = root_dir / "fresh"
    d.mkdir()
    (d / "SKILL.md").write_text("# fresh", encoding="utf-8")
    asyncio.run(first.reconcile("operation", wait=True))
    rec = first.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert rec["status"] == "unavailable"
    assert rec["retry_exhausted"] is True
    assert rec.get("retry_boot_id") == first._boot_id
    # Same process stays exhausted.
    asyncio.run(first.reconcile("operation", wait=True))
    assert first.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")["status"] == "unavailable"
    # A restarted service (new boot id) gets one fresh retry chance.
    second = AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        channel=SkillScanChannel(cli_probe=lambda: True, cli_command=[sys.executable, "-c", "import sys"]),
        roots_provider=lambda: [root],
        config_resolver=lambda: _cfg(retry_base_seconds=0.0, retry_max_attempts=1),
        scanner=lambda *_a: _clean_payload("after-restart"),
    )
    counts = asyncio.run(second.reconcile("periodic", wait=True))
    assert counts["scheduled"] == 1
    final = second.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")
    assert final["status"] == "passed"


def test_prepared_snapshots_are_removed_when_ledger_apply_fails(tmp_path: Path):
    root_dir = tmp_path / "skills"
    root_dir.mkdir()
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    asyncio.run(svc.reconcile("startup", wait=True))
    d = root_dir / "fresh"
    d.mkdir()
    (d / "SKILL.md").write_text("# fresh", encoding="utf-8")
    original_update_batch = svc.ledger.update_batch
    calls = {"n": 0}

    def failing_update_batch(mutator):
        calls["n"] += 1
        raise RuntimeError("ledger write failed")

    svc.ledger.update_batch = failing_update_batch  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="ledger write failed"):
        asyncio.run(svc.reconcile("operation", wait=True))
    assert calls["n"] >= 1
    snap_root = svc.ledger.snapshot_root
    leftovers = [p.name for p in snap_root.iterdir() if p.name.startswith("snap-")] if snap_root.is_dir() else []
    assert leftovers == []
    svc.ledger.update_batch = original_update_batch  # type: ignore[method-assign]


def _skill_zip(kind: str = "") -> bytes:
    front = "---\nname: same\ndescription: d\n" + (f"kind: {kind}\n" if kind else "") + "---\n# body\n"
    return _make_zip({"SKILL.md": front.encode("utf-8")})


def test_publish_artifact_oversize_not_written_and_success_terminal_deletes(tmp_path: Path):
    import stat as _stat

    cfg = _cfg(max_archive_bytes=80)
    svc = _service(tmp_path / "big", [], lambda *_: _clean_payload("big"), cfg=cfg)
    big = _make_zip({"SKILL.md": b"x" * 300})

    async def run_big():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="big@1.0.0", name="big",
            artifact_bytes=big, source_artifact_sha256="big-token", version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)

    asyncio.run(run_big())
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "big@1.0.0")
    assert rec["status"] == "failed" and rec["scan_reason"] == "archive_too_large"
    assert rec["source_artifact_sha256"] == "big-token"
    assert rec["publish_artifact_size"] == len(big)
    assert not svc._publish_artifact_path("big-token").exists()

    svc_ok = _service(tmp_path / "ok", [], lambda *_: _clean_payload("ok"))
    artifact = _skill_zip()
    async def run_ok():
        await svc_ok.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="ok@1.0.0", name="ok",
            artifact_bytes=artifact, source_artifact_sha256="ok-token", version="1.0.0",
        )
        await svc_ok.wait_idle(timeout=3.0)
    asyncio.run(run_ok())
    rec = svc_ok.ledger.get_record(ASSET_KIND_SKILL, "publish", "ok@1.0.0")
    assert rec["status"] == "passed"
    assert rec["source_artifact_sha256"] == "ok-token"
    assert rec["publish_artifact_size"] == len(artifact)
    assert not svc_ok._publish_artifact_path("ok-token").exists()
    art_dir = svc_ok.ledger.directory / "publish_artifacts"
    assert art_dir.is_dir() and _stat.S_IMODE(art_dir.stat().st_mode) == 0o700


def test_publish_artifact_failed_exhausted_deletes_but_retryable_keeps_for_heal(tmp_path: Path):
    cfg = _cfg(retry_base_seconds=60.0, retry_max_attempts=1)
    svc = _service(tmp_path / "term", [], lambda *_: {"status": "failed", "error": "boom"}, cfg=cfg)
    artifact = _skill_zip()
    async def run_term():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="term@1.0.0", name="term",
            artifact_bytes=artifact, source_artifact_sha256="term-token", version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
    asyncio.run(run_term())
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "term@1.0.0")
    assert rec["status"] == "failed" and rec["retry_exhausted"] is True
    assert rec["publish_artifact_size"] == len(artifact)
    assert not svc._publish_artifact_path("term-token").exists()

    cfg2 = _cfg(retry_base_seconds=60.0, retry_max_attempts=3)
    outcomes = iter([{"status": "failed", "error": "temporary"}, _clean_payload("healed")])
    svc2 = _service(tmp_path / "retry", [], lambda *_: next(outcomes), cfg=cfg2)
    async def run_retry():
        await svc2.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="retry@1.0.0", name="retry",
            artifact_bytes=artifact, source_artifact_sha256="retry-token", version="1.0.0",
        )
        await svc2.wait_idle(timeout=3.0)
    asyncio.run(run_retry())
    rec = svc2.ledger.get_record(ASSET_KIND_SKILL, "publish", "retry@1.0.0")
    assert rec["status"] == "failed" and rec["retry_exhausted"] is False
    assert svc2._publish_artifact_path("retry-token").is_file()
    svc2.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "retry@1.0.0", {"next_retry_at_ts": time.time() - 1})
    asyncio.run(svc2.reconcile("periodic", wait=True))
    asyncio.run(svc2.wait_idle(timeout=3.0))
    rec = svc2.ledger.get_record(ASSET_KIND_SKILL, "publish", "retry@1.0.0")
    assert rec["status"] == "passed" and rec["risk_level"] == "none"
    assert not svc2._publish_artifact_path("retry-token").exists()


def test_publish_artifacts_prune_protects_active_and_respects_ttl_budget(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    art_dir = svc.ledger.directory / "publish_artifacts"
    now = time.time()

    def put(token: str, data: bytes, age: float = 0.0) -> Path:
        path = svc._publish_artifact_path(token)
        svc._write_publish_artifact(path, data)
        os.utime(path, (now - age, now - age))
        return path

    active_token = "a" * 64
    retry_token = "b" * 64
    super_token = "c" * 64
    old_token = "d" * 64
    fresh_a_token = "e" * 64
    fresh_b_token = "f" * 64
    terminal_token = "1" * 64
    active = put(active_token, b"AAAA")
    retry = put(retry_token, b"BBBB")
    superseded = put(super_token, b"SSSS")
    old = put(old_token, b"OOOO", age=7200)
    fresh_a = put(fresh_a_token, b"CCCCCC", age=200)
    fresh_b = put(fresh_b_token, b"DDDDDD", age=100)
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "active@1", {
        "name": "active", "source_artifact_sha256": active_token, "status": "pending",
    })
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "retry@1", {
        "name": "retry", "source_artifact_sha256": retry_token, "status": "failed",
        "retry_count": 1, "retry_exhausted": False,
    })
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "super@1", {
        "name": "super", "source_artifact_sha256": super_token, "status": "passed",
        "superseded": True,
    })
    terminal_leftover = put(terminal_token, b"TTTT")
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "term@1", {
        "name": "term", "source_artifact_sha256": terminal_token, "status": "passed",
    })
    removed = svc.cleanup_publish_artifacts(ttl_seconds=3600, max_total_bytes=1024 * 1024)
    assert removed == 3
    assert active.exists() and retry.exists()
    assert not superseded.exists() and not old.exists() and not terminal_leftover.exists()
    assert fresh_a.exists() and fresh_b.exists()
    # Budget: protected 8 bytes + newest unprotected 6 bytes = 14.
    removed = svc.cleanup_publish_artifacts(ttl_seconds=3600, max_total_bytes=14)
    assert removed == 1
    assert active.exists() and retry.exists() and fresh_b.exists()
    assert not fresh_a.exists()
    assert art_dir.is_dir()


def test_publish_latest_order_uses_requested_ts_and_supersedes_old_versions(tmp_path: Path):
    calls: list[str] = []

    def scanner(asset, *_a):
        calls.append(asset.asset_id)
        if asset.asset_id.startswith("demo@1.0.0"):
            return {"status": "failed", "error": "boom-v1"}
        return _clean_payload("ok-v2")

    cfg = _cfg(retry_base_seconds=0.0, retry_max_attempts=5)
    svc = _service(tmp_path, [], scanner, cfg=cfg)

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="demo@1.0.0", name="demo",
            artifact_bytes=_make_zip({"SKILL.md": b"v1"}), source_artifact_sha256="tok-v1", version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="demo@2.0.0", name="demo",
            artifact_bytes=_make_zip({"SKILL.md": b"v2"}), source_artifact_sha256="tok-v2", version="2.0.0",
        )
        await svc.wait_idle(timeout=3.0)
        first = svc.get_publish_summary(ASSET_KIND_SKILL, "demo")
        await svc.reconcile("periodic", wait=True)
        await svc.wait_idle(timeout=3.0)
        # Simulate a late completion of the old version (must not outrank v2).
        svc.ledger.update_publish_if_token(
            ASSET_KIND_SKILL, "publish", "demo@1.0.0", "tok-v1",
            {"status": "passed", "audit_ref": "old-v1-passed", "risk_level": "none"},
        )
        second = svc.get_publish_summary(ASSET_KIND_SKILL, "demo")
        return first, second

    first, second = asyncio.run(run())
    assert first["audit_ref"] == "ok-v2"
    assert second["audit_ref"] == "ok-v2"
    assert calls == ["demo@1.0.0", "demo@2.0.0"]  # old version never self-healed/retried
    v1 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "demo@1.0.0")
    v2 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "demo@2.0.0")
    assert v1["superseded"] is True
    assert v1["superseded_by"] == v2["publish_request_id"] != "tok-v2"
    assert not svc._publish_artifact_path("tok-v1").exists()


def test_publish_swarmskill_kind_separates_from_same_name_skill(tmp_path: Path):
    swarm_zip = _skill_zip("swarm-skill")
    team_zip = _skill_zip("team-skill")
    normal_zip = _skill_zip()
    assert mod.resolve_publish_asset_kind(artifact_bytes=swarm_zip) == ASSET_KIND_SWARMSKILL
    assert mod.resolve_publish_asset_kind(artifact_bytes=team_zip) == ASSET_KIND_SWARMSKILL
    assert mod.resolve_publish_asset_kind(artifact_bytes=normal_zip) == ASSET_KIND_SKILL
    swarm_dir = tmp_path / "swarm-dir"
    swarm_dir.mkdir()
    (swarm_dir / "SKILL.md").write_text("---\nname: same\ndescription: d\nkind: team-skill\n---\n# s", encoding="utf-8")
    assert mod.resolve_publish_asset_kind(skill_dir=swarm_dir) == ASSET_KIND_SWARMSKILL

    svc = _service(tmp_path, [], lambda *_: _clean_payload("swarm-pub"))
    artifact = swarm_zip
    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=mod.resolve_publish_asset_kind(artifact_bytes=artifact),
            asset_id="same@1.0.0", name="same",
            artifact_bytes=artifact, source_artifact_sha256="swarm-sha", version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
    asyncio.run(run())
    set_scan_service(svc)
    try:
        swarm_payload = {"name": "same"}
        mod.attach_publish_scan_fields(swarm_payload, ASSET_KIND_SWARMSKILL, "same")
        assert swarm_payload["publish_scan"]["scan_status"] == "passed"
        skill_payload = {"name": "same"}
        mod.attach_publish_scan_fields(skill_payload, ASSET_KIND_SKILL, "same")
        assert "publish_scan" not in skill_payload
    finally:
        set_scan_service(None)

    # AssetPublishService resolves swarm kind from the actual artifact ZIP.
    from jiuwenswarm.server.runtime.marketplace.asset_publish_service import (
        AssetPublishService,
        PublishIdentity,
    )
    zip_path = tmp_path / "svc-swarm.zip"
    zip_path.write_bytes(swarm_zip)
    identity = PublishIdentity(kind="skill", package_name="svc-swarm", version="1.0.0", target_asset_id=None)
    package = SimpleNamespace(artifact_path=str(zip_path), artifact_sha256="svc-swarm-sha")
    publisher = object.__new__(AssetPublishService)
    svc2 = _service(tmp_path / "svc", [], lambda *_: _clean_payload("svc-swarm-ok"))
    set_scan_service(svc2)
    try:
        async def run_svc():
            await publisher._scan_publish_artifact(identity, package)
            await svc2.wait_idle(timeout=3.0)
        asyncio.run(run_svc())
    finally:
        set_scan_service(None)
    rec = svc2.ledger.get_record(ASSET_KIND_SWARMSKILL, "publish", "svc-swarm@1.0.0")
    assert rec is not None and rec["status"] == "passed"
    assert svc2.ledger.get_record(ASSET_KIND_SKILL, "publish", "svc-swarm@1.0.0") is None


def test_cli_timeout_kills_sigterm_ignoring_grandchild(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    grand_pid_file = tmp_path / "grand_ignore_pid.txt"
    script = tmp_path / "leader_hang.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "if '--version' in sys.argv:\n"
        "    raise SystemExit(0)\n"
        "code = \"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); \"\n"
        f"code += \"open({str(grand_pid_file)!r}, 'w').write(str(__import__('os').getpid())); time.sleep(30)\"\n"
        "subprocess.Popen([sys.executable, '-c', code])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    channel = SkillScanChannel(cli_probe=lambda: True, cli_command=[sys.executable, str(script)])
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="", timeout_seconds=0.4)))
    assert outcome.source == "none" and outcome.error and "cli_timeout" in outcome.error
    deadline = time.monotonic() + 3.0
    grand_pid = None
    while time.monotonic() < deadline:
        if grand_pid_file.exists() and grand_pid_file.read_text().strip():
            grand_pid = int(grand_pid_file.read_text().strip())
            break
        time.sleep(0.05)
    assert grand_pid is not None
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(grand_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        try:
            stat_text = Path(f"/proc/{grand_pid}/stat").read_text()
            if ") Z " in stat_text:
                alive = False
                break
        except OSError:
            alive = False
            break
        time.sleep(0.05)
    if alive:
        try:
            os.kill(grand_pid, 9)
        except OSError:
            pass
    assert not alive, "SIGTERM-ignoring grandchild survived CLI timeout"


def test_hash_failed_exhausted_reprobes_after_interval_in_same_process(tmp_path: Path, monkeypatch):
    root_dir = tmp_path / "skills"
    good = root_dir / "good"
    (good / "scripts").mkdir(parents=True)
    (good / "SKILL.md").write_text("# good", encoding="utf-8")
    (good / "scripts" / "run.py").write_text("print(1)", encoding="utf-8")
    poison = root_dir / "poison"
    poison.mkdir()
    (poison / "SKILL.md").write_text("# poison", encoding="utf-8")
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    cfg = _cfg(retry_base_seconds=0.0, retry_max_attempts=1, hash_probe_seconds=0.01)
    calls: list[str] = []
    svc = _service(tmp_path, [root], lambda asset, *_a: calls.append(asset.asset_id) or _clean_payload(), cfg=cfg)
    original_hash = mod.compute_normalized_hash
    poisoned = {"on": True}

    def maybe_deny(path):
        if poisoned["on"] and Path(path) == poison:
            raise PermissionError("denied")
        return original_hash(path)

    monkeypatch.setattr(mod, "compute_normalized_hash", maybe_deny)
    asyncio.run(svc.reconcile("startup", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "poison")
    assert rec["status"] == "failed" and rec["retry_exhausted"] is True
    assert rec["hash_probe_after_ts"] > time.time()
    poisoned["on"] = False
    time.sleep(0.02)
    asyncio.run(svc.reconcile("operation", wait=True))
    asyncio.run(svc.wait_idle(timeout=3.0))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "poison")
    assert rec["status"] == "passed"
    assert "poison" in calls


def test_flush_failure_keeps_batch_and_persists_later(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "x", {"status": "pending", "content_hash": "h1"})
    original_apply = svc._apply_updates_batch
    calls = {"n": 0}

    def flaky(batch):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("ledger busy")
        return original_apply(batch)

    svc._apply_updates_batch = flaky  # type: ignore[method-assign]

    async def run():
        svc._pending_updates.append((ASSET_KIND_SKILL, "agent_skills", "x", "h1", {"status": "passed", "audit_ref": "ok"}))
        with pytest.raises(TimeoutError):
            await svc._flush_pending_updates_once()
        assert len(svc._pending_updates) == 1
        await svc._flush_pending_updates_once()
        assert svc._pending_updates == []

    asyncio.run(run())
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "x")
    assert rec["status"] == "passed" and rec["audit_ref"] == "ok"


def test_get_publish_summary_reads_pending_overlay_and_slim_summary_omits_risks(tmp_path: Path):
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_scanner(asset, *_a):
        started.set()
        await release.wait()
        return _clean_payload("slow")

    svc = _service(tmp_path, [], slow_scanner)

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="ov@1.0.0", name="ov",
            artifact_bytes=_skill_zip(), source_artifact_sha256="ov-token", version="1.0.0",
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        while_overlay = svc.get_publish_summary(ASSET_KIND_SKILL, "ov")
        release.set()
        await svc.wait_idle(timeout=3.0)
        return while_overlay, svc.get_publish_summary(ASSET_KIND_SKILL, "ov")

    while_overlay, final = asyncio.run(run())
    assert while_overlay is not None and while_overlay["scan_status"] == "pending"
    assert final is not None and final["scan_status"] == "passed"

    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "r", {
        "status": "finding_present",
        "findings_summary": {"count": 1, "by_severity": {"high": 1}, "risks": [{"rule_id": "X", "risk_point": "p"}]},
    })
    full = svc.get_summary(ASSET_KIND_SKILL, "r", root_ids=["agent_skills"])
    slim = svc.get_summary(ASSET_KIND_SKILL, "r", root_ids=["agent_skills"], include_risks=False)
    assert "risks" in full["findings_summary"] and len(full["findings_summary"]["risks"]) == 1
    assert "risks" not in slim["findings_summary"]
    assert slim["findings_summary"]["count"] == 1 and slim["findings_summary"]["by_severity"] == {"high": 1}
    payload: dict = {"name": "r"}
    attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "r", root_ids=["agent_skills"], include_risks=False)
    assert "risks" not in payload["scan"]["findings_summary"]


def test_scan_and_publish_share_max_inflight_cap(tmp_path: Path):
    root_dir = tmp_path / "skills"
    base = root_dir / "base"
    base.mkdir(parents=True)
    (base / "SKILL.md").write_text("# base", encoding="utf-8")
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    started = asyncio.Event()
    release = asyncio.Event()
    scan_calls: list[str] = []
    state = {"active": 0, "peak": 0}

    def scanner(asset, *_a):
        async def run_one():
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            try:
                if asset.root_id == "publish":
                    started.set()
                    await release.wait()
                    return _clean_payload("pub-only")
                scan_calls.append(asset.asset_id)
                return _clean_payload("user-skill")
            finally:
                state["active"] -= 1
        return run_one()

    cfg = _cfg(max_inflight_scans=1)
    svc = _service(tmp_path, [root], scanner, cfg=cfg)

    async def run():
        await svc.reconcile("startup", wait=True)
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="pub@1.0.0", name="pub",
            artifact_bytes=_skill_zip(), source_artifact_sha256="pub-token", version="1.0.0",
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        fresh = root_dir / "fresh"
        fresh.mkdir()
        (fresh / "SKILL.md").write_text("# fresh", encoding="utf-8")
        await svc.reconcile("operation", wait=False)
        assert scan_calls == []  # publish occupies the only slot; scan is queued
        release.set()
        await svc.wait_idle(timeout=3.0)

    asyncio.run(run())
    assert "fresh" in scan_calls
    assert state["peak"] == 1


def test_superseded_queued_publish_never_resurrects_or_scans(tmp_path: Path):
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    def scanner(asset, *_a):
        async def run_one():
            calls.append(asset.asset_id)
            if asset.asset_id.startswith("busy@"):
                started.set()
                await release.wait()
                return _clean_payload("busy")
            return _clean_payload("ok")
        return run_one()

    cfg = _cfg(max_inflight_scans=1)
    svc = _service(tmp_path, [], scanner, cfg=cfg)

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="busy@1.0.0", name="busy",
            artifact_bytes=_skill_zip(), source_artifact_sha256="tok-busy", version="1.0.0",
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="demo@1.0.0", name="demo",
            artifact_bytes=_make_zip({"SKILL.md": b"v1"}), source_artifact_sha256="tok-v1", version="1.0.0",
        )
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="demo@2.0.0", name="demo",
            artifact_bytes=_make_zip({"SKILL.md": b"v2"}), source_artifact_sha256="tok-v2", version="2.0.0",
        )
        v1 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "demo@1.0.0")
        v2 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "demo@2.0.0")
        assert v1["superseded"] is True
        assert v1["superseded_by"] == v2["publish_request_id"] != "tok-v2"
        release.set()
        await svc.wait_idle(timeout=3.0)
        summary = svc.get_publish_summary(ASSET_KIND_SKILL, "demo")
        # Even if a stale artifact file existed for v1, periodic prune removes it.
        svc._write_publish_artifact(svc._publish_artifact_path("tok-v1"), b"stale-v1")
        await svc.reconcile("periodic", wait=True)
        return summary

    summary = asyncio.run(run())
    assert calls == ["busy@1.0.0", "demo@2.0.0"]
    assert summary is not None and summary["scan_status"] == "passed"
    assert summary["audit_ref"] == "ok"
    v1 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "demo@1.0.0")
    assert v1["superseded"] is True and v1["status"] == "pending"
    assert not svc._publish_artifact_path("tok-v1").exists()


def test_exhausted_publish_reason_preserved_across_restart_reconcile(tmp_path: Path):
    cfg = _cfg(retry_base_seconds=60.0, retry_max_attempts=1)
    svc = _service(tmp_path, [], lambda *_: {"status": "failed", "error": "original-boom"}, cfg=cfg)
    artifact = _skill_zip()
    async def run_first():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="term@1.0.0", name="term",
            artifact_bytes=artifact, source_artifact_sha256="term-token", version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
    asyncio.run(run_first())
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "term@1.0.0")
    assert rec["status"] == "failed" and rec["retry_exhausted"] is True
    assert rec["scan_reason"] == "original-boom"
    assert not svc._publish_artifact_path("term-token").exists()

    calls_after: list[str] = []
    svc2 = _service(
        tmp_path, [],
        lambda asset, *_a: calls_after.append(asset.asset_id) or _clean_payload("should-not-run"),
        cfg=cfg,
    )
    asyncio.run(svc2.reconcile("startup", wait=True))
    asyncio.run(svc2.wait_idle(timeout=3.0))
    rec2 = svc2.ledger.get_record(ASSET_KIND_SKILL, "publish", "term@1.0.0")
    assert rec2["status"] == "failed"
    assert rec2["scan_reason"] == "original-boom"
    assert rec2["retry_exhausted"] is True
    assert calls_after == []


def test_publish_lock_timeout_keeps_overlay_and_completes_after_lock_release(tmp_path: Path):
    import fcntl

    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload("ok-after-lock"),
        cfg=_cfg(publish_placeholder_timeout_seconds=0.05),
    )

    async def run():
        lock_path = svc.ledger.lock_path
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        holder = lock_path.open("a+", encoding="utf-8")
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        try:
            summary = await svc.enqueue_publish_artifact_scan(
                asset_kind=ASSET_KIND_SKILL,
                asset_id="locked@1.0.0",
                name="locked",
                artifact_bytes=_make_zip({"SKILL.md": b"lock"}),
                source_artifact_sha256="a" * 64,
                version="1.0.0",
            )
            assert summary["scan_status"] == "pending"
            deadline = time.monotonic() + 3.0
            while not svc._deferred_publish and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert svc._deferred_publish, "lock timeout should defer instead of dropping the scan"
            mid = svc.get_publish_summary(ASSET_KIND_SKILL, "locked")
            assert mid is not None and mid["scan_status"] == "pending"
            assert svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "locked@1.0.0") is None
            fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
        finally:
            holder.close()
        deadline = time.monotonic() + 8.0
        final = svc.get_publish_summary(ASSET_KIND_SKILL, "locked")
        while time.monotonic() < deadline:
            final = svc.get_publish_summary(ASSET_KIND_SKILL, "locked")
            if final is not None and final.get("scan_status") == "passed":
                break
            await asyncio.sleep(0.05)
        await svc.wait_idle(timeout=3.0)
        record = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "locked@1.0.0")
        return mid, final, record

    mid, final, record = asyncio.run(run())
    assert mid["scan_status"] == "pending"
    assert final is not None and final["scan_status"] == "passed"
    assert final["audit_ref"] == "ok-after-lock"
    assert record is not None and record["status"] == "passed"
    assert record["superseded"] is False


def test_publish_same_token_different_versions_and_rollback_supersede(tmp_path: Path):
    calls: list[str] = []

    def scanner(asset, *_a):
        calls.append(asset.asset_id)
        return _clean_payload(f"ok-{asset.asset_id}")

    svc = _service(tmp_path, [], scanner, cfg=_cfg())
    same_token = "b" * 64

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="roll@1.0.0", name="roll",
            artifact_bytes=_make_zip({"SKILL.md": b"same"}), source_artifact_sha256=same_token, version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="roll@2.0.0", name="roll",
            artifact_bytes=_make_zip({"SKILL.md": b"same"}), source_artifact_sha256=same_token, version="2.0.0",
        )
        await svc.wait_idle(timeout=3.0)
        v1 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "roll@1.0.0")
        v2 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "roll@2.0.0")
        first, second = v1, v2
        # Re-publish the older version with a new request (rollback): allowed and supersedes v2.
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="roll@1.0.0", name="roll",
            artifact_bytes=_make_zip({"SKILL.md": b"same"}), source_artifact_sha256=same_token, version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)
        v1_again = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "roll@1.0.0")
        v2_after = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "roll@2.0.0")
        summary = svc.get_publish_summary(ASSET_KIND_SKILL, "roll")
        return first, second, v1_again, v2_after, summary

    first, second, v1_again, v2_after, summary = asyncio.run(run())
    assert first["superseded"] is True
    assert first["superseded_by"] == second["publish_request_id"] != same_token
    assert v1_again["superseded"] is False
    assert v2_after["superseded"] is True
    assert v2_after["superseded_by"] == v1_again["publish_request_id"] != same_token
    assert summary is not None and summary["audit_ref"] == "ok-roll@1.0.0"
    assert calls == ["roll@1.0.0", "roll@2.0.0", "roll@1.0.0"]


def test_publish_same_requested_ts_uses_monotonic_seq_and_rejects_stale_order(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    ledger = svc.ledger
    ts = 1000.0
    assert ledger.begin_publish_record(
        ASSET_KIND_SKILL, "publish", "tie@1", "tie", "t1" * 21 + "t", ts,
        {"status": "passed", "audit_ref": "first"},
        request_id="req-1", request_seq=1,
    ) == mod.PUBLISH_BEGIN_OK
    assert ledger.begin_publish_record(
        ASSET_KIND_SKILL, "publish", "tie@2", "tie", "t2" * 21 + "t", ts,
        {"status": "passed", "audit_ref": "second"},
        request_id="req-2", request_seq=2,
    ) == mod.PUBLISH_BEGIN_OK
    newest = ledger.find_publish_record(ASSET_KIND_SKILL, "tie")
    assert newest is not None and newest["asset_id"] == "tie@2" and newest["audit_ref"] == "second"
    assert ledger.get_record(ASSET_KIND_SKILL, "publish", "tie@1")["superseded_by"] == "req-2"
    # Stale retry of the older same-key record cannot resurrect it.
    assert ledger.begin_publish_record(
        ASSET_KIND_SKILL, "publish", "tie@1", "tie", "t1" * 21 + "t", ts,
        {"status": "passed", "audit_ref": "stale-retry"},
        request_id="req-1", request_seq=1,
    ) == mod.PUBLISH_BEGIN_SUPERSEDED
    # Out-of-order older request for a new version is stale and must not supersede newer.
    assert ledger.begin_publish_record(
        ASSET_KIND_SKILL, "publish", "tie@0", "tie", "t0" * 21 + "t", ts,
        {"status": "passed", "audit_ref": "ancient"},
        request_id="req-0", request_seq=0,
    ) == mod.PUBLISH_BEGIN_STALE
    newest = ledger.find_publish_record(ASSET_KIND_SKILL, "tie")
    assert newest is not None and newest["asset_id"] == "tie@2"
    stale_tombstone = ledger.get_record(ASSET_KIND_SKILL, "publish", "tie@0")
    assert stale_tombstone is not None
    assert stale_tombstone["superseded"] is True and stale_tombstone["superseded_by"] == "req-2"
    seqs = [mod._next_publish_seq() for _ in range(5)]
    assert seqs == sorted(seqs) and len(set(seqs)) == 5


def test_publish_scan_list_attach_omits_risk_details_but_detail_keeps_them(tmp_path: Path):
    def scanner(*_a):
        return {
            "scan_id": "scan-finding",
            "status": "completed",
            "overall_risk_level": "medium",
            "risks": [{"rule_id": "R1", "severity": "medium", "message": "m"}],
            "audit_log": [{"stage": "regex_txt", "level": "info", "message": "ok"}],
            "flow_used": "skill_v1_clean_flow",
        }

    svc = _service(tmp_path, [], scanner, cfg=_cfg())

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="risky@1.0.0", name="risky",
            artifact_bytes=_make_zip({"SKILL.md": b"risky"}), source_artifact_sha256="c" * 64, version="1.0.0",
        )
        await svc.wait_idle(timeout=3.0)

    asyncio.run(run())
    set_scan_service(svc)
    try:
        detail = {"name": "risky"}
        mod.attach_publish_scan_fields(detail, ASSET_KIND_SKILL, "risky")
        assert detail["publish_scan"]["findings_summary"]["risks"]
        listed = {"name": "risky"}
        mod.attach_publish_scan_fields(listed, ASSET_KIND_SKILL, "risky", include_risks=False)
        assert "risks" not in listed["publish_scan"]["findings_summary"]
        assert listed["publish_scan"]["findings_summary"]["count"] >= 1
    finally:
        set_scan_service(None)


def test_cli_timeout_kills_grandchild_after_leader_exits(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    grand_pid_file = tmp_path / "leader_exited_grand_pid.txt"
    script = tmp_path / "leader_exits.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "if '--version' in sys.argv:\n"
        "    raise SystemExit(0)\n"
        "code = \"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); \"\n"
        f"code += \"open({str(grand_pid_file)!r}, 'w').write(str(__import__('os').getpid())); time.sleep(30)\"\n"
        "subprocess.Popen([sys.executable, '-c', code])\n"
        "time.sleep(0.1)\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )
    channel = SkillScanChannel(cli_probe=lambda: True, cli_command=[sys.executable, str(script)])
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="", timeout_seconds=0.6)))
    assert outcome.source == "none" and outcome.error and "cli_timeout" in outcome.error
    deadline = time.monotonic() + 3.0
    grand_pid = None
    while time.monotonic() < deadline:
        if grand_pid_file.exists() and grand_pid_file.read_text().strip():
            grand_pid = int(grand_pid_file.read_text().strip())
            break
        time.sleep(0.05)
    assert grand_pid is not None
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(grand_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        try:
            stat_text = Path(f"/proc/{grand_pid}/stat").read_text()
            if ") Z " in stat_text:
                alive = False
                break
        except OSError:
            alive = False
            break
        time.sleep(0.05)
    if alive:
        try:
            os.kill(grand_pid, 9)
        except OSError:
            pass
    assert not alive, "grandchild survived after leader exited and CLI timed out"


def test_publish_same_token_terminal_cleanup_keeps_artifact_needed_by_other_version(tmp_path: Path):
    started_v1 = asyncio.Event()
    release_v1 = asyncio.Event()
    token = "d" * 64

    def scanner(asset, *_a):
        async def run_one():
            if asset.asset_id == "same@1.0.0":
                started_v1.set()
                await release_v1.wait()
                return _clean_payload("v1-ok")
            return {
                "scan_id": "v2-fail",
                "status": "failed",
                "error": "transient",
                "overall_risk_level": "unknown",
                "risks": [],
                "audit_log": [],
            }
        return run_one()

    svc = _service(
        tmp_path,
        [],
        scanner,
        cfg=_cfg(retry_base_seconds=60.0, retry_max_attempts=3),
    )

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="same@1.0.0", name="same",
            artifact_bytes=_skill_zip(), source_artifact_sha256=token, version="1.0.0",
        )
        await asyncio.wait_for(started_v1.wait(), timeout=2.0)
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL, asset_id="same@2.0.0", name="same",
            artifact_bytes=_skill_zip(), source_artifact_sha256=token, version="2.0.0",
        )
        # Let v2 finish as retryable failure before releasing v1 to terminal success.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            rec = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "same@2.0.0")
            if rec is not None and rec.get("status") == "failed":
                break
            await asyncio.sleep(0.02)
        release_v1.set()
        await svc.wait_idle(timeout=3.0)
        v1 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "same@1.0.0")
        v2 = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "same@2.0.0")
        path = svc._publish_artifact_path(token)
        return v1, v2, path.exists()

    v1, v2, artifact_exists = asyncio.run(run())
    assert v1 is not None and v1["status"] == "passed" and v1["superseded"] is True
    assert v2 is not None and v2["status"] == "failed" and not v2.get("retry_exhausted")
    assert artifact_exists, "v1 terminal cleanup must not delete bytes v2 needs for retry"


def test_deferred_worker_slow_write_cannot_drop_newer_republish_same_key(tmp_path: Path, monkeypatch):
    import fcntl
    import threading

    scanned: list[bytes] = []

    def scanner(_asset, artifact_bytes, *_a):
        with zipfile.ZipFile(io.BytesIO(artifact_bytes)) as zf:
            content = zf.read("SKILL.md")
        scanned.append(content)
        return _clean_payload(f"ok-{content.decode()}")

    cfg = _cfg(publish_placeholder_timeout_seconds=0.05, max_inflight_scans=4)
    svc = _service(tmp_path, [], scanner, cfg=cfg)
    original = svc._ensure_publish_placeholder
    token_a = "a" * 64
    token_b = "b" * 64
    attempts: dict[str, int] = {}
    a_holding = threading.Event()
    release_a = threading.Event()
    a_done = threading.Event()
    allow_b = threading.Event()
    lock_path = svc.ledger.lock_path

    def fake_placeholder(pseudo, fields, pending_fields, *, timeout=30.0):
        token = str(fields.get("source_artifact_sha256") or "")
        count = attempts.get(token, 0) + 1
        attempts[token] = count
        if token == token_a:
            if count == 1:
                return mod.PUBLISH_BEGIN_TIMEOUT
            # Slow ledger write: hold the real cross-process lock while the
            # same-key republish B arrives and defers its own entry.
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            holder = lock_path.open("a+", encoding="utf-8")
            fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
            a_holding.set()
            try:
                release_a.wait(3.0)
            finally:
                try:
                    fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
                finally:
                    holder.close()
            try:
                return original(pseudo, fields, pending_fields, timeout=timeout)
            finally:
                a_done.set()
        if token == token_b:
            if count == 1:
                return mod.PUBLISH_BEGIN_TIMEOUT
            allow_b.wait(3.0)
            return original(pseudo, fields, pending_fields, timeout=timeout)
        return original(pseudo, fields, pending_fields, timeout=timeout)

    monkeypatch.setattr(svc, "_ensure_publish_placeholder", fake_placeholder)
    key = svc.ledger._key(ASSET_KIND_SKILL, "publish", "race@1.0.0")

    async def run():
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL,
            asset_id="race@1.0.0",
            name="race",
            artifact_bytes=_make_zip({"SKILL.md": b"A"}),
            source_artifact_sha256=token_a,
            version="1.0.0",
        )
        assert await asyncio.to_thread(a_holding.wait, 3.0)
        entry_a = svc._deferred_publish.get(key)
        assert entry_a is not None
        await svc.enqueue_publish_artifact_scan(
            asset_kind=ASSET_KIND_SKILL,
            asset_id="race@1.0.0",
            name="race",
            artifact_bytes=_make_zip({"SKILL.md": b"B"}),
            source_artifact_sha256=token_b,
            version="1.0.1",
        )
        deadline = time.monotonic() + 3.0
        entry_b = None
        while time.monotonic() < deadline:
            candidate = svc._deferred_publish.get(key)
            if (
                isinstance(candidate, dict)
                and candidate is not entry_a
                and str(candidate.get("fields", {}).get("source_artifact_sha256") or "") == token_b
            ):
                entry_b = candidate
                break
            await asyncio.sleep(0.02)
        assert entry_b is not None, "B should defer while A's slow write holds the ledger lock"
        assert svc.get_publish_summary(ASSET_KIND_SKILL, "race")["scan_status"] == "pending"
        release_a.set()
        assert await asyncio.to_thread(a_done.wait, 3.0)
        # Old worker A returned OK while E2 (B) is the current deferred entry.
        await asyncio.sleep(0.1)
        assert svc._deferred_publish.get(key) is entry_b, "old worker must not pop newer deferred entry"
        mid = svc.get_publish_summary(ASSET_KIND_SKILL, "race")
        assert mid is not None and mid["scan_status"] == "pending"
        assert scanned == [], "old request A must not be scanned"
        allow_b.set()
        deadline = time.monotonic() + 5.0
        final = svc.get_publish_summary(ASSET_KIND_SKILL, "race")
        while time.monotonic() < deadline:
            final = svc.get_publish_summary(ASSET_KIND_SKILL, "race")
            if final is not None and final.get("scan_status") == "passed":
                break
            await asyncio.sleep(0.03)
        await svc.wait_idle(timeout=3.0)
        return final

    final = asyncio.run(run())
    assert scanned == [b"B"], f"expected only newer B scanned, got {scanned!r}"
    assert final is not None and final["audit_ref"] == "ok-B"
    record = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "race@1.0.0")
    assert record is not None and record["source_artifact_sha256"] == token_b
    assert record["status"] == "passed" and record["superseded"] is False
    overlay_entry = svc._publish_pending_overlay.get(key)
    assert overlay_entry is None


def test_abandoned_failed_overlay_is_persisted_and_cleared_on_periodic_reconcile(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload(), cfg=_cfg())
    pseudo = DiscoveredAsset(
        asset_kind=ASSET_KIND_SKILL,
        root_id="publish",
        asset_id="stuck@1.0.0",
        name="stuck",
        path=Path("stuck"),
        scan_profile=mod.PROFILE_SKILL_V1,
        target_kind="skill",
    )
    fields = svc._publish_fields(pseudo, "e" * 64, version="1.0.0")
    fields["publish_requested_at_ts"] = time.time()
    fields["publish_request_seq"] = mod._next_publish_seq()
    fields["publish_request_id"] = "abandoned-request"
    key = svc.ledger._key(ASSET_KIND_SKILL, "publish", "stuck@1.0.0")
    svc._mark_publish_overlay_failed(
        pseudo, fields, svc.config(), reason="publish_artifact_lock_timeout"
    )
    assert key in svc._publish_overlay_keep
    asyncio.run(svc.reconcile("periodic", wait=True))
    assert key not in svc._publish_pending_overlay
    assert key not in svc._publish_overlay_keep
    record = svc.ledger.get_record(ASSET_KIND_SKILL, "publish", "stuck@1.0.0")
    assert record is not None
    assert record["status"] == "failed"
    assert record["scan_reason"] == "publish_artifact_lock_timeout"
    assert record["retry_exhausted"] is True


def test_mcp_attach_scan_fields_slim_list_keeps_detail_risks(tmp_path: Path, monkeypatch):
    from jiuwenswarm.server.runtime.mcp import registry

    svc = _service(tmp_path, [], lambda *_: _clean_payload(), cfg=_cfg())
    svc.ledger.upsert_record(
        ASSET_KIND_AGENT_MCP,
        "mcp.local",
        "risky-mcp",
        {
            "name": "risky-mcp",
            "status": "finding_present",
            "scan_reason": "risk_info_observed",
            "risk_level": "medium",
            "coverage_level": "partial",
            "scanner_source": "rest",
            "scan_profile": mod.PROFILE_PACKAGE_GENERIC_V1,
            "audit_ref": "scan-1",
            "findings_summary": {
                "count": 1,
                "by_severity": {"medium": 1},
                "risks": [{"rule_id": "R1", "severity": "medium"}],
            },
        },
    )
    set_scan_service(svc)
    try:
        detail = {"name": "risky-mcp"}
        registry._attach_mcp_scan_fields(detail, "risky-mcp", include_risks=True)
        assert detail["scan"]["findings_summary"]["risks"]
        listed = {"name": "risky-mcp"}
        registry._attach_mcp_scan_fields(listed, "risky-mcp", include_risks=False)
        assert "risks" not in listed["scan"]["findings_summary"]
        assert listed["scan"]["findings_summary"]["count"] == 1
    finally:
        set_scan_service(None)
