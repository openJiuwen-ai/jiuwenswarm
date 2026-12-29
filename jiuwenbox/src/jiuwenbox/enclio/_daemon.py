# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Trusted persistent PID 1 daemon launched inside bubblewrap.

Pure-stdlib, single-threaded event loop:
- Verifies namespace identity, zero capabilities, and NoNewPrivs at startup.
- Registers PID 1 pidfd with Supervisor and (in isolated mode) creates and
  hands off the loopback proxy listener once per physical instance.
- For each RUN, forks an isolated Worker that resets inherited wakeup/signal
  state, strictly enforces an FD whitelist, enters its own session via setsid,
  installs Enclio's PID 1 protection second-layer BPF, and executes either
  argv (exec) or a fixed native file operation (_file_worker).
- Reaps all remaining PID-namespace processes via __WALL to ECHILD before
  confirming TREE_CLEAN.
"""

import errno
import importlib.util
import json
import mmap
import os
import resource
import select
import signal
import socket
import sys
import time


def _load_sibling(name: str):
    path = os.path.join(os.path.dirname(__file__), f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"trusted module {name!r} is unavailable")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


_linux = _load_sibling("_linux")
_file_worker = _load_sibling("_file_worker")
_protocol = _load_sibling("_protocol")
decode_persistent_request = _protocol.decode_persistent_request

PROXY_PORT = _linux.PROXY_PORT
PR_SET_DUMPABLE = _linux.PR_SET_DUMPABLE
WAIT_WALL = _linux.WAIT_WALL
close_extra = _linux.close_extra
close_fds_strict = _linux.close_fds_strict
close_stdio = _linux.close_stdio
create_nonblocking_loopback_listener = _linux.create_nonblocking_loopback_listener
install_bpf = _linux.install_bpf
is_sealed_memfd = _linux.is_sealed_memfd
prctl = _linux.prctl
receive_fds = _linux.receive_fds
send_fd = _linux.send_fd
set_blocking = _linux.set_blocking
set_cloexec = _linux.set_cloexec
set_nonblocking = _linux.set_nonblocking
unpack = _linux.unpack

_PROXY_URL = f"http://127.0.0.1:{PROXY_PORT}"
_PROXY_ENV = {
    "http_proxy": _PROXY_URL,
    "https_proxy": _PROXY_URL,
    "all_proxy": f"socks5h://127.0.0.1:{PROXY_PORT}",
    "no_proxy": "",
}
_CONTROL_MAX_BYTES = 32 * 1024


def _verify_view(identity: list[int]) -> None:
    if os.getpid() != 1 or (os.getuid(), os.getgid()) != tuple(identity):
        raise ValueError("invalid_namespace_identity")
    with open("/proc/self/status", encoding="ascii") as file:
        status = dict(line.split(":", 1) for line in file if ":" in line)
    if any(int(status[field], 16) for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")):
        raise ValueError("unexpected_capabilities")
    if int(status["NoNewPrivs"]) != 1:
        raise ValueError("no_new_privs_absent")


def _handoff_listener(proxy_fd: int, instance_id: str, timeout: float) -> None:
    listener = create_nonblocking_loopback_listener(PROXY_PORT)
    try:
        with socket.socket(fileno=proxy_fd) as channel:
            channel.settimeout(timeout)
            send_fd(channel, b"EL1/" + instance_id.encode("ascii"), listener.fileno())
            if channel.recv(2) != b"A":
                raise ValueError("invalid_proxy_ack")
    finally:
        listener.close()


def _send_json(channel: socket.socket, obj: dict) -> None:
    channel.send(json.dumps(obj, separators=(",", ":")).encode("utf-8"))


def _drain_pipe(fd: int) -> None:
    while True:
        try:
            if not os.read(fd, 4096):
                break
        except BlockingIOError:
            break
        except InterruptedError:
            continue


def _close_quiet(fd: int) -> None:
    if fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass


def _reap_tree(wakeup_r: int, control_fd: int, budget: float) -> bool:
    """Confirm no non-PID-1 child remains in the PID namespace using __WALL."""
    end = time.monotonic() + budget
    ctx = _DaemonContext(
        control=control,
        wakeup_r=wakeup_r,
        generation_id=generation_id,
        instance_id=instance_id,
        base_env=base_env,
        network_mode=network_mode,
        worker_bpf=worker_bpf,
        cleanup_budget=cleanup_budget,
    )

    poller = select.poll()
    poller.register(wakeup_r, select.POLLIN)
    poller.register(control_fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    while True:
        _drain_pipe(wakeup_r)
        try:
            while True:
                done, _ = os.waitpid(-1, os.WNOHANG | WAIT_WALL)
                if done == 0:
                    break
        except ChildProcessError:
            return True
        if time.monotonic() >= end:
            return False
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass
        remaining_ms = max(1, int((end - time.monotonic()) * 1000))
        events = poller.poll(min(remaining_ms, 20))
        for fd, _ in events:
            if fd == control_fd:
                # Supervisor closed or aborted; PID 1 exit tears down namespace.
                getattr(os, "_exit")(0)


def _run_worker(
    req: dict,
    base_env: dict[str, str],
    network_mode: str,
    worker_bpf: bytes,
    stdin_fd: int,
    stdout_fd: int,
    stderr_fd: int,
    handshake_w: int,
    state: mmap.mmap,
) -> None:
    try:
        # 1. Reset inherited parent signal wakeup state before closing any FD.
        signal.set_wakeup_fd(-1)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)

        # 2. Wire per-request stdio (guaranteed blocking semantics without ioctl).
        if stdin_fd >= 0:
            os.dup2(stdin_fd, 0)
            set_blocking(0)
        else:
            devnull = os.open("/dev/null", os.O_RDONLY | os.O_CLOEXEC, 0o600)
            os.dup2(devnull, 0)
            os.close(devnull)
        os.dup2(stdout_fd, 1)
        set_blocking(1)
        os.dup2(stderr_fd, 2)
        set_blocking(2)

        # 3. Strictly close every FD outside {0, 1, 2, handshake_w}.
        set_cloexec(handshake_w)
        close_fds_strict({handshake_w})

        # 4. Detach session/process group from PID 1 before installing BPF.
        os.setsid()

        operation = req["operation"]
        if operation == "exec":
            command = req["command"]
            try:
                os.chdir(command["cwd"])
            except OSError as exc:
                try:
                    os.write(2, f"failed to start command: {exc}\n".encode("utf-8", "replace"))
                except OSError:
                    pass
                try:
                    os.write(handshake_w, f"C{exc.errno or errno.EIO}".encode("ascii"))
                except OSError:
                    pass
                state[0] = 3
                getattr(os, "_exit")(125)

            try:
                install_bpf(worker_bpf)
            except BaseException:
                try:
                    os.write(handshake_w, b"F")
                except OSError:
                    pass
                state[0] = 4
                getattr(os, "_exit")(125)

            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "TMPDIR": "/tmp",
                **base_env,
                **command["env"],
            }
            if network_mode == "isolated":
                env.update(_PROXY_ENV)
                env.update({k.upper(): v for k, v in _PROXY_ENV.items()})
            argv = command["argv"]
            state[0] = 1
            os.execvpe(argv[0], argv, env)
        else:
            try:
                install_bpf(worker_bpf)
            except BaseException:
                try:
                    os.write(handshake_w, b"F")
                except OSError:
                    pass
                state[0] = 4
                getattr(os, "_exit")(125)
            state[0] = 1
            os.close(handshake_w)
            code = _file_worker.run_file_op(req["file_op"])
            getattr(os, "_exit")(code)
    except BaseException:
        try:
            os.write(handshake_w, b"E")
        except OSError:
            pass
        state[0] = 2
    getattr(os, "_exit")(125)


class _DaemonContext:
    __slots__ = (
        "control",
        "wakeup_r",
        "generation_id",
        "instance_id",
        "base_env",
        "network_mode",
        "worker_bpf",
        "cleanup_budget",
    )

    def __init__(
        self,
        control: socket.socket,
        wakeup_r: int,
        generation_id: str,
        instance_id: str,
        base_env: dict[str, str],
        network_mode: str,
        worker_bpf: bytes,
        cleanup_budget: float,
    ) -> None:
        self.control = control
        self.wakeup_r = wakeup_r
        self.generation_id = generation_id
        self.instance_id = instance_id
        self.base_env = base_env
        self.network_mode = network_mode
        self.worker_bpf = worker_bpf
        self.cleanup_budget = cleanup_budget


def _handle_run(
    ctx: _DaemonContext,
    req: dict,
    stdio: tuple[int, int, int],
) -> bool:
    """Execute one request inside a forked Worker; return False on fatal daemon error."""
    stdin_fd, stdout_fd, stderr_fd = stdio
    control = ctx.control
    wakeup_r = ctx.wakeup_r
    cleanup_budget = ctx.cleanup_budget
    try:
        decoded = decode_persistent_request(req)
    except (ValueError, TypeError):
        _close_quiet(stdin_fd)
        _close_quiet(stdout_fd)
        _close_quiet(stderr_fd)
        return False
    run_id = decoded.run_id
    if decoded.generation_id != ctx.generation_id or decoded.instance_id != ctx.instance_id:
        _close_quiet(stdin_fd)
        _close_quiet(stdout_fd)
        _close_quiet(stderr_fd)
        return False

    state = mmap.mmap(-1, 1, flags=mmap.MAP_SHARED)
    hs_r, hs_w = os.pipe2(os.O_CLOEXEC)
    pid = -1
    try:
        _send_json(control, {"type": "POSSIBLE", "run_id": run_id})
        pid = os.fork()
        if pid == 0:
            os.close(hs_r)
            _run_worker(
                req, ctx.base_env, ctx.network_mode, ctx.worker_bpf,
                stdin_fd, stdout_fd, stderr_fd, hs_w, state,
            )
    finally:
        # Parent immediately drops its copies of per-run stdio and handshake_w
        # so Engine reliably observes EOF once the Worker finishes.
        _close_quiet(hs_w)
        _close_quiet(stdin_fd)
        _close_quiet(stdout_fd)
        _close_quiet(stderr_fd)

    if pid <= 0:
        _close_quiet(hs_r)
        state.close()
        return False

    hs_poller = select.poll()
    hs_poller.register(hs_r, select.POLLIN | select.POLLHUP)
    hs_poller.register(control.fileno(), select.POLLIN | select.POLLHUP | select.POLLERR)
    while state[0] not in (2, 3, 4):
        events = hs_poller.poll(10)
        ready = False
        for fd, _ in events:
            if fd == control.fileno():
                _close_quiet(hs_r)
                state.close()
                getattr(os, "_exit")(0)
            if fd == hs_r:
                ready = True
        if ready:
            break

    try:
        hs_data = os.read(hs_r, 32)
    except OSError:
        hs_data = b""
    _close_quiet(hs_r)
    byte0 = state[0]
    state.close()

    if byte0 == 4 or hs_data == b"F":
        _reap_tree(wakeup_r, control.fileno(), cleanup_budget)
        _send_json(control, {
            "type": "RUN_ERROR",
            "run_id": run_id,
            "stage": "seccomp",
            "code": "worker_filter_failed",
            "tree_clean": False,
        })
        return False

    if byte0 == 3 and hs_data.startswith(b"C") and hs_data[1:].isdigit():
        err_no = int(hs_data[1:])
        tree_clean = _reap_tree(wakeup_r, control.fileno(), cleanup_budget)
        _send_json(control, {
            "type": "RUN_ERROR",
            "run_id": run_id,
            "stage": "cwd",
            "errno": err_no,
            "tree_clean": tree_clean,
        })
        return tree_clean

    if byte0 != 1 or hs_data:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        tree_clean = _reap_tree(wakeup_r, control.fileno(), cleanup_budget)
        _send_json(control, {
            "type": "RUN_ERROR",
            "run_id": run_id,
            "stage": "exec",
            "code": "target_exec_failed",
            "tree_clean": tree_clean,
        })
        return tree_clean

    _send_json(control, {"type": "STARTED", "run_id": run_id})

    # Wait for main Worker exit while staying responsive to control aborts.
    exit_status: int | None = None
    run_poller = select.poll()
    run_poller.register(wakeup_r, select.POLLIN)
    run_poller.register(control.fileno(), select.POLLIN | select.POLLHUP | select.POLLERR)
    while exit_status is None:
        _drain_pipe(wakeup_r)
        try:
            while True:
                done, status = os.waitpid(-1, os.WNOHANG | WAIT_WALL)
                if done == 0:
                    break
                if done == pid:
                    exit_status = status
        except ChildProcessError:
            break
        if exit_status is not None:
            break
        for fd, _ in run_poller.poll():
            if fd == control.fileno():
                getattr(os, "_exit")(0)

    tree_clean = _reap_tree(wakeup_r, control.fileno(), cleanup_budget)
    exit_code = os.waitstatus_to_exitcode(exit_status) if exit_status is not None else -signal.SIGKILL
    _send_json(control, {
        "type": "RUN_DONE",
        "run_id": run_id,
        "exit_status": exit_code,
        "tree_clean": tree_clean,
    })
    return tree_clean


def _serve(bootstrap: dict, control: socket.socket) -> None:
    _verify_view(bootstrap["identity"])
    os.chdir("/")
    generation_id = bootstrap["generation_id"]
    instance_id = bootstrap["instance_id"]
    startup = float(bootstrap["startup"])
    cleanup_budget = float(bootstrap["cleanup"])
    base_env = dict(bootstrap["environment"])
    network_mode = bootstrap["network_mode"]
    worker_bpf = bytes.fromhex(bootstrap["worker_bpf"])
    proxy_fd = int(bootstrap["proxy_fd"])

    pidfd = os.pidfd_open(os.getpid())
    try:
        send_fd(control, b"K", pidfd)
        control.settimeout(startup)
        if control.recv(2) != b"A":
            raise ValueError("daemon_registration_failed")
        control.settimeout(None)
    finally:
        os.close(pidfd)

    if proxy_fd >= 0:
        _handoff_listener(proxy_fd, instance_id, startup)

    wakeup_r, wakeup_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wakeup_w, warn_on_full_buffer=False)
    close_extra(control.fileno(), wakeup_r, wakeup_w)
    set_nonblocking(control.fileno())
    _send_json(control, {"type": "DAEMON_READY", "instance_id": instance_id})

    ctx = _DaemonContext(
        control=control,
        wakeup_r=wakeup_r,
        generation_id=generation_id,
        instance_id=instance_id,
        base_env=base_env,
        network_mode=network_mode,
        worker_bpf=worker_bpf,
        cleanup_budget=cleanup_budget,
    )

    poller = select.poll()
    poller.register(control.fileno(), select.POLLIN | select.POLLHUP | select.POLLERR)
    poller.register(wakeup_r, select.POLLIN)

    while True:
        for fd, revents in poller.poll():
            if fd == wakeup_r:
                _drain_pipe(wakeup_r)
                try:
                    while os.waitpid(-1, os.WNOHANG | WAIT_WALL)[0] > 0:
                        pass
                except ChildProcessError:
                    pass
                continue
            if revents & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                return
            try:
                raw, fds = receive_fds(control, _CONTROL_MAX_BYTES, max_fds=4)
            except BlockingIOError:
                continue
            if not raw:
                return
            try:
                msg = json.loads(raw)
            except ValueError:
                for extra_fd in fds:
                    _close_quiet(extra_fd)
                return
            msg_type = msg.get("type")
            if msg_type == "SHUTDOWN":
                for extra_fd in fds:
                    _close_quiet(extra_fd)
                return
            if msg_type != "RUN":
                for extra_fd in fds:
                    _close_quiet(extra_fd)
                return

            has_memfd = bool(msg.get("memfd"))
            has_stdin = bool(msg.get("has_stdin"))
            expected_fds = (1 if has_memfd else 0) + (3 if has_stdin else 2)
            if len(fds) != expected_fds:
                for extra_fd in fds:
                    _close_quiet(extra_fd)
                return

            idx = 0
            if has_memfd:
                payload_fd = fds[idx]
                idx += 1
                if not is_sealed_memfd(payload_fd):
                    for extra_fd in fds:
                        _close_quiet(extra_fd)
                    return
                try:
                    req = unpack(payload_fd)
                except (OSError, ValueError):
                    for extra_fd in fds[idx:]:
                        _close_quiet(extra_fd)
                    return
            else:
                req = msg.get("request")
                if not isinstance(req, dict):
                    for extra_fd in fds:
                        _close_quiet(extra_fd)
                    return

            if has_stdin:
                stdin_fd, stdout_fd, stderr_fd = fds[idx], fds[idx + 1], fds[idx + 2]
            else:
                stdin_fd, stdout_fd, stderr_fd = -1, fds[idx], fds[idx + 1]

            ok = _handle_run(ctx, req, (stdin_fd, stdout_fd, stderr_fd))
            if not ok:
                return


def main() -> None:
    bootstrap_fd, control_fd = map(int, sys.argv[1:3])
    with socket.socket(fileno=control_fd) as control:
        try:
            bootstrap = unpack(bootstrap_fd)
            close_stdio()
            close_extra(control_fd, int(bootstrap["proxy_fd"]))
            prctl(PR_SET_DUMPABLE, 0)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            _serve(bootstrap, control)
        except BaseException:
            try:
                _send_json(control, {"type": "DAEMON_ERROR"})
            except OSError:
                pass
            getattr(os, "_exit")(125)
    getattr(os, "_exit")(0)


if __name__ == "__main__":
    main()
