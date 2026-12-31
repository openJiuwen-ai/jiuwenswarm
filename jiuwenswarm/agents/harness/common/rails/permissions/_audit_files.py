# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Private, size-bounded storage for the local permission audit."""

from __future__ import annotations

import os
import stat
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from jiuwenswarm.common._jsonl import (
    _LOG_FILE_BACKUP_COUNT,
    _LOG_FILE_MAX_BYTES,
    _jsonl_needs_rotation,
    _jsonl_write_lock,
    _rotate_jsonl,
)

_AUDIT_LOCK = threading.Lock()
_LOCK_TIMEOUT = 1.0
_PRIVATE_FILE_MODE = stat.S_IRUSR | stat.S_IWUSR
_PRIVATE_DIRECTORY_MODE = stat.S_IRWXU
_DIRECTORY_FORBIDDEN_BITS = stat.S_IWGRP | stat.S_IWOTH
_GROUP_OTHER_BITS = stat.S_IRWXG | stat.S_IRWXO
_FILE_FORBIDDEN_BITS = stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX | stat.S_IXUSR | _GROUP_OTHER_BITS


def _windows_process_sids() -> tuple[object, object]:
    """Read the user and default object owner from the same process token."""
    from contextlib import closing

    from win32api import GetCurrentProcess
    from win32con import TOKEN_QUERY
    from win32security import GetTokenInformation, OpenProcessToken, TokenOwner, TokenUser

    process = GetCurrentProcess()
    with closing(OpenProcessToken(process, TOKEN_QUERY)) as handle:
        sid, _ = GetTokenInformation(handle, TokenUser)
        return sid, GetTokenInformation(handle, TokenOwner)


def _check_windows_acl(path: Path) -> None:
    """Accept only the current user, LocalSystem and local administrators."""
    import win32security as security

    user, default_owner = _windows_process_sids()
    descriptor = security.GetFileSecurity(
        str(path), security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
    )
    admins = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None)
    owner = descriptor.GetSecurityDescriptorOwner()
    dacl = descriptor.GetSecurityDescriptorDacl()
    # An elevated process can create objects owned by its default administrators group.
    trusted_owner = owner == user or owner == default_owner == admins
    if dacl is None or not trusted_owner:
        raise PermissionError("audit_owner_or_dacl")
    trusted = (
        user,
        security.CreateWellKnownSid(security.WinLocalSystemSid, None),
        admins,
        # Private Windows directories grant OWNER RIGHTS to the owner verified above.
        security.CreateWellKnownSid(security.WinCreatorOwnerRightsSid, None),
    )
    for index in range(dacl.GetAceCount()):
        ace = dacl.GetAce(index)
        if ace[0][0] == security.ACCESS_DENIED_ACE_TYPE:
            continue
        if ace[0][0] != security.ACCESS_ALLOWED_ACE_TYPE or ace[2] not in trusted:
            raise PermissionError("audit_shared_dacl")


def _check_macos_acl(path: Path) -> None:
    """Reject extended ACLs, including inherited grants outside the mode bits."""
    import ctypes
    import errno

    libc = ctypes.CDLL(None, use_errno=True)
    get_acl = libc.acl_get_link_np
    get_acl.restype = ctypes.c_void_p
    ctypes.set_errno(0)
    acl = get_acl(os.fsencode(path), 0x100)  # Darwin ACL_TYPE_EXTENDED
    if not acl:
        if ctypes.get_errno() == errno.ENOENT:
            return  # No extended ACL property.
        raise PermissionError("audit_acl_unavailable")
    try:
        entry = ctypes.c_void_p()
        ctypes.set_errno(0)
        # Darwin returns -1/EINVAL when there is no first entry.
        result = libc.acl_get_entry(ctypes.c_void_p(acl), 0, ctypes.byref(entry))
        if result != -1 or ctypes.get_errno() != errno.EINVAL:
            raise PermissionError("audit_extended_acl")
    finally:
        libc.acl_free(ctypes.c_void_p(acl))


def _check_entry(
    path: Path, *, directory: bool = False, shared: bool = False,
    expected: os.stat_result | None = None,
) -> os.stat_result:
    info = path.lstat()
    if expected is not None and not os.path.samestat(info, expected):
        raise PermissionError("audit_identity_changed")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError("audit_directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("audit_file_type")
    if os.name == "nt":
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("audit_reparse_point")
        _check_windows_acl(path)
    else:
        forbidden = _DIRECTORY_FORBIDDEN_BITS if directory else _FILE_FORBIDDEN_BITS
        if info.st_uid != os.geteuid() or (not shared and info.st_mode & forbidden):
            raise PermissionError("audit_access")
        if sys.platform == "darwin":
            _check_macos_acl(path)
    return info


def _open_audit_file(path: str, flags: int) -> int:
    """Create privately, or open the exact existing file without truncation."""
    target = Path(path)
    lock = target.suffix == ".lock"
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, mode=_PRIVATE_FILE_MODE)
    except FileExistsError:
        if flags & os.O_EXCL:
            raise
        expected = _check_entry(target, shared=not lock)
        fd = os.open(path, flags & ~os.O_CREAT, mode=_PRIVATE_FILE_MODE)
    else:
        expected = None
    try:
        actual = os.fstat(fd)
        if expected is not None and not os.path.samestat(actual, expected):
            raise PermissionError("audit_open_changed")
        _check_entry(target, shared=expected is not None and not lock, expected=actual)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _rotate(path: Path, directory: os.stat_result, source: os.stat_result) -> None:
    """Preflight the entire private namespace before moving any entry."""
    for index in range(1, _LOG_FILE_BACKUP_COUNT + 1):
        backup = path.with_name(f"{path.name}.{index}")
        try:
            info = _check_entry(backup)
        except FileNotFoundError:
            continue
        if info.st_size > _LOG_FILE_MAX_BYTES:
            raise ValueError("audit_oversized_archive")
    _check_entry(path.parent, directory=True, expected=directory)
    _check_entry(path, expected=source)
    _rotate_jsonl(path, _LOG_FILE_BACKUP_COUNT)
    _check_entry(path.with_name(path.name + ".1"), expected=source)


def append_audit_record(path: Path, encode: Callable[[int], bytes]) -> None:
    """Serialize the final record only against a verified destination."""
    path = path.absolute()
    root = path.parent.parent
    root.mkdir(mode=_PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
    _check_entry(root, directory=True)
    path.parent.mkdir(mode=_PRIVATE_DIRECTORY_MODE, exist_ok=True)
    directory = _check_entry(path.parent, directory=True)
    with _jsonl_write_lock(
        path, thread_lock=_AUDIT_LOCK, opener=_open_audit_file, timeout=_LOCK_TIMEOUT,
    ) as lock:
        _check_entry(Path(str(path) + ".lock"), expected=os.fstat(lock.fileno()))
        _check_entry(path.parent, directory=True, expected=directory)
        for mode in ("a+b", "x+b"):
            with open(path, mode, opener=_open_audit_file) as stream:
                fd = stream.fileno()
                source = os.fstat(fd)
                if mode == "x+b" and source.st_size:
                    raise PermissionError("audit_new_file_changed")
                if source.st_size > _LOG_FILE_MAX_BYTES:
                    raise ValueError("audit_oversized_file")
                if source.st_size:
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        raise ValueError("audit_incomplete_line")
                line = encode(fd)
                if len(line) > _LOG_FILE_MAX_BYTES:
                    raise ValueError("audit_oversized_record")
                if not _jsonl_needs_rotation(
                    source.st_size, len(line), _LOG_FILE_MAX_BYTES, _LOG_FILE_BACKUP_COUNT,
                ):
                    current = _check_entry(path, shared=bool(source.st_mode & _GROUP_OTHER_BITS), expected=source)
                    if current.st_size != source.st_size or current.st_mode != source.st_mode:
                        raise PermissionError("audit_file_changed")
                    if stream.write(line) != len(line):
                        raise OSError("audit_short_write")
                    stream.flush()
                    return
            _rotate(path, directory, source)
