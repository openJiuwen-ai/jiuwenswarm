# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Disk-only project list/info/session queries. No ProjectAdapter or git CLI."""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.common.work_mode import (
    DEFAULT_PROJECT_ID_CODE,
    DEFAULT_PROJECT_ID_WORK,
    DEFAULT_TUI_WORK_MODE,
    DEFAULT_WEB_WORK_MODE,
    DESIGN_WORK_MODE,
    SUPPORTED_WORK_MODES,
    is_default_project_id,
)

from jiuwenswarm.common.cron_session import (
    cron_session_matches_job,
)
from jiuwenswarm.server.runtime.session import project_index, project_store
from jiuwenswarm.server.runtime.session.lifecycle import projection as lifecycle_projection
from jiuwenswarm.server.runtime.session.session_info import to_session_info, to_session_list_item
from jiuwenswarm.server.runtime.session.session_metadata import (
    collect_all_sessions_metadata,
    pinned_session_admitted,
    sync_session_request_metadata,
)
from jiuwenswarm.server.runtime.session.work_mode import resolve_request_work_mode

logger = logging.getLogger(__name__)


def attribute_session_project(
    metadata: dict[str, Any],
    visible_project_ids: set[str],
    removed_project_ids: set[str] = frozenset(),
) -> str:
    """Return the owning project ID, ``""`` for a removed project or a client app's conversation, or the default.

    Removed (hidden) projects keep their sessions on disk, but those sessions
    must not surface: returning ``""`` makes every caller skip them instead of
    filing them under the virtual default project.  Sessions whose project
    record is missing entirely, or that carry no ``project_id`` at all, still
    fall back to the default project so legacy metadata stays readable.
    """
    from jiuwenswarm.server.client_attachments.registry import conversation_app

    if conversation_app(metadata) is not None:
        return ""
    project_id = str(metadata.get("project_id") or "")
    if project_id:
        if project_id in visible_project_ids:
            return project_id
        if project_id in removed_project_ids:
            return ""
    return (
        DEFAULT_PROJECT_ID_CODE
        if str(metadata.get("work_mode") or "") == DEFAULT_TUI_WORK_MODE
        else DEFAULT_PROJECT_ID_WORK
    )


def cron_session_project_matches(
    session: dict[str, Any],
    project_id: str,
    visible_project_ids: set[str],
    removed_project_ids: set[str],
    *,
    cron_id: str,
) -> bool:
    """Match one cron session against the project the task list queried.

    A task created without a project keeps ``project_id=""`` (documented as
    "default project"), while its execution session is materialized as
    ``default`` or ``default_code`` by work_mode.  The Web panel therefore
    queries the work default (``default``) even for code-mode runs.  With a
    ``cron_id`` present the job identity is already unique, so both virtual
    default projects are treated as the same bucket.  Removed projects keep
    returning ``""`` and stay excluded.
    """
    actual = attribute_session_project(
        session, visible_project_ids, removed_project_ids,
    )
    if actual == project_id:
        return True
    return (
        bool(cron_id)
        and is_default_project_id(project_id)
        and actual in {DEFAULT_PROJECT_ID_WORK, DEFAULT_PROJECT_ID_CODE}
    )


def project_info_payload(
    project: Any | None,
    *,
    default_id: str | None = None,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize project.info exactly like the existing Web contract."""
    statistics = stats or {
        "session_count": 0,
        "last_message_at": None,
        "last_user_message_at": None,
    }
    git_defaults = {
        "enabled": False,
        "repo_root": "",
        "initialized_by_jiuwenswarm": False,
        "detected_at": 0,
        "status": "disabled",
        "branch": "",
        "error": "",
        "error_code": "",
        "hint": "",
        "is_dirty": False,
    }
    raw_git = getattr(project, "git", {}) if project is not None else {}
    git = {**git_defaults, **dict(raw_git)} if isinstance(raw_git, dict) and raw_git else git_defaults
    if default_id is not None:
        return {
            "project_id": default_id,
            "name": "默认项目",
            "project_dir": "",
            "directories": [],
            "pinned": False,
            "pin_order": 0,
            "is_default": True,
            "hidden": False,
            "lifecycle_operation": None,
            "execution_blocked": False,
            "stop_pending": False,
            "work_mode": (
                DEFAULT_TUI_WORK_MODE
                if default_id == DEFAULT_PROJECT_ID_CODE
                else DEFAULT_WEB_WORK_MODE
            ),
            "git": git,
            "session_count": statistics["session_count"],
            "last_message_at": statistics["last_message_at"],
            "last_user_message_at": statistics["last_user_message_at"],
            "created_at": 0,
            "updated_at": 0,
        }
    return {
        "project_id": project.project_id,
        "name": project.name,
        "project_dir": project.project_dir,
        "additional_dirs": project.additional_dirs,
        "edit_revision": project.edit_revision,
        "directories": project_store.project_directories(project),
        "pinned": project.pinned,
        "pin_order": project.pin_order,
        "is_default": False,
        "hidden": project.hidden,
        **lifecycle_projection("project", project.project_id),
        "work_mode": getattr(project, "work_mode", "") or DEFAULT_WEB_WORK_MODE,
        "git": git,
        "session_count": statistics["session_count"],
        "last_message_at": statistics["last_message_at"],
        "last_user_message_at": statistics["last_user_message_at"],
        "created_at": project.created_at,
        "updated_at": getattr(project, "updated_at", 0),
    }


def split_project_ids(projects: list[Any]) -> tuple[set[str], set[str]]:
    """Return ``(visible, removed)`` project ID sets from the registry."""
    visible = {project.project_id for project in projects if not project.hidden}
    removed = {project.project_id for project in projects if project.hidden}
    return visible, removed


def load_project_info(params: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None, str | None]:
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"

    default_id = project_id if is_default_project_id(project_id) else None
    project = None
    if default_id is None:
        project = project_store.get_project_by_id(project_id, cache_bust=True)
        if project is None or (project.hidden and not params.get("include_hidden")):
            return None, "project not found", "NOT_FOUND"

    stats = None
    if params.get("include_session_stats") is not False:
        all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
        visible_project_ids, removed_project_ids = split_project_ids(all_projects)

        def statistics(sessions: list[dict], _indexed: bool) -> dict[str, Any]:
            stats = {"session_count": 0, "last_message_at": None, "last_user_message_at": None}
            for session in sessions:
                if session.get("channel_id") != "web" or session.get("pinned") or session.get("cron_id"):
                    continue
                if attribute_session_project(
                    session, visible_project_ids, removed_project_ids
                ) != project_id:
                    continue
                stats["session_count"] += 1
                for key in ("last_message_at", "last_user_message_at"):
                    value = session.get(key)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        previous = stats.get(key)
                        if previous is None or value > previous:
                            stats[key] = value
            return stats

        stats = project_index.query(collect_all_sessions_metadata, statistics)

    info = project_info_payload(project, default_id=default_id, stats=stats)
    return {"project": info, **info}, None, None


def load_pinned_sessions() -> dict[str, Any]:
    """Return the Web projection of pinned sessions from this user's directory.

    Sessions of a removed project are left out: removing a project hides its
    content, pinned conversations included.  Their ``pinned`` flag stays in the
    session metadata, so restoring the project puts them back in the pinned
    area without any bookkeeping here.

    ``__cron__`` channel sessions are admitted when they carry a ``cron_id`` or
    their directory name embeds a job id (``cron_<job_id>`` / ``cron_<ts>_<job_id>``,
    the legacy team execution convention). Admitting the name-matched shape keeps
    sessions that were pinned before this identity check existed visible in the
    pinned area, so the user can unpin them from the UI; the project session
    list and the cron group both exclude pinned sessions, so without this
    fallback the session would disappear from every sidebar list.

    Admission goes through ``session_metadata.pinned_session_admitted`` — the
    same predicate ``set_session_pinned`` rejects on — so pin-time rejection and
    pinned-area listing can never disagree about any channel shape.
    """
    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    _, removed_project_ids = split_project_ids(all_projects)

    def pinned_page(sessions: list[dict], indexed: bool) -> dict[str, Any]:
        pinned = []
        for session in sessions:
            if not session.get("pinned"):
                continue
            if not pinned_session_admitted(
                session.get("session_id"), session
            ):
                continue
            if str(session.get("project_id") or "") in removed_project_ids:
                continue
            pinned.append(session)
        pinned.sort(key=lambda session: int(session.get("pin_order", 0) or 0))
        if indexed:
            pinned = project_index.hydrate(pinned, pinned=True)
        return {"sessions": [to_session_list_item(session) for session in pinned]}

    return project_index.query(collect_all_sessions_metadata, pinned_page)


def resolve_cron_binding(
    params: dict[str, Any], channel_id: str
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Resolve a cron project against this AgentServer's injected directory."""
    work_mode, error = resolve_request_work_mode(params, channel_id=channel_id or "web")
    if error is not None:
        return None, f"invalid work_mode: {params.get('work_mode')!r}", "BAD_REQUEST"
    try:
        binding = project_store.resolve_cron_project_binding(
            params.get("project_id"), params.get("project_dir"), work_mode,
        )
    except ValueError as exc:
        # resolve_cron_project_id 对相对路径等非法入参抛 ValueError。这是参数
        # 校验失败，必须在这里转成 BAD_REQUEST；否则会冒到 ProjectAdapter /
        # project_repository 的通用异常兜底，被统一映射成 INTERNAL_ERROR。
        return None, str(exc), "BAD_REQUEST"
    if binding.error is not None:
        return None, binding.error, binding.code or "BAD_REQUEST"
    return {
        "project_id": binding.project_id,
        "work_mode": binding.work_mode,
    }, None, None


def _parse_page(params: dict[str, Any]) -> tuple[int | None, int]:
    """Preserve the Web handler's permissive pagination parsing."""
    raw_limit = params.get("limit")
    limit: int | None = None
    if isinstance(raw_limit, int) and not isinstance(raw_limit, bool):
        limit = raw_limit
    elif isinstance(raw_limit, float) and raw_limit.is_integer():
        limit = int(raw_limit)
    elif isinstance(raw_limit, str) and raw_limit.strip().isdigit():
        limit = int(raw_limit.strip())
    raw_offset = params.get("offset")
    offset = 0
    if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
        offset = raw_offset
    elif isinstance(raw_offset, float) and raw_offset.is_integer():
        offset = int(raw_offset)
    elif isinstance(raw_offset, str) and raw_offset.strip().isdigit():
        offset = int(raw_offset.strip())
    return (max(1, limit) if limit is not None else None), max(0, offset)


def _last_user_message_ts(session: dict[str, Any]) -> float:
    """Recency sort key; sessions without a usable timestamp sort last."""
    value = session.get("last_user_message_at")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _session_matches_requested_work_mode(session: dict[str, Any], raw_work_mode: Any) -> bool:
    """Keep project session lists inside the caller's work mode.

    The default project is shared. Design canvases and work conversations both
    use its id, so a list that does not filter would mix them.
    """
    if not isinstance(raw_work_mode, str) or not raw_work_mode.strip():
        return True
    requested = raw_work_mode.strip().lower()
    if requested not in SUPPORTED_WORK_MODES:
        return True
    actual = str(session.get("work_mode") or DEFAULT_WEB_WORK_MODE).strip().lower()
    return actual == requested


def _session_recency_key(session: dict[str, Any]) -> tuple[float, str]:
    """Deterministic recency key: timestamp, then ``session_id`` as tiebreaker.

    Sessions sharing the same timestamp (e.g. second-level precision or bursts
    of ``run_now``) must keep a stable order across paginated requests, so
    ``limit``/``offset`` pages are always consistent slices of one ordering.
    """
    return _last_user_message_ts(session), str(session.get("session_id") or "")


def load_project_sessions(
    params: dict[str, Any], _user_id: str
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    limit, offset = _parse_page(params)
    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)
    if not is_default_project_id(project_id):
        project = project_store.get_project_by_id(project_id, cache_bust=True)
        if project is None or project.hidden:
            return None, "project not found", "NOT_FOUND"

    def session_page(sessions: list[dict], indexed: bool) -> tuple[dict[str, Any], None, None]:
        matched: list[dict[str, Any]] = []
        for session in sessions:
            if session.get("pinned") or session.get("cron_id") or session.get("channel_id") != "web":
                continue
            if attribute_session_project(
                session, visible_project_ids, removed_project_ids
            ) != project_id:
                continue
            if not _session_matches_requested_work_mode(session, params.get("work_mode")):
                continue
            matched.append(session)
        matched.sort(key=_session_recency_key, reverse=True)
        total = len(matched)
        page = matched[offset:offset + limit] if limit is not None else matched[offset:]
        if indexed:
            page = project_index.hydrate(page)
        return {
            "sessions": [to_session_list_item(session) for session in page],
            "total": total,
        }, None, None

    return project_index.query(collect_all_sessions_metadata, session_page)


def load_project_cron_sessions(
    params: dict[str, Any], _user_id: str
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Return cron execution sessions from this AgentServer's user directory."""
    project_id = str(params.get("project_id") or "").strip()
    if not project_id:
        return None, "project_id is required", "BAD_REQUEST"
    cron_id = str(params.get("cron_id") or "").strip()
    limit, offset = _parse_page(params)
    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)
    if not is_default_project_id(project_id):
        project = project_store.get_project_by_id(project_id, cache_bust=True)
        if project is None or project.hidden:
            return None, "project not found", "NOT_FOUND"

    def cron_page(sessions: list[dict], indexed: bool) -> tuple[dict[str, Any], None, None]:
        repaired: set[str] = set()
        matched: list[dict[str, Any]] = []
        for session in sessions:
            if session.get("pinned"):
                continue
            stored_cron_id = str(session.get("cron_id") or "")
            session_id = str(session.get("session_id") or "")
            # 兜底：目录名符合 cron_*_{job_id} 约定但元数据缺 cron_id 的存量 team
            # 执行会话。旧版 team 链路靠聊天准入的元数据同步隐式落 cron_id，链路被
            # 跳过时任务照常执行、结果照常推送，但会话永远进不了本列表，还会以
            # 普通会话身份泄漏进 project.get_sessions。命中即回写 cron_id 自愈
            # （首次查询后自动从普通会话列表退场），并仅对空项目归属绕过过滤——名字里的
            # job id 是比空 project_id 更强的归属信号，且前端只会在任务所属项目下
            # 发起该查询。project_id 必须随 cron_id 一并回写：否则第二次查询起
            # stored_cron_id 已有值、走正常路径并重新应用项目归属过滤，存量会话
            # project_id 为空会被归到默认项目，任务挂在真实项目下时会话从本列表
            # 二次消失（且已从普通会话列表退场，两头都看不到）。两字段在
            # sync_session_request_metadata 中均为首次锁定语义，只写空值、不腐蚀
            # 已有归属；与治本路径 session.create 带 job.project_id 对齐。
            name_matched = bool(cron_id) and not stored_cron_id and cron_session_matches_job(
                session_id, cron_id
            )
            if name_matched:
                # 已有项目归属必须继续参与过滤；回写只补空值，不能将其他项目
                # 的会话临时列出后又在下一次查询中隐藏。只有未绑定项目才迁移。
                if str(session.get("project_id") or "").strip() and not cron_session_project_matches(
                    session, project_id, visible_project_ids, removed_project_ids,
                    cron_id=cron_id,
                ):
                    continue
                if indexed:
                    # Verify the legacy binding against the source before writing it.
                    session = project_index.hydrate([session])[0]
                try:
                    sync_session_request_metadata(
                        session_id=session_id,
                        cron_id=cron_id,
                        project_id=project_id,
                        is_chat_turn=False,
                    )
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "backfill cron_id via session name failed: session=%s cron_id=%s error=%s",
                        session_id,
                        cron_id,
                        exc,
                    )
                session = {**session, "cron_id": cron_id}
                repaired.add(session_id)
            elif not stored_cron_id:
                continue
            if cron_id and session.get("cron_id") != cron_id:
                continue
            if not name_matched and not cron_session_project_matches(
                session, project_id, visible_project_ids, removed_project_ids,
                cron_id=cron_id,
            ):
                continue
            matched.append(session)
        matched.sort(key=_session_recency_key, reverse=True)
        total = len(matched)
        page = matched[offset:offset + limit] if limit is not None else matched[offset:]
        if indexed:
            details = iter(project_index.hydrate([row for row in page if row["session_id"] not in repaired]))
            page = [row if row["session_id"] in repaired else next(details) for row in page]
        return {
            "sessions": [to_session_info(session) for session in page],
            "total": total,
        }, None, None

    return project_index.query(collect_all_sessions_metadata, cron_page)


def load_project_list(
    params: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Build the existing Web project-list view in the injected directory."""
    filter_value = str(params.get("filter") or "all").strip() or "all"
    if filter_value not in {"all", "pinned", "unpinned"}:
        filter_value = "all"
    include_hidden = bool(params.get("include_hidden", False))
    raw_work_mode = params.get("work_mode")
    work_mode: str | None = None
    if isinstance(raw_work_mode, str) and raw_work_mode.strip():
        candidate = raw_work_mode.strip().lower()
        if candidate not in SUPPORTED_WORK_MODES:
            return None, f"invalid work_mode: {candidate!r}", "BAD_REQUEST"
        work_mode = candidate

    all_projects = project_store.list_projects(include_hidden=True, cache_bust=True)
    projects = [p for p in all_projects if work_mode is None or (p.work_mode or DEFAULT_WEB_WORK_MODE) == work_mode]
    if work_mode == DESIGN_WORK_MODE:
        from jiuwenswarm.server.runtime.gateway_adapter.designer_adapter import (
            sync_design_display_names,
        )

        projects = sync_design_display_names(projects)
    visible_project_ids, removed_project_ids = split_project_ids(all_projects)

    def statistics(sessions: list[dict], _indexed: bool) -> dict[str, dict[str, Any]]:
        stats: dict[str, dict[str, Any]] = {}

        def stats_for(project_id: str) -> dict[str, Any]:
            return stats.setdefault(
                project_id,
                {"session_count": 0, "last_message_at": None, "last_user_message_at": None},
            )

        for session in sessions:
            if session.get("channel_id") != "web" or session.get("pinned") or session.get("cron_id"):
                continue
            owner = attribute_session_project(
                session, visible_project_ids, removed_project_ids
            )
            if not owner:
                continue
            entry = stats_for(owner)
            entry["session_count"] += 1
            for key in ("last_message_at", "last_user_message_at"):
                value = session.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    if entry[key] is None or value > entry[key]:
                        entry[key] = value
        return stats

    stats = project_index.query(collect_all_sessions_metadata, statistics)

    zero = {"session_count": 0, "last_message_at": None, "last_user_message_at": None}

    def item(project: Any | None, default_id: str | None = None) -> dict[str, Any]:
        if default_id is not None:
            return project_info_payload(None, default_id=default_id, stats=stats.get(default_id, zero))
        return project_info_payload(
            project,
            stats=zero if project.hidden else stats.get(project.project_id, zero),
        )

    default_ids: list[str] = []
    if work_mode in (None, DEFAULT_WEB_WORK_MODE, DESIGN_WORK_MODE):
        default_ids.append(DEFAULT_PROJECT_ID_WORK)
    if work_mode in (None, DEFAULT_TUI_WORK_MODE):
        default_ids.append(DEFAULT_PROJECT_ID_CODE)
    default_items = [item(None, default_id) for default_id in default_ids]

    def user_sort(info: dict[str, Any]) -> float:
        value = info["last_user_message_at"]
        return (
            float(value)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else 0.0
        )
    if filter_value == "pinned":
        result = [item(project) for project in projects if project.pinned]
        result.sort(key=lambda info: info["pin_order"])
    elif filter_value == "unpinned":
        result = [item(p) for p in projects if not p.pinned and (include_hidden or not p.hidden)]
        result.sort(key=user_sort, reverse=True)
        result.extend(default_items)
    else:
        pinned = [
            item(project)
            for project in projects
            if project.pinned and (include_hidden or not project.hidden)
        ]
        pinned.sort(key=lambda info: info["pin_order"])
        unpinned = [item(p) for p in projects if not p.pinned and (include_hidden or not p.hidden)]
        unpinned.sort(key=user_sort, reverse=True)
        result = pinned + unpinned + default_items
    return {"projects": result}, None, None
