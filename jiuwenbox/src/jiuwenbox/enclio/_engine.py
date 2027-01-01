# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Async entry point and bounded protocol relay for the one-run supervisor."""

import asyncio
import functools
import json
import os
import platform
import socket
import time
import uuid
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path

from jiuwenbox.models.policy import SyscallPolicy
from jiuwenbox.supervisor.environment import build_process_env
from jiuwenbox.supervisor.seccomp import build_seccomp_filter
from jiuwenbox.supervisor.visible_proc import ensure_visible_proc

from ._filters import build_proxy_worker_guard_bpf, build_tool_worker_guard_bpf
from ._linux import (
    BOOTSTRAP_ENV, _BOOTSTRAP_LIMIT, anonymous_file, kill_pidfd, parent_death, pidfd_alive,
    receive_fd, receive_fds, send_fds, set_nonblocking, socket_pair,
)
from ._mounts import MountRootSnapshot, build_bwrap_args, build_bwrap_args_with_snapshot, verify_mount_roots
from ._policy import (
    CommandRequest, CompiledPlan, Deployment, FileOpRequest, RunResult, SandboxPolicy,
    compile_plan_from_snapshot, snapshot_command, snapshot_deployment, snapshot_file_op,
    snapshot_policy, validate_persistent_policy,
)
from ._protocol import (
    BwrapArgs, CommandPayload, INLINE_FRAME_MAX_BYTES, InstancePayload, NetworkPayload,
    PROTOCOL_VERSION, PersistentRequest, RunPayload, encode_instance_payload,
    encode_persistent_request, encode_run_payload,
)
from ._resources import RunResources

_BOOTSTRAP = """
# 纯标准库跳板：在导入 supervisor 之前先完成 fd 调包与路径设置。
# 1) 备份进程的 stdout/stderr（引擎的 PIPE 最终承载沙箱命令的输出，
#    由 supervisor 显式交给沙箱命令使用，见 _supervisor 的 main/stdout=self.stdout）。
# 2) 把自身 1/2 重定向到 /dev/null：避免任何意外输出混入命令输出、挤占输出预算。
# 3) BOOTSTRAP_ENV excludes PYTHONPATH; add the trusted package_root explicitly.
#    -I -S -B isolates from site-packages/.pth scans and avoids writing .pyc files.
import os
import sys

package = sys.argv.pop(1)
target_stdout, target_stderr = os.dup(1), os.dup(2)
null = os.open("/dev/null", os.O_WRONLY, mode=0o600)
os.dup2(null, 1)
os.dup2(null, 2)
os.close(null)
sys.path.insert(0, package)
from jiuwenbox.enclio._supervisor import main
main(target_stdout, target_stderr)
os._exit(0)
"""

_BOOTSTRAP_PERSISTENT = """
import os
import sys

package = sys.argv.pop(1)
null = os.open("/dev/null", os.O_RDWR, mode=0o600)
for fd in (0, 1, 2):
    os.dup2(null, fd)
if null > 2:
    os.close(null)
sys.path.insert(0, package)
from jiuwenbox.enclio._supervisor import main_persistent
main_persistent()
os._exit(0)
"""


class InstanceCoordinator:
    """Service-process-scoped resident physical instance capacity coordinator.

    Never holds any lock across async awaits (eliminating cross-sandbox ABBA
    deadlocks). Slots stay reserved from STARTING until confirmed ABSENT.
    """

    def __init__(self, max_instances: int = 8) -> None:
        if max_instances < 1:
            raise ValueError("max_instances must be >= 1")
        self._capacity = max_instances
        self._active = 0
        self._waiters: list[asyncio.Future[None]] = []

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def active(self) -> int:
        return self._active

    async def acquire(
        self,
        *,
        timeout: float | None = None,
        cancel: asyncio.Event | None = None,
    ) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            if cancel is not None and cancel.is_set():
                return False
            if self._active < self._capacity:
                self._active += 1
                return True
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            if remaining is not None and remaining <= 0:
                return False
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.append(waiter)
            cancel_task = asyncio.create_task(cancel.wait()) if cancel is not None else None
            try:
                wait_set = (waiter, cancel_task) if cancel_task is not None else (waiter,)
                done, _ = await asyncio.wait(wait_set, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                if cancel_task is not None and cancel_task in done:
                    return False
                if waiter not in done:
                    return False
            finally:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                if cancel_task is not None:
                    cancel_task.cancel()

    def release(self) -> None:
        if self._active <= 0:
            return
        self._active -= 1
        while self._waiters:
            waiter = self._waiters.pop(0)
            if not waiter.done():
                waiter.set_result(None)


@dataclass
class _PersistentInstance:
    generation_id: str
    instance_id: str
    plan_key: bytes | None
    plan: CompiledPlan
    mount_snapshot: MountRootSnapshot
    proc: asyncio.subprocess.Process
    supervisor_fd: int | None
    channel: socket.socket
    registry: socket.socket
    caller_fd: int
    resources: RunResources
    coordinator_claimed: bool = False
    destroy_task: asyncio.Task[bool] | None = None

    def roles_alive(self) -> bool:
        if self.proc.returncode is not None:
            return False
        if self.supervisor_fd is not None and not pidfd_alive(self.supervisor_fd):
            return False
        return all(pidfd_alive(fd) for fd in self.resources.tracked)


async def _recv_seqpacket_json(channel: socket.socket, max_bytes: int = 32 * 1024) -> dict | None:
    loop = asyncio.get_running_loop()
    while True:
        try:
            raw, extra = receive_fds(channel, max_bytes, max_fds=0)
        except BlockingIOError:
            ready = loop.create_future()

            def _readable() -> None:
                if not ready.done():
                    ready.set_result(None)

            loop.add_reader(channel.fileno(), _readable)
            try:
                await ready
            finally:
                loop.remove_reader(channel.fileno())
            continue
        if extra:
            raise ValueError("unexpected_control_fds")
        if not raw:
            return None
        return json.loads(raw)


async def _drain_pipe_fd(
    fd: int, output: bytearray, budget_state: list, control: socket.socket,
) -> None:
    """Drain non-blocking pipe FD with shared output budget across stdout & stderr."""
    loop = asyncio.get_running_loop()
    set_nonblocking(fd)
    try:
        while True:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                ready = loop.create_future()

                def _readable() -> None:
                    if not ready.done():
                        ready.set_result(None)

                loop.add_reader(fd, _readable)
                try:
                    await ready
                finally:
                    loop.remove_reader(fd)
                continue
            except InterruptedError:
                continue
            if not chunk:
                break
            remaining = budget_state[0]
            size = min(len(chunk), remaining)
            if size:
                output.extend(chunk[:size])
                budget_state[0] = remaining - size
            if size < len(chunk) and not budget_state[1]:
                budget_state[1] = True
                try:
                    send_fds(control, b'{"type":"OUTPUT_LIMIT"}')
                except OSError:
                    pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


async def _write_pipe_fd(fd: int, data: bytes) -> None:
    """Stream *data* into a non-blocking stdin pipe FD and close it cleanly."""
    loop = asyncio.get_running_loop()
    set_nonblocking(fd)
    view = memoryview(data)
    try:
        while view:
            try:
                written = os.write(fd, view[:65536])
            except BlockingIOError:
                ready = loop.create_future()

                def _writable() -> None:
                    if not ready.done():
                        ready.set_result(None)

                loop.add_writer(fd, _writable)
                try:
                    await ready
                finally:
                    loop.remove_writer(fd)
                continue
            except InterruptedError:
                continue
            except OSError:
                break
            if written <= 0:
                break
            view = view[written:]
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


async def _register_resources(channel: socket.socket, resources: RunResources) -> None:
    """Retain cleanup handles in the caller before allowing children to start."""
    loop = asyncio.get_running_loop()
    while True:
        try:
            packet = channel.recv(1, socket.MSG_PEEK)
        except BlockingIOError:
            ready = loop.create_future()

            def readable() -> None:
                if not ready.done():
                    ready.set_result(None)

            loop.add_reader(channel.fileno(), readable)
            try:
                await ready
            finally:
                loop.remove_reader(channel.fileno())
            continue
        if not packet:
            return
        if packet == b"R":
            channel.recv(1)
            accepted = resources.prepare_groups()
        elif packet in (b"T", b"V"):
            fd = receive_fd(channel, packet)
            if packet == b"T":
                resources.tracked.append(fd)
            elif resources.lifetime is None:
                resources.lifetime = fd
            else:
                os.close(fd)
                raise ValueError("duplicate_lifetime")
            accepted = True
        else:
            raise ValueError("invalid_resource_registration")
        await loop.sock_sendall(channel, b"A" if accepted else b"N")


class _Output:
    def __init__(self, maximum: int, control: socket.socket):
        self.remaining = maximum
        self.control = control
        self.exceeded = False

    async def drain(self, stream: asyncio.StreamReader, output: bytearray) -> None:
        while True:
            data = await stream.read(65536)
            if not data:
                break
            size = min(len(data), self.remaining)
            output.extend(data[:size])
            self.remaining -= size
            if size < len(data) and not self.exceeded:
                self.exceeded = True
                _notify(self.control, b"L")


def _notify(channel: socket.socket, value: bytes) -> None:
    try:
        channel.send(value, socket.MSG_DONTWAIT)
    except OSError:
        pass


async def _stdin(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        for offset in range(0, len(data), 65536):
            writer.write(data[offset:offset + 65536])
            await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        writer.close()


class _SupervisorTimeout(Exception):
    def __init__(self, reason: str, started: bool):
        self.reason = reason
        self.started = started


async def _read_result(
    channel: socket.socket, deadline: float | None, startup_deadline: float, cleanup: float,
    stop: asyncio.Event,
) -> tuple[dict, bool | None]:
    loop = asyncio.get_running_loop()
    started = False
    cancelled = asyncio.create_task(stop.wait())
    receive = asyncio.create_task(loop.sock_recv(channel, 16384))
    try:
        while True:
            end = deadline if started else min(startup_deadline, deadline or float("inf"))
            delay = None if end is None else max(0, end - time.monotonic()) + 0.05
            done, _ = await asyncio.wait(
                (receive, cancelled), timeout=delay, return_when=asyncio.FIRST_COMPLETED,
            )
            if receive in done:
                packet = receive.result()
                if packet != b"S":
                    return (json.loads(packet) if packet else {}), (True if started else None)
                started = True
                receive = asyncio.create_task(loop.sock_recv(channel, 16384))
                continue

            if cancelled in done:
                notification, reason = b"C", "cancelled"
            elif deadline is not None and time.monotonic() >= deadline:
                notification, reason = b"D", "timed_out"
            else:
                notification, reason = b"S", "setup_error"
            _notify(channel, notification)
            try:
                async with asyncio.timeout(cleanup + 0.5):
                    while True:
                        packet = await receive
                        if packet != b"S":
                            break
                        started = True
                        receive = asyncio.create_task(loop.sock_recv(channel, 16384))
            except TimeoutError as exc:
                raise _SupervisorTimeout(reason, started) from exc
            if not packet:
                raise _SupervisorTimeout(reason, started)
            return json.loads(packet), (True if started else None)
    finally:
        receive.cancel()
        cancelled.cancel()


def create_bpf_compiler():
    """Create a bounded compiler cache owned by one engine instance."""
    @functools.lru_cache(maxsize=64)
    def compile_filter(machine: str, policy_json: str, protect_daemon_signals: bool) -> str:
        return build_seccomp_filter(
            SyscallPolicy.model_validate_json(policy_json), protect_daemon_signals=protect_daemon_signals,
        ).hex()

    return compile_filter


class LiteSandboxEngine:
    """Execute argv in a new Linux sandbox and wait for cleanup on each call."""

    def __init__(
        self,
        deployment: Deployment,
        *,
        coordinator: InstanceCoordinator | None = None,
    ):
        package_root = str(Path(__file__).resolve().parents[2])
        self._deployment = snapshot_deployment(deployment, package_root)
        # Restricted hosts with masked /proc need a child-free witness mount
        # before bwrap can mount a fresh procfs; mirrors ProcessRuntime.
        if platform.system() == "Linux" and not self._deployment["allow_host_proc"]:
            ensure_visible_proc()
        # engine的最大并发数
        self._slots = asyncio.Semaphore(self._deployment["max_concurrent"])
        self._coordinator = coordinator or InstanceCoordinator(self._deployment["max_resident_instances"])
        self._cleanup_failed = False
        # Single-entry bounded cache for the latest immutable CompiledPlan.
        self._prepared_cache: tuple[bytes, CompiledPlan] | None = None
        # Abandoned mount-preparation threads that outlived a cancelled/timed-out
        # run; drained before any subsequent run touches backing_root.
        self._pending_mounts: set[asyncio.Task] = set()
        # The cache is local to one immutable deployment and compiler version.
        self._compile = create_bpf_compiler()
        # Persistent physical sandbox instance (None when ABSENT).
        self._instance: _PersistentInstance | None = None
        # Per-engine gate preventing concurrent run_persistent() calls from racing on
        # self._instance and inst.channel's event-loop reader.
        self._persistent_lock = asyncio.Lock()

    @property
    def has_live_instance(self) -> bool:
        return self._instance is not None and self._instance.roles_alive()

    @property
    def instance_id(self) -> str | None:
        return self._instance.instance_id if self._instance is not None else None

    def _reap_pending_mount(self, task: asyncio.Task) -> None:
        self._pending_mounts.discard(task)
        if not task.cancelled():
            # Retrieve exception so asyncio does not warn on abandoned mount tasks.
            task.exception()

    def _prepare_policy_with_key(self, policy: SandboxPolicy) -> tuple[bytes | None, CompiledPlan]:
        """Snapshot once and compile/cache the immutable policy plan with its exact key."""
        snap = snapshot_policy(policy, self._deployment)
        cached = self._prepared_cache
        if snap.key is not None and cached is not None and cached[0] == snap.key:
            return snap.key, cached[1]
        plan = compile_plan_from_snapshot(snap, self._deployment)
        if snap.key is not None:
            self._prepared_cache = (snap.key, plan)
        return snap.key, plan

    def prepare_policy(self, policy: SandboxPolicy) -> CompiledPlan:
        """Compile and cache the latest immutable policy plan for this engine."""
        return self._prepare_policy_with_key(policy)[1]

    def load_prepared_policy(self, key: bytes | None, plan: CompiledPlan) -> None:
        """Seed the policy cache with a pre-validated plan from the same deployment."""
        if key is not None:
            self._prepared_cache = (key, plan)

    def invalidate_policy_cache(self) -> None:
        """Drop the cached compiled policy without affecting cleanup fault state."""
        self._prepared_cache = None

    async def run(
        self,
        policy: SandboxPolicy,
        command: CommandRequest,
        *,
        cancel: asyncio.Event | None = None,
    ) -> RunResult:
        """Run an authorized policy. Cleanup failure takes precedence over cancellation."""
        start = time.monotonic()
        run_id = "lite-" + uuid.uuid4().hex
        if cancel is not None and cancel.is_set():
            return RunResult(run_id, "cancelled")
        try:
            plan = self.prepare_policy(policy)
        except (ValueError, TypeError, AttributeError, OverflowError):
            return RunResult(run_id, "invalid_policy", error_stage="policy", error_code="invalid_policy")
        try:
            request = snapshot_command(command, plan, self._deployment["max_input"])
        except (ValueError, TypeError, AttributeError, OverflowError):
            return RunResult(run_id, "invalid_request", error_stage="request", error_code="invalid_request")
        if platform.system() != "Linux":
            return RunResult(run_id, "setup_error", error_stage="platform", error_code="linux_required")
        deadline = None if command.timeout_seconds is None else start + command.timeout_seconds
        # Own a separate task from submission to reaping, including the window
        # where asyncio is still creating the supervisor subprocess.
        stop = asyncio.Event()
        worker = asyncio.create_task(self._limited(run_id, plan, request, command.stdin, deadline, stop))
        relay = asyncio.create_task(self._relay(cancel, stop)) if cancel is not None else None
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
            result = worker.result()
            if result.status == "cleanup_error" or not result.cleanup_complete:
                return result
            raise
        finally:
            if relay is not None:
                relay.cancel()

    @staticmethod
    async def _relay(cancel: asyncio.Event, stop: asyncio.Event) -> None:
        await cancel.wait()
        stop.set()

    async def _limited(
        self, run_id: str, plan: CompiledPlan, request: dict, data: bytes, deadline: float | None, stop: asyncio.Event,
    ) -> RunResult:
        claim = asyncio.create_task(self._slots.acquire())
        cancellation = asyncio.create_task(stop.wait())
        try:
            timeout = None if deadline is None else max(0, deadline - time.monotonic())
            await asyncio.wait((claim, cancellation), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if stop.is_set():
                return RunResult(run_id, "cancelled")
            if not claim.done() or deadline is not None and time.monotonic() >= deadline:
                return RunResult(run_id, "timed_out")
            if self._cleanup_failed:
                return RunResult(run_id, "setup_error", error_stage="engine", error_code="cleanup_required")
            startup_deadline = time.monotonic() + self._deployment["startup"]
            try:
                bpf = self._compile(platform.machine(), plan.syscall_json, False)
            except (OSError, ValueError):
                return RunResult(run_id, "setup_error", error_stage="seccomp", error_code="compile_failed")

            # If an earlier cancelled/timed-out run left a mount thread running,
            # wait for it to finish before touching backing_root again.
            if self._pending_mounts:
                drain_end = min(startup_deadline, deadline) if deadline is not None else startup_deadline
                pending_snapshot = tuple(self._pending_mounts)
                drain_wait = asyncio.create_task(
                    asyncio.wait(pending_snapshot, return_when=asyncio.ALL_COMPLETED),
                )
                drain_cancel = asyncio.create_task(stop.wait())
                try:
                    drain_timeout = max(0.0, drain_end - time.monotonic())
                    await asyncio.wait(
                        (drain_wait, drain_cancel),
                        timeout=drain_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    drain_cancel.cancel()
                    if not drain_wait.done():
                        drain_wait.cancel()
                if stop.is_set():
                    return RunResult(run_id, "cancelled")
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    return RunResult(run_id, "timed_out")
                if self._cleanup_failed:
                    return RunResult(run_id, "setup_error", error_stage="engine", error_code="cleanup_required")
                if self._pending_mounts or now >= startup_deadline:
                    return RunResult(run_id, "setup_error", error_stage="startup", error_code="startup_timeout")

            # Prepare dynamic mounts and render bwrap fragments off the event loop.
            # Bound preparation by the shared startup_deadline (and command deadline).
            # If the thread hangs past timeout/cancel, abandon it into _pending_mounts
            # so this run returns promptly while preventing later runs from overlapping
            # writes to backing_root until the thread exits.
            mount_task = asyncio.create_task(asyncio.to_thread(build_bwrap_args, self._deployment, plan))
            mount_cancel = asyncio.create_task(stop.wait())
            try:
                mount_end = min(startup_deadline, deadline) if deadline is not None else startup_deadline
                mount_timeout = max(0.0, mount_end - time.monotonic())
                await asyncio.wait(
                    (mount_task, mount_cancel),
                    timeout=mount_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                mount_cancel.cancel()
                if not mount_task.done():
                    self._pending_mounts.add(mount_task)
                    mount_task.add_done_callback(self._reap_pending_mount)
            if not mount_task.done():
                if stop.is_set():
                    return RunResult(run_id, "cancelled")
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    return RunResult(run_id, "timed_out")
                return RunResult(run_id, "setup_error", error_stage="startup", error_code="startup_timeout")
            mount_error: Exception | None = None
            bwrap_args: BwrapArgs | None = None
            try:
                bwrap_args = mount_task.result()
            except Exception as exc:
                mount_error = exc
            if stop.is_set():
                return RunResult(run_id, "cancelled")
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                return RunResult(run_id, "timed_out")
            if self._cleanup_failed:
                return RunResult(run_id, "setup_error", error_stage="engine", error_code="cleanup_required")
            remaining_startup = startup_deadline - now
            if remaining_startup <= 0:
                return RunResult(run_id, "setup_error", error_stage="startup", error_code="startup_timeout")
            if mount_error is not None or bwrap_args is None:
                return RunResult(run_id, "setup_error", error_stage="mounts", error_code="source_unavailable")

            environment = dict(plan.environment)
            service_env = build_process_env(environment)
            if "HOME" in service_env:
                environment["HOME"] = service_env["HOME"]
            payload = RunPayload(
                version=PROTOCOL_VERSION,
                run_id=run_id,
                startup=self._deployment["startup"],
                startup_deadline=startup_deadline,
                cleanup=self._deployment["cleanup"],
                deadline=deadline,
                identity=plan.identity,
                service_identity=(self._deployment["uid"], self._deployment["gid"]),
                bwrap=bwrap_args,
                limits=plan.limits,
                network=NetworkPayload(
                    mode=plan.mode,
                    endpoints=plan.endpoints,
                    rules_json=plan.rules_json,
                ),
                bpf=bpf,
                command=CommandPayload(
                    argv=tuple(request["argv"]),
                    cwd=request["cwd"],
                    env=tuple(sorted(request["env"].items())),
                ),
                environment=tuple(sorted(environment.items())),
            )
            result = await self._execute(payload, data, stop)
            if result.status == "cleanup_error" or not result.cleanup_complete:
                # Close admission before releasing the slot to any queued run.
                self._cleanup_failed = True
            return result
        finally:
            cancellation.cancel()
            if claim.done() and not claim.cancelled():
                self._slots.release()
            else:
                claim.cancel()

    async def _execute(self, payload: RunPayload, data: bytes, stop: asyncio.Event) -> RunResult:
        run_id = payload.run_id
        config = self._deployment
        startup_deadline = payload.startup_deadline
        raw_payload = json.dumps(encode_run_payload(payload)).encode()
        if len(raw_payload) > _BOOTSTRAP_LIMIT:
            return RunResult(run_id, "setup_error", error_stage="mounts", error_code="bootstrap_budget")
        try:
            with ExitStack() as stack:
                channel, child = map(stack.enter_context, socket_pair())
                registry, child_registry = map(stack.enter_context, socket_pair())
                resources = RunResources(run_id, payload.limits)
                stack.callback(resources.close)
                fd = anonymous_file(raw_payload)
                stack.callback(os.close, fd)
                # 把caller信息发给supervisor，让supervisor做死亡监听
                caller = os.pidfd_open(os.getpid())
                stack.callback(os.close, caller)
                channel.setblocking(False)
                registry.setblocking(False)
                if stop.is_set():
                    return RunResult(run_id, "cancelled")
                now = time.monotonic()
                if payload.deadline is not None and now >= payload.deadline:
                    return RunResult(run_id, "timed_out")
                if now >= startup_deadline:
                    return RunResult(run_id, "setup_error", error_stage="startup", error_code="startup_timeout")
                proc = await asyncio.create_subprocess_exec(
                    config["python"], "-I", "-S", "-B", "-c", _BOOTSTRAP, config["package_root"],
                    str(fd), str(child.fileno()), str(child_registry.fileno()), str(caller),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, cwd="/", env=BOOTSTRAP_ENV,
                    pass_fds=(fd, child.fileno(), child_registry.fileno(), caller), start_new_session=True,
                )
                child.close()
                child_registry.close()
                supervisor_fd = None
                if proc.returncode is None:
                    try:
                        candidate = os.pidfd_open(proc.pid)
                    except ProcessLookupError:
                        pass
                    else:
                        stack.callback(os.close, candidate)
                        if proc.returncode is None:
                            supervisor_fd = candidate
                outcome = await self._collect(
                    proc, supervisor_fd, channel, registry, resources, payload, data, startup_deadline, stop,
                )
                if not resources.close() and (outcome.status != "cleanup_error" or outcome.cleanup_complete):
                    outcome = replace(
                        outcome,
                        initial_status=outcome.initial_status or outcome.status,
                        status="cleanup_error",
                        cleanup_complete=False,
                        error_stage="cleanup",
                        error_code="cleanup_unconfirmed",
                    )
                return outcome
        except (OSError, ValueError, NotImplementedError):
            return RunResult(run_id, "setup_error", error_stage="supervisor", error_code="launch_failed")

    async def _collect(
        self, proc: asyncio.subprocess.Process, supervisor_fd: int | None,
        channel: socket.socket, registry: socket.socket, resources: RunResources,
        payload: RunPayload, data: bytes, startup_deadline: float, stop: asyncio.Event,
    ) -> RunResult:
        cleanup = self._deployment["cleanup"]
        stdout, stderr = bytearray(), bytearray()
        output = _Output(self._deployment["max_output"], channel)
        # 接收清理句柄
        registration = asyncio.create_task(_register_resources(registry, resources))
        outgoing = asyncio.create_task(_stdin(proc.stdin, data))
        # 持续读取 stdout/stderr，stdout/stderr传递路径bootstrap->supervisor->bwrap->沙箱init->工具
        drains = (asyncio.create_task(output.drain(proc.stdout, stdout)),
                  asyncio.create_task(output.drain(proc.stderr, stderr)))
        result, started = {}, None
        status = "setup_error"
        try:
            result, started = await _read_result(channel, payload.deadline, startup_deadline, cleanup, stop)
        except _SupervisorTimeout as exc:
            status, started = exc.reason, True if exc.started else None
            if supervisor_fd is not None:
                kill_pidfd(supervisor_fd)
        except (ValueError, OSError):
            if supervisor_fd is not None:
                kill_pidfd(supervisor_fd)
        finally:
            outgoing.cancel()
        protocol_complete = True
        try:
            async with asyncio.timeout(cleanup + 0.5):
                await registration
        except (OSError, ValueError):
            protocol_complete = False
            registration.cancel()
            if supervisor_fd is not None:
                kill_pidfd(supervisor_fd)
        finally:
            await asyncio.gather(registration, outgoing, return_exceptions=True)

        # cleanup() has its own monotonic budget. Await its worker to finish
        # before closing the pidfds, even when the control protocol failed.
        try:
            clean = await asyncio.to_thread(resources.cleanup, cleanup)
        except Exception:
            clean = False
        if not result:
            result = {
                "status": status,
                "command_started": started, "cleanup_complete": clean,
                "error_stage": "supervisor", "error_code": "supervisor_interrupted",
            }
        if not clean or not protocol_complete:
            result = {
                **result, "initial_status": result.get("initial_status") or result["status"],
                "status": "cleanup_error", "cleanup_complete": False,
                "error_stage": "cleanup", "error_code": "cleanup_unconfirmed",
            }
        try:
            async with asyncio.timeout(cleanup + 0.5):
                await asyncio.gather(*drains, proc.wait())
        except OSError:
            if supervisor_fd is not None:
                kill_pidfd(supervisor_fd)
            for task in drains:
                task.cancel()
            await asyncio.gather(*drains, return_exceptions=True)
            result = {
                **result, "status": "cleanup_error", "cleanup_complete": False,
                "initial_status": result.get("initial_status") or result.get("status"),
                "error_stage": "cleanup", "error_code": "cleanup_unconfirmed",
            }
        outcome = RunResult(payload.run_id, stdout=bytes(stdout), stderr=bytes(stderr), **result)
        if output.exceeded and outcome.status in ("exited", "signalled"):
            return replace(outcome, status="resource_limit", limit_reason="output",
                           error_stage="output", error_code="output_limit")
        return outcome

    # ------------------------------------------------------------------ #
    # Persistent zero-privilege sandbox lifecycle (start / run / close)
    # ------------------------------------------------------------------ #

    async def _destroy_instance_impl(
        self,
        inst: _PersistentInstance,
        *,
        graceful: bool = True,
        timeout: float | None = None,
    ) -> bool:
        """Independently tear down a persistent physical instance and confirm cleanup."""
        budget = self._deployment["cleanup"] if timeout is None else min(timeout, self._deployment["cleanup"])
        if graceful and inst.proc.returncode is None:
            try:
                send_fds(inst.channel, b'{"type":"DESTROY_INSTANCE"}')
            except OSError:
                pass
            try:
                async with asyncio.timeout(budget + 0.5):
                    await _recv_seqpacket_json(inst.channel)
            except (OSError, ValueError):
                pass

        if inst.proc.returncode is None:
            if inst.supervisor_fd is not None:
                try:
                    kill_pidfd(inst.supervisor_fd)
                except OSError:
                    pass
            else:
                try:
                    inst.proc.kill()
                except ProcessLookupError:
                    pass
                except OSError:
                    pass

        try:
            clean = await asyncio.to_thread(inst.resources.cleanup, budget)
        except Exception:
            clean = False

        try:
            async with asyncio.timeout(budget + 0.5):
                await inst.proc.wait()
        except OSError:
            clean = False
            if inst.supervisor_fd is not None:
                try:
                    kill_pidfd(inst.supervisor_fd)
                except OSError:
                    pass
            else:
                try:
                    inst.proc.kill()
                except OSError:
                    pass

        proc_gone = inst.proc.returncode is not None
        closed_ok = True
        if clean and proc_gone:
            closed_ok = inst.resources.close()
            for sock in (inst.channel, inst.registry):
                try:
                    sock.close()
                except OSError:
                    pass
            for fd in (inst.supervisor_fd, inst.caller_fd):
                if fd is not None and fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            inst.supervisor_fd = None
            inst.caller_fd = -1

        confirmed = bool(clean and closed_ok and proc_gone)
        if confirmed:
            if self._instance is inst:
                self._instance = None
            if inst.coordinator_claimed:
                inst.coordinator_claimed = False
                self._coordinator.release()
        else:
            self._cleanup_failed = True
        return confirmed

    async def _destroy_instance(
        self,
        inst: _PersistentInstance,
        *,
        graceful: bool = True,
        timeout: float | None = None,
    ) -> bool:
        """Cancellation-safe single-flight wrapper around instance teardown."""
        task = inst.destroy_task
        failed_prev = task is not None and task.done() and not task.cancelled()
        if task is None or (failed_prev and not task.result()):
            task = asyncio.create_task(
                self._destroy_instance_impl(inst, graceful=graceful, timeout=timeout),
            )
            inst.destroy_task = task
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        confirmed = task.result()
        if cancelled:
            raise asyncio.CancelledError()
        return confirmed

    async def close_instance(self, *, timeout: float | None = None) -> bool:
        """Idempotently destroy any active physical instance and drain pending mounts."""
        budget = self._deployment["cleanup"] if timeout is None else min(timeout, self._deployment["cleanup"])
        deadline = time.monotonic() + max(0.0, budget)
        inst = self._instance
        confirmed = True
        if inst is not None:
            confirmed = await self._destroy_instance(inst, graceful=True, timeout=budget)
        if self._pending_mounts:
            try:
                await self._drain_pending_mounts(deadline, None)
            except TimeoutError:
                return False
        return confirmed and not self._cleanup_failed and not self._pending_mounts

    async def _drain_pending_mounts(
        self,
        deadline: float,
        cancel: asyncio.Event | None,
    ) -> None:
        """Wait for any abandoned mount threads to exit before touching backing_root."""
        if not self._pending_mounts:
            return
        pending_snapshot = tuple(self._pending_mounts)
        drain_wait = asyncio.create_task(
            asyncio.wait(pending_snapshot, return_when=asyncio.ALL_COMPLETED),
        )
        cancel_wait = asyncio.create_task(cancel.wait()) if cancel is not None else None
        try:
            wait_set = (drain_wait, cancel_wait) if cancel_wait is not None else (drain_wait,)
            done, _ = await asyncio.wait(
                wait_set,
                timeout=max(0.0, deadline - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_wait is not None and cancel_wait in done:
                raise asyncio.CancelledError()
            if drain_wait not in done:
                raise TimeoutError("startup_timeout")
        finally:
            if cancel_wait is not None:
                cancel_wait.cancel()
            if not drain_wait.done():
                drain_wait.cancel()

    async def start_instance(
        self,
        policy: SandboxPolicy,
        generation_id: str,
        *,
        cancel: asyncio.Event | None = None,
        deadline: float | None = None,
        _prepared: tuple[bytes | None, CompiledPlan] | None = None,
    ) -> str:
        """Create and initialize a persistent physical sandbox instance until READY."""
        if self._cleanup_failed:
            raise RuntimeError("cleanup_required")
        if platform.system() != "Linux":
            raise RuntimeError("linux_required")
        if cancel is not None and cancel.is_set():
            raise asyncio.CancelledError()

        if _prepared is not None:
            plan_key, plan = _prepared
        else:
            plan_key, plan = self._prepare_policy_with_key(policy)
        validate_persistent_policy(policy, plan)

        # Ensure any previous instance on this engine is cleanly reclaimed first.
        if self._instance is not None:
            if not await self.close_instance():
                raise RuntimeError("cleanup_unconfirmed")

        startup_deadline = time.monotonic() + self._deployment["startup"]
        if deadline is not None:
            startup_deadline = min(startup_deadline, deadline)

        wait_budget = max(0.0, startup_deadline - time.monotonic())
        claimed = await self._coordinator.acquire(timeout=wait_budget, cancel=cancel)
        if not claimed:
            if cancel is not None and cancel.is_set():
                raise asyncio.CancelledError()
            raise TimeoutError("resident_instance_capacity_exhausted")

        inst: _PersistentInstance | None = None
        try:
            machine = platform.machine()
            base_bpf = self._compile(machine, plan.syscall_json, False)
            worker_bpf = build_tool_worker_guard_bpf(machine).hex()
            proxy_worker_bpf = (
                build_proxy_worker_guard_bpf(machine=machine).hex()
                if plan.mode == "isolated" else ""
            )

            # Drain any abandoned mount threads before touching backing_root, then
            # run mount preparation under _pending_mounts tracking so timeout/cancel
            # never leaves an untracked writer racing with the next generation.
            await self._drain_pending_mounts(startup_deadline, cancel)
            mount_task = asyncio.create_task(
                asyncio.to_thread(build_bwrap_args_with_snapshot, self._deployment, plan),
            )
            mount_cancel = asyncio.create_task(cancel.wait()) if cancel is not None else None
            try:
                wait_set = (mount_task, mount_cancel) if mount_cancel is not None else (mount_task,)
                done, _ = await asyncio.wait(
                    wait_set,
                    timeout=max(0.0, startup_deadline - time.monotonic()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if mount_cancel is not None and mount_cancel in done:
                    raise asyncio.CancelledError()
                if mount_task not in done:
                    raise TimeoutError("startup_timeout")
                bwrap_args, mount_snapshot = mount_task.result()
            finally:
                if mount_cancel is not None:
                    mount_cancel.cancel()
                if not mount_task.done():
                    self._pending_mounts.add(mount_task)
                    mount_task.add_done_callback(self._reap_pending_mount)

            environment = dict(plan.environment)
            service_env = build_process_env(environment)
            if "HOME" in service_env:
                environment["HOME"] = service_env["HOME"]

            instance_id = "inst-" + uuid.uuid4().hex
            payload = InstancePayload(
                version=PROTOCOL_VERSION,
                generation_id=generation_id,
                instance_id=instance_id,
                startup=self._deployment["startup"],
                startup_deadline=startup_deadline,
                cleanup=self._deployment["cleanup"],
                identity=plan.identity,
                service_identity=(self._deployment["uid"], self._deployment["gid"]),
                bwrap=bwrap_args,
                limits=plan.limits,
                network=NetworkPayload(
                    mode=plan.mode,
                    endpoints=plan.endpoints,
                    rules_json=plan.rules_json,
                ),
                bpf=base_bpf,
                worker_bpf=worker_bpf,
                proxy_worker_bpf=proxy_worker_bpf,
                environment=tuple(sorted(environment.items())),
            )
            raw_payload = json.dumps(encode_instance_payload(payload)).encode()
            if len(raw_payload) > _BOOTSTRAP_LIMIT:
                raise ValueError("bootstrap_budget")

            channel, child = socket_pair()
            registry, child_registry = socket_pair()
            bootstrap_fd = -1
            caller_fd = -1
            try:
                bootstrap_fd = anonymous_file(raw_payload)
                caller_fd = os.pidfd_open(os.getpid())
                set_nonblocking(channel.fileno())
                set_nonblocking(registry.fileno())
                resources = RunResources(instance_id, plan.limits)

                parent_pid = os.getpid()

                def _arm_pdeathsig() -> None:
                    parent_death(parent_pid)

                try:
                    # Spawn persistent Supervisor directly on the long-lived event loop thread
                    # so PR_SET_PDEATHSIG binds to the stable service thread.
                    proc = await asyncio.create_subprocess_exec(
                        self._deployment["python"], "-I", "-S", "-B", "-c", _BOOTSTRAP_PERSISTENT,
                        self._deployment["package_root"],
                        str(bootstrap_fd), str(child.fileno()), str(child_registry.fileno()), str(caller_fd),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        cwd="/",
                        env=BOOTSTRAP_ENV,
                        pass_fds=(bootstrap_fd, child.fileno(), child_registry.fileno(), caller_fd),
                        start_new_session=True,
                        preexec_fn=_arm_pdeathsig,
                    )
                finally:
                    child.close()
                    child_registry.close()
                    if bootstrap_fd >= 0:
                        os.close(bootstrap_fd)
                        bootstrap_fd = -1

                # Immediately take ownership of the spawned Supervisor so any subsequent
                # failure (including pidfd_open EMFILE) tears it down and confirms cleanup.
                inst = _PersistentInstance(
                    generation_id=generation_id,
                    instance_id=instance_id,
                    plan_key=plan_key,
                    plan=plan,
                    mount_snapshot=mount_snapshot,
                    proc=proc,
                    supervisor_fd=None,
                    channel=channel,
                    registry=registry,
                    caller_fd=caller_fd,
                    resources=resources,
                    coordinator_claimed=True,
                )

                if proc.returncode is None:
                    try:
                        candidate = os.pidfd_open(proc.pid)
                    except ProcessLookupError:
                        pass
                    else:
                        if proc.returncode is None:
                            inst.supervisor_fd = candidate
                        else:
                            os.close(candidate)
            except BaseException:
                if inst is None:
                    for sock in (channel, child, registry, child_registry):
                        try:
                            sock.close()
                        except OSError:
                            pass
                    for fd in (bootstrap_fd, caller_fd):
                        if fd >= 0:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                raise

            # Concurrently accept instance-level pidfd/lifetime registrations until INSTANCE_READY.
            reg_task = asyncio.create_task(_register_resources(registry, resources))
            ready_task = asyncio.create_task(_recv_seqpacket_json(channel))
            cancel_task = asyncio.create_task(cancel.wait()) if cancel is not None else None
            try:
                wait_tasks = (ready_task, reg_task, cancel_task) if cancel_task is not None else (ready_task, reg_task)
                while True:
                    remaining = startup_deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("startup_timeout")
                    done, _ = await asyncio.wait(wait_tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                    if not done:
                        raise TimeoutError("startup_timeout")
                    if cancel_task is not None and cancel_task in done:
                        raise asyncio.CancelledError()
                    if ready_task in done:
                        msg = ready_task.result()
                        if not msg or msg.get("type") != "INSTANCE_READY" or msg.get("instance_id") != instance_id:
                            code = (msg or {}).get("error_code") or "instance_startup_failed"
                            raise RuntimeError(str(code))
                        break
                    if reg_task in done:
                        # Registration channel closed unexpectedly before INSTANCE_READY.
                        reg_task.result()
                        raise RuntimeError("registration_interrupted")
            finally:
                reg_task.cancel()
                ready_task.cancel()
                if cancel_task is not None:
                    cancel_task.cancel()
                await asyncio.gather(
                    reg_task, ready_task,
                    *([] if cancel_task is None else [cancel_task]),
                    return_exceptions=True,
                )

            self._instance = inst
            return instance_id
        except BaseException:
            if inst is not None:
                await self._destroy_instance(inst, graceful=False)
            elif claimed:
                self._coordinator.release()
            raise

    async def run_persistent(
        self,
        policy: SandboxPolicy,
        generation_id: str,
        *,
        command: CommandRequest | None = None,
        file_op: FileOpRequest | None = None,
        cancel: asyncio.Event | None = None,
    ) -> RunResult:
        """Execute one command or native file op on the persistent physical instance."""
        start = time.monotonic()
        run_id = "lite-" + uuid.uuid4().hex
        if (command is None) == (file_op is None):
            return RunResult(run_id, "invalid_request", error_stage="request", error_code="invalid_request")
        if cancel is not None and cancel.is_set():
            return RunResult(run_id, "cancelled")
        if self._cleanup_failed:
            return RunResult(run_id, "setup_error", error_stage="engine", error_code="cleanup_required")
        if platform.system() != "Linux":
            return RunResult(run_id, "setup_error", error_stage="platform", error_code="linux_required")

        try:
            plan_key, plan = self._prepare_policy_with_key(policy)
            validate_persistent_policy(policy, plan)
        except (ValueError, TypeError, AttributeError, OverflowError):
            return RunResult(run_id, "invalid_policy", error_stage="policy", error_code="invalid_policy")

        stdin_data = b""
        if command is not None:
            try:
                cmd_dict = snapshot_command(command, plan, self._deployment["max_input"])
            except (ValueError, TypeError, AttributeError, OverflowError):
                return RunResult(run_id, "invalid_request", error_stage="request", error_code="invalid_request")
            operation = "exec"
            timeout_sec = command.timeout_seconds
            stdin_data = command.stdin
            cmd_payload = CommandPayload(
                argv=tuple(cmd_dict["argv"]),
                cwd=cmd_dict["cwd"],
                env=tuple(sorted(cmd_dict["env"].items())),
            )
            file_payload = None
        else:
            try:
                file_payload = snapshot_file_op(file_op, self._deployment["max_input"], self._deployment["max_output"])
            except (ValueError, TypeError, AttributeError, OverflowError):
                return RunResult(run_id, "invalid_request", error_stage="request", error_code="invalid_request")
            operation = file_op.operation
            timeout_sec = (
                file_op.timeout_seconds
                if file_op.timeout_seconds is not None
                else self._deployment["file_op_timeout"]
            )
            stdin_data = file_op.content if operation == "write_file" else b""
            cmd_payload = None

        deadline = None if timeout_sec is None else start + timeout_sec
        stop = asyncio.Event()
        target = (policy, plan_key, plan, generation_id)
        req_spec = (operation, cmd_payload, file_payload, stdin_data)
        worker = asyncio.create_task(
            self._run_persistent_guarded(run_id, target, req_spec, deadline, stop)
        )
        relay = asyncio.create_task(self._relay(cancel, stop)) if cancel is not None else None
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
            result = worker.result()
            if result.status == "cleanup_error" or not result.cleanup_complete:
                return result
            raise
        finally:
            if relay is not None:
                relay.cancel()

    @staticmethod
    def _instance_reusable(
        inst: _PersistentInstance | None,
        generation_id: str,
        plan_key: bytes | None,
    ) -> bool:
        if inst is None or inst.generation_id != generation_id:
            return False
        if inst.plan_key is None or plan_key is None or inst.plan_key != plan_key:
            return False
        return inst.roles_alive() and verify_mount_roots(inst.mount_snapshot)

    async def _run_persistent_guarded(
        self,
        run_id: str,
        target: tuple[SandboxPolicy, bytes | None, CompiledPlan, str],
        req_spec: tuple[str, CommandPayload | None, dict | None, bytes],
        deadline: float | None,
        stop: asyncio.Event,
    ) -> RunResult:
        claim = asyncio.create_task(self._persistent_lock.acquire())
        cancellation = asyncio.create_task(stop.wait())
        locked = False
        try:
            timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
            await asyncio.wait((claim, cancellation), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            locked = claim.done() and not claim.cancelled()
            if stop.is_set():
                return RunResult(run_id, "cancelled")
            if not locked or (deadline is not None and time.monotonic() >= deadline):
                return RunResult(run_id, "timed_out")
            if self._cleanup_failed:
                return RunResult(run_id, "setup_error", error_stage="engine", error_code="cleanup_required")
            return await self._run_persistent_locked(run_id, target, req_spec, deadline, stop)
        finally:
            cancellation.cancel()
            if locked:
                self._persistent_lock.release()
            else:
                claim.cancel()
                try:
                    await claim
                except asyncio.CancelledError:
                    pass
                else:
                    self._persistent_lock.release()

    async def _run_persistent_locked(
        self,
        run_id: str,
        target: tuple[SandboxPolicy, bytes | None, CompiledPlan, str],
        req_spec: tuple[str, CommandPayload | None, dict | None, bytes],
        deadline: float | None,
        stop: asyncio.Event,
    ) -> RunResult:
        policy, plan_key, plan, generation_id = target
        operation, cmd_payload, file_payload, stdin_data = req_spec
        inst = self._instance
        need_rebuild = not self._instance_reusable(inst, generation_id, plan_key)

        if need_rebuild:
            if inst is not None:
                if not await self._destroy_instance(inst, graceful=True):
                    return RunResult(
                        run_id, "cleanup_error", command_started=False, cleanup_complete=False,
                        error_stage="cleanup", error_code="cleanup_unconfirmed",
                    )
            try:
                await self.start_instance(
                    policy, generation_id, cancel=stop, deadline=deadline, _prepared=(plan_key, plan),
                )
            except asyncio.CancelledError:
                if self._cleanup_failed:
                    return RunResult(
                        run_id, "cleanup_error", command_started=False, cleanup_complete=False,
                        error_stage="cleanup", error_code="cleanup_unconfirmed", initial_status="cancelled",
                    )
                return RunResult(run_id, "cancelled")
            except TimeoutError:
                if self._cleanup_failed:
                    return RunResult(
                        run_id, "cleanup_error", command_started=False, cleanup_complete=False,
                        error_stage="cleanup", error_code="cleanup_unconfirmed", initial_status="timed_out",
                    )
                if deadline is not None and time.monotonic() >= deadline:
                    return RunResult(run_id, "timed_out")
                return RunResult(run_id, "setup_error", error_stage="startup", error_code="startup_timeout")
            except Exception as exc:
                if self._cleanup_failed:
                    return RunResult(
                        run_id, "cleanup_error", command_started=False, cleanup_complete=False,
                        error_stage="cleanup", error_code="cleanup_unconfirmed", initial_status="setup_error",
                    )
                return RunResult(run_id, "setup_error", error_stage="instance", error_code=str(exc) or "launch_failed")
            inst = self._instance
            if inst is None:
                return RunResult(run_id, "setup_error", error_stage="instance", error_code="launch_failed")

        req = PersistentRequest(
            version=PROTOCOL_VERSION,
            generation_id=generation_id,
            instance_id=inst.instance_id,
            run_id=run_id,
            operation=operation,
            deadline=deadline,
            command=cmd_payload,
            file_op=file_payload,
        )
        encoded_req = encode_persistent_request(req)
        req_bytes = json.dumps(encoded_req, separators=(",", ":")).encode("utf-8")
        has_stdin = operation in ("exec", "write_file")
        use_memfd = len(req_bytes) > INLINE_FRAME_MAX_BYTES

        if stop.is_set():
            return RunResult(run_id, "cancelled")
        if deadline is not None and time.monotonic() >= deadline:
            return RunResult(run_id, "timed_out")

        stdout_r, stdout_w = os.pipe2(os.O_CLOEXEC)
        stderr_r, stderr_w = os.pipe2(os.O_CLOEXEC)
        stdin_r, stdin_w = os.pipe2(os.O_CLOEXEC) if has_stdin else (-1, -1)
        payload_fd = -1
        handed_off = False
        try:
            if use_memfd:
                payload_fd = anonymous_file(req_bytes)
                header = {
                    "type": "RUN",
                    "run_id": run_id,
                    "operation": operation,
                    "deadline": deadline,
                    "memfd": True,
                    "has_stdin": has_stdin,
                }
                send_list = [payload_fd]
            else:
                header = {
                    "type": "RUN",
                    "run_id": run_id,
                    "operation": operation,
                    "deadline": deadline,
                    "memfd": False,
                    "has_stdin": has_stdin,
                    "request": encoded_req,
                }
                send_list = []
            if has_stdin:
                send_list.append(stdin_r)
            send_list.extend((stdout_w, stderr_w))

            if stop.is_set():
                return RunResult(run_id, "cancelled")
            if deadline is not None and time.monotonic() >= deadline:
                return RunResult(run_id, "timed_out")

            send_fds(inst.channel, json.dumps(header, separators=(",", ":")).encode("utf-8"), tuple(send_list))
            handed_off = True
        except OSError:
            clean = await self._destroy_instance(inst, graceful=False)
            if not clean:
                return RunResult(
                    run_id, "cleanup_error", command_started=None, cleanup_complete=False,
                    error_stage="cleanup", error_code="cleanup_unconfirmed",
                )
            return RunResult(
                run_id, "setup_error", command_started=None, cleanup_complete=True,
                error_stage="supervisor", error_code="dispatch_failed",
            )
        finally:
            # Always close child-side pipe ends & payload memfd in Engine;
            # also close Engine-side ends if dispatch did not happen.
            to_close = [stdout_w, stderr_w, stdin_r, payload_fd]
            if not handed_off:
                to_close.extend((stdout_r, stderr_r, stdin_w))
            for fd in to_close:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        stdout_buf, stderr_buf = bytearray(), bytearray()
        budget_state = [self._deployment["max_output"], False]
        out_task = asyncio.create_task(_drain_pipe_fd(stdout_r, stdout_buf, budget_state, inst.channel))
        err_task = asyncio.create_task(_drain_pipe_fd(stderr_r, stderr_buf, budget_state, inst.channel))
        in_task = asyncio.create_task(_write_pipe_fd(stdin_w, stdin_data)) if has_stdin else None

        started: bool | None = None
        result_msg: dict | None = None
        abort_reason: str | None = None
        cancel_task = asyncio.create_task(stop.wait())
        recv_task = asyncio.create_task(_recv_seqpacket_json(inst.channel))
        try:
            while True:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic()) + 0.05
                done, _ = await asyncio.wait(
                    (recv_task, cancel_task),
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if recv_task in done:
                    msg = recv_task.result()
                    if msg is None:
                        abort_reason = "setup_error"
                        break
                    mtype = msg.get("type")
                    if mtype == "STARTED" and msg.get("run_id") == run_id:
                        started = True
                        recv_task = asyncio.create_task(_recv_seqpacket_json(inst.channel))
                        continue
                    if mtype == "RESULT" and msg.get("run_id") == run_id:
                        result_msg = msg
                        break
                    abort_reason = "setup_error"
                    break

                if cancel_task in done:
                    notify = b'{"type":"CANCEL"}'
                    abort_reason = "cancelled"
                else:
                    notify = b'{"type":"TIMEOUT"}'
                    abort_reason = "timed_out"
                try:
                    send_fds(inst.channel, notify)
                except OSError:
                    pass
                try:
                    async with asyncio.timeout(self._deployment["cleanup"] + 0.5):
                        while True:
                            msg = await recv_task
                            if msg is None:
                                break
                            if msg.get("type") == "STARTED" and msg.get("run_id") == run_id:
                                started = True
                                recv_task = asyncio.create_task(_recv_seqpacket_json(inst.channel))
                                continue
                            if msg.get("type") == "RESULT" and msg.get("run_id") == run_id:
                                result_msg = msg
                            break
                except (OSError, ValueError):
                    pass
                break
        except (OSError, ValueError):
            abort_reason = "setup_error"
        finally:
            recv_task.cancel()
            cancel_task.cancel()
            if in_task is not None:
                in_task.cancel()
            await asyncio.gather(
                recv_task, cancel_task,
                *([] if in_task is None else [in_task]),
                return_exceptions=True,
            )

        # Determine whether the instance remains healthy or must be torn down.
        status_from_sup = result_msg.get("status") if result_msg else None
        sup_clean = bool(result_msg.get("cleanup_complete")) if result_msg else False
        sup_error_code = result_msg.get("error_code") if result_msg else None
        keep_alive = (
            result_msg is not None
            and abort_reason is None
            and sup_clean
            and status_from_sup in ("exited", "signalled", "setup_error")
            and sup_error_code not in ("request_cleanup_failed", "worker_filter_failed")
            and not budget_state[1]
            and inst.roles_alive()
        )
        if status_from_sup == "setup_error" and result_msg.get("error_stage") not in ("cwd", "exec"):
            keep_alive = False

        if not keep_alive:
            inst_clean = await self._destroy_instance(inst, graceful=False)
        else:
            inst_clean = True

        # Drain stdout/stderr EOF within bounded cleanup window.
        drain_ok = True
        try:
            async with asyncio.timeout(self._deployment["cleanup"] + 0.5):
                await asyncio.gather(out_task, err_task)
        except OSError:
            drain_ok = False
            out_task.cancel()
            err_task.cancel()
            await asyncio.gather(out_task, err_task, return_exceptions=True)

        # Re-check retention AFTER stdout/stderr are fully drained: if output exceeded
        # max_output during the final drain (which also sent a late OUTPUT_LIMIT frame),
        # or if draining failed / a role died, tear down the physical instance now so
        # neither stale state nor late control frames can affect the next request.
        drain_failed = not drain_ok or budget_state[1] or not inst.roles_alive()
        if keep_alive and drain_failed:
            keep_alive = False
            inst_clean = await self._destroy_instance(inst, graceful=False)

        if result_msg is None:
            final_status = abort_reason or "setup_error"
            final_started = True if started else None
            if not inst_clean or not drain_ok:
                self._cleanup_failed = True
                return RunResult(
                    run_id, "cleanup_error",
                    stdout=bytes(stdout_buf), stderr=bytes(stderr_buf),
                    command_started=final_started, cleanup_complete=False,
                    error_stage="cleanup", error_code="cleanup_unconfirmed",
                    initial_status=final_status,
                )
            return RunResult(
                run_id, final_status,
                stdout=bytes(stdout_buf), stderr=bytes(stderr_buf),
                command_started=final_started, cleanup_complete=True,
                error_stage="supervisor" if final_status == "setup_error" else None,
                error_code="supervisor_interrupted" if final_status == "setup_error" else None,
            )

        final_status = str(result_msg["status"])
        final_clean = bool(result_msg.get("cleanup_complete")) and inst_clean and drain_ok
        final_started = result_msg.get("command_started")
        if final_started is False and started is True:
            final_started = True
        final_stage = result_msg.get("error_stage")
        final_code = result_msg.get("error_code")
        final_initial = result_msg.get("initial_status")
        final_limit = result_msg.get("limit_reason")

        if not final_clean:
            self._cleanup_failed = True
            return RunResult(
                run_id, "cleanup_error",
                exit_code=result_msg.get("exit_code"),
                term_signal=result_msg.get("term_signal"),
                stdout=bytes(stdout_buf), stderr=bytes(stderr_buf),
                command_started=final_started,
                limit_reason=final_limit,
                cleanup_complete=False,
                error_stage="cleanup",
                error_code="cleanup_unconfirmed",
                initial_status=final_initial or final_status,
            )

        outcome = RunResult(
            run_id,
            status=final_status,
            exit_code=result_msg.get("exit_code"),
            term_signal=result_msg.get("term_signal"),
            stdout=bytes(stdout_buf),
            stderr=bytes(stderr_buf),
            command_started=final_started,
            limit_reason=final_limit,
            cleanup_complete=True,
            error_stage=final_stage,
            error_code=final_code,
            initial_status=final_initial,
        )
        if budget_state[1] and outcome.status in ("exited", "signalled"):
            return replace(
                outcome,
                status="resource_limit",
                limit_reason="output",
                error_stage="output",
                error_code="output_limit",
            )
        return outcome
