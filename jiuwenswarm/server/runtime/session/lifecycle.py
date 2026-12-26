"""Persistent lifecycle fences shared by request admission and disk writers.

The resource file is the commit point: it embeds the current operation so a
crash between journal and pointer writes cannot expose an unfenced resource.
No process-local cache is used for admission decisions.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from agent_gateway.common.work_mode import SUPPORTED_WORK_MODES
from jiuwenswarm.server.runtime.session.project_store import file_lock
from jiuwenswarm.common import paths

_HELD_LOCKS = threading.local()
logger = logging.getLogger(__name__)


def get_agent_sessions_dir() -> Path:

    return paths.get_agent_sessions_dir()


def get_agent_root_dir() -> Path:
    return get_agent_sessions_dir().parent


class LifecycleError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def validate_id(value: Any) -> str:
    if not isinstance(value, str):
        raise LifecycleError("BAD_REQUEST", "invalid resource ID")
    if not value.strip() or value != value.strip():
        raise LifecycleError("BAD_REQUEST", "invalid resource ID")
    if ".." in value or value.endswith((".", " ")):
        raise LifecycleError("BAD_REQUEST", "invalid resource ID")
    if any(c in value for c in '/\\:\x00<>"|?*') or any(ord(c) < 32 for c in value):
        raise LifecycleError("BAD_REQUEST", "invalid resource ID")
    if value.split(".")[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        raise LifecycleError("BAD_REQUEST", "reserved resource ID")
    return value


def resource_path(kind: str, resource_id: str) -> Path:
    if kind not in {"session", "project"}:
        raise ValueError(kind)
    return (
        get_agent_root_dir()
        / "lifecycle"
        / "resources"
        / f"{kind}_{validate_id(resource_id)}.json"
    )


# Same short-backoff budget the metadata writer's _atomic_replace grants itself:
# enough to ride out any tmp+rename replacement window, bounded so a genuinely
# unreadable file still fails fast enough for request admission.
_SHARING_RETRY_ATTEMPTS = 100
# Test seams: retry policy reads these module attributes instead of the
# process-global ``sys.platform`` / ``os.replace`` / ``time.sleep``.  Patching
# the globals in tests would leak into unrelated threads and asyncio callbacks
# running in the same pytest process.
_PLATFORM = sys.platform
_OS_REPLACE = os.replace
_SLEEP = time.sleep


def _read_text_ride_out_sharing(path: Path) -> str:
    """Read file content, retrying transient Windows sharing violations.

    Atomic writers publish via tmp+rename; an unlocked reader that lands in
    the replacement window receives Errno 13 even though the file is healthy
    (issue #4923). Ride the window out instead of failing the whole request.
    POSIX renames are atomic and never expose that window, so the retry is
    gated to Windows; a PermissionError elsewhere is a real denial.
    """
    attempt = 0
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if _PLATFORM != "win32":
                raise
            attempt += 1
            if attempt >= _SHARING_RETRY_ATTEMPTS:
                raise
            _SLEEP(min(0.001 * attempt, 0.01))


def _replace_ride_out_sharing(source: Path, destination: Path) -> None:
    """Retry a transient Windows sharing violation during atomic publication."""
    for attempt in range(_SHARING_RETRY_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if (
                os.name != "nt"
                or getattr(exc, "winerror", None) not in {5, 32, 33}
                or attempt == _SHARING_RETRY_ATTEMPTS - 1
            ):
                raise
            time.sleep(min(0.001 * (attempt + 1), 0.01))


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(_read_text_ride_out_sharing(path))
    if not isinstance(value, dict):
        raise LifecycleError("CONFLICT", f"invalid lifecycle data: {path.name}")
    return value


def _replace_ride_out_sharing(temporary: Path, path: Path) -> None:
    """Publish via tmp+rename, retrying transient Windows sharing violations.

    On Windows ``os.replace`` fails with PermissionError while any unlocked
    handle (e.g. a concurrent ``read_json`` in another thread/process that has
    not yet entered its own sharing retry) still holds the target open
    (CPython opens files without FILE_SHARE_DELETE).  Ride the window out
    instead of failing the whole lifecycle operation — same short-backoff
    budget as the read side.  POSIX renames are atomic and PermissionError
    there can only mean a real ACL/ownership denial that no retry heals, so
    the retry is gated to Windows; other OSErrors always propagate.
    """
    attempt = 0
    while True:
        try:
            _OS_REPLACE(temporary, path)
            return
        except PermissionError:
            if _PLATFORM != "win32":
                raise
            attempt += 1
            if attempt >= _SHARING_RETRY_ATTEMPTS:
                raise
            _SLEEP(min(0.001 * attempt, 0.01))


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Do not repeat the resource filename in the temporary path. Session IDs
    # can already be long enough that the final resource path is close to
    # Windows' legacy MAX_PATH limit; duplicating it here made the temporary
    # path exceed the limit and surfaced as FileNotFoundError from Path.open.
    temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_ride_out_sharing(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def resource_lock(kind: str, resource_id: str, *, blocking: bool = True) -> Iterator[None]:
    path = resource_path(kind, resource_id)
    held = getattr(_HELD_LOCKS, "paths", None)
    if held is None:
        held = _HELD_LOCKS.paths = set()
    if path in held:
        yield
        return
    with file_lock(path, blocking=blocking):
        held.add(path)
        try:
            yield
        finally:
            held.remove(path)


def state(kind: str, resource_id: str) -> dict:
    return read_json(resource_path(kind, resource_id)) if resource_id else {}


def session_delete_pending(session_id: str) -> bool:
    """Whether an unfinished delete owns the Session execution barrier."""
    value = state("session", session_id)
    operation = value.get("operation") or {}
    return bool(
        value.get("blocked")
        and operation.get("kind") == "delete"
        and operation.get("status") != "completed"
    )


def save_locked(kind: str, resource_id: str, value: dict) -> None:
    value["revision"] = int(value.get("revision", 0)) + 1
    operation = value.get("operation")
    if operation:
        operation["updated_at"] = time.time()
        operation["revision"] = value["revision"]
        atomic_json(
            get_agent_root_dir()
            / "lifecycle"
            / "operations"
            / f"{operation['operation_id']}.json",
            operation,
        )
    if kind == "session":
        from jiuwenswarm.server.runtime.session.project_index import mark_dirty

        mark_dirty(resource_id)
    atomic_json(resource_path(kind, resource_id), value)


def begin(
    kind: str, resource_id: str, action: str, *, block_execution: bool = True
) -> dict:
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value.get("operation")
        if operation and operation["status"] != "completed":
            if operation["kind"] != action:
                raise LifecycleError(
                    "OPERATION_IN_PROGRESS", "another lifecycle operation is pending"
                )
            return operation
        if value.get("deleted"):
            if action == "delete":
                return operation
            raise LifecycleError("NOT_FOUND", "resource was permanently deleted")
        generation = int(value.get("generation", 0)) + int(block_execution)
        now = time.time()
        operation = dict(
            operation_id=uuid.uuid4().hex,
            resource_type=kind,
            resource_id=resource_id,
            kind=action,
            status="running",
            phase="block" if block_execution else "check_sessions",
            generation=generation,
            created_at=now,
            updated_at=now,
            archived_at=now,
            completed_items={},
            errors=[],
            retryable=True,
            stop_pending=False,
            owner_id="",
            lease_expires_at=0,
        )
        value.update(
            operation=operation,
            generation=generation,
            blocked=block_execution or value.get("blocked", False),
            write_blocked=(action == "unarchive")
            if block_execution
            else value.get("write_blocked", False),
            drain_generation=generation - 1,
        )
        save_locked(kind, resource_id, value)
        return operation


def claim_operation(kind: str, resource_id: str, owner_id: str) -> dict:
    """Called only by the process holding the separate execution-owner lock."""
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value.get("operation")
        if not operation or operation["status"] == "completed":
            return operation or {}
        if operation.get("owner_id") and operation["owner_id"] != owner_id:
            value["generation"] = int(value.get("generation", 0)) + 1
            operation["generation"] = value["generation"]
        operation.update(owner_id=owner_id, lease_expires_at=time.time() + 30)
        save_locked(kind, resource_id, value)
        return operation


def renew_operation(
    kind: str, resource_id: str, owner_id: str, *, release=False
) -> None:
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value.get("operation")
        if (
            operation
            and operation.get("owner_id") == owner_id
            and operation["status"] != "completed"
        ):
            operation["lease_expires_at"] = 0 if release else time.time() + 30
            # Lease heartbeats do not represent a business state transition.
            atomic_json(
                get_agent_root_dir()
                / "lifecycle"
                / "operations"
                / f"{operation['operation_id']}.json",
                operation,
            )
            atomic_json(resource_path(kind, resource_id), value)


def update(kind: str, resource_id: str, **changes: Any) -> dict:
    """Update and return the lifecycle state's operation record."""
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value["operation"]
        operation.update(changes)
        save_locked(kind, resource_id, value)
        return operation


def complete(
    kind: str,
    resource_id: str,
    *,
    archived: bool = False,
    deleted: bool = False,
    result: dict | None = None,
) -> None:
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        value.update(
            blocked=archived or deleted,
            write_blocked=archived or deleted,
            deleted=deleted,
        )
        value["operation"].update(
            status="completed", stop_pending=False, result=result or {}
        )
        if deleted:
            value["operation"].pop("delete_metadata", None)
        save_locked(kind, resource_id, value)


def logically_deleted(value: dict) -> bool:
    """Whether a Session was accepted for deletion and is only awaiting cleanup."""
    return bool(value.get("deleted"))


def logically_archived(value: dict) -> bool:
    """Whether a Session leaves the active area even before its directory moves.

    Archive is accepted synchronously and finalized in the background, so the
    listing must hide it while the directory is still under ``sessions/``.
    Failed and abandoned archives keep the same logical result: the user asked
    for the Session to be archived, and cleanup only decides where the bytes
    live.
    """
    operation = value.get("operation") or {}
    return bool(
        operation
        and operation.get("kind") == "archive"
        and operation.get("status") != "completed"
    )


def mark_finalizing(
    kind: str,
    resource_id: str,
    *,
    deleted: bool = False,
    **changes: Any,
) -> dict:
    """Record the logical result and hand physical cleanup to a background task.

    ``write_blocked`` is deliberately untouched: writes already accepted by the
    metadata/history queues still have to drain.  The background finalizer
    fences writes after it flushes them.
    """
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value.get("operation")
        if not operation or operation.get("status") == "completed":
            return operation or {}
        if deleted:
            value["deleted"] = True
        value["blocked"] = True
        operation.update(
            status="running",
            phase="finalizing",
            stop_pending=True,
            retryable=True,
            cleanup_attempts=0,
            cleanup_next_at=0,
            cleanup_exhausted=False,
            **changes,
        )
        save_locked(kind, resource_id, value)
        return operation


def abandon_failed_operation(kind: str, resource_id: str, expected_kind: str) -> bool:
    """Close a failed/abandoned operation so the reverse action can take over.

    A failed archive leaves the Session logically archived with its directory
    still active.  Unarchiving must be able to recover from that state instead
    of being blocked forever by the leftover operation.
    """
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        operation = value.get("operation")
        if not operation or operation.get("status") == "completed":
            return False
        if (
            operation.get("kind") != expected_kind
            or operation.get("status") not in {"failed", "abandoned"}
        ):
            return False
        archived = (
            session_paths(resource_id)[1].exists() if kind == "session" else False
        )
        value.update(blocked=archived, write_blocked=archived, deleted=False)
        operation.update(status="completed", stop_pending=False, result={})
        save_locked(kind, resource_id, value)
        return True


def set_visibility(
    kind: str,
    resource_id: str,
    *,
    blocked: bool,
    write_blocked: bool | None = None,
    deleted: bool = False,
) -> None:
    """Rewrite the logical visibility flags without touching the operation.

    Restore paths use this after a physical move succeeded or failed: an
    unarchived Session must be visible whenever its directory is back in the
    active area, even if a later cleanup step failed.
    """
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        value["blocked"] = blocked
        value["write_blocked"] = blocked if write_blocked is None else write_blocked
        if not blocked:
            value["deleted"] = deleted
        save_locked(kind, resource_id, value)


def session_paths(
    session_id: str, *, sessions_root: Path | None = None
) -> tuple[Path, Path]:
    validate_id(session_id)
    root = get_agent_sessions_dir() if sessions_root is None else sessions_root
    active, archived = root / session_id, root.parent / "sessions_archived" / session_id
    for path in (active, archived):
        from jiuwenswarm.runtime.kernel import canonical_path

        # Junctions and symlinks must never widen physical deletion scope.
        if path.is_symlink() or (
            path.exists() and Path(canonical_path(path)).parent != Path(canonical_path(path.parent))
        ):
            raise LifecycleError("BAD_REQUEST", "session path escapes managed storage")
    if active.exists() and archived.exists():
        raise LifecycleError(
            "SESSION_ID_CONFLICT", "session exists in both storage areas"
        )
    return active, archived


def resolve_session(
    session_id: str, *, must_exist: bool = True, sessions_root: Path | None = None
) -> Path:
    active, archived = session_paths(session_id, sessions_root=sessions_root)
    path = archived if archived.exists() else active
    if must_exist and not path.is_dir():
        raise LifecycleError("NOT_FOUND", "session not found")
    return path


def raw_metadata(session_id: str) -> dict:
    # Match the metadata writer's existing lifecycle lock across processes.
    # An unlocked Windows reader can race an atomic replacement and receive a
    # sharing violation during admission even though the Session is healthy.
    with resource_lock("session", session_id):
        path = resolve_session(session_id, must_exist=False)
        return read_json(path / "metadata.json")


def build_project_lookup() -> tuple[
    dict[str, list[tuple[str, str]]], dict[str, str]
]:
    """Build the legacy project-directory lookup once for a batch operation.

    Session inventories can contain many old metadata files without a
    ``project_id``.  Rebuilding this mapping per session turns that compatible
    fallback into an N+1 read of ``projects.json``.  Callers that enumerate
    sessions should build it lazily and pass it to :func:`project_id_for`.
    """
    from jiuwenswarm.server.runtime.session.project_store import (
        list_projects,
        _normalize_path_for_match,
    )

    projects = list_projects(include_hidden=True, cache_bust=True)
    by_directory: dict[str, list[tuple[str, str]]] = {}
    for project in projects:
        if project.project_dir:
            by_directory.setdefault(
                _normalize_path_for_match(project.project_dir), []
            ).append((project.project_id, project.work_mode))
    return (
        by_directory,
        {project.project_id: project.work_mode for project in projects},
    )


def project_id_for(
    meta: dict,
    *,
    project_lookup: tuple[dict[str, list[tuple[str, str]]], dict[str, str]]
    | None = None,
) -> str:
    if not meta.get("project_id") and meta.get("project_dir"):
        # Legacy list queries infer this association without writing it back.
        # Archive checks and cascade inventories must use the same association.
        from jiuwenswarm.server.runtime.session.session_metadata import (
            _apply_metadata_defaults_with_inference,
        )

        by_directory, id_to_work_mode = project_lookup or build_project_lookup()
        meta = _apply_metadata_defaults_with_inference(
            str(meta.get("session_id") or ""),
            dict(meta),
            enable_writeback=False,
            dir_to_projects=by_directory,
            id_to_work_mode=id_to_work_mode,
        )
    return str(
        meta.get("project_id")
        or ("default_code" if meta.get("work_mode") == "code" else "default")
    )


def project_admission_snapshot(project_id: str) -> dict:
    """定时任务准入要的项目快照：还在不在、有没有被隐藏、现在能不能跑。

    读的是当前租户工作区里的项目名单和生命周期文件。调用方要先绑好租户。
    """
    project_id = validate_id(project_id)
    value = state("project", project_id)
    from jiuwenswarm.server.runtime.session.project_store import get_project_by_id

    project = get_project_by_id(project_id, cache_bust=True)
    payload = projection("project", project_id, value=value)
    payload["exists"] = project is not None
    payload["hidden"] = bool(project is not None and project.hidden)
    payload["operation"] = value.get("operation")
    return payload


def projection(
    kind: str,
    resource_id: str,
    *,
    project_id: str = "",
    value: dict | None = None,
    project_value: dict | None = None,
    archived: bool | None = None,
) -> dict:
    """Lifecycle projection of one resource.

    Callers that just read the state file (e.g. event_snapshots) can pass it
    via ``value`` — and the parent project's state via ``project_value`` — so
    the same files are not read again per session entry.
    """
    if value is None:
        value = state(kind, resource_id)
    operation = value.get("operation")
    if operation and operation["status"] == "completed":
        operation = None
    blocked = bool(value.get("blocked"))
    if kind == "session":
        blocked = blocked or (
            session_paths(resource_id)[1].exists() if archived is None else archived
        )
        if project_id:
            parent = projection("project", project_id, value=project_value)
            blocked = blocked or parent["execution_blocked"]
            operation = operation or parent["lifecycle_operation"]
    keys = (
        "operation_id",
        "resource_type",
        "resource_id",
        "kind",
        "status",
        "phase",
        "retryable",
        "updated_at",
        "stop_pending",
    )
    return dict(
        lifecycle_operation={k: operation.get(k) for k in keys} if operation else None,
        execution_blocked=blocked,
        stop_pending=bool(operation and operation.get("stop_pending")),
    )


def guard(session_id: str = "", project_id: str = "") -> None:
    _guard_resources(session_id, project_id)


def checked_session_path(session_id: str) -> tuple[Path, dict]:
    """Return the active path and lifecycle version for one admission check."""
    session_state = state("session", session_id)
    if session_state.get("blocked"):
        operation = session_state.get("operation", {})
        if operation.get("status") != "completed":
            raise LifecycleError(
                "OPERATION_IN_PROGRESS",
                "session lifecycle operation in progress",
            )
        if session_state.get("deleted"):
            raise LifecycleError(
                "NOT_FOUND",
                "session was permanently deleted",
            )
        raise LifecycleError(
            "SESSION_ARCHIVED",
            "session is archived",
        )
    active, archived = session_paths(session_id)
    if archived.exists():
        raise LifecycleError("SESSION_ARCHIVED", "session is archived")
    return active, session_state


def _guard_resources(session_id: str, project_id: str) -> dict:
    """Return the checked session state for reuse under the caller's session lock."""
    session_state = {}
    if session_id:
        _, session_state = checked_session_path(session_id)
        project_id = project_id or project_id_for(raw_metadata(session_id))
    if project_id:
        value = state("project", project_id)
        if value.get("blocked"):
            if value.get("operation", {}).get("status") != "completed":
                raise LifecycleError(
                    "OPERATION_IN_PROGRESS",
                    "project lifecycle operation in progress",
                )
            raise LifecycleError("NOT_FOUND", "project was permanently deleted")
    return session_state


def fence_writes(kind: str, resource_id: str) -> None:
    with resource_lock(kind, resource_id):
        value = state(kind, resource_id)
        value["write_blocked"] = True
        save_locked(kind, resource_id, value)
        if kind == "project":
            active = get_agent_sessions_dir()
            for root in (active, active.parent / "sessions_archived"):
                for path in root.iterdir() if root.exists() else ():
                    if (
                        not path.is_dir()
                        or project_id_for(raw_metadata(path.name)) != resource_id
                    ):
                        continue
                    with resource_lock("session", path.name):
                        child = state("session", path.name)
                        child["generation"] = int(child.get("generation", 0)) + 1
                        if (
                            child.get("operation")
                            and child["operation"]["status"] != "completed"
                        ):
                            child["operation"]["generation"] = child["generation"]
                        save_locked("session", path.name, child)


def write_guard(session_id: str, generation: int | None = None) -> None:
    """Permit accepted drain writes until shutdown and its FIFO barriers finish."""
    value = state("session", session_id)
    if (
        value.get("write_blocked", value.get("blocked", False))
        or session_paths(session_id)[1].exists()
    ):
        raise LifecycleError("OPERATION_IN_PROGRESS", "session writes are isolated")
    current = value.get("generation", 0)
    allowed = {current}
    if value.get("blocked") and not value.get("write_blocked"):
        allowed.add(value.get("drain_generation", current))
    if generation is not None and generation not in allowed:
        raise LifecycleError("OPERATION_IN_PROGRESS", "stale session writer generation")
    pid = project_id_for(raw_metadata(session_id))
    parent = state("project", pid)
    if parent.get("write_blocked", parent.get("blocked", False)):
        raise LifecycleError("OPERATION_IN_PROGRESS", "project writes are isolated")


def _proc_start_ticks(pid: int, *, proc_root: Path = Path("/proc")) -> int | None:
    """Keep runtime-owner records compatible with the shared process reader."""
    from jiuwenswarm.common.process_identity import proc_start_ticks

    return proc_start_ticks(pid, proc_root=proc_root)


def _runtime_owner_record(pid: int) -> dict[str, Any]:
    """Build a runtime-owner record without requiring ``/proc/stat``."""
    import psutil

    owner: dict[str, Any] = {"pid": pid}
    try:
        owner["started_at"] = psutil.Process(pid).create_time()
    except (psutil.Error, OSError) as exc:
        start_ticks = _proc_start_ticks(pid)
        if start_ticks is not None:
            owner["start_ticks"] = start_ticks
            logger.warning(
                "runtime owner pid=%s uses /proc/%s/stat fallback; "
                "psutil create_time unavailable: %s",
                pid,
                pid,
                exc,
            )
        else:
            # The first request may proceed, but later checks fail closed.
            owner["identity"] = "pid"
            logger.warning(
                "runtime owner pid=%s is pid-only; process identity cannot "
                "be verified in this sandbox: %s",
                pid,
                exc,
            )
    else:
        # Keep the kernel counter so a record remains verifiable on a
        # restrictive HarmonyOS build after being created on a permissive OS.
        start_ticks = _proc_start_ticks(pid)
        if start_ticks is not None:
            owner["start_ticks"] = start_ticks
    return owner


def current_runtime_owner() -> dict:
    """Return a PID and a PID-reuse-safe process identity."""
    return _runtime_owner_record(os.getpid())


def runtime_owner_alive(owner: dict) -> bool:
    """Check process identity conservatively when its state cannot be inspected."""
    import psutil

    try:
        process = psutil.Process(owner["pid"])
        owner_start_ticks = owner.get("start_ticks")
        owner_started_at = owner.get("started_at")
        if owner_start_ticks is not None:
            current_start_ticks = _proc_start_ticks(owner["pid"])
            if current_start_ticks is None:
                raise LifecycleError(
                    "OPERATION_IN_PROGRESS",
                    "cannot verify the previous runtime owner",
                )
            if int(current_start_ticks) != int(owner_start_ticks):
                return False
        if owner_started_at is not None:
            try:
                if abs(process.create_time() - owner_started_at) >= 0.01:
                    return False
            except psutil.NoSuchProcess:
                raise
            except (psutil.Error, OSError):
                if owner_start_ticks is None:
                    raise
        if owner_start_ticks is not None or owner_started_at is not None:
            status = process.status()
            if status == psutil.STATUS_ZOMBIE:
                # A zombie group leader may still have threads owning writers.
                return process.num_threads() > 1
            return status != psutil.STATUS_DEAD
        raise LifecycleError(
            "OPERATION_IN_PROGRESS", "cannot verify the previous runtime owner"
        )
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError) as exc:
        raise LifecycleError("OPERATION_IN_PROGRESS", "cannot verify the previous runtime owner") from exc


def assert_runtime_owner(session_id: str) -> None:
    """Never move files while another live process owns untracked writers."""
    _check_runtime_owner(state("session", session_id))


def _check_runtime_owner(session_state: dict) -> None:
    owner = session_state.get("runtime_owner")
    if not owner or owner["pid"] == os.getpid():
        return
    if runtime_owner_alive(owner):
        raise LifecycleError("OPERATION_IN_PROGRESS", "another live AgentServer owns the session runtime")


def claim_runtime(session_id: str) -> None:
    with resource_lock("session", session_id):
        value = _guard_resources(session_id, "")
        _check_runtime_owner(value)
        value["runtime_owner"] = current_runtime_owner()
        save_locked("session", session_id, value)


def release_runtime(session_id: str) -> None:
    with resource_lock("session", session_id):
        value = state("session", session_id)
        if value.get("runtime_owner", {}).get("pid") == os.getpid():
            value.pop("runtime_owner", None)
            save_locked("session", session_id, value)


def visible(meta: dict) -> bool:
    sid = str(meta.get("session_id") or "")
    archived = bool(sid and session_paths(sid)[1].exists())
    return not archived


def parse_ids(params: dict, *, delete: bool = False) -> list[str]:
    ids = params.get("session_ids", [])
    if "session_ids" in params and (
        not isinstance(ids, list) or not 1 <= len(ids) <= 100
    ):
        raise LifecycleError("BAD_REQUEST", "session_ids must contain 1 to 100 IDs")
    if delete and "session_id" in params:
        ids = [validate_id(params["session_id"]), *ids]
    if not ids:
        raise LifecycleError("BAD_REQUEST", "session_ids is required")
    result = list(dict.fromkeys(validate_id(value) for value in ids))
    if len(result) > 100:
        raise LifecycleError("BAD_REQUEST", "at most 100 distinct IDs are allowed")
    return result


def _as_page_int(value: object, *, default: int) -> int | None:
    """HTTP GET 查询串常把数字变成字符串；WS/JSON 则已是 int。"""
    if value is None:
        return default
    if type(value) is int and not isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
            try:
                return int(text)
            except ValueError:
                return None
    return None


def page(items: list[dict], params: dict, key: str, maximum: int) -> dict:
    limit = _as_page_int(params.get("limit", 20), default=20)
    offset = _as_page_int(params.get("offset", 0), default=0)
    if limit is None or not 1 <= limit <= maximum:
        raise LifecycleError("BAD_REQUEST", "invalid pagination")
    if offset is None or offset < 0:
        raise LifecycleError("BAD_REQUEST", "invalid pagination")
    work_mode, keyword = params.get("work_mode"), params.get("keyword", "")
    if (
        work_mode is not None
        and work_mode not in SUPPORTED_WORK_MODES
        or not isinstance(keyword, str)
    ):
        raise LifecycleError("BAD_REQUEST", "invalid filter")
    if "project_id" in params:
        validate_id(params["project_id"])
    keyword = keyword.strip().casefold()
    filtered = []
    for item in items:
        if work_mode is not None and item.get("work_mode") != work_mode:
            continue
        if (
            keyword
            not in str(
                item.get("title" if key == "sessions" else "name", "")
            ).casefold()
        ):
            continue
        if "project_id" in params and item.get("project_id") != params["project_id"]:
            continue
        filtered.append(item)
    id_key = "session_id" if key == "sessions" else "project_id"
    items = filtered
    items.sort(key=lambda item: (-float(item.get("archived_at") or 0), item[id_key]))
    total = len(items)
    selected = items[offset:offset + limit]
    return {
        key: selected,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(selected) < total,
    }


def event_snapshots() -> list[dict]:
    """Internal Gateway refresh feed. Resource revisions survive restarts."""
    from jiuwenswarm.common.paths import get_lifecycle_dir

    directory = get_lifecycle_dir() / "resources"
    result = []
    # Sessions share few projects: cache each project state once per poll and
    # hand every entry its own already-loaded value instead of letting
    # projection() re-read the same resource file.
    project_states: dict[str, dict] = {}
    for path in directory.glob("*.json") if directory.exists() else ():
        value = read_json(path)
        operation = value.get("operation")
        if not operation:
            continue
        kind, resource_id = operation["resource_type"], operation["resource_id"]
        if kind == "project" and operation["kind"] != "delete":
            continue
        project_id = operation.get(
            "project_id", resource_id if kind == "project" else "default"
        )
        project_value = None
        if kind == "session":
            if project_id not in project_states:
                project_states[project_id] = state("project", project_id)
            project_value = project_states[project_id]
        payload = dict(
            resource_id=resource_id,
            operation_id=operation["operation_id"],
            revision=value["revision"],
            project_id=project_id,
            **projection(
                kind,
                resource_id,
                project_id=project_id if kind == "session" else "",
                value=value,
                project_value=project_value,
            ),
        )
        if kind == "session":
            payload["session_id"] = resource_id
        result.append(
            dict(
                event=f"{kind}.lifecycle.updated",
                payload=payload,
                completed=operation["status"] == "completed",
                kind=operation["kind"],
                result=operation.get("result", {}),
            )
        )
    return result


def events_feed() -> dict:
    """Gateway 后台轮询：全量 lifecycle 事件（不需要 project_id）。"""
    return {"events": event_snapshots()}


def inventory_feed() -> dict:
    """Gateway/运维：项目名单 + 未完成的 lifecycle 残片。"""
    from jiuwenswarm.server.runtime.session.project_store import list_projects

    payload = {
        "projects": [
            dict(
                project_id=p.project_id,
                operation=state("project", p.project_id).get("operation"),
            )
            for p in list_projects(include_hidden=True, cache_bust=True)
        ]
    }
    known = {item["project_id"] for item in payload["projects"]}
    from jiuwenswarm.common.paths import get_lifecycle_dir

    directory = get_lifecycle_dir() / "resources"
    for path in directory.glob("project_*.json") if directory.exists() else ():
        operation = read_json(path).get("operation") or {}
        project_id = operation.get("resource_id")
        if (
            project_id
            and project_id not in known
            and operation.get("status") != "completed"
        ):
            payload["projects"].append(
                dict(project_id=project_id, operation=operation)
            )
    return payload
