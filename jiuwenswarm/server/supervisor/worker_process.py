# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Spawn and stop the Runtime Worker process."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from jiuwenswarm.common.python_process import (
    HEADLESS_PROCESS_ENV_VAR,
    resolve_python_command,
)
from jiuwenswarm.server.ipc.loopback import FrontLoopbackListener

logger = logging.getLogger(__name__)

# Per-pod IPC path. Enterprise home is a shared NFS volume, so a socket there
# is reused by the next Pod and the hello handshake never completes.
_ENTERPRISE_SOCKET_DIR = Path("/tmp/jiuwenswarm")


def _runtime_instance_token() -> str:
    """Pod/process discriminator for IPC endpoints on a shared workspace volume.

    Enterprise AgentServer Pods share one RWX PVC for workspace data. Without a
    Pod-local token they all derive the same ``runtime-<scope>.sock`` path, so a
    second Pod reattaches to the first Pod's resident Worker, times out on
    HELLO, never binds :8766, and stays 1/2 Ready. K8s sets ``HOSTNAME`` to the
    Pod name; ``JIUWENSWARM_RUNTIME_INSTANCE`` overrides when needed.
    """
    import hashlib

    instance = (
        os.environ.get("JIUWENSWARM_RUNTIME_INSTANCE", "").strip()
        or os.environ.get("HOSTNAME", "").strip()
    )
    if not instance:
        return ""
    return hashlib.sha256(instance.encode()).hexdigest()[:8]


def _make_runtime_dir(base: Path) -> Path:
    """Create a uid-owned 0o700 runtime dir for the fallback IPC socket."""
    directory = base / f"jiuwenswarm-runtime-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid():
        raise RuntimeError("Runtime IPC directory has an unexpected owner")
    directory.chmod(0o700)
    return directory


# After ``kill`` the process is gone on every supported platform; this cap
# only stops a stuck handle from holding Front's shutdown past its budget.
_KILL_WAIT_SECONDS = 1.0


def default_socket_path() -> str:
    override = os.environ.get("JIUWENSWARM_RUNTIME_SOCKET", "").strip()
    if override:
        return override
    # 函数级导入：单测按数据根重定向需 patch paths.get_user_workspace_dir 本名
    from jiuwenswarm.common.paths import get_run_dir
    from jiuwenswarm.server.supervisor.identity import deployment_scope

    suffix = "pipe" if os.name == "nt" else "sock"
    scope = deployment_scope()[:16]
    instance = _runtime_instance_token()
    sock_name = f"runtime-{scope}-{instance}.{suffix}" if instance else f"runtime-{scope}.{suffix}"
    path = get_run_dir() / sock_name
    if os.name != "nt" and len(os.fsencode(path)) >= 100:
        import tempfile

        directory = _make_runtime_dir(Path(tempfile.gettempdir()))
        path = directory / sock_name
        # macOS 的 tempfile.gettempdir() 解析为 /var/folders/<32>/T（约 49 字
        # 节），兜底路径自身仍会超过 AF_UNIX sun_path 预算，worker bind 时抛
        # "unix socket path is too long" 起不来。退回字面量 /tmp：bind 时内核
        # 解析符号链接，实际可用。
        if len(os.fsencode(path)) >= 100:
            directory = _make_runtime_dir(Path("/tmp"))
            path = directory / sock_name
    return str(path)


def legacy_socket_paths() -> list[str]:
    """Historical endpoints in this data scope; explicit overrides are isolated."""
    if os.environ.get("JIUWENSWARM_RUNTIME_SOCKET", "").strip():
        return []
    from jiuwenswarm.common.paths import get_run_dir

    suffix = "pipe" if os.name == "nt" else "sock"
    from jiuwenswarm.server.supervisor.identity import data_scope

    root = get_run_dir()
    instance = _runtime_instance_token()
    scoped = f"runtime-{data_scope()[:16]}-{instance}.{suffix}" if instance else f"runtime-{data_scope()[:16]}.{suffix}"
    paths = [
        str(root / scoped),
        str(root / f"runtime-{data_scope()[:16]}.{suffix}"),
        str(root / f"runtime-worker.{suffix}"),
    ]
    if os.name != "nt":
        import tempfile

        fallback = Path(tempfile.gettempdir()) / f"jiuwenswarm-runtime-{os.getuid()}"
        paths.extend([str(fallback / scoped), str(fallback / f"runtime-{data_scope()[:16]}.sock")])
    return list(dict.fromkeys(paths))


def build_worker_command(
    socket_path: str | None,
    *,
    host: str,
    port: int,
    stub: bool = False,
    stub_ready_delay: float = 0.0,
    stub_exit_on_request: bool = False,
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "jiuwenswarm.server.worker.main",
        "--host",
        host,
        "--port",
        str(port),
    ]
    if socket_path is not None:
        command.extend(["--socket", socket_path])
    if stub:
        command.append("--stub")
        command.extend(["--stub-ready-delay", str(stub_ready_delay)])
        if stub_exit_on_request:
            command.append("--stub-exit-on-request")
    return command


async def request_resident_worker_shutdown(socket_path: str, *, hello_timeout: float = 5.0) -> int | None:
    """Ask the Worker listening on ``socket_path`` to shut down.

    A Worker outlives the Front that spawned it, so stopping the service
    process tree leaves it running. This connects as a fresh supervisor,
    validates the Worker, sends ``shutdown``, and confirms process exit. The
    caller must stop every Front first; otherwise a Front supervisor would
    spawn a replacement Worker.

    Args:
        socket_path: Worker IPC endpoint, see ``default_socket_path``.
        hello_timeout: Total handshake/exit deadline; name retained for compatibility.

    Returns:
        The pid of the Worker asked to shut down, or ``None`` when no Worker
        is listening on the endpoint.

    Raises:
        RuntimeError: The endpoint answered with something other than a
            Worker hello.
    """
    from jiuwenswarm.server.supervisor.shutdown import shutdown_resident_worker

    result = await shutdown_resident_worker(timeout=hello_timeout, socket_path=socket_path)
    return result.get("pid")



class WorkerProcess:
    """A Worker subprocess owned by this supervisor."""

    def __init__(
        self,
        socket_path: str,
        *,
        host: str,
        port: int,
        stub: bool = False,
        stub_ready_delay: float = 0.0,
        stub_exit_on_request: bool = False,
        ipc_listener: FrontLoopbackListener | None = None,
        recorder: object = None,
    ) -> None:
        self.socket_path = socket_path
        self._host = host
        self._port = port
        self._stub = stub
        self._stub_ready_delay = stub_ready_delay
        self._stub_exit_on_request = stub_exit_on_request
        self._ipc_listener = ipc_listener
        self._recorder = recorder
        self._launch = uuid.uuid4().hex
        self._proc: subprocess.Popen[bytes] | None = None
        self.launch_identity: str | None = None
        from jiuwenswarm.server.worker.output_logs import worker_stderr_name

        configured_log_dir = os.environ.get("JIUWEN_WORKER_LOG_DIR")
        log_dir = Path(configured_log_dir) if configured_log_dir else Path(socket_path).parent / "worker-logs"
        self._stderr_path = log_dir / worker_stderr_name(uuid.uuid4().hex)
        self._diagnostic_path = log_dir / "latest-worker-error.log"

    @property
    def launch(self) -> str:
        """This run's opaque launch id (not the Worker instance id)."""
        return self._launch

    @property
    def stderr_path(self) -> Path:
        return self._stderr_path

    @property
    def diagnostic_path(self) -> Path:
        return self._diagnostic_path

    @property
    def pid(self) -> int | None:
        if self._proc is None:
            return None
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        if self._proc is None:
            return None
        return self._proc.poll()

    async def spawn(self) -> None:
        from jiuwenswarm.server.supervisor.identity import data_scope, launch_identity_payload
        from jiuwenswarm.server.supervisor.identity_probe import probe_identity
        from jiuwenswarm.server.worker.output_logs import STDERR_LOG_ENV, open_worker_stderr

        runtime_ipc = None
        observation = None
        if self._ipc_listener is not None:
            self.launch_identity, observation = await probe_identity()
            await self._ipc_listener.start(code_identity=self.launch_identity, data_scope=data_scope())
            runtime_ipc = self._ipc_listener.launch_payload()
        command = build_worker_command(
            self.socket_path if self._ipc_listener is None else None,
            host=self._host,
            port=self._port,
            stub=self._stub,
            stub_ready_delay=self._stub_ready_delay,
            stub_exit_on_request=self._stub_exit_on_request,
        )
        command.append("--identity-from-parent")
        logger.info("[Supervisor] spawning runtime worker: %s", " ".join(command))
        # Resident Workers outlive the Front. Attached Workers share its
        # process session and also stop on IPC EOF.
        handle = None
        try:
            self._stderr_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._diagnostic_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("[Supervisor] previous Worker diagnostic could not be cleared: %s", exc)
            worker_env = os.environ.copy()
            worker_env["JIUWEN_WORKER_DIAGNOSTIC_PATH"] = str(self._diagnostic_path)
            worker_env[STDERR_LOG_ENV] = str(self._stderr_path.resolve())
            command = resolve_python_command(command, worker_env)
            if self._recorder is not None:
                handle = self._recorder.start(
                    "worker.spawn",
                    level="event",
                    mono_start=time.monotonic_ns(),
                    attributes={"runtime.launch": self._launch},
                )
                span = getattr(handle, "span", None)
                if span is not None:
                    from jiuwenswarm.runtime_trace.recorder import (
                        format_traceparent,
                    )

                    traceparent = format_traceparent(span.get_span_context())
                    if traceparent:
                        # The Worker's startup root becomes a child of this spawn.
                        worker_env["TRACEPARENT"] = traceparent
            with open_worker_stderr(self._stderr_path) as stderr:
                creation_kwargs = (
                    {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
                    if os.name == "nt"
                    and worker_env.get(HEADLESS_PROCESS_ENV_VAR) == "1"
                    else {}
                )
                # Keep the resident Worker out of the launcher's console Ctrl+C.
                # The application owner retires it over IPC after Front detaches.
                if self._ipc_listener is None and sys.platform == "win32":
                    creation_kwargs["creationflags"] = (
                        creation_kwargs.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
                    )
                self._proc = subprocess.Popen(
                    command,
                    env=worker_env,
                    start_new_session=self._ipc_listener is None,
                    stdin=subprocess.PIPE,
                    stderr=stderr,
                    **creation_kwargs,
                )
        except BaseException as exc:
            if handle is not None:
                self._recorder.end(
                    handle,
                    "error",
                    attributes={"runtime.reason_code": "bring_up_failed"},
                )
            if isinstance(exc, OSError) and self._ipc_listener is not None:
                raise OSError(exc.errno, f"runtime_ipc=front_loopback stage=spawn errno={exc.errno}") from None
            raise
        if handle is not None:
            self._recorder.end(
                handle,
                "success",
                attributes={
                    "runtime.launch": self._launch,
                    "runtime.worker_pid": self.pid,
                },
            )
        try:
            # The child can import code while the private launch identity is
            # calculated. It cannot migrate configuration or execute yet.
            if runtime_ipc is None:
                self.launch_identity, observation = await probe_identity()
            payload = launch_identity_payload(
                self.launch_identity, source_observation=observation, runtime_ipc=runtime_ipc,
            )
            self._proc.stdin.write(payload)
            self._proc.stdin.close()
        except BaseException as exc:
            if self._proc.stdin is not None:
                try:
                    self._proc.stdin.close()
                except OSError:
                    logger.debug("[Supervisor] closing failed launch pipe", exc_info=True)
            await self.stop(timeout=5)
            if isinstance(exc, OSError) and self._ipc_listener is not None:
                raise OSError(exc.errno, f"runtime_ipc=front_loopback stage=launch-pipe errno={exc.errno}") from None
            raise
        logger.info(
            "[Supervisor] worker pid=%s stderr=%s diagnostic=%s",
            self.pid, self._stderr_path, self._diagnostic_path,
        )

    async def wait(self, *, timeout: float | None = None) -> int | None:
        """Return the exit code, or ``None`` when ``timeout`` elapses first."""
        proc = self._proc
        if proc is None:
            return 0
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            code = proc.poll()
            if code is not None:
                return code
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await asyncio.sleep(min(0.05, remaining))
            else:
                await asyncio.sleep(0.05)

    async def stop(self, *, timeout: float = 5.0) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        deadline = time.monotonic() + max(0.0, timeout)
        proc.terminate()
        grace = deadline - min(1.0, max(0.0, timeout) / 2)
        code = await self.wait(timeout=max(0.0, grace - time.monotonic()))
        if code is None:
            logger.warning("[Supervisor] worker did not exit after SIGTERM; killing")
            proc.kill()
            # The kill wait shares the caller's single budget; never open a new
            # one when SIGTERM already consumed it.
            remaining = deadline - time.monotonic()
            if remaining > 0:
                code = await self.wait(timeout=min(_KILL_WAIT_SECONDS, remaining))
            if code is None:
                logger.error(
                    "[Supervisor] worker pid=%s exit could not be observed "
                    "within the shutdown deadline",
                    getattr(proc, "pid", None),
                )
