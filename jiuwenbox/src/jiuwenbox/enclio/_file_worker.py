# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Pure-stdlib native file operation worker executed inside the isolated sandbox.

Runs only inside a forked, seccomp-hardened Worker child of ``_daemon.py``.
Uses standard POSIX error-code mapping aligned with ``LiteRuntime`` so file
operations avoid spawning extra bash/stat/base64/python3 subprocesses.
"""

from __future__ import annotations

import datetime
import errno
import fnmatch
import json
import os
import stat
import sys
import tempfile

EXIT_OK = 0
EXIT_IO_ERROR = 1
EXIT_PERMISSION_DENIED = 13
EXIT_NOT_FOUND = 44
EXIT_IS_DIRECTORY = 45
EXIT_TOO_LARGE = 46

MAX_READ_BYTES = 64 * 1024 * 1024
MAX_SCANNED_ENTRIES = 1_000_000
MAX_RETURNED_ENTRIES = 100_000
_CHUNK_SIZE = 65536


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
        except InterruptedError:
            continue
        if written <= 0:
            raise OSError(errno.EIO, "short write")
        view = view[written:]


def _write_err(message: str) -> None:
    try:
        _write_all(2, (message + "\n").encode("utf-8", "replace"))
    except OSError:
        pass


def _errno_to_exit(exc: OSError) -> int:
    code = exc.errno
    if code in (errno.ENOENT, errno.ENOTDIR):
        return EXIT_NOT_FOUND
    if code == errno.EISDIR:
        return EXIT_IS_DIRECTORY
    if code in (errno.EACCES, errno.EPERM):
        return EXIT_PERMISSION_DENIED
    return EXIT_IO_ERROR


def _do_read_file(spec: dict) -> int:
    path = spec["path"]
    max_bytes = int(spec["max_read_bytes"])
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        _write_err(str(exc))
        return _errno_to_exit(exc)
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            _write_err(f"{path}: is a directory")
            return EXIT_IS_DIRECTORY
        if stat.S_ISFIFO(st.st_mode) or stat.S_ISSOCK(st.st_mode):
            _write_err(f"{path}: cannot read non-regular FIFO/socket")
            return EXIT_IO_ERROR
        if stat.S_ISREG(st.st_mode) and st.st_size > max_bytes:
            _write_err(f"{path}: exceeds max read size {max_bytes}")
            return EXIT_TOO_LARGE
        total = 0
        while True:
            try:
                chunk = os.read(fd, _CHUNK_SIZE)
            except InterruptedError:
                continue
            except BlockingIOError:
                _write_err(f"{path}: non-blocking read would block")
                return EXIT_IO_ERROR
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                _write_err(f"{path}: exceeds max read size {max_bytes}")
                return EXIT_TOO_LARGE
            _write_all(1, chunk)
        return EXIT_OK
    except OSError as exc:
        _write_err(str(exc))
        return _errno_to_exit(exc)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _do_write_file(spec: dict) -> int:
    path = spec["path"]
    mkdir_parents = bool(spec["mkdir_parents"])
    mode = spec["mode"]
    max_input = int(spec["max_input_bytes"])
    expected_length = int(spec["content_length"])
    if expected_length < 0 or expected_length > max_input:
        _write_err(f"{path}: invalid expected content length {expected_length}")
        return EXIT_IO_ERROR
    if mode is not None and not 0 <= int(mode) <= 0o777:
        _write_err("only ordinary permission bits are supported")
        return EXIT_IO_ERROR
    parent = os.path.dirname(path) or "/"
    tmp: str | None = None
    try:
        if mkdir_parents and parent != "/":
            os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".lite-write-")
    except OSError as exc:
        _write_err(str(exc))
        return _errno_to_exit(exc)
    try:
        try:
            if sys.platform == "linux" and "system.posix_acl_access" in os.listxattr(fd):
                _write_err("atomic replacement with an inherited ACL is not supported")
                return EXIT_IO_ERROR
            total = 0
            while True:
                try:
                    chunk = os.read(0, _CHUNK_SIZE)
                except InterruptedError:
                    continue
                if not chunk:
                    break
                total += len(chunk)
                if total > max_input:
                    _write_err(f"{path}: input exceeds max size {max_input}")
                    return EXIT_TOO_LARGE
                if total > expected_length:
                    _write_err("unexpected trailing bytes in file upload")
                    return EXIT_IO_ERROR
                _write_all(fd, chunk)
            if total != expected_length:
                _write_err("incomplete file upload")
                return EXIT_IO_ERROR
            try:
                old = os.lstat(path)
            except FileNotFoundError:
                old = None
            if old is not None:
                if stat.S_ISDIR(old.st_mode):
                    _write_err(f"{path}: is a directory")
                    return EXIT_IS_DIRECTORY
                if not stat.S_ISREG(old.st_mode) or old.st_nlink != 1:
                    _write_err("atomic write requires a regular file with one link")
                    return EXIT_IO_ERROR
                if not os.access(path, os.W_OK):
                    _write_err(f"{path}: permission denied")
                    return EXIT_PERMISSION_DENIED
                if sys.platform == "linux" and "system.posix_acl_access" in os.listxattr(path):
                    _write_err("atomic replacement of a file with an ACL is not supported")
                    return EXIT_IO_ERROR
                created = os.fstat(fd)
                if (created.st_uid, created.st_gid) != (old.st_uid, old.st_gid):
                    os.fchown(fd, old.st_uid, old.st_gid)
                permissions = old.st_mode & 0o777
            else:
                mask = os.umask(0o077)
                os.umask(mask)
                permissions = 0o666 & ~mask
            os.fchmod(fd, int(mode) if mode is not None else permissions)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        tmp = None
        return EXIT_OK
    except OSError as exc:
        _write_err(str(exc))
        return _errno_to_exit(exc)
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _entry_dict(path: str, name: str, isdir: bool, st: os.stat_result) -> dict:
    return {
        "name": name,
        "path": path,
        "size": 0 if isdir else st.st_size,
        "is_directory": isdir,
        "modified_time": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(),
        "type": None if isdir else (os.path.splitext(name)[1] or None),
        "permissions": None,
    }


def _emit_json_entries(entries: list[dict], max_output_bytes: int) -> int:
    entries.sort(key=lambda item: item["path"])
    encoded = json.dumps(entries, ensure_ascii=False).encode("utf-8")
    if max_output_bytes > 0 and len(encoded) > max_output_bytes:
        _write_err(f"listing output exceeds max_output_bytes ({max_output_bytes})")
        return EXIT_TOO_LARGE
    _write_all(1, encoded)
    return EXIT_OK


def _do_list_dir(spec: dict) -> int:
    root = spec["path"]
    recursive = bool(spec["recursive"])
    max_depth = spec["max_depth"]
    want_files = bool(spec["include_files"])
    want_dirs = bool(spec["include_dirs"])
    max_output_bytes = int(spec["max_output_bytes"])

    if not os.path.exists(root):
        _write_err(f"{root}: no such file or directory")
        return EXIT_NOT_FOUND
    if not os.path.isdir(root):
        _write_err(f"{root}: not a directory")
        return EXIT_IS_DIRECTORY
    if max_depth is not None and max_depth < 1:
        return _emit_json_entries([], max_output_bytes)

    out: list[dict] = []
    scanned = 0
    stack: list[tuple[str, int]] = [(root, 1)]
    first = True
    while stack:
        current, depth = stack.pop()
        try:
            scanner = os.scandir(current)
        except OSError as exc:
            if first:
                _write_err(str(exc))
                return _errno_to_exit(exc)
            continue
        first = False
        with scanner:
            for item in scanner:
                scanned += 1
                if scanned > MAX_SCANNED_ENTRIES:
                    _write_err(f"directory scan exceeded limit ({MAX_SCANNED_ENTRIES})")
                    return EXIT_TOO_LARGE
                entry_path = item.path
                try:
                    isdir = item.is_dir(follow_symlinks=True)
                except OSError:
                    continue
                if recursive and (max_depth is None or depth < max_depth):
                    try:
                        # Follow os.walk default (do not recurse into symlinked dirs).
                        if item.is_dir(follow_symlinks=False):
                            stack.append((entry_path, depth + 1))
                    except OSError:
                        pass
                if (isdir and not want_dirs) or (not isdir and not want_files):
                    continue
                try:
                    st = item.stat(follow_symlinks=True)
                except OSError:
                    continue
                if len(out) >= MAX_RETURNED_ENTRIES:
                    _write_err(f"directory entry count exceeded limit ({MAX_RETURNED_ENTRIES})")
                    return EXIT_TOO_LARGE
                out.append(_entry_dict(entry_path, item.name, isdir, st))
    return _emit_json_entries(out, max_output_bytes)


def _do_search_files(spec: dict) -> int:
    root = spec["path"]
    patterns = list(spec["patterns"])
    excludes = list(spec["exclude_patterns"])
    max_output_bytes = int(spec["max_output_bytes"])

    if not os.path.exists(root):
        _write_err(f"{root}: no such file or directory")
        return EXIT_NOT_FOUND
    if not os.path.isdir(root):
        _write_err(f"{root}: not a directory")
        return EXIT_IS_DIRECTORY

    def _matched(name: str, rel: str) -> bool:
        if any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat) for pat in excludes):
            return False
        return any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel, pat) for pat in patterns)

    out: list[dict] = []
    scanned = 0
    stack: list[str] = [root]
    first = True
    while stack:
        current = stack.pop()
        try:
            scanner = os.scandir(current)
        except OSError as exc:
            if first:
                _write_err(str(exc))
                return _errno_to_exit(exc)
            continue
        first = False
        with scanner:
            for item in scanner:
                scanned += 1
                if scanned > MAX_SCANNED_ENTRIES:
                    _write_err(f"search scan exceeded limit ({MAX_SCANNED_ENTRIES})")
                    return EXIT_TOO_LARGE
                entry_path = item.path
                try:
                    if item.is_dir(follow_symlinks=False):
                        stack.append(entry_path)
                        continue
                    if item.is_dir(follow_symlinks=True):
                        continue
                except OSError:
                    continue
                rel = os.path.relpath(entry_path, root)
                if not _matched(item.name, rel):
                    continue
                try:
                    st = item.stat(follow_symlinks=True)
                except OSError:
                    continue
                if len(out) >= MAX_RETURNED_ENTRIES:
                    _write_err(f"search result count exceeded limit ({MAX_RETURNED_ENTRIES})")
                    return EXIT_TOO_LARGE
                out.append(_entry_dict(entry_path, item.name, False, st))
    return _emit_json_entries(out, max_output_bytes)


def run_file_op(spec: dict) -> int:
    """Dispatch a validated native file operation inside the isolated Worker."""
    op = spec.get("operation")
    if op == "read_file":
        return _do_read_file(spec)
    if op == "write_file":
        return _do_write_file(spec)
    if op == "list_dir":
        return _do_list_dir(spec)
    if op == "search_files":
        return _do_search_files(spec)
    _write_err(f"unknown file operation: {op!r}")
    return EXIT_IO_ERROR
