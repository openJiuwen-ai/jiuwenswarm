# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Discover only the local default launch and measure it from a separate process."""

import os
import platform
import shutil
import stat
import sys
import tempfile
import time
from collections import Counter
from importlib import metadata, util
from pathlib import Path
from typing import Callable

import psutil
import yaml

from jiuwenswarm.common import paths
from jiuwenswarm.common.process_identity import read_process_identity
from jiuwenswarm.server.supervisor.identity import deployment_scope

from jwdiag.roles import role_from_argv

OS_ERRORS = (psutil.Error, OSError, NotImplementedError)


def read_yaml(path: Path) -> tuple[str, dict]:
    """Read small local configuration files without initializing the application."""
    try:
        if path.stat().st_size > 2_000_000:
            return "too_large", {}
        config = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return "missing", {}
    except (ValueError, yaml.YAMLError, RecursionError):
        return "invalid", {}
    except OSError:
        return "unreadable", {}
    return ("present", config) if isinstance(config, dict) else ("invalid", {})


def mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def core_directory() -> Path:
    override = os.environ.get("JW_DIAGNOSE_CORE_DIR")
    if override:
        return Path(override)
    root = paths.get_user_workspace_dir()
    _, config = read_yaml(root / "config/logging.yaml")
    custom = mapping(config.get("logging")).get("log_path")
    if isinstance(custom, str) and custom and "\x00" not in custom:
        candidate = root / custom
        # Offline configurations cannot redirect the reader outside the selected deployment.
        try:
            if candidate.resolve().is_relative_to(root.resolve()) and candidate.resolve() != root.resolve():
                return candidate
        except (OSError, RuntimeError):
            pass
    return paths.get_worker_logs_dir()


def log_sources() -> dict[str, Path]:
    legacy_logs = paths.get_default_logs_dir()
    legacy_agent = legacy_logs / "agent"
    worker_logs = paths.get_worker_logs_dir()
    core = core_directory()
    return {
        "core": core,
        **({"core_worker": worker_logs} if core != worker_logs else {}),
        "legacy_core": legacy_logs / "core",
        "core_run": legacy_logs / "run",
        "server": paths.get_server_logs_dir(),
        "gateway": paths.get_gateway_log_dir(),
        "channel": paths.get_channel_logs_dir(),
        "launcher": paths.get_launcher_logs_dir(),
        "worker": Path(os.path.abspath(paths.get_worker_output_logs_dir())),
        "async": paths.get_async_dump_dir(),
        "agent": legacy_agent,
        "legacy_worker": legacy_logs / "worker-logs",
        "legacy_worker_run": paths.get_run_dir() / "worker-logs",
        "fault": legacy_agent / "runtime_diagnostics",
        "supervisor": legacy_logs / "runtime_diagnostics",
        "agent_async": legacy_agent / "async_dump",
    }


def log_files() -> list[tuple[str, Path, os.stat_result]]:
    """Collect bounded, per-source inventories including rotated files."""
    records = []
    seen: set[Path] = set()
    roots = log_sources()
    worker_dir = roots["worker"]
    core_buckets = {"core", "core_worker", "legacy_core"}
    shared_worker_dir = any(roots[key] == worker_dir for key in core_buckets & roots.keys())
    for bucket, root in roots.items():
        candidates = []
        patterns = ["*", "*/*"] if bucket in {"core", "legacy_core"} else ["*"]
        for pattern in patterns:
            for path in root.glob(pattern):
                try:
                    if path in seen or path.is_symlink() or path.parent.is_symlink() or not path.is_file():
                        continue
                    if ".log" not in path.name and path.suffix not in {".txt", ".jsonl"}:
                        continue
                    if path.suffix in {".gz", ".zip", ".tmp"}:
                        continue
                    worker_output = (
                        path.name.startswith(("runtime-worker-", "supervisor-"))
                        or (path.name.startswith("worker-") and path.name.endswith(".fault.log"))
                        or path.name == "latest-worker-error.log"
                    )
                    if bucket in core_buckets and worker_output and path.parent == worker_dir:
                        continue
                    if bucket == "worker" and shared_worker_dir and not worker_output:
                        continue
                    candidates.append((bucket, path, path.stat()))
                except OSError:
                    continue
        newest = sorted(candidates, key=lambda item: item[2].st_mtime, reverse=True)[:24]
        records.extend(newest)
        seen.update(path for _, path, _ in newest)
    return records


def version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def capabilities() -> dict:
    config = paths.get_user_workspace_dir() / "config"
    status, cfg = read_yaml(config / "config.yaml")
    core_status, core = read_yaml(config / "logging.yaml")
    if core_status == "present" and not isinstance(core.get("logging"), dict):
        core_status = "invalid"
    level = mapping(core.get("logging")).get("level")
    output = mapping(core.get("logging")).get("output")
    levels = {"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL", "NOTSET"}
    session = mapping(cfg.get("trajectory_ui"))
    files = log_files()
    roots = log_sources()
    root = paths.get_user_workspace_dir()
    return {
        "collector": {
            "platform": platform.system(), "python": platform.python_version(), "executable": sys.executable,
            "packages": {name: version(name) for name in ("workswarm", "openjiuwen", "agent-gateway", "psutil")},
            "modules": {name: spec_origin(name) for name in ("jiuwenswarm", "openjiuwen", "agent_gateway")},
        },
        "data_dir": str(root),
        "free_bytes": {"data": space(root), "logs": space(paths.get_logs_dir()),
                       "temp": space(Path(tempfile.gettempdir()))},
        "config": status,
        "logging": {key: str(value).upper() for key, value in mapping(cfg.get("logging")).items()
                    if key in ("level", "gateway", "agent_server", "channel", "full", "console_level")
                    and str(value).upper() in levels},
        "core_config": core_status,
        "core_level": str(level).upper() if str(level).upper() in levels else None,
        "core_output": [v for v in ("file", "console") if isinstance(output, list) and v in output],
        "core_custom_path": bool(mapping(core.get("logging")).get("log_path")),
        "core_path_resolved": roots["core"] != paths.get_worker_logs_dir() and roots["core"].is_dir(),
        "core_dir_override": bool(os.environ.get("JW_DIAGNOSE_CORE_DIR")),
        "runtime_trace_configured": mapping(cfg.get("runtime_observability")).get("enabled") is True,
        "session_trace_configured": any(str(session.get(key)).lower() in {"true", "yes", "1", "on"}
                                        for key in ("enabled", "diagnosis_enabled")),
        "tools": {name: bool(shutil.which(name)) for name in ("py-spy", "memray")},
        "modules_available": {name: util.find_spec(name) is not None
                              for name in ("tracemalloc", "faulthandler", "objgraph", "memray")},
        "logs": [{"source": key, "file": str(path.relative_to(roots[key])),
                  "bytes": stat.st_size, "modified": stat.st_mtime} for key, path, stat in files],
    }


def spec_origin(name: str) -> str | None:
    spec = util.find_spec(name)
    return spec.origin if spec else None


def worker_matches(argv: list[str]) -> bool:
    """A detached Worker can own a long-path fallback socket outside the data root."""
    if "--socket" not in argv or argv[-1] == "--socket":
        return False
    path = Path(argv[argv.index("--socket") + 1])
    override = os.environ.get("JIUWENSWARM_RUNTIME_SOCKET")
    if override:
        return path == Path(override)
    if path.parent.resolve() == paths.get_run_dir().resolve():
        return path.name.startswith("runtime-") and path.suffix in {".sock", ".pipe"}
    return (os.name != "nt" and path.parent.name == f"jiuwenswarm-runtime-{os.getuid()}"
            and path.suffix == ".sock" and path.stem.split("-")[:2] == ["runtime", deployment_scope()[:16]])


def worker_endpoint(argv: list[str]) -> dict:
    """Inspect endpoint metadata without connecting, creating directories or revealing paths."""
    path = Path(argv[argv.index("--socket") + 1])
    override = os.environ.get("JIUWENSWARM_RUNTIME_SOCKET", "").strip()
    scope = "unverified"
    if override:
        scope = "override" if path == Path(override) else "unverified"
    elif path.stem.split("-")[:2] == ["runtime", deployment_scope()[:16]]:
        scope = "current"
    elif path.stem == "runtime-worker":
        scope = "legacy"
    state = "unknown"
    if os.name == "posix" and path.suffix == ".sock":
        try:
            state = "socket" if stat.S_ISSOCK(path.lstat().st_mode) else "not_socket"
        except FileNotFoundError:
            state = "missing"
        except OSError:
            pass
    return {"scope": scope, "state": state}


def preferred_worker(processes: list[dict]) -> str | None:
    """Suggest one candidate only with deployment evidence and no competing endpoint claims."""
    candidates = []
    for row in processes:
        endpoint = row.get("endpoint", {})
        if row["role"] != "worker" or endpoint.get("scope") not in {"current", "override"}:
            continue
        if endpoint["state"] == "socket" or (os.name == "nt" and endpoint.get("agentserver_parent")):
            candidates.append(row["identity"])
    return candidates[0] if len(candidates) == 1 else None


def discover(excluded: set[int] | None = None) -> list[dict]:
    """Match current services and all their Worker descendants, optionally skipping unrelated PIDs."""
    roles = {}
    endpoints = {}
    parents = {}
    for proc in psutil.process_iter():
        if excluded and proc.pid in excluded:
            continue
        try:
            with proc.oneshot():
                parents[proc.pid] = optional(proc.ppid)
                name = proc.name().lower()
        except OS_ERRORS:
            continue
        if "python" not in name and "jiuwenswarm" not in name:
            continue
        try:
            argv = proc.cmdline()
            role = role_from_argv(argv)
            if not role:
                continue
            if role == "worker":
                if not worker_matches(argv):
                    continue
                endpoints[proc.pid] = worker_endpoint(argv)
            elif role != "launcher" and Path(proc.cwd()).resolve() != paths.get_user_workspace_dir().resolve():
                continue
            roles[proc.pid] = role
        except OS_ERRORS:
            continue
    for pid, role in list(roles.items()):
        if role == "launcher" and not any(
            parents.get(child) == pid and roles[child] in {"app", "web"} for child in roles
        ):
            del roles[pid]
    # Attribute optional tools only through the selected Worker's descendants.
    children = {pid for pid, role in roles.items() if role == "worker"}
    while children:
        children = {pid for pid, parent in parents.items() if parent in children and pid not in roles}
        roles.update(dict.fromkeys(children, "worker_child"))
    found = []
    for pid, role in roles.items():
        try:
            proc = psutil.Process(pid)
            birth = read_process_identity(pid, process=proc)
            row = {"pid": pid, "ppid": parents[pid], "role": role, "birth": birth, "identity": f"{pid}@{birth}"}
            if role == "worker":
                row["endpoint"] = dict(endpoints[pid], agentserver_parent=roles.get(parents[pid]) == "agentserver")
            found.append(row)
        except OS_ERRORS:
            continue
    return sorted(found, key=lambda item: item["pid"])


def optional(fn: Callable) -> object:
    try:
        return fn()
    except OS_ERRORS:
        return None


def process_sample(identity: dict, detailed: bool) -> dict | None:
    """Do not join counters across an exited or replaced process."""
    try:
        pid = identity["pid"]
        proc = psutil.Process(pid)
        if read_process_identity(pid, process=proc) != identity["birth"]:
            return None
        with proc.oneshot():
            cpu = proc.cpu_times()
            result = dict(identity, status=proc.status(), rss=proc.memory_info().rss,
                          vms=proc.memory_info().vms, threads=proc.num_threads(),
                          cpu_seconds=cpu.user + cpu.system)
            result["handles"] = optional(proc.num_handles if os.name == "nt" else proc.num_fds)
            switches = optional(proc.num_ctx_switches)
            if switches:
                result["switches"] = sum(switches)
            if hasattr(proc, "io_counters"):
                io = optional(proc.io_counters)
                if io:
                    result.update(read_bytes=io.read_bytes, write_bytes=io.write_bytes)
            if detailed:
                if hasattr(proc, "rlimit") and hasattr(psutil, "RLIMIT_NOFILE"):
                    limits = optional(lambda: proc.rlimit(psutil.RLIMIT_NOFILE))
                    if limits and limits[0] > 0:
                        result["fd_limit"] = limits[0]
                extended = optional(proc.memory_full_info)
                for key in ("uss", "pss"):
                    if hasattr(extended, key):
                        result[key] = getattr(extended, key)
                sockets = optional(proc.net_connections)
                if sockets is not None:
                    result["connections"] = len(sockets)
                    result["states"] = dict(Counter(sock.status for sock in sockets))
                    result["listeners"] = sorted({sock.laddr.port for sock in sockets
                                                  if sock.status == psutil.CONN_LISTEN and sock.laddr})
                    result["local_links"] = [
                        [s.laddr.port, s.raddr.port, s.status] for s in sockets
                        if s.laddr and s.raddr and s.raddr.ip in {"127.0.0.1", "::1"}
                    ][:80]
                threads = optional(proc.threads)
                if threads is not None:
                    cpu_times = {t.id: t.user_time + t.system_time for t in threads}
                    result["thread_cpu_seconds"] = sorted(cpu_times.items(), key=lambda t: -t[1])[:20]
        if proc.is_running():
            return result
    except OS_ERRORS:
        pass
    return None


def space(path: Path) -> int | None:
    while not path.exists() and path != path.parent:
        path = path.parent
    return optional(lambda: shutil.disk_usage(path).free)


def external_load(excluded: set[int]) -> list[dict]:
    """Avoid collecting command lines, memory contents or external paths."""
    rows = []
    for proc in psutil.process_iter(["pid", "create_time", "memory_info", "cpu_times"]):
        if proc.pid in excluded or proc.pid == os.getpid():
            continue
        info = proc.info
        if not all(info.get(k) for k in ("cpu_times", "create_time", "memory_info")):
            continue
        cpu = info["cpu_times"]
        row = {"pid": proc.pid, "birth": info["create_time"], "rss": info["memory_info"].rss,
               "cpu": cpu.user + cpu.system}
        if hasattr(proc, "io_counters"):
            io = optional(proc.io_counters)
            if io and min(io.read_bytes, io.write_bytes) >= 0:
                row["io"] = io.read_bytes + io.write_bytes
        rows.append(row)
    return rows


def competition(before: list[dict], after: list[dict], seconds: float) -> list[dict]:
    prior = {(p["pid"], p["birth"]): p for p in before}
    result = []
    for p in after:
        old = prior.get((p["pid"], p["birth"]))
        entry = {"pid": p["pid"], "birth": p["birth"], "rss": p["rss"]}
        if old and seconds > 0:
            entry["cpu_pct"] = round((p["cpu"] - old["cpu"]) * 100 / seconds, 2)
            if "io" in p and "io" in old:
                entry["io_bytes_per_sec"] = round((p["io"] - old["io"]) / seconds)
        result.append(entry)
    top = {}
    for key in ("cpu_pct", "rss", "io_bytes_per_sec"):
        for row in sorted(result, key=lambda p: -p.get(key, 0))[:3]:
            if row.get(key, 0) > 0:
                top[row["pid"]] = row
    return list(top.values())


def sample(detailed: bool, known: list[dict] | None = None) -> dict:
    """Sample OS counters even if the business loop cannot answer."""
    now = time.time()
    monotonic = time.monotonic()
    procs = []
    identities = discover() if known is None else known
    for identity in identities[:128]:
        row = process_sample(identity, detailed)
        if row:
            procs.append(row)
    vm = psutil.virtual_memory()
    swap = optional(psutil.swap_memory)
    disk = optional(psutil.disk_io_counters)
    net = optional(psutil.net_io_counters)
    cpu = psutil.cpu_times_percent()
    root = paths.get_user_workspace_dir()
    system = {
        "load_average": optional(psutil.getloadavg),
        "cpu_pct": round(max(0, 100 - cpu.idle - getattr(cpu, "iowait", 0)), 2),
        "cpu_user": cpu.user, "cpu_system": cpu.system, "iowait": getattr(cpu, "iowait", None),
        "cpu_per_core": psutil.cpu_percent(percpu=True)[:256],
        "memory_available": vm.available, "memory_total": vm.total, "memory_pct": vm.percent,
        "free_bytes": {"data": space(root), "logs": space(paths.get_logs_dir()),
                       "temp": space(Path(tempfile.gettempdir())), "program": space(Path(sys.executable))},
        "disk": disk._asdict() if disk else None,
        "swap": swap._asdict() if swap else None,
        "network": net._asdict() if net else None,
    }
    return {"timestamp": now, "monotonic": monotonic, "system": system, "processes": procs,
            "not_sampled": len(identities) - len(procs)}
