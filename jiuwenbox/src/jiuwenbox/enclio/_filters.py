# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Fixed transport filter for the host-side proxy."""

import ctypes
import errno
import functools
import os
import platform
import socket
import struct

from ._linux import PR_SET_NO_NEW_PRIVS, PR_SET_PDEATHSIG, prctl

PROXY_LIFETIME_FD_SLOT = 64

# ── Classic BPF constants (linux/bpf_common.h, linux/seccomp.h) ──
_BPF_LD = 0x00
_BPF_ALU = 0x04
_BPF_JMP = 0x05
_BPF_RET = 0x06
_BPF_W = 0x00
_BPF_ABS = 0x20
_BPF_K = 0x00
_BPF_AND = 0x50
_BPF_JA = 0x00
_BPF_JEQ = 0x10
_BPF_JSET = 0x40

_SECCOMP_RET_ALLOW = 0x7FFF_0000
_SECCOMP_RET_ERRNO = 0x0005_0000
_SECCOMP_RET_KILL_PROCESS = 0x8000_0000
_ERRNO_EPERM = 1
_ERRNO_ENOSYS = 38

_AUDIT_ARCH_X86_64 = 0xC000_003E
_AUDIT_ARCH_AARCH64 = 0xC000_00B7
_X32_SYSCALL_BIT = 0x4000_0000

# struct seccomp_data offsets (little-endian x86_64 / aarch64)
_OFF_NR = 0
_OFF_ARCH = 4
_OFF_ARG0_LO = 16
_OFF_ARG0_HI = 20
_OFF_ARG1_LO = 24

_CLONE_VM = 0x0000_0100
_CLONE_SIGHAND = 0x0000_0800
_CLONE_PARENT = 0x0000_8000
_CLONE_THREAD = 0x0001_0000
_CLONE_NS_MASK = 0x7E02_0080
_CLONE_THREAD_REQUIRED = _CLONE_THREAD | _CLONE_VM | _CLONE_SIGHAND
_CLONE_FORBIDDEN_FOR_THREAD = _CLONE_PARENT | _CLONE_NS_MASK

# Complete built-in UAPI syscall tables for Enclio persistent Worker filters
# (no runtime dependency on /usr/include headers; missing entries fail closed).
_SYSCALL_TABLES: dict[str, dict[str, int]] = {
    "x86_64": {
        "kill": 62,
        "tkill": 200,
        "tgkill": 234,
        "rt_sigqueueinfo": 129,
        "rt_tgsigqueueinfo": 297,
        "ptrace": 101,
        "process_vm_readv": 310,
        "process_vm_writev": 311,
        "process_madvise": 440,
        "process_mrelease": 448,
        "pidfd_open": 434,
        "pidfd_send_signal": 424,
        "pidfd_getfd": 438,
        "prlimit64": 302,
        "setpriority": 141,
        "ioprio_set": 251,
        "sched_setscheduler": 144,
        "sched_setparam": 142,
        "sched_setattr": 314,
        "sched_setaffinity": 203,
        "unshare": 272,
        "setns": 308,
        "clone": 56,
        "clone3": 435,
        "fork": 57,
        "vfork": 58,
        "io_uring_setup": 425,
        "io_uring_enter": 426,
        "io_uring_register": 427,
        "prctl": 157,
        "seccomp": 317,
        "close": 3,
        "dup2": 33,
        "dup3": 292,
        "close_range": 436,
    },
    "aarch64": {
        "kill": 129,
        "tkill": 130,
        "tgkill": 131,
        "rt_sigqueueinfo": 138,
        "rt_tgsigqueueinfo": 240,
        "ptrace": 117,
        "process_vm_readv": 270,
        "process_vm_writev": 271,
        "process_madvise": 440,
        "process_mrelease": 448,
        "pidfd_open": 434,
        "pidfd_send_signal": 424,
        "pidfd_getfd": 438,
        "prlimit64": 261,
        "setpriority": 140,
        "ioprio_set": 30,
        "sched_setscheduler": 119,
        "sched_setparam": 118,
        "sched_setattr": 274,
        "sched_setaffinity": 122,
        "unshare": 97,
        "setns": 268,
        "clone": 220,
        "clone3": 435,
        "io_uring_setup": 425,
        "io_uring_enter": 426,
        "io_uring_register": 427,
        "prctl": 167,
        "seccomp": 277,
        "close": 57,
        "dup3": 24,
        "close_range": 436,
    },
}

_ARCH_MAP = {
    "x86_64": ("x86_64", _AUDIT_ARCH_X86_64),
    "amd64": ("x86_64", _AUDIT_ARCH_X86_64),
    "aarch64": ("aarch64", _AUDIT_ARCH_AARCH64),
    "arm64": ("aarch64", _AUDIT_ARCH_AARCH64),
}


def _bpf_stmt(code: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, 0, 0, k & 0xFFFFFFFF)


def _bpf_jump(code: int, k: int, jt: int, jf: int) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k & 0xFFFFFFFF)


def _resolve_arch(machine: str | None) -> tuple[str, int, dict[str, int]]:
    raw = (machine or platform.machine()).lower()
    entry = _ARCH_MAP.get(raw)
    if entry is None:
        raise ValueError(f"unsupported_seccomp_arch:{raw}")
    canon, audit_arch = entry
    return canon, audit_arch, _SYSCALL_TABLES[canon]


def _require_nr(table: dict[str, int], name: str) -> int:
    nr = table.get(name)
    if nr is None:
        raise ValueError(f"missing_required_syscall:{name}")
    return nr


def _append_guarded_block(prog: bytearray, nr: int, body: bytes) -> None:
    """Wrap *body* in a reload-nr + JEQ guard so prior arg loads never clobber A."""
    skip = len(body) // 8
    prog += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_NR)
    prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, nr, 0, skip)
    prog += body


def _emit_arg_deny(arg_offset: int, denied_values: tuple[int, ...]) -> bytes:
    """Return a BPF body returning EPERM if the 32-bit arg at *arg_offset* matches any value."""
    body = bytearray()
    body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, arg_offset)
    n = len(denied_values)
    for idx, val in enumerate(denied_values):
        # Jump to the trailing EPERM RET (index 1 + n + 1) on match.
        jt = (n - 1 - idx) + 1
        body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, val, jt, 0)
    body += _bpf_jump(_BPF_JMP | _BPF_JA | _BPF_K, 1, 0, 0)
    body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    return bytes(body)


def _emit_two_arg_deny(
    off0: int, vals0: tuple[int, ...], off1: int, vals1: tuple[int, ...],
) -> bytes:
    """Return EPERM if arg at *off0* in *vals0* OR arg at *off1* in *vals1*."""
    body = bytearray()
    n0, n1 = len(vals0), len(vals1)
    eperm_idx = 1 + n0 + 1 + n1 + 1
    body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, off0)
    for idx, val in enumerate(vals0):
        jt = eperm_idx - (1 + idx + 1)
        body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, val, jt, 0)
    body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, off1)
    start1 = 1 + n0 + 1
    for idx, val in enumerate(vals1):
        jt = eperm_idx - (start1 + idx + 1)
        body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, val, jt, 0)
    body += _bpf_jump(_BPF_JMP | _BPF_JA | _BPF_K, 1, 0, 0)
    body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    return bytes(body)


def _begin_prog(canon: str, audit_arch: int) -> bytearray:
    prog = bytearray()
    prog += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARCH)
    prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, audit_arch, 1, 0)
    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_KILL_PROCESS)
    prog += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_NR)
    if canon == "x86_64":
        # Explicitly reject x32 ABI syscalls (same AUDIT_ARCH_X86_64, bit 30 set).
        prog += _bpf_jump(_BPF_JMP | _BPF_JSET | _BPF_K, _X32_SYSCALL_BIT, 0, 1)
        prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    return prog


@functools.lru_cache(maxsize=8)
def build_tool_worker_guard_bpf(machine: str | None = None) -> bytes:
    """Build Enclio's dedicated second-layer seccomp BPF protecting PID 1 Daemon.

    Applied in the Worker child after setsid() on top of bwrap's base policy
    BPF. Protects PID 1 and broadcast signals (-1) without blocking PID 2
    (the first Worker under --as-pid-1) or kill(0) (Worker's own pgrp).
    """
    canon, audit_arch, table = _resolve_arch(machine)
    prog = _begin_prog(canon, audit_arch)

    # 1. Unconditional denies (cross-process access, namespaces, io_uring).
    unconditional = (
        "ptrace", "process_vm_readv", "process_vm_writev",
        "process_madvise", "process_mrelease",
        "pidfd_open", "pidfd_send_signal", "pidfd_getfd",
        "unshare", "setns",
        "io_uring_setup", "io_uring_enter", "io_uring_register",
    )
    for name in unconditional:
        nr = _require_nr(table, name)
        prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, nr, 0, 1)
        prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)

    # 2. clone3 -> ENOSYS so libc falls back to inspectable clone(2).
    clone3_nr = _require_nr(table, "clone3")
    prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, clone3_nr, 0, 1)
    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_ENOSYS)

    # 3. clone: deny any namespace creation flag in arg0 (low 32 bits).
    clone_body = bytearray()
    clone_body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARG0_LO)
    clone_body += _bpf_jump(_BPF_JMP | _BPF_JSET | _BPF_K, _CLONE_NS_MASK, 0, 1)
    clone_body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    _append_guarded_block(prog, _require_nr(table, "clone"), bytes(clone_body))

    # 4. PID 1 signal guards (low 32-bit pid_t ABI; PID 1 and broadcast -1 only).
    pid1_targets = (1, 0xFFFFFFFF)
    for name in ("kill", "tkill", "rt_sigqueueinfo"):
        _append_guarded_block(prog, _require_nr(table, name), _emit_arg_deny(_OFF_ARG0_LO, pid1_targets))
    for name in ("tgkill", "rt_tgsigqueueinfo"):
        _append_guarded_block(
            prog, _require_nr(table, name),
            _emit_two_arg_deny(_OFF_ARG0_LO, pid1_targets, _OFF_ARG1_LO, pid1_targets),
        )

    # 5. prlimit64: allow self (pid == 0), deny any non-zero target PID.
    prlimit_body = bytearray()
    prlimit_body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARG0_LO)
    prlimit_body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, 0, 1, 0)
    prlimit_body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    _append_guarded_block(prog, _require_nr(table, "prlimit64"), bytes(prlimit_body))

    # 6. Scheduling / priority guards against PID 1 and whole-UID operations.
    _append_guarded_block(
        prog, _require_nr(table, "setpriority"),
        _emit_two_arg_deny(_OFF_ARG0_LO, (2,), _OFF_ARG1_LO, (1,)),  # PRIO_USER=2, who=1
    )
    _append_guarded_block(
        prog, _require_nr(table, "ioprio_set"),
        _emit_two_arg_deny(_OFF_ARG0_LO, (3,), _OFF_ARG1_LO, (1,)),  # IOPRIO_WHO_USER=3, who=1
    )
    for name in ("sched_setscheduler", "sched_setparam", "sched_setattr", "sched_setaffinity"):
        _append_guarded_block(prog, _require_nr(table, name), _emit_arg_deny(_OFF_ARG0_LO, (1,)))

    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ALLOW)
    return bytes(prog)


@functools.lru_cache(maxsize=8)
def build_proxy_worker_guard_bpf(
    lifetime_fd_slot: int = PROXY_LIFETIME_FD_SLOT,
    machine: str | None = None,
) -> bytes:
    """Build minimal second-layer BPF for outer Proxy Workers.

    Loaded on top of _PROXY_DENY after trusted FD cleanup and pinning the
    instance lifetime pipe writer to *lifetime_fd_slot*:
    1. Blocks independent process creation (fork/vfork/non-thread clone/clone3)
       while keeping pthread_create (CLONE_THREAD) for HTTP upload threads.
    2. Blocks non-self prlimit64 and modifying PR_SET_PDEATHSIG.
    3. Protects *lifetime_fd_slot* against close/dup2/dup3 (low 32-bit FD ABI)
       and unconditionally denies close_range so lifetime POLLHUP strictly
       proves Worker process exit.
    """
    if not 3 <= lifetime_fd_slot <= 0x7FFF_FFFF:
        raise ValueError("invalid_lifetime_fd_slot")
    canon, audit_arch, table = _resolve_arch(machine)
    prog = _begin_prog(canon, audit_arch)

    # 1. Unconditional denies: fork/vfork (when present on arch) and close_range.
    for name in ("fork", "vfork"):
        if name in table:
            nr = table[name]
            prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, nr, 0, 1)
            prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)

    close_range_nr = _require_nr(table, "close_range")
    prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, close_range_nr, 0, 1)
    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)

    # 2. clone3 -> ENOSYS (glibc pthread_create falls back to clone).
    clone3_nr = _require_nr(table, "clone3")
    prog += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, clone3_nr, 0, 1)
    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_ENOSYS)

    # 3. clone: require CLONE_THREAD|CLONE_VM|CLONE_SIGHAND, forbid CLONE_PARENT/NS/high bits.
    clone_body = bytearray()
    clone_body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARG0_HI)
    clone_body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, 0, 0, 5)
    clone_body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARG0_LO)
    clone_body += _bpf_jump(_BPF_JMP | _BPF_JSET | _BPF_K, _CLONE_FORBIDDEN_FOR_THREAD, 3, 0)
    clone_body += _bpf_stmt(_BPF_ALU | _BPF_AND | _BPF_K, _CLONE_THREAD_REQUIRED)
    clone_body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, _CLONE_THREAD_REQUIRED, 0, 1)
    clone_body += _bpf_jump(_BPF_JMP | _BPF_JA | _BPF_K, 1, 0, 0)
    clone_body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    _append_guarded_block(prog, _require_nr(table, "clone"), bytes(clone_body))

    # 4. prlimit64: allow self (pid == 0) only.
    prlimit_body = bytearray()
    prlimit_body += _bpf_stmt(_BPF_LD | _BPF_W | _BPF_ABS, _OFF_ARG0_LO)
    prlimit_body += _bpf_jump(_BPF_JMP | _BPF_JEQ | _BPF_K, 0, 1, 0)
    prlimit_body += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | _ERRNO_EPERM)
    _append_guarded_block(prog, _require_nr(table, "prlimit64"), bytes(prlimit_body))

    # 5. prctl: forbid changing PR_SET_PDEATHSIG (option == 1, low 32 bits).
    _append_guarded_block(prog, _require_nr(table, "prctl"), _emit_arg_deny(_OFF_ARG0_LO, (PR_SET_PDEATHSIG,)))

    # 6. Lifetime writer FD slot protection (low 32-bit FD ABI).
    _append_guarded_block(prog, _require_nr(table, "close"), _emit_arg_deny(_OFF_ARG0_LO, (lifetime_fd_slot,)))
    if "dup2" in table:
        _append_guarded_block(prog, table["dup2"], _emit_arg_deny(_OFF_ARG1_LO, (lifetime_fd_slot,)))
    _append_guarded_block(prog, _require_nr(table, "dup3"), _emit_arg_deny(_OFF_ARG1_LO, (lifetime_fd_slot,)))

    prog += _bpf_stmt(_BPF_RET | _BPF_K, _SECCOMP_RET_ALLOW)
    return bytes(prog)


class _Comparison(ctypes.Structure):
    _fields_ = [
        ("arg", ctypes.c_uint), ("op", ctypes.c_uint),
        ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64),
    ]


@functools.lru_cache(maxsize=1)
def _libseccomp():
    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_attr_set.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint32]
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_Comparison),
    ]
    return library


def _eq(arg: int, value: int) -> _Comparison:
    return _Comparison(arg, 4, value, 0)


def _masked(arg: int, mask: int, value: int) -> _Comparison:
    return _Comparison(arg, 7, mask, value)


_PROXY_DENY = """
execve execveat mount umount2 pivot_root chroot unshare setns ptrace process_vm_readv
process_vm_writev pidfd_getfd pidfd_send_signal bpf perf_event_open userfaultfd
keyctl add_key request_key io_uring_setup io_uring_enter io_uring_register
open_by_handle_at name_to_handle_at kexec_load kexec_file_load reboot init_module
finit_module delete_module swapon swapoff fsopen fsconfig fsmount move_mount open_tree
mount_setattr creat openat2 unlink unlinkat rename renameat renameat2 mkdir mkdirat
rmdir link linkat symlink symlinkat mknod mknodat truncate ftruncate chmod fchmod
fchmodat fchmodat2 chown fchown lchown fchownat utime utimes utimensat futimesat
setxattr lsetxattr fsetxattr removexattr lremovexattr fremovexattr fanotify_init
acct quotactl ioctl kill tkill tgkill rt_sigqueueinfo rt_tgsigqueueinfo
setuid setgid setreuid setregid setresuid setresgid setfsuid setfsgid setgroups
pidfd_open open_tree fspick process_madvise process_mrelease
"""


def install_proxy_filter() -> None:
    # 给proxy安装seccomp过滤器，防止被漏洞利用
    # 1. 无条件拒绝的系统调用 _PROXY_DENY
    # 2. 限制 clone3 参数，不支持 CLONE_NEWxxxx，传入namespace标志
    # 3. 限制 open/openat 参数，只支持 O_RDONLY
    # 4. 限制 socket/socketpair 参数，只支持地址族 AF_UNIX/AF_INET/AF_INET6/AF_NETLINK
    # 5. 设置 NoNewPrivs
    lib = _libseccomp()
    allow = 0x7FFF0000
    denied = 0x00050000 | errno.EPERM
    context = lib.seccomp_init(allow)
    if not context:
        raise OSError("seccomp_init")

    def rule(name: str, action: int, *conditions: _Comparison) -> None:
        nr = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
        if nr == -1 and name == "fchmodat2" and platform.machine() in ("aarch64", "x86_64"):
            nr = 452
        if nr >= 0:
            rules = (_Comparison * len(conditions))(*conditions)
            if lib.seccomp_rule_add_array(context, action, nr, len(rules), rules) < 0:
                raise OSError("seccomp_rule")

    try:
        if lib.seccomp_attr_set(context, 2, 0x80000000) < 0:  # Kill a foreign ABI.
            raise OSError("seccomp_arch")
        for name in set(_PROXY_DENY.split()):
            rule(name, denied)
        rule("clone3", 0x00050000 | errno.ENOSYS)
        for bit in (1 << n for n in range(32) if 0x7e020080 & (1 << n)):
            rule("clone", denied, _masked(0, bit, bit))
        for name, arg in (("open", 1), ("openat", 2)):
            for value in (os.O_WRONLY, os.O_RDWR):
                rule(name, denied, _masked(arg, os.O_ACCMODE, value))
            for bit in (os.O_CREAT, os.O_TRUNC, os.O_TMPFILE & ~os.O_DIRECTORY):
                rule(name, denied, _masked(arg, bit, bit))
        families = (socket.AF_UNIX, socket.AF_INET, socket.AF_INET6, socket.AF_NETLINK)
        for name in ("socket", "socketpair"):
            for family in set(range(46)) - set(families):
                rule(name, denied, _eq(0, family))
            rule(name, denied, _Comparison(0, 5, 46, 0))  # SCMP_CMP_GE
        for family in (socket.AF_INET, socket.AF_INET6):
            rule("socket", denied, _eq(0, family), _masked(1, 0xF, socket.SOCK_RAW))
        prctl(PR_SET_NO_NEW_PRIVS, 1)
        if lib.seccomp_load(context) < 0:
            raise OSError("seccomp_load")
    finally:
        lib.seccomp_release(context)
