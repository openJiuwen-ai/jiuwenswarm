# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""CLI entrypoint for preparing, executing, and verifying the JiuwenSwarm PTC mini benchmark.

Usage examples:
  1) Prepare workspaces & export zero-intrusion config snippet (MCP + memory off):
     python -m benchmarks.ptc_mini.runner --prepare-only

  2) Run paired ON vs OFF evaluation against a running agent-gateway (alternating order by default):
     python -m benchmarks.ptc_mini.runner --gateway-url ws://127.0.0.1:19000/ws --runs 1

  3) Safely disable memory in a jiuwenswarm config.yaml (with automatic .bak backup):
     python -m benchmarks.ptc_mini.runner --disable-memory-in-config ~/.jiuwenswarm/config/config.yaml

  4) Re-verify and re-analyze an existing run directory offline:
     python -m benchmarks.ptc_mini.runner --verify-existing benchmarks/ptc_mini/runs/<run_id>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml

from benchmarks.ptc_mini.dsh_client import (
    DEFAULT_DSH_APPROVAL_POLICY,
    DEFAULT_DSH_PERMISSION_MODE,
    DEFAULT_DSH_PROFILE,
    DshRunConfig,
    resolve_dsh_executable,
    resolve_dsh_home,
    send_dsh_headless_turn,
)
from benchmarks.ptc_mini.dsh_history import (
    analyze_dsh_session,
    archive_dsh_session_file,
    find_dsh_session_file,
)
from benchmarks.ptc_mini.fixtures.generator import prepare_task_workspace
from benchmarks.ptc_mini.fixtures.local_web_server import LocalBenchmarkWebServer
from benchmarks.ptc_mini.fixtures.mcp_servers.http_mcp_base import (
    DEFAULT_CALC_MCP_PORT,
    DEFAULT_MCP_MAX_CONCURRENCY,
    DEFAULT_OPS_MCP_PORT,
    LocalBenchmarkMcpServerPair,
)
from benchmarks.ptc_mini.gateway_client import GatewayTurnResult, send_chat_turn
from benchmarks.ptc_mini.history_analyzer import analyze_session, find_session_dir
from benchmarks.ptc_mini.manifest import TASKS, BenchmarkTaskSpec, get_task_spec
from benchmarks.ptc_mini.report import write_report_bundle
from benchmarks.ptc_mini.verifiers import verify_task

BENCHMARK_ROOT = Path(__file__).resolve().parent
REPO_ROOT = BENCHMARK_ROOT.parents[1]
DEFAULT_WEB_RESEARCH_MAX_FETCHES = 20
DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS = 300


def build_web_research_env(
    *,
    max_fetches: int = DEFAULT_WEB_RESEARCH_MAX_FETCHES,
    timeout_seconds: int = DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Build the web-research budget overrides used by benchmark subprocesses."""
    if max_fetches < 1:
        raise ValueError("--web-research-max-fetches must be at least 1")
    if not 5 <= timeout_seconds <= 600:
        raise ValueError("--web-research-timeout-seconds must be between 5 and 600")
    return {
        "WEB_RESEARCH_MAX_FETCHES": str(max_fetches),
        "WEB_RESEARCH_TIMEOUT_SECONDS": str(timeout_seconds),
    }


def build_mcp_config_snippet(
    *,
    ops_url: str | None = None,
    calc_url: str | None = None,
    ops_port: int = DEFAULT_OPS_MCP_PORT,
    calc_port: int = DEFAULT_CALC_MCP_PORT,
    host: str = "127.0.0.1",
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Generate zero-intrusion ``mcp.servers`` YAML entries for both local streamable-http MCP servers."""
    resolved_ops_url = ops_url or f"http://{host}:{ops_port}/mcp"
    resolved_calc_url = calc_url or f"http://{host}:{calc_port}/mcp"
    return {
        "mcp": {
            "servers": [
                {
                    "name": "ptc_bench_ops",
                    "enabled": True,
                    "transport": "streamable-http",
                    "url": resolved_ops_url,
                    "timeout_s": int(timeout_s),
                },
                {
                    "name": "ptc_bench_calc",
                    "enabled": True,
                    "transport": "streamable-http",
                    "url": resolved_calc_url,
                    "timeout_s": int(timeout_s),
                },
            ]
        }
    }


def build_benchmark_config_override(
    *,
    ops_url: str | None = None,
    calc_url: str | None = None,
    ops_port: int = DEFAULT_OPS_MCP_PORT,
    calc_port: int = DEFAULT_CALC_MCP_PORT,
    host: str = "127.0.0.1",
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Generate combined YAML override: local streamable-http MCP servers + all memory switches disabled."""
    base = build_mcp_config_snippet(
        ops_url=ops_url,
        calc_url=calc_url,
        ops_port=ops_port,
        calc_port=calc_port,
        host=host,
        timeout_s=timeout_s,
    )
    base.update(
        {
            "auto_memory_enabled": False,
            "memory": {
                "engine": "none",
                "plugin": {"default_enabled": False},
            },
            "modes": {
                "agent": {"memory": {"enabled": False}},
                "code": {"memory": {"enabled": False, "auto_coding_memory": False}},
            },
        }
    )
    return base


def sync_mcp_servers_in_config_file(
    config_path: Path,
    *,
    ops_url: str | None = None,
    calc_url: str | None = None,
    ops_port: int = DEFAULT_OPS_MCP_PORT,
    calc_port: int = DEFAULT_CALC_MCP_PORT,
    timeout_s: int = 120,
) -> Path:
    """Safely upsert benchmark streamable-http MCP entries into *config_path* after creating a ``.bak`` backup."""
    resolved = config_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"config.yaml not found: {resolved}")
    backup_path = resolved.with_name(f"{resolved.name}.bak_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(resolved, backup_path)

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raw = {}

    mcp_sec = raw.get("mcp")
    if not isinstance(mcp_sec, dict):
        mcp_sec = {}
        raw["mcp"] = mcp_sec
    existing = mcp_sec.get("servers")
    if not isinstance(existing, list):
        existing = []

    desired_entries = build_mcp_config_snippet(
        ops_url=ops_url,
        calc_url=calc_url,
        ops_port=ops_port,
        calc_port=calc_port,
        timeout_s=timeout_s,
    )["mcp"]["servers"]
    desired_names = {entry["name"] for entry in desired_entries}
    preserved = [
        item for item in existing if not (isinstance(item, dict) and str(item.get("name") or "").strip() in desired_names)
    ]
    mcp_sec["servers"] = preserved + desired_entries

    resolved.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return backup_path


def disable_memory_in_config_file(config_path: Path) -> Path:
    """Safely disable memory switches in *config_path* after writing a timestamped ``.bak`` backup."""
    resolved = config_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"config.yaml not found: {resolved}")
    backup_path = resolved.with_name(f"{resolved.name}.bak_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(resolved, backup_path)

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raw = {}

    raw["auto_memory_enabled"] = False
    mem = raw.get("memory")
    if not isinstance(mem, dict):
        mem = {}
        raw["memory"] = mem
    mem["engine"] = "none"
    plugin_cfg = mem.get("plugin")
    if not isinstance(plugin_cfg, dict):
        plugin_cfg = {}
        mem["plugin"] = plugin_cfg
    plugin_cfg["default_enabled"] = False

    modes = raw.get("modes")
    if not isinstance(modes, dict):
        modes = {}
        raw["modes"] = modes
    for mode_key in ("agent", "code"):
        m_cfg = modes.get(mode_key)
        if not isinstance(m_cfg, dict):
            m_cfg = {}
            modes[mode_key] = m_cfg
        m_mem = m_cfg.get("memory")
        if not isinstance(m_mem, dict):
            m_mem = {}
            m_cfg["memory"] = m_mem
        m_mem["enabled"] = False
        if mode_key == "code":
            m_mem["auto_coding_memory"] = False

    resolved.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return backup_path


def resolve_default_data_dir() -> Path:
    env_dir = os.environ.get("JIUWENSWARM_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    home = os.environ.get("JIUWENSWARM_HOME", "").strip()
    if home:
        return Path(home).expanduser() / ".jiuwenswarm"
    return Path.home() / ".jiuwenswarm"


def _selected_tasks(task_ids: list[str] | None) -> list[BenchmarkTaskSpec]:
    if not task_ids:
        return list(TASKS)
    return [get_task_spec(tid) for tid in task_ids]


def _order_variants_for_task(
    task_index: int,
    variants: list[Literal["ptc", "baseline"]],
    order: Literal["alternating", "fixed"],
) -> list[Literal["ptc", "baseline"]]:
    if order == "alternating" and len(variants) == 2 and (task_index % 2 == 1):
        return [variants[1], variants[0]]
    return list(variants)


def _preflight_warnings(
    *,
    data_dir: Path,
    search_mode: Literal["local", "live"],
    bocha_url: str,
    ops_mcp_url: str | None = None,
    calc_mcp_url: str | None = None,
) -> list[str]:
    """Inspect local env & config.yaml for known benchmark confounding variables."""
    warnings: list[str] = []
    if search_mode == "local":
        cur_bocha_url = os.environ.get("BOCHA_API_URL", "").strip()
        if cur_bocha_url != bocha_url:
            warnings.append(
                f"AgentServer must run with BOCHA_API_URL={bocha_url} (current shell has {cur_bocha_url or '<unset>'})."
            )
        if os.environ.get("PERPLEXITY_API_KEY", "").strip():
            warnings.append(
                "PERPLEXITY_API_KEY is set in environment: WebPaidSearchTool(provider='auto') prefers "
                "perplexity over bocha. Unset PERPLEXITY_API_KEY in AgentServer env for local Bocha runs."
            )
    cfg_path = data_dir / "config" / "config.yaml"
    if cfg_path.is_file():
        try:
            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            mem_cfg = cfg.get("memory") if isinstance(cfg.get("memory"), dict) else {}
            plugin_cfg = mem_cfg.get("plugin") if isinstance(mem_cfg.get("plugin"), dict) else {}
            agent_mem = ((cfg.get("modes") or {}).get("agent") or {}).get("memory") or {}
            code_mem = ((cfg.get("modes") or {}).get("code") or {}).get("memory") or {}
            memory_active_reasons: list[str] = []
            if cfg.get("auto_memory_enabled") is True:
                memory_active_reasons.append("auto_memory_enabled=true")
            if str(mem_cfg.get("engine") or "").strip().lower() not in {"", "none"}:
                memory_active_reasons.append(f"memory.engine={mem_cfg.get('engine')!r}")
            if plugin_cfg.get("default_enabled") is True:
                memory_active_reasons.append("memory.plugin.default_enabled=true")
            if agent_mem.get("enabled") is True:
                memory_active_reasons.append("modes.agent.memory.enabled=true")
            if code_mem.get("enabled") is True:
                memory_active_reasons.append("modes.code.memory.enabled=true")
            if memory_active_reasons:
                warnings.append(
                    f"Memory switches still active in {cfg_path} ({', '.join(memory_active_reasons)}); "
                    f"cross-session memory may contaminate ON vs OFF runs. "
                    f"Run `--disable-memory-in-config {cfg_path}` before live benchmarking."
                )

            expected_mcps: dict[str, str] = {}
            if ops_mcp_url:
                expected_mcps["ptc_bench_ops"] = ops_mcp_url
            if calc_mcp_url:
                expected_mcps["ptc_bench_calc"] = calc_mcp_url
            if expected_mcps:
                mcp_sec = cfg.get("mcp") if isinstance(cfg.get("mcp"), dict) else {}
                raw_servers = mcp_sec.get("servers") if isinstance(mcp_sec.get("servers"), list) else []
                by_name = {
                    str(item.get("name") or "").strip(): item
                    for item in raw_servers
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                }
                mcp_issues: list[str] = []
                for name, exp_url in expected_mcps.items():
                    entry = by_name.get(name)
                    if entry is None:
                        mcp_issues.append(f"{name} missing")
                        continue
                    if entry.get("enabled") is False:
                        mcp_issues.append(f"{name} disabled")
                    tr = str(entry.get("transport") or "").strip().lower()
                    if tr not in {"streamable-http", "streamable_http", "http"}:
                        mcp_issues.append(f"{name} transport={tr or '<unset>'!r} (expected 'streamable-http')")
                    elif str(entry.get("url") or "").strip() != exp_url:
                        mcp_issues.append(f"{name} url={entry.get('url')!r} (expected {exp_url!r})")
                if mcp_issues:
                    warnings.append(
                        f"Benchmark MCP config mismatch in {cfg_path} ({'; '.join(mcp_issues)}). "
                        f"Run `--sync-mcp-in-config {cfg_path}` (or pass `--sync-mcp-config`) before live benchmarking."
                    )
        except Exception:  # noqa: BLE001
            pass
    return warnings


def _preflight_dsh_warnings(
    *,
    dsh_config: DshRunConfig,
) -> list[str]:
    """Inspect local DSH installation and model/patch readiness."""
    warnings: list[str] = []
    dsh_home = resolve_dsh_home(dsh_config.dsh_home)
    dsh_exe = resolve_dsh_executable(dsh_config.dsh_bin, dsh_home)
    if not dsh_exe:
        warnings.append(
            f"dsh executable not found on PATH or under {dsh_home / 'bin'}. "
            "Pass --dsh-bin <path> to specify it."
        )
    for patch_path in dsh_config.extra_patches:
        if not Path(patch_path).is_file():
            warnings.append(f"Specified --dsh-patch file does not exist: {patch_path}")

    profile_patch = dsh_home / "profiles" / dsh_config.profile / "cordis.patch.yml"
    has_profile_model = False
    if profile_patch.is_file():
        try:
            raw = yaml.safe_load(profile_patch.read_text(encoding="utf-8"))
            if isinstance(raw, list) and any(
                isinstance(item, dict) and item.get("id") in {"llm-pi-ai", "agent-default-model", "llm-deepseek"}
                for item in raw
            ):
                has_profile_model = True
        except Exception:
            pass

    if (
        not has_profile_model
        and not dsh_config.model_from_profile
        and not dsh_config.extra_patches
        and not os.environ.get("DEEPSEEK_API_KEY", "").strip()
    ):
        desktop_patch = dsh_home / "profiles" / "desktop" / "cordis.patch.yml"
        hint = " (tip: pass `--dsh-model-from-profile desktop`)" if desktop_patch.is_file() else ""
        warnings.append(
            f"DSH profile '{dsh_config.profile}' has no custom model patch and DEEPSEEK_API_KEY is unset{hint}."
        )
    return warnings


def _prepare_only(
    output_root: Path,
    task_specs: list[BenchmarkTaskSpec],
    web_port: int,
    *,
    ops_mcp_port: int = DEFAULT_OPS_MCP_PORT,
    calc_mcp_port: int = DEFAULT_CALC_MCP_PORT,
) -> Path:
    run_id = "prepared_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest_out: list[dict[str, Any]] = []
    web_base = f"http://127.0.0.1:{web_port}"
    for spec in task_specs:
        ws_dir = run_dir / spec.task_id / "workspace"
        prepare_task_workspace(spec.task_id, ws_dir, write_truth_file=True)
        manifest_out.append(
            {
                "task_id": spec.task_id,
                "title": spec.title,
                "profile": spec.profile,
                "ptc_mode": spec.ptc_mode,
                "baseline_mode": spec.baseline_mode,
                "workspace_dir": str(ws_dir),
                "prompt_local_search": spec.render_prompt(
                    workspace_dir=str(ws_dir), web_base_url=web_base, search_mode="local"
                ),
                "prompt_live_search": spec.render_prompt(
                    workspace_dir=str(ws_dir), web_base_url=web_base, search_mode="live"
                ),
            }
        )

    eff_ops_port = ops_mcp_port if ops_mcp_port > 0 else DEFAULT_OPS_MCP_PORT
    eff_calc_port = calc_mcp_port if calc_mcp_port > 0 else DEFAULT_CALC_MCP_PORT
    mcp_snippet = build_mcp_config_snippet(ops_port=eff_ops_port, calc_port=eff_calc_port)
    override_snippet = build_benchmark_config_override(ops_port=eff_ops_port, calc_port=eff_calc_port)
    (run_dir / "mcp_servers_snippet.yaml").write_text(
        yaml.safe_dump(mcp_snippet, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (run_dir / "benchmark_config_override.yaml").write_text(
        yaml.safe_dump(override_snippet, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    (run_dir / "prepared_manifest.json").write_text(
        json.dumps(manifest_out, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[ptc-mini] Prepared {len(task_specs)} task workspaces under: {run_dir}")
    print(f"[ptc-mini] MCP + memory-off override written to: {run_dir / 'benchmark_config_override.yaml'}")
    print("\n--- Zero-intrusion config override (Streamable HTTP MCP + Memory OFF) ---")
    print(yaml.safe_dump(override_snippet, sort_keys=False, allow_unicode=True))
    return run_dir


def _verify_existing(run_dir: Path, data_dir: Path, dsh_home: Path | None = None) -> None:
    meta_path = run_dir / "run_index.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"run_index.json not found in {run_dir}")
    index = json.loads(meta_path.read_text(encoding="utf-8"))
    resolved_dsh_home = resolve_dsh_home(dsh_home)
    updated_records: list[dict[str, Any]] = []
    for entry in index.get("entries", []):
        tid = entry["task_id"]
        ws_dir = Path(entry["workspace_dir"])
        session_id = entry["session_id"]
        mode = entry["mode"]
        entry_backend = str(entry.get("backend") or "gateway")
        ver = verify_task(tid, ws_dir, entry.get("final_text", ""))
        if entry_backend == "dsh":
            dsh_events_path = Path(entry["ws_events_path"]) if entry.get("ws_events_path") else None
            dsh_session_path = Path(entry["dsh_session_path"]) if entry.get("dsh_session_path") else None
            if dsh_session_path is None or not dsh_session_path.is_file():
                dsh_session_path = find_dsh_session_file(
                    resolved_dsh_home,
                    session_id=session_id,
                    workspace_dir=ws_dir,
                )
            hist = analyze_dsh_session(
                session_id=session_id,
                mode=mode,
                dsh_events_jsonl_path=dsh_events_path if dsh_events_path and dsh_events_path.is_file() else None,
                dsh_session_file=dsh_session_path if dsh_session_path and dsh_session_path.is_file() else None,
            )
        else:
            ws_events_path = Path(entry["ws_events_path"]) if entry.get("ws_events_path") else None
            sess_dir = find_session_dir(data_dir, session_id)
            hist = analyze_session(
                session_id=session_id,
                mode=mode,
                ws_events_jsonl_path=ws_events_path,
                session_dir=sess_dir,
            )
        updated_records.append(
            {
                **entry,
                "verification": ver.to_dict(),
                "history": hist.to_dict(),
            }
        )

    json_path, md_path = write_report_bundle(
        run_dir,
        updated_records,
        metadata={
            "reverified_from": str(run_dir),
            "data_dir": str(data_dir),
        },
    )
    print(f"[ptc-mini] Re-verification complete.\n  JSON: {json_path}\n  Report: {md_path}")


async def _execute_benchmark(
    *,
    output_root: Path,
    task_specs: list[BenchmarkTaskSpec],
    variants: list[Literal["ptc", "baseline"]],
    order: Literal["alternating", "fixed"],
    runs_per_variant: int,
    gateway_url: str,
    data_dir: Path,
    web_port: int,
    ops_mcp_port: int,
    calc_mcp_port: int,
    mcp_max_concurrency: int,
    sync_mcp_config: bool,
    search_mode: Literal["local", "live"],
    auth_session: str | None,
    timeout_seconds_override: int | None = None,
    backend: Literal["gateway", "dsh"] = "gateway",
    dsh_config: DshRunConfig | None = None,
    web_research_env: Mapping[str, str] | None = None,
) -> Path:
    run_id = "run_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    index_entries: list[dict[str, Any]] = []
    mcp_runtime_meta: dict[str, Any] = {}
    eff_dsh_cfg = dsh_config or DshRunConfig()
    resolved_dsh_home = resolve_dsh_home(eff_dsh_cfg.dsh_home)
    effective_web_research_env = dict(web_research_env or eff_dsh_cfg.extra_env)
    web_research_meta: dict[str, Any] = {
        "requested": effective_web_research_env,
        "source": "dsh_subprocess" if backend == "dsh" else "external_gateway_startup_required",
    }
    if backend == "gateway":
        web_research_meta["gateway_parent_process"] = {
            key: os.environ.get(key) for key in effective_web_research_env
        }

    with (
        LocalBenchmarkWebServer(host="127.0.0.1", port=web_port) as web_srv,
        LocalBenchmarkMcpServerPair(
            host="127.0.0.1",
            ops_port=ops_mcp_port,
            calc_port=calc_mcp_port,
            max_concurrency=mcp_max_concurrency,
        ) as mcp_pair,
    ):
        print(f"[ptc-mini] Backend: {backend}")
        print(f"[ptc-mini] Local web/Bocha mock server listening at {web_srv.base_url}")
        print(
            f"[ptc-mini] Local HTTP MCP ptc_bench_ops listening at {mcp_pair.ops.mcp_url} "
            f"(max_concurrency={mcp_pair.ops.max_concurrency})"
        )
        print(
            f"[ptc-mini] Local HTTP MCP ptc_bench_calc listening at {mcp_pair.calc.mcp_url} "
            f"(max_concurrency={mcp_pair.calc.max_concurrency})"
        )

        if backend == "gateway":
            if sync_mcp_config:
                cfg_path = data_dir / "config" / "config.yaml"
                bak = sync_mcp_servers_in_config_file(
                    cfg_path,
                    ops_url=mcp_pair.ops.mcp_url,
                    calc_url=mcp_pair.calc.mcp_url,
                )
                print(f"[ptc-mini] Synced streamable-http MCP endpoints into {cfg_path} (backup saved at {bak})")

            for warn in _preflight_warnings(
                data_dir=data_dir,
                search_mode=search_mode,
                bocha_url=web_srv.bocha_search_url,
                ops_mcp_url=mcp_pair.ops.mcp_url,
                calc_mcp_url=mcp_pair.calc.mcp_url,
            ):
                print(f"[ptc-mini][PREFLIGHT WARN] {warn}")
        else:
            for warn in _preflight_dsh_warnings(dsh_config=eff_dsh_cfg):
                print(f"[ptc-mini][PREFLIGHT WARN] {warn}")

        mcp_url_by_name = {
            "ptc_bench_ops": mcp_pair.ops.mcp_url,
            "ptc_bench_calc": mcp_pair.calc.mcp_url,
        }

        for task_idx, spec in enumerate(task_specs):
            ordered_variants = _order_variants_for_task(task_idx, variants, order)
            for variant in ordered_variants:
                if backend == "dsh":
                    mode = f"dsh.{eff_dsh_cfg.profile}.{'ptc' if variant == 'ptc' else 'native'}"
                else:
                    mode = spec.ptc_mode if variant == "ptc" else spec.baseline_mode
                for run_idx in range(1, runs_per_variant + 1):
                    case_dir = run_dir / f"{spec.task_id}_{variant}_r{run_idx}"
                    ws_dir = case_dir / "workspace"
                    prepare_task_workspace(spec.task_id, ws_dir, write_truth_file=False)

                    session_id = f"ptcmini_{spec.task_id.lower()}_{variant}_r{run_idx}_{datetime.now().strftime('%H%M%S')}"
                    prompt = spec.render_prompt(
                        workspace_dir=str(ws_dir.resolve()),
                        web_base_url=web_srv.base_url,
                        search_mode=search_mode,
                    )
                    (case_dir / "prompt.txt").write_text(prompt, encoding="utf-8")

                    eff_timeout = (
                        int(timeout_seconds_override)
                        if timeout_seconds_override is not None and int(timeout_seconds_override) > 0
                        else spec.timeout_seconds
                    )
                    print(
                        f"[ptc-mini] Running {spec.task_id} ({variant} -> {mode}, "
                        f"run {run_idx}/{runs_per_variant}, timeout={eff_timeout}s)..."
                    )
                    dsh_session_archived: Path | None = None
                    if backend == "dsh":
                        turn_start_epoch = time.time()
                        case_mcps = [
                            {"name": name, "transport": "streamable-http", "url": mcp_url_by_name[name]}
                            for name in spec.required_mcps
                            if name in mcp_url_by_name
                        ]
                        env_overrides: dict[str, str] = {}
                        if search_mode == "local":
                            env_overrides["BOCHA_API_URL"] = web_srv.bocha_search_url
                        try:
                            turn = await send_dsh_headless_turn(
                                session_id=session_id,
                                mode=mode,
                                ptc_enabled=(variant == "ptc"),
                                content=prompt,
                                workspace_dir=ws_dir,
                                required_skills=spec.required_skills,
                                mcp_servers=case_mcps,
                                local_search_url=web_srv.bocha_search_url if search_mode == "local" else None,
                                timeout_seconds=eff_timeout,
                                events_output_path=case_dir / "dsh_events.jsonl",
                                stdout_output_path=case_dir / "dsh_stdout.log",
                                stderr_output_path=case_dir / "dsh_stderr.log",
                                dsh_config=eff_dsh_cfg,
                                env_overrides=env_overrides,
                            )
                        except Exception as exc:  # noqa: BLE001 - isolate single-case CLI failure
                            turn = GatewayTurnResult(
                                session_id=session_id,
                                request_id="dsh-error",
                                mode=mode,
                                accepted=False,
                                completed=False,
                                timed_out=False,
                                elapsed_seconds=0.0,
                                error_message=f"DSH execution exception: {exc}",
                            )
                        session_id = turn.session_id
                        (case_dir / "final_response.txt").write_text(turn.final_text, encoding="utf-8")
                        ver = verify_task(spec.task_id, ws_dir, turn.final_text)
                        persisted = find_dsh_session_file(
                            resolved_dsh_home,
                            session_id=session_id,
                            workspace_dir=ws_dir,
                            min_mtime=turn_start_epoch - 1.0,
                        )
                        dsh_session_archived = archive_dsh_session_file(persisted, case_dir)
                        dsh_ev_path = case_dir / "dsh_events.jsonl"
                        hist = analyze_dsh_session(
                            session_id=session_id,
                            mode=mode,
                            dsh_events_jsonl_path=dsh_ev_path if dsh_ev_path.is_file() else None,
                            dsh_session_file=dsh_session_archived or persisted,
                        )
                        if hist.session_id and hist.session_id != session_id:
                            session_id = hist.session_id
                    else:
                        try:
                            turn = await send_chat_turn(
                                gateway_ws_url=gateway_url,
                                session_id=session_id,
                                mode=mode,
                                content=prompt,
                                workspace_dir=ws_dir,
                                required_skills=spec.required_skills,
                                required_mcps=spec.required_mcps,
                                timeout_seconds=eff_timeout,
                                ws_events_output_path=case_dir / "ws_events.jsonl",
                                auth_session=auth_session,
                            )
                        except Exception as exc:  # noqa: BLE001 - isolate single-case transport failure
                            turn = GatewayTurnResult(
                                session_id=session_id,
                                request_id="error",
                                mode=mode,
                                accepted=False,
                                completed=False,
                                timed_out=False,
                                elapsed_seconds=0.0,
                                error_message=f"Transport/execution exception: {exc}",
                            )
                        (case_dir / "final_response.txt").write_text(turn.final_text, encoding="utf-8")

                        if turn.completed:
                            # Brief settle grace so AgentServer finishes flushing history.jsonl
                            await asyncio.sleep(0.25)

                        ver = verify_task(spec.task_id, ws_dir, turn.final_text)
                        sess_dir = find_session_dir(data_dir, session_id)
                        ws_ev_path = case_dir / "ws_events.jsonl"
                        hist = analyze_session(
                            session_id=session_id,
                            mode=mode,
                            ws_events_jsonl_path=ws_ev_path if ws_ev_path.is_file() else None,
                            session_dir=sess_dir,
                        )

                    base_entry = {
                        "backend": backend,
                        "task_id": spec.task_id,
                        "title": spec.title,
                        "profile": spec.profile,
                        "variant": variant,
                        "mode": mode,
                        "run_index": run_idx,
                        "session_id": session_id,
                        "workspace_dir": str(ws_dir),
                        "ws_events_path": turn.ws_events_path,
                        "dsh_session_path": str(dsh_session_archived) if dsh_session_archived else "",
                        "elapsed_seconds": turn.elapsed_seconds,
                        "accepted": turn.accepted,
                        "completed": turn.completed,
                        "timed_out": turn.timed_out,
                        "error_message": turn.error_message,
                        "final_text": turn.final_text[:2000],
                    }
                    index_entries.append(base_entry)
                    records.append(
                        {
                            **base_entry,
                            "verification": ver.to_dict(),
                            "history": hist.to_dict(),
                        }
                    )
                    mcp_runtime_meta = {
                        "transport": "streamable-http",
                        "max_concurrency": mcp_max_concurrency,
                        "ops_url": mcp_pair.ops.mcp_url,
                        "ops_total_tool_calls": mcp_pair.ops.stats.total_tool_calls,
                        "ops_peak_concurrency": mcp_pair.ops.stats.peak_concurrency,
                        "calc_url": mcp_pair.calc.mcp_url,
                        "calc_total_tool_calls": mcp_pair.calc.stats.total_tool_calls,
                        "calc_peak_concurrency": mcp_pair.calc.stats.peak_concurrency,
                    }
                    run_metadata = {
                        "backend": backend,
                        "gateway_url": gateway_url if backend == "gateway" else "",
                        "dsh_profile": eff_dsh_cfg.profile if backend == "dsh" else "",
                        "dsh_home": str(resolved_dsh_home) if backend == "dsh" else "",
                        "search_mode": search_mode,
                        "order": order,
                        "runs_per_variant": runs_per_variant,
                        "data_dir": str(data_dir),
                        "web_research": web_research_meta,
                        "mcp_servers": mcp_runtime_meta,
                    }
                    # Incremental checkpoint so completed cases survive mid-run crashes
                    (run_dir / "run_index.json").write_text(
                        json.dumps({"entries": index_entries}, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    write_report_bundle(
                        run_dir,
                        records,
                        metadata=run_metadata,
                    )
                    verdict = "STRICT_PASS" if ver.strict_pass else ("CORE_PASS" if ver.core_pass else "FAIL")
                    print(
                        f"  -> {verdict} ({ver.points}/100, "
                        f"elapsed={turn.elapsed_seconds:.1f}s, "
                        f"input_tokens={hist.input_tokens_total}, "
                        f"rounds={hist.llm_round_trips}, "
                        f"ptc_subcalls={hist.ptc_inner_subcall_count})"
                    )

        print(
            f"[ptc-mini] MCP HTTP stats: "
            f"ptc_bench_ops(tool_calls={mcp_pair.ops.stats.total_tool_calls}, peak={mcp_pair.ops.stats.peak_concurrency}/{mcp_pair.ops.max_concurrency}), "
            f"ptc_bench_calc(tool_calls={mcp_pair.calc.stats.total_tool_calls}, peak={mcp_pair.calc.stats.peak_concurrency}/{mcp_pair.calc.max_concurrency})"
        )

    (run_dir / "run_index.json").write_text(
        json.dumps({"entries": index_entries}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    json_path, md_path = write_report_bundle(
        run_dir,
        records,
        metadata={
            "backend": backend,
            "gateway_url": gateway_url if backend == "gateway" else "",
            "dsh_profile": eff_dsh_cfg.profile if backend == "dsh" else "",
            "dsh_home": str(resolved_dsh_home) if backend == "dsh" else "",
            "search_mode": search_mode,
            "order": order,
            "runs_per_variant": runs_per_variant,
            "data_dir": str(data_dir),
            "web_research": web_research_meta,
            "mcp_servers": mcp_runtime_meta,
        },
    )
    print(f"\n[ptc-mini] Benchmark finished.\n  Summary JSON: {json_path}\n  Markdown Report: {md_path}")
    return run_dir


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="JiuwenSwarm / DSH PTC Mini Benchmark Runner (T1-T5)")
    parser.add_argument(
        "--backend",
        choices=["gateway", "dsh"],
        default="gateway",
        help="Execution backend: 'gateway' (JiuwenSwarm WebSocket, default) or 'dsh' (dsh headless CLI)",
    )
    parser.add_argument("--tasks", nargs="+", choices=["T1", "T2", "T3", "T4", "T5"], help="Subset of tasks to run")
    parser.add_argument(
        "--variants",
        nargs="+",
        choices=["ptc", "baseline"],
        default=["ptc", "baseline"],
        help="Modes to run: ptc (ON) and/or baseline (OFF)",
    )
    parser.add_argument(
        "--order",
        choices=["alternating", "fixed"],
        default="alternating",
        help="Variant execution order per task (alternating reduces cold-start/cache bias)",
    )
    parser.add_argument("--runs", type=int, default=1, help="Repeats per task per variant (default: 1)")
    parser.add_argument("--gateway-url", default="ws://127.0.0.1:19000/ws", help="agent-gateway WebSocket URL")
    parser.add_argument("--web-port", type=int, default=18765, help="Local 127.0.0.1 HTTP/Bocha server port")
    parser.add_argument(
        "--ops-mcp-port",
        type=int,
        default=DEFAULT_OPS_MCP_PORT,
        help=f"Local 127.0.0.1 streamable-http port for ptc_bench_ops (default: {DEFAULT_OPS_MCP_PORT}; 0 for random)",
    )
    parser.add_argument(
        "--calc-mcp-port",
        type=int,
        default=DEFAULT_CALC_MCP_PORT,
        help=f"Local 127.0.0.1 streamable-http port for ptc_bench_calc (default: {DEFAULT_CALC_MCP_PORT}; 0 for random)",
    )
    parser.add_argument(
        "--mcp-max-concurrency",
        type=int,
        default=DEFAULT_MCP_MAX_CONCURRENCY,
        help=f"Server-side asyncio.Semaphore concurrency limit per local HTTP MCP server (default: {DEFAULT_MCP_MAX_CONCURRENCY})",
    )
    parser.add_argument(
        "--sync-mcp-config",
        action="store_true",
        help="Automatically sync the bound streamable-http MCP URLs into <data_dir>/config/config.yaml before running (writes .bak backup)",
    )
    parser.add_argument(
        "--search-mode",
        choices=["local", "live"],
        default="local",
        help="local: Bocha points to local 127.0.0.1 server; live: use live Bocha + local 127.0.0.1 HTML pages",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Override JIUWENSWARM_DATA_DIR for history.jsonl lookup")
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=None,
        help="Optional per-turn Gateway timeout override in seconds (default: use task manifest timeout_seconds, currently 600s)",
    )
    parser.add_argument(
        "--web-research-max-fetches",
        type=int,
        default=DEFAULT_WEB_RESEARCH_MAX_FETCHES,
        help=f"WEB_RESEARCH_MAX_FETCHES for DSH subprocesses and the required Gateway startup environment (default: {DEFAULT_WEB_RESEARCH_MAX_FETCHES})",
    )
    parser.add_argument(
        "--web-research-timeout-seconds",
        type=int,
        default=DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS,
        help=f"WEB_RESEARCH_TIMEOUT_SECONDS for DSH subprocesses and the required Gateway startup environment (default: {DEFAULT_WEB_RESEARCH_TIMEOUT_SECONDS})",
    )
    parser.add_argument("--output-root", type=Path, default=BENCHMARK_ROOT / "runs", help="Directory for run artifacts")
    parser.add_argument("--auth-session", default=None, help="Optional X-Auth-Session header for authenticated gateway")
    parser.add_argument("--prepare-only", action="store_true", help="Only generate workspaces & config override snippet")
    parser.add_argument("--verify-existing", type=Path, default=None, help="Re-run verifiers & history analyzer on an existing run dir")
    parser.add_argument(
        "--disable-memory-in-config",
        type=Path,
        default=None,
        help="Safely disable memory switches in the specified config.yaml (writes .bak backup first)",
    )
    parser.add_argument(
        "--sync-mcp-in-config",
        type=Path,
        default=None,
        help="Safely upsert streamable-http ptc_bench_ops/ptc_bench_calc entries into the specified config.yaml (writes .bak backup first)",
    )
    parser.add_argument("--dsh-bin", default=None, help="Path to dsh executable (default: resolve from PATH or ~/.dsh/bin)")
    parser.add_argument("--dsh-home", type=Path, default=None, help="Override DSH_HOME directory (default: ~/.dsh)")
    parser.add_argument(
        "--dsh-profile",
        default=DEFAULT_DSH_PROFILE,
        help=f"DSH profile to boot under --backend dsh (default: {DEFAULT_DSH_PROFILE})",
    )
    parser.add_argument(
        "--dsh-permission-mode",
        default=DEFAULT_DSH_PERMISSION_MODE,
        help=f"DSH --permission-mode preset (default: {DEFAULT_DSH_PERMISSION_MODE})",
    )
    parser.add_argument(
        "--dsh-approval-policy",
        default=DEFAULT_DSH_APPROVAL_POLICY,
        help=f"DSH --approval-policy value (default: {DEFAULT_DSH_APPROVAL_POLICY})",
    )
    parser.add_argument(
        "--dsh-patch",
        action="append",
        default=[],
        help="Extra Cordis --patch YAML file to pass to dsh headless (repeatable)",
    )
    parser.add_argument(
        "--dsh-model-from-profile",
        default=None,
        help="Optionally borrow llm-pi-ai / agent-default-model patch entries from another DSH profile (e.g. 'desktop')",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    data_dir = args.data_dir or resolve_default_data_dir()
    try:
        web_research_env = build_web_research_env(
            max_fetches=args.web_research_max_fetches,
            timeout_seconds=args.web_research_timeout_seconds,
        )
    except ValueError as exc:
        parser.error(str(exc))

    if args.disable_memory_in_config is not None:
        bak = disable_memory_in_config_file(args.disable_memory_in_config)
        print(f"[ptc-mini] Disabled memory in {args.disable_memory_in_config} (backup saved at {bak})")
        return 0

    if args.sync_mcp_in_config is not None:
        eff_ops_port = args.ops_mcp_port if args.ops_mcp_port > 0 else DEFAULT_OPS_MCP_PORT
        eff_calc_port = args.calc_mcp_port if args.calc_mcp_port > 0 else DEFAULT_CALC_MCP_PORT
        bak = sync_mcp_servers_in_config_file(
            args.sync_mcp_in_config,
            ops_port=eff_ops_port,
            calc_port=eff_calc_port,
        )
        print(
            f"[ptc-mini] Synced streamable-http MCP servers (ops=:{eff_ops_port}, calc=:{eff_calc_port}) "
            f"in {args.sync_mcp_in_config} (backup saved at {bak})"
        )
        return 0

    if args.verify_existing is not None:
        _verify_existing(args.verify_existing, data_dir, dsh_home=args.dsh_home)
        return 0

    task_specs = _selected_tasks(args.tasks)
    if args.prepare_only:
        _prepare_only(
            args.output_root,
            task_specs,
            args.web_port,
            ops_mcp_port=args.ops_mcp_port,
            calc_mcp_port=args.calc_mcp_port,
        )
        return 0

    dsh_cfg = DshRunConfig(
        dsh_bin=args.dsh_bin,
        dsh_home=args.dsh_home,
        profile=args.dsh_profile,
        permission_mode=args.dsh_permission_mode,
        approval_policy=args.dsh_approval_policy,
        extra_patches=tuple(args.dsh_patch or ()),
        model_from_profile=args.dsh_model_from_profile,
        extra_env=web_research_env,
    )

    if args.backend == "gateway":
        current_env = {key: os.environ.get(key) for key in web_research_env}
        if current_env != web_research_env:
            print(
                "[ptc-mini] Gateway backend uses an external process. Start AgentServer/Gateway "
                "with these variables before running the benchmark: "
                + " ".join(f"$env:{key}=\"{value}\"" for key, value in web_research_env.items())
            )
    else:
        print(f"[ptc-mini] DSH subprocess web-research environment: {web_research_env}")

    asyncio.run(
        _execute_benchmark(
            output_root=args.output_root,
            task_specs=task_specs,
            variants=args.variants,
            order=args.order,
            runs_per_variant=max(1, int(args.runs)),
            gateway_url=args.gateway_url or "ws://127.0.0.1:19000/ws",
            data_dir=data_dir,
            web_port=args.web_port,
            ops_mcp_port=args.ops_mcp_port,
            calc_mcp_port=args.calc_mcp_port,
            mcp_max_concurrency=max(1, int(args.mcp_max_concurrency)),
            sync_mcp_config=bool(args.sync_mcp_config),
            search_mode=args.search_mode,
            auth_session=args.auth_session,
            timeout_seconds_override=args.timeout_seconds,
            backend=args.backend,
            dsh_config=dsh_cfg,
            web_research_env=web_research_env,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
