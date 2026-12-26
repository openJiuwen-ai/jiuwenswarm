# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""定时任务运行历史存储（``cron_run`` 表，每趟执行一行）。

写入一律 best-effort：失败只记日志，不影响调度主链路。
行按 ``run_id`` 唯一（认领乐观锁保证同一趟只有一个副本写入）。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone as dt_timezone
from typing import Any

from jiuwenswarm.gateway.storage.protocols.persistent import PersistentStore

logger = logging.getLogger(__name__)

_TABLE = "cron_run"

# 单趟产物快照上限：超出截断，artifact_count 仍记真实总数。
_MAX_ARTIFACTS = 50
# 结果摘要最大字符数。
_SUMMARY_MAX_CHARS = 500
# 运行历史单次读取硬上限（协议无 count 且过滤仅等值，总量计数受此约束）。
_MAX_LIST_ROWS = 1000
# 运行内产物项累积上限：防异常趟（海量 chat.file 帧）内存膨胀；
# 快照落库另截 50 条，正常运行远达不到该上限。
MAX_ACCUMULATED_FILE_ITEMS = 500
# 总量计数缓存：同过滤键短 TTL 内复用，避免每次分页请求都做计数整读。
_TOTAL_CACHE_TTL_SECONDS = 15.0
_total_cache: dict[str, tuple[float, int]] = {}


async def _count_runs_cached(filters: dict[str, Any]) -> int:
    """按过滤条件取总量（短 TTL 进程内缓存）。

    持久化协议无 count 接口，计数只能读行数（受 ``_MAX_LIST_ROWS`` 上限）。
    多副本网关下其它副本的写入至多延迟一个 TTL 反映到计数，可接受。
    """
    key = "&".join(f"{k}={v}" for k, v in sorted(filters.items()))
    now = time.monotonic()
    hit = _total_cache.get(key)
    if hit is not None and now - hit[0] < _TOTAL_CACHE_TTL_SECONDS:
        return hit[1]
    try:
        store = await _require_store()
        rows = await store.list(
            _TABLE,
            filters=filters,
            order_by="id DESC",
            limit=_MAX_LIST_ROWS,
        )
        total = len(rows)
    except Exception:  # noqa: BLE001
        # 瞬时失败不缓存：下次请求重试，避免 15s 内持续返回错误计数。
        logger.warning("[CronRun] count rows failed", exc_info=True)
        return 0
    _total_cache[key] = (now, total)
    return total
# 调度器内部状态 → 表内状态。
_STATUS_MAP = {
    "succeeded": "completed",
    "failed": "failed",
    "cancelled": "aborted",
    "awaiting_approval": "awaiting_approval",
    "running": "running",
    "skipped": "skipped",
}


def _utc_now() -> datetime:
    return datetime.now(dt_timezone.utc)


def _ts_to_db(value: float | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=dt_timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def iso_to_db(value: str | None) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_timezone.utc)
        # 统一归一到 UTC：任务时区可能带 +08:00 等源偏移，与本表
        # "库表时间一律 UTC"的读写口径对齐。
        return parsed.astimezone(dt_timezone.utc)
    except Exception:  # noqa: BLE001
        return None


async def _require_store() -> PersistentStore:
    from jiuwenswarm.gateway.storage.access import require_persistent_store

    return await require_persistent_store()


def _truncate_summary(text: str | None) -> str | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    if len(raw) <= _SUMMARY_MAX_CHARS:
        return raw
    return raw[:_SUMMARY_MAX_CHARS] + "…"


def normalize_artifacts(raw_files: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], int]:
    """整理 chat.file 文件项：按 token/path/download_url/name 去重（同键取最新帧、保留首帧顺序），超上限截断并返回真实总数。"""
    if not raw_files:
        return [], 0
    by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for raw in raw_files:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or raw.get("filename") or "").strip()
        if not name:
            continue
        download_url = str(
            raw.get("download_url") or raw.get("url") or raw.get("uri") or ""
        ).strip()
        has_resource = bool(
            str(raw.get("download_token") or "").strip()
            or download_url
            or str(raw.get("path") or "").strip()
        )
        if not has_resource:
            continue
        key = (
            str(raw.get("download_token") or "").strip()
            or str(raw.get("path") or "").strip()
            or download_url
            or name
        )
        item = {
            "name": name,
            "path": str(raw.get("path") or "").strip() or None,
            "download_token": str(raw.get("download_token") or "").strip() or None,
            "download_url": download_url or None,
            "size": raw.get("size") if isinstance(raw.get("size"), (int, float)) else None,
            "mime_type": str(raw.get("mime_type") or "").strip() or None,
            "timestamp": str(raw.get("timestamp") or "").strip() or None,
        }
        if key in by_key:
            # 同名/同 token 以最新一帧为准，保留先出现的顺序位。
            by_key[key] = item
        else:
            by_key[key] = item
            order.append(key)
    items = [by_key[key] for key in order]
    total = len(items)
    return items[:_MAX_ARTIFACTS], total


def _common_workspace_dir(artifacts: list[dict[str, Any]]) -> str | None:
    """从产物 path 推导公共父目录（相对 agent 根，与 file-api 坐标系一致）。"""
    dirs: list[str] = []
    for item in artifacts:
        path = str(item.get("path") or "").strip()
        if not path or path.startswith(("http://", "https://")):
            continue
        parts = path.replace("\\", "/").rstrip("/").split("/")
        if len(parts) > 1:
            dirs.append("/".join(parts[:-1]))
    if not dirs:
        return None
    common = dirs[0]
    for candidate in dirs[1:]:
        # 按路径段比较：纯字符串前缀会把同名前缀的兄弟目录（a/b 与 a/bc）
        # 误判成父子，公共目录指向错误的兄弟目录。
        while common and not (candidate == common or candidate.startswith(common + "/")):
            common = common.rsplit("/", 1)[0] if "/" in common else ""
        if not common:
            return None
    return common or None


def resolve_status(state_status: str | None, state_error: str | None) -> str:
    """调度器内部状态/错误 → 表内状态（用户中止/超时单独成态）。"""
    error = str(state_error or "").strip().lower()
    if error == "cancelled":
        return "aborted"
    if error == "timeout":
        return "timeout"
    raw = str(state_status or "").strip().lower()
    return _STATUS_MAP.get(raw, "failed")


_DT_FIELDS = ("fire_at", "started_at", "finished_at", "created_at", "updated_at")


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


def _row_to_run(row: dict[str, Any]) -> dict[str, Any]:
    artifacts = row.get("artifacts")
    if isinstance(artifacts, str):
        try:
            import json

            artifacts = json.loads(artifacts)
        except Exception:  # noqa: BLE001
            artifacts = []
    if not isinstance(artifacts, list):
        artifacts = []
    out = dict(row)
    out["artifacts"] = artifacts
    for key in _DT_FIELDS:
        if key in out:
            out[key] = _normalize_utc_iso(out[key])
    out.pop("id", None)
    return out


async def upsert_running_run(
    *,
    run_id: str,
    job_id: str,
    job_name: str,
    service_id: str = "default",
    agent_id: str = "default",
    group_id: str | None = None,
    bot_id: str | None = None,
    user_id: str | None = None,
    project_id: str | None = None,
    mode: str | None = None,
    fire_at: datetime | None = None,
    started_at: float | None = None,
    exec_session_id: str = "",
) -> None:
    """运行开始时落一行 running 记录（幂等：已存在则刷新 started_at）。

    ``started_at`` 为 epoch 秒（调度器 ``_now_fn`` 口径），与 ``finish_run``
    一致，入库前统一转 UTC datetime。
    """
    if not str(run_id or "").strip() or not str(job_id or "").strip():
        return
    now = _utc_now()
    started_dt = _ts_to_db(started_at) or now
    record = {
        "run_id": run_id,
        "job_id": job_id,
        "job_name": str(job_name or ""),
        "service_id": service_id or "default",
        "agent_id": agent_id or "default",
        "group_id": group_id or None,
        "bot_id": bot_id or None,
        "user_id": user_id or None,
        "project_id": project_id or None,
        "exec_session_id": str(exec_session_id or "").strip() or None,
        "status": "running",
        "mode": mode or None,
        "fire_at": fire_at,
        "started_at": started_dt,
        "artifacts": [],
        "artifact_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    try:
        store = await _require_store()
        existing = await store.get(_TABLE, {"run_id": run_id})
        if existing is None:
            try:
                await store.create(_TABLE, record)
            except Exception:  # noqa: BLE001
                # 并发/重复插入兜底：转 update。
                await store.update(
                    _TABLE,
                    {"run_id": run_id},
                    {"status": "running", "started_at": started_dt, "updated_at": now},
                )
        else:
            await store.update(
                _TABLE,
                {"run_id": run_id},
                {"status": "running", "started_at": started_dt, "updated_at": now},
            )
    except Exception:  # noqa: BLE001
        logger.warning("[CronRun] upsert running row failed run_id=%s job=%s", run_id, job_id, exc_info=True)


async def update_run_session(run_id: str, exec_session_id: str) -> None:
    """运行行回填执行会话 ID（会话建立后调用，进行中即可从历史页跳转）。

    开跑落行时会话可能尚未建立（exec_session_id 为空）；会话分配完成后
    调本函数补上。best-effort，行不存在时无操作。
    """
    rid = str(run_id or "").strip()
    sid = str(exec_session_id or "").strip()
    if not rid or not sid:
        return
    try:
        store = await _require_store()
        await store.update(
            _TABLE,
            {"run_id": rid},
            {"exec_session_id": sid, "updated_at": _utc_now()},
        )
    except Exception:  # noqa: BLE001
        logger.warning("[CronRun] backfill exec session failed run_id=%s", rid, exc_info=True)



def _settled_row_updates(
    row: dict[str, Any],
    now: datetime,
    result_summary: str | None,
    file_items: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """收口行的更新集：状态之外补齐耗时/摘要/产物（有数据才写，不覆盖旧值）。

    产物为合并语义：行上既有产物（网关重启兜底场景已带首轮产物）与
    传入增量合并后统一去重（同键新帧覆盖、保留首帧顺序），仅合并集
    为空不写，避免重启场景丢行上既有产物（检视 SF-12669-R6-002）。
    """
    updates: dict[str, Any] = {
        "status": "completed",
        "finished_at": now,
        "updated_at": now,
    }
    if row.get("started_at") is not None:
        try:
            started = row["started_at"]
            if isinstance(started, str):
                started = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=dt_timezone.utc)
            updates["duration_ms"] = int(max(0.0, (now - started).total_seconds() * 1000))
        except Exception:  # noqa: BLE001
            pass
    summary = str(result_summary or "").strip()
    if summary:
        updates["result_summary"] = _truncate_summary(summary)
    if file_items:
        existing = row.get("artifacts")
        if isinstance(existing, str):
            try:
                existing = json.loads(existing)
            except Exception:  # noqa: BLE001
                existing = []
        if not isinstance(existing, list):
            existing = []
        # 行上既有在前、新传入在后：normalize 同键取最新帧（新值胜出）、
        # 保留首帧顺序，新键追加尾部。
        merged = [it for it in existing if isinstance(it, dict)] + [
            it for it in file_items if isinstance(it, dict)
        ]
        artifacts, artifact_count = normalize_artifacts(merged)
        if artifacts:
            updates["artifacts"] = artifacts
            updates["artifact_count"] = artifact_count
            updates["workspace_dir"] = _common_workspace_dir(artifacts)
    return updates


async def settle_awaiting_runs_for_session(
    exec_session_id: str,
    *,
    result_summary: str | None = None,
    file_items: list[dict[str, Any]] | None = None,
) -> int:
    """续跑收口兜底：把该执行会话上滞留 awaiting_approval 的行标为完成。

    网关在暂停与用户答复之间重启过时，调度器内存态已无该 run，仅靠
    内存回写会漏——按 exec_session_id 直接修库（幂等，无行则零改）。
    续跑终稿正文/产物由调用方随收口一并传入，摘要与耗时同步刷新。"""
    sid = str(exec_session_id or "").strip()
    if not sid:
        return 0
    settled = 0
    try:
        store = await _require_store()
        rows = await store.list(
            _TABLE,
            filters={"exec_session_id": sid, "status": "awaiting_approval"},
            limit=20,
        )
        now = _utc_now()
        for row in rows:
            await store.update(
                _TABLE,
                {"run_id": row.get("run_id")},
                _settled_row_updates(row, now, result_summary, file_items),
            )
            settled += 1
            logger.info(
                "[CronRun] stale awaiting row settled by resume session=%s run_id=%s",
                sid,
                row.get("run_id"),
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[CronRun] settle stale awaiting failed session=%s", sid, exc_info=True,
        )
    return settled


async def settle_timedout_runs_for_session(
    exec_session_id: str,
    *,
    result_summary: str | None = None,
    file_items: list[dict[str, Any]] | None = None,
) -> int:
    """迟到终稿修正：把该执行会话上已按超时收口的行修正为完成。

    超时分支的标记与 CHAT_CANCEL 和 AgentServer 端完成是异步赛跑：
    agent 先完成时会话保留完整结果而运行历史行已记超时。迟到终稿
    落在 push 路径时按 exec_session_id 直接修库（幂等，无行则零改），
    摘要与耗时随迟到终稿一并刷新。"""
    sid = str(exec_session_id or "").strip()
    if not sid:
        return 0
    settled = 0
    try:
        store = await _require_store()
        rows = await store.list(
            _TABLE,
            filters={"exec_session_id": sid, "status": "timeout"},
            limit=20,
        )
        now = _utc_now()
        for row in rows:
            await store.update(
                _TABLE,
                {"run_id": row.get("run_id")},
                _settled_row_updates(row, now, result_summary, file_items),
            )
            settled += 1
            logger.info(
                "[CronRun] timed-out row settled by late final session=%s run_id=%s",
                sid,
                row.get("run_id"),
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[CronRun] settle timed-out rows failed session=%s", sid, exc_info=True,
        )
    return settled


async def finish_run(
    *,
    run_id: str,
    job_id: str,
    job_name: str,
    service_id: str = "default",
    agent_id: str = "default",
    group_id: str | None = None,
    bot_id: str | None = None,
    user_id: str | None = None,
    project_id: str | None = None,
    mode: str | None = None,
    fire_at: datetime | None = None,
    started_at: float | None = None,
    finished_at: float | None = None,
    exec_session_id: str = "",
    status: str,
    result_summary: str | None = None,
    file_items: list[dict[str, Any]] | None = None,
    error_text: str | None = None,
) -> None:
    """终态回写（幂等）：状态/耗时/摘要/产物快照/工作空间目录。

    行不存在（开始记录写入失败）时直接以终态建行，保证历史完整。
    """
    if not str(run_id or "").strip() or not str(job_id or "").strip():
        return
    artifacts, artifact_count = normalize_artifacts(file_items)
    now = _utc_now()
    finished_dt = _ts_to_db(finished_at) or now
    started_dt = _ts_to_db(started_at)
    duration_ms = None
    if started_dt is not None:
        duration_ms = int(max(0.0, (finished_dt - started_dt).total_seconds() * 1000))
    updates: dict[str, Any] = {
        "job_name": str(job_name or ""),
        "service_id": service_id or "default",
        "agent_id": agent_id or "default",
        "group_id": group_id or None,
        "bot_id": bot_id or None,
        "user_id": user_id or None,
        "project_id": project_id or None,
        "exec_session_id": str(exec_session_id or "").strip() or None,
        "workspace_dir": _common_workspace_dir(artifacts),
        "status": status,
        "mode": mode or None,
        "fire_at": fire_at,
        "started_at": started_dt,
        "finished_at": finished_dt,
        "duration_ms": duration_ms,
        "result_summary": _truncate_summary(result_summary),
        "artifacts": artifacts,
        "artifact_count": artifact_count,
        "error_text": _truncate_summary(error_text),
        "updated_at": now,
    }
    try:
        store = await _require_store()
        existing = await store.get(_TABLE, {"run_id": run_id})
        if existing is None:
            await store.create(
                _TABLE,
                {
                    "run_id": run_id,
                    "job_id": job_id,
                    "created_at": now,
                    **updates,
                },
            )
        else:
            await store.update(_TABLE, {"run_id": run_id}, updates)
    except Exception:  # noqa: BLE001
        logger.warning("[CronRun] finish row failed run_id=%s job=%s", run_id, job_id, exc_info=True)


async def delete_run(run_id: str) -> bool:
    """删除单条运行记录（幽灵取消清理用）。返回是否删到。"""
    rid = str(run_id or "").strip()
    if not rid:
        return False
    try:
        store = await _require_store()
        return await store.delete(_TABLE, {"run_id": rid})
    except Exception:  # noqa: BLE001
        logger.warning("[CronRun] delete row failed run_id=%s", rid, exc_info=True)
        return False


async def list_runs(
    *,
    job_id: str,
    service_id: str = "default",
    agent_id: str = "default",
    group_id: str | None = None,
    bot_id: str | None = None,
    user_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """按任务列运行历史（新→旧分页）。

    返回 ``{runs, total, page, page_size, truncated}``。

    - 本页行走协议 ``limit/offset`` 下沉读取，不再每次整读该任务全部
      历史行（含产物 JSON 快照）；
    - 持久化协议无独立 count 接口：总量单独读一次并做短 TTL 进程内
      缓存（写入侧终态回写会改变计数，缓存过期自动刷新），读取设
      ``_MAX_LIST_ROWS`` 上限防无界扫描；计数达上限时 ``truncated=true``，
      前端提示「仅统计最近 N 条」（分页本身不受限，仍可翻到更早记录）；
    - 租户维度（group/bot/user）按非空等值过滤，与任务列表口径一致。
    """
    page = max(1, int(page or 1))
    page_size = min(100, max(1, int(page_size or 20)))
    filters: dict[str, Any] = {"job_id": job_id, "service_id": service_id, "agent_id": agent_id}
    for key, value in (("group_id", group_id), ("bot_id", bot_id), ("user_id", user_id)):
        if isinstance(value, str) and value.strip():
            filters[key] = value.strip()

    try:
        store = await _require_store()
        rows = await store.list(
            _TABLE,
            filters=filters,
            order_by="id DESC",
            limit=page_size,
            offset=(page - 1) * page_size,
        )
    except Exception:  # noqa: BLE001
        logger.warning("[CronRun] list rows failed job=%s", job_id, exc_info=True)
        rows = []
    total = await _count_runs_cached(filters)
    items = [_row_to_run(row) for row in rows]
    truncated = total >= _MAX_LIST_ROWS
    return {
        "runs": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "truncated": truncated,
    }
