"""会话元数据管理模块"""
from __future__ import annotations

import copy
import json
import logging
import queue
import re
import shutil
import threading
from pathlib import Path
from typing import Any
from datetime import datetime, timezone

from jiuwenswarm.common.utils import get_agent_sessions_dir, is_persistable_session_id
from jiuwenswarm.server.runtime.session.work_mode import (
    DEFAULT_WEB_WORK_MODE,
    SUPPORTED_WORK_MODES,
    default_work_mode_for_channel,
    normalize_work_mode,
)

logger = logging.getLogger(__name__)


# ---------- 异步写入队列(与 session_history 保持一致的模式) ----------
_METADATA_QUEUE: queue.Queue[tuple[str, dict[str, Any], bool]] = queue.Queue(maxsize=5000)
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()
_FILE_LOCK = threading.Lock()

# 内存缓存: 解决异步写入时读取到陈旧磁盘数据的竞态条件
_METADATA_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()

# 会话标题自动生成的截取长度
_TITLE_MAX_LEN = 50
# 心跳任务会话目录前缀，不参与 session.list 等列表展示
_HEARTBEAT_SESSION_PREFIX = "heartbeat_"
# cron 执行会话目录前缀（gateway 每次执行新建一个，只增不删），不参与 session.list 列表
# ——客户端侧栏/desktopSession* 探活/web/tui 均不消费这些行（客户端磁盘兜底路径
# session-disk.ts 与 isInternalJiuwenSessionId 本就排除它们），扫描成本却随其累积线性上涨。
# 仅作用于 get_all_sessions_metadata（session.list 列表路径）；collect_all_sessions_metadata
# （项目统计/置顶聚合）口径不变。
_CRON_EXEC_SESSION_PREFIX = "__cron__"
_DELIVERY_KIND_SERVER_PUSH = "server_push"

# 匹配所有小写 XML 块:
# 如 <system-reminder>、<file-content>、<command-name> 等系统/工具注入内容
_INJECTED_TAG_RE = re.compile(
    r"<([a-z][\w-]*)(?:\s[^>]*)?>.*?</\1>\n?", re.DOTALL
)
# 匹配截断的 XML 开始标签（标题被 _TITLE_MAX_LEN 截断时可能只剩开始标签）
_INJECTED_TAG_START_RE = re.compile(
    r"<[a-z][\w-]*(?:\s[^>]*)?>?"
)


def _has_valid_work_mode(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in SUPPORTED_WORK_MODES


# ── 惰性迁移:读取时推断缺失字段并回写磁盘 ──────────────────────────────────
# 替代启动迁移 ``migrate_legacy_session_metadata_at_startup``:
#   - 单条读取 ``get_session_metadata`` 与批量读取 ``get_all_sessions_metadata`` /
#     ``collect_all_sessions_metadata`` 在读到老会话缺字段时按需推断并落盘。
#   - 批量入口构建一次 project 映射复用,避免 N+1 扫描 project_store。
#   - 仅写盘"确定性推断"结果;无法消歧的会话仍由运行期兜底返回稳定 schema,
#     不写盘(避免错误推断被持久化)。


def _build_project_lookup() -> tuple[
    dict[str, list[tuple[str, str]]], dict[str, str]
]:
    """构建 project 查找映射供 work_mode / project_id 推断使用。

    Returns:
        ``(dir_to_projects, id_to_work_mode)``:
        - ``dir_to_projects``: 规范化 ``project_dir`` →
          ``[(project_id, work_mode), ...]``,仅含 project_dir 非空的可见项目。
        - ``id_to_work_mode``: ``project_id`` → ``work_mode``,
          含所有项目(含隐藏/无 project_dir),用于 metadata 已有 project_id 时直接命中。

    任何异常降级为空映射,读取兜底仍能保证前端拿到稳定 schema。
    """
    try:
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects,
            _normalize_path_for_match,
        )
        dir_to_projects: dict[str, list[tuple[str, str]]] = {}
        id_to_work_mode: dict[str, str] = {}
        for p in list_projects(include_hidden=True, cache_bust=True):
            if p.project_id:
                id_to_work_mode[p.project_id] = p.work_mode
            if not p.project_dir or p.hidden:
                continue
            dir_to_projects.setdefault(
                _normalize_path_for_match(p.project_dir), []
            ).append((p.project_id, p.work_mode))
        return dir_to_projects, id_to_work_mode
    except Exception:
        return {}, {}


def _apply_metadata_defaults_with_inference(
    session_id: str,
    metadata: dict[str, Any],
    session_dir: Path | None = None,
    *,
    dir_to_projects: dict[str, list[tuple[str, str]]] | None = None,
    id_to_work_mode: dict[str, str] | None = None,
    enable_writeback: bool = True,
) -> dict[str, Any]:
    """统一兜底 + 推断缺失字段,并在确定性推断时异步写盘。

    三处读取入口(``get_session_metadata`` / ``get_all_sessions_metadata`` /
    ``collect_all_sessions_metadata``)共用本函数,消除兜底不一致。

    推断与写盘策略:
      - 常量默认字段(``project_dir``/``model``/``cron_id``/``pinned`` 等):
        ``setdefault`` 补默认值,不触发写盘(这些字段前端读到默认值即可,
        无需持久化)。
      - ``work_mode``: 缺失/非法时尝试双模式消歧推断(§5.3.4.1):
        - 确定性推断成功(同路径唯一 Project / 同路径双模式按 channel_id 消歧 /
          metadata 已有 project_id 命中真实 Project)→ 写盘持久化,避免后续重复推断。
        - 无法消歧(无 project_dir / 无 Project 命中 / 双模式且 channel_id 为空)
          → 按通道推断默认值兜底,不写盘。
      - ``project_id``: 缺失且能按 work_mode 反查到唯一真实 Project → 回填并写盘。
      - ``last_user_message_at``: 缺失时多级回退(``last_message_at`` →
        ``created_at`` → 目录 mtime),写盘持久化(否则老会话排序错乱)。

    Args:
        session_id: 会话 ID。
        metadata: 读取到的 metadata dict(可能缺字段)。原地修改并返回。
        session_dir: 会话目录 Path,用于 ``last_user_message_at`` 回退到 mtime。
        dir_to_projects: 批量入口预构建的 project_dir → projects 映射;
            ``None`` 时本函数自行构建(单条读取场景)。
        id_to_work_mode: 批量入口预构建的 project_id → work_mode 映射;
            ``None`` 时与 ``dir_to_projects`` 一起自行构建。
        enable_writeback: 是否允许写盘。批量入口在循环中调用时传 ``True``,
            但写盘走异步队列,不会阻塞读路径。

    Returns:
        原地修改后的 ``metadata`` dict(保证所有字段齐全且 ``work_mode`` 合法)。
    """
    if not isinstance(metadata, dict) or not metadata:
        return metadata

    # 标题清理(原三处入口都有,统一到此处)
    if metadata.get("title"):
        sanitized = _sanitize_title(metadata["title"])
        if sanitized != metadata["title"]:
            metadata["title"] = sanitized

    # 常量默认字段:不触发写盘
    metadata.setdefault("project_dir", "")
    metadata.setdefault("project_id", "")
    metadata.setdefault("model", "")
    metadata.setdefault("cron_id", "")
    metadata.setdefault("pinned", False)
    metadata.setdefault("pin_order", 0)
    metadata.setdefault("status", "idle")

    changed = False  # 是否有需要写盘的确定性推断

    # last_user_message_at: 多级回退
    # 优先用已有时间字段;不能用 ``or`` 短路——合法的 0.0 时间戳是 falsy。
    if "last_user_message_at" not in metadata:
        fallback = metadata.get("last_message_at")
        if fallback is None:
            fallback = metadata.get("created_at")
        if fallback is None and session_dir is not None:
            try:
                fallback = session_dir.stat().st_mtime
            except OSError:
                fallback = None
        try:
            metadata["last_user_message_at"] = (
                float(fallback) if fallback is not None else 0.0
            )
        except (TypeError, ValueError):
            if session_dir is not None:
                try:
                    metadata["last_user_message_at"] = session_dir.stat().st_mtime
                except OSError:
                    metadata["last_user_message_at"] = 0.0
            else:
                metadata["last_user_message_at"] = 0.0
        changed = True

    # work_mode: 先按通道推断兜底(保证返回值稳定),再尝试确定性推断写盘
    existing_wm = metadata.get("work_mode")
    if _has_valid_work_mode(existing_wm):
        metadata["work_mode"] = existing_wm.strip().lower()  # type: ignore[union-attr]
    else:
        # 兜底:按 channel_id 推断默认值,确保前端拿到稳定 schema
        metadata["work_mode"] = default_work_mode_for_channel(metadata.get("channel_id"))
        # 尝试确定性推断,成功则写盘持久化
        if dir_to_projects is None or id_to_work_mode is None:
            dir_to_projects, id_to_work_mode = _build_project_lookup()
        resolved_wm = _resolve_legacy_work_mode(
            metadata, dir_to_projects, id_to_work_mode
        )
        if resolved_wm is not None:
            metadata["work_mode"] = resolved_wm
            changed = True

    # project_id: 缺失时尝试按 work_mode 反查唯一真实 Project
    if not str(metadata.get("project_id") or "").strip():
        if dir_to_projects is None or id_to_work_mode is None:
            dir_to_projects, id_to_work_mode = _build_project_lookup()
        pp = _normalize_path_for_match_safe(str(metadata.get("project_dir") or ""))
        if pp and pp in dir_to_projects:
            candidates = dir_to_projects[pp]
            if len(candidates) == 1:
                metadata["project_id"] = candidates[0][0]
                changed = True
            else:
                # 同路径双模式:按已确定的 work_mode 选对应 project_id
                known_wm = metadata["work_mode"]
                for pid, pwm in candidates:
                    if pwm == known_wm:
                        metadata["project_id"] = pid
                        changed = True
                        break

    # 确定性推断成功时异步写盘(不阻塞读路径)
    if changed and enable_writeback:
        try:
            _enqueue_write(session_id, metadata, preserve_pin_fields=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("惰性迁移写回会话 %s 失败: %s", session_id, exc)

    return metadata


def _normalize_path_for_match_safe(path: str) -> str:
    """规范化路径用于跨平台匹配(容忍尾部分隔符/大小写差异)。

    与 :func:`project_store._normalize_path_for_match` 保持一致;
    导入失败时退化为原始字符串(仅影响 project_id 反查准确性,不影响读路径)。
    """
    try:
        from jiuwenswarm.server.runtime.session.project_store import (
            _normalize_path_for_match,
        )
        return _normalize_path_for_match(path)
    except Exception:
        return str(path or "")


def _sanitize_title(title: str) -> str:
    """清理标题中的系统注入 XML 标签。

    匹配所有小写 XML 标签（如 <system-reminder>、<file-content>、<command-name>），
    不匹配用户提及的大写 HTML/JSX（如 <Button>、<Component>）。

    处理两种情况：
    1. 完整的 <tag>...</tag> 块（正则移除）
    2. 被 _TITLE_MAX_LEN 截断的 <tag ... 开头（无闭合标签，整段丢弃）
    """
    if not title:
        return title
    cleaned = _INJECTED_TAG_RE.sub("", title).strip()
    if _INJECTED_TAG_START_RE.match(cleaned):
        return ""
    return cleaned


def _current_timestamp() -> float:
    """返回显式使用 UTC 时区的当前时间戳"""
    return datetime.now(timezone.utc).timestamp()


def _metadata_file(session_id: str) -> Path:
    """获取会话元数据文件路径"""
    session_dir = get_agent_sessions_dir() / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir / "metadata.json"


def _read_metadata(session_id: str, cache_bust: bool = False) -> dict[str, Any]:
    """读取会话元数据(优先从内存缓存读取,避免异步写入未落盘时读到陈旧数据)

    读路径不应产生副作用：即便 session 目录不存在，也不触发 mkdir，
    否则会导致仅查询(session.rename 无 title 参数时)隐式创建空 session 目录，
    污染 session.list 结果。

    Args:
        session_id: 会话 ID
        cache_bust: 强制跳过缓存，直接从磁盘读取（用于跨进程同步场景，如 session.list）
    """
    if not cache_bust:
        with _CACHE_LOCK:
            cached = _METADATA_CACHE.get(session_id)
            if cached is not None:
                return cached.copy()
    # cache_bust=True 或缓存没有数据时，强制读磁盘
    fpath = get_agent_sessions_dir() / session_id / "metadata.json"
    if not fpath.exists():
        return {}
    try:
        data = json.loads(fpath.read_text(encoding="utf-8") or '{}')
        if isinstance(data, dict):
            return data
    except Exception as exc:
        logger.warning("读取 metadata.json 失败: %s", exc)
    return {}


def _write_metadata_sync(
    session_id: str,
    metadata: dict[str, Any],
    preserve_pin_fields: bool = False,
) -> dict[str, Any]:
    """同步写入会话元数据(由后台 worker 或 fallback 调用)

    注意: 不更新 _METADATA_CACHE。缓存仅由 _enqueue_write 维护,
    避免 gateway 进程的 init_session_metadata 污染缓存导致后续
    读取不到 agentserver 进程写入的最新数据。
    """
    fpath = _metadata_file(session_id)
    to_write = metadata
    with _FILE_LOCK:
        if preserve_pin_fields and fpath.exists():
            try:
                current = json.loads(fpath.read_text(encoding="utf-8") or "{}")
                if isinstance(current, dict):
                    to_write = _merge_pin_fields(current, metadata)
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 metadata.json 置顶字段失败: %s", exc)
        from jiuwenswarm.common.config import dump_json_atomic

        dump_json_atomic(fpath, to_write)
    return to_write


def _merge_pin_fields(current: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    merged = metadata.copy()
    if "pinned" in current:
        merged["pinned"] = bool(current.get("pinned"))
    if "pin_order" in current:
        merged["pin_order"] = int(current.get("pin_order") or 0)
    return merged


def _merge_pin_fields_from_disk(session_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    """Preserve latest disk pin state for async writes that do not own pin fields."""
    fpath = get_agent_sessions_dir() / session_id / "metadata.json"
    if not fpath.exists():
        return metadata
    try:
        with _FILE_LOCK:
            current = json.loads(fpath.read_text(encoding="utf-8") or "{}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 metadata.json 置顶字段失败: %s", exc)
        return metadata
    if not isinstance(current, dict):
        return metadata

    return _merge_pin_fields(current, metadata)


def _ensure_worker_started() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return

        def _worker() -> None:
            while True:
                sid, metadata, preserve_pin_fields = _METADATA_QUEUE.get()
                try:
                    written = _write_metadata_sync(
                        sid,
                        metadata,
                        preserve_pin_fields=preserve_pin_fields,
                    )
                    if preserve_pin_fields:
                        with _CACHE_LOCK:
                            _METADATA_CACHE[sid] = written.copy()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("metadata 异步写入失败: %s", exc)
                finally:
                    _METADATA_QUEUE.task_done()

        t = threading.Thread(target=_worker, name="session-metadata-writer", daemon=True)
        t.start()
        _WORKER_STARTED = True


def _enqueue_write(
    session_id: str,
    metadata: dict[str, Any],
    sync_write: bool = False,
    preserve_pin_fields: bool = False,
) -> None:
    """将写入操作放入异步队列,队列满时退化为同步写。

    ``sync_write=True`` 时跳过异步队列,在更新缓存后直接同步落盘。
    用于跨进程敏感写入(如 ``set_session_pinned``):返回前必须落盘,
    否则只读磁盘的另一进程(AgentServer)会读到陈旧数据。

    注意: ``_write_metadata_sync`` 本身不更新缓存,缓存更新统一在此函数
    顶部完成,与异步路径行为一致,避免 ``init_session_metadata`` 污染缓存。
    """
    # 同步写先落盘再更新缓存，失败时不得把未提交状态暴露给后续请求。
    if preserve_pin_fields:
        metadata = _merge_pin_fields_from_disk(session_id, metadata)
    if sync_write:
        written = _write_metadata_sync(
            session_id,
            metadata,
            preserve_pin_fields=preserve_pin_fields,
        )
        with _CACHE_LOCK:
            _METADATA_CACHE[session_id] = written.copy()
        return
    # 异步写保持立即可见，由后台 worker 完成持久化。
    with _CACHE_LOCK:
        _METADATA_CACHE[session_id] = metadata.copy()
    _ensure_worker_started()
    try:
        _METADATA_QUEUE.put_nowait((session_id, metadata, preserve_pin_fields))
    except queue.Full:
        if preserve_pin_fields:
            metadata = _merge_pin_fields_from_disk(session_id, metadata)
            with _CACHE_LOCK:
                _METADATA_CACHE[session_id] = metadata.copy()
        written = _write_metadata_sync(
            session_id,
            metadata,
            preserve_pin_fields=preserve_pin_fields,
        )
        if preserve_pin_fields:
            with _CACHE_LOCK:
                _METADATA_CACHE[session_id] = written.copy()


# checkpointer 快照覆盖到的 history 尾（"快照尾指纹"）。
# 默认 agent 每轮结束由框架侧 save_contexts+commit 落快照，jiuwenswarm 在轮末
# 把该轮 request_id 记入本 key；warmup 从快照恢复时以它为 synced tail，
# refresh 才能把"快照之后追加的历史"（典型：团队期记录不经默认 agent，
# 快照停在装团前）增量补回。无记录（老会话）时调用方回退磁盘尾=旧行为。
_SNAPSHOT_TAIL_KEY = "context_snapshot_tail"


def get_context_snapshot_tail(session_id: str) -> str | None:
    """读取快照尾指纹；无记录返回 None。"""
    value = str(_read_metadata(session_id).get(_SNAPSHOT_TAIL_KEY) or "").strip()
    return value or None


def clear_context_snapshot_tail(session_id: str) -> None:
    """清除快照尾指纹（如 rewind 清空全部历史后，快照覆盖尾归零）。"""
    sid = (session_id or "").strip()
    if not sid:
        return
    metadata = _read_metadata(sid)
    if _SNAPSHOT_TAIL_KEY not in metadata:
        return
    metadata.pop(_SNAPSHOT_TAIL_KEY, None)
    _enqueue_write(sid, metadata)


def set_context_snapshot_tail(session_id: str, request_id: Any) -> None:
    """轮末记录快照尾指纹（同值短路，同步落盘）。

    只在框架轮末保存（save_contexts+commit）之后调用——记录超前于快照会让
    refresh 误判"已同步"而丢增量；落后的记录（宕机窗）只会让下次 warmup 后
    refresh 多补 ≤1 轮增量，方向安全。同步写为把该崩溃窗压到最小。
    会话目录无 metadata（非常规会话/单测）时静默跳过，不隐式建目录。
    """
    sid = (session_id or "").strip()
    rid = str(request_id or "").strip()
    if not sid or not rid:
        return
    metadata = _read_metadata(sid)
    if not metadata:
        return
    if str(metadata.get(_SNAPSHOT_TAIL_KEY) or "") == rid:
        return
    metadata[_SNAPSHOT_TAIL_KEY] = rid
    _enqueue_write(sid, metadata, sync_write=True)


def _auto_title(content: str) -> str:
    """从首条用户消息自动生成会话标题"""
    # 先剥离所有小写 XML 注入标签，
    # 避免将系统提示/文件注入/工具标签误识别为会话标题
    cleaned = _INJECTED_TAG_RE.sub("", content).strip()
    if not cleaned:
        return ""
    title = cleaned.replace("\n", " ")
    if len(title) > _TITLE_MAX_LEN:
        title = title[:_TITLE_MAX_LEN] + "..."
    return title


def init_session_metadata(
    *,
    session_id: str,
    channel_id: str = "",
    user_id: str = "",
    title: str = "",
    mode: str = "unknown",
    team_name: str = "",
    team_template_id: str = "",
    project_dir: str = "",
    project_id: str = "",
    model: str = "",
    cron_id: str = "",
    work_mode: str = "",
    expert_id: str = "",
    expert_type: str = "agent",
    channel_metadata: dict[str, Any] | None = None,
) -> None:
    """初始化会话元数据(同步写,确保创建后立即可读)

    ``channel_metadata`` 可选：TUI ``session.create`` 需在首条聊天前写入
    ``cwd``/``project_dir``，供 ``/resume`` current-dir 过滤（见 Issue #2503）。
    """
    if not is_persistable_session_id(session_id):
        # 空 id 或 "default"（上游 or "default" 兜底占位符）拒绝落盘：
        # 这类 id 不是真实会话，落盘只会凭空 mkdir 出空的 default 目录。
        logger.debug("init_session_metadata: non-persistable session_id=%r, skip", session_id)
        return
    # work_mode：未传时按 channel_id 推断默认值（tui→code，其他→work）
    resolved_work_mode = (
        normalize_work_mode(work_mode, default=default_work_mode_for_channel(channel_id))
        if not (isinstance(work_mode, str) and work_mode.strip())
        else normalize_work_mode(work_mode)
    )
    metadata = {
        "session_id": session_id,
        "channel_id": channel_id,
        "user_id": user_id,
        "created_at": _current_timestamp(),
        "last_message_at": _current_timestamp(),
        "title": title,
        "message_count": 0,
        "mode": mode,
        "team_name": team_name,
        "team_template_id": team_template_id,
        "round_id": 0,
        "project_dir": project_dir,
        "project_id": project_id,
        "model": model,
        "cron_id": cron_id,
        "last_user_message_at": _current_timestamp(),
        "pinned": False,
        "pin_order": 0,
        "status": "idle",
        "work_mode": resolved_work_mode,
        "expert_id": expert_id,
        "expert_type": expert_type,
        # 粘性留痕：建会话即绑团时直接置 "team"（卸载团不清，供切换弹窗判定）
        "was_expert_type": "team" if expert_type == "team" else "",
        # 最近绑定记录：建会话即绑定时同步（卸载时不清，供归档面板 roster 解析）
        "last_expert_id": expert_id,
    }
    if isinstance(channel_metadata, dict) and channel_metadata:
        metadata["channel_metadata"] = channel_metadata
    _write_metadata_sync(session_id, metadata)


def update_session_metadata(
    *,
    session_id: str,
    channel_id: str | None = None,
    user_id: str | None = None,
    title: str | None = None,
    clear_title: bool = False,
    increment_message_count: bool = False,
    set_message_count: int | None = None,
    user_content: str | None = None,
    channel_metadata: dict[str, Any] | None = None,
    mode: str | None = None,
    team_name: str | None = None,
    team_template_id: str | None = None,
    accent_color: str | None = None,
    project_dir: str | None = None,
    project_id: str | None = None,
    model: str | None = None,
    last_user_message_at: float | None = None,
    pinned: bool | None = None,
    pin_order: int | None = None,
    touch_last_message_at: bool = True,
    cache_bust: bool = False,
    sync: bool = False,
    sync_write: bool = False,
    work_mode: str | None = None,
    expert_id: str | None = None,
    expert_type: str | None = None,
    was_expert_type: str | None = None,
    last_expert_id: str | None = None,
    permission_profile: str | None = None,
    permission_round: dict[str, Any] | None = None,
) -> None:
    """更新会话元数据(异步写入,不阻塞调用方)

    title 语义(保持历史防御契约)：
      - title=None  → 不修改（默认）
      - title="x"   → 设置为 "x"
      - title=""    → 忽略（防御意外空值覆盖已有标题）
      - 若需显式清除标题，请设置 clear_title=True

    pinned / pin_order 语义：覆盖式，由 session.pin handler 传入；
    未传(None)时不修改。紧凑重编号由 handler 层统一完成。

    touch_last_message_at：是否刷新 ``last_message_at`` 为当前时刻。默认 ``True``
    (消息追加等场景)。纯状态更新(如 ``set_session_pinned`` 的置顶/重编号)应传
    ``False``,避免腐蚀最后消息时间,破坏 session.list 排序与前端展示。

    cache_bust：是否强制读盘(跳过内存缓存)。默认 ``False``。
    跨进程同步场景(如 ``set_session_pinned`` 的重编号)应传 ``True``,
    避免 Gateway 缓存中的陈旧数据覆盖 AgentServer 的并发更新。

    sync_write：是否在返回前同步落盘。默认 ``False``(走异步队列)。
    跨进程敏感写入(如 ``set_session_pinned`` 的置顶/取消置顶/重编号)应传
    ``True``:返回成功前落盘,否则只读磁盘的另一进程(AgentServer)在窗口期
    内会读到陈旧数据,后续整份 metadata 回写会覆盖刚写入的 ``pinned`` 状态。
    """
    if not is_persistable_session_id(session_id):
        # 空 id 或 "default"（上游 or "default" 兜底占位符）拒绝落盘：
        # 避免凭空 mkdir 出空的 default 会话目录。
        logger.debug("update_session_metadata: non-persistable session_id=%r, skip", session_id)
        return
    metadata = _read_metadata(session_id, cache_bust=cache_bust)

    if not metadata:
        # 如果元数据不存在,创建新的(外部渠道隐式创建 session 的兜底)
        # 自动生成标题: 当 title 为空且提供了用户消息内容时
        auto_title = ""
        if not title and user_content:
            auto_title = _auto_title(user_content)
        # work_mode：未传时按 channel_id 推断默认值
        #
        # 注意：本分支是"metadata 不存在时新建"，每次都用当次请求的 work_mode
        # 重新构建整个 metadata dict，没有"首次锁定"概念。理论上若两次
        # update_session_metadata 调用之间 metadata 文件尚未落盘（_METADATA_QUEUE
        # 异步写入），第二次调用会覆盖第一次的 work_mode。考虑到：
        #   1. 实际场景下同一 session 的首次 init_session_metadata 已写入磁盘，
        #      极少走到这个兜底新建分支；
        #   2. 队列写入延迟在毫秒级，并发覆盖概率极低；
        #   3. 即便覆盖，work_mode 也来自同一通道的请求推断，结果一致；
        # 因此当前不做额外加锁保护。若未来出现跨通道并发创建同一 session 的
        # 场景，需在此处加文件锁或前置 init_session_metadata 强制写盘。
        resolved_work_mode = (
            normalize_work_mode(work_mode, default=default_work_mode_for_channel(channel_id))
            if not (isinstance(work_mode, str) and work_mode.strip())
            else normalize_work_mode(work_mode)
        )
        metadata = {
            "session_id": session_id,
            "channel_id": channel_id or "",
            "user_id": user_id or "",
            "created_at": _current_timestamp(),
            "last_message_at": _current_timestamp(),
            "title": title or auto_title,
            "message_count": 1 if increment_message_count else 0,
            "mode": mode if mode is not None else "unknown",
            "team_name": team_name or "",
            "team_template_id": team_template_id or "",
            "round_id": 0,
            "project_dir": project_dir or "",
            "project_id": project_id or "",
            "model": model or "",
            "cron_id": "",
            "last_user_message_at": last_user_message_at if last_user_message_at is not None else _current_timestamp(),
            "pinned": bool(pinned),
            "pin_order": pin_order if pin_order is not None else 0,
            "status": "idle",
            "work_mode": resolved_work_mode,
            "expert_id": expert_id or "",
            "expert_type": expert_type or "agent",
        }
        # 首次创建时写入 channel_metadata
        if channel_metadata:
            metadata["channel_metadata"] = channel_metadata
    else:
        # 更新现有元数据
        if channel_id is not None:
            metadata["channel_id"] = channel_id
        if user_id is not None:
            metadata["user_id"] = user_id
        if mode is not None:
            metadata["mode"] = mode
        if team_name is not None:
            metadata["team_name"] = team_name
        if team_template_id is not None:
            metadata["team_template_id"] = team_template_id
        if accent_color is not None:
            metadata["accent_color"] = accent_color
        # model：覆盖式——每次请求更新为本次模型
        if model is not None:
            metadata["model"] = model
        # last_user_message_at：覆盖式——仅在用户消息时由调用方传入
        if last_user_message_at is not None:
            metadata["last_user_message_at"] = last_user_message_at
        # pinned / pin_order：覆盖式——由 session.pin handler 传入
        if pinned is not None:
            metadata["pinned"] = bool(pinned)
        if pin_order is not None:
            metadata["pin_order"] = int(pin_order)
        # project_dir：首次锁定——仅当当前值为空时写入，后续不覆盖
        if project_dir and not metadata.get("project_dir"):
            metadata["project_dir"] = project_dir
        # project_id：首次锁定——仅当当前值为空时写入，后续不覆盖
        if project_id and not metadata.get("project_id"):
            metadata["project_id"] = project_id
        # work_mode：首次锁定——仅当当前值为空或非法时写入，后续不覆盖
        # （与 project_dir/project_id 一致语义，避免会话跨 work_mode 切换导致归属混乱）
        if work_mode:
            normalized_wm = normalize_work_mode(work_mode)
            existing_wm = metadata.get("work_mode")
            if not _has_valid_work_mode(existing_wm):
                metadata["work_mode"] = normalized_wm
        # expert_id：覆盖式——专家绑定/切换/退出由 expert.load / expert.unload 显式驱动，
        # "" 表示清除（退出专家）
        if expert_id is not None:
            metadata["expert_id"] = expert_id
        # expert_type：覆盖式——"agent"（单专家）| "team"（专家团），与 expert_id 联动写入
        if expert_type is not None:
            metadata["expert_type"] = expert_type
        # was_expert_type：粘性留痕——绑团时写 "team"，卸载团只清 expert_* 四字段、
        # 此字段保留（会话"用过团协作"的跨重启证据，前端切换弹窗判定用）
        if was_expert_type is not None:
            metadata["was_expert_type"] = was_expert_type
        # last_expert_id：最近绑定过的专家 id——卸载时保留（退团后归档成员面板的
        # roster 解析源：成员头像/展示名按包解析，跨重启不丢）
        if last_expert_id is not None:
            metadata["last_expert_id"] = last_expert_id
        # 显式清除优先级高于 title 入参
        if clear_title:
            metadata["title"] = ""
        elif title:
            metadata["title"] = title
        if increment_message_count:
            metadata["message_count"] = metadata.get("message_count", 0) + 1
        if set_message_count is not None:
            metadata["message_count"] = set_message_count

        # 自动生成标题: 当 title 为空且提供了用户消息内容时
        if not metadata.get("title") and user_content:
            metadata["title"] = _auto_title(user_content)

        # channel_metadata 仅在首次为空时补充写入（不覆盖）
        if channel_metadata and not metadata.get("channel_metadata"):
            metadata["channel_metadata"] = channel_metadata

        # 更新最后消息时间(可由 touch_last_message_at=False 关闭,供置顶重编号等
        # 非消息操作复用本函数而不腐蚀 last_message_at 语义)
        if touch_last_message_at:
            metadata["last_message_at"] = _current_timestamp()

    if permission_profile is not None:
        from jiuwenswarm.common.permission_invocation import explicit_permission_profile

        metadata["permission_profile"] = explicit_permission_profile({"permission_profile": permission_profile})
    if permission_round is not None:
        metadata["permission_round"] = copy.deepcopy(permission_round)

    _enqueue_write(
        session_id,
        metadata,
        sync_write=sync_write or sync,
        preserve_pin_fields=pinned is None and pin_order is None,
    )


def sync_session_request_metadata(
    *,
    session_id: str,
    channel_id: str | None = None,
    mode: str | None = None,
    model: str | None = None,
    project_dir: str | None = None,
    project_id: str | None = None,
    cron_id: str | None = None,
    last_user_message_at: float | None = None,
    is_chat_turn: bool = True,
    explicit_mode_provided: bool = False,
    explicit_model_provided: bool = False,
    work_mode: str | None = None,
    xiaoyi_session_id: str | None = None,
    xiaoyi_task_id: str | None = None,
    xiaoyi_conversation_id: str | None = None,
    xiaoyi_root_session_id: str | None = None,
) -> str | None:
    """校验请求带来的参数与磁盘 metadata.json 是否需要更新，并按字段语义写入。

    本接口是「请求级参数 → 会话级元数据」的统一校验/同步入口，职责是：
    对比本次请求携带的参数与磁盘已持久化的 metadata，按各字段语义决定写不写。
    不负责参数来源解析（那由渠道层 ``resolve_request_project_dir`` 等纯解析函数完成）。

    字段语义：
      - project_dir：**首次锁定，不可改**。磁盘为空则写入请求值（首次锁定）；
        磁盘已有值且与请求值不一致 → 记 warning（说明会话被换项目目录了，有问题），**不覆盖**。
      - model：**显式覆盖式**——仅当请求方显式携带 model（explicit_model_provided=True）
        时才覆盖磁盘值；未显式携带（如只读 RPC）则保持磁盘原值，不把进程 MODEL_NAME
        默认值回写覆盖用户在该会话用 /model 切换过的模型。
      - last_user_message_at：**仅 chat 轮次刷新**——``last_user_message_at=None`` 时
        不覆盖磁盘值（调用方对只读 RPC 应传 None）。
      - last_message_at：**仅 chat 轮次刷新**（``is_chat_turn=True``）。其语义为
        「agent 最后输出时间」，只读 RPC 无 agent 输出，不应刷新；否则点击技能按钮等
        只读查询会把历史会话的 ``last_message_at``/排序时间刷新成「现在」，导致旧会话
        被置顶。
      - mode：**显式覆盖式**——仅当请求方显式携带 mode（explicit_mode_provided=True）
        时才覆盖磁盘值；未显式携带（如只读 RPC 用默认推断值）则保持磁盘原值，不腐蚀
        已锁定的会话 mode（如 team 会话被只读 RPC 默认推断成 agent）。调用方应传入
        canonical mode（"agent.plan"/"team"）。与 append_history_record 联动一致。

    Args:
        session_id: 会话 ID（空则直接返回 None，不做任何操作）
        channel_id / mode / model / last_user_message_at: 请求级参数，按上述语义写入
        project_dir: 请求携带的项目目录候选值，用于首次锁定
        explicit_mode_provided: 请求是否「显式」携带了 mode；False 时 mode 字段不写盘
        explicit_model_provided: 请求是否「显式」携带了 model；False 时 model 字段不写盘
        is_chat_turn: 本次请求是否为真实 chat 轮次（CHAT_SEND/CHAT_RESUME/CHAT_ANSWER）；
            False 时 ``last_message_at`` 不刷新。默认 True（向后兼容存量调用方）。

    Returns:
        本会话**生效**的 project_dir：磁盘已锁定则返回锁定值，否则返回请求候选值
        （首次锁定后即为该值）；无 session_id 或无候选值时返回 None。

    读盘策略：始终 ``cache_bust=True`` 强制读磁盘。本接口由 AgentServer 进程
    调用,而 ``pinned``/``pin_order`` 由 Gateway 进程写入;AgentServer 的内存
    缓存可能陈旧(上一轮聊天留下的 ``pinned=False``)。若用缓存值整份回写,
    会覆盖 Gateway 刚落盘的置顶状态。强制读盘确保本进程只保留磁盘最新值,
    不主动改 ``pinned``/``pin_order``(仅写请求级字段)。
    """
    session_id = (session_id or "").strip()
    if not session_id:
        return None

    metadata = _read_metadata(session_id, cache_bust=True)
    effective_project_dir: str | None = None

    if not metadata:
        # 会话元数据不存在：兜底新建（外部渠道隐式创建 session 的场景）
        now = _current_timestamp()
        # work_mode：未传时按 channel_id 推断默认值
        resolved_work_mode = (
            normalize_work_mode(work_mode, default=default_work_mode_for_channel(channel_id))
            if not (isinstance(work_mode, str) and work_mode.strip())
            else normalize_work_mode(work_mode)
        )
        metadata = {
            "session_id": session_id,
            "channel_id": channel_id or "",
            "user_id": "",
            "created_at": now,
            "last_message_at": now,
            "title": "",
            "message_count": 0,
            "mode": mode if (mode is not None and explicit_mode_provided) else "unknown",
            "team_name": "",
            "team_template_id": "",
            "round_id": 0,
            "project_dir": project_dir or "",
            "project_id": project_id or "",
            "model": model if (model is not None and explicit_model_provided) else "",
            "cron_id": cron_id or "",
            "last_user_message_at": last_user_message_at if last_user_message_at is not None else now,
            "pinned": False,
            "pin_order": 0,
            "status": "idle",
            "work_mode": resolved_work_mode,
            "xiaoyi_session_id": xiaoyi_session_id or "",
            "xiaoyi_task_id": xiaoyi_task_id or "",
            "xiaoyi_conversation_id": xiaoyi_conversation_id or "",
            "xiaoyi_root_session_id": xiaoyi_root_session_id or "",
        }
        effective_project_dir = project_dir or None
    else:
        # 校验 project_dir：首次锁定 / 不一致告警不覆盖
        locked_project = metadata.get("project_dir")
        if isinstance(locked_project, str) and locked_project.strip():
            # 已锁定：以磁盘值为准
            effective_project_dir = locked_project.strip()
            # 请求带了不同值 → 告警（会话被换项目目录，有问题），但不覆盖
            if project_dir and project_dir.strip() and project_dir.strip() != effective_project_dir:
                logger.warning(
                    "会话 %s 的 project_dir 已锁定为 %s，忽略请求带来的不一致值 %s（锁定不可改）",
                    session_id, effective_project_dir, project_dir.strip(),
                )
        elif project_dir and project_dir.strip():
            # 未锁定且请求带了值 → 首次锁定写入
            metadata["project_dir"] = project_dir.strip()
            effective_project_dir = project_dir.strip()

        # project_id：首次锁定，已锁定则忽略请求值（与 project_dir 一致，不可改）
        if project_id and not (isinstance(metadata.get("project_id"), str) and metadata.get("project_id", "").strip()):
            metadata["project_id"] = project_id
        # cron_id：首次锁定，已锁定则忽略请求值（会话来源标记，与 project_id 一致不可改）
        if cron_id and not (isinstance(metadata.get("cron_id"), str) and metadata.get("cron_id", "").strip()):
            metadata["cron_id"] = cron_id

        # work_mode：首次锁定——仅当磁盘值为空或非法时写入，后续不覆盖
        # （与 project_dir/project_id 一致语义，避免会话跨 work_mode 切换导致归属混乱）
        if work_mode:
            normalized_wm = normalize_work_mode(work_mode)
            existing_wm = metadata.get("work_mode")
            if not _has_valid_work_mode(existing_wm):
                metadata["work_mode"] = normalized_wm

        # model：显式覆盖式——仅当请求方显式携带 model 才覆盖；
        # 未显式携带（如只读 RPC 回退到进程 MODEL_NAME）则保持磁盘原值，
        # 不覆盖用户在该会话用 /model 切换过的模型
        if model is not None and explicit_model_provided:
            metadata["model"] = model
        # last_user_message_at：覆盖式
        if last_user_message_at is not None:
            metadata["last_user_message_at"] = last_user_message_at
        # mode：显式覆盖式——仅当请求方显式携带 mode 才覆盖；
        # 未显式携带（如只读 RPC 默认推断）则保持磁盘原值，不腐蚀已锁定的会话 mode
        if mode is not None and explicit_mode_provided:
            metadata["mode"] = mode
        if channel_id is not None:
            metadata["channel_id"] = channel_id
        # xiaoyi 平台回发寻址（物理回发地址/任务 id/逻辑会话 id）：覆盖式——
        # 手机每条消息都带最新值；桌面续轮不带（None）则保持磁盘值，渠道回发
        # 始终能命中物理回发地址，不会兜底出新的 sessionId（手机侧新建会话）。
        for key, value in (
            ("xiaoyi_session_id", xiaoyi_session_id),
            ("xiaoyi_task_id", xiaoyi_task_id),
            ("xiaoyi_conversation_id", xiaoyi_conversation_id),
            ("xiaoyi_root_session_id", xiaoyi_root_session_id),
        ):
            if value is not None and str(value).strip():
                metadata[key] = str(value).strip()
        # last_message_at：仅 chat 轮次刷新。语义为「agent 最后输出时间」，
        # 只读 RPC 无 agent 输出，不应刷新——否则只读查询会把历史会话的排序时间
        # 刷新成「现在」，导致旧会话被置顶。
        if is_chat_turn:
            metadata["last_message_at"] = _current_timestamp()

    _enqueue_write(session_id, metadata, preserve_pin_fields=True)
    return effective_project_dir


def get_session_metadata(
    session_id: str,
    cache_bust: bool = False,
    *,
    enable_writeback: bool = True,
) -> dict[str, Any]:
    """获取会话元数据

    Args:
        session_id: 会话 ID
        cache_bust: 强制跳过缓存，直接从磁盘读取（用于跨进程同步场景）
        enable_writeback: 是否允许推断后异步写盘持久化。默认 ``True`` 保持
            原行为;只读校验场景(如 ``discard_turn_changes`` 的绑定校验)应传
            ``False``,避免读路径触发写盘副作用,同时仍享受推断能力(存量会话
            缺 ``project_id`` 时可从 ``project_dir`` 反查补全,避免误拒)。
    """
    metadata = _read_metadata(session_id, cache_bust)
    if isinstance(metadata, dict) and metadata:
        metadata = _apply_metadata_defaults_with_inference(
            session_id,
            metadata,
            session_dir=get_agent_sessions_dir() / session_id,
            enable_writeback=enable_writeback,
        )
        metadata.setdefault("team_name", "")
        metadata.setdefault("team_template_id", "")
        metadata.setdefault("expert_id", "")
        # 存量会话无 expert_type 字段：默认单专家，零迁移
        metadata.setdefault("expert_type", "agent")
        # 存量会话无 was_expert_type：默认从未绑团，零迁移
        metadata.setdefault("was_expert_type", "")
        # 存量会话无 last_expert_id：默认无（归档面板解析降级为首字回退），零迁移
        metadata.setdefault("last_expert_id", "")
    return metadata


def session_metadata_exists(session_id: str) -> bool:
    """只读判断会话是否已落盘（``metadata.json`` 存在）。

    传输层 session_id 不一定代表真实会话：连接未携带 session_id 时由
    ``_make_session_id()`` 铸造的占位 id（如桌面定时任务面板经命名管道建任务）
    永远不会落盘。调用方（如 ``cron.job.create`` 回填任务源会话）必须先用本
    函数校验，否则占位 id 会被写成 ``job.session_id``，产物投递兜底再按它
    append 历史时凭空建出无 query、无项目归属的空会话。

    读路径无副作用（不 mkdir、不写回），可安全用于 RPC handler。
    """
    sid = (session_id or "").strip()
    if not sid or not is_persistable_session_id(sid):
        return False
    return bool(_read_metadata(sid, cache_bust=True))


# 会话级 pin 重编号全局序列化锁:保障「设置目标 → 收集所有置顶 → 重编号 → 写回」全过程原子性。
# Gateway 为会话级 pin 的唯一写入方(仅经 Web 本地 handler 处理,不转发 AgentServer)。
_SESSION_PIN_LOCK = threading.Lock()


def set_session_pinned(session_id: str, pinned: bool) -> tuple[bool, int] | None:
    """置顶/取消置顶会话,并对所有置顶会话紧凑重编号为 1..N。幂等。

    整个操作在进程内全局锁内完成:
      1. 设置目标会话 ``pinned``(取消时同步清零 ``pin_order``);
      2. 扫描全部会话,收集 ``pinned=True`` 的会话;
      3. 按 ``pin_order`` 升序稳定排序,重新分配 1..N(消除间隙);
      4. 逐个写回。

    新置顶的会话 ``pin_order`` 默认为 0,排序后置于最前(即新置顶会显示在置顶区顶部)。
    非置顶会话 ``pin_order`` 置 0。幂等:对已处于目标状态的会话再次操作视为成功。

    所有写入均以 ``touch_last_message_at=False`` 调用 ``update_session_metadata``:
    置顶不是消息,不应刷新 ``last_message_at``(否则会腐蚀 ``session.list`` 排序与
    ``SessionInfo`` 展示的「最后消息时间」语义)。

    Args:
        session_id: 目标会话 ID
        pinned: ``True``=置顶,``False``=取消置顶

    Returns:
        ``(操作后的 pinned, 操作后的 pin_order)``;会话不存在(metadata 缺失)时返回 ``None``。
        取消置顶时 ``pin_order`` 恒为 0。
    """
    with _SESSION_PIN_LOCK:
        meta = _read_metadata(session_id, cache_bust=True)
        if not meta:
            return None
        # 1. 设置目标会话 pinned 状态(保留原 pin_order 供重编号排序,取消时清零)
        #    全部 sync_write=True:跨进程敏感写入,返回前必须落盘,否则只读磁盘的
        #    AgentServer 在窗口期内读到旧值,后续整份 metadata 回写会覆盖 pinned 状态。
        if pinned:
            update_session_metadata(
                session_id=session_id, pinned=True,
                touch_last_message_at=False, cache_bust=True, sync_write=True,
            )
        else:
            update_session_metadata(
                session_id=session_id, pinned=False, pin_order=0,
                touch_last_message_at=False, cache_bust=True, sync_write=True,
            )

        # 2. 收集所有置顶会话(读缓存:步骤 1 刚把新状态写入缓存,cache_bust=False
        #    能立即看到;且 pinned/pin_order 仅由 Gateway 进程写入,缓存即权威源。
        #    若用 cache_bust=True 读盘,异步写入未落盘时会读到步骤 1 之前的旧状态,
        #    导致取消置顶的会话被重新纳入重编号而又写回 pinned=True。)
        sessions_dir = get_agent_sessions_dir()
        pinned_list: list[tuple[str, int]] = []
        if sessions_dir.is_dir():
            for session_dir in sessions_dir.iterdir():
                if not session_dir.is_dir():
                    continue
                sid = session_dir.name
                if sid.startswith(_HEARTBEAT_SESSION_PREFIX):
                    continue
                m = _read_metadata(sid)
                if not m:
                    continue
                if m.get("pinned"):
                    pinned_list.append((sid, int(m.get("pin_order", 0))))

        # 3. 升序排序 + 4. 紧凑重编号写回(force disk read 避免回滚覆盖)
        pinned_list.sort(key=lambda x: x[1])
        new_orders: dict[str, int] = {}
        for idx, (sid, _old) in enumerate(pinned_list, start=1):
            update_session_metadata(
                session_id=sid, pinned=True, pin_order=idx,
                touch_last_message_at=False, cache_bust=True, sync_write=True,
            )
            new_orders[sid] = idx

        return pinned, new_orders.get(session_id, 0)


def increment_session_round_count(session_id: str) -> int:
    """递增并持久化 session 的 round_id，返回递增后的值。

    - 首次调用时从 metadata 中读取 round_id（默认 0），先 ++ 再返回。
    - 持久化到 session metadata，确保重启后 round_id 不丢失。
    """
    if not is_persistable_session_id(session_id):
        # 空 id 或 "default"（上游兜底占位符）拒绝落盘，避免凭空 mkdir
        # 出空的 default 会话目录。
        logger.debug("increment_session_round_count: non-persistable session_id=%r, skip", session_id)
        return 0
    metadata = _read_metadata(session_id)
    current_round = int(metadata.get("round_id", 0))
    new_round = current_round + 1
    metadata["round_id"] = new_round
    metadata["last_message_at"] = _current_timestamp()
    _enqueue_write(session_id, metadata, preserve_pin_fields=True)
    return new_round


def remove_session_metadata_cache(session_id: str) -> None:
    """Remove cached session metadata after the session directory is deleted."""
    with _CACHE_LOCK:
        _METADATA_CACHE.pop(session_id, None)


def set_session_delivery_context(
    *,
    session_id: str,
    channel_id: str | None,
    source_request_id: str | None,
    route_metadata: dict[str, Any] | None,
    delivery_kind: str = _DELIVERY_KIND_SERVER_PUSH,
) -> dict[str, Any]:
    """刷新 session 级 delivery context，供异步 server_push 恢复路由上下文。"""
    if not is_persistable_session_id(session_id):
        # 空 id 或 "default"（上游兜底占位符）拒绝落盘，避免凭空 mkdir
        # 出空的 default 会话目录。
        logger.debug("set_session_delivery_context: non-persistable session_id=%r, skip", session_id)
        return {}
    metadata = _read_metadata(session_id)
    current_context_raw = metadata.get("delivery_context")
    current_context = (
        copy.deepcopy(current_context_raw)
        if isinstance(current_context_raw, dict)
        else {}
    )

    normalized_channel_id = str(
        channel_id
        or current_context.get("channel_id")
        or metadata.get("channel_id")
        or ""
    ).strip()
    normalized_request_id = str(
        source_request_id or current_context.get("source_request_id") or ""
    ).strip()

    previous_route_metadata = current_context.get("route_metadata")
    if not isinstance(previous_route_metadata, dict):
        previous_route_metadata = None

    normalized_route_metadata = (
        copy.deepcopy(route_metadata)
        if isinstance(route_metadata, dict) and route_metadata
        else previous_route_metadata
    )

    if not metadata:
        metadata = {
            "session_id": session_id,
            "channel_id": normalized_channel_id,
            "user_id": "",
            "created_at": _current_timestamp(),
            "last_message_at": _current_timestamp(),
            "title": "",
            "message_count": 0,
            "mode": "unknown",
            "round_id": 0,
            "project_dir": "",
            "project_id": "",
            "model": "",
            "last_user_message_at": _current_timestamp(),
            "pinned": False,
            "pin_order": 0,
            "status": "idle",
        }
    else:
        if normalized_channel_id:
            metadata["channel_id"] = normalized_channel_id
        metadata["last_message_at"] = _current_timestamp()

    delivery_context: dict[str, Any] = {
        "delivery_kind": str(delivery_kind or _DELIVERY_KIND_SERVER_PUSH).strip()
        or _DELIVERY_KIND_SERVER_PUSH,
        "session_id": session_id,
        "channel_id": normalized_channel_id,
        "source_request_id": normalized_request_id,
        "updated_at": _current_timestamp(),
    }
    if normalized_route_metadata:
        delivery_context["route_metadata"] = normalized_route_metadata

    metadata["delivery_context"] = delivery_context
    _enqueue_write(session_id, metadata, preserve_pin_fields=True)
    return copy.deepcopy(delivery_context)


def get_session_delivery_context(session_id: str) -> dict[str, Any] | None:
    """读取 session 级 delivery context。"""
    metadata = _read_metadata(session_id)
    context = metadata.get("delivery_context")
    if not isinstance(context, dict):
        return None
    return copy.deepcopy(context)


def build_server_push_message(
    *,
    session_id: str,
    request_id: str,
    payload: dict[str, Any],
    fallback_channel_id: str | None = None,
) -> dict[str, Any]:
    """基于 session delivery context 构造 evolution watcher 的 server_push 消息。"""
    delivery_context = get_session_delivery_context(session_id) or {}
    route_metadata = delivery_context.get("route_metadata")
    channel_id = str(
        delivery_context.get("channel_id") or fallback_channel_id or "default"
    ).strip() or "default"

    message: dict[str, Any] = {
        "request_id": request_id,
        "channel_id": channel_id,
        "session_id": session_id,
        "payload": dict(payload),
    }
    if isinstance(route_metadata, dict) and route_metadata:
        message["metadata"] = copy.deepcopy(route_metadata)
    return message


def remove_team_mode_session_dirs_at_startup() -> None:
    """Remove only explicitly temporary team sessions at startup.

    Stable team sessions are recoverable and must survive restarts. Older code
    removed every ``mode=team`` session here, which prevents team session
    restore once team entities are shared across sessions.
    """
    sessions_dir = get_agent_sessions_dir()
    if not sessions_dir.is_dir():
        return

    removed = 0
    for session_dir in sessions_dir.iterdir():
        if not session_dir.is_dir():
            continue
        meta_path = session_dir / "metadata.json"
        if not meta_path.is_file():
            continue
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8") or '{}')
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动清理跳过会话 %s: 读取 metadata.json 失败: %s", session_dir.name, exc)
            continue
        if not isinstance(raw, dict):
            continue
        mode = str(raw.get("mode") or "").strip().lower()
        from jiuwenswarm.common.mode_matrix import is_team_mode

        if not is_team_mode(mode):
            continue
        if not bool(raw.get("temporary_team_session") or raw.get("team_temporary")):
            continue

        session_id = session_dir.name
        try:
            shutil.rmtree(session_dir)
            with _CACHE_LOCK:
                _METADATA_CACHE.pop(session_id, None)
            removed += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动清理删除 team 会话目录失败 %s: %s", session_id, exc)

    if removed:
        logger.info("启动清理: 已删除 %d 个 team 模式会话目录", removed)


def _resolve_legacy_work_mode(
    raw: dict[str, Any],
    dir_to_projects: dict[str, list[tuple[str, str]]],
    id_to_work_mode: dict[str, str],
) -> str | None:
    """启动迁移时为老会话推断 work_mode（§5.3.4.1 同路径双模式消歧）。

    Args:
        raw: 老会话的 metadata dict。
        dir_to_projects: project_dir → [(project_id, work_mode), ...] 映射
            （仅包含 project_dir 非空的项目，用于路径消歧）。
        id_to_work_mode: project_id → work_mode 映射
            （包含**所有**项目，含 project_dir 为空的项目，用于 rule 2 直接命中）。

    Returns:
        推断出的 ``"code"`` / ``"work"``，或 ``None``（无法消歧时保守跳过）。
    """
    # 规则 2：metadata 已有 project_id 命中真实可见 Project → 继承该 Project 的 work_mode
    # 优先用 id_to_work_mode 直接查找（覆盖 project_dir 为空的项目），
    # 再回退到 dir_to_projects 遍历（覆盖旧迁移路径中仅按路径关联的场景）。
    existing_pid = str(raw.get("project_id") or "").strip()
    if existing_pid:
        if existing_pid in id_to_work_mode:
            return id_to_work_mode[existing_pid]
        for _candidates in dir_to_projects.values():
            for pid, pwm in _candidates:
                if pid == existing_pid:
                    return pwm

    # dir_to_projects 的 key 已按 _normalize_path_for_match 规范化,查询侧同口径
    try:
        from jiuwenswarm.server.runtime.session.project_store import (
            _normalize_path_for_match,
        )
        pp = _normalize_path_for_match(str(raw.get("project_dir") or ""))
    except Exception:
        pp = str(raw.get("project_dir") or "")
    if not pp or pp not in dir_to_projects:
        # 无 project_dir 或无 Project 命中：无法消歧，交由运行期兜底
        return None

    candidates = dir_to_projects[pp]
    # 规则 5：同路径只有一个 Project → 直接使用
    if len(candidates) == 1:
        return candidates[0][1]

    # 规则 3/4：同路径双模式，按 channel_id 消歧
    # 注意：channel_id 为空时无法消歧（既非明确 tui 也非明确 web），保守跳过。
    channel_id = str(raw.get("channel_id") or "").strip().lower()
    if channel_id == "tui":
        preferred = "code"
    elif channel_id:
        preferred = "work"
    else:
        # channel_id 为空：无法消歧，交由运行期兜底
        return None
    for _pid, pwm in candidates:
        if pwm == preferred:
            return pwm

    # 候选中无目标 work_mode：保守跳过
    return None


def get_all_sessions_metadata(
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """
    获取所有会话的元数据。

    Returns:
        (sessions, total): 当前页的会话列表 和 会话总数
    """
    sessions_dir = get_agent_sessions_dir()
    if not sessions_dir.exists() or not sessions_dir.is_dir():
        return [], 0

    sessions = []
    # 批量入口构建一次 project 映射,所有会话共用,避免 N+1 扫描 project_store。
    dir_to_projects, id_to_work_mode = _build_project_lookup()
    for session_dir in sessions_dir.iterdir():
        if not session_dir.is_dir():
            continue

        session_id = session_dir.name
        if session_id.startswith(_HEARTBEAT_SESSION_PREFIX):
            continue
        if session_id.startswith(_CRON_EXEC_SESSION_PREFIX):
            # cron 执行会话不进 session.list 列表：客户端与 web/tui 均不消费，
            # 且此类目录随定时任务执行只增不删，扫描成本随 N 线性上涨
            continue
        metadata = _read_metadata(session_id)

        if not metadata:
            # 没有 metadata.json 的旧会话: 只构造最小信息,不读取 history.json
            # (避免大量旧会话导致接口变慢);字段补全由 _apply_metadata_defaults_with_inference 负责。
            # 这里不写盘(无 metadata.json 的会话通常是异常残留,写回可能掩盖上游问题)。
            metadata = {
                "session_id": session_id,
                "channel_id": "",
                "user_id": "",
                "created_at": session_dir.stat().st_ctime,
                "last_message_at": session_dir.stat().st_mtime,
                "title": "",
                "message_count": 0,
                "mode": "unknown",
                "project_id": "",
                "project_dir": "",
                "cron_id": "",
                "work_mode": DEFAULT_WEB_WORK_MODE,
            }
            # 无 metadata.json 的会话不做推断写盘,仅补默认值
            metadata = _apply_metadata_defaults_with_inference(
                session_id,
                metadata,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
            )
        else:
            # 批量入口不写盘:避免首次 session.list 触发大量异步写入导致队列满退化为同步写。
            # 缺失字段会在后续单条 get_session_metadata 读取时按需写回(真正的惰性迁移)。
            metadata = _apply_metadata_defaults_with_inference(
                session_id,
                metadata,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
            )

        sessions.append(metadata)

    # 按最后消息时间倒序排序
    sessions.sort(key=lambda x: x.get("last_message_at", 0), reverse=True)

    total = len(sessions)
    return sessions[offset: offset + limit], total


def collect_all_sessions_metadata() -> list[dict[str, Any]]:
    """收集全部会话元数据(不分页、不排序),供项目统计与置顶会话聚合使用。

    跳过 heartbeat 会话;强制读盘(``cache_bust=True``)以跨进程拿最新数据。
    无 ``metadata.json`` 的旧会话以目录时间戳构造最小兜底信息
    (``project_id=""``、``project_dir=""``、``pinned=False``),归入默认项目统计。
    返回的每个 dict 已对新增字段应用默认值兜底。
    """
    sessions_dir = get_agent_sessions_dir()
    if not sessions_dir.is_dir():
        return []
    result: list[dict[str, Any]] = []
    # 批量入口构建一次 project 映射,所有会话共用,避免 N+1 扫描 project_store。
    dir_to_projects, id_to_work_mode = _build_project_lookup()
    for session_dir in sessions_dir.iterdir():
        if not session_dir.is_dir():
            continue
        sid = session_dir.name
        if sid.startswith(_HEARTBEAT_SESSION_PREFIX):
            continue
        meta = _read_metadata(sid, cache_bust=True)
        if not meta:
            # 旧会话无 metadata.json: 构造最小兜底,归入默认项目。
            # 不做推断写盘(无 metadata.json 通常是异常残留)。
            try:
                st = session_dir.stat()
            except OSError:
                continue
            meta = {
                "session_id": sid,
                "project_id": "",
                "project_dir": "",
                "cron_id": "",
                "pinned": False,
                "pin_order": 0,
                "last_message_at": st.st_mtime,
                # 与 get_session_metadata / 同函数 else 分支一致: 无用户消息时
                # 回退到 created_at(保证排序稳定性,避免空会话全部沉底)
                "last_user_message_at": st.st_ctime,
                "created_at": st.st_ctime,
                "work_mode": DEFAULT_WEB_WORK_MODE,
            }
            meta = _apply_metadata_defaults_with_inference(
                sid,
                meta,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
            )
        else:
            # 批量入口不写盘:避免首次 collect 触发大量异步写入导致队列满退化为同步写。
            # 缺失字段会在后续单条 get_session_metadata 读取时按需写回(真正的惰性迁移)。
            meta = _apply_metadata_defaults_with_inference(
                sid,
                meta,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
            )
        result.append(meta)
    return result
