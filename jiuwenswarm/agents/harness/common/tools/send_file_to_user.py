# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Send File Toolkit

提供发送文件到用户的工具。支持发送一个或多个文件。

使用方式：
1. 创建 SendFileToolkit 实例
2. 调用 get_tools() 获取工具列表
3. 工具会自动注册到 Runner 中
"""

from __future__ import annotations

import json
import os
import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, List, Optional, Union

from openjiuwen.core.foundation.tool import LocalFunction, Tool, ToolCard
from openjiuwen.core.runner.callback import AbortError

from jiuwenswarm.agents.harness.common.tools.attachment_receipts import attachment_receipts
from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    build_non_retryable_tool_result,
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
# 请求级路由在会话态里的镜像键（见 set_send_file_request_context）。
_SEND_FILE_ROUTE_SESSION_KEY = "send_file_request_route"
_conversation_delivery: ContextVar[bool] = ContextVar("conversation_delivery", default=False)


def set_send_file_request_context(
    *,
    request_id: str | None = None,
    session_id: str | None = None,
    channel_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    session: Any = None,
) -> Token:
    """Bind send_file routing context for the current async request.

    返回 Token 供调用方在请求结束时 ``reset_send_file_request_context`` 恢复。
    仅记录非空字段；调用方应在请求入口设置、finally 中重置。

    ``session`` 是回合实际读取的运行时 session：原生交互模式下回合任务不继承
    请求任务的上下文，回合收尾钩子里的系统直发读不到这里绑定的 ContextVar，
    路由同时写进会话态供 :func:`send_files_directly` 回读。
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


def reset_send_file_request_context(token: Token) -> None:
    """Restore the previous send_file routing context binding."""
    _send_file_request_context.reset(token)


def _normalize_sent_file_path(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").lower()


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
) -> tuple[list[str], list[str]]:
    """Split *paths* into (new_to_send, already_sent). Does not mutate the registry."""
    sid = (session_id or "").strip() or "default"
    sent = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
    new_paths: list[str] = []
    skipped: list[str] = []
    records = {item["path"]: item for item in receipt.files} if _conversation_delivery.get() else {}
    for path in paths:
        key = _normalize_sent_file_path(path)
        previous = sent.get(key)
        same_version = receipt is None or previous is None or (
            previous.source == receipt.source and previous.task_id == receipt.task_id
            and next((item for item in previous.files if _normalize_sent_file_path(item['path']) == key), None)
            == next((item for item in receipt.files if _normalize_sent_file_path(item['path']) == key), None)
        )
        if _conversation_delivery.get():
            # An older turn or a different recipient must not suppress a requested attachment.
            record = records.get(str(Path(path).resolve()))
            skip = _confirmed_in_conversation(previous, receipt, record)
        else:
            skip = key in sent and same_version
        if skip:
            skipped.append(path)
        else:
            new_paths.append(path)
    return new_paths, skipped


def _confirmed_in_conversation(previous: Any, current: Any, record: dict | None) -> bool:
    return bool(
        previous is not None and record is not None
        and current.request_id and previous.request_id == current.request_id
        and previous.channel_id == current.channel_id
        and (not previous.target_channels or current.channel_id in previous.target_channels)
        and record in previous.files
    )


def _record_conversation_attempt(receipt, paths: list[str]):
    if receipt.channel_id not in ("officeclaw", "web") or (
        receipt.target_channels and receipt.channel_id not in receipt.target_channels
    ):
        return None
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import active_attachment_writes

    writes = active_attachment_writes(receipt.session_id)
    if writes is not None and writes.request_id == receipt.request_id:
        keys = {_normalize_sent_file_path(path) for path in paths}
        for record in receipt.files:
            path = record["path"]
            if _normalize_sent_file_path(path) in keys and writes.matches(Path(path).name):
                writes.attempted[path] = record
        if any(writes.matches(Path(path).name) for path in paths):
            return writes
    return None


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


def _mark_files_sent(session_id: str, paths: list[str], receipt=None) -> None:
    sid = (session_id or "").strip() or "default"
    sent = _SENT_FILE_PATHS_BY_SESSION.setdefault(sid, {})
    for path in paths:
        sent[_normalize_sent_file_path(path)] = receipt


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


@dataclass
class SendFileRoute:
    """Per-request routing context for send_file (resolved from contextvars)."""

    request_id: str
    session_id: str
    channel_id: str
    metadata: dict[str, Any] | None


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
        return SendFileRoute(
            request_id=request_id,
            session_id=session_id,
            channel_id=channel_id,
            metadata=dict(metadata) if metadata else None,
        )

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
            force: Bypass the session-level duplicate guard. Set this only
                when the user explicitly says they did not receive the file
                and asks to resend it.

        Returns:
            Success message or error description.
        """
        route = self._resolve_route()
        target_channel_list = SendFileToolkit._normalize_target_channels(target_channels)
        if _conversation_delivery.get():
            target_channel_list = [route.channel_id]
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
        receipt = replace(
            await capture_delivery(valid_files, route.session_id),
            request_id=route.request_id,
            channel_id=route.channel_id,
            target_channels=tuple(target_channel_list or self._normalize_target_channels(
                (route.metadata or {}).get("send_file_targets")
            )),
        )
        receipts = attachment_receipts(route.session_id, route.request_id, route.channel_id)
        if _conversation_delivery.get() or receipts is not None:
            # capture_delivery 只为成功读取的真实路径生成版本记录，后续发送沿用该路径。
            records = {item["path"]: item for item in receipt.files}
            readable = []
            for path in valid_files:
                try:
                    canonical = str(Path(path).resolve(strict=True))
                except (OSError, RuntimeError):
                    missing_files.append(path)
                    continue
                if canonical in records:
                    readable.append(canonical)
                else:
                    missing_files.append(path)
            valid_files = list(dict.fromkeys(readable))
            if not valid_files:
                return "[ERROR]: 会话附件当前不可读取"
        if force:
            skipped_files: list[str] = []
            logger.info(
                "[SendFileToolkit] force resend requested session_id=%s files=%d",
                route.session_id,
                len(valid_files),
            )
        else:
            valid_files, skipped_files = _partition_sent_files(route.session_id, valid_files, receipt)
        for path in skipped_files:
            sid = (route.session_id or "").strip() or "default"
            previous = _SENT_FILE_PATHS_BY_SESSION[sid][_normalize_sent_file_path(path)]
            if previous is not None:
                warning = await _record_confirmed_delivery([path], route.session_id, previous)
                if warning:
                    size_warnings.append(warning)
        if not valid_files:
            logger.info(
                "[SendFileToolkit] skip duplicate send session_id=%s skipped=%s missing=%s",
                route.session_id,
                skipped_files,
                missing_files,
            )
            msg_parts: list[str] = []
            if skipped_files:
                msg_parts.append("文件已在本次会话发送过，跳过重复投递。可直接使用以下链接下载：")
                msg_parts.extend(_format_skipped_file_links(skipped_files, route.session_id))
            if missing_files:
                msg_parts.append("以下文件不存在，未发送：")
                for mf in missing_files:
                    msg_parts.append(f"  - {mf}")
            if not msg_parts:
                msg_parts.append("没有可发送的文件")
            result = "\n".join(msg_parts)
            # 统一失败标记：本轮没有任何文件被投递（且并非"全部为重复跳过"
            # 的良性情况）时，消费端必须能识别为失败。
            all_skipped = bool(skipped_files) and not missing_files
            if not all_skipped:
                result = "[ERROR]: " + result
            return _append_size_warnings(result, size_warnings)

        logger.info(
            "[SendFileToolkit] send_file 开始 session_id=%s 有效文件=%d 缺失=%d 跳过重复=%d",
            route.session_id,
            len(valid_files),
            len(missing_files),
            len(skipped_files),
        )
        writes = _record_conversation_attempt(receipt, valid_files)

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
                files_payload = [
                    {
                        "path": file_path,
                        "name": os.path.basename(file_path),
                    }
                    for file_path in valid_files
                ]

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

            if writes is not None and receipts is not None:
                versions = [records[path] for path in valid_files]
                accepted, unknown = await receipts.push(server.send_push, msg, versions, force=force)
                unconfirmed = set(valid_files) - set(accepted)
                if unconfirmed:
                    writes.unknown.update(unconfirmed if unknown else ())
                    size_warnings.append("未确认附件：" + "、".join(map(os.path.basename, unconfirmed)))
                if not accepted:
                    return "[ERROR]: " + size_warnings[-1]
                valid_files = accepted
                files_payload = [item for item in files_payload if item["path"] in accepted]
                delivered = len(accepted)
            else:
                delivered = await server.send_push(msg)
            # send_push 在无订阅者时只打 warning 并返回 0；不得再伪装成「成功发送」。
            if not isinstance(delivered, int) or delivered <= 0:
                logger.warning(
                    "[SendFileToolkit] send_push 未送达 session_id=%s request_id=%s delivered=%s",
                    route.session_id,
                    route.request_id,
                    delivered,
                )
                return (
                    "[ERROR]: 发送文件失败：推送通道无活跃订阅者或投递失败"
                    f"（delivered={delivered!r}）。请检查 Gateway/Relay WebSocket 连接后重试。"
                )

            # 文件已通过 send_push 送达：去重标记必须先于历史记录写入，
            # 历史 DB/IO 失败不得伪装成「提交文件失败」导致 agent 重试重复投递。
            _mark_files_sent(route.session_id, valid_files, receipt)
            if writes is not None and receipts is not None:
                # An explicit tool call may deliver an existing named file without
                # a new write. Recheck its version at closeout just like a new file.
                for path in valid_files:
                    writes.add(path)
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
            return "\n".join(result_parts)
        except AbortError:
            raise
        except Exception as e:
            logger.exception(
                "[SendFileToolkit] send_file 失败 session_id=%s error=%s",
                route.session_id,
                str(e),
            )
            return f"[ERROR]: 提交文件失败: {str(e)}"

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

        _mark_files_sent(route.session_id, sent_ok, receipt)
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
            _mark_files_sent(route.session_id, sent_ok, receipt)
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
                    "force 可选：用户明确说没有收到文件、要求重新发送时传 true；普通首次发送不要传。"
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
                                "可选：用户明确表示没有收到文件并要求重新发送时设为 true，"
                                "跳过本会话的重复发送保护。普通首次发送不要设置。"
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
    """本次推送路径、诊断文本，以及本轮会话此前已确认的路径。"""

    sent: list[str]
    detail: str
    confirmed: list[str] = field(default_factory=list)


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
    """交付候选集 = 本回合产物登记 − 推送回执（按路径 + 文件版本比对）。

    同一文件版本已推送的不进候选集；推送后被重新生成（版本变化）的仍是候选——
    同一文件版本至多推送一次，改版后可以重发。文件已不存在的登记项跳过。
    ``session`` 与 :func:`send_files_directly` 同源：请求级上下文读不到时用
    会话态路由镜像解析真实会话 id。
    """
    from jiuwenswarm.server.runtime.skill_turbo.execution_contract import (
        capture_delivery,
    )

    unique = list(dict.fromkeys(paths))
    receipt = await capture_delivery(unique, _registry_session_id(session))
    current = {record["path"]: record for record in receipt.files}
    sent = _SENT_FILE_PATHS_BY_SESSION.get(receipt.session_id) or {}
    candidates: list[str] = []
    for path in unique:
        record = current.get(str(Path(path).resolve()))
        if record is None:
            continue
        previous = sent.get(_normalize_sent_file_path(path))
        if previous is not None and any(item == record for item in previous.files):
            continue
        candidates.append(path)
    return candidates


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


def _matches_conversation(route: dict, session: Any, expected_request_id: str | None) -> bool:
    if session is None or route.get("channel_id") not in ("officeclaw", "web"):
        return False
    request_id = route.get("request_id")
    if not request_id or (expected_request_id is not None and request_id != expected_request_id):
        return False
    return str(route.get("session_id")) == str(session.get_session_id())


async def send_files_directly(
    paths: list[str], *, session: Any = None, conversation_only: bool = False,
    expected_request_id: str | None = None,
    authorize: Callable[[list[str], str], Awaitable[bool]] | None = None,
    invoke: Callable[[list[str], str], Awaitable[str]] | None = None,
) -> DirectDelivery:
    """系统直发 chat.file。

    路由取自请求级 ``send_file_request_context``：上下文未绑定时拒绝直发，否则
    文件会被推到错误的会话——调用方须在请求级发送上下文仍绑定时调用（回合
    收尾钩子在请求生命周期内执行，适配层在流结束后的 finally 才重置）。
    回合任务不继承请求任务上下文时，用适配层写进 ``session`` 的路由镜像在
    本次直发期间临时绑定；同时把 ``session`` 绑成流式通道，企业版 OBS 下载
    分支（``_send_file_via_obs``）在收尾钩子里才拿得到 ``write_stream``。
    """
    route = get_send_file_request_context() or _send_file_route_from_session(session) or {}
    if invoke is not None and not conversation_only:
        return DirectDelivery(sent=[], detail="调用已注册的发送工具需要绑定当前会话")
    if conversation_only and not _matches_conversation(route, session, expected_request_id):
        return DirectDelivery(sent=[], detail="无法核实本轮会话的发送路由")
    delivery_token = _conversation_delivery.set(conversation_only)
    parent_token = None
    if session is not None:
        from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
            reset_subagent_parent_session,
            set_subagent_parent_session,
        )

        parent_token = set_subagent_parent_session(session)
    try:
        if not get_send_file_request_context():
            route = _send_file_route_from_session(session)
            if route is None:
                return DirectDelivery(sent=[], detail="请求级发送上下文未绑定，跳过系统直发")
            token = _send_file_request_context.set(dict(route))
            try:
                return await _deliver_directly(paths, authorize=authorize, invoke=invoke)
            finally:
                _send_file_request_context.reset(token)
        return await _deliver_directly(paths, authorize=authorize, invoke=invoke)
    finally:
        _conversation_delivery.reset(delivery_token)
        if parent_token is not None:
            reset_subagent_parent_session(parent_token)


async def _deliver_directly(
    paths: list[str], *, authorize: Callable[[list[str], str], Awaitable[bool]] | None = None,
    invoke: Callable[[list[str], str], Awaitable[str]] | None = None,
) -> DirectDelivery:
    sid = _registry_session_id()
    route = get_send_file_request_context() or {}
    if _conversation_delivery.get():
        from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import active_attachment_writes
        from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery

        receipt = replace(
            await capture_delivery(paths, sid),
            request_id=route["request_id"],
            channel_id=route["channel_id"],
        )
        receipts = attachment_receipts(sid, receipt.request_id, receipt.channel_id)
        confirmed = set()
        attempted = set()
        writes = active_attachment_writes(sid)
        sent_files = _SENT_FILE_PATHS_BY_SESSION.get(sid, {})
        for record in receipt.files:
            path = record["path"]
            previous = sent_files.get(_normalize_sent_file_path(path))
            if (receipts and receipts.confirmed(record)) or _confirmed_in_conversation(previous, receipt, record):
                confirmed.add(path)
            elif writes and writes.request_id == receipt.request_id and writes.attempted.get(path) == record:
                attempted.add(path)
        pending = []
        for record in receipt.files:
            path = record["path"]
            if path not in confirmed and path not in attempted:
                pending.append(path)
        pending = list(dict.fromkeys(pending))
        if not pending:
            return DirectDelivery(sent=[], detail="", confirmed=list(confirmed))
        if authorize is not None and not await authorize(pending, route["channel_id"]):
            return DirectDelivery(sent=[], detail="当前会话未授权自动发送附件", confirmed=list(confirmed))
    else:
        pending, confirmed = paths, set()
    before = dict(_SENT_FILE_PATHS_BY_SESSION.get(sid) or {})
    if invoke is not None:
        detail = await invoke(pending, route["channel_id"])
    else:
        detail = await SendFileToolkit("", "", "").send_file(list(pending))
    after = _SENT_FILE_PATHS_BY_SESSION.get(sid) or {}
    sent: list[str] = []
    for path in pending:
        key = _normalize_sent_file_path(path)
        current = after.get(key)
        # 去重表在投递成功后、历史记录写入前登记；登记对象更换即本次新投递，
        # 同版本被去重跳过的路径登记不变。
        if _conversation_delivery.get():
            record = next((r for r in receipt.files if r["path"] == path), None)
            if not _confirmed_in_conversation(current, receipt, record):
                continue
        if current is not None and current is not before.get(key):
            sent.append(path)
    return DirectDelivery(sent=sent, detail=detail, confirmed=list(confirmed))
