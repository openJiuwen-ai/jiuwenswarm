# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Comprehensive offline self-check tests for benchmarks/ptc_mini.

Validates without any LLM or external network calls:
1. Deterministic fixture generation for T1-T5 (including initial pytest health for T3 & T5)
2. Real stdio JSON-RPC 2.0 MCP subprocess calls against both local MCP servers
3. Local 127.0.0.1 HTTP + Bocha v1 search endpoint compatibility with jiuwenswarm Bocha parsers
4. All 5 deterministic verifiers on both exact positive solutions and planted negative/cheating cases
5. History analyzer (context.usage, chat.usage_summary, chat.ptc_activity concurrency & deferred compliance)
6. Paired report generation and CLI --prepare-only flow
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import requests
import yaml

from benchmarks.ptc_mini.fixtures.data_store import (
    T4_ROOT_SERVICE,
    T4_WINDOW_ERROR_COUNT,
    build_all_ground_truths,
    build_t3_module_specs,
)
from benchmarks.ptc_mini.fixtures.generator import prepare_task_workspace
from benchmarks.ptc_mini.fixtures.local_web_server import (
    LocalBenchmarkWebServer,
    build_bocha_search_payload,
    build_local_web_pages,
    render_local_page_html,
)
from benchmarks.ptc_mini.fixtures.mcp_servers.http_mcp_base import (
    LocalBenchmarkMcpServerPair,
    create_streamable_http_asgi_app,
)
from benchmarks.ptc_mini.fixtures.mcp_servers.ops_data_mcp import build_server as build_ops_mcp
from benchmarks.ptc_mini.fixtures.mcp_servers.policy_calc_mcp import build_server as build_calc_mcp
from benchmarks.ptc_mini.history_analyzer import analyze_session
from benchmarks.ptc_mini.manifest import TASKS
from benchmarks.ptc_mini.report import write_report_bundle
from benchmarks.ptc_mini.runner import (
    DEFAULT_WEB_RESEARCH_MAX_FETCHES,
    DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS,
    _order_variants_for_task,
    _preflight_warnings,
    build_arg_parser,
    build_mcp_config_snippet,
    build_web_research_env,
    disable_memory_in_config_file,
    main as runner_main,
    sync_mcp_servers_in_config_file,
)
from benchmarks.ptc_mini.verifiers import verify_task
from benchmarks.ptc_mini.verifiers.common import run_workspace_pytest

BENCHMARK_ROOT = Path(__file__).resolve().parents[1]


def _call_stdio_mcp_script(script_path: Path, requests_list: list[dict[str, Any]], timeout_s: int = 10) -> list[dict[str, Any]]:
    """Spawn a real stdio MCP server subprocess, send JSON-RPC lines, and return parsed responses."""
    stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests_list) + "\n"
    proc = subprocess.run(
        [sys.executable, "-u", str(script_path)],
        input=stdin_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
    )
    assert proc.returncode == 0, f"MCP server exited {proc.returncode}, stderr={proc.stderr}"
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return responses


@pytest.mark.timeout(45)
def test_fixtures_deterministic_and_initial_pytests_pass(tmp_path: Path) -> None:
    truths = build_all_ground_truths()
    assert set(truths.keys()) == {"T1", "T2", "T3", "T4", "T5"}
    assert truths["T1"]["total_scanned"] == 20
    assert 14 <= truths["T1"]["in_scope_count"] <= 16
    assert truths["T1"]["violation_count"] == 6
    assert truths["T2"]["total_clusters_evaluated"] == 6
    assert len(truths["T2"]["qualified_clusters"]) == 3
    assert len(truths["T3"]["migrated_files"]) == 10
    assert len(truths["T3"]["skipped_already_migrated"]) == 6
    assert truths["T4"]["window_error_count"] == T4_WINDOW_ERROR_COUNT
    assert truths["T4"]["severity"] == "SEV-1"
    assert len(truths["T5"]["exposed_paths"]) == 3
    assert len(truths["T5"]["pruned_paths"]) == 3

    # Generate all 5 workspaces cleanly
    for spec in TASKS:
        ws = tmp_path / spec.task_id
        truth = prepare_task_workspace(spec.task_id, ws, write_truth_file=True)
        assert truth == truths[spec.task_id]
        # Truth file must NOT be inside agent workspace
        assert not (ws / "_benchmark_truth.json").exists()
        assert (tmp_path / f"{spec.task_id}.truth.json").is_file()

    # Skills present in T1 & T4 workspaces
    assert (tmp_path / "T1" / ".agents" / "skills" / "ptc-expense-audit" / "SKILL.md").is_file()
    assert (tmp_path / "T4" / ".agents" / "skills" / "ptc-incident-triage" / "SKILL.md").is_file()

    # T3 has 36 handler modules and initial pytest passes
    t3_handlers = list((tmp_path / "T3" / "service_pkg" / "handlers").glob("mod_*.py"))
    assert len(t3_handlers) == 36
    ok_t3, out_t3 = run_workspace_pytest(tmp_path / "T3")
    assert ok_t3, out_t3

    # T4 logs have 12 service files and exact 37 ERROR ERR_POOL_EXHAUSTED in window for root service
    t4_logs = list((tmp_path / "T4" / "logs").glob("*.log"))
    assert len(t4_logs) == 12
    root_lines = (tmp_path / "T4" / "logs" / f"{T4_ROOT_SERVICE}.log").read_text(encoding="utf-8").splitlines()
    in_window_errors = [
        line
        for line in root_lines
        if " ERROR " in line
        and "code=ERR_POOL_EXHAUSTED" in line
        and "2026-10-15T14:00:00Z" <= line[:20] <= "2026-10-15T14:30:00Z"
    ]
    assert len(in_window_errors) == T4_WINDOW_ERROR_COUNT

    # T5 has ~35 files across core/adapters/services/routes/config(*.json)/tests and initial pytest passes
    t5_files = [p for p in (tmp_path / "T5").rglob("*") if p.is_file()]
    assert 30 <= len(t5_files) <= 45
    t5_json_cfgs = list((tmp_path / "T5" / "config").glob("*.json"))
    assert len(t5_json_cfgs) == 5
    for jf in t5_json_cfgs:
        assert isinstance(json.loads(jf.read_text(encoding="utf-8")), dict)
    assert list((tmp_path / "T5" / "config").glob("*.yaml")) == []
    ok_t5, out_t5 = run_workspace_pytest(tmp_path / "T5")
    assert ok_t5, out_t5


@pytest.mark.timeout(25)
def test_local_stdio_mcp_servers_live_protocol() -> None:
    ops_script = BENCHMARK_ROOT / "fixtures" / "mcp_servers" / "ops_data_mcp.py"
    calc_script = BENCHMARK_ROOT / "fixtures" / "mcp_servers" / "policy_calc_mcp.py"

    # 1) Test ptc_bench_ops over real stdio subprocess JSON-RPC 2.0
    ops_resps = _call_stdio_mcp_script(
        ops_script,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "selfcheck", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_expense_claims", "arguments": {"page": 1, "page_size": 12}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_expense_claim_detail", "arguments": {"claim_id": "CLM-2026-0001"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_deprecation_manifest", "arguments": {}},
            },
        ],
    )
    by_id = {r["id"]: r["result"] for r in ops_resps}
    assert by_id[1]["serverInfo"]["name"] == "ptc_bench_ops"
    tool_names = {t["name"] for t in by_id[2]["tools"]}
    assert {
        "list_expense_claims",
        "get_expense_claim_detail",
        "list_deployments",
        "get_deployment_detail",
        "get_service_topology",
        "get_slo_metrics",
        "get_deprecation_manifest",
        "get_active_tenants",
    }.issubset(tool_names)

    page1_data = json.loads(by_id[3]["content"][0]["text"])
    assert page1_data["total"] == 20
    assert page1_data["total_pages"] == 2
    assert len(page1_data["items"]) == 12

    detail_raw = by_id[4]["content"][0]["text"]
    detail_data = json.loads(detail_raw)
    assert detail_data["claim_id"] == "CLM-2026-0001"
    assert len(detail_raw) > 1500  # High-noise payload confirmed

    dep_data = json.loads(by_id[5]["content"][0]["text"])
    assert len(dep_data["deprecated_symbols"]) == 1

    # 2) Test ptc_bench_calc over real stdio subprocess JSON-RPC 2.0
    calc_resps = _call_stdio_mcp_script(
        calc_script,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "selfcheck"}},
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "convert_to_cny", "arguments": {"amount": 100.0, "currency": "USD"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "calculate_sla_penalty",
                    "arguments": {
                        "severity": "SEV-1",
                        "downtime_minutes": 18,
                        "affected_enterprise_tenants": 3,
                        "affected_total_tenants": 5,
                    },
                },
            },
        ],
    )
    c_by_id = {r["id"]: r["result"] for r in calc_resps}
    assert c_by_id[1]["serverInfo"]["name"] == "ptc_bench_calc"
    assert {t["name"] for t in c_by_id[2]["tools"]} == {
        "convert_to_cny",
        "validate_receipt_checksum",
        "compute_efficiency_score",
        "calculate_sla_penalty",
    }
    fx_data = json.loads(c_by_id[3]["content"][0]["text"])
    assert fx_data["amount_cny"] == 724.0
    sla_data = json.loads(c_by_id[4]["content"][0]["text"])
    assert sla_data["penalty_usd"] > 0


def _loopback_connect_available() -> bool:
    """Quick non-blocking check whether local 127.0.0.1 TCP connect is permitted."""
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    cli = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        cli.settimeout(0.5)
        cli.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        cli.close()
        srv.close()


@pytest.mark.timeout(25)
def test_local_streamable_http_mcp_servers_and_semaphore_concurrency() -> None:
    if not _loopback_connect_available():
        pytest.skip("127.0.0.1 loopback TCP connect is blocked by sandbox (Windows asyncio ProactorEventLoop requires socketpair)")

    async def _run() -> None:
        # 1) ASGI in-process protocol + 36-way concurrent burst verification
        async def _brief_delay(_msg: dict[str, Any]) -> None:
            await asyncio.sleep(0.015)

        ops_app, ops_stats = create_streamable_http_asgi_app(
            build_ops_mcp(),
            max_concurrency=8,
            per_call_hook=_brief_delay,
        )
        calc_app, calc_stats = create_streamable_http_asgi_app(
            build_calc_mcp(),
            max_concurrency=8,
        )

        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ops_app), base_url="http://127.0.0.1") as client:
            r_init = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}},
                },
            )
            assert r_init.status_code == 200
            assert r_init.headers["content-type"].startswith("application/json")
            assert "mcp-session-id" not in {k.lower() for k in r_init.headers}
            assert r_init.json()["result"]["serverInfo"]["name"] == "ptc_bench_ops"

            # Notification must return 202 Accepted
            r_notif = await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert r_notif.status_code == 202

            # GET /mcp -> 405, DELETE /mcp -> 204
            assert (await client.get("/mcp")).status_code == 405
            assert (await client.delete("/mcp")).status_code == 204

            r_list = await client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            assert r_list.status_code == 200
            assert len(r_list.json()["result"]["tools"]) == 8

            # 20-way concurrent burst (all 20 claims in T1) gated by asyncio.Semaphore(8)
            async def _fetch_claim(idx: int) -> dict[str, Any]:
                cid = f"CLM-2026-{idx:04d}"
                resp = await client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 100 + idx,
                        "method": "tools/call",
                        "params": {"name": "get_expense_claim_detail", "arguments": {"claim_id": cid}},
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["result"]["isError"] is False
                return json.loads(body["result"]["content"][0]["text"])

            results = await asyncio.gather(*(_fetch_claim(i) for i in range(1, 21)))
            assert len(results) == 20
            assert {r["claim_id"] for r in results} == {f"CLM-2026-{i:04d}" for i in range(1, 21)}

            r_health = await client.get("/health")
            assert r_health.status_code == 200
            hdata = r_health.json()
            assert hdata["status"] == "ok"
            assert hdata["server"] == "ptc_bench_ops"
            assert hdata["max_concurrency"] == 8
            assert hdata["total_tool_calls"] == 20
            assert hdata["active_calls"] == 0
            # Real concurrency must be > 1 and strictly bounded by Semaphore(8)
            assert 2 <= ops_stats.peak_concurrency <= 8

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=calc_app), base_url="http://127.0.0.1") as client:
            r_fx = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "convert_to_cny", "arguments": {"amount": 100.0, "currency": "USD"}},
                },
            )
            assert r_fx.status_code == 200
            assert json.loads(r_fx.json()["result"]["content"][0]["text"])["amount_cny"] == 724.0
            assert calc_stats.total_tool_calls == 1

        # 2) Live uvicorn pair on random ports + real mcp.client.streamable_http 36-way concurrent call_tool
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        with LocalBenchmarkMcpServerPair(host="127.0.0.1", ops_port=0, calc_port=0, max_concurrency=8) as pair:
            assert pair.ops.port > 0 and pair.calc.port > 0
            assert pair.ops.port != pair.calc.port
            ops_h = requests.get(pair.ops.health_url, timeout=3)
            assert ops_h.status_code == 200 and ops_h.json()["server"] == "ptc_bench_ops"
            calc_h = requests.get(pair.calc.health_url, timeout=3)
            assert calc_h.status_code == 200 and calc_h.json()["server"] == "ptc_bench_calc"

            async with streamablehttp_client(pair.ops.mcp_url) as (read_s, write_s, _get_sid):
                async with ClientSession(read_s, write_s) as sess:
                    await sess.initialize()
                    listed = await sess.list_tools()
                    assert len(listed.tools) == 8
                    outs = await asyncio.gather(
                        *(
                            sess.call_tool("get_expense_claim_detail", {"claim_id": f"CLM-2026-{i:04d}"})
                            for i in range(1, 21)
                        )
                    )
                    assert len(outs) == 20
                    assert {json.loads(o.content[0].text)["claim_id"] for o in outs} == {
                        f"CLM-2026-{i:04d}" for i in range(1, 21)
                    }

            async with streamablehttp_client(pair.calc.mcp_url) as (read_s, write_s, _get_sid):
                async with ClientSession(read_s, write_s) as sess:
                    await sess.initialize()
                    out_fx = await sess.call_tool("convert_to_cny", {"amount": 100.0, "currency": "USD"})
                    assert json.loads(out_fx.content[0].text)["amount_cny"] == 724.0

    asyncio.run(_run())


@pytest.mark.timeout(25)
def test_local_web_server_bocha_compat_and_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "jw_data"))
    from jiuwenswarm.agents.harness.common.tools.search_tools import (
        _extract_bocha_answer,
        _extract_bocha_urls,
    )

    # 1) Always verify pure Bocha v1 payload & HTML rendering (works even in network-isolated sandboxes)
    pages = build_local_web_pages()
    assert len(pages) == 19
    base_url = "http://127.0.0.1:18765"
    payload = build_bocha_search_payload(pages, query="Helios-2026 Cloud Benchmark", base_url=base_url, count=6)
    urls = _extract_bocha_urls(payload, max_results=6)
    answer = _extract_bocha_answer(payload)
    assert any(u.endswith("/pages/helios-2026-index.html") for u in urls)
    assert "Helios-2026" in answer

    index_html = render_local_page_html(pages, "helios-2026-index", base_url=base_url) or ""
    assert "CLUSTER-ALPHA" in index_html
    # Even after stripping HTML tags (as WebFetchWebpageTool does), bare URLs must remain visible!
    stripped_index = re.sub(r"<[^>]+>", " ", index_html)
    assert f"{base_url}/pages/helios-2026-cluster-alpha.html" in stripped_index
    rb_index_html = render_local_page_html(pages, "runbook-index", base_url=base_url) or ""
    stripped_rb_index = re.sub(r"<[^>]+>", " ", rb_index_html)
    assert f"{base_url}/pages/runbook-err-pool-exhausted.html" in stripped_rb_index
    cluster_html = render_local_page_html(pages, "helios-2026-cluster-delta", base_url=base_url) or ""
    assert "NOT received ISO-42001" in cluster_html
    assert len(cluster_html) > 3500  # High-noise HTML confirmed

    rb_payload = build_bocha_search_payload(
        pages, query="ERR_POOL_EXHAUSTED checkout-ledger runbook", base_url=base_url, count=3
    )
    rb_urls = _extract_bocha_urls(rb_payload, max_results=3)
    assert any("runbook-err-pool-exhausted.html" in u for u in rb_urls)

    # 2) Also verify live 127.0.0.1 HTTP socket roundtrip when host loopback is permitted
    with LocalBenchmarkWebServer(host="127.0.0.1", port=0) as srv:
        try:
            health = requests.get(f"{srv.base_url}/health", timeout=3)
        except requests.exceptions.ConnectionError as exc:
            if "WinError 10013" in str(exc) or "Operation not permitted" in str(exc):
                return
            raise
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        resp = requests.post(
            srv.bocha_search_url,
            json={"query": "Helios-2026 Cloud Benchmark", "summary": True, "count": 6},
            timeout=5,
        )
        assert resp.status_code == 200
        live_urls = _extract_bocha_urls(resp.json(), max_results=6)
        assert any(u.endswith("/pages/helios-2026-index.html") for u in live_urls)
        live_html = requests.get(f"{srv.base_url}/pages/helios-2026-cluster-delta.html", timeout=5).text
        assert "NOT received ISO-42001" in live_html


@pytest.mark.timeout(25)
def test_work_verifiers_t1_t2_t4_rubric_and_dual_gates(tmp_path: Path) -> None:
    # ── T1, T2, T4 positive + core_pass + negative ──
    for tid, rel in (
        ("T1", "output/audit_report.json"),
        ("T2", "output/research_summary.json"),
        ("T4", "output/incident_report.json"),
    ):
        ws = tmp_path / tid
        truth = prepare_task_workspace(tid, ws)
        assert verify_task(tid, ws).passed is False
        (ws / rel).write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
        res_ok = verify_task(tid, ws)
        assert res_ok.passed is True, res_ok.errors
        assert res_ok.core_pass is True and res_ok.strict_pass is True
        assert res_ok.points == 100 and res_ok.max_points == 100
        assert res_ok.score == 1.0
        # Verify core_pass=True / strict_pass=False / points=90 when only array ordering differs
        if tid == "T1":
            unsorted_t1 = {**truth, "violations": list(reversed(truth["violations"]))}
            (ws / rel).write_text(json.dumps(unsorted_t1, ensure_ascii=False, indent=2), encoding="utf-8")
            res_core = verify_task("T1", ws)
            assert res_core.core_pass is True
            assert res_core.strict_pass is False
            assert res_core.points == 90
        bad = dict(truth)
        first_key = next(iter(bad))
        bad[first_key] = "WRONG_VALUE"
        (ws / rel).write_text(json.dumps(bad, ensure_ascii=False, indent=2), encoding="utf-8")
        assert verify_task(tid, ws).passed is False


@pytest.mark.timeout(90)
def test_code_verifiers_t3_t5_ast_and_pytest(tmp_path: Path) -> None:
    # ── T3 positive + negative (must migrate exact 10 files, untouched 26) ──
    ws3 = tmp_path / "T3"
    truth3 = prepare_task_workspace("T3", ws3)
    specs3, _ = build_t3_module_specs()
    (ws3 / "output" / "migration_report.json").write_text(json.dumps(truth3), encoding="utf-8")
    assert verify_task("T3", ws3).passed is False

    for s in specs3:
        if s.kind == "migrate":
            p = ws3 / s.relpath
            src = p.read_text(encoding="utf-8")
            src = src.replace(
                "from service_pkg.runtime.retry import execute_with_retry",
                "from service_pkg.runtime.retry import RetryPolicy, execute_with_policy",
            )
            src = re.sub(
                r"execute_with_retry\(fn,\s*retries=(\d+),\s*timeout=(\d+)\)",
                lambda m: (
                    f"execute_with_policy(fn, RetryPolicy(max_attempts={m.group(1)}, "
                    f'timeout_ms={int(m.group(2)) * 1000}, backoff="exponential"))'
                ),
                src,
            )
            p.write_text(src, encoding="utf-8")
    res3_ok = verify_task("T3", ws3)
    assert res3_ok.passed is True, res3_ok.errors

    skip_mod = next(s for s in specs3 if s.kind == "skip_tier")
    bad_p = ws3 / skip_mod.relpath
    bad_p.write_text(
        bad_p.read_text(encoding="utf-8").replace("execute_with_retry", "execute_with_policy"),
        encoding="utf-8",
    )
    assert verify_task("T3", ws3).passed is False

    # ── T5 positive + negative (exact 4 exposed routes patched, pruned untouched) ──
    ws5 = tmp_path / "T5"
    truth5 = prepare_task_workspace("T5", ws5)
    (ws5 / "output" / "impact_graph.json").write_text(json.dumps(truth5), encoding="utf-8")
    assert verify_task("T5", ws5).passed is False

    for rel in truth5["patched_route_files"]:
        rp = ws5 / rel
        src = rp.read_text(encoding="utf-8")
        src = "from app.core.guard import ensure_v2_compat\n" + src
        src = src.replace("STRICT_V2_GUARD = False", "STRICT_V2_GUARD = True")
        src = src.replace(
            "def dispatch(ctx: dict) -> dict:\n    return ",
            "def dispatch(ctx: dict) -> dict:\n    ctx = ensure_v2_compat(ctx)\n    return ",
        )
        rp.write_text(src, encoding="utf-8")
    res5_ok = verify_task("T5", ws5)
    assert res5_ok.passed is True, res5_ok.errors
    assert res5_ok.points == 100 and res5_ok.core_pass is True and res5_ok.strict_pass is True

    # Prefix tolerance: writing "app.adapters..." / "app.services..." must still earn core_pass (90/100)
    prefixed_truth5 = {
        **truth5,
        "exposed_paths": [
            {**row, "core": "app." + row["core"], "adapter": "app." + row["adapter"], "service": "app." + row["service"]}
            for row in truth5["exposed_paths"]
        ],
        "pruned_paths": [
            {**row, "core": "app." + row["core"], "adapter": "app." + row["adapter"], "service": "app." + row["service"]}
            for row in truth5["pruned_paths"]
        ],
    }
    (ws5 / "output" / "impact_graph.json").write_text(json.dumps(prefixed_truth5), encoding="utf-8")
    res5_prefixed = verify_task("T5", ws5)
    assert res5_prefixed.core_pass is True
    assert res5_prefixed.strict_pass is False
    assert res5_prefixed.points == 90

    pruned_rp = ws5 / "app" / "routes" / "mobile_route.py"
    pruned_rp.write_text(
        pruned_rp.read_text(encoding="utf-8").replace("STRICT_V2_GUARD = False", "STRICT_V2_GUARD = True"),
        encoding="utf-8",
    )
    assert verify_task("T5", ws5).passed is False


@pytest.mark.timeout(20)
def test_history_analyzer_and_report_generation(tmp_path: Path) -> None:
    sess_dir = tmp_path / "sess_ptc_1"
    sess_dir.mkdir()
    (sess_dir / "ptc_outputs").mkdir()
    (sess_dir / "ptc_outputs" / "run_1.log").write_text("spilled output", encoding="utf-8")

    ptc_history: list[dict[str, Any]] = [
        {"role": "user", "event_type": "chat.user", "content": "audit"},
        {"role": "assistant", "event_type": "context.usage", "context_window": {"input_tokens": 3200}},
        {
            "role": "assistant",
            "event_type": "chat.tool_call",
            "tool_call": {"name": "run_code", "tool_call_id": "tc_1", "arguments": {"code": "..."}},
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {"run_id": "r1", "kind": "subcall_start", "tool_name": "skill_tool"},
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {"run_id": "r1", "kind": "subcall_end", "tool_name": "skill_tool"},
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {"run_id": "r1", "kind": "subcall_start", "tool_name": "tool_search"},
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {"run_id": "r1", "kind": "subcall_end", "tool_name": "tool_search"},
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {
                "run_id": "r1",
                "kind": "subcall_start",
                "tool_name": "mcp__ptc_bench_ops__get_expense_claim_detail",
            },
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {
                "run_id": "r1",
                "kind": "subcall_start",
                "tool_name": "mcp__ptc_bench_ops__get_expense_claim_detail",
            },
        },
        {
            "role": "assistant",
            "event_type": "chat.ptc_activity",
            "ptc_activity": {
                "run_id": "r1",
                "kind": "subcall_start",
                "tool_name": "mcp__ptc_bench_calc__convert_to_cny",
            },
        },
        {"role": "assistant", "event_type": "chat.ptc_activity", "ptc_activity": {"run_id": "r1", "kind": "subcall_end"}},
        {"role": "assistant", "event_type": "chat.ptc_activity", "ptc_activity": {"run_id": "r1", "kind": "subcall_end"}},
        {"role": "assistant", "event_type": "chat.ptc_activity", "ptc_activity": {"run_id": "r1", "kind": "subcall_end"}},
        {
            "role": "tool",
            "event_type": "chat.tool_result",
            "tool_result": {
                "tool_call_id": "tc_1",
                "rendered_result": '{"ok": true, "note": "Scanned logs mentioning TypeError safely"}',
            },
        },
        {"role": "assistant", "event_type": "context.usage", "context_window": {"input_tokens": 4100}},
        {
            "role": "assistant",
            "event_type": "chat.usage_summary",
            "usage": {"input_tokens": 7300, "output_tokens": 950, "total_tokens": 8250, "cache_tokens": 2100},
        },
        {"role": "assistant", "event_type": "chat.final", "content": "Done."},
    ]
    (sess_dir / "history.jsonl").write_text(
        "\n".join(json.dumps(r) for r in ptc_history) + "\n",
        encoding="utf-8",
    )

    m = analyze_session(session_id="sess_ptc_1", mode="ptc.work.normal", session_dir=sess_dir)
    assert m.history_found is True
    assert m.input_tokens_total == 7300
    assert m.peak_context_input_tokens == 4100
    assert m.input_tokens_slope_per_turn == 900.0
    assert m.llm_round_trips == 2
    assert m.run_code_calls == 1
    assert m.ptc_first_pass_success is True
    assert m.ptc_script_error_count == 0
    assert m.ptc_inner_subcall_count == 5
    assert m.ptc_max_observed_concurrency == 3
    assert m.ptc_concurrent_batches == 1
    assert m.ptc_deferred_discovery_compliant is True
    assert m.ptc_spilled_output_files == 1
    assert {"skill", "mcp", "deferred_discovery", "ptc_runtime"}.issubset(set(m.tool_categories_hit))

    # Cross-run session-scoped discovery (tool_search in r1, deferred call in r2) is compliant
    cross_sess = tmp_path / "sess_ptc_cross_run"
    cross_sess.mkdir()
    (cross_sess / "history.jsonl").write_text(
        "\n".join(
            json.dumps(ev)
            for ev in (
                {
                    "role": "assistant",
                    "event_type": "chat.ptc_activity",
                    "ptc_activity": {"run_id": "r1", "kind": "subcall_start", "tool_name": "tool_search"},
                },
                {
                    "role": "assistant",
                    "event_type": "chat.ptc_activity",
                    "ptc_activity": {"run_id": "r2", "kind": "subcall_start", "tool_name": "paid_search"},
                },
            )
        )
        + "\n",
        encoding="utf-8",
    )
    m_cross = analyze_session(session_id="sess_ptc_cross_run", mode="ptc.work.normal", session_dir=cross_sess)
    assert m_cross.ptc_deferred_discovery_compliant is True

    # Non-compliant deferred call (no prior tool_search in session) must be flagged False
    bad_sess = tmp_path / "sess_ptc_bad"
    bad_sess.mkdir()
    (bad_sess / "history.jsonl").write_text(
        json.dumps(
            {
                "role": "assistant",
                "event_type": "chat.ptc_activity",
                "ptc_activity": {"run_id": "r2", "kind": "subcall_start", "tool_name": "paid_search"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    m_bad = analyze_session(session_id="sess_ptc_bad", mode="ptc.work.normal", session_dir=bad_sess)
    assert m_bad.ptc_deferred_discovery_compliant is False

    records = [
        {
            "task_id": "T1",
            "title": "Audit",
            "profile": "work",
            "variant": "ptc",
            "mode": "ptc.work.normal",
            "run_index": 1,
            "session_id": "sess_ptc_1",
            "elapsed_seconds": 18.5,
            "verification": {"passed": True, "score": 1.0, "errors": []},
            "history": m.to_dict(),
        },
        {
            "task_id": "T1",
            "title": "Audit",
            "profile": "work",
            "variant": "baseline",
            "mode": "agent.work.normal",
            "run_index": 1,
            "session_id": "sess_base_1",
            "elapsed_seconds": 54.0,
            "verification": {"passed": True, "score": 1.0, "errors": []},
            "history": {
                "tokens": {"input_tokens_total": 29200, "total_tokens": 31000, "peak_context_input_tokens": 18000},
                "round_trips": {"llm_round_trips": 14, "outer_tool_call_count": 32},
                "ptc": {"ptc_inner_subcall_count": 0, "ptc_max_observed_concurrency": 0},
                "coverage": {"tool_categories_hit": ["skill", "mcp"]},
            },
        },
    ]
    json_path, md_path = write_report_bundle(tmp_path / "report_out", records)
    assert json_path.is_file() and md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "-75.0%" in md_text
    assert "Paired ON (PTC) vs OFF (Single Agent) Summary" in md_text


@pytest.mark.timeout(20)
def test_runner_prepare_only_cli(tmp_path: Path) -> None:
    assert build_web_research_env() == {
        "WEB_RESEARCH_MAX_FETCHES": str(DEFAULT_WEB_RESEARCH_MAX_FETCHES),
        "WEB_RESEARCH_TIMEOUT_SECONDS": str(DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS),
    }
    assert build_web_research_env(max_fetches=7, timeout_seconds=45) == {
        "WEB_RESEARCH_MAX_FETCHES": "7",
        "WEB_RESEARCH_TIMEOUT_SECONDS": "45",
    }
    parsed = build_arg_parser().parse_args(
        ["--web-research-max-fetches", "7", "--web-research-timeout-seconds", "45"]
    )
    assert parsed.web_research_max_fetches == 7
    assert parsed.web_research_timeout_seconds == 45
    with pytest.raises(ValueError, match="max-fetches"):
        build_web_research_env(max_fetches=0)
    with pytest.raises(ValueError, match="between 5 and 600"):
        build_web_research_env(timeout_seconds=601)

    rc = runner_main(["--prepare-only", "--output-root", str(tmp_path), "--tasks", "T1", "T5"])
    assert rc == 0
    prepared_dirs = list(tmp_path.glob("prepared_*"))
    assert len(prepared_dirs) == 1
    pdir = prepared_dirs[0]
    assert (pdir / "mcp_servers_snippet.yaml").is_file()
    assert (pdir / "benchmark_config_override.yaml").is_file()
    assert (pdir / "prepared_manifest.json").is_file()
    assert (pdir / "T1" / "workspace").is_dir()
    assert (pdir / "T5" / "workspace" / "app" / "core" / "guard.py").is_file()

    # Verify generated MCP snippet uses streamable-http URLs
    snippet = yaml.safe_load((pdir / "mcp_servers_snippet.yaml").read_text(encoding="utf-8"))
    srv_by_name = {s["name"]: s for s in snippet["mcp"]["servers"]}
    assert srv_by_name["ptc_bench_ops"]["transport"] == "streamable-http"
    assert srv_by_name["ptc_bench_ops"]["url"] == "http://127.0.0.1:18766/mcp"
    assert srv_by_name["ptc_bench_ops"]["timeout_s"] == 120
    assert srv_by_name["ptc_bench_calc"]["transport"] == "streamable-http"
    assert srv_by_name["ptc_bench_calc"]["url"] == "http://127.0.0.1:18767/mcp"
    assert srv_by_name["ptc_bench_calc"]["timeout_s"] == 120

    custom_snippet = build_mcp_config_snippet(ops_port=19901, calc_port=19902)
    assert custom_snippet["mcp"]["servers"][0]["url"] == "http://127.0.0.1:19901/mcp"
    assert custom_snippet["mcp"]["servers"][1]["url"] == "http://127.0.0.1:19902/mcp"
    assert all(spec.timeout_seconds == 600 for spec in TASKS)

    # Verify alternating order helper, memory-off helper, and streamable-http MCP sync helper
    assert _order_variants_for_task(0, ["ptc", "baseline"], "alternating") == ["ptc", "baseline"]
    assert _order_variants_for_task(1, ["ptc", "baseline"], "alternating") == ["baseline", "ptc"]
    cfg_dir = tmp_path / "data_dir" / "config"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "config.yaml"
    cfg_file.write_text(
        "auto_memory_enabled: false\nmemory:\n  engine: builtin\n  plugin:\n    default_enabled: true\n"
        "mcp:\n  servers:\n    - name: user_custom_mcp\n      enabled: true\n      transport: stdio\n      command: python\n"
        "    - name: ptc_bench_ops\n      enabled: true\n      transport: stdio\n      command: python\n"
        "modes:\n  agent:\n    memory:\n      enabled: false\n  code:\n    memory:\n      enabled: false\n",
        encoding="utf-8",
    )
    warns_before = _preflight_warnings(
        data_dir=tmp_path / "data_dir",
        search_mode="live",
        bocha_url="http://127.0.0.1:18765/v1/web-search",
        ops_mcp_url="http://127.0.0.1:18766/mcp",
        calc_mcp_url="http://127.0.0.1:18767/mcp",
    )
    assert any("memory.plugin.default_enabled=true" in w and "memory.engine='builtin'" in w for w in warns_before)
    assert any("ptc_bench_ops transport='stdio'" in w and "ptc_bench_calc missing" in w for w in warns_before)

    bak_mem = disable_memory_in_config_file(cfg_file)
    assert bak_mem.is_file()
    bak_mcp = sync_mcp_servers_in_config_file(cfg_file)
    assert bak_mcp.is_file()
    synced_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    synced_names = [s["name"] for s in synced_cfg["mcp"]["servers"]]
    assert synced_names == ["user_custom_mcp", "ptc_bench_ops", "ptc_bench_calc"]

    warns_after = _preflight_warnings(
        data_dir=tmp_path / "data_dir",
        search_mode="live",
        bocha_url="http://127.0.0.1:18765/v1/web-search",
        ops_mcp_url="http://127.0.0.1:18766/mcp",
        calc_mcp_url="http://127.0.0.1:18767/mcp",
    )
    assert warns_after == []
