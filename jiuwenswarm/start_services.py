# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Launch JiuWenSwarm frontend/backend services with one command.

Supports ``--dotenv <path>`` for multi-instance isolation.

Multi-instance management commands:
- ``--list``: List all instances with their status
- ``--status <name>``: Show detailed status of an instance
- ``--stop <name>``: Stop a running instance
- ``--restart <name>``: Restart an instance
- ``--name <name>``: Start a named instance with mode

The ``debug`` mode is a developer shortcut handled by
``jiuwenswarm.debug_launcher``: it runs ``npm install`` + ``npm run build`` +
``uv sync``, then starts the services detached with their output redirected to
``logs/swarm-<timestamp>.log``. ``jiuwenswarm-stop`` terminates that service.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

# --- Early --dotenv parsing (before jiuwenswarm imports) ---
from jiuwenswarm.dotenv_early import (
    get_parsed_dotenv,
    load_dotenv_runtime,
    parse_dotenv_early,
)
parse_dotenv_early("jiuwenswarm-start")

# --- Now safe to import jiuwenswarm modules ---
from jiuwenswarm.common.paths import (
    get_env_file,
    get_root_dir,
    get_user_workspace_dir,
    migrate_profile_data_root_layout,
)
from jiuwenswarm.common.utils import (
    is_package_installation,
    is_windows_installer_restore,
)
from jiuwenswarm.common.process_supervision import application_shutdown, terminate_service_tree
from jiuwenswarm.common.process_identity import ProcessIdentity, read_process_identity
from jiuwenswarm.common.python_process import (
    HEADLESS_PROCESS_ENV_VAR,
    resolve_python_command,
)
from jiuwenswarm.instance_manager import (
    InstanceConfig,
    InstanceLock,
    InstanceStatus,
    InstancesYamlError,
    calculate_instance_ports,
    create_bootstrap_env,
    default_instance_ports,
    find_available_ports,
    format_status_line,
    get_default_instance_status,
    get_instance_config,
    get_instance_status,
    is_port_available,
    list_all_instances,
    read_pid_file,
    stop_instance_process,
    validate_instance_name,
    write_pid_file,
    PORT_TYPES,
    PORT_ENV_NAMES,
    PORT_ENV_OVERRIDES,
    compute_auto_port,
    pinned_port_types,
)

# Runtime data root:
# - source mode: repository root
# - package mode: ~/.jiuwenswarm
DATA_ROOT = get_root_dir()

# start_services is the single first mover for the workspace layout migration:
# it spawns app/web as sibling processes, so migration must complete here
# before any child starts. Children are launched with
# JIUWENSWARM_RUNTIME_WORKSPACE_READY=1 (see _start_process) and skip both the
# import-time migration and any concurrent legacy-lock cleanup that would
# otherwise kill the just-started sibling on Windows (WinError 32/5). The
# explicit call (instead of relying on the import-time hook alone) also keeps
# migration correct when this launcher itself is started with the ready flag
# already set in its environment.
if not is_windows_installer_restore():
    migrate_profile_data_root_layout()

# Package source root:
# - source mode: <repo>/jiuwenswarm
# - package mode: <site-packages>/jiuwenswarm
PACKAGE_DIR = Path(__file__).resolve().parent

# Frontend dev project root (contains package.json)
WEB_DEV_DIR = PACKAGE_DIR / "channels" / "web" / "frontend"


# =============================================================================
# Instance Command Base Class - Unified handling for all instance operations
# =============================================================================

class InstanceCommand:
    """Unified base class for instance management commands.

    Handles:
    - Instance name validation
    - Config loading (default or named)
    - Status retrieval
    - Error message formatting

    Usage:
        cmd = InstanceCommand(name)
        error = cmd.validate_and_load()
        if error:
            return error  # Already printed error message
        # Now cmd.config, cmd.status are ready
    """

    def __init__(self, name: str):
        self.name = name
        self.is_default = (name == "default")
        self.config: InstanceConfig | None = None
        self.status: InstanceStatus | None = None

    def validate_and_load(self) -> int | None:
        """Validate instance name and load config/status.

        Returns:
            Error code if validation/loading failed, None if successful.
            Error message is already printed to stdout.
        """
        # Handle default instance specially
        if self.is_default:
            self.status = get_default_instance_status()
            # Launch-semantic ports: the base formula (index-0 defaults with
            # any explicit JIUWENSWARM_<TYPE>_PORT pins applied). A fallback
            # record in .env describes where the PREVIOUS launch ended up,
            # not where THIS launch must bind — _run's no-conflict branch
            # syncs exactly these formula ports back into .env to clear the
            # stale record ("first-conflict-then-no-conflict" residue path),
            # and _start_process injects them into the subprocesses. Stop and
            # status additionally probe the persisted ports: see
            # _default_env_port_extras and get_default_instance_status.
            workspace = get_user_workspace_dir()
            self.config = InstanceConfig(
                name="default",
                workspace=workspace,
                ports={pt: compute_auto_port(pt, 0) for pt in PORT_TYPES},
            )
            return None

        # Validate instance name
        error = validate_instance_name(self.name)
        if error:
            logging.info(f"[start_services] ERROR: {error}")
            return 1

        # Load instance config from instances.yaml
        self.config = get_instance_config(self.name)
        if self.config is None:
            logging.info(f"[start_services] ERROR: Instance '{self.name}' not found in instances.yaml")
            logging.info(f"[start_services] Run 'jiuwenswarm-init --name {self.name}' to create it.")

            return 1

        # Get current status
        self.status = get_instance_status(self.config)
        return None

    def check_workspace_exists(self) -> int | None:
        """Check if workspace directory exists.

        Returns:
            Error code if workspace missing, None if exists.
        """
        if self.config is None:
            return 1
        if not self.config.workspace.exists():
            logging.info(f"[start_services] ERROR: Workspace directory not found: {self.config.workspace}")
            logging.info(f"[start_services] Run 'jiuwenswarm-init --name {self.name}' to create it.")

            return 1
        return None

    def check_running(self) -> bool | None:
        """Check if instance is running.

        Returns:
            True if running, False if not running, None if status unavailable.
        """
        if self.status is None:
            return None
        return self.status.running

    def check_ports_available(self) -> int | None:
        """Check if all instance ports are available (for start operation).

        Returns:
            Error code if port conflicts, None if all ports available.
        """
        conflicts = self.check_ports_conflicts()
        if conflicts:
            logging.info("[start_services] ERROR: Port conflicts detected, cannot start instance.")
            return 1

        return None

    def check_ports_conflicts(self) -> list[tuple[str, int]]:
        """Check all instance ports and return the list of conflicts.

        Unlike ``check_ports_available`` (which returns an exit code), this
        returns the structured conflict list so callers (e.g. the fallback
        path) can decide whether to scan for alternative ports.

        Returns:
            List of ``(port_type, port)`` tuples that are already in use.
            Empty list if all ports are available.
        """
        if self.config is None:
            return []

        logging.info(f"[start_services] Checking ports for instance '{self.name}'...")
        conflicts: list[tuple[str, int]] = []

        for port_type, port in self.config.ports.items():
            if not is_port_available("127.0.0.1", port):
                conflicts.append((port_type, port))
                logging.info(f"  ✗ {port_type}: {port} - already in use")
            else:
                logging.info(f"  ✓ {port_type}: {port} - available")

        return conflicts


def print_instance_details(status: InstanceStatus) -> None:
    """Print detailed instance status in unified format.

    Args:
        status: InstanceStatus to display
    """
    logging.info(f"Instance:     {status.name}")
    logging.info(f"Status:       {'running' if status.running else 'stopped'}")
    logging.info(f"PID:          {status.pid or '-'}")
    logging.info(f"Workspace:    {status.workspace}")
    logging.info("Ports:")

    for port_type in PORT_TYPES:
        port = status.ports.get(port_type, 0)
        logging.info(f"  {port_type}: {port}")

    if status.started_at:
        from datetime import datetime
        started_dt = datetime.fromtimestamp(status.started_at)
        logging.info(f"Started at:   {started_dt.isoformat()}")


def _log_port_table(prefix: str, ports: dict[str, int]) -> None:
    """Log a port table with the given prefix line."""
    logging.info(prefix)
    for port_type in PORT_TYPES:
        logging.info(f"  {port_type}: {ports.get(port_type, 0)}")


def _reject_pinned_port_conflicts(
    conflicts: list[tuple[str, int]],
) -> int | None:
    """Refuse to relocate a port group while any port in it is pinned.

    Scanning is right for auto-allocated ports -- it is what makes ``--name foo``
    work -- but wrong for a ``JIUWENSWARM_<TYPE>_PORT``: that port was chosen
    because something else talks to it, so shifting it yields a healthy-looking
    process nothing can reach.

    The unit of relocation is the whole group. ``find_available_ports`` returns
    ``calculate_instance_ports(index)``, which is ``base + index * 1000`` for
    every port type at once, and the caller assigns that group over
    ``cmd.config.ports`` entire. There is no group in which a pinned port keeps
    its value while an auto-allocated one beside it moves. So the question is
    not whether a pinned port is among the conflicting ones: an unpinned
    conflict relocates the pinned ports just the same, and persists the shift.

    Only reached when something already conflicts, so a pin alone never stops a
    start; a pin plus a conflict does.

    Returns:
        1 when any port type is pinned (caller aborts), None when the group is
        entirely auto-allocated and scanning may proceed.
    """
    pinned = pinned_port_types()
    if not pinned:
        return None

    logging.info(
        "[start_services] ERROR: %d port(s) in use and %d pinned, so the port "
        "group cannot be relocated:",
        len(conflicts),
        len(pinned),
    )
    for port_type, port in conflicts:
        pinned_by = PORT_ENV_OVERRIDES.get(port_type, "?")
        logging.info(
            "  ✗ %s: %s in use%s",
            port_type,
            port,
            f", pinned by {pinned_by}" if port_type in pinned else "",
        )
    for port_type in sorted(pinned - {pt for pt, _ in conflicts}):
        logging.info(
            "  · %s: free, pinned by %s",
            port_type,
            PORT_ENV_OVERRIDES.get(port_type, "?"),
        )
    logging.info(
        "[start_services] A relocation moves every port in the group by the "
        "same step, the pinned ones included, and persists the result. A silent "
        "shift would leave clients talking to an address nothing is listening on."
    )
    logging.info(
        "[start_services] Free the port in use (ss -ltnp | grep <port>), change "
        "the pinned value, or unset the variable to allow automatic allocation."
    )
    return 1


def _resolve_ports_with_fallback(
    cmd: InstanceCommand,
    scan_range: int = 10,
    conflicts: list[tuple[str, int]] | None = None,
) -> int | None:
    """Resolve port conflicts by scanning for an available port group.

    Aborts instead of scanning when any port type is pinned through
    ``JIUWENSWARM_<TYPE>_PORT``, because a scan moves the whole group and would
    move the pinned ports with it (see ``_reject_pinned_port_conflicts``).

    Called when ``cmd.check_ports_conflicts()`` is non-empty. Scans upward from
    the instance's own index (0 for default) for the first fully-available
    group that does not collide with other configured instances. On success:

    - Updates ``cmd.config.ports`` in place so downstream launch uses them.
    - Persists the resolved ports:
        * Named instance → ``instances.yaml`` (via ``update_instances_yaml``)
          + bootstrap ``.env`` (via ``create_bootstrap_env``), so the next
          ``jiuwenswarm-start --name <n>`` and the spawned subprocesses both
          read the new ports.
        * Default instance → ``~/.jiuwenswarm/config/.env`` (via
          ``_upsert_env_ports``), which ``app.py`` loads with
          ``override=True`` so the default-instance subprocesses and the TUI /
          CLI (which read ``GATEWAY_PORT``) pick them up automatically.
    - Emits a warning + the new port table + a TUI/CLI connection hint.

    Returns:
        ``None`` on success (ports resolved and persisted), ``1`` if no
        available group was found within ``scan_range``.
    """
    # Local imports to avoid any circular dependency at module load time.
    from jiuwenswarm.instance_manager import (
        collect_all_ports,
        get_instance_index,
        update_instances_yaml,
    )
    from jiuwenswarm.instance_manager.config import (
        _format_url_hint,
        _upsert_env_ports,
    )

    if cmd.config is None:
        return 1

    # Reuse the caller's list; re-probing is wasteful and can disagree.
    if conflicts is None:
        conflicts = cmd.check_ports_conflicts()
    if _reject_pinned_port_conflicts(conflicts) is not None:
        return 1

    # Determine the scan starting index: the instance's own declared index.
    if cmd.is_default:
        base_index = 0
    else:
        base_index = get_instance_index(cmd.name)

    # Exclude ports already claimed by OTHER instances so fallback never
    # silently collides with a running sibling.
    exclude_ports = collect_all_ports(exclude_name="default" if cmd.is_default else cmd.name)

    result = find_available_ports(
        base_index=base_index,
        host="127.0.0.1",
        scan_range=scan_range,
        exclude_ports=exclude_ports,
    )

    if result is None:
        logging.info(
            f"[start_services] ERROR: No available port group within scan_range={scan_range} "
            f"(scanned indices {base_index}..{base_index + scan_range - 1})."
        )
        # Tailor the stop command and the port-inspection command to the
        # actual instance name and host platform so the hint is actionable.
        import platform as _platform
        stop_hint = f"jiuwenswarm-start --stop {cmd.name}"
        if _platform.system().lower() == "windows":
            port_hint = "netstat -ano | findstr :<port>   (then taskkill /PID <pid> /F)"
        else:
            port_hint = "lsof -i :<port>   (or: ss -ltnp | grep <port>)"
        logging.info(
            f"[start_services] Suggestions: stop the occupying instance ({stop_hint}), "
            f"find the holder ({port_hint}), increase scan_range, "
            f"or set JIUWENSWARM_<TYPE>_PORT env vars to move the base."
        )
        return 1

    alt_ports, actual_idx = result
    logging.info(
        f"[start_services] ⚠️  Original ports conflict. "
        f"Falling back to alternative port group (index {actual_idx}):"
    )
    _log_port_table("[start_services] Using ports:", alt_ports)

    # Mutate the in-memory config so _build_commands / _wait_for_services_ready
    # and the PID file reflect the resolved ports.
    cmd.config = InstanceConfig(
        name=cmd.config.name,
        workspace=cmd.config.workspace,
        ports=alt_ports,
    )

    # Persist so subprocesses + next launch + TUI/CLI all see the new ports.
    # Failure to persist is FATAL for the launch: subprocesses read the ports
    # from .env (default instance via app.py's load_dotenv) or from the
    # bootstrap .env (named instance via --dotenv). If we write neither, the
    # spawned subprocesses still see the OLD conflicting ports and crash with
    # OSError [Errno 10048] on bind. So we must surface this to the caller as a
    # hard failure (return 1) rather than silently proceeding.
    persist_where = (
        f"{get_env_file()}" if cmd.is_default
        else f"instances.yaml + {cmd.config.get_bootstrap_env_path()}"
    )
    try:
        if cmd.is_default:
            _upsert_env_ports(get_env_file(), alt_ports)
        else:
            update_instances_yaml(cmd.name, cmd.config.workspace, alt_ports)
            create_bootstrap_env(cmd.config)
    except Exception as exc:
        logging.info(
            f"[start_services] ERROR: Failed to persist fallback ports to {persist_where}: {exc}"
        )
        logging.info(
            "[start_services] Aborting: subprocesses would read the old (conflicting) "
            "ports and crash on bind. Free up the port file location, fix permissions, "
            "then retry."
        )
        return 1

    logging.info(_format_url_hint(alt_ports))
    return None


def _sync_default_env_ports(ports: dict[str, int]) -> int | None:
    """Sync the default instance's actual ports into ~/.jiuwenswarm/config/.env.

    The default instance has no bootstrap .env; its subprocesses read ports
    from ``~/.jiuwenswarm/config/.env`` via ``app.py``'s
    ``load_dotenv(get_env_file(), override=True)``. So .env must ALWAYS
    reflect the ports this launch actually uses — not just when a fallback
    happened. Otherwise a previous fallback's ports (e.g. GATEWAY_PORT=20001)
    linger in .env, and a later no-conflict launch silently binds the
    subprocesses to 20001 instead of the default 19001.

    Call this on EVERY default-instance launch path, with the ports actually
    being used (index-0 defaults when no conflict, or the fallback group when
    a conflict was resolved). Persistence failure is fatal (returns 1) for the
    same reason as in ``_resolve_ports_with_fallback``: subprocesses would
    otherwise read stale ports and crash on bind.

    Returns:
        None on success, 1 if persistence failed.
    """
    from jiuwenswarm.instance_manager.config import _upsert_env_ports

    try:
        _upsert_env_ports(get_env_file(), ports)
    except Exception as exc:  # pragma: no cover - defensive
        logging.info(
            f"[start_services] ERROR: Failed to sync ports to {get_env_file()}: {exc}"
        )
        logging.info(
            "[start_services] Aborting: subprocesses would read stale ports and "
            "crash on bind. Fix the .env location/permissions, then retry."
        )
        return 1
    return None


def _default_env_port_extras() -> set[int]:
    """Ports persisted in the default instance's .env that the formula misses.

    ``--stop`` must sweep these in addition to the launch-expected ports: a
    launch that fell back leaves its resolved group only in the .env record,
    and a formula-only stop would report success while those listeners keep
    running (issue #8072). The difference is taken against the base formula
    (not a caller-supplied config) so the answer only depends on the record
    itself. The stop chain's ownership validation still gates every kill, so
    ports without a provably-owned listener are never signalled. Resolved
    through this module's ``get_env_file`` binding, which existing tests
    patch for write-side isolation — the read side stays on the same seam.
    """
    persisted = default_instance_ports(get_env_file())
    formula = {compute_auto_port(pt, 0) for pt in PORT_TYPES}
    return {p for p in persisted.values() if isinstance(p, int) and p > 0} - formula


def do_stop_instance(cmd: InstanceCommand) -> int:
    """Execute stop operation for an instance.

    Args:
        cmd: InstanceCommand with validated config/status

    Returns:
        Exit code
    """
    if cmd.status is None or cmd.config is None:
        return 1

    pid = cmd.status.pid
    logging.info(f"[start_services] Stopping instance '{cmd.name}' (PID={pid})...")

    if cmd.is_default:
        extra_ports = _default_env_port_extras()
        # The default launcher keeps no PID file; its PID comes from a port lookup that
        # can be None (permission, platform). Passing None on to terminate_service_tree
        # raised TypeError and aborted --restart (#7461); stop_instance_process still
        # sweeps the listeners it can prove belong to this workspace.
        if read_pid_file(cmd.config) is None and isinstance(pid, int) and pid > 0:
            try:
                terminate_service_tree(pid, timeout=10.0)
            except (OSError, RuntimeError) as exc:
                logging.error("[start_services] Service tree cleanup incomplete: %s", exc)
                return 1
        success = stop_instance_process(cmd.config, timeout=10.0, extra_ports=extra_ports)
    else:
        success = stop_instance_process(cmd.config, timeout=10.0)

    if success:
        logging.info(f"[start_services] Instance '{cmd.name}' stopped.")
        return 0
    else:
        logging.info(f"[start_services] Failed to stop instance '{cmd.name}'.")
        return 1


def _run_instance_with_pid(commands: list[tuple[str, list[str], Path]],
                           config: InstanceConfig) -> int:
    """Run processes for an instance with PID file management.

    Args:
        commands: List of (name, command, cwd) tuples
        config: InstanceConfig for PID file writing

    Returns:
        Exit code
    """
    processes: dict[str, subprocess.Popen[bytes]] = {}
    cleanup_ok = False
    exit_code = 1
    try:
        for cmd_name, cmd_args, cwd in commands:
            processes[cmd_name] = _start_process(
                cmd_name,
                cmd_args,
                cwd,
                ports=config.ports,
            )

        launcher_create_time = _launcher_create_time()
        metadata = _instance_process_metadata(processes, launcher_create_time)
        started_at = time.time() if isinstance(launcher_create_time, str) else launcher_create_time
        write_pid_file(
            config,
            os.getpid(),
            started_at,
            metadata,
        )
        logging.info(f"[start_services] Instance '{config.name}' started")

        _wait_for_services_ready(config.ports, processes)

        exit_code = _wait_for_process_exit(processes)

    except KeyboardInterrupt:
        logging.info("\n[start_services] Keyboard interrupt received, shutting down...")
        exit_code = 130
    finally:
        with application_shutdown():
            cleanup_ok = _shutdown_services(processes, commands, config.workspace)
    return exit_code if cleanup_ok else 1


def _launcher_create_time() -> ProcessIdentity:
    """Return the launcher process birth identity for PID-reuse validation."""
    import psutil

    return read_process_identity(os.getpid(), process=psutil.Process(os.getpid()))


def _instance_process_metadata(
    processes: dict[str, subprocess.Popen[bytes]], launcher_create_time: ProcessIdentity
) -> dict[str, object]:
    """Build PID-file ownership evidence for an externally ``setsid`` launcher."""
    import psutil

    launcher_pid = os.getpid()
    getpgid = getattr(os, "getpgid", None)
    getsid = getattr(os, "getsid", None)
    if getpgid is None or getsid is None:
        # Windows has no POSIX process-group/session APIs.  The schema v2
        # record remains useful there for PID birth-time validation, while
        # stop uses the Windows taskkill process-tree path.
        pgid = sid = None
        dedicated_session = False
    else:
        try:
            pgid = getpgid(launcher_pid)
            sid = getsid(launcher_pid)
            dedicated_session = pgid == launcher_pid and sid == launcher_pid
        except OSError:
            pgid = sid = None
            dedicated_session = False

    witnesses: list[dict[str, object]] = []
    for name, process in processes.items():
        try:
            process_info = psutil.Process(process.pid)
            cmdline = process_info.cmdline()
            dotenv_index = cmdline.index("--dotenv")
            dotenv_path = os.path.realpath(cmdline[dotenv_index + 1])
            module_index = cmdline.index("-m")
            module = cmdline[module_index + 1]
            created = read_process_identity(process.pid, process=process_info)
            witness = {
                "name": name,
                "pid": process.pid,
                "create_time": created if not isinstance(created, str) else None,
                "module": module,
                "dotenv": dotenv_path,
            }
            if isinstance(created, str):
                witness["process_identity"] = created
            witnesses.append(witness)
        except (IndexError, ValueError, psutil.Error):
            # A child that exits before its identity can be captured is not a
            # safe witness.  The supervisor's normal failure handling remains
            # responsible for terminating the rest of the launch.
            continue

    launcher = {"pid": launcher_pid, "create_time": launcher_create_time}
    if isinstance(launcher_create_time, str):
        # Keep the display timestamp separate from the PID-reuse proof.
        launcher = {"pid": launcher_pid, "create_time": None, "process_identity": launcher_create_time}
    return {
        "schema_version": 2,
        "launcher": launcher,
        "pgid": pgid,
        "sid": sid,
        "dedicated_session": dedicated_session,
        "witnesses": witnesses,
    }


def _build_commands(mode: str, dotenv_path: Path | None = None) -> list[tuple[str, list[str], Path]]:
    """Build startup commands for instance.

    Args:
        mode: Start mode (all/app/web/dev)
        dotenv_path: Optional path to bootstrap .env for named instance

    Returns:
        List of (name, command, cwd) tuples
    """
    python_cmd = sys.executable
    commands: list[tuple[str, list[str], Path]] = []

    # Build --dotenv argument if provided
    dotenv_arg = ["--dotenv", str(dotenv_path)] if dotenv_path else []

    if mode in ("all", "app", "dev"):
        cmd = [python_cmd, "-m", "jiuwenswarm.app", "--keep-worker"] + dotenv_arg
        commands.append(("app", cmd, DATA_ROOT))

    if mode in ("all", "web"):
        cmd = [python_cmd, "-m", "jiuwenswarm.channels.web.app_web"] + dotenv_arg
        commands.append(("web", cmd, DATA_ROOT))

    elif mode == "dev":
        package_json = WEB_DEV_DIR / "package.json"
        if is_package_installation() and not package_json.exists():
            raise RuntimeError(
                "dev mode is unavailable in package installation; "
                "please run app/web mode, or use source checkout for frontend dev."
            )
        # npm doesn't use --dotenv, ports passed via inherited env vars
        npm_cmd = ["npm", "run", "dev"]
        if sys.platform == "win32":
            npm_cmd = ["cmd", "/c", *npm_cmd]
        commands.append(("web-dev", npm_cmd, WEB_DEV_DIR))

    return commands


def _inherit_system_proxy(env: dict[str, str]) -> None:
    """Keep macOS system proxies when NO_PROXY alone masks urllib discovery."""
    if sys.platform != "darwin":
        return
    if any(key.lower() in {"http_proxy", "https_proxy", "all_proxy"} for key in env):
        return  # Explicit proxy settings, including empty values, take precedence.
    import urllib.request
    discover = getattr(urllib.request, "getproxies_macosx_sysconf", None)
    if discover is None:
        return
    try:
        proxies = discover()
    except OSError:
        return
    for scheme in ("http", "https"):
        if proxies.get(scheme):
            env[f"{scheme.upper()}_PROXY"] = proxies[scheme]


def _start_process(
    name: str,
    cmd: list[str],
    cwd: Path,
    *,
    ports: dict[str, int] | None = None,
) -> subprocess.Popen[bytes]:
    """Start a single subprocess."""
    import json
    from jiuwenswarm.dotenv_early import CLI_PORTS_ENV_FLAG

    env = os.environ.copy()
    _inherit_system_proxy(env)
    if name == "web-dev":
        try:
            from jiuwenswarm.common.file_download_token import inject_file_download_secret_env

            inject_file_download_secret_env(env, create=True)
        except Exception:  # noqa: BLE001 - dev server secret injection is best effort
            logging.debug("[start_services] could not inject file download secret", exc_info=True)
    cmd = resolve_python_command(cmd, env)
    logging.info(f"[start_services] starting {name}: {' '.join(cmd)} (cwd={cwd})")
    env["JIUWENSWARM_START_CMD"] = json.dumps(sys.argv[:])
    # This process already completed the workspace migration (module import
    # time). app/web must not re-run it concurrently: on Windows the legacy
    # lock cleanup scans files held by other processes and force-kills them,
    # and a sibling would otherwise be a victim. Children still keep
    # prepare_runtime_workspace as their fallback where their entrypoint
    # calls it explicitly.
    env["JIUWENSWARM_RUNTIME_WORKSPACE_READY"] = "1"
    if ports:
        # Inject the resolved port group and mark the child so
        # load_dotenv_runtime(override=True) cannot clobber it with a stale
        # ~/.jiuwenswarm/config/.env residue (issue #2749: banner 19001 vs
        # Gateway bind 20001).
        env.update(
            {
                CLI_PORTS_ENV_FLAG: "1",
                "AGENT_SERVER_PORT": str(ports["agent_server"]),
                "AGENT_PORT": str(ports["agent_server"]),
                "WEB_PORT": str(ports["web"]),
                "GATEWAY_PORT": str(ports["gateway"]),
                "FRONTEND_PORT": str(ports["frontend"]),
            }
        )
        env.pop("AGENT_SERVER_URL", None)
    if _is_batch_service(name):
        # Keep the console Ctrl+C away from ``cmd /c npm run dev``: cmd.exe
        # answers it with a "Terminate batch job (Y/N)?" prompt and then sits
        # on that prompt instead of exiting.
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    if _is_python_service(name, cmd) and env.get(HEADLESS_PROCESS_ENV_VAR) == "1":
        # The detached debug launcher has no console to inherit, so hide its
        # Python children while preserving their redirected log handles. A
        # foreground ``jiuwenswarm-start all`` keeps the console so Ctrl+C can
        # reach the service shutdown handlers for graceful cleanup.
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return subprocess.Popen(cmd, cwd=str(cwd), env=env)


# ``cmd /c`` wraps a Windows batch file (npm.cmd): Ctrl+C never terminates it
# cleanly, and its process tree needs taskkill rather than a single kill.
_WINDOWS_BATCH_SERVICES = frozenset({"web-dev"})


def _is_batch_service(name: str) -> bool:
    return sys.platform == "win32" and name in _WINDOWS_BATCH_SERVICES


def _is_python_service(name: str, cmd: list[str]) -> bool:
    """Return whether *cmd* is a non-batch Python child on Windows."""
    if sys.platform != "win32" or _is_batch_service(name) or not cmd:
        return False
    executable = Path(str(cmd[0])).stem.casefold()
    return executable in {"python", "python3", "py"}


# Ctrl+C already reaches every process sharing the console, so first give the
# shutdown handlers time to finish. Escalating to terminate/kill immediately
# would cut Front's trace drain and the Worker's graceful Runtime shutdown.
# This must outlast ``process_supervision._TERMINATE_GRACE`` (12s), which the
# ``jiuwenswarm.app`` supervisor spends waiting for its own children.
_GRACEFUL_STOP_SECONDS = 15.0
# Allow Windows Workers to finish already-admitted local memory requests.
_WINDOWS_WORKER_SHUTDOWN_TIMEOUT = 135.0
_TERMINATE_WAIT_SECONDS = 8.0


def _all_exited(processes: dict[str, subprocess.Popen[bytes]]) -> bool:
    return all(proc.poll() is not None for proc in processes.values())


def _wait_for_exit(
    processes: dict[str, subprocess.Popen[bytes]], timeout: float
) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _all_exited(processes):
            return True
        time.sleep(0.2)
    return _all_exited(processes)


def _kill_process_tree(pid: int) -> None:
    """Terminate a Windows batch service and the Node process it started."""
    taskkill = shutil.which("taskkill")
    if taskkill is None:
        return
    try:
        subprocess.run(
            [taskkill, "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        logging.warning(f"[start_services] taskkill failed for pid={pid}")


def _terminate_processes(processes: dict[str, subprocess.Popen[bytes]]) -> None:
    """Stop owned Front/service trees without killing their resident Workers."""
    # Ctrl+C already reaches every process sharing the console, so first give
    # the shutdown handlers time to finish. Escalating to terminate/kill
    # immediately would cut Front's trace drain and the Worker's graceful
    # Runtime shutdown. Batch services were deliberately kept out of the
    # console Ctrl+C group, so waiting for them would always burn the budget.
    graceful = {
        name: proc
        for name, proc in processes.items()
        if not _is_batch_service(name)
    }
    if _wait_for_exit(graceful, _GRACEFUL_STOP_SECONDS) and _all_exited(processes):
        return

    for name, proc in processes.items():
        if proc.poll() is None and _is_batch_service(name):
            logging.info(f"[start_services] terminating {name} (pid={proc.pid})")
            _kill_process_tree(proc.pid)

    errors = []
    for name, proc in processes.items():
        if proc.poll() is None and not _is_batch_service(name):
            logging.info(f"[start_services] terminating {name} (pid={proc.pid})")
            try:
                terminate_service_tree(proc.pid, timeout=_TERMINATE_WAIT_SECONDS)
            except (OSError, RuntimeError) as exc:
                errors.append(exc)
    if errors:
        raise RuntimeError("Service tree cleanup incomplete") from errors[0]


def _shutdown_services(processes: dict[str, subprocess.Popen[bytes]],
                       commands: list[tuple[str, list[str], Path]], workspace: Path) -> bool:
    from jiuwenswarm.server.supervisor.shutdown import shutdown_application_worker

    try:
        _terminate_processes(processes)
    except (OSError, RuntimeError) as exc:
        logging.error("[start_services] Cannot retire Worker while Front cleanup is incomplete: %s", exc)
        return False
    if any(name == "app" for name, _, _ in commands):
        if os.name == "nt":
            return shutdown_application_worker(workspace=workspace, timeout=_WINDOWS_WORKER_SHUTDOWN_TIMEOUT)
        return shutdown_application_worker(workspace=workspace)
    return True


def _wait_for_process_exit(processes: dict[str, subprocess.Popen[bytes]]) -> int:
    while True:
        for name, proc in processes.items():
            code = proc.poll()
            if code is not None:
                logging.info(f"[start_services] {name} exited with code {code}")
                return code
        time.sleep(0.5)


def _resolve_runtime_ports() -> dict[str, int]:
    """Resolve default-instance ports from env overrides with BASE_PORTS fallback."""
    env_map = {
        "agent_server": "AGENT_SERVER_PORT",
        "web": "WEB_PORT",
        "gateway": "GATEWAY_PORT",
        "frontend": "FRONTEND_PORT",
    }
    ports = {pt: compute_auto_port(pt, 0) for pt in PORT_TYPES}
    for port_type, env_name in env_map.items():
        raw = os.environ.get(env_name)
        if not raw:
            continue
        try:
            port_val = int(raw)
            if not (1 <= port_val <= 65535):
                raise ValueError("port out of range")
            ports[port_type] = port_val
        except ValueError:
            logging.info(
                "[start_services] ignore invalid %s=%r, keep port %s",
                env_name,
                raw,
                ports.get(port_type),
            )
    return ports


def _print_port_banner(
    targets: list[tuple[str, int, str]],
    ready: dict[str, bool],
) -> None:
    """Print a user-facing port / access-URL summary for issue #1059."""
    all_ready = all(ready[label] for label, _, _ in targets)
    title = (
        "服务已启动，端口信息如下："
        if all_ready
        else "服务启动中，端口信息如下："
    )
    label_width = max(len(label) for label, _, _ in targets)
    logging.info("")
    logging.info("=" * 64)
    logging.info(f"  {title}")
    for label, _port, url in targets:
        mark = "✓" if ready[label] else "…"
        logging.info(f"  {mark} {label:<{label_width}}  {url}")
    logging.info("=" * 64)
    logging.info("")


def _is_loopback_host(host: str) -> bool:
    """Return whether a bind name reaches this machine only: ``localhost`` or a loopback IP literal."""
    name = host.strip().lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _lan_origin_allowlist_hint(
    frontend_host: str,
    origin_check_enabled: bool,
    allowed_origin_hosts: set[str],
) -> list[str] | None:
    """Return banner lines when other computers can open the Web UI but cannot chat.

    The gateway rejects a browser WebSocket handshake unless the page's Origin
    hostname is allowlisted, and a fresh ``.env`` only trusts this machine. A
    Web UI bound to another computer's reach therefore serves its pages but
    never connects. Nothing is returned when the check is off, the Web UI is
    loopback-only, or the allowlist already names a host that is not loopback.

    Args:
        frontend_host: Address the Web UI process binds.
        origin_check_enabled: Whether the gateway validates the Origin header.
        allowed_origin_hosts: Hostnames on the gateway Origin allowlist.

    Returns:
        Lines to print after the access banner, or ``None`` when no hint applies.
    """
    if not origin_check_enabled or _is_loopback_host(frontend_host):
        return None
    if any(host != "none" and not _is_loopback_host(host) for host in allowed_origin_hosts):
        return None
    return [
        "⚠ 局域网访问提示 / LAN access notice",
        "  Web UI 已允许其他电脑访问，但 WebSocket 来源白名单只放行本机，",
        "  其他电脑打开的页面会一直停在加载界面，无法对话。",
        "  The Web UI accepts other computers, but the WebSocket Origin allowlist only trusts",
        "  this machine: pages opened there stay on the loading screen and cannot chat.",
        "  请把访问本机所用的 IP 或主机名加入白名单，然后重启：",
        "  Add the IP or hostname used to reach this machine to the allowlist, then restart:",
    ]


def _resolve_gateway_origin_settings(env_file: Path) -> tuple[bool, set[str]]:
    """Return the Origin check and allowlist as the gateway process will see them.

    The gateway child loads the instance ``.env`` over the environment this
    launcher hands down (``override=True``), so a setting that only lives in
    that file is invisible to ``os.getenv`` here and the hint would contradict
    the gateway's decision. Apply the same file for the lookup, then put the
    launcher's own environment back: the services are already running on it.

    Args:
        env_file: Instance ``.env`` the gateway child loads.

    Returns:
        Whether the gateway validates the Origin header, and its allowlisted
        hostnames.
    """
    # Imported only for a non-loopback launch: the loopback startup path must
    # not pay for loading the gateway package.
    from agent_gateway.common.security.ws_origin import (
        get_allowed_origin_hosts,
        is_origin_check_enabled,
    )

    launcher_env = dict(os.environ)
    try:
        load_dotenv_runtime(env_file, override=True)
        return is_origin_check_enabled(), get_allowed_origin_hosts()
    finally:
        os.environ.clear()
        os.environ.update(launcher_env)


def _log_lan_origin_allowlist_hint(
    processes: dict[str, subprocess.Popen[bytes]],
) -> None:
    """Print the LAN access hint when the launched Web UI is not loopback-only."""
    web = processes.get("web")
    if web is None or web.poll() is not None:
        return
    # The Web UI reads the bind address from the environment this launcher
    # hands down (for the default instance it loads no .env of its own), so
    # this must stay the launcher's own value rather than the one resolved for
    # the gateway below.
    frontend_host = os.getenv("FRONTEND_HOST", "localhost")
    if _is_loopback_host(frontend_host):
        return
    env_file = get_parsed_dotenv() or get_env_file()
    try:
        origin_check_enabled, allowed_origin_hosts = _resolve_gateway_origin_settings(env_file)
    except Exception:  # noqa: BLE001 - the LAN access hint is best effort
        logging.debug("[start_services] could not resolve the gateway Origin allowlist", exc_info=True)
        return
    lines = _lan_origin_allowlist_hint(frontend_host, origin_check_enabled, allowed_origin_hosts)
    if lines is None:
        return
    for line in (
        *lines,
        f"  文件 / file: {env_file}",
        "  JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none,<IP 或主机名 / IP or hostname>",
    ):
        logging.info(line)


def _wait_for_services_ready(
    ports: dict[str, int],
    processes: dict[str, subprocess.Popen[bytes]],
    *,
    overall_timeout: float | None = None,
) -> None:
    """Wait for services to be ready and log a complete access / port summary.

    Prints the access-URL banner as soon as Web UI is ready (or at the end if
    there is no Web UI target). Continues probing remaining ports afterward.
    Aborts early if a launched subprocess has already exited.
    """
    import socket

    def _proc_alive(name: str) -> bool:
        proc = processes.get(name)
        return proc is not None and proc.poll() is None

    def _any_required_dead() -> bool:
        for name in ("app", "web", "web-dev"):
            proc = processes.get(name)
            if proc is not None and proc.poll() is not None:
                return True
        return False

    def _port_open(port: int) -> bool:
        """Return True if port accepts TCP on IPv4 or IPv6 localhost."""
        # Vite on Windows often binds ::1 only; backend services bind 127.0.0.1.
        if not (1 <= int(port) <= 65535):
            return False
        for host, family in (("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)):
            try:
                with socket.socket(family, socket.SOCK_STREAM) as sock:
                    sock.settimeout(0.4)
                    sock.connect((host, port))
                    return True
            except (OSError, OverflowError, ValueError):
                # OverflowError: CPython rejects ports outside 0–65535.
                # OSError: refused / unreachable / IPv6 unavailable on host.
                continue
        return False

    # (label, port, access_url) — only entries for processes actually launched.
    targets: list[tuple[str, int, str]] = []

    if _proc_alive("app"):
        agent_port = ports.get("agent_server", 0)
        gateway_port = ports.get("gateway", 0)
        web_port = ports.get("web", 0)
        if agent_port:
            targets.append(("AgentServer WebSocket", agent_port, f"ws://localhost:{agent_port}"))
        if gateway_port:
            targets.append(("Gateway HTTP", gateway_port, f"http://localhost:{gateway_port}"))
        if web_port:
            targets.append(("WebChannel WebSocket", web_port, f"ws://localhost:{web_port}/ws"))

    frontend_alive = _proc_alive("web") or _proc_alive("web-dev")
    frontend_port = ports.get("frontend", 0)
    if frontend_alive and frontend_port:
        # Web UI first in the user-facing banner.
        targets.insert(0, ("Web UI", frontend_port, f"http://localhost:{frontend_port}"))

    if not targets:
        return

    if overall_timeout is None:
        overall_timeout = 45.0 if "web-dev" in processes else 30.0
    deadline = time.time() + overall_timeout
    ready: dict[str, bool] = {label: False for label, _, _ in targets}
    banner_printed = False
    banner_was_partial = False

    while time.time() < deadline and not all(ready.values()):
        if _any_required_dead():
            logging.info(
                "[start_services] a required process exited during startup wait; "
                "stop waiting for remaining ports"
            )
            break

        for label, port, _url in targets:
            if ready[label]:
                continue
            if _port_open(port):
                ready[label] = True
                logging.info(f"[start_services] ✓ {label} ready (port {port})")

        # CR-001: surface Web UI URL as soon as frontend is reachable.
        if not banner_printed and ready.get("Web UI"):
            _print_port_banner(targets, ready)
            banner_printed = True
            banner_was_partial = not all(ready.values())

        if not all(ready.values()):
            time.sleep(0.3)

    for label, port, _url in targets:
        if not ready[label]:
            logging.info(f"[start_services] ⏳ {label} starting... (port {port})")

    if not banner_printed:
        _print_port_banner(targets, ready)
    elif banner_was_partial:
        # Refresh so early "…" rows can become "✓" after backends catch up.
        _print_port_banner(targets, ready)


def _run_processes(
    commands: list[tuple[str, list[str], Path]],
    ports: dict[str, int],
) -> int:
    """Run processes and wait for them.

    Args:
        commands: List of (name, command, cwd) tuples

    Returns:
        Exit code
    """
    processes: dict[str, subprocess.Popen[bytes]] = {}
    cleanup_ok = False
    exit_code = 1
    try:
        for name, cmd, cwd in commands:
            processes[name] = _start_process(name, cmd, cwd, ports=ports)

        _wait_for_services_ready(ports, processes)

        _log_lan_origin_allowlist_hint(processes)
        exit_code = _wait_for_process_exit(processes)
    except KeyboardInterrupt:
        logging.info("\n[start_services] keyboard interrupt received, shutting down...")
        exit_code = 130
    finally:
        with application_shutdown():
            cleanup_ok = _shutdown_services(processes, commands, get_user_workspace_dir())
    return exit_code if cleanup_ok else 1


def _run(mode: str) -> int:
    """Run default instance.

    Unlike named instances, the default instance has no bootstrap .env and no
    instances.yaml entry — its ports come from code defaults (or env-var
    overrides) and are read by subprocesses via ``app.py``'s
    ``load_dotenv(get_env_file(), override=True)``. So on port conflict we
    probe the default port group, fall back to a free group, and persist the
    resolved ports into ``~/.jiuwenswarm/config/.env``; the spawned app/web
    subprocesses and the TUI/CLI (which read ``GATEWAY_PORT``) then pick them
    up automatically without any --dotenv plumbing.
    """
    cmd = InstanceCommand("default")
    if cmd.validate_and_load():
        return 1

    conflicts = cmd.check_ports_conflicts()
    if conflicts:
        if _resolve_ports_with_fallback(cmd, conflicts=conflicts) is not None:
            return 1
        # Fallback already persisted the resolved ports to .env.
    else:
        # No conflict: ensure .env reflects the index-0 defaults so a
        # PREVIOUS fallback's ports (e.g. GATEWAY_PORT=20001) don't linger
        # and make this launch's subprocesses bind stale ports. This is the
        # "first-conflict-then-no-conflict" residue path.
        if _sync_default_env_ports(cmd.config.ports) is not None:
            return 1

    commands = _build_commands(mode)
    if not commands:
        logging.info(f"[start_services] no commands to run for mode: {mode}")
        return 2
    from jiuwenswarm.extensions_v2.installation import prepare_for_launch

    prepare_for_launch()
    return _run_processes(commands, cmd.config.ports)


def _action_list() -> int:
    """List all instances with their status.

    Returns:
        Exit code (0 for success)
    """
    statuses = list_all_instances(include_default=True)

    if not statuses:
        logging.info("[start_services] No instances configured.")
        logging.info("[start_services] Run 'jiuwenswarm-init' to initialize default instance.")

        return 0

    # Print table header
    logging.info("INSTANCE     STATUS     PID     WORKSPACE                               PORTS")
    logging.info("-" * 80)

    for status in statuses:
        logging.info(format_status_line(status))

    return 0


def _action_status(name: str) -> int:
    """Show detailed status of a specific instance.

    Args:
        name: Instance name

    Returns:
        Exit code
    """
    cmd = InstanceCommand(name)
    error = cmd.validate_and_load()
    if error is not None:
        return error

    print_instance_details(cmd.status)
    return 0


def _action_stop(name: str) -> int:
    """Stop a running instance.

    Args:
        name: Instance name

    Returns:
        Exit code
    """
    cmd = InstanceCommand(name)
    error = cmd.validate_and_load()
    if error is not None:
        return error

    running = cmd.check_running()
    if running is None:
        return 1
    if not running:
        logging.info(f"[start_services] Cleaning up stopped instance '{name}'.")
        return 0 if stop_instance_process(cmd.config, timeout=10.0) else 1

    # Execute stop
    return do_stop_instance(cmd)


def _action_restart(name: str, mode: str = "all") -> int:
    """Restart an instance (stop then start).

    Args:
        name: Instance name
        mode: Start mode (all/app/web/dev)

    Returns:
        Exit code
    """
    logging.info(f"[start_services] Restarting instance '{name}'...")

    # Validate and load first (common check for both stop and start)
    cmd = InstanceCommand(name)
    error = cmd.validate_and_load()
    if error is not None:
        return error

    # Stop even when the launcher has exited: a setsid-launched service tree
    # can still own the instance ports after its leader is gone.
    if cmd.check_running():
        stop_result = do_stop_instance(cmd)
    else:
        stop_result = 0 if stop_instance_process(cmd.config, timeout=10.0) else 1
    if stop_result != 0:
        logging.info("[start_services] Restart aborted: stop failed.")
        return stop_result
    # Wait for process to fully exit
    time.sleep(1)

    # Then start
    if cmd.is_default:
        start_result = _run(mode)
    else:
        start_result = _start_named_instance(name, mode)

    if start_result != 0:
        logging.info("[start_services] Restart failed: start failed.")
        return start_result

    logging.info(f"[start_services] Instance '{name}' restarted.")
    return 0


def _start_named_instance(name: str, mode: str) -> int:
    """Start a named instance.

    Args:
        name: Instance name
        mode: Start mode (all/app/web/dev)

    Returns:
        Exit code
    """
    cmd = InstanceCommand(name)
    if cmd.validate_and_load():
        return 1
    if cmd.check_workspace_exists():
        return 1
    if cmd.check_running():
        logging.info(f"[start_services] ERROR: Instance '{cmd.name}' is already running (PID={cmd.status.pid})")
        return 1

    # Port availability: on conflict, try to fall back to a free port group
    # (persists to instances.yaml + bootstrap .env so subprocesses/TUI/CLI
    # pick up the new ports). Only hard-fail if no fallback is possible.
    conflicts = cmd.check_ports_conflicts()
    if conflicts:
        if _resolve_ports_with_fallback(cmd, conflicts=conflicts) is not None:
            return 1

    config = cmd.config
    if config is None:
        return 1

    # Acquire startup lock to prevent concurrent starts
    lock = InstanceLock(config)
    if not lock.acquire(timeout=5.0):
        logging.info(f"[start_services] ERROR: Instance '{name}' startup in progress by another process")
        logging.info(f"[start_services] Wait a few seconds or check if another terminal is starting this instance.")
        return 1

    try:
        dotenv_path = create_bootstrap_env(config)
        commands = _build_commands(mode, dotenv_path)
        if not commands:
            logging.info(f"[start_services] ERROR: No commands for mode: {mode}")
            return 2

        from jiuwenswarm.common.paths import reset_path_caches
        from jiuwenswarm.extensions_v2.installation import prepare_for_launch

        # A named instance has its own install ledger and environment.
        load_dotenv_runtime(dotenv_path, override=True)
        reset_path_caches()
        prepare_for_launch()
        return _run_instance_with_pid(commands, config)
    finally:
        lock.release()


def _parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Launch JiuWenSwarm services (frontend/backend).",
    )

    # Basic start parameter: mode (optional, default all)
    parser.add_argument(
        "mode",
        nargs="?",
        default="all",
        choices=["all", "web", "app", "dev", "debug"],
        help=(
            "Start mode: all (default), web, app, dev, or debug. "
            "debug runs npm install + npm run build + uv sync, then starts the "
            "services in the background with output redirected to a timestamped "
            "logs/swarm-<timestamp>.log; stop it with 'jiuwenswarm-stop', and "
            "pass --skip-build to reuse the existing frontend build."
        ),
    )

    # Instance specification parameter
    parser.add_argument(
        "--name",
        metavar="<name>",
        help="Start a named instance from instances.yaml.",
    )

    # debug-mode only: reuse the existing frontend build
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help=(
            "debug mode only: skip 'npm install' + 'npm run build' and reuse the "
            "existing frontend/dist. Use when only Python code changed."
        ),
    )

    # Management function parameters (mutually exclusive group)
    management_group = parser.add_mutually_exclusive_group()
    management_group.add_argument(
        "--list",
        action="store_true",
        help="List all instances with their status.",
    )
    management_group.add_argument(
        "--status",
        metavar="<name>",
        help="Show status of a specific instance.",
    )
    management_group.add_argument(
        "--stop",
        metavar="<name>",
        help="Stop a running instance.",
    )
    management_group.add_argument(
        "--restart",
        metavar="<name>",
        help="Restart an instance (stop then start).",
    )

    return parser.parse_args()


def _validate_args(args: argparse.Namespace) -> int | None:
    """Validate argument combinations, return error code or None if valid."""
    # Management params are mutually exclusive with mode (handled by argparse)
    # --name is mutually exclusive with management params (handled by argparse)

    # Additional validation: --restart needs valid mode
    if args.restart and args.mode not in ("all", "app", "web"):
        logging.info(f"[start_services] ERROR: Invalid mode '{args.mode}' for --restart")
        return 1

    # debug mode always drives the default instance: it rebuilds the frontend
    # and syncs the repository, neither of which is per-instance state.
    if args.mode == "debug" and args.name:
        logging.info("[start_services] ERROR: 'debug' mode cannot be combined with --name")
        logging.info(
            "[start_services] Run 'jiuwenswarm-start debug' for the default instance, "
            f"or 'jiuwenswarm-start --name {args.name}' to start the named one."
        )
        return 1

    # --skip-build only means anything for the mode that builds the frontend.
    if args.skip_build and args.mode != "debug":
        logging.info("[start_services] ERROR: --skip-build only applies to 'debug' mode")
        logging.info("[start_services] Run 'jiuwenswarm-start debug --skip-build'.")
        return 1

    return None


def _dispatch_action(args: argparse.Namespace) -> int:
    """Dispatch action based on parsed arguments.

    A damaged ``instances.yaml`` is a normal configuration error for the
    instance commands; the loader already produces a user-facing message with
    fix suggestions, so print that instead of leaking a traceback.
    """
    error_code = _validate_args(args)
    if error_code is not None:
        return error_code
    try:
        return _dispatch_command(args)
    except InstancesYamlError as exc:
        logging.info(str(exc))
        return 1


def _dispatch_command(args: argparse.Namespace) -> int:
    """Run the validated action against the parsed arguments."""
    # --list: list all instances
    if args.list:
        return _action_list()

    # --status <name>: show specific instance status
    if args.status:
        return _action_status(args.status)

    # --stop <name>: stop specific instance
    if args.stop:
        return _action_stop(args.stop)

    # --restart <name>: restart specific instance
    if args.restart:
        return _action_restart(args.restart, args.mode)

    # debug: rebuild frontend + sync deps, then run the services in background
    if args.mode == "debug":
        from jiuwenswarm.debug_launcher import run_debug
        return run_debug(skip_build=args.skip_build)

    # --name <name>: start named instance
    if args.name:
        return _start_named_instance(args.name, args.mode)

    # Default: start default instance (existing behavior)
    return _run(args.mode)


def main() -> None:
    """CLI entry point."""
    signal.signal(signal.SIGTERM, signal.default_int_handler)

    # Configure logging here (inside the entry point, not at module import time)
    # so that ``--list``/``--status`` output and service-startup messages are
    # actually emitted. The root logger otherwise keeps its default WARNING
    # level and every ``logging.info`` call is silently dropped — the process
    # runs but nothing is printed to the terminal. Locating the call here
    # (rather than at module scope) also avoids import-time side effects on the
    # global logger configuration.
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)

    args = _parse_args()
    exit_code = _dispatch_action(args)
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
