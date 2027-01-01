# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Single-threaded supervisor for one sandbox run."""

from __future__ import annotations

import errno
import json
import os
import selectors
import signal
import socket
import stat
import subprocess
import sys
import time
from contextlib import ExitStack

from ._linux import (
    BOOTSTRAP_ENV, PR_SET_CHILD_SUBREAPER, PR_SET_DUMPABLE, anonymous_file, close_extra, close_stdio,
    kill_pidfd, pack, parent_death, pidfd_alive, prctl, receive_fd, receive_fds, send_fd, send_fds,
    set_nonblocking, socket_pair, unpack,
)
from ._protocol import (
    InstancePayload, PROXY_ENV, RunPayload, decode_instance_payload, decode_run_payload,
)
from ._resources import RunResources, _verify_limits


class _Stop(Exception):
    def __init__(self, status: str, stage: str | None = None, code: str | None = None):
        self.status, self.stage, self.code = status, stage, code


def _setup_error(stage: str, code: str) -> _Stop:
    return _Stop("setup_error", stage, code)


class Supervisor:
    def __init__(
        self, payload: RunPayload, control: socket.socket, registry: socket.socket, caller: int,
        target_stdout: int, target_stderr: int,
    ):
        self.payload, self.control, self.registry = payload, control, registry
        self.stdout, self.stderr = target_stdout, target_stderr
        self.limits = payload.limits
        self.deadline = payload.deadline
        self.start_deadline = min(self.deadline or float("inf"), payload.startup_deadline)
        self.watched = selectors.DefaultSelector()
        self.watched.register(control, selectors.EVENT_READ, "control")
        # caller 进程退出时，supervisor的selector可以发现事件，在_events函数里处理
        self.watched.register(caller, selectors.EVENT_READ, "caller")
        self.stack = ExitStack()
        self.resources = RunResources(payload.run_id, self.limits)
        self.roles = {}
        self._cgroup = None
        self.handle = None
        self.oom = 0
        self.command_started = False
        self.exit_status = None
        self.finished_bwrap = False
        self.bwrap: subprocess.Popen | None = None
        self.proxy_writer = None
        self.watched.register(registry, selectors.EVENT_READ, "registry")

    def _control(self) -> None:
        packet = self.control.recv(4)
        if packet == b"L":
            raise _Stop("resource_limit", "output", "output_limit")
        if packet == b"D":
            raise _Stop("timed_out")
        if packet == b"S":
            raise _setup_error("startup", "startup_timeout")
        raise _Stop("cancelled")

    def _events(self, *, startup: bool):
        end = self.start_deadline if startup else self.deadline
        timeout = None if end is None else max(0, end - time.monotonic())
        events = self.watched.select(timeout)
        for key, _ in events:
            if key.data == "control":
                self._control()
            if key.data == "caller":
                # caller进程退出，抛出"cancelled"，supervisor.run捕获
                raise _Stop("cancelled")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise _Stop("timed_out")
        if startup and time.monotonic() >= self.start_deadline:
            raise _setup_error("startup", "startup_timeout")
        return sorted((key for key, _ in events), key=lambda key: key.data != "status")

    def _register(self, packet: bytes, fd: int | None = None) -> None:
        if fd is None:
            self.registry.send(packet)
        else:
            send_fd(self.registry, packet, fd)
        while True:
            for key in self._events(startup=True):
                if key.data == "registry":
                    if self.registry.recv(2) != b"A":
                        raise _setup_error("registration", "resource_registration_failed")
                    return

    def _setup_resources(self) -> None:
        # 把清理句柄共享给引擎
        self.resources.lifetime, self.proxy_writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        # 把lifetime的读端发给engine，让engine在清理进程里可以感知proxy worker的状态，详见cleanup函数
        self._register(b"V", self.resources.lifetime)
        if self.limits.is_empty():
            return
        if not self.resources.prepare_groups():
            raise _setup_error("cgroup", "group_collision")
        self._register(b"R")
        # 创建cgroup控制节点，并写入限额（按需延迟导入，无 cgroup 限额时不加载重型依赖）
        from jiuwenbox.supervisor import cgroup

        self._cgroup = cgroup
        try:
            self.handle = cgroup.setup(self.payload.run_id, self.limits)
            _verify_limits(self.handle, self.limits)
            self.oom = cgroup.oom_kill_count(self.handle)
        except (OSError, ValueError, cgroup.CgroupSetupError) as exc:
            raise _setup_error("cgroup", "resource_setup_failed") from exc

    def _track_role(self, name: str, pid: int) -> None:
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            # This child cannot have its PID reused before we reap it.
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        self.roles[name] = (pid, fd)
        self.resources.tracked.append(fd)
        self._register(b"T", fd)
        if not pidfd_alive(fd):
            raise _setup_error(name, "launcher_died")
        self.watched.register(fd, selectors.EVENT_READ, name)

    def _start_proxy(self, channel: socket.socket, data: dict) -> None:
        from ._proxy import serve

        parent = os.getpid()
        pid = os.fork()
        if pid == 0:
            try:
                parent_death(parent)
                close_extra(channel.fileno(), self.proxy_writer)
                close_stdio()
                serve(channel.fileno(), self.proxy_writer, data)
            except BaseException:
                getattr(os, "_exit")(125)
            getattr(os, "_exit")(0)
        # serve() waits for init's listener handoff. No workers exist yet.
        self._track_role("proxy", pid)

    def _start_bwrap(self, argv: list[str], fds: tuple[int, ...]) -> None:
        parent = os.getpid()

        def prepare() -> None:
            parent_death(parent)
            if self.handle is not None and self._cgroup is not None:
                self._cgroup.attach(self.handle, os.getpid())

        try:
            # This supervisor has one thread. Join before bwrap can fork.
            self.bwrap = subprocess.Popen(
                argv, stdout=self.stdout, stderr=subprocess.DEVNULL,
                env=BOOTSTRAP_ENV, pass_fds=fds, preexec_fn=prepare,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise _setup_error("bwrap", "launch_failed") from exc
        # init registers its pidfd before it forks the business command.
        self._track_role("bwrap", self.bwrap.pid)

    def _start_sandbox(self) -> None:
        bwrap = self.payload.bwrap
        network = self.payload.network
        now = time.monotonic()
        if self.deadline is not None and now >= self.deadline:
            raise _Stop("timed_out")
        remaining_startup = self.start_deadline - now
        if remaining_startup <= 0:
            raise _setup_error("startup", "startup_timeout")
        child_startup = min(self.payload.startup, remaining_startup)
        with ExitStack() as start:
            supervisor_status, init_status = socket_pair()
            self.stack.enter_context(supervisor_status)
            start.enter_context(init_status)
            proxy_channel = -1
            if network.mode == "isolated":
                init_proxy, proxy = socket_pair()
                start.enter_context(init_proxy)
                start.enter_context(proxy)
                proxy_channel = init_proxy.fileno()
                data = {
                    "id": self.payload.run_id, "startup": child_startup,
                    "deadline": self.deadline,
                    # E22 endpoint whitelist (direct engine callers) and the
                    # E01-E27 egress rule snapshot (Lite YAML) are mutually
                    # exclusive; exactly one is populated per compile_plan.
                    "endpoints": [list(ep) for ep in network.endpoints],
                    "rules_json": network.rules_json,
                }
                self._start_proxy(proxy, data)
                proxy.close()

            command = self.payload.command.to_dict()
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": "/tmp",
                **dict(self.payload.environment), **command["env"],
            }
            if network.mode == "isolated":
                env.update(PROXY_ENV)
                env.update({name.upper(): value for name, value in PROXY_ENV.items()})
            init_data = pack({
                "id": self.payload.run_id, "command": command, "env": env,
                "proxy_fd": proxy_channel,
                "startup": child_startup, "identity": list(self.payload.identity),
                "filesystem_json": self.payload.filesystem_json,
            })
            start.callback(os.close, init_data)
            bpf_fd = anonymous_file(bytes.fromhex(self.payload.bpf))
            start.callback(os.close, bpf_fd)
            argv = [
                *bwrap.prefix,
                "--seccomp", str(bpf_fd),
                *bwrap.suffix,
                "--", bwrap.sandbox_python, "-I", "-S", "-B", "/jiuwenbox/enclio/_init.py",
                str(init_data), str(init_status.fileno()), str(self.stderr),
            ]
            fds = (bpf_fd, init_data, init_status.fileno(), self.stderr)
            if proxy_channel >= 0:
                fds += (proxy_channel,)

            self._start_bwrap(argv, fds)
            supervisor_status.setblocking(False)
            self.watched.register(supervisor_status, selectors.EVENT_READ, "status")

    def _consume_status(self, channel: socket.socket) -> bool:
        if channel.recv(1, socket.MSG_PEEK) == b"K":
            init_fd = receive_fd(channel, b"K")
            self.roles["init"] = (None, init_fd)
            self.resources.tracked.append(init_fd)
            self._register(b"T", init_fd)
            # After A, init can fork before we consume P/S. A simultaneous
            # cancellation must report unknown rather than falsely safe to retry.
            self.command_started = None
            channel.send(b"A")
            return True
        packet = channel.recv(64)
        if not packet:
            self.watched.unregister(channel)
            return False
        elif packet == b"P":
            self.command_started = None
        elif packet == b"S":
            self.command_started = True
            try:
                self.control.send(b"S", socket.MSG_DONTWAIT)
            except OSError:
                pass
        elif packet[:1] == b"X":
            self.exit_status = int(packet[1:])
        elif packet == b"Eexec":
            self.command_started = False
            raise _setup_error("exec", "target_exec_failed")
        elif packet.startswith(b"Ecwd") and packet[4:].isdigit():
            number = int(packet[4:])
            if not 0 < number < 4096:
                raise _setup_error("init", "sandbox_view_or_filter_failed")
            if self.command_started is not False or "init" in self.roles:
                raise _setup_error("init", "sandbox_view_or_filter_failed")
            code = {
                errno.ENOENT: "workdir_not_found",
                errno.EACCES: "workdir_permission_denied",
                errno.ENOTDIR: "workdir_not_directory",
            }.get(number, "workdir_unavailable")
            raise _setup_error("cwd", code)
        else:
            raise _setup_error("init", "sandbox_view_or_filter_failed")
        return True

    def _run(self) -> str:
        uid, gid = self.payload.service_identity
        if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (uid, uid, gid, gid):
            raise _setup_error("identity", "service_identity_mismatch")
        bwrap_binary = self.payload.bwrap.binary
        try:
            info = os.stat(bwrap_binary)
        except OSError as exc:
            raise _setup_error("bwrap", "bubblewrap_unavailable") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022):
            raise _setup_error("bwrap", "untrusted_binary_mode")
        if "security.capability" in os.listxattr(bwrap_binary):
            raise _setup_error("bwrap", "bwrap_file_capabilities")
        if os.uname().machine not in ("aarch64", "x86_64"):
            raise _setup_error("platform", "unsupported_abi")
        try:
            self._setup_resources()
            self._start_sandbox()
        finally:
            os.close(self.stdout)
            os.close(self.stderr)
            close_stdio()
            if self.proxy_writer is not None:
                os.close(self.proxy_writer)
        while True:
            for key in self._events(startup=self.command_started is not True):
                role = key.data
                if role == "status":
                    while True:
                        try:
                            if not self._consume_status(key.fileobj):
                                break
                        except BlockingIOError:
                            break
                elif role == "registry":
                    raise _Stop("cancelled")
                elif role == "proxy" and self.exit_status is None:
                    raise _setup_error("proxy", "proxy_interrupted")
                elif role == "bwrap":
                    self.finished_bwrap = True
            if self.finished_bwrap:
                if self.exit_status is None:
                    raise _setup_error("bwrap", "sandbox_interrupted")
                return "exited" if self.exit_status >= 0 else "signalled"

    def _finish(self) -> tuple[bool, int]:
        complete, oom = True, self.oom
        budget = self.payload.cleanup
        end = time.monotonic() + budget
        if self.handle is not None and self._cgroup is not None:
            oom = self._cgroup.oom_kill_count(self.handle)
        if self.bwrap is not None:
            self.bwrap.kill()
        complete = self.resources.cleanup(max(0, end - time.monotonic()))
        if self.bwrap is not None:
            try:
                self.bwrap.wait(timeout=max(0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                complete = False

        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return complete, oom
            if pid == 0:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return False, oom
                time.sleep(min(0.01, remaining))

    def run(self) -> dict:
        stage, code, limit = None, None, None
        try:
            status = self._run()
        except _Stop as exc:
            status, stage, code = exc.status, exc.stage, exc.code
        except Exception:
            status, stage, code = "setup_error", "supervisor", "startup_failed"
        try:
            complete, oom = self._finish()
        except Exception:
            complete, oom = False, self.oom
        finally:
            try:
                self.registry.close()
            except OSError:
                pass
            if not self.resources.close():
                complete = False
            self.watched.close()
            self.stack.close()
        if status == "resource_limit":
            limit = "output"
        if oom > self.oom and status in ("exited", "signalled", "setup_error"):
            status, limit = "resource_limit", "memory"
        initial = None
        if not complete:
            initial, status = status, "cleanup_error"
            stage = stage or "cleanup"
            code = code or "cleanup_unconfirmed"
        return {
            "status": status,
            "exit_code": self.exit_status if self.exit_status is not None and self.exit_status >= 0 else None,
            "term_signal": -self.exit_status if self.exit_status is not None and self.exit_status < 0 else None,
            "command_started": self.command_started, "cleanup_complete": complete,
            "limit_reason": limit, "error_stage": stage, "error_code": code, "initial_status": initial,
        }


def _send_result(control: socket.socket, result: dict) -> None:
    # A terminal result is already committed. Reject late notifications, then
    # consume queued packets: closing SOCK_SEQPACKET with unread input resets
    # the peer and can discard the result even after send() succeeds.
    control.shutdown(socket.SHUT_RD)
    while control.recv(4096):
        pass
    control.send(json.dumps(result).encode())


def main(target_stdout: int, target_stderr: int) -> None:
    bootstrap, control_fd, registry_fd, caller = map(int, sys.argv[1:])
    # control 是控制句柄，用户下发取消/超时指令
    # supervisor 通过 registry 把清理句柄共享给引擎
    with socket.socket(fileno=control_fd) as control, socket.socket(fileno=registry_fd) as registry:
        # 防反调试
        prctl(PR_SET_DUMPABLE, 0)
        # 孤儿进程全部归属到 supervisor，确保清理阶段确认沙箱内没有进程逃出监督范围
        prctl(PR_SET_CHILD_SUBREAPER, 1)
        # 从 memfd 读回引擎写入的轻量运行协议快照并严格校验
        try:
            payload = decode_run_payload(unpack(bootstrap))
        except (OSError, ValueError, TypeError):
            os.close(target_stdout)
            os.close(target_stderr)
            close_stdio()
            result = {
                "status": "setup_error",
                "exit_code": None,
                "term_signal": None,
                "command_started": False,
                "cleanup_complete": True,
                "limit_reason": None,
                "error_stage": "protocol",
                "error_code": "invalid_payload",
                "initial_status": None,
            }
        else:
            result = Supervisor(payload, control, registry, caller, target_stdout, target_stderr).run()
        try:
            # 通过socket回传结果， _collect->_read_result读取结果
            _send_result(control, result)
        except OSError:
            pass


_PERSISTENT_CONTROL_MAX_BYTES = 32 * 1024


def _send_json_msg(sock: socket.socket, msg: dict, fds: tuple[int, ...] = ()) -> None:
    raw = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    send_fds(sock, raw, fds)


def _close_quiet(fd: int) -> None:
    if fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass


def _verify_proxy_worker_pid(worker_pid: int, proxy_pid: int, proxy_pidfd: int) -> int | None:
    """Open worker pidfd and verify parent/identity before trusting it."""
    if not isinstance(worker_pid, int) or isinstance(worker_pid, bool) or worker_pid <= 1:
        return None
    try:
        wfd = os.pidfd_open(worker_pid)
    except OSError:
        return None
    try:
        if not pidfd_alive(proxy_pidfd):
            os.close(wfd)
            return None
        with open(f"/proc/{worker_pid}/status", encoding="ascii") as status_file:
            ppid: int | None = None
            for line in status_file:
                if line.startswith("PPid:"):
                    ppid = int(line.split(":", 1)[1].strip())
                    break
        if ppid != proxy_pid:
            os.close(wfd)
            return None
        with open(f"/proc/self/fdinfo/{wfd}", encoding="ascii") as fdinfo_file:
            info_pid: int | None = None
            for line in fdinfo_file:
                if line.startswith("Pid:"):
                    info_pid = int(line.split(":", 1)[1].strip())
                    break
        if info_pid != worker_pid or not pidfd_alive(proxy_pidfd):
            os.close(wfd)
            return None
        return wfd
    except (OSError, ValueError):
        _close_quiet(wfd)
        return None


class PersistentSupervisor:
    """Long-lived single-threaded supervisor for one physical persistent sandbox."""

    def __init__(
        self,
        payload: InstancePayload,
        control: socket.socket,
        registry: socket.socket,
        caller: int,
    ):
        self.payload = payload
        self.control = control
        self.registry = registry
        self.caller = caller
        self.start_deadline = payload.startup_deadline
        self.watched = selectors.DefaultSelector()
        self.watched.register(control, selectors.EVENT_READ, "control")
        self.watched.register(caller, selectors.EVENT_READ, "caller")
        self.watched.register(registry, selectors.EVENT_READ, "registry")
        self.stack = ExitStack()
        self.resources = RunResources(payload.instance_id, payload.limits)
        self.roles: dict[str, tuple[int | None, int]] = {}
        self.bwrap: subprocess.Popen | None = None
        self.proxy_writer: int | None = None
        self.proxy_pid: int | None = None
        self.proxy_pidfd: int | None = None
        self.proxy_ctrl: socket.socket | None = None
        self.daemon_sock: socket.socket | None = None
        # Local per-connection Proxy Worker pidfds watched directly in self.watched
        # so exited Workers are closed immediately with zero extra IPC.
        self.proxy_workers: dict[int, int] = {}

        # Active run state (single active run at a time).
        self.active_run_id: str | None = None
        self.active_operation: str | None = None
        self.active_deadline: float | None = None
        self.allow_network: bool = False
        self.command_started: bool | None = False

    def _register_engine(self, packet: bytes, fd: int | None = None) -> None:
        if fd is None:
            self.registry.send(packet)
        else:
            send_fd(self.registry, packet, fd)
        while True:
            remaining = self.start_deadline - time.monotonic()
            if remaining <= 0:
                raise _setup_error("startup", "startup_timeout")
            events = self.watched.select(remaining)
            for key, _ in events:
                if key.data == "registry":
                    if self.registry.recv(2) != b"A":
                        raise _setup_error("registration", "resource_registration_failed")
                    return
                if key.data == "caller":
                    raise _Stop("cancelled")
                if key.data == "control":
                    raise _Stop("cancelled")

    def _track_role(self, name: str, pid: int) -> int:
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        self.roles[name] = (pid, fd)
        self.resources.tracked.append(fd)
        self._register_engine(b"T", fd)
        if not pidfd_alive(fd):
            raise _setup_error(name, "launcher_died")
        self.watched.register(fd, selectors.EVENT_READ, f"role:{name}")
        return fd

    def _start_proxy(self, handoff: socket.socket, child_ctrl: socket.socket, data: dict) -> None:
        from ._proxy import serve_persistent

        parent = os.getpid()
        pid = os.fork()
        if pid == 0:
            try:
                parent_death(parent)
                close_extra(handoff.fileno(), child_ctrl.fileno(), self.proxy_writer)
                close_stdio()
                serve_persistent(handoff.fileno(), child_ctrl.fileno(), self.proxy_writer, data)
            except BaseException:
                getattr(os, "_exit")(125)
            getattr(os, "_exit")(0)
        self.proxy_pid = pid
        self.proxy_pidfd = self._track_role("proxy", pid)

    def _start_instance(self) -> None:
        # 1. 启动前安全自检：核验服务运行身份、bwrap 二进制无 setuid/写权限/文件能力、
        #    CPU 架构及无非空 cgroup（常驻模式不支持 cgroup 限额）。
        uid, gid = self.payload.service_identity
        if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (uid, uid, gid, gid):
            raise _setup_error("identity", "service_identity_mismatch")
        bwrap_binary = self.payload.bwrap.binary
        try:
            info = os.stat(bwrap_binary)
        except OSError as exc:
            raise _setup_error("bwrap", "bubblewrap_unavailable") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022):
            raise _setup_error("bwrap", "untrusted_binary_mode")
        if "security.capability" in os.listxattr(bwrap_binary):
            raise _setup_error("bwrap", "bwrap_file_capabilities")
        if os.uname().machine not in ("aarch64", "x86_64"):
            raise _setup_error("platform", "unsupported_abi")
        if not self.payload.limits.is_empty():
            raise _setup_error("cgroup", "persistent_cgroup_unsupported")

        # 2. 创建实例级 lifetime 管道并将读端上报给 Engine（"V"）；写端仅由常驻 Proxy
        #    及其 Worker 持有，用于整实例销毁时通过 POLLHUP 确认所有代理进程彻底退出。
        self.resources.lifetime, self.proxy_writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self._register_engine(b"V", self.resources.lifetime)

        remaining_startup = self.start_deadline - time.monotonic()
        if remaining_startup <= 0:
            raise _setup_error("startup", "startup_timeout")
        child_startup = min(self.payload.startup, remaining_startup)

        bwrap = self.payload.bwrap
        network = self.payload.network
        with ExitStack() as start:
            daemon_sock, child_daemon_sock = socket_pair()
            self.stack.enter_context(daemon_sock)
            start.enter_context(child_daemon_sock)
            proxy_channel = -1
            if network.mode == "isolated":
                # 3. isolated 模式下先拉起常驻 Proxy：
                #    - init_proxy/proxy_handoff 用于 Daemon 把沙箱 netns 内的 18080 listener 交给 Proxy；
                #    - proxy_ctrl/child_proxy_ctrl 用于运行时 REGISTER_PROXY_WORKER / DRAIN_RUN 控制面。
                init_proxy, proxy_handoff = socket_pair()
                proxy_ctrl, child_proxy_ctrl = socket_pair()
                start.enter_context(init_proxy)
                start.enter_context(proxy_handoff)
                self.stack.enter_context(proxy_ctrl)
                start.enter_context(child_proxy_ctrl)
                proxy_channel = init_proxy.fileno()
                proxy_data = {
                    "instance_id": self.payload.instance_id,
                    "startup": child_startup,
                    "endpoints": [list(ep) for ep in network.endpoints],
                    "rules_json": network.rules_json,
                    "proxy_worker_bpf": self.payload.proxy_worker_bpf,
                }
                self._start_proxy(proxy_handoff, child_proxy_ctrl, proxy_data)
                proxy_handoff.close()
                child_proxy_ctrl.close()
                set_nonblocking(proxy_ctrl.fileno())
                self.proxy_ctrl = proxy_ctrl
                self.watched.register(proxy_ctrl, selectors.EVENT_READ, "proxy_ctrl")

            # Supervisor 立即关闭自己的 lifetime 写端副本，确保只有 Proxy 进程树持有写端。
            if self.proxy_writer is not None:
                _close_quiet(self.proxy_writer)
                self.proxy_writer = None

            # 4. 打包 Daemon 启动载荷与第一层基础 Seccomp BPF 到 sealed memfd，拉起 bwrap + _daemon.py。
            daemon_bootstrap = pack({
                "generation_id": self.payload.generation_id,
                "instance_id": self.payload.instance_id,
                "identity": list(self.payload.identity),
                "startup": child_startup,
                "cleanup": self.payload.cleanup,
                "environment": dict(self.payload.environment),
                "network_mode": network.mode,
                "worker_bpf": self.payload.worker_bpf,
                "proxy_fd": proxy_channel,
            })
            start.callback(os.close, daemon_bootstrap)
            bpf_fd = anonymous_file(bytes.fromhex(self.payload.bpf))
            start.callback(os.close, bpf_fd)

            argv = [
                *bwrap.prefix,
                "--seccomp", str(bpf_fd),
                *bwrap.suffix,
                "--", bwrap.sandbox_python, "-I", "-S", "-B", "/jiuwenbox/enclio/_daemon.py",
                str(daemon_bootstrap), str(child_daemon_sock.fileno()),
            ]
            fds = (bpf_fd, daemon_bootstrap, child_daemon_sock.fileno())
            if proxy_channel >= 0:
                fds += (proxy_channel,)

            parent = os.getpid()

            def prepare() -> None:
                parent_death(parent)

            try:
                self.bwrap = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=BOOTSTRAP_ENV,
                    pass_fds=fds,
                    preexec_fn=prepare,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise _setup_error("bwrap", "launch_failed") from exc
            self._track_role("bwrap", self.bwrap.pid)

            set_nonblocking(daemon_sock.fileno())
            self.daemon_sock = daemon_sock
            self.watched.register(daemon_sock, selectors.EVENT_READ, "daemon")

        # 5. 等待三方就绪（受统一绝对时间 start_deadline 约束）：
        #    (a) Daemon 上报 PID 1 pidfd ("K") 并完成 Engine 登记；
        #    (b) Daemon 完成视图自检与 listener 交接后发 DAEMON_READY；
        #    (c) isolated 模式下 Proxy 装完 _PROXY_DENY 后发 PROXY_READY。
        daemon_registered = False
        daemon_ready = False
        proxy_ready = network.mode != "isolated"
        while not (daemon_registered and daemon_ready and proxy_ready):
            remaining = self.start_deadline - time.monotonic()
            if remaining <= 0:
                raise _setup_error("startup", "startup_timeout")
            events = self.watched.select(remaining)
            for key, _ in events:
                tag = key.data
                # 启动期间若 Engine 退出、取消或登记通道断开，立即中止启动。
                if tag == "caller":
                    raise _Stop("cancelled")
                if tag == "control":
                    raise _Stop("cancelled")
                if tag == "registry":
                    raise _Stop("cancelled")
                # 任一已登记角色（bwrap/proxy/daemon）提前退出即视为启动失败。
                if isinstance(tag, str) and tag.startswith("role:"):
                    role_name = tag.split(":", 1)[1]
                    raise _setup_error(role_name, "launcher_died")
                if tag == "daemon":
                    if not daemon_registered:
                        # 首包必须是 PID 1 pidfd ("K")，登记给 Engine 后回 "A" 放行 Daemon 继续交接 listener。
                        init_fd = receive_fd(self.daemon_sock, b"K")
                        self.roles["daemon"] = (None, init_fd)
                        self.resources.tracked.append(init_fd)
                        self._register_engine(b"T", init_fd)
                        self.watched.register(init_fd, selectors.EVENT_READ, "role:daemon")
                        self.daemon_sock.send(b"A")
                        daemon_registered = True
                    else:
                        raw, extra = receive_fds(self.daemon_sock, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                        if extra or not raw:
                            raise _setup_error("daemon", "daemon_interrupted")
                        msg = json.loads(raw)
                        if msg.get("type") == "DAEMON_READY" and msg.get("instance_id") == self.payload.instance_id:
                            daemon_ready = True
                        else:
                            raise _setup_error("daemon", "daemon_startup_failed")
                elif tag == "proxy_ctrl":
                    raw, extra = receive_fds(self.proxy_ctrl, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                    if extra or not raw:
                        raise _setup_error("proxy", "proxy_interrupted")
                    msg = json.loads(raw)
                    if msg.get("type") == "PROXY_READY" and msg.get("instance_id") == self.payload.instance_id:
                        proxy_ready = True
                    else:
                        raise _setup_error("proxy", "proxy_startup_failed")

        # 6. 所有常驻角色就绪后切换 control 为非阻塞并通知 Engine，进入 IDLE 常驻循环。
        set_nonblocking(self.control.fileno())
        _send_json_msg(self.control, {
            "type": "INSTANCE_READY",
            "instance_id": self.payload.instance_id,
        })

    def _reap_exited_proxy_worker(self, wfd: int) -> None:
        try:
            self.watched.unregister(wfd)
        except (KeyError, ValueError, OSError):
            pass
        self.proxy_workers.pop(wfd, None)
        _close_quiet(wfd)

    def _kill_and_close_proxy_workers(self) -> None:
        for wfd in list(self.proxy_workers):
            try:
                kill_pidfd(wfd)
            except OSError:
                pass
            self._reap_exited_proxy_worker(wfd)

    def _can_register_proxy_worker(self, msg: dict, *, draining: bool) -> bool:
        if draining or not self.allow_network or self.active_run_id is None:
            return False
        if self.active_deadline is not None and time.monotonic() >= self.active_deadline:
            return False
        if msg.get("instance_id") != self.payload.instance_id:
            return False
        return self.proxy_pid is not None and self.proxy_pidfd is not None

    def _handle_proxy_register(self, msg: dict, *, draining: bool) -> None:
        reg_id = int(msg["reg_id"])
        worker_pid = msg.get("worker_pid")
        if not self._can_register_proxy_worker(msg, draining=draining):
            _send_json_msg(self.proxy_ctrl, {"type": "NACK", "reg_id": reg_id})
            return
        wfd = _verify_proxy_worker_pid(worker_pid, self.proxy_pid, self.proxy_pidfd)
        if wfd is None:
            _send_json_msg(self.proxy_ctrl, {"type": "NACK", "reg_id": reg_id})
            return
        self.proxy_workers[wfd] = reg_id
        self.watched.register(wfd, selectors.EVENT_READ, ("proxy_worker", wfd))
        _send_json_msg(self.proxy_ctrl, {
            "type": "ACK",
            "reg_id": reg_id,
            "run_id": self.active_run_id,
            "deadline": self.active_deadline,
        })

    def _drain_proxy_for_run(self, run_id: str) -> bool:
        if self.proxy_ctrl is None:
            return True
        end = time.monotonic() + self.payload.cleanup
        try:
            _send_json_msg(self.proxy_ctrl, {"type": "DRAIN_RUN", "run_id": run_id})
        except OSError:
            return False
        frozen = False
        proxy_clean = False
        while not (proxy_clean and not self.proxy_workers):
            remaining = end - time.monotonic()
            if remaining <= 0:
                return False
            events = self.watched.select(remaining)
            for key, _ in events:
                tag = key.data
                if isinstance(tag, tuple) and tag[0] == "proxy_worker":
                    self._reap_exited_proxy_worker(tag[1])
                elif tag == "proxy_ctrl":
                    try:
                        raw, extra = receive_fds(self.proxy_ctrl, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except (OSError, ValueError):
                        return False
                    if extra or not raw:
                        return False
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        return False
                    mtype = msg.get("type")
                    if mtype == "REGISTER_PROXY_WORKER":
                        self._handle_proxy_register(msg, draining=True)
                    elif mtype == "FROZEN" and msg.get("run_id") == run_id:
                        frozen = True
                        for wfd in list(self.proxy_workers):
                            try:
                                kill_pidfd(wfd)
                            except OSError:
                                pass
                    elif mtype == "PROXY_CLEAN" and msg.get("run_id") == run_id:
                        if not frozen:
                            return False
                        proxy_clean = True
                    else:
                        return False
                elif tag in ("caller", "registry") or (isinstance(tag, str) and tag.startswith("role:")):
                    return False
                elif tag == "control":
                    return False
        return True

    def _send_run_result(
        self,
        run_id: str,
        *,
        status: str,
        exit_code: int | None = None,
        term_signal: int | None = None,
        command_started: bool | None = None,
        cleanup_complete: bool = True,
        limit_reason: str | None = None,
        error_stage: str | None = None,
        error_code: str | None = None,
        initial_status: str | None = None,
    ) -> None:
        _send_json_msg(self.control, {
            "type": "RESULT",
            "run_id": run_id,
            "status": status,
            "exit_code": exit_code,
            "term_signal": term_signal,
            "command_started": command_started,
            "cleanup_complete": cleanup_complete,
            "limit_reason": limit_reason,
            "error_stage": error_stage,
            "error_code": error_code,
            "initial_status": initial_status,
        })

    def _execute_one_run(self, raw_frame: bytes, header: dict, fds: list[int]) -> tuple[bool, dict | None]:
        """执行单次常驻请求，返回 (keep_instance_alive, abort_result_override)。

        - 返回 (True, None)：本次请求已完整收尾（含 Daemon 进程树清零和 Proxy 排空），
          结果已直接发给 Engine，物理实例保持健康回到 IDLE 复用。
        - 返回 (False, abort_result)：触发超时/取消/输出超限/角色死亡/清理失败等中止条件，
          由外层 serve() 执行 _finish() 销毁整实例后再统一回传最终结果。
        """
        run_id = str(header["run_id"])
        operation = str(header["operation"])
        deadline = header.get("deadline")
        # 仅在 isolated 模式的 exec 命令期间开放代理准入；原生文件操作不允许出站联网。
        self.active_run_id = run_id
        self.active_operation = operation
        self.active_deadline = float(deadline) if deadline is not None else None
        self.allow_network = self.payload.network.mode == "isolated" and operation == "exec"
        self.command_started = False

        # 原样透传请求帧与本次 stdio/memfd FDs 给沙箱内 Daemon，避免重复 JSON 编解码；
        # 透传后立即关闭 Supervisor 自身持有的 FD 副本，确保 Worker 退出时 Engine 能收到 EOF。
        try:
            send_fds(self.daemon_sock, raw_frame, tuple(fds))
            # 请求一旦交付 Daemon，Daemon 随时可能 fork Worker；在收到明确未执行回执
            # (RUN_ERROR stage=cwd/exec/seccomp) 之前，执行状态必须视为未知 (None)。
            self.command_started = None
        finally:
            for fd in fds:
                _close_quiet(fd)

        # 单次运行事件循环：并发响应 ProxyWorker 登记/退出、Engine 中止指令、角色死亡与 Daemon 状态回传。
        while True:
            timeout: float | None = None
            if self.active_deadline is not None:
                timeout = max(0.0, self.active_deadline - time.monotonic())
            events = self.watched.select(timeout)
            # 本地绝对截止时间到达：中止运行并交由 serve() 销毁整实例。
            if not events and self.active_deadline is not None and time.monotonic() >= self.active_deadline:
                return False, {
                    "run_id": run_id,
                    "status": "timed_out",
                    "command_started": self.command_started,
                }
            for key, _ in events:
                tag = key.data
                # (1) 短连接 ProxyWorker 退出：立即注销并关闭对应 pidfd，防止大量连续连接泄漏 FD。
                if isinstance(tag, tuple) and tag[0] == "proxy_worker":
                    self._reap_exited_proxy_worker(tag[1])
                # (2) 常驻 Proxy 请求登记新连接的 Worker：校验身份后回 ACK(deadline) 放行，或异常中止。
                elif tag == "proxy_ctrl":
                    try:
                        raw, extra = receive_fds(self.proxy_ctrl, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except (OSError, ValueError):
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "proxy",
                            "error_code": "proxy_interrupted",
                        }
                    if extra or not raw:
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "proxy",
                            "error_code": "proxy_interrupted",
                        }
                    msg = json.loads(raw)
                    if msg.get("type") == "REGISTER_PROXY_WORKER":
                        self._handle_proxy_register(msg, draining=False)
                    else:
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "proxy",
                            "error_code": "proxy_protocol_error",
                        }
                # (3) 宿主机 Engine 下发中止信号（OUTPUT_LIMIT / TIMEOUT / CANCEL）或通道断开。
                elif tag == "control":
                    try:
                        raw, extra = receive_fds(self.control, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except (OSError, ValueError):
                        return False, {
                            "run_id": run_id,
                            "status": "cancelled",
                            "command_started": self.command_started,
                        }
                    for extra_fd in extra:
                        _close_quiet(extra_fd)
                    if not raw:
                        return False, {
                            "run_id": run_id,
                            "status": "cancelled",
                            "command_started": self.command_started,
                        }
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "OUTPUT_LIMIT":
                        return False, {
                            "run_id": run_id,
                            "status": "resource_limit",
                            "limit_reason": "output",
                            "error_stage": "output",
                            "error_code": "output_limit",
                            "command_started": self.command_started,
                        }
                    if mtype == "TIMEOUT":
                        return False, {
                            "run_id": run_id,
                            "status": "timed_out",
                            "command_started": self.command_started,
                        }
                    return False, {
                        "run_id": run_id,
                        "status": "cancelled",
                        "command_started": self.command_started,
                    }
                # (4) Engine 进程退出或 registry 通道断开：按取消中止并销毁整实例。
                elif tag in ("caller", "registry"):
                    return False, {
                        "run_id": run_id,
                        "status": "cancelled",
                        "command_started": self.command_started,
                    }
                # (5) 任一常驻核心进程（bwrap/daemon/proxy）意外死亡：销毁整实例以便下次重建。
                elif isinstance(tag, str) and tag.startswith("role:"):
                    role_name = tag.split(":", 1)[1]
                    return False, {
                        "run_id": run_id,
                        "status": "setup_error",
                        "command_started": self.command_started,
                        "error_stage": role_name,
                        "error_code": f"{role_name}_interrupted",
                    }
                # (6) 沙箱内 Daemon 状态上报：POSSIBLE -> STARTED -> RUN_DONE / RUN_ERROR。
                elif tag == "daemon":
                    try:
                        raw, extra = receive_fds(self.daemon_sock, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except (OSError, ValueError):
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "daemon",
                            "error_code": "daemon_interrupted",
                        }
                    if extra or not raw:
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "daemon",
                            "error_code": "daemon_interrupted",
                        }
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if msg.get("run_id") != run_id:
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "daemon",
                            "error_code": "run_id_mismatch",
                        }
                    if mtype == "POSSIBLE":
                        # Worker 即将 fork：此时若被外部取消，命令是否已执行属于未知状态 (None)。
                        self.command_started = None
                    elif mtype == "STARTED":
                        # Worker 已确认通过 seccomp 与 execve/文件入口，同步通知 Engine。
                        self.command_started = True
                        try:
                            _send_json_msg(self.control, {"type": "STARTED", "run_id": run_id})
                        except OSError:
                            return False, None
                    elif mtype == "RUN_ERROR":
                        # 命令启动阶段失败：立刻关闭网络准入；seccomp 失败或清理未确认必须销毁实例，
                        # 仅 cwd/exec 启动错误且树与 Proxy 均清零时才允许复用当前常驻实例。
                        self.allow_network = False
                        stage = str(msg.get("stage") or "exec")
                        tree_clean = bool(msg.get("tree_clean"))
                        if stage == "seccomp":
                            return False, {
                                "run_id": run_id,
                                "status": "setup_error",
                                "command_started": False,
                                "error_stage": "seccomp",
                                "error_code": str(msg.get("code") or "worker_filter_failed"),
                            }
                        if not tree_clean:
                            return False, {
                                "run_id": run_id,
                                "status": "setup_error",
                                "initial_status": "setup_error",
                                "command_started": self.command_started,
                                "error_stage": "cleanup",
                                "error_code": "request_cleanup_failed",
                            }
                        if self.payload.network.mode == "isolated" and operation == "exec":
                            if not self._drain_proxy_for_run(run_id):
                                return False, {
                                    "run_id": run_id,
                                    "status": "setup_error",
                                    "initial_status": "setup_error",
                                    "command_started": False,
                                    "error_stage": "cleanup",
                                    "error_code": "request_cleanup_failed",
                                }
                        if stage == "cwd":
                            number = int(msg.get("errno") or errno.EIO)
                            code = {
                                errno.ENOENT: "workdir_not_found",
                                errno.EACCES: "workdir_permission_denied",
                                errno.ENOTDIR: "workdir_not_directory",
                            }.get(number, "workdir_unavailable")
                            self._send_run_result(
                                run_id, status="setup_error", command_started=False,
                                cleanup_complete=True, error_stage="cwd", error_code=code,
                            )
                        else:
                            self._send_run_result(
                                run_id, status="setup_error", command_started=False,
                                cleanup_complete=True, error_stage="exec",
                                error_code=str(msg.get("code") or "target_exec_failed"),
                            )
                        # 复位活跃态字段，交还控制流给 serve() 进入 IDLE。
                        self.active_run_id = None
                        self.active_operation = None
                        self.active_deadline = None
                        return True, None
                    elif mtype == "RUN_DONE":
                        # 命令/文件操作已结束：先撤回网络准入，再核验 Daemon 孤儿树清零与 Proxy 排空；
                        # 任一清理未确认返回 request_cleanup_failed（销毁整实例，成功后下次可重建）。
                        self.allow_network = False
                        exit_status = int(msg["exit_status"])
                        tree_clean = bool(msg.get("tree_clean"))
                        base_status = "exited" if exit_status >= 0 else "signalled"
                        exit_code = exit_status if exit_status >= 0 else None
                        term_signal = -exit_status if exit_status < 0 else None
                        if not tree_clean:
                            return False, {
                                "run_id": run_id,
                                "status": "setup_error",
                                "initial_status": base_status,
                                "exit_code": exit_code,
                                "term_signal": term_signal,
                                "command_started": True,
                                "error_stage": "cleanup",
                                "error_code": "request_cleanup_failed",
                            }
                        if self.payload.network.mode == "isolated" and operation == "exec":
                            if not self._drain_proxy_for_run(run_id):
                                return False, {
                                    "run_id": run_id,
                                    "status": "setup_error",
                                    "initial_status": base_status,
                                    "exit_code": exit_code,
                                    "term_signal": term_signal,
                                    "command_started": True,
                                    "error_stage": "cleanup",
                                    "error_code": "request_cleanup_failed",
                                }
                        self._send_run_result(
                            run_id,
                            status=base_status,
                            exit_code=exit_code,
                            term_signal=term_signal,
                            command_started=True,
                            cleanup_complete=True,
                        )
                        # 复位活跃态字段，实例保持健康并回到 serve() IDLE 循环复用。
                        self.active_run_id = None
                        self.active_operation = None
                        self.active_deadline = None
                        return True, None
                    else:
                        return False, {
                            "run_id": run_id,
                            "status": "setup_error",
                            "command_started": self.command_started,
                            "error_stage": "daemon",
                            "error_code": "daemon_protocol_error",
                        }

    def _finish(self) -> bool:
        budget = self.payload.cleanup
        end = time.monotonic() + budget
        self._kill_and_close_proxy_workers()
        if self.bwrap is not None:
            try:
                self.bwrap.kill()
            except OSError:
                pass
        complete = self.resources.cleanup(max(0.0, end - time.monotonic()))
        if self.bwrap is not None:
            try:
                self.bwrap.wait(timeout=max(0.0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                complete = False
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return complete
            if pid == 0:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.01, remaining))

    def serve(self) -> None:
        abort_result: dict | None = None
        destroy_requested = False
        startup_error: _Stop | None = None
        try:
            self._start_instance()
            # IDLE 常驻事件循环：单线程串行服务多次 RUN 请求，空闲时零 CPU 阻塞等待；
            # 一旦收到 DESTROY_INSTANCE、运行中止或任一常驻角色异常即跳出并统一销毁整实例。
            while True:
                # 把所有已注册的文件描述符（FD）交给 Linux 内核托管监听，当前线程挂起睡眠（不占 CPU）；
                # 只要其中任意一个或多个 FD 变为“可读”，内核立刻唤醒它
                events = self.watched.select()
                stop_loop = False
                for key, _ in events:
                    tag = key.data
                    # 防御性兜底：关闭已就绪的残留 ProxyWorker pidfd（正常已在运行/排空阶段清零）。
                    if isinstance(tag, tuple) and tag[0] == "proxy_worker":
                        self._reap_exited_proxy_worker(tag[1])
                    # 空闲态收到 Proxy 控制帧：只允许拒绝意外连接（NACK），其余视为代理异常。
                    elif tag == "proxy_ctrl":
                        try:
                            raw, extra = receive_fds(self.proxy_ctrl, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=0)
                        except (BlockingIOError, InterruptedError):
                            continue
                        except (OSError, ValueError):
                            stop_loop = True
                            break
                        if extra or not raw:
                            stop_loop = True
                            break
                        msg = json.loads(raw)
                        if msg.get("type") == "REGISTER_PROXY_WORKER":
                            self._handle_proxy_register(msg, draining=True)
                        else:
                            stop_loop = True
                            break
                    # 存活看门狗：Engine 退出、registry 断开或任一常驻角色 (bwrap/daemon/proxy) 死亡。
                    elif tag in ("caller", "registry") or (isinstance(tag, str) and tag.startswith("role:")):
                        stop_loop = True
                        break
                    # 空闲态不应收到 Daemon 主动消息或 EOF；触发即说明沙箱内 PID 1 异常。
                    elif tag == "daemon":
                        stop_loop = True
                        break
                    # 宿主机 Engine 下发指令（DESTROY_INSTANCE 或 RUN）。
                    elif tag == "control":
                        try:
                            raw, fds = receive_fds(self.control, _PERSISTENT_CONTROL_MAX_BYTES, max_fds=4)
                        except (BlockingIOError, InterruptedError):
                            continue
                        except (OSError, ValueError):
                            stop_loop = True
                            break
                        if not raw:
                            stop_loop = True
                            break
                        try:
                            header = json.loads(raw)
                        except ValueError:
                            for fd in fds:
                                _close_quiet(fd)
                            stop_loop = True
                            break
                        mtype = header.get("type")
                        if mtype == "DESTROY_INSTANCE":
                            for fd in fds:
                                _close_quiet(fd)
                            destroy_requested = True
                            stop_loop = True
                            break
                        if mtype != "RUN":
                            for fd in fds:
                                _close_quiet(fd)
                            stop_loop = True
                            break
                        # 同步执行一次请求；keep_alive=False 表示需要跳出循环销毁整实例。
                        keep_alive, abort_result = self._execute_one_run(raw, header, fds)
                        if not keep_alive:
                            stop_loop = True
                            break
                if stop_loop:
                    break
        except _Stop as exc:
            startup_error = exc
        except Exception:
            startup_error = _setup_error("supervisor", "startup_failed")

        # 统一销毁阶段：先关闭本进程仍持有的 lifetime 写端，再强杀并回收全部子进程。
        if self.proxy_writer is not None:
            _close_quiet(self.proxy_writer)
            self.proxy_writer = None
        try:
            complete = self._finish()
        except Exception:
            complete = False
        finally:
            self._kill_and_close_proxy_workers()
            try:
                self.registry.close()
            except OSError:
                pass
            if not self.resources.close():
                complete = False
            self.watched.close()
            self.stack.close()

        try:
            if startup_error is not None:
                status = startup_error.status if complete else "cleanup_error"
                _send_json_msg(self.control, {
                    "type": "INSTANCE_ERROR",
                    "status": status,
                    "error_stage": startup_error.stage if complete else "cleanup",
                    "error_code": startup_error.code if complete else "cleanup_unconfirmed",
                    "cleanup_complete": complete,
                })
            elif abort_result is not None:
                if not complete:
                    initial = abort_result.get("initial_status") or abort_result["status"]
                    self._send_run_result(
                        abort_result["run_id"],
                        status="cleanup_error",
                        exit_code=abort_result.get("exit_code"),
                        term_signal=abort_result.get("term_signal"),
                        command_started=abort_result.get("command_started"),
                        cleanup_complete=False,
                        limit_reason=abort_result.get("limit_reason"),
                        error_stage="cleanup",
                        error_code="cleanup_unconfirmed",
                        initial_status=initial,
                    )
                else:
                    self._send_run_result(
                        abort_result["run_id"],
                        status=abort_result["status"],
                        exit_code=abort_result.get("exit_code"),
                        term_signal=abort_result.get("term_signal"),
                        command_started=abort_result.get("command_started"),
                        cleanup_complete=True,
                        limit_reason=abort_result.get("limit_reason"),
                        error_stage=abort_result.get("error_stage"),
                        error_code=abort_result.get("error_code"),
                        initial_status=abort_result.get("initial_status"),
                    )
            elif destroy_requested:
                _send_json_msg(self.control, {
                    "type": "INSTANCE_DESTROYED",
                    "instance_id": self.payload.instance_id,
                    "cleanup_complete": complete,
                })
        except OSError:
            pass


def main_persistent() -> None:
    bootstrap, control_fd, registry_fd, caller = map(int, sys.argv[1:5])
    with socket.socket(fileno=control_fd) as control, socket.socket(fileno=registry_fd) as registry:
        prctl(PR_SET_DUMPABLE, 0)
        prctl(PR_SET_CHILD_SUBREAPER, 1)
        try:
            payload = decode_instance_payload(unpack(bootstrap))
        except (OSError, ValueError, TypeError):
            try:
                _send_json_msg(control, {
                    "type": "INSTANCE_ERROR",
                    "status": "setup_error",
                    "error_stage": "protocol",
                    "error_code": "invalid_payload",
                    "cleanup_complete": True,
                })
            except OSError:
                pass
            return
        PersistentSupervisor(payload, control, registry, caller).serve()
