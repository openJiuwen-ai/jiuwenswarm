# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit and Linux primitive tests for Enclio persistent sandbox foundation (PR 1)."""

from __future__ import annotations

import fcntl
import json
import os
import platform
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import Deployment, EgressRules, Mount, SandboxPolicy
from jiuwenbox.enclio._file_worker import (
    EXIT_IO_ERROR,
    EXIT_IS_DIRECTORY,
    EXIT_NOT_FOUND,
    EXIT_OK,
    EXIT_TOO_LARGE,
)
from jiuwenbox.enclio._filters import (
    PROXY_LIFETIME_FD_SLOT,
    build_proxy_worker_guard_bpf,
    build_tool_worker_guard_bpf,
)
from jiuwenbox.enclio._linux import (
    anonymous_file,
    is_sealed_memfd,
    receive_fds,
    send_fds,
    set_blocking,
    set_cloexec,
    set_nonblocking,
    socket_pair,
)
from jiuwenbox.enclio._mounts import (
    build_bwrap_args_with_snapshot,
    verify_mount_roots,
)
from jiuwenbox.enclio._policy import (
    FileOpRequest,
    compile_plan,
    snapshot_deployment,
    snapshot_file_op,
    validate_persistent_policy,
)
from jiuwenbox.enclio._protocol import (
    PROTOCOL_VERSION,
    BwrapArgs,
    CgroupLimits,
    CommandPayload,
    InstancePayload,
    NetworkPayload,
    PersistentRequest,
    decode_instance_payload,
    decode_persistent_request,
    encode_instance_payload,
    encode_persistent_request,
)
from jiuwenbox.models.policy import (
    ArchitectureSyscallPolicy,
    BindRootEntries,
    CgroupPolicy,
    FilesystemPolicy,
    SyscallPolicy,
)

_SRC_ROOT = str(Path(__file__).resolve().parents[2] / "src")


class TestPersistentFoundationUnit:
    @staticmethod
    @pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
    def test_worker_and_proxy_guard_bpfs_compile_deterministically(arch: str):
        tool_bpf = build_tool_worker_guard_bpf(arch)
        proxy_bpf = build_proxy_worker_guard_bpf(PROXY_LIFETIME_FD_SLOT, arch)
        assert len(tool_bpf) > 0 and len(tool_bpf) % 8 == 0
        assert len(proxy_bpf) > 0 and len(proxy_bpf) % 8 == 0
        assert len(tool_bpf) // 8 <= 4096
        assert len(proxy_bpf) // 8 <= 4096
        assert tool_bpf == build_tool_worker_guard_bpf(arch)
        assert proxy_bpf == build_proxy_worker_guard_bpf(PROXY_LIFETIME_FD_SLOT, arch)

    @staticmethod
    def test_unsupported_arch_and_slot_fail_closed():
        with pytest.raises(ValueError, match="unsupported_seccomp_arch"):
            build_tool_worker_guard_bpf("riscv64")
        with pytest.raises(ValueError, match="unsupported_seccomp_arch"):
            build_proxy_worker_guard_bpf(PROXY_LIFETIME_FD_SLOT, "riscv64")
        with pytest.raises(ValueError, match="invalid_lifetime_fd_slot"):
            build_proxy_worker_guard_bpf(2, "x86_64")

    @staticmethod
    def test_instance_payload_roundtrip_and_validation():
        bwrap = BwrapArgs(
            binary="/usr/bin/bwrap",
            prefix=(
                "/usr/bin/bwrap", "--unshare-user", "--unshare-pid", "--unshare-net",
                "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--as-pid-1",
                "--cap-drop", "ALL",
            ),
            suffix=("--new-session", "--clearenv"),
            sandbox_python="/usr/bin/python3",
        )
        payload = InstancePayload(
            version=PROTOCOL_VERSION,
            generation_id="gen-abc123",
            instance_id="inst-def456",
            startup=10.0,
            startup_deadline=12345.0,
            cleanup=2.0,
            identity=(1000, 1000),
            service_identity=(1000, 1000),
            bwrap=bwrap,
            limits=CgroupLimits(),
            network=NetworkPayload(mode="isolated", rules_json=EgressRules().to_json()),
            bpf="060000000000ff7f",
            worker_bpf=build_tool_worker_guard_bpf("x86_64").hex(),
            proxy_worker_bpf=build_proxy_worker_guard_bpf(PROXY_LIFETIME_FD_SLOT, "x86_64").hex(),
            environment=(("LANG", "C.UTF-8"),),
        )
        decoded = decode_instance_payload(encode_instance_payload(payload))
        assert decoded == payload

        bad = encode_instance_payload(payload)
        bad["worker_bpf"] = ""
        with pytest.raises(ValueError, match="invalid_worker_bpf"):
            decode_instance_payload(bad)

        bad_proxy = encode_instance_payload(payload)
        bad_proxy["proxy_worker_bpf"] = ""
        with pytest.raises(ValueError, match="invalid_proxy_worker_bpf"):
            decode_instance_payload(bad_proxy)

        bad_id = encode_instance_payload(payload)
        bad_id["instance_id"] = "../escape"
        with pytest.raises(ValueError):
            decode_instance_payload(bad_id)

    @staticmethod
    def test_persistent_request_roundtrip_exec_and_file_ops():
        exec_req = PersistentRequest(
            version=PROTOCOL_VERSION,
            generation_id="gen-1",
            instance_id="inst-1",
            run_id="lite-1",
            operation="exec",
            deadline=999.5,
            command=CommandPayload(argv=("/bin/true",), cwd="/workspace", env=(("A", "1"),)),
        )
        assert decode_persistent_request(encode_persistent_request(exec_req)) == exec_req

        for op_req in (
            FileOpRequest(operation="read_file", path="/workspace/a.txt"),
            FileOpRequest(operation="write_file", path="/workspace/b.txt", content=b"hi", mode=0o640),
            FileOpRequest(operation="list_dir", path="/workspace", recursive=True, max_depth=2),
            FileOpRequest(operation="search_files", path="/workspace", patterns=("*.py",), exclude_patterns=("*.pyc",)),
        ):
            spec = snapshot_file_op(op_req, 1024, 1024)
            req = PersistentRequest(
                version=PROTOCOL_VERSION,
                generation_id="gen-1",
                instance_id="inst-1",
                run_id="lite-2",
                operation=op_req.operation,
                deadline=999.5,
                file_op=spec,
            )
            assert decode_persistent_request(encode_persistent_request(req)) == req

        bad = encode_persistent_request(exec_req)
        bad["operation"] = "bogus"
        with pytest.raises(ValueError):
            decode_persistent_request(bad)

    @staticmethod
    def test_validate_persistent_policy_fail_fast(tmp_path):
        dep = snapshot_deployment(
            Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),)),
            _SRC_ROOT,
        )
        base = SandboxPolicy(mounts=(Mount(str(tmp_path), "/work"),), default_cwd="/work")
        validate_persistent_policy(base, compile_plan(base, dep))

        cg_policy = replace(base, limits=CgroupPolicy(memory_max="64M"))
        with pytest.raises(ValueError, match="cgroup"):
            validate_persistent_policy(cg_policy, compile_plan(cg_policy, dep))

        dyn_policy = SandboxPolicy(mounts=(Mount("/tmp/$DYNAMIC_SEG", "/work"),), default_cwd="/work")
        with pytest.raises(ValueError, match="dynamic"):
            validate_persistent_policy(dyn_policy, compile_plan(dyn_policy, dep))

        bre_policy = replace(
            base,
            filesystem_policy=FilesystemPolicy(
                bind_root_entries=[BindRootEntries(host_root=str(tmp_path), sandbox_path="/extra", mode="ro")],
            ),
        )
        with pytest.raises(ValueError, match="bind_root_entries"):
            validate_persistent_policy(bre_policy, compile_plan(bre_policy, dep))

        # Blocking prctl alone must fail fast (Daemon PR_SET_DUMPABLE & install_bpf require prctl).
        sc_prctl = SyscallPolicy(
            x86_64=ArchitectureSyscallPolicy(blocked=["prctl"]),
            arm64=ArchitectureSyscallPolicy(blocked=["prctl"]),
        )
        prctl_policy = replace(base, syscall=sc_prctl)
        with pytest.raises(ValueError, match="prctl"):
            validate_persistent_policy(prctl_policy, compile_plan(prctl_policy, dep))

        # Blocking seccomp alone (while prctl remains allowed) is permitted.
        sc_only = SyscallPolicy(
            x86_64=ArchitectureSyscallPolicy(blocked=["seccomp"]),
            arm64=ArchitectureSyscallPolicy(blocked=["seccomp"]),
        )
        seccomp_only = replace(base, syscall=sc_only)
        validate_persistent_policy(seccomp_only, compile_plan(seccomp_only, dep))

    @staticmethod
    def test_mount_root_snapshot_detects_replacement_and_missing_appearance(tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        opt_missing = tmp_path / "opt-missing"
        dep = snapshot_deployment(
            Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),)),
            _SRC_ROOT,
        )
        policy = SandboxPolicy(
            mounts=(Mount(str(ws), "/workspace"),),
            filesystem_policy=FilesystemPolicy(
                bind_mounts=[{"host_path": str(opt_missing), "sandbox_path": "/opt-missing", "mode": "ro"}],
            ),
            default_cwd="/workspace",
        )
        plan = compile_plan(policy, dep)
        _, snap = build_bwrap_args_with_snapshot(dep, plan)
        assert verify_mount_roots(snap) is True

        (ws / "hello.txt").write_text("hi", encoding="utf-8")
        assert verify_mount_roots(snap) is True

        ws_old = tmp_path / "ws_old"
        ws.rename(ws_old)
        ws.mkdir()
        assert verify_mount_roots(snap) is False

        ws.rmdir()
        ws_old.rename(ws)
        assert verify_mount_roots(snap) is True
        opt_missing.mkdir()
        assert verify_mount_roots(snap) is False

    @staticmethod
    def test_mount_root_snapshot_covers_dev_bind_runtime_and_dual_target_race(tmp_path, monkeypatch):
        from jiuwenbox.supervisor import bwrap as bwrap_mod

        ws = tmp_path / "ws"
        ws.mkdir()
        dev_src = tmp_path / "fake-dev"
        dev_src.write_bytes(b"v1")
        missing_runtime = tmp_path / "missing-rt"
        dual_src = tmp_path / "dual-src"
        rt_mounts = (Mount("/usr", "/usr", mode="ro"), Mount(str(missing_runtime), "/rt-opt", mode="ro"))
        dep = snapshot_deployment(Deployment(runtime_mounts=rt_mounts), _SRC_ROOT)
        policy = SandboxPolicy(
            mounts=(Mount(str(ws), "/workspace"),),
            filesystem_policy=FilesystemPolicy(
                bind_mounts=[
                    {"host_path": str(dual_src), "sandbox_path": "/opt/a", "mode": "ro"},
                    {"host_path": str(dual_src), "sandbox_path": "/opt/b", "mode": "ro"},
                ],
                device=[{"host_path": str(dev_src), "sandbox_path": "/dev/custom"}],
            ),
            default_cwd="/workspace",
        )
        plan = compile_plan(policy, dep)

        # Simulate dual_src appearing between the first rule (/opt/a, skipped) and second rule (/opt/b, admitted).
        orig_classify = getattr(bwrap_mod, "_classify_bind_source")
        seen_dual = 0

        def _racy_classify(path: str):
            nonlocal seen_dual
            if path == str(dual_src):
                seen_dual += 1
                if seen_dual == 1:
                    return "does not exist"
                dual_src.mkdir(exist_ok=True)
            return orig_classify(path)

        monkeypatch.setattr(bwrap_mod, "_classify_bind_source", _racy_classify)
        _, snap = build_bwrap_args_with_snapshot(dep, plan)
        assert str(missing_runtime) in snap.skipped_missing
        assert str(dual_src) in snap.skipped_missing
        # Because rule 1 (/opt/a) was skipped while dual_src now exists, verify must fail immediately.
        assert verify_mount_roots(snap) is False

        # Clean snapshot without dual_src race: verify dev-bind replacement & runtime appearance.
        monkeypatch.setattr(bwrap_mod, "_classify_bind_source", orig_classify)
        _, snap2 = build_bwrap_args_with_snapshot(dep, plan)
        assert verify_mount_roots(snap2) is True

        dev_old = tmp_path / "fake-dev-old"
        dev_src.rename(dev_old)
        dev_src.write_bytes(b"v2")
        assert verify_mount_roots(snap2) is False

        dev_src.unlink()
        dev_old.rename(dev_src)
        assert verify_mount_roots(snap2) is True

        missing_runtime.mkdir()
        assert verify_mount_roots(snap2) is False

    @staticmethod
    def test_mount_root_snapshot_root_bind_and_broken_symlink_no_false_positive(tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        dangling_target = tmp_path / "dangling-target"
        broken_link = tmp_path / "broken-link"
        broken_link.symlink_to(dangling_target)

        dep = snapshot_deployment(
            Deployment(runtime_mounts=(Mount("/usr", "/usr", mode="ro"),)),
            _SRC_ROOT,
        )
        policy = SandboxPolicy(
            mounts=(Mount(str(ws), "/workspace"),),
            filesystem_policy=FilesystemPolicy(
                bind_mounts=[
                    {"host_path": "/", "sandbox_path": "/", "mode": "ro"},
                    {"host_path": "/usr", "sandbox_path": "/usr", "mode": "ro"},
                    {"host_path": str(broken_link), "sandbox_path": "/broken", "mode": "ro"},
                ],
            ),
            default_cwd="/workspace",
        )
        plan = compile_plan(policy, dep)
        _, snap = build_bwrap_args_with_snapshot(dep, plan)
        # /usr is covered by "/" bind optimization and must NOT be misclassified as skipped_missing.
        assert "/usr" not in snap.skipped_missing
        assert str(broken_link) in snap.skipped_missing
        # Broken symlink whose target still does not exist must NOT cause spurious rebuilds.
        assert verify_mount_roots(snap) is True

        # Once the symlink's target becomes available, verify_mount_roots must detect it.
        dangling_target.mkdir()
        assert verify_mount_roots(snap) is False

    @staticmethod
    def test_daemon_handle_run_rejects_malformed_request_before_fork(monkeypatch):
        from jiuwenbox.enclio import _daemon

        fork_called = False

        def _forbid_fork():
            nonlocal fork_called
            fork_called = True
            raise AssertionError("os.fork must not be reached for malformed requests")

        monkeypatch.setattr(_daemon.os, "fork", _forbid_fork)
        ctx = getattr(_daemon, "_DaemonContext")(
            control=None,
            wakeup_r=-1,
            generation_id="gen-1",
            instance_id="inst-1",
            base_env={},
            network_mode="host",
            worker_bpf=b"",
            cleanup_budget=1.0,
        )
        handle_run = getattr(_daemon, "_handle_run")
        base_req = {
            "version": PROTOCOL_VERSION,
            "generation_id": "gen-1",
            "instance_id": "inst-1",
            "run_id": "lite-1",
            "operation": "exec",
            "deadline": None,
            "command": {"argv": ["/bin/true"], "cwd": "/workspace", "env": {}},
            "file_op": None,
        }
        for bad_patch in (
            {"version": 999},
            {"run_id": "../escape"},
            {"operation": "bogus"},
            {"command": None},
        ):
            bad_req = {**base_req, **bad_patch}
            ok = handle_run(ctx, bad_req, (-1, -1, -1))
            assert ok is False
            assert fork_called is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only primitives")
class TestPersistentFoundationLinux:
    @staticmethod
    def test_linux_ipc_memfd_and_nonblocking_helpers():
        fd = anonymous_file(b"sealed-payload")
        try:
            assert is_sealed_memfd(fd) is True
            left, right = socket_pair()
            try:
                set_nonblocking(left.fileno())
                assert bool(fcntl.fcntl(left.fileno(), fcntl.F_GETFL) & os.O_NONBLOCK)
                set_blocking(left.fileno())
                assert not (fcntl.fcntl(left.fileno(), fcntl.F_GETFL) & os.O_NONBLOCK)
                set_nonblocking(left.fileno())
                set_cloexec(left.fileno())
                assert bool(fcntl.fcntl(left.fileno(), fcntl.F_GETFD) & fcntl.FD_CLOEXEC)
                send_fds(right, b"hello", (fd,))
                data, received = receive_fds(left, 64, max_fds=1)
                assert data == b"hello" and len(received) == 1
                assert is_sealed_memfd(received[0]) is True
                os.close(received[0])

                send_fds(right, b"oversize-payload")
                with pytest.raises(ValueError, match="invalid_control_frame"):
                    receive_fds(left, 4, max_fds=0)
            finally:
                left.close()
                right.close()
        finally:
            os.close(fd)

    @staticmethod
    def test_file_worker_read_write_list_search_and_safety(tmp_path):
        def run_op(
            op_req: FileOpRequest,
            *,
            max_in: int = 4096,
            max_out: int = 4096,
            stdin_bytes: bytes = b"",
        ) -> subprocess.CompletedProcess:
            spec = snapshot_file_op(op_req, max_in, max_out)
            script = (
                "import json, sys\n"
                "from jiuwenbox.enclio._file_worker import run_file_op\n"
                "sys.exit(run_file_op(json.loads(sys.argv[1])))\n"
            )
            env = {**os.environ, "PYTHONPATH": _SRC_ROOT}
            return subprocess.run(
                [sys.executable, "-B", "-c", script, json.dumps(spec)],
                input=stdin_bytes,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )

        target = tmp_path / "sub" / "bin.dat"
        payload = bytes(range(256))
        w = run_op(
            FileOpRequest(operation="write_file", path=str(target), content=payload, mkdir_parents=True, mode=0o640),
            stdin_bytes=payload,
        )
        assert w.returncode == EXIT_OK, w.stderr.decode(errors="replace")
        assert target.read_bytes() == payload

        r = run_op(FileOpRequest(operation="read_file", path=str(target)))
        assert r.returncode == EXIT_OK and r.stdout == payload

        r_big = run_op(FileOpRequest(operation="read_file", path=str(target)), max_out=10)
        assert r_big.returncode == EXIT_TOO_LARGE

        r_dir = run_op(FileOpRequest(operation="read_file", path=str(tmp_path)))
        assert r_dir.returncode == EXIT_IS_DIRECTORY

        r_missing = run_op(FileOpRequest(operation="read_file", path=str(tmp_path / "nope")))
        assert r_missing.returncode == EXIT_NOT_FOUND

        fifo = tmp_path / "pipe.fifo"
        os.mkfifo(fifo)
        r_fifo = run_op(FileOpRequest(operation="read_file", path=str(fifo)))
        assert r_fifo.returncode == EXIT_IO_ERROR

        sym = tmp_path / "link.dat"
        sym.symlink_to(target)
        w_sym = run_op(
            FileOpRequest(operation="write_file", path=str(sym), content=b"hack", mkdir_parents=False),
            stdin_bytes=b"hack",
        )
        assert w_sym.returncode == EXIT_IO_ERROR

        hard = tmp_path / "hard.dat"
        os.link(target, hard)
        w_hard = run_op(
            FileOpRequest(operation="write_file", path=str(hard), content=b"hack", mkdir_parents=False),
            stdin_bytes=b"hack",
        )
        assert w_hard.returncode == EXIT_IO_ERROR
        assert target.read_bytes() == payload

        (tmp_path / "sub" / "keep.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "sub" / "drop.tmp").write_text("y = 2\n", encoding="utf-8")
        ls = run_op(FileOpRequest(operation="list_dir", path=str(tmp_path / "sub"), recursive=False))
        assert ls.returncode == EXIT_OK, ls.stderr.decode(errors="replace")
        names = {item["name"] for item in json.loads(ls.stdout)}
        assert {"bin.dat", "keep.py", "drop.tmp"} <= names

        sr = run_op(FileOpRequest(
            operation="search_files", path=str(tmp_path / "sub"),
            patterns=("*.py", "*.tmp"), exclude_patterns=("*.tmp",),
        ))
        assert sr.returncode == EXIT_OK, sr.stderr.decode(errors="replace")
        found = [item["name"] for item in json.loads(sr.stdout)]
        assert found == ["keep.py"]

        # P1-1: truncated upload (early EOF) and trailing bytes must NOT replace target.
        w_trunc = run_op(
            FileOpRequest(operation="write_file", path=str(target), content=b"A" * 100, mkdir_parents=False),
            stdin_bytes=b"short",
        )
        assert w_trunc.returncode == EXIT_IO_ERROR
        assert b"incomplete file upload" in w_trunc.stderr
        assert target.read_bytes() == payload

        w_extra = run_op(
            FileOpRequest(operation="write_file", path=str(target), content=b"12345", mkdir_parents=False),
            stdin_bytes=b"12345678",
        )
        assert w_extra.returncode == EXIT_IO_ERROR
        assert target.read_bytes() == payload

        # P1-2: ACL query error (e.g. EACCES) must fail closed and NOT replace target.
        spec_acl = snapshot_file_op(
            FileOpRequest(operation="write_file", path=str(target), content=b"new", mkdir_parents=False),
            4096, 4096,
        )
        acl_script = (
            "import errno, json, os, sys\n"
            "from jiuwenbox.enclio._file_worker import run_file_op\n"
            "def _deny(_target):\n"
            "    raise PermissionError(errno.EACCES, 'xattr denied')\n"
            "os.listxattr = _deny\n"
            "sys.exit(run_file_op(json.loads(sys.argv[1])))\n"
        )
        env = {**os.environ, "PYTHONPATH": _SRC_ROOT}
        w_acl = subprocess.run(
            [sys.executable, "-B", "-c", acl_script, json.dumps(spec_acl)],
            input=b"new",
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        assert w_acl.returncode == 13
        assert target.read_bytes() == payload

    @staticmethod
    def test_tool_worker_guard_bpf_kernel_enforcement():
        arch = platform.machine()
        if arch not in ("x86_64", "aarch64"):
            pytest.skip(f"unsupported arch {arch}")
        script = (
            "import ctypes, errno, os, platform, resource, signal, sys\n"
            "from jiuwenbox.enclio._filters import build_tool_worker_guard_bpf\n"
            "from jiuwenbox.enclio._linux import install_bpf\n"
            "arch = platform.machine()\n"
            "install_bpf(build_tool_worker_guard_bpf(arch))\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "cl = ctypes.c_long\n"
            "# Positive: self-signal, normal fork + child signal, self prlimit64\n"
            "os.kill(os.getpid(), 0)\n"
            "resource.getrlimit(resource.RLIMIT_NOFILE)\n"
            "child = os.fork()\n"
            "if child == 0:\n"
            "    os._exit(0)\n"
            "try:\n"
            "    os.kill(child, 0)\n"
            "except ProcessLookupError:\n"
            "    pass\n"
            "os.waitpid(child, 0)\n"
            "# Negative: kill(1/-1), tkill/tgkill(1), pidfd_open, ptrace, unshare, clone3, prlimit64\n"
            "for target in (1, -1):\n"
            "    try:\n"
            "        os.kill(target, 0)\n"
            "        raise AssertionError(f'kill({target}) succeeded')\n"
            "    except PermissionError:\n"
            "        pass\n"
            "nr_tkill = 200 if arch == 'x86_64' else 130\n"
            "nr_tgkill = 234 if arch == 'x86_64' else 131\n"
            "nr_ptrace = 101 if arch == 'x86_64' else 117\n"
            "nr_unshare = 272 if arch == 'x86_64' else 97\n"
            "nr_prlimit64 = 302 if arch == 'x86_64' else 261\n"
            "nr_clone3 = 435\n"
            "assert libc.syscall(cl(nr_tkill), cl(1), cl(0)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "assert libc.syscall(cl(nr_tgkill), cl(1), cl(1), cl(0)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "try:\n"
            "    os.pidfd_open(os.getpid())\n"
            "    raise AssertionError('pidfd_open succeeded')\n"
            "except PermissionError:\n"
            "    pass\n"
            "assert libc.syscall(cl(nr_ptrace), cl(0), cl(1), cl(0), cl(0)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "assert libc.syscall(cl(nr_unshare), cl(0x10000000)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "assert libc.syscall(cl(nr_prlimit64), cl(1), cl(0), cl(0), cl(0)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "assert libc.syscall(cl(nr_clone3), cl(0), cl(0)) == -1\n"
            "assert ctypes.get_errno() == errno.ENOSYS\n"
        )
        env = {**os.environ, "PYTHONPATH": _SRC_ROOT}
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")

    @staticmethod
    def test_proxy_worker_guard_bpf_enforces_slot_and_no_fork():
        arch = platform.machine()
        if arch not in ("x86_64", "aarch64"):
            pytest.skip(f"unsupported arch {arch}")
        script = (
            "import ctypes, errno, fcntl, os, platform, sys\n"
            "from jiuwenbox.enclio._filters import PROXY_LIFETIME_FD_SLOT, build_proxy_worker_guard_bpf\n"
            "from jiuwenbox.enclio._linux import install_bpf\n"
            "r, w = os.pipe2(os.O_CLOEXEC)\n"
            "os.dup2(w, PROXY_LIFETIME_FD_SLOT)\n"
            "os.close(w)\n"
            "install_bpf(build_proxy_worker_guard_bpf(PROXY_LIFETIME_FD_SLOT, platform.machine()))\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "cl, cu = ctypes.c_long, ctypes.c_ulong\n"
            "slot = PROXY_LIFETIME_FD_SLOT\n"
            "nr_close = 3 if platform.machine() == 'x86_64' else 57\n"
            "nr_close_range = 436\n"
            "assert libc.syscall(cl(nr_close), cu(slot)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "assert libc.syscall(cl(nr_close), cu((1 << 32) | slot)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "try:\n"
            "    os.dup2(r, slot)\n"
            "    raise AssertionError('dup2 onto protected slot succeeded')\n"
            "except PermissionError:\n"
            "    pass\n"
            "assert libc.syscall(cl(nr_close_range), cu(slot), cu(slot), cu(0)) == -1\n"
            "assert ctypes.get_errno() == errno.EPERM\n"
            "# Explicitly verify protected lifetime FD slot is still open after all close attempts\n"
            "assert fcntl.fcntl(slot, fcntl.F_GETFD) >= 0\n"
            "try:\n"
            "    os.fork()\n"
            "    raise AssertionError('fork succeeded')\n"
            "except PermissionError:\n"
            "    pass\n"
            "# Positive: closing an unrelated FD succeeds\n"
            "os.close(r)\n"
        )
        env = {**os.environ, "PYTHONPATH": _SRC_ROOT}
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
