# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Send File Toolkit

提供发送文件到用户的工具。支持发送一个或多个文件。

使用方式：
1. 创建 SendFileToolkit 实例
2. 调用 get_tools() 获取工具列表
3. 工具会自动注册到 Runner 中
"""

from __future__ import annotations

import asyncio
import json
import os
import logging
import threading
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Union

from openjiuwen.core.foundation.tool import LocalFunction, Tool, ToolCard
from openjiuwen.core.runner.callback import AbortError

from jiuwenswarm.agents.harness.common.tools.moved_file_lookup import (
    find_moved_files,
    refresh_record,
)
from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    build_non_retryable_tool_result,
    build_terminal_tool_result,
)
from jiuwenswarm.edition import is_enterprise


logger = logging.getLogger(__name__)

# Enterprise audit shims. ``jiuwenswarm.common.audit_emit`` lives only on the
# dev-stable line — some downstream forks (e.g. dev-stable-ee) ship without
# it, so importing it eagerly would break the OBS path at runtime. Wrap the
# import in :func:`_safe_emit_audit_evt` / :func:`_safe_emit_audit_ua` so the
# tool degrades silently to no-op when the module is unavailable. On forks
# that do ship ``audit_emit``, this routes through its internal
# ``telemetry.audit`` adapter (see :mod:`jiuwenswarm.common.audit_emit`).
try:
    from jiuwenswarm.common.audit_emit import (
        emit_audit_evt as _emit_audit_evt_impl,
        emit_audit_ua as _emit_audit_ua_impl,
    )
    _AUDIT_EMIT_AVAILABLE: bool = True
except ImportError:
    _emit_audit_evt_impl = None  # type: ignore[assignment]
    _emit_audit_ua_impl = None  # type: ignore[assignment]
    _AUDIT_EMIT_AVAILABLE = False


def _safe_emit_audit_evt(**fields: Any) -> None:
    """Best-effort ``emit_audit_evt`` with graceful no-op when unavailable."""
    if not _AUDIT_EMIT_AVAILABLE or _emit_audit_evt_impl is None:
        return
    try:
        _emit_audit_evt_impl(**fields)
    except Exception as exc:  # noqa: BLE001 - audit must never break delivery
        logger.warning("[SendFileToolkit] emit_audit_evt failed: %s", exc)


def _safe_emit_audit_ua(**fields: Any) -> None:
    """Best-effort ``emit_audit_ua`` with graceful no-op when unavailable."""
    if not _AUDIT_EMIT_AVAILABLE or _emit_audit_ua_impl is None:
        return
    try:
        _emit_audit_ua_impl(**fields)
    except Exception as exc:  # noqa: BLE001 - audit must never break delivery
        logger.warning("[SendFileToolkit] emit_audit_ua failed: %s", exc)

# Per-request send_file routing context (session_id / request_id / channel_id / metadata).
# send_file_to_user 工具按全局名注册成单例时，并发请求会互相覆盖实例字段。
# 此 ContextVar 按 async 上下文隔离；工具执行时优先据此解析当前请求路由，
# 避免「最后一次注册的 session/request」串扰（对齐 test/jiuwenclaw）。
_send_file_request_context: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "send_file_request_context", default=None
)

# Session-level dedup for send_file_to_user. Compression may drop prior tool
# results, so the agent can re-call the same path; IM request-level dedup alone
# cannot stop cross-turn duplicates.
_SENT_FILE_PATHS_BY_SESSION: dict[str, dict[str, Any]] = {}
# 与主表同键（身份键组，见 _file_keys）的伴生标记：登记首次投递发生时的请求 id。
# 请求 id 来源取可信路由：调用方显式传参（route.request_id）> ContextVar > 会话态
# 路由镜像（原生交互模式）。同一请求内（模型显式发送与回合收尾直发同处一个请求
# 生命周期）同一物理文件至多投递一次，与首推后是否被系统改写无关——系统侧
# marker/水印改写不构成"改版"。跨请求的放行按版本三元组比对。
_SENT_FILE_DELIVERY_REQUESTS_BY_SESSION: dict[str, dict[str, str]] = {}
# 与主表同键的伴生表：登记时按键留存原大小写 realpath。存活校验不能由小写化的键
# 反推路径——大小写敏感文件系统上含大写字母的登记路径经小写串 exists 恒为否，
# 挂载别名场景（B_21 生产路径）会退回双发（检视意见 CR-2，见 B_21）。
_SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION: dict[str, dict[str, str]] = {}
# 与主表同键的伴生表：按身份键累计已投递的显式 target_channels。跨请求同版本
# 跳过前先比目标覆盖——同文件发往新目标（如 web 已发、再发 IM）必须放行，否则
# 新目标端收不到文件（检视意见 CR-3）；空集 = 默认全渠道路由。
_SENT_FILE_DELIVERY_TARGETS_BY_SESSION: dict[str, dict[str, tuple[str, ...]]] = {}
# 以主表的 rp 键为键：回合收尾时看到的文件版本。产物 hook 会在投递之后改写文件
# （如打标记），回执只有投递时的版本，之后改名就对不上；重新投递时作废。
_SENT_FILE_LAST_VERSIONS_BY_SESSION: dict[str, dict[str, dict[str, Any]]] = {}
# 每个会话按请求保存最近成功投递的内容指纹集合：
# session_id -> {request_id: fingerprints}。只保留最近
# _SENT_CONTENT_MAX_REQUESTS_PER_SESSION 个请求槽（超出按插入序淘汰最旧请求），
# 同一请求跨调用复用；同会话请求交错时互不覆盖；跨请求不做内容比对（放行）。
_SENT_CONTENT_MAX_REQUESTS_PER_SESSION = 128
_SENT_CONTENT_BY_SESSION: dict[str, dict[str, set[tuple[int, str]]]] = {}
# 进行中的内容预占：session_id -> {fingerprint: request_id}。
# 判定 + 预占是原子短临界区，覆盖上传/推送 await 期间的并发同内容调用。
_INFLIGHT_CONTENT_BY_SESSION: dict[str, dict[tuple[int, str], str]] = {}
# 仅保护“内容判定 + 预占/登记”的短临界区，不覆盖上传/推送网络等待。
# 用 threading.Lock（不用 asyncio.Lock）：临界区是纯同步内存操作、不含 await；
# 且避免 send_file 在不同事件循环/线程中执行时 asyncio.Lock 的跨 loop RuntimeError。
_CONTENT_LEDGER_LOCK = threading.Lock()
# 请求级路由在会话态里的镜像键（见 set_send_file_request_context）。
_SEND_FILE_ROUTE_SESSION_KEY = "send_file_request_route"
# 回合收尾查找已改名投递文件的等待上限，每回合至多查找一次。
_MOVED_FILE_LOOKUP_TIMEOUT_S = 5.0


def set_send_file_request_context(
    *,
    request_id: str | None = None,
    session_id: str | None = None,
    channel_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    session: Any = None,
    sessions_root: str | Path | None = None,
) -> Token:
    """Bind send_file routing context for the current async request.

    返回 Token 供调用方在请求结束时 ``reset_send_file_request_context`` 恢复。
    仅记录非空字段；调用方应在请求入口设置、finally 中重置。

    ``session`` 是回合实际读取的运行时 session：原生交互模式下回合任务不继承
    请求任务的上下文，回合收尾钩子里的系统直发读不到这里绑定的 ContextVar，
    路由同时写进会话态供 :func:`send_files_directly` 回读。

    ``sessions_root`` 是请求所属租户的 sessions 根目录。缺失时 chat.file 历史
    记录会退回 ``get_agent_sessions_dir()`` 的进程默认租户，写进错误目录。
    """
    ctx: dict[str, Any] = {}
    if request_id is not None:
        ctx["request_id"] = request_id
    if session_id is not None:
        ctx["session_id"] = session_id
    if channel_id is not None:
        ctx["channel_id"] = channel_id
    if metadata is not None:
        ctx["metadata"] = dict(metadata)
    if sessions_root is not None and str(sessions_root).strip():
        ctx["sessions_root"] = str(sessions_root)
    updater = getattr(session, "update_state", None)
    if callable(updater):
        try:
            updater({_SEND_FILE_ROUTE_SESSION_KEY: dict(ctx)})
        except Exception as exc:  # noqa: BLE001 - 镜像写失败只失去直发路由
            logger.warning("[SendFileToolkit] mirror request route to session failed: %s", exc)
    return _send_file_request_context.set(ctx)


def get_send_file_request_context() -> dict[str, Any] | None:
    """Return send_file routing context for the current request, or None if unset."""
    return _send_file_request_context.get()


def _current_send_request_id(session: Any = None) -> str:
    """当前请求 id：请求级 ContextVar 优先，缺失时回读会话态路由镜像。

    原生交互模式下回合任务读不到 ContextVar（同 ``_registry_session_id`` 的
    既有事实），同请求闸不能因此失效；两者都拿不到才返回空串（闸不生效，
    走版本比对）。
    """
    ctx = get_send_file_request_context()
    if isinstance(ctx, dict) and ctx.get("request_id"):
        return str(ctx.get("request_id"))
    route = _send_file_route_from_session(session)
    if route:
        return str(route.get("request_id") or "")
    return ""


def reset_send_file_request_context(token: Token) -> None:
    """Restore the previous send_file routing context binding."""
    _send_file_request_context.reset(token)


def _file_keys(path: str) -> tuple[str, ...]:
    """文件身份键组：去重按物理文件归一，不按路径字符串；任一键命中即同一已登记文件。

    - ``dev:{st_dev}:{st_ino}``：跨挂载别名（沙箱 /home/... 与宿主 /data/chats/...）
      指向同一底层文件时二者一致；但"写临时文件后 os.replace 原子替换"会换 inode，
      单靠它会漏判（检视意见，见 B_21）。
    - ``rp:{realpath}``：同一路径的 realpath 键不随 inode 漂移，补齐替换式改写与
      inode 复用场景；文件不存在时只剩这一键。
    """
    path = str(path)
    # realpath 键先算后拼：f-string 表达式内不能含反斜杠（Python 3.11 语法限制，
    # CI 解释器版本；3.12+ 才放开）。
    rp = os.path.realpath(path).replace("\\", "/").lower()
    keys = [f"rp:{rp}"]
    try:
        st = os.stat(path)
        keys.append(f"dev:{st.st_dev}:ino:{st.st_ino}")
    except OSError:
        pass
    return tuple(keys)


def _registered_path_alive(path: str) -> bool:
    """登记路径存活判定：独立出口便于测试模拟大小写敏感文件系统。"""
    return os.path.exists(path)


def _same_request_gate_hit(
    request_marks: dict[str, str],
    key_origins: dict[str, str],
    keys: tuple[str, ...],
    current_request: str,
) -> bool:
    """同请求单次投递闸：登记标记等于当前请求即命中（S_30 不变量 2）。

    realpath 键命中直接成立（同路径改写，无论原地写还是替换式写）；仅 inode 键
    命中（挂载别名访问）时须「与该 inode 键配对登记」的原大小写路径仍在盘上——
    别名共存则命中；登记路径已删除视为 inode 复用，放行新交付物。存活校验只看
    命中键自己的登记路径：本请求还投过其它文件时不能用它们的存活状态代替，否则
    多文件同请求下 inode 复用会把新交付物误判成已投递（检视意见见 B_21）。
    """
    if not current_request:
        return False
    if any(k.startswith("rp:") and request_marks.get(k) == current_request for k in keys):
        return True
    for key in keys:
        if key.startswith("dev:") and request_marks.get(key) == current_request:
            origin = key_origins.get(key) or ""
            if origin and _registered_path_alive(origin):
                return True
    return False


def _version_tuple(record: dict[str, Any]) -> tuple:
    """投递回执记录的版本三元组：内容版本比对用，路径字段不参与（别名不敏感）。"""
    return (record.get("size"), record.get("mtime_ns"), record.get("sha256"))


def _find_record_by_identity(files: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    """按文件身份键组在回执记录列表中定位对应条目；找不到返回 None（视为版本未知）。"""
    for item in files or ():
        if isinstance(item, dict) and set(_file_keys(str(item.get("path") or ""))) & set(keys):
            return item
    return None


def _targets_covered(
    delivered_targets: dict[str, tuple[str, ...]],
    keys: tuple[str, ...],
    targets: tuple[str, ...],
) -> bool:
    """同版本跨请求跳过的目标维度闸（S_30 不变量 3）。

    显式目标非空时要求本次每个目标都已投递过，缺一个就放行——新目标端收不到
    文件比已投递端多收一份更不可接受。未显式指定目标（默认全渠道路由）不参与
    比对，维持既有跳过行为。
    """
    if not targets:
        return True
    delivered: set[str] = set()
    for key in keys:
        delivered.update(delivered_targets.get(key) or ())
    return set(targets) <= delivered


_MIN_XLSX_BYTES = 6000


def _xlsx_size_warning(file_path: str) -> str | None:
    """Return a warning string for suspiciously small workbook files, else None.

    仅供提醒，不拦截发送：极小工作簿可能是合法产物，也可能来自构建工具链
    失败后生成的空白文件（仅含默认空 Sheet1）。
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in (".xlsx", ".xlsm"):
        return None
    try:
        size = os.path.getsize(file_path)
    except OSError:
        return None
    if size < _MIN_XLSX_BYTES:
        return (
            f"⚠️ 文件「{os.path.basename(file_path)}」大小仅为 {size} 字节"
            f"（低于建议阈值 {_MIN_XLSX_BYTES} 字节），"
            "可能为空白或未正确渲染的工作簿。建议先用 read_file 确认内容，"
            "若只有空白默认 Sheet1 则说明生成失败，应重新生成后再发送。"
        )
    return None


def _append_size_warnings(result: str, size_warnings: list[str]) -> str:
    if result and size_warnings:
        return result + "\n" + "\n".join(size_warnings)
    return result


def _partition_sent_files(
    session_id: str,
    paths: list[str],
    receipt=None,
    request_id: str | None = None,
    targets: tuple[str, ...] = (),
) -> tuple[list[str], list[str]]:
    """Split *paths* into (new_to_send, already_sent). Does not mutate the registry.

    判定顺序（契约见 harness S_30）：身份键组任一键未登记 → 新投递；同请求闸
    命中 → 跳过（同一请求内同一物理文件至多投递一次，与首推后是否被系统改写
    无关——原地写与替换式写都拦住，见 ``_same_request_gate_hit``）；回执缺失 →
    保守跳过（无法验版本，沿用历史行为）；版本三元组相等且目标已覆盖 → 跳过
    （同版本已推送，跨请求同样生效）；否则新投递（跨请求"改版后可以重发"或
    发往新目标）。

    ``request_id`` 来自调用方已解析的可信路由（``route.request_id``）；未传时
    回退 :func:`_current_send_request_id`（ContextVar → 会话态镜像）。
    ``targets`` 为本次显式 target_channels（已归一化）；同版本跳过前按目标覆盖
    比对（``_targets_covered``）。
    """
    sid = (session_id or "").strip() or "default"
    sent = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
    request_marks = _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.get(sid) or {}
    key_origins = _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.get(sid) or {}
    delivered_targets = _SENT_FILE_DELIVERY_TARGETS_BY_SESSION.get(sid) or {}
    current_request = request_id or _current_send_request_id()
    new_paths: list[str] = []
    skipped: list[str] = []
    for path in paths:
        keys = _file_keys(path)
        registered = next((k for k in keys if k in sent), None)
        if registered is None:
            new_paths.append(path)
            continue
        if _same_request_gate_hit(request_marks, key_origins, keys, current_request):
            skipped.append(path)
            continue
        if receipt is None:
            skipped.append(path)
            continue
        previous = sent.get(registered)
        if previous is None:
            # 历史登记未携带回执，版本不可验，保守去重。
            skipped.append(path)
            continue
        previous_item = _find_record_by_identity(getattr(previous, "files", None), keys)
        current_item = _find_record_by_identity(getattr(receipt, "files", None), keys)
        # 同版本判定与目标覆盖拆开：控制语句内布尔表达式有门禁上限（G.CTL.03）。
        same_version = (
            previous_item is not None
            and current_item is not None
            and _version_tuple(previous_item) == _version_tuple(current_item)
        )
        if same_version and _targets_covered(delivered_targets, keys, targets):
            skipped.append(path)
            continue
        new_paths.append(path)
    return new_paths, skipped


_COPY_SKIP_NOTICE = "已检测到同内容副本，仅发送首份；无需重复调用。"
_COPY_SKIP_RETRY_NOTICE = "已合并同内容副本；重试时只需发送首份文件。"


def _session_ledger_key(session_id: str | None) -> str:
    """会话去重表键：与既有发送表一致，空值归 ``default``。"""
    return (session_id or "").strip() or "default"


def _content_fingerprint(record: Any) -> tuple[int, str] | None:
    """内容指纹 = (size, sha256)；仅非空且可哈希文件参与内容去重。"""
    if not isinstance(record, dict):
        return None
    try:
        size = int(record.get("size", 0))
    except (TypeError, ValueError):
        return None
    if size <= 0:
        return None
    sha256 = str(record.get("sha256") or "").strip()
    if not sha256:
        return None
    return (size, sha256)


def _records_by_resolved_path(receipt: Any) -> dict[str, dict[str, Any]]:
    """投递回执记录按 resolve 后路径建索引，与 capture_delivery 写入口径一致。"""
    records: dict[str, dict[str, Any]] = {}
    for record in getattr(receipt, "files", None) or ():
        if not isinstance(record, dict):
            continue
        raw_path = record.get("path")
        if not raw_path:
            continue
        try:
            resolved = str(Path(str(raw_path)).resolve())
        except OSError:
            resolved = str(raw_path)
        records[resolved] = record
    return records


def _record_for_path(records: dict[str, dict[str, Any]], path: str) -> dict[str, Any] | None:
    try:
        resolved = str(Path(str(path)).resolve())
    except OSError:
        resolved = str(path)
    return records.get(resolved)


def _identity_registered_for_request(
    path: str,
    *,
    sent_table: dict[str, Any],
    request_marks: dict[str, str],
    request_id: str,
) -> bool:
    """该路径的文件身份是否已在当前请求登记过（force 重发同一文件的判定）。"""
    if not request_id:
        return False
    for key in _file_keys(path):
        if key in sent_table and request_marks.get(key) == request_id:
            return True
    return False


def _collapse_same_content_paths(
    paths: list[str],
    receipt: Any,
    *,
    session_id: str | None,
    request_id: str | None,
    force: bool,
    sent_table: dict[str, Any],
    request_marks: dict[str, str],
    reserve: bool = False,
) -> tuple[list[str], list[str], list[tuple[int, str]]]:
    """按内容指纹收敛同内容异名副本，同一调用内只保留一份。

    跨调用/并发维度复用会话内容账本：``_SENT_CONTENT_BY_SESSION`` 按 request_id 分槽
    （每会话保留最近若干请求），只比对当前 request_id 对应槽（跨请求放行、请求交错
    互不覆盖）；``_INFLIGHT_CONTENT_BY_SESSION`` 阻止同请求并行调用同时下发同一内容。
    ``force`` 只放行“当前请求已登记身份的同一路径重发”，不放行同内容异名副本。
    整个判定在 ``_CONTENT_LEDGER_LOCK`` 内同步完成。
    """
    records = _records_by_resolved_path(receipt)
    path_fps: dict[str, tuple[int, str] | None] = {}
    group_order: list[tuple[int, str]] = []
    groups: dict[tuple[int, str], list[str]] = {}
    for path in paths:
        fp = _content_fingerprint(_record_for_path(records, path))
        path_fps[path] = fp
        if fp is None:
            continue
        if fp not in groups:
            groups[fp] = []
            group_order.append(fp)
        groups[fp].append(path)

    sid = _session_ledger_key(session_id)
    effective_request_id = str(request_id or "")
    kept_paths: list[str] = []
    copy_skipped: list[str] = []
    reserved: list[tuple[int, str]] = []
    with _CONTENT_LEDGER_LOCK:
        selected_rep: dict[tuple[int, str], str] = {}
        skipped_fps: set[tuple[int, str]] = set()
        session_content = _SENT_CONTENT_BY_SESSION.get(sid)
        sent_fps: set[tuple[int, str]] = set()
        if effective_request_id and session_content:
            sent_fps = session_content.get(effective_request_id) or set()
        inflight = _INFLIGHT_CONTENT_BY_SESSION.get(sid) or {}
        for fp in group_order:
            group = groups[fp]
            registered_rep = None
            if force and effective_request_id:
                for candidate in group:
                    if _identity_registered_for_request(
                        candidate,
                        sent_table=sent_table,
                        request_marks=request_marks,
                        request_id=effective_request_id,
                    ):
                        registered_rep = candidate
                        break
            representative = registered_rep if registered_rep is not None else group[0]
            if effective_request_id and inflight.get(fp) == effective_request_id:
                skipped_fps.add(fp)
                continue
            if fp in sent_fps:
                allowed_resend = (
                    force
                    and registered_rep is not None
                    and representative == registered_rep
                )
                if not allowed_resend:
                    skipped_fps.add(fp)
                    continue
            selected_rep[fp] = representative
            if reserve and effective_request_id:
                reserved.append(fp)

        kept_fps: set[tuple[int, str]] = set()
        for path in paths:
            fp = path_fps.get(path)
            if fp is None:
                kept_paths.append(path)
                continue
            if fp in skipped_fps:
                copy_skipped.append(path)
                continue
            if path == selected_rep.get(fp) and fp not in kept_fps:
                kept_paths.append(path)
                kept_fps.add(fp)
            else:
                copy_skipped.append(path)
        if reserved:
            inflight_entry = _INFLIGHT_CONTENT_BY_SESSION.setdefault(sid, {})
            for fp in reserved:
                inflight_entry[fp] = effective_request_id
    return kept_paths, copy_skipped, reserved


def _register_content_fingerprints(
    session_id: str | None,
    paths: list[str],
    receipt: Any,
    request_id: str | None,
    reserved_fps: tuple[tuple[int, str], ...] | list[tuple[int, str]] = (),
) -> None:
    """成功投递后登记成功路径的内容指纹，并释放本次成功路径的 inflight 预占。"""
    effective_request_id = str(request_id or "")
    if not effective_request_id:
        return
    records = _records_by_resolved_path(receipt)
    fps: set[tuple[int, str]] = set()
    for path in paths:
        fp = _content_fingerprint(_record_for_path(records, path))
        if fp is not None:
            fps.add(fp)
    sid = _session_ledger_key(session_id)
    with _CONTENT_LEDGER_LOCK:
        if fps:
            session_map = _SENT_CONTENT_BY_SESSION.setdefault(sid, {})
            request_fps = session_map.pop(effective_request_id, set())
            request_fps.update(fps)
            session_map[effective_request_id] = request_fps
            while len(session_map) > _SENT_CONTENT_MAX_REQUESTS_PER_SESSION:
                oldest_request = next(iter(session_map))
                session_map.pop(oldest_request, None)
        release_fps = set(fps)
        release_fps.update(reserved_fps or ())
        inflight = _INFLIGHT_CONTENT_BY_SESSION.get(sid)
        if inflight:
            for fp in release_fps:
                if inflight.get(fp) == effective_request_id:
                    inflight.pop(fp, None)
            if not inflight:
                _INFLIGHT_CONTENT_BY_SESSION.pop(sid, None)


def _release_inflight_fingerprints(
    session_id: str | None,
    fps: list[tuple[int, str]] | tuple[tuple[int, str], ...] | set[tuple[int, str]],
    request_id: str | None,
) -> None:
    """释放本次调用持有的 inflight 预占；只删除值等于当前 request_id 的项。"""
    effective_request_id = str(request_id or "")
    if not effective_request_id or not fps:
        return
    sid = _session_ledger_key(session_id)
    with _CONTENT_LEDGER_LOCK:
        inflight = _INFLIGHT_CONTENT_BY_SESSION.get(sid)
        if not inflight:
            return
        for fp in fps:
            if inflight.get(fp) == effective_request_id:
                inflight.pop(fp, None)
        if not inflight:
            _INFLIGHT_CONTENT_BY_SESSION.pop(sid, None)


def _append_copy_skip_notice(
    result: str,
    copy_skipped_files: list[str],
    retry_files: list[str] | None = None,
) -> str:
    """三投递通道统一追加同内容副本提示；失败时给可重试中性提示。

    失败结果不得出现“无需重复调用”，否则模型会停止重试，用户收不到文件。
    """
    if not copy_skipped_files:
        return result
    names: list[str] = []
    if result.startswith("[ERROR]") or not result:
        source_files = retry_files if retry_files is not None else copy_skipped_files
        for path in source_files:
            text = str(path).strip()
            if text:
                names.append(os.path.basename(text))
        notice = _COPY_SKIP_RETRY_NOTICE
        if names:
            notice = f"已合并同内容副本；重试时只需发送：{'、'.join(names)}"
    else:
        for path in copy_skipped_files:
            text = str(path).strip()
            if text:
                names.append(os.path.basename(text))
        notice = _COPY_SKIP_NOTICE
        if names:
            notice = f"{notice}\n已跳过副本：{'、'.join(names)}"
    if result:
        return f"{result}\n{notice}"
    return notice


def _format_skipped_file_links(skipped_files: list[str], session_id: str) -> list[str]:
    """Best-effort download links for files already delivered in this session.

    A user who reports "I did not receive the file" must still get something
    clickable even when the duplicate guard blocks a second push.
    """
    lines: list[str] = []
    for path in skipped_files:
        name = os.path.basename(path)
        url = ""
        try:
            from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                build_file_download_info,
            )

            info = build_file_download_info(path, name, session_id)
            url = str(info.get("download_url") or "").strip()
        except Exception as exc:  # noqa: BLE001 - a missing link must not fail the tool
            logger.warning("[SendFileToolkit] build download link failed: %s (%s)", path, exc)
        lines.append(f"  - {name}: {url}" if url else f"  - {path}")
    return lines


def _mark_files_sent(
    session_id: str,
    paths: list[str],
    receipt=None,
    request_id: str | None = None,
    targets: tuple[str, ...] = (),
) -> None:
    """按身份键组登记回执、请求标记、原路径与投递目标（每键齐登记，闸与比对才能跨键命中）。

    目标按累计并集登记：跨请求补发新目标后，同版本跳过对旧目标仍然生效。
    """
    sid = (session_id or "").strip() or "default"
    sent = _SENT_FILE_PATHS_BY_SESSION.setdefault(sid, {})
    request_marks = _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.setdefault(sid, {})
    key_origins = _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.setdefault(sid, {})
    delivered_targets = _SENT_FILE_DELIVERY_TARGETS_BY_SESSION.setdefault(sid, {})
    last_versions = _SENT_FILE_LAST_VERSIONS_BY_SESSION.setdefault(sid, {})
    marked_request = request_id or _current_send_request_id()
    for path in paths:
        origin = os.path.realpath(str(path))
        for key in _file_keys(path):
            sent[key] = receipt
            last_versions.pop(key, None)
            request_marks[key] = marked_request
            key_origins[key] = origin
            delivered_targets[key] = tuple(
                dict.fromkeys((delivered_targets.get(key) or ()) + tuple(targets))
            )
    _register_content_fingerprints(sid, paths, receipt, marked_request)


async def _record_confirmed_delivery(paths, session_id, receipt):
    try:
        from jiuwenswarm.server.runtime.skill_turbo.execution_contract import record_delivery
        await record_delivery(paths, session_id, receipt=receipt)
    except AbortError:
        raise
    except Exception:
        logger.warning('[SendFileToolkit] record_delivery 失败 session_id=%s', session_id, exc_info=True)
        return '文件已发送，但交付记账未完成；同一文件版本再次调用发送工具可补记账，不会重复投递。'
    return ''


def clear_sent_files_for_session(session_id: str | None) -> None:
    """Drop session dedup state when the session adapter is cleaned up."""
    sid = (session_id or "").strip() or "default"
    _SENT_FILE_PATHS_BY_SESSION.pop(sid, None)
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop(sid, None)
    _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.pop(sid, None)
    _SENT_FILE_DELIVERY_TARGETS_BY_SESSION.pop(sid, None)
    _SENT_FILE_LAST_VERSIONS_BY_SESSION.pop(sid, None)
    with _CONTENT_LEDGER_LOCK:
        _SENT_CONTENT_BY_SESSION.pop(sid, None)
        _INFLIGHT_CONTENT_BY_SESSION.pop(sid, None)


@dataclass
class SendFileRoute:
    """Per-request routing context for send_file (resolved from contextvars)."""

    request_id: str
    session_id: str
    channel_id: str
    metadata: dict[str, Any] | None
    # 租户 sessions 根目录。chat.file 历史记录必须落在这里，否则会按
    # get_agent_sessions_dir() 的进程默认值写到 agent_default，与真实租户
    # （如 agent_office）分裂——history.get 按真实会话目录查询读不到该记录，
    # 刷新后文件卡无法恢复。由适配层在绑定请求路由时一并带入。
    sessions_root: str | None = None


class SendFileToolkit:
    """Toolkit for sending files to users."""

    def __init__(
        self,
        request_id: str,
        session_id: str,
        channel_id: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Initialize SendFileToolkit.

        Args:
            request_id: Request identifier for message routing.
            session_id: Session identifier for message routing.
            channel_id: Channel identifier for message routing.
            metadata: 与 AgentRequest.metadata 一致（E2A channel_context 映射结果），用于 send_push。
        """
        self.request_id = request_id
        self.session_id = session_id
        self.channel_id = channel_id
        self._request_metadata = dict(metadata) if metadata else None
        logger.debug(
            "[SendFileToolkit] 初始化 request_id=%s session_id=%s channel_id=%s has_metadata=%s",
            request_id,
            session_id,
            channel_id,
            bool(self._request_metadata),
        )

    def update_runtime_context(
        self,
        *,
        request_id: str,
        session_id: str,
        channel_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Update per-request runtime context without recreating the toolkit/tool.
        """
        self.request_id = request_id
        self.session_id = session_id
        self.channel_id = channel_id
        self._request_metadata = dict(metadata) if metadata else None
        logger.debug(
            "[SendFileToolkit] update_runtime_context request_id=%s session_id=%s channel_id=%s has_metadata=%s",
            request_id,
            session_id,
            channel_id,
            bool(self._request_metadata),
        )

    def _resolve_route(self) -> SendFileRoute:
        """执行时解析路由信息。

        优先从请求级 ``send_file_request_context`` ContextVar 取（按 async 上下文
        隔离，并发安全），缺失时回退到实例字段。

        不再读取 ``_CRON_TOOL_CHANNEL_ID``：该 ContextVar 默认值是 ``web``，
        请求结束后 reset 仍会返回默认 web，导致过期 request 的 chat.file 被推到
        错误 channel（对齐 test/jiuwenclaw 的隔离语义）。
        """
        ctx = get_send_file_request_context() or {}
        request_id = ctx.get("request_id") or self.request_id
        session_id = ctx.get("session_id") or self.session_id
        channel_id = ctx.get("channel_id") or self.channel_id
        # ctx 已绑定时以其为权威：缺失即视为本请求无 metadata，避免回退到被并发
        # 请求覆盖的脏实例字段；仅在无 ContextVar 时回退实例 metadata。
        if ctx:
            metadata = ctx.get("metadata")
            if (
                ctx.get("session_id")
                and ctx.get("session_id") != self.session_id
            ):
                logger.info(
                    "[SendFileToolkit] route 由 ContextVar 修正 "
                    "instance_session=%s ctx_session=%s",
                    self.session_id,
                    ctx.get("session_id"),
                )
        else:
            metadata = self._request_metadata
        sessions_root = (
            str(ctx.get("sessions_root")).strip() if ctx.get("sessions_root") else None
        )
        if not sessions_root:
            # 原生交互模式下回合任务不继承请求任务的上下文：本工具执行时
            # ContextVar 可能已不可见（只留实例字段），而租户根只写在
            # ContextVar 里。此时回退读适配层写进运行时 session 的同一份
            # 路由镜像——否则 chat.file 会退回进程默认租户（agent_default），
            # 与真实租户分裂，history.get 读不到该记录、刷新后文件卡丢失。
            mirrored = self._mirror_route_from_session()
            if mirrored and mirrored.get("sessions_root"):
                sessions_root = str(mirrored["sessions_root"]).strip() or None
        return SendFileRoute(
            request_id=request_id,
            session_id=session_id,
            channel_id=channel_id,
            metadata=dict(metadata) if metadata else None,
            sessions_root=sessions_root,
        )

    @staticmethod
    def _mirror_route_from_session() -> dict[str, Any] | None:
        """Best-effort read of the request route mirrored into the runtime session."""
        try:
            from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
                get_subagent_parent_session,
            )

            return _send_file_route_from_session(get_subagent_parent_session())
        except Exception:  # noqa: BLE001 - route mirroring must never break delivery
            return None

    @staticmethod
    def _normalize_target_channels(target_channels: Any) -> list[str]:
        """Normalize target_channels into a list of non-empty strings.

        Accepts a single string, a JSON array string, or a native list.
        Returns [] when absent/empty.
        """
        if target_channels is None:
            return []
        if isinstance(target_channels, str):
            stripped = target_channels.strip()
            if not stripped:
                return []
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
                if isinstance(parsed, str):
                    return [parsed.strip()] if parsed.strip() else []
                return [stripped]
            except (TypeError, ValueError):
                return [stripped]
        if isinstance(target_channels, (list, tuple)):
            return [str(x).strip() for x in target_channels if str(x).strip()]
        return [str(target_channels).strip()]

    async def send_file(
        self,
        abs_file_path_list: Union[List[str], str],
        target_channels: Union[List[str], str, None] = None,
        force: bool = False,
        **_ignored: Any,
    ) -> str:
        """Send files to user.

        Args:
            abs_file_path_list: List of absolute file paths to send.
            target_channels: Optional explicit delivery targets. Each item is
                a channel id (e.g. "feishu", "web") or a team human-agent
                seat name (the member_name used in /join). When omitted the
                Gateway auto-routes the file to all channels joined to the
                session (team mode). When provided, the file is delivered
                only to the specified targets.
            force: Bypass the session-level duplicate guard for resending
                the same file identity/version. Set this only when the user
                explicitly says they did not receive the file or asks to
                resend the same file. It never bypasses same-content copy
                convergence.

        Returns:
            Success message or error description.
        """
        route = self._resolve_route()
        target_channel_list = SendFileToolkit._normalize_target_channels(target_channels)
        if target_channel_list:
            logger.info(
                "[SendFileToolkit] send_file target_channels=%s session_id=%s",
                target_channel_list, route.session_id,
            )
        if isinstance(abs_file_path_list, str):
            try:
                parsed = json.loads(abs_file_path_list)
                if isinstance(parsed, list):
                    abs_file_path_list = parsed
                elif isinstance(parsed, str):
                    abs_file_path_list = [parsed]
                else:
                    abs_file_path_list = [abs_file_path_list]
            except (TypeError, ValueError):
                abs_file_path_list = [abs_file_path_list]

        if not isinstance(abs_file_path_list, list):
            abs_file_path_list = [str(abs_file_path_list)]

        valid_files = []
        missing_files = []
        size_warnings: list[str] = []
        for fp in abs_file_path_list:
            fp = str(fp).strip()
            if not fp:
                continue
            if os.path.isfile(fp):
                valid_files.append(fp)
                hint = _xlsx_size_warning(fp)
                if hint:
                    size_warnings.append(hint)
                    logger.warning("[SendFileToolkit] 疑似空白工作簿: %s", fp)
            else:
                missing_files.append(fp)
                logger.warning("[SendFileToolkit] 文件不存在: %s", fp)

        if not valid_files:
            error = "发送文件失败：所有文件均不存在；请先确认路径。缺失文件: " + ", ".join(
                missing_files
            )
            _safe_emit_audit_evt(
                SUBMDL="file",
                PROC="send_file_to_user",
                MSG="发送文件失败：所有文件均不存在",
                EVT="send_file_failed",
                session_id=route.session_id,
                request_id=route.request_id,
            )
            return build_non_retryable_tool_result(error, "read_file")

        from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery
        sid = _session_ledger_key(route.session_id)
        receipt = await capture_delivery(valid_files, route.session_id)
        if force:
            skipped_files: list[str] = []
            logger.info(
                "[SendFileToolkit] force resend requested session_id=%s files=%d",
                route.session_id,
                len(valid_files),
            )
        else:
            valid_files, skipped_files = _partition_sent_files(
                route.session_id,
                valid_files,
                receipt,
                request_id=route.request_id,
                targets=tuple(target_channel_list),
            )
        for path in skipped_files:
            sent_table = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
            previous = next(
                (sent_table[k] for k in _file_keys(path) if k in sent_table), None
            )
            if previous is not None:
                warning = await _record_confirmed_delivery([path], route.session_id, previous)
                if warning:
                    size_warnings.append(warning)
        # 内容指纹收敛无条件执行（含 force=True）：force 只放行同身份/版本重发，
        # 不放行同内容异名副本。判定 + 预占在同一纯同步临界区内完成，不覆盖后续 await。
        valid_files, copy_skipped_files, reserved_fps = _collapse_same_content_paths(
            valid_files,
            receipt,
            session_id=route.session_id,
            request_id=route.request_id,
            force=force,
            sent_table=_SENT_FILE_PATHS_BY_SESSION.get(sid) or {},
            request_marks=_SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.get(sid) or {},
            reserve=True,
        )
        try:
            if not valid_files:
                logger.info(
                    "[SendFileToolkit] skip duplicate send session_id=%s skipped=%s copy_skipped=%s missing=%s",
                    route.session_id,
                    skipped_files,
                    copy_skipped_files,
                    missing_files,
                )
                msg_parts: list[str] = []
                skipped_links: list[str] = []
                if skipped_files:
                    skipped_links = _format_skipped_file_links(skipped_files, route.session_id)
                    msg_parts.append("文件已在本次会话发送过，跳过重复投递。可直接使用以下链接下载：")
                    msg_parts.extend(skipped_links)
                if copy_skipped_files:
                    # 该分支可能因缺失文件拼成 [ERROR]；统一用中性重试提示，
                    # 仅良性终态（all_skipped）才展示“无需重复调用”。
                    msg_parts.append(_COPY_SKIP_RETRY_NOTICE)
                if missing_files:
                    msg_parts.append("以下文件不存在，未发送：")
                    for mf in missing_files:
                        msg_parts.append(f"  - {mf}")
                if not msg_parts:
                    msg_parts.append("没有可发送的文件")
                result = "\n".join(msg_parts)
                # 统一失败标记：本轮没有任何文件被投递（且并非"全部为重复/副本跳过"
                # 的良性情况）时，消费端必须能识别为失败。
                all_skipped = bool(skipped_files or copy_skipped_files) and not missing_files
                if all_skipped:
                    # 终态语义：文件此前已在本次会话成功投递或已收敛为同内容副本，
                    # 重复调用不会带来新信息。返回结构化终态结果，让模型明确停止重试。
                    message_parts: list[str] = []
                    if skipped_files:
                        message_parts.append("文件已在本次会话发送过，跳过重复投递。")
                    if copy_skipped_files:
                        message_parts.append(_COPY_SKIP_NOTICE)
                    message = "\n".join(message_parts)
                    if size_warnings:
                        message += (
                            "\n"
                            + "\n".join(size_warnings)
                            + "\n如交付记账仍未完成，可再调用一次补记账；否则请直接输出最终总结。"
                        )
                    else:
                        message += "无需再次调用 send_file_to_user；请直接输出最终总结。"
                    return build_terminal_tool_result(message, links=skipped_links)
                result = "[ERROR]: " + result
                return _append_size_warnings(result, size_warnings)

            logger.info(
                "[SendFileToolkit] send_file 开始 session_id=%s 有效文件=%d 缺失=%d 跳过重复=%d 跳过同内容副本=%d",
                route.session_id,
                len(valid_files),
                len(missing_files),
                len(skipped_files),
                len(copy_skipped_files),
            )

            # 企业默认：OBS URL 经当前 chat SSE（不依赖 PushRegistry）。
            # 个人版不进此分支，保持本机 path + send_push / 显式 file_transfer。
            if self._should_use_obs_download():
                result = await self._send_file_via_obs(
                    valid_files,
                    missing_files,
                    skipped_files,
                    route,
                    target_channel_list,
                    receipt,
                )
                result = _append_copy_skip_notice(result, copy_skipped_files, valid_files)
                return _append_size_warnings(result, size_warnings)

            from jiuwenswarm.common.file_transfer_config import get_file_transfer_config

            if get_file_transfer_config().enabled:
                result = await self._send_file_distributed(
                    valid_files,
                    missing_files,
                    skipped_files,
                    route,
                    target_channel_list,
                    receipt,
                )
                result = _append_copy_skip_notice(result, copy_skipped_files, valid_files)
                return _append_size_warnings(result, size_warnings)

            try:
                from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

                server = AgentWebSocketServer.get_instance()

                files_payload = []
                try:
                    from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                        build_file_download_info,
                    )

                    for file_path in valid_files:
                        base_name = os.path.basename(file_path)
                        download_info = build_file_download_info(
                            file_path, base_name, route.session_id
                        )
                        files_payload.append({
                            "path": file_path,
                            "name": base_name,
                            "size": download_info["size"],
                            "mime_type": download_info["mime_type"],
                            "download_url": download_info["download_url"],
                            "download_token": download_info["download_token"],
                            "expires_at": download_info.get("expires_at"),
                        })
                except Exception as download_err:
                    logger.warning(
                        "[SendFileToolkit] 生成下载信息失败，回退到基础模式: %s",
                        download_err,
                    )
                    files_payload = []
                    for file_path in valid_files:
                        files_payload.append(
                            {
                                "path": file_path,
                                "name": os.path.basename(file_path),
                            }
                        )

                import time
                from jiuwenswarm.server.runtime.session.session_history import (
                    append_history_record,
                )

                msg = {
                    "request_id": route.request_id,
                    "channel_id": route.channel_id,
                    "session_id": route.session_id,
                    "payload": {
                        "event_type": "chat.file",
                        "files": files_payload,
                    },
                    "is_complete": False,
                }
                # 合并 metadata：原始 request metadata + 文件投递目标提示。
                # send_file_targets 由 Gateway 的 dispatch 层解析为 fan_out_targets，
                # 使文件可跨 channel 投递到 team 会话已接入的 channel（如飞书）。
                merged_meta: dict[str, Any] = {}
                if route.metadata:
                    merged_meta.update(route.metadata)
                if target_channel_list:
                    merged_meta["send_file_targets"] = list(target_channel_list)
                if merged_meta:
                    msg["metadata"] = merged_meta

                delivered = await server.send_push(msg)
                # send_push 在无订阅者时只打 warning 并返回 0；不得再伪装成「成功发送」。
                if not isinstance(delivered, int) or delivered <= 0:
                    logger.warning(
                        "[SendFileToolkit] send_push 未送达 session_id=%s request_id=%s delivered=%s",
                        route.session_id,
                        route.request_id,
                        delivered,
                    )
                    return _append_copy_skip_notice(
                        "[ERROR]: 发送文件失败：推送通道无活跃订阅者或投递失败"
                        f"（delivered={delivered!r}）。请检查 Gateway/Relay WebSocket 连接后重试。",
                        copy_skipped_files,
                        valid_files,
                    )

                # 文件已通过 send_push 送达：去重标记必须先于历史记录写入，
                # 历史 DB/IO 失败不得伪装成「提交文件失败」导致 agent 重试重复投递。
                _mark_files_sent(
                    route.session_id,
                    valid_files,
                    receipt,
                    request_id=route.request_id,
                    targets=tuple(target_channel_list),
                )
                warning = await _record_confirmed_delivery(valid_files, route.session_id, receipt)
                if warning:
                    size_warnings.append(warning)
                try:
                    append_history_record(
                        session_id=route.session_id,
                        request_id=route.request_id,
                        channel_id=route.channel_id,
                        role="assistant",
                        event_type="chat.file",
                        content="",
                        timestamp=time.time(),
                        extra={"files": files_payload},
                        # 必须显式带租户根：缺省会按 get_agent_sessions_dir() 的进程默认
                        # 租户落盘，把 chat.file 写进 agent_default，而该会话其余事件在
                        # agent_office。history.get 按真实会话目录查询，读不到这条记录，
                        # 刷新（F5）后文件卡无法恢复。
                        sessions_root=route.sessions_root,
                    )
                except Exception:
                    logger.warning(
                        "[SendFileToolkit] append_history_record 失败 session_id=%s",
                        route.session_id,
                        exc_info=True,
                    )
                result_parts = [f"成功发送 {len(valid_files)} 个文件"]
                if skipped_files:
                    result_parts.append("以下文件已在本次会话发送过，已跳过：")
                    for sf in skipped_files:
                        result_parts.append(f"  - {sf}")
                if missing_files:
                    result_parts.append("以下文件不存在，未发送：")
                    for mf in missing_files:
                        result_parts.append(f"  - {mf}")
                result_parts.extend(size_warnings)
                return _append_copy_skip_notice(
                    "\n".join(result_parts), copy_skipped_files, valid_files
                )
            except AbortError:
                raise
            except Exception as e:
                logger.exception(
                    "[SendFileToolkit] send_file 失败 session_id=%s error=%s",
                    route.session_id,
                    str(e),
                )
                return _append_copy_skip_notice(
                    f"[ERROR]: 提交文件失败: {str(e)}", copy_skipped_files, valid_files
                )
        finally:
            _release_inflight_fingerprints(route.session_id, reserved_fps, route.request_id)

    @staticmethod
    def _escape_file_download_via_push() -> bool:
        raw = os.getenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", "").strip().lower()
        return raw in {"1", "true", "yes", "on"}

    @classmethod
    def _should_use_obs_download(cls) -> bool:
        """Enterprise default: MinIO URL on current chat SSE (not file.download.*)."""
        return bool(is_enterprise()) and not cls._escape_file_download_via_push()

    async def _send_file_via_obs(
        self,
        valid_files: List[str],
        missing_files: List[str],
        skipped_files: List[str],
        route: SendFileRoute,
        target_channel_list: List[str],
        receipt,
    ) -> str:
        """Enterprise: put files to MinIO and emit chat.file(url) on request SSE."""
        from openjiuwen.core.session.stream import OutputSchema

        from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
            get_subagent_parent_session,
        )
        from jiuwenswarm.channels.web.minio_upload import (
            load_minio_upload_config,
            upload_local_file_to_minio,
        )

        session = get_subagent_parent_session()
        if session is None or not hasattr(session, "write_stream"):
            _safe_emit_audit_evt(
                SUBMDL="file",
                PROC="send_file_to_user",
                MSG="no_write_stream",
                EVT="send_file_failed",
                session_id=route.session_id,
                request_id=route.request_id,
            )
            return (
                "[ERROR]: 发送文件失败：当前请求无可用的流式通道，无法投递企业下载链接。"
                "请确认工具在对话流内执行（session.write_stream）。"
            )

        try:
            minio_cfg = load_minio_upload_config()
        except Exception as exc:
            logger.warning("[SendFileToolkit] OBS 配置不可用: %s", exc)
            _safe_emit_audit_evt(
                SUBMDL="file",
                PROC="send_file_to_user",
                MSG=str(exc)[:512],
                EVT="send_file_failed",
                session_id=route.session_id,
                request_id=route.request_id,
            )
            return f"[ERROR]: 发送文件失败：对象存储未配置或不可用（{exc}）"

        files_payload: list[dict[str, Any]] = []
        failed_files: list[dict[str, str]] = []
        sent_ok: list[str] = []

        for file_path in valid_files:
            try:
                uploaded = upload_local_file_to_minio(
                    minio_cfg,
                    file_path,
                    filename=os.path.basename(file_path),
                    object_prefix="downloads",
                )
                files_payload.append(
                    {
                        "url": str(uploaded["url"]),
                        "name": str(uploaded["name"]),
                        "size": int(uploaded["size"]),
                    }
                )
                sent_ok.append(file_path)
                logger.info(
                    "[SendFileToolkit] OBS 上传成功 file=%s url=%s",
                    file_path,
                    uploaded.get("url"),
                )
            except Exception as exc:
                failed_files.append({"file": file_path, "error": str(exc)})
                logger.exception(
                    "[SendFileToolkit] OBS 上传失败 file=%s",
                    file_path,
                )

        if not files_payload:
            parts = ["[ERROR]: 发送文件失败：全部文件上传对象存储失败"]
            for ff in failed_files:
                parts.append(f"  - {ff['file']}: {ff['error']}")
            _safe_emit_audit_evt(
                SUBMDL="file",
                PROC="send_file_to_user",
                MSG=parts[0],
                EVT="send_file_failed",
                session_id=route.session_id,
                request_id=route.request_id,
            )
            return "\n".join(parts)

        stream_payload: dict[str, Any] = {
            "event_type": "chat.file",
            "files": files_payload,
        }
        # Gateway materialize 识别 outbound url；target 提示与 push 路径对齐
        if target_channel_list:
            stream_payload["send_file_targets"] = list(target_channel_list)

        try:
            await session.write_stream(
                OutputSchema(
                    type="chat.file",
                    index=0,
                    payload=stream_payload,
                )
            )
        except Exception as exc:
            logger.exception(
                "[SendFileToolkit] write_stream chat.file 失败 session_id=%s",
                route.session_id,
            )
            _safe_emit_audit_evt(
                SUBMDL="file",
                PROC="send_file_to_user",
                MSG=str(exc)[:512],
                EVT="send_file_failed",
                session_id=route.session_id,
                request_id=route.request_id,
            )
            return f"[ERROR]: 发送文件失败：写入对话流失败（{exc}）"

        _mark_files_sent(
            route.session_id,
            sent_ok,
            receipt,
            request_id=route.request_id,
            targets=tuple(target_channel_list),
        )
        warning = await _record_confirmed_delivery(sent_ok, route.session_id, receipt)
        _safe_emit_audit_ua(
            SUBMDL="file",
            PROC="send_file_to_user",
            session_id=route.session_id,
            request_id=route.request_id,
            file_count=len(files_payload),
        )
        result_parts = [
            f"已上传 {len(files_payload)} 个文件到对象存储，下载由 Gateway 代理对象存储"
        ]
        if warning:
            result_parts.append(warning)
        if failed_files:
            result_parts.append(f"上传失败 {len(failed_files)} 个文件：")
            for ff in failed_files:
                result_parts.append(f"  - {ff['file']}: {ff['error']}")
        if skipped_files:
            result_parts.append("以下文件已在本次会话发送过，已跳过：")
            for sf in skipped_files:
                result_parts.append(f"  - {sf}")
        if missing_files:
            result_parts.append("以下文件不存在，未发送：")
            for mf in missing_files:
                result_parts.append(f"  - {mf}")
        return "\n".join(result_parts)

    async def _send_file_distributed(
        self,
        valid_files: List[str],
        missing_files: List[str],
        skipped_files: List[str],
        route: SendFileRoute,
        target_channel_list: List[str],
        receipt,
    ) -> str:
        """分布式模式：分片推送到 Gateway，由 Gateway 拼包后发 chat.file。"""
        from jiuwenswarm.server.file_transfer_manager import get_file_transfer_manager

        ft_manager = get_file_transfer_manager()
        success_count = 0
        failed_files: list[dict[str, str]] = []
        sent_ok: list[str] = []

        for file_path in valid_files:
            try:
                async def send_callback(
                    event_type: str,
                    params: dict,
                    *,
                    _route: SendFileRoute = route,
                    _targets: List[str] = target_channel_list,
                ) -> None:
                    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

                    server = AgentWebSocketServer.get_instance()
                    msg: dict[str, Any] = {
                        "request_id": _route.request_id,
                        "channel_id": _route.channel_id,
                        "session_id": _route.session_id,
                        "payload": {
                            "event_type": event_type,
                            **params,
                        },
                        "is_complete": False,
                    }
                    merged_meta: dict[str, Any] = {}
                    if _route.metadata:
                        merged_meta.update(_route.metadata)
                    if _targets:
                        merged_meta["send_file_targets"] = list(_targets)
                    if merged_meta:
                        msg["metadata"] = merged_meta
                    delivered = await server.send_push(msg)
                    if not isinstance(delivered, int) or delivered <= 0:
                        raise RuntimeError(
                            "推送通道无活跃订阅者或投递失败"
                            f"（delivered={delivered!r}）。"
                            "企业环境请走 OBS 下载主路径；逃生阀需有 Gateway PushRegistry 订户。"
                        )

                result = await ft_manager.send_file(
                    file_path=file_path,
                    send_callback=send_callback,
                    session_id=route.session_id,
                    channel_id=route.channel_id,
                    request_id=route.request_id,
                )
                if result.get("success"):
                    success_count += 1
                    sent_ok.append(file_path)
                    logger.info(
                        "[SendFileToolkit] 分布式发送成功 file=%s transfer_id=%s",
                        file_path,
                        result.get("transfer_id"),
                    )
                else:
                    failed_files.append(
                        {
                            "file": file_path,
                            "error": str(result.get("error", "unknown error")),
                        }
                    )
                    logger.warning(
                        "[SendFileToolkit] 分布式发送失败 file=%s error=%s",
                        file_path,
                        result.get("error"),
                    )
            except Exception as e:
                failed_files.append({"file": file_path, "error": str(e)})
                logger.exception(
                    "[SendFileToolkit] 分布式发送异常 file=%s",
                    file_path,
                )

        warning = ''
        if sent_ok:
            _mark_files_sent(
                route.session_id,
                sent_ok,
                receipt,
                request_id=route.request_id,
                targets=tuple(target_channel_list),
            )
            warning = await _record_confirmed_delivery(sent_ok, route.session_id, receipt)

        result_parts: list[str] = []
        if success_count > 0:
            result_parts.append(f"成功发送 {success_count} 个文件")
        if warning:
            result_parts.append(warning)
        if failed_files:
            result_parts.append(f"发送失败 {len(failed_files)} 个文件：")
            for ff in failed_files:
                result_parts.append(f"  - {ff['file']}: {ff['error']}")
        if skipped_files:
            result_parts.append("以下文件已在本次会话发送过，已跳过：")
            for sf in skipped_files:
                result_parts.append(f"  - {sf}")
        if missing_files:
            result_parts.append("以下文件不存在，未发送：")
            for mf in missing_files:
                result_parts.append(f"  - {mf}")
        if not result_parts:
            return "发送完成"
        joined = "\n".join(result_parts)
        # 部分成功语义（T1 v3.0 非目标 N6）：有文件已投递时整体按成功处理、
        # 失败明细保留在文本中；仅当零投递且存在失败才整体标失败（与
        # multi_session_toolkits 的策略一致——部分成功的重试会造成重复投递）。
        if success_count == 0 and failed_files:
            joined = "[ERROR]: " + joined
        return joined

    def get_tools(self, *, tool_id: str | None = None) -> List[Tool]:
        """Return tools for registration in Runner.

        Args:
            tool_id: Optional stable id for the tool card before owner qualification.
        """
        def make_tool(
            name: str,
            description: str,
            input_params: dict,
            func,
        ) -> Tool:
            card_kwargs: dict[str, Any] = {
                "name": name,
                "description": description,
                "input_params": input_params,
            }
            if tool_id:
                card_kwargs["id"] = tool_id
            card = ToolCard(**card_kwargs)
            return LocalFunction(card=card, func=func)

        return [
            make_tool(
                name="send_file_to_user",
                description=(
                    "【文件发送工具】当需要将生成的文件、导出的数据、创建的文档等发送给用户时使用此工具。"
                    "使用场景包括：用户请求导出/下载文件、任务完成后需要交付文件、生成报告/文档后发送给用户。"
                    "参数格式：abs_file_path_list 接受路径数组，路径必须是绝对路径。"
                    "示例：['/tmp/file1.csv', '/tmp/file2.xlsx']。"
                    "target_channels 可选：指定文件投递目标，每项可以是 channel id（如 'web'）"
                    "或 team 人类席位名（如 'human-player-1'）。"
                    "省略时默认投给最近发起请求的人类成员（按 session 记录的发起者）；web 发起或无人类成员时投 web。"
                    "多 app 场景定向到指定 feishu 用户时，传入该用户的 member_name（不会误投其它 app）；"
                    "跨端投递（如把文件发给飞书用户、或发给 web）时传入对应 member_name 或 'web'。"
                    "不要发送同内容的改名副本（同一内容只发送一份）。"
                    "force 可选：用户明确要求重发同一文件（如表示没有收到文件、要求重新发送）时传 true；"
                    "普通首次发送或只是重复提交相同任务指令时不要传；禁止用 force 发送同内容副本。"
                    "【文件命名与「AI生成」合规标记】用户指定文件名时，交付文件名必须与其要求逐字一致，"
                    "禁止自行追加「-AI生成」等任何后缀或额外标记；用户说「文件名不要带 AI生成 后缀 / 命名保持完全一致」"
                    "时仅指文件命名本身，按用户要求（重）命名后重新交付即可。"
                    "系统会自动为交付文件注入「AI生成」合规标记（内容水印/元数据，自动添加、自动恢复、无法去除）："
                    "禁止据此推断用户要求清除内容水印，禁止改写文档内容、文档属性或文件属性以尝试清除"
                    "（反复改写 .docx 还可能丢失图片、损坏文件）；用户明确要求去除内容中的 AI生成 水印时，"
                    "如实告知其为系统合规要求、无法去除，不要反复尝试。"
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "abs_file_path_list": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "要发送的文件绝对路径。\n"
                                "必须是数组格式，例如 ['/path/file1.csv', '/path/file2.xlsx']。\n"
                                "建议使用 get_effective_request_output_dir() 获取的 output_dir 作为文件保存位置。\n"
                                "支持任意文件类型（pdf、xlsx、docx、png、zip等）。"
                            ),
                        },
                        "target_channels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "可选：文件投递目标列表。每项可为 channel id（如 'web'）"
                                "或 team 人类席位名（如 'human-player-1'）。"
                                "省略时默认投给最近发起请求的人类成员；web 发起或无人类成员时投 web。"
                                "定向到指定 feishu 用户传其 member_name；跨端投递传对应 member_name 或 'web'。"
                            ),
                        },
                        "force": {
                            "type": "boolean",
                            "description": (
                                "可选：用户明确要求重发同一文件（如表示没有收到文件、要求重新发送）时设为 true，"
                                "跳过本会话对同一文件身份/版本的重复发送保护。"
                                "普通首次发送或只是重复提交相同任务指令不要设置；"
                                "force 不能用于发送同内容异名副本。"
                            ),
                        },
                    },
                    "required": ["abs_file_path_list"],
                },
                func=self.send_file,
            ),
        ]


# ---------------------------------------------------------------------------
# 系统直发（S3 终态宣告条款 D / 改造点 J9）
# 「文件已生成」不等于「文件已交付」：回合收尾时由系统补发模型漏发的交付型产物。
# 复用上方 send_file 的投递通道与按文件版本的会话去重，不另写帧。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DirectDelivery:
    """一次系统直发的结果：实际投递的路径与 send_file 的结果文本（诊断用）。"""

    sent: list[str]
    detail: str


def _registry_session_id(session: Any = None) -> str:
    """会话去重表的键：请求级上下文 → 会话态路由镜像 → "default"。

    原生交互模式下回合任务读不到请求级 ContextVar，必须回读镜像，否则一律
    落到 "default"（去重表恒空），已推送的文件仍会留在交付候选集里。
    """
    context = get_send_file_request_context()
    if context is not None:
        session_id = str(context.get("session_id") or "").strip()
        if session_id:
            return session_id
    route = _send_file_route_from_session(session)
    if route is not None:
        session_id = str(route.get("session_id") or "").strip()
        if session_id:
            return session_id
    return "default"


async def resolve_delivery_candidates(paths: list[str], *, session: Any = None) -> list[str]:
    """交付候选集 = 本回合产物登记 − 推送回执（身份键组 + 版本三元组 + 内容指纹）。

    同一请求内同一物理文件至多投递一次：首推后被系统改写（marker/水印，无论
    原地写还是替换式写）不构成"改版"，同请求闸直接排除——模型显式发送与回合
    收尾直发同处一个请求生命周期，不设该闸会把系统改写误判成内容重生成而重复
    投递。跨请求按版本三元组（size/mtime_ns/sha256）比对：同版本不进候选集，
    版本变化仍是候选——改版后可以重发（真实内容重生成场景）。同内容异名副本
    复用 ``_collapse_same_content_paths`` 收敛：排除当前请求已投递或 inflight
    的同内容候选，候选内部同内容异名只保留首份；只读过滤，不写 inflight/内容表。
    文件已不存在的登记项跳过。当前请求 id 与 :func:`_current_send_request_id`
    同源（ContextVar → 会话态路由镜像），原生交互模式下回合任务读不到
    ContextVar 时闸不失效。
    """
    from jiuwenswarm.server.runtime.skill_turbo.execution_contract import (
        capture_delivery,
    )

    unique = list(dict.fromkeys(paths))
    receipt = await capture_delivery(unique, _registry_session_id(session))
    current = _records_by_resolved_path(receipt)
    sid = _session_ledger_key(receipt.session_id)
    sent = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
    request_marks = _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.get(sid) or {}
    key_origins = _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.get(sid) or {}
    current_request = _current_send_request_id(session)
    candidates: list[str] = []
    for path in unique:
        record = current.get(str(Path(path).resolve()))
        if record is None:
            continue
        keys = _file_keys(path)
        registered = next((k for k in keys if k in sent), None)
        if registered is not None:
            if _same_request_gate_hit(request_marks, key_origins, keys, current_request):
                continue
            previous = sent.get(registered)
            previous_item = _find_record_by_identity(
                getattr(previous, "files", None), keys
            ) if previous is not None else None
            if previous_item is not None and _version_tuple(previous_item) == _version_tuple(record):
                continue
        candidates.append(path)
    # 复用 send_file 的同一内容指纹 helper：收尾候选排除当前请求已投递/正在发送的
    # 同内容副本，并收敛候选内部同内容异名文件；只读过滤，不写 inflight/内容表。
    candidates, _, _ = _collapse_same_content_paths(
        candidates,
        receipt,
        session_id=receipt.session_id,
        request_id=current_request,
        force=False,
        sent_table=sent,
        request_marks=request_marks,
        reserve=False,
    )
    return candidates


async def find_moved_deliveries(*, session: Any = None) -> list[str]:
    """已投递后被改名 / 移动的文件的当前路径（S_30 不变量 7），供回合收尾补发。

    没有投递过文件时不碰磁盘。查找失败或超时返回空列表，由之后的回合收尾再查。
    仍在原路径的文件顺带记下当前版本，供之后的回合识别改名。
    """
    session_id = _registry_session_id(session)
    sent = [
        (key, receipt)
        for key, receipt in (_SENT_FILE_PATHS_BY_SESSION.get(session_id) or {}).items()
        if key.startswith("rp:")
    ]
    if not sent:
        return []
    last_versions = _SENT_FILE_LAST_VERSIONS_BY_SESSION.setdefault(session_id, {})
    # 会话态路由优先：执行回合的任务可跨请求存活，其 ContextVar 可能停留在创建它的旧请求。
    route = _send_file_route_from_session(session) or get_send_file_request_context() or {}
    workspace_dir = str((route.get("metadata") or {}).get("project_dir") or "")

    def _lookup() -> list[str]:
        records = []
        for key, receipt in sent:
            record = last_versions.get(key) or _find_record_by_identity(
                getattr(receipt, "files", None), (key,)
            )
            if record is not None:
                last_versions[key] = refresh_record(record)
                records.append(last_versions[key])
        return find_moved_files(records, workspace_dir)

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_lookup), timeout=_MOVED_FILE_LOOKUP_TIMEOUT_S
        )
    except TimeoutError:
        logger.warning("[SendFileToolkit] look up moved files timed out")
    except Exception as exc:  # noqa: BLE001 - 只失去改名补发，不影响回合收尾
        logger.warning("[SendFileToolkit] look up moved files failed: %s", exc)
    return []


def _send_file_route_from_session(session: Any) -> dict[str, Any] | None:
    """回合内读不到请求级 ContextVar 时，回读适配层写进会话态的路由镜像。"""
    getter = getattr(session, "get_state", None)
    if not callable(getter):
        return None
    try:
        route = getter(_SEND_FILE_ROUTE_SESSION_KEY)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SendFileToolkit] read request route from session failed: %s", exc)
        return None
    return route if isinstance(route, dict) and route else None


async def send_files_directly(paths: list[str], *, session: Any = None) -> DirectDelivery:
    """系统直发 chat.file。

    路由取自请求级 ``send_file_request_context``：上下文未绑定时拒绝直发，否则
    文件会被推到错误的会话——调用方须在请求级发送上下文仍绑定时调用（回合
    收尾钩子在请求生命周期内执行，适配层在流结束后的 finally 才重置）。
    回合任务不继承请求任务上下文时，用适配层写进 ``session`` 的路由镜像在
    本次直发期间临时绑定；同时把 ``session`` 绑成流式通道，企业版 OBS 下载
    分支（``_send_file_via_obs``）在收尾钩子里才拿得到 ``write_stream``。
    """
    parent_token = None
    if session is not None:
        from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
            reset_subagent_parent_session,
            set_subagent_parent_session,
        )

        parent_token = set_subagent_parent_session(session)
    try:
        if get_send_file_request_context() is None:
            route = _send_file_route_from_session(session)
            if route is None:
                return DirectDelivery(sent=[], detail="请求级发送上下文未绑定，跳过系统直发")
            token = _send_file_request_context.set(dict(route))
            try:
                return await _deliver_directly(paths)
            finally:
                _send_file_request_context.reset(token)
        return await _deliver_directly(paths)
    finally:
        if parent_token is not None:
            reset_subagent_parent_session(parent_token)


async def _deliver_directly(paths: list[str]) -> DirectDelivery:
    sid = _registry_session_id()
    before = dict(_SENT_FILE_PATHS_BY_SESSION.get(sid) or {})
    detail = await SendFileToolkit("", "", "").send_file(list(paths))
    after = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
    sent: list[str] = []
    for path in paths:
        # 去重表在投递成功后、历史记录写入前登记；登记对象更换即本次新投递，
        # 同版本被去重跳过的路径登记不变。多键登记下任一键对象更换即视为新投递。
        for key in _file_keys(path):
            current = after.get(key)
            if current is not None and current is not before.get(key):
                sent.append(path)
                break
    return DirectDelivery(sent=sent, detail=detail)
