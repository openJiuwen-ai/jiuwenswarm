# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""用户通知存储（``user_notification`` 表，完成通知铃铛）。

写入一律 best-effort：失败只记日志，不影响调用方主链路。
按 (source, session_id) 覆盖——同一来源同一会话只保留最新一条。
保留策略：``NOTIFICATION_RETENTION_DAYS``（默认 7 天），写入时节流触发清理。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any

from jiuwenswarm.gateway.storage.protocols.persistent import PersistentStore

logger = logging.getLogger(__name__)

_TABLE = "user_notification"

_DEFAULT_RETENTION_DAYS = 7
_DEFAULT_LIST_LIMIT = 20
_MAX_LIST_LIMIT = 50
# 未读计数读取窗口：未读行在此范围内统计（协议无 count，保留期约束
# 总量，1000 足够覆盖）。
_COUNT_SCAN_LIMIT = 1000
# 清理节流：每小时最多扫一次。
_CLEANUP_THROTTLE_SECONDS = 3600
# 单次清理扫描上限。
_CLEANUP_SCAN_LIMIT = 1000
# 条目读取的余量：身份过滤在取回后做（协议等值过滤表达不了"空值通配"），
# 多取一倍避免跨租户同名行挤掉本人条目。
_FETCH_MARGIN_FACTOR = 2

_last_cleanup_ts = 0.0
# 后台清理任务强引用集合（asyncio 仅弱引用裸任务）。
_cleanup_tasks: set["asyncio.Task[None]"] = set()


def _utc_now() -> datetime:
    return datetime.now(dt_timezone.utc)


def _scoped_rows(
    rows: list[dict[str, Any]],
    group_id: str | None,
    bot_id: str | None,
) -> list[dict[str, Any]]:
    """按平台身份口径过滤行（行身份为空通配；查询无身份退化为不过滤）。

    语义与会话侧 ``scope_matches`` 一致：跨租户同名用户互不可见，
    身份缺失的行任何同名查询可见。
    """
    from jiuwenswarm.channels.web.history_store.identity import (
        normalize_identity_value,
        scope_matches,
    )

    q_group = normalize_identity_value(group_id)
    q_bot = normalize_identity_value(bot_id)
    if not q_group and not q_bot:
        # 查询无身份：只看通配行（行身份非空属于具体租户，跨租户不可见）。
        # 本地内联判定，不改共享 identity 模块（会话列表同用该模块）。
        result = []
        for row in rows:
            if normalize_identity_value(row.get("group_id")):
                continue
            if normalize_identity_value(row.get("bot_id")):
                continue
            result.append(row)
        return result
    return [row for row in rows if scope_matches(row, q_group, q_bot)]


def _retention_days() -> int:
    raw = str(os.getenv("NOTIFICATION_RETENTION_DAYS", "")).strip()
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return _DEFAULT_RETENTION_DAYS


_DT_FIELDS = ("read_at", "created_at", "updated_at")


def _normalize_utc_iso(value: Any) -> Any:
    """库表时间为无时区标记的 UTC；补上偏移，前端才能按本地时区正确渲染。"""
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=dt_timezone.utc)
        return dt.isoformat()
    raw = str(value or "").strip()
    if not raw:
        return value
    if raw.endswith("Z") or "+" in raw[10:] or raw.count("-") > 2:
        return raw
    return raw.replace(" ", "T", 1) + "+00:00"


def _row_to_notification(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in _DT_FIELDS:
        if key in out:
            out[key] = _normalize_utc_iso(out[key])
    # id 保留作游标（展开更多按 id 降序翻页）。
    return out


def _row_created_at(row: dict[str, Any]) -> datetime | None:
    """行 ``created_at`` 解析为 UTC datetime；空值/无法解析返回 None。"""
    raw = row.get("created_at")
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=dt_timezone.utc)
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt_timezone.utc)


def _cleanup_due(now_ts: float) -> bool:
    global _last_cleanup_ts
    if now_ts - _last_cleanup_ts < _CLEANUP_THROTTLE_SECONDS:
        return False
    _last_cleanup_ts = now_ts
    return True


# cron 通知按任务合并时的读取窗口（正常态+钉住的异常态，行数天然有界）。
_JOB_MERGE_SCAN_LIMIT = 20
# 未读时钉住（不被后续成功覆盖）的异常态。
_PINNED_RESULTS = frozenset({"failed", "aborted", "awaiting_approval"})


def _superseded_by(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """同任务旧通知是否可被新通知覆盖（铃铛按任务合并的取舍规则）。

    - 同一趟生命周期（等待确认→终态，run_id 相同）互相覆盖；
    - 已读的旧通知可覆盖（用户看过，最新状态顶上）；
    - "已完成"可覆盖（高频任务的噪音收敛）；
    - 未读异常撞新异常：覆盖（连续失败合并为最新一条失败）；
    - 其余（未读的失败/中止/等待撞上正常态）：钉住，两行并存——
      失败信号不可被成功冲掉，看过之后自然归位。
    """
    old_run = str(old.get("run_id") or "").strip()
    if old_run and old_run == str(new.get("run_id") or "").strip():
        return True
    if old.get("read_at") is not None:
        return True
    if str(old.get("result") or "") not in _PINNED_RESULTS:
        return True
    return str(new.get("result") or "") in _PINNED_RESULTS


async def record_notification(
    *,
    user_id: str,
    source: str,
    result: str,
    title: str,
    session_id: str,
    request_id: str = "",
    run_id: str | None = None,
    job_id: str | None = None,
    job_name: str | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    group_id: str | None = None,
    bot_id: str | None = None,
) -> None:
    """落一条通知（覆盖式）。

    - session_turn：按 (source, session_id) 只留最新一条（会话轮次不堆积）；
    - cron_run：按 (source, job_id) 合并——"已完成"只留最新一趟，未读的
      失败/中止/等待钉住不被后续成功覆盖（失败信号不可被成功冲掉），
      连续失败合并为最新一条，同趟"等待确认→终态"互相覆盖。
    - 身份：group_id/bot_id 随行落库（任务取路由三元组、会话取连接
      路由），读取按平台身份口径过滤——跨租户同名用户互不可见。
    """
    uid = str(user_id or "").strip()
    sid = str(session_id or "").strip()
    if not uid or not sid or not str(title or "").strip():
        return
    from jiuwenswarm.channels.web.history_store.identity import (
        normalize_identity_value,
    )

    source = str(source or "").strip()
    result = str(result or "").strip() or "completed"
    request_id = str(request_id or "").strip()
    jid = str(job_id or "").strip()
    now = _utc_now()
    record = {
        "nid": uuid.uuid4().hex,
        "user_id": uid,
        "group_id": normalize_identity_value(group_id),
        "bot_id": normalize_identity_value(bot_id),
        "source": source,
        "result": result,
        "title": str(title).strip()[:512],
        "session_id": sid,
        "request_id": request_id or None,
        "run_id": str(run_id or "").strip() or None,
        "job_id": jid or None,
        "job_name": str(job_name or "").strip()[:256] or None,
        # 产物只落条数：列表仅展示数量，明细走运行历史接口
        "artifact_count": len(artifacts or []),
        "read_at": None,
        "created_at": now,
        "updated_at": now,
    }
    try:
        store = await _get_store()
        merge_by_job = source == "cron_run" and jid
        if merge_by_job:
            # 按任务合并（取舍规则见 _superseded_by），查询键用 job。
            existing = await store.list(
                _TABLE,
                filters={"source": source, "job_id": jid},
                order_by="id DESC",
                limit=_JOB_MERGE_SCAN_LIMIT,
            )
        else:
            # 同 (source, session_id) 的旧通知覆盖（删旧→建新，nid 变更前端
            # 无残留引用，未读态回到"新通知"）。
            existing = await store.list(
                _TABLE,
                filters={"source": source, "session_id": sid},
                order_by="id DESC",
                limit=1,
            )
        for old in existing:
            if merge_by_job and not _superseded_by(old, record):
                continue
            await store.delete(_TABLE, {"nid": old.get("nid")})
        await store.create(_TABLE, record)
    except Exception:  # noqa: BLE001
        logger.warning(
            "[Notify] record failed user=%s source=%s session=%s request=%s",
            uid,
            source,
            sid,
            request_id,
            exc_info=True,
        )
    finally:
        if _cleanup_due(time.time()):
            # 清理走后台任务：内联 await 会阻塞通知写入路径（该路径挂在
            # 消息处理的流式收尾帧上，阻塞即拖慢 chat.final 后的收口帧）。
            task = asyncio.create_task(_safe_cleanup_expired())
            _cleanup_tasks.add(task)
            task.add_done_callback(_cleanup_tasks.discard)


async def _safe_cleanup_expired() -> None:
    """后台执行的过期通知清理（强引用防 GC）。"""
    try:
        await cleanup_expired()
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] cleanup failed", exc_info=True)


async def _get_store() -> PersistentStore:
    from jiuwenswarm.gateway.storage.access import require_persistent_store

    return await require_persistent_store()


async def list_notifications(
    *,
    user_id: str,
    since: str = "",
    unread_only: bool = False,
    limit: int = _DEFAULT_LIST_LIMIT,
    before_id: int | None = None,
    group_id: str | None = None,
    bot_id: str | None = None,
) -> dict[str, Any]:
    """读当前用户的通知（新→旧）。返回 ``{items, unread_count}``。

    ``since``（ISO 时间）用于打开页面时补齐关页期间错过的事件：只返回
    ``created_at > since`` 的条目（条目按新→旧有序，命中集是其前缀）。

    未读数与展示条目分开取：未读数单独按未读行统计（窗口
    ``_COUNT_SCAN_LIMIT``，受保留期约束的量级），不随展示条目截断——
    列表外的未读也计入角标；展示条目按调用方 ``limit`` 下沉到存储层
    读取，不再整读计数窗口。

    身份：``group_id``/``bot_id`` 按平台口径过滤（行身份为空通配），
    跨租户同名用户互不可见；查询不带身份退化为仅按 user 过滤。
    """
    uid = str(user_id or "").strip()
    if not uid:
        return {"items": [], "unread_count": 0}
    limit = min(_MAX_LIST_LIMIT, max(1, int(limit or _DEFAULT_LIST_LIMIT)))
    try:
        store = await _get_store()
        # read_at 为空的等值过滤即"未读行"（DB 侧 IS NULL / 内存侧 == None）
        unread_rows = await store.list(
            _TABLE,
            filters={"user_id": uid, "read_at": None},
            order_by="id DESC",
            limit=_COUNT_SCAN_LIMIT,
        )
        # 身份过滤在取回后做（等值过滤表达不了"空值通配"），先滤再计数。
        unread_rows = _scoped_rows(unread_rows, group_id, bot_id)
        unread_count = len(unread_rows)
        if unread_only:
            rows = unread_rows[:limit]
        else:
            if before_id is not None and int(before_id) > 0:
                # 游标翻页：取 id 严格小于游标的后续条目。协议仅等值过滤
                # 无法下推范围——按扫描窗口取回后内存切片（保留期与清理
                # 窗口约束总量，扫描有界，复用 _COUNT_SCAN_LIMIT 窗口）。
                rows = await store.list(
                    _TABLE,
                    filters={"user_id": uid},
                    order_by="id DESC",
                    limit=_COUNT_SCAN_LIMIT,
                )
                rows = [
                    row for row in rows
                    if int(row.get("id") or 0) < int(before_id)
                ]
                rows = _scoped_rows(rows, group_id, bot_id)[:limit]
            else:
                rows = await store.list(
                    _TABLE,
                    filters={"user_id": uid},
                    order_by="id DESC",
                    limit=limit * _FETCH_MARGIN_FACTOR,
                )
                # 多取余量后再滤身份并截断，避免跨租户同名行挤掉本人条目。
                rows = _scoped_rows(rows, group_id, bot_id)[:limit]
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] list failed user=%s", uid, exc_info=True)
        return {"items": [], "unread_count": 0}
    since_iso = str(since or "").strip()
    since_dt: datetime | None = None
    if since_iso:
        try:
            since_dt = datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
            if since_dt.tzinfo is None:
                since_dt = since_dt.replace(tzinfo=dt_timezone.utc)
        except Exception:  # noqa: BLE001
            since_dt = None
    items: list[dict[str, Any]] = []
    for row in rows:
        if since_dt is not None:
            created_dt = _row_created_at(row)
            if created_dt is not None and created_dt <= since_dt:
                continue
        items.append(_row_to_notification(row))
    return {"items": items, "unread_count": unread_count}


async def mark_read(
    *,
    user_id: str,
    ids: list[str] | None = None,
    mark_all: bool = False,
    group_id: str | None = None,
    bot_id: str | None = None,
) -> int:
    """标记已读（按 nid 列表或全部，身份口径内）。返回标记条数。"""
    uid = str(user_id or "").strip()
    if not uid:
        return 0
    now = _utc_now()
    marked = 0
    try:
        store = await _get_store()
        if mark_all:
            # 只取未读行（等值空过滤 = read_at IS NULL），不再整读全量行
            rows = await store.list(
                _TABLE,
                filters={"user_id": uid, "read_at": None},
                order_by="id DESC",
                limit=_CLEANUP_SCAN_LIMIT,
            )
            rows = _scoped_rows(rows, group_id, bot_id)
            for row in rows:
                await store.update(
                    _TABLE, {"nid": row.get("nid"), "user_id": uid}, {"read_at": now, "updated_at": now}
                )
                marked += 1
            return marked
        wanted = {str(x or "").strip() for x in (ids or []) if str(x or "").strip()}
        if not wanted:
            return 0
        # 按身份口径校验归属后再逐条标已读：跨租户同名的 nid 不动。
        rows = await store.list(
            _TABLE,
            filters={"user_id": uid},
            order_by="id DESC",
            limit=_CLEANUP_SCAN_LIMIT,
        )
        rows = [
            row
            for row in _scoped_rows(rows, group_id, bot_id)
            if str(row.get("nid") or "") in wanted
        ]
        for row in rows:
            await store.update(
                _TABLE, {"nid": row.get("nid"), "user_id": uid}, {"read_at": now, "updated_at": now}
            )
            marked += 1
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] mark read failed user=%s", uid, exc_info=True)
    return marked


async def delete_notifications(
    *,
    user_id: str,
    ids: list[str] | None = None,
    delete_all: bool = False,
    group_id: str | None = None,
    bot_id: str | None = None,
) -> int:
    """删除通知（按 nid 列表或全部，身份口径内）。返回删除条数。"""
    uid = str(user_id or "").strip()
    if not uid:
        return 0
    removed = 0
    try:
        store = await _get_store()
        wanted = {str(x or "").strip() for x in (ids or []) if str(x or "").strip()}
        if not delete_all and not wanted:
            return 0
        rows = await store.list(
            _TABLE,
            filters={"user_id": uid},
            order_by="id DESC",
            limit=_CLEANUP_SCAN_LIMIT,
        )
        rows = _scoped_rows(rows, group_id, bot_id)
        if not delete_all:
            rows = [row for row in rows if str(row.get("nid") or "") in wanted]
        for row in rows:
            await store.delete(_TABLE, {"nid": row.get("nid")})
            removed += 1
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] delete failed user=%s", uid, exc_info=True)
    return removed


# 任务删除联动的清理趟数上限（每趟 _CLEANUP_SCAN_LIMIT 行，防病态量级）。
_JOB_CLEANUP_MAX_PASSES = 20


async def delete_notifications_for_job(*, job_id: str) -> int:
    """删除某定时任务的全部通知（任务删除时联动清理）。返回删除条数。

    分页扫描逐行删除（协议 delete 按主键单行）；保留期约束总量，正常
    一两趟清完。调用方应放后台任务执行，不阻塞任务删除返回。
    """
    jid = str(job_id or "").strip()
    if not jid:
        return 0
    removed = 0
    try:
        store = await _get_store()
        for _ in range(_JOB_CLEANUP_MAX_PASSES):
            rows = await store.list(
                _TABLE,
                filters={"source": "cron_run", "job_id": jid},
                order_by="id DESC",
                limit=_CLEANUP_SCAN_LIMIT,
            )
            if not rows:
                break
            for row in rows:
                await store.delete(_TABLE, {"nid": row.get("nid")})
            removed += len(rows)
            if len(rows) < _CLEANUP_SCAN_LIMIT:
                break
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] delete for job failed job=%s", jid, exc_info=True)
    return removed


async def delete_notifications_for_session(*, session_id: str) -> int:
    """删除某会话的全部通知（会话删除时联动清理）。返回删除条数。

    同一会话按 (source, session_id) 覆盖至多各一条（session_turn 一条 /
    cron_run 一条），单趟扫描即清完。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return 0
    removed = 0
    try:
        store = await _get_store()
        rows = await store.list(
            _TABLE,
            filters={"session_id": sid},
            order_by="id DESC",
            limit=_CLEANUP_SCAN_LIMIT,
        )
        for row in rows:
            await store.delete(_TABLE, {"nid": row.get("nid")})
            removed += 1
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] delete for session failed session=%s", sid, exc_info=True)
    return removed


async def cleanup_expired() -> int:
    """删除超过保留期的通知（节流由写入方触发）。返回删除条数。"""
    cutoff = _utc_now() - timedelta(days=_retention_days())
    removed = 0
    try:
        store = await _get_store()
        rows = await store.list(
            _TABLE,
            filters=None,
            order_by="id ASC",
            limit=_CLEANUP_SCAN_LIMIT,
        )
        for row in rows:
            created_raw = str(row.get("created_at") or "").strip()
            try:
                created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=dt_timezone.utc)
            except Exception:  # noqa: BLE001
                continue
            if created >= cutoff:
                continue
            await store.delete(_TABLE, {"nid": row.get("nid")})
            removed += 1
    except Exception:  # noqa: BLE001
        logger.warning("[Notify] cleanup failed", exc_info=True)
    return removed
