"""Targeted tests for monitor-mode asset scan ledger/reconciler (Phase 1)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path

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


def test_overall_risk_none_clean_is_not_passed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {"scan_id": "s-2", "status": "completed", "overall_risk_level": "none", "risks": []}
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
    assert fields["status"] == "generic_observed"
    assert fields["scan_reason"] == "overall_risk_none_not_passed"
    assert fields["coverage_level"] == "partial"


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


def test_explicit_scanner_passed_is_allowed(tmp_path: Path):
    asset = _skill_asset(tmp_path)
    payload = {"status": "passed", "overall_risk_level": "none", "risks": []}
    fields = classify_scan_outcome(asset, ScannerOutcome(source="rest", payload=payload), _cfg())
    assert fields["status"] == "passed"
    assert fields["risk_level"] == "none"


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
    assert calls == []

    # Existing stock asset unchanged: never scanned.
    second = asyncio.run(svc.reconcile("operation", wait=True))
    assert second["unchanged"] == 1 and second["scheduled"] == 0 and calls == []

    # New asset after baseline is pending -> scanned (monitor only, not passed).
    new_asset = _skill_asset(tmp_path, name="new-skill")
    # _skill_asset already wrote new-skill under same root; reconcile
    third = asyncio.run(svc.reconcile("operation", wait=True))
    assert third["scheduled"] == 1 and calls == ["new-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "new-skill")
    assert rec["status"] == "generic_observed"
    assert rec["status"] != "passed"

    # Content hash change on baseline stock asset triggers scan.
    (asset.path / "SKILL.md").write_text("changed", encoding="utf-8")
    fourth = asyncio.run(svc.reconcile("operation", wait=True))
    assert fourth["scheduled"] == 1
    assert calls == ["new-skill", "demo-skill"]
    rec = svc.ledger.get_record(ASSET_KIND_SKILL, "agent_skills", "demo-skill")
    assert rec["status"] == "generic_observed"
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
    mcp2 = _mcp_asset(tmp_path, name="b-mcp")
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
    assert summary["scan_status"] == "generic_observed"
    assert summary["scan_status"] != "passed"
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
