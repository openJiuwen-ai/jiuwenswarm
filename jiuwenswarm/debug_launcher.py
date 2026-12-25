# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""One-command local debug launcher for JiuWenSwarm.

``jiuwenswarm-start debug`` chains the whole "rebuild everything and run it"
loop that developers otherwise type by hand:

1. ``npm install`` in ``jiuwenswarm/channels/web/frontend``
2. ``npm run build`` to regenerate ``frontend/dist``
3. ``uv sync`` at the repository root, adding ``--extra claude`` /
   ``--extra codex`` for every external CLI agent enabled in ``config.yaml``
4. spawn ``jiuwenswarm-start all`` detached in the background, with stdout and
   stderr redirected to a timestamped ``swarm-<YYYYmmdd-HHMMSS>.log``

``--skip-build`` drops steps 1-2 and reuses the existing ``frontend/dist``,
which is the common case when only Python code changed.

Step 4 records the background PID in a small JSON state file so that
``jiuwenswarm-stop`` can terminate exactly that service later. The service is
spawned into its own process group / session, and stopping signals the whole
group - see ``_stop_process_tree`` for why the leader PID alone is not enough.
The resident Runtime Worker deliberately leaves that group so it survives Front
restarts; ``jiuwenswarm-stop`` shuts it down over IPC afterwards, otherwise the
next start would reattach to a Worker still running the old code.

The background child is ``python -m jiuwenswarm.start_services all`` rather
than a nested ``uv run``: it keeps the service a single direct child, so no
extra ``uv`` process sits between the recorded PID and the launcher that owns
the app/web subprocesses. Inside ``uv run`` the two forms resolve to the same
interpreter anyway.

Debug mode only makes sense from a source checkout - it builds the frontend and
syncs the project dependencies, neither of which exists in a package install.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import platform
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from jiuwenswarm.dotenv_early import parse_dotenv_early

parse_dotenv_early("jiuwenswarm-debug")

from jiuwenswarm.common.logging_yaml import normalize_logging_paths_yaml
from jiuwenswarm.common.paths import get_config_file
from jiuwenswarm.common.process_identity import ProcessIdentity, process_identity_matches, read_process_identity
from jiuwenswarm.common.ptc_config import is_ptc_enabled
from jiuwenswarm.common.python_process import (
    HEADLESS_PROCESS_ENV_VAR,
    resolve_python_command,
)
from jiuwenswarm.instance_manager import is_process_alive, stop_process_by_pid

# Package source root: <repo>/jiuwenswarm in source mode.
PACKAGE_DIR = Path(__file__).resolve().parent

# Repository root, i.e. the directory holding pyproject.toml.
#
# Deliberately NOT ``get_root_dir()``: that returns the *runtime data* root,
# which is ``~/.jiuwenswarm`` as soon as the user workspace has been
# initialized - even when running from a checkout. Debug mode needs the source
# tree instead, because that is where pyproject.toml (for ``uv sync``) and the
# frontend project (for ``npm install`` / ``npm run build``) live.
REPO_ROOT = PACKAGE_DIR.parent

# Frontend project root (contains package.json).
WEB_DEV_DIR = PACKAGE_DIR / "channels" / "web" / "frontend"

# Directory holding the debug log files and the debug state file.
DEBUG_LOG_DIRNAME = "logs"

# State file recording the background service started by ``debug`` mode.
DEBUG_STATE_FILENAME = "debug_service.json"

# Prefix / suffix of the generated log file: swarm-<timestamp>.log
DEBUG_LOG_PREFIX = "swarm"
DEBUG_LOG_SUFFIX = ".log"

# Seconds to wait after spawning before declaring the background service up.
_SPAWN_SETTLE_SECONDS = 2.0

# Default grace period given to the background service on stop.
DEFAULT_STOP_TIMEOUT = 15.0

# Cover the Worker's 30-second cleanup budget plus IPC and process exit observation.
DEFAULT_WORKER_STOP_TIMEOUT = 35.0

# Marker that start_services._print_port_banner puts in its title line. The
# banner is the only place the *resolved* ports appear (they shift when the
# default group is taken), and redirecting the service output to a file would
# otherwise hide it, so debug mode tails the log for it and echoes it back.
BANNER_TITLE_MARKER = "端口信息如下"

# Title fragment used once every service is reachable; until then the banner is
# reprinted with a "starting" title and some rows still marked as pending.
BANNER_READY_MARKER = "服务已启动"

# How long to tail the log for the access-URL banner before giving up. Slightly
# above the 45s worst case that _wait_for_services_ready itself allows.
BANNER_WAIT_SECONDS = 60.0

# Optional-dependency extra that installs the SDK each external CLI agent needs.
# A plain ``uv sync`` is exact: it removes every package outside the selected
# extras, so an SDK installed from the config panel would be wiped on each
# debug start while ``config.yaml`` still enables the agent.
EXTERNAL_CLI_SYNC_EXTRAS: dict[str, str] = {
    "claude": "claude",
    "codex": "codex",
}


@dataclass(frozen=True)
class DebugState:
    """Bookkeeping for the background service started by ``debug`` mode.

    Attributes:
        pid: Process ID of the detached ``jiuwenswarm-start all`` process.
        started_at: Unix timestamp of the spawn.
        log_file: Absolute path of the redirected stdout/stderr log.
        command: Argv of the spawned process, kept for PID-reuse verification.
        cwd: Working directory the process was spawned in.
        process_identity: Verified creation time or tagged kernel start ticks.
    """

    pid: int
    started_at: float
    log_file: str
    command: list[str]
    cwd: str
    process_identity: ProcessIdentity | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of this state."""
        return {
            "pid": self.pid,
            "started_at": self.started_at,
            "process_identity": self.process_identity,
            "log_file": self.log_file,
            "command": list(self.command),
            "cwd": self.cwd,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> DebugState | None:
        """Build a DebugState from a parsed state file, or None if malformed.

        Args:
            data: Parsed JSON object read from the state file.

        Returns:
            The reconstructed state, or None when required fields are missing
            or have the wrong type (a hand-edited or truncated file).
        """
        raw_pid = data.get("pid")
        if not isinstance(raw_pid, int) or raw_pid <= 0:
            return None
        raw_started = data.get("started_at")
        started_at = float(raw_started) if isinstance(raw_started, (int, float)) else 0.0
        raw_command = data.get("command")
        command = [str(item) for item in raw_command] if isinstance(raw_command, list) else []
        return cls(
            pid=raw_pid,
            started_at=started_at,
            log_file=str(data.get("log_file") or ""),
            command=command,
            cwd=str(data.get("cwd") or ""),
            process_identity=data.get("process_identity"),
        )


def get_debug_log_dir() -> Path:
    """Return the directory that holds debug logs and the debug state file."""
    return REPO_ROOT / DEBUG_LOG_DIRNAME


def get_debug_state_path() -> Path:
    """Return the path of the debug service state file."""
    return get_debug_log_dir() / DEBUG_STATE_FILENAME


def build_debug_log_path(now: datetime | None = None) -> Path:
    """Build a timestamped log path, avoiding collisions within one second.

    Args:
        now: Timestamp used to build the suffix, defaults to the current local
            time carrying an explicit timezone.

    Returns:
        Path like ``<root>/logs/swarm-20250805-143000.log``. If that name is
        already taken (two launches in the same second), a ``-2``, ``-3`` ...
        discriminator is appended.
    """
    if now is None:
        # Log file names stay in local wall-clock time (that is what a developer
        # reads); the UTC -> astimezone() round trip only makes the timezone
        # explicit instead of relying on the naive-now default.
        now = datetime.now(UTC).astimezone()
    log_dir = get_debug_log_dir()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    candidate = log_dir / f"{DEBUG_LOG_PREFIX}-{stamp}{DEBUG_LOG_SUFFIX}"
    counter = 2
    while candidate.exists():
        candidate = log_dir / f"{DEBUG_LOG_PREFIX}-{stamp}-{counter}{DEBUG_LOG_SUFFIX}"
        counter += 1
    return candidate


def read_debug_state() -> DebugState | None:
    """Read the debug service state file.

    Returns:
        The recorded state, or None when the file is absent or unreadable.
    """
    state_path = get_debug_state_path()
    if not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    return DebugState.from_dict(data)


def write_debug_state(state: DebugState) -> None:
    """Write the debug service state file atomically.

    Args:
        state: State to persist.
    """
    state_path = get_debug_state_path()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # A fixed temp name collided between concurrent writers, and unlinking the
    # target first left a window where ``status``/``stop`` saw no state at all.
    temp_path = state_path.with_name(f".{state_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp_path.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
        # os.replace overwrites an existing destination on Windows, unlike rename.
        os.replace(temp_path, state_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def clear_debug_state() -> bool:
    """Delete the debug service state file.

    Returns:
        True if a file was removed, False if there was nothing to remove.
    """
    state_path = get_debug_state_path()
    if not state_path.exists():
        return False
    try:
        state_path.unlink()
    except OSError as exc:
        logging.info(f"[debug] WARNING: failed to remove {state_path}: {exc}")
        return False
    return True


def _debug_process_identity(state: DebugState) -> ProcessIdentity | None:
    """Return the verified birth identity, preserving legacy spawn timestamps."""
    import psutil

    expected = getattr(state, "process_identity", None)
    if expected is not None:
        return expected if process_identity_matches(state.pid, expected) else None
    observed = read_process_identity(state.pid)
    if state.started_at <= 0 or isinstance(observed, str):
        raise psutil.AccessDenied(state.pid, msg="legacy debug state has no comparable process identity")
    return observed if abs(observed - state.started_at) <= 10.0 else None


def is_debug_service_alive(state: DebugState) -> bool | None:
    """Check whether the recorded PID is still the process we started.

    A bare liveness check is not enough: the OS recycles PIDs, so a stale state
    file could point at an unrelated process that ``jiuwenswarm-stop`` would
    then kill. New records retain a verified OS birth identity. Legacy records
    require a comparable creation timestamp near the recorded ``started_at``.

    Args:
        state: Recorded debug service state.

    Returns:
        True for a matching live process, False for exit/reuse, None when unknown.
    """
    if not is_process_alive(state.pid):
        return False
    import psutil

    try:
        return _debug_process_identity(state) is not None
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError) as exc:
        logging.warning("[debug] Process identity cannot be verified pid=%s: %s", state.pid, exc)
        return None


def _resolve_npm_command(args: list[str]) -> list[str] | None:
    """Build a platform-appropriate npm command line.

    Args:
        args: npm arguments, e.g. ``["install"]`` or ``["run", "build"]``.

    Returns:
        The full argv to execute, or None when npm is not on PATH.
    """
    if platform.system().lower() == "windows":
        # npm ships as npm.cmd on Windows; go through cmd /c so the shim runs.
        if shutil.which("npm") is None and shutil.which("npm.cmd") is None:
            return None
        return ["cmd", "/c", "npm", *args]

    npm_path = shutil.which("npm")
    if npm_path is None:
        return None
    return [npm_path, *args]


def _run_step(
    label: str,
    cmd: list[str],
    cwd: Path,
    *,
    env: dict[str, str] | None = None,
) -> int:
    """Run one preparation step in the foreground, streaming its output.

    Args:
        label: Human-readable step name used in log lines.
        cmd: Argv to execute.
        cwd: Working directory for the command.

    Returns:
        The command's exit code, or 1 when the executable could not be run.
    """
    logging.info(f"[debug] ==> {label}: {' '.join(cmd)} (cwd={cwd})")
    try:
        run_kwargs: dict[str, object] = {"cwd": str(cwd), "check": False}
        if env is not None:
            run_kwargs["env"] = env
        completed = subprocess.run(cmd, **run_kwargs)
    except OSError as exc:
        logging.info(f"[debug] ERROR: {label} failed to start: {exc}")
        return 1

    if completed.returncode != 0:
        logging.info(f"[debug] ERROR: {label} exited with code {completed.returncode}")
    else:
        logging.info(f"[debug] ✓ {label} done")
    return completed.returncode


def _enabled_external_cli_agents(config: dict[str, Any]) -> set[str]:
    """Collect external CLI agent kinds enabled by any team in the config.

    Args:
        config: Parsed ``config.yaml`` mapping.

    Returns:
        The ``cli_agent`` names listed under ``modes.team.<team>.external_cli_agents``.
    """
    modes = config.get("modes")
    teams = modes.get("team") if isinstance(modes, dict) else None
    if not isinstance(teams, dict):
        return set()

    enabled: set[str] = set()
    for team in teams.values():
        entries = team.get("external_cli_agents") if isinstance(team, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            # Entries are normalized to mappings, but the plain string form is
            # still accepted by the config loader.
            name = entry.get("cli_agent") if isinstance(entry, dict) else entry
            if isinstance(name, str) and name.strip():
                enabled.add(name.strip())
    return enabled


def _resolve_sync_extras() -> list[str]:
    """Return the ``uv sync`` extras required by the configured external CLI agents.

    A missing or unreadable ``config.yaml`` yields no extras so debug mode
    still starts; the agent spawn path rejects members whose SDK is absent.

    Returns:
        Sorted extra names to pass as ``--extra``.
    """
    config_path = get_config_file()
    if not config_path.exists():
        return []
    try:
        with config_path.open("r", encoding="utf-8") as fh:
            config = yaml.safe_load(normalize_logging_paths_yaml(fh.read()))
    except (OSError, yaml.YAMLError) as exc:
        logging.info(f"[debug] WARNING: cannot read {config_path} for external CLI extras: {exc}")
        return []
    if not isinstance(config, dict):
        return []

    agents = _enabled_external_cli_agents(config)
    return sorted({EXTERNAL_CLI_SYNC_EXTRAS[name] for name in agents if name in EXTERNAL_CLI_SYNC_EXTRAS})


def build_uv_sync_command(uv_path: str, extras: list[str]) -> list[str]:
    """Build the ``uv sync`` argv including one ``--extra`` flag per extra.

    Args:
        uv_path: Resolved ``uv`` executable.
        extras: Optional-dependency extras to keep installed.

    Returns:
        The argv to execute at the repository root.
    """
    command = [uv_path, "sync"]
    for extra in extras:
        command.extend(["--extra", extra])
    return command


def _check_source_checkout() -> int | None:
    """Verify the layout debug mode needs (frontend project + pyproject.toml).

    Returns:
        None when the checkout looks usable, 1 otherwise (message printed).
    """
    package_json = WEB_DEV_DIR / "package.json"
    if not package_json.exists():
        logging.info(f"[debug] ERROR: frontend project not found: {package_json}")
        logging.info(
            "[debug] debug mode rebuilds the web frontend and therefore requires a "
            "source checkout; use 'jiuwenswarm-start all' for a package installation."
        )
        return 1

    pyproject = REPO_ROOT / "pyproject.toml"
    if not pyproject.exists():
        logging.info(f"[debug] ERROR: pyproject.toml not found: {pyproject}")
        logging.info(
            "[debug] debug mode runs 'uv sync' at the repository root; run it from a "
            "source checkout."
        )
        return 1

    return None


def _check_no_running_debug_service() -> int | None:
    """Refuse to start a second debug service on top of a live one.

    Returns:
        None when it is safe to start, 1 when one is already running.
    """
    state = read_debug_state()
    if state is None:
        return None

    alive = is_debug_service_alive(state)
    if alive is None:
        logging.error("[debug] Cannot verify the recorded service; keeping its state and refusing another start.")
        return 1
    if alive:
        logging.info(
            f"[debug] ERROR: a debug service is already running (PID={state.pid})."
        )
        if state.log_file:
            logging.info(f"[debug] Log: {state.log_file}")
        logging.info("[debug] Run 'jiuwenswarm-stop' first, then start again.")
        return 1

    # Stale record from a crashed or externally killed run: drop it and move on.
    logging.info(
        f"[debug] Clearing stale debug state (PID={state.pid} is no longer running)."
    )
    clear_debug_state()
    return None


def _spawn_background_service(log_path: Path) -> DebugState | None:
    """Spawn ``jiuwenswarm-start all`` detached with output going to log_path.

    Args:
        log_path: File that receives the child's stdout and stderr.

    Returns:
        The recorded state on success, None when the spawn failed.
    """
    cmd = [sys.executable, "-m", "jiuwenswarm.start_services", "all"]

    # Detach so the service outlives this launcher process. On POSIX
    # start_new_session also makes the child a process-group leader, which is
    # what lets ``jiuwenswarm-stop`` signal the whole tree at once - see
    # _stop_process_tree.
    popen_kwargs: dict[str, object] = {}
    if platform.system().lower() == "windows":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0)
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    env = os.environ.copy()
    env[HEADLESS_PROCESS_ENV_VAR] = "1"
    cmd = resolve_python_command(cmd, env)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.info(f"[debug] ==> starting background service: {' '.join(cmd)}")
    logging.info(f"[debug] Log file: {log_path}")

    # Child services are headless here; nothing may prompt on the shared stdin.
    try:
        with log_path.open("ab") as log_file:
            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
    except OSError as exc:
        logging.info(f"[debug] ERROR: failed to spawn background service: {exc}")
        return None

    import psutil

    try:
        identity = read_process_identity(proc.pid)
    except (psutil.Error, OSError) as exc:
        logging.warning("[debug] Spawned service identity cannot be recorded pid=%s: %s", proc.pid, exc)
        identity = None
    return DebugState(
        pid=proc.pid,
        started_at=time.time(),
        log_file=str(log_path),
        command=cmd,
        cwd=str(REPO_ROOT),
        process_identity=identity,
    )


def _extract_port_banners(text: str) -> list[list[str]]:
    """Pull every access-URL banner block out of the captured service log.

    ``start_services._print_port_banner`` frames its output between two rules of
    ``=`` characters, with the title line first::

        ================================================================
          服务已启动，端口信息如下：
          ✓ Web UI                 http://localhost:6173
        ================================================================

    Args:
        text: Log content read so far.

    Returns:
        One list of lines (title + rows, separators stripped) per banner found,
        in the order they were printed.
    """
    banners: list[list[str]] = []
    lines = text.splitlines()

    for index, line in enumerate(lines):
        if BANNER_TITLE_MARKER not in line:
            continue
        block = [line.rstrip()]
        for follow in lines[index + 1:]:
            if set(follow.strip()) == {"="}:
                break
            block.append(follow.rstrip())
        banners.append(block)

    return banners


def _wait_for_port_banner(
    log_path: Path,
    pid: int,
    timeout: float = BANNER_WAIT_SECONDS,
) -> list[str] | None:
    """Tail the service log until it announces the ports it actually bound.

    Debug mode redirects the service output to a file, so without this the user
    never sees which ports the service settled on. That matters because
    ``start_services`` silently shifts the whole port group when the default one
    is taken - the Web UI can land on 6173 instead of 5173, and the launch looks
    broken when you open the address you expected.

    Args:
        log_path: Log file the background service writes to.
        pid: PID of the background service, polled so a crash ends the wait.
        timeout: Seconds to wait for the banner.

    Returns:
        The most complete banner seen (preferring the "all ready" one), or None
        if none appeared before the timeout / before the service died.
    """
    deadline = time.time() + timeout
    latest: list[str] | None = None

    while time.time() < deadline:
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""

        banners = _extract_port_banners(text)
        if banners:
            latest = banners[-1]
            # The "all ready" banner is the final one; stop as soon as it lands.
            if any(BANNER_READY_MARKER in line for line in latest):
                return latest

        if not is_process_alive(pid):
            return latest

        time.sleep(0.5)

    return latest


def _build_frontend() -> int:
    """Run ``npm install`` followed by ``npm run build`` in the frontend project.

    Returns:
        0 on success, otherwise the failing step's exit code (1 if npm is
        missing). Messages are printed to the terminal.
    """
    npm_install = _resolve_npm_command(["install"])
    if npm_install is None:
        logging.info("[debug] ERROR: 'npm' not found on PATH.")
        logging.info("[debug] Install Node.js (which ships npm), then retry.")
        return 1

    code = _run_step("npm install", npm_install, WEB_DEV_DIR)
    if code != 0:
        return code

    # _resolve_npm_command already proved npm resolves; reuse it for the build.
    npm_build = _resolve_npm_command(["run", "build"])
    if npm_build is None:  # pragma: no cover - PATH changed mid-run
        logging.info("[debug] ERROR: 'npm' disappeared from PATH.")
        return 1

    return _run_step("npm run build", npm_build, WEB_DEV_DIR)


def _ptc_native_build_enabled() -> bool:
    """Return whether the runtime PTC switch requests the native V8 module."""
    return is_ptc_enabled()


def _build_ptc_native() -> int:
    """Build, install, and verify the native PTC V8 module in the active Python."""
    uv_path = shutil.which("uv")
    if uv_path is None:
        logging.info("[debug] ERROR: 'uv' not found on PATH; cannot build the PTC native module.")
        return 1

    manifest = REPO_ROOT / "packages" / "ptc-v8-native" / "Cargo.toml"
    if not manifest.is_file():
        logging.info(f"[debug] ERROR: PTC native manifest not found: {manifest}")
        return 1

    output_dir = REPO_ROOT / "dist" / "ptc-v8-native"
    output_dir.mkdir(parents=True, exist_ok=True)
    python_env = os.environ.copy()
    python_command = resolve_python_command([sys.executable], python_env)
    python_executable = python_command[0]
    build_command = [
        uv_path,
        "run",
        "--no-project",
        "--python",
        python_executable,
        "--with",
        "maturin>=1.7,<2.0",
        "maturin",
        "build",
        "--release",
        "--locked",
        "--manifest-path",
        str(manifest),
        "--out",
        str(output_dir),
    ]
    code = _run_step("PTC native build", build_command, REPO_ROOT, env=python_env)
    if code != 0:
        return code

    wheels = sorted(
        (path for path in output_dir.glob("*ptc*.whl") if path.is_file()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not wheels:
        logging.info(f"[debug] ERROR: PTC native wheel was not produced in {output_dir}")
        return 1

    install_command = [
        uv_path,
        "pip",
        "install",
        "--python",
        python_executable,
        "--force-reinstall",
        str(wheels[0]),
    ]
    code = _run_step("PTC native install", install_command, REPO_ROOT, env=python_env)
    if code != 0:
        return code

    import_command = [
        python_executable,
        "-c",
        "import jiuwenswarm_ptc_v8; print(jiuwenswarm_ptc_v8.__file__)",
    ]
    return _run_step(
        "PTC native import verification",
        import_command,
        REPO_ROOT,
        env=python_env,
    )


def _check_prebuilt_frontend() -> int | None:
    """Verify a previous build left artifacts behind before skipping the build.

    ``app_web`` serves ``frontend/dist`` and hard-exits when it is missing, so
    skipping the build without it produces a service that dies on startup. Catch
    that here, where the message can name the flag that caused it.

    Returns:
        None when the built frontend is present, 1 otherwise.
    """
    dist_dir = WEB_DEV_DIR / "dist"
    if dist_dir.is_dir() and any(dist_dir.iterdir()):
        return None

    logging.info(f"[debug] ERROR: 前端产物不存在: {dist_dir}")
    logging.info(
        "[debug] --skip-build 跳过了构建，但没有可用的 dist；请先不带该参数跑一次 "
        "'jiuwenswarm-start debug' 完成构建。"
    )
    return 1


def run_debug(skip_build: bool = False) -> int:
    """Run the debug pipeline: frontend build, uv sync, background start.

    Args:
        skip_build: Skip ``npm install`` + ``npm run build`` and reuse the
            existing ``frontend/dist``. Useful when only Python code changed -
            the frontend build dominates the runtime of this command.

    Returns:
        Exit code: 0 when the background service is up, non-zero otherwise.
    """
    error = _check_source_checkout()
    if error is not None:
        return error

    error = _check_no_running_debug_service()
    if error is not None:
        return error

    if skip_build:
        error = _check_prebuilt_frontend()
        if error is not None:
            return error
        logging.info("[debug] ==> 跳过前端构建 (--skip-build)，复用已有 dist")
    else:
        code = _build_frontend()
        if code != 0:
            return code

    uv_path = shutil.which("uv")
    if uv_path is None:
        logging.info("[debug] ERROR: 'uv' not found on PATH.")
        logging.info("[debug] Install uv (https://docs.astral.sh/uv/), then retry.")
        return 1

    code = _run_step("uv sync", build_uv_sync_command(uv_path, _resolve_sync_extras()), REPO_ROOT)
    if code != 0:
        return code

    if _ptc_native_build_enabled():
        code = _build_ptc_native()
        if code != 0:
            return code

    log_path = build_debug_log_path()
    state = _spawn_background_service(log_path)
    if state is None:
        return 1

    # Give the child a moment so an immediate crash (bad env, port bind) is
    # reported here instead of silently leaving a dead PID in the state file.
    time.sleep(_SPAWN_SETTLE_SECONDS)
    if not is_process_alive(state.pid):
        logging.info(
            f"[debug] ERROR: background service exited immediately (PID={state.pid})."
        )
        logging.info(f"[debug] Check the log for details: {log_path}")
        # No state file is written, so jiuwenswarm-stop could never reach any
        # sub-service the dying launcher left behind. Sweep its group now - the
        # leader is gone, so its group ID has to be taken on faith from the PID
        # we just spawned.
        _stop_process_tree(state.pid, timeout=5.0, assume_group_leader=True)
        return 1

    write_debug_state(state)

    logging.info("[debug] 等待服务就绪...")
    banner = _wait_for_port_banner(log_path, state.pid)

    logging.info("")
    logging.info("=" * 64)
    logging.info("  调试服务已在后台启动")
    logging.info(f"  PID:  {state.pid}")
    logging.info(f"  日志: {log_path}")
    logging.info(f"  跟踪: tail -f {log_path}")
    logging.info("  停止: jiuwenswarm-stop")
    if banner:
        # Echo the service's own banner verbatim: the ports it reports are the
        # ones it actually bound, which are not always the defaults.
        logging.info("-" * 64)
        for line in banner:
            logging.info(line)
    else:
        logging.info("-" * 64)
        logging.info("  ⚠️  未能读到端口信息，请查看日志确认服务状态和实际端口。")
    logging.info("=" * 64)
    logging.info("")

    if not is_process_alive(state.pid):
        logging.info("[debug] ERROR: 后台服务已退出，请查看日志。")
        clear_debug_state()
        _stop_process_tree(state.pid, timeout=5.0, assume_group_leader=True)
        return 1

    return 0


def _process_group_alive(pgid: int) -> bool:
    """Return True while at least one process remains in the given group."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Group exists but is owned by someone else; treat it as alive.
        return True
    except OSError:
        return False
    return True


def _stop_process_tree(
    pid: int,
    timeout: float = DEFAULT_STOP_TIMEOUT,
    *,
    assume_group_leader: bool = False,
    expected_created: ProcessIdentity | None = None,
) -> bool:
    """Stop the background service together with every process it spawned.

    Signalling only ``pid`` is not enough. ``jiuwenswarm.app`` (a child of the
    launcher) does not map SIGTERM to a graceful shutdown, so it dies without
    terminating the agent server and gateway it started - those would be left
    holding their ports. ``debug`` mode therefore spawns the service into its
    own process group (``start_new_session``) and this function signals the
    whole group, which reaches every descendant directly.

    Args:
        pid: PID of the detached service, also its process-group ID on POSIX.
        timeout: Seconds to wait for a graceful group shutdown before SIGKILL.
        assume_group_leader: Treat ``pid`` as the group ID without asking the
            kernel. Needed when the leader has already exited but its children
            may still be running - ``getpgid`` on a dead PID tells us nothing,
            yet the group ID equals the PID by construction of the spawn. Only
            pass this for a PID this process spawned itself.

    Returns:
        True when nothing from the tree is left running.
    """
    if expected_created is not None:
        import psutil

        try:
            if not process_identity_matches(pid, expected_created):
                logging.error("[debug] Service PID identity changed; refusing process tree cleanup.")
                return False
        except psutil.NoSuchProcess:
            return True
        except (psutil.Error, OSError) as exc:
            logging.error("[debug] Service process identity could not be verified: %s", exc)
            return False
    if platform.system().lower() == "windows":
        from jiuwenswarm.common.process_supervision import terminate_service_tree

        try:
            terminate_service_tree(pid, timeout=timeout, expected_created=expected_created)
        except (OSError, RuntimeError) as exc:
            logging.error("[debug] Service tree cleanup incomplete: %s", exc)
            return False
        return True

    import signal

    if assume_group_leader:
        pgid = pid
    else:
        try:
            pgid = os.getpgid(pid)
        except ProcessLookupError:
            return True
        except OSError:
            return stop_process_by_pid(pid, timeout=timeout)

        if pgid != pid:
            # Not the session leader we spawned (state file predates group-based
            # stopping, or the process re-parented). Signalling this group could
            # hit unrelated processes, so fall back to the single-PID path.
            return stop_process_by_pid(pid, timeout=timeout)

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError as exc:
        logging.info(f"[debug] WARNING: SIGTERM to process group {pgid} failed: {exc}")
        return stop_process_by_pid(pid, timeout=timeout)

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _process_group_alive(pgid):
            return True
        time.sleep(0.3)

    if expected_created is not None:
        try:
            if not process_identity_matches(pid, expected_created):
                logging.error(
                    "[debug] Service PID identity changed before forced termination pid=%s; refusing SIGKILL.", pid,
                )
                return False
        except (psutil.Error, OSError) as exc:
            logging.error(
                "[debug] Service process identity could not be verified before forced termination pid=%s: %s",
                pid, exc,
            )
            return False
    logging.info(
        f"[debug] Process group {pgid} did not exit within {timeout}s; sending SIGKILL."
    )
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass

    # Give the kernel a moment to reap before reporting the result.
    kill_deadline = time.time() + 3.0
    while time.time() < kill_deadline:
        if not _process_group_alive(pgid):
            return True
        time.sleep(0.2)

    return not _process_group_alive(pgid)


def _stop_resident_worker(
    timeout: float = DEFAULT_WORKER_STOP_TIMEOUT, *, legacy_worker_pid: int | None = None,
) -> bool:
    """Shut down the resident Runtime Worker left behind by the service.

    The Worker is spawned in its own session so it outlives Front restarts,
    which also puts it outside the process group ``_stop_process_tree``
    signals. Normally call this after the service tree is gone: a live Front
    would respawn the Worker as soon as it disconnects. An explicitly selected
    legacy Worker may be validated independently when Front identity is unknown;
    the caller must still retain Front state and report incomplete service shutdown.

    Args:
        timeout: Seconds to wait for a graceful exit before force-killing.
        legacy_worker_pid: Explicitly selected old Worker whose installation was verified.

    Returns:
        True when this deployment's Worker shutdown is complete.
    """
    from jiuwenswarm.server.supervisor.shutdown import shutdown_resident_worker

    try:
        result = asyncio.run(shutdown_resident_worker(timeout=timeout, include_legacy=True,
            legacy_worker_pid=legacy_worker_pid))
    except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
        logging.info(f"[debug] WARNING: resident Worker shutdown incomplete: {exc}")
        return False
    return result.get("ok") is True


def stop_debug_service(
    timeout: float | None = None,
    *,
    worker_timeout: float | None = None,
    legacy_worker_pid: int | None = None,
) -> int:
    """Stop the background service recorded by ``jiuwenswarm-start debug``.

    Args:
        timeout: Explicit budget for each shutdown phase. When omitted, Front and
            Worker use their respective defaults of 15 and 35 seconds.
        worker_timeout: Override only the Worker budget, including an explicit timeout.
        legacy_worker_pid: Explicitly selected old Worker whose installation was verified.

    Returns:
        Exit code: 0 when nothing is left running, 1 on failure.
    """
    front_timeout = DEFAULT_STOP_TIMEOUT if timeout is None else timeout
    if worker_timeout is None:
        worker_timeout = DEFAULT_WORKER_STOP_TIMEOUT if timeout is None else timeout

    def stop_worker() -> bool:
        if legacy_worker_pid is not None:
            return _stop_resident_worker(timeout=worker_timeout, legacy_worker_pid=legacy_worker_pid)
        return _stop_resident_worker(timeout=worker_timeout)

    state = read_debug_state()
    if state is None:
        if legacy_worker_pid is not None:
            return 0 if stop_worker() else 1
        logging.info("[debug] No debug service recorded; nothing to stop.")
        logging.info(
            "[debug] To stop a regular instance use "
            "'jiuwenswarm-start --stop <name>'."
        )
        return 0

    alive = is_debug_service_alive(state)
    if alive is None:
        logging.error("[debug] Cannot verify the recorded service; service stop refused and state retained.")
        if legacy_worker_pid is not None:
            if stop_worker():
                logging.info(
                    "[debug] Selected legacy Worker cleanup completed pid=%s; service shutdown remains unconfirmed.",
                    legacy_worker_pid,
                )
            else:
                logging.error("[debug] Selected legacy Worker cleanup incomplete pid=%s.", legacy_worker_pid)
        return 1
    if not alive:
        logging.info(
            f"[debug] Debug service (PID={state.pid}) is no longer running; "
            "stopping its remaining Worker."
        )
        if not stop_worker():
            logging.info("[debug] ERROR: failed to stop the resident runtime worker.")
            return 1
        clear_debug_state()
        return 0

    logging.info(f"[debug] Stopping debug service (PID={state.pid})...")
    import psutil

    try:
        identity = _debug_process_identity(state)
    except (psutil.Error, OSError) as exc:
        logging.error("[debug] Service identity changed before shutdown: %s", exc)
        return 1
    if identity is None:
        logging.error("[debug] Service PID identity changed before shutdown; stop refused.")
        return 1
    stopped = _stop_process_tree(state.pid, timeout=front_timeout, expected_created=identity)
    if not stopped or is_process_alive(state.pid):
        logging.info(f"[debug] ERROR: failed to stop debug service (PID={state.pid}).")
        logging.info("[debug] Kill it manually, then rerun 'jiuwenswarm-stop'.")
        return 1

    if not stop_worker():
        logging.info("[debug] ERROR: failed to stop the resident runtime worker.")
        return 1
    clear_debug_state()
    logging.info("[debug] Debug service stopped.")
    if state.log_file:
        logging.info(f"[debug] Log kept at: {state.log_file}")
    return 0


def _parse_stop_options(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse ``jiuwenswarm-stop`` arguments.

    Args:
        argv: Argument list to parse, defaults to ``sys.argv[1:]``.

    Returns:
        Parsed phase budgets and the optional legacy Worker PID.
    """
    parser = argparse.ArgumentParser(
        prog="jiuwenswarm-stop",
        description=(
            "Stop the background debug service started by "
            "'jiuwenswarm-start debug'."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="<seconds>",
        help=(
            "Seconds allowed for each shutdown phase. By default, Front gets "
            f"{DEFAULT_STOP_TIMEOUT}s and Worker gets {DEFAULT_WORKER_STOP_TIMEOUT}s."
        ),
    )
    parser.add_argument(
        "--worker-timeout",
        type=float,
        default=None,
        metavar="<seconds>",
        help="Override the Worker shutdown budget independently of --timeout.",
    )
    parser.add_argument("--legacy-worker-pid", type=int,
        help="Stop this specific legacy Python Worker after verifying its installation")
    args = parser.parse_args(argv)
    for name in ("timeout", "worker_timeout"):
        value = getattr(args, name)
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error(f"--{name.replace('_', '-')} must be a positive finite number")
    if args.legacy_worker_pid is not None and args.legacy_worker_pid <= 0:
        parser.error("--legacy-worker-pid must be positive")
    return args


def _parse_stop_args(argv: list[str] | None = None) -> float:
    """Keep the timeout parser compatible with existing callers."""
    timeout = _parse_stop_options(argv).timeout
    return DEFAULT_STOP_TIMEOUT if timeout is None else timeout


def main() -> None:
    """CLI entry point for ``jiuwenswarm-stop``."""
    # Same rationale as start_services.main(): configure logging inside the
    # entry point so logging.info output actually reaches the terminal, without
    # imposing import-time side effects on the root logger.
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)

    args = _parse_stop_options()
    raise SystemExit(stop_debug_service(
        args.timeout,
        worker_timeout=args.worker_timeout,
        legacy_worker_pid=args.legacy_worker_pid,
    ))


if __name__ == "__main__":
    main()
