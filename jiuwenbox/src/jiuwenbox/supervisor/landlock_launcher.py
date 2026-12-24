# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""In-sandbox Landlock launcher.

This module is executed inside bubblewrap after mounts/namespaces are in place.
It pre-reads the in-sandbox daemon script, applies Landlock to itself, and
then runs the daemon code in the same Python process via ``compile`` + ``exec``.
No further ``execve`` happens between Landlock setup and the daemon, so the
daemon (and every child it spawns) inherits the Landlock ruleset directly
without ever needing the daemon script's on-disk path to remain readable.

This is what lets us keep ``/jiuwenbox`` *outside* the Landlock allowlist:
only the launcher (loaded before Landlock) and the daemon source (read
into memory before Landlock) need access to that subtree. After Landlock
applies, user code spawned by the daemon cannot read ``/jiuwenbox`` at
all, which is the property
``test_landlock_rules_allow_policy_paths_and_deny_other_mounted_paths``
and the runtime-script integrity tests rely on. The mirror invariant -
that user policies cannot punch ``/jiuwenbox`` back into the Landlock
allowlist via ``read_only`` / ``read_write`` / ``bind_mounts`` etc. -
is enforced by ``PolicyEngine._RESERVED_SANDBOX_PATHS``.

This module deliberately depends on the standard library only so the in-sandbox
Python interpreter does not have to load the rest of jiuwenbox before launching
the daemon. That keeps per-sandbox cold-start overhead low.
"""

from __future__ import annotations

import binascii
import ctypes
import marshal
import os
import stat
import sys
import time
import types

LANDLOCK_CREATE_RULESET = 444
LANDLOCK_ADD_RULE = 445
LANDLOCK_RESTRICT_SELF = 446
LANDLOCK_RULE_PATH_BENEATH = 1
PR_SET_NO_NEW_PRIVS = 38


def _log_error(message: str, *args: object) -> None:
    """Write one error line without importing the logging package.

    The launcher runs before the daemon is ready and ``logging`` pulls in
    traceback/re (several milliseconds on the sandbox cold-start path).
    """
    text = message % args if args else message
    try:
        os.write(
            sys.stderr.fileno(),
            f"ERROR jiuwenbox.landlock_launcher: {text}\n".encode("utf-8", "replace"),
        )
    except OSError:
        return


# Kept in sync with ``server/runtime/process.py``. The launcher is copied
# into the sandbox and must stay standard-library-only, so it cannot import
# those names from the server package.
DROP_UID_ENV = "JIUWENBOX_DROP_UID"
DROP_GID_ENV = "JIUWENBOX_DROP_GID"
DAEMON_CODE_FD_ENV = "JIUWENBOX_DAEMON_CODE_FD"
PERF_CHILD_ENV = "JIUWENBOX_PERF_CHILD"
PERF_MARK_PREFIX = "JIUWENBOX_PERF"
# Set by the warm pool. The launcher loads the daemon, parks, and applies
# the real uid and Landlock only after the server writes a commit.
WARM_COMMIT_FD_ENV = "JIUWENBOX_WARM_COMMIT_FD"
WARM_PARKED_MARKER = "JIUWENBOX_WARM_PARKED"

READ_FILE = 1 << 2
READ_DIR = 1 << 3
EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13
TRUNCATE = 1 << 14

BASE_READ_ONLY_ACCESS = READ_FILE | READ_DIR | EXECUTE
BASE_READ_WRITE_ACCESS = (
    BASE_READ_ONLY_ACCESS
    | WRITE_FILE
    | REMOVE_DIR
    | REMOVE_FILE
    | MAKE_CHAR
    | MAKE_DIR
    | MAKE_REG
    | MAKE_SOCK
    | MAKE_FIFO
    | MAKE_BLOCK
    | MAKE_SYM
)
ABI2_ACCESS = REFER
ABI3_ACCESS = TRUNCATE


def _access_masks(abi: int) -> tuple[int, int]:
    read_only = BASE_READ_ONLY_ACCESS
    read_write = BASE_READ_WRITE_ACCESS
    if abi >= 2:
        read_write |= ABI2_ACCESS
    if abi >= 3:
        read_write |= ABI3_ACCESS
    return read_only, read_write


libc = ctypes.CDLL("libc.so.6", use_errno=True)
syscall = libc.syscall
syscall.restype = ctypes.c_long
prctl = libc.prctl
prctl.restype = ctypes.c_int


class LandlockRulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class LandlockPathBeneathAttr(ctypes.Structure):
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


class LandlockHardRequirementError(Exception):
    """Raised when hard-required Landlock setup cannot continue."""


def _syscall(nr: int, *args: int) -> int:
    return syscall(nr, *[ctypes.c_long(arg) for arg in args])


_LAUNCHER_PAYLOAD_MAGIC = b"JWL1"
_B64_TRANSLATE = bytes.maketrans(b"-_", b"+/")


def _b64decode(value: str) -> bytes:
    """Decode URL-safe/standard base64 without importing the base64 package."""
    data = value.encode("ascii").translate(_B64_TRANSLATE)
    data += b"=" * (-len(data) % 4)
    try:
        return binascii.a2b_base64(data)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def _parse_compact_payload(raw: bytes) -> dict:
    """Parse the length-prefixed binary payload from ``landlock.py``."""
    offset = len(_LAUNCHER_PAYLOAD_MAGIC)
    end = len(raw)

    def read_u32() -> int:
        nonlocal offset
        if offset + 4 > end:
            raise ValueError("truncated launcher payload")
        value = int.from_bytes(raw[offset:offset + 4], "big")
        offset += 4
        return value

    def read_str() -> str:
        nonlocal offset
        length = read_u32()
        if offset + length > end:
            raise ValueError("truncated launcher payload string")
        value = raw[offset:offset + length].decode("utf-8", "surrogateescape")
        offset += length
        return value

    compatibility = read_str()
    read_only_count = read_u32()
    if read_only_count > (end - offset) // 4:
        raise ValueError("truncated launcher payload string")
    read_only = [read_str() for _ in range(read_only_count)]
    read_write_count = read_u32()
    if read_write_count > (end - offset) // 4:
        raise ValueError("truncated launcher payload string")
    read_write = [read_str() for _ in range(read_write_count)]
    if offset != end:
        raise ValueError("trailing bytes in launcher payload")
    return {
        "compatibility": compatibility,
        "read_only": read_only,
        "read_write": read_write,
    }


def _decode_payload(value: str) -> dict:
    raw = _b64decode(value)
    if raw.startswith(_LAUNCHER_PAYLOAD_MAGIC):
        return _parse_compact_payload(raw)
    # Backwards compatibility for JSON/base64 payloads (warm-pool commits and
    # older callers). Import json only on that slower path.
    import json

    return json.loads(raw.decode())


def _detect_abi() -> int:
    return max(_syscall(LANDLOCK_CREATE_RULESET, 0, 0, 1), 0)


def _fail_or_continue(payload: dict, message: str) -> bool:
    if payload["compatibility"] == "hard_requirement":
        _log_error("%s", message)
        raise LandlockHardRequirementError(message)
    return False


def _rule_anchor_path(path: str) -> str:
    """Anchor the exact declared object; a file must not authorize its parent.

    Shared by Lite write-only confinement and the ProcessRuntime launcher
    payload, so file-granularity rules never widen to the parent directory.
    """
    return path


def _add_rule(ruleset_fd: int, path: str, access: int) -> None:
    if not os.path.exists(path):
        return

    anchor_path = _rule_anchor_path(path)
    fd = os.open(anchor_path, os.O_PATH | os.O_CLOEXEC, 0o600)
    try:
        rule = LandlockPathBeneathAttr()
        # Landlock rejects directory-only rights on files. Keep file rights
        # instead of widening the rule to the parent directory.
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            rule.allowed_access = access
        else:
            rule.allowed_access = access & (READ_FILE | WRITE_FILE | EXECUTE | TRUNCATE)
        if not rule.allowed_access:
            return
        rule.parent_fd = fd
        ret = _syscall(
            LANDLOCK_ADD_RULE,
            ruleset_fd,
            LANDLOCK_RULE_PATH_BENEATH,
            ctypes.addressof(rule),
            0,
        )
        if ret < 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for {anchor_path}")
    finally:
        os.close(fd)


def apply_landlock(payload: dict) -> None:
    if payload["compatibility"] == "disabled":
        return

    abi = _detect_abi()
    if abi <= 0:
        _fail_or_continue(payload, "Landlock is not supported")
        return
    read_only_access, read_write_access = _access_masks(abi)
    write_only = bool(payload.get("write_only"))
    handled_access = read_write_access & ~read_only_access if write_only else read_write_access

    if prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        _fail_or_continue(payload, "Failed to set no_new_privs")
        return

    attr = LandlockRulesetAttr()
    attr.handled_access_fs = handled_access
    ruleset_fd = _syscall(
        LANDLOCK_CREATE_RULESET,
        ctypes.addressof(attr),
        ctypes.sizeof(attr),
        0,
    )
    if ruleset_fd < 0:
        _fail_or_continue(payload, "landlock_create_ruleset failed")
        return

    try:
        axes = (
            (("read_write", handled_access),)
            if write_only
            else (("read_only", read_only_access), ("read_write", read_write_access))
        )
        try:
            for axis, access in axes:
                for path in payload.get(axis, ()):
                    _add_rule(ruleset_fd, path, access)
        except OSError as exc:
            _fail_or_continue(payload, str(exc))
            return

        if _syscall(LANDLOCK_RESTRICT_SELF, ruleset_fd, 0) < 0:
            _fail_or_continue(payload, "landlock_restrict_self failed")
    finally:
        os.close(ruleset_fd)


def _perf_enabled() -> bool:
    return os.environ.get(PERF_CHILD_ENV) == "1"


def _write_stream(stream: object, text: str) -> None:
    """Write one protocol line. Logging would add a prefix the parent cannot parse."""
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        buffer.write(text.encode())
        buffer.flush()
        return
    write = getattr(stream, "write")
    write(text)
    flush = getattr(stream, "flush", None)
    if flush is not None:
        flush()


def _mark(step: str, started: float) -> None:
    """Write one child-side duration. No-op unless the server asked for it."""
    if not _perf_enabled():
        return
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _write_stream(sys.stderr, f"{PERF_MARK_PREFIX}\t{step}\t{elapsed_ms:.3f}\n")


def _drop_to(uid: int, gid: int) -> bool:
    """setgid then setuid. Failure is logged and reported to the caller."""
    try:
        os.setgroups([])
    except OSError:
        pass
    try:
        os.setgid(gid)
        os.setuid(uid)
    except OSError as exc:
        _log_error("Failed to drop privileges to uid %s gid %s: %s", uid, gid, exc)
        return False
    return True


def _drop_privileges() -> bool:
    """Drop to the host uid/gid before reading the daemon or locking Landlock.

    The server sets these variables only when it is root and the sandbox
    reuses the host user namespace. Doing the drop here avoids a second
    ``python -S -c`` process inside bwrap. A warm-pool process leaves the
    variables unset and drops later, from the commit message.
    """
    uid_raw = os.environ.pop(DROP_UID_ENV, None)
    gid_raw = os.environ.pop(DROP_GID_ENV, None)
    if uid_raw is None and gid_raw is None:
        return True
    if uid_raw is None or gid_raw is None:
        _log_error(
            "Privilege drop requires both %s and %s",
            DROP_UID_ENV,
            DROP_GID_ENV,
        )
        return False
    try:
        uid = int(uid_raw)
        gid = int(gid_raw)
    except ValueError:
        _log_error("Invalid privilege drop uid/gid: %r %r", uid_raw, gid_raw)
        return False
    return _drop_to(uid, gid)


def _read_fd(fd: int) -> bytes:
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _load_daemon_code_from_fd() -> types.CodeType | None:
    raw_fd = os.environ.pop(DAEMON_CODE_FD_ENV, None)
    if raw_fd is None:
        return None
    try:
        fd = int(raw_fd)
    except ValueError:
        _log_error("Invalid %s=%r", DAEMON_CODE_FD_ENV, raw_fd)
        return None
    try:
        blob = _read_fd(fd)
    except OSError as exc:
        _log_error("Failed to read daemon bytecode fd %s: %s", fd, exc)
        return None
    finally:
        os.close(fd)
    try:
        code = marshal.loads(blob)
    except (ValueError, EOFError, TypeError) as exc:
        _log_error("Failed to unmarshal daemon bytecode: %s", exc)
        return None
    if not isinstance(code, types.CodeType):
        _log_error("Daemon bytecode fd did not contain a code object")
        return None
    return code


def _load_daemon_code_from_path(daemon_path: str) -> types.CodeType | None:
    try:
        with open(daemon_path, "rb") as fh:
            source = fh.read()
    except OSError as exc:
        _log_error("Failed to read daemon script %s: %s", daemon_path, exc)
        return None
    try:
        compiled = compile(source, daemon_path, "exec")
    except SyntaxError as exc:
        _log_error("Failed to compile daemon script %s: %s", daemon_path, exc)
        return None
    if not isinstance(compiled, types.CodeType):
        return None
    return compiled


def _load_daemon_code(daemon_path: str) -> types.CodeType | None:
    """Load the server-supplied bytecode, or compile the bind-mounted script."""
    code = _load_daemon_code_from_fd()
    if code is not None:
        return code
    return _load_daemon_code_from_path(daemon_path)


def _received_fds(ancdata: list[tuple[int, int, bytes]]) -> list[int]:
    """File descriptors carried with one ``recvmsg`` ancillary payload."""
    import array
    import socket

    received: list[int] = []
    for level, kind, payload in ancdata:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS and payload:
            received.extend(array.array("i", payload).tolist())
    return received


def _read_commit_blob(fd: int) -> tuple[bytes, list[int]]:
    """Read the checkout bytes plus any descriptors passed with them.

    A socket carries stdout/stderr descriptors. A plain pipe still carries
    the checkout JSON, which is what older park paths and tests write.
    """
    import errno
    import socket

    duplicated = os.dup(fd)
    try:
        client = socket.socket(fileno=duplicated)
    except OSError as exc:
        try:
            os.close(duplicated)
        except OSError:
            pass
        if exc.errno == errno.ENOTSOCK:
            return _read_fd(fd), []
        raise
    chunks: list[bytes] = []
    received: list[int] = []
    try:
        while True:
            data, ancdata, _flags, _addr = client.recvmsg(1024 * 1024, 256)
            if not data and not ancdata:
                return b"".join(chunks), received
            if data:
                chunks.append(data)
            received.extend(_received_fds(ancdata))
    finally:
        client.close()


def _bind_commit_stdio(message: dict, fds: list[int]) -> bool:
    """Point this process at the stdout/stderr files supplied at checkout."""
    names = message.get("stdio") or []
    if not isinstance(names, list) or len(names) != len(fds):
        _log_error("Warm commit stdio descriptors do not match the message")
        for fd in fds:
            os.close(fd)
        return False
    targets = {"stdout": 1, "stderr": 2}
    for index, name in enumerate(names):
        target = targets.get(name)
        fd = fds[index]
        if target is None:
            _log_error("Warm commit stdio name %r is not stdout or stderr", name)
            for extra in fds[index:]:
                os.close(extra)
            return False
        try:
            os.dup2(fd, target)
        finally:
            if fd != target:
                os.close(fd)
    return True


def _read_warm_commit() -> dict:
    """Read the checkout message, rebind stdio, and close the inherited fd."""
    import json

    raw_fd = os.environ.pop(WARM_COMMIT_FD_ENV, None)
    if raw_fd is None:
        _log_error("Warm launcher is missing %s", WARM_COMMIT_FD_ENV)
        return {}
    try:
        fd = int(raw_fd)
    except ValueError:
        _log_error("Invalid %s=%r", WARM_COMMIT_FD_ENV, raw_fd)
        return {}
    received: list[int] = []
    try:
        blob, received = _read_commit_blob(fd)
    except OSError as exc:
        _log_error("Failed to read warm commit: %s", exc)
        for extra in received:
            os.close(extra)
        return {}
    finally:
        os.close(fd)
    try:
        message = json.loads(blob.decode())
    except (UnicodeError, json.JSONDecodeError) as exc:
        _log_error("Warm commit is not JSON: %s", exc)
        for extra in received:
            os.close(extra)
        return {}
    if not isinstance(message, dict):
        _log_error("Warm commit must be a JSON object")
        for extra in received:
            os.close(extra)
        return {}
    if not _bind_commit_stdio(message, received):
        return {}
    return message


def _run_warm_daemon(daemon_path: str) -> int:
    """Load the daemon, park, then apply the checkout identity and Landlock.

    The warm pool does not know ``filesystem_policy`` or ``run_as`` until a
    sandbox is claimed. Module import happens before the park so that work
    stays off the checkout path. ``main`` runs only after Landlock.
    """
    started = time.perf_counter()
    compiled = _load_daemon_code(daemon_path)
    _mark("daemon.load", started)
    if compiled is None:
        return 2

    module_name = "jiuwenbox.supervisor.sandbox_daemon_inproc"
    module = types.ModuleType(module_name)
    module.__file__ = daemon_path
    sys.modules[module_name] = module
    daemon_globals = module.__dict__
    daemon_globals["__name__"] = module_name
    daemon_globals["__file__"] = daemon_path
    started = time.perf_counter()
    exec(compiled, daemon_globals)
    _mark("daemon.enter_main", started)

    _write_stream(sys.stderr, WARM_PARKED_MARKER + "\n")
    commit = _read_warm_commit()
    if not commit:
        return 2

    uid = commit.get("uid")
    gid = commit.get("gid")
    started = time.perf_counter()
    if uid is not None or gid is not None:
        if not isinstance(uid, int) or not isinstance(gid, int):
            _log_error("Warm commit uid/gid must both be ints")
            return 2
        if not _drop_to(uid, gid):
            return 2
    _mark("daemon.privdrop", started)

    try:
        payload = _decode_payload(str(commit.get("landlock_b64") or ""))
    except (ValueError, TypeError) as exc:
        _log_error("Warm commit Landlock payload is invalid: %s", exc)
        return 2
    try:
        started = time.perf_counter()
        apply_landlock(payload)
        _mark("daemon.landlock", started)
    except LandlockHardRequirementError:
        return 126

    extra_env = commit.get("env") or {}
    if isinstance(extra_env, dict):
        for key, value in extra_env.items():
            os.environ[str(key)] = str(value)
    os.environ.pop(PERF_CHILD_ENV, None)

    daemon_main = daemon_globals.get("main")
    if not callable(daemon_main):
        _log_error(
            "Daemon script %s does not expose a callable ``main`` symbol",
            daemon_path,
        )
        return 2
    result = daemon_main()
    try:
        return int(result) if result is not None else 0
    except (TypeError, ValueError):
        return 1


def _run_daemon_in_process(daemon_path: str, payload: dict) -> int:
    """Apply Landlock and run the daemon script in this Python process.

    Privilege drop and the daemon bytecode are both taken before
    ``apply_landlock``, so ``/jiuwenbox`` can be locked away immediately
    afterward. Running the daemon in-process (no second ``execve``) is
    what lets the daemon - and every user child it spawns - inherit
    Landlock without ever needing the on-disk daemon script to remain
    reachable. That keeps ``/jiuwenbox`` outside the Landlock allowlist,
    which matters for the policy-enforcement tests.

    ``__name__`` is deliberately **not** set to ``"__main__"`` so the
    ``if __name__ == "__main__": raise SystemExit(main())`` guard at the
    bottom of the daemon script does not fire. We call ``main()`` directly
    instead and use its int return value, which avoids ``except SystemExit``
    in this function (G.ERR.11).
    """
    started = time.perf_counter()
    if not _drop_privileges():
        return 2
    _mark("daemon.privdrop", started)

    started = time.perf_counter()
    compiled = _load_daemon_code(daemon_path)
    _mark("daemon.load", started)
    if compiled is None:
        return 2

    try:
        started = time.perf_counter()
        apply_landlock(payload)
        _mark("daemon.landlock", started)
    except LandlockHardRequirementError:
        return 126

    module_name = "jiuwenbox.supervisor.sandbox_daemon_inproc"
    module = types.ModuleType(module_name)
    module.__file__ = daemon_path
    sys.modules[module_name] = module
    daemon_globals = module.__dict__
    daemon_globals["__name__"] = module_name
    daemon_globals["__file__"] = daemon_path
    started = time.perf_counter()
    exec(compiled, daemon_globals)
    _mark("daemon.enter_main", started)
    os.environ.pop(PERF_CHILD_ENV, None)

    daemon_main = daemon_globals.get("main")
    if not callable(daemon_main):
        _log_error(
            "Daemon script %s does not expose a callable ``main`` symbol",
            daemon_path,
        )
        return 2
    result = daemon_main()
    try:
        return int(result) if result is not None else 0
    except (TypeError, ValueError):
        return 1


def main() -> int:
    """Apply Landlock and run the in-sandbox daemon in this process.

    Layout:
      ``landlock_launcher.py PAYLOAD --daemon DAEMON_SCRIPT_PATH``
    """
    if len(sys.argv) != 4 or sys.argv[2] != "--daemon":
        _log_error(
            "Usage: landlock_launcher.py <payload> --daemon <daemon_script>",
        )
        return 2

    payload_b64 = sys.argv[1]
    daemon_path = sys.argv[3]

    if os.environ.get(WARM_COMMIT_FD_ENV):
        return _run_warm_daemon(daemon_path)

    try:
        payload = _decode_payload(payload_b64)
    except ValueError as exc:
        # ``ValueError`` already covers ``json.JSONDecodeError`` (G.ERR.09).
        _log_error("Failed to decode landlock payload: %s", exc)
        return 2

    return _run_daemon_in_process(daemon_path, payload)


if __name__ == "__main__":
    raise SystemExit(main())
