"""Targeted tests for monitor-mode asset scan ledger/reconciler (Phase 1)."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import sys
import time
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("jiuwenswarm.common.asset_scan")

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
    asset_scan_loop,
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


def _ensure_e2a_stub(monkeypatch) -> None:
    if importlib.util.find_spec("e2a") is not None:
        return
    e2a_pkg = types.ModuleType("e2a")
    e2a_pkg.__path__ = []
    provider_domains = types.ModuleType("e2a.provider_domains")
    provider_domains.PROVIDER_DOMAIN_MCP_REGISTRY = "mcp_registry_test"
    e2a_pkg.provider_domains = provider_domains
    monkeypatch.setitem(sys.modules, "e2a", e2a_pkg)
    monkeypatch.setitem(sys.modules, "e2a.provider_domains", provider_domains)


@pytest.fixture
def ensure_e2a(monkeypatch):
    _ensure_e2a_stub(monkeypatch)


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


def test_scan_url_resolution_uses_env_or_asset_scan_section_only(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.common.agentos_runtime.is_agentos_runtime", lambda: True)
    monkeypatch.setenv("JIUWENSWARM_ASSET_SCAN_MODE", "monitor")
    monkeypatch.delenv("JIUWENSWARM_SKILLSCAN_URL", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SKILLSCAN_TOKEN", raising=False)
    monkeypatch.setenv("SKILLSCAN_URL", "http://legacy-env.local")
    monkeypatch.setenv("SKILLSCAN_TOKEN", "legacy-token")
    fake_config = types.ModuleType("jiuwenswarm.common.config")
    fake_config.get_config_raw = lambda: {"features": {"asset_scan": {"skillscan_url": "http://legacy-cfg.local"}}}
    monkeypatch.setitem(sys.modules, "jiuwenswarm.common.config", fake_config)
    cfg = mod.resolve_scan_config()
    assert cfg.skillscan_url == "" and cfg.skillscan_token == ""
    fake_config.get_config_raw = lambda: {
        "asset_scan": {"skillscan_url": "http://cfg.local/", "skillscan_token": "cfg-token"}
    }
    cfg = mod.resolve_scan_config()
    assert cfg.skillscan_url == "http://cfg.local/" and cfg.skillscan_token == "cfg-token"
    monkeypatch.setenv("JIUWENSWARM_SKILLSCAN_URL", "http://env.local")
    monkeypatch.setenv("JIUWENSWARM_SKILLSCAN_TOKEN", "env-token")
    cfg = mod.resolve_scan_config()
    assert cfg.skillscan_url == "http://env.local" and cfg.skillscan_token == "env-token"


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
    channel = SkillScanChannel()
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


# ── REST channel ─────────────────────────────────────────────────────────────


def test_rest_channel_uploads_polls_and_maps_none_to_generic_observed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    archive = _make_zip({"SKILL.md": b"hello"})
    requests: list[tuple[str, str]] = []
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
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
        http_transport=httpx.MockTransport(handler)
    )
    outcome = asyncio.run(channel.scan(asset, archive, _cfg(skillscan_url="http://scanner.local")))
    assert outcome.source == "rest"
    assert outcome.scan_id == "scan-42"
    assert requests[0] == ("POST", "http://scanner.local/scans")
    assert ("GET", "http://scanner.local/scans/scan-42") in requests
    assert ("DELETE", "http://scanner.local/scans/scan-42") not in requests
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "degraded"


def test_rest_package_endpoint_and_fatal_http_status(tmp_path: Path):
    asset = _mcp_asset(tmp_path)
    archive = _make_zip({"manifest.json": b"{}", "mcp.json": b"{}"})
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(413, json={"detail": "too large"})

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(channel.scan(asset, archive, _cfg(skillscan_url="http://scanner.local")))
    assert seen_paths == ["/package-scans"]
    assert outcome.source == "none"
    assert outcome.unavailable is False
    assert "http_413" in (outcome.error or "")
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "failed"


def test_rest_connection_error_is_unavailable(tmp_path: Path):
    asset = _skill_asset(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    assert outcome.source == "none"
    assert outcome.unavailable is True
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "unavailable"


def test_scan_transport_defaults_match_skillhub():
    assert mod.DEFAULT_SCAN_TIMEOUT_SECONDS == 300.0
    assert mod.DEFAULT_POLL_INTERVAL_SECONDS == 1.0
    assert mod.DEFAULT_SCAN_CONNECT_TIMEOUT_SECONDS == 5.0


def test_rest_request_connect_timeouts_match_skillhub_and_respect_deadline(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    seen: list[tuple[str, dict[str, float]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, dict(request.extensions.get("timeout") or {})))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-connect", "status": "running"})
        return httpx.Response(200, json=_clean_payload("scan-connect"))

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    archive = _make_zip({"SKILL.md": b"x"})

    outcome = asyncio.run(
        channel.scan(
            asset,
            archive,
            _cfg(skillscan_url="http://scanner.local", poll_interval_seconds=0.01, timeout_seconds=300.0),
        )
    )
    assert outcome.source == "rest"
    post_timeout = next(timeout for method, timeout in seen if method == "POST")
    get_timeout = next(timeout for method, timeout in seen if method == "GET")
    assert post_timeout["connect"] == 5.0
    assert get_timeout["connect"] == 5.0

    seen.clear()
    clamped = asyncio.run(
        channel.scan(
            asset,
            archive,
            _cfg(skillscan_url="http://scanner.local", poll_interval_seconds=0.01, timeout_seconds=0.2),
        )
    )
    assert clamped.source == "rest"
    post_timeout = next(timeout for method, timeout in seen if method == "POST")
    get_timeout = next(timeout for method, timeout in seen if method == "GET")
    assert 0.0 < post_timeout["connect"] <= 0.2
    assert 0.0 < get_timeout["connect"] <= 0.2
    assert 0.0 < get_timeout["read"] <= 0.2


def test_rest_polls_pending_statuses_and_pending_404_without_delete(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    requests: list[tuple[str, str]] = []
    polls = {"n": 0}
    pending_404 = {"error": "scan_not_found", "details": "Scan has not completed yet"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-pending", "status": "queued"})
        assert request.method == "GET"
        polls["n"] += 1
        if polls["n"] == 1:
            return httpx.Response(200, json={"scan_id": "scan-pending", "status": "queued", "risks": None})
        if polls["n"] == 2:
            return httpx.Response(
                200,
                json={"scan_id": "scan-pending", "status": "running", "risks": [{"severity": "high"}]},
            )
        if polls["n"] == 3:
            return httpx.Response(200, json={"scan_id": "scan-pending", "status": "pending", "risks": None})
        if polls["n"] == 4:
            return httpx.Response(200, json={"scan_id": "scan-pending", "status": "in_progress", "risks": None})
        if polls["n"] == 5:
            return httpx.Response(404, json={"detail": pending_404})
        if polls["n"] == 6:
            return httpx.Response(404, json=pending_404)
        return httpx.Response(
            200,
            json={"scan_id": "scan-pending", "status": "completed", "overall_risk_level": "none", "risks": []},
        )

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    assert outcome.source == "rest"
    assert outcome.payload is not None and outcome.payload["status"] == "completed"
    assert polls["n"] == 7
    assert requests[0] == ("POST", "http://scanner.local/scans")
    assert ("GET", "http://scanner.local/scans/scan-pending") in requests
    assert ("DELETE", "http://scanner.local/scans/scan-pending") not in requests
    assert classify_scan_outcome(asset, outcome, _cfg())["status"] == "passed"


def test_rest_timeout_deletes_scan_best_effort(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    requests: list[tuple[str, str]] = []
    delete_timeouts: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan/timeout", "status": "running"})
        if request.method == "DELETE":
            delete_timeouts.append(dict(request.extensions.get("timeout") or {}))
            return httpx.Response(204)
        return httpx.Response(200, json={"scan_id": "scan/timeout", "status": "pending"})

    cfg = _cfg(skillscan_url="http://scanner.local", poll_interval_seconds=0.01, timeout_seconds=0.05)
    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), cfg))
    assert outcome.source == "none"
    assert outcome.unavailable is True
    assert "poll_timeout" in (outcome.error or "")
    assert requests[0] == ("POST", "http://scanner.local/scans")
    assert ("GET", "http://scanner.local/scans/scan%2Ftimeout") in requests
    assert requests[-1] == ("DELETE", "http://scanner.local/scans/scan%2Ftimeout")
    assert delete_timeouts and delete_timeouts[-1]["connect"] == 1.0
    assert delete_timeouts[-1]["read"] == 2.0
    assert classify_scan_outcome(asset, outcome, cfg)["status"] == "unavailable"


def test_rest_poll_error_deletes_and_ignores_delete_failure(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-err", "status": "running"})
        if request.method == "DELETE":
            raise httpx.ConnectError("delete boom", request=request)
        raise httpx.ReadError("poll boom", request=request)

    cfg = _cfg(skillscan_url="http://scanner.local", poll_interval_seconds=0.01, timeout_seconds=1.0)
    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), cfg))
    error = outcome.error or ""
    assert outcome.source == "none"
    assert outcome.unavailable is True
    assert "poll_failed" in error and "ReadError" in error and "poll boom" in error
    assert ("GET", "http://scanner.local/scans/scan-err") in requests
    assert ("DELETE", "http://scanner.local/scans/scan-err") in requests
    assert classify_scan_outcome(asset, outcome, cfg)["status"] == "unavailable"


def test_rest_immediate_create_result_does_not_delete(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
        return httpx.Response(
            202,
            json={"scan_id": "scan-immediate", "status": "completed", "overall_risk_level": "none", "risks": []},
        )

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    assert outcome.source == "rest"
    assert outcome.scan_id == "scan-immediate"
    assert requests == [("POST", "http://scanner.local/scans")]


def test_rest_non_pending_404_is_diagnostic_terminal_without_delete(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, str(request.url)))
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-missing", "status": "running"})
        return httpx.Response(404, json={"detail": {"error": "scan_not_found", "details": "Scan expired"}})

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(
        channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local"))
    )
    error = outcome.error or ""
    assert outcome.source == "none"
    assert outcome.unavailable is True
    assert "poll_http_404" in error and "scan_not_found" in error and "Scan expired" in error
    assert ("GET", "http://scanner.local/scans/scan-missing") in requests
    assert ("DELETE", "http://scanner.local/scans/scan-missing") not in requests


# ── Publish artifact scanning ────────────────────────────────────────────────






# ── API attachment helper ────────────────────────────────────────────────────


def test_attach_scan_fields_and_disabled_shape(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    cfg = _cfg(requested=True, enabled=False, effective="off")
    svc = _service(tmp_path, [root], lambda *_: None, cfg=cfg)
    set_scan_service(svc)
    try:
        payload = {"name": "demo-skill", "skill_type": "normal"}
        before = dict(payload)
        result = attach_asset_scan_fields(payload, "skill", "demo-skill", root_ids=("agent_skills",))
        assert result is payload
        assert payload == before
        assert not any(key.startswith("scan") for key in payload)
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


def test_rest_real_contract_clean_skill_is_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"scan_id": "scan-real", "status": "running"})
        return httpx.Response(200, json=_clean_payload("scan-real"))

    channel = SkillScanChannel(http_transport=httpx.MockTransport(handler))
    outcome = asyncio.run(channel.scan(asset, _make_zip({"SKILL.md": b"x"}), _cfg(skillscan_url="http://scanner.local")))
    fields = classify_scan_outcome(asset, outcome, _cfg())
    assert fields["status"] == "passed"
    assert fields["flow_used"] == "skill_v1_clean_flow"

    package = _mcp_asset(tmp_path)
    pkg_outcome = asyncio.run(channel.scan(package, _make_zip({"manifest.json": b"{}"}), _cfg(skillscan_url="http://scanner.local")))
    assert classify_scan_outcome(package, pkg_outcome, _cfg())["status"] == "generic_observed"


def test_mcp_registry_scan_guard_exception_does_not_break_api(monkeypatch, ensure_e2a):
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
        channel=SkillScanChannel(),
        roots_provider=lambda: [RootSpec("agent_skills", asset.path.parent, "skill_dirs")],
        config_resolver=lambda: _cfg(retry_base_seconds=0.0, retry_max_attempts=3),
    )
    asyncio.run(unavailable_svc.reconcile("startup", wait=True))
    _skill_asset(tmp_path, name="unavail-new")
    asyncio.run(unavailable_svc.reconcile("operation", wait=True))
    rec = unavailable_svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "unavail-new")
    assert rec["status"] == "unavailable" and rec["retry_count"] == 1 and not rec["retry_exhausted"]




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
    project_dir = tmp_path / "registered-proj"
    extra_dir = tmp_path / "registered-extra"
    agent_root = tmp_path / "agent-root"
    agent_root.mkdir()
    (agent_root / "projects.json").write_text(
        json.dumps(
            {
                "projects": [
                    {
                        "project_id": "p-test",
                        "project_dir": str(project_dir),
                        "additional_dirs": [str(extra_dir)],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_root_dir", lambda *args, **kwargs: agent_root)
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_PROJECT_DIRS", raising=False)
    roots = mod._project_roots()
    paths = {root.path for root in roots}
    assert project_dir / ".agents" / "skills" in paths
    assert project_dir / ".claude" / "skills" in paths
    assert extra_dir / ".agents" / "skills" in paths
    assert any(root.root_id.startswith("project_skills:project:p-test:0:") for root in roots)
    assert any(root.root_id.startswith("project_skills:project:p-test:1:") for root in roots)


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




def test_import_local_mcp_triggers_scan_from_main_loop(monkeypatch):
    pytest.skip("marketplace_ops/import_local_mcp is absent in releases/0.2.10")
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


def test_mcp_bundled_skill_install_triggers_reconcile(monkeypatch, ensure_e2a):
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
    project_dir = tmp_path / "proj-api"
    (project_dir / ".agents" / "skills" / "project-skill").mkdir(parents=True)
    (project_dir / ".agents" / "skills" / "project-skill" / "SKILL.md").write_text("# p\n", encoding="utf-8")
    agent_root = tmp_path / "agent-root"
    agent_root.mkdir()
    (agent_root / "projects.json").write_text(
        json.dumps({"projects": [{"project_id": "p-api", "project_dir": str(project_dir), "additional_dirs": []}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_root_dir", lambda *args, **kwargs: agent_root)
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








def test_unavailable_scanner_short_circuits_without_building_zip_and_resets_on_config_change(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    zip_calls: list[int] = []
    monkeypatch.setattr(mod, "build_scan_zip_from_dir", lambda *a, **k: zip_calls.append(1) or b"zip")
    channel = SkillScanChannel()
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
        channel=SkillScanChannel(),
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
        channel=SkillScanChannel(),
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
























def test_mcp_attach_scan_fields_slim_list_keeps_detail_risks(tmp_path: Path, monkeypatch, ensure_e2a):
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


def test_legacy_publish_data_cleaned_on_startup_without_touching_local_scan(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload("local-ok"))
    local_hash = compute_normalized_hash(asset.path)
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL,
        "agent_skills",
        "demo-skill",
        {
            "name": "demo-skill",
            "status": "passed",
            "scan_reason": "scanner_explicit_passed",
            "risk_level": "none",
            "coverage_level": "full_for_profile",
            "scan_profile": mod.PROFILE_SKILL_V1,
            "scanner_source": "rest",
            "content_hash": local_hash,
            "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
        },
    )
    svc.ledger.upsert_record(
        ASSET_KIND_SKILL,
        "publish",
        "legacy@1.0.0",
        {
            "name": "legacy",
            "status": "passed",
            "scan_reason": "scanner_explicit_passed",
            "risk_level": "none",
            "coverage_level": "full_for_profile",
            "publish_request_id": "req-old",
        },
    )
    artifact_dir = svc.ledger.directory / "publish_artifacts"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "legacy.zip").write_bytes(b"old publish artifact")
    # Legacy publish records must never be attached/read even before cleanup.
    before = svc.get_summary(ASSET_KIND_SKILL, "legacy@1.0.0", root_ids=["publish"])
    assert before["scan_status"] == "untracked"
    payload: dict = {"name": "legacy"}
    attached = attach_asset_scan_fields(payload, ASSET_KIND_SKILL, "legacy@1.0.0", service=svc)
    assert "publish_scan" not in attached

    asyncio.run(svc.reconcile("startup", wait=True))

    assert not artifact_dir.exists()
    records = svc.ledger.snapshot()["records"]
    assert all(rec.get("root_id") != "publish" for rec in records.values() if isinstance(rec, dict))
    local = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert local is not None and local["status"] == "passed" and local["content_hash"] == local_hash
    legacy_summary = svc.get_summary(ASSET_KIND_SKILL, "legacy@1.0.0", root_ids=["publish"])
    assert legacy_summary["scan_status"] == "untracked"
    assert svc.cleanup_legacy_publish_data() == {"records": 0, "files": 0}


def test_publish_scan_api_removed_and_publish_paths_return_no_scan_fields():
    for name in (
        "enqueue_publish_artifact_scan",
        "scan_publish_artifact",
        "attach_publish_scan_fields",
        "resolve_publish_asset_kind",
    ):
        assert not hasattr(mod, name), name
    for name in (
        "enqueue_publish_artifact_scan",
        "scan_artifact",
        "get_publish_summary",
        "cleanup_publish_artifacts",
    ):
        assert not hasattr(AssetScanService, name), name
    from jiuwenswarm.server.runtime.marketplace.asset_publish_service import AssetPublishService

    assert not hasattr(AssetPublishService, "_scan_publish_artifact")
    cfg = _cfg()
    assert not any(field.startswith("publish_") for field in cfg.__dataclass_fields__)


def test_cleanup_runs_when_scan_disabled_and_cleans_regular_artifact_file(tmp_path: Path):
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off"),
    )
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "local", {"status": "passed"})
    artifact = svc.ledger.directory / "publish_artifacts"
    artifact.write_text("legacy artifact file", encoding="utf-8")

    result = asyncio.run(svc.reconcile("startup", wait=True))

    assert result["enabled"] is False
    assert not artifact.exists()
    assert all(rec.get("root_id") != "publish" for rec in svc.ledger.snapshot()["records"].values() if isinstance(rec, dict))
    assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "local") is not None
    assert svc._cleanup_done is True


def test_cleanup_failure_retries_bounded_and_only_marks_done_on_success(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mod, "_CLEANUP_RETRY_BACKOFF_SECONDS", (0.0, 0.0))
    calls = {"n": 0}
    svc = _service(tmp_path, [], lambda *_: _clean_payload(), cfg=_cfg(requested=True, enabled=False, effective="off"))

    def always_fail(**_kwargs):
        calls["n"] += 1
        raise PermissionError("denied")

    monkeypatch.setattr(svc, "cleanup_legacy_publish_data", always_fail)
    for _ in range(5):
        asyncio.run(svc.reconcile("startup", wait=True))
    assert calls["n"] == 3
    assert svc._cleanup_done is False and svc._cleanup_exhausted is True

    calls2 = {"n": 0}
    svc2 = _service(tmp_path / "second", [], lambda *_: _clean_payload(), cfg=_cfg(requested=True, enabled=False, effective="off"))

    def fail_twice_then_ok(**_kwargs):
        calls2["n"] += 1
        if calls2["n"] <= 2:
            raise OSError("busy")
        return {"records": 0, "files": 0}

    monkeypatch.setattr(svc2, "cleanup_legacy_publish_data", fail_twice_then_ok)
    for _ in range(4):
        asyncio.run(svc2.reconcile("startup", wait=True))
    assert calls2["n"] == 3
    assert svc2._cleanup_done is True and svc2._cleanup_exhausted is False


def test_clean_purge_and_cleanup_skip_ledger_write_when_no_legacy_records(tmp_path: Path, monkeypatch):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())

    def boom(*_args, **_kwargs):
        raise AssertionError("ledger should not be mutated when no legacy publish data exists")

    monkeypatch.setattr(svc.ledger, "_mutate", boom)
    assert svc.ledger.has_legacy_publish_records() is False
    assert svc.ledger.purge_legacy_publish_records() == 0
    assert svc.cleanup_legacy_publish_data() == {"records": 0, "files": 0}


def test_find_record_exact_root_skips_legacy_publish_and_generic_include_risks_false(tmp_path: Path):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "dup", {"status": "passed"})
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "dup", {"status": "passed", "name": "dup"})
    assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_id="publish") is None
    assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_id="agent_skills")["status"] == "passed"
    assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup")["root_id"] == "agent_skills"
    assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_ids=["publish"]) is None
    assert svc.ledger.find_record(ASSET_KIND_SKILL, "dup", root_ids=["publish", "agent_skills"])["root_id"] == "agent_skills"

    svc.ledger.upsert_record(
        ASSET_KIND_SKILL,
        "agent_skills",
        "risky-skill",
        {
            "name": "risky-skill",
            "status": "finding_present",
            "scan_reason": "findings_present",
            "risk_level": "high",
            "coverage_level": "partial",
            "scanner_source": "rest",
            "scan_profile": mod.PROFILE_SKILL_V1,
            "audit_ref": "scan-1",
            "content_hash": "hash-risky",
            "findings_summary": {
                "count": 1,
                "by_severity": {"high": 1},
                "risks": [{"rule_id": "R1", "severity": "high"}],
            },
        },
    )
    detail_payload: dict = {"name": "risky-skill"}
    attach_asset_scan_fields(detail_payload, ASSET_KIND_SKILL, "risky-skill", root_ids=("agent_skills",), service=svc, include_risks=True)
    assert detail_payload["scan"]["findings_summary"]["risks"]
    assert detail_payload["scan"]["content_hash"] == "hash-risky"
    list_payload: dict = {"name": "risky-skill"}
    attach_asset_scan_fields(list_payload, ASSET_KIND_SKILL, "risky-skill", root_ids=("agent_skills",), service=svc, include_risks=False)
    assert "risks" not in list_payload["scan"]["findings_summary"]
    assert list_payload["scan"]["findings_summary"]["count"] == 1
    assert list_payload["scan"]["content_hash"] == "hash-risky"


def test_asset_scan_loop_disabled_cleans_legacy_and_lock_busy_retries_short(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    assert 2.0 <= mod._CLEANUP_LOCK_TIMEOUT_SECONDS <= 5.0
    monkeypatch.setattr(mod, "_CLEANUP_LOCK_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr(mod, "_CLEANUP_RETRY_BACKOFF_SECONDS", (0.05, 0.05))
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off", interval_seconds=60),
    )
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})
    artifact = svc.ledger.directory / "publish_artifacts"
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "legacy.zip").write_bytes(b"legacy")

    async def scenario():
        import fcntl

        svc.ledger.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(svc.ledger.lock_path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        stop = asyncio.Event()
        start = time.monotonic()
        task = asyncio.create_task(asset_scan_loop(stop, service=svc))
        try:
            await asyncio.sleep(0.28)
            assert svc._cleanup_done is False
            assert svc._cleanup_attempts >= 1
            assert svc.ledger.has_legacy_publish_records() is True
            assert time.monotonic() - start < 1.5
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
        await asyncio.wait_for(task, timeout=2.0)
        elapsed = time.monotonic() - start
        assert svc._cleanup_done is True
        assert svc.ledger.has_legacy_publish_records() is False
        assert not artifact.exists()
        assert elapsed < 2.5

    asyncio.run(scenario())


def test_asset_scan_loop_disabled_gives_up_after_bounded_lock_timeouts(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setattr(mod, "_CLEANUP_LOCK_TIMEOUT_SECONDS", 0.08)
    monkeypatch.setattr(mod, "_CLEANUP_RETRY_BACKOFF_SECONDS", (0.02, 0.02))
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off", interval_seconds=60),
    )
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})

    async def scenario():
        import fcntl

        handle = open(svc.ledger.lock_path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            stop = asyncio.Event()
            start = time.monotonic()
            task = asyncio.create_task(asset_scan_loop(stop, service=svc))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not svc._cleanup_exhausted:
                await asyncio.sleep(0.01)
            elapsed = time.monotonic() - start
            assert svc._cleanup_done is False
            assert svc._cleanup_exhausted is True
            assert svc._cleanup_attempts == mod._CLEANUP_MAX_ATTEMPTS
            assert elapsed < 1.5
            assert svc.ledger.has_legacy_publish_records() is True
            assert svc._cleanup_retry_after > time.time()
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    asyncio.run(scenario())


def test_asset_scan_loop_enabled_runs_cleanup_before_long_period(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=True, effective="monitor", interval_seconds=60),
    )
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})
    artifact = svc.ledger.directory / "publish_artifacts"
    artifact.mkdir(parents=True, exist_ok=True)
    (artifact / "legacy.zip").write_bytes(b"legacy")

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(asset_scan_loop(stop, service=svc))
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not svc._cleanup_done:
                await asyncio.sleep(0.02)
            assert svc._cleanup_done is True
            assert svc.ledger.has_legacy_publish_records() is False
            assert not artifact.exists()
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)
            await svc.wait_idle(timeout=1.0)

    asyncio.run(scenario())


def test_cleanup_legacy_publish_data_short_lock_timeout_raises_and_retries(tmp_path: Path, monkeypatch):
    svc = _service(tmp_path, [], lambda *_: _clean_payload())
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})
    import fcntl

    handle = open(svc.ledger.lock_path, "a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            svc.cleanup_legacy_publish_data(lock_timeout=0.12)
        elapsed = time.monotonic() - start
        assert 0.08 <= elapsed < 1.0
        assert svc.ledger.has_legacy_publish_records() is True
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
    result = svc.cleanup_legacy_publish_data(lock_timeout=0.2)
    assert result["records"] == 1
    assert svc.ledger.has_legacy_publish_records() is False


def test_asset_scan_loop_cancel_propagates_and_cleans_up_background_task(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=True, effective="monitor", interval_seconds=60),
    )

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(asset_scan_loop(stop, service=svc))
        await asyncio.sleep(0.05)
        assert svc._running is True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)
        assert svc._running is False
        bg = [t for t in asyncio.all_tasks() if t.get_name() == "asset-scan-startup-cleanup" and not t.done()]
        assert bg == []

    asyncio.run(scenario())


def test_asset_scan_loop_disabled_recovers_after_exhausted_when_lock_released(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setattr(mod, "_CLEANUP_LOCK_TIMEOUT_SECONDS", 0.08)
    monkeypatch.setattr(mod, "_CLEANUP_RETRY_BACKOFF_SECONDS", (0.02, 0.02))
    monkeypatch.setattr(mod, "_CLEANUP_EXHAUSTED_RETRY_SECONDS", 0.05)
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off", interval_seconds=60),
    )
    svc.ledger.upsert_record(ASSET_KIND_SKILL, "publish", "legacy@1.0.0", {"status": "passed"})

    async def scenario():
        import fcntl

        handle = open(svc.ledger.lock_path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        stop = asyncio.Event()
        task = asyncio.create_task(asset_scan_loop(stop, service=svc))
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not svc._cleanup_exhausted:
                await asyncio.sleep(0.01)
            assert svc._cleanup_exhausted is True
            assert svc.ledger.has_legacy_publish_records() is True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not svc._cleanup_done:
            await asyncio.sleep(0.01)
        assert svc._cleanup_done is True
        assert svc._cleanup_exhausted is False
        assert svc.ledger.has_legacy_publish_records() is False
        stop.set()
        await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(scenario())


def test_cleanup_exhausted_allows_periodic_bounded_retry_via_reconcile(tmp_path: Path, monkeypatch):
    assert mod._CLEANUP_EXHAUSTED_RETRY_SECONDS == 3600.0
    monkeypatch.setattr(mod, "_CLEANUP_RETRY_BACKOFF_SECONDS", (0.0, 0.0))
    monkeypatch.setattr(mod, "_CLEANUP_EXHAUSTED_RETRY_SECONDS", 0.05)
    svc = _service(
        tmp_path,
        [],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off", interval_seconds=60),
    )
    calls = {"n": 0}

    def flaky(**_kwargs):
        calls["n"] += 1
        if calls["n"] <= 4:
            raise TimeoutError("ledger lock busy")
        return {"records": 0, "files": 0}

    monkeypatch.setattr(svc, "cleanup_legacy_publish_data", flaky)
    for _ in range(3):
        asyncio.run(svc.reconcile("startup", wait=True))
    assert calls["n"] == 3
    assert svc._cleanup_exhausted is True and svc._cleanup_done is False
    # Before the exhausted retry window no new attempt is made.
    asyncio.run(svc.reconcile("periodic", wait=True))
    assert calls["n"] == 3
    time.sleep(0.06)
    # Window elapsed: one bounded probe; failure re-exhausts with a fresh window.
    asyncio.run(svc.reconcile("periodic", wait=True))
    assert calls["n"] == 4
    assert svc._cleanup_exhausted is True and svc._cleanup_done is False
    asyncio.run(svc.reconcile("periodic", wait=True))
    assert calls["n"] == 4
    time.sleep(0.06)
    asyncio.run(svc.reconcile("periodic", wait=True))
    assert calls["n"] == 5
    assert svc._cleanup_done is True and svc._cleanup_exhausted is False


# ── Manual rescan (skills.rescan) ──────────────────────────────────────────


def test_manual_rescan_forces_same_hash_scan_and_leaves_other_assets(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    other_dir = asset.path.parent / "other-skill"
    other_dir.mkdir()
    (other_dir / "SKILL.md").write_text("---\nname: other\ndescription: test\n---\n# other\n", encoding="utf-8")
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return _clean_payload(f"manual-{len(calls)}")

    svc = _service(tmp_path, [root], scanner)

    async def scenario():
        await svc.reconcile("startup", wait=True)
        assert calls == []
        assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "other-skill")["status"] == "untracked"

        result = await svc.rescan_asset("demo-skill", root_ids=("agent_skills",))
        assert result["success"] is True and result["accepted"] is True
        assert result["scan"]["scan_status"] == "pending"
        assert result["scan"]["scan_reason"] == "manual_rescan"
        pending = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
        assert pending["status"] == "pending" and pending["content_hash"] == ""
        assert pending["scan_reason"] == "manual_rescan"

        await svc.wait_idle(timeout=5)
        assert calls == ["demo-skill"]
        done = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
        assert done["status"] in {"passed", "generic_observed", "finding_present"}
        assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "other-skill")["status"] == "untracked"

        # Same content hash: a normal reconcile stays unchanged, manual rescan forces another scan.
        unchanged = await svc.reconcile("operation", wait=True)
        assert unchanged["scheduled"] == 0 and calls == ["demo-skill"]
        second = await svc.rescan_asset("demo-skill", root_ids=("agent_skills",))
        assert second["success"] is True and second["scan"]["scan_reason"] == "manual_rescan"
        await svc.wait_idle(timeout=5)
        assert calls == ["demo-skill", "demo-skill"]

    asyncio.run(scenario())


def test_manual_rescan_placeholder_is_not_overwritten_by_stale_inflight_result(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return _clean_payload("fresh")

    svc = _service(tmp_path, [root], scanner)

    async def scenario():
        await svc.reconcile("startup", wait=True)
        baseline = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
        stale_hash = baseline["content_hash"]
        result = await svc.rescan_asset("demo-skill", root_ids=("agent_skills",))
        assert result["success"] is True

        # A completion from the previous pending/inflight scan carries the old hash and must be dropped.
        svc._apply_updates_batch([
            (
                ASSET_KIND_SKILL,
                "agent_skills",
                "demo-skill",
                stale_hash,
                {"status": "passed", "risk_level": "none", "findings_summary": {"count": 0}},
            )
        ])
        record = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
        assert record["status"] == "pending" and record["scan_reason"] == "manual_rescan"
        await svc.wait_idle(timeout=5)
        assert calls == ["demo-skill"]
        assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")["status"] != "pending"

    asyncio.run(scenario())


def test_manual_rescan_matches_target_by_resolved_path(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    # Frontmatter/display-name alias resolving to the same directory still finds the asset by path.
    result = asyncio.run(svc.rescan_asset("alias-name", root_ids=("agent_skills",), target_path=asset.path))
    assert result["success"] is True and result["scan"]["scan_reason"] == "manual_rescan"
    assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")["status"] == "pending"


def test_manual_rescan_disabled_unavailable_and_missing_target(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    disabled = _service(
        tmp_path,
        [root],
        lambda *_: _clean_payload(),
        cfg=_cfg(requested=True, enabled=False, effective="off"),
    )
    result = asyncio.run(disabled.rescan_asset("demo-skill", root_ids=("agent_skills",)))
    assert result["success"] is False and result["error_code"] == "scan_disabled"
    assert result["code"] == "scan_disabled" and result["scan_reason"] == "scan_monitor_disabled"
    assert disabled.ledger.snapshot()["records"] == {}

    unavailable = AssetScanService(
        ledger=ScanLedger(tmp_path / "unavailable"),
        roots_provider=lambda: [root],
        config_resolver=lambda: _cfg(skillscan_url=""),
        scanner=None,
    )
    result = asyncio.run(unavailable.rescan_asset("demo-skill", root_ids=("agent_skills",)))
    assert result["success"] is False and result["error_code"] == "scan_unavailable"
    assert result["scan_status"] == "unavailable" and result["scan_reason"] == "skillscan_not_configured"
    assert unavailable.ledger.snapshot()["records"] == {}

    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    missing = asyncio.run(svc.rescan_asset("missing-skill", root_ids=("agent_skills",)))
    assert missing["success"] is False and missing["error_code"] == "scan_target_not_found"
    assert svc.ledger.snapshot()["records"] == {}


def test_manual_rescan_ledger_lock_timeout_returns_busy_without_placeholder(tmp_path: Path, monkeypatch):
    import fcntl

    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    svc = _service(tmp_path, [root], lambda *_: _clean_payload())
    monkeypatch.setattr(svc, "_RESCAN_LOCK_TIMEOUT_SECONDS", 0.05)
    svc.ledger.lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(svc.ledger.lock_path, "a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        result = asyncio.run(svc.rescan_asset("demo-skill", root_ids=("agent_skills",)))
        assert result["success"] is False and result["error_code"] == "scan_busy"
        assert not svc._manual_rescan_keys
        assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill") is None
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def test_manual_rescan_state_machine_survives_superseded_placeholder_overwrite(tmp_path: Path):
    """A concurrent reconcile may overwrite the placeholder; the force marker still rescans next round."""

    async def scenario():
        asset = _skill_asset(tmp_path)
        root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
        calls: list[str] = []

        async def scanner(discovered, archive_bytes, cfg):
            calls.append(discovered.asset_id)
            return _clean_payload()
        svc = _service(tmp_path, [root], scanner)
        await svc.reconcile("startup", wait=True)
        original = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
        # Simulate placeholder being clobbered back to an unchanged passed record before reconcile.
        result = await svc.rescan_asset("demo-skill", root_ids=("agent_skills",))
        assert result["success"] is True
        svc.ledger.upsert_record(
            ASSET_KIND_SKILL,
            "agent_skills",
            "demo-skill",
            {
                "status": "passed",
                "scan_reason": "scanner_explicit_passed",
                "risk_level": "none",
                "coverage_level": "full_for_profile",
                "content_hash": original["content_hash"],
                "findings_summary": {"count": 0, "by_severity": {}, "risks": []},
            },
        )
        await svc.reconcile("manual_rescan", wait=True)
        assert calls == ["demo-skill"]

    asyncio.run(scenario())


def test_skills_rescan_routes_and_handler(tmp_path: Path, monkeypatch):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.agent_adapter import interface
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    assert ReqMethod.SKILLS_RESCAN.value == "skills.rescan"
    assert interface._SKILL_ROUTES[ReqMethod.SKILLS_RESCAN] == "handle_skills_rescan"
    import importlib.util

    route_file = (
        Path(__file__).resolve().parents[3]
        / "jiuwenswarm"
        / "extensions"
        / "runtime_management_extension"
        / "pod_rest_map.py"
    )
    spec = importlib.util.spec_from_file_location("pod_rest_map_under_test", route_file)
    assert spec and spec.loader
    pod_rest_map = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pod_rest_map
    try:
        spec.loader.exec_module(pod_rest_map)
    finally:
        sys.modules.pop(spec.name, None)
    assert pod_rest_map.REST_ROUTES["skills.rescan"] == ("POST", "/skills/{name}/actions/rescan")

    from jiuwenswarm.server import dispatch

    assert ReqMethod.SKILLS_RESCAN in dispatch.HANDLERS

    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return _clean_payload()
    svc = _service(tmp_path, [root], scanner)
    fake = SimpleNamespace(
        _resolve_local_skill_dir=lambda name: asset.path if name == "demo-skill" else None,
    )
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg())
    monkeypatch.setattr(mod, "skill_scan_root_ids", lambda: ("agent_skills",))
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)

    async def scenario():
        invalid = await SkillManager.handle_skills_rescan(fake, {"name": "  "})
        assert invalid["success"] is False and invalid["error_code"] == "invalid_params"
        not_found = await SkillManager.handle_skills_rescan(fake, {"name": "unknown-skill"})
        assert not_found["success"] is False and not_found["error_code"] == "skill_not_found"
        accepted = await SkillManager.handle_skills_rescan(fake, {"name": "demo-skill"})
        assert accepted["success"] is True and accepted["accepted"] is True
        assert accepted["scan_status"] == "pending" and accepted["scan_reason"] == "manual_rescan"
        assert accepted["scan"]["scan_status"] == "pending"
        await svc.wait_idle(timeout=5)
        assert calls == ["demo-skill"]

        monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg(requested=True, enabled=False, effective="off"))
        disabled = await SkillManager.handle_skills_rescan(fake, {"name": "demo-skill"})
        assert disabled["success"] is False and disabled["error_code"] == "scan_disabled"

    asyncio.run(scenario())


def test_skill_rescan_root_ids_filters_mcp_and_covers_future_roots(monkeypatch):
    roots = [
        RootSpec("mcp_bundled_skills", Path("/x/mcp/skills"), "mcp_skill_dirs"),
        RootSpec("mcp.local", Path("/x/mcp_local"), "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
        RootSpec("project_skills:default:.claude/skills", Path("/x/proj/.claude/skills"), "skill_dirs"),
        RootSpec("agent_skills", Path("/x/agent/skills"), "skill_dirs"),
        RootSpec("future_skill_root", Path("/x/future/skills"), "skill_dirs"),
        RootSpec("bundled_skills", Path("/x/bundled/skills"), "skill_dirs"),
    ]
    monkeypatch.setattr(mod, "discover_roots", lambda: roots)
    monkeypatch.setattr(
        mod,
        "skill_scan_root_ids",
        lambda: (
            "agent_skills",
            "mcp_bundled_skills",
            "project_skills:default:.claude/skills",
            "future_skill_root",
        ),
    )
    assert mod.skill_rescan_root_ids() == (
        "agent_skills",
        "project_skills:default:.claude/skills",
        "future_skill_root",
    )


def test_skills_rescan_falls_back_to_project_roots_and_isolates_mcp(tmp_path: Path, monkeypatch):
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    agent_root = tmp_path / "agent_skills"
    project_dir = tmp_path / "project"
    agents_root = project_dir / ".agents" / "skills"
    claude_root = project_dir / ".claude" / "skills"
    bundled_root = tmp_path / "mcp" / "skills"
    mcp_local = tmp_path / "mcp" / "mcp_local"

    def write_skill(base: Path, name: str) -> Path:
        skill_dir = base / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: test\n---\n# {name}\n", encoding="utf-8"
        )
        return skill_dir

    write_skill(agent_root, "shared-skill")
    write_skill(agents_root, "shared-skill")
    write_skill(agents_root, "proj-skill")
    write_skill(claude_root, "claude-skill")
    write_skill(bundled_root, "bundled-skill")
    pkg = mcp_local / "mcp-only"
    pkg.mkdir(parents=True)
    (pkg / "manifest.json").write_text(json.dumps({"name": "mcp-only", "version": "1.0.0"}), encoding="utf-8")
    (pkg / "mcp.json").write_text(json.dumps({"name": "mcp-only"}), encoding="utf-8")

    roots = [
        RootSpec("mcp.local", mcp_local, "mcp_package_dirs", ASSET_KIND_AGENT_MCP),
        RootSpec("mcp_bundled_skills", bundled_root, "mcp_skill_dirs"),
        RootSpec("project_skills:test:.claude/skills", claude_root, "skill_dirs"),
        RootSpec("project_skills:test:.agents/skills", agents_root, "skill_dirs"),
        RootSpec("agent_skills", agent_root, "skill_dirs"),
    ]
    monkeypatch.setattr(mod, "discover_roots", lambda: roots)
    monkeypatch.setattr(
        mod,
        "skill_scan_root_ids",
        lambda: (
            "agent_skills",
            "mcp_bundled_skills",
            "project_skills:test:.claude/skills",
            "project_skills:test:.agents/skills",
        ),
    )
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg())
    calls: list[tuple[str, str]] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append((discovered.root_id, discovered.asset_id))
        return _clean_payload()

    svc = _service(tmp_path, roots, scanner)
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)
    fake = SimpleNamespace(
        _resolve_local_skill_dir=lambda name: agent_root / name if name == "shared-skill" else None
    )

    async def scenario():
        for name in ("bundled-skill", "mcp-only", "unknown-skill"):
            missing = await SkillManager.handle_skills_rescan(fake, {"name": name})
            assert missing["success"] is False and missing["error_code"] == "skill_not_found"

        shared = await SkillManager.handle_skills_rescan(fake, {"name": "shared-skill"})
        assert shared["success"] is True and shared["root_id"] == "agent_skills"
        assert svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "shared-skill")["status"] == "pending"
        assert svc.ledger.get_record(
            ASSET_KIND_SKILL, "project_skills:test:.agents/skills", "shared-skill"
        ) is None

        project = await SkillManager.handle_skills_rescan(fake, {"name": "proj-skill"})
        assert project["success"] is True and project["root_id"] == "project_skills:test:.agents/skills"
        pending = svc.ledger.get_record(
            ASSET_KIND_SKILL, "project_skills:test:.agents/skills", "proj-skill"
        )
        assert pending["status"] == "pending" and pending["scan_reason"] == "manual_rescan"

        claude = await SkillManager.handle_skills_rescan(fake, {"name": "claude-skill"})
        assert claude["success"] is True and claude["root_id"] == "project_skills:test:.claude/skills"
        assert svc.ledger.get_record(
            ASSET_KIND_SKILL, "project_skills:test:.claude/skills", "claude-skill"
        )["scan_reason"] == "manual_rescan"

        await svc.wait_idle(timeout=5)
        assert set(calls) == {
            ("agent_skills", "shared-skill"),
            ("project_skills:test:.agents/skills", "proj-skill"),
            ("project_skills:test:.claude/skills", "claude-skill"),
        }

    asyncio.run(scenario())


# ── Manual rescan (mcp.rescan) ─────────────────────────────────────────────


def _mcp_rescan_entrypoint():
    """Use the real RPC dispatcher on develop, shared helper on 0.2.10."""
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.mcp.rescan import execute_rescan

    try:
        from jiuwenswarm.server.runtime.mcp import ops_dispatch
    except ImportError:
        ops_dispatch = None
    if ops_dispatch is None:
        return lambda params: execute_rescan(params)

    async def _call(params):
        return await ops_dispatch.execute_mcp_method(
            ReqMethod.MCP_RESCAN, services=None, params=params
        )

    return _call


def _mcp_scan_root(tmp_path: Path, name: str = "demo-mcp"):
    asset = _mcp_asset(tmp_path, name=name)
    return asset, RootSpec("mcp.local", asset.path.parent, "mcp_package_dirs", ASSET_KIND_AGENT_MCP)


def test_mcp_rescan_routes_and_accepted_payload(tmp_path: Path, monkeypatch):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server import dispatch

    assert ReqMethod.MCP_RESCAN.value == "mcp.rescan"
    assert ReqMethod.MCP_RESCAN in dispatch.HANDLERS
    try:
        from jiuwenswarm.server.runtime.mcp import ops_dispatch
    except ImportError:
        ops_dispatch = None
    if ops_dispatch is None:
        from jiuwenswarm.server.handlers.mcp_hub import handle_mcp_rescan

        assert dispatch.HANDLERS[ReqMethod.MCP_RESCAN] is handle_mcp_rescan
    else:
        from jiuwenswarm.server.handlers.mcp_hub import handle_mcp_request

        assert ReqMethod.MCP_RESCAN in ops_dispatch.MCP_PLAZA_METHODS
        assert dispatch.HANDLERS[ReqMethod.MCP_RESCAN] is handle_mcp_request

    route_file = (
        Path(__file__).resolve().parents[3]
        / "jiuwenswarm"
        / "extensions"
        / "runtime_management_extension"
        / "pod_rest_map.py"
    )
    spec = importlib.util.spec_from_file_location("pod_rest_map_mcp_rescan_under_test", route_file)
    assert spec and spec.loader
    pod_rest_map = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pod_rest_map
    try:
        spec.loader.exec_module(pod_rest_map)
    finally:
        sys.modules.pop(spec.name, None)
    assert pod_rest_map.REST_ROUTES["mcp.rescan"] == ("POST", "/mcp/actions/rescan")

    asset, root = _mcp_scan_root(tmp_path)
    calls: list[tuple[str, str, str]] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append((discovered.asset_id, discovered.asset_kind, discovered.root_id))
        return _clean_payload("mcp-clean")

    svc = _service(tmp_path, [root], scanner)
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg())
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)
    rescan = _mcp_rescan_entrypoint()

    async def scenario():
        invalid = await rescan({"name": "  "})
        assert invalid[0] is False and invalid[1]["error_code"] == "invalid_params"
        invalid_path = await rescan({"name": "../escape"})
        assert invalid_path[0] is False and invalid_path[1]["error_code"] == "invalid_params"
        bad_root = await rescan({"name": "demo-mcp", "root_id": "agent_skills"})
        assert bad_root[0] is False and bad_root[1]["error_code"] == "invalid_params"

        ok, payload = await rescan({"name": "demo-mcp"})
        assert ok is True and payload["success"] is True and payload["accepted"] is True
        assert payload["name"] == "demo-mcp"
        assert payload["asset_kind"] == ASSET_KIND_AGENT_MCP
        assert payload["root_id"] == "mcp.local"
        assert payload["scan"]["scan_status"] == "pending"
        assert payload["scan"]["scan_reason"] == "manual_rescan"
        assert payload["scan_status"] == "pending" and payload["scan_reason"] == "manual_rescan"
        pending = svc.ledger.get_record(ASSET_KIND_AGENT_MCP, "mcp.local", "demo-mcp")
        assert pending["status"] == "pending" and pending["scan_reason"] == "manual_rescan"
        await svc.wait_idle(timeout=5)
        assert calls == [("demo-mcp", ASSET_KIND_AGENT_MCP, "mcp.local")]
        done = svc.ledger.get_record(ASSET_KIND_AGENT_MCP, "mcp.local", "demo-mcp")
        assert done["status"] in {"passed", "generic_observed", "finding_present"}
        summary = svc.get_summary(ASSET_KIND_AGENT_MCP, "demo-mcp", root_ids=("mcp.local",))
        assert summary["scan_status"] == done["status"]
        assert summary["scan_profile"] == mod.PROFILE_PACKAGE_GENERIC_V1

        # Optional root_id / asset_id select the same discoverable package.
        ok2, payload2 = await rescan({"name": "demo-mcp", "asset_id": "demo-mcp", "root_id": "mcp.local"})
        assert ok2 is True and payload2["root_id"] == "mcp.local"
        await svc.wait_idle(timeout=5)
        assert len(calls) == 2

    asyncio.run(scenario())


def test_mcp_rescan_disabled_unavailable_missing_and_busy(tmp_path: Path, monkeypatch):
    _, root = _mcp_scan_root(tmp_path)
    rescan = _mcp_rescan_entrypoint()

    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return _clean_payload()

    disabled = _service(
        tmp_path,
        [root],
        scanner,
        cfg=_cfg(requested=True, enabled=False, effective="off"),
    )
    monkeypatch.setattr(mod, "get_scan_service", lambda: disabled)
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg(requested=True, enabled=False, effective="off"))
    ok, payload = asyncio.run(rescan({"name": "demo-mcp"}))
    assert ok is False and payload["error_code"] == "scan_disabled"
    assert payload["scan_reason"] == "scan_monitor_disabled"
    assert calls == [] and disabled.ledger.snapshot()["records"] == {}

    unavailable = AssetScanService(
        ledger=ScanLedger(tmp_path / "unavailable"),
        roots_provider=lambda: [root],
        config_resolver=lambda: _cfg(skillscan_url=""),
        scanner=None,
    )
    monkeypatch.setattr(mod, "get_scan_service", lambda: unavailable)
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg(skillscan_url=""))
    ok, payload = asyncio.run(rescan({"name": "demo-mcp"}))
    assert ok is False and payload["error_code"] == "scan_unavailable"
    assert payload["scan_status"] == "unavailable" and payload["scan_reason"] == "skillscan_not_configured"
    assert unavailable.ledger.snapshot()["records"] == {}

    svc = _service(tmp_path, [root], scanner)
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg())
    ok, payload = asyncio.run(rescan({"name": "unknown-mcp"}))
    assert ok is False and payload["error_code"] == "scan_target_not_found"
    assert svc.ledger.snapshot()["records"] == {}

    import fcntl

    monkeypatch.setattr(svc, "_RESCAN_LOCK_TIMEOUT_SECONDS", 0.05)
    svc.ledger.lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(svc.ledger.lock_path, "a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        ok, payload = asyncio.run(rescan({"name": "demo-mcp"}))
        assert ok is False and payload["error_code"] == "scan_busy"
        assert not svc._manual_rescan_keys
        assert svc.ledger.get_record(ASSET_KIND_AGENT_MCP, "mcp.local", "demo-mcp") is None
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def test_mcp_rescan_non_agentos_is_inert(tmp_path: Path, monkeypatch):
    _, root = _mcp_scan_root(tmp_path)
    calls: list[str] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append(discovered.asset_id)
        return _clean_payload()

    svc = _service(tmp_path, [root], scanner)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_ASSET_SCAN_MODE", raising=False)
    monkeypatch.setattr(mod, "_read_asset_scan_section", lambda: {})
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)
    ok, payload = asyncio.run(_mcp_rescan_entrypoint()({"name": "demo-mcp"}))
    assert ok is False and payload["error_code"] == "scan_disabled"
    assert calls == [] and svc.ledger.snapshot()["records"] == {}
    assert not (tmp_path / "ledger").exists()


def test_mcp_rescan_only_targets_mcp_packages_and_skill_rescan_still_works(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    skill_root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    empty_mcp = tmp_path / "empty_mcp"
    empty_mcp.mkdir()
    mcp_root = RootSpec("mcp.local", empty_mcp, "mcp_package_dirs", ASSET_KIND_AGENT_MCP)
    calls: list[tuple[str, str]] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append((discovered.asset_id, discovered.asset_kind))
        return _clean_payload()

    svc = _service(tmp_path, [skill_root, mcp_root], scanner)
    monkeypatch.setattr(mod, "resolve_scan_config", lambda: _cfg())
    monkeypatch.setattr(mod, "get_scan_service", lambda: svc)

    async def scenario():
        ok, payload = await _mcp_rescan_entrypoint()({"name": "demo-skill"})
        assert ok is False and payload["error_code"] == "scan_target_not_found"
        assert svc.ledger.snapshot()["records"] == {}

        result = await svc.rescan_asset("demo-skill", root_ids=("agent_skills",))
        assert result["success"] is True
        assert result["asset_kind"] == ASSET_KIND_SKILL
        await svc.wait_idle(timeout=5)
        assert calls == [("demo-skill", ASSET_KIND_SKILL)]

    asyncio.run(scenario())


def test_manual_rescan_supports_mcp_package_without_explicit_asset_kind(tmp_path: Path):
    asset, root = _mcp_scan_root(tmp_path)
    calls: list[tuple[str, str]] = []

    async def scanner(discovered, archive_bytes, cfg):
        calls.append((discovered.asset_id, discovered.asset_kind))
        return _clean_payload()

    svc = _service(tmp_path, [root], scanner)

    async def scenario():
        result = await svc.rescan_asset("demo-mcp", root_ids=("mcp.local",))
        assert result["success"] is True and result["accepted"] is True
        assert result["asset_kind"] == ASSET_KIND_AGENT_MCP
        assert result["root_id"] == "mcp.local"
        pending = svc.ledger.get_record(ASSET_KIND_AGENT_MCP, "mcp.local", "demo-mcp")
        assert pending["status"] == "pending" and pending["scan_reason"] == "manual_rescan"
        await svc.wait_idle(timeout=5)
        assert calls == [("demo-mcp", ASSET_KIND_AGENT_MCP)]
        summary = svc.get_summary(ASSET_KIND_AGENT_MCP, "demo-mcp")
        assert summary["scan_status"] in {"passed", "generic_observed", "finding_present"}

    asyncio.run(scenario())


def test_classify_findings_win_over_missing_status_and_keep_summary_when_in_progress(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    risks = [{"rule_id": "R1", "severity": "high", "risk_point": "bad"}]
    missing = classify_scan_outcome(
        asset,
        ScannerOutcome(
            source="rest",
            payload={"risks": risks, "overall_risk_level": "high", "scan_id": "s-missing"},
        ),
        _cfg(),
    )
    assert missing["status"] == "finding_present"
    assert missing["risk_level"] == "high"
    assert missing["audit_ref"] == "s-missing"
    assert missing["findings_summary"]["count"] == 1

    missing_overall = classify_scan_outcome(
        asset,
        ScannerOutcome(source="rest", payload={"overall_risk_level": "high", "risks": []}),
        _cfg(),
    )
    assert missing_overall["status"] == "finding_present"
    assert missing_overall["risk_level"] == "high"

    running = classify_scan_outcome(
        asset,
        ScannerOutcome(
            source="rest",
            payload={"status": "running", "risks": risks, "overall_risk_level": "high"},
        ),
        _cfg(),
    )
    assert running["status"] == "degraded"
    assert running["findings_summary"]["count"] == 1
    assert running["findings_summary"]["risks"][0]["rule_id"] == "R1"


def test_enterprise_install_hub_mcp_notifies_asset_scan(tmp_path: Path, monkeypatch, ensure_e2a):
    import contextlib

    from jiuwenswarm.server.runtime.mcp import marketplace

    notifications: list[str] = []

    @contextlib.asynccontextmanager
    async def fake_scope(**kwargs):
        yield

    async def fake_provider(*args, **kwargs):
        return object()

    async def fake_install(provider, **kwargs):
        return {
            "id": kwargs.get("asset_id"),
            "name": "demo-mcp",
            "installed": True,
            "source": "hub",
            "source_id": kwargs.get("source_id"),
        }

    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(marketplace, "_state", lambda: SimpleNamespace(get=lambda *a, **k: None))
    monkeypatch.setattr(marketplace, "_get_connector_provider", fake_provider)
    monkeypatch.setattr(marketplace, "_install_via_provider", fake_install)
    monkeypatch.setattr(marketplace, "_notify_asset_scan_operation", lambda: notifications.append("operation"))
    monkeypatch.setattr(marketplace, "enterprise_connector_source_scope", fake_scope, raising=False)

    result = asyncio.run(
        marketplace.install_hub_mcp("asset-1", source_id="src", version_id="v1")
    )
    assert result["id"] == "asset-1"
    assert notifications == ["operation"]


def test_operation_reconcile_scans_late_created_root_asset(tmp_path: Path):
    root_dir = tmp_path / "late-skills"
    root = RootSpec("agent_skills", root_dir, "skill_dirs")
    calls: list[str] = []
    svc = _service(tmp_path, [root], lambda discovered, *_: calls.append(discovered.asset_id) or _clean_payload())

    first = asyncio.run(svc.reconcile("startup", wait=True))
    assert first["baseline"] == 0 and first["scheduled"] == 0
    assert svc.ledger.root_initialized("agent_skills") is False

    skill = root_dir / "installed-skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: installed\ndescription: test\n---\n# installed\n", encoding="utf-8")
    (skill / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")

    second = asyncio.run(svc.reconcile("operation", wait=True))
    assert second["baseline"] == 0 and second["scheduled"] == 1
    assert calls == ["installed-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "installed-skill")
    assert rec is not None and rec["status"] == "passed"


def test_failed_scan_clears_stale_findings_summary_audit_and_flow(tmp_path: Path, monkeypatch):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")

    async def scanner(discovered, archive_bytes, cfg):
        return {
            "status": "completed",
            "overall_risk_level": "high",
            "risks": [{"rule_id": "R1", "severity": "high", "risk_point": "bad"}],
            "scan_id": "scan-old",
            "flow_used": "old-flow",
        }

    svc = _service(tmp_path, [root], scanner)
    asyncio.run(svc.reconcile("startup", wait=True))
    new_asset = _skill_asset(tmp_path, name="new-skill")
    asyncio.run(svc.reconcile("operation", wait=True))
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
    assert rec is not None and rec["status"] == "finding_present"
    assert rec["findings_summary"]["count"] == 1
    assert rec["audit_ref"] == "scan-old" and rec["flow_used"] == "old-flow"

    original_hash = mod.compute_normalized_hash

    def deny_new_asset(path):
        if Path(path) == new_asset.path:
            raise PermissionError("read denied")
        return original_hash(path)

    monkeypatch.setattr(mod, "compute_normalized_hash", deny_new_asset)
    asyncio.run(svc.reconcile("operation", wait=True))
    failed = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
    assert failed is not None and failed["status"] == "failed"
    assert failed["findings_summary"] == {"count": 0, "by_severity": {}, "risks": []}
    assert failed["audit_ref"] == ""
    assert failed["flow_used"] == ""


def test_pending_scan_clears_stale_flow_used(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    release = asyncio.Event()
    started = asyncio.Event()
    phase = {"n": 0}

    async def scanner(discovered, archive_bytes, cfg):
        phase["n"] += 1
        if phase["n"] == 1:
            return {
                "status": "completed",
                "overall_risk_level": "high",
                "risks": [{"rule_id": "R1", "severity": "high", "risk_point": "bad"}],
                "scan_id": "scan-flow",
                "flow_used": "flow-1",
            }
        started.set()
        await release.wait()
        return _clean_payload("scan-new")

    svc = _service(tmp_path, [root], scanner)

    async def scenario():
        await svc.reconcile("startup", wait=True)
        new_asset = _skill_asset(tmp_path, name="new-skill")
        await svc.reconcile("operation", wait=True)
        rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
        assert rec is not None and rec["flow_used"] == "flow-1"

        (new_asset.path / "SKILL.md").write_text("changed\n", encoding="utf-8")
        counts = await svc.reconcile("operation")
        assert counts["scheduled"] == 1
        pending = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
        assert pending is not None and pending["status"] == "pending"
        assert pending["flow_used"] == ""
        release.set()
        await svc.wait_idle(timeout=2.0)

    asyncio.run(scenario())


def test_ledger_corrupt_read_refuses_mutation_and_preserves_file(tmp_path: Path):
    ledger = ScanLedger(tmp_path / "ledger")
    ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "keep", {"status": "passed"})
    corrupt = '{"schema_version": 1, "records": {'
    ledger.path.write_text(corrupt, encoding="utf-8")

    with pytest.raises((OSError, ValueError)):
        ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "new", {"status": "passed"})
    assert ledger.path.read_text(encoding="utf-8") == corrupt

    assert ledger.snapshot()["records"] == {}
    assert ledger.path.read_text(encoding="utf-8") == corrupt

    ledger.path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "new", {"status": "passed"})
    assert ledger.path.read_text(encoding="utf-8") == "[]"


def test_ledger_write_without_fchmod_uses_chmod_before_replace(tmp_path: Path, monkeypatch):
    ledger = ScanLedger(tmp_path / "ledger")
    monkeypatch.delattr(os, "fchmod", raising=False)
    chmod_calls: list[tuple[str, int]] = []
    original_chmod = os.chmod

    def recording_chmod(path, mode, *args, **kwargs):
        chmod_calls.append((Path(path).name, mode))
        return original_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", recording_chmod)
    ledger.upsert_record(ASSET_KIND_SKILL, "agent_skills", "fresh", {"status": "pending"})
    assert ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "fresh")["status"] == "pending"
    assert any(name.startswith(".ledger-") and mode == 0o600 for name, mode in chmod_calls)
    assert (ledger.path.stat().st_mode & 0o777) == 0o600


def test_mcp_scan_cfg_resolved_once_per_request(tmp_path: Path, monkeypatch, ensure_e2a):
    from jiuwenswarm.server.runtime.mcp import registry

    calls: list[int] = []

    def fake_resolve():
        calls.append(1)
        return _cfg()

    monkeypatch.setattr(mod, "resolve_scan_config", fake_resolve)
    svc = AssetScanService(
        ledger=ScanLedger(tmp_path / "ledger"),
        roots_provider=lambda: [],
        config_resolver=fake_resolve,
        scanner=lambda *_: _clean_payload(),
    )
    root_dir = tmp_path / "mcp_builtins"
    root_dir.mkdir()
    packages = [
        SimpleNamespace(
            package_id=f"pkg-{i}",
            root=root_dir / f"pkg-{i}",
            integration_type="remote-mcp",
            raw={},
            server_config={},
        )
        for i in range(3)
    ]
    monkeypatch.setattr(registry, "_package_roots", lambda: (root_dir,))
    monkeypatch.setattr(registry, "iter_mcp_packages", lambda *roots: iter(packages))
    monkeypatch.setattr(registry, "_index_entry_from_package", lambda package: {"name": package.package_id})
    monkeypatch.setattr(registry, "_connected_server_names", lambda: set())
    monkeypatch.setattr(registry, "_connecting_server_names", lambda: set())
    monkeypatch.setattr(registry, "_bundled_skill_names", lambda package: [])
    monkeypatch.setattr(registry, "_package_icon_url", lambda package: "")
    monkeypatch.setattr(registry, "_manifest_update_time", lambda package: 0, raising=False)
    monkeypatch.setattr(registry, "_manifest_tags", lambda meta: ([], []), raising=False)
    monkeypatch.setattr(registry, "get_mcp_skills", lambda name: [])
    monkeypatch.setattr(registry, "get_mcp_tools", lambda name: [])
    monkeypatch.setattr(
        registry,
        "_resolve_package",
        lambda name: packages[0] if name == packages[0].package_id else None,
    )
    set_scan_service(svc)
    try:
        items = registry.list_marketplace_mcps("builtin")
        assert [item["name"] for item in items] == [package.package_id for package in packages]
        assert all("scan" in item for item in items)
        assert len(calls) == 1

        calls.clear()
        detail = registry.get_mcp(packages[0].package_id)
        assert detail is not None and "scan" in detail
        assert len(calls) == 1

        calls.clear()
        direct = registry._build_detail(
            packages[0].package_id, packages[0], {"name": packages[0].package_id}, set()
        )
        assert direct is not None and "scan" in direct
        assert len(calls) == 1
    finally:
        set_scan_service(None)


def test_wait_for_background_ignores_done_inflight_and_yields(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    root = RootSpec("agent_skills", asset.path.parent, "skill_dirs")
    calls: list[str] = []
    svc = _service(
        tmp_path,
        [root],
        lambda discovered, *_: calls.append(discovered.asset_id) or _clean_payload(),
        cfg=_cfg(max_inflight_scans=1),
    )

    async def scenario():
        await svc.reconcile("startup", wait=True)
        _skill_asset(tmp_path, name="queued-skill")
        queued = next(a for a in discover_assets(root) if a.asset_id == "queued-skill")
        queued_hash = compute_normalized_hash(queued.path)
        svc.ledger.upsert_record(
            ASSET_KIND_SKILL,
            "agent_skills",
            "queued-skill",
            {"status": "pending", "content_hash": queued_hash},
        )
        snapshot = create_snapshot(queued.path, svc.ledger.snapshot_root)
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        svc._inflight["skill|agent_skills|stale-done"] = done
        svc._scan_queue.append((snapshot, queued, queued_hash, svc.config(), 0))
        svc._queued_scan_keys.add(svc._asset_key(queued))
        await asyncio.wait_for(svc._wait_for_background(include_scheduled=False), timeout=2.0)
        assert calls == ["queued-skill"]
        rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "queued-skill")
        assert rec is not None and rec["status"] == "passed"

    asyncio.run(scenario())
