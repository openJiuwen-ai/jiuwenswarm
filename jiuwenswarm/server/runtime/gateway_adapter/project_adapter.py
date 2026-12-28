"""ProjectAdapter: project-domain requests executed in AgentServer.

Reads both the project store and session metadata from this process's
injected data directory; the request ``user_id`` remains routing/observability
metadata only.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable

from agent_gateway.common.work_mode import (
    DEFAULT_WEB_WORK_MODE,
    is_default_project_id,
)

from jiuwenswarm.runtime.project_activity import (
    project_busy_sessions as _project_busy_sessions,  # noqa: F401 - compatibility export
    project_conversation_state as _project_conversation_state,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.gateway_adapter.base import (
    GatewayAdapter,
    build_error_response,
)
from jiuwenswarm.server.runtime.session import project_store
from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError
from jiuwenswarm.server.control.store.project_queries import (
    load_pinned_sessions as _load_pinned_sessions,
    load_project_cron_sessions as _load_project_cron_sessions,
    load_project_info as _load_project_info,
    load_project_list as _load_project_list,
    load_project_sessions as _load_project_sessions,
    project_info_payload as _project_info_payload,
    resolve_cron_binding as _resolve_cron_binding,
)
from jiuwenswarm.server.runtime.session.session_metadata import collect_all_sessions_metadata
from jiuwenswarm.server.runtime.session.work_mode import resolve_request_work_mode

logger = logging.getLogger(__name__)


def _parse_additional_dirs(params: dict[str, Any]) -> list[str] | None:
    if "additional_dirs" not in params:
        return None
    values = params["additional_dirs"]
    if not isinstance(values, list) or any(
        not isinstance(path, str) or not os.path.isabs(path.strip()) for path in values
    ):
        raise ValueError("additional_dirs must contain absolute paths")
    paths = [path.strip() for path in values]
    if any(not os.path.isdir(path) for path in paths):
        raise ValueError("additional directories must exist")
    return paths


def _rename_project(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    name = str(params.get("name") or "").strip()
    if not name:
        return None, "name is required", "BAD_REQUEST"
    if is_default_project_id(project_id):
        return None, "default project cannot be renamed", "FORBIDDEN"
    project_dir = None
    if "project_dir" in params:
        value = params["project_dir"]
        if not isinstance(value, str) or not os.path.isabs(value.strip()):
            return None, "project_dir must be an absolute path", "BAD_REQUEST"
        project_dir = value.strip()
        if not os.path.isdir(project_dir):
            return None, "project directory does not exist", "PROJECT_DIR_MISSING"
    expected = params.get("expected_updated_at")
    revision = params.get("expected_revision")
    if revision is not None and not isinstance(revision, str):
        return None, "expected_revision must be a string", "BAD_REQUEST"
    if expected is not None and (type(expected) not in (int, float) or not 0 <= expected < float("inf")):
        return None, "expected_updated_at must be a finite nonnegative number", "BAD_REQUEST"
    try:
        updated = project_store.rename_project(
            project_id, name, project_dir=project_dir, additional_dirs=_parse_additional_dirs(params),
            expected_updated_at=expected,
            expected_revision=revision,
        )
    except project_store.ProjectRevisionConflict:
        return None, "project has changed since editing began", "PROJECT_REVISION_CONFLICT"
    except ValueError as exc:
        return None, str(exc), "BAD_REQUEST"
    except project_store.ProjectDirConflict:
        # 可见项目不能与同目录的可见项目同名,否则与创建时的规则不一致
        return None, "project name already exists in this directory", "CONFLICT"
    if updated is None:
        return None, "project not found", "NOT_FOUND"
    if project_dir is not None and updated.work_mode == "code":
        from jiuwenswarm.server.runtime.session.project_git import get_project_git_service

        get_project_git_service().probe(updated)
    return {
        "project_id": updated.project_id,
        "project_dir": updated.project_dir,
        "name": updated.name,
        "work_mode": updated.work_mode or DEFAULT_WEB_WORK_MODE,
    }, None, None


def _pin_project(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    pinned = params.get("pinned")
    if not isinstance(pinned, bool):
        return None, "pinned must be boolean", "BAD_REQUEST"
    if is_default_project_id(project_id):
        return None, "default project cannot be pinned", "FORBIDDEN"
    if project_store.set_project_pinned(project_id, pinned) is None:
        return None, "project not found", "NOT_FOUND"
    project_store.reindex_project_pin_orders()
    updated = project_store.get_project_by_id(project_id, cache_bust=True)
    return {
        "pinned": pinned,
        "pin_order": updated.pin_order if updated is not None else 0,
    }, None, None


def _remove_empty_dir(path: str) -> None:
    """Remove *path* only while it is an empty directory; never raise."""
    try:
        os.rmdir(path)
    except OSError:
        pass


def _create_project(
    params: dict[str, Any], channel_id: str
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Create/restore a project using this AgentServer's injected directory."""
    # Manual entry checks the target AgentServer's filesystem without creating
    # a default directory, registering a project or probing Git.
    if "validate_only" in params and not isinstance(params["validate_only"], bool):
        return None, "validate_only must be a boolean", "BAD_REQUEST"
    if params.get("validate_only"):
        path = params.get("project_dir")
        if not isinstance(path, str) or not os.path.isabs(path.strip()):
            return None, "project_dir must be an absolute path", "BAD_REQUEST"
        return {"available": os.path.isdir(path.strip())}, None, None
    name = str(params.get("name") or "").strip()
    if not name:
        return None, "name is required", "BAD_REQUEST"
    project_dir = str(params.get("project_dir") or "").strip()
    if project_dir and not os.path.isabs(project_dir):
        return None, "project_dir must be an absolute path", "BAD_REQUEST"
    if project_dir and not os.path.isdir(project_dir):
        return None, "project directory does not exist", "PROJECT_DIR_MISSING"

    work_mode, mode_error = resolve_request_work_mode(params, channel_id)
    if mode_error is not None:
        return None, f"invalid work_mode: {params.get('work_mode')!r}", mode_error
    generated_project_dir = False
    try:
        additional_dirs = _parse_additional_dirs(params)
    except ValueError as exc:
        return None, str(exc), "BAD_REQUEST"
    if not project_dir:
        try:
            project_dir = project_store.resolve_default_project_dir(name, work_mode)
        except ValueError as exc:
            return None, str(exc), "BAD_REQUEST"
        try:
            # A directory left by an earlier failed request is reused as is.
            generated_project_dir = not os.path.isdir(project_dir)
            os.makedirs(project_dir, exist_ok=True)
        except OSError as exc:
            return None, f"failed to create project directory: {exc}", "INTERNAL_ERROR"

    registered = False
    try:
        project, restored = project_store.create_project_checked(
            name, project_dir, work_mode, additional_dirs=additional_dirs
        )
        registered = True
    except project_store.ProjectDirConflict:
        # 仅剩「同 work_mode 下同名同目录的可见项目」这一种重复创建,提示换名
        return None, "project name already exists in this directory", "CONFLICT"
    except ValueError as exc:
        return None, str(exc), "BAD_REQUEST"
    finally:
        # A rejected registration must not leave the directory this request
        # generated behind. A directory that already existed, or has since
        # received files, is not ours to remove.
        if generated_project_dir and not registered:
            _remove_empty_dir(project_dir)

    if not restored and project.work_mode == "code":
        try:
            from jiuwenswarm.server.runtime.session.project_git import (
                get_project_git_service,
            )

            get_project_git_service().ensure_on_project_create(project)
            refreshed = project_store.get_project_by_id(project.project_id, cache_bust=True)
            if refreshed is not None:
                project = refreshed
        except Exception as exc:  # noqa: BLE001 - Git probe must not block creation
            logger.warning(
                "[ProjectAdapter] git probe failed on project create (id=%s dir=%s): %s",
                project.project_id,
                project.project_dir,
                exc,
            )
    info = _project_info_payload(project)
    return {
        "project_id": project.project_id,
        "project_dir": project.project_dir,
        "restored": restored,
        "work_mode": project.work_mode or DEFAULT_WEB_WORK_MODE,
        "git": info["git"],
        "project": info,
    }, None, None


def _count_project_conversations(project_id: str) -> int:
    """Count the active Web conversations a project remove/restore moves.

    ``collect_all_sessions_metadata`` already excludes archived sessions, so
    this is exactly the set that disappears from the workspace when the project
    is removed and comes back when it is restored; archived sessions stay in
    the archive page either way.  Pinned conversations are counted because
    removal hides those too, keeping their ``pinned`` flag for the restore.
    Cron execution sessions are excluded, as in every other conversation count
    in this module.
    """
    return _project_conversation_state(project_id)[0]




def _project_running_sessions(project_id: str, runtime: Any) -> list[str]:
    """Sessions that still own work when a project is removed.

    Removal is accepted first; these sessions are stopped in the background.
    Heartbeat sessions are excluded from ``collect_all_sessions_metadata``, so
    they are added from the admission controller and filtered by project.
    """
    if runtime is None or not project_id:
        return []
    sessions = list(
        _project_conversation_state(
            project_id, runtime, ignore_heartbeats=False
        )[1]
    )
    controller = getattr(runtime, "_admission_controller", None)
    active = getattr(controller, "active_heartbeat_sessions", None)
    if not callable(active):
        return sessions
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    for session_id in list(active() or ()):
        if session_id in sessions:
            continue
        try:
            meta = lc.raw_metadata(session_id)
        except Exception:  # noqa: BLE001
            continue
        if str(meta.get("project_id") or "") == project_id:
            sessions.append(session_id)
    return sessions


def _project_stop_snapshot(
    project_id: str, runtime: Any
) -> list[tuple[str, str, int | None]]:
    """Capture (session, channel, generation) before the project is hidden."""
    if runtime is None or not project_id:
        return []
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    coordinator = getattr(runtime, "_session_coordinator", None)
    snapshot: list[tuple[str, str, int | None]] = []
    for session_id in _project_running_sessions(project_id, runtime):
        try:
            meta = lc.raw_metadata(session_id)
        except Exception:  # noqa: BLE001
            meta = {}
        channel_id = str(meta.get("channel_id") or "")
        generation: int | None = None
        probe = getattr(coordinator, "snapshot_session", None)
        if callable(probe):
            try:
                generation = getattr(probe(session_id), "generation", None)
            except Exception:  # noqa: BLE001
                generation = None
        snapshot.append((session_id, channel_id, generation))
    return snapshot


# Project removal starts a best-effort stop after the project is hidden.  It is
# not a durable operation: a restart simply forgets these sessions, which are
# already invisible and will be stopped on their next lifecycle action.
_PROJECT_STOP_TASKS: set[asyncio.Task] = set()
_PROJECT_STOP_MAX_ATTEMPTS = 2
_PROJECT_STOP_BACKOFF_SECONDS = (5.0, 30.0)


def _schedule_project_stop(
    runtime: Any,
    snapshot: list[tuple[str, str, int | None]],
    project_id: str,
) -> None:
    if runtime is None or not project_id:
        return
    try:
        task = asyncio.create_task(
            _stop_project_sessions(runtime, snapshot, project_id)
        )
    except RuntimeError:
        logger.debug("[ProjectAdapter] no running loop for project stop task")
        return
    _PROJECT_STOP_TASKS.add(task)
    task.add_done_callback(_PROJECT_STOP_TASKS.discard)


async def _stop_project_sessions(
    runtime: Any,
    snapshot: list[tuple[str, str, int | None]],
    project_id: str,
) -> None:
    """Stop removed-project sessions with a fixed, small retry budget."""
    # Best-effort second snapshot: a turn admitted just after the pre-hide
    # snapshot would otherwise never be stopped.  Existing entries keep the
    # generation captured before hiding, so a Session reopened after a project
    # restore is never stopped by the stale removal intent.
    merged = {sid: (sid, channel, generation) for sid, channel, generation in snapshot}
    try:
        project = await asyncio.to_thread(
            project_store.get_project_by_id, project_id, cache_bust=True
        )
    except Exception:  # noqa: BLE001
        project = None
    if project is None or project.hidden:
        try:
            refreshed = await asyncio.to_thread(
                _project_stop_snapshot, project_id, runtime
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "[ProjectAdapter] project stop rescan failed: project_id=%s",
                project_id,
                exc_info=True,
            )
            refreshed = []
        for sid, channel, generation in refreshed:
            # Never overwrite a pre-hide generation: a newer one belongs to a
            # runtime created after the project was restored.
            merged.setdefault(sid, (sid, channel, generation))
    else:
        logger.debug(
            "[ProjectAdapter] project restored before cleanup; not expanding "
            "stop set: project_id=%s",
            project_id,
        )
    snapshot = list(merged.values())

    semaphore = asyncio.Semaphore(4)

    async def _one(
        session_id: str, channel_id: str, generation: int | None
    ) -> None:
        async with semaphore:
            for attempt in range(1, _PROJECT_STOP_MAX_ATTEMPTS + 1):
                try:
                    await runtime.stop_session_for_lifecycle(
                        channel_id=channel_id,
                        session_id=session_id,
                        generation=generation,
                        # The project is hidden, not permanently deleted: stop
                        # the Team Runner instead of deferring it to a delete.
                        stop_runner=True,
                    )
                    return
                except Exception:  # noqa: BLE001
                    if attempt >= _PROJECT_STOP_MAX_ATTEMPTS:
                        logger.warning(
                            "[ProjectAdapter] giving up on session stop after "
                            "project removal: session_id=%s attempts=%d",
                            session_id,
                            attempt,
                            exc_info=True,
                        )
                        return
                    await asyncio.sleep(
                        _PROJECT_STOP_BACKOFF_SECONDS[attempt - 1]
                    )

    await asyncio.gather(
        *(_one(sid, channel, gen) for sid, channel, gen in snapshot)
    )


def _remove_project(
    params: dict[str, Any],
    runtime: Any = None,
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Hide a project, reporting how many active conversations it takes with it.

    Running conversations no longer block removal: the project is hidden
    immediately and its live sessions are stopped in the background.
    """
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    if is_default_project_id(project_id):
        return None, "default project cannot be removed", "FORBIDDEN"
    project = project_store.get_project_by_id(project_id, cache_bust=True)
    if project is None:
        return None, "project not found", "NOT_FOUND"
    if project.hidden:
        return {"project_id": project_id, "hidden": True, "affected_sessions": 0}, None, None

    affected, _busy = _project_conversation_state(project_id, runtime)

    hidden = project_store.hide_project(project_id)
    if hidden is None:
        return {"project_id": project_id, "hidden": True, "affected_sessions": 0}, None, None
    project_store.reindex_project_pin_orders()
    return {
        "project_id": project_id,
        "hidden": True,
        "affected_sessions": affected,
    }, None, None


def _restore_project(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Restore a hidden project, reporting how many conversations come back."""
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    if is_default_project_id(project_id):
        return None, "default project cannot be restored", "FORBIDDEN"
    project = project_store.get_project_by_id(project_id, cache_bust=True)
    if project is None:
        return None, "project not found", "NOT_FOUND"
    if not project.hidden:
        return None, "project is not hidden", "CONFLICT"

    affected = _count_project_conversations(project_id)
    try:
        restored = project_store.restore_project(project_id)
    except project_store.ProjectDirConflict:
        # 同目录已有同名可见项目,恢复后会与它无法区分。与撤销归档的连带恢复
        # (session_archive._restore_hidden_project)保持同一错误码,前端用同一套
        # i18n 文案提示"先重命名占用方再重试"。
        return (
            None,
            "a project with this name exists in this directory; rename it before restoring",
            "PROJECT_NAME_CONFLICT",
        )
    if restored is None:
        return None, "project is not hidden", "CONFLICT"
    return {
        "project_id": restored.project_id,
        "restored": True,
        "work_mode": restored.work_mode or DEFAULT_WEB_WORK_MODE,
        "affected_sessions": affected,
    }, None, None


def _git_status_payload(project: Any, repo_status: Any) -> dict[str, Any]:
    """Build the stable Web Git-status payload in the AgentServer."""
    return {
        "project_id": project.project_id,
        "project_name": project.name,
        "project_dir": project.project_dir,
        "work_mode": project.work_mode,
        "repo": {
            "is_git": repo_status.is_git,
            "repo_root": repo_status.repo_root,
            "branch": repo_status.branch,
            "head": repo_status.head,
            "detached": repo_status.detached,
            "transient": repo_status.transient,
            "upstream": repo_status.upstream,
        },
        "working_tree": {
            "is_dirty": repo_status.is_dirty,
            "staged": repo_status.staged,
            "unstaged": repo_status.unstaged,
            "untracked": repo_status.untracked,
            "conflicted": repo_status.conflicted,
        },
        "branches": {
            "current": repo_status.branch,
            "locals": list(repo_status.local_branches),
            "remotes": list(repo_status.remote_branches),
        },
        "generated_at": time.time(),
    }


def _git_error_payload(error: Any) -> dict[str, Any]:
    """Encode Git errors without coupling the adapter to the Web channel."""
    git_error = getattr(error, "git_error", error)
    if hasattr(git_error, "to_dict") and hasattr(git_error, "code"):
        detail = git_error.to_dict()
        return {
            "error": str(getattr(git_error, "message", error)),
            "code": str(git_error.code),
            "detail": detail,
        }
    return {"error": f"handler error: {error}", "code": "INTERNAL_ERROR"}


def _run_git_status(
    params: dict[str, Any], *, probe: bool
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Run status/probe against the current AgentServer's project directory."""
    from jiuwenswarm.server.runtime.session.project_git import (
        get_project_git_service,
        resolve_git_project,
    )

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=probe)
    if project is None:
        if not probe and code == "NOT_FOUND":
            code = "PROJECT_NOT_FOUND"
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    try:
        status = (
            get_project_git_service().probe(project)
            if probe
            else get_project_git_service().status(project)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.%s failed: %s", "probe" if probe else "status", exc)
        return None, _git_error_payload(exc)
    if status.error is not None:
        return None, _git_error_payload(status.error)
    return _git_status_payload(project, status), None


def _run_git_init(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Initialize Git in a code project owned by this AgentServer."""
    from jiuwenswarm.server.runtime.session.project_git import (
        get_project_git_service,
        resolve_git_project,
    )

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=True)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    initial_branch = str(params.get("initial_branch") or "main").strip() or "main"
    try:
        status = get_project_git_service().init(project, initial_branch=initial_branch)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.init failed: %s", exc)
        return None, _git_error_payload(exc)
    if status.error is not None:
        return None, _git_error_payload(status.error)
    return _git_status_payload(project, status), None


def _run_git_branch_operation(
    params: dict[str, Any], *, create: bool
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Switch or create a branch in this AgentServer-owned worktree."""
    from jiuwenswarm.server.runtime.session.project_git import (
        get_project_git_service,
        resolve_git_project,
    )

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=True)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    branch = str(params.get("branch") or "").strip()
    if not branch:
        return None, {"error": "branch is required", "code": "BAD_REQUEST"}

    if create:
        checkout = bool(params.get("checkout") if "checkout" in params else True)
        raw_start_point = params.get("start_point")
        start_point = str(raw_start_point).strip() or None if raw_start_point is not None else None
        try:
            result = get_project_git_service().create_branch(
                project, branch, checkout=checkout, start_point=start_point
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ProjectAdapter] project.git.create_branch failed: %s", exc)
            return None, _git_error_payload(exc)
        if not result.success:
            return None, _git_error_payload(result.error)
        return {
            "created": True,
            "checked_out": checkout,
            "branch": branch,
            "status": _git_status_payload(project, result.repo_status),
        }, None

    require_clean = bool(params.get("require_clean") or False)
    try:
        result = get_project_git_service().switch_branch(
            project, branch, require_clean=require_clean
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.switch_branch failed: %s", exc)
        return None, _git_error_payload(exc)
    if not result.success:
        return None, _git_error_payload(result.error)
    return {
        "switched": True,
        "previous_branch": result.previous_branch,
        "current_branch": result.repo_status.branch,
        "status": _git_status_payload(project, result.repo_status),
    }, None


def _strict_bool_param(
    params: dict[str, Any], key: str, *, default: bool
) -> tuple[bool, str | None]:
    """Accept only JSON booleans for Git's high-impact flags."""
    if key not in params:
        return default, None
    value = params[key]
    if isinstance(value, bool):
        return value, None
    return default, (
        f"{key} must be a JSON boolean (true/false), "
        f"got {type(value).__name__}: {value!r}"
    )


def _run_git_commit(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate and commit only through the target AgentServer's Git service."""
    from jiuwenswarm.server.runtime.session.project_git import (
        get_project_git_service,
        resolve_git_project,
    )

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=True)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    message = params.get("message")
    if message is None:
        return None, {"error": "message is required", "code": "BAD_REQUEST"}
    if not isinstance(message, str):
        return None, {
            "error": f"message must be a string, got {type(message).__name__}: {message!r}",
            "code": "BAD_REQUEST",
        }
    if not message.strip():
        return None, {"error": "message must not be empty", "code": "BAD_REQUEST"}
    raw_paths = params.get("paths")
    paths: list[str] | None = None
    if raw_paths is not None:
        if not isinstance(raw_paths, list):
            return None, {"error": "paths must be an array of strings", "code": "BAD_REQUEST"}
        paths = []
        for index, path in enumerate(raw_paths):
            if not isinstance(path, str):
                return None, {
                    "error": f"paths[{index}] must be a string, got {type(path).__name__}: {path!r}",
                    "code": "BAD_REQUEST",
                }
            if not path.strip():
                return None, {
                    "error": f"paths[{index}] must not be empty or whitespace",
                    "code": "BAD_REQUEST",
                }
            paths.append(path)
        if not paths:
            return None, {"error": "paths is empty", "code": "BAD_REQUEST"}
    amend, bool_error = _strict_bool_param(params, "amend", default=False)
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    stage_all, bool_error = _strict_bool_param(
        params, "stage_all", default=(raw_paths is None and not amend)
    )
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    if stage_all and paths:
        return None, {"error": "stage_all and paths are mutually exclusive", "code": "BAD_REQUEST"}
    no_verify, bool_error = _strict_bool_param(params, "no_verify", default=False)
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    try:
        result = get_project_git_service().commit(
            project,
            message,
            stage_all=stage_all,
            paths=paths,
            amend=amend,
            no_verify=no_verify,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.commit failed: %s", exc)
        return None, _git_error_payload(exc)
    if not result.success:
        return None, _git_error_payload(result.error)
    return {
        "committed": True,
        "commit_hash": result.commit_hash,
        "amended": amend,
        "status": _git_status_payload(project, result.repo_status),
    }, None


def _run_git_push(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate and push only through the target AgentServer's Git service."""
    from jiuwenswarm.server.runtime.session.project_git import (
        get_project_git_service,
        resolve_git_project,
    )

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=True)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    remote = str(params.get("remote") or "origin").strip() or "origin"
    raw_branch = params.get("branch")
    if raw_branch is not None and not isinstance(raw_branch, str):
        return None, {
            "error": f"branch must be a string, got {type(raw_branch).__name__}: {raw_branch!r}",
            "code": "BAD_REQUEST",
        }
    branch = raw_branch.strip() or None if raw_branch is not None else None
    set_upstream, bool_error = _strict_bool_param(params, "set_upstream", default=False)
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    force, bool_error = _strict_bool_param(params, "force", default=False)
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    delete, bool_error = _strict_bool_param(params, "delete", default=False)
    if bool_error:
        return None, {"error": bool_error, "code": "BAD_REQUEST"}
    if delete and (set_upstream or force):
        return None, {
            "error": "delete is mutually exclusive with set_upstream and force",
            "code": "BAD_REQUEST",
        }
    try:
        result = get_project_git_service().push(
            project,
            remote=remote,
            branch=branch,
            set_upstream=set_upstream,
            force=force,
            delete=delete,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.push failed: %s", exc)
        return None, _git_error_payload(exc)
    if not result.success:
        return None, _git_error_payload(result.error)
    return {
        "pushed": True,
        "remote": result.pushed_remote or remote,
        "branch": branch or result.repo_status.branch,
        "deleted": delete,
        "upstream_set": set_upstream,
        "status": _git_status_payload(project, result.repo_status),
    }, None


def _run_git_diff_status(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Read diff state and session history from this AgentServer's user data."""
    from jiuwenswarm.server.runtime.session.git_diff_status import get_diff_status_service
    from jiuwenswarm.server.runtime.session.project_git import resolve_git_project

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id)
    if project is None:
        if code == "NOT_FOUND":
            code = "PROJECT_NOT_FOUND"
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    raw_session_id = params.get("session_id")
    session_id = str(raw_session_id).strip() or None if raw_session_id is not None else None
    include_hunks = bool(params.get("include_hunks") or False)
    include_files = bool(params.get("include_files") or False) or include_hunks
    hunk_paths: list[str] | None = None
    raw_hunk_paths = params.get("hunk_paths")
    if isinstance(raw_hunk_paths, list):
        hunk_paths = [str(p) for p in raw_hunk_paths if isinstance(p, str) and p.strip()]
        if not hunk_paths:
            hunk_paths = None
    try:
        status = get_diff_status_service().get_project_diff_status(
            project=project,
            session_id=session_id,
            include_files=include_files,
            include_hunks=include_hunks,
            hunk_paths=hunk_paths,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.diff_status failed: %s", exc)
        return None, _git_error_payload(exc)
    return status.to_dict(include_hunks=include_hunks), None


def _validate_diff_session_binding(
    project_id: str, session_id: str
) -> tuple[str | None, str | None]:
    """Confirm that session history belongs to the requested user project."""
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    try:
        metadata = get_session_metadata(
            session_id, cache_bust=True, enable_writeback=False
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] failed to read session metadata: %s", exc)
        return f"failed to read session metadata: {exc}", "INTERNAL_ERROR"
    if not metadata:
        return f"session not found: {session_id}", "SESSION_NOT_FOUND"
    session_project_id = str(metadata.get("project_id") or "").strip()
    if not session_project_id:
        return "session has no project_id binding; cannot verify project ownership", "SESSION_NOT_BOUND"
    if session_project_id != project_id:
        return (
            f"session_id does not belong to project_id: expected {project_id}, "
            f"got {session_project_id}",
            "PROJECT_SESSION_MISMATCH",
        )
    return None, None


def _resolve_diff_project(
    params: dict[str, Any]
) -> tuple[Any | None, str | None, str | None]:
    from jiuwenswarm.server.runtime.session.project_git import resolve_git_project

    return resolve_git_project(str(params.get("project_id") or "").strip())


def _run_turn_diff_list(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    from jiuwenswarm.server.runtime.session.git_diff_status import get_diff_status_service

    project, error, code = _resolve_diff_project(params)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    session_id = str(params.get("session_id") or "").strip()
    if not session_id:
        return None, {"error": "session_id is required", "code": "BAD_REQUEST"}
    binding_error, binding_code = _validate_diff_session_binding(project.project_id, session_id)
    if binding_error:
        return None, {"error": binding_error, "code": binding_code}
    try:
        limit = int(params.get("limit", 50))
    except (ValueError, TypeError):
        limit = 50
    try:
        cursor = int(params.get("cursor", 0))
    except (ValueError, TypeError):
        cursor = 0
    try:
        payload = get_diff_status_service().get_turn_diff_list(
            project=project,
            session_id=session_id,
            limit=50 if limit < 0 else limit,
            cursor=0 if cursor < 0 else cursor,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.turn_diff_list failed: %s", exc)
        return None, _git_error_payload(exc)
    return payload, None


def _permissive_bool(params: dict[str, Any], key: str, default: bool) -> bool:
    value = params.get(key, default)
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _run_turn_diff(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    from jiuwenswarm.server.runtime.session.git_diff_status import get_diff_status_service
    from jiuwenswarm.server.utils.diff_service import DiffHistoryExpiredError

    project, error, code = _resolve_diff_project(params)
    if project is None:
        return None, {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    session_id = str(params.get("session_id") or "").strip()
    if not session_id:
        return None, {"error": "session_id is required", "code": "BAD_REQUEST"}
    change_set_id = str(params.get("change_set_id") or "").strip() or None
    turn_index: int | None = None
    if change_set_id is None:
        try:
            turn_index = int(params.get("turn_index"))
        except (ValueError, TypeError):
            return None, {
                "error": "either change_set_id or turn_index (integer) is required",
                "code": "BAD_REQUEST",
            }
    include_hunks = _permissive_bool(params, "include_hunks", True)
    include_files = _permissive_bool(params, "include_files", True) or include_hunks
    binding_error, binding_code = _validate_diff_session_binding(project.project_id, session_id)
    if binding_error:
        return None, {"error": binding_error, "code": binding_code}
    try:
        payload = get_diff_status_service().get_turn_diff_detail(
            project=project,
            session_id=session_id,
            turn_index=turn_index,
            change_set_id=change_set_id,
            include_files=include_files,
            include_hunks=include_hunks,
        )
    except DiffHistoryExpiredError as exc:
        return None, {"error": str(exc) or "diff history expired", "code": "DIFF_HISTORY_EXPIRED"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] project.git.turn_diff failed: %s", exc)
        return None, _git_error_payload(exc)
    if payload is None:
        identifier = change_set_id or f"turn_index={turn_index}"
        return None, {
            "error": f"turn diff not found for {identifier}",
            "code": "CHANGE_SET_NOT_FOUND" if change_set_id else "TURN_DIFF_NOT_FOUND",
        }
    return payload, None


def _resolve_turn_operation(
    params: dict[str, Any]
) -> tuple[Any | None, str, dict[str, Any] | None]:
    """Validate the project/session pair in this AgentServer's data directory."""
    from jiuwenswarm.server.runtime.session.project_git import resolve_git_project

    project_id = str(params.get("project_id") or "").strip()
    project, error, code = resolve_git_project(project_id, cache_bust=True)
    if project is None:
        return None, "", {"error": error or "project not found", "code": code or "BAD_REQUEST"}
    session_id = str(params.get("session_id") or "").strip()
    if not session_id:
        return None, "", {"error": "session_id is required", "code": "BAD_REQUEST"}
    binding_error, binding_code = _validate_diff_session_binding(project_id, session_id)
    if binding_error:
        return None, "", {"error": binding_error, "code": binding_code}
    return project, session_id, None


def _run_discard_turn_changes(
    params: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Restore the last modified turn and update its diff history in AgentServer."""
    from jiuwenswarm.agents.harness.common.session_ops_service import (
        get_last_modified_turn_info,
        restore_session_files,
        turn_mutation_lock,
    )
    from jiuwenswarm.server.runtime.session.git_diff_status import (
        get_session_extra_history_roots,
    )
    from jiuwenswarm.server.utils.diff_service import (
        DiffHistoryExpiredError,
        get_diff_service,
    )

    project, session_id, failure = _resolve_turn_operation(params)
    if failure is not None:
        return {}, failure
    # 状态校验与 restore/mark/truncate 必须按 session 串行:并发 discard 会
    # 双双通过 status 检查返回成功(违反 NOTHING_TO_DISCARD 契约),还会与
    # 并发 redo 交叉互踩。
    with turn_mutation_lock(session_id):
        roots = get_session_extra_history_roots(session_id)
        try:
            last_turn = get_last_modified_turn_info(
                session_id=session_id,
                project_dir=project.project_dir,
                extra_history_roots=roots,
            )
        except Exception as exc:  # noqa: BLE001
            # 定位失败(如持久化数据畸形)是错误态:映射为 INTERNAL_ERROR,
            # 不能降级成 turn_index=0 的 NO_TURN_TO_DISCARD"没有可撤销修改"
            # 空态误导用户。
            logger.warning("[ProjectAdapter] discard_turn_changes failed to locate target: %s", exc)
            return {}, {"error": f"failed to locate last modified turn: {exc}", "code": "INTERNAL_ERROR"}
        turn_index = last_turn["turn_index"]
        cut_timestamp = last_turn["timestamp"]
        if turn_index <= 0:
            return {}, {"error": "no turn to discard: session has no modified turns", "code": "NO_TURN_TO_DISCARD"}
        if cut_timestamp <= 0:
            # A restore without its cutoff cannot be made redoable: file_ops would
            # remain visible and the turn status would remain completed.  Refuse
            # before touching the workspace instead of returning a false success.
            return {}, {
                "error": f"diff history for last modified turn (index={turn_index}) has no usable timestamp",
                "code": "DIFF_HISTORY_EXPIRED",
            }
        service = get_diff_service()
        try:
            target = service.get_turn_diff(
                session_id, turn_index=turn_index, project_dir=project.project_dir,
                extra_history_roots=roots,
            )
        except DiffHistoryExpiredError as exc:
            return {}, {
                "error": str(exc) or f"diff history for last modified turn (index={turn_index}) expired",
                "code": "DIFF_HISTORY_EXPIRED",
            }
        # Compare inside the mutation lock, before any workspace/history write.
        expected_id = params.get("change_set_id")
        target_changed = (
            expected_id is not None
            and (
                not isinstance(expected_id, str)
                or not expected_id
                or expected_id != (target or {}).get("change_set_id")
            )
        )
        if target_changed:
            return {}, {
                "error": "the requested change set is no longer the last modified turn; refresh history",
                "code": "TURN_TARGET_CHANGED",
            }
        status = str((target or {}).get("status") or "")
        if status == "discarded":
            return {}, {
                "error": f"last modified turn (index={turn_index}) is already discarded; nothing to discard",
                "code": "NOTHING_TO_DISCARD",
            }
        try:
            restored = restore_session_files(
                session_id=session_id,
                turn_index=turn_index,
                project_dir=project.project_dir,
                extra_history_roots=roots,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ProjectAdapter] discard_turn_changes restore failed: %s", exc)
            return {}, {"error": f"failed to restore session files: {exc}", "code": "INTERNAL_ERROR"}
        errors = restored.get("errors", []) or []
        change_set_id: str | None = None
        truncated = False
        if not errors:
            change_set_id = service.mark_turn_discarded(
                session_id, turn_index, project_dir=project.project_dir,
                extra_history_roots=roots, target=target,
            )
            service.truncate_file_ops_by_timestamp(
                session_id, cut_timestamp, soft=True, discarded=True,
                project_dir=project.project_dir, extra_history_roots=roots,
            )
            truncated = True
        partial = bool(errors)
        return {
            "session_id": session_id,
            "turn_index": turn_index,
            "change_set_id": change_set_id,
            "restored_files": restored.get("restored_files", []),
            "deleted_files": restored.get("deleted_files", []),
            "errors": errors,
            "file_ops_truncated": truncated,
            "global_file_ops_truncated": False,
            "partial": partial,
        }, (
            {
                "error": f"partial failure: {len(errors)} file(s) failed to restore; file_ops not truncated, retryable",
                "code": "PARTIAL_RESTORE_FAILED",
                "result": "partial",
            }
            if partial else None
        )


def _run_redo_turn_changes(
    params: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Reapply the last modified discarded turn in this AgentServer's worktree."""
    from jiuwenswarm.agents.harness.common.session_ops_service import (
        get_last_modified_turn_info,
        redo_session_files,
        turn_mutation_lock,
    )
    from jiuwenswarm.server.runtime.session.git_diff_status import (
        get_session_extra_history_roots,
    )
    from jiuwenswarm.server.utils.diff_service import (
        DiffHistoryExpiredError,
        get_diff_service,
    )

    project, session_id, failure = _resolve_turn_operation(params)
    if failure is not None:
        return {}, failure
    # 与 discard 同一把 per-session 锁:并发 redo 会双双通过 discarded 检查,
    # 后者读不到已被前者 unmark 的 discarded_out 条目而误报
    # REDO_HISTORY_MISSING;redo 与 discard 交叉亦然。
    with turn_mutation_lock(session_id):
        roots = get_session_extra_history_roots(session_id)
        try:
            turn_index = get_last_modified_turn_info(
                session_id=session_id,
                project_dir=project.project_dir,
                extra_history_roots=roots,
            )["turn_index"]
        except Exception as exc:  # noqa: BLE001
            # 与 discard 同口径:定位失败映射为 INTERNAL_ERROR,而非
            # NO_TURN_TO_REDO 的"没有可重新应用的修改"空态。
            logger.warning("[ProjectAdapter] redo_turn_changes failed to locate target: %s", exc)
            return {}, {"error": f"failed to locate last modified turn: {exc}", "code": "INTERNAL_ERROR"}
        if turn_index <= 0:
            return {}, {"error": "no turn to redo: session has no modified turns", "code": "NO_TURN_TO_REDO"}
        service = get_diff_service()
        try:
            target = service.get_turn_diff(
                session_id, turn_index=turn_index, project_dir=project.project_dir,
                extra_history_roots=roots,
            )
        except DiffHistoryExpiredError as exc:
            return {}, {
                "error": str(exc) or f"diff history for last modified turn (index={turn_index}) expired",
                "code": "DIFF_HISTORY_EXPIRED",
            }
        # Compare inside the mutation lock, before any workspace/history write.
        expected_id = params.get("change_set_id")
        target_changed = (
            expected_id is not None
            and (
                not isinstance(expected_id, str)
                or not expected_id
                or expected_id != (target or {}).get("change_set_id")
            )
        )
        if target_changed:
            return {}, {
                "error": "the requested change set is no longer the last modified turn; refresh history",
                "code": "TURN_TARGET_CHANGED",
            }
        status = str((target or {}).get("status") or "")
        if status != "discarded":
            return {}, {
                "error": (
                    f"last turn (index={turn_index}) is not discarded "
                    f"(status={status or 'unknown'}); nothing to redo"
                ),
                "code": "NOTHING_TO_REDO",
            }
        try:
            redone = redo_session_files(
                session_id=session_id,
                turn_index=turn_index,
                project_dir=project.project_dir,
                extra_history_roots=roots,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ProjectAdapter] redo_turn_changes failed: %s", exc)
            return {}, {"error": f"failed to redo session files: {exc}", "code": "INTERNAL_ERROR"}
        errors = redone.get("errors", []) or []
        redone_files = redone.get("redone_files", []) or []
        deleted_files = redone.get("deleted_files", []) or []
        base = {
            "session_id": session_id,
            "turn_index": turn_index,
            "redone_files": redone_files,
            "deleted_files": deleted_files,
            "errors": errors,
        }
        if not errors and not redone_files and not deleted_files:
            return base, {
                "error": (
                    "no redoable files found: file_ops for this discarded turn is "
                    "missing or has no discarded_out entries; discarded status preserved"
                ),
                "code": "REDO_HISTORY_MISSING",
            }
        change_set_id = None
        if not errors:
            change_set_id = service.unmark_turn_discarded(
                session_id, turn_index, project_dir=project.project_dir,
                extra_history_roots=roots, target=target,
            )
        partial = bool(errors)
        return {
            **base,
            "change_set_id": change_set_id,
            "partial": partial,
        }, (
            {
                "error": (
                    f"partial failure: {len(errors)} file(s) failed to redo; "
                    "discarded status not cleared, retryable"
                ),
                "code": "PARTIAL_REDO_FAILED",
                "result": "partial",
            }
            if partial else None
        )


def _ok_response(request: AgentRequest, payload: Any) -> AgentResponse:
    """构造成功 AgentResponse（请求元数据透传）。"""
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload=payload,
        metadata=request.metadata,
    )


def _request_params(request: AgentRequest) -> dict[str, Any]:
    """返回请求 params（非 dict 视为空）。"""
    return request.params if isinstance(request.params, dict) else {}


async def _run_threaded(
    request: AgentRequest,
    label: str,
    fn: Any,
    *args: Any,
    result_mode: str = "triple",
    **fn_kwargs: Any,
) -> AgentResponse:
    """在事件循环外执行 project 域同步函数，并把结果映射为 AgentResponse。

    ``result_mode`` 对应本域三类返回契约：
    - ``triple``: ``(payload, error, code)``（project 管理域）；error 非空 → 失败响应；
    - ``dual_replace``: ``(payload, error_payload)``（Git 域）；失败时 payload 直接
      采用 error_payload（结构化错误明细）；
    - ``dual_merge``: ``(payload, error_payload)``（discard/redo）；失败时在 payload
      上合并 error 字段（保留部分成功信息）；
    - ``plain``: 直接返回 payload（无错误语义，如 pinned_sessions）。
    统一异常映射：函数抛错 → ``INTERNAL_ERROR``。
    """
    try:
        result = await asyncio.to_thread(fn, *args, **fn_kwargs)
    except LifecycleError as exc:
        return build_error_response(
            request, str(exc), code=exc.code, extra=exc.details
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProjectAdapter] %s failed: %s", label, exc)
        return build_error_response(request, str(exc), code="INTERNAL_ERROR")

    if result_mode == "triple":
        payload, error, code = result
        if error is not None:
            return build_error_response(request, error, code=code or "INTERNAL_ERROR")
        return _ok_response(request, payload)
    if result_mode == "dual_replace":
        payload, error_payload = result
        if error_payload is not None:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=error_payload,
                metadata=request.metadata,
            )
        return _ok_response(request, payload)
    if result_mode == "dual_merge":
        payload, error_payload = result
        if error_payload is not None:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    **payload,
                    **{key: value for key, value in error_payload.items() if key != "result"},
                },
                metadata=request.metadata,
            )
        return _ok_response(request, payload)
    return _ok_response(request, result)


class ProjectAdapter(GatewayAdapter):
    """Project-domain adapter: project/git CRUD, diff status, session queries."""

    def __init__(self, runtime_probe: Callable[[], Any] | None = None) -> None:
        # project.remove 的 busy 扫描要读 AgentRuntime 的会话执行状态。
        # 传探针而非实例:agent_manager 重建后 _execution_runtime 会换新实例,
        # 每次移除时探针总能取到当前 runtime。
        self._runtime_probe = runtime_probe

    methods: frozenset[str] = frozenset(
        {
            ReqMethod.PROJECT_INFO.value,
            ReqMethod.PROJECT_PINNED_SESSIONS.value,
            ReqMethod.PROJECT_GET_SESSIONS.value,
            ReqMethod.PROJECT_GET_CRON_SESSIONS.value,
            ReqMethod.PROJECT_CRON_RESOLVE_BINDING.value,
            ReqMethod.PROJECT_LIFECYCLE.value,
            ReqMethod.PROJECT_LIST.value,
            ReqMethod.PROJECT_CREATE.value,
            ReqMethod.PROJECT_RENAME.value,
            ReqMethod.PROJECT_PIN.value,
            ReqMethod.PROJECT_REMOVE.value,
            ReqMethod.PROJECT_RESTORE.value,
            ReqMethod.PROJECT_GIT_STATUS.value,
            ReqMethod.PROJECT_GIT_PROBE.value,
            ReqMethod.PROJECT_GIT_INIT.value,
            ReqMethod.PROJECT_GIT_SWITCH_BRANCH.value,
            ReqMethod.PROJECT_GIT_CREATE_BRANCH.value,
            ReqMethod.PROJECT_GIT_COMMIT.value,
            ReqMethod.PROJECT_GIT_PUSH.value,
            ReqMethod.PROJECT_GIT_DIFF_STATUS.value,
            ReqMethod.PROJECT_GIT_TURN_DIFF_LIST.value,
            ReqMethod.PROJECT_GIT_TURN_DIFF.value,
            ReqMethod.PROJECT_GIT_DISCARD_TURN_CHANGES.value,
            ReqMethod.PROJECT_GIT_REDO_TURN_CHANGES.value,
        }
    )

    async def handle(self, request: AgentRequest) -> AgentResponse:
        method = request.req_method
        params = _request_params(request)
        if method not in {ReqMethod.PROJECT_LIST, ReqMethod.PROJECT_INFO, ReqMethod.PROJECT_PINNED_SESSIONS,
                          ReqMethod.PROJECT_GET_SESSIONS, ReqMethod.PROJECT_GET_CRON_SESSIONS,
                          ReqMethod.PROJECT_LIFECYCLE}:
            from jiuwenswarm.server.runtime.session.lifecycle import guard
            try:
                guard(project_id=str(params.get("project_id") or ""))
            except LifecycleError as exc:
                return build_error_response(request, str(exc), code=exc.code)

        if method == ReqMethod.PROJECT_GIT_DISCARD_TURN_CHANGES:
            return await _run_threaded(
                request, "project.git.discard_turn_changes",
                _run_discard_turn_changes, params, result_mode="dual_merge",
            )
        if method == ReqMethod.PROJECT_GIT_REDO_TURN_CHANGES:
            return await _run_threaded(
                request, "project.git.redo_turn_changes",
                _run_redo_turn_changes, params, result_mode="dual_merge",
            )
        if method == ReqMethod.PROJECT_GIT_TURN_DIFF_LIST:
            return await _run_threaded(
                request, "project.git.turn_diff_list",
                _run_turn_diff_list, params, result_mode="dual_replace",
            )
        if method == ReqMethod.PROJECT_GIT_TURN_DIFF:
            return await _run_threaded(
                request, "project.git.turn_diff",
                _run_turn_diff, params, result_mode="dual_replace",
            )
        if method == ReqMethod.PROJECT_GIT_DIFF_STATUS:
            return await _run_threaded(
                request, "project.git.diff_status",
                _run_git_diff_status, params, result_mode="dual_replace",
            )
        if method in {ReqMethod.PROJECT_GIT_COMMIT, ReqMethod.PROJECT_GIT_PUSH}:
            fn = _run_git_commit if method == ReqMethod.PROJECT_GIT_COMMIT else _run_git_push
            return await _run_threaded(
                request, method.value, fn, params, result_mode="dual_replace",
            )
        if method in {ReqMethod.PROJECT_GIT_SWITCH_BRANCH, ReqMethod.PROJECT_GIT_CREATE_BRANCH}:
            create = method == ReqMethod.PROJECT_GIT_CREATE_BRANCH
            return await _run_threaded(
                request, method.value, _run_git_branch_operation, params,
                result_mode="dual_replace", create=create,
            )
        if method == ReqMethod.PROJECT_GIT_INIT:
            return await _run_threaded(
                request, "project.git.init",
                _run_git_init, params, result_mode="dual_replace",
            )
        if method in {ReqMethod.PROJECT_GIT_STATUS, ReqMethod.PROJECT_GIT_PROBE}:
            probe = method == ReqMethod.PROJECT_GIT_PROBE
            return await _run_threaded(
                request, method.value, _run_git_status, params,
                result_mode="dual_replace", probe=probe,
            )
        if method == ReqMethod.PROJECT_LIST:
            return await _run_threaded(request, "project.list", _load_project_list, params)
        if method == ReqMethod.PROJECT_RENAME:
            return await _run_threaded(request, "project.rename", _rename_project, params)
        if method == ReqMethod.PROJECT_PIN:
            return await _run_threaded(request, "project.pin", _pin_project, params)
        if method == ReqMethod.PROJECT_CREATE:
            return await _run_threaded(
                request, "project.create", _create_project, params, request.channel_id,
            )
        if method == ReqMethod.PROJECT_REMOVE:
            runtime = self._runtime_probe() if self._runtime_probe is not None else None
            project_id = str(params.get("project_id") or "").strip()
            # Snapshot before hiding: the removal response must not wait for
            # these sessions, and new work must not join the stop set.  The
            # scan reads every session's metadata, so it must leave the event
            # loop; a failed scan degrades to the post-hide rescan instead of
            # blocking a removal the user already asked for.
            try:
                stop_snapshot = await asyncio.to_thread(
                    _project_stop_snapshot, project_id, runtime
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[ProjectAdapter] project stop snapshot failed; removal "
                    "proceeds: project_id=%s",
                    project_id,
                    exc_info=True,
                )
                stop_snapshot = []
            response = await _run_threaded(
                request, "project.remove", _remove_project, params,
                runtime=runtime,
            )
            if response.ok:
                _schedule_project_stop(runtime, stop_snapshot, project_id)
                if isinstance(response.payload, dict):
                    # The Gateway owns the client-visible busy cache; hand it
                    # the sessions this removal stops so it can clear them.
                    response.payload["stopped_sessions"] = [
                        session_id for session_id, _channel, _generation in stop_snapshot
                    ]
            return response
        if method == ReqMethod.PROJECT_RESTORE:
            return await _run_threaded(request, "project.restore", _restore_project, params)
        if method == ReqMethod.PROJECT_PINNED_SESSIONS:
            return await _run_threaded(
                request, "project.pinned_sessions", _load_pinned_sessions,
                result_mode="plain",
            )
        if method == ReqMethod.PROJECT_GET_SESSIONS:
            return await _run_threaded(
                request, "project.get_sessions", _load_project_sessions,
                params, request.user_id,
            )
        if method == ReqMethod.PROJECT_GET_CRON_SESSIONS:
            return await _run_threaded(
                request, "project.get_cron_sessions", _load_project_cron_sessions,
                params, request.user_id,
            )
        if method == ReqMethod.PROJECT_CRON_RESOLVE_BINDING:
            return await _run_threaded(
                request, "project.cron.resolve_binding", _resolve_cron_binding,
                params, request.channel_id,
            )
        if method == ReqMethod.PROJECT_LIFECYCLE:
            from jiuwenswarm.server.runtime.session.lifecycle import (
                events_feed,
                inventory_feed,
                project_admission_snapshot,
            )

            # 与 WS ``_handle_lifecycle_request`` 同契约：events / inventory
            # 无 project_id；单项目准入才走 project_admission_snapshot。
            if params.get("events"):
                return await _run_threaded(
                    request, "project.lifecycle", events_feed, result_mode="plain",
                )
            if params.get("inventory"):
                return await _run_threaded(
                    request, "project.lifecycle", inventory_feed, result_mode="plain",
                )
            return await _run_threaded(
                request, "project.lifecycle", project_admission_snapshot,
                str(params.get("project_id") or ""),
                result_mode="plain",
            )
        if method == ReqMethod.PROJECT_INFO:
            return await _run_threaded(request, "project.info", _load_project_info, params)
        return build_error_response(
            request, f"unsupported method: {method}", code="BAD_REQUEST"
        )
