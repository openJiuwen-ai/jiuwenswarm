# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host-side validation for automatic project write grants."""

import json
import os
import re
import stat
from pathlib import Path


def checked_project_directory(value: str | Path) -> Path:
    """Keep the lexical directory until every Windows component has been checked."""
    path = Path(value).expanduser()
    if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts:
        raise ValueError(f"Invalid project directory: {path}")
    if os.name == "nt":
        # Policy path fields expand environment variables on the receiving side.
        if re.search(r"%[^%]+%|\$\w|\$\{", str(path)) or str(path).startswith(("\\\\?\\", "\\\\.\\")):
            raise ValueError(f"Invalid project directory: {path}")
        for component in (*reversed(path.parents), path):
            info = component.lstat()
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Redirected project directory: {component}")
        if path.resolve(strict=True) != path:
            raise ValueError(f"Redirected project directory: {path}")
    else:
        path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"Invalid project directory: {path}")
    return path


def _check_registry_access(path: Path, stream) -> None:
    """Only trust local records the sandbox account cannot edit or replace."""
    import msvcrt
    import ntsecuritycon as rights
    import pywintypes
    import win32api
    import win32security as security

    from jiuwenbox.supervisor.win_constants import SANDBOX_USER_NAME

    machine = win32api.GetComputerName()
    try:
        sid, _, _ = security.LookupAccountName(None, f"{machine}\\{SANDBOX_USER_NAME}")
    except pywintypes.error as error:
        if error.winerror == 1332:  # ERROR_NONE_MAPPED: sandbox account not installed
            return
        raise
    trustee = {"TrusteeForm": security.TRUSTEE_IS_SID, "TrusteeType": security.TRUSTEE_IS_USER, "Identifier": sid}
    info = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
    if path.drive.startswith("\\\\"):
        raise ValueError("Desktop workspace registry must be local")
    for component in (*reversed(path.parents), path):
        if component.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Redirected desktop workspace registry")
        mutation = rights.WRITE_DAC | rights.WRITE_OWNER | rights.DELETE | rights.FILE_WRITE_ATTRIBUTES
        if component == path:
            if not os.path.samestat(path.stat(), os.fstat(stream.fileno())):
                raise ValueError("Desktop workspace registry changed while opening")
            sd = security.GetSecurityInfo(msvcrt.get_osfhandle(stream.fileno()), security.SE_FILE_OBJECT, info)
            mutation |= rights.FILE_WRITE_DATA | rights.FILE_APPEND_DATA | rights.FILE_WRITE_EA
        else:
            sd = security.GetNamedSecurityInfo(str(component), security.SE_FILE_OBJECT, info)
            mutation |= rights.FILE_DELETE_CHILD
        mutation |= rights.GENERIC_ALL | rights.GENERIC_WRITE
        acl = sd.GetSecurityDescriptorDacl()
        if (acl is None or sd.GetSecurityDescriptorOwner() == sid
                or acl.GetEffectiveRightsFromAcl(trustee) & mutation):
            raise ValueError("Desktop workspace registry is writable by the sandbox account")
        # GetEffectiveRightsFromAcl omits implicit logon-session groups.
        # The local Windows runner logs on as an authenticated interactive user.
        for index in range(acl.GetAceCount()):
            (kind, flags), mask, *fields = acl.GetAce(index)
            if flags & rights.INHERIT_ONLY_ACE or not mask & mutation or kind in (1, 6, 10, 12):
                continue
            principal = security.ConvertSidToStringSid(fields[-1])
            if principal in {"S-1-1-0", "S-1-2-0", "S-1-5-4", "S-1-5-11", "S-1-5-113"} or principal.startswith(
                ("S-1-5-5-", "S-1-5-64-", "S-1-18-")
            ):
                raise ValueError("Desktop workspace registry grants write access to a logon group")


def _read_host_registry(path: Path):
    with path.open(encoding="utf-8") as stream:
        if os.name == "nt":
            _check_registry_access(path, stream)
        return json.load(stream)


def _desktop_workspaces():
    from jiuwenswarm.common.utils import get_user_workspace_dir

    try:
        return _read_host_registry(get_user_workspace_dir().parent / "workspaces.json")
    except FileNotFoundError:
        return []


def desktop_workspace_request(request) -> bool:
    return os.environ.get("JIUWENSWARM_DESKTOP") == "1" and (
        bool((request.params or {}).get("cron_id"))
        or str(request.channel_id).lower() in {"desktop", "web", "__cron__"}
    )


def desktop_registered_directory(candidate) -> Path | None:
    if os.environ.get("JIUWENSWARM_DESKTOP") != "1" or not candidate:
        return None
    for record in _desktop_workspaces():
        if Path(record["hostPath"]) == Path(candidate):
            return checked_project_directory(record["hostPath"])
    return None


def desktop_cron_directory(job_id: str) -> Path | None:
    """Read the desktop-assigned job binding in the current user's partition."""
    if os.environ.get("JIUWENSWARM_DESKTOP") != "1":
        return None
    from jiuwenswarm.common.utils import get_agent_home_dir

    try:
        bindings = _read_host_registry(get_agent_home_dir() / "cron_desktop_meta.json")
    except FileNotFoundError:
        return None
    workspace_id = bindings.get(job_id, {}).get("workspaceId")
    if not workspace_id:
        return None
    for record in _desktop_workspaces():
        if record.get("id") == workspace_id:
            path = Path(record["hostPath"])
            if (record.get("kind") in (None, "cron") and record.get("origin") != "user-registered"
                    and re.fullmatch(r"定时任务-\d{4}(?:-\d{2}){5}\d{0,3}", path.name)):
                return checked_project_directory(path)
            break
    raise ValueError("The cron workspace is no longer registered")
