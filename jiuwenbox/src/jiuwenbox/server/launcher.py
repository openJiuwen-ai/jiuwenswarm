# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""jiuwenbox server 启动器 (HTTP / UDS 二选一).

通过 ``[project.scripts] jiuwenbox-server = jiuwenbox.server.launcher:main`` 安装
后, 可直接 ``jiuwenbox-server`` 启动; 同时支持 ``python -m jiuwenbox.server.launcher``。
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Tuple, Union
from urllib.parse import urlparse

from jiuwenbox.logging_config import configure_logging, patch_uvicorn_logging

logger = logging.getLogger("jiuwenbox.server.launcher")

ENV_LISTEN = "JIUWENBOX_LISTEN"
ENV_UDS_PATH = "JIUWENBOX_UDS_PATH"
ENV_UDS_MODE = "JIUWENBOX_UDS_MODE"
# Owner read/write only. ``JIUWENBOX_UDS_MODE`` can still widen this.
DEFAULT_UDS_MODE = "0600"
# Mirrors ``app.ENV_SAVE_LOGS_DIR``; intentionally re-declared here to keep
# the launcher independent of the FastAPI app module (``main`` runs before
# anything imports ``jiuwenbox.server.app`` lazily inside ``uvicorn.run``).
ENV_SAVE_LOGS_DIR = "JIUWENBOX_SAVE_LOGS_DIR"
ENV_PERF_LOG = "JIUWENBOX_PERF_LOG"
_ENV_API_TOKEN_NAME = "JIUWENBOX_API_TOKEN"
DEFAULT_LISTEN = "http://0.0.0.0:8321"
# Parent supervisor waits on the server child and deletes leftover veths when
# the child is SIGKILL'd. Set to skip the fork (debug / already a child).
ENV_NO_SUPERVISOR = "JIUWENBOX_NO_SUPERVISOR"
ENV_SUPERVISOR_CHILD = "JIUWENBOX_SUPERVISOR_CHILD"
ENV_WORKER_BASE_PORT = "JIUWENBOX_WORKER_BASE_PORT"
DEFAULT_WORKER_BASE_PORT = 8330
# Router -> worker connections are opened at startup. The worker must keep
# them until the create burst, which can be a few minutes later.
_UPSTREAM_KEEPALIVE_SECONDS = 300
_ROUTER_BACKLOG = 2048
_PR_SET_PDEATHSIG = 1
_SUPERVISOR_POLL_SECONDS = 0.05

HttpSpec = Tuple[str, str, int]   # ("http", host, port)
UnixSpec = Tuple[str, str]        # ("unix", abs_socket_path)
ListenSpec = Union[HttpSpec, UnixSpec]


class ListenURIError(ValueError):
    """``JIUWENBOX_LISTEN`` URI 解析失败."""


def parse_listen(uri: str) -> ListenSpec:
    """把 ``http://host:port`` / ``unix:///abs/path`` 解析成结构化形式.

    Args:
        uri: 监听地址 URI. ``scheme`` 必须是 ``http`` 或 ``unix``;
            ``unix`` 路径必须是绝对路径 (以 ``/`` 起头), 否则不同 cwd 下行为
            不一致, 且 lifespan / Docker volume 一律按绝对路径处理。

    Returns:
        - HTTP: ``("http", host, port)``;
        - UDS:  ``("unix", absolute_socket_path)``.

    Raises:
        ListenURIError: scheme 未知 / HTTP 缺 host 或 port / UDS 路径相对。
    """
    if not uri:
        raise ListenURIError("listen URI is empty")

    parsed = urlparse(uri)
    scheme = (parsed.scheme or "").lower()

    if scheme == "http":
        host = parsed.hostname
        port = parsed.port
        if not host or port is None:
            raise ListenURIError(
                f"http listen URI requires host and port, got {uri!r}"
            )
        if not (1 <= port <= 65535):
            raise ListenURIError(
                f"http port out of range in {uri!r}: {port}"
            )
        return ("http", host, int(port))

    if scheme == "unix":
        # 三斜杠 ``unix:///tmp/jw.sock`` -> netloc="", path="/tmp/jw.sock";
        # 两斜杠 ``unix://tmp/jw.sock`` -> netloc="tmp", path="/jw.sock"
        # —— 后者绝对会把绝对路径切碎, 直接拒绝。
        if parsed.netloc:
            raise ListenURIError(
                f"unix listen URI must use three slashes (unix:///abs/path), "
                f"got {uri!r}"
            )
        path = parsed.path
        if not path or not path.startswith("/"):
            raise ListenURIError(
                f"unix listen URI requires absolute path, got {uri!r}"
            )
        # ``/`` 本身是目录, 不能 bind socket; 提前拒掉而不是把错误推给
        # uvicorn 的 bind() 报 EISDIR / EACCES。
        if path == "/" or path.endswith("/"):
            raise ListenURIError(
                f"unix listen URI must point to a socket file, not a directory: "
                f"{uri!r}"
            )
        return ("unix", path)

    raise ListenURIError(
        f"unknown listen URI scheme {scheme!r} in {uri!r}; "
        f"expected 'http' or 'unix'"
    )


def _prepare_uds(path: str) -> None:
    """UDS 监听前的 socket 文件预处理.

    - 父目录不存在时 ``mkdir -p`` (用 caller umask, 不主动放权)。
    - ``path`` 已存在时:
        * 是一个 socket 文件 -> ``unlink`` (典型场景: 上一次 server crash
          留下的 stale socket; 不清理会让 uvicorn 在 ``bind()`` 阶段
          ``EADDRINUSE``)。
        * 是普通文件 / 目录 / 其它 -> raise ``FileExistsError`` 拒绝静默
          覆盖, 防止误删用户数据。
    """
    sock_path = Path(path)
    parent = sock_path.parent
    if parent and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)

    if sock_path.exists() or sock_path.is_symlink():
        try:
            st = sock_path.lstat()
        except OSError as exc:
            raise FileExistsError(
                f"cannot stat existing path at {path!r}: {exc}"
            ) from exc
        if stat.S_ISSOCK(st.st_mode):
            try:
                sock_path.unlink()
            except OSError as exc:
                raise FileExistsError(
                    f"failed to unlink stale socket at {path!r}: {exc}"
                ) from exc
            logger.info("[launcher] removed stale socket %s", path)
        else:
            raise FileExistsError(
                f"refusing to listen on {path!r}: a non-socket file/dir "
                f"already exists; remove it manually if you really intend to."
            )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jiuwenbox-server",
        description=(
            "Launch the jiuwenbox HTTP management server over TCP or UDS. "
            "Listen address is controlled by --listen or the JIUWENBOX_LISTEN "
            f"environment variable; default is {DEFAULT_LISTEN}."
        ),
    )
    parser.add_argument(
        "--listen",
        default=None,
        help=(
            "Listen URI: 'http://host:port' or 'unix:///abs/socket/path'. "
            f"Falls back to ${ENV_LISTEN} env, then {DEFAULT_LISTEN}."
        ),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("JIUWENBOX_LOG_LEVEL", "info"),
        help="uvicorn log level (env JIUWENBOX_LOG_LEVEL, default 'info').",
    )
    parser.add_argument(
        "--save-logs",
        metavar="DIR",
        default=None,
        help=(
            "Persist the per-sandbox audit JSONL under DIR with a "
            "'{sandbox_id}-{timestamp}.audit.log' filename. "
            f"Falls back to ${ENV_SAVE_LOGS_DIR} env; unset means no "
            "log file is written at all (audit events stay only in the "
            "standard Python logger at DEBUG level). Raw daemon / "
            "background-exec stdout/stderr is never persisted; the "
            "audit log carries the truncated per-command stdout/stderr. "
            "The directory is created if missing; existing files are "
            "kept across boots."
        ),
    )
    parser.add_argument(
        "--api-token",
        default=None,
        help=(
            "Enable Bearer token authentication for all HTTP endpoints "
            f"(including /health and /mcp). Falls back to ${_ENV_API_TOKEN_NAME} "
            "env; unset means authentication is disabled."
        ),
    )
    parser.add_argument(
        "--perf",
        metavar="PERF_LOG",
        default=None,
        help=(
            "Append per-step sandbox create timings to PERF_LOG. "
            "Each line is 'start_ms<TAB>elapsed_ms<TAB>abs_ms<TAB>sandbox_id<TAB>step'. "
            f"Falls back to ${ENV_PERF_LOG}; unset means no timings are "
            "sampled or written."
        ),
    )
    parser.add_argument(
        "--cleanup-orphans",
        action="store_true",
        help=(
            "Delete leftover jiuwenbox veth interfaces (jwbH*/jwbS*), "
            "named netns (jbx-*), and sandbox cgroup dirs, then exit. "
            "Used after an ungraceful stop (SIGKILL / OOM / stop timeout) "
            "and by systemd ExecStopPost."
        ),
    )
    return parser


def _resolve_listen_uri(cli_value: str | None) -> str:
    if cli_value:
        return cli_value
    env_value = os.environ.get(ENV_LISTEN)
    if env_value:
        return env_value
    return DEFAULT_LISTEN


def _resolve_api_token(cli_value: str | None) -> str | None:
    raw = cli_value if cli_value else os.environ.get(_ENV_API_TOKEN_NAME)
    if not raw:
        return None
    token = raw.strip()
    return token or None


def _resolve_save_logs_dir(cli_value: str | None) -> str | None:
    """Pick CLI > env > unset; normalize to absolute path.

    We resolve to an absolute path here (not in app.lifespan) for two
    reasons: the launcher's CWD is more predictable than uvicorn's, and
    operators inspecting ``ps``/``env`` should see the real target dir,
    not a relative ``./logs`` whose meaning depends on where the server
    was started.
    """
    raw = cli_value if cli_value else os.environ.get(ENV_SAVE_LOGS_DIR)
    if not raw:
        return None
    return str(Path(raw).expanduser().resolve())


def _resolve_perf_log(cli_value: str | None) -> str | None:
    """Pick ``--perf`` over ``JIUWENBOX_PERF_LOG``; unset means no collection."""
    raw = cli_value if cli_value else os.environ.get(ENV_PERF_LOG)
    if not raw or not raw.strip():
        return None
    return str(Path(raw.strip()).expanduser().resolve())


def _cleanup_orphans_best_effort(reason: str) -> None:
    try:
        from jiuwenbox.supervisor.network import cleanup_orphaned_uplinks

        cleanup_orphaned_uplinks(reason=reason)
    except Exception:  # noqa: BLE001
        logger.exception("[launcher] orphan network cleanup (%s) failed", reason)
    try:
        from jiuwenbox.supervisor.cgroup import cleanup_orphaned_cgroups

        cleanup_orphaned_cgroups(reason=reason)
    except Exception:  # noqa: BLE001
        logger.exception("[launcher] orphan cgroup cleanup (%s) failed", reason)


def _set_parent_death_signal(signum: int, parent_pid: int) -> None:
    """Ask the kernel to SIGTERM this process if the supervisor parent dies.

    ``PR_SET_PDEATHSIG`` fires even when the parent is SIGKILL'd, which is the
    case we cannot handle with a Python ``try/finally`` in the parent.

    ``parent_pid`` is the ppid sampled immediately after ``fork``. In a
    container the supervisor itself is often PID 1, so ``getppid() == 1`` is
    the steady state and must not be treated as "parent already exited".
    """
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        ret = libc.prctl(_PR_SET_PDEATHSIG, int(signum), 0, 0, 0)
    except Exception:  # noqa: BLE001
        logger.warning("[launcher] PR_SET_PDEATHSIG failed", exc_info=True)
        return
    if ret != 0:
        logger.warning(
            "[launcher] PR_SET_PDEATHSIG returned %d (errno=%d)",
            ret,
            ctypes.get_errno(),
        )
        return
    # Race: parent died between fork() and prctl(), and this process was
    # reparented. Compare against the pid captured at fork, not against 1.
    if os.getppid() != parent_pid:
        logger.warning(
            "[launcher] supervisor parent %s already gone (ppid=%s); sending %s to self",
            parent_pid,
            os.getppid(),
            signum,
        )
        os.kill(os.getpid(), signum)


def _child_exit_code(status: int) -> int:
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 1


def _supervise_child(child_pid: int) -> int:
    """Wait for the server child; delete host veths as soon as it dies or we are asked to stop."""
    logger.info("[launcher] supervisor watching server pid=%d", child_pid)
    stop_requested = False

    def _on_stop(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        try:
            os.kill(child_pid, signal.SIGTERM)
        except ProcessLookupError:
            return

    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGINT, _on_stop)

    nics_dropped = False
    status = 0
    while True:
        if stop_requested and not nics_dropped:
            # Do this on the supervisor thread, not in the signal handler:
            # cleanup runs subprocesses and is not async-signal-safe.
            _cleanup_orphans_best_effort("supervisor-signal")
            nics_dropped = True
        try:
            waited, status = os.waitpid(child_pid, os.WNOHANG)
        except ChildProcessError:
            status = 0
            break
        if waited == child_pid:
            break
        time.sleep(_SUPERVISOR_POLL_SECONDS)

    _cleanup_orphans_best_effort("supervisor")
    code = _child_exit_code(status)
    logger.info("[launcher] server pid=%d exited status=%d; host uplinks reaped", child_pid, code)
    return code


def _die_with_parent() -> None:
    """Deliver SIGTERM to this worker if the router process dies."""
    if not sys.platform.startswith("linux"):
        return
    import ctypes

    ctypes.CDLL("libc.so.6", use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)


def build_worker_env(index: int, count: int, base_port: int, source: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for one worker. Pool size is split so the group total stays put."""
    from jiuwenbox.server.worker_router import split_count

    env = dict(os.environ if source is None else source)
    env["JIUWENBOX_WORKERS"] = "1"
    env["JIUWENBOX_WORKER_INDEX"] = str(index)
    env[ENV_LISTEN] = f"http://127.0.0.1:{base_port + index}"
    env[ENV_NO_SUPERVISOR] = "1"
    env["JIUWENBOX_SKIP_ORPHAN_NET_CLEANUP"] = "1"
    root = env.get("JIUWENBOX_HOME", "").strip()
    if not root:
        from jiuwenbox.server.workspace import _effective_user_home

        root = str(_effective_user_home() / ".jiuwenbox")
    env["JIUWENBOX_HOME"] = str(Path(root) / "workers" / str(index))
    for name in ("JIUWENBOX_WARM_POOL", "JIUWENBOX_WARM_POOL_WORKERS"):
        raw = env.get(name, "").strip()
        if not raw:
            continue
        try:
            total = int(raw)
        except ValueError:
            continue
        share = split_count(total, count, index)
        if name == "JIUWENBOX_WARM_POOL_WORKERS":
            share = max(1, share)
        env[name] = str(share)
    return env


def _worker_base_port() -> int:
    raw = os.environ.get(ENV_WORKER_BASE_PORT, "").strip()
    if not raw:
        return DEFAULT_WORKER_BASE_PORT
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_WORKER_BASE_PORT, raw)
        return DEFAULT_WORKER_BASE_PORT


def _chmod_public_uds(path: str) -> None:
    """Apply ``JIUWENBOX_UDS_MODE`` after bind. Default is owner-only ``0600``."""
    mode_str = os.environ.get(ENV_UDS_MODE, DEFAULT_UDS_MODE)
    try:
        mode_value = int(mode_str, 8)
    except ValueError as exc:
        logger.warning(
            "Ignoring invalid %s=%r (%s); socket %s keeps uvicorn permissions",
            ENV_UDS_MODE,
            mode_str,
            exc,
            path,
        )
        return
    try:
        os.chmod(path, mode_value)
    except OSError as exc:
        logger.warning("UDS chmod %s failed: %s", path, exc)
    else:
        logger.info("[launcher] socket %s chmod to %s", path, mode_str)


def _bind_public_socket(*, host: str, port: int, uds: str | None) -> socket.socket:
    """Bind the public listener. Children inherit this fd and all accept on it."""
    if uds:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # ``bind`` creates the inode as ``0666 & ~umask``. Force ``0600`` at
        # creation so the socket is never briefly group- or world-accessible.
        old_umask = os.umask(0o077)
        try:
            sock.bind(uds)
        except OSError:
            sock.close()
            raise
        finally:
            os.umask(old_umask)
        _chmod_public_uds(uds)
    else:
        family = socket.AF_INET6 if host and ":" in host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            raise
    sock.listen(_ROUTER_BACKLOG)
    sock.set_inheritable(True)
    return sock


def _serve_router(sock: socket.socket, log_level: str) -> None:
    """Run one router on an already-bound socket."""
    import uvicorn

    config = uvicorn.Config(
        "jiuwenbox.server.worker_router:router_app",
        factory=True,
        log_level=log_level,
        timeout_keep_alive=_UPSTREAM_KEEPALIVE_SECONDS,
        backlog=_ROUTER_BACKLOG,
    )
    uvicorn.Server(config).run(sockets=[sock])


def _router_child(index: int, sock: socket.socket, log_level: str) -> None:
    """Serve in the forked process. ``os._exit`` skips the parent's cleanup."""
    from jiuwenbox.server.worker_router import ENV_ROUTER_INDEX

    os.environ[ENV_ROUTER_INDEX] = str(index)
    _die_with_parent()
    code = 0
    try:
        _serve_router(sock, log_level)
    except Exception:
        logger.exception("[launcher] router process %s failed", index)
        code = 1
    # ``_exit`` skips the parent's atexit handlers. getattr avoids pylint W0212.
    getattr(os, "_exit")(code)


def _install_stop_signals(stop: threading.Event) -> None:
    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def _process_exit_code(status: int) -> int:
    """Turn a ``waitpid`` status into an exit code. A signal counts as failure."""
    try:
        return os.waitstatus_to_exitcode(status)
    except ValueError:
        return 1


def _wait_for_router_processes(pids: list[int], stop: threading.Event) -> int:
    """Block until every router exits or a stop signal arrives.

    Returns 1 when any router exits with a failure. A stop signal on its own
    leaves the result 0 so an operator shutdown is not reported as a crash.
    """
    pending = set(pids)
    failed = 0
    while pending and not stop.is_set():
        for pid in list(pending):
            try:
                ended, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pending.discard(pid)
                continue
            if ended:
                code = _process_exit_code(status)
                pending.discard(pid)
                if code != 0:
                    failed = 1
                    logger.error("[launcher] router process %s exited status=%s", pid, code)
                else:
                    logger.warning("[launcher] router process %s exited", pid)
        if pending and not stop.is_set():
            stop.wait(0.2)
    return failed


def _stop_router_processes(pids: list[int]) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 10
    live = set(pids)
    while live and time.monotonic() < deadline:
        for pid in list(live):
            try:
                ended, _status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                live.discard(pid)
                continue
            if ended:
                live.discard(pid)
        if live:
            time.sleep(0.05)
    for pid in live:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


def _stop_worker_processes(procs: list[subprocess.Popen[bytes]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def run_worker_group(log_level: str, *, host: str = "", port: int = 0, uds: str | None = None) -> int:
    """Listen on the public address and run one full server per worker.

    The public listener is HTTP or a Unix socket. This process forwards, or
    forks several router processes that share the listen socket. Each worker
    listens on its own localhost TCP port and has its own GIL. Workers skip
    the global veth sweep. This process removes leftovers once before they
    start and once after they stop.

    Router processes are forked before any thread starts. A thread left
    running across ``fork`` would be the only one copied into the child.
    """
    from jiuwenbox.models.sandbox import configured_worker_count
    from jiuwenbox.server.worker_router import ENV_ROUTER_PROCS, router_proc_count

    count = configured_worker_count()
    base_port = _worker_base_port()
    _cleanup_orphans_best_effort("workers-before-start")
    procs: list[subprocess.Popen[bytes]] = []
    stop = threading.Event()
    router_pids: list[int] = []

    def spawn(index: int) -> subprocess.Popen[bytes]:
        env = build_worker_env(index, count, base_port)
        logger.info(
            "[launcher] worker %s listening on %s with home %s",
            index,
            env[ENV_LISTEN],
            env["JIUWENBOX_HOME"],
        )
        return subprocess.Popen(
            [sys.executable, "-m", "jiuwenbox.server.launcher"],
            env=env,
            preexec_fn=_die_with_parent,
        )

    for index in range(count):
        procs.append(spawn(index))

    def watch() -> None:
        while not stop.wait(0.5):
            for index, proc in enumerate(procs):
                if proc.poll() is None:
                    continue
                logger.warning(
                    "[launcher] worker %s exited status=%s; restarting",
                    index,
                    proc.returncode,
                )
                procs[index] = spawn(index)

    router_count = router_proc_count()
    if router_count > 1 and not hasattr(os, "fork"):
        logger.warning("[launcher] fork() is unavailable; using one router process")
        router_count = 1
    os.environ[ENV_ROUTER_PROCS] = str(router_count)
    where = f"unix://{uds}" if uds else f"http://{host}:{port}"
    logger.info(
        "[launcher] routing %d workers on %s with %d router processes",
        count,
        where,
        router_count,
    )
    try:
        sock = _bind_public_socket(host=host, port=port, uds=uds)
    except OSError as exc:
        logger.error("[launcher] failed to bind %s: %s", where, exc)
        _stop_worker_processes(procs)
        _cleanup_orphans_best_effort("workers-after-stop")
        return 1

    if router_count == 1:
        watcher = threading.Thread(target=watch, name="jiuwenbox-worker-watch", daemon=True)
        watcher.start()
        status = 0
        try:
            _serve_router(sock, log_level)
        except Exception:
            logger.exception("[launcher] router process failed")
            status = 1
        finally:
            stop.set()
            _stop_worker_processes(procs)
            _cleanup_orphans_best_effort("workers-after-stop")
        return status

    for index in range(router_count):
        pid = os.fork()
        if pid == 0:
            _router_child(index, sock, log_level)
        router_pids.append(pid)
    sock.close()
    _install_stop_signals(stop)
    watcher = threading.Thread(target=watch, name="jiuwenbox-worker-watch", daemon=True)
    watcher.start()
    status = 1
    try:
        status = _wait_for_router_processes(router_pids, stop)
    finally:
        stop.set()
        _stop_router_processes(router_pids)
        _stop_worker_processes(procs)
        _cleanup_orphans_best_effort("workers-after-stop")
    return status


def _should_supervise() -> bool:
    if os.environ.get(ENV_NO_SUPERVISOR, "").strip():
        return False
    if os.environ.get(ENV_SUPERVISOR_CHILD, "").strip():
        return False
    if not hasattr(os, "fork"):
        return False
    return True


def _run_server(uvicorn_kwargs: dict) -> int:
    import uvicorn

    uvicorn.run("jiuwenbox.server.app:app", **uvicorn_kwargs)
    return 0


def main(argv: list[str] | None = None) -> int:
    """jiuwenbox-server CLI 入口.

    Returns:
        进程退出码; URI 非法直接 ``sys.exit(2)``。
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    log_level = getattr(logging, args.log_level.upper(), logging.INFO)
    configure_logging(level=log_level)

    if args.cleanup_orphans:
        from jiuwenbox.supervisor.cgroup import cleanup_orphaned_cgroups
        from jiuwenbox.supervisor.network import cleanup_orphaned_uplinks

        cleanup_orphaned_uplinks(reason="cli")
        cleanup_orphaned_cgroups(reason="cli")
        return 0

    # 启动期错误报告 (URI 解析 / uvicorn 导入 / UDS 文件冲突) 走 logger.error,
    # 而非 print(..., file=sys.stderr)。Python 的 ``logging.lastResort`` 在无
    # 自定义 handler 时会把 ERROR 级别消息写入 stderr, 与原 print 行为对齐;
    # 同时满足 G.LOG.02 (使用 logging 模块) 编码规范。
    raw_uri = _resolve_listen_uri(args.listen)
    try:
        spec = parse_listen(raw_uri)
    except ListenURIError as exc:
        logger.error("jiuwenbox-server: %s", exc)
        return 2

    # 把解析后的最终值塞回 env, 让 lifespan / 子模块都能看到一致的视图;
    # 即便用户没设 env 而是走了 --listen / 默认值, 后续也读得到。
    os.environ[ENV_LISTEN] = raw_uri

    # ``--save-logs`` 同样原则: 解析 + 落 env, app.lifespan 里只 ``os.environ.get``
    # 一处读取, 不必再做 CLI / env 优先级判定。未设置时把 env 也清掉,
    # 避免上一次启动残留干扰 (尤其本进程内多次调用 main 的测试场景)。
    save_logs_dir = _resolve_save_logs_dir(args.save_logs)
    if save_logs_dir:
        os.environ[ENV_SAVE_LOGS_DIR] = save_logs_dir
        logger.info("[launcher] sandbox logs will be saved under %s", save_logs_dir)
    else:
        os.environ.pop(ENV_SAVE_LOGS_DIR, None)

    perf_log = _resolve_perf_log(args.perf)
    if perf_log:
        os.environ[ENV_PERF_LOG] = perf_log
        logger.info("[launcher] per-step create timings will be appended to %s", perf_log)
    else:
        os.environ.pop(ENV_PERF_LOG, None)

    api_token = _resolve_api_token(args.api_token)
    if api_token:
        os.environ[_ENV_API_TOKEN_NAME] = api_token
        logger.info("[launcher] API authentication enabled")
    else:
        os.environ.pop(_ENV_API_TOKEN_NAME, None)

    try:
        import uvicorn  # noqa: F401  # 延迟导入: argparse / URI 校验失败时不必拖 uvicorn 进来
    except ImportError as exc:  # pragma: no cover - declared in pyproject
        logger.error("jiuwenbox-server: uvicorn is required (%s)", exc)
        return 3

    patch_uvicorn_logging()

    uvicorn_kwargs: dict = {"log_level": args.log_level}
    if os.environ.get("JIUWENBOX_WORKER_INDEX", "").strip():
        uvicorn_kwargs["timeout_keep_alive"] = _UPSTREAM_KEEPALIVE_SECONDS
    if spec[0] == "http":
        _, host, port = spec
        # 清掉残留的 UDS_PATH, 避免多次启动时 lifespan 读到陈旧值
        os.environ.pop(ENV_UDS_PATH, None)
        uvicorn_kwargs["host"] = host
        uvicorn_kwargs["port"] = port
        logger.info("[launcher] starting jiuwenbox on http://%s:%d", host, port)
    else:
        _, path = spec
        try:
            _prepare_uds(path)
        except FileExistsError as exc:
            logger.error("jiuwenbox-server: %s", exc)
            return 2
        os.environ[ENV_UDS_PATH] = path
        uvicorn_kwargs["uds"] = path
        logger.info("[launcher] starting jiuwenbox on unix://%s", path)

    from jiuwenbox.models.sandbox import configured_worker_count

    worker_count = configured_worker_count()
    if worker_count > 1 and spec[0] == "http":
        _, host, port = spec
        return run_worker_group(args.log_level, host=host, port=port)
    if worker_count > 1:
        _, path = spec
        return run_worker_group(args.log_level, uds=path)

    if _should_supervise():
        try:
            child_pid = os.fork()
        except OSError:
            logger.warning("[launcher] fork() failed; running without supervisor", exc_info=True)
            return _run_server(uvicorn_kwargs)
        if child_pid == 0:
            parent_pid = os.getppid()
            os.environ[ENV_SUPERVISOR_CHILD] = "1"
            _set_parent_death_signal(signal.SIGTERM, parent_pid)
            return _run_server(uvicorn_kwargs)
        return _supervise_child(child_pid)

    return _run_server(uvicorn_kwargs)


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())
