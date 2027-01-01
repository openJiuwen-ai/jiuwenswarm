"""会话元数据管理模块"""
from __future__ import annotations



import copy
from collections.abc import Callable
import contextvars
from concurrent.futures import Future
from dataclasses import dataclass, field as dataclass_field, replace as dataclass_replace
import json
import logging
import os
import queue
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any
from datetime import datetime, timezone

from agent_gateway.common.mode_matrix import (
    NEW_AGENT_CODE_NORMAL,
    NEW_AGENT_WORK_NORMAL,
    NEW_CANONICAL_MODES,
    base_mode_without_plan,
    deprecate_mode,
    is_new_canonical_mode,
    is_team_mode,
    is_team_plan_mode,
)

from jiuwenswarm.common import eval_sessions
from jiuwenswarm.common.eval_mode import NORMAL_MODE, is_single_use_evaluation, is_normal_mode
from jiuwenswarm.common.cron_session import cron_session_has_job_identity
from jiuwenswarm.common.paths import get_agent_sessions_dir
from jiuwenswarm.server.runtime.distributed_organization import new_organization_session_settings
from jiuwenswarm.server.runtime.debug_trace.directives import strip_debug_directive
from jiuwenswarm.server.runtime.session.work_mode import (
    DEFAULT_WEB_WORK_MODE,
    SUPPORTED_WORK_MODES,
    default_work_mode_for_channel,
    normalize_work_mode,
)

from jiuwenswarm.server.runtime.session.session_info import session_type_from_metadata
from jiuwenswarm.runtime.app_role import APP_ROLE_PROFILE, is_npc_session

logger = logging.getLogger(__name__)


class _ObsoleteMetadataMigration(FileNotFoundError):
    """The migration's source metadata was removed before writeback."""


@dataclass(frozen=True)
class _MetadataWriteOptions:
    """控制会话元数据写入时并发字段的保留策略。"""

    preserve_pin_fields: bool = False
    preserve_equipment: bool = True
    preserve_rebound_fields: bool = False
    rebind_gen_at_enqueue: int | None = None
    merge_fields: frozenset[str] | None = None
    owns_moa_enabled: bool = False
    owns_moa_model_enabled: bool = False
    lifecycle_generation: int | None = None
    # Inference owns only fields that have not changed since the read snapshot.
    permission_selection_initialize: bool = False
    permission_selection_write: bool = False
    expected_permission_route: tuple[Any, Any, Any] | None = None
    expected_fields: dict[str, tuple[bool, Any]] | None = None
    migration_key: tuple[str, str] | None = None
    write_revision: int = 0
    queued_at: float = dataclass_field(default_factory=time.monotonic)
    source: str = "direct"
    replace_harness_checkpoint: bool = False
    # Capture caller ContextVars (TenantContext / sessions dir) for async writer.
    context: contextvars.Context = dataclass_field(default_factory=contextvars.copy_context, compare=False, repr=False)
    owns_tags: bool = False


# ---------- 异步写入队列(与 session_history 保持一致的模式) ----------
# 队列项: (session_id, metadata, _MetadataWriteOptions)
# rebind_gen_at_enqueue 用于检测"入队后发生过 rebind"的陈旧快照:
# worker 处理时若发现该值 < 当前 rebind_gen, 说明此快照早于一次 project 重绑,
# 需从磁盘保留 rebind 写入的 project 字段, 防止陈旧快照覆盖重绑结果。
_METADATA_QUEUE: queue.Queue[
    tuple[str, dict[str, Any], _MetadataWriteOptions]
] = queue.Queue(maxsize=5000)
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()
# Reentrant: the read path now holds this lock too (see _read_metadata).
# RLock guards against a same-thread nesting (read->write or write->read)
# deadlocking in the future.
_FILE_LOCK = threading.RLock()
_MIGRATION_LOCK = threading.Lock()
_PENDING_MIGRATIONS: set[tuple[str, str]] = set()
_MAX_PENDING_MIGRATIONS = 64
_COLLECT_LOCK = threading.Lock()
_COLLECT_INFLIGHT: dict[tuple[str, str, bool], Future] = {}

# 内存缓存: 解决异步写入时读取到陈旧磁盘数据的竞态条件
_METADATA_CACHE: dict[str | tuple[str, str], dict[str, Any]] = {}
_METADATA_CACHE_GENERATIONS: dict[str | tuple[str, str], int] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_DISK_STAMPS: dict[str | tuple[str, str], tuple[int, ...] | None] = {}
_PENDING_FIELDS: dict[str | tuple[str, str], dict[str, tuple[int, Any, int]]] = {}
_WRITE_REVISION = 0
_HISTORY_PROJECTION_FIELDS = ("history_revision", "last_user_message_at", "last_turn_error")


# 缓存容量帽:键空间随累计会话数增长,无帽则每会话一条永驻(issue#5240 残余:
# 受控 census 实测 ≈+2-3 obj/会话,adapter 逐出不删会话目录故无自然回收)。
# FIFO 逐最旧;miss 只退化为一次 metadata.json 小文件读,无正确性影响。
_METADATA_CACHE_MAX = 8192


def _evict_metadata_cache_locked() -> None:
    """容量帽驱逐;调用方必须已持有 ``_CACHE_LOCK``(threading.Lock 不可重入)。

    缓存拆成四张同键表,驱逐时同步清 ``_METADATA_CACHE_GENERATIONS`` /
    ``_CACHE_DISK_STAMPS`` / ``_PENDING_FIELDS``,避免残留半套状态。
    """
    if len(_METADATA_CACHE) < _METADATA_CACHE_MAX:
        return
    victim = next(iter(_METADATA_CACHE))
    _METADATA_CACHE.pop(victim, None)
    _METADATA_CACHE_GENERATIONS.pop(victim, None)
    _CACHE_DISK_STAMPS.pop(victim, None)
    _PENDING_FIELDS.pop(victim, None)


def _model_selection_read_lock(session_id: str):
    """Protect both cache validation and the byte snapshot against concurrent writers."""
    from jiuwenswarm.server.runtime.session.lifecycle import resource_lock

    return resource_lock("session", session_id)


def _disk_stamp(session_id: str) -> tuple[int, ...] | None:
    try:
        stat = (get_agent_sessions_dir() / session_id / "metadata.json").stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino
    except OSError:
        return None


def _changed_fields(before: dict[str, Any], after: dict[str, Any]) -> frozenset[str]:
    return frozenset(key for key, value in after.items()
                     if key not in before or before[key] != value)


def _history_revision(metadata: dict[str, Any]) -> int:
    value = metadata.get("history_revision", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _restore_history_projection(metadata: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    restored = metadata.copy()
    for field in _HISTORY_PROJECTION_FIELDS:
        if field in source:
            restored[field] = copy.deepcopy(source[field])
        else:
            restored.pop(field, None)
    return restored


def _merge_pending_fields(metadata: dict[str, Any], pending: dict, cached: dict | None = None) -> dict[str, Any]:
    """Keep pre-rewrite pending fields out of the current history projection."""
    if cached is not None and _history_revision(cached) > _history_revision(metadata):
        metadata = _restore_history_projection(metadata, cached)
    merged = metadata.copy()
    revision = _history_revision(metadata)
    for field, value in pending.items():
        if field in {"history_revision", "tags", "extension_data"}:
            continue
        field_revision = value[2] if len(value) > 2 else 0
        if field in _HISTORY_PROJECTION_FIELDS and field_revision < revision:
            continue
        merged[field] = value[1]
    return merged


def _refresh_written_cache(session_id: str, written: dict[str, Any], options: _MetadataWriteOptions) -> None:
    # Another process may have written after our atomic replacement. Force a
    # disk comparison before trusting this write snapshot on the next read.
    stamp = None
    cache_key = _metadata_cache_key(session_id)
    with _CACHE_LOCK:
        _evict_metadata_cache_locked()
        pending = _PENDING_FIELDS.get(cache_key, {})
        if options.write_revision:
            pending = {key: value for key, value in pending.items() if value[0] > options.write_revision}
        cached = _merge_pending_fields(written, pending, _METADATA_CACHE.get(cache_key))
        _PENDING_FIELDS[cache_key] = pending
        _METADATA_CACHE[cache_key] = cached
        _CACHE_DISK_STAMPS[cache_key] = stamp


def _discard_failed_write(session_id: str, options: _MetadataWriteOptions) -> None:
    """Do not expose a failed queued update as persisted session state."""
    cache_key = _metadata_cache_key(session_id)
    with _CACHE_LOCK:
        pending = _PENDING_FIELDS.get(cache_key, {})
        _PENDING_FIELDS[cache_key] = {
            key: value for key, value in pending.items()
            if value[0] != options.write_revision
        }
        _METADATA_CACHE.pop(cache_key, None)
        _CACHE_DISK_STAMPS.pop(cache_key, None)


def patch_session_metadata(session_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Modify only owned fields under the existing cross-process lifecycle locks."""
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata:
        raise FileNotFoundError(f"session not found: {session_id}")
    metadata.update(copy.deepcopy(fields))
    options = _MetadataWriteOptions(merge_fields=frozenset(fields))
    written = _write_metadata_sync(session_id, metadata, options)
    _refresh_written_cache(session_id, written, options)
    return written


def patch_extension_data(session_id: str, fields: dict[str, Any]) -> None:
    """Merge shared extension fields into the latest stored session under its lifecycle locks."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    project_id = lc.project_id_for(lc.raw_metadata(session_id))
    with lc.resource_lock("project", project_id), lc.resource_lock("session", session_id):
        lc.guard(session_id, project_id)
        lc.write_guard(session_id)
        path = lc.resolve_session(session_id) / "metadata.json"
        with _FILE_LOCK:
            current = lc.read_json(path)
            if not current:
                raise FileNotFoundError(f"session not found: {session_id}")
            if lc.project_id_for(current) != project_id:
                raise RuntimeError("session project changed during metadata update")
            current.setdefault("extension_data", {}).update(fields)
            _atomic_write_metadata(path, current)
        invalidate_session_metadata_view(session_id)


def record_session_turn_error(
    session_id: str, error: dict[str, Any], *, history_revision: int | None = None,
) -> None:
    """Keep the newest durable failure without replacing Worker-owned fields."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    metadata = lc.raw_metadata(session_id)
    with lc.resource_lock("project", lc.project_id_for(metadata)), lc.resource_lock("session", session_id):
        lc.write_guard(session_id)
        current = lc.raw_metadata(session_id)
        if not current:
            return
        if history_revision is not None:
            revision = int(lc.state("session", session_id).get("history_revision", 0))
            if revision != history_revision:
                return
        previous = current.get("last_turn_error")
        if isinstance(previous, dict) and previous.get("timestamp", 0) > error["timestamp"]:
            return
        current["last_turn_error"] = copy.deepcopy(error)
        options = _MetadataWriteOptions(merge_fields=frozenset({"last_turn_error"}))
        written = _write_metadata_unfenced(session_id, current, options)
        _refresh_written_cache(session_id, written, options)


def reconcile_session_history_error(session_id: str, records: list[dict[str, Any]]) -> None:
    """Rebuild the failure projection from a replacement main transcript.

    The caller holds project then session locks through history replacement
    and this update, so neither an append nor its projection can interleave.
    """
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    current = lc.raw_metadata(session_id)
    if not current:
        return
    records = [record for record in records if isinstance(record, dict)]
    # Parent failures remain historical context, not the fork's current error.
    failures = []
    for record in records:
        if (
            record.get("supervisor_failure_record")
            and not record.get("forked_from")
            and isinstance(record.get("timestamp"), (int, float))
        ):
            failures.append(record)
    latest = max(failures, key=lambda record: record.get("timestamp", 0), default=None)
    current["last_turn_error"] = None if latest is None else {
        "request_id": latest.get("request_id"), "error": latest.get("content", ""),
        "code": latest.get("code"), "timestamp": latest.get("timestamp", 0),
    }
    current["last_user_message_at"] = max(
        (record["timestamp"] for record in records
         if record.get("role") == "user" and isinstance(record.get("timestamp"), (int, float))), default=0,
    )
    current["history_revision"] = int(lc.state("session", session_id).get("history_revision", 0))
    options = _MetadataWriteOptions(merge_fields=frozenset(_HISTORY_PROJECTION_FIELDS))
    written = _write_metadata_unfenced(session_id, current, options)
    _refresh_written_cache(session_id, written, options)


MODEL_SOURCE_DEFAULT = "default"
"""Stored model name only mirrors the global default and must follow it."""

MODEL_SOURCE_EXPLICIT = "explicit"
"""Stored model name was chosen for this session and outranks the default."""


def model_binding_is_explicit(metadata: Any) -> bool:
    """Whether a persisted model name is a deliberate session binding.

    Only an explicit binding may outrank the current global default. A name
    copied from the default when the session was created must follow later
    default changes instead of pinning the old model forever.
    """
    return isinstance(metadata, dict) and metadata.get("model_source") == MODEL_SOURCE_EXPLICIT


def switch_session_to_legacy_model(session_id: str, model_name: str) -> dict[str, Any]:
    """Persist a named model and clear the stable selection in one write."""
    from jiuwenswarm.server.runtime.session import lifecycle

    try:
        return patch_session_metadata(
            session_id,
            {
                "model_selection": None,
                "model": model_name,
                "moa_enabled": False,
                "moa_model_enabled": True,
                "model_source": MODEL_SOURCE_EXPLICIT,
            },
        )
    except FileNotFoundError as exc:
        # Preserve the protocol error for concurrent archive or deletion.
        lifecycle.guard(session_id)
        raise lifecycle.LifecycleError("NOT_FOUND", "session not found") from exc


class SessionModeConflictError(ValueError):
    """The stored Session mode changed before an explicit mode switch."""


class SessionModeBusyError(ValueError):
    """Another AgentServer still owns this Session's Runtime."""


# Channels whose clients commit a Session's execution mode with mode.set and
# read it back with mode.get.
MODE_SWITCH_CHANNELS = frozenset({"web"})


def normalize_switchable_session_mode(mode: Any) -> str | None:
    """Resolve supported switchable routes without inventing a missing route."""
    if not isinstance(mode, str) or is_normal_mode(mode):
        return None
    resolved = deprecate_mode(mode)
    return resolved if resolved in NEW_CANONICAL_MODES and resolved != "team.design" else None


def mode_switch_channel_owns(metadata: dict[str, Any], channel_id: str | None) -> bool:
    """Whether a mode-switch channel owns the Session these metadata describe."""
    if channel_id not in MODE_SWITCH_CHANNELS:
        return False
    # A Session without a recorded channel belongs to no mode-switch channel.
    return str(metadata.get("channel_id") or "").strip() == channel_id


def mode_switch_metadata_matches(
    metadata: dict[str, Any],
    *,
    channel_id: str | None,
    expected_creator: str,
) -> bool:
    """Match the channel and recorded creator, including an anonymous creator."""
    if not mode_switch_channel_owns(metadata, channel_id):
        return False
    return str(metadata.get("user_id") or "").strip() == str(expected_creator or "").strip()


def session_mode_switch_blocker(metadata: dict[str, Any]) -> str | None:
    """Return why a Session's executor is fixed, or None when mode.set may route it.

    Agent groups, external CLI harnesses, and scheduled tasks bind one executor
    for the Session's whole life; changing its mode would orphan that binding.
    An application role fixes its form at creation: a single character, a lead
    consulting member Sessions, or a native Team roster selected by its mode.
    """
    if str(metadata.get("agent_group_name") or "").strip() or isinstance(
        metadata.get("team_group_identity"), dict
    ):
        return "agent group sessions cannot switch mode"
    if metadata.get("session_runtime_binding") is not None:
        return "external agent sessions cannot switch mode"
    if str(metadata.get("cron_id") or "").strip():
        return "scheduled task sessions cannot switch mode"
    if metadata.get("execution_profile") == "app_role":
        return "application role sessions cannot switch mode"
    return None


def compare_and_set_session_mode(
    session_id: str,
    target_mode: str,
    expected_mode: str | None,
    *,
    channel_id: str,
    expected_creator: str,
    recheck_team_plan: Callable[[], None] | None = None,
) -> tuple[str | None, dict[str, Any], bool]:
    """Commit a mode change while keeping the Session's project index fixed."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    initial = lc.raw_metadata(session_id)
    if not initial:
        raise FileNotFoundError(f"session not found: {session_id}")
    project_id = lc.project_id_for(initial)
    with lc.resource_lock("project", project_id), lc.resource_lock("session", session_id):
        lc.write_guard(session_id, None)
        with _FILE_LOCK:
            current = lc.raw_metadata(session_id)
            if not current:
                raise FileNotFoundError(f"session not found: {session_id}")
            if not mode_switch_metadata_matches(
                current, channel_id=channel_id, expected_creator=expected_creator,
            ):
                raise FileNotFoundError(f"session not found: {session_id}")
            if lc.project_id_for(current) != project_id:
                raise SessionModeConflictError("session project changed during mode switch")
            previous_mode = normalize_switchable_session_mode(current.get("mode"))
            if previous_mode == target_mode:
                return previous_mode, dict(current, mode=previous_mode), False
            # Chat adoption uses claim_runtime under this same cross-process
            # Session lock. A foreign live owner may still be executing after
            # its request stream is parked, so local probes are insufficient.
            try:
                lc.assert_runtime_owner(session_id)
            except lc.LifecycleError as exc:
                raise SessionModeBusyError(str(exc)) from exc
            # An explicit target repairs unknown legacy routes. Once a route
            # is known, stale clients must still pass the normal CAS check.
            # Plan entry and exit bypass mode.set, so plan state alone may
            # differ from the client's; only another route is a conflict.
            expected_route = normalize_switchable_session_mode(expected_mode)
            if previous_mode is not None and expected_mode is not None:
                if (
                    expected_route is None
                    or base_mode_without_plan(previous_mode) != base_mode_without_plan(expected_route)
                ):
                    raise SessionModeConflictError(
                        f"session mode changed from {expected_mode!r} to {previous_mode!r}"
                    )
            if is_team_plan_mode(target_mode):
                if recheck_team_plan is None:
                    raise SessionModeConflictError("Team Plan admission must be verified. Retry the request.")
                recheck_team_plan()
            revision = _mode_revision(current.get("mode_revision")) + 1
            options = _MetadataWriteOptions(
                merge_fields=frozenset({"mode", "mode_revision"}),
            )
            written = _write_metadata_unfenced(
                session_id,
                {"mode": target_mode, "mode_revision": revision},
                options,
            )
        with _CACHE_LOCK:
            key = _metadata_cache_key(session_id)
            _METADATA_CACHE.pop(key, None)
            _METADATA_CACHE_GENERATIONS.pop(key, None)
            _CACHE_DISK_STAMPS.pop(key, None)
            # Only the route was committed; other queued fields stay readable.
            pending = _PENDING_FIELDS.get(key)
            if pending:
                pending.pop("mode", None)
                pending.pop("mode_revision", None)
        return previous_mode, written, True


def _mode_revision(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _request_mode_keeps_committed_route(metadata: dict[str, Any], requested_mode: str) -> bool:
    """Whether a request's explicit mode may replace the stored mode.

    After mode.set committed a route (``mode_revision`` is present), a request
    may change only plan state, which is entered and left without mode.set.
    ``AgentRuntime.normalize_request`` applies the same rule to chat requests;
    this keeps it for writers that reach the metadata without that step.
    """
    if "mode_revision" not in metadata:
        return True
    stored_mode = metadata.get("mode")
    if not isinstance(stored_mode, str) or not stored_mode.strip():
        return True
    if is_normal_mode(stored_mode):
        return is_normal_mode(requested_mode)
    return base_mode_without_plan(requested_mode) == base_mode_without_plan(deprecate_mode(stored_mode))

# 会话级 project 重绑版本号: 每次 rebind_session_project 自增。
# _enqueue_write 入队时捕获当前值; worker 处理时若发现入队值 < 当前值,
# 说明该快照早于一次重绑, 需从磁盘保留 rebind 写入的 project 字段
# (project_id/project_dir/work_mode/channel_metadata), 防止陈旧异步快照
# 在 worker 写回时覆盖刚完成的 rebind。
_SESSION_REBIND_GEN: dict[str | tuple[str, str], int] = {}
_REBIND_GEN_LOCK = threading.Lock()


def _metadata_cache_key(session_id: str) -> str | tuple[str, str]:
    from jiuwenswarm.enterprise import is_enterprise

    return (str(get_agent_sessions_dir()), session_id) if is_enterprise() else session_id


def _get_rebind_gen(session_id: str) -> int:
    """读取会话当前的重绑版本号（无重绑时为 0）。"""
    with _REBIND_GEN_LOCK:
        return _SESSION_REBIND_GEN.get(_metadata_cache_key(session_id), 0)


def _bump_rebind_gen(session_id: str) -> None:
    """自增会话的重绑版本号, 使此前已入队但尚未处理的陈旧快照失效。"""
    with _REBIND_GEN_LOCK:
        key = _metadata_cache_key(session_id)
        _SESSION_REBIND_GEN[key] = _SESSION_REBIND_GEN.get(key, 0) + 1


# 会话标题自动生成的截取长度
_TITLE_MAX_LEN = 50
# Skip internal directories (including .prewarm) and transient probe sessions.
_NON_LISTABLE_SESSION_PREFIXES = (".", "health_check_", "heartbeat_")
_DELIVERY_KIND_SERVER_PUSH = "server_push"
# user_id 白名单: 仅允许字母数字及 _-, 拒绝路径遍历字符
_SAFE_USER_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _atomic_replace(src: Path, dst: Path, max_attempts: int = 100) -> None:
    """Replace atomically, retrying transient Windows sharing violations."""
    attempts = max(1, max_attempts)
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(min(0.001 * (attempt + 1), 0.01))


def is_non_listable_session_id(sid: str) -> bool:
    """True for internal directories (including .prewarm) and transient probe sessions.

    Public form of the ``_NON_LISTABLE_SESSION_PREFIXES`` check for cross-module
    projection readers (project_index).
    """
    return sid.startswith(_NON_LISTABLE_SESSION_PREFIXES)


# 匹配所有小写 XML 块:
# 如 <system-reminder>、<file-content>、<command-name> 等系统/工具注入内容
_INJECTED_TAG_RE = re.compile(
    r"<([a-z][\w-]*)(?:\s[^>]*)?>.*?</\1>\n?", re.DOTALL
)
# 匹配截断的 XML 开始标签（标题被 _TITLE_MAX_LEN 截断时可能只剩开始标签）
_INJECTED_TAG_START_RE = re.compile(
    r"<[a-z][\w-]*(?:\s[^>]*)?>?"
)
# 用户面注入的【上传文档】提示块（独占一行，或 _auto_title 收成单行后的形态）
_UPLOAD_DOC_BLOCK_RE = re.compile(
    r"(?:^|\n)【上传文档】(?:\n|$)[\s\S]*$"
)
_UPLOAD_DOC_NAMED_BLOCK_RE = re.compile(
    r"(?:^|\n)【上传文档[:：][^\n]*(?:\n|$)[\s\S]*$"
)
_UPLOAD_DOC_COLLAPSED_RE = re.compile(
    r"(?:^|\s)【上传文档】\s+@[\s\S]*$"
)
_UPLOAD_DOC_BLOCK_EN_RE = re.compile(
    r"(?:^|\n)\[Uploaded documents\](?:\n|$)[\s\S]*$"
)
_UPLOAD_DOC_COLLAPSED_EN_RE = re.compile(
    r"(?:^|\s)\[Uploaded documents\]\s+@[\s\S]*$"
)
_ASSET_REF_BLOCK_RE = re.compile(
    r"\n*\[(?:引用素材|Referenced assets)\][\s\S]*$"
)
_AT_PATH_RE = re.compile(r'@(?:"([^"]+)"|(\S+))')


def _has_valid_work_mode(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in SUPPORTED_WORK_MODES


def has_valid_work_mode(value: Any) -> bool:
    """Public work-mode validity check for cross-module projection readers."""
    return _has_valid_work_mode(value)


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
            if not p.project_dir:
                continue
            dir_to_projects.setdefault(
                _normalize_path_for_match(p.project_dir), []
            ).append((p.project_id, p.work_mode))
        return dir_to_projects, id_to_work_mode
    except Exception:
        return {}, {}


def build_project_lookup() -> tuple[dict[str, list[tuple[str, str]]], dict[str, str]]:
    """Public project lookup for cross-module projection readers.

    Returns the same ``(dir_to_projects, id_to_work_mode)`` mapping pair as
    ``_build_project_lookup``; see that function for the contract.
    """
    return _build_project_lookup()


def _repair_session_project_dir(metadata: dict[str, Any]) -> None:
    """Keep an explicitly bound session's directory consistent with its project ID."""
    from agent_gateway.common.work_mode import is_default_project_id
    from jiuwenswarm.server.runtime.session.project_store import get_binding_project

    project_id = str(metadata.get("project_id") or "").strip()
    if not project_id or "project_dir" not in metadata:
        return
    if metadata.get("channel_id") == "web" and not is_default_project_id(project_id):
        snapshot = metadata.get("workspace_snapshot")
        if snapshot:
            metadata["project_dir"] = snapshot["cwd"]
            return
        if metadata.get("project_dir"):
            # Legacy snapshots are inferred on read, not by unrelated partial writes.
            return
    project_dir = ""
    if not is_default_project_id(project_id):
        project = get_binding_project(project_id)
        if project is None:
            return
        project_dir = project.project_dir
    metadata["project_dir"] = project_dir


def _apply_metadata_defaults_with_inference(
    session_id: str,
    metadata: dict[str, Any],
    session_dir: Path | None = None,
    *,
    dir_to_projects: dict[str, list[tuple[str, str]]] | None = None,
    id_to_work_mode: dict[str, str] | None = None,
    enable_writeback: bool = True,
    background_writeback: bool = False,
    projection_only: bool = False,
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
        enable_writeback: 单条读取是否允许推断后写回。
        background_writeback: 批量读取使用低优先级写回；队列满时跳过，
            下次读取重试，不退化为同步写入。

    Returns:
        原地修改后的 ``metadata`` dict(保证所有字段齐全且 ``work_mode`` 合法)。
    """
    if not isinstance(metadata, dict) or not metadata:
        return metadata
    original = metadata.copy() if background_writeback else None
    if not metadata.get("session_id"):
        metadata["session_id"] = session_id

    # 标题清理(原三处入口都有,统一到此处)
    if metadata.get("title"):
        sanitized = _sanitize_title(metadata["title"])
        if sanitized != metadata["title"]:
            metadata["title"] = sanitized

    from agent_gateway.common.work_mode import is_default_project_id

    # 常量默认字段:不触发写盘
    metadata.setdefault("project_dir", "")
    metadata.setdefault("project_id", "")
    metadata.setdefault("persist_session", False)
    metadata.setdefault("model", "")
    metadata.setdefault("cron_id", "")
    metadata.setdefault("pinned", False)
    metadata.setdefault("pin_order", 0)
    metadata.setdefault("status", "idle")
    if is_npc_session(metadata):
        metadata["npc_session"] = True

    changed = False  # 是否有需要写盘的确定性推断
    changed_fields: set[str] = set()

    conversation_type = session_type_from_metadata(metadata)
    if conversation_type == "chat" and not projection_only:
        directory = session_dir if session_dir is not None else get_agent_sessions_dir() / session_id
        if (directory / "group.json").is_file():
            conversation_type = "group_chat"
    if metadata.get("type") != conversation_type:
        metadata["type"] = conversation_type
        if conversation_type == "group_chat":
            changed = True
            changed_fields.add("type")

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
        changed_fields.add("last_user_message_at")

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
            changed_fields.add("work_mode")

    # mode 惰性迁移:旧 canonical（agent / agent.plan / code.team / team.plan.* 等）
    # 静默映射到新三段命名 canonical（agent.work.normal 等）。仅迁移非空且非新
    # canonical 的 mode 字段；映射后写盘以避免后续读路径重复迁移。
    existing_mode = metadata.get("mode")
    mode_needs_migration = False
    if isinstance(existing_mode, str) and existing_mode:
        mode_needs_migration = (
            is_normal_mode(existing_mode) or not is_new_canonical_mode(existing_mode)
        ) and existing_mode != NORMAL_MODE
    if mode_needs_migration:
        new_mode = NORMAL_MODE if is_normal_mode(existing_mode) else deprecate_mode(existing_mode)
        if new_mode != existing_mode:
            logger.log(logging.INFO if enable_writeback else logging.DEBUG,
                "session_metadata 惰性迁移: session=%s mode '%s' -> '%s'",
                session_id, existing_mode, new_mode,
            )
            metadata["mode"] = new_mode
            changed = True
            changed_fields.add("mode")
        elif new_mode == existing_mode:
            # 旧 canonical 但不在 DEPRECATION_MAP（如未识别值），避免静默丢字段
            logger.log(logging.WARNING if enable_writeback else logging.DEBUG,
                "session_metadata mode 迁移未命中: session=%s mode='%s' "
                "非新 canonical 但未在 DEPRECATION_MAP，原样保留",
                session_id, existing_mode,
            )

    # Older subagent history writes could leak their internal item mode into
    # the owning Web/TUI product Session. Recover only an unmistakable parent
    # Session; a real standalone subagent channel keeps its original mode.
    normalized_mode = str(metadata.get("mode") or "").strip().lower()
    channel_id = str(metadata.get("channel_id") or "").strip().lower()
    team_name = str(metadata.get("team_name") or "").strip()
    if normalized_mode == "subagent" and channel_id != "subagent" and not team_name:
        work_mode = str(metadata.get("work_mode") or "").strip().lower()
        repaired_mode = (
            NEW_AGENT_CODE_NORMAL
            if work_mode == "code"
            else NEW_AGENT_WORK_NORMAL
        )
        logger.warning(
            "repair leaked subagent Session mode: session=%s mode='%s' -> '%s'",
            session_id,
            metadata.get("mode"),
            repaired_mode,
        )
        metadata["mode"] = repaired_mode
        changed = True
        changed_fields.add("mode")

    # Sessions created before the display snapshot field existed can be
    # migrated while their bound package is still installed. Keep this out of
    # bulk session-list scans: the full identity is only needed when opening a
    # session, and resolving every package during a list operation is costly.
    agent_group_name = str(metadata.get("agent_group_name") or "").strip()
    if (
        agent_group_name
        and "team_group_identity" not in metadata
        and not background_writeback
    ):
        try:
            from jiuwenswarm.server.runtime.extension_package_manager import (
                resolve_agent_group_display_identity,
            )

            team_group_identity = resolve_agent_group_display_identity(
                agent_group_name
            )
        except (OSError, ValueError):
            team_group_identity = None
        if team_group_identity is not None:
            metadata["team_group_identity"] = team_group_identity
            changed = True
            changed_fields.add("team_group_identity")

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
                changed_fields.add("project_id")
            else:
                # 同路径双模式:按已确定的 work_mode 选对应 project_id
                known_wm = metadata["work_mode"]
                for pid, pwm in candidates:
                    if pwm == known_wm:
                        metadata["project_id"] = pid
                        changed = True
                        changed_fields.add("project_id")
                        break

    project_id = metadata.get("project_id")
    bound_web_project = metadata.get("channel_id") == "web" and project_id and not is_default_project_id(project_id)
    if bound_web_project and metadata.get("project_dir") and "workspace_snapshot" not in metadata:
        primary = metadata["project_dir"]
        metadata["workspace_snapshot"] = {"cwd": primary, "workspace_roots": [primary]}
        changed = True
        changed_fields.add("workspace_snapshot")

    # 确定性推断成功时异步写盘(不阻塞读路径)
    if changed and background_writeback:
        _enqueue_inference_write(session_id, metadata, changed_fields, original or {})
    elif changed and enable_writeback:
        try:
            # 读路径的惰性迁移只修改上述推断字段。若把整份读取快照入队,
            # worker 可能在更新/重绑之后落盘,从而用旧的 message_count 等字段
            # 覆盖较新的会话状态。
            _enqueue_write(
                session_id,
                metadata,
                preserve_pin_fields=True,
                merge_fields=frozenset(changed_fields),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("惰性迁移写回会话 %s 失败: %s", session_id, exc)

    return metadata


def apply_metadata_defaults_with_inference(
    session_id: str,
    metadata: dict[str, Any],
    session_dir: Path | None = None,
    *,
    dir_to_projects: dict[str, list[tuple[str, str]]] | None = None,
    id_to_work_mode: dict[str, str] | None = None,
    enable_writeback: bool = True,
    background_writeback: bool = False,
    projection_only: bool = False,
) -> dict[str, Any]:
    """Public defaults-plus-inference pass for cross-module projection readers.

    Delegates to ``_apply_metadata_defaults_with_inference``; see that function
    for the inference and writeback contract.
    """
    return _apply_metadata_defaults_with_inference(
        session_id, metadata, session_dir,
        dir_to_projects=dir_to_projects, id_to_work_mode=id_to_work_mode,
        enable_writeback=enable_writeback, background_writeback=background_writeback,
        projection_only=projection_only,
    )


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


def _read_metadata(
    session_id: str, cache_bust: bool = False, *,
    lifecycle_state: dict | None = None, archived: bool | None = None,
) -> dict[str, Any]:
    """读取会话元数据(优先从内存缓存读取,避免异步写入未落盘时读到陈旧数据)

    读路径不应产生副作用：即便 session 目录不存在，也不触发 mkdir，
    否则会导致仅查询(session.rename 无 title 参数时)隐式创建空 session 目录，
    污染 session.list 结果。

    Args:
        session_id: 会话 ID
        cache_bust: 强制跳过缓存，直接从磁盘读取（用于跨进程同步场景，如 session.list）
    """
    return _read_metadata_with_status(
        session_id, cache_bust, lifecycle_state=lifecycle_state, archived=archived
    )[0]


def _read_metadata_with_status(
    session_id: str, cache_bust: bool = False, *,
    lifecycle_state: dict | None = None, archived: bool | None = None,
) -> tuple[dict[str, Any], bool]:
    """``_read_metadata`` 的显式状态版：额外区分「读取失败」与「合法缺失/空」。

    返回 ``(metadata, read_failed)``。``read_failed=True`` 仅表示文件存在但
    不可读（半写窗口、磁盘满、JSON 解析失败、内容非 dict、空文件）；文件
    不存在与合法空对象 ``{}`` 都不算失败。供列表等呈现路径区分「损坏会话」
    与「旧会话无 metadata」，避免靠文件存在性反推把健康会话误标为损坏。
    其余语义与 ``_read_metadata`` 完全一致，``_read_metadata`` 的 ``{}``
    返回契约（read-modify-write 调用方依赖）保持不变。

    Args:
        session_id: 会话 ID
        cache_bust: 强制跳过缓存，直接从磁盘读取（用于跨进程同步场景，如 session.list）
    """
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    transient = eval_sessions.read(session_id)
    if transient is not None:
        return transient, False
    if lifecycle_state is None:
        # Only the read path reuses the stamped lifecycle image; a cache-busting
        # read goes to disk for the lifecycle state as it does for the metadata.
        lifecycle_state = (
            lc.state("session", session_id) if cache_bust else lc.session_state_image(session_id)
        )
    generation = lifecycle_state.get("generation", 0)
    if lifecycle_state.get("write_blocked") or (
        lc.session_location(session_id).archived_exists if archived is None else archived
    ):
        # lifecycle 保护路径有独立的 raw_metadata 语义，此处不判定损坏。
        return lc.raw_metadata(session_id), False
    if not cache_bust:
        stamp = _disk_stamp(session_id)
        with _CACHE_LOCK:
            key = _metadata_cache_key(session_id)
            cached = _METADATA_CACHE.get(key)
            cached_generation = _METADATA_CACHE_GENERATIONS.get(key, generation)
            if cached_generation != generation and not (
                lifecycle_state.get("blocked") and cached_generation == lifecycle_state.get("drain_generation")
            ):
                _METADATA_CACHE.pop(key, None)
                cached = None
            if cached is not None and _CACHE_DISK_STAMPS.get(key, stamp) == stamp:
                # 缓存只在成功读取后写入，命中即健康。
                logger.debug(
                    "[Runtime] metadata_read session_id=%s pid=%s source=cache generation=%s "
                    "pending_fields=%s disk_stamp=%s",
                    session_id, os.getpid(), generation, sorted(_PENDING_FIELDS.get(key, {})), stamp,
                )
                return cached.copy(), False
    # cache_bust=True 或缓存没有数据时，强制读磁盘
    fpath = get_agent_sessions_dir() / session_id / "metadata.json"
    if not fpath.exists():
        return {}, False
    # Reading must be mutually exclusive with _write_metadata_sync: the writer
    # replaces the whole file, so an unlocked read can land inside the
    # replacement window and observe empty content.
    try:
        for _attempt in range(3):
            with _FILE_LOCK:
                before_stamp = _disk_stamp(session_id)
                raw = fpath.read_text(encoding="utf-8")
                read_stamp = _disk_stamp(session_id)
            if before_stamp == read_stamp:
                break
        else:
            raise OSError("metadata changed repeatedly during read")
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "failed to read metadata.json: %s (session_id=%s)", exc, session_id,
        )
        return {}, True
    if not raw.strip():
        # An empty file is a FAILURE, not "empty metadata". It must never be
        # returned as a valid {}: callers do read-modify-write and would write
        # the empty dict back, erasing session_id/title and other identity
        # fields, leaving the session without an ID and impossible to open.
        logger.warning(
            "metadata.json is empty, treating as read failure (session_id=%s)",
            session_id,
        )
        return {}, True
    try:
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "failed to parse metadata.json: %s (session_id=%s, size=%d)",
            exc, session_id, len(raw),
        )
        return {}, True
    if not isinstance(data, dict):
        logger.warning(
            "metadata.json content is not a dict: %s (session_id=%s)",
            type(data).__name__, session_id,
        )
        return {}, True
    logger.debug(
        "[Runtime] metadata_read session_id=%s pid=%s source=disk cache_bust=%s generation=%s",
        session_id, os.getpid(), cache_bust, generation,
    )
    if not cache_bust:
        with _CACHE_LOCK:
            cache_key = _metadata_cache_key(session_id)
            data = _merge_pending_fields(data, _PENDING_FIELDS.get(cache_key, {}))
            _evict_metadata_cache_locked()
            _METADATA_CACHE[cache_key] = data.copy()
            _METADATA_CACHE_GENERATIONS[cache_key] = generation
            # Bind the decoded bytes to their read version. An external writer
            # may replace the file after parsing and before cache publication.
            _CACHE_DISK_STAMPS[cache_key] = read_stamp
    return data, False


def read_metadata_with_status(
    session_id: str, cache_bust: bool = False, *,
    lifecycle_state: dict | None = None, archived: bool | None = None,
) -> tuple[dict[str, Any], bool]:
    """Public metadata read for cross-module projection readers.

    Delegates to ``_read_metadata_with_status``; returns ``(metadata, read_failed)``
    so callers can distinguish a corrupt file from a legitimate empty session.
    """
    return _read_metadata_with_status(
        session_id, cache_bust, lifecycle_state=lifecycle_state, archived=archived
    )


def _read_metadata_file_in(session_dir: Path) -> dict[str, Any]:
    """直接读指定会话目录下的 metadata.json,不走全局 sessions 目录单例。

    供 ``collect_all_sessions_metadata(user_id=...)`` 按用户家目录读时使用:
    避免触碰进程级 ``get_agent_sessions_dir`` 全局态,多 web 连接并发各读各目录无串扰。
    与 ``_read_metadata`` cache_bust 语义一致(直接读盘,不读内存缓存)。
    """
    fpath = session_dir / "metadata.json"
    if not fpath.exists():
        return {}
    try:
        data = json.loads(fpath.read_text(encoding="utf-8") or '{}')
        if isinstance(data, dict):
            return data
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 %s 失败: %s", fpath, exc)
    return {}


def _write_metadata_sync(
    session_id: str, metadata: dict[str, Any], options: _MetadataWriteOptions | None = None
) -> dict[str, Any]:
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    transient = eval_sessions.update(
        session_id, metadata, options.merge_fields if options else None,
        expected=options.expected_fields if options else None,
        permission_write=bool(options and options.permission_selection_write),
    )
    if transient is not None:
        return transient
    project_id = lc.project_id_for(metadata)
    unfenced_error: Exception | None = None
    try:
        with lc.resource_lock("project", project_id), lc.resource_lock("session", session_id):
            previous = lc.raw_metadata(session_id)
            if not previous or lc.project_id_for(previous) != project_id:
                lc.guard(project_id=project_id)
            lc.write_guard(session_id, options.lifecycle_generation if options else None)
            started = time.monotonic()
            try:
                written = _write_metadata_unfenced(session_id, metadata, options)
            except Exception as exc:
                unfenced_error = exc
                raise
    finally:
        if unfenced_error is not None:
            # 日志必须在跨进程锁释放之后发射: 子进程的 stderr 可能指向无人
            # 排空的管道, 锁内同步写 stderr 一旦阻塞就会放大成其他进程的
            # 锁获取超时。
            _log_metadata_write_failure(session_id, options, unfenced_error)
    # per-write 诊断走 DEBUG: console/file handler 均为 INFO 级, 每次写元数据
    # 都在 INFO 输出会污染常规日志, 且子进程场景会写满 stderr 管道。
    changed = sorted(_changed_fields(previous, written))
    submitted = sorted(options.merge_fields if options and options.merge_fields is not None else metadata)
    logger.debug(
        "[Runtime] metadata_committed session_id=%s pid=%s thread=%s source=%s revision=%s "
        "generation=%s submitted_fields=%s changed_fields=%s preserved_fields=%s "
        "queue_wait_ms=%.1f write_ms=%.1f",
        session_id, os.getpid(), threading.current_thread().name,
        options.source if options and options.source != "direct"
        else sys._getframe(1).f_code.co_name,  # pylint: disable=protected-access
        options.write_revision if options else 0,
        options.lifecycle_generation if options else None, submitted, changed,
        [key for key in submitted if key in metadata and metadata.get(key) != written.get(key)],
        (started - options.queued_at) * 1000 if options else 0,
        (time.monotonic() - started) * 1000,
    )
    return written


def _atomic_write_metadata(fpath: Path, metadata: dict[str, Any]) -> None:
    """Publish under the caller's file lock using the existing replacement retry."""
    payload = json.dumps(metadata, ensure_ascii=False, indent=2)
    tmp = fpath.with_name(f"{fpath.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        from jiuwenswarm.server.runtime.session.project_index import mark_dirty

        mark_dirty(fpath.parent.name)
        _atomic_replace(tmp, fpath)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _write_metadata_unfenced(
    session_id: str,
    metadata: dict[str, Any],
    options: _MetadataWriteOptions | None = None,
) -> dict[str, Any]:
    """同步写入会话元数据(由后台 worker 或 fallback 调用)

    注意: 不更新 _METADATA_CACHE。缓存仅由 _enqueue_write 维护,
    避免 gateway 进程的 init_session_metadata 污染缓存导致后续
    读取不到 agentserver 进程写入的最新数据。

    rebind 版本检查: 调用方可在 ``options.rebind_gen_at_enqueue`` 中传入快照
    入队/捕获时记录的版本。本函数持 ``_FILE_LOCK`` 后重比
    ``_get_rebind_gen(session_id)``, 使"gen 比较"与
    "文件读写"在同一临界区内完成, 消除 worker 队列路径(P3)的 TOCTOU 窗口:
    即使调用方在持锁前比 gen 为"非陈旧", 持锁后又发生了 rebind, 此处也能发现
    并从磁盘当前值保留 rebind 写入的 project 字段。``rebind_session_project``
    自身传入的 gen 已被 bump, 等于当前 gen, 不触发合并。``options.preserve_rebound_fields``
    作为无 gen 追踪路径(外部直写/测试)的回退开关保留。

    options.merge_fields: 惰性迁移等只修改部分字段的写回集合。传入时仅将这些字段
        合并到磁盘当前值,避免旧快照覆盖其他并发更新;会话文件不存在时仍写入
        完整 metadata。
    options.owns_tags: 仅替换最终重读对象的 tags，不执行其他字段的修复或推断；
        未得到非空 metadata 对象时拒绝写入。
    """
    options = options or _MetadataWriteOptions()
    # Read-triggered migration must never recreate a deleted/moved directory.
    fpath = (
        get_agent_sessions_dir() / session_id / "metadata.json"
        if options.expected_fields is not None else _metadata_file(session_id)
    )
    to_write = metadata
    with _FILE_LOCK:
        current: dict[str, Any] | None = None
        if fpath.exists():
            try:
                raw = fpath.read_text(encoding="utf-8")
                parsed = json.loads(raw) if raw.strip() else None
                if isinstance(parsed, dict):
                    current = parsed
            except Exception as exc:  # noqa: BLE001
                if options.migration_key is not None and isinstance(exc, FileNotFoundError):
                    raise _ObsoleteMetadataMigration(
                        f"metadata disappeared before migration: {session_id}"
                    ) from exc
                logger.warning("failed to read metadata.json: %s", exc)

        route = options.expected_permission_route
        if route is not None and (
            current is None or (
                normalize_switchable_session_mode(current.get("mode")) or current.get("mode"),
                current.get("mode_revision"), current.get("team_name"),
            ) != (normalize_switchable_session_mode(route[0]) or route[0], *route[1:])
        ):
            raise RuntimeError("permission_selection_route_changed")

        if options.expected_fields is not None and current is None:
            if not fpath.exists():
                raise _ObsoleteMetadataMigration(f"metadata disappeared before migration: {session_id}")
            raise ValueError(f"invalid metadata before migration: {session_id}")
        # A tags-only payload cannot create or repair a complete Session identity.
        if options.owns_tags:
            if not current:
                raise ValueError("existing metadata required for tag update")
            if options.merge_fields != frozenset({"tags"}) or set(metadata) != {"tags"}:
                raise ValueError("tag update must only own tags")
            # Use the locked disk version verbatim for every other field. A
            # labels-only write must not migrate directories, type or NPC flags.
            to_write = {**current, "tags": copy.deepcopy(metadata["tags"])}
            _atomic_write_metadata(fpath, to_write)
            return to_write
        if (options.permission_selection_write and options.expected_fields is not None
                and any(expected != (key in current, current.get(key))
                        for key, expected in options.expected_fields.items())):
            raise RuntimeError("permission_selection_conflict")
        # 读路径的惰性迁移只拥有少数字段的更新权。若直接替换整份快照,
        # 异步 worker 可能把较新的 message_count 等字段回滚到读取时的旧值。
        if options.merge_fields is not None and current is not None:
            to_write = current.copy()
            for field in options.merge_fields:
                if field not in metadata:
                    continue
                if (
                    options.expected_fields is not None
                    and options.expected_fields[field] != (field in current, current.get(field))
                ):
                    continue
                to_write[field] = metadata[field]

        # Identity guard: a caller that received an empty/partial dict and
        # writes it back would permanently erase session_id, title, created_at
        # and friends (writes replace the whole file, they do not merge). When
        # disk has an identity and the incoming payload does not, treat it as a
        # race-induced dirty write and restore the missing fields.
        needs_identity_recovery = options.merge_fields is None and current and current.get("session_id")
        if needs_identity_recovery and not metadata.get("session_id"):
            recovered = {k: v for k, v in current.items() if k not in metadata}
            to_write = {**current, **metadata}
            logger.warning(
                "blocked overwrite of session identity (session_id=%s): payload "
                "has no session_id, restored %d field(s) from disk: %s",
                session_id, len(recovered), sorted(recovered),
            )

        preserve_selection = not options.permission_selection_write
        if options.permission_selection_initialize and current and "permission_selection" in current:
            preserve_selection = True
        if preserve_selection:
            to_write = to_write.copy()
            if current and "permission_selection" in current:
                to_write["permission_selection"] = current["permission_selection"]
            else:
                to_write.pop("permission_selection", None)

        # The display snapshot is frozen at first binding. Queued metadata
        # captured before uninstall must not remove the persisted identity.
        if current is not None and isinstance(current.get("team_group_identity"), dict):
            to_write = to_write.copy()
            to_write["team_group_identity"] = copy.deepcopy(current["team_group_identity"])

        # A queued chat snapshot captured before mode.set cannot restore its
        # old route, including through the identity recovery path above.
        if current is not None and _mode_revision(current.get("mode_revision")) > _mode_revision(
            metadata.get("mode_revision")
        ):
            to_write = to_write.copy()
            to_write["mode"] = current["mode"]
            to_write["mode_revision"] = current["mode_revision"]

        # External Harness runtime selection is a first-binding field. Preserve
        # the authoritative on-disk value against stale queued snapshots and
        # later attempts to switch the session to another runtime.
        if current is not None and current.get("execution_profile") == "app_role":
            to_write = to_write.copy()
            to_write["execution_profile"] = current["execution_profile"]
            to_write["role_instructions"] = current["role_instructions"]
            from jiuwenswarm.runtime.app_role import is_app_role_team

            if is_app_role_team(current):
                to_write["mode"] = current["mode"]
            # The npc roster, its tool whitelist, and the member bindings are
            # fixed at creation exactly like the profile itself.
            for pinned in ("npc_team", "npc_member", "npc_member_sessions", "role_selection"):
                if pinned in current:
                    to_write[pinned] = current[pinned]
                else:
                    to_write.pop(pinned, None)
        if current:
            if is_npc_session(current):
                to_write = {**to_write, "npc_session": True}
            elif "npc_session" in to_write:
                to_write = {key: value for key, value in to_write.items() if key != "npc_session"}
        if current is not None and isinstance(
            current.get("session_runtime_binding"),
            dict,
        ):
            to_write = to_write.copy()
            to_write["session_runtime_binding"] = copy.deepcopy(
                current["session_runtime_binding"]
            )
        if (
            current is not None
            and isinstance(current.get("session_harness_checkpoint"), dict)
            and not options.replace_harness_checkpoint
        ):
            to_write = to_write.copy()
            to_write["session_harness_checkpoint"] = copy.deepcopy(
                current["session_harness_checkpoint"]
            )

        if options.preserve_pin_fields and current is not None:
            to_write = _merge_pin_fields(current, to_write)
        # Labels have their own fenced read-modify-write service. A queued chat
        # snapshot, including one captured before the first label, never owns them.
        if current is not None and not options.owns_tags:
            to_write = dict(to_write)
            if "tags" in current:
                to_write["tags"] = copy.deepcopy(current["tags"])
            else:
                to_write.pop("tags", None)
        # Selection has its own authoritative field update. Queued history/title
        # snapshots must not roll a newer selection back (including a clear).
        owns_selection = options.merge_fields is not None and "model_selection" in options.merge_fields
        if current is not None and not owns_selection:
            to_write = dict(to_write)
            if "model_selection" in current:
                to_write["model_selection"] = current["model_selection"]
            else:
                to_write.pop("model_selection", None)
        # Only explicit model policy updates own model_mode; chat snapshots
        # and legacy selection writes must preserve the committed policy.
        owns_model_mode = options.merge_fields is not None and "model_mode" in options.merge_fields
        if current is not None and not owns_model_mode:
            to_write = dict(to_write)
            if "model_mode" in current:
                to_write["model_mode"] = current["model_mode"]
            else:
                to_write.pop("model_mode", None)
        # Only the explicit Front projection owns this field. An older Runtime
        # snapshot must neither erase a new failure nor resurrect a cleared one.
        owns_turn_error = options.merge_fields is not None and "last_turn_error" in options.merge_fields
        if current is not None and not owns_turn_error:
            to_write = dict(to_write)
            if "last_turn_error" in current:
                to_write["last_turn_error"] = copy.deepcopy(current["last_turn_error"])
            else:
                to_write.pop("last_turn_error", None)
        # A rewind owns these fields together. Old queued snapshots may still
        # rename a Session, but cannot restore activity from a removed turn.
        if current is not None:
            if _history_revision(metadata) < _history_revision(current):
                to_write = _restore_history_projection(to_write, current)
            owns_history_revision = (
                options.merge_fields is not None and "history_revision" in options.merge_fields
            )
            if not owns_history_revision:
                to_write = dict(to_write)
                if "history_revision" in current:
                    to_write["history_revision"] = current["history_revision"]
                else:
                    to_write.pop("history_revision", None)
        owns_moa = options.owns_moa_enabled or (
            options.merge_fields is not None and "moa_enabled" in options.merge_fields
        )
        if current is not None and not owns_moa:
            to_write = dict(to_write)
            if "moa_enabled" in current:
                to_write["moa_enabled"] = current["moa_enabled"]
            else:
                to_write.pop("moa_enabled", None)
        owns_moa_model = options.owns_moa_model_enabled or (
            options.merge_fields is not None and "moa_model_enabled" in options.merge_fields
        )
        if current is not None and not owns_moa_model:
            to_write = dict(to_write)
            if "moa_model_enabled" in current:
                to_write["moa_model_enabled"] = current["moa_model_enabled"]
            else:
                to_write.pop("moa_model_enabled", None)
        if options.preserve_equipment and current is not None:
            to_write = _merge_session_equipment(current, to_write)
        # 权威 rebind 版本检查: 持锁后重比 gen, 判定调用方传入的快照是否已陈旧。
        # 比调用方持锁前的 pre-check 更可靠 —— 消除"gen 比较与文件写入"之间的
        # TOCTOU 窗口(P3)。rebind 自身传入的 gen 已 bump, 等于当前 gen, 不触发合并。
        effective_preserve_rebound = options.preserve_rebound_fields
        if options.rebind_gen_at_enqueue is not None and current is not None:
            if options.rebind_gen_at_enqueue < _get_rebind_gen(session_id):
                effective_preserve_rebound = True
        if effective_preserve_rebound and current is not None:
            to_write = _merge_rebound_fields(current, to_write)

        # Recheck after merging so partial writes follow the current binding.
        to_write = to_write.copy()
        if current:
            # A queued platform snapshot may predate a plugin update.
            if "extension_data" in current:
                to_write["extension_data"] = current["extension_data"]
            same_project = current.get("project_id") == to_write.get("project_id")
            if same_project and options.merge_fields is None and current.get("workspace_snapshot"):
                to_write["workspace_snapshot"] = current["workspace_snapshot"]
            elif (
                not same_project
                and options.merge_fields is not None
                and "workspace_snapshot" not in options.merge_fields
            ):
                to_write.pop("workspace_snapshot", None)
        _repair_session_project_dir(to_write)

        # A stale ordinary-chat snapshot must never downgrade a persistent group.
        conversation_type = session_type_from_metadata(to_write)
        if current is not None and session_type_from_metadata(current) == "group_chat":
            conversation_type = "group_chat"
        if (fpath.parent / "group.json").is_file():
            conversation_type = "group_chat"
        if conversation_type == "group_chat":
            to_write["type"] = conversation_type

        # Atomic write: write a temp file then rename, so that truncation by
        # write_text can never expose empty content to a concurrent reader
        # (precisely how session identity was being lost).
        _atomic_write_metadata(fpath, to_write)
    return to_write


def commit_session_permission_selection(
    session_id: str, profile: str, previous: dict[str, Any] | None, metadata: dict[str, Any],
    *, bound_team_name: str | None = None,
) -> dict[str, Any]:
    """CAS one selection, optionally publishing its first Team binding together."""
    from jiuwenswarm.common.permission_mode import read_permission_selection
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    field = "permission_selection"
    selection = {"profile": profile, "revision": previous["revision"] + 1 if previous else 1}
    fields = {field: selection, "project_id": lc.project_id_for(metadata)}
    expected = {field: (previous is not None, previous)}
    for identity in ("channel_id", "user_id", "project_id", "project_dir", "work_mode"):
        expected[identity] = (identity in metadata, metadata.get(identity))
    if bound_team_name is not None:
        selection["bound_team_name"] = bound_team_name
        fields["team_name"] = bound_team_name
        expected["team_name"] = ("team_name" in metadata, metadata.get("team_name"))
    read_permission_selection({field: selection})
    current = _write_metadata_sync(
        session_id, fields,
        _MetadataWriteOptions(
            merge_fields=frozenset({field, "team_name"} if bound_team_name is not None else {field}),
            expected_fields=expected, permission_selection_write=True,
            expected_permission_route=(metadata.get("mode"), metadata.get("mode_revision"), metadata.get("team_name")),
        ),
    )
    remove_session_metadata_cache(session_id)
    if current.get(field) != selection:
        raise RuntimeError("permission_selection_conflict")
    return selection


def update_session_model_selection(
    session_id: str, selection: dict[str, Any] | None, *, expected_selection: tuple[bool, Any] | None = None,
    model_mode: str | None = None, moa_model_enabled: bool | None = None,
) -> None:
    """Atomically update selection, intent and an explicitly supplied client policy."""
    from jiuwenswarm.common.model_selection_store import validate_model_mode

    if moa_model_enabled is not None and not isinstance(moa_model_enabled, bool):
        raise ValueError("moa_model_enabled must be a boolean")
    validate_model_mode(model_mode, selection.get("type") if selection is not None else None)
    fields: dict[str, Any] = {"model_selection": selection}
    if model_mode is not None:
        if expected_selection is not None:
            raise ValueError("model_mode cannot be combined with a selection migration")
        fields["model_mode"] = model_mode
    if moa_model_enabled is not None:
        fields["moa_model_enabled"] = moa_model_enabled
    _write_metadata_sync(
        session_id, fields,
        _MetadataWriteOptions(
            merge_fields=frozenset(fields),
            expected_fields={"model_selection": expected_selection} if expected_selection is not None else None,
        ),
    )
    remove_session_metadata_cache(session_id)


def _merge_session_equipment(current: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """整份回写没带装备时，保留磁盘上已记下的专家。显式写入的装备不被盖回去。"""
    if "session_equipment" in metadata:
        return metadata
    equipment = current.get("session_equipment")
    if not isinstance(equipment, dict):
        return metadata
    merged = metadata.copy()
    merged["session_equipment"] = equipment
    return merged


def _merge_pin_fields(current: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    merged = metadata.copy()
    if "pinned" in current:
        merged["pinned"] = bool(current.get("pinned"))
    if "pin_order" in current:
        merged["pin_order"] = int(current.get("pin_order") or 0)
    return merged


def _merge_rebound_fields(current: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """从磁盘当前值保留 rebind 写入的 project 字段, 防止陈旧快照覆盖重绑结果。

    用于 worker 处理"入队早于 rebind"的陈旧快照: 该快照的 project_id/
    project_dir/work_mode/channel_metadata 是重绑前的旧值, 直接写回会覆盖
    rebind。这里以磁盘当前值为准覆盖这几个字段, 其余字段仍用快照值。
    """
    merged = metadata.copy()
    for field in ("project_id", "project_dir", "work_mode", "mode", "channel_metadata", "workspace_snapshot"):
        if field in current:
            merged[field] = current[field]
    if "workspace_snapshot" not in current:
        merged.pop("workspace_snapshot", None)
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


def _log_metadata_write_failure(
    session_id: str, options: _MetadataWriteOptions | None, exc: Exception,
) -> None:
    from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError

    expected_migration_race = (
        options is not None
        and options.migration_key is not None
        and (
            isinstance(exc, _ObsoleteMetadataMigration)
            or (
                isinstance(exc, LifecycleError)
                and exc.code in {"NOT_FOUND", "SESSION_ARCHIVED", "OPERATION_IN_PROGRESS"}
            )
        )
    )
    if expected_migration_race:
        logger.debug("metadata migration skipped: session=%s reason=%s", session_id, exc)
    else:
        # 每次失败仅一条告警（既有日志契约），结构化诊断字段并入同一条记录。
        logger.warning(
            "metadata 异步写入失败: session=%s error=%s pid=%s source=%s revision=%s fields=%s error_type=%s",
            session_id, exc, os.getpid(),
            options.source if options else "direct",
            options.write_revision if options else 0,
            sorted(options.merge_fields) if options and options.merge_fields is not None else "snapshot",
            type(exc).__name__,
        )


def _write_queued_metadata(sid, metadata, options) -> None:
    if options.migration_key is not None and options.migration_key[0] != str(get_agent_sessions_dir()):
        return
    # rebind 版本检查已下沉到 _write_metadata_sync 内部, 持
    # _FILE_LOCK 后重比 gen, 消除"gen 比较与文件写入"的 TOCTOU 窗口(P3)。
    written = _write_metadata_sync(sid, metadata, options)
    # gen 追踪启用时, _write_metadata_sync 可能在持锁后才发现陈旧
    # 并合并 rebound 字段, 故只要启用了 gen 追踪就刷新缓存为落盘结果。
    key = _metadata_cache_key(sid)
    if options.migration_key is not None:
        # A migration must not replace a newer in-memory update
        # that is still waiting in the normal write queue.
        with _CACHE_LOCK:
            cached = _METADATA_CACHE.get(key)
            if cached is not None:
                for name, expected in (options.expected_fields or {}).items():
                    if expected == (name in cached, cached.get(name)) and name in written:
                        cached[name] = written[name]
    elif (
        options.preserve_pin_fields
        or options.rebind_gen_at_enqueue is not None
    ):
        _refresh_written_cache(sid, written, options)


def _ensure_worker_started() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return

        def _worker() -> None:
            while True:
                sid, metadata, options = _METADATA_QUEUE.get()
                try:
                    if sid is None:
                        metadata.set()
                        continue
                    options.context.run(_write_queued_metadata, sid, metadata, options)
                except Exception as exc:  # noqa: BLE001
                    if sid is not None and options is not None:
                        _discard_failed_write(sid, options)
                    _log_metadata_write_failure(sid, options, exc)
                finally:
                    if options is not None and options.migration_key is not None:
                        with _MIGRATION_LOCK:
                            _PENDING_MIGRATIONS.discard(options.migration_key)
                    _METADATA_QUEUE.task_done()

        t = threading.Thread(target=_worker, name="session-metadata-writer", daemon=True)
        t.start()
        _WORKER_STARTED = True


def flush_pending_writes(timeout: float = 10) -> bool:
    _ensure_worker_started()
    deadline = time.monotonic() + timeout
    barrier = threading.Event()
    try:
        _METADATA_QUEUE.put((None, barrier, None), timeout=timeout)
    except queue.Full:
        return False
    return barrier.wait(max(0, deadline - time.monotonic()))


def _enqueue_inference_write(
    session_id: str, metadata: dict[str, Any], fields: set[str], original: dict[str, Any],
) -> None:
    """Coalesce migrations without metadata reads or synchronous queue fallback."""
    if not fields:
        return
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    key = (str(get_agent_sessions_dir()), session_id)
    with _MIGRATION_LOCK:
        if key in _PENDING_MIGRATIONS or len(_PENDING_MIGRATIONS) >= _MAX_PENDING_MIGRATIONS:
            return
        _PENDING_MIGRATIONS.add(key)
    try:
        options = _MetadataWriteOptions(
            preserve_pin_fields=True,
            merge_fields=frozenset(fields),
            expected_fields={field: (field in original, original.get(field)) for field in fields},
            rebind_gen_at_enqueue=_get_rebind_gen(session_id),
            lifecycle_generation=lc.state("session", session_id).get("generation", 0),
            migration_key=key,
        )
        _ensure_worker_started()
        _METADATA_QUEUE.put_nowait((session_id, metadata.copy(), options))
    except Exception as exc:
        with _MIGRATION_LOCK:
            _PENDING_MIGRATIONS.discard(key)
        if not isinstance(exc, queue.Full):
            logger.warning("failed to enqueue metadata migration: session=%s error=%s", session_id, exc)


def _enqueue_write(  # pylint: disable=too-many-arguments,huawei-too-many-arguments
    session_id: str,
    metadata: dict[str, Any],
    sync_write: bool = False,
    preserve_pin_fields: bool = False,
    merge_fields: frozenset[str] | None = None,
    owns_moa_enabled: bool = False,
    owns_moa_model_enabled: bool = False,
    replace_harness_checkpoint: bool = False,
    preserve_equipment: bool = True,
) -> None:
    """将写入操作放入异步队列,队列满时退化为同步写。

    ``sync_write=True`` 时跳过异步队列,在更新缓存后直接同步落盘。
    用于跨进程敏感写入(如 ``set_session_pinned``):返回前必须落盘,
    否则只读磁盘的另一进程(AgentServer)会读到陈旧数据。

    注意: ``_write_metadata_sync`` 本身不更新缓存,缓存更新统一在此函数
    顶部完成,与异步路径行为一致,避免 ``init_session_metadata`` 污染缓存。
    """
    global _WRITE_REVISION
    if eval_sessions.update(session_id, metadata, merge_fields) is not None:
        return
    _repair_session_project_dir(metadata)
    # 立即更新缓存,确保后续读取能看到最新状态
    # 入队前捕获 rebind 版本号: worker 处理时据此判断本快照是否早于一次重绑
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    generation = lc.state("session", session_id).get("generation", 0)
    rebind_gen_at_enqueue = _get_rebind_gen(session_id)
    if preserve_pin_fields:
        metadata = _merge_pin_fields_from_disk(session_id, metadata)
    with _CACHE_LOCK:
        _evict_metadata_cache_locked()
        _WRITE_REVISION += 1
        revision = _WRITE_REVISION
        cache_key = _metadata_cache_key(session_id)
        pending = _PENDING_FIELDS.setdefault(cache_key, {})
        for field in merge_fields if merge_fields is not None else metadata:
            if field in metadata:
                pending[field] = (revision, copy.deepcopy(metadata[field]), _history_revision(metadata))
        previous = _METADATA_CACHE.get(cache_key)
        cached = _merge_pending_fields(metadata, pending, previous)
        # A queued full snapshot does not own tags even before it reaches disk.
        # Keep the last observed labels; an unknown view is refreshed from disk
        # via the absent/old stamp on the next normal metadata read.
        if previous is not None and "tags" in previous:
            cached["tags"] = copy.deepcopy(previous["tags"])
        else:
            cached.pop("tags", None)
        _METADATA_CACHE[cache_key] = cached
        # An externally supplied snapshot is not bound to a fresh disk stamp.
        _CACHE_DISK_STAMPS.setdefault(cache_key, None)
        _METADATA_CACHE_GENERATIONS[cache_key] = generation
    options = _MetadataWriteOptions(
        preserve_pin_fields=preserve_pin_fields,
        preserve_equipment=preserve_equipment,
        rebind_gen_at_enqueue=rebind_gen_at_enqueue,
        lifecycle_generation=generation,
        merge_fields=merge_fields,
        write_revision=revision,
        owns_moa_enabled=owns_moa_enabled,
        owns_moa_model_enabled=owns_moa_model_enabled,
        replace_harness_checkpoint=replace_harness_checkpoint,
    )
    caller = sys._getframe(1)  # pylint: disable=protected-access
    origin = caller.f_back or caller
    options = dataclass_replace(
        options, source=f"{caller.f_globals.get('__name__')}.{caller.f_code.co_name}"
        f"<-{origin.f_globals.get('__name__')}.{origin.f_code.co_name}",
    )
    del caller, origin
    logger.debug(
        "[Runtime] metadata_submitted session_id=%s pid=%s source=%s revision=%s generation=%s "
        "sync=%s queue_depth=%s fields=%s",
        session_id, os.getpid(), options.source, revision, generation, sync_write,
        _METADATA_QUEUE.qsize(), sorted(merge_fields if merge_fields is not None else metadata),
    )
    if sync_write:
        # P2: sync_write 路径同样需要 rebind 版本检查 —— set_session_pinned 等
        # sync_write=True 调用方读取磁盘早于一次 rebind 时, 其快照含旧 project
        # 字段, 回写会覆盖 rebind。版本检查下沉到 _write_metadata_sync 持锁后执行,
        # 与 queue.Full 退化路径、worker 异步路径保持同一保护级别。
        try:
            written = _write_metadata_sync(session_id, metadata, options)
        except Exception:
            _discard_failed_write(session_id, options)
            raise
        if preserve_pin_fields or rebind_gen_at_enqueue is not None:
            _refresh_written_cache(session_id, written, options)
        return
    _ensure_worker_started()
    try:
        _METADATA_QUEUE.put_nowait(
            (
                session_id,
                metadata,
                options,
            )
        )
    except queue.Full:
        if preserve_pin_fields:
            metadata = _merge_pin_fields_from_disk(session_id, metadata)
            with _CACHE_LOCK:
                _evict_metadata_cache_locked()
                _METADATA_CACHE[_metadata_cache_key(session_id)] = metadata.copy()
        # 队列满退化为同步写: 版本检查同样下沉到 _write_metadata_sync 持锁后执行
        try:
            written = _write_metadata_sync(session_id, metadata, options)
        except Exception:
            _discard_failed_write(session_id, options)
            raise
        if preserve_pin_fields or rebind_gen_at_enqueue is not None:
            _refresh_written_cache(session_id, written, options)


def _strip_upload_document_blocks_for_title(content: str) -> str:
    """从标题候选中去掉上传文档提示块（中文或英文头，含收成单行后的形态）。"""
    if "【上传文档" not in content and "[Uploaded documents]" not in content:
        return content
    cleaned = _UPLOAD_DOC_BLOCK_RE.sub("", content)
    cleaned = _UPLOAD_DOC_BLOCK_EN_RE.sub("", cleaned)
    cleaned = _UPLOAD_DOC_NAMED_BLOCK_RE.sub("", cleaned)
    cleaned = _UPLOAD_DOC_COLLAPSED_RE.sub("", cleaned)
    cleaned = _UPLOAD_DOC_COLLAPSED_EN_RE.sub("", cleaned)
    return cleaned.strip()


def _title_from_upload_at_path(content: str) -> str:
    """纯上传消息：取首个 @path / @\"path\" 的 basename 作标题。"""
    match = _AT_PATH_RE.search(content)
    if not match:
        return ""
    path = (match.group(1) or match.group(2) or "").strip()
    if not path:
        return ""
    name = Path(path).name
    return name if name and name not in (".", "..") else ""


def _auto_title(content: str) -> str:
    """从首条用户消息自动生成会话标题"""
    # 先剥离所有小写 XML 注入标签，
    # 避免将系统提示/文件注入/工具标签误识别为会话标题
    cleaned = _INJECTED_TAG_RE.sub("", content).strip()
    cleaned = _ASSET_REF_BLOCK_RE.sub("", cleaned).strip()
    cleaned, _ = strip_debug_directive(cleaned)
    if not cleaned:
        return ""
    without_upload = _strip_upload_document_blocks_for_title(cleaned)
    if without_upload:
        title = without_upload.replace("\n", " ")
        if len(title) > _TITLE_MAX_LEN:
            title = title[:_TITLE_MAX_LEN] + "..."
        return title
    # 纯上传：不把协议标记当标题，改用文件名；无可用路径则空串交给侧栏 fallback
    return _title_from_upload_at_path(cleaned)


def _register_evaluation_session(session_id: str, metadata: dict[str, Any]) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    lc.validate_id(session_id)
    lc.guard(project_id=lc.project_id_for(metadata))
    lc.write_guard(session_id)
    eval_sessions.register(session_id, metadata)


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
    persist_session: bool = False,
    model: str = "",
    model_mode: str | None = None,
    model_selection: dict[str, Any] | None = None,
    moa_enabled: bool = False,
    moa_model_enabled: bool | None = None,
    cron_id: str = "",
    work_mode: str = "",
    channel_metadata: dict[str, Any] | None = None,
    agent_group_name: str = "",
    client_app: str = "",
    execution_profile: str = "default",
    role_instructions: str = "",
    npc_team: dict[str, Any] | None = None,
    role_selection: dict[str, list[str]] | None = None,
    npc_member: dict[str, Any] | None = None,
    npc_member_sessions: dict[str, str] | None = None,
    npc_session: bool = False,
    permission_selection: dict[str, Any] | None = None,
    session_equipment: dict[str, Any] | None = None,
    workspace_snapshot: dict[str, Any] | None = None,
    extension_data: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> None:
    """初始化会话元数据(同步写,确保创建后立即可读)

    ``channel_metadata`` 可选：TUI ``session.create`` 需在首条聊天前写入
    ``cwd``/``project_dir``，供 ``/resume`` current-dir 过滤（见 Issue #2503）。
    ``agent_group_name``：AgentGroup 会话在创建时绑定组名（team.design 的
    designer 会话即用此通道），首条 chat.send 的组解析直接读它。
    ``npc_team``/``npc_member``：app_role 的主从配置，
    均为创建时固定字段（member 会话只带 ``npc_member`` 回指）。
    """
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
        "persist_session": bool(persist_session),
        "model": model,
        "model_source": MODEL_SOURCE_DEFAULT,
        "moa_enabled": moa_enabled is True,
        "cron_id": cron_id,
        "last_user_message_at": _current_timestamp(),
        "pinned": False,
        "pin_order": 0,
        "status": "idle",
        "work_mode": resolved_work_mode,
    }
    previous = _read_metadata(session_id)
    metadata["organization_runtime"] = (
        previous.get("organization_runtime", {"mode": "inprocess"})
        if previous else new_organization_session_settings()
    )
    from jiuwenswarm.common.model_selection_store import validate_model_mode

    if moa_model_enabled is not None and not isinstance(moa_model_enabled, bool):
        raise ValueError("moa_model_enabled must be a boolean")
    validate_model_mode(model_mode, model_selection.get("type") if model_selection is not None else None)
    if model_mode is not None:
        metadata["model_mode"] = model_mode
    if model_selection is not None:
        metadata["model_selection"] = model_selection
    metadata["moa_model_enabled"] = moa_model_enabled is not False
    if agent_group_name:
        metadata["agent_group_name"] = agent_group_name
    if client_app:
        metadata["client_app"] = client_app
    from jiuwenswarm.runtime.app_role import normalize_execution_profile, normalize_npc_team

    execution_profile, role_instructions = normalize_execution_profile(
        execution_profile, role_instructions,
    )
    if npc_session or execution_profile == APP_ROLE_PROFILE:
        metadata["npc_session"] = True
    if role_instructions:
        metadata["role_instructions"] = role_instructions
    if execution_profile != "default":
        metadata["execution_profile"] = execution_profile
        if role_selection:
            metadata["role_selection"] = role_selection
        normalized_team = normalize_npc_team(npc_team)
        if normalized_team is not None:
            metadata["npc_team"] = normalized_team
        if isinstance(npc_member, dict) and npc_member:
            metadata["npc_member"] = dict(npc_member)
        if isinstance(npc_member_sessions, dict) and npc_member_sessions:
            metadata["npc_member_sessions"] = {
                str(name): str(sid) for name, sid in npc_member_sessions.items()
            }
    if isinstance(channel_metadata, dict) and channel_metadata:
        metadata["channel_metadata"] = channel_metadata
    if workspace_snapshot is not None:
        metadata["workspace_snapshot"] = workspace_snapshot
    if session_equipment is not None:
        metadata["session_equipment"] = copy.deepcopy(session_equipment)
    if extension_data:
        metadata["extension_data"] = extension_data
    if tags:
        metadata["tags"] = list(tags)
    # 配额门禁：metadata.json 落盘前检查（对齐 !7494；覆盖 designer/rename 等
    # 不经 session.create bootstrap 预检的调用方）。
    try:
        from jiuwenswarm.enterprise.capabilities.workspace.quota import (
            WorkspaceQuotaExceeded as _workspace_quota_exceeded,
            check_workspace_write,
            is_workspace_quota_enabled,
        )
    except Exception:  # noqa: BLE001
        _workspace_quota_exceeded = ()  # type: ignore[misc, assignment]
        check_workspace_write = None  # type: ignore[assignment]
        is_workspace_quota_enabled = None  # type: ignore[assignment]
    if callable(is_workspace_quota_enabled) and is_workspace_quota_enabled():
        try:
            approx = len(
                json.dumps(metadata, ensure_ascii=False, default=str).encode("utf-8")
            )
            check_workspace_write(additional_bytes=max(64, approx))
        except _workspace_quota_exceeded:
            raise
        except Exception:  # noqa: BLE001
            logger.debug(
                "[workspace.quota] init_session_metadata precheck skipped",
                exc_info=True,
            )
    if permission_selection is not None:
        metadata["permission_selection"] = permission_selection
    if is_single_use_evaluation(mode):
        _register_evaluation_session(session_id, metadata)
        return
    if model_mode is None:
        _write_metadata_sync(
            session_id, metadata,
            _MetadataWriteOptions(permission_selection_initialize=True,
                                  permission_selection_write=permission_selection is not None),
        )
    else:
        # Publish the full metadata on first write. If another writer has already
        # initialized it, merge only the explicitly supplied model policy.
        _write_metadata_sync(
            session_id, metadata,
            _MetadataWriteOptions(
                merge_fields=frozenset({
                    "model_mode", "model_selection", "permission_selection",
                    *({"moa_model_enabled"} if moa_model_enabled is not None else set()),
                }),
                permission_selection_initialize=True,
                permission_selection_write=permission_selection is not None,
            ),
        )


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
    delivery_request_id: str | None = None,
    mode: str | None = None,
    team_name: str | None = None,
    team_template_id: str | None = None,
    agent_group_name: str | None = None,
    team_leader_identity: dict[str, Any] | None = None,
    team_group_identity: dict[str, Any] | None = None,
    accent_color: str | None = None,
    project_dir: str | None = None,
    project_id: str | None = None,
    model: str | None = None,
    moa_enabled: bool | None = None,
    moa_model_enabled: bool | None = None,
    last_user_message_at: float | None = None,
    pinned: bool | None = None,
    pin_order: int | None = None,
    touch_last_message_at: bool = True,
    cache_bust: bool = False,
    sync: bool = False,
    sync_write: bool = False,
    work_mode: str | None = None,
    agent_memory_enabled: bool | None = None,
    session_equipment: dict[str, Any] | None = None,
    session_runtime_binding: dict[str, Any] | None = None,
    session_harness_checkpoint: dict[str, Any] | None = None,
    group_members: list[dict[str, Any]] | None = None,
    conversation_type: str | None = None,
    organization_owner_stopped: bool | None = None,
    is_paused: bool | None = None,
    session_language: str | None = None,
) -> None:
    """更新会话元数据(异步写入,不阻塞调用方)

    title 语义(保持历史防御契约)：
      - title=None  → 不修改（默认）
      - title="x"   → 设置为 "x"
      - title=""    → 忽略（防御意外空值覆盖已有标题）
      - 若需显式清除标题，请设置 clear_title=True

    pinned / pin_order 语义：覆盖式，由 session.pin handler 传入；
    未传(None)时不修改。紧凑重编号由 handler 层统一完成。

    is_paused：覆盖式。Team Stop/pause 成功后写 True，cancel 或续跑恢复后写
    False；未传(None)时不修改。企业版刷新靠此字段重建暂停看板，不应只依赖
    Runner 内存态。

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
    if moa_enabled is not None and not isinstance(moa_enabled, bool):
        raise ValueError("moa_enabled must be a boolean")
    if moa_model_enabled is not None and not isinstance(moa_model_enabled, bool):
        raise ValueError("moa_model_enabled must be a boolean")
    if conversation_type is not None:
        if not isinstance(conversation_type, str) or conversation_type not in {"chat", "group_chat"}:
            raise ValueError("conversation_type must be chat or group_chat")
        if conversation_type == "chat" and group_members is not None:
            raise ValueError("a group roster requires group_chat type")

    if is_paused is not None and not isinstance(is_paused, bool):
        raise ValueError("is_paused must be a boolean")
    metadata = _read_metadata(session_id, cache_bust=cache_bust)
    before = copy.deepcopy(metadata)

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
            "organization_runtime": new_organization_session_settings(),
            "team_name": team_name or "",
            "team_template_id": team_template_id or "",
            "agent_group_name": agent_group_name or "",
            "round_id": 0,
            "project_dir": project_dir or "",
            "project_id": project_id or "",
            "persist_session": False,
            "model": model or "",
            "model_source": MODEL_SOURCE_DEFAULT,
            "moa_enabled": moa_enabled is True,
            "moa_model_enabled": moa_model_enabled is not False,
            "cron_id": "",
            "last_user_message_at": last_user_message_at if last_user_message_at is not None else _current_timestamp(),
            "pinned": bool(pinned),
            "pin_order": pin_order if pin_order is not None else 0,
            "status": "idle",
            "work_mode": resolved_work_mode,
            "is_paused": bool(is_paused) if is_paused is not None else False,
        }
        if session_language is not None:
            metadata["session_language"] = session_language
        # 首次创建时写入 channel_metadata
        if channel_metadata:
            metadata["channel_metadata"] = channel_metadata
        if session_equipment is not None:
            metadata["session_equipment"] = copy.deepcopy(session_equipment)
        if session_runtime_binding is not None:
            metadata["session_runtime_binding"] = copy.deepcopy(
                session_runtime_binding
            )
        if session_harness_checkpoint is not None:
            metadata["session_harness_checkpoint"] = copy.deepcopy(
                session_harness_checkpoint
            )
        if isinstance(team_leader_identity, dict):
            metadata["team_leader_identity"] = copy.deepcopy(team_leader_identity)
        if isinstance(team_group_identity, dict):
            metadata["team_group_identity"] = copy.deepcopy(team_group_identity)
    else:
        # 更新现有元数据
        # channel_id：首次锁定——仅当磁盘值为空时写入，后续不覆盖
        # （与 project_dir/project_id/cron_id/user_id/work_mode 一致语义，
        # 避免联机共享会话被其他通道消息覆写归属通道）
        if channel_id and not (
            isinstance(metadata.get("channel_id"), str)
            and metadata.get("channel_id", "").strip()
        ):
            metadata["channel_id"] = channel_id
        if user_id is not None:
            metadata["user_id"] = user_id
        if mode is not None:
            metadata["mode"] = mode
        if team_name is not None:
            metadata["team_name"] = team_name
        if team_template_id is not None:
            metadata["team_template_id"] = team_template_id
        if agent_group_name is not None:
            metadata["agent_group_name"] = agent_group_name
        # AgentGroup leader identity is a first-binding snapshot. Never replace
        # an existing value, including an invalid legacy value; old sessions
        # must keep the ordinary Team fallback instead of being re-derived from
        # a changed package definition.
        if isinstance(team_leader_identity, dict) and "team_leader_identity" not in metadata:
            metadata["team_leader_identity"] = copy.deepcopy(team_leader_identity)
        # AgentGroup display identity follows the same first-binding snapshot
        # contract as the leader identity. Package removal or later catalog
        # edits must not rewrite how an existing conversation is displayed.
        if isinstance(team_group_identity, dict) and "team_group_identity" not in metadata:
            metadata["team_group_identity"] = copy.deepcopy(team_group_identity)
        if accent_color is not None:
            metadata["accent_color"] = accent_color
        # model：覆盖式——每次请求更新为本次模型
        if model is not None:
            metadata["model"] = model
        if moa_enabled is not None:
            if not isinstance(moa_enabled, bool):
                raise ValueError("moa_enabled must be a boolean")
            metadata["moa_enabled"] = moa_enabled
        if moa_model_enabled is not None:
            if not isinstance(moa_model_enabled, bool):
                raise ValueError("moa_model_enabled must be a boolean")
            metadata["moa_model_enabled"] = moa_model_enabled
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
        if session_equipment is not None:
            metadata["session_equipment"] = copy.deepcopy(session_equipment)
        if (
            session_runtime_binding is not None
            and "session_runtime_binding" not in metadata
        ):
            metadata["session_runtime_binding"] = copy.deepcopy(
                session_runtime_binding
            )
        if session_harness_checkpoint is not None:
            metadata["session_harness_checkpoint"] = copy.deepcopy(
                session_harness_checkpoint
            )
        if is_paused is not None:
            metadata["is_paused"] = bool(is_paused)
        if session_language is not None:
            metadata["session_language"] = session_language

        # 更新最后消息时间(可由 touch_last_message_at=False 关闭,供置顶重编号等
        # 非消息操作复用本函数而不腐蚀 last_message_at 语义)
        if touch_last_message_at:
            metadata["last_message_at"] = _current_timestamp()

    if agent_memory_enabled is not None:
        metadata["agent_memory_enabled"] = agent_memory_enabled
    if conversation_type == "chat" and session_type_from_metadata(metadata) == "group_chat":
        raise ValueError("a group session cannot be changed to ordinary chat")
    if conversation_type is not None:
        metadata["type"] = conversation_type
    if group_members is not None:
        metadata["group_members"] = copy.deepcopy(group_members)
        metadata["type"] = "group_chat"
    if organization_owner_stopped is not None:
        metadata["organization_owner_stopped"] = organization_owner_stopped

    if delivery_request_id is not None:
        metadata["delivery_context"] = _build_session_delivery_context(
            session_id, metadata, channel_id, delivery_request_id, channel_metadata,
        )

    explicit_fields = (
        ("organization_owner_stopped", organization_owner_stopped),
        ("accent_color", accent_color), ("pinned", pinned), ("pin_order", pin_order),
        ("moa_enabled", moa_enabled), ("moa_model_enabled", moa_model_enabled),
        ("session_harness_checkpoint", session_harness_checkpoint),
        ("group_members", group_members), ("is_paused", is_paused),
        ("session_language", session_language),
    )
    changed = _changed_fields(before, metadata) | frozenset(
        name for name, value in explicit_fields if value is not None
    )
    _enqueue_write(
        session_id,
        metadata,
        sync_write=sync_write or sync,
        preserve_pin_fields=pinned is None and pin_order is None,
        merge_fields=changed,
        owns_moa_enabled=moa_enabled is not None,
        owns_moa_model_enabled=moa_model_enabled is not None,
        replace_harness_checkpoint=session_harness_checkpoint is not None,
        preserve_equipment=session_equipment is None,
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
    user_id: str | None = None,
    last_user_message_at: float | None = None,
    is_chat_turn: bool = True,
    explicit_mode_provided: bool = False,
    explicit_model_provided: bool = False,
    work_mode: str | None = None,
    persist_session: bool | None = None,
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
        已由 mode.set 提交路由（存在 ``mode_revision``）的会话，请求只能改变计划态，
        换路由的值被忽略。
      - persist_session：**初始化后不可变**。新 Session 由 ``session.create`` 显式写入；
        仅为兼容旧客户端，历史 metadata 缺字段时允许第一条旧式 chat 请求完成一次初始化，
        此后任何不一致请求只告警、不覆盖。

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
    before = copy.deepcopy(metadata)
    effective_project_dir: str | None = None

    from jiuwenswarm.common.agentos_runtime import is_agentos_workspace_fallback

    workspace_fallback = is_agentos_workspace_fallback(
        channel_id=channel_id,
        project_dir=project_dir,
        project_id=project_id,
    )
    stored_project_id = str((metadata or {}).get("project_id") or "").strip()
    stored_project_dir = str((metadata or {}).get("project_dir") or "").strip().rstrip("/")
    if stored_project_id not in {"", "default", "default_code"} or stored_project_dir not in {
        "", "/home/agentos/workspace",
    }:
        workspace_fallback = False
    binding_project_dir = None if workspace_fallback else project_dir

    if not metadata:
        # 会话元数据不存在：兜底新建（外部渠道隐式创建 session 的场景）
        now = _current_timestamp()
        # work_mode：未传时按 channel_id 推断默认值
        resolved_work_mode = (
            normalize_work_mode(work_mode, default=default_work_mode_for_channel(channel_id))
            if not (isinstance(work_mode, str) and work_mode.strip())
            else normalize_work_mode(work_mode)
        )
        # Runtime resolves the default route even when chat.send omits mode.
        # Keep the historical "unknown" sentinel for persistent sessions.
        single_use = is_single_use_evaluation(mode) and (explicit_mode_provided or is_chat_turn)
        metadata = {
            "session_id": session_id,
            "channel_id": channel_id or "",
            "user_id": user_id or "",
            "created_at": now,
            "last_message_at": now,
            "title": "",
            "message_count": 0,
            "mode": mode if mode is not None and (explicit_mode_provided or single_use) else "unknown",
            "organization_runtime": new_organization_session_settings(),
            "team_name": "",
            "team_template_id": "",
            "round_id": 0,
            "project_dir": binding_project_dir or "",
            "project_id": project_id or "",
            "persist_session": persist_session if isinstance(persist_session, bool) else False,
            "model": model if (model is not None and explicit_model_provided) else "",
            "model_source": (
                MODEL_SOURCE_EXPLICIT
                if (model is not None and explicit_model_provided)
                else MODEL_SOURCE_DEFAULT
            ),
            "cron_id": cron_id or "",
            "last_user_message_at": last_user_message_at if last_user_message_at is not None else now,
            "pinned": False,
            "pin_order": 0,
            "status": "idle",
            "work_mode": resolved_work_mode,
        }
        effective_project_dir = project_dir or None
        if single_use:
            _register_evaluation_session(session_id, metadata)
    else:
        # persist_session：Session 创建期锁定。历史 metadata 没有该字段时允许
        # 旧式 chat.send 的 eternal_conversation_enabled 做一次迁移；字段一旦存在，
        # 即使值为 False 也表示已经完成初始化，后续请求不得改变。
        if "persist_session" not in metadata:
            metadata["persist_session"] = (
                persist_session if isinstance(persist_session, bool) else False
            )
            logger.info(
                "会话 %s 初始化缺失的 persist_session=%s",
                session_id,
                metadata["persist_session"],
            )
        else:
            stored_persist_session = metadata.get("persist_session") is True
            if not isinstance(metadata.get("persist_session"), bool):
                logger.warning(
                    "会话 %s 的 persist_session 非布尔值，按 False 失败关闭",
                    session_id,
                )
                stored_persist_session = False
                metadata["persist_session"] = False
            if (
                isinstance(persist_session, bool)
                and persist_session != stored_persist_session
            ):
                logger.warning(
                    "会话 %s 的 persist_session 已锁定为 %s，忽略请求带来的不一致值 %s",
                    session_id,
                    stored_persist_session,
                    persist_session,
                )

        # 校验 project_dir：首次锁定 / 不一致告警不覆盖
        locked_project = metadata.get("project_dir")
        if workspace_fallback:
            # Execution cwd only: do not persist a project association or treat
            # an old fallback directory as a newly requested binding.
            effective_project_dir = project_dir
        elif isinstance(locked_project, str) and locked_project.strip():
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
            metadata["model_source"] = MODEL_SOURCE_EXPLICIT
        # last_user_message_at：覆盖式
        if last_user_message_at is not None:
            metadata["last_user_message_at"] = last_user_message_at
        # mode：显式覆盖式——仅当请求方显式携带 mode 才覆盖；
        # 未显式携带（如只读 RPC 默认推断）则保持磁盘原值，不腐蚀已锁定的会话 mode。
        # 同时经 deprecate_mode 归一为新三段命名 canonical，旧串静默映射。
        if mode is not None and explicit_mode_provided:
            new_mode = NORMAL_MODE if is_normal_mode(mode) else deprecate_mode(mode)
            old_mode = metadata.get("mode")
            if not _request_mode_keeps_committed_route(metadata, new_mode):
                # mode_revision guards only queued snapshots; a fresh request
                # value would otherwise undo a committed mode.set.
                logger.warning(
                    "session_metadata 保留 mode.set 已提交的路由，忽略请求 mode: "
                    "session=%s stored=%r requested=%r",
                    session_id, old_mode, new_mode,
                )
            else:
                if new_mode != old_mode:
                    logger.info(
                        "session_metadata 显式更新 mode: session=%s '%s' -> '%s' "
                        "(raw=%r)",
                        session_id, old_mode, new_mode, mode,
                    )
                metadata["mode"] = new_mode
        # channel_id：首次锁定——仅当磁盘值为空时写入，后续不覆盖
        # （与 project_dir/project_id/cron_id/user_id/work_mode 一致语义）
        if channel_id and not (
            isinstance(metadata.get("channel_id"), str)
            and metadata.get("channel_id", "").strip()
        ):
            metadata["channel_id"] = channel_id
        # user_id：只在创建时记录（见上方新建分支），已有会话不再由请求补写。
        # A later chat must not claim a session created anonymously.
        # last_message_at：仅 chat 轮次刷新。语义为「agent 最后输出时间」，
        # 只读 RPC 无 agent 输出，不应刷新——否则只读查询会把历史会话的排序时间
        # 刷新成「现在」，导致旧会话被置顶。
        if is_chat_turn:
            metadata["last_message_at"] = _current_timestamp()

    changed_fields = _changed_fields(before, metadata)
    # Commit explicit TUI role changes before a subsequent project rebind reads the disk.
    _enqueue_write(session_id, metadata, preserve_pin_fields=True,
                   sync_write=channel_id == "tui" and "mode" in changed_fields,
                   merge_fields=changed_fields)
    # Execution fallback may come from legacy metadata rather than the request.
    if not is_agentos_workspace_fallback(
        channel_id=channel_id,
        project_dir=effective_project_dir,
        project_id=str(metadata.get("project_id") or ""),
    ):
        effective_project_dir = str(metadata.get("project_dir") or "").strip() or None
    return effective_project_dir


def preserve_agent_group_display_identity(
    agent_group_name: str, identity: dict[str, Any]
) -> None:
    """Persist missing legacy snapshots before uninstall removes their source."""
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    sessions_dir = get_agent_sessions_dir()
    archived_dir = sessions_dir.parent / "sessions_archived"
    session_ids: set[str] = set()
    for root in (sessions_dir, archived_dir):
        if not root.is_dir():
            continue
        for directory in root.iterdir():
            if directory.is_dir():
                session_ids.add(directory.name)
    for session_id in sorted(session_ids):
        with lc.resource_lock("session", session_id):
            session_dir = lc.resolve_session(
                session_id, must_exist=False, sessions_root=sessions_dir
            )
            metadata = _read_metadata_file_in(session_dir)
            if (
                metadata.get("agent_group_name") != agent_group_name
                or "team_group_identity" in metadata
            ):
                continue
            if session_dir.parent == archived_dir:
                operation = lc.state("session", session_id).get("operation")
                if operation and operation.get("status") != "completed":
                    raise lc.LifecycleError(
                        "OPERATION_IN_PROGRESS", "session lifecycle operation in progress"
                    )
                # Archived metadata maintenance follows archive_time's locked
                # atomic write; runtime write fences remain unchanged.
                metadata["team_group_identity"] = copy.deepcopy(identity)
                lc.atomic_json(session_dir / "metadata.json", metadata)
                remove_session_metadata_cache(session_id)
                continue
        metadata["team_group_identity"] = copy.deepcopy(identity)
        options = _MetadataWriteOptions(
            merge_fields=frozenset({"team_group_identity"}),
            expected_fields={"team_group_identity": (False, None)},
        )
        written = _write_metadata_sync(session_id, metadata, options)
        _refresh_written_cache(session_id, written, options)


async def get_session_metadata_async(
    session_id: str,
    cache_bust: bool = False,
    *,
    enable_writeback: bool = True,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Async twin of :func:`get_session_metadata`（``to_thread`` 包装）。

    统一异步入口：gateway 侧 WS 远端实现（``gateway/routing/
    session_metadata_remote``）同签名互换；``user_id`` 仅供远端路由使用，
    本地实现接受即忽略。
    """
    import asyncio

    return await asyncio.to_thread(
        get_session_metadata,
        session_id,
        cache_bust,
        enable_writeback=enable_writeback,
    )


def get_attach_metadata(session_id: str) -> dict[str, Any]:
    """Check lifecycle and project ownership against one current metadata read."""
    from jiuwenswarm.server.runtime.session import lifecycle

    with lifecycle.resource_lock("session", session_id):
        path, version = lifecycle.checked_session_path(session_id)
        if not path.is_dir():
            return {}
        metadata = _read_metadata(session_id, lifecycle_state=version, archived=False)
        if metadata:
            lifecycle.guard(project_id=lifecycle.project_id_for(metadata))
        return metadata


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
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    transient = eval_sessions.read(session_id)
    if transient is not None:
        return transient
    lifecycle_state = (
        lc.state("session", session_id) if cache_bust else lc.session_state_image(session_id)
    )
    if lifecycle_state.get("write_blocked") or lc.session_location(session_id).archived_exists:
        metadata = lc.raw_metadata(session_id)
        if isinstance(metadata, dict) and metadata and not metadata.get("session_id"):
            metadata = {**metadata, "session_id": session_id}
        return metadata
    metadata = _read_metadata(session_id, cache_bust, lifecycle_state=lifecycle_state, archived=False)
    if isinstance(metadata, dict) and metadata:
        metadata = _apply_metadata_defaults_with_inference(
            session_id,
            metadata,
            session_dir=get_agent_sessions_dir() / session_id,
            enable_writeback=enable_writeback,
        )
        metadata.setdefault("team_name", "")
        metadata.setdefault("team_template_id", "")
        metadata.setdefault("agent_group_name", "")
    return metadata


def _normalize_session_equipment_names(value: Any) -> list[str]:
    """Return stable, de-duplicated package names for a metadata snapshot."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


class _KeepPresetMcpApplied:
    """Sentinel: ``save_session_equipment`` leaves ``preset_mcp_applied`` unchanged."""


_KEEP_PRESET_MCP_APPLIED = _KeepPresetMcpApplied()


def save_session_equipment(
    session_id: str,
    *,
    agent_template_name: Any = "",
    plugin_names: Any = None,
    mcp: Any = None,
    preset_mcp_applied: Any = _KEEP_PRESET_MCP_APPLIED,
) -> None:
    """Persist the effective chat equipment after a successful mount.

    ``preset_mcp_applied`` records preset connectors whose default-on decision
    has already been made. Omitting it keeps the previously saved list so a
    plugin-only write does not forget which presets the user turned off.
    """
    if not isinstance(session_id, str) or not session_id.strip():
        return
    if preset_mcp_applied is _KEEP_PRESET_MCP_APPLIED:
        applied = _normalize_session_equipment_names(
            get_session_equipment(session_id, cache_bust=True).get("preset_mcp_applied")
        )
    else:
        applied = _normalize_session_equipment_names(preset_mcp_applied)
    snapshot = {
        "agent_template_name": (
            agent_template_name.strip()
            if isinstance(agent_template_name, str)
            else ""
        ),
        "plugin_names": _normalize_session_equipment_names(plugin_names),
        "mcp": _normalize_session_equipment_names(mcp),
        "preset_mcp_applied": applied,
    }
    if get_session_equipment(session_id, cache_bust=True) == snapshot:
        return
    # The first user record may still be queued. A synchronous equipment
    # update from the older disk snapshot would erase its title and count.
    if not flush_pending_writes():
        raise RuntimeError("session metadata writes did not finish before equipment update")
    if get_session_equipment(session_id, cache_bust=True) == snapshot:
        return
    update_session_metadata(
        session_id=session_id,
        session_equipment=snapshot,
        touch_last_message_at=False,
        cache_bust=True,
        sync_write=True,
    )


def get_session_equipment(
    session_id: str,
    *,
    cache_bust: bool = False,
) -> dict[str, Any]:
    """Read a normalized chat equipment snapshot, or an empty mapping."""
    metadata = get_session_metadata(session_id, cache_bust=cache_bust)
    return session_equipment_from_metadata(metadata)


def session_equipment_from_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Normalize equipment from an already loaded session snapshot."""
    raw = metadata.get("session_equipment") if isinstance(metadata, dict) else None
    if not isinstance(raw, dict):
        return {}
    agent_template_name = raw.get("agent_template_name")
    return {
        "agent_template_name": (
            agent_template_name.strip()
            if isinstance(agent_template_name, str)
            else ""
        ),
        "plugin_names": _normalize_session_equipment_names(raw.get("plugin_names")),
        "mcp": _normalize_session_equipment_names(raw.get("mcp")),
        "preset_mcp_applied": _normalize_session_equipment_names(raw.get("preset_mcp_applied")),
    }


class SessionPinReadError(RuntimeError):
    """Pin ordering cannot be established safely before writing."""

    detail_key = "multiSession.project.pinMetadataUnreadable"


class SessionPinRejection(RuntimeError):
    """置顶被拒绝：该会话置顶后将落入侧边栏可见性盲区。

    置顶区准入（``load_pinned_sessions``）只接纳 ``web`` 渠道会话与带 job
    身份（``cron_id`` 非空或目录名嵌 job id）的 cron 执行会话；cron 分组
    与项目普通列表均排除 pinned。不满足准入的会话置顶后三个列表无一可见，
    用户在 UI 上无法再触达该会话取消置顶。置顶前直接拒绝，``code`` 供
    handler 映射为 FORBIDDEN 错误码。
    """

    code = "FORBIDDEN"


def pinned_session_admitted(session_id: str, meta: dict[str, Any]) -> bool:
    """Whether the pinned area would list this session once pinned.

    Single source of truth for the sidebar visibility contract, shared in both
    directions: ``load_pinned_sessions`` admits by this predicate and
    ``set_session_pinned`` rejects on its negation, so the two can never
    disagree (a disagreement reopens the black hole where a pinned session
    appears in no sidebar list).

    The admission set mirrors what the sidebar can actually show: ``web``
    channel sessions (the project list), plus any session carrying a cron job
    identity (``cron_session_has_job_identity``) — the cron group lists those
    by ``cron_id`` or job-shaped directory name regardless of ``channel_id``,
    so a blank/missing channel value on a cron-named session must not flip its
    visibility (``channel_id or ""`` write paths can legitimately leave it
    empty on disk). Everything else (blank/TUI sessions without job identity)
    is invisible in every list once pinned and must be rejected at pin time.
    """
    if str(meta.get("channel_id") or "").strip() == "web":
        return True
    return cron_session_has_job_identity(session_id, meta.get("cron_id"))


# 会话级 pin 重编号全局序列化锁:保障「设置目标 → 收集所有置顶 → 重编号 → 写回」全过程原子性。
# Gateway 为会话级 pin 的唯一写入方(仅经 Web 本地 handler 处理,不转发 AgentServer)。
_SESSION_PIN_LOCK = threading.Lock()


def set_session_pinned(session_id: str, pinned: bool) -> tuple[bool, int] | None:
    """置顶/取消置顶会话,并对所有置顶会话紧凑重编号为 1..N。幂等。

    整个操作在进程内全局锁内完成:
      1. 读取目标会话状态;
      2. 核实索引候选，索引不可用时扫描全部会话，收集 ``pinned=True`` 的会话;
      3. 按 ``pin_order`` 升序稳定排序,重新分配 1..N(消除间隙);
      4. 仅同步写回状态或排序发生变化的会话。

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

    Raises:
        SessionPinReadError: A candidate could not be read before reordering.
        SessionPinRejection: 置顶(``pinned=True``)一个置顶区不会接纳的会话
        (``pinned_session_admitted`` 为 False:非 ``web`` 渠道且不带 cron job
        身份,含 ``channel_id`` 落空的执行会话)。这类会话置顶后三个侧边栏
        列表均不可见(见类 docstring);取消置顶不受影响。
    """
    started = time.perf_counter()
    lock_ms = read_ms = scan_ms = write_ms = 0.0
    scanned = writes = pinned_count = 0
    outcome = "error"
    try:
        with _SESSION_PIN_LOCK:
            lock_ms = (time.perf_counter() - started) * 1000
            phase = time.perf_counter()
            meta = _read_metadata(session_id, cache_bust=True)
            read_ms = (time.perf_counter() - phase) * 1000
            if not meta:
                outcome = "not_found"
                return None

            current_order = int(meta.get("pin_order", 0))
            if pinned and not pinned_session_admitted(session_id, meta):
                # Pin would drop this session into the sidebar visibility
                # black hole (pinned area rejects it, cron group and project
                # list exclude pinned). Refuse before any write.
                outcome = "rejected_cron_without_identity"
                raise SessionPinRejection(
                    "cron execution session without cron_id cannot be pinned: "
                    "it would disappear from every sidebar list"
                )
            if bool(meta.get("pinned")) == pinned and (
                current_order > 0 if pinned else current_order == 0
            ):
                # Repeated clicks/retries must not rescan every session or rewrite pins.
                outcome = "unchanged"
                return pinned, current_order

            # Compute final orders before writing: the target is written once,
            # and unchanged pins need no disk writes. Keep compact 1..N ordering.
            phase = time.perf_counter()
            sessions_dir = get_agent_sessions_dir()
            pinned_list: list[tuple[str, int]] = []
            if sessions_dir.is_dir():
                from jiuwenswarm.server.runtime.session import lifecycle as lc
                from jiuwenswarm.server.runtime.session.project_index import pin_candidates

                candidates = pin_candidates(sessions_dir)
                directories = (
                    sessions_dir.iterdir() if candidates is None
                    else (sessions_dir / sid for sid in candidates)
                )
                for session_dir in directories:
                    if not session_dir.is_dir():
                        continue
                    sid = session_dir.name
                    if sid.startswith(_NON_LISTABLE_SESSION_PREFIXES):
                        continue
                    state = lc.state("session", sid)
                    if lc.logically_deleted(state) or lc.logically_archived(state):
                        # Accepted but not yet moved/deleted: it already left
                        # the active pin ordering.
                        continue
                    scanned += 1
                    if sid == session_id:
                        continue
                    m, failed = _read_metadata_with_status(sid, cache_bust=True, lifecycle_state=state)
                    if failed:
                        # A missing pin can cause a duplicate order. No writes have started yet.
                        outcome = "unreadable_candidate"
                        raise SessionPinReadError("Cannot read session metadata to determine pin order")
                    if m.get("pinned"):
                        pinned_list.append((sid, int(m.get("pin_order", 0))))
            if pinned:
                pinned_list.append((session_id, int(meta.get("pin_order", 0))))
            pinned_list.sort(key=lambda item: item[1])
            pinned_count = len(pinned_list)
            scan_ms = (time.perf_counter() - phase) * 1000

            phase = time.perf_counter()
            new_order = 0
            if not pinned and (meta.get("pinned") or meta.get("pin_order", 0) != 0):
                update_session_metadata(
                    session_id=session_id, pinned=False, pin_order=0,
                    touch_last_message_at=False, cache_bust=True, sync_write=True,
                )
                writes += 1
            for idx, (sid, old_order) in enumerate(pinned_list, start=1):
                if sid == session_id:
                    new_order = idx
                if old_order == idx and (sid != session_id or meta.get("pinned")):
                    continue
                update_session_metadata(
                    session_id=sid, pinned=True, pin_order=idx,
                    touch_last_message_at=False, cache_bust=True, sync_write=True,
                )
                writes += 1
            write_ms = (time.perf_counter() - phase) * 1000
            outcome = "ok"
            return pinned, new_order
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        log = logger.warning if elapsed_ms >= 1000 or outcome == "error" else logger.info
        log(
            "[session.pin] session_id=%s pinned=%s outcome=%s elapsed_ms=%.1f "
            "lock_ms=%.1f read_ms=%.1f scan_ms=%.1f write_ms=%.1f "
            "scanned=%d pinned_count=%d writes=%d",
            session_id, pinned, outcome, elapsed_ms, lock_ms, read_ms,
            scan_ms, write_ms, scanned, pinned_count, writes,
        )


def increment_session_round_count(session_id: str) -> int:
    """递增并持久化 session 的 round_id，返回递增后的值。

    - 首次调用时从 metadata 中读取 round_id（默认 0），先 ++ 再返回。
    - 持久化到 session metadata，确保重启后 round_id 不丢失。
    """
    metadata = _read_metadata(session_id)
    current_round = int(metadata.get("round_id", 0))
    new_round = current_round + 1
    metadata["round_id"] = new_round
    metadata["last_message_at"] = _current_timestamp()
    _enqueue_write(session_id, metadata, preserve_pin_fields=True,
                   merge_fields=frozenset({"round_id", "last_message_at"}))
    return new_round


def rebind_session_project(
    *,
    session_id: str,
    project_id: str,
    project_dir: str,
    work_mode: str,
) -> dict[str, Any] | None:
    """强制重绑 session 的 ``project_id`` / ``project_dir`` / ``work_mode``。

    打破 ``sync_session_request_metadata`` / ``update_session_metadata`` 的
    "首次锁定不可改"约束，专供 TUI ``/workspace set`` 切换工作目录时同步迁移
    当前会话的 project 归属使用。其他场景不应调用本函数。

    语义：
      - 三字段全部**覆盖式**写入（非首次锁定）；
      - ``pinned`` / ``pin_order`` 等 Gateway 拥有的字段通过
        ``preserve_pin_fields=True`` 合并保留，不被整份回写覆盖；
      - ``last_message_at`` 不刷新（重绑不是消息，避免腐蚀排序时间）。

    Args:
        session_id: 目标会话 ID。
        project_id: 新绑定的项目 ID（须为真实 ``proj_<hex>``）。
        project_dir: 新绑定的项目目录绝对路径。
        work_mode: 新工作模式（``"code"`` / ``"work"``）。

    Returns:
        更新后的完整 metadata；会话不存在（metadata 缺失）时返回 ``None``。
    """
    session_id = (session_id or "").strip()
    if not session_id:
        return None
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata:
        return None
    clean_dir = (project_dir or "").strip()
    metadata["project_id"] = (project_id or "").strip()
    if metadata.get("channel_id") == "web":
        from jiuwenswarm.server.runtime.session import project_store

        project = project_store.get_project_by_id(metadata["project_id"], cache_bust=True)
        metadata["workspace_snapshot"] = (
            project_store.project_workspace_snapshot(project) if project and project.project_dir else None
        )
    metadata["project_dir"] = clean_dir
    metadata["work_mode"] = normalize_work_mode(work_mode)
    current_mode = normalize_switchable_session_mode(metadata.get("mode"))
    if current_mode is not None:
        role, _, phase = current_mode.split(".")
        metadata["mode"] = f"{role}.{metadata['work_mode']}.{phase}"
    # 同步 channel_metadata.project_dir / cwd：/resume 的 current-dir 过滤
    # 优先读 channel_metadata（见 resolve_tui_session_project_path），只改顶层
    # project_dir 会导致会话仍被归到旧目录。
    if clean_dir:
        ch_meta = metadata.get("channel_metadata")
        if not isinstance(ch_meta, dict):
            ch_meta = {}
        ch_meta["project_dir"] = clean_dir
        ch_meta["cwd"] = clean_dir
        try:
            from jiuwenswarm.common.utils import resolve_git_branch

            ch_meta["git_branch"] = resolve_git_branch(clean_dir)
        except Exception:  # noqa: BLE001
            logger.debug(
                "rebind_session_project: resolve_git_branch failed for %s",
                clean_dir, exc_info=True,
            )
        metadata["channel_metadata"] = ch_meta
    # 自增 rebind 版本号, 使此前已入队但尚未处理的陈旧异步快照失效:
    # worker 处理它们时会发现 gen_at_enqueue < 当前 gen, 从而从磁盘保留
    # rebind 写入的 project 字段, 避免陈旧快照写回覆盖刚完成的重绑。
    # 必须在 sync_write 之前 bump, 否则在 sync 写盘窗口内被 worker 处理的
    # 陈旧快照无法被识别。
    _bump_rebind_gen(session_id)
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        preserve_pin_fields=True,
        merge_fields=frozenset({
            "project_id", "project_dir", "work_mode", "mode", "channel_metadata", "workspace_snapshot",
        }),
    )
    return metadata


def invalidate_session_metadata_view(session_id: str) -> None:
    """Force a fresh disk view while retaining pending changes and rebind fences."""
    with _CACHE_LOCK:
        key = _metadata_cache_key(session_id)
        _METADATA_CACHE.pop(key, None)
        _CACHE_DISK_STAMPS.pop(key, None)


def remove_session_metadata_cache(session_id: str) -> None:
    """Remove cached session metadata after the session directory is deleted."""
    with _CACHE_LOCK:
        key = _metadata_cache_key(session_id)
        _METADATA_CACHE.pop(key, None)
        _METADATA_CACHE_GENERATIONS.pop(key, None)
        _CACHE_DISK_STAMPS.pop(key, None)
        _PENDING_FIELDS.pop(key, None)
    with _REBIND_GEN_LOCK:
        _SESSION_REBIND_GEN.pop(_metadata_cache_key(session_id), None)


def _build_session_delivery_context(
    session_id: str,
    metadata: dict[str, Any],
    channel_id: str | None,
    source_request_id: str | None,
    route_metadata: dict[str, Any] | None,
    delivery_kind: str = _DELIVERY_KIND_SERVER_PUSH,
) -> dict[str, Any]:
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

    return delivery_context


def set_session_delivery_context(
    *,
    session_id: str,
    channel_id: str | None,
    source_request_id: str | None,
    route_metadata: dict[str, Any] | None,
    delivery_kind: str = _DELIVERY_KIND_SERVER_PUSH,
    record_activity: bool = True,
) -> dict[str, Any]:
    """刷新 session 级 delivery context，供异步 server_push 恢复路由上下文。

    ``record_activity=False`` only reroutes the pushes (a client that attaches to the
    session, not a message): ``last_message_at`` and ``channel_id`` stay, and a
    session without metadata gets none.
    """
    metadata = _read_metadata(session_id)
    if not metadata and not record_activity:
        return {}
    before = copy.deepcopy(metadata)
    delivery_context = _build_session_delivery_context(
        session_id, metadata, channel_id, source_request_id, route_metadata, delivery_kind,
    )
    normalized_channel_id = delivery_context["channel_id"]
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
    elif record_activity:
        # channel_id：首次锁定——会话归属通道稳定，不被联机场景下其他通道的
        # server_push 覆写；delivery_context.channel_id 仍保持动态更新，
        # 供 build_server_push_message 路由异步推送（evolution watcher 等）到
        # 用户最近活动的通道。
        if normalized_channel_id and not (
            isinstance(metadata.get("channel_id"), str)
            and metadata.get("channel_id", "").strip()
        ):
            metadata["channel_id"] = normalized_channel_id
        metadata["last_message_at"] = _current_timestamp()

    metadata["delivery_context"] = delivery_context
    _enqueue_write(session_id, metadata, preserve_pin_fields=True,
                   merge_fields=_changed_fields(before, metadata))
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
        if not is_team_mode(mode):
            continue
        if not bool(raw.get("temporary_team_session") or raw.get("team_temporary")):
            continue

        session_id = session_dir.name
        try:
            shutil.rmtree(session_dir)
            with _CACHE_LOCK:
                _METADATA_CACHE.pop(_metadata_cache_key(session_id), None)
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
    *,
    channel_id: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """
    获取所有会话的元数据。

    Args:
        limit: Page size.
        offset: Page start.
        channel_id: When given, keep only sessions whose metadata ``channel_id``
            equals it. Filtering happens before pagination so ``total`` and
            ``offset`` stay channel-local.

    Returns:
        (sessions, total): 当前页的会话列表 和 会话总数
    """
    from jiuwenswarm.server.client_attachments.registry import conversation_app

    sessions_dir = get_agent_sessions_dir()
    if not sessions_dir.exists() or not sessions_dir.is_dir():
        return [], 0

    sessions = []
    # 批量入口构建一次 project 映射,所有会话共用,避免 N+1 扫描 project_store。
    dir_to_projects, id_to_work_mode = _build_project_lookup()
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    project_states: dict[str, dict] = {}
    for session_dir in sessions_dir.iterdir():
        if not session_dir.is_dir():
            continue

        session_id = session_dir.name
        if session_id.startswith(_NON_LISTABLE_SESSION_PREFIXES):
            continue
        state = lc.state("session", session_id)
        # Lifecycle state is authoritative for visibility: archive and delete
        # are accepted before the directory moves or disappears, so the active
        # list must hide the Session while cleanup runs in the background.
        if lc.logically_deleted(state) or lc.logically_archived(state):
            continue
        if lc.session_paths(session_id)[1].exists():
            continue
        metadata, metadata_read_failed = _read_metadata_with_status(
            session_id, lifecycle_state=state, archived=False
        )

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
            # 文件存在但读取失败/损坏（半写窗口、磁盘满等）不能静默伪装成合法
            # 空会话：team_name/work_mode 等身份字段已丢失，打上标记让消费方
            # 可以诚实呈现，而不是当作正常旧会话误导用户。判定依据读取侧的
            # 显式失败状态而非文件存在性反推：合法空对象 `{}` 与一次性 OSError
            # 语义不同，前者不标损坏（详见 _read_metadata_with_status）。
            if metadata_read_failed:
                metadata["metadata_corrupted"] = True
                logger.warning(
                    "metadata.json exists but unreadable, listing with corrupted marker (session_id=%s)",
                    session_id,
                )
        else:
            # 低优先级迁移去重入队；队列满时留待下次扫描，不同步写盘。
            metadata = _apply_metadata_defaults_with_inference(
                session_id,
                metadata,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
                background_writeback=not state.get("write_blocked"),
            )

        if metadata.get("ephemeral") is True or conversation_app(metadata) is not None:
            continue
        if channel_id is not None and metadata.get("channel_id") != channel_id:
            continue
        _apply_batch_projection(metadata, session_id, state, project_states,
                                (dir_to_projects, id_to_work_mode))
        # history_path: 仅当会话确有历史文件时才填充，供 IDE 展示“复制历史链接”按钮。
        try:
            from jiuwenswarm.server.runtime.session.session_history import get_read_history_path
            history_path = get_read_history_path(session_id)
            metadata["history_path"] = str(history_path) if history_path.exists() else ""
        except Exception:
            metadata["history_path"] = ""

        sessions.append(metadata)

    # 按最后消息时间倒序排序
    sessions.sort(key=lambda x: x.get("last_message_at", 0), reverse=True)

    total = len(sessions)
    return sessions[offset: offset + limit], total


def collect_all_sessions_metadata(
    user_id: str | None = None,
    *,
    enable_writeback: bool = True,
) -> list[dict[str, Any]]:
    """Share overlapping scans with the same metadata writeback policy."""
    key = (str(get_agent_sessions_dir()), user_id or "", enable_writeback)
    with _COLLECT_LOCK:
        pending = _COLLECT_INFLIGHT.get(key)
        owner = pending is None
        if owner:
            pending = Future()
            _COLLECT_INFLIGHT[key] = pending
    if not owner:
        return copy.deepcopy(pending.result())
    try:
        result = (
            _collect_all_sessions_metadata(user_id)
            if enable_writeback
            else _collect_all_sessions_metadata(user_id, enable_writeback=False)
        )
        pending.set_result(result)
        return copy.deepcopy(result)
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _COLLECT_LOCK:
            _COLLECT_INFLIGHT.pop(key, None)


def _apply_batch_projection(
    meta: dict[str, Any], sid: str, state: dict, project_states: dict[str, dict],
    project_lookup: tuple[dict[str, list[tuple[str, str]]], dict[str, str]],
) -> None:
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    pid = lc.project_id_for(meta, project_lookup=project_lookup)
    if pid not in project_states:
        project_states[pid] = lc.state("project", pid)
    meta.update(lc.projection("session", sid, project_id=pid, value=state,
                              project_value=project_states[pid], archived=False))


def _collect_all_sessions_metadata(
    user_id: str | None = None,
    *,
    enable_writeback: bool = True,
    session_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """收集全部会话元数据(不分页、不排序),供项目统计与置顶会话聚合使用。

    跳过 heartbeat 会话;强制读盘(``cache_bust=True``)以跨进程拿最新数据。
    无 ``metadata.json`` 的旧会话以目录时间戳构造最小兜底信息
    (``project_id=""``、``project_dir=""``、``pinned=False``),归入默认项目统计。
    返回的每个 dict 已对新增字段应用默认值兜底。

    user_id: 非空时,扫描该用户家目录 ``/home/<user_id>/.jiuwenswarm/agent/sessions``
    (与 faas 沙箱按 OS 用户写入的目录一致;前提:业务 user_id == OS 用户名)。
    该路径下直接读盘,不走进程级全局 ``get_agent_sessions_dir`` 单例,避免多连接
    并发时全局态串扰。为空(None)时维持原行为(扫 gateway 进程默认目录)。
    """
    if user_id:
        if not _SAFE_USER_ID_RE.match(user_id):
            logger.warning("[session_metadata] invalid user_id rejected: %r", user_id)
            return []
        sessions_dir = Path("/home") / user_id / ".jiuwenswarm" / "agent" / "sessions"
    else:
        sessions_dir = get_agent_sessions_dir()
    if not sessions_dir.is_dir():
        return []
    result: list[dict[str, Any]] = []
    # 批量入口构建一次 project 映射,所有会话共用,避免 N+1 扫描 project_store。
    dir_to_projects, id_to_work_mode = _build_project_lookup()
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    project_states: dict[str, dict] = {}
    directories = sessions_dir.iterdir() if session_ids is None else (sessions_dir / sid for sid in session_ids)
    for session_dir in directories:
        if not session_dir.is_dir():
            continue
        sid = session_dir.name
        if sid.startswith(_NON_LISTABLE_SESSION_PREFIXES):
            continue
        state = lc.state("session", sid)
        if lc.session_paths(sid, sessions_root=sessions_dir)[1].exists():
            continue
        # Lifecycle state is authoritative for visibility: archive and delete
        # are accepted before the directory moves or disappears.
        if lc.logically_deleted(state) or lc.logically_archived(state):
            continue
        if user_id:
            # 按用户家目录读时,绕过走全局单例的 _read_metadata,直接读该目录下文件,
            # 避免改全局态(并发安全)。仅 cache_bust 语义:直接读盘。
            meta = _read_metadata_file_in(session_dir)
        else:
            meta = _read_metadata(sid, cache_bust=True, lifecycle_state=state, archived=False)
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
            # 用户指定目录不走当前进程的 writer，防止写入错误的用户目录。
            meta = _apply_metadata_defaults_with_inference(
                sid,
                meta,
                session_dir=session_dir,
                dir_to_projects=dir_to_projects,
                id_to_work_mode=id_to_work_mode,
                enable_writeback=False,
                background_writeback=(
                    enable_writeback and not user_id and not state.get("write_blocked")
                ),
            )
        if meta.get("ephemeral") is True:
            continue
        _apply_batch_projection(meta, sid, state, project_states,
                                (dir_to_projects, id_to_work_mode))
        result.append(meta)
    return result


def collect_sessions_metadata_by_ids(
    session_ids: list[str], *, enable_writeback: bool = False,
) -> list[dict[str, Any]]:
    """Collect metadata for explicit session IDs without scanning the directory.

    Targeted variant of ``_collect_all_sessions_metadata`` for cross-module
    projection readers verifying an indexed page. Not shared through the
    inflight-scan cache: its key does not cover the requested ID set.
    """
    return _collect_all_sessions_metadata(
        session_ids=session_ids, enable_writeback=enable_writeback,
    )


# --------------------------------------------------------------------------- #
# common 注入点自注册：import 即注册，供 common 经
# ``common.external_providers.provider("session_metadata")`` 反向取用（分层规则 R1）。
# --------------------------------------------------------------------------- #
def _register_common_provider() -> None:
    from e2a.provider_domains import PROVIDER_DOMAIN_SESSION_METADATA

    from jiuwenswarm.common.external_providers import register

    register(PROVIDER_DOMAIN_SESSION_METADATA, sys.modules[__name__])


_register_common_provider()
