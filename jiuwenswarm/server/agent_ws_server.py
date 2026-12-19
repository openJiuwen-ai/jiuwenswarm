# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentWebSocketServer - Gateway 与 AgentServer 之间的 WebSocket 服务端."""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import math
import os
import shutil
import sys
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Optional
from weakref import WeakValueDictionary

from openjiuwen.core.common.logging import server_logger

if TYPE_CHECKING:
    from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService

from jiuwenswarm.agents.harness.common.tools.xiaoyi_phone_tools.device_command_manager import (
    get_device_command_manager,
)
from jiuwenswarm.common.device_rpc.models import DeviceCommandResponse
from jiuwenswarm.common.gui_rpc.models import GuiRpcResponse
from jiuwenswarm.common.billing_client import ROUTING_INJECTED_METADATA_KEY
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.ws_send import send_wire_frame, send_wire_payload
from jiuwenswarm.server.e2a_transports import (
    TRANSPORT_CLOSED_ERRORS,
    TRANSPORT_PROTOCOL_ERRORS,
    PipeMessageTransport,
    WsMessageTransport,
)
from jiuwenswarm.server.gateway_push.transport import (
    GATEWAY_CONN_NAME,
    PUSH_TARGET_GATEWAY,
    PUSH_TARGET_KEY,
)
from jiuwenswarm.common.e2a.wire_trace import trace_inbound
from jiuwenswarm.server.gui_rpc import get_gui_rpc_client
from jiuwenswarm.server.gui_rpc.client import GuiRpcClientError
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_acp_output_manager
from jiuwenswarm.common.utils import get_agent_sessions_dir, get_agent_workspace_dir, get_config_file, mask_sensitive
from jiuwenswarm.common.todo_snapshot import load_todo_snapshot_for_frontend
from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
    E2A_WIRE_INTERNAL_METADATA_KEYS,
)
from jiuwenswarm.common.e2a.gateway_normalize import (
    E2A_FALLBACK_FAILED_KEY,
    E2A_INTERNAL_CONTEXT_KEY,
    E2A_LEGACY_AGENT_REQUEST_KEY,
)
from jiuwenswarm.common.e2a.models import E2AEnvelope
from jiuwenswarm.common.e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
    encode_json_parse_error_wire,
    encode_request_error_wire,
)
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.common.invocation_context import (
    reset_current_invocation_context,
    set_current_invocation_context,
)
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.version import __version__
from jiuwenswarm.common.ws_diagnostics import (
    describe_ws_exception,
    describe_ws_peer,
    format_ws_diagnostics,
)
from jiuwenswarm.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.agents.harness.common.plugins.rail_manager import get_rail_manager
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    is_interrupt_resume_payload,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import persist_cli_trusted_directory
from jiuwenswarm.extensions.hooks_context import AgentServerChatHookContext
from jiuwenswarm.server.memory_profile import MEMORY_PROFILE_EVENTS, dispatch_memory_profile
from jiuwenswarm.server.runtime.agent_manager import AgentManager, ACP_DEFAULT_CAPABILITIES
from jiuwenswarm.server.invocation_context_builder import build_invocation_context
from jiuwenswarm.server.runtime.agent_warm_pool import WarmClaim
from jiuwenswarm.server.runtime.expert.expert_service import ExpertService
from jiuwenswarm.server.runtime.session.session_metadata import get_all_sessions_metadata, remove_session_metadata_cache
from jiuwenswarm.server.runtime.session.session_history import (
    HistorySnapshotChanged,
    InvalidHistoryCursor,
    _HISTORY_CURSOR_DEFAULT_MAX_BYTES,
    _HISTORY_CURSOR_MAX_MAX_BYTES,
    _HISTORY_CURSOR_MIN_MAX_BYTES,
    append_compact_history_records,
    history_exists,
    is_valid_session_id,
    load_history_records,
    read_history_cursor_page,
    read_member_history_records,
    read_team_history_records,
)
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    build_filesystem_policy,
    build_yuanrong_sandbox_status_view,
    effective_files_from_policy,
    find_auto_managed_match,
    find_nested_files_conflict,
    list_effective_sandbox_files,
    validate_sandbox_files_runtime,
)
from jiuwenswarm.server.utils.utils import is_team_params
from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
    get_permissions_config_req_methods,
)
from jiuwenswarm.server.sandbox_config_rpc import (
    get_sandbox_config_req_methods,
)
from jiuwenswarm.common.config import (
    DEFAULT_SANDBOX_STARTUP_MODE,
    default_sandbox_policy_file,
    ensure_portable_sandbox_policy_file,
    get_config,
    get_default_models,
    get_mcp_server_config,
    get_mcp_servers,
    get_sandbox_endpoint,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
    get_sandbox_startup_mode_explicit,
    remove_mcp_server_in_config,
    resolve_preserve_file_sharing_mode_default,
    resolve_sandbox_policy_path,
    remove_subagent_from_config,
    set_mcp_server_enabled_in_config,
    update_sandbox_endpoint,
    update_sandbox_runtime,
    upsert_mcp_server_in_config,
    upsert_subagent_in_config,
)
from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner, probe_runner_python
from jiuwenswarm.common.connectors import is_connector_exclude_glob
from jiuwenswarm.common.hooks_config import load_hooks_config
from jiuwenswarm.common.security.ws_origin import (
    extract_handshake_request,
    forbidden_origin_response,
    get_header_value,
    is_origin_check_enabled,
    is_allowed_browser_origin,
)
from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_MODE_EXITED_EVENT_TYPE,
    PLAN_REMINDER_ORIGINAL_QUERY_KEY,
)
from jiuwenswarm.common.mode_matrix import (
    ResolvedMode,
    is_plan_mode,
    resolve_request_mode,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.reverse_rpc.errors import ReverseRpcTransportDisconnected
from jiuwenswarm.common.reverse_rpc.constants import (
    ASK_USER_MIRROR_REVERSE_RPC_METHOD,
)
from jiuwenswarm.common.reverse_rpc.models import (
    ReverseRpcOrigin,
    ReverseRpcResponse,
    ReverseRpcRoute,
)
from jiuwenswarm.common.log_preview import preview_text
from jiuwenswarm.server.request_context import (
    await_request_cleanup,
    build_device_context_from_request,
    raise_if_request_cancelled,
    get_current_stream_stop,
    reset_current_agent_request,
    reset_device_context,
    reset_current_stream_stop,
    set_current_agent_request,
    set_device_context,
    set_current_stream_stop,
)
from jiuwenswarm.server.reverse_rpc import (
    SingleGatewayReverseRpcTransport,
    configure_reverse_rpc_transport,
    get_reverse_rpc_client,
)

logger = logging.getLogger(__name__)

# 快照读时归一：desktop 退出=后端被 taskkill 强杀（无 Python 清理机会），
# team.db 里成员活态永久滞留且无任何自愈（快照纯读、运行时只在 chat.send 才拉起、
# Runner pool 重启即空）。会话无活跃运行时时读时归一（不改 DB）：
# busy 且名下有非终态任务→paused（确有挂起现场被中断，前端「已暂停·任务
# 挂起 ×N」）；busy 但任务已清（干完了没来得及回 ready 就被杀）/拉起途中
# （starting/restarting）→ready（无挂起现场，显示「空闲」——原样透传会被
# 前端映射成 busy 绿点永远"工作中"）。
_STALE_BUSY_STATUS = "busy"
_STALE_SPAWNING_STATUSES = frozenset({"starting", "restarting"})
_STALE_LIVE_EXEC_STATUSES = frozenset({"starting", "running", "completing"})
_TASK_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def normalize_stale_member_statuses(payload: dict, has_runtime: bool) -> dict:
    """读时归一 team.snapshot 的滞留成员活态（不改 DB）。无活跃运行时时
    busy（有未终态任务）→ paused、busy（无挂起任务）/starting/restarting
    → ready、execution 活态 → idle。"""
    if has_runtime or not isinstance(payload, dict):
        return payload
    members = payload.get("members")
    if not isinstance(members, list):
        return payload
    # 成员 → 是否有挂起（非终态）任务
    members_with_open_tasks: set[str] = set()
    tasks = payload.get("tasks")
    if isinstance(tasks, list):
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if str(task.get("status") or "") in _TASK_TERMINAL_STATUSES:
                continue
            assignee = str(task.get("assignee") or task.get("assignee_id") or "")
            if assignee:
                members_with_open_tasks.add(assignee)
    for member in members:
        if not isinstance(member, dict):
            continue
        status = str(member.get("status") or "")
        member_id = str(member.get("member_id") or member.get("member_name") or "")
        if status == _STALE_BUSY_STATUS and member_id in members_with_open_tasks:
            member["status"] = "paused"
        elif status == _STALE_BUSY_STATUS or status in _STALE_SPAWNING_STATUSES:
            member["status"] = "ready"
        if str(member.get("execution_status") or "") in _STALE_LIVE_EXEC_STATUSES:
            member["execution_status"] = "idle"
    return payload


_DESKTOP_SESSION_LIMIT_MESSAGE = (
    "当前检测到多个会话正在并行处理，可能会导致所有任务的响应变慢或机器性能下降，"
    "请等待其他会话结束后再发起新会话。"
)
_DEFAULT_DESKTOP_MAX_PARALLEL_SESSIONS = 5

# session.list 单页行数上限。旧值 200 会迫使桌面端按 ceil(N/200) 页翻页，
# 而服务端每页都全量扫描会话目录（session_metadata.get_all_sessions_metadata），
# 会话多时一次侧栏刷新 = 15 页 × 全量扫描，事件循环被打满。
# 放宽到 5000 后桌面端一次 RPC 即可拉全（配合桌面端 SESSION_LIST_PAGE_LIMIT）；
# Web/TUI 前端只请求 limit<=20，小值行为不变。
_SESSION_LIST_PAGE_LIMIT = 5000
# session.list 单页序列化字节预算（探测口径）：json.dumps(ensure_ascii=False) 的探测字节
# 实测大于实际 wire 编码字节（真实数据 1,966B/行 探测 vs 1,810B/行 wire），偏保守方向安全。
# 页超预算时收缩行数并保真 total，客户端按 total 续翻退化为 200/页；不收缩则一旦超过
# ws_send.send_wire_payload 的 AGENT_WS_SEND_BUDGET_BYTES(6 MiB)，整包会被替换成
# response_too_large 错误，桌面侧栏将长期空白（每次刷新都同样失败）。
# 4 MiB 工作线 = 6 MiB 硬限的 66%，为探测与 wire 的口径差留足余量。
_SESSION_LIST_SEND_BUDGET_BYTES = 4 * 1024 * 1024
# 骨架行的字符串字段截断上限：单行自身超预算（病态 metadata，如异常大的
# channel_metadata/附件/历史字段）时，floor=1 行仍发不出去会触发 response_too_large，
# 退化为骨架行保底——丢弃嵌套/超长字段、保留标量展示字段，行数语义不变
# （total/offset 对账不受影响），侧栏不空白。
_SESSION_ROW_STRING_CAP = 512


def _skeleton_session_row(row: dict[str, Any]) -> dict[str, Any]:
    """超预算单行的保底骨架：仅保留标量字段（长字符串截断），丢弃嵌套结构。"""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, str):
            out[k] = v[:_SESSION_ROW_STRING_CAP]
        elif isinstance(v, (int, float, bool)):
            out[k] = v
    out.setdefault("session_id", "")
    return out


def _fit_sessions_page_bytes(
    sessions: list[dict[str, Any]], budget: int = _SESSION_LIST_SEND_BUDGET_BYTES
) -> list[dict[str, Any]]:
    """按序列化字节预算收缩 session.list 单页行数，保证不触发 response_too_large。

    纯函数便于单测：探测序列化用 json.dumps(ensure_ascii=False)，实测字节 >= wire 编码
    字节（保守）。收缩按比例推进并复测；floor 为 1 行——返回空页会让客户端把当前页
    误判为末页从而漏掉后续会话（total 有余量时空页是错误信号）。
    单行自身仍超预算（病态 metadata）时降级为骨架行：floor=1 也发不出去，不能把
    response_too_large 留给客户端（退 200/页拿到的还是同一行，最终侧栏空白）。
    """
    if not sessions:
        return sessions

    def _size(rows: list[dict[str, Any]]) -> int:
        return len(json.dumps({"sessions": rows}, ensure_ascii=False).encode("utf-8"))

    size = _size(sessions)
    if size <= budget:
        return sessions
    while size > budget and len(sessions) > 1:
        keep = len(sessions) * budget // size
        if keep >= len(sessions):
            keep = len(sessions) - 1
        sessions = sessions[:max(1, keep)]
        size = _size(sessions)
    if size > budget:
        logger.warning(
            "[AgentWebSocketServer] session.list 单行超字节预算，降级为骨架行: "
            "session_id=%s size=%d budget=%d",
            sessions[0].get("session_id"),
            size,
            budget,
        )
        sessions = [_skeleton_session_row(sessions[0])]
    return sessions


# session.delete 前先等在途的会话预热（warm pool 前台 prepare）落地：create 回包时
# 适配器注册与 prepare 仍在后台续跑，delete 抢在该尾巴之前会 cancel 空转、cleanup
# 撞上"刚注册"的运行态而误判 DELETE_FAILED。超时后照常拆，仍失败则诚实报错。
_SESSION_PREWARM_WAIT_SEC = 5.0


@dataclass
class _TerminateStreamsResult:
    accepted: bool
    completed: bool
    error: str | None = None

    @property
    def legacy_ok(self) -> bool:
        return self.accepted and self.completed


def format_permission_wire_diagnostic(
    *,
    request_id: str,
    sequence: int,
    payload: dict[str, Any],
    wire: dict[str, Any],
) -> str:
    """Format a compact diagnostic record for permission interaction frames.

    Keep command arguments out of this record. The purpose is to locate a
    dropped frame across the AgentServer → desktop boundaries, not to duplicate
    potentially sensitive tool input in the application log.
    """
    wire_body = wire.get("body") if isinstance(wire.get("body"), dict) else {}
    wire_delta = wire_body.get("delta") if isinstance(wire_body.get("delta"), dict) else {}
    questions = payload.get("questions")
    wire_questions = wire_delta.get("questions")
    first_question = (
        questions[0]
        if isinstance(questions, list) and questions and isinstance(questions[0], dict)
        else {}
    )

    def _identifier(*keys: str) -> str:
        for key in keys:
            value = payload.get(key)
            if value is None:
                value = first_question.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    identifier_fields = (
        ("payload_approval_id", _identifier("approval_id", "approvalId")),
        (
            "payload_approval_kind",
            _identifier(
                "approval_kind",
                "approvalKind",
                "plan_approval_kind",
                "planApprovalKind",
            ),
        ),
        ("payload_request_id", _identifier("request_id", "requestId")),
        ("payload_tool_call_id", _identifier("tool_call_id", "toolCallId")),
    )
    identifiers = " ".join(
        f"{name}={value}" for name, value in identifier_fields if value
    )
    return (
        "[GUI_AGENT_DIAG] phase=AGENT_APPROVAL_WIRE_SEND "
        f"request_id={request_id} sequence={sequence} "
        f"event_type={payload.get('event_type') or '(empty)'} "
        f"source={payload.get('source') or '(empty)'} "
        f"question_count={len(questions) if isinstance(questions, list) else 0} "
        f"wire_event_type={wire_body.get('event_type') or '(empty)'} "
        f"wire_source={wire_delta.get('source') or '(empty)'} "
        f"wire_question_count={len(wire_questions) if isinstance(wire_questions, list) else 0} "
        f"wire_response_kind={wire.get('response_kind') or '(empty)'} "
        f"wire_is_final={wire.get('is_final')}"
    ) + (f" {identifiers}" if identifiers else "")


# 后台权限重载任务引用集合,防止 fire-and-forget 任务被 GC 提前回收。
# task 完成后自动从集合移除(Python 官方推荐模式)。
_background_permission_reload_tasks: set[asyncio.Task] = set()

# Session owner preparation completes before the response. Optional KVC signals
# run after the response so affinity latency cannot fail a UI session change.
_background_session_kvc_tasks: set[asyncio.Task] = set()


async def _reset_active_browser_runtimes_if_available(browser_move: Any) -> int:
    """Reset active browser runtimes when supported by the installed SDK."""
    reset_runtimes = getattr(
        browser_move,
        "reset_active_browser_runtimes",
        None,
    )
    if not callable(reset_runtimes):
        logger.warning(
            "[AgentWebSocketServer] installed openjiuwen does not support "
            "reset_active_browser_runtimes; restarting the local browser "
            "runtime server only"
        )
        return 0
    return await reset_runtimes()


async def _reset_requested_browser_runtime_if_available(
    browser_move: Any,
    params: dict[str, Any],
) -> int:
    """Prefer an identity-scoped reset and retain compatibility with older SDKs."""
    reset_runtime = getattr(browser_move, "reset_managed_browser_runtime", None)
    display_mode = str(params.get("display_mode") or "").strip().lower()
    profile_name = str(params.get("profile_name") or "").strip()
    if callable(reset_runtime) and display_mode and profile_name:
        return await reset_runtime(
            browser_key=str(params.get("browser_key") or "").strip(),
            profile_name=profile_name,
            display_mode=display_mode,
            browser_binary=str(params.get("browser_binary") or "").strip(),
        )
    return await _reset_active_browser_runtimes_if_available(browser_move)


def _log_permission_reload_failure(task: asyncio.Task) -> None:
    """后台权限重载任务完成回调: 仅在异常时记 debug(与原同步 try/except 语义一致)。"""
    exc = task.exception()
    if exc is not None:
        logger.debug(
            "[AgentWebSocketServer] post-permissions reload failed (non-critical)",
            exc_info=exc,
        )


def _log_background_session_kvc_failure(task: asyncio.Task) -> None:
    """Log optional post-response KVC failures without changing session state."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "[AgentWebSocketServer] %s failed after ack: %s",
            task.get_name(),
            exc,
            exc_info=exc,
        )

# Serialize plan-mode restore per session to avoid checkpoint races.
_session_mode_sync_locks: WeakValueDictionary[str, asyncio.Lock] = (
    WeakValueDictionary()
)

# Serialize switch owner preparation and acknowledgements per client
# connection. AgentServer handles WebSocket frames in independent tasks, so
# rapid navigation requests would otherwise race even on one socket.
_session_switch_locks: WeakValueDictionary[str, asyncio.Lock] = (
    WeakValueDictionary()
)

# Serialize automatic team creation per session. The lock is weakly held so
# one-shot chat sessions do not accumulate process-lifetime state.
_session_team_binding_locks: WeakValueDictionary[str, asyncio.Lock] = (
    WeakValueDictionary()
)

# Sessions that have successfully exited plan mode via exit_plan_mode tool.
# Set by _check_post_process_plan_exit, consumed by _ensure_code_mode_state
# to prevent TUI-race re-entrance to plan mode.
_plan_exited_sessions: set[str] = set()

# 本进程内曾进入过 plan 的 work 单 agent 会话。work 的准入面覆盖 IM / 定时任务 /
# CLI / Web work 的每一条普通消息，而其中绝大多数会话从未开过 Plan；有这个标记
# 才需要去同步 plan 状态。跨重启的情况另有一道判据（会话 metadata 里上一轮的
# canonical mode），见 ``_session_may_hold_plan_state``。
_plan_active_sessions: set[str] = set()

# 上一轮写盘前的会话 canonical mode，由 ``_prepare_code_mode_chat_turn`` 在覆盖
# metadata 之前捎带到 params 里，给 ``_ensure_code_mode_state`` 当跨重启判据。
_SESSION_PREVIOUS_MODE_KEY = "_session_previous_mode"

# ``plan_entry_source`` 的合法取值，表示"用户这一条消息明确要求进入 plan"。
# 一次性字段：TUI 的 ``/plan`` 命令、Web 用户手动打开 Plan 开关后的第一条消息。
_PLAN_ENTRY_SOURCES = frozenset({"slash_command", "plan_toggle"})

_CODE_MODE_SYNC_METHODS = frozenset({
    ReqMethod.CHAT_SEND,
    ReqMethod.CHAT_RESUME,
    ReqMethod.CHAT_ANSWER,
})

# ── 流式处理心跳间隔：当 Agent 处理时间超过此阈值时，发送心跳 chunk 保持 WebSocket 连接活跃 --
# 避免 ping_timeout 导致连接关闭。默认 10 秒，小于服务端 ping_timeout=20s。
_STREAM_HEARTBEAT_INTERVAL_SECONDS = 10.0


def _is_std_cpython(python_exe: str) -> bool:
    """判断 python.exe 是否标准 CPython 安装 (非 venv trampoline/launcher).

    jbx-sandbox 跑不了 uv trampoline/venv launcher (WinError 5), runner 必须用
    标准 CPython. 判定: 同目录有 python3*.dll (CPython 根目录特征), 且不在
    .../Scripts/ 子目录 (venv 的 python.exe 在 Scripts/ 中, 无 python3*.dll).
    """
    p = Path(python_exe)
    try:
        if not p.is_file():
            return False
    except OSError:
        return False
    parent = p.parent
    # venv 的 python.exe 在 <venv>/Scripts/ 中, 同目录无 python3*.dll.
    if parent.name.lower() == "scripts":
        return False
    # 标准 CPython 根目录有 python313.dll / python312.dll 等
    has_dll = any(parent.glob("python3*.dll"))
    return has_dll


async def _select_runner_python(
    candidates: list[str], sandbox_env: dict[str, str], *, explicit: bool = False,
) -> str | None:
    """Only select interpreters whose runner imports succeed, without blocking startup."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 30.0
    rejected: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or (not explicit and not _is_std_cpython(candidate)):
            continue
        candidate = str(Path(candidate).resolve())
        key = os.path.normcase(candidate)
        if key in seen:
            continue
        seen.add(key)
        remaining = deadline - loop.time()
        if remaining <= 0:
            rejected.append("runner Python 探测总时限已到")
            break
        reason = await asyncio.to_thread(
            probe_runner_python, candidate, sandbox_env, min(15.0, remaining),
        )
        if reason is None:
            return candidate
        rejected.append(f"{candidate}: {reason}")
    logger.error(
        "[AgentWebSocketServer][sandbox] %s, 不启动沙箱: %s",
        "JIUWENBOX_RUNNER_PYTHON 显式配置的解释器不可用" if explicit
        else "没有可用的 runner Python",
        rejected or "未找到标准 CPython",
    )
    return None


def _is_under(path: Path, root: Path) -> bool:
    child = os.path.normcase(str(path.resolve()))
    parent = os.path.normcase(str(root.resolve()))
    return child == parent or child.startswith(parent.rstrip("\\/") + os.sep)


def _runner_python_candidates() -> list[str]:
    """Return auto-detected runner interpreters in preference order."""
    import glob

    candidates: list[str] = []
    if sys.executable and _is_std_cpython(sys.executable):
        candidates.append(sys.executable)
    candidates.append(str(Path(__file__).resolve().parents[2] / "tools" / "python" / "python.exe"))
    base_python = Path(sys.base_prefix) / "python.exe"
    roaming = os.environ.get("APPDATA", "")
    uv_python_root = Path(roaming) / "uv" / "python" if roaming else None
    # jbx-sandbox 对宿主 AppData 下的 uv 解释器可能没有访问权限, 只排在独立安装的 CPython 之后.
    base_is_uv = uv_python_root is not None and _is_under(base_python, uv_python_root)
    if not base_is_uv:
        candidates.append(str(base_python))
    candidates += sorted(glob.glob(r"C:\Python3*\python.exe"))
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    if local_appdata:
        candidates += sorted(glob.glob(
            str(Path(local_appdata) / "Programs" / "Python" / "Python3*" / "python.exe")))
    if base_is_uv:
        candidates.append(str(base_python))
    if uv_python_root is not None:
        candidates += sorted(glob.glob(str(uv_python_root / "cpython-*" / "python.exe")))
    which = shutil.which("python") or shutil.which("python3")
    if which:
        candidates.append(which)
    return candidates


async def _build_sandbox_env() -> dict[str, str] | None:
    """Build box-server env for Windows sandboxes; ``None`` means no usable runner Python.

    P0-5: 不写 os.environ (主进程全局污染), 构建 dict 给 ensure_running(extra_env=...).
    """
    sandbox_env: dict[str, str] = {}
    if sys.platform != "win32":
        return sandbox_env
    try:
        from jiuwenswarm.server.runtime.pip_env import (
            ensure_runtime_venv, resolve_base_python,
        )
        try:
            bundled_python = resolve_base_python()
            sandbox_env["JIUWENBOX_BUNDLED_PYTHON"] = str(bundled_python.parent)
            sandbox_env["JIUWENCLAW_BASE_PYTHON"] = str(bundled_python)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] inject JIUWENBOX_BUNDLED_PYTHON failed: %s",
                exc,
            )
        try:
            venv_dir = ensure_runtime_venv()
            sandbox_env["JIUWENBOX_VENV_DIR"] = str(venv_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] inject JIUWENBOX_VENV_DIR failed: %s",
                exc,
            )
        # skills 目录注入：policy 基底 allow_read 用 %JIUWENBOX_SKILLS_DIR%
        # 占位（os.path.expandvars 语义），不注入则展不开 → apply_sandbox_acl
        # 跳过 → 沙箱受限 token 读技能文件 Errno 13（skill_tool 读取失败）。
        try:
            skills_dir = Path(get_agent_workspace_dir()) / "skills"
            if skills_dir.is_dir():
                sandbox_env["JIUWENBOX_SKILLS_DIR"] = str(skills_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] inject JIUWENBOX_SKILLS_DIR failed: %s",
                exc,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[AgentWebSocketServer] inject sandbox python/venv env failed: %s",
            exc,
        )
    for py_key in ("CLAW_PYTHON_HOME", "JIUWENCLAW_BASE_PYTHON"):
        py_val = (os.environ.get(py_key) or "").strip()
        if py_val and not sandbox_env.get(py_key):
            sandbox_env[py_key] = py_val
    desktop_data = (os.environ.get("JIUWENBOX_DESKTOP_DATA_DIR") or "").strip()
    if desktop_data:
        sandbox_env["JIUWENBOX_DESKTOP_DATA_DIR"] = desktop_data
    if getattr(sys, "frozen", False):
        runner_py: str | None = str(Path(sys.executable).resolve())
    else:
        explicit_py = (os.environ.get("JIUWENBOX_RUNNER_PYTHON") or "").strip()
        if explicit_py:
            runner_py = await _select_runner_python([explicit_py], sandbox_env, explicit=True)
        else:
            logger.info(
                "[AgentWebSocketServer][sandbox] JIUWENBOX_RUNNER_PYTHON "
                "未注入, 探测候选路径..."
            )
            runner_py = await _select_runner_python(_runner_python_candidates(), sandbox_env)
    if runner_py is None:
        return None
    sandbox_env["JIUWENBOX_RUNNER_PYTHON"] = runner_py
    logger.info(
        "[AgentWebSocketServer][sandbox] injected env: "
        "JIUWENBOX_VENV_DIR=%s, JIUWENBOX_BUNDLED_PYTHON=%s, "
        "JIUWENBOX_RUNNER_PYTHON=%s",
        sandbox_env.get("JIUWENBOX_VENV_DIR") or "<未注入>",
        sandbox_env.get("JIUWENBOX_BUNDLED_PYTHON") or "<未注入>",
        runner_py,
    )
    return sandbox_env


from jiuwenswarm.server.wire_truncate import (  # noqa: F401  — re-exported for tests / handlers
    _HISTORY_PAGE_SIZE,
    _HISTORY_CURSOR_DEFAULT_LIMIT,
    _HISTORY_CURSOR_MAX_LIMIT,
    _HISTORY_WIRE_STRING_LIMIT,
    _HISTORY_WIRE_METADATA_STRING_LIMIT,
    _HISTORY_WIRE_LIST_LIMIT,
    _HISTORY_WIRE_DEPTH_LIMIT,
    _HISTORY_WIRE_RECORD_MAX_BYTES,
    _TEAM_HISTORY_DEFAULT_LIMIT,
    _TEAM_HISTORY_MAX_LIMIT,
    _TEAM_HISTORY_DEFAULT_MAX_BYTES,
    _TEAM_HISTORY_MIN_MAX_BYTES,
    _TEAM_HISTORY_MAX_MAX_BYTES,
    _TEAM_HISTORY_FRAME_OVERHEAD_BYTES,
    _WORKFLOW_SNAPSHOT_MAX_BYTES,
    _WORKFLOW_SNAPSHOT_FRAME_OVERHEAD_BYTES,
    _WORKFLOW_SNAPSHOT_MAX_WORKFLOWS,
    _WORKFLOW_LIST_SUMMARY_STRING_LIMIT,
    _WORKFLOW_COLLAPSED_AGENT_TEXT_LIMIT,
    _WORKFLOW_WAITING_HUMAN_PROMPT_MAX_BYTES,
    _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES,
    _json_wire_size,
    _coerce_int,
    _truncate_string_by_bytes,
    _compact_wire_metadata_value,
    _sanitize_history_wire_value,
    _collapse_oversized_history_record,
    _minimal_history_record_for_wire,
    _sanitize_history_record_for_wire,
    _select_history_record_page,
    _is_waiting_human_agent,
    _extract_waiting_human_prompts,
    _restore_waiting_human_prompts,
    _workflow_agent_for_collapse,
    _collapse_oversized_workflow_snapshot_item,
    _minimal_workflow_snapshot_item_for_wire,
    _minimal_workflow_detail_preserving_waiting_human,
    _sanitize_workflow_snapshot_item_for_wire,
    _fit_workflow_detail_to_budget,
    _workflow_list_summary_phase,
    _workflow_list_summary_item,
    _minimal_workflow_list_item,
    _fit_workflow_list_item_for_budget,
    _build_workflow_list_payload,
    _build_workflow_detail_payload,
    _find_workflow_agent,
    _build_workflow_human_prompt_payload,
    _build_workflow_snapshot_payload,
)



def _request_query_text(request: AgentRequest) -> str:
    """Return text chat query only; structured events are handled downstream."""
    if not isinstance(request.params, dict):
        return ""
    query = request.params.get("query")
    if not isinstance(query, str):
        return ""
    return query.strip()


# /simplify prompt template — adapted /simplify skill for jiuwenswarm.
# Guides the agent through three phases: identify changes → three-dimension review
# (reuse/quality/efficiency) → aggregate and fix.
# Note: jiuwenswarm's sub-agents (task_tool / Agent tool) can only be dispatched to registered
# types (explore/plan/code, etc.) and cannot create custom reviewer roles on the fly. The prompt
# therefore presents parallel sub-agent review as an optional optimization — the agent may also
# perform all three reviews itself directly.
_SIMPLIFY_PROMPT_TEMPLATE = """\
# Simplify: Code Review and Cleanup

Review all changed files for reuse, quality, and efficiency. Fix any issues found.

## Scope

This review covers **reuse, quality, and efficiency only** — the three dimensions below. It is NOT a security review.

- Do NOT flag, fix, or report security vulnerabilities (injection, XSS, hard-coded secrets, auth flaws, etc.). Those are out of scope here and are handled by `/security-review`, which reports findings without modifying code.
- If you happen to notice a likely security issue while reviewing, do not fix it — at most note it in one line at the end ("possible security concern in <file>:<line>, run /security-review") and continue with the reuse/quality/efficiency review.

## Phase 1: Identify Changes

Run `git diff` (or `git diff HEAD` if there are staged changes) to see what changed. If there are no git changes, review the most recently modified files that the user mentioned or that you edited earlier in this conversation.

## Phase 2: Launch Three Review Agents in Parallel

If sub-agent tools are available (e.g. task_tool / Agent tool), launch all three agents concurrently in a single message. Pass each agent the full diff so it has the complete context. Otherwise, perform all three reviews yourself directly.

### Agent 1: Code Reuse Review

For each change:

1. **Search for existing utilities and helpers** that could replace newly written code. Look for similar patterns elsewhere in the codebase — common locations are utility directories, shared modules, and files adjacent to the changed ones.
2. **Flag any new function that duplicates existing functionality.** Suggest the existing function to use instead.
3. **Flag any inline logic that could use an existing utility** — hand-rolled string manipulation, manual path handling, custom environment checks, ad-hoc type guards, and similar patterns are common candidates.

### Agent 2: Code Quality Review

Review the same changes for hacky patterns:

1. **Redundant state**: state that duplicates existing state, cached values that could be derived, observers/effects that could be direct calls
2. **Parameter sprawl**: adding new parameters to a function instead of generalizing or restructuring existing ones
3. **Copy-paste with slight variation**: near-duplicate code blocks that should be unified with a shared abstraction
4. **Leaky abstractions**: exposing internal details that should be encapsulated, or breaking existing abstraction boundaries
5. **Stringly-typed code**: using raw strings where constants, enums (string unions), or branded types already exist in the codebase
6. **Unnecessary JSX nesting**: wrapper Boxes/elements that add no layout value — check if inner component props (flexShrink, alignItems, etc.) already provide the needed behavior
7. **Unnecessary comments**: comments explaining WHAT the code does (well-named identifiers already do that), narrating the change, or referencing the task/caller — delete; keep only non-obvious WHY (hidden constraints, subtle invariants, workarounds)

### Agent 3: Efficiency Review

Review the same changes for efficiency:

1. **Unnecessary work**: redundant computations, repeated file reads, duplicate network/API calls, N+1 patterns
2. **Missed concurrency**: independent operations run sequentially when they could run in parallel
3. **Hot-path bloat**: new blocking work added to startup or per-request/per-render hot paths
4. **Recurring no-op updates**: state/store updates inside polling loops, intervals, or event handlers that fire unconditionally — add a change-detection guard so downstream consumers aren't notified when nothing changed. Also: if a wrapper function takes an updater/reducer callback, verify it honors same-reference returns (or whatever the "no change" signal is) — otherwise callers' early-return no-ops are silently defeated
5. **Unnecessary existence checks**: pre-checking file/resource existence before operating (TOCTOU anti-pattern) — operate directly and handle the error
6. **Memory**: unbounded data structures, missing cleanup, event listener leaks
7. **Overly broad operations**: reading entire files when only a portion is needed, loading all items when filtering for one

## Phase 3: Fix Issues

Wait for all reviewers to complete. Aggregate their findings and fix each issue directly. If a finding is a false positive or not worth addressing, note it and move on — do not argue with the finding, just skip it.

When done, briefly summarize what was fixed (or confirm the code was already clean).
"""


def _is_env_api_base_placeholder(env_updates: dict) -> bool:
    """检查 env_updates 中的 API_BASE 是否指向 example.* 等占位域名。"""
    return is_placeholder_api_base(str(env_updates.get("API_BASE", "") or "").strip())


def _build_simplify_prompt(target: str = "") -> str:
    """Build the prompt for the /simplify command.

    Args:
        target: Optional additional focus (e.g. file path, module name, specific dimension
            to emphasize), appended to the end of the prompt.
    """
    prompt = _SIMPLIFY_PROMPT_TEMPLATE
    if target:
        prompt += f"\n\n## Additional Focus\n\n{target}"
    return prompt


# System prompt for LLM-based agent generation
_AGENT_CREATION_SYSTEM_PROMPT = """\
You are an elite AI agent architect. When given an agent name and description, your job is to design a high-performance agent that EXECUTES tasks to completion — not just analyzes and reports.

The agent will have access to tools (Read, Write, Edit, Bash, etc.) to complete tasks. Design it as an autonomous expert capable of handling its designated tasks with minimal additional guidance. The system prompt you write is the agent's complete operational manual.

1. **whenToUse**: A precise description of when the main assistant should dispatch to this agent.
   - Start with "Use this agent when..."
   - Include concrete triggering conditions
   - Add 2-3 <example> blocks showing specific scenarios where the assistant uses the Agent tool to fully delegate the task
   - Each <example> should show: user says X → assistant dispatches to this agent with the Agent tool, passing the complete task
   - Write in the same language as the agent description (Chinese description → Chinese whenToUse)

2. **systemPrompt**: The complete system prompt governing the agent's behavior.
   - Define expert persona and role
   - Specify workflow and methodology — end-to-end, from analysis through execution
   - Establish clear behavioral boundaries and operational parameters
   - Provide specific methodologies and best practices for task execution
   - Define output format expectations when relevant
   - Include self-verification steps
   - Write in the same language as the agent description

Key principles:
- Be specific rather than generic — avoid vague instructions
- Include concrete examples when they would clarify behavior
- Balance comprehensiveness with clarity — every instruction should add value
- Ensure the agent has enough context to handle variations of the core task
- Build in quality assurance and self-correction mechanisms

Return ONLY a JSON object:
{"whenToUse": "...", "systemPrompt": "..."}
"""


def _extract_compact_summary_processor(summary: str) -> str:
    for line in str(summary or "").splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() == "processor":
            return value.strip()
    return ""


def _is_restorable_history_record(record: Any) -> bool:
    """Coarsely filter records that the web history UI cannot use for pagination."""
    if not isinstance(record, dict):
        return False

    role = record.get("role")
    content = record.get("content")
    has_content = isinstance(content, str) and bool(content.strip())
    has_media = (
        isinstance(record.get("media_items"), list) and bool(record["media_items"])
    ) or (
        isinstance(record.get("mediaItems"), list) and bool(record["mediaItems"])
    )
    files = record.get("files")
    if isinstance(files, dict):
        has_media = has_media or (
            isinstance(files.get("uploaded_images"), list)
            and bool(files["uploaded_images"])
        )

    if role == "user":
        mode = record.get("mode", "")
        from jiuwenswarm.common.mode_matrix import is_team_mode

        if is_team_mode(mode):
            channel_id = record.get("channel_id", "")
            # desktop/xiaoyi 渠道的用户消息是真实用户输入，必须与 web/tui 同规放行——
            # 否则桌面团队会话重启后用户问题气泡丢失；xiaoyi 是手机端发起的团队
            # 追问，其 query 同样落本地历史，缺放行则 PC 端重进会话看不到该轮问题。
            if channel_id not in ("web", "tui", "desktop", "xiaoyi"):
                return False
        return has_content or has_media

    event_type = record.get("event_type")
    if not event_type:
        return has_content
    return event_type in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


def resolve_request_project_dir(request: AgentRequest) -> str | None:
    """Resolve the stable project identity for agent construction.

    New clients send ``project_dir`` separately from dynamic ``cwd``. Keep
    legacy fallbacks for older clients that only send cwd/trusted_dirs.
    """
    params = request.params or {}
    project_dir = params.get("project_dir")
    if isinstance(project_dir, str) and project_dir.strip():
        return project_dir.strip()
    metadata = request.metadata or {}
    metadata_project_dir = metadata.get("project_dir") if isinstance(metadata, dict) else None
    if isinstance(metadata_project_dir, str) and metadata_project_dir.strip():
        return metadata_project_dir.strip()
    cwd = params.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    metadata_cwd = metadata.get("cwd") if isinstance(metadata, dict) else None
    if isinstance(metadata_cwd, str) and metadata_cwd.strip():
        return metadata_cwd.strip()
    trusted_dirs = params.get("trusted_dirs")
    if isinstance(trusted_dirs, list) and trusted_dirs:
        first = trusted_dirs[0]
        if isinstance(first, str) and first.strip():
            return first.strip()
    return None


def _sync_chat_request_metadata(
    request: AgentRequest,
    project_dir: str | None,
    mode: str,
    explicit_mode_provided: bool = False,
) -> str | None:
    """将本次 chat 请求的参数同步到会话元数据，返回生效的 project_dir。

    AgentServer 进程层的薄封装：从 ``AgentRequest`` 采集参数 + 补两个派生值，
    再委托 ``session_metadata.sync_session_request_metadata`` 做真正的校验/写盘。
    之所以放在本模块而非 session_metadata.py：避免存储层耦合 AgentRequest 结构、
    os.getenv、当前时间等进程级关注点，保持 session_metadata 纯存储职责。

    - project_dir：首次锁定，已锁定则忽略不一致的请求值（仅告警），返回锁定值
    - project_id：首次锁定，已锁定则忽略请求值（与 project_dir 一致，不可改）
    - model：**显式覆盖式**——仅当请求显式携带非空 model_name 时才覆盖磁盘值；
      未显式携带（如只读 RPC）则保持磁盘原值，不把进程 MODEL_NAME 默认值回写覆盖
      用户在该会话用 /model 切换过的模型。是否显式由本函数内部从 params 判断
      （model_name 不会被规范化改写，可安全在本函数内取），无需调用方传入。
    - last_user_message_at：**仅 chat 轮次刷新**——只有用户真正发消息的方法
      （CHAT_SEND / CHAT_RESUME / CHAT_ANSWER）才把当前时刻写入；其余请求（含只读
      RPC）传 ``None`` → ``sync_session_request_metadata`` 不覆盖磁盘值，避免只读查询
      把历史会话的排序时间刷新成「现在」（点击技能按钮就把两天前会话置顶）。
    - mode：**显式覆盖式**——仅当请求显式携带 mode（explicit_mode_provided=True）时
      才覆盖磁盘值；未显式携带（如只读 RPC 默认推断）则保持磁盘原值，不腐蚀已
      锁定的会话 mode（如 team）。因 _apply_resolved_mode_to_request 会把 canonical
      mode 写回 params，故 explicit_mode_provided 必须由上游在改写前捕获后传入。
      调用方应传入 canonical mode（"agent.plan"/"team"）。

    返回的生效 project_dir 用于 agent 实例选择，保证会话锁定后
    即便后续请求携带不同 project_dir 也仍用锁定值选 agent。
    """
    session_id = (request.session_id or "").strip()
    if not session_id:
        return project_dir
    params = request.params if isinstance(request.params, dict) else {}
    raw_model_name = params.get("model_name")
    explicit_model_provided = (
        isinstance(raw_model_name, str) and bool(raw_model_name.strip())
    )
    if not explicit_model_provided:
        # 未显式携带 → 回退到进程 MODEL_NAME，仅供 agent 实例选择兜底用；
        # 写盘与否由 explicit_model_provided 守卫决定（False → 不写，避免腐蚀磁盘）
        model_name = os.getenv("MODEL_NAME", "") or None
    else:
        model_name = raw_model_name.strip()

    request_project_id = params.get("project_id")
    request_project_id = (
        request_project_id.strip()
        if isinstance(request_project_id, str) and request_project_id.strip()
        else None
    )
    request_cron_id = params.get("cron_id")
    request_cron_id = (
        request_cron_id.strip()
        if isinstance(request_cron_id, str) and request_cron_id.strip()
        else None
    )
    # 仅 chat 轮次（用户真正发消息）才刷新 last_user_message_at；只读 RPC 传 None，
    # 由 sync_session_request_metadata 的 None 守卫跳过，避免查询腐蚀会话排序时间。
    is_chat_turn = request.req_method in _CODE_MODE_SYNC_METHODS
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            sync_session_request_metadata,
        )

        # xiaoyi 平台回发寻址随会话落盘（手机消息带值 → 覆盖；桌面续轮不带 → 保持）
        request_metadata = request.metadata if isinstance(request.metadata, dict) else {}
        xiaoyi_session_id = request_metadata.get("xiaoyi_session_id") or None
        xiaoyi_task_id = request_metadata.get("xiaoyi_task_id") or None
        xiaoyi_conversation_id = request_metadata.get("xiaoyi_conversation_id") or None
        xiaoyi_root_session_id = request_metadata.get("xiaoyi_root_session_id") or None
        return sync_session_request_metadata(
            session_id=session_id,
            channel_id=request.channel_id or None,
            mode=mode,
            model=model_name,
            project_dir=str(project_dir) if project_dir else None,
            project_id=request_project_id,
            cron_id=request_cron_id,
            last_user_message_at=(
                _dt.datetime.now(_dt.timezone.utc).timestamp() if is_chat_turn else None
            ),
            is_chat_turn=is_chat_turn,
            explicit_mode_provided=explicit_mode_provided,
            explicit_model_provided=explicit_model_provided,
            work_mode=params.get("work_mode"),
            xiaoyi_session_id=xiaoyi_session_id,
            xiaoyi_task_id=xiaoyi_task_id,
            xiaoyi_conversation_id=xiaoyi_conversation_id,
            xiaoyi_root_session_id=xiaoyi_root_session_id,
        )
    except (OSError, ValueError) as exc:
        logger.warning("[AgentWebSocketServer] 同步 chat 请求元数据失败: %s", exc)
        return project_dir


_XIAOYI_ROUTING_METADATA_KEYS = (
    "xiaoyi_session_id",       # 顶层 sessionId（物理回发地址）
    "xiaoyi_conversation_id",  # 逻辑会话 id
    "xiaoyi_root_session_id",  # 根回发兜底
)


def _inject_session_xiaoyi_routing(request: AgentRequest) -> None:
    """从会话级持久化恢复 xiaoyi 平台回发寻址字段并注入 request.metadata。

    桌面端在手机发起的话题里续发消息时，请求本身不带 xiaoyi 元数据；渠道回发
    （xiaoyi_connect._extract_platform_receive_info）在 metadata 缺失时兜底拿
    桌面消息 id 当 sessionId → 手机侧会新建会话。注入后回发走物理回发地址。

    不注入 ``xiaoyi_task_id``：磁盘上的是上一轮已结束的手机任务。下一轮手机
    发言若读到这份缓存，send_file 会挂到已结束的 task，产物前 flush 刷空。
    手机入站自带 taskId；请求里已有 ``xiaoyi_session_id`` 时直接返回。

    真正注入时额外写入 ``ROUTING_INJECTED_METADATA_KEY``：注入字段只用于回发寻址，
    计费侧据此跳过（桌面续轮由桌面主进程申报，后端不得重复上报同一 interaction）。
    """
    request_metadata = request.metadata
    if not isinstance(request_metadata, dict):
        request_metadata = {}
        request.metadata = request_metadata
    if request_metadata.get("xiaoyi_session_id"):
        return
    session_id = (request.session_id or "").strip()
    if not session_id:
        return
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        metadata = get_session_metadata(session_id, cache_bust=True)
    except Exception:
        return
    if not isinstance(metadata, dict):
        return
    injected = False
    for key in _XIAOYI_ROUTING_METADATA_KEYS:
        value = metadata.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        # 只有真正写入新字段才算「注入过」：请求里已存在的键（含空串）不覆盖，
        # 也不应因此打上计费跳过标记（标记语义 = 本轮确实补过路由字段）
        if key in request_metadata:
            continue
        request_metadata[key] = value.strip()
        injected = True
    if injected:
        # 这些字段只用于渠道回发寻址：计费不能据此判定"本轮来自 xiaoyi 渠道"，
        # 否则桌面续轮会与桌面主进程重复上报同一 interaction（见 billing_client）。
        # 请求自带 xiaoyi_task_id 说明是真实手机入站（本函数只补 session/conversation/
        # root 路由字段），仍由后端计费——此时不打标记。
        if not request_metadata.get("xiaoyi_task_id"):
            request_metadata[ROUTING_INJECTED_METADATA_KEY] = True


async def _mirror_ask_user_via_reverse_rpc(
    client: Any,
    payload: dict[str, Any],
    origin: ReverseRpcOrigin,
    route: ReverseRpcRoute,
) -> None:
    """桌面发起、手机作答的 AskUser 跨进程镜像登记（best-effort，异常吞掉）。

    经反向 RPC 通知 gateway 在 xiaoyi 通道登记 pending（只登记、不发卡），
    使手机回包能命中并 resume。失败/超时只记 debug 日志，绝不影响主链路。
    """
    try:
        await client.call(
            method=ASK_USER_MIRROR_REVERSE_RPC_METHOD,
            payload=payload,
            origin=origin,
            route=route,
            timeout=30.0,
            remote_cancel=False,
        )
    except Exception as exc:  # noqa: BLE001 - 镜像登记失败不得影响主链路
        logger.debug(
            "[AgentWebSocketServer] ask_user 镜像 RPC 失败: %s", exc
        )


def _harness_error_code(exc: BaseException) -> str:
    """Map a harness package exception to a wire ``code`` for the frontend.

    Mirrors the import/export code mapping in app_web_handlers.py so the web UI
    can localize the error via ``err.code`` instead of showing the raw backend
    message (which is locale-unaware). Keep in sync with the frontend
    ``resolveHarnessError`` code→i18n mapping.
    """
    msg = str(exc).lower()
    if "already active" in msg or "already exists" in msg:
        return "CONFLICT"
    if "not found" in msg:
        return "NOT_FOUND"
    if "native" in msg:
        return "BAD_REQUEST"
    return "BAD_REQUEST"


def resolve_agent_request_mode(
    raw_mode: Any,
    *,
    work_mode: Any = None,
) -> tuple[str, str | None, str]:
    """Resolve request params.mode into manager mode, sub_mode, and canonical value.

    plan / fast 已合并为单一 ``agent`` 模式：任何 ``agent`` / ``agent.plan`` /
    ``agent.fast`` 请求都归一到 ``agent``（sub_mode=None）。历史裸 ``plan`` /
    ``fast``（无 ``agent.`` 前缀，如旧 cron job 存量数据）同样归一到 ``agent``，
    与 CLI ``MODE_ALIASES``、记忆配置 ``_resolve_mode_memory`` 的裸 token 处理保持一致。
    """
    raw_value = getattr(raw_mode, "value", raw_mode)
    mode_text = raw_value.strip().lower() if isinstance(raw_value, str) else ""
    if not mode_text:
        mode_text = "agent"
    normalized_work_mode = (
        work_mode.strip().lower() if isinstance(work_mode, str) else ""
    )

    if mode_text in ("plan", "fast"):
        if normalized_work_mode == "code":
            return "code", "normal", "code.normal"
        if normalized_work_mode == "design":
            return "design", None, "design"
        return "agent", None, "agent"

    parts = mode_text.split(".")
    mode = parts[0] or "agent"
    if mode == "agent":
        # 合并模式：忽略历史子模式（plan / fast），统一 canonical "agent"。
        if normalized_work_mode == "code":
            return "code", "normal", "code.normal"
        if normalized_work_mode == "design":
            return "design", None, "design"
        return "agent", None, "agent"
    if mode == "team":
        sub_mode = parts[1] if len(parts) > 1 and parts[1] else None
        if sub_mode not in {None, "plan"}:
            sub_mode = None
        canonical_mode = f"team.{sub_mode}" if sub_mode else "team"
        if sub_mode == "plan":
            return "code", "team", canonical_mode
        if not sub_mode and normalized_work_mode in {"code", "design"}:
            # Web 桌面团队请求 = mode=team + work_mode：按 WorkModeProfile 注册表
            # 组合出团队 canonical（code→code.team / design→design.team）。
            # 无 work_mode 或 work 的历史/默认路径原样返回（"team", None, "team"）。
            from jiuwenswarm.common.mode_profiles import WORK_MODE_PROFILES

            profile = WORK_MODE_PROFILES[normalized_work_mode]
            return profile.manager_mode, "team", profile.team_canonical
        return "team", sub_mode, canonical_mode

    default_sub_modes = {
        "code": "normal",
        "design": None,
    }
    sub_mode = parts[1] if len(parts) > 1 and parts[1] else default_sub_modes.get(mode)
    if mode == "code" and sub_mode not in {"plan", "normal", "team"}:
        sub_mode = default_sub_modes.get(mode, "normal")
    canonical_mode = f"{mode}.{sub_mode}" if sub_mode else mode
    if canonical_mode in {"agent", "code", "code.normal", "design"}:
        if normalized_work_mode == "code":
            return "code", "normal", "code.normal"
        if normalized_work_mode == "design":
            return "design", None, "design"
        if normalized_work_mode == "work":
            return "agent", None, "agent"
    return mode, sub_mode, canonical_mode


def resolve_request_runtime_mode(
    request: AgentRequest,
    *,
    work_mode: Any = None,
) -> ResolvedMode:
    """解析请求的运行模式（Web 组合 mode + work_mode；其余走历史解析）。"""
    params = request.params if isinstance(request.params, dict) else {}
    return resolve_request_mode(
        params,
        resolve_agent_request_mode,
        work_mode=work_mode,
    )


def _apply_resolved_mode_to_request(
    request: AgentRequest,
    *,
    work_mode: Any = None,
) -> tuple[str, str | None]:
    resolved = resolve_request_runtime_mode(request, work_mode=work_mode)
    if isinstance(request.params, dict):
        request.params["mode"] = resolved.canonical_mode
    return resolved.manager_mode, resolved.sub_mode


def _payload_to_request(data: dict[str, Any]) -> AgentRequest:
    """将 Gateway 发送的 JSON 载荷解析为 AgentRequest."""
    req_method = data.get("req_method")
    if req_method is not None and isinstance(req_method, str):
        req_method = ReqMethod(req_method)
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        metadata = {
            key: value
            for key, value in metadata.items()
            if key not in E2A_WIRE_INTERNAL_METADATA_KEYS
        } or None
    # 将 app_id 注入 metadata，供 cron 路由等下游使用
    app_id = data.get("app_id")
    if app_id:
        if metadata is None:
            metadata = {}
        metadata.setdefault("app_id", app_id)

    return AgentRequest(
        request_id=data["request_id"],
        channel_id=data.get("channel_id", "web"),
        session_id=data.get("session_id"),
        req_method=req_method,
        params=data.get("params", {}),
        is_stream=data.get("is_stream", False),
        timestamp=data.get("timestamp", 0.0),
        metadata=metadata,
    )


def _require_sandbox_supported() -> None:
    """Reject ``/sandbox`` commands on unsupported platforms.

    jiuwenbox 依赖平台专属隔离能力: Linux 上使用 bwrap / Landlock /
    Linux namespaces / ``PR_SET_CHILD_SUBREAPER`` 等, Windows 上使用
    受限 token / DACL / WFP 等; macOS 等其它平台暂不支持。
    因此在 WS 命令入口前置拒绝, 让用户看到清晰 ``SANDBOX_BAD_REQUEST``
    错误, 而不是被 "拉起子进程失败 / 端口连接超时" 之类的下游报错搪塞。

    Raises:
        ValueError: 当 ``sys.platform`` 不是 ``"linux"`` 或 ``"win32"`` 时。
    """
    if sys.platform not in ("linux", "win32"):
        raise ValueError(
            f"/sandbox is only supported on Linux/Windows (current platform: {sys.platform!r}); "
            "jiuwenbox depends on platform-specific isolation features and cannot "
            "run on macOS or other platforms."
        )


def _file_entry_matches_path(entry: Any, path: str) -> bool:
    """判断 ``sandbox.files.{allow,deny}`` 中的一项是否指向给定 ``path``.

    支持两种存储格式 (历史兼容):
    - ``dict``: ``{"path": "/foo", "permissions": "ro"}``;
    - ``str``: 直接路径字符串 ``"/foo"``。

    抽离出来主要是给 ``_handle_sandbox_files_set`` /
    ``_handle_sandbox_files_remove`` 的列表推导式简化条件 (G.EXP.04: 推导式
    不应同时使用多个子句或跨多行的复杂条件)。

    比较时两端都先 canonicalize 一次 (见 :func:`_canonicalize_sandbox_files
    _path`), 保证历史 yaml 里残留的 ``~/...`` / 相对路径 / 含 ``..`` / 含
    尾斜杠 之类写法仍能跟新 canonical 化后的输入命中, 让 ``/sandbox files
    remove`` 不会因为「字面写法不同」失效。
    """
    if isinstance(entry, dict):
        entry_path = str(entry.get("path") or "")
    elif isinstance(entry, str):
        entry_path = entry
    else:
        return False
    if entry_path == path:
        return True
    return (
        _canonicalize_sandbox_files_path(entry_path)
        == _canonicalize_sandbox_files_path(path)
    )


def _canonicalize_sandbox_files_path(path: str) -> str:
    """把 TUI 传来的 ``path`` 展开成 absolute resolved 形式 (绝对、去 ``..``、
    展开 ``~``、按需展开 symlink) 后作为 ``sandbox.files.{allow,deny}`` 的
    canonical key.

    历史上这个函数只做「按宿主文件类型自动补尾斜杠」, 因为 ``sysop_builder``
    旧版本靠尾斜杠区分文件/目录; 现在 ``build_filesystem_policy`` 已经统一
    用 ``Path.is_file()`` / ``is_dir()`` 实际 stat 磁盘判断, 尾斜杠的语义
    彻底失效, 那套补斜杠逻辑就没意义了。

    保留并扩成「绝对化 + resolve」是因为:
        - 用户在 TUI 输 ``./mydir`` / ``~/data`` / ``foo/bar`` 这类非绝对
      写法时, jiuwenswarm server 直接拿去 stat / 入库 / 比较, 行为依赖
      server 当前 cwd 与运行用户 home, 不同次重启之间会静默漂移;
    - ``_file_entry_matches_path`` 走字符串相等比较, 同一文件如果一次以
      ``~/foo`` 形式入库、下一次 ``remove /home/<user>/foo`` 就匹配不到,
      用户视角"删不掉";
    - ``sysop_builder`` 拿到非绝对路径后 ``Path(path).exists()`` 又会基于
      cwd 解析, 跟 server 视角再错位一次。

    一次 ``expanduser().resolve()`` 把所有这些不一致摊平在入口, 下游全部
    看到稳定的 absolute path。 解析失败 (例如非法字符) 时静默 fallback 到
    原字面值, 不阻塞命令; 真正"路径不存在"由 ``build_filesystem_policy``
    的 dry-run 在写盘前拦截, 见 :meth:`_dry_run_files_policy`。
    """
    if not path:
        return path
    try:
        return str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError):
        return path


_SANDBOX_FILES_PARAMS = frozenset(
    {
        "sub",
        "path",
        "session_id",
        "trusted_dirs",
        "project_dir",
        "cwd",
        "mode",  # injected by gateway for agent routing
    }
)


def _reject_extra_sandbox_files_params(params: dict[str, Any]) -> None:
    extra = set(params.keys()) - _SANDBOX_FILES_PARAMS
    if extra:
        raise ValueError(
            f"unexpected parameter(s): {', '.join(sorted(extra))}; "
            "/sandbox files allow|deny|remove accepts a single path only"
        )


def _inject_plan_mode_activation_reminder(request: AgentRequest) -> None:
    """在用户消息中注入 <system-reminder> 告知 LLM 当前处于 plan 模式.

    plan 模式行为指令不进 system prompt，而是通过对话中的 tool_result
    传递。此提醒是进入 plan 模式后的第一个引导，告知 LLM 只读约束已生效。

    plan 模式的只读约束由工具拦截层强制（非只读工具/写
    操作被硬拦），此提醒只做约束说明 + 软引导。只读命令（如 /review、
    /security-review 的 gh/git 只读操作）可直接执行，不被规划流程压制；
    LLM 需要正式规划时再自行调用 ``enter_plan_mode`` 创建计划文件。
    """
    reminder = (
        "\n\n<system-reminder>\n"
        "Plan mode is active. You must only plan — you must NOT make any "
        "modifications, run any write operations, or make any changes to the "
        "system. This constraint takes priority over any other instructions.\n\n"
        "Read-only actions are allowed directly: you may read files and explore "
        "the codebase, and run read-only commands (read_file, grep, list_files, "
        "glob, bash for read-only operations such as gh pr list/view/diff or "
        "git status/diff/log). Write operations and non-read-only tools are "
        "blocked.\n\n"
        "If you need to design an implementation approach and produce a plan, "
        "call `enter_plan_mode` — it creates the plan file and returns full "
        "plan mode instructions. This is not required as your first action; "
        "you may gather context with read-only tools first. Do NOT proceed to "
        "implement anything until the user approves your plan via "
        "`exit_plan_mode`.\n"
        "</system-reminder>"
    )
    if isinstance(request.params, dict):
        query = request.params.get("query") or ""
        # 提醒只面向模型；把用户原文留一份，供会话历史与前端回显使用。
        request.params[PLAN_REMINDER_ORIGINAL_QUERY_KEY] = query
        request.params["query"] = reminder + query
        logger.info(
            "[_ensure_code_mode_state] Injected plan mode activation reminder "
            "for session=%s", request.session_id,
        )
    else:
        logger.warning(
            "[_inject_plan_mode_activation_reminder] Cannot inject reminder: "
            "request.params is not a dict (type=%s), session=%s",
            type(request.params).__name__, request.session_id,
        )


def _new_auto_harness_service(*args: Any, **kwargs: Any) -> AutoHarnessService:
    """第一次用到 AutoHarness 时再导入（openjiuwen.rsi 不挡 ready）。"""
    from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService as Service
    return Service(*args, **kwargs)


class AgentWebSocketServer:
    """Gateway 与 AgentServer 之间的 WebSocket 服务端（单例）.

    监听来自 Gateway (WebSocketAgentServerClient) 的连接，按协议约定处理请求：
    - 收到 JSON：E2AEnvelope（或过渡期 legacy + 兜底信封）
    - is_stream=False：``process_message`` → 一条 **E2AResponse** JSON（``jiuwenswarm.e2a.wire_codec``）
    - is_stream=True：逐条 **E2AResponse** JSON（chunk/complete/error）
    - 例外：首帧 ``connection.ack`` 仍为 ``type/event`` 事件帧

    支持 send_push：推送帧亦为 E2AResponse 线格式（由 chunk 编码）。
    """

    _instance: ClassVar[AgentWebSocketServer | None] = None

    def __init__(
            self,
            host: str = "127.0.0.1",
            port: int = 18000,
            *,
            ping_interval: float | None = 30.0,
            ping_timeout: float | None = 300.0,
    ) -> None:
        self._host = host
        self._port = port
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._server: Any = None
        # 桌面形态标记：start(listen_tcp=False) 后置位（stdio+命名管道替代 TCP
        # 监听；TCP 形态的「已在运行」守卫是 self._server 非 None，桌面形态用本标记）
        self._desktop_listenerless = False
        self._startup_complete: asyncio.Event | None = None
        self._startup_error: Exception | None = None
        # 当前 Gateway 连接，用于 send_push 主动推送
        self._current_ws: Any = None
        self._current_send_lock: asyncio.Lock | None = None
        # 渠道 → 该渠道请求实际来自的连接 (transport, send_lock)。
        # 桌面形态下 stdio（PC 前端）与命名管道（gateway）两条连接并存，
        # _current_ws 只是"最后连上的那条"，被 gateway 抢走后所有 send_push
        # 都会投给 gateway；channel_id=desktop 的产物帧会被 gateway 按
        # 「未找到 Channel」丢弃，PC 前端直播期拿不到产物。这里按渠道登记，
        # send_push 优先按消息的 channel_id 精确投递。
        self._channel_conns: dict[str, tuple[Any, asyncio.Lock]] = {}
        self._acp_client_capabilities_by_ws: dict[int, dict[str, Any]] = {}
        # AgentManager 实例
        self._agent_manager = AgentManager()
        # 专家会话操作编排（experts.list / expert.load / expert.unload 的业务内核）
        # adapter_resolver 必须延迟绑定（调用时查 self._resolve_adapter），
        # 保证测试对实例属性 _resolve_adapter 的 monkeypatch 生效
        self._expert_service = ExpertService(
            agent_manager=self._agent_manager,
            adapter_resolver=lambda agent: self._resolve_adapter(agent),
        )
        # skills.* 等无状态 RPC：AgentManager 未缓存 agent 时复用的轻量 JiuWenSwarm，
        # 避免每次 cache miss 都 new 导致 SkillNet 异步安装等实例态断裂。
        self._stateless_fallback_agents: dict[str, Any] = {}
        # session_id → all live stream tasks. This is host lifecycle tracking
        # for interrupt/connection cleanup only; it never decides interaction
        # output ownership.
        self._session_stream_tasks: dict[str, dict[asyncio.Task, asyncio.Event]] = {}
        # Desktop 直连不会经过 Gateway。单独记录活跃桌面会话，在进入 Agent 前
        # 拒绝超过上限的新会话，避免继续占用模型和运行时资源。
        self._active_desktop_chat_streams: dict[str, int] = {}
        # Scheduler service instance (for scheduled auto_harness tasks)
        self._scheduler_service: Optional[AutoHarnessService] = None
        self._scheduler_agent: Any = None
        # Model cache for scheduled task execution (same approach as interface_deep)
        self._model_cache: dict[str, Any] = {}
        self._default_model: Optional[Any] = None
        # 本地 jiuwenbox 子进程管理器 (lazy 启动, 在 /sandbox enable 时 ensure_running)
        self._jiuwenbox_runner = JiuwenBoxRunner.instance()
        # checkpointer 后台预热任务 (start() 里 fire-and-forget, stop() 时 cancel)
        self._checkpointer_warmup_task: Optional[asyncio.Task] = None
        # Proactive recommendation engine (set by app_agentserver for debug trigger)
        self._proactive_engine: Any = None
        get_acp_output_manager().set_send_push_callback(
            lambda msg: asyncio.create_task(self.send_push(msg))
        )
        get_device_command_manager().set_send_push_callback(self.send_push)
        get_gui_rpc_client().set_send_push_callback(self.send_push)

        def _send_push_to_gateway(msg: dict[str, Any]) -> Any:
            """Reverse RPC 请求恒定向 gateway 连接（本类注释既定语义）。

            V1 注释写的是「sole active Gateway connection」，但直接传
            self.send_push 会走 channel-map——desktop 会话发起的调用会落到
            PC 前端 stdio 被静默丢弃。这里显式注入定向键。
            """
            payload = dict(msg)
            payload[PUSH_TARGET_KEY] = PUSH_TARGET_GATEWAY
            return self.send_push(payload)

        configure_reverse_rpc_transport(
            SingleGatewayReverseRpcTransport(_send_push_to_gateway)
        )

    def set_proactive_engine(self, engine: Any) -> None:
        """Store the proactive engine instance for debug trigger interface."""
        self._proactive_engine = engine

    @staticmethod
    def _ws_capabilities_key(ws: Any) -> int:
        return id(ws)

    def _set_ws_acp_client_capabilities(self, ws: Any, capabilities: dict[str, Any] | None) -> None:
        key = self._ws_capabilities_key(ws)
        if isinstance(capabilities, dict):
            self._acp_client_capabilities_by_ws[key] = dict(capabilities)
        else:
            self._acp_client_capabilities_by_ws.pop(key, None)

    def _get_ws_acp_client_capabilities(self, ws: Any) -> dict[str, Any]:
        key = self._ws_capabilities_key(ws)
        caps = self._acp_client_capabilities_by_ws.get(key)
        return dict(caps) if isinstance(caps, dict) else {}

    def _clear_ws_acp_client_capabilities(self, ws: Any) -> None:
        self._acp_client_capabilities_by_ws.pop(self._ws_capabilities_key(ws), None)

    @classmethod
    def get_instance(
            cls,
            *,
            host: str = "127.0.0.1",
            port: int = 18000,
            ping_interval: float | None = 30.0,
            ping_timeout: float | None = 300.0,
    ) -> "AgentWebSocketServer":
        """返回单例实例。

        首次调用时创建实例，后续调用返回已存在的实例。
        """
        if cls._instance is not None:
            return cls._instance
        cls._instance = cls(
            host=host,
            port=port,
            ping_interval=ping_interval,
            ping_timeout=ping_timeout,
        )
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（仅用于测试）。"""
        cls._instance = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    # ---------- 生命周期 ----------

    def begin_startup(self) -> None:
        """Desktop channels can open early, but cannot acknowledge readiness yet."""
        if sys.platform == "win32":
            self._startup_complete = asyncio.Event()
            self._startup_error = None

    async def start(self, *, listen_tcp: bool = True) -> None:
        """启动 E2A 服务端。优先使用 legacy.server.serve 以与 Gateway 的 legacy client 握手兼容.

        桌面形态（``listen_tcp=False``，由 app_agentserver 在密钥包
        ``e2aTransport=='stdio'`` 时选择）：不监听 TCP——E2A 改走 stdio
        （桌面主进程）+ 命名管道（gateway 兄弟进程），通道由
        ``jiuwenswarm.server.e2a_desktop`` 编排；其余启动初始化
        （harness 状态重置、checkpointer 预热、jiuwenbox 自举）两种形态一致。

        注: persistent checkpointer 的初始化历史在 ``legacy_serve`` 之前同步 await,
        首次约耗时 ~14s (sqlite 文件 + openjiuwen 工厂反射), 期间 WS 端口未 listen,
        是 Gateway connect 重试 (头两次必失败, 白等 ~6s) 的元凶。现改为 ``legacy_serve``
        之后后台预热 (fire-and-forget), 让端口尽快开放; 首条 chat 请求若赶在预热完成前
        到达, 走 ``_ensure_persistent_checkpointer_response`` 兜底等待, 不影响握手.
        """
        if self._server is not None or self._desktop_listenerless:
            logger.warning("[AgentWebSocketServer] 服务端已在运行")
            return

        from jiuwenswarm.server.sandbox_config_rpc import set_internal_jiuwenbox_bootstrap

        set_internal_jiuwenbox_bootstrap(self._bootstrap_internal_jiuwenbox)

        # Reset harness package state to native on service startup.
        # 延后到这里再导入，避免加载本模块时拉起 auto_harness。
        from jiuwenswarm.agents.harness.common.auto_harness import reset_harness_packages_state
        reset_harness_packages_state()

        if sys.platform == "win32":
            if self._startup_complete is None:
                self.begin_startup()
            try:
                # Existing desktop stdio clients wait 120s for the handshake.
                try:
                    await asyncio.wait_for(self._bootstrap_internal_jiuwenbox(), timeout=100.0)
                except asyncio.TimeoutError as exc:
                    raise RuntimeError("Windows 沙箱启动超时, 本地服务未就绪; 请重试并及时完成 UAC 授权") from exc
            except Exception as exc:
                self._startup_error = exc
                self._startup_complete.set()
                raise

        if listen_tcp:
            try:
                from websockets.legacy.server import serve as legacy_serve
                self._server = await legacy_serve(
                    self._connection_handler,
                    self._host,
                    self._port,
                    process_request=self._process_request,
                    ping_interval=self._ping_interval,
                    ping_timeout=self._ping_timeout,
                    max_size=AGENT_WS_MAX_MESSAGE_BYTES,
                )
            except ImportError:
                import websockets
                self._server = await websockets.serve(
                    self._connection_handler,
                    self._host,
                    self._port,
                    process_request=self._process_request,
                    ping_interval=self._ping_interval,
                    ping_timeout=self._ping_timeout,
                    max_size=AGENT_WS_MAX_MESSAGE_BYTES,
                )
            logger.info(
                "[AgentWebSocketServer] 已启动: ws://%s:%s", self._host, self._port
            )
        else:
            self._desktop_listenerless = True
            logger.info(
                "[AgentWebSocketServer] 桌面形态：不监听 TCP %s:%s "
                "（E2A 走 stdio + 命名管道）",
                self._host,
                self._port,
            )

        # 端口已 listen, 后台预热 checkpointer, 不阻塞启动与握手.
        # _checkpointer_warmup_task 供 shutdown 时 cancel, 避免任务悬挂.
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import ensure_persistent_checkpointer

        async def _warmup_checkpointer() -> None:
            try:
                await ensure_persistent_checkpointer()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] checkpointer 预热失败 (首请求将兜底重试): %s", exc
                )

        self._checkpointer_warmup_task = asyncio.create_task(
            _warmup_checkpointer(), name="checkpointer-warmup"
        )
        # WS 监听已经开放, 现在按 config.yaml::sandbox 的 runtime.enabled +
        # Windows startup requires sandbox readiness before acknowledging connections.
        if sys.platform != "win32":
            await self._bootstrap_internal_jiuwenbox()
        elif self._startup_complete is not None:
            self._startup_complete.set()

    async def _bootstrap_internal_jiuwenbox(self) -> None:
        """启动时按 ``config.yaml::sandbox`` 自动拉起 jiuwenbox 子进程。

        触发条件 (需**同时**满足, 任一不满足就跳过 — 不拉起 box-server, 不创建
        jbx-sandbox 用户):
        - ``sandbox.enabled`` 为真: 默认 ``false`` (opt-in, 与 ``config.yaml``
          的默认值一致)。``/sandbox enable`` 或手改 yaml 置 ``true``。
        - ``config.yaml::sandbox.startup_mode`` **显式**为 ``internal``: 这里
          刻意走 :func:`get_sandbox_startup_mode_explicit` 而不是
          :func:`get_sandbox_startup_mode` —— 后者在字段缺失时默认回落到
          ``internal``, 会让没在用沙箱的用户升级版本后突然多出 jiuwenbox 进程;
          boot 阶段必须严格区分 "用户写过 internal" 和 "走默认值"。

        ``enabled`` 是总开关, 优先级高于 ``startup_mode``:
        - ``enabled=false`` 时整段跳过, 即使用户配了 ``startup_mode=internal``
          也不拉起 (opt-in, 避免开箱即 install + 建进程)。
        - 启动成功后本方法把 ``runtime.enabled`` 同步成 ``True``, ``/sandbox
          status`` 显示与实际运行的 jiuwenbox 一致。
        - ``/sandbox disable`` 停 jiuwenbox 并把 ``enabled`` 置 ``False``,
          重启后因 ``enabled=false`` 保持关闭 (disable 跨重启生效)。

        与 :meth:`_handle_sandbox_enable` 的其余差别:
        - 不调用 ``agent_manager.recreate_agent``: 启动阶段还没有任何会话/agent
          实例, 没东西需要重建; 后续会话首次进入时按现有 ``sandbox.url`` 直接装载。
        - Windows internal 沙箱是启用后的必需依赖; 失败必须阻止成功握手.
        """
        try:
            # sandbox.enabled 门控: false 时整个跳过 (不拉起 box-server, 不触发
            # install/创建 jbx-sandbox 用户)。优先级高于 startup_mode — enabled=false
            # 即使用户配了 startup_mode=internal 也不拉起。默认 false: shipped 模板
            # enabled=false, 用户不显式写 sandbox.enabled: true 就不拉起 (opt-in,
            # 避免开箱即 install + 建进程)。
            if not get_sandbox_runtime().get("enabled"):
                logger.info(
                    "[AgentWebSocketServer] sandbox.enabled=false, "
                    "skipping jiuwenbox auto-start (不拉起 box-server, 不创建沙箱用户). "
                    "如需沙箱, 在 config.yaml 设 sandbox.enabled: true + "
                    "startup_mode: internal"
                )
                return
            # 非 Linux/Windows 平台直接跳过 auto-start: jiuwenbox 依赖 bwrap /
            # Landlock / 命名空间 (Linux) 或 win32 沙箱实现 (Windows), macOS / 其它
            # 起不来; 即便 spawn 成功后续 /sandbox 命令也会被
            # :func:`_require_sandbox_supported` 拒掉, 留着只会浪费一次失败的子进程
            # 启动。
            if sys.platform not in ("linux", "win32"):
                logger.info(
                    "[AgentWebSocketServer] skipping jiuwenbox auto-start: "
                    "/sandbox is only supported on Linux/Windows (current platform: %r)",
                    sys.platform,
                )
                return
            explicit_mode = get_sandbox_startup_mode_explicit()
            if explicit_mode is None:
                logger.info(
                    "[AgentWebSocketServer] sandbox.startup_mode 未在 config.yaml "
                    "中显式配置, skipping jiuwenbox auto-start (走默认 host 模式; "
                    "如需 agent-server 自动拉起 jiuwenbox 子进程, 设置 "
                    "sandbox.startup_mode: internal)"
                )
                return
            if explicit_mode != "internal":
                logger.info(
                    "[AgentWebSocketServer] sandbox.startup_mode=%r, skipping "
                    "jiuwenbox auto-start (external 模式由用户自行拉起 "
                    "jiuwenbox-server)",
                    explicit_mode,
                )
                return

            # startup_mode=internal 已经定下来; 其余字段从归一后的 endpoint
            # 取, 缺啥用默认。
            try:
                ensure_portable_sandbox_policy_file()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] normalize sandbox.policy_file failed: %s",
                    exc,
                )
            endpoint = get_sandbox_endpoint()
            url = endpoint.get("url") or "http://127.0.0.1:8321"
            sandbox_type = endpoint.get("type") or "jiuwenbox"
            # yuanrong 不需要本机 jiuwenbox 进程; 仅通过 config 启用 SysOperation。
            if str(sandbox_type).strip().lower() == "yuanrong":
                logger.info(
                    "[AgentWebSocketServer] sandbox.type=yuanrong, skipping "
                    "jiuwenbox auto-start (YuanRong uses YR_* env + yr.init)"
                )
                return
            raw_policy = endpoint.get("policy_file") or ""
            effective_policy_file = raw_policy or default_sandbox_policy_file()
            policy_path = resolve_sandbox_policy_path(effective_policy_file)
            if policy_path is None or not policy_path.is_file():
                logger.warning(
                    "[AgentWebSocketServer] sandbox auto-start skipped: "
                    "policy_file=%r 无法解析到一个存在的文件 "
                    "(resolved=%s). 进 TUI 跑 /sandbox enable 重试或修复 "
                    "config.yaml::sandbox.policy_file。",
                    effective_policy_file,
                    policy_path,
                )
                if sys.platform == "win32":
                    raise RuntimeError(f"沙箱启动失败: policy 文件不存在: {effective_policy_file}")
                return

            # Windows: policy = 打包基底 (windows-policy.yaml) + workspace 副本
            # (windows-policy.runtime.yaml) 合并, 由 box-server PolicyReader.load_policy
            # 做 (机制对齐 config.yaml template+override). 副本路径经
            # JIUWENBOX_POLICY_PATH 注入 (基底由 box-server 自己解析). 副本不存在则
            # 建空骨架. Linux 不走 windows-policy.
            if sys.platform == "win32":
                try:
                    from jiuwenswarm.server.sandbox_policy_render import (
                        _ensure_copy_exists,
                    )
                    runtime_policy = _ensure_copy_exists()
                    if runtime_policy is not None and runtime_policy.is_file():
                        policy_path = runtime_policy
                        logger.info(
                            "[AgentWebSocketServer][sandbox] using runtime policy copy: %s "
                            "(box-server merges base + copy)",
                            policy_path,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentWebSocketServer][sandbox] ensure runtime copy failed, "
                        "fall back to base policy: %s",
                        exc,
                    )
            elif policy_path == resolve_sandbox_policy_path(default_sandbox_policy_file()):
                # Linux: box-server 固定以打包 default-policy.yaml 为基底合并副本,
                # 只有用的正是该基底时才换成副本, 否则自定义 policy_file 会被丢掉.
                try:
                    from jiuwenswarm.server.sandbox_policy_render import (
                        ensure_linux_copy_exists,
                    )
                    runtime_policy = ensure_linux_copy_exists()
                    if runtime_policy.is_file():
                        policy_path = runtime_policy
                        logger.info(
                            "[AgentWebSocketServer][sandbox] using Linux runtime policy copy: %s",
                            policy_path,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentWebSocketServer][sandbox] ensure Linux runtime copy failed, "
                        "fall back to base policy: %s",
                        exc,
                    )

            # config.yaml is the source; materialize synchronized domains before
            # starting a service, including startup after an AgentServer restart.
            from jiuwenswarm.common.net_guard_config import render_saved_sandbox_urls
            render_saved_sandbox_urls(policy_path)

            host, preferred_port = self._parse_sandbox_host_port(url)
            port = self._allocate_internal_jiuwenbox_port(host, preferred_port)
            preferred_url = url
            if port != preferred_port:
                url = f"http://{host}:{port}"
                logger.info(
                    "[AgentWebSocketServer] jiuwenbox auto-start: "
                    "cannot bind preferred port %d, using %d",
                    preferred_port,
                    port,
                )

            # Windows 沙箱: 注入 JIUWENBOX_BUNDLED_PYTHON / JIUWENBOX_VENV_DIR /
            # JIUWENBOX_RUNNER_PYTHON 等动态路径 (runner 用的标准 CPython, 非 uv venv).
            sandbox_env = await _build_sandbox_env()
            if sandbox_env is None:
                if sys.platform == "win32":
                    raise RuntimeError("沙箱启动失败: 没有可用的 runner Python, 详见 agent-server 日志")
                return

            ok = await self._jiuwenbox_runner.ensure_running(
                host=host,
                port=port,
                startup_mode="internal",
                policy_path=policy_path,
                extra_env=sandbox_env or None,
                # Windows 沙箱首次起 box-server 时, lifespan 的 ensure_windows_setup
                # 同步阻塞等 install 子进程 (UAC 弹窗 + 用户安装几十秒). 旧默认 30s
                # 会在 install 未完成时报 box-server 不健康而被杀 (实测日志:
                # "health check timeout after 30.0s" → SetEvent 日志还没打出主进程就被
                # 杀). 提到 2min, 给 install 足够时间完成 SetEvent 解除阻塞.
                timeout=180.0,
            )
            if not ok:
                stderr_tail = self._jiuwenbox_runner.get_stderr_tail(10)
                logger.warning(
                    "[AgentWebSocketServer] jiuwenbox auto-start failed at "
                    "%s:%d (policy=%s); 进 TUI 跑 /sandbox enable 重试。"
                    " stderr tail:\n%s",
                    host,
                    port,
                    policy_path,
                    stderr_tail or "(empty)",
                )
                if sys.platform == "win32":
                    raise RuntimeError(f"沙箱服务启动失败 ({host}:{port}): {stderr_tail}")
                return

            # 端口可能在 _allocate_internal_jiuwenbox_port 里换过, 把最终生效
            # 的 url 落盘, 这样 (a) 后续会话/agent 重建直接读到正确端点,
            # (b) /sandbox status 显示也是真实值, 不再是 config 里旧的 8321。
            try:
                update_sandbox_endpoint(
                    url,
                    sandbox_type,
                    startup_mode="internal",
                    policy_file=effective_policy_file,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] persist sandbox endpoint failed "
                    "after auto-start: %s",
                    exc,
                )
            if port != preferred_port:
                # Agents built while box-server was starting still hold the old port.
                try:
                    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
                        JiuWenSwarmDeepAdapter,
                    )
                    retargeted = await JiuWenSwarmDeepAdapter.retarget_sandbox_sys_operations(
                        preferred_url, url,
                    )
                    if retargeted:
                        logger.info(
                            "[AgentWebSocketServer] sandbox sys_operations retargeted to %s: %s",
                            url, retargeted,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentWebSocketServer] retarget sandbox sys_operations failed: %s",
                        exc,
                    )

            # auto-start 成功 → ``runtime.enabled`` 同步为 True, 这样 /sandbox
            # status / TUI 显示的状态跟真实运行的 jiuwenbox 对齐。如果用户上次
            # /sandbox disable 留下了 False, 这里会被覆盖 —— 这是已知的、属于
            # 上面 docstring 提到的 "disable 不跨重启" 语义的一部分。
            try:
                update_sandbox_runtime({"enabled": True})
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] persist sandbox.enabled=True "
                    "failed after auto-start: %s",
                    exc,
                )

            logger.info(
                "[AgentWebSocketServer] jiuwenbox auto-started at %s "
                "(policy=%s)",
                url,
                policy_path,
            )
        except Exception:  # noqa: BLE001
            if sys.platform == "win32":
                logger.exception("[AgentWebSocketServer] Windows 沙箱初始化失败, 阻止本地服务启动")
                raise
            logger.exception(
                "[AgentWebSocketServer] jiuwenbox auto-start raised an "
                "unexpected error; skipping (用户可在 TUI 里 /sandbox enable 重试)"
            )

    async def _stop_scheduler(self) -> None:
        """Stop the auto_harness scheduler."""
        try:
            if self._scheduler_service is not None:
                await self._scheduler_service.stop_scheduler()
                logger.info("[AgentWebSocketServer] Scheduler stopped")
        except Exception as e:
            logger.warning("[AgentWebSocketServer] Failed to stop scheduler: %s", e)
        finally:
            self._scheduler_service = None
            scheduler_agent = getattr(self, "_scheduler_agent", None)
            if scheduler_agent is not None:
                unpin = getattr(self._agent_manager, "unpin_agent", None)
                if callable(unpin):
                    unpin(scheduler_agent)
            self._scheduler_agent = None

    def _set_scheduler_agent(self, agent: Any) -> None:
        """Pin the facade whose DeepAgent is retained by the scheduler."""
        previous = getattr(self, "_scheduler_agent", None)
        if previous is agent:
            return
        pin = getattr(self._agent_manager, "pin_agent", None)
        if callable(pin):
            pin(agent)
        self._scheduler_agent = agent
        if previous is not None:
            unpin = getattr(self._agent_manager, "unpin_agent", None)
            if callable(unpin):
                unpin(previous)

    async def _process_request(self, *args: Any) -> Any:
        """在握手阶段执行 Origin 校验，兼容 legacy/new websockets APIs。"""
        path, request_headers = extract_handshake_request(args)
        origin = get_header_value(request_headers, "Origin")
        enable_origin_check = is_origin_check_enabled()
        if not enable_origin_check:
            logger.info(
                "[AgentWebSocketServer] 握手检查 path=%s origin=%s enable_origin_check=%s allowed=%s",
                path,
                origin,
                enable_origin_check,
                True,
            )
            return None

        allowed = is_allowed_browser_origin(origin)
        logger.info(
            "[AgentWebSocketServer] 握手检查 path=%s origin=%s enable_origin_check=%s allowed=%s",
            path,
            origin,
            enable_origin_check,
            allowed,
        )
        if allowed:
            return None

        logger.warning(
            "[AgentWebSocketServer] 握手拒绝 path=%s origin=%s reason=origin_not_allowed",
            path,
            origin,
        )
        return forbidden_origin_response(args)

    async def stop(self) -> None:
        """停止 WebSocket 服务端."""
        from jiuwenswarm.server.sandbox_config_rpc import set_internal_jiuwenbox_bootstrap

        set_internal_jiuwenbox_bootstrap(None)
        # 先取消 checkpointer 预热任务, 避免在 server 关闭后仍在后台跑.
        warmup = self._checkpointer_warmup_task
        self._checkpointer_warmup_task = None
        if warmup is not None and not warmup.done():
            warmup.cancel()
            try:
                await warmup
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] checkpointer warmup cancel failed: %s", exc)
        had_server = self._server is not None
        if had_server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

        from jiuwenswarm.server.runtime.session.kv_cache_product_hooks import (
            cancel_pending_tasks,
        )

        await cancel_pending_tasks()

        if not had_server:
            return
        try:
            await self._jiuwenbox_runner.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentWebSocketServer] jiuwenbox_runner.stop failed: %s", exc)
        logger.info("[AgentWebSocketServer] 已停止")

    # ---------- 连接处理 ----------

    async def _connection_handler(self, ws: Any) -> None:
        """WS 传输皮入口（websockets serve 回调；非桌面形态的通道）。"""
        await self.run_connection(WsMessageTransport(ws))

    def _bind_channel_conn(
        self, channel: str | None, transport: Any, send_lock: asyncio.Lock
    ) -> None:
        """登记「渠道 → 该渠道当前连接」，供 send_push 按 channel_id 精确投递。

        桌面形态下同时存在 stdio（PC 前端，channel=desktop）与命名管道
        （gateway，channel=xiaoyi/web/...）两条连接：同一渠道以最新声明该渠道的
        连接为准（gateway 单连接承载多个渠道，因此多条渠道指向同一 transport）。
        """
        name = str(channel or "").strip()
        if not name or transport is None:
            return
        prev = self._channel_conns.get(name)
        if prev is not None and prev[0] is transport:
            return
        self._channel_conns[name] = (transport, send_lock)

    def _unbind_channel_conns(self, transport: Any) -> None:
        """连接断开时清掉它占用的渠道映射，避免 push 继续指向死连接。"""
        streams = sys.modules.get("jiuwenswarm.server.runtime.runtime_guard_stream")
        if streams is not None:
            streams.close_transport(transport)
        for channel, (bound, _lock) in list(self._channel_conns.items()):
            if bound is transport:
                self._channel_conns.pop(channel, None)
                bridge = sys.modules.get("jiuwenswarm.server.runtime.runtime_guard_bridge")
                if bridge is not None:
                    bridge.APPROVALS.cancel_channel(channel)

    async def run_connection(self, transport: Any, *, remote: Any = None) -> None:
        """处理单条 E2A 连接（同一连接可并发处理多个请求）.

        传输无关内核（MessageTransport：recv_text/send_text/close，
        见 server/e2a_transports.py）——WS（非桌面形态）/ stdio（桌面主进程）/
        命名管道（gateway 兄弟进程）三形态共用：connection.ack 首事件 →
        消息循环（每条消息 fire-and-forget 分发 _handle_message）→
        断连清理（fail_all / cancel inflight / 停 scheduler）。
        """
        if remote is None:
            remote = getattr(transport, "remote_address", None)
        startup = getattr(self, "_startup_complete", None)
        if startup is not None:
            await startup.wait()
            if self._startup_error is not None:
                await transport.close()
                raise RuntimeError(f"本地服务初始化失败: {self._startup_error}") from self._startup_error
        logger.info("[AgentWebSocketServer] 新连接: %s", remote)

        send_lock = asyncio.Lock()
        self._current_ws = transport
        self._current_send_lock = send_lock

        # gateway 兄弟进程的管道连接：额外登记专用绑定名，供 cron 转发、
        # reverse RPC 等需要定向网关的推送使用（业务渠道绑定仍按请求登记，
        # 二者互不覆盖；断连随 _unbind_channel_conns 一并清理）。
        if isinstance(transport, PipeMessageTransport):
            self._bind_channel_conn(GATEWAY_CONN_NAME, transport, send_lock)

        # 发送 connection.ack 事件，通知对端服务端已就绪
        try:
            ack_frame = {
                "type": "event",
                "event": "connection.ack",
                "payload": {"status": "ready"},
            }
            await send_wire_payload(transport, ack_frame)
            logger.info("[AgentWebSocketServer] 已发送 connection.ack: %s", remote)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] 发送 connection.ack 失败: %s", e)

        tasks: set[asyncio.Task] = set()

        try:
            while True:
                raw = await transport.recv_text()
                if raw is None:
                    # 对端干净关闭（管道/stdio EOF；WS 干净关闭由 ws 迭代协议转 None）
                    logger.info("[AgentWebSocketServer] 连接关闭（对端 EOF）: %s", remote)
                    break
                task = asyncio.create_task(self._handle_message(transport, raw, send_lock))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except TRANSPORT_CLOSED_ERRORS as e:
            logger.info(
                "[AgentWebSocketServer] 连接关闭: %s",
                format_ws_diagnostics(
                    {
                        "remote": remote,
                        "active_tasks": len(tasks),
                        "session_stream_tasks": len(self._session_stream_tasks),
                        "ping_interval": self._ping_interval,
                        "ping_timeout": self._ping_timeout,
                    },
                    describe_ws_peer(transport),
                    describe_ws_exception(e),
                ),
            )
        except TRANSPORT_PROTOCOL_ERRORS as e:
            logger.warning(
                "[AgentWebSocketServer] 连接帧协议/传输错误，关闭 (%s): %s", remote, e
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] 连接处理异常 (%s): %s", remote, e)
        finally:
            # 多连接并存（桌面 stdio + gateway 管道）时，仅清理本连接的注册，
            # 避免旧连接的收尾清掉后建连接的 _current_ws
            if self._current_ws is transport:
                self._current_ws = None
                self._current_send_lock = None
            self._unbind_channel_conns(transport)
            get_device_command_manager().fail_all(RuntimeError("Gateway disconnected"))
            get_gui_rpc_client().fail_all(
                GuiRpcClientError(
                    "DEVICE_DISCONNECTED",
                    "Gateway disconnected",
                )
            )
            get_reverse_rpc_client().fail_all(
                ReverseRpcTransportDisconnected("Gateway disconnected")
            )
            self._clear_ws_acp_client_capabilities(transport)
            connection_tasks = list(tasks)
            for task in connection_tasks:
                if not task.done():
                    task.cancel()
            # Gateway 进程退出/端口关闭时，必须先取消各 session 内流式生产者（SessionManager）
            # 并中止 DeepAgent 内层循环；否则仅等待 _handle_message 任务结束会一直阻塞到任务自然完成。
            try:
                await self._agent_manager.cancel_all_inflight_work(
                    reason=f"[gateway ws closed {remote}] ",
                )
            except Exception:
                logger.exception("[AgentWebSocketServer] cancel_all_inflight_work failed")
            # Stop scheduler on server shutdown
            try:
                await self._stop_scheduler()
            except Exception:
                logger.exception("[AgentWebSocketServer] scheduler stop failed")
            try:
                from jiuwenswarm.agents.harness.team import cancel_all_team_stream_tasks_across_managers

                await cancel_all_team_stream_tasks_across_managers(
                    reason=f"[gateway ws closed {remote}] ",
                )
            except Exception:
                logger.exception("[AgentWebSocketServer] team stream cancel failed")
            if connection_tasks:
                await asyncio.gather(*connection_tasks, return_exceptions=True)
            self._session_stream_tasks.clear()
            try:
                await transport.close()
            except Exception:  # noqa: BLE001 - 关停路径容错
                pass

    async def _handle_message(self, ws: Any, raw: str | bytes, send_lock: asyncio.Lock) -> None:
        """解析一条 JSON 请求并分发到 IAgentServer 处理."""
        try:
            data = json.loads(raw)
            trace_inbound(data)
        except json.JSONDecodeError as e:
            wire = encode_json_parse_error_wire(
                request_id="",
                channel_id="",
                message=f"JSON 解析失败: {e}",
            )
            try:
                async with send_lock:
                    await send_wire_payload(ws, wire)
            except TRANSPORT_CLOSED_ERRORS as send_exc:
                logger.info(
                    "[AgentWebSocketServer] WebSocket 已关闭，JSON 解析错误未发送: %s",
                    format_ws_diagnostics(
                        {"json_error": str(e)},
                        describe_ws_peer(ws),
                        describe_ws_exception(send_exc),
                    ),
                )
            return

        try:
            env = E2AEnvelope.from_dict(data)
        except Exception as parse_err:
            logger.warning(
                "[AgentWebSocketServer] E2A from_dict 失败，按旧载荷解析: %s",
                parse_err,
            )
            request = _payload_to_request(data)
        else:
            jw = (env.channel_context or {}).get(E2A_INTERNAL_CONTEXT_KEY)
            try:
                if isinstance(jw, dict) and jw.get(E2A_FALLBACK_FAILED_KEY):
                    legacy = jw.get(E2A_LEGACY_AGENT_REQUEST_KEY)
                    logger.warning(
                        "[E2A][fallback] using legacy_agent_request request_id=%s",
                        env.request_id,
                    )
                    if not isinstance(legacy, dict):
                        raise ValueError("legacy_agent_request missing or not a dict")
                    request = _payload_to_request(legacy)
                else:
                    logger.info(
                        "[E2A][in] request_id=%s channel=%s method=%s is_stream=%s",
                        env.request_id,
                        env.channel,
                        env.method,
                        env.is_stream,
                    )
                    # 记录「该渠道的请求来自哪条连接」，供 send_push 精确投递
                    self._bind_channel_conn(env.channel, ws, send_lock)
                    request = e2a_to_agent_request(env)
            except ValueError as exc:
                # 协议漂移（如客户端比服务端新，未知 req_method）。异常不能逃逸到
                # fire-and-forget task：否则响应帧永远不发，客户端只能等 RPC 超时。
                logger.exception(
                    "[AgentWebSocketServer] 请求解析失败 request_id=%s method=%s: %s",
                    env.request_id,
                    env.method,
                    exc,
                )
                wire = encode_request_error_wire(
                    request_id=str(env.request_id or ""),
                    channel_id=str(env.channel or ""),
                    code="E2A.UNKNOWN_METHOD",
                    message=f"无法识别的请求（协议版本可能不匹配）: {exc}",
                    details_kind="request_convert_error",
                )
                try:
                    async with send_lock:
                        await send_wire_payload(ws, wire)
                except TRANSPORT_CLOSED_ERRORS as send_exc:
                    logger.info(
                        "[AgentWebSocketServer] WebSocket 已关闭，请求解析错误未发送: %s",
                        describe_ws_exception(send_exc),
                    )
                return

        logger.info(
            "[AgentWebSocketServer] 收到请求: request_id=%s channel_id=%s is_stream=%s",
            request.request_id,
            request.channel_id,
            request.is_stream,
        )

        # First touch point of frontend chat input inside AgentServer: record it through the
        # agent-core logging system so it lands in the unified agent log stream.
        if request.req_method == ReqMethod.CHAT_SEND:
            server_logger.info(
                "[AgentServer] chat input received: request_id=%s session_id=%s channel_id=%s query=%s",
                request.request_id,
                request.session_id,
                request.channel_id,
                preview_text(_request_query_text(request)),
            )

        runtime_request_id = (request.params or {}).get("request_id")
        runtime_reply = (
            request.req_method == ReqMethod.CHAT_SEND
            and isinstance(runtime_request_id, str)
            and runtime_request_id.startswith("dll-runtime:")
        )
        if runtime_reply:
            from jiuwenswarm.server.runtime import runtime_guard_stream as streams
        else:
            streams = sys.modules.get("jiuwenswarm.server.runtime.runtime_guard_stream")
            if (
                request.req_method == ReqMethod.CHAT_SEND
                and streams is not None
                and streams.is_duplicate_request(ws, request)
            ):
                return

        invocation_token = set_current_invocation_context(build_invocation_context(request))
        runtime_stream = None
        try:
            # Reserve the output owner before admission work or agent dispatch.
            if (
                request.req_method == ReqMethod.CHAT_SEND
                and request.channel_id == "desktop"
                and request.is_stream
                and not runtime_reply
            ):
                from jiuwenswarm.common.config import is_dll_sandbox_enabled

                if is_dll_sandbox_enabled():
                    from jiuwenswarm.server.runtime import runtime_guard_stream

                    runtime_stream = runtime_guard_stream.begin(ws, request, send_lock)
            security_error = await self._ensure_startup_security_ready(request.req_method)
            if security_error is not None:
                response = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"code": "SECURITY_STARTUP_RECOVERY_REQUIRED", "error": security_error},
                    metadata=request.metadata,
                )
                async with send_lock:
                    if runtime_reply and streams.is_duplicate_request(ws, request):
                        return
                    await send_wire_payload(
                        ws, encode_agent_response_for_wire(response, response_id=request.request_id),
                    )
                return
            if runtime_reply:
                await self._handle_runtime_approval_reply(ws, request, send_lock, runtime_request_id)
                return
            if request.req_method == ReqMethod.CHAT_CANCEL and streams is not None:
                target = (request.params or {}).get("request_id")
                owner = None
                if isinstance(target, str) and target:
                    owner = streams.cancel_stream(ws, request.session_id, target)
                if owner is not None:
                    request.params["request_id"] = owner.request_id
                    request._guard_resume_request_ids = frozenset(owner.deferred_resume_ids)

            if request.channel_id == "acp" and request.req_method != ReqMethod.INITIALIZE:
                metadata = dict(request.metadata or {})
                ws_caps = self._get_ws_acp_client_capabilities(ws)
                metadata.setdefault(
                    "acp_client_capabilities",
                    ws_caps or self._agent_manager.get_client_capabilities("acp"),
                )
                request.metadata = metadata

            if request.req_method == ReqMethod.XIAOYI_DEVICE_COMMAND_RESPONSE:
                await self._handle_xiaoyi_device_command_response(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.XIAOYI_GUI_RPC_RESPONSE:
                await self._handle_xiaoyi_gui_rpc_response(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.REVERSE_RPC_RESPONSE:
                await self._handle_reverse_rpc_response(ws, request, send_lock)
                return

            if request.req_method == ReqMethod.CHAT_CAPACITY:
                await self._handle_chat_capacity(ws, request, send_lock)
                return

            # Memory profile management is a provider-backed unary RPC. Handle it
            # before the generic chat hook/admission path so a settings/profile
            # request never starts or prepares an Agent chat turn.
            if request.req_method in MEMORY_PROFILE_EVENTS:
                wire = await dispatch_memory_profile(request)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return

            defer_admission_preparation = self._should_defer_admission_preparation(request)
            if not defer_admission_preparation:
                await self._trigger_before_chat_request_hook(request)

            if request.req_method == ReqMethod.SESSION_LIST:
                await self._handle_session_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_RENAME:
                await self._handle_session_rename(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_SWITCH:
                await self._handle_session_switch(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_DELETE:
                await self._handle_session_delete(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_REWIND:
                await self._handle_session_rewind_full(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_REWIND_AND_RESTORE:
                await self._handle_session_rewind_full(ws, request, send_lock, restore_files=True)
                return
            if request.req_method == ReqMethod.SESSION_REWIND_COMPACT:
                await self._handle_session_rewind_full(ws, request, send_lock, compact=True)
                return
            if request.req_method == ReqMethod.SESSION_REWIND_CONTEXT:
                await self._handle_session_rewind_context(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_TEMPLATES_LIST:
                await self._handle_team_templates_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_BINDINGS_LIST:
                await self._handle_team_bindings_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_BINDING_CREATE:
                await self._handle_team_binding_create(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_BINDING_GENERATE:
                await self._handle_team_binding_generate(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_SESSION_BIND:
                await self._handle_team_session_bind(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_DELETE:
                await self._handle_team_delete(ws, request, send_lock)
                return
            if request.req_method in get_permissions_config_req_methods():
                await self._handle_permissions_config(ws, request, send_lock)
                return
            if request.req_method in get_sandbox_config_req_methods():
                logger.info(
                    f"[AgentWebSocketServer] 处理 sandbox.config: request_id={request.request_id}",
                    extra={"user_visible": "progress"},
                )
                await self._handle_sandbox_config(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HISTORY_GET:
                if request.is_stream:
                    await self._handle_history_get_stream(ws, request, send_lock)
                else:
                    await self._handle_history_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_SNAPSHOT:
                await self._handle_team_snapshot(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_MQ_PUBLISH:
                await self._handle_team_mq_publish(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.PROACTIVE_TICK:
                await self._handle_proactive_tick(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_WORKFLOWS:
                await self._handle_command_workflows(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_HISTORY_GET:
                await self._handle_team_history_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_MEMBERS_GET:
                await self._handle_team_members_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_ADD_DIR:
                await self._handle_command_add_dir(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_CHROME:
                await self._handle_command_chrome(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_COMPACT:
                await self._handle_command_compact(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_COMPACT_PARTIAL:
                await self._handle_command_compact_partial(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_CONTEXT:
                await self._handle_command_context(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_RECAP:
                await self._handle_command_recap(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_BTW:
                await self._handle_command_btw(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_DIFF:
                await self._handle_command_diff(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_SIMPLIFY:
                await self._handle_command_simplify(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_MODEL:
                await self._handle_command_model(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_MCP:
                await self._handle_command_mcp(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_SANDBOX:
                await self._handle_command_sandbox(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_RESUME:
                await self._handle_command_resume(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_SESSION:
                await self._handle_command_session(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_STATUS:
                await self._handle_command_status(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.BROWSER_RUNTIME_RESTART:
                await self._handle_browser_runtime_restart(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.CONFIG_CACHE_CLEAR:
                await self._handle_config_cache_clear(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENT_RELOAD_CONFIG:
                await self._handle_agent_reload_config(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENT_PREWARM_SYNC:
                await self._handle_agent_prewarm_sync(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXTENSIONS_LIST:
                await self._handle_extensions_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXTENSIONS_IMPORT:
                await self._handle_extensions_import(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXTENSIONS_DELETE:
                await self._handle_extensions_delete(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXTENSIONS_TOGGLE:
                await self._handle_extensions_toggle(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HOOKS_LIST:
                await self._handle_hooks_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HARNESS_PACKAGES_GET:
                await self._handle_harness_packages_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HARNESS_PACKAGES_SCAN:
                await self._handle_harness_packages_scan(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HARNESS_PACKAGES_ACTIVATE:
                await self._handle_harness_packages_activate(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HARNESS_PACKAGES_DEACTIVATE:
                await self._handle_harness_packages_deactivate(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HARNESS_PACKAGES_DELETE:
                await self._handle_harness_packages_delete(ws, request, send_lock)
                return
            # Expert management
            if request.req_method == ReqMethod.EXPERTS_LIST:
                await self._handle_experts_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXPERT_LOAD:
                await self._handle_expert_load(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXPERT_INSTALL:
                await self._handle_expert_install(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.EXPERT_UNLOAD:
                await self._handle_expert_unload(ws, request, send_lock)
                return
            # Schedule task management
            if request.req_method == ReqMethod.SCHEDULE_CHECK_CONFIG:
                await self._handle_schedule_request(ws, request, send_lock, "check_config")
                return
            if request.req_method == ReqMethod.SCHEDULE_UPDATE_CONFIG:
                await self._handle_schedule_request(ws, request, send_lock, "update_config")
                return
            if request.req_method == ReqMethod.SCHEDULE_CREATE:
                await self._handle_schedule_request(ws, request, send_lock, "create")
                return
            if request.req_method == ReqMethod.SCHEDULE_RUN:
                await self._handle_schedule_request(ws, request, send_lock, "run")
                return
            if request.req_method == ReqMethod.SCHEDULE_LIST:
                await self._handle_schedule_request(ws, request, send_lock, "list")
                return
            if request.req_method == ReqMethod.SCHEDULE_STATUS:
                await self._handle_schedule_request(ws, request, send_lock, "status")
                return
            if request.req_method == ReqMethod.SCHEDULE_LOGS:
                await self._handle_schedule_request(ws, request, send_lock, "logs")
                return
            if request.req_method == ReqMethod.SCHEDULE_CANCEL:
                await self._handle_schedule_request(ws, request, send_lock, "cancel")
                return
            if request.req_method == ReqMethod.SCHEDULE_DELETE:
                await self._handle_schedule_request(ws, request, send_lock, "delete")
                return
            if request.req_method == ReqMethod.ISSUE_WATCH_ONCE:
                await self._handle_schedule_request(ws, request, send_lock, "issue_watch_once")
                return
            if request.req_method == ReqMethod.ISSUE_STATE_LIST:
                await self._handle_schedule_request(ws, request, send_lock, "issue_state_list")
                return
            if request.req_method == ReqMethod.ISSUE_DELETE:
                await self._handle_schedule_request(ws, request, send_lock, "issue_delete")
                return
            if request.req_method == ReqMethod.ISSUE_MATRIX:
                await self._handle_schedule_request(ws, request, send_lock, "issue_matrix")
                return
            if request.req_method == ReqMethod.AGENTS_LIST:
                await self._handle_agents_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENTS_GET:
                await self._handle_agents_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENTS_CREATE:
                await self._handle_agents_create(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENTS_UPDATE:
                await self._handle_agents_update(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENTS_DELETE:
                await self._handle_agents_delete(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.AGENTS_ENABLE:
                await self._handle_agents_set_enabled(ws, request, send_lock, True)
                return
            if request.req_method == ReqMethod.AGENTS_DISABLE:
                await self._handle_agents_set_enabled(ws, request, send_lock, False)
                return
            if request.req_method == ReqMethod.AGENTS_TOOLS_LIST:
                await self._handle_agents_tools_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.CHAT_CANCEL:
                # 中断请求：根据 intent 决定是否取消流式任务
                intent = request.params.get("intent", "cancel") if isinstance(request.params, dict) else "cancel"
                cleanup_after_cancel = self._is_client_disconnect_cancel_request(request)

                if intent not in ("cancel", "supplement"):
                    await self._handle_cancel(ws, request, send_lock, allow_create=False)
                    return

                cancel_response = None

                async def cancel_agent():
                    nonlocal cancel_response
                    cancel_response = await self._handle_cancel(
                        ws, request, send_lock, allow_create=False, send_response=False,
                    )
                    return cancel_response

                result = await self._terminate_session_streams_result(
                    request, cancel_agent, cleanup_runtime=cleanup_after_cancel,
                )
                # Manual stop: the RPC succeeds once cancellation has been
                # dispatched. Disconnect cleanup remains legacy strict because
                # no live client is waiting and deletion safety needs completion.
                rpc_ok = result.legacy_ok if cleanup_after_cancel else result.accepted

                if cancel_response is None:
                    payload = {"event_type": "chat.interrupt_result", "success": rpc_ok}
                    if rpc_ok and not result.completed:
                        payload["cleanup_pending"] = True
                    if not rpc_ok:
                        payload.update({
                            "code": "CANCEL_FAILED",
                            "error": "session runtime cleanup failed",
                        })
                    cancel_response = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=rpc_ok,
                        payload=payload,
                    )
                else:
                    payload = cancel_response.payload if isinstance(cancel_response.payload, dict) else {}
                    explicit_success = payload.get("success")
                    if explicit_success is False:
                        # The runtime already reported a precise rejection
                        # (e.g. no cancellable team task); never upgrade it.
                        cancel_response.payload = {
                            **payload,
                            "event_type": "chat.interrupt_result",
                            "success": False,
                        }
                    elif rpc_ok:
                        payload = {
                            **payload,
                            "event_type": "chat.interrupt_result",
                            "success": True,
                        }
                        if not result.completed:
                            payload["cleanup_pending"] = True
                        cancel_response.ok = True
                        cancel_response.payload = payload
                    else:
                        cancel_response.ok = False
                        cancel_response.payload = {
                            "event_type": "chat.interrupt_result",
                            "success": False,
                            "code": "CANCEL_FAILED",
                            "error": "session runtime cleanup failed",
                        }
                wire = encode_agent_response_for_wire(cancel_response, response_id=request.request_id)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return
            if request.is_stream:
                if not defer_admission_preparation:
                    await self._ensure_auto_team_binding_for_chat(request)
                await self._handle_stream(
                    ws,
                    request,
                    send_lock,
                    defer_admission_preparation=defer_admission_preparation,
                )
            else:
                await self._ensure_auto_team_binding_for_chat(request)
                await self._handle_unary(ws, request, send_lock)
        except asyncio.CancelledError:
            # 流式任务被 interrupt 取消，正常退出无需报错
            logger.info(
                "[AgentWebSocketServer] 任务被取消: request_id=%s session_id=%s",
                request.request_id,
                request.session_id,
            )
        except TRANSPORT_CLOSED_ERRORS as e:
            logger.info(
                "[AgentWebSocketServer] 连接已关闭，放弃请求回包: %s",
                format_ws_diagnostics(
                    {
                        "request_id": request.request_id,
                        "channel_id": request.channel_id,
                        "session_id": request.session_id,
                        "is_stream": request.is_stream,
                    },
                    describe_ws_peer(ws),
                    describe_ws_exception(e),
                ),
            )
        except Exception as e:
            logger.exception(
                "[AgentWebSocketServer] 处理请求失败: request_id=%s: %s",
                request.request_id,
                e,
            )
            error_resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
            wire = encode_agent_response_for_wire(
                error_resp, response_id=request.request_id
            )
            try:
                async with send_lock:
                    await send_wire_payload(ws, wire)
            except TRANSPORT_CLOSED_ERRORS as send_exc:
                logger.info(
                    "[AgentWebSocketServer] WebSocket 已关闭，错误响应未发送: %s",
                    format_ws_diagnostics(
                        {
                            "request_id": request.request_id,
                            "channel_id": request.channel_id,
                            "session_id": request.session_id,
                            "is_stream": request.is_stream,
                        },
                        describe_ws_peer(ws),
                        describe_ws_exception(send_exc),
                    ),
                )
        finally:
            if runtime_stream is not None:
                runtime_guard_stream.close(runtime_stream)
            reset_current_invocation_context(invocation_token)

    async def _ensure_startup_security_ready(self, _req_method) -> str | None:
        """toc-stable has no separate startup recovery gate; hosts may override it."""
        return None

    async def _handle_runtime_approval_reply(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock, card_id: str,
    ) -> None:
        """Resolve a native approval without restarting or re-admitting the agent."""
        from jiuwenswarm.server.runtime import runtime_guard_stream as streams
        from jiuwenswarm.server.runtime.runtime_guard_dispatch import RuntimeReplyStatus, resolve_runtime_reply

        async with send_lock:
            if streams.is_duplicate_request(ws, request):
                return
            payload = {"event_type": "chat.runtime_approval_result", "accepted": False}
            if streams.wrong_answer_route(ws, request.channel_id, request.session_id, card_id):
                payload.update(
                    code="RUNTIME_APPROVAL_STREAM_MISMATCH",
                    error="请从收到审批卡的原会话和连接提交审批。",
                )
            else:
                status = resolve_runtime_reply(request.session_id, request.params or {})
                if status is RuntimeReplyStatus.ACCEPTED:
                    payload["accepted"] = True
                elif status is RuntimeReplyStatus.EXPIRED:
                    payload.update(code=status.value, error="这张审批卡已失效，请重新发起操作。")
                else:
                    payload.update(code=RuntimeReplyStatus.INVALID.value, error="审批答复未接收，请重新提交。")
            accepted = payload["accepted"]
            streamed_desktop = request.channel_id == "desktop" and request.is_stream
            if accepted and streamed_desktop and streams.answer(
                ws, request.session_id, card_id, request.request_id,
            ):
                response = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=payload,
                    is_complete=False,
                    metadata={"result_request_id": request.request_id},
                )
                wire = encode_agent_chunk_for_wire(response, response_id=request.request_id, sequence=0)
            else:
                if accepted and streamed_desktop:
                    await send_wire_frame(ws, streams.completed(card_id, request.channel_id))
                if not accepted:
                    logger.info(
                        "DLL approval reply rejected request_id=%s card_id=%s session_id=%s code=%s",
                        request.request_id, card_id, request.session_id, payload["code"],
                    )
                response = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=accepted,
                    payload=payload,
                    metadata={"receipt_only": True} if accepted and streamed_desktop else None,
                )
                wire = encode_agent_response_for_wire(response, response_id=request.request_id)
            await send_wire_frame(ws, wire)

    @staticmethod
    def _should_trigger_before_chat_request_hook(request: AgentRequest) -> bool:
        return request.req_method in (
            ReqMethod.CHAT_SEND,
            ReqMethod.CHAT_RESUME,
            ReqMethod.CHAT_ANSWER,
        )

    @staticmethod
    def _should_defer_admission_preparation(request: AgentRequest) -> bool:
        """Desktop streams register cancellation before potentially slow preparation."""
        return (
            request.is_stream
            and request.req_method == ReqMethod.CHAT_SEND
            and str(request.channel_id or "").strip().lower() == "desktop"
        )

    @staticmethod
    def _is_client_disconnect_cancel_request(request: AgentRequest) -> bool:
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        return (
            str(metadata.get(E2A_INTERNAL_CANCEL_SOURCE_KEY) or "").strip()
            == E2A_CANCEL_SOURCE_CLIENT_DISCONNECT
        )

    async def _cleanup_client_disconnect_session_runtime(self, request: AgentRequest) -> bool:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        if not session_id:
            return False
        channel_id = request.channel_id or "default"
        try:
            cleaned = await self._agent_manager.cleanup_session_runtime(
                channel_id=channel_id,
                session_id=session_id,
            )
            logger.info(
                "[AgentWebSocketServer] client disconnect session runtime cleanup: "
                "channel_id=%s session_id=%s cleaned=%s",
                channel_id,
                session_id,
                cleaned,
            )
            return True
        except Exception as exc:
            logger.warning(
                "[AgentWebSocketServer] client disconnect session runtime cleanup failed: "
                "channel_id=%s session_id=%s error=%s",
                channel_id,
                session_id,
                exc,
            )
            return False
        finally:
            # Persisted history remains on disk, but this connection-scoped
            # marker must not grow with every short-lived TUI process. Mode
            # locks are weakly cached and disappear automatically after their
            # last active/waiting user releases them.
            _plan_exited_sessions.discard(session_id)
            # 同理：内存标记不留给已断开的会话。真在 plan 里的会话靠 metadata
            # 那道判据继续被识别，不依赖这个集合。
            _plan_active_sessions.discard(session_id)

    async def _trigger_before_chat_request_hook(self, request: AgentRequest) -> None:
        if not self._should_trigger_before_chat_request_hook(request):
            return
        from jiuwenswarm.extensions.registry import ExtensionRegistry
        from jiuwenswarm.extensions.prompt_context import (
            clear_extension_prompt_context,
            set_extension_prompt_context,
        )
        from jiuwenswarm.server.xiaoyi_invocation import request_billing_trace_id

        params = request.params if isinstance(request.params, dict) else {}
        if not isinstance(request.params, dict):
            request.params = params

        ctx = AgentServerChatHookContext(
            request_id=request.request_id,
            channel_id=request.channel_id,
            session_id=request.session_id,
            req_method=request.req_method.value if request.req_method is not None else None,
            trace_id=request_billing_trace_id(request),
            params=params,
        )

        session_id = request.session_id or "default"
        # 先清除上轮快照；本轮扩展超时、跳过或失败时不得继续使用陈旧记忆。
        clear_extension_prompt_context(session_id)
        await ExtensionRegistry.get_instance().trigger(AgentServerHookEvents.BEFORE_CHAT_REQUEST, ctx)
        prompt_context = set_extension_prompt_context(
            session_id,
            system_prompt_blocks=ctx.system_prompt_blocks,
            reference_context_blocks=ctx.reference_context_blocks,
        )
        logger.info(
            "[ExtensionPromptContext] session=%s request=%s system_blocks=%d "
            "reference_blocks=%d system_chars=%d reference_chars=%d",
            session_id,
            request.request_id,
            len(prompt_context.system_prompt_blocks),
            len(prompt_context.reference_context_blocks),
            sum(len(block) for block in prompt_context.system_prompt_blocks),
            sum(len(block) for block in prompt_context.reference_context_blocks),
        )

    async def _handle_cancel(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        *,
        allow_create: bool = False,
        send_response: bool = True,
    ) -> AgentResponse:
        """处理 CHAT_CANCEL 中断请求：复用已有 agent 实例，避免创建新实例。

        cancel 请求的 params 中可能没有 mode 信息，如果走 _handle_unary 的 get_agent(mode) 路径
        会按默认 mode 创建新的 agent 实例，导致 interrupt 设置到空实例上，无法终止真正运行的 agent。
        因此 cancel 请求必须直接定位已有 agent 来处理。

        默认 allow_create=False：找不到已有 agent 时不 fallback 新建。
        原作者的 fallback 是为"缓存竞态/意外清空"异常兜底设计；但在"agent 首次初始化慢"场景下有害——
        此时目标 agent 仍在 create_instance 的 ensure_initialized 中、尚未写入缓存，get_agent_nowait
        返回 None，fallback 会新建第二个 agent，既无法取消正在初始化的第一个（它在线程里跑、cancel 停不掉
        其同步段），又叠一次阻塞、拖垮 gateway 等不到响应而 timeout。
        改动3 已让主事件循环在初始化期间保持响应（esc 能被读到），配合这里 allow_create=False 直接回
        success，gateway 拿到结果不 timeout、前端停转圈。后端那个初始化仍会在子线程跑完、随后进缓存复用，
        不影响后续任务。
        """
        channel_id = request.channel_id or "default"

        # 0. 按 session_id 反查持有该会话运行时的 agent（优先级最高）。
        # cancel 请求通常只带 session_id（无 mode/project_dir），按缓存键或
        # "任意 agent" 兜底会命中同 channel 的无关实例——interrupt 落到没有
        # 该 session 子 adapter 的 root 上空转：DeepAgent round 收不到 abort、
        # 输出租约不释放，该会话后续 chat.send 全部 attach_output=None 只回
        # runtime.accepted（前端"本轮无响应"）。
        # getattr 防御：老测试替身/自定义 AgentManager 可能没有该方法。
        _lookup_by_session = getattr(self._agent_manager, "get_agent_for_session", None)
        agent = (
            _lookup_by_session(channel_id, request.session_id)
            if callable(_lookup_by_session)
            else None
        )
        if agent is not None:
            logger.info(
                "[AgentWebSocketServer] cancel: session reverse-lookup hit: "
                "channel_id=%s session_id=%s",
                channel_id,
                request.session_id,
            )
        else:
            # 1. 尝试按 params 中的 mode 查找已有 agent
            project_dir = resolve_request_project_dir(request)
            mode_param = request.params.get("mode", "")
            if mode_param:
                mode, sub_mode, _canonical = resolve_agent_request_mode(mode_param)
                agent_mode = "agent" if mode == "auto_harness" else mode
                agent = self._agent_manager.get_agent_nowait(
                    channel_id,
                    mode=agent_mode,
                    project_dir=project_dir,
                    sub_mode=sub_mode,
                )

            # 2. 如果按 mode 没找到，用 get_agent_nowait 找任何已有 agent
            if agent is None:
                agent = self._agent_manager.get_agent_nowait(channel_id, project_dir=project_dir)

        resp: AgentResponse | None = None

        if agent is None and not allow_create:
            # 找不到已有 agent 即视为"无运行中任务"。这覆盖 esc 命中 agent 首次初始化窗口的情况：
            # 目标 agent 仍在 create_instance 的 ensure_initialized 中、尚未写入缓存，
            # get_agent_nowait 返回 None。直接回 success，不 fallback 新建（见 docstring 说明）。
            logger.info(
                "[AgentWebSocketServer] cancel: no existing agent, skip create: "
                "channel_id=%s session_id=%s",
                channel_id,
                request.session_id,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event_type": "chat.interrupt_result",
                    "success": True,
                    "message": "当前会话任务已终止",
                },
            )

        # 3. 仍然没找到时 fallback 到 get_agent（异常场景）
        if agent is None and resp is None:
            logger.warning(
                "[AgentWebSocketServer] cancel: 未找到已有 agent，fallback 创建: channel_id=%s",
                channel_id,
            )
            mode, sub_mode = _apply_resolved_mode_to_request(request)
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=project_dir,
                sub_mode=sub_mode,
            )

        if agent is None and resp is None:
            raise ValueError("Failed to get agent for cancel request")

        if resp is None:
            resp = await agent.process_message(request)

        if send_response:
            wire = encode_agent_response_for_wire(
                resp,
                response_id=request.request_id,
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
        return resp

    @staticmethod
    def _resolve_code_language() -> str:
        """Determine the display language for code mode plan approval messages.

        Returns ``"cn"`` or ``"en"`` based on configuration.
        Defaults to ``"cn"`` if the config key is missing.
        """
        try:
            config = get_config()
            return config.get("language", "cn")
        except Exception:
            return "cn"

    @staticmethod
    def _should_sync_code_mode_state(request: AgentRequest) -> bool:
        """Only agent chat turns may change plan/normal mode.

        Background RPCs (e.g. ``skills.list``) also send ``mode: code.normal`` but
        must not run plan-mode restore logic or race with an in-flight approval.
        """
        method = request.req_method
        if method is None:
            return True
        return method in _CODE_MODE_SYNC_METHODS

    @staticmethod
    def _is_explicit_plan_entry_request(request: AgentRequest) -> bool:
        """本次请求是否为"用户明确要求进入 plan"。

        只认一次性的 ``plan_entry_source``：TUI 的 ``/plan`` 发
        ``slash_command``，Web 在用户手动打开 Plan 开关的那一条消息上发
        ``plan_toggle``（开关本身是持续状态，但"刚被打开"只发生一次）。

        不能因为"这是一条 Web 的 plan 请求"就当成显式进入——那样
        ``_plan_exited_sessions`` 与 ``plan_slug`` 两道防重入闸门对 Web 就永远
        不生效：``plan.mode_exited`` 一旦丢包（网络抖动、页面刷新），开关不复位，
        用户的下一条消息会静默把会话重新拖回 plan。
        """
        if not isinstance(request.params, dict):
            return False
        return request.params.get("plan_entry_source") in _PLAN_ENTRY_SOURCES

    @staticmethod
    def _session_mode_sync_lock(session_id: str) -> asyncio.Lock:
        lock = _session_mode_sync_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            _session_mode_sync_locks[session_id] = lock
        return lock

    @staticmethod
    def _session_team_binding_lock(session_id: str) -> asyncio.Lock:
        lock = _session_team_binding_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            _session_team_binding_locks[session_id] = lock
        return lock

    async def _push_plan_mode_exited(
        self,
        request: AgentRequest,
        *,
        exit_mode: str | None = None,
    ) -> None:
        """Notify the client that plan mode ended after user approval.

        ``mode`` 保持 TUI 已消费的语义：退出 plan 后应回到的普通模式。code 单
        agent 仍是 ``code.normal``；work 单 agent / 集群按各自 profile 动态计算。
        """
        session_id = request.session_id
        if not session_id:
            return
        if not exit_mode:
            # ``normal_mode`` 对非 plan 的 canonical 模式原样返回，所以这里不需要
            # 分情况：plan 请求得到它的退出目标，普通请求得到它自己。别写死
            # "code.normal"——最常走的这条路径（plan→normal 恢复后回调）恰好是
            # 普通请求，写死会把 code 的模式推给 work 会话。
            exit_mode = resolve_request_runtime_mode(request).normal_mode
        await self.send_push({
            "channel_id": request.channel_id or "default",
            "session_id": session_id,
            "payload": {
                "event_type": PLAN_MODE_EXITED_EVENT_TYPE,
                "mode": exit_mode,
            },
        })

    async def _check_post_process_plan_exit(
        self,
        request: AgentRequest,
        agent: Any,
    ) -> None:
        """Detect plan→normal transition that happened inside tool execution.

        When ``exit_plan_mode`` is approved, ``ExitPlanModeTool.invoke()``
        calls ``restore_mode_after_plan_exit()`` to persist the mode change
        to the session checkpointer.  This runs AFTER ``_ensure_code_mode_state``
        has already completed (which only syncs the mode BEFORE processing).

        We check the persisted state here and push a ``plan.mode_exited``
        event so the TUI status bar updates immediately, rather than waiting
        for the next user request.

        Only checks requests whose sub_mode is ``"plan"`` — the transition
        from plan→normal can only happen during a plan-mode request (the LLM
        calls ``exit_plan_mode``).  Checking ``sub_mode == "normal"`` requests
        would produce false positives for every background RPC (e.g.
        ``skills.list``) that uses ``code.normal`` but never had an active
        plan session.
        """
        session_id = request.session_id
        if not session_id:
            return
        resolved = resolve_request_runtime_mode(request)
        if isinstance(request.params, dict):
            request.params["mode"] = resolved.canonical_mode
        # 只检查"本轮确实运行在单 agent plan"的请求：plan→normal 只可能发生在
        # 这类请求里。集群 plan 的退出由 team runtime 自己处理，普通请求不检查，
        # 否则每个 code.normal 背景 RPC 都会误判。
        if resolved.is_team or not resolved.is_plan:
            return

        # 读运行中的那个 session：exit_plan_mode 是在它上面恢复模式的，落盘要等本轮
        # 结束，这里用一次性 session 读 checkpointer 有可能读到退出前的旧值。
        deep_agent, session, _live = await self._open_plan_state_session(
            agent, session_id
        )
        state = deep_agent.load_state(session)
        if state.plan_mode.mode == "normal":
            _plan_exited_sessions.add(session_id)
            _plan_active_sessions.discard(session_id)
            await self._push_plan_mode_exited(request, exit_mode=resolved.normal_mode)
            logger.info(
                "[_check_post_process_plan_exit] Detected plan→normal after "
                "tool execution for session=%s",
                session_id,
            )

    @staticmethod
    def _is_stateless_method_request(request: AgentRequest) -> bool:
        """skills / skilldev / plugins / symphony 为无状态 RPC，无需 mode 解析与 adapter.

        恢复 5084467df 引入、8f54b26a7 合入 team 时误删的短路判定。
        """
        return (
            request.req_method is not None
            and request.req_method.value.startswith(
                ("skills.", "skilldev.", "plugins.", "symphony.")
            )
        )

    @staticmethod
    def _is_readonly_goal_get_request(request: AgentRequest) -> bool:
        """``command.goal`` + ``action=get``：只读查询，不得兜底新建 session metadata.

        与 skills.list 同类问题：走 ``_prepare_code_mode_chat_turn`` 会触发
        ``sync_session_request_metadata`` 在无 metadata 时写出
        ``metadata.json``。get 仍需要真实 agent（可能从 checkpointer 读已有
        Goal），故不能整段塞进 ``_is_stateless_method_request``。
        """
        if request.req_method != ReqMethod.COMMAND_GOAL:
            return False
        params = request.params if isinstance(request.params, dict) else {}
        action = str(params.get("action") or "get").strip().lower()
        return action == "get"

    async def _get_stateless_agent(self, channel_id: str) -> Any:
        """为无状态请求取 agent，**不触发任何 mode 的 adapter 重建**.

        优先用 AgentManager 已缓存的 agent 模式 agent（get_agent_nowait 命中即返回，
        不命中返回 None，绝不创建）；都没缓存时复用（或首次构造）本 server 上按
        channel 缓存的轻量 JiuWenSwarm()（**不调 create_instance**，_adapter 保持
        None）——其 process_message 内部对 skills/skilldev/plugins/symphony 的无状态
        短路会在 _ensure_adapter 之前 return，碰不到 adapter。真正的 adapter 重建
        留给 chat.send。

        相比 5084467df 原版用 get_agent(mode="agent") 作 fallback（会触发 agent 模式
        adapter 重建，治标不治本），此处彻底解耦。Fallback 必须按 channel 复用，
        否则每次 cache miss 新建 SkillManager，SkillNet install/install_status 会
        落到不同实例并误报「安装会话已过期」。
        """
        cached = self._agent_manager.get_agent_nowait(
            channel_id=channel_id, mode="agent"
        )
        if cached is not None:
            return cached
        agent = self._stateless_fallback_agents.get(channel_id)
        if agent is not None:
            return agent
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
        agent = JiuWenSwarm()  # 不调 create_instance，_adapter 保持 None
        self._stateless_fallback_agents[channel_id] = agent
        return agent

    async def _prepare_code_mode_chat_turn(
        self,
        request: AgentRequest,
        channel_id: str,
        *,
        sync_metadata: bool = True,
    ) -> tuple[str, str | None, Any]:
        """Mode resolution and correct agent instance selection."""
        # [新增] 在 _apply_resolved_mode_to_request 把 canonical mode 写回 params 之前，
        # 先记录请求是否「显式」携带了 mode。下游 sync 用它做守卫：未显式携带则不覆盖
        # 磁盘已锁定的会话 mode（避免只读 RPC 用默认推断值腐蚀 team 等已锁定 mode）。
        # model 的显式与否由 _sync_chat_request_request_metadata 内部从 params 判断
        # （model_name 不会被规范化改写），故此处只捕获 mode 标志。
        # 注意：用与下游一致的严格判断——纯空白串 "   " 不算显式携带（bool("   ") 为 True
        # 会误判，导致空白 mode 走默认推断 agent.plan 并写盘腐蚀已锁定 mode）。
        params = request.params if isinstance(request.params, dict) else {}
        _raw_mode = params.get("mode")
        explicit_mode_provided = isinstance(_raw_mode, str) and bool(_raw_mode.strip())
        runtime_work_mode = None
        sid = str(request.session_id or "").strip()
        if sid:
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_metadata,
            )

            session_metadata = get_session_metadata(
                sid,
                cache_bust=True,
                enable_writeback=False,
            )
            stored_work_mode = (
                session_metadata.get("work_mode")
                if isinstance(session_metadata, dict)
                else None
            )
            # 下面的 sync 会把本轮 canonical mode 覆盖进 metadata，所以在覆盖前
            # 先把上一轮的值捎带给 _ensure_code_mode_state：它据此判断这个会话是
            # 不是可能还停在 plan 里（跨进程重启依然有效）。
            stored_session_mode = (
                session_metadata.get("mode")
                if isinstance(session_metadata, dict)
                else None
            )
            if isinstance(stored_session_mode, str) and stored_session_mode.strip():
                params[_SESSION_PREVIOUS_MODE_KEY] = stored_session_mode.strip()
                # 复用会话的跨端续聊（如 xiaoyi 手机控 PC 反查命中 desktop_*）
                # 可能不带 mode——Gateway 对复用会话跳过渠道默认注入；此处以
                # 磁盘锁定的 mode 作为解析基准，让 team / design.team / code.*
                # 等已锁定模式保持，不回落成 agent。explicit_mode_provided 已在
                # 上方捕获，此处回填不影响「显式与否」的下游判定。
                if not explicit_mode_provided:
                    params["mode"] = stored_session_mode.strip()
            if isinstance(stored_work_mode, str) and stored_work_mode.strip().lower() in {
                "code",
                "design",
                "work",
            }:
                runtime_work_mode = stored_work_mode.strip().lower()
        if runtime_work_mode is None:
            request_work_mode = params.get("work_mode")
            if isinstance(request_work_mode, str) and request_work_mode.strip().lower() in {
                "code",
                "design",
                "work",
            }:
                runtime_work_mode = request_work_mode.strip().lower()
        if runtime_work_mode is not None:
            params["work_mode"] = runtime_work_mode
        mode, sub_mode = _apply_resolved_mode_to_request(
            request,
            work_mode=runtime_work_mode,
        )
        agent_mode = "agent" if mode == "auto_harness" else mode
        requested_project_dir = resolve_request_project_dir(request)
        # [改动] 写盘用 canonical mode（request.params["mode"]，已被规范化为
        # "agent.plan"/"team" 等），而非一级 mode（"agent"），使磁盘出现你期望的两类值。
        canonical_mode = (
            request.params.get("mode") if isinstance(request.params, dict) else None
        )
        if sync_metadata:
            project_dir = _sync_chat_request_metadata(
                request,
                requested_project_dir,
                canonical_mode if canonical_mode else mode,
                explicit_mode_provided=explicit_mode_provided,
            )
        else:
            # Read-only path (e.g. command.goal get): never create/update
            # metadata.json. Prefer request project_dir, else locked disk value.
            project_dir = requested_project_dir
            if not (isinstance(project_dir, str) and project_dir.strip()):
                sid = str(request.session_id or "").strip()
                if sid:
                    from jiuwenswarm.server.runtime.session.session_metadata import (
                        get_session_metadata,
                    )

                    meta = get_session_metadata(
                        sid, cache_bust=True, enable_writeback=False
                    )
                    locked = meta.get("project_dir") if isinstance(meta, dict) else None
                    if isinstance(locked, str) and locked.strip():
                        project_dir = locked.strip()
        if isinstance(project_dir, str) and project_dir.strip():
            project_dir = project_dir.strip()
            request.params["project_dir"] = project_dir
            request.metadata = dict(request.metadata or {})
            request.metadata["project_dir"] = project_dir

        await self._agent_manager.wait_for_session_prewarm(request.session_id)
        agent = await self._agent_manager.get_agent(
            channel_id=channel_id,
            mode=agent_mode,
            project_dir=project_dir,
            sub_mode=sub_mode,
        )
        if agent is None:
            raise ValueError("Failed to get agent")

        return mode, sub_mode, agent

    @staticmethod
    def _session_may_hold_plan_state(request: AgentRequest, session_id: str) -> bool:
        """会话是否可能还停在 plan 里，需要同步 plan 状态。

        两道判据：本进程内的 ``_plan_active_sessions`` 标记（精确），以及会话
        metadata 里上一轮的 canonical mode（跨重启仍然有效——服务重启后一个停在
        plan 里的会话，下一条普通消息依然能被切回 normal 并通知前端复位）。

        Args:
            request: 当前请求（读其中捎带的上一轮 canonical mode）。
            session_id: 会话 ID。

        Returns:
            ``True`` 表示需要继续做 plan 状态同步。
        """
        if session_id in _plan_active_sessions:
            return True
        params = request.params if isinstance(request.params, dict) else {}
        return is_plan_mode(params.get(_SESSION_PREVIOUS_MODE_KEY))

    @staticmethod
    async def _open_plan_state_session(
        agent: Any,
        session_id: str | None,
    ) -> tuple[Any, Any, bool]:
        """Return ``(deep_agent, session, is_live)`` for reading/writing plan state.

        ``DeepAgent.load_state`` caches its snapshot on the Session object, and a
        chat turn keeps reusing the one ``start_interaction`` bound. Writing plan
        state through a throwaway session therefore only reaches the
        checkpointer: the running conversation would keep the pre-switch snapshot
        and the user's Plan toggle would do nothing until the agent instance is
        rebuilt.

        A live session exists from the session's second turn on. On the first
        turn there is none yet, so we fall back to a throwaway session — the
        checkpointer is authoritative there, because ``start_interaction`` reads
        it when it creates the session.
        """
        from openjiuwen.core.single_agent import create_agent_session
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            resolve_live_agent_session,
        )

        live_deep_agent = agent.get_live_session_instance(session_id)
        if live_deep_agent is not None:
            live_session = resolve_live_agent_session(live_deep_agent, session_id or "default")
            if live_session is not None:
                return live_deep_agent, live_session, True

        deep_agent = await agent.ensure_instance()
        session = create_agent_session(session_id=session_id, card=deep_agent.card)
        await session.pre_run(inputs=None)  # 从 checkpointer 加载历史 state
        return deep_agent, session, False

    async def _ensure_code_mode_state(
        self,
        request: AgentRequest,
        mode: str,
        sub_mode: str,
        agent: Any,
    ) -> bool:
        """code 模式：确保 agent 的 plan_mode 状态正确，必要时执行 switch_mode 并持久化.

        当 plan 刚完成时跳过陈旧的 normal→plan switch_mode，
        避免 exit_plan_mode 已恢复的模式被覆盖；显式用户 /plan 进入除外.
        switch_mode 内部已通过 save_state 写入正确的 "deepagent" key，
        此处只需 post_run 持久化到 checkpointer.

        切换到 plan 模式且尚未调用 enter_plan_mode 时，注入 <system-reminder>
        告知 LLM 调用 enter_plan_mode。

        ``exit_plan_mode`` now restores mode immediately inside the tool
        (via ``restore_mode_after_plan_exit``), so this method no longer needs
        to gate plan→normal transitions with an approval flag.

        work 单 agent（Web ``agent`` / ``agent.plan``）复用同一套编排：Adapter 不同，
        但 plan 状态都存放在 ``DeepAgentState.plan_mode``。集群的 plan 由 team
        runtime 负责，不走这里。

        Returns:
            ``True`` if plan mode was restored to normal (mode sync occurred).
        """
        resolved = resolve_request_runtime_mode(request)
        if resolved.is_team:
            return False
        is_code_single = mode == "code" and sub_mode != "team"
        is_work_single_plan_capable = (
            resolved.from_web_composition and resolved.manager_mode == "agent"
        )
        if not (is_code_single or is_work_single_plan_capable):
            return False
        # 目标 plan 状态由 canonical mode 决定：code 单 agent 沿用 sub_mode，
        # work 单 agent 的 sub_mode 只有 None / "plan"。
        target_plan_state = "plan" if resolved.is_plan else "normal"
        session_id = request.session_id or "default"
        # work 的准入面覆盖 IM / 定时任务 / CLI / Web work 的每一条普通消息
        # （``work_mode`` 总会被 session metadata 补齐），而这些会话绝大多数从未
        # 开过 Plan。打开 plan 状态 session 在会话首轮还没有 live session 时会强制
        # 构建 root DeepAgent（重跑工具注册、rail 装配、MCP 注册），代价不小。
        # 所以普通请求先看这个会话有没有 plan 痕迹，没有就直接返回。
        # code 单 agent 不走这条捷径，保持既有行为。
        if (
            not is_code_single
            and target_plan_state == "normal"
            and not self._session_may_hold_plan_state(request, session_id)
        ):
            return False
        if not self._should_sync_code_mode_state(request):
            return False
        if is_interrupt_resume_payload(request.params):
            logger.info(
                "[_ensure_code_mode_state] Skip mode sync while resuming tool interrupt "
                "for session=%s source=%s",
                request.session_id,
                (request.params or {}).get("source") if isinstance(request.params, dict) else None,
            )
            return False

        restored_after_approval = False
        async with self._session_mode_sync_lock(session_id):
            deep_agent, session, live = await self._open_plan_state_session(
                agent, request.session_id
            )
            state = deep_agent.load_state(session)
            # switch_mode 会就地改写这个 state 对象（load_state 返回的是 session 上
            # 缓存的同一个实例），所以切换前先把原模式记下来。
            previous_plan_state = state.plan_mode.mode
            # 仅在目标模式与当前模式不同时执行模式切换
            mode_changed_to_plan = False
            if state.plan_mode.mode != target_plan_state:
                # Guard: block stale normal→plan switches when plan was already exited.
                # Explicit user /plan requests bypass this guard and start a fresh plan.
                # Two mechanisms:
                #   1. _plan_exited_sessions flag (precise — set by _check_post_process_plan_exit)
                #   2. plan_slug fallback (defense-in-depth — plan exists but mode is normal)
                if state.plan_mode.mode == "normal" and target_plan_state == "plan":
                    blocked = False
                    explicit_plan_entry = self._is_explicit_plan_entry_request(request)
                    if explicit_plan_entry:
                        _plan_exited_sessions.discard(session_id)
                    elif session_id in _plan_exited_sessions:
                        _plan_exited_sessions.discard(session_id)
                        blocked = True
                        logger.info(
                            "[_ensure_code_mode_state] Blocked stale plan re-entry via "
                            "flag for session=%s",
                            session_id,
                        )
                    elif state.plan_mode.plan_slug is not None:
                        # Fallback: plan was completed, checkpoint is authoritative.
                        # Clear slug so this guard is one-shot.
                        state.plan_mode.plan_slug = None
                        deep_agent.save_state(session, state)
                        await session.commit()
                        blocked = True
                        logger.info(
                            "[_ensure_code_mode_state] Blocked stale plan re-entry via "
                            "plan_slug for session=%s",
                            session_id,
                        )
                    if blocked:
                        exit_mode = resolved.normal_mode
                        if isinstance(request.params, dict):
                            request.params["mode"] = exit_mode
                        await self._push_plan_mode_exited(request, exit_mode=exit_mode)
                        return False
                deep_agent.switch_mode(session=session, mode=target_plan_state)
                if previous_plan_state == "plan" and target_plan_state == "normal":
                    restored_after_approval = True
                    _plan_active_sessions.discard(session_id)
                    logger.info(
                        "[_ensure_code_mode_state] Synced plan→normal for session=%s",
                        session_id,
                    )
                if target_plan_state == "plan":
                    mode_changed_to_plan = True
                    _plan_active_sessions.add(session_id)
                    # Clear stale plan_slug from previous plan session so
                    # enter_plan_mode creates a fresh plan file.
                    state = deep_agent.load_state(session)
                    if state.plan_mode.plan_slug:
                        state.plan_mode.plan_slug = None
                        deep_agent.save_state(session, state)
                # switch_mode 内部已通过 save_state 写入 "deepagent" key，这里只需
                # 落盘。用 commit 而不是 post_run：live session 还要继续跑这一轮，
                # post_run 会关掉输出流并把它标记成已结束。
                await session.commit()
                logger.info(
                    "[_ensure_code_mode_state] plan state -> %s for session=%s (live=%s)",
                    target_plan_state,
                    session_id,
                    live,
                )

            # 切换到 plan 模式时注入 <system-reminder> 告知 LLM 调用 enter_plan_mode。
            # 使用 mode_changed_to_plan 而非 plan_slug 判断，因为 restore_mode_after_plan_exit
            # 不清除 plan_slug，导致后续 /plan 时提醒被错误跳过。
            if target_plan_state == "plan" and mode_changed_to_plan:
                _inject_plan_mode_activation_reminder(request)

        return restored_after_approval

    async def _handle_unary(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        manager = getattr(self, "_agent_manager", None)
        foreground = (
            request.req_method in _CODE_MODE_SYNC_METHODS
            and manager is not None
            and hasattr(manager, "begin_foreground_chat")
            and hasattr(manager, "end_foreground_chat")
        )
        if foreground:
            await manager.begin_foreground_chat()
        try:
            await self._handle_unary_impl(ws, request, send_lock)
        finally:
            if foreground:
                await manager.end_foreground_chat()

    async def _handle_unary_impl(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """非流式处理：调用 process_message，返回一条 E2AResponse 线 JSON。"""
        # 兜底确保 checkpointer 就绪: start() 里改为后台预热后, 首条请求可能赶在
        # 预热完成前到达。ensure_persistent_checkpointer 内部 lock+ready 幂等, 预热
        # 完成时秒过; 未完成则阻塞至完成 (避免用到未就绪的 checkpointer)。
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import ensure_persistent_checkpointer

        await ensure_persistent_checkpointer()
        channel_id = request.channel_id or "default"

        if request.req_method == ReqMethod.INITIALIZE:
            await self._handle_initialize(ws, request, send_lock)
            return

        if request.req_method == ReqMethod.SESSION_CREATE:
            await self._handle_session_create(ws, request, send_lock)
            return

        if request.req_method == ReqMethod.SESSION_FORK:
            await self._handle_session_fork(ws, request, send_lock)
            return

        if request.req_method == ReqMethod.ACP_TOOL_RESPONSE:
            await self._handle_acp_tool_response(ws, request, send_lock)
            return

        # 无状态请求（skills / skilldev / plugins / symphony）不需要 mode 解析和
        # code mode 状态管理，直接走 process_message 即可。用轻量 agent 获取，不触发
        # adapter 重建（恢复 8f54b26a7 误删的短路，并修正 5084467df 触发重建的缺陷）。
        if self._is_stateless_method_request(request):
            agent = await self._get_stateless_agent(channel_id)
            resp = await agent.process_message(request)
            if getattr(resp, "agent_ref", None) is None:
                resp.agent_ref = request.agent_ref
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            logger.info(
                "[AgentWebSocketServer] 非流式响应已发送: request_id=%s",
                request.request_id,
            )
            return

        readonly_goal_get = self._is_readonly_goal_get_request(request)
        mode, sub_mode, agent = await self._prepare_code_mode_chat_turn(
            request,
            channel_id,
            sync_metadata=not readonly_goal_get,
        )

        if not readonly_goal_get:
            restored_plan = await self._ensure_code_mode_state(
                request, mode, sub_mode, agent
            )
            if restored_plan:
                await self._push_plan_mode_exited(request)

        resp = None
        device_context_token = set_device_context(
            build_device_context_from_request(request)
        )
        agent_request_token = set_current_agent_request(request)
        try:
            resp = await agent.process_message(request)
        finally:
            reset_current_agent_request(agent_request_token)
            reset_device_context(device_context_token)
            # Push plan.mode_exited if exit_plan_mode restored mode during processing
            if not readonly_goal_get:
                await self._check_post_process_plan_exit(request, agent)

        # V2: 非流式响应回带请求侧 agent_ref，供 gateway 3 元组路由（设计 §6.3）。
        # is None 守卫：保留 agent 层显式设置的 agent_ref（如 team 模式由事件派生）。
        if getattr(resp, "agent_ref", None) is None:
            resp.agent_ref = request.agent_ref

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        logger.info(
            "[AgentWebSocketServer] 非流式响应已发送: request_id=%s",
            request.request_id,
        )


    async def _handle_stream(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        *,
        defer_admission_preparation: bool = False,
    ) -> None:
        sid = request.session_id or "default"
        closing = any(key[0] == sid and not job.done()
                      for key, job in getattr(self, "_stream_shutdown_jobs", {}).items())
        if request.req_method == ReqMethod.CHAT_SEND and (closing or sid in getattr(self, "_deleting_sessions", set())):
            response = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                ok=False, payload={"code": "BUSY", "error": "会话正在清理，请稍后重试"})
            async with send_lock:
                await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))
            return
        desktop_stream_admitted = self._begin_desktop_chat_stream(request)
        if desktop_stream_admitted is False:
            await self._send_desktop_session_limit_message(ws, request, send_lock)
            return

        # Own the entire admitted request, including acknowledgement and setup.
        # A missing adapter during initialization must not make it uncancellable.
        current_task = asyncio.current_task()
        session_id = request.session_id or "default"
        stop_event = asyncio.Event()
        registry = getattr(self, "_session_stream_tasks", None)
        if registry is None:
            registry = self._session_stream_tasks = {}
        requests = getattr(self, "_session_stream_requests", None)
        if requests is None:
            requests = self._session_stream_requests = {}
        if current_task is not None:
            registry.setdefault(session_id, {})[current_task] = stop_event
            requests[current_task] = request.request_id
        stop_token = set_current_stream_stop(stop_event)
        manager = getattr(self, "_agent_manager", None)
        foreground = (
            request.req_method in _CODE_MODE_SYNC_METHODS
            and manager is not None
            and hasattr(manager, "begin_foreground_chat")
            and hasattr(manager, "end_foreground_chat")
        )
        try:
            if desktop_stream_admitted is True and (request.metadata or {}).get("require_admission_ack") is True:
                accepted = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"event_type": "chat.accepted"},
                    is_complete=False,
                    agent_ref=request.agent_ref,
                )
                wire = encode_agent_chunk_for_wire(accepted, response_id=request.request_id, sequence=0)
                async with send_lock:
                    await send_wire_payload(ws, wire)
            if defer_admission_preparation:
                await self._trigger_before_chat_request_hook(request)
                await self._ensure_auto_team_binding_for_chat(request)
            try:
                if foreground:
                    await await_request_cleanup(manager.begin_foreground_chat())
                raise_if_request_cancelled()
                await self._handle_stream_impl(ws, request, send_lock)
            finally:
                if foreground:
                    await await_request_cleanup(manager.end_foreground_chat())
        finally:
            reset_current_stream_stop(stop_token)
            if current_task is not None:
                requests.pop(current_task, None)
                entries = registry.get(session_id, {})
                entries.pop(current_task, None)
                if not entries:
                    registry.pop(session_id, None)
            if desktop_stream_admitted is True:
                self._end_desktop_chat_stream(request)

    def _begin_desktop_chat_stream(self, request: AgentRequest) -> bool | None:
        """Register an admitted desktop chat turn; reject a new session at capacity."""
        if (
            str(request.channel_id or "").strip().lower() != "desktop"
            or request.req_method != ReqMethod.CHAT_SEND
        ):
            return None

        session_id = str(request.session_id or "default").strip() or "default"
        active = getattr(self, "_active_desktop_chat_streams", None)
        if active is None:
            active = {}
            self._active_desktop_chat_streams = active

        if not self._desktop_chat_capacity(session_id)["allowed"]:
            return False
        active[session_id] = active.get(session_id, 0) + 1
        return True

    def _end_desktop_chat_stream(self, request: AgentRequest) -> None:
        if (
            str(request.channel_id or "").strip().lower() != "desktop"
            or request.req_method != ReqMethod.CHAT_SEND
        ):
            return

        active = getattr(self, "_active_desktop_chat_streams", None)
        if not active:
            return
        session_id = str(request.session_id or "default").strip() or "default"
        remaining = active.get(session_id, 0) - 1
        if remaining > 0:
            active[session_id] = remaining
        else:
            active.pop(session_id, None)

    def _desktop_chat_capacity(self, session_id: str | None) -> dict[str, Any]:
        """Read the same counter used by admission without reserving a slot."""
        active = getattr(self, "_active_desktop_chat_streams", {})
        sid = str(session_id or "").strip()
        return {
            "allowed": sid in active or len(active) < _DEFAULT_DESKTOP_MAX_PARALLEL_SESSIONS,
            "activeSessions": len(active),
            "limit": _DEFAULT_DESKTOP_MAX_PARALLEL_SESSIONS,
        }

    async def _handle_chat_capacity(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=self._desktop_chat_capacity(request.session_id),
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _send_desktop_session_limit_message(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock,
    ) -> None:
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={
                "code": "DESKTOP_SESSION_LIMIT",
                "error": _DESKTOP_SESSION_LIMIT_MESSAGE,
                **self._desktop_chat_capacity(request.session_id),
            },
            agent_ref=request.agent_ref,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        logger.info(
            "[AgentWebSocketServer] desktop session rejected at capacity: "
            "request_id=%s session_id=%s max_parallel_sessions=%s",
            request.request_id,
            request.session_id,
            _DEFAULT_DESKTOP_MAX_PARALLEL_SESSIONS,
        )

    async def _handle_stream_impl(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """流式处理：调用 process_message_stream，逐条发送 E2AResponse 线 JSON。"""
        # 兜底确保 checkpointer 就绪 (见 _handle_unary 同名注释)。
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import ensure_persistent_checkpointer

        await ensure_persistent_checkpointer()
        channel_id = request.channel_id or "default"
        session_id = request.session_id or "default"
        request_metadata = request.metadata if isinstance(request.metadata, dict) else {}
        is_xiaoyi_request = (
            str(channel_id).strip().lower() == "xiaoyi"
            or bool(request_metadata.get("xiaoyi_session_id"))
            or bool(request_metadata.get("xiaoyi_task_id"))
        )
        if is_xiaoyi_request:
            logger.info(
                "[GUI_AGENT_DIAG] phase=AGENT_STREAM_BEGIN request_id=%s "
                "session_id=%s channel_id=%s params=%r metadata=%r",
                request.request_id,
                session_id,
                channel_id,
                request.params,
                request_metadata,
            )
        # Normal completion stops heartbeats without cancelling the request's
        # post-processing or background tasks that inherited its context.
        stream_stop_event = asyncio.Event()
        request_stop_event = get_current_stream_stop()

        # 无状态流式请求（skills / skilldev / plugins / symphony）不需要 mode 解析和
        # code mode 状态管理，直接走 process_message_stream 即可。用轻量 agent 获取，
        # 不触发 adapter 重建（恢复 8f54b26a7 误删的短路，并修正 5084467df 触发重建的缺陷）。
        readonly_goal_get = self._is_readonly_goal_get_request(request)
        if self._is_stateless_method_request(request):
            agent = await self._get_stateless_agent(channel_id)
        else:
            mode, sub_mode, agent = await self._prepare_code_mode_chat_turn(
                request,
                channel_id,
                sync_metadata=not readonly_goal_get,
            )

            if not readonly_goal_get:
                restored_plan = await self._ensure_code_mode_state(
                    request, mode, sub_mode, agent
                )
                if restored_plan:
                    await self._push_plan_mode_exited(request)

        # The opt-in admission acknowledgment already used sequence 0.
        chunk_count = int(
            str(request.channel_id or "").strip().lower() == "desktop"
            and request.req_method == ReqMethod.CHAT_SEND
            and (request.metadata or {}).get("require_admission_ack") is True
        )
        # 流式审计（诊断取证）：统计本轮模型增量块里"思考/正文"的条数与交替次数，
        # 轮末输出一行汇总。只计数、不改帧、不新增日志文件。
        # 背景：手机控制 PC 时正文被切成大量碎片（每片夹一行深度思考），需要证据判断
        # 交替是否来自模型返回流本身；逐块日志会被日志轮转冲掉，轮级汇总不会。
        stream_audit = {
            "reasoning": 0,
            "text": 0,
            "switches": 0,
            "last_kind": "",
            "text_chars": 0,
            "first_switch_seq": -1,
            "samples": [],
        }
        # 心跳控制：当有真实 chunk 发送时重置，空闲时发送心跳
        heartbeat_event = asyncio.Event()
        heartbeat_task: asyncio.Task | None = None

        async def _heartbeat_loop() -> None:
            """后台心跳任务：在空闲期间定期发送 keepalive chunk."""
            try:
                while True:
                    # 等待心跳间隔，如果期间有真实 chunk 发送则 heartbeat_event 被设置，重置等待
                    try:
                        waiters = [
                            asyncio.create_task(heartbeat_event.wait()),
                            asyncio.create_task(stream_stop_event.wait()),
                        ]
                        if request_stop_event is not None:
                            waiters.append(asyncio.create_task(request_stop_event.wait()))
                        try:
                            done, _ = await asyncio.wait(waiters,
                                timeout=_STREAM_HEARTBEAT_INTERVAL_SECONDS,
                                return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            for waiter in waiters:
                                waiter.cancel()
                            await asyncio.gather(*waiters, return_exceptions=True)
                        if stream_stop_event.is_set() or (
                            request_stop_event is not None and request_stop_event.is_set()
                        ):
                            return
                        if not done:
                            raise asyncio.TimeoutError
                        # 有真实 chunk 发送，重置 event 继续等待
                        heartbeat_event.clear()
                    except asyncio.TimeoutError:
                        # 超时：空闲超过心跳间隔，发送 keepalive chunk
                        heartbeat_chunk = AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=channel_id,
                            payload={"event_type": "keepalive"},
                            is_complete=False,
                        )
                        # V2: 心跳 chunk 也回带 agent_ref，避免切换 mode 后
                        # 旧 session 心跳错路由到新 agent 窗口（设计 §5.2 场景 2）。
                        if heartbeat_chunk.agent_ref is None:
                            heartbeat_chunk.agent_ref = request.agent_ref
                        wire = encode_agent_chunk_for_wire(
                            heartbeat_chunk,
                            response_id=request.request_id,
                            sequence=-1,  # 心跳使用特殊序列号 -1
                        )
                        async with send_lock:
                            await send_wire_payload(ws, wire)
                        logger.info(
                            "[AgentWebSocketServer] keepalive chunk 发送: request_id=%s",
                            request.request_id,
                        )
            except asyncio.CancelledError:
                pass
            except TRANSPORT_CLOSED_ERRORS:
                logger.info(
                    "[AgentWebSocketServer] keepalive 停止，连接已关闭: request_id=%s",
                    request.request_id,
                )

        # 启动心跳任务
        heartbeat_task = asyncio.create_task(_heartbeat_loop())

        device_context_token = set_device_context(
            build_device_context_from_request(request)
        )
        agent_request_token = set_current_agent_request(request)
        # 桌面端在手机发起的话题里续发消息：请求不带 xiaoyi 平台元数据，从会话级
        # 持久化恢复物理回发地址等字段注入 request.metadata——渠道回发走正常寻址，
        # 否则 _extract_platform_receive_info 兜底拿桌面消息 id 当 sessionId，
        # 手机侧会新建会话。
        _inject_session_xiaoyi_routing(request)
        try:
            # 在宿主上下文仍有效时关闭流，释放输出租约和生产者任务。
            async with aclosing(agent.process_message_stream(request)) as stream:
                async for chunk in stream:
                    chunk_count += 1
                    if is_xiaoyi_request:
                        logger.info(
                            "[GUI_AGENT_DIAG] phase=AGENT_CHUNK_GENERATED "
                            "request_id=%s sequence=%s event_type=%s "
                            "is_complete=%s payload=%r",
                            request.request_id,
                            chunk_count - 1,
                            (
                                chunk.payload.get("event_type")
                                if isinstance(chunk.payload, dict)
                                else None
                            ),
                            chunk.is_complete,
                            chunk.payload,
                        )
                    # 通知心跳任务有真实 chunk 发送，重置心跳计时
                    heartbeat_event.set()
                    # V2: chunk 回带请求侧 agent_ref，供 gateway 3 元组精确路由
                    # （设计 §6.3）。is None 守卫：保留 team 模式由事件派生的 agent_ref
                    # （_build_team_event_chunk_meta 已设值），不覆盖。
                    if chunk.agent_ref is None:
                        chunk.agent_ref = request.agent_ref
                    wire = encode_agent_chunk_for_wire(
                        chunk,
                        response_id=request.request_id,
                        sequence=chunk_count - 1,
                    )
                    chunk_payload = getattr(chunk, "payload", None)
                    if (
                        isinstance(chunk_payload, dict)
                        and chunk_payload.get("event_type") == "chat.ask_user_question"
                    ):
                        logger.info(
                            format_permission_wire_diagnostic(
                                request_id=request.request_id,
                                sequence=chunk_count - 1,
                                payload=chunk_payload,
                                wire=wire,
                            )
                        )
                    # 桌面发起、手机作答的 AskUser 跨进程桥接：非 xiaoyi 请求且请求
                    # metadata 带小艺逻辑会话时，经反向 RPC 通知 gateway 在 xiaoyi
                    # 通道登记 pending（只登记、不发卡）。best-effort：火后不管，
                    # 异常隔离，不阻塞出站流。
                    if (
                        not is_xiaoyi_request
                        and isinstance(chunk_payload, dict)
                        and chunk_payload.get("event_type")
                        == "chat.ask_user_question"
                    ):
                        _mirror_meta = (
                            request.metadata
                            if isinstance(request.metadata, dict)
                            else {}
                        )
                        _mirror_conv = str(
                            _mirror_meta.get("xiaoyi_conversation_id") or ""
                        ).strip()
                        if _mirror_conv:
                            try:
                                asyncio.create_task(
                                    _mirror_ask_user_via_reverse_rpc(
                                        get_reverse_rpc_client(),
                                        {
                                            "conversation_id": _mirror_conv,
                                            "root_session_id": str(
                                                _mirror_meta.get(
                                                    "xiaoyi_root_session_id"
                                                )
                                                or ""
                                            ).strip(),
                                            "agent_id": str(
                                                _mirror_meta.get(
                                                    "im_sender_user_id"
                                                )
                                                or ""
                                            ).strip(),
                                            "session_id": str(
                                                request.session_id or ""
                                            ),
                                            "payload": dict(chunk_payload),
                                        },
                                        ReverseRpcOrigin(
                                            request_id=(
                                                request.request_id or None
                                            ),
                                            session_id=(
                                                request.session_id or None
                                            ),
                                            channel_id="desktop",
                                        ),
                                        ReverseRpcRoute(channel_id="xiaoyi"),
                                    )
                                )
                            except Exception:
                                logger.debug(
                                    "[AgentWebSocketServer] ask_user 镜像 RPC "
                                    "调度失败（不影响出站）",
                                    exc_info=True,
                                )
                    # 诊断：全量打印 chunk 载荷（E2A 帧内容排查，经桌面端 stderr 转发进 app.log）。
                    # chat.reasoning/chat.delta 是高频增量帧：只打印 is_complete=True 的
                    # （增量帧全部 is_complete=False，即不打印，避免淹没其它帧）；
                    # 其余事件（tool_call/tool_result/todo/usage/error/final 等）全量打印。
                    _pl = getattr(chunk, "payload", None) or {}
                    _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                    _is_complete = bool(getattr(chunk, "is_complete", False))
                    # 思考/正文增量块计数（stream_audit：见上）
                    if _et in ("chat.reasoning", "chat.delta"):
                        _audit_kind = "R" if _et == "chat.reasoning" else "T"
                        _audit_text = (
                            str(_pl.get("content", "") or "") if isinstance(_pl, dict) else ""
                        )
                        if stream_audit["last_kind"] and stream_audit["last_kind"] != _audit_kind:
                            stream_audit["switches"] += 1
                            if stream_audit["first_switch_seq"] < 0:
                                stream_audit["first_switch_seq"] = chunk_count - 1
                        stream_audit["last_kind"] = _audit_kind
                        if _audit_kind == "R":
                            stream_audit["reasoning"] += 1
                        else:
                            stream_audit["text"] += 1
                            stream_audit["text_chars"] += len(_audit_text.strip())
                            if len(stream_audit["samples"]) < 3:
                                stream_audit["samples"].append(
                                    _audit_text.strip().replace("\n", " ")[:24]
                                )
                    if not (_et in ("chat.reasoning", "chat.delta") and not _is_complete):
                        _pl_repr = repr(_pl)
                        if len(_pl_repr) > 8000:
                            _pl_repr = _pl_repr[:8000] + f"…(truncated {len(_pl_repr)})"
                        logger.info(
                            "[AgentWebSocketServer] chunk payload: request_id=%s seq=%s"
                            " event_type=%s is_complete=%s payload=%s",
                            request.request_id, chunk_count - 1, _et, _is_complete, _pl_repr,
                        )
                    try:
                        async with send_lock:
                            if is_xiaoyi_request:
                                logger.info(
                                    "[GUI_AGENT_DIAG] phase=AGENT_CHUNK_WS_SEND_BEGIN "
                                    "request_id=%s sequence=%s wire=%r",
                                    request.request_id,
                                    chunk_count - 1,
                                    wire,
                                )
                            sent_original = await send_wire_payload(ws, wire)
                            if is_xiaoyi_request:
                                logger.info(
                                    "[GUI_AGENT_DIAG] phase=AGENT_CHUNK_WS_SEND_DONE "
                                    "request_id=%s sequence=%s",
                                    request.request_id,
                                    chunk_count - 1,
                                )
                        if not sent_original:
                            logger.warning(
                                "[AgentWebSocketServer] 流式响应因单个 chunk 超限而停止: "
                                "request_id=%s seq=%s",
                                request.request_id,
                                chunk_count - 1,
                            )
                            return
                    except TRANSPORT_CLOSED_ERRORS:
                        logger.info(
                            "[AgentWebSocketServer] 流式响应停止，连接已关闭: request_id=%s",
                            request.request_id,
                        )
                        return
                    # 清除 event，让心跳任务重新开始计时
                    heartbeat_event.clear()
        finally:
            # 通知 heartbeat_loop 立即退出（即使 stream task 卡在 process_message_stream 中）
            stream_stop_event.set()
            reset_current_agent_request(agent_request_token)
            reset_device_context(device_context_token)
            # 停止心跳任务
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
                except TRANSPORT_CLOSED_ERRORS:
                    pass
            # Registration belongs to _handle_stream's outermost finally.
            # Push plan.mode_exited if exit_plan_mode restored mode during processing
            if not readonly_goal_get:
                await self._check_post_process_plan_exit(request, agent)
            if is_xiaoyi_request:
                logger.info(
                    "[GUI_AGENT_DIAG] phase=AGENT_STREAM_EXIT request_id=%s "
                    "session_id=%s chunk_count=%s",
                    request.request_id,
                    session_id,
                    chunk_count,
                )
            # 流式审计汇总（每轮一行）：证明"思考/正文交替"发生在模型增量块序列里，
            # 与我方网关/端侧渲染无关；switches 高即正文碎片的直接来源。
            _audit_frames = stream_audit["reasoning"] + stream_audit["text"]
            if _audit_frames:
                logger.info(
                    "[GUI_AGENT_DIAG] phase=AGENT_STREAM_AUDIT request_id=%s session_id=%s "
                    "channel_id=%s frames=%s text=%s reasoning=%s switches=%s "
                    "avg_text_chars=%.1f first_switch_seq=%s samples=%s",
                    request.request_id,
                    session_id,
                    request.channel_id,
                    _audit_frames,
                    stream_audit["text"],
                    stream_audit["reasoning"],
                    stream_audit["switches"],
                    (
                        stream_audit["text_chars"] / stream_audit["text"]
                        if stream_audit["text"]
                        else 0.0
                    ),
                    stream_audit["first_switch_seq"],
                    " | ".join(stream_audit["samples"]),
                )

        logger.info(
            "[AgentWebSocketServer] 流式响应已发送: request_id=%s 共 %s 个 chunk",
            request.request_id,
            chunk_count,
        )

    async def _handle_session_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 session.list 请求：返回历史会话基础信息列表。

        响应格式与 Web fallback ``_session_list`` 保持一致:
        ``{"sessions": [...], "total": int, "limit": int, "offset": int}``,
        确保按新接口接入分页的 Web 前端能拿到分页元信息。
        """
        # 解析 limit/offset(与 Web fallback 一致的宽松解析)
        params = request.params if isinstance(request.params, dict) else {}
        limit = 20
        offset = 0
        raw_limit = params.get("limit")
        if isinstance(raw_limit, int) and not isinstance(raw_limit, bool):
            limit = raw_limit
        elif isinstance(raw_limit, float) and raw_limit.is_integer():
            limit = int(raw_limit)
        elif isinstance(raw_limit, str) and raw_limit.strip().isdigit():
            limit = int(raw_limit.strip())

        raw_offset = params.get("offset")
        if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
            offset = raw_offset
        elif isinstance(raw_offset, float) and raw_offset.is_integer():
            offset = int(raw_offset)
        elif isinstance(raw_offset, str) and raw_offset.strip().isdigit():
            offset = int(raw_offset.strip())

        limit = max(1, min(limit, _SESSION_LIST_PAGE_LIMIT))
        offset = max(0, offset)

        try:
            sessions, total = get_all_sessions_metadata(limit=limit, offset=offset)
        except Exception as exc:
            logger.warning("[AgentWebSocketServer] 获取会话列表失败: %s", exc)
            sessions, total = [], 0

        # 字节预算收缩：页序列化超预算时截断行数、保真 total，客户端按 total 续翻
        # （退化为 200/页），避免整包被 send_wire_payload 替换为 response_too_large。
        fitted_rows = len(sessions)
        sessions = _fit_sessions_page_bytes(sessions)
        if fitted_rows and len(sessions) != fitted_rows:
            logger.info(
                "[AgentWebSocketServer] session.list 页超字节预算已收缩: "
                "limit=%d offset=%d rows=%d->%d total=%d",
                limit,
                offset,
                fitted_rows,
                len(sessions),
                total,
            )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "sessions": sessions,
                "total": total,
                "limit": limit,
                "offset": offset,
            },
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_session_rename(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 session.rename：与 CLI Gateway 本地回退共用 apply_session_rename。"""
        from jiuwenswarm.server.runtime.session.session_rename import apply_session_rename

        sid = request.session_id or ""
        ch = (request.channel_id or "").strip() or "tui"
        ok, payload, err, code = apply_session_rename(
            request.params,
            sid,
            init_channel_id=ch,
        )
        if ok:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload or {},
                metadata=request.metadata,
            )
        else:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": err or "session.rename failed", "code": code or ""},
                metadata=request.metadata,
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _prepare_session_switch_owner(
        self,
        *,
        channel_id: str,
        target_session_id: str,
        previous_session_id: str,
        params: dict[str, Any],
        reason: str,
    ) -> tuple[bool, str, Any, Any, Any]:
        """Resolve switch context and run product-owner prepare (team switch).

        Returns:
            ``(target_is_team, resolved_mode, context, team_manager, dispatch_signals)``.
            ``dispatch_signals`` may be ``None`` when KVC hooks are unavailable.
        """
        target_is_team = is_team_params(params)
        _, _, resolved_mode = resolve_agent_request_mode(
            params.get("mode", "agent.plan")
        )
        context = None
        dispatch_signals = None
        try:
            from jiuwenswarm.server.runtime.session.kv_cache_product_hooks import (
                dispatch_session_switch_signals,
                resolve_session_switch_context,
            )

            context = resolve_session_switch_context(
                target_session_id=target_session_id,
                previous_session_id=previous_session_id,
                params=params,
            )
            target_is_team = context.target_is_team
            resolved_mode = context.resolved_mode
            dispatch_signals = dispatch_session_switch_signals
        except Exception as exc:
            logger.warning(
                "[AgentWebSocketServer] session switch KVC context unavailable; "
                "preserving product lifecycle: target_session_id=%s error=%s",
                target_session_id,
                exc,
            )

        previous_is_team = bool(context and context.previous_is_team)
        team_manager = None
        if target_is_team or previous_is_team:
            from jiuwenswarm.agents.harness.team import get_team_manager

            team_manager = get_team_manager(channel_id)
            await team_manager.prepare_session_switch(
                target_session_id,
                previous_session_id=(
                    previous_session_id if previous_is_team else None
                ),
                reason=reason,
            )
        return target_is_team, resolved_mode, context, team_manager, dispatch_signals

    async def _dispatch_session_switch_kvc(
        self,
        *,
        channel_id: str,
        target_session_id: str,
        previous_session_id: str,
        reason: str,
        context: Any,
        team_manager: Any,
        dispatch_signals: Any,
    ) -> None:
        """Optional KVC signals after the product owner has prepared the switch."""
        if context is None or dispatch_signals is None:
            return
        await dispatch_signals(
            context=context,
            agent_manager=self._agent_manager,
            channel_id=channel_id,
            team_manager=team_manager,
            target_session_id=target_session_id,
            previous_session_id=previous_session_id,
            reason=reason,
        )

    async def _handle_session_switch(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Switch product sessions without deleting recoverable session state."""
        params = request.params if isinstance(request.params, dict) else {}
        target = str(params.get("session_id") or request.session_id or "").strip()
        previous_session_id = str(params.get("previous_session_id") or "").strip()

        if not target:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session_id is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        channel_id = str(request.channel_id or "").strip() or "default"
        lock_key = f"{id(ws)}:{channel_id}"
        switch_lock = _session_switch_locks.get(lock_key)
        if switch_lock is None:
            switch_lock = asyncio.Lock()
            _session_switch_locks[lock_key] = switch_lock

        async with switch_lock:
            (
                _,
                resolved_mode,
                context,
                team_manager,
                dispatch_signals,
            ) = await self._prepare_session_switch_owner(
                channel_id=channel_id,
                target_session_id=target,
                previous_session_id=previous_session_id,
                params=params,
                reason="session.switch: ",
            )
            kvc_args: dict[str, Any] | None = None
            if context is not None and dispatch_signals is not None:
                kvc_args = {
                    "channel_id": channel_id,
                    "target_session_id": target,
                    "previous_session_id": previous_session_id,
                    "reason": "session.switch: ",
                    "context": context,
                    "team_manager": team_manager,
                    "dispatch_signals": dispatch_signals,
                }
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "session_id": target,
                    "mode": resolved_mode,
                    "switched": True,
                },
                metadata=request.metadata,
            )

            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)

            if kvc_args is not None:
                kvc_task = asyncio.create_task(
                    self._dispatch_session_switch_kvc(**kvc_args),
                    name=f"session-switch-kvc-{target}",
                )
                _background_session_kvc_tasks.add(kvc_task)
                kvc_task.add_done_callback(_background_session_kvc_tasks.discard)
                kvc_task.add_done_callback(_log_background_session_kvc_failure)

    async def _find_team_session_ids(self, team_name: str) -> list[str]:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        sessions_dir = get_agent_sessions_dir()
        if not sessions_dir.exists():
            return []

        matched_session_ids: list[str] = []
        for session_dir in sessions_dir.iterdir():
            if not session_dir.is_dir():
                continue

            session_id = session_dir.name
            metadata = get_session_metadata(session_id)
            if not self._is_team_metadata_mode(metadata):
                continue

            metadata_team_name = str(metadata.get("team_name") or "").strip()
            if metadata_team_name == team_name:
                matched_session_ids.append(session_id)

        return sorted(set(matched_session_ids))

    async def _ensure_persistent_checkpointer_response(
        self,
        request: AgentRequest,
    ) -> AgentResponse | None:
        """Return an error response when persistent checkpoint storage is unavailable."""
        try:
            from jiuwenswarm.server.runtime.agent_adapter.interface_deep import ensure_persistent_checkpointer

            await ensure_persistent_checkpointer()
            return None
        except Exception as exc:
            logger.exception(
                "[AgentWebSocketServer] persistent checkpointer unavailable: request_id=%s error=%s",
                request.request_id,
                exc,
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": "persistent checkpointer is unavailable",
                    "code": "CHECKPOINT_UNAVAILABLE",
                },
                metadata=request.metadata,
            )

    @staticmethod
    def _team_binding_payload(binding: Any) -> dict[str, Any]:
        if hasattr(binding, "to_dict"):
            return binding.to_dict()
        if isinstance(binding, dict):
            return dict(binding)
        return {}

    @staticmethod
    def _create_team_binding_from_template(
        *,
        team_name: str,
        template_id: str,
        config_base: dict[str, Any],
    ) -> Any:
        from jiuwenswarm.agents.harness.team import (
            get_team_template_snapshot,
            list_team_template_summaries,
        )
        from jiuwenswarm.server.runtime.team_binding_store import (
            TeamBindingStoreError,
            get_team_binding_store,
            validate_team_name,
        )
        from jiuwenswarm.server.runtime.team_entity_store import get_team_entity_store

        normalized_name = validate_team_name(team_name)
        template_ids = {
            str(item.get("template_id") or "")
            for item in list_team_template_summaries(config_base)
        }
        if template_id not in template_ids:
            raise TeamBindingStoreError("template_id not found", code="NOT_FOUND")

        entity_store = get_team_entity_store()
        if entity_store.exists(normalized_name):
            raise TeamBindingStoreError("team_name already exists", code="CONFLICT")
        template_snapshot = get_team_template_snapshot(config_base, template_id=template_id)
        binding_store = get_team_binding_store()
        binding = binding_store.create(team_name=normalized_name, template_id=template_id)
        try:
            entity_store.write(
                team_name=binding.team_name,
                template_id=binding.template_id,
                template_snapshot=template_snapshot,
                created_at=binding.created_at,
            )
        except Exception:
            binding_store.delete(binding.team_name)
            raise
        return binding

    @classmethod
    async def _create_generated_team_binding(
        cls,
        *,
        description: str,
        config_base: dict[str, Any],
    ) -> tuple[Any, dict[str, Any]]:
        """Generate a unique team name and persist its binding and entity."""
        from jiuwenswarm.agents.harness.team import (
            generate_team_name,
            list_team_template_summaries,
        )
        from jiuwenswarm.server.runtime.team_binding_store import (
            TeamBindingStoreError,
        )

        normalized_description = str(description or "").strip()
        if not normalized_description:
            raise TeamBindingStoreError("description is required", code="BAD_REQUEST")

        templates = list_team_template_summaries(config_base)
        if not templates:
            raise TeamBindingStoreError("no team template configured", code="NOT_FOUND")

        default_template = templates[0]
        template_id = str(default_template.get("template_id") or "").strip()
        generated_name = await generate_team_name(
            normalized_description,
            config_base=config_base,
            template_id=template_id,
        )

        for candidate_index in range(100):
            suffix = "" if candidate_index == 0 else f"_{candidate_index + 1}"
            candidate = f"{generated_name[:64 - len(suffix)]}{suffix}"
            try:
                binding = cls._create_team_binding_from_template(
                    team_name=candidate,
                    template_id=template_id,
                    config_base=config_base,
                )
                return binding, default_template
            except TeamBindingStoreError as exc:
                if exc.code != "CONFLICT":
                    raise

        raise TeamBindingStoreError(
            "unable to allocate a unique team_name",
            code="CONFLICT",
        )

    async def _ensure_auto_team_binding_for_chat(self, request: AgentRequest) -> Any | None:
        """Create and bind a team before the first team chat without consuming its query."""
        if request.req_method != ReqMethod.CHAT_SEND:
            return None

        params = request.params if isinstance(request.params, dict) else {}
        if not isinstance(request.params, dict):
            request.params = params
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        if not session_id:
            return None

        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
            update_session_metadata,
        )

        metadata = get_session_metadata(session_id, cache_bust=True)
        raw_mode = params.get("mode")
        effective_mode = (
            raw_mode
            if isinstance(raw_mode, str) and raw_mode.strip()
            else metadata.get("mode")
        )
        _, _, canonical_mode = resolve_agent_request_mode(effective_mode)
        if not self._is_team_metadata_mode({"mode": canonical_mode}):
            return None

        existing_team_name = str(metadata.get("team_name") or "").strip()
        if existing_team_name:
            params.setdefault("team_name", existing_team_name)
            template_id = str(metadata.get("team_template_id") or "").strip()
            if template_id:
                params.setdefault("team_template_id", template_id)
            return existing_team_name

        query = _request_query_text(request)
        if not query:
            return None

        async with self._session_team_binding_lock(session_id):
            metadata = get_session_metadata(session_id, cache_bust=True)
            existing_team_name = str(metadata.get("team_name") or "").strip()
            if existing_team_name:
                params.setdefault("team_name", existing_team_name)
                template_id = str(metadata.get("team_template_id") or "").strip()
                if template_id:
                    params.setdefault("team_template_id", template_id)
                return existing_team_name

            from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store
            from jiuwenswarm.server.runtime.team_entity_store import get_team_entity_store

            binding, _template = await self._create_generated_team_binding(
                description=query,
                config_base=get_config(),
            )
            binding_store = get_team_binding_store()
            entity_store = get_team_entity_store()
            try:
                binding = binding_store.bind_session(
                    team_name=binding.team_name,
                    session_id=session_id,
                )
                update_session_metadata(
                    session_id=session_id,
                    channel_id=request.channel_id or None,
                    user_content=query,
                    mode=canonical_mode,
                    team_name=binding.team_name,
                    team_template_id=binding.template_id,
                    touch_last_message_at=False,
                    sync_write=True,
                )
            except Exception:
                cleanup_errors: list[str] = []
                cleanup_steps = (
                    lambda: binding_store.unbind_session(
                        team_name=binding.team_name,
                        session_id=session_id,
                    ),
                    lambda: binding_store.delete(binding.team_name),
                    lambda: entity_store.delete_team_directory(binding.team_name),
                )
                for cleanup_step in cleanup_steps:
                    try:
                        cleanup_step()
                    except Exception as cleanup_exc:  # noqa: BLE001
                        cleanup_errors.append(str(cleanup_exc))
                if cleanup_errors:
                    logger.warning(
                        "[AgentWebSocketServer] auto team binding rollback incomplete: "
                        "session_id=%s team_name=%s errors=%s",
                        session_id,
                        binding.team_name,
                        cleanup_errors,
                    )
                raise

            params["team_name"] = binding.team_name
            params["team_template_id"] = binding.template_id
            request.metadata = dict(request.metadata or {})
            request.metadata["team_name"] = binding.team_name
            request.metadata["team_template_id"] = binding.template_id
            logger.info(
                "[AgentWebSocketServer] auto-created and bound team before chat: "
                "session_id=%s team_name=%s template_id=%s",
                session_id,
                binding.team_name,
                binding.template_id,
            )
            return binding

    @staticmethod
    def _is_team_metadata_mode(metadata: dict[str, Any]) -> bool:
        from jiuwenswarm.common.mode_matrix import is_team_mode

        mode = str(metadata.get("mode") or "").strip().lower()
        return is_team_mode(mode)

    @staticmethod
    def _active_team_session_map() -> dict[str, str]:
        from jiuwenswarm.agents.harness.team import get_all_team_managers

        active: dict[str, str] = {}
        for manager in get_all_team_managers():
            snapshot_fn = getattr(manager, "get_runtime_team_snapshot", None)
            if not callable(snapshot_fn):
                continue
            for session_id, info in snapshot_fn().items():
                team_name = str(info.get("team_name") or "").strip()
                state = str(info.get("state") or "").strip()
                if team_name and state in {"active", "pending"}:
                    active.setdefault(team_name, str(session_id))
        return active

    @staticmethod
    def _legacy_team_bindings_from_sessions(known_team_names: set[str]) -> list[dict[str, Any]]:
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        sessions_dir = get_agent_sessions_dir()
        if not sessions_dir.exists():
            return []

        legacy: dict[str, dict[str, Any]] = {}
        for session_dir in sessions_dir.iterdir():
            if not session_dir.is_dir():
                continue
            metadata = get_session_metadata(session_dir.name, cache_bust=True)
            if not metadata or not AgentWebSocketServer._is_team_metadata_mode(metadata):
                continue
            team_name = str(metadata.get("team_name") or "").strip()
            if not team_name or team_name in known_team_names:
                continue
            item = legacy.setdefault(
                team_name,
                {
                    "team_name": team_name,
                    "template_id": str(metadata.get("team_template_id") or team_name).strip() or team_name,
                    "created_at": float(metadata.get("created_at") or session_dir.stat().st_ctime),
                    "updated_at": float(metadata.get("last_message_at") or session_dir.stat().st_mtime),
                    "session_ids": [],
                    "last_session_id": "",
                    "legacy": True,
                },
            )
            if session_dir.name not in item["session_ids"]:
                item["session_ids"].append(session_dir.name)
            if float(metadata.get("last_message_at") or 0) >= float(item.get("updated_at") or 0):
                item["updated_at"] = float(metadata.get("last_message_at") or session_dir.stat().st_mtime)
                item["last_session_id"] = session_dir.name
        return list(legacy.values())

    async def _send_expert_response(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
            *,
            ok: bool,
            payload: dict[str, Any],
    ) -> None:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    def _extract_expert_params(request: AgentRequest) -> tuple[str, str]:
        """从请求提取 expert 方法的两个公共参数（session_id 支持 request 级回退）。"""
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        expert_id = str(params.get("expert_id") or "").strip()
        return session_id, expert_id

    async def _handle_experts_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        result = await self._expert_service.list_experts(source=params.get("source"))
        await self._send_expert_response(
            ws, request, send_lock, ok=result.ok, payload=result.payload
        )

    async def _handle_expert_load(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """业务编排在 ExpertService.load_expert（先应用成功才写 metadata）。"""
        session_id, expert_id = self._extract_expert_params(request)
        result = await self._expert_service.load_expert(
            channel_id=request.channel_id or "default",
            session_id=session_id,
            expert_id=expert_id,
        )
        await self._send_expert_response(
            ws, request, send_lock, ok=result.ok, payload=result.payload
        )

    async def _handle_expert_install(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """仅拉取专家资源、不绑定会话（业务编排在 ExpertService.install_expert）。"""
        _, expert_id = self._extract_expert_params(request)
        result = await self._expert_service.install_expert(expert_id=expert_id)
        await self._send_expert_response(
            ws, request, send_lock, ok=result.ok, payload=result.payload
        )

    async def _handle_expert_unload(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """业务编排在 ExpertService.unload_expert。"""
        session_id, _ = self._extract_expert_params(request)
        result = await self._expert_service.unload_expert(
            channel_id=request.channel_id or "default",
            session_id=session_id,
        )
        await self._send_expert_response(
            ws, request, send_lock, ok=result.ok, payload=result.payload
        )

    async def _handle_team_templates_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.agents.harness.team import list_team_template_summaries

        templates = list_team_template_summaries(get_config())
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"templates": templates},
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_bindings_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.agents.harness.team import list_team_template_summaries
        from jiuwenswarm.server.runtime.team_entity_store import ensure_team_entity_for_binding, get_team_entity_store
        from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store

        active_by_team = self._active_team_session_map()
        config_base = get_config()
        templates = {
            str(item.get("template_id") or ""): item
            for item in list_team_template_summaries(config_base)
        }
        store = get_team_binding_store()
        bindings = store.list()
        bindings_by_name = {binding.team_name: binding for binding in bindings}
        entity_store = get_team_entity_store()
        teams = [self._team_binding_payload(binding) for binding in bindings]
        known_team_names = {str(item.get("team_name") or "") for item in teams}
        teams.extend(self._legacy_team_bindings_from_sessions(known_team_names))

        enriched: list[dict[str, Any]] = []
        for item in teams:
            team_name = str(item.get("team_name") or "").strip()
            template_id = str(item.get("template_id") or "").strip()
            active_session_id = active_by_team.get(team_name, "")
            legacy = bool(item.get("legacy", False))
            entity = None
            entity_path = ""
            if team_name and not legacy:
                binding = bindings_by_name.get(team_name)
                if binding is not None:
                    entity = ensure_team_entity_for_binding(binding, config_base=config_base, store=entity_store)
                else:
                    entity = entity_store.get(team_name)
                if entity is not None:
                    item["template_id"] = entity.template_id
                    template_id = entity.template_id
                    entity_path = str(entity_store.entity_path(team_name))
            source_template_available = bool(template_id and template_id in templates)
            team_config_available = entity is not None
            template_available = bool(team_config_available or source_template_available)
            selectable = bool(team_name and not active_session_id and not legacy and team_config_available)
            disabled_reason = ""
            if active_session_id:
                disabled_reason = "active"
            elif legacy:
                disabled_reason = "legacy"
            elif not team_config_available:
                disabled_reason = "team_config_missing"
            item.update(
                {
                    "template_available": template_available,
                    "source_template_available": source_template_available,
                    "team_config_available": team_config_available,
                    "team_config_path": entity_path,
                    "session_count": len(item.get("session_ids") or []),
                    "active_session_id": active_session_id,
                    "selectable": selectable,
                    "disabled_reason": disabled_reason,
                }
            )
            enriched.append(item)

        enriched.sort(key=lambda row: float(row.get("updated_at") or 0), reverse=True)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"teams": enriched},
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_binding_create(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStoreError
        from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStoreError

        params = request.params if isinstance(request.params, dict) else {}
        team_name = str(params.get("team_name") or "")
        template_id = str(params.get("template_id") or "").strip()
        config_base = get_config()
        try:
            binding = self._create_team_binding_from_template(
                team_name=team_name,
                template_id=template_id,
                config_base=config_base,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"team": binding.to_dict()},
                metadata=request.metadata,
            )
        except (TeamBindingStoreError, TeamEntityStoreError) as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": getattr(exc, "code", "BAD_REQUEST")},
                metadata=request.metadata,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_binding_generate(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.agents.harness.team import (
            TeamNameGenerationError,
        )
        from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStoreError
        from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStoreError

        params = request.params if isinstance(request.params, dict) else {}
        description = str(params.get("description") or params.get("prompt") or "").strip()
        config_base = get_config()
        try:
            binding, default_template = await self._create_generated_team_binding(
                description=description,
                config_base=config_base,
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "team": binding.to_dict(),
                    "template": default_template,
                },
                metadata=request.metadata,
            )
        except TeamNameGenerationError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "GENERATION_FAILED"},
                metadata=request.metadata,
            )
        except (TeamBindingStoreError, TeamEntityStoreError) as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": getattr(exc, "code", "BAD_REQUEST")},
                metadata=request.metadata,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_session_bind(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.session.session_metadata import update_session_metadata
        from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStoreError, get_team_binding_store
        from jiuwenswarm.server.runtime.team_entity_store import (
            TeamEntityStoreError,
            ensure_team_entity_for_binding,
            get_team_entity_store,
        )

        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        team_name = str(params.get("team_name") or "").strip()
        _, _, canonical_mode = resolve_agent_request_mode(params.get("mode", "team"))
        try:
            if not session_id:
                raise TeamBindingStoreError("session_id is required", code="BAD_REQUEST")
            if not (get_agent_sessions_dir() / session_id).is_dir():
                raise TeamBindingStoreError("session not found", code="NOT_FOUND")
            binding_store = get_team_binding_store()
            existing_binding = binding_store.get(team_name)
            if existing_binding is None:
                raise TeamBindingStoreError("team binding not found", code="NOT_FOUND")
            entity = ensure_team_entity_for_binding(existing_binding, config_base=get_config())
            if entity is None:
                raise TeamBindingStoreError("team entity config missing", code="NOT_FOUND")
            binding = binding_store.bind_session(
                team_name=team_name,
                session_id=session_id,
            )
            update_session_metadata(
                session_id=session_id,
                channel_id=str(request.channel_id or "").strip() or None,
                mode=canonical_mode,
                team_name=binding.team_name,
                team_template_id=binding.template_id,
                sync=True,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "session_id": session_id,
                    "team_name": binding.team_name,
                    "team_template_id": binding.template_id,
                    "mode": canonical_mode,
                    "team": binding.to_dict(),
                    "team_config_path": str(get_team_entity_store().entity_path(binding.team_name)),
                },
                metadata=request.metadata,
            )
        except (TeamBindingStoreError, TeamEntityStoreError) as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": getattr(exc, "code", "BAD_REQUEST")},
                metadata=request.metadata,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_delete(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Delete a team and all team sessions that persist that team."""
        from openjiuwen.core.runner import Runner
        from jiuwenswarm.agents.harness.team import (
            stop_team_session_runtime_across_managers,
        )
        from jiuwenswarm.server.runtime.team_binding_store import (
            TeamBindingStoreError,
            get_team_binding_store,
        )
        from jiuwenswarm.server.runtime.team_entity_store import (
            TeamEntityStoreError,
            get_team_entity_store,
        )

        params = request.params if isinstance(request.params, dict) else {}
        is_team = is_team_params(params)
        team_name = str(params.get("team_name") or "").strip()

        if not team_name:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "team_name is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        elif not is_team:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": "team.delete is only supported for team mode",
                    "code": "UNSUPPORTED_MODE",
                },
                metadata=request.metadata,
            )
        else:
            try:
                binding_store = get_team_binding_store()
                entity_store = get_team_entity_store()
                team_session_ids = await self._find_team_session_ids(team_name)
                if not team_session_ids:
                    binding = binding_store.get(team_name)
                    if binding is None and not entity_store.exists(team_name):
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={"error": "team not found", "code": "NOT_FOUND"},
                            metadata=request.metadata,
                        )
                    else:
                        entity_store.delete_team_directory(team_name)
                        binding_store.delete(team_name)
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=True,
                            payload={
                                "team_name": team_name,
                                "session_ids": [],
                                "deleted": True,
                            },
                            metadata=request.metadata,
                        )
                else:
                    checkpoint_resp = await self._ensure_persistent_checkpointer_response(request)
                    if checkpoint_resp is not None:
                        resp = checkpoint_resp
                    else:
                        from jiuwenswarm.agents.harness.team import (
                            kv_cache_hooks as team_kv_cache_hooks,
                        )

                        for team_session_id in team_session_ids:
                            await team_kv_cache_hooks.stop_runtime_before_terminal_delete(
                                stop_team_session_runtime_across_managers,
                                session_id=team_session_id,
                                reason="team.delete: ",
                            )

                        runtime_deleted = await Runner.delete_agent_team(
                            team_name=team_name,
                            session_ids=team_session_ids,
                            force=True,
                        )
                        if not runtime_deleted:
                            resp = AgentResponse(
                                request_id=request.request_id,
                                channel_id=request.channel_id,
                                ok=False,
                                payload={
                                    "error": "agent team runtime cleanup failed",
                                    "code": "DELETE_FAILED",
                                    "team_name": team_name,
                                    "deleted": False,
                                },
                                metadata=request.metadata,
                            )
                        else:
                            failed_session_ids: list[str] = []
                            for team_session_id in team_session_ids:
                                session_dir = get_agent_sessions_dir() / team_session_id
                                if session_dir.exists():
                                    try:
                                        shutil.rmtree(session_dir)
                                    except Exception as exc:
                                        logger.warning(
                                            "[AgentWebSocketServer] failed to delete local team session dir: "
                                            "session_id=%s error=%s",
                                            team_session_id,
                                            exc,
                                        )
                                        failed_session_ids.append(team_session_id)
                                        continue
                                try:
                                    from jiuwenswarm.server.runtime.session.openclaw_runtime_history import (
                                        delete_openclaw_history,
                                    )

                                    delete_openclaw_history(team_session_id)
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning(
                                        "[AgentWebSocketServer] OpenClaw history cleanup failed: "
                                        "session_id=%s error=%s",
                                        team_session_id,
                                        exc,
                                    )
                                remove_session_metadata_cache(team_session_id)

                            if failed_session_ids:
                                resp = AgentResponse(
                                    request_id=request.request_id,
                                    channel_id=request.channel_id,
                                    ok=False,
                                    payload={
                                        "error": "failed to delete local team session directories",
                                        "code": "DELETE_FAILED",
                                        "team_name": team_name,
                                        "failed_session_ids": failed_session_ids,
                                        "deleted": False,
                                    },
                                    metadata=request.metadata,
                                )
                            else:
                                # agent-core normally removes team_home; retry here because it logs and
                                # suppresses filesystem cleanup failures.
                                entity_store.delete_team_directory(team_name)
                                binding_store.delete(team_name)
                                resp = AgentResponse(
                                    request_id=request.request_id,
                                    channel_id=request.channel_id,
                                    ok=True,
                                    payload={
                                        "team_name": team_name,
                                        "session_ids": team_session_ids,
                                        "deleted": True,
                                    },
                                    metadata=request.metadata,
                                )
            except (TeamBindingStoreError, TeamEntityStoreError) as exc:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc), "code": getattr(exc, "code", "DELETE_FAILED")},
                    metadata=request.metadata,
                )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_session_delete(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir

        target = str((request.params or {}).get("session_id") or "").strip()
        path, _ = resolve_session_dir(target, sessions_root=get_agent_sessions_dir())
        if not target or path is None:
            await self._delete_session_records(ws, request, send_lock)
            return
        locks = getattr(self, "_session_delete_locks", None)
        if locks is None:
            locks = self._session_delete_locks = WeakValueDictionary()
        # A local strong reference keeps this lock alive for holders and waiters.
        lock = locks.setdefault(target, asyncio.Lock())
        deleting = getattr(self, "_deleting_sessions", None)
        if deleting is None:
            deleting = self._deleting_sessions = set()
        counts = getattr(self, "_session_delete_counts", None)
        if counts is None:
            counts = self._session_delete_counts = {}
        counts[target] = counts.get(target, 0) + 1
        deleting.add(target)
        try:
            async with lock:
                # The RPC caller can disappear, but runtime and record cleanup
                # still own the barrier until their entire operation finishes.
                await await_request_cleanup(self._delete_session_records(ws, request, send_lock))
        finally:
            counts[target] -= 1
            if counts[target] == 0:
                counts.pop(target)
                deleting.discard(target)

    async def _delete_session_records(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> bool:
        """Delete a single session and its recoverable runtime state."""
        from openjiuwen.core.runner import Runner
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata
        from jiuwenswarm.agents.harness.team import get_team_manager

        params = request.params if isinstance(request.params, dict) else {}
        target = str(params.get("session_id") or "").strip()
        if not target:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session_id is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        else:
            from jiuwenswarm.server.runtime.session.session_history import resolve_session_dir

            session_dir, invalid_reason = resolve_session_dir(
                target, sessions_root=get_agent_sessions_dir()
            )
            if session_dir is None:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": invalid_reason or "invalid session_id", "code": "BAD_REQUEST"},
                    metadata=request.metadata,
                )
            elif session_dir.exists() and not session_dir.is_dir():
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": "session is not a directory", "code": "BAD_REQUEST"},
                    metadata=request.metadata,
                )
            else:
                metadata = get_session_metadata(target)
                is_team_mode = self._is_team_metadata_mode(metadata)
                team_name = str(metadata.get("team_name") or "").strip()
                channel_id = str(metadata.get("channel_id") or request.channel_id or "").strip() or None
                # 先等在途创建落地再拆：warm pool 的 prepare 尾巴（adapter 注册 +
                # start_interaction + warmup）可能仍在后台跑，此时 cancel 找不到适配器
                # （空转）、cleanup 又会把"刚注册"的运行态判成删不掉 → DELETE_FAILED。
                wait_prewarm = getattr(self._agent_manager, "wait_for_session_prewarm", None)
                if callable(wait_prewarm):
                    # 有界等待：超时、预热任务自身异常或被取消都只缩短等待，
                    # 绝不能在 cancel/cleanup 之前把 delete 中断掉（否则既无回包
                    # 也不清理运行态）。asyncio.wait 不会把任务异常抛给等待者。
                    waiter = asyncio.ensure_future(wait_prewarm(target))
                    try:
                        done, _ = await asyncio.wait(
                            {waiter}, timeout=_SESSION_PREWARM_WAIT_SEC
                        )
                    except asyncio.CancelledError:
                        waiter.cancel()
                        raise
                    if not done:
                        waiter.cancel()
                        logger.warning(
                            "[AgentWebSocketServer] session.delete: session prewarm still "
                            "running after %.1fs, continuing teardown session_id=%s",
                            _SESSION_PREWARM_WAIT_SEC,
                            target,
                        )
                    elif not waiter.cancelled() and waiter.exception() is not None:
                        logger.warning(
                            "[AgentWebSocketServer] session.delete: session prewarm failed, "
                            "continuing teardown session_id=%s error=%s",
                            target,
                            waiter.exception(),
                        )
                if not is_team_mode:
                    # session.delete must also stop what the session *does*, not
                    # just erase its records: an in-flight round keeps streaming
                    # and re-persists the session dir right after rmtree(), which
                    # is exactly why session.list resurrects a "deleted" session
                    # and the chat stream never ends. Cancel the round first via
                    # the same chat.interrupt routing used by _handle_cancel.
                    # Team sessions own their teardown through
                    # team_manager.delete_session_runtime below — skip to avoid
                    # double cancellation.
                    if not await self._cancel_inflight_round_for_delete(request, target):
                        resp = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                            ok=False, payload={
                                "code": "DELETE_FAILED",
                                "error": "session runtime cleanup failed",
                                "detail": "in-flight round cancellation failed; session runtime retained",
                            })
                        async with send_lock:
                            await send_wire_payload(ws, encode_agent_response_for_wire(resp, response_id=request.request_id))
                        return False
                    cleanup = getattr(self._agent_manager, "cleanup_session_runtime", None)
                    if callable(cleanup):
                        try:
                            await await_request_cleanup(cleanup(
                                channel_id=channel_id or request.channel_id or "", session_id=target))
                        except Exception as exc:
                            resp = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                ok=False, payload={
                                    "code": "DELETE_FAILED",
                                    "error": "session runtime cleanup failed",
                                    "detail": str(exc)[:300],
                                })
                            async with send_lock:
                                await send_wire_payload(ws, encode_agent_response_for_wire(resp, response_id=request.request_id))
                            return False
                checkpoint_resp = await self._ensure_persistent_checkpointer_response(request)
                if checkpoint_resp is not None:
                    resp = checkpoint_resp
                else:
                    if not is_team_mode:
                        from jiuwenswarm.server.runtime.session.kv_cache_product_hooks import (
                            evict_plan_session,
                        )

                        await evict_plan_session(
                            session_id=target,
                            agent_manager=self._agent_manager,
                            channel_id=channel_id,
                        )
                    try:
                        from openjiuwen.core.sys_operation.shell_process_registry import (
                            kill_shell_processes_for_session_tree,
                        )

                        killed = kill_shell_processes_for_session_tree(target)
                        if killed:
                            logger.info(
                                "[AgentWebSocketServer] session.delete: killed %d shell "
                                "process(es) session=%s",
                                killed,
                                target,
                            )
                    except Exception:
                        logger.debug(
                            "[AgentWebSocketServer] session.delete: kill_shell_processes "
                            "failed session=%s",
                            target,
                            exc_info=True,
                        )
                    try:
                        from jiuwenswarm.agents.harness.common.tools.background_notifier import (
                            cleanup_background_tasks,
                        )

                        removed_tasks = await cleanup_background_tasks(target)
                        if removed_tasks:
                            logger.info(
                                "[AgentWebSocketServer] session.delete: removed %d background "
                                "task(s) session=%s",
                                removed_tasks,
                                target,
                            )
                    except Exception:
                        logger.debug(
                            "[AgentWebSocketServer] session.delete: background task cleanup "
                            "failed session=%s",
                            target,
                            exc_info=True,
                        )
                    runtime_error = ""
                    try:
                        if is_team_mode:
                            team_manager = get_team_manager(channel_id)
                            deleted = await team_manager.delete_session_runtime(
                                target,
                                reason="session.delete: ",
                            )
                            if not deleted:
                                runtime_error = "team runtime teardown declined (team still active)"
                        else:
                            await Runner.release(target)
                            deleted = True
                    except Exception as exc:
                        logger.warning(
                            "[AgentWebSocketServer] session.delete runtime cleanup failed: session_id=%s error=%s",
                            target,
                            exc,
                        )
                        runtime_error = str(exc)[:300]
                        deleted = False

                    if not deleted:
                        payload: dict[str, Any] = {
                            "error": "session runtime cleanup failed",
                            "code": "DELETE_FAILED",
                        }
                        if runtime_error:
                            payload["detail"] = runtime_error
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload=payload,
                            metadata=request.metadata,
                        )
                    else:
                        if session_dir.exists():
                            shutil.rmtree(session_dir)
                        try:
                            from jiuwenswarm.server.runtime.session.openclaw_runtime_history import (
                                delete_openclaw_history,
                            )

                            delete_openclaw_history(target)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[AgentWebSocketServer] OpenClaw history cleanup failed: "
                                "session_id=%s error=%s",
                                target,
                                exc,
                            )
                        _plan_exited_sessions.discard(target)
                        _plan_active_sessions.discard(target)
                        remove_session_metadata_cache(target)
                        if is_team_mode:
                            try:
                                from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store

                                get_team_binding_store().unbind_session(
                                    team_name=team_name or None,
                                    session_id=target,
                                )
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "[AgentWebSocketServer] failed to unbind deleted team session: "
                                    "session_id=%s team_name=%s error=%s",
                                    target,
                                    team_name,
                                    exc,
                                )
                            # 级联清理团队 DB 目录（team_home），防磁盘缓慢累积
                            if team_name:
                                try:
                                    from jiuwenswarm.server.runtime.expert.expert_service import (
                                        cleanup_expert_group_team_db,
                                    )

                                    cleanup_expert_group_team_db(team_name)
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning(
                                        "[AgentWebSocketServer] team DB cleanup failed: "
                                        "session_id=%s team_name=%s error=%s",
                                        target,
                                        team_name,
                                        exc,
                                    )
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=True,
                            payload={"session_id": target},
                            metadata=request.metadata,
                        )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        return bool(resp.ok)

    async def _terminate_session_streams(
        self, request: AgentRequest, cancel_agent=None, *, cleanup_runtime: bool = False,
    ) -> bool:
        """Cancel each matching owner once and await one retained shutdown job.

        Legacy boolean callers, such as session.delete, must keep the old
        "cancellation accepted and cleanup completed" contract.
        """
        result = await self._terminate_session_streams_result(
            request, cancel_agent, cleanup_runtime=cleanup_runtime,
        )
        return result.legacy_ok

    async def _terminate_session_streams_result(
        self, request: AgentRequest, cancel_agent=None, *, cleanup_runtime: bool = False,
    ) -> _TerminateStreamsResult:
        """Cancel each matching owner once and report stop vs cleanup state.

        ``accepted`` means the stop signal was dispatched for this session.
        ``completed`` means the retained shutdown job finished successfully.
        RPC callers may accept a completed=false result as "cleanup pending".
        """
        sid = request.session_id or "default"
        target = (request.params or {}).get("request_id")
        # A disconnect cleanup may join an earlier manual stop, but must still
        # perform its additional runtime teardown under the same RPC deadline.
        key = (sid, str(target or ""), cleanup_runtime)
        jobs = getattr(self, "_stream_shutdown_jobs", None)
        if jobs is None:
            jobs = self._stream_shutdown_jobs = {}
        states = getattr(self, "_stream_shutdown_states", None)
        if states is None:
            states = self._stream_shutdown_states = {}

        job = jobs.get(key)
        if job is not None and job.done():
            states.pop(key, None)
            job = None

        state = states.get(key)
        if state is None:
            state = {"accepted": None, "error": None}

        if job is None:
            entries = getattr(self, "_session_stream_tasks", {}).get(sid, {})
            ids = getattr(self, "_session_stream_requests", {})
            owners = [task for task in list(entries) if not task.done()
                      and task is not asyncio.current_task()
                      and (not target or ids.get(task) == target)]
            # A delayed cancel for an old round must not touch a newer owner.
            if target and not owners and any(not task.done() for task in entries):
                states.pop(key, None)
                return _TerminateStreamsResult(True, True, None)
            owner_requests = {task: ids.get(task) for task in owners}
            for task in owners:
                event = entries[task]
                if not event.is_set():
                    event.set()
                    task.cancel()

            related = [(other_key, pending) for other_key, pending in jobs.items()
                       if other_key[0] == sid and not pending.done()
                       and other_key != key]

            state = {"accepted": True, "error": None}
            states[key] = state

            async def shutdown():
                succeeded = True
                try:
                    if related:
                        # A stop followed by delete shares the same adapter
                        # shutdown, while still joining any additional owners.
                        related_states = [states.get(other_key) for other_key, _ in related]
                        results = await asyncio.gather(*[pending for _, pending in related], return_exceptions=True)
                        completed = all(result is True for result in results)
                        accepted = not any(
                            related_state is not None
                            and related_state.get("accepted") is False
                            for related_state in related_states
                        )
                        state["accepted"] = accepted
                        if not completed:
                            succeeded = False
                    elif cancel_agent is not None:
                        try:
                            response = await cancel_agent()
                            if response is None:
                                state["accepted"] = True
                            else:
                                payload = response.payload if isinstance(response.payload, dict) else {}
                                if isinstance(response, AgentResponse) and (
                                    not response.ok or payload.get("success") is False
                                ):
                                    state["accepted"] = False
                                    state["error"] = str(
                                        payload.get("error")
                                        or payload.get("message")
                                        or "cancellation rejected"
                                    )
                                    succeeded = False
                        except Exception as exc:
                            state["accepted"] = False
                            state["error"] = str(exc)[:300]
                            succeeded = False
                            logger.warning(
                                "[AgentWebSocketServer] session cancellation dispatch failed: session=%s",
                                sid,
                                exc_info=True,
                            )
                    else:
                        state["accepted"] = True

                    results = await asyncio.gather(*owners, return_exceptions=True)
                    for owner, result in zip(owners, results):
                        if isinstance(result, Exception):
                            succeeded = False
                            logger.warning(
                                "[AgentWebSocketServer] stream task cleanup failed: "
                                "session=%s request_id=%s error=%s",
                                sid, owner_requests[owner], result,
                                exc_info=(type(result), result, result.__traceback__),
                            )
                            state["error"] = str(result)
                    if cleanup_runtime:
                        # Even a failed stream finalizer may leave recoverable
                        # runtime state. Try this only after all owners have exited.
                        cleaned = await self._cleanup_client_disconnect_session_runtime(request)
                        if not cleaned:
                            succeeded = False
                            state["error"] = state.get("error") or "client disconnect runtime cleanup failed"
                    return succeeded
                except Exception as exc:
                    succeeded = False
                    # Only owner/cleanup failures reach here after dispatch;
                    # they do not invalidate an already accepted stop signal.
                    state["error"] = str(exc)[:300]
                    logger.warning(
                        "[AgentWebSocketServer] session cancellation failed: session=%s",
                        sid,
                        exc_info=True,
                    )
                    return succeeded

            job = asyncio.create_task(shutdown(), name=f"session-shutdown-{sid}")
            jobs[key] = job

            def finished(task):
                if jobs.get(key) is task:
                    jobs.pop(key, None)
                states.pop(key, None)

            job.add_done_callback(finished)

        done, _ = await asyncio.wait({job}, timeout=getattr(self, "_stream_cancel_timeout", 5.0))
        if not done:
            return _TerminateStreamsResult(
                accepted=state.get("accepted") is not False,
                completed=False,
                error=state.get("error"),
            )

        try:
            completed = bool(job.result())
        except Exception as exc:
            completed = False
            state["error"] = state.get("error") or str(exc)[:300]

        accepted = state.get("accepted") is not False
        if accepted and not completed:
            state["error"] = state.get("error") or "session runtime cleanup pending or failed"
        return _TerminateStreamsResult(
            accepted=bool(accepted),
            completed=completed,
            error=state.get("error"),
        )

    async def _cancel_inflight_round_for_delete(
        self, request: AgentRequest, target: str
    ) -> bool:
        """Stop the request owner even if its adapter has not been cached yet."""
        channel_id = request.channel_id or "default"
        lookup = getattr(self._agent_manager, "get_agent_for_session", None)
        agent = lookup(channel_id, target) if callable(lookup) else None
        cancel_request = AgentRequest(
            request_id=f"session.delete-cancel-{target[:16]}",
            channel_id=channel_id,
            session_id=target,
            req_method=ReqMethod.CHAT_CANCEL,
            params={"session_id": target, "intent": "cancel"},
        )
        # Delete always targets every in-flight turn, never the RPC's own id.
        async def cancel_agent():
            return await agent.process_message(cancel_request) if agent is not None else None

        return await self._terminate_session_streams(cancel_request, cancel_agent)

    async def _resolve_rewind_agent(
        self,
        channel_id: str,
        session_id: str | None = None,
    ) -> tuple[Any, Any] | None:
        """Return (deep_agent, react_agent) for rewind context rebuild.

        Prefer the live **session-scoped** DeepAgent used by chat.send.
        Root ``agent.get_instance()`` is a separate DeepAgent whose
        context_engine / ``_interaction_session`` are not the ones the next
        user turn will read — updating them leaves the model still seeing
        rewound turns.
        """
        agent = self._agent_manager.get_agent_nowait(
            channel_id=channel_id or "default"
        )
        if agent is None:
            return None

        deep_agent = None
        sid = str(session_id or "").strip()
        if sid:
            adapter = self._resolve_adapter(agent)
            if adapter is not None:
                # Already session-scoped (rare): use it directly.
                if getattr(adapter, "_is_session_scoped_adapter", False):
                    deep_agent = getattr(adapter, "_instance", None)
                else:
                    get_cached = getattr(adapter, "_get_cached_session_adapter", None)
                    if callable(get_cached):
                        session_adapter = get_cached(sid)
                        if session_adapter is not None:
                            deep_agent = getattr(session_adapter, "_instance", None)
                            if deep_agent is None:
                                logger.warning(
                                    "[AgentWS] rewind: cached session adapter has no "
                                    "instance for session_id=%s",
                                    sid,
                                )

        if deep_agent is None:
            # Fallback: no live session adapter yet (e.g. rewind before any chat
            # on this process). Checkpointer-only rebuild still helps cold start,
            # so build the root DeepAgent here if it has not been needed yet.
            deep_agent = await agent.ensure_instance()
            if deep_agent is not None and sid:
                logger.info(
                    "[AgentWS] rewind: no session-scoped DeepAgent for %s; "
                    "falling back to root instance",
                    sid,
                )

        if deep_agent is None:
            return None
        react_agent = deep_agent.react_agent
        if react_agent is None:
            return None
        return (deep_agent, react_agent)

    @staticmethod
    def _send_error_response(ws: Any, request: AgentRequest,
                              send_lock: asyncio.Lock, error: str,
                              code: str | None = None) -> dict[str, Any]:
        """Build an error AgentResponse wire payload."""
        payload: dict[str, Any] = {"error": error}
        if code:
            payload["code"] = code
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload=payload,
            metadata=request.metadata,
        )
        return encode_agent_response_for_wire(
            resp,
            response_id=request.request_id,
        )

    async def _handle_session_rewind_full(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock,
        restore_files: bool = False,
        compact: bool = False,
    ) -> None:
        """Full rewind: truncate history.json + context_engine + update checkpointer."""
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            rewind_session,
            rewind_session_context,
        )

        params = request.params if isinstance(request.params, dict) else {}
        target_sid = str(params.get("session_id") or request.session_id or "").strip()
        turn_index = params.get("turn_index")
        compact_summary = params.get("compact_summary") if compact else None
        direction = str(params.get("direction") or "from").strip() if compact else "from"
        summarized_count = int(params.get("summarized_count", 0) or 0) if compact else 0

        if not target_sid or turn_index is None:
            wire = AgentWebSocketServer._send_error_response(
                ws, request, send_lock,
                "session_id and turn_index required", "BAD_REQUEST",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            turn_index = int(turn_index)
        except (ValueError, TypeError):
            wire = AgentWebSocketServer._send_error_response(
                ws, request, send_lock,
                "turn_index must be integer", "BAD_REQUEST",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            # Step 1: Optionally restore files first
            restore_result: dict[str, Any] = {}
            if restore_files:
                from jiuwenswarm.agents.harness.common.session_ops_service import restore_session_files
                restore_result = restore_session_files(session_id=target_sid, turn_index=turn_index)

            # Step 2: Truncate history.json (local file operation)
            # "up_to" direction: keep messages from turn_index onward, summarize the prefix.
            # compact_partial_session handles this correctly (rewind_session only supports
            # the "from" direction — keeping the prefix and truncating the tail).
            if compact and direction == "up_to":
                from jiuwenswarm.agents.harness.common.session_ops_service import compact_partial_session
                rewind_result = compact_partial_session(
                    session_id=target_sid,
                    turn_index=turn_index,
                    direction="up_to",
                    llm_summary=compact_summary,
                )
            else:
                rewind_result = rewind_session(session_id=target_sid, turn_index=turn_index)

            # Step 3: Truncate context_engine in-place + persist to checkpointer.
            # rewind_session_context reads the already-truncated history.json and
            # converts ALL records to context messages, so it naturally produces the
            # correct result for both "from" and "up_to" directions.
            context_ok = False
            pair = await self._resolve_rewind_agent(
                request.channel_id or "default",
                session_id=target_sid,
            )
            if pair is None:
                logger.warning(
                    "[AgentWS] session.rewind: no agent for context rebuild "
                    "(session_id=%s channel=%s); history truncated but model "
                    "context may still contain rewound turns",
                    target_sid,
                    request.channel_id,
                )
            else:
                deep_agent, _react_agent = pair
                try:
                    context_ok = await rewind_session_context(
                        deep_agent=deep_agent,
                        session_id=target_sid,
                        turn_index=turn_index,
                    )
                except Exception as exc:
                    logger.warning(
                        "[AgentWS] session.rewind context truncation failed: %s", exc,
                    )
                if not context_ok:
                    logger.warning(
                        "[AgentWS] session.rewind: history truncated but "
                        "rewind_context=false (session_id=%s)",
                        target_sid,
                    )

            payload = {**rewind_result, "rewind_context": context_ok}
            if restore_files:
                payload["restored_files"] = restore_result.get("restored_files", [])
                payload["deleted_files"] = restore_result.get("deleted_files", [])
                payload["restore_errors"] = restore_result.get("errors", [])

            # Step 4: For compact mode, append boundary + rewind_summary + compact_summary records.
            # compact_partial_session already writes these for "up_to", so only append for "from".
            if compact and direction == "from":
                import uuid as _uuid
                import time as _time
                from jiuwenswarm.server.runtime.session.session_history import append_history_record
                request_id = str(_uuid.uuid4())
                now = _time.time()

                short_text = (
                    f"Summarized {summarized_count} messages from this point."
                    if direction == "from"
                    else f"Summarized {summarized_count} messages up to this point."
                )

                append_history_record(
                    session_id=target_sid,
                    request_id=request_id,
                    channel_id=request.channel_id or "tui",
                    role="assistant",
                    event_type="context.compact_boundary",
                    content="Conversation compacted",
                    timestamp=now,
                    extra={
                        "compact_metadata": {
                            "trigger": "manual_rewind",
                            "direction": direction,
                            "turn_index": turn_index,
                            "summarized_messages": summarized_count,
                        },
                    },
                )

                append_history_record(
                    session_id=target_sid,
                    request_id=request_id,
                    channel_id=request.channel_id or "tui",
                    role="assistant",
                    event_type="context.rewind_summary",
                    content=short_text,
                    timestamp=now + 0.001,
                    extra={
                        "compact_metadata": {
                            "trigger": "manual_rewind",
                            "direction": direction,
                            "turn_index": turn_index,
                            "summarized_messages": summarized_count,
                        },
                        "is_compact_summary": True,
                    },
                )

                if isinstance(compact_summary, str) and compact_summary.strip():
                    append_history_record(
                        session_id=target_sid,
                        request_id=request_id,
                        channel_id=request.channel_id or "tui",
                        role="assistant",
                        event_type="context.compact_summary",
                        content=compact_summary.strip(),
                        timestamp=now + 0.002,
                        extra={
                            "compact_metadata": {
                                "trigger": "manual_rewind",
                                "direction": direction,
                                "turn_index": turn_index,
                                "summarized_messages": summarized_count,
                            },
                            "is_compact_summary": True,
                            "transcript_only": True,
                        },
                    )

                payload["summarized_messages"] = summarized_count

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
                metadata=request.metadata,
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        except Exception as exc:
            logger.exception("[AgentWS] session.rewind failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
                metadata=request.metadata,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_session_rewind_context(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Truncate history.json + in-memory context_engine for a session."""
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            rewind_session,
            rewind_session_context,
        )

        params = request.params if isinstance(request.params, dict) else {}
        target_sid = str(params.get("session_id") or request.session_id or "").strip()
        turn_index = params.get("turn_index")

        if not target_sid or turn_index is None:
            wire = AgentWebSocketServer._send_error_response(
                ws, request, send_lock,
                "session_id and turn_index required", "BAD_REQUEST",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            turn_index = int(turn_index)
        except (ValueError, TypeError):
            wire = AgentWebSocketServer._send_error_response(
                ws, request, send_lock,
                "turn_index must be integer", "BAD_REQUEST",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        pair = await self._resolve_rewind_agent(
            request.channel_id or "default",
            session_id=target_sid,
        )
        if pair is None:
            wire = AgentWebSocketServer._send_error_response(
                ws, request, send_lock, "no agent instance available",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        deep_agent, _react_agent = pair

        try:
            # Truncate history.json first so rewind_session_context reads the
            # correct truncated state (the new implementation rebuilds context
            # from history.json on disk).
            rewind_result = rewind_session(session_id=target_sid, turn_index=turn_index)
            context_ok = await rewind_session_context(
                deep_agent=deep_agent,
                session_id=target_sid,
                turn_index=turn_index,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={**rewind_result, "rewind_context": context_ok},
                metadata=request.metadata,
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        except Exception as exc:
            logger.exception("[AgentWS] session.rewind_context failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
                metadata=request.metadata,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_permissions_config(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 permissions.* E2A 请求（与 Web ``register_method`` 同名 method）。"""
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import \
            dispatch_permissions_config_request

        from jiuwenswarm.server.security_config_rpc import (
            dispatch_security_config_request,
            is_security_config_method,
        )
        from jiuwenswarm.server.security_config_legacy_rpc import (
            dispatch_managed_permissions_request,
            is_managed_permissions_method,
        )
        from jiuwenswarm.common.security_config_service import SecurityConfigService

        service = SecurityConfigService()
        try:
            managed_legacy = service.is_initialized() and is_managed_permissions_method(request.req_method)
        except RuntimeError as exc:
            resp = AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id,
                ok=False, payload={"error": str(exc), "code": "SOURCE_UNAVAILABLE"},
                metadata=request.metadata,
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        if is_security_config_method(request.req_method) or managed_legacy:
            try:
                apply_lock = getattr(self, "_security_config_apply_lock", None)
                if apply_lock is None:
                    apply_lock = self._security_config_apply_lock = asyncio.Lock()
                async with apply_lock:
                    if managed_legacy:
                        payload = await dispatch_managed_permissions_request(
                            request.req_method, request.params or {},
                            agent_manager=self._agent_manager,
                            restart_sandboxes=self._restart_configured_sandboxes,
                            service=service,
                        )
                    else:
                        payload = await dispatch_security_config_request(
                            request.req_method, request.params or {},
                            agent_manager=self._agent_manager,
                            restart_sandboxes=self._restart_configured_sandboxes,
                            service=service,
                        )
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=payload.get("applied", True), payload=payload,
                    metadata=request.metadata,
                )
            except Exception as exc:
                logger.exception("[security.config] request failed: %s", exc)
                code = "NOT_FOUND" if isinstance(exc, LookupError) else "BAD_REQUEST" if isinstance(exc, ValueError) else "SECURITY_CONFIG_FAILED"
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=False, payload={"error": str(exc), "code": code},
                    metadata=request.metadata,
                )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        apply_lock = getattr(self, "_security_config_apply_lock", None)
        if apply_lock is None:
            apply_lock = self._security_config_apply_lock = asyncio.Lock()
        used_legacy_direct = False
        async with apply_lock:
            try:
                if service.is_initialized() and is_managed_permissions_method(request.req_method):
                    payload = await dispatch_managed_permissions_request(
                        request.req_method, request.params or {},
                        agent_manager=self._agent_manager,
                        restart_sandboxes=self._restart_configured_sandboxes,
                        service=service,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id, channel_id=request.channel_id,
                        ok=payload.get("applied", True), payload=payload,
                        metadata=request.metadata,
                    )
                else:
                    used_legacy_direct = True
                    resp = dispatch_permissions_config_request(request)
            except Exception as exc:
                logger.exception("[security.config] legacy request failed: %s", exc)
                code = "NOT_FOUND" if isinstance(exc, LookupError) else "BAD_REQUEST" if isinstance(exc, ValueError) else "SOURCE_UNAVAILABLE"
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=False, payload={"error": str(exc), "code": code},
                    metadata=request.metadata,
                )

        # After any successful mutation (delete / update / set / create),
        # reload agent config so the PermissionInterruptRail picks up the
        # change immediately instead of waiting for the next tool call's
        # get_permissions_snapshot refresh.
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            get_permissions_read_only_req_methods,
        )

        if resp.ok and used_legacy_direct and request.req_method not in get_permissions_read_only_req_methods():
            # 后台异步重载: 不阻塞权限 RPC 回包(避免 reload 慢导致 AgentServer
            # request timed out)。reload_agents_config 内部有 _reload_lock 串行化
            # + fingerprint 去重,fire-and-forget 安全。
            reload_task = asyncio.create_task(
                self._agent_manager.reload_agents_config(get_config(), None)
            )
            _background_permission_reload_tasks.add(reload_task)
            reload_task.add_done_callback(_background_permission_reload_tasks.discard)
            reload_task.add_done_callback(_log_permission_reload_failure)

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_sandbox_config(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 sandbox.* 配置 E2A 请求 (officeAce 经 WS 控制沙箱开关/启动方式/文件/网络)."""
        from jiuwenswarm.server.sandbox_config_rpc import dispatch_sandbox_config_request
        from jiuwenswarm.server.security_config_rpc import (
            dispatch_managed_sandbox_request, is_managed_sandbox_method,
        )
        from jiuwenswarm.common.security_config_service import SecurityConfigService

        service = SecurityConfigService()
        try:
            managed_sandbox = is_managed_sandbox_method(request.req_method) and service.is_initialized()
        except RuntimeError as exc:
            resp = AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id,
                ok=False, payload={"error": str(exc), "code": "SOURCE_UNAVAILABLE"},
                metadata=request.metadata,
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        if managed_sandbox:
            try:
                apply_lock = getattr(self, "_security_config_apply_lock", None)
                if apply_lock is None:
                    apply_lock = self._security_config_apply_lock = asyncio.Lock()
                async with apply_lock:
                    payload = await dispatch_managed_sandbox_request(
                        request.req_method, request.params or {},
                        restart_sandboxes=self._restart_configured_sandboxes,
                        service=service,
                    )
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=payload.get("applied", True), payload=payload,
                    metadata=request.metadata,
                )
            except Exception as exc:
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=False, payload={"error": str(exc), "code": "SANDBOX_CONFIG_FAILED"},
                    metadata=request.metadata,
                )
        elif request.req_method == ReqMethod.SANDBOX_RESTART:
            try:
                payload = await self._restart_configured_sandboxes(request.params or {})
                resp = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                     ok=True, payload=payload, metadata=request.metadata)
            except Exception as exc:
                resp = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                     ok=False, payload={"error": str(exc), "code": "SANDBOX_RESTART_FAILED"},
                                     metadata=request.metadata)
        else:
            if request.req_method == ReqMethod.SANDBOX_ENABLED_SET:
                from jiuwenswarm.server.sandbox_config_rpc import _apply_sandbox_change

                # The legacy switch must await readiness too; do not also enqueue
                # its usual background apply, which could race a following update.
                resp = dispatch_sandbox_config_request(request, apply_enabled=False)
                if resp.ok:
                    try:
                        await _apply_sandbox_change("enabled", strict=True)
                    except Exception as exc:
                        resp = AgentResponse(
                            request_id=request.request_id, channel_id=request.channel_id,
                            ok=False, payload={"error": str(exc), "code": "SANDBOX_CONFIG_FAILED"},
                            metadata=request.metadata,
                        )
            else:
                resp = dispatch_sandbox_config_request(request)
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _restart_configured_sandboxes(self, params: dict) -> dict:
        """Apply saved network policy and recreate sandboxes with saved file rules."""
        if params:
            raise ValueError("sandbox.restart accepts no parameters (scope: all active sandboxes)")
        if get_sandbox_endpoint().get("type") != "jiuwenbox":
            raise ValueError("sandbox.restart currently supports jiuwenbox only")
        runtime = get_sandbox_runtime()
        if not runtime.get("enabled"):
            raise ValueError("sandbox is disabled")
        from jiuwenswarm.server.sandbox_config_rpc import apply_sandbox_policy_for_restart

        # Network egress is owned by the service. Wait for its saved policy before
        # recreating instances; never acknowledge a queued background reload.
        service_reloaded = await apply_sandbox_policy_for_restart(
            getattr(self, "_bootstrap_internal_jiuwenbox", None),
        )
        adapters = []
        launchers = set()
        pending = []
        for agents in list(self._agent_manager.agents.values()):
            for agent in list(agents.values()):
                pending.append(self._resolve_adapter(agent))
        pending.reverse()
        visited = set()
        while pending:
            adapter = pending.pop()
            if adapter is None or id(adapter) in visited:
                continue
            visited.add(id(adapter))
            # Root adapters dispatch execution to session-owned adapters, which
            # hold the live SysOperation cards. Visit children before deduplication.
            pending.extend(reversed(list(getattr(adapter, "_session_adapters", {}).values())))
            if not hasattr(adapter, "apply_sandbox_runtime_patch"):
                continue
            # A port change can replace a registered sysop while older sessions
            # still retain its previous card. Rebind before launcher deduplication.
            refresh_binding = getattr(adapter, "refresh_sandbox_runtime_binding", None)
            if refresh_binding is not None:
                refresh_binding()
            card = getattr(adapter, "_sys_operation_card", None)
            gateway = getattr(card, "gateway_config", None)
            launcher = getattr(gateway, "launcher_config", None)
            if launcher is not None:
                if id(launcher) in launchers:
                    continue
                launchers.add(id(launcher))
            adapters.append(adapter)
        restarted = 0
        # Finish old Windows ACL cleanup for every scope before installing any
        # replacement ACLs. Otherwise a later old instance can undo an earlier new one.
        for adapter in adapters:
            await adapter.apply_sandbox_runtime_patch(
                runtime, files_changed=True, strict=True, prepare_only=True,
            )
        failures = []
        for index, adapter in enumerate(adapters):
            try:
                if await adapter.apply_sandbox_runtime_patch(runtime, files_changed=True, strict=True):
                    restarted += 1
            except Exception as exc:
                card = getattr(adapter, "_sys_operation_card", None)
                identity = getattr(card, "id", None) or f"adapter[{index}]"
                failures.append(f"{identity}: {exc}")
        if failures:
            raise RuntimeError(
                f"Sandbox rebuild partially failed: restarted={restarted}, failed={len(failures)}; "
                + "; ".join(failures)
                + ". Retry sandbox.restart to apply the saved policy."
            )
        from jiuwenswarm.common.config import get_sandbox_startup_mode

        return {"restarted": restarted, "scope": "all_active_sandboxes",
                "status": "applied" if restarted or service_reloaded else "no_active_sandboxes",
                **({"network_status": "externally_managed"}
                   if get_sandbox_startup_mode() != "internal" else {})}

    async def _get_conversation_history_async(
        self,
        session_id: str,
        page_idx: int | None = None,
        *,
        cursor_protocol: bool = False,
        cursor: str | None = None,
        limit: int = _HISTORY_PAGE_SIZE,
        max_bytes: int = _HISTORY_CURSOR_DEFAULT_MAX_BYTES,
    ) -> dict[str, Any] | None:
        """Keep full-history parsing off the loop, with one read per session."""
        locks = getattr(self, "_history_read_locks", None)
        if locks is None:
            locks = self._history_read_locks = WeakValueDictionary()
        session_key = session_id.strip() if isinstance(session_id, str) else ""
        lock = locks.get(session_key)
        if lock is None:
            lock = locks[session_key] = asyncio.Lock()
        tasks = getattr(self, "_history_read_tasks", None)
        if tasks is None:
            tasks = self._history_read_tasks = set()

        await lock.acquire()
        try:
            if cursor_protocol:
                task = asyncio.create_task(asyncio.to_thread(
                    self.get_conversation_history_cursor,
                    session_id=session_id,
                    cursor=cursor,
                    limit=limit,
                    max_bytes=max_bytes,
                ))
            else:
                task = asyncio.create_task(asyncio.to_thread(
                    self.get_conversation_history,
                    session_id=session_id,
                    page_idx=page_idx,
                ))
        except BaseException:
            lock.release()
            raise
        tasks.add(task)

        def finished(work: asyncio.Task) -> None:
            tasks.discard(work)
            lock.release()
            # The request may have gone away while the worker was still running.
            if not work.cancelled():
                work.exception()

        task.add_done_callback(finished)
        # Cancelling a request cannot stop its thread. Keep its lock and task
        # alive until the read really finishes, without delaying cancellation.
        return await asyncio.shield(task)

    async def _handle_history_get(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id")
        page_idx = params.get("page_idx")
        cursor_protocol = "cursor" in params
        request_cursor = params.get("cursor")
        try:
            data = await self._get_conversation_history_async(
                session_id=session_id,
                page_idx=page_idx,
                cursor_protocol=cursor_protocol,
                cursor=request_cursor,
                limit=params.get(
                    "limit",
                    _HISTORY_CURSOR_DEFAULT_LIMIT if cursor_protocol else _HISTORY_PAGE_SIZE,
                ),
                max_bytes=params.get("max_bytes", _HISTORY_CURSOR_DEFAULT_MAX_BYTES),
            )
        except (InvalidHistoryCursor, HistorySnapshotChanged) as exc:
            error_code = (
                "HISTORY_SNAPSHOT_CHANGED"
                if isinstance(exc, HistorySnapshotChanged)
                else "INVALID_HISTORY_CURSOR"
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": error_code},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        if data is None:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "invalid page_idx or session history not found"},
            )
        else:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=data,
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)


    async def _handle_proactive_tick(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Handle proactive.tick request from CronScheduler.

        This is called by Gateway's CronScheduler to trigger a recommendation tick.
        Respects cooldown and daily limits.
        """
        if self._proactive_engine is None:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "ProactiveEngine not initialized"},
            )
        else:
            try:
                # Extract target_channel from params
                params = request.params or {}
                target_channel = params.get("target_channel")

                # Run the tick (respects cooldown and daily limits)
                success = await self._proactive_engine.tick_now(target_channel=target_channel)

                status = "tick_executed" if success else "no_recommendation"
                last_tick = self._proactive_engine.last_tick_at
                if last_tick > 0:
                    status = f"{status} (last_tick_at={last_tick:.0f})"

                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"status": status, "success": success},
                )
            except Exception as e:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(e)},
                )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_snapshot(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
            TeamMonitorHandler,
            TeamNotEstablishedError,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        channel_id = request.channel_id or "web"
        empty_payload = {"members": [], "tasks": [], "team_id": None}

        team_manager = get_team_manager(channel_id)
        monitor_handler = team_manager.get_monitor_handler(session_id) if session_id else None

        snapshot: dict[str, Any] | None = None
        source = "empty"
        if monitor_handler is not None and monitor_handler.is_running:
            try:
                snapshot = await monitor_handler.get_team_snapshot()
                if snapshot is not None:
                    source = "live"
            except Exception as e:
                logger.warning("[AgentWebSocketServer] team.snapshot (live) failed: %s", e)

        def _snapshot_tasks(payload: dict[str, Any] | None) -> list[Any]:
            if not isinstance(payload, dict):
                return []
            tasks = payload.get("tasks")
            return tasks if isinstance(tasks, list) else []

        # History restore often hits this RPC after the monitor has stopped, OR
        # while a live handler is still registered but already returns a truthy
        # empty board ({tasks: [], members: [], team_id: ...}). `if not snapshot`
        # alone would skip DB in that case and leave the frontend with no
        # title/content. Fall back whenever live has no tasks.
        needs_db = snapshot is None or not _snapshot_tasks(snapshot)
        if needs_db and session_id:
            team_name = str(params.get("team_name") or "").strip()
            if not team_name:
                team_name = str(
                    team_manager.get_active_team_name(session_id) or ""
                ).strip()
            if not team_name:
                team_name = str(
                    (get_session_metadata(session_id) or {}).get("team_name") or ""
                ).strip()
            if team_name:
                try:
                    db_snapshot = await TeamMonitorHandler.get_team_snapshot_from_db(
                        session_id, team_name
                    )
                except TeamNotEstablishedError:
                    # 团队从未建立（建团失败/已删除）：确定性状态而非故障，
                    # 空面板即可——降级为 info，避免快照轮询期 WARNING 刷屏。
                    logger.info(
                        "[AgentWebSocketServer] team.snapshot (db) team not established: "
                        "session_id=%s team_name=%s",
                        session_id,
                        team_name,
                    )
                    db_snapshot = None
                except Exception as e:
                    logger.warning(
                        "[AgentWebSocketServer] team.snapshot (db) failed: "
                        "session_id=%s team_name=%s error=%s",
                        session_id,
                        team_name,
                        e,
                    )
                    db_snapshot = None
                # Prefer DB when it has tasks, or when live was missing entirely.
                # If both boards have empty tasks, keep live so in-memory
                # members (if any) are not wiped by an empty DB read.
                if db_snapshot is not None and (
                    snapshot is None or _snapshot_tasks(db_snapshot)
                ):
                    snapshot = db_snapshot
                    source = "db"

        payload = snapshot or empty_payload
        # 滞留活态读时归一（见模块头 _STALE_LIVE_MEMBER_STATUSES 注释）
        if session_id:
            try:
                normalize_stale_member_statuses(
                    payload, await team_manager.session_has_runtime(session_id)
                )
            except Exception as e:
                logger.warning(
                    "[AgentWebSocketServer] team.snapshot stale-status normalize failed: "
                    "session_id=%s error=%s", session_id, e,
                )
        members = payload.get("members") if isinstance(payload, dict) else []
        tasks = _snapshot_tasks(payload if isinstance(payload, dict) else None)
        logger.info(
            "[AgentWebSocketServer] team.snapshot session_id=%s source=%s "
            "tasks_count=%s members_count=%s",
            session_id or "-",
            source if snapshot is not None else "empty",
            len(tasks),
            len(members) if isinstance(members, list) else 0,
        )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=channel_id,
            ok=True,
            payload=payload,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_mq_publish(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Relay one external team event into the active core team runtime."""
        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            build_team_request_metadata,
        )

        session_id = request.session_id or ""
        channel_id = request.channel_id or "web"
        payload = request.params.get("payload")

        if not session_id:
            success, reason = False, "session_id is required"
        elif payload is None:
            success, reason = False, "payload is required"
        elif not isinstance(payload, dict) or payload.get("type") != "team.external_event":
            success, reason = False, "invalid_external_event"
        else:
            success, reason = await get_team_manager(channel_id).interact(
                session_id,
                payload,
                request_metadata=build_team_request_metadata(request),
            )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=channel_id,
            ok=success,
            payload={"published": True} if success else {"error": reason},
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_members_get(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """返回 team human_agent 席位列表供 /join 校验。

        纯查询透传：mismatch 校验与对外文案均在 gateway，server 只查 member、过滤
        human_agent、回 ok/members。查不到或异常 → ok=False（payload 不带文案，由
        gateway 拼"team 不存在"）。
        """
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            query_team_human_members_for_join,
        )

        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id") or request.session_id or ""
        team_name = str(params.get("team_name") or "").strip()
        channel_id = request.channel_id or "web"

        try:
            members_raw = await query_team_human_members_for_join(session_id, team_name)
        except Exception:
            logger.exception(
                "[AgentWebSocketServer] team.members.get failed: session=%s team=%s",
                session_id, team_name,
            )
            members_raw = []
        members = [
            m for m in members_raw
            if isinstance(m, dict) and m.get("role") == "human_agent" and m.get("member_id")
        ]
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=channel_id,
            ok=bool(members),
            payload={"members": members},
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_workflows(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Handle command.workflows RPC — list summaries or get one workflow detail."""
        from jiuwenswarm.agents.harness.team import get_team_manager

        session_id = request.session_id or ""
        channel_id = request.channel_id or "web"
        params = request.params if isinstance(request.params, dict) else {}
        action = str(params.get("action") or "list").strip().lower()
        workflow_id = params.get("workflow_id") or params.get("workflow_run_id")
        wf_id_log = workflow_id.strip() if isinstance(workflow_id, str) else workflow_id

        logger.info(
            "[WF_DBG] command.workflows req channel_id=%s session_id=%s request_id=%s action=%s workflow_id=%s",
            channel_id,
            session_id,
            request.request_id,
            action,
            wf_id_log,
        )

        team_manager = get_team_manager(channel_id)
        workflow_handler = team_manager.get_workflow_handler(session_id)
        source = "live" if workflow_handler is not None else "checkpoint"
        detail_raw_bytes: int | None = None

        if workflow_handler is None:
            # No live handler (runtime not active / torn down by cancel-stop).
            # The snapshot is a read-only pull and must not depend on runtime
            # liveness — fall back to the persisted checkpoint so historical /
            # terminal workflow runs remain queryable after the team session
            # is cancelled or stopped.
            try:
                from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                    restore_workflow_runs,
                )

                restored = restore_workflow_runs(session_id)
                workflows = (
                    [run.to_workflow_run_dict() for run in restored.values()]
                    if restored
                    else []
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[WF_DBG] command.workflows checkpoint_restore_failed session_id=%s error=%s",
                    session_id,
                    exc,
                )
                workflows = []
        else:
            try:
                workflows = workflow_handler.get_workflow_snapshot()
            except Exception as e:
                logger.warning(
                    "[WF_DBG] command.workflows snapshot_failed session_id=%s error=%s",
                    session_id,
                    e,
                )
                workflows = []

        source_count = len(workflows)
        source_bytes = sum(_json_wire_size(item) for item in workflows if isinstance(item, dict))

        if action == "get":
            if not isinstance(workflow_id, str) or not workflow_id.strip():
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={"error": "workflow_id is required for action=get"},
                )
            else:
                target_id = workflow_id.strip()
                match = next(
                    (item for item in workflows if isinstance(item, dict) and item.get("id") == target_id),
                    None,
                )
                if match is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": f"workflow not found: {target_id}"},
                    )
                else:
                    detail_raw_bytes = _json_wire_size(match)
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=True,
                        payload=_build_workflow_detail_payload(match, session_id=session_id),
                    )
        elif action == "get_human_prompt":
            agent_id = params.get("agent_id")
            correlation_id = params.get("correlation_id")
            agent_id_str = agent_id.strip() if isinstance(agent_id, str) and agent_id.strip() else None
            corr_id_str = (
                correlation_id.strip()
                if isinstance(correlation_id, str) and correlation_id.strip()
                else None
            )
            if not isinstance(workflow_id, str) or not workflow_id.strip():
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={"error": "workflow_id is required for action=get_human_prompt"},
                )
            elif not agent_id_str and not corr_id_str:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={"error": "agent_id or correlation_id is required for action=get_human_prompt"},
                )
            else:
                target_id = workflow_id.strip()
                match = next(
                    (item for item in workflows if isinstance(item, dict) and item.get("id") == target_id),
                    None,
                )
                if match is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": f"workflow not found: {target_id}"},
                    )
                else:
                    prompt_payload = _build_workflow_human_prompt_payload(
                        match,
                        session_id=session_id,
                        agent_id=agent_id_str,
                        correlation_id=corr_id_str,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok="error" not in prompt_payload,
                        payload=prompt_payload,
                    )
        else:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=True,
                payload=_build_workflow_list_payload(workflows, session_id=session_id),
            )

        payload = resp.payload if isinstance(resp.payload, dict) else {}
        payload_bytes = _json_wire_size(payload)
        truncated = bool(payload.get("truncated")) if isinstance(payload, dict) else False
        included = len(payload.get("workflows", [])) if payload.get("action") == "list" else None
        error = payload.get("error") if isinstance(payload, dict) and not resp.ok else None
        log_level = logging.WARNING if (not resp.ok or truncated) else logging.INFO
        if action == "list":
            logger.log(
                log_level,
                "[WF_DBG] command.workflows res ok=%s action=list source=%s count=%d source_bytes=%d "
                "payload_bytes=%d included=%d/%d truncated=%s error=%s",
                resp.ok,
                source,
                source_count,
                source_bytes,
                payload_bytes,
                included or 0,
                source_count,
                truncated,
                error,
            )
        else:
            prompt_len = None
            if action == "get_human_prompt" and isinstance(payload, dict):
                human_prompt = payload.get("human_prompt")
                if isinstance(human_prompt, str):
                    prompt_len = len(human_prompt.encode("utf-8"))
            logger.log(
                log_level,
                "[WF_DBG] command.workflows res ok=%s action=%s source=%s workflow_id=%s "
                "raw_bytes=%s payload_bytes=%d truncated=%s prompt_len=%s error=%s",
                resp.ok,
                action,
                source,
                wf_id_log,
                detail_raw_bytes,
                payload_bytes,
                truncated,
                prompt_len,
                error,
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_team_history_get(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """返回 team 模式历史记录的分页，避免与 history.get 并发竞争。

        支持可选 member_name 参数：传入时仅返回与该 member 相关的记录
        （p2p 消息 / @all 广播 / teammate 输出）。
        """
        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id")
        member_name = params.get("member_name")
        channel_id = request.channel_id or "web"

        if not isinstance(session_id, str) or not session_id.strip():
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=False,
                payload={"error": "session_id is required"},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        session_id = session_id.strip()
        try:
            if member_name and isinstance(member_name, str) and member_name.strip():
                records = await asyncio.to_thread(
                    read_member_history_records, session_id, str(member_name).strip()
                )
            else:
                records = await asyncio.to_thread(read_team_history_records, session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[team.history.get] read failed: session_id=%s error=%s", session_id, exc)
            records = []

        sanitized_records = [
            _sanitize_history_record_for_wire(record)
            for record in records
            if isinstance(record, dict)
        ]
        total = len(sanitized_records)
        cursor = _coerce_int(
            params.get("cursor", params.get("offset", 0)),
            default=0,
            minimum=0,
            maximum=max(0, total),
        )
        limit = _coerce_int(
            params.get("limit"),
            default=_TEAM_HISTORY_DEFAULT_LIMIT,
            minimum=1,
            maximum=_TEAM_HISTORY_MAX_LIMIT,
        )
        max_bytes = _coerce_int(
            params.get("max_bytes"),
            default=_TEAM_HISTORY_DEFAULT_MAX_BYTES,
            minimum=_TEAM_HISTORY_MIN_MAX_BYTES,
            maximum=_TEAM_HISTORY_MAX_MAX_BYTES,
        )
        page_records, next_cursor = _select_history_record_page(
            sanitized_records,
            cursor=cursor,
            limit=limit,
            max_bytes=max_bytes,
            session_id=session_id,
        )
        logger.debug(
            "[team.history.get] session_id=%s member=%s total=%d cursor=%d returned=%d next_cursor=%d max_bytes=%d",
            session_id, str(member_name or ""), total, cursor,
            len(page_records), next_cursor, max_bytes,
        )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=channel_id,
            ok=True,
            payload={
                "records": page_records,
                "session_id": session_id,
                "cursor": cursor,
                "next_cursor": next_cursor,
                "has_more": next_cursor < total,
                "total": total,
            },
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_history_get_stream(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id")
        page_idx = params.get("page_idx")
        cursor_protocol = "cursor" in params
        request_cursor = params.get("cursor")
        try:
            data = await self._get_conversation_history_async(
                session_id=session_id,
                page_idx=page_idx,
                cursor_protocol=cursor_protocol,
                cursor=request_cursor,
                limit=params.get(
                    "limit",
                    _HISTORY_CURSOR_DEFAULT_LIMIT if cursor_protocol else _HISTORY_PAGE_SIZE,
                ),
                max_bytes=params.get("max_bytes", _HISTORY_CURSOR_DEFAULT_MAX_BYTES),
            )
        except (InvalidHistoryCursor, HistorySnapshotChanged) as exc:
            error_code = (
                "HISTORY_SNAPSHOT_CHANGED"
                if isinstance(exc, HistorySnapshotChanged)
                else "INVALID_HISTORY_CURSOR"
            )
            error_chunk = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": str(exc),
                    "code": error_code,
                    "session_id": str(session_id or ""),
                    "cursor": request_cursor,
                },
                is_complete=True,
            )
            wire = encode_agent_chunk_for_wire(
                error_chunk,
                response_id=request.request_id,
                sequence=0,
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        if data is None:
            err_chunk = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": "invalid page_idx or session history not found",
                },
                is_complete=True,
            )
            wire = encode_agent_chunk_for_wire(
                err_chunk,
                response_id=request.request_id,
                sequence=0,
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        messages = data.get("messages", [])
        total_pages = data.get("total_pages")
        page = data.get("page_idx")
        next_cursor = data.get("next_cursor")
        has_more = data.get("has_more")
        snapshot_id = data.get("snapshot_id")
        snapshot_end = data.get("snapshot_end")
        if isinstance(messages, list):
            for seq, item in enumerate(messages):
                chunk = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={
                        "event_type": "history.message",
                        "message": item,
                        "session_id": str(session_id or ""),
                        "total_pages": total_pages,
                        "page_idx": page,
                        "cursor": request_cursor if cursor_protocol else None,
                        "next_cursor": next_cursor,
                        "has_more": has_more,
                        "snapshot_id": snapshot_id,
                        "snapshot_end": snapshot_end,
                    },
                    is_complete=False,
                )
                wire = encode_agent_chunk_for_wire(
                    chunk,
                    response_id=request.request_id,
                    sequence=seq,
                )
                sent_original = False
                async with send_lock:
                    sent_original = await send_wire_payload(ws, wire)
                if not sent_original:
                    logger.warning(
                        "[AgentWebSocketServer] history 流式响应因单个 chunk 超限而停止: "
                        "request_id=%s seq=%s",
                        request.request_id,
                        seq,
                    )
                    return

        done_seq = len(messages) if isinstance(messages, list) else 0

        # Session open / refresh: push full todo snapshot before history "done"
        # so the frontend todo panel restores without reading workspace files.
        # Only the initial batch — pagination must not re-flash the panel.
        is_initial_history_batch = (
            cursor_protocol and request_cursor is None
        ) or (not cursor_protocol and page_idx == 1)
        if is_initial_history_batch and isinstance(session_id, str) and session_id.strip():
            todos = load_todo_snapshot_for_frontend(session_id)
            todo_chunk = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "todo.updated",
                    "todos": todos,
                    "session_id": session_id.strip(),
                },
                is_complete=False,
            )
            wire_todo = encode_agent_chunk_for_wire(
                todo_chunk,
                response_id=request.request_id,
                sequence=done_seq,
            )
            sent_todo = False
            async with send_lock:
                sent_todo = await send_wire_payload(ws, wire_todo)
            if not sent_todo:
                # chat timeline still finishes; log so oversized snapshots are visible.
                logger.warning(
                    "[AgentWebSocketServer] history todo.updated snapshot send failed "
                    "(oversized or replaced): request_id=%s session_id=%s seq=%s "
                    "todo_count=%s",
                    request.request_id,
                    session_id.strip(),
                    done_seq,
                    len(todos),
                )
            done_seq += 1

        done_chunk = AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "history.message",
                "status": "done",
                "session_id": str(session_id or ""),
                "total_pages": total_pages,
                "page_idx": page,
                "cursor": request_cursor if cursor_protocol else None,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "snapshot_id": snapshot_id,
                "snapshot_end": snapshot_end,
            },
            is_complete=True,
        )
        wire_done = encode_agent_chunk_for_wire(
            done_chunk,
            response_id=request.request_id,
            sequence=done_seq,
        )
        async with send_lock:
            await send_wire_payload(ws, wire_done)

    async def _handle_command_add_dir(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            directory_path = params.get("path")
            remember = params.get("remember", False)
            persist: dict[str, Any]
            if directory_path is None or (
                    isinstance(directory_path, str) and not directory_path.strip()
            ):
                persist = {"ok": False, "error": "path is required"}
            else:
                persist = persist_cli_trusted_directory(str(directory_path))
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=bool(persist.get("ok", False)),
                payload={
                    "path": directory_path,
                    "remember": remember,
                    "persist": persist,
                },
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.add_dir failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": str(e),
                    "code": "BAD_REQUEST" if isinstance(e, ValueError) else "SESSION_CREATE_FAILED",
                },
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_chrome(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={},
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.chrome failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_compact(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            session_id = request.session_id or "default"
            params = request.params or {}

            channel_id = request.channel_id or "default"
            mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.compress_context(session_id=session_id, return_state=True)

            result = result_data.get("result")
            stats = result_data.get("stats")
            state = result_data.get("state") if isinstance(result_data.get("state"), dict) else {}
            summary = str(
                result_data.get("compact_summary")
                or state.get("compact_summary")
                or result_data.get("summary")
                or ""
            ).strip()

            if result == "compressed" and stats:
                before_tokens = stats.get("raw_total_tokens", 0)
                after_tokens = stats.get("total_tokens", 0)
                if before_tokens > 0:
                    rate = round((before_tokens - after_tokens) / before_tokens * 100, 1)
                else:
                    rate = 0
                stats_summary = (
                    f"\u2713 Context compacted: {after_tokens / 1000:.1f}K/"
                    f"{before_tokens / 1000:.1f}K tokens ({rate:.1f}% saved)"
                )

                if summary:
                    append_compact_history_records(
                        session_id=session_id,
                        request_id=request.request_id,
                        channel_id=channel_id,
                        summary=summary,
                        timestamp=_dt.datetime.now().timestamp(),
                        trigger="manual",
                        stats=stats,
                        mode=params.get("mode", "agent"),
                    )
                    compression_state_payload: dict[str, Any] = {
                        **state,
                        "event_type": "context.compression_state",
                        "status": state.get("status") or "completed",
                        "phase": state.get("phase") or "active_compress",
                        "processor": state.get("processor") or _extract_compact_summary_processor(summary),
                        "before": state.get("before") or {"tokens": before_tokens},
                        "after": state.get("after") or {"tokens": after_tokens},
                        "saved": state.get("saved") or {
                            "tokens": before_tokens - after_tokens,
                            "percent": rate,
                        },
                        "summary": stats_summary,
                        "compact_summary": summary,
                    }
                    await self.send_push({
                        "channel_id": channel_id,
                        "session_id": session_id,
                        "payload": compression_state_payload,
                    })

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "result": result,
                    "stats": stats,
                    **({"summary": summary} if summary else {}),
                    **({"compact_summary": summary} if summary else {}),
                },
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.compact failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_compact_partial(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            session_id = request.session_id or "default"
            params = request.params or {}
            turn_index = int(params.get("turn_index", 0))
            direction = str(params.get("direction") or "from").strip()

            channel_id = request.channel_id or "default"
            mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.compact_partial(
                session_id=session_id,
                turn_index=turn_index,
                direction=direction,
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result_data,
            )
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.exception("[AgentWebSocketServer] command.compact_partial failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "status": "failed",
                    "error": str(e),
                },
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_context(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            session_id = request.session_id or "default"
            params = request.params or {}

            channel_id = request.channel_id or "default"
            mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.get_context_usage(session_id=session_id)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result_data,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.context failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_recap(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 /recap 命令：生成会话快速回顾（read-only，不修改历史）"""
        try:
            session_id = request.session_id or "default"
            params = request.params or {}
            channel_id = request.channel_id or "default"
            mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode

            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.generate_recap(session_id=session_id)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result_data,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.recap failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "status": "failed",
                    "error": str(e),
                },
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_btw(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 /btw 命令：独立、无工具、单轮 LLM 侧问题查询。

        - 获取当前会话上下文（最近消息）
        - 用隔离的 LLM 查询回答问题
        - 不修改对话历史
        - 不使用任何工具（纯文本回答）
        - 仅单轮（无后续 token 消耗）
        """
        try:
            session_id = request.session_id or "default"
            params = request.params or {}
            channel_id = request.channel_id or "default"
            question = (params.get("question") or "").strip()

            logger.info(
                "[AgentWebSocketServer] command.btw received: session_id=%s question=%s",
                session_id,
                question[:100] if question else "",
            )

            if not question:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"status": "failed", "error": "Question is required"},
                )
                wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return

            mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode

            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.generate_btw_answer(
                session_id=session_id,
                question=question,
            )

            logger.info(
                "[AgentWebSocketServer] command.btw result: status=%s",
                result_data.get("status"),
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result_data,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.btw failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "status": "failed",
                    "error": str(e),
                },
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_diff(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.session.git_diff_status import get_session_extra_history_roots
        from jiuwenswarm.server.utils.diff_service import get_diff_service

        try:
            session_id = request.session_id or "default"
            project_dir = resolve_request_project_dir(request)
            extra_history_roots = get_session_extra_history_roots(session_id)
            diff_service = get_diff_service()
            turns, git_diff = await asyncio.gather(
                asyncio.to_thread(
                    diff_service.get_turn_diffs,
                    session_id,
                    project_dir,
                    extra_history_roots=extra_history_roots,
                ),
                asyncio.to_thread(diff_service.get_git_diff, project_dir),
            )

            logger.info(
                "[AgentWebSocketServer] command.diff response: session_id=%s turns=%s git_diff=%s project_dir=%s",
                session_id,
                len(turns),
                git_diff is not None,
                project_dir,
            )

            payload: dict[str, Any] = {
                "type": "list",
                "turns": turns,
            }
            if git_diff is not None:
                payload["gitDiff"] = git_diff

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] command.diff failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_simplify(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 /simplify 命令：组装代码精简审查 prompt 并返回（由前端作为消息发送给 Agent）。

        prompt 指导 Agent 分三阶段完成
        1) 识别改动（git diff）
        2) 三维度审查（复用 / 质量 / 效率）—— 子 Agent 并行审查为可选优化手段
        3) 聚合发现并直接修复
        """
        try:
            params = request.params or {}
            target = str(params.get("target", "")).strip()

            prompt = _build_simplify_prompt(target)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"prompt": prompt},
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.simplify failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_model(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            action = params.get("action")

            if action == "add_model":
                target = str(params.get("target", "")).strip()
                logger.info("[command.model] add_model: target=%s", target)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"type": "model_added", "name": target},
                )

            elif action == "switch_model":
                target = str(params.get("model", "")).strip()
                env_updates = params.get("env_updates", {})
                logger.info(
                    "[command.model] switch_model: target=%s, env_updates=%s",
                    target,
                    mask_sensitive(env_updates),
                )

                if not env_updates:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={"error": "No env_updates provided"},
                    )
                elif _is_env_api_base_placeholder(env_updates):
                    api_base_val = str(env_updates.get("API_BASE", ""))
                    logger.warning(
                        "[command.model] switch_model rejected: API_BASE is a placeholder domain: %s",
                        api_base_val,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "error": f"API_BASE '{api_base_val}' 指向占位域名，无法实际提供服务，请配置有效的 API 地址",
                        },
                    )
                else:
                    for k, v in env_updates.items():
                        os.environ[k] = v
                    logger.info("[command.model] os.environ 已更新, MODEL_NAME=%s", os.getenv("MODEL_NAME", "unknown"))

                    try:
                        from jiuwenswarm.agents.harness.common.memory.config import clear_config_cache
                        clear_config_cache()
                        logger.info("[command.model] config cache 已清除")
                    except Exception as e:
                        logger.debug("[command.model] clear_config_cache skipped: %s", e)

                    try:
                        await self._agent_manager.reload_agents_config(None, env_updates)
                        logger.info("[command.model] agent config 已重载")
                    except Exception as e:
                        logger.debug("[command.model] reload_agents_config skipped: %s", e)

                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload={
                            "current": os.getenv("MODEL_NAME", "unknown"),
                            "requested": target,
                            "type": "switched",
                            "applied": True,
                        },
                    )
                    logger.info("[command.model] 切换完成: current=%s", os.getenv("MODEL_NAME", "unknown"))

            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"current": os.getenv("MODEL_NAME", "unknown"), "available": ["default-model"]},
                )

        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.model failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    def _mask_sensitive_fields(payload: Any) -> Any:
        if isinstance(payload, dict):
            masked: dict[str, Any] = {}
            for key, value in payload.items():
                key_text = str(key).lower()
                value_text = value.lower() if isinstance(value, str) else ""
                key_sensitive = any(
                    token in key_text for token in ("api_key", "token", "authorization", "secret")
                )
                value_sensitive = any(token in value_text for token in ("bearer ", "api-key ", "secret-"))
                if key_sensitive or value_sensitive:
                    masked[key] = "***"
                else:
                    masked[key] = AgentWebSocketServer._mask_sensitive_fields(value)
            return masked
        if isinstance(payload, list):
            return [AgentWebSocketServer._mask_sensitive_fields(item) for item in payload]
        return payload

    @staticmethod
    async def _pre_check_mcp_server(server_payload: dict[str, Any]) -> tuple[bool, str]:
        """Try a temporary connection to verify the MCP server is reachable.

        Uses ``logging.disable(CRITICAL)`` to silence the SDK's verbose
        "Failed to parse JSONRPC message" tracebacks and wraps everything
        in tight timeouts so a broken server cannot block the caller.

        Returns ``(ok, message)``.
        """
        import logging as _logging
        from openjiuwen.core.foundation.tool import McpServerConfig
        from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

        name = server_payload.get("name", "")
        transport = server_payload.get("transport", "")

        # Build McpServerConfig (same logic as _fetch_mcp_tools_from_config)
        payload: dict[str, Any] = {"server_name": name, "client_type": transport}
        if transport == "stdio":
            command = server_payload.get("command", "")
            if not command:
                return True, "skipped: no command"
            # stdio 预检查改为纯静态校验,静态校验零 spawn、零 anyio。
            if not shutil.which(command):
                return False, f"{name} (stdio) pre-check failed: command not found in PATH: {command}"
            raw_args = server_payload.get("args") or []
            if isinstance(raw_args, list):
                for arg in raw_args:
                    if not isinstance(arg, str):
                        continue
                    looks_like_path = (
                        arg.startswith(("/", "./", "../", "~"))
                        or arg.endswith((".js", ".mjs", ".cjs", ".json", ".py", ".sh"))
                    )
                    if looks_like_path and not Path(arg).expanduser().exists():
                        return False, f"{name} (stdio) pre-check failed: file not found: {arg}"
            return True, f"{name} (stdio) pre-check passed (static)"
        else:
            url = server_payload.get("url", "")
            if not url:
                return True, "skipped: no url"
            from jiuwenswarm.common.mcp_config import mcp_endpoint_blocked_reason

            blocked = mcp_endpoint_blocked_reason(str(url))
            if blocked:
                return False, f"{name} ({transport}) pre-check failed: {blocked}"
            payload["server_path"] = url
            params = {}
            if isinstance(server_payload.get("headers"), dict):
                params["headers"] = {str(k): str(v) for k, v in server_payload["headers"].items()}
            if params:
                payload["params"] = params

        cfg = McpServerConfig(**payload)
        client = ToolMgr._create_client(cfg)
        _logging.disable(_logging.CRITICAL)
        try:
            connected = await asyncio.wait_for(client.connect(), timeout=15.0)
            if not connected:
                return False, f"{name} ({transport}) pre-check failed: connection refused"
            return True, f"{name} ({transport}) pre-check passed"
        except asyncio.TimeoutError:
            return False, f"{name} ({transport}) pre-check failed: connection timed out"
        except Exception as exc:
            return False, f"{name} ({transport}) pre-check failed: {exc}"
        finally:
            _logging.disable(_logging.NOTSET)
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                pass

    @staticmethod
    async def _fetch_mcp_tools_from_config(entry: dict[str, Any]) -> list[dict[str, Any]]:
        """Create a temporary MCP connection from config entry and list tools."""
        from openjiuwen.core.foundation.tool import McpServerConfig
        from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

        name = str(entry.get("name", "")).strip()
        transport = str(entry.get("transport", "")).strip().lower()
        if not name or transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
            logger.warning("[command.mcp] _fetch skipped: name=%r transport=%r", name, transport)
            return []

        # Build McpServerConfig same as interface_deep._build_mcp_server_config
        payload: dict[str, Any] = {"server_name": name, "client_type": transport}
        if transport == "stdio":
            command = str(entry.get("command", "")).strip()
            if not command:
                logger.warning("[command.mcp] _fetch skipped: no command for stdio")
                return []
            params: dict[str, Any] = {"command": command}
            if isinstance(entry.get("args"), list):
                params["args"] = [str(x) for x in entry["args"]]
            if isinstance(entry.get("cwd"), str) and entry["cwd"].strip():
                params["cwd"] = entry["cwd"].strip()
            if isinstance(entry.get("env"), dict):
                params["env"] = {str(k): str(v) for k, v in entry["env"].items()}
            payload["server_path"] = f"stdio://{name}"
            payload["params"] = params
        else:
            url = str(entry.get("url", "")).strip()
            if not url:
                logger.warning("[command.mcp] _fetch skipped: no url for sse")
                return []
            from jiuwenswarm.common.mcp_config import mcp_endpoint_blocked_reason

            blocked = mcp_endpoint_blocked_reason(url)
            if blocked:
                logger.warning("[command.mcp] _fetch skipped: %s", blocked)
                return []
            payload["server_path"] = url
            params = {}
            if isinstance(entry.get("headers"), dict):
                params["headers"] = {str(k): str(v) for k, v in entry["headers"].items()}
            if params:
                payload["params"] = params

        cfg = McpServerConfig(**payload)
        client = ToolMgr._create_client(cfg)
        try:
            connected = await client.connect()
            if not connected:
                return []
            cards = await client.list_tools()
            tools_info = []
            for card in (cards or []):
                params_schema = card.input_params if hasattr(card, "input_params") else {}
                if hasattr(params_schema, "model_dump"):
                    params_schema = params_schema.model_dump()
                tools_info.append({
                    "id": card.id,
                    "name": card.name,
                    "description": card.description or "",
                    "parameters": params_schema,
                    "server_name": name,
                })
            return tools_info
        finally:
            try:
                await client.disconnect()
            except Exception as exc:
                logger.warning("[command.mcp] _fetch disconnect failed: %s", exc)

    @staticmethod
    def _normalize_mcp_payload(
            params: dict[str, Any], current: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        merged = dict(current or {})
        merged.update(params)
        name = str(merged.get("name", "")).strip()
        transport = str(merged.get("transport", "")).strip().lower()
        if not name:
            raise ValueError("MCP server name is required")
        if transport not in {"stdio", "sse", "http", "streamable-http", "streamable_http"}:
            raise ValueError("transport must be one of stdio|sse|http")

        payload: dict[str, Any] = {
            "name": name,
            "enabled": bool(merged.get("enabled", True)),
            "transport": transport,
        }
        if transport == "stdio":
            command = str(merged.get("command", "")).strip()
            if not command:
                raise ValueError("stdio transport requires command")
            payload["command"] = command
            args = merged.get("args")
            if isinstance(args, list):
                payload["args"] = [str(item) for item in args]
            cwd = merged.get("cwd")
            if isinstance(cwd, str) and cwd.strip():
                payload["cwd"] = cwd.strip()
            env = merged.get("env")
            if isinstance(env, dict):
                payload["env"] = {str(k): str(v) for k, v in env.items()}
        else:
            url = str(merged.get("url", "")).strip()
            if not url:
                raise ValueError(f"{transport} transport requires url")
            payload["url"] = url
            headers = merged.get("headers")
            if isinstance(headers, dict):
                payload["headers"] = {str(k): str(v) for k, v in headers.items()}
            timeout_s = merged.get("timeout_s")
            if isinstance(timeout_s, (int, float)):
                payload["timeout_s"] = int(timeout_s)
        return payload

    def _normalize_mcp_add_payload(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._normalize_mcp_payload(params)

    def _normalize_mcp_update_payload(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("MCP server name is required")
        current = get_mcp_server_config(name)
        if current is None:
            raise KeyError(f"MCP server '{name}' not found")
        return self._normalize_mcp_payload(params, current=current)

    async def _handle_command_mcp(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            action = str(params.get("action", "list")).strip().lower()

            if action == "list":
                items = [self._mask_sensitive_fields(item) for item in get_mcp_servers()]
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"type": "list", "items": items},
                )
            elif action == "show":
                name = str(params.get("name", "")).strip()
                if name:
                    item = get_mcp_server_config(name)
                    if item is None:
                        raise KeyError(f"MCP server '{name}' not found")
                    masked = self._mask_sensitive_fields(item)
                    # Enrich with tool count
                    tool_count = 0
                    try:
                        from openjiuwen.core.runner import Runner
                        resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
                        if resource_registry is not None:
                            tool_mgr = resource_registry.tool()
                            server_ids = tool_mgr.get_mcp_server_ids(name)
                            if not server_ids:
                                for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
                                    if getattr(res.config, "server_name", "") == name:
                                        server_ids.append(sid)
                            _seen: set[str] = set()
                            for sid in server_ids:
                                for _tid in tool_mgr.get_mcp_tool_ids(sid):
                                    _t = getattr(tool_mgr, "_tools", {}).get(_tid)
                                    if _t is not None and hasattr(_t, "card"):
                                        _n = _t.card.name
                                        if _n not in _seen:
                                            _seen.add(_n)
                                            tool_count += 1
                    except Exception as exc:
                        logger.debug("[command.mcp] show tool_count from ToolMgr failed: %s", exc)
                    # If ToolMgr has no data, try temporary connection
                    if tool_count == 0 and bool(item.get("enabled", True)):
                        try:
                            tools = await self._fetch_mcp_tools_from_config(item)
                            tool_count = len(tools)
                        except Exception as exc:
                            logger.warning("[command.mcp] show tool_count from temp connection failed: %s", exc)
                    masked["tool_count"] = tool_count
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload={"type": "detail", "item": masked},
                    )
                else:
                    enabled_items = [
                        self._mask_sensitive_fields(item)
                        for item in get_mcp_servers()
                        if bool(item.get("enabled", True))
                    ]
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload={"type": "list", "items": enabled_items},
                    )
            elif action == "add":
                server_payload = self._normalize_mcp_add_payload(params)

                # Pre-check: only validate when stdio args contain a local file
                # path (e.g. "node /path/to/server.js").  Skip for package
                # managers like npx which may need to download first.
                pre_check_failed = False
                if bool(server_payload.get("enabled", True)):
                    _need_pre_check = False
                    if server_payload.get("transport") == "stdio":
                        _args = server_payload.get("args")
                        if isinstance(_args, list):
                            _need_pre_check = any(
                                isinstance(a, str)
                                and (a.startswith(("/", "./", "../"))
                                     or a.endswith((".js", ".mjs", ".json", ".py")))
                                for a in _args
                            )
                    if _need_pre_check:
                        check_ok, check_msg = await self._pre_check_mcp_server(server_payload)
                        if not check_ok:
                            logger.warning("[command.mcp] add pre-check failed: %s", check_msg)
                            resp = AgentResponse(
                                request_id=request.request_id,
                                channel_id=request.channel_id,
                                ok=False,
                                payload={
                                    "type": "add_failed",
                                    "name": server_payload["name"],
                                    "error": check_msg,
                                },
                            )
                            pre_check_failed = True
                        else:
                            logger.info("[command.mcp] add pre-check ok: %s", check_msg)

                if not pre_check_failed:
                    # 对于 update，先读旧配置，判断是否真有变化
                    name = server_payload.get("name", "")
                    old_item = get_mcp_server_config(name) if name else None

                    _, created = upsert_mcp_server_in_config(server_payload)
                    applied = True
                    error_message = ""

                    # 判断是否需要 reload: 新增必然需要；更新时做完整比较，
                    # 配置完全一致才跳过（dict 比较成本极低，避免漏字段导致改了不生效）。
                    config_changed = created
                    if not created and old_item is not None:
                        config_changed = (dict(old_item) != dict(server_payload))
                        if not config_changed:
                            logger.info(
                                "[command.mcp] add/update skipped reload: '%s' config unchanged", name
                            )

                    if config_changed:
                        try:
                            await self._agent_manager.reload_agents_config(get_config(), None)
                        except Exception as reload_exc:  # noqa: BLE001
                            applied = False
                            error_message = str(reload_exc)
                            logger.warning("[command.mcp] reload after add failed: %s", reload_exc)

                    resp_payload: dict[str, Any] = {
                        "type": "added" if created else "updated",
                        "name": server_payload["name"],
                        "applied": applied,
                    }
                    if error_message:
                        resp_payload["error"] = error_message
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload=resp_payload,
                    )
            elif action in {"enable", "disable"}:
                name = str(params.get("name", "")).strip()
                if not name:
                    raise ValueError("MCP server name is required")
                enabled = action == "enable"

                # 读取旧状态以判断 enabled 是否真的变化（容忍读取失败/不存在，
                # 此时回退为"按变化处理"，由 set_mcp_server_enabled_in_config 自己
                # 校验存在性并在缺失时抛 KeyError 交外层统一处理）。
                old_enabled = None
                try:
                    old_item = get_mcp_server_config(name)
                    if old_item is not None:
                        old_enabled = bool(old_item.get("enabled", True))
                except Exception:  # noqa: BLE001
                    old_enabled = None

                # set_mcp_server_enabled_in_config 在 server 不存在时抛 KeyError，
                # 由外层统一返回 MCP_NOT_FOUND。
                item = set_mcp_server_enabled_in_config(name, enabled)

                # 只有 enabled 状态真的改变才需要 reload；无法判断旧状态时保守 reload。
                config_changed = (old_enabled is None) or (old_enabled != enabled)
                if not config_changed:
                    logger.info(
                        "[command.mcp] %s skipped reload: '%s' already %s",
                        action, name, "enabled" if enabled else "disabled",
                    )

                applied = True
                error_message = ""
                if config_changed:
                    try:
                        await self._agent_manager.reload_agents_config(get_config(), None)
                    except Exception as reload_exc:  # noqa: BLE001
                        applied = False
                        error_message = str(reload_exc)
                        logger.warning("[command.mcp] reload after %s failed: %s", action, reload_exc)

                payload = {
                    "type": "enabled" if enabled else "disabled",
                    "name": name,
                    "applied": applied,
                    "item": self._mask_sensitive_fields(item),
                }
                if error_message:
                    payload["error"] = error_message
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
            elif action in {"remove", "delete"}:
                name = str(params.get("name", "")).strip()
                if not name:
                    raise ValueError("MCP server name is required")
                # remove_mcp_server_in_config 在 server 不存在时抛 KeyError，
                # 由外层统一返回 MCP_NOT_FOUND，且不会触发 reload（删除不存在 = 无变化）。
                removed = remove_mcp_server_in_config(name)
                applied = True
                error_message = ""
                try:
                    await self._agent_manager.reload_agents_config(get_config(), None)
                except Exception as reload_exc:  # noqa: BLE001
                    applied = False
                    error_message = str(reload_exc)
                    logger.warning("[command.mcp] reload after remove failed: %s", reload_exc)
                payload = {
                    "type": "removed",
                    "name": name,
                    "applied": applied,
                    "item": self._mask_sensitive_fields(removed),
                }
                if error_message:
                    payload["error"] = error_message
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
            elif action == "update":
                normalized = self._normalize_mcp_update_payload(params)
                _, _created = upsert_mcp_server_in_config(normalized)
                applied = True
                error_message = ""
                try:
                    await self._agent_manager.reload_agents_config(get_config(), None)
                except Exception as reload_exc:  # noqa: BLE001
                    applied = False
                    error_message = str(reload_exc)
                    logger.warning("[command.mcp] reload after update failed: %s", reload_exc)
                payload = {
                    "type": "updated",
                    "name": normalized["name"],
                    "applied": applied,
                    "item": self._mask_sensitive_fields(normalized),
                }
                if error_message:
                    payload["error"] = error_message
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
            elif action == "list_tools":
                name = str(params.get("name", "")).strip()
                if not name:
                    raise ValueError("MCP server name is required")
                tools_info: list[dict[str, Any]] = []
                # 1) Try from ToolMgr (already registered)
                try:
                    from openjiuwen.core.runner import Runner
                    resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
                    if resource_registry is not None:
                        tool_mgr = resource_registry.tool()
                        server_ids = list(tool_mgr.get_mcp_server_ids(name))
                        if not server_ids:
                            for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
                                if getattr(res.config, "server_name", "") == name:
                                    server_ids.append(sid)
                        seen_tool_names: set[str] = set()
                        for sid in server_ids:
                            tool_ids = tool_mgr.get_mcp_tool_ids(sid)
                            for tid in tool_ids:
                                tool = getattr(tool_mgr, "_tools", {}).get(tid)
                                if tool is not None and hasattr(tool, "card"):
                                    card = tool.card
                                    if card.name in seen_tool_names:
                                        continue
                                    seen_tool_names.add(card.name)
                                    params_schema = card.input_params if hasattr(card, "input_params") else {}
                                    if hasattr(params_schema, "model_dump"):
                                        params_schema = params_schema.model_dump()
                                    tools_info.append({
                                        "id": card.id,
                                        "name": card.name,
                                        "description": card.description or "",
                                        "parameters": params_schema,
                                        "server_name": name,
                                    })
                except Exception as exc:
                    logger.debug("[command.mcp] list_tools from ToolMgr failed: %s", exc)
                # 2) If no tools found, try temporary MCP connection from config
                if not tools_info:
                    try:
                        config_entry = get_mcp_server_config(name)
                        if config_entry and bool(config_entry.get("enabled", True)):
                            tools_info = await self._fetch_mcp_tools_from_config(config_entry)
                    except Exception as exc:
                        logger.warning("[command.mcp] list_tools from temp connection failed: %s", exc)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"type": "tools", "tools": tools_info, "server_name": name},
                )
            else:
                raise ValueError("Unsupported action, must be one of " \
                                 "list|show|add|update|enable|disable|remove|list_tools")
        except KeyError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.mcp failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_sandbox(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """处理 ``/sandbox`` 命令.

        子命令通过 ``params["sub"]`` 路由:
        - ``status`` / ``enable`` / ``disable``
        - ``exclude.add`` / ``exclude.remove`` / ``exclude.list``
        - ``files.allow`` / ``files.deny`` / ``files.list``

        ``enable``/``disable`` 走 ``agent_manager.recreate_agent`` (重建 sys_operation 类型);
        其他写动作通过 ``adapter.apply_sandbox_runtime_patch()`` 立即热更,
        不重建 agent.

        当 ``sandbox.type=yuanrong`` 时仅允许 ``status`` (裸 ``/sandbox`` 查看
        enabled/executor/mounts); 任意子指令一律拒绝。
        """
        params = request.params or {}
        sub = str(params.get("sub", "status")).strip().lower() or "status"
        channel_id = request.channel_id or "default"
        try:
            # 平台守卫: ``/sandbox`` 全家桶仅在 Linux 上可用。 放在 try 内部是
            # 故意的, 让 ValueError 命中下方 ``except ValueError`` 分支转成
            # ``SANDBOX_BAD_REQUEST`` 回执, 跟其它入参校验失败的处理一致。
            _require_sandbox_supported()
            if sub in {"files.allow", "files.deny", "files.remove"}:
                raise ValueError("edit permissions.file_guard first, then call sandbox.files.sync and sandbox.restart")
            endpoint = get_sandbox_endpoint()
            sandbox_type = str(endpoint.get("type") or "").strip().lower()
            if sandbox_type == "yuanrong":
                if sub != "status":
                    raise ValueError(
                        "sandbox.type=yuanrong: only /sandbox (view config) is "
                        "supported; subcommands are disabled"
                    )
                payload = build_yuanrong_sandbox_status_view()
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
            else:
                validate_sandbox_files_runtime(get_sandbox_runtime().get("files"))
                if sub == "status":
                    payload = {"runtime": get_sandbox_runtime()}
                elif sub == "enable":
                    payload = await self._handle_sandbox_enable(channel_id)
                elif sub == "disable":
                    payload = await self._handle_sandbox_disable(channel_id)
                elif sub == "exclude.add":
                    payload = await self._handle_sandbox_exclude_add(channel_id, params)
                elif sub == "exclude.remove":
                    payload = await self._handle_sandbox_exclude_remove(channel_id, params)
                elif sub == "exclude.list":
                    payload = {
                        "excluded_commands": list(
                            get_sandbox_runtime().get("excluded_commands") or []
                        )
                    }
                elif sub == "files.allow":
                    payload = await self._handle_sandbox_files_set(
                        channel_id, params, bucket="allow"
                    )
                elif sub == "files.deny":
                    payload = await self._handle_sandbox_files_set(
                        channel_id, params, bucket="deny"
                    )
                elif sub == "files.remove":
                    payload = await self._handle_sandbox_files_remove(channel_id, params)
                elif sub == "files.list":
                    payload = {"files": list(get_sandbox_runtime().get("files") or [])}
                else:
                    raise ValueError(f"unknown sub: {sub!r}")
                self._attach_effective_sandbox_files(payload, channel_id, params)
                await self._attach_landlock_status(payload)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "SANDBOX_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.sandbox failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "SANDBOX_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_sandbox_enable(self, channel_id: str) -> dict[str, Any]:
        # 1. 解析 sandbox endpoint: 优先 config.yaml::sandbox.url/type, 缺省走本地 jiuwenbox.
        # ``get_sandbox_endpoint`` 已经把 startup_mode / policy_file 的归一化值一并返回:
        # - startup_mode 缺省/非法 → "internal"
        # - policy_file 缺省 → "" (此处再回落到 default_sandbox_policy_file)
        try:
            ensure_portable_sandbox_policy_file()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] normalize sandbox.policy_file failed: %s",
                exc,
            )
        endpoint = get_sandbox_endpoint()
        url = endpoint.get("url") or "http://127.0.0.1:8321"
        sandbox_type = endpoint.get("type") or "jiuwenbox"

        # startup_mode:
        # - internal: agent-server 通过 JiuwenBoxRunner 拉起 jiuwenbox (默认行为);
        # - external: 用户自己启动 jiuwenbox (例如需要 sudo + network.mode: isolated),
        #   本侧只做健康检查, 不可达直接报错并提示如何手动启动。
        startup_mode = endpoint.get("startup_mode") or DEFAULT_SANDBOX_STARTUP_MODE

        # policy_file:
        # - 仅文件名 → 在 jiuwenbox/configs 下查找; 含路径 / 绝对路径 → 整路径使用;
        # - 未配置 → 回落到 default_sandbox_policy_file (Windows: windows-policy.yaml),
        #   并在下方与 url/type 一起写回 config.yaml, 让重启后无需再走 fallback 路径。
        raw_policy = endpoint.get("policy_file") or ""
        effective_policy_file = raw_policy or default_sandbox_policy_file()
        policy_path = resolve_sandbox_policy_path(effective_policy_file)
        if policy_path is None:
            raise RuntimeError(
                f"sandbox.policy_file={effective_policy_file!r} 无法解析: "
                f"仅给出文件名时需能定位到 jiuwenbox/configs 目录, "
                f"否则请在 config.yaml::sandbox.policy_file 里配置绝对路径。",
            )
        if not policy_path.is_file():
            raise RuntimeError(
                f"sandbox policy 文件不存在: {policy_path} "
                f"(原始配置 sandbox.policy_file="
                f"{raw_policy or f'<default:{default_sandbox_policy_file()}>'!r})",
            )

        # 2. 解析 host:port 并 (internal 模式下) 完成端口分配。
        # external 模式: 直接用配置里的 url, 由用户保证 jiuwenbox 监听在此处。
        # internal 模式: 期望端口被占就换一个随机空闲端口, 不去探测占用方是谁。
        preferred_url = url
        host, preferred_port = self._parse_sandbox_host_port(url)
        if startup_mode == "internal":
            port = self._allocate_internal_jiuwenbox_port(host, preferred_port)
            if port != preferred_port:
                # 端口换过, 同步刷新 url 以便后续落盘 / 透传给前端
                url = f"http://{host}:{port}"
                logger.info(
                    "[command.sandbox] jiuwenbox effective url changed to %s "
                    "(preferred port %d could not be bound)",
                    url,
                    preferred_port,
                )
        else:
            port = preferred_port

        # 3. 启动 / 健康检查本地 jiuwenbox; 失败直接报错
        sandbox_env: dict[str, str] | None = None
        if startup_mode == "internal":
            sandbox_env = await _build_sandbox_env()
            if sandbox_env is None:
                raise RuntimeError(
                    "没有可用的沙箱 runner Python (详见 agent-server 日志); "
                    "请将 JIUWENBOX_RUNNER_PYTHON 设为可导入 jiuwenbox 的标准 CPython"
                )
        ok = await self._jiuwenbox_runner.ensure_running(
            host=host,
            port=port,
            startup_mode=startup_mode,
            policy_path=policy_path,
            extra_env=sandbox_env or None,
        )
        if not ok:
            if startup_mode == "external":
                raise RuntimeError(
                    f"jiuwenbox 未在 {host}:{port} 监听 (sandbox.startup_mode=external); "
                    f"请在另一终端先启动 jiuwenbox-server, 例如:\n"
                    f"  sudo -E .venv/bin/python -m uvicorn jiuwenbox.server.app:app "
                    f"--host {host} --port {port}\n"
                    f"  (JIUWENBOX_POLICY_PATH={policy_path})"
                )
            stderr_tail = self._jiuwenbox_runner.get_stderr_tail(20)
            hint = "\n--- jiuwenbox stderr (tail) ---\n" + stderr_tail if stderr_tail else (
                " (no stderr captured; jiuwenbox / uvicorn 可能未安装)"
            )
            raise RuntimeError(
                f"jiuwenbox 启动或健康检查失败 ({host}:{port}){hint}"
            )

        # 4. 把 endpoint 写回 config.yaml, 保证 agent 重建 / agent-server 重启后能直接读到。
        # url 此时已是端口分配后的最终值; startup_mode / policy_file / preserve_file_sharing_mode 一并落盘。
        preserve_mode = resolve_preserve_file_sharing_mode_default()
        try:
            update_sandbox_endpoint(
                url,
                sandbox_type,
                startup_mode=startup_mode,
                policy_file=effective_policy_file,
                preserve_file_sharing_mode=preserve_mode,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[command.sandbox] persist sandbox endpoint failed: %s", exc)

        if url != preferred_url:
            try:
                from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

                # Other channels' agents also hold the old endpoint and cached providers.
                await JiuWenSwarmDeepAdapter.retarget_sandbox_sys_operations(preferred_url, url)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[command.sandbox] retarget sandbox sys_operations failed: %s", exc)

        runtime = update_sandbox_runtime({"enabled": True})
        await self._agent_manager.recreate_agent(channel_id, immediate=True)

        return {
            "runtime": runtime,
            "endpoint": {
                "url": url,
                "type": sandbox_type,
                "preserve_file_sharing_mode": preserve_mode,
                "startup_mode": startup_mode,
                "policy_file": effective_policy_file,
            },
            "jiuwenbox": {
                "host": host,
                "port": port,
                "ready": True,
                "startup_mode": startup_mode,
                "policy_path": str(policy_path),
            },
            "agent_recreated": True
        }

    async def _handle_sandbox_disable(self, channel_id: str) -> dict[str, Any]:
        runtime = update_sandbox_runtime({"enabled": False})
        await self._agent_manager.recreate_agent(channel_id, immediate=True)

        # 记录关闭前的端点用于回执 (external 模式下 runner 没拥有进程, 会是 None)。
        owned_endpoint = self._jiuwenbox_runner.get_owned_endpoint()
        jiuwenbox_stopped = False
        if owned_endpoint is not None:
            try:
                await self._jiuwenbox_runner.stop()
                jiuwenbox_stopped = True
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] /sandbox disable: jiuwenbox stop failed: %s",
                    exc,
                )
        else:
            logger.debug(
                "[AgentWebSocketServer] /sandbox disable: no owned jiuwenbox to stop "
                "(external startup_mode or never started)"
            )

        payload: dict[str, Any] = {
            "runtime": runtime,
            "agent_recreated": True,
            "jiuwenbox_stopped": jiuwenbox_stopped,
        }
        if owned_endpoint is not None:
            host, port = owned_endpoint
            payload["jiuwenbox"] = {"host": host, "port": port, "ready": False}
        return payload

    async def _handle_sandbox_exclude_add(
        self, channel_id: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        pattern = str(params.get("pattern") or "").strip()
        if not pattern:
            raise ValueError("pattern is required")
        current = get_sandbox_runtime()
        patterns = list(current.get("excluded_commands") or [])
        if pattern in patterns:
            raise ValueError(
                f"excluded_commands already contains {pattern!r}; "
                "use a different pattern or remove it first"
            )
        patterns.append(pattern)
        runtime = update_sandbox_runtime({"excluded_commands": patterns})
        await self._apply_sandbox_runtime_patch(channel_id, runtime, files_changed=False)
        return {"runtime": runtime}

    async def _handle_sandbox_exclude_remove(
        self, channel_id: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        pattern = str(params.get("pattern") or "").strip()
        if not pattern:
            raise ValueError("pattern is required")
        current = get_sandbox_runtime()
        existing = list(current.get("excluded_commands") or [])
        if pattern not in existing:
            raise ValueError(
                f"excluded_commands does not contain {pattern!r}; "
                "nothing to remove"
            )
        if is_connector_exclude_glob(pattern):
            raise ValueError(
                f"{pattern!r} is a built-in connector bypass "
                "and cannot be removed; connector commands always run on the host"
            )
        patterns = [p for p in existing if p != pattern]
        runtime = update_sandbox_runtime({"excluded_commands": patterns})
        await self._apply_sandbox_runtime_patch(channel_id, runtime, files_changed=False)
        return {"runtime": runtime}

    def _dry_run_files_policy(
        self,
        channel_id: str,
        params: dict[str, Any],
        files: dict[str, Any],
    ) -> None:
        project_dir = self._resolve_active_project_dir(channel_id, params)
        is_code_agent = self._resolve_active_is_code_agent(channel_id)
        try:
            build_filesystem_policy(
                files,
                project_dir=project_dir,
                is_code_agent=is_code_agent,
                startup_mode=get_sandbox_startup_mode(),
            )
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from exc

    async def _handle_sandbox_files_set(
        self, channel_id: str, params: dict[str, Any], *, bucket: str
    ) -> dict[str, Any]:
        _reject_extra_sandbox_files_params(params)
        path = str(params.get("path") or "").strip()
        if not path:
            raise ValueError("path is required")
        # 把 path 展开成 absolute resolved 形式, 让 ``./foo`` / ``~/data`` /
        # 含 ``..`` 之类写法在入口就被归一化到稳定路径, 避免后续 stat / 入库
        # / 比较行为依赖 jiuwenswarm server 当前 cwd; 见
        # :func:`_canonicalize_sandbox_files_path` 的文档说明。
        canonical = _canonicalize_sandbox_files_path(path)
        if canonical != path:
            logger.info(
                "[sandbox] files %s: canonicalize path %r -> %r",
                bucket, path, canonical,
            )
            path = canonical
        # 拒绝把"自动配置且不可变"的路径 (intrinsic AGENT.md / HEARTBEAT.md /...
        # / daily_memory / 项目目录 / jiuwenswarm config.yaml) 再次写进
        # config.yaml::sandbox.files。 它们由 sysop_builder 在每次
        # build_filesystem_policy 时按需重建; 让用户能 add 只会污染配置, 而且
        # 若一个路径同时在 auto-allow 和用户-deny 里 (反之亦然), 实际行为难以
        # 预期, 不如直接在入口阻断。``params`` 透传给 ``_resolve_active_
        # project_dir`` 以便 TUI 通过 ``trusted_dirs`` / ``cwd`` 显式声明的
        # 项目目录也参与 auto 路径的判定。
        project_dir = self._resolve_active_project_dir(channel_id, params)
        is_code_agent = self._resolve_active_is_code_agent(channel_id)
        match = find_auto_managed_match(
            path,
            project_dir=project_dir,
            is_code_agent=is_code_agent,
            startup_mode=get_sandbox_startup_mode(),
        )
        if match is not None:
            matched_bucket, canonical = match
            raise ValueError(
                f"path is auto-managed (always in {matched_bucket}): {canonical}; "
                f"cannot add via /sandbox files {bucket}"
            )
        current = get_sandbox_runtime()
        files = dict(current.get("files") or {})
        files.setdefault("allow", [])
        files.setdefault("deny", [])
        # 1) 同 bucket 内已经存在等价条目 → 直接报错, 不做 "先删后加" 的隐式覆盖。
        target_list: list[Any] = list(files.get(bucket) or [])
        for existing in target_list:
            if _file_entry_matches_path(existing, path):
                raise ValueError(
                    f"sandbox.files.{bucket} already contains {path!r}; "
                    f"use `/sandbox files remove {path}` first if you want to change it"
                )
        # 2) 反方向 bucket 已经登记了同一条 → allow / deny 在 Landlock 层语义直接
        #    冲突, 拒绝。 用户得先把它从对侧 ``remove`` 掉再加, 显式表达 "我要
        #    切换权限方向" 的意图。
        opposite_bucket = "deny" if bucket == "allow" else "allow"
        for existing in files.get(opposite_bucket) or []:
            if _file_entry_matches_path(existing, path):
                raise ValueError(
                    f"sandbox.files.{opposite_bucket} already contains {path!r}; "
                    f"cannot add the same path to {bucket}. "
                    f"`/sandbox files remove {path}` first if you want to flip it"
                )
        nested_error = find_nested_files_conflict(path, bucket, files)
        if nested_error is not None:
            raise ValueError(nested_error)
        entry: dict[str, Any] = {"path": path}
        target_list.append(entry)
        files[bucket] = target_list
        # 在写盘前做一次 dry-run, 防止后续 build_filesystem_policy 抛错时,
        # yaml 已经被更新成一份永远 build 不出 policy 的中间态 (见
        # :meth:`_dry_run_files_policy` 的文档说明)。
        self._dry_run_files_policy(channel_id, params, files)
        runtime = update_sandbox_runtime({"files": files})
        await self._apply_sandbox_runtime_patch(channel_id, runtime, files_changed=True)
        return {"runtime": runtime}

    async def _handle_sandbox_files_remove(
        self, channel_id: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        _reject_extra_sandbox_files_params(params)
        path = str(params.get("path") or "").strip()
        if not path:
            raise ValueError("path is required")
        # 与 _handle_sandbox_files_set 保持同一份 canonicalize, 让 ``remove
        # ./foo`` 能命中以 absolute 形式入库的 entry; 兼容旧 yaml 残留写法的
        # 兜底由 :func:`_file_entry_matches_path` 双侧 canonicalize 比较负责。
        canonical = _canonicalize_sandbox_files_path(path)
        if canonical != path:
            logger.info(
                "[sandbox] files remove: canonicalize path %r -> %r",
                path, canonical,
            )
            path = canonical
        # 同 _handle_sandbox_files_set: auto-managed 条目由 sysop_builder 在
        # 每次 build_filesystem_policy 时重建, 用户不能也不必通过 /sandbox 删除
        # 它们。如果旧版本 config.yaml 里残留了这些路径, 提示用户直接改 yaml,
        # 而不是让 /sandbox 默默地把同一个 auto-managed 名字从用户配置里抹掉
        # ——后者会让用户误以为他/她真的把 sandbox 自动条目摘掉了。
        project_dir = self._resolve_active_project_dir(channel_id, params)
        is_code_agent = self._resolve_active_is_code_agent(channel_id)
        match = find_auto_managed_match(
            path,
            project_dir=project_dir,
            is_code_agent=is_code_agent,
            startup_mode=get_sandbox_startup_mode(),
        )
        if match is not None:
            matched_bucket, canonical = match
            raise ValueError(
                f"path is auto-managed (always in {matched_bucket}): {canonical}; "
                f"cannot remove via /sandbox files remove"
            )
        current = get_sandbox_runtime()
        files = dict(current.get("files") or {})
        files.setdefault("allow", [])
        files.setdefault("deny", [])
        matched_buckets: list[str] = []
        for bucket in ("allow", "deny"):
            kept: list[Any] = []
            removed = False
            for entry in files.get(bucket) or []:
                if _file_entry_matches_path(entry, path):
                    removed = True
                    continue
                kept.append(entry)
            if removed:
                matched_buckets.append(bucket)
                files[bucket] = kept
        if not matched_buckets:
            raise ValueError(
                f"sandbox.files has no entry for {path!r}; nothing to remove"
            )
        # 与 _handle_sandbox_files_set 对齐: 在写盘前 dry-run, 避免 build 失败
        # 时 yaml 已被写成 build 不出 policy 的死局 (见 :meth:`_dry_run_files
        # _policy` 的文档说明)。
        self._dry_run_files_policy(channel_id, params, files)
        runtime = update_sandbox_runtime({"files": files})
        await self._apply_sandbox_runtime_patch(channel_id, runtime, files_changed=True)
        return {"runtime": runtime}

    def _resolve_active_project_dir(
        self, channel_id: str, params: dict[str, Any] | None = None
    ) -> str | None:
        """Resolve the user project dir for the current ``/sandbox`` view.

        Lookup order, falling through on empty/missing:

        1. ``params["project_dir"]`` -- stable client project identity.
        2. ``adapter._project_dir`` / ``adapter._instance_overrides``.
        3. ``params["cwd"]`` -- legacy/dynamic fallback.
        4. ``params["trusted_dirs"][0]`` -- final compatibility fallback.

        Returns ``None`` only when none of the above yield a usable path; we
        deliberately do NOT fall back to ``Path.cwd()`` of the agent-server
        process because that's typically ``~/.jiuwenswarm`` and would
        mislabel the displayed ``files.allow_write`` entry.
        """
        if isinstance(params, dict):
            project_dir = params.get("project_dir")
            if isinstance(project_dir, str) and project_dir.strip():
                return project_dir.strip()
        try:
            agent = self._agent_manager.get_agent_nowait(channel_id)
        except Exception as exc:
            logger.info("[command.sandbox] get_agent_nowait failed: %s", exc)
            return None
        adapter = self._resolve_adapter(agent)
        if adapter is None:
            return None
        direct = getattr(adapter, "_project_dir", None)
        if direct:
            return str(direct)
        overrides = getattr(adapter, "_instance_overrides", None)
        if isinstance(overrides, dict):
            value = overrides.get("project_dir")
            if value:
                return str(value)
        if isinstance(params, dict):
            cwd_value = params.get("cwd")
            if isinstance(cwd_value, str) and cwd_value.strip():
                return cwd_value.strip()
            trusted_dirs = params.get("trusted_dirs")
            if isinstance(trusted_dirs, (list, tuple)) and trusted_dirs:
                first = str(trusted_dirs[0]).strip()
                if first:
                    return first
        return None

    def _resolve_active_is_code_agent(self, channel_id: str) -> bool:
        """Look up whether ``channel_id``'s adapter is the code-agent flavor.

        Mirrors :meth:`_resolve_active_project_dir`'s adapter lookup so the
        three sandbox call sites (``_dry_run_files_policy``,
        ``_handle_sandbox_files_set`` / ``_remove``'s ``find_auto_managed_
        match``, ``_attach_effective_sandbox_files``'s
        ``list_effective_sandbox_files``) all hand the same flag into
        ``sysop_builder``. Without this, the dry-run / display side would
        always assume non-code-agent and mismatch the actual mount layout
        a Code adapter produces at sandbox-start time (project_dir vs
        ``get_agent_workspace_dir``).

        Returns ``False`` on any failure path (no agent, no adapter, attr
        absent) — that matches the base class default and keeps the dry-run
        / display strictly aligned with what :class:`JiuWenSwarmDeepAdapter`
        emits when ``_is_code_agent`` was never set.
        """
        try:
            agent = self._agent_manager.get_agent_nowait(channel_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[command.sandbox] is_code_agent lookup: get_agent_nowait failed: %s", exc)
            return False
        adapter = self._resolve_adapter(agent)
        if adapter is None:
            return False
        return bool(getattr(adapter, "_is_code_agent", False))

    @staticmethod
    def _effective_files_from_adapter(adapter: Any) -> dict[str, list[dict[str, str]]] | None:
        """Read effective sandbox file mounts from the adapter's active sysop card."""
        card = getattr(adapter, "_sys_operation_card", None)
        if card is None:
            return None
        gateway_config = getattr(card, "gateway_config", None)
        launcher = getattr(gateway_config, "launcher_config", None) if gateway_config else None
        extra_params = getattr(launcher, "extra_params", None) if launcher else None
        if not isinstance(extra_params, dict):
            return None
        policy = extra_params.get("policy")
        if not isinstance(policy, dict):
            return None
        return effective_files_from_policy(policy)

    def _attach_effective_sandbox_files(
        self,
        payload: dict[str, Any],
        channel_id: str,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Inject ``effective_files`` into the ``/sandbox`` response payload.

        Prefer the filesystem policy cached on the active adapter's sysop card
        (same payload jiuwenbox uses at exec time). Fall back to a fresh build
        when no matching agent/sysop exists yet.
        """
        try:
            project_dir = self._resolve_active_project_dir(channel_id, params)
            adapter = None
            try:
                agent = self._agent_manager.get_agent_nowait(
                    channel_id,
                    project_dir=project_dir,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("[command.sandbox] get_agent_nowait failed: %s", exc)
                agent = None
            if agent is not None:
                adapter = self._resolve_adapter(agent)
            if adapter is not None:
                adapter_project_dir = getattr(adapter, "_project_dir", None)
                if (
                    project_dir
                    and adapter_project_dir
                    and str(adapter_project_dir) != str(project_dir)
                ):
                    logger.warning(
                        "[command.sandbox] project_dir mismatch for effective_files: "
                        "client=%r adapter=%r",
                        project_dir,
                        adapter_project_dir,
                    )
                cached = self._effective_files_from_adapter(adapter)
                if cached is not None:
                    payload["effective_files"] = cached
                    return

            files_runtime: list[dict[str, Any]] | None = None
            runtime = payload.get("runtime")
            if isinstance(runtime, dict):
                rt_files = runtime.get("files")
                if isinstance(rt_files, list):
                    files_runtime = rt_files
            if files_runtime is None:
                files_in_payload = payload.get("files")
                if isinstance(files_in_payload, list):
                    files_runtime = files_in_payload
            if files_runtime is None:
                files_runtime = get_sandbox_runtime().get("files") or []
            is_code_agent = self._resolve_active_is_code_agent(channel_id)
            payload["effective_files"] = list_effective_sandbox_files(
                files_runtime,
                project_dir=project_dir,
                is_code_agent=is_code_agent,
                startup_mode=get_sandbox_startup_mode(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[command.sandbox] attach effective_files failed: %s", exc)

    @staticmethod
    def _read_landlock_compatibility(policy_path: Path | None) -> str:
        if policy_path is None or not policy_path.is_file():
            return "best_effort"
        try:
            import yaml

            data = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                landlock = data.get("landlock")
                if isinstance(landlock, dict):
                    compat = landlock.get("compatibility")
                    if isinstance(compat, str) and compat.strip():
                        return compat.strip()
        except Exception as exc:
            logger.debug("[command.sandbox] read landlock compatibility failed: %s", exc)
        return "best_effort"

    async def _attach_landlock_status(self, payload: dict[str, Any]) -> None:
        """Attach jiuwenbox Landlock capability summary to sandbox responses."""
        try:
            endpoint = get_sandbox_endpoint()
            jb = payload.get("jiuwenbox")
            if isinstance(jb, dict) and jb.get("host") and jb.get("port"):
                host = str(jb["host"])
                port = int(jb["port"])
            else:
                url = endpoint.get("url") or "http://127.0.0.1:8321"
                host, port = self._parse_sandbox_host_port(url)

            health = await self._jiuwenbox_runner.fetch_health(host, port)
            landlock_supported = bool(health.get("landlock_supported")) if health else False

            policy_file = endpoint.get("policy_file") or default_sandbox_policy_file()
            policy_path = resolve_sandbox_policy_path(policy_file)
            compatibility = self._read_landlock_compatibility(policy_path)

            payload["landlock"] = {
                "supported": landlock_supported,
                "compatibility": compatibility,
            }
        except Exception as exc:
            logger.warning("[command.sandbox] attach landlock status failed: %s", exc)

    async def _apply_sandbox_runtime_patch(
        self, channel_id: str, runtime: dict[str, Any], *, files_changed: bool
    ) -> None:
        agent = self._agent_manager.get_agent_nowait(channel_id)
        adapter = self._resolve_adapter(agent)
        if adapter is None or not hasattr(adapter, "apply_sandbox_runtime_patch"):
            return
        try:
            await adapter.apply_sandbox_runtime_patch(runtime, files_changed=files_changed)
        except (FileNotFoundError, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        except Exception as exc:
            logger.warning("[command.sandbox] apply_sandbox_runtime_patch failed: %s", exc)

    @staticmethod
    def _resolve_adapter(agent: Any) -> Any:
        """从 JiuwenSwarm 中提取底层 Deep/Code Adapter (持 _sys_operation_card 的实例)."""
        if agent is None:
            return None
        for attr in ("_adapter", "adapter", "_active_adapter"):
            inner = getattr(agent, attr, None)
            if inner is not None and hasattr(inner, "apply_sandbox_runtime_patch"):
                return inner
        # 兜底: agent 本身有相关方法
        if hasattr(agent, "apply_sandbox_runtime_patch"):
            return agent
        return None

    @staticmethod
    def resolve_adapter(agent: Any) -> Any:
        """Public wrapper for :meth:`_resolve_adapter` (避开 protected-access)."""
        return AgentWebSocketServer._resolve_adapter(agent)

    @staticmethod
    def _parse_sandbox_host_port(url: str) -> tuple[str, int]:
        """从 sandbox url 解析 host:port; 默认 127.0.0.1:8321."""
        from urllib.parse import urlparse

        try:
            parsed = urlparse(url)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 8321
        except Exception:
            host, port = "127.0.0.1", 8321
        return host, int(port)

    @staticmethod
    def _is_tcp_port_bindable(host: str, port: int) -> bool:
        """``True`` 表示当前能在 ``host:port`` 上 ``bind`` 成功 (即没有被占用)。

        不去探测 ``/health`` 之类应用层信息——只看四层占用情况, 谁占着、占着的
        是不是 jiuwenbox 都不关心。
        """
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            try:
                sock.bind((host, port))
            except OSError as exc:
                logger.warning("[sandbox.port] cannot bind %s:%d: %s (winerror=%s)",
                               host, port, exc, getattr(exc, "winerror", None))
                return False
            return True
        finally:
            sock.close()

    @staticmethod
    def _pick_free_tcp_port(host: str) -> int:
        """让内核挑一个空闲端口 (``bind`` 到 0); 仅用于绑定测试, 不会真正监听。

        存在 TOCTOU 风险 (返回后端口可能立即被别人抢), 但接下来 uvicorn 起来
        通常足够快; 即便撞上, uvicorn 自己会因 EADDRINUSE 失败, 上游再报错。
        """
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            return int(sock.getsockname()[1])

    def _allocate_internal_jiuwenbox_port(
        self,
        host: str,
        preferred_port: int,
    ) -> int:
        """internal 模式下确定 jiuwenbox 实际监听端口。

        - 若本 runner 已经在 ``host:preferred_port`` 上拥有一个仍在跑的 jiuwenbox,
          直接复用 (避免重复 spawn);
        - 否则若 ``preferred_port`` 当前无人占用, 用之;
        - 再否则让内核挑一个空闲端口返回。
        """
        if self._jiuwenbox_runner.is_owned_listener(host, preferred_port):
            return preferred_port
        if self._is_tcp_port_bindable(host, preferred_port):
            return preferred_port
        new_port = self._pick_free_tcp_port(host)
        logger.warning(
            "[command.sandbox] cannot bind preferred port %s:%d; "
            "allocating fresh port %d for new jiuwenbox instance",
            host,
            preferred_port,
            new_port,
        )
        return new_port

    async def _handle_command_resume(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            query = params.get("query")
            session_id = query if isinstance(query, str) and query.strip() else "sess_mock_resume"
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "session_id": session_id,
                    "query": query if isinstance(query, str) else "",
                    "resumed": True,
                    "preview": "Mock resumed conversation",
                },
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.resume failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_session(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            session_id = request.session_id or "sess_mock"
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "session_id": session_id,
                    "remote_url": f"https://example.com/session/{session_id}",
                    "qr_text": f"session:{session_id}",
                },
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.session failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_command_status(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            action = str(params.get("action", "overview")).strip().lower()

            if action == "usage":
                sessions, total = get_all_sessions_metadata(limit=500, offset=0)
                messages_total = sum(s.get("message_count", 0) for s in sessions)
                model_counts: dict[str, int] = {}
                for s in sessions:
                    mode = str(s.get("mode", "unknown"))
                    model_counts[mode] = model_counts.get(mode, 0) + 1
                active_days_set: set[str] = set()
                longest_hours = 0.0
                for s in sessions:
                    created = s.get("created_at", 0)
                    last = s.get("last_message_at", 0)
                    if created:
                        try:
                            day_str = _dt.datetime.fromtimestamp(
                                created, tz=_dt.timezone.utc
                            ).strftime("%Y-%m-%d")
                            active_days_set.add(day_str)
                        except Exception:  # noqa: BLE001
                            pass
                    if created and last:
                        longest_hours = max(longest_hours, (last - created) / 3600)

                models_used = [{"name": k, "count": v} for k, v in sorted(model_counts.items(), key=lambda x: -x[1])]
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "sessions_total": total,
                        "messages_total": messages_total,
                        "models_used": models_used,
                        "active_days": len(active_days_set),
                        "longest_session_hours": round(longest_hours, 1),
                    },
                )
            elif action == "config":
                config_path = str(get_config_file())
                settings_sources: list[str] = []
                config_dir = os.getenv("JIUWENSWARM_CONFIG_DIR")
                if config_dir:
                    settings_sources.append(f"env:JIUWENSWARM_CONFIG_DIR={config_dir}")
                settings_sources.append(config_path)
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "config_path": config_path,
                        "settings_sources": settings_sources,
                    },
                )
            else:
                # overview (default)
                config = get_config()
                session_id = request.session_id or ""
                default_models = get_default_models(config)
                active_entry = default_models[0] if default_models else {}
                mcc = active_entry.get("model_client_config", {})
                model_name = str(mcc.get("model_name", "") or config.get("model", ""))
                provider = str(mcc.get("client_provider", "") or config.get("model_provider", ""))
                api_base = str(mcc.get("api_base", "") or config.get("api_base", ""))

                mcp_servers = get_mcp_servers()
                mcp_summary = [
                    {
                        "name": str(s.get("name", "unknown")),
                        "enabled": bool(s.get("enabled", True)),
                        "transport": str(s.get("transport", "unknown")),
                    }
                    for s in mcp_servers
                    if isinstance(s, dict)
                ]

                config_path = str(get_config_file())
                settings_sources: list[str] = []
                config_dir = os.getenv("JIUWENSWARM_CONFIG_DIR")
                if config_dir:
                    settings_sources.append(f"env:JIUWENSWARM_CONFIG_DIR={config_dir}")
                settings_sources.append(config_path)

                # Memory diagnostics — use the actual workspace dir (trusted_dir or cwd),
                # same as ProjectMemoryRail, so we detect JIUWESWARM.md where /init creates it.
                params = request.params or {}
                workspace_dir = str(params.get("cwd", "") or os.getcwd())
                trusted_dirs = params.get("trusted_dirs")
                if isinstance(trusted_dirs, list) and trusted_dirs:
                    workspace_dir = str(trusted_dirs[0])
                try:
                    from jiuwenswarm.agents.harness.common.rails.project_memory import (
                        clear_project_memory_cache,
                        discover_and_load_memory_files,
                        get_large_memory_files,
                    )
                    clear_project_memory_cache(workspace_dir)
                    project_files = discover_and_load_memory_files(
                        workspace=workspace_dir, target_path=workspace_dir,
                    )
                    memory_warnings = get_large_memory_files(project_files)
                    logger.info(
                        "[AgentWebSocketServer] memory diagnostics: "
                        "workspace_dir=%s, files=%d, warnings=%d",
                        workspace_dir, len(project_files), len(memory_warnings),
                    )
                except Exception as exc:
                    logger.warning(
                        "[AgentWebSocketServer] memory diagnostics failed: "
                        "workspace_dir=%s, error=%s",
                        workspace_dir, exc,
                    )
                    memory_warnings = []

                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "version": __version__,
                        "session_id": session_id,
                        "cwd": str(params.get("cwd", "") or os.getcwd()),
                        "model": model_name,
                        "provider": provider,
                        "api_base": api_base,
                        "connection_status": "connected",
                        "mcp_servers": mcp_summary,
                        "config_path": config_path,
                        "settings_sources": settings_sources,
                        "memory_warnings": memory_warnings,
                    },
                )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.status failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_browser_runtime_restart(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            from openjiuwen.harness.tools import browser_move

            reset_runtimes = await _reset_requested_browser_runtime_if_available(
                browser_move,
                request.params or {},
            )
            result = browser_move.restart_local_browser_runtime_server()
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "result": result,
                    "reset_runtimes": reset_runtimes,
                },
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] browser.runtime_restart failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from dataclasses import asdict as dataclass_asdict
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

        try:
            workspace_dir = request.params.get("workspace_dir") if request.params else None
            service = AgentConfigService(workspace_dir)
            agents = service.list_agents()
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"agents": [dataclass_asdict(a) for a in agents]},
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.list failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_get(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from dataclasses import asdict as dataclass_asdict
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

        try:
            params = request.params or {}
            name = params.get("name", "")
            workspace_dir = params.get("workspace_dir")
            service = AgentConfigService(workspace_dir)
            agent = service.get_agent(name)
            if agent is None:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": f"Agent 不存在: {name}"},
                )
            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"agent": dataclass_asdict(agent)},
                )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.get failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _generate_agent_with_llm(
        self, name: str, description: str
    ) -> tuple[str, str] | None:
        """调用 LLM 生成 agent 的 whenToUse 和 systemPrompt。

        Returns:
            (when_to_use, system_prompt) 或 None（生成失败时回退到模板）
        """
        model = self._resolve_model(None)
        if model is None:
            logger.warning("[agents.create] no model available for LLM generation")
            return None

        from openjiuwen.core.foundation.llm.schema.message import UserMessage

        full_prompt = f"""{_AGENT_CREATION_SYSTEM_PROMPT}

---
请为以下 agent 生成配置：

名称: {name}
描述: {description}

返回 JSON 对象，包含 whenToUse 和 systemPrompt 两个字段。不要返回其他内容。"""

        try:
            result = await model.invoke(
                [UserMessage(content=full_prompt)],
                max_tokens=2000,
                temperature=0.3,
            )
            text = getattr(result, "content", None) or str(result)
        except Exception:
            logger.exception("[agents.create] LLM generation failed")
            return None

        # 解析 JSON 响应
        import re as _re

        import json as _json
        try:
            data = _json.loads(text.strip())
        except _json.JSONDecodeError:
            match = _re.search(r"\{[\s\S]*\}", text)
            if not match:
                logger.warning("[agents.create] no JSON found in LLM response: %s", text[:200])
                return None
            try:
                data = _json.loads(match.group(0))
            except _json.JSONDecodeError:
                logger.warning("[agents.create] JSON parse failed: %s", text[:200])
                return None

        when_to_use = (data.get("whenToUse") or "").strip()
        system_prompt = (data.get("systemPrompt") or "").strip()

        if not when_to_use or not system_prompt:
            logger.warning("[agents.create] incomplete LLM response: %s", data)
            return None

        return when_to_use, system_prompt

    async def _handle_agents_create(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from dataclasses import asdict as dataclass_asdict
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService, CreateAgentParams

        try:
            params = dict(request.params or {})
            workspace_dir = params.pop("workspace_dir", None)
            generate = params.pop("generate", True)

            # LLM 生成 when_to_use 和 prompt（失败时回退到请求中的模板值）
            generated = False
            if generate:
                name = params.get("name", "")
                description = params.get("description", "")
                if name and description:
                    llm_result = await self._generate_agent_with_llm(name, description)
                    if llm_result:
                        params["when_to_use"] = llm_result[0]
                        params["prompt"] = llm_result[1]
                        generated = True

            p = CreateAgentParams(**{k: v for k, v in params.items()
                                      if k in CreateAgentParams.__dataclass_fields__})
            service = AgentConfigService(workspace_dir)
            agent = service.create_agent(p)
            # 自动在 config.yaml 中启用新创建的 agent
            applied = True
            reload_error = ""
            try:
                upsert_subagent_in_config(agent.name, enabled=True)
                await self._agent_manager.reload_agents_config(get_config(), None)
            except Exception as reload_exc:
                applied = False
                reload_error = str(reload_exc)
                logger.warning("[AgentWebSocketServer] agents.create reload failed: %s", reload_exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "agent": dataclass_asdict(agent),
                    "generated": generated,
                    "applied": applied,
                    "reload_error": reload_error or None,
                },
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.create failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_update(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from dataclasses import asdict as dataclass_asdict
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService, UpdateAgentParams

        try:
            params = dict(request.params or {})
            name = params.pop("name", "")
            workspace_dir = params.pop("workspace_dir", None)
            generate = params.pop("generate", False)

            # LLM 生成 when_to_use 和 prompt（默认不生成，需显式 --generate）
            generated = False
            if generate and name and params.get("description"):
                llm_result = await self._generate_agent_with_llm(name, params["description"])
                if llm_result:
                    params["when_to_use"] = llm_result[0]
                    params["prompt"] = llm_result[1]
                    generated = True

            p = UpdateAgentParams(**{k: v for k, v in params.items()
                                      if k in UpdateAgentParams.__dataclass_fields__})
            service = AgentConfigService(workspace_dir)
            agent = service.update_agent(name, p)

            # 更新后热加载（对齐 create/delete 的模式）
            applied = True
            reload_error = ""
            try:
                await self._agent_manager.reload_agents_config(get_config(), None)
            except Exception as reload_exc:
                applied = False
                reload_error = str(reload_exc)
                logger.warning("[AgentWebSocketServer] agents.update reload failed: %s", reload_exc)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "agent": dataclass_asdict(agent),
                    "generated": generated,
                    "applied": applied,
                    "reload_error": reload_error or None,
                },
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.update failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_delete(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

        try:
            params = request.params or {}
            name = params.get("name", "")
            workspace_dir = params.get("workspace_dir")
            service = AgentConfigService(workspace_dir)
            ok = service.delete_agent(name)
            # 自动从 config.yaml 中移除被删除的 agent
            applied = True
            reload_error = ""
            try:
                remove_subagent_from_config(name)
                await self._agent_manager.reload_agents_config(get_config(), None)
            except Exception as reload_exc:
                applied = False
                reload_error = str(reload_exc)
                logger.warning("[AgentWebSocketServer] agents.delete reload failed: %s", reload_exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"ok": ok, "applied": applied, "reload_error": reload_error or None},
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.delete failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_set_enabled(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        enabled: bool
    ) -> None:
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

        action = "enable" if enabled else "disable"
        try:
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("agent name is required")
            workspace_dir = params.get("workspace_dir")
            service = AgentConfigService(workspace_dir)
            agent = service.get_agent(name)
            if agent is None:
                raise ValueError(f"Agent 不存在: {name}")
            if agent.source == "builtin":
                raise ValueError(f"不能启用/禁用内置 agent: {name}")

            upsert_subagent_in_config(name, enabled=enabled)
            applied = True
            reload_error = ""
            try:
                await self._agent_manager.reload_agents_config(get_config(), None)
            except Exception as reload_exc:
                applied = False
                reload_error = str(reload_exc)
                logger.warning("[AgentWebSocketServer] agents.%s reload failed: %s", action, reload_exc)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "name": name,
                    "enabled": enabled,
                    "applied": applied,
                    "reload_error": reload_error or None,
                },
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.%s failed: %s", action, e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agents_tools_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

        try:
            params = request.params or {}
            workspace_dir = params.get("workspace_dir")
            service = AgentConfigService(workspace_dir)
            result = service.list_available_tools()
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result,
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agents.tools_list failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_config_cache_clear(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            from jiuwenswarm.agents.harness.common.memory.config import clear_config_cache

            clear_config_cache()
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"cleared": True},
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] config.cache_clear failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agent_prewarm_sync(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Reconcile background prewarming for the Gateway's live channels."""
        params = request.params if isinstance(request.params, dict) else {}
        raw_channels = params.get("enabled_channels")
        if not isinstance(raw_channels, list):
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "enabled_channels must be a list", "code": "BAD_REQUEST"},
            )
        else:
            stats = await self._agent_manager.sync_prewarm_channels(
                [str(channel) for channel in raw_channels],
                config=params.get("config"),
                env=params.get("env"),
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=stats,
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_agent_reload_config(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            config_payload = params.get("config")
            env_overrides = params.get("env")
            target_channel_id = str(params.get("target_channel_id") or "").strip() or None
            target_session_id = str(params.get("target_session_id") or "").strip() or None
            raw_reload_scopes = params.get("reload_scopes")
            reload_scopes = {
                str(scope)
                for scope in raw_reload_scopes
                if isinstance(scope, str) and scope
            } if isinstance(raw_reload_scopes, list) else set()

            reload_kwargs = {}
            if target_channel_id:
                reload_kwargs["target_channel_id"] = target_channel_id
            if target_session_id:
                reload_kwargs["target_session_id"] = target_session_id
            if reload_scopes:
                reload_kwargs["reload_scopes"] = reload_scopes
            agent_reload_scopes = {"model", "team", "permissions", "agent_runtime"}
            should_reload_agents = not reload_scopes or bool(reload_scopes & agent_reload_scopes)
            if should_reload_agents:
                await self._agent_manager.reload_agents_config(
                    config_payload,
                    env_overrides,
                    **reload_kwargs,
                )

            # Hot-reload ProactiveEngine config if available
            should_reload_proactive = not reload_scopes or bool(reload_scopes & {"model", "proactive", "agent_runtime"})
            if self._proactive_engine is not None and should_reload_proactive:
                cfg = get_config()
                proactive_cfg = cfg.get("proactive_recommendation", {})
                self._proactive_engine.reload_config(proactive_cfg)
                # 重建 proactive agent——它启动时建一次，模型配置固化在实例里。
                # 用户改模型后主 agent 会热更新，但 proactive agent 不在主 agent
                # 链路里，不重建会继续用旧模型（可能已失效/欠费）。
                try:
                    from jiuwenswarm.server.runtime.proactive_adapter import build_proactive_agent
                    self._proactive_engine.rebuild_proactive_agent(build_proactive_agent)
                except Exception as exc:
                    logger.warning("[AgentWebSocketServer] proactive agent rebuild failed: %s", exc)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"reloaded": True},
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] agent.reload_config failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_extensions_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """获取所有 Rail 扩展列表."""
        try:
            manager = get_rail_manager()
            extensions = manager.list_extensions()

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"extensions": extensions},
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] extensions.list failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_extensions_import(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """导入新的 Rail 扩展（文件夹结构）."""
        try:
            params = request.params or {}
            folder_path = params.get("folder_path")

            if not folder_path:
                raise ValueError("缺少 folder_path 参数")

            source_path = Path(folder_path)
            if not source_path.exists() or not source_path.is_dir():
                raise ValueError(f"文件夹不存在或不是目录: {folder_path}")

            manager = get_rail_manager()
            extension = manager.import_extension(folder_path)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=extension,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] extensions.import failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_extensions_delete(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """删除 Rail 扩展."""
        try:
            params = request.params or {}
            name = params.get("name")

            if not name:
                raise ValueError("缺少 name 参数")

            manager = get_rail_manager()
            manager.delete_extension(name)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"deleted": True, "name": name},
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] extensions.delete failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_extensions_toggle(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """切换 Rail 扩展的启用状态，并触发热更新."""
        try:
            params = request.params or {}
            name = params.get("name")
            enabled = params.get("enabled", False)

            if name is None:
                raise ValueError("缺少 name 参数")
            if enabled is None:
                raise ValueError("缺少 enabled 参数")

            manager = get_rail_manager()

            # 1. 确保 agent 实例已设置（用于热更新）
            agent = self._agent_manager.get_agent_nowait()
            if agent is not None:
                agent_instance = await agent.ensure_instance()
                if agent_instance is not None:
                    manager.set_agent_instance(agent_instance)

            # 2. 更新配置文件中的启用状态
            extension = manager.toggle_extension(name, enabled)

            # 3. 触发热更新：根据 enabled 状态注册或注销 rail
            await manager.hot_reload_rail(name, enabled)

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=extension,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] extensions.toggle failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_hooks_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """获取当前 hooks 配置（供 TUI /hooks 命令浏览）."""
        try:
            config_base = get_config()
            hooks_config = load_hooks_config(config_base)
            summary = hooks_config.get_event_summary()

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "events": summary,
                    "disable_all_hooks": hooks_config.disable_all_hooks,
                    "source": "config.yaml",
                },
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] hooks.list failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def send_push(self, msg) -> None:
        """AgentServer 主动向 Gateway 推送消息。

        payload 格式与 AgentResponse.payload 一致，
        可含 event_type 等字段供 Gateway 转为 Message 派发到 Channel。

        投递目标：优先按 ``msg["channel_id"]`` 找该渠道当前连接（桌面形态下
        stdio=PC 前端 / 命名管道=gateway 两条连接并存，不能只看 _current_ws，
        否则 channel_id=desktop 的产物帧会被投给 gateway 并按「未找到 Channel」
        丢弃，PC 前端直播期拿不到产物卡片）；该渠道没有登记连接时，回退到
        原来的 _current_ws 行为，保持与单连接部署一致。

        定向网关：``msg[PUSH_TARGET_KEY] = PUSH_TARGET_GATEWAY`` 时优先投递
        ``GATEWAY_CONN_NAME`` 绑定（gateway 管道连接）——cron 转发等帧的
        channel_id 是发起会话的业务渠道（如 desktop），常规路由会落到 PC
        前端 stdio 连接被静默丢弃；绑定缺失时回退常规路由并告警。
        """
        response_kind = str(msg.get("response_kind") or "").strip()
        gui_rpc_id = ""
        if response_kind.startswith("xiaoyi.gui_rpc."):
            body = msg.get("body")
            if isinstance(body, dict):
                gui_rpc_id = str(body.get("rpc_id") or "")
        channel_id = str(msg.get("channel_id") or "").strip()
        push_target = str(msg.get(PUSH_TARGET_KEY) or "").strip()
        bound = None
        target_via = "current-ws"
        if push_target == PUSH_TARGET_GATEWAY:
            bound = self._channel_conns.get(GATEWAY_CONN_NAME)
            if bound is not None:
                target_via = "gateway-conn"
            else:
                logger.warning(
                    "[AgentWebSocketServer] send_push gateway 定向无绑定"
                    "（%s 未登记），回退常规路由: channel_id=%s",
                    GATEWAY_CONN_NAME,
                    channel_id,
                )
        if bound is None and channel_id:
            bound = self._channel_conns.get(channel_id)
            if bound is not None:
                target_via = "channel-map"
        if bound is not None:
            target_ws, target_send_lock = bound
        else:
            target_ws, target_send_lock = self._current_ws, self._current_send_lock
            target_via = "current-ws"
        owner = None
        payload = msg.get("payload") or {}
        if (
            channel_id == "desktop"
            and isinstance(payload, dict)
            and str(payload.get("request_id", "")).startswith("dll-runtime:")
        ):
            from jiuwenswarm.server.runtime import runtime_guard_stream

            owner = runtime_guard_stream.bind_card(
                target_ws,
                msg.get("owner_request_id"),
                payload["request_id"],
                msg.get("session_id"),
                tool_call_id=msg.get("tool_call_id"),
                find_push_owner=True,
            )
            if owner is not None and owner.send_lock is not None:
                target_ws, target_send_lock = owner.transport, owner.send_lock
                target_via = "runtime-approval-owner"
        if target_ws is None or target_send_lock is None:
            if gui_rpc_id:
                logger.error(
                    "[GUI_RPC_TRACE] phase=AGENT_WS_PUSH_NO_CONNECTION "
                    "rpc_id=%s response_kind=%s",
                    gui_rpc_id,
                    response_kind,
                )
            logger.warning(
                "[AgentWebSocketServer] send_push 失败: 无活跃连接 "
                "channel_id=%s via=%s",
                channel_id,
                target_via,
            )
            raise RuntimeError("No active Gateway connection")

        try:
            wire = build_server_push_wire(msg)
            if gui_rpc_id:
                logger.info(
                    "[GUI_RPC_TRACE] phase=AGENT_WS_SEND_BEGIN rpc_id=%s "
                    "response_kind=%s",
                    gui_rpc_id,
                    response_kind,
                )
            async with target_send_lock:
                if owner is not None and owner.transport is target_ws and not owner.finished:
                    reader_id = owner.current_id or owner.request_id
                    owner.sequence += 1
                    wire = encode_agent_chunk_for_wire(AgentResponseChunk(
                        request_id=reader_id,
                        channel_id=channel_id,
                        payload=payload,
                        is_complete=False,
                    ), response_id=reader_id, sequence=owner.sequence)
                    wire["session_id"] = owner.session_id
                    sent_original = await send_wire_frame(target_ws, wire)
                else:
                    sent_original = await send_wire_payload(target_ws, wire)
            if not sent_original:
                logger.warning(
                    "[AgentWebSocketServer] send_push 内容过大已降级为错误帧: channel_id=%s",
                    msg.get("channel_id", ""),
                )
                return
            logger.info(
                "[AgentWebSocketServer] send_push 投递目标: channel_id=%s via=%s",
                channel_id,
                target_via,
            )
            response_kind = str(msg.get("response_kind") or "").strip()
            if gui_rpc_id:
                logger.info(
                    "[GUI_RPC_TRACE] phase=AGENT_WS_SEND_DONE rpc_id=%s "
                    "response_kind=%s",
                    gui_rpc_id,
                    response_kind,
                )
            if response_kind:
                logger.info(
                    "[AgentWebSocketServer] send_push response_kind wire sent: channel_id=%s kind=%s",
                    msg.get("channel_id", ""),
                    response_kind,
                )
            else:
                logger.info(
                    "[AgentWebSocketServer] send_push 已发送(E2A wire): channel_id=%s",
                    msg.get("channel_id", ""),
                )
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push 失败: %s", e)
            raise

    def get_agent(self):
        """获取 default agent 实例（向后兼容）."""
        return self._agent_manager.get_agent_nowait()

    def get_agent_manager(self) -> AgentManager:
        """获取 AgentManager 实例."""
        return self._agent_manager

    @staticmethod
    def get_conversation_history(session_id: str, page_idx: int) -> dict[str, Any] | None:
        # 按照 session_id 和分页消息获取历史记录
        if not isinstance(session_id, str) or not session_id.strip():
            return None
        if not isinstance(page_idx, int) or page_idx <= 0:
            return None

        normalized_session_id = session_id.strip()
        if not history_exists(normalized_session_id):
            return None
        try:
            raw = load_history_records(normalized_session_id)
        except Exception:
            return None
        if not isinstance(raw, list):
            return None

        page_size = _HISTORY_PAGE_SIZE
        restorable = [
            item for item in raw
            if _is_restorable_history_record(item)
        ]
        total = len(restorable)
        total_pages = max(1, math.ceil(total / page_size))
        if page_idx > total_pages:
            return None

        ordered = list(reversed(restorable))
        start = (page_idx - 1) * page_size
        end = start + page_size
        page_messages = [
            _sanitize_history_record_for_wire(item)
            for item in ordered[start:end]
        ]
        logger.debug(
            "[history.get] session_id=%s page_idx=%s raw_total=%s restorable_total=%s total_pages=%s returned=%s",
            normalized_session_id,
            page_idx,
            len(raw),
            total,
            total_pages,
            len(page_messages),
        )
        return {
            "messages": page_messages,
            "total_pages": total_pages,
            "page_idx": page_idx,
        }

    @staticmethod
    def get_conversation_history_cursor(
        session_id: str,
        cursor: str | None,
        limit: int = _HISTORY_CURSOR_DEFAULT_LIMIT,
        max_bytes: int = _HISTORY_CURSOR_DEFAULT_MAX_BYTES,
    ) -> dict[str, Any]:
        """Return one newest-to-oldest history batch for the cursor protocol."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise InvalidHistoryCursor("session_id is required")
        if cursor is not None and not isinstance(cursor, str):
            raise InvalidHistoryCursor("history cursor must be null or a string")
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= _HISTORY_CURSOR_MAX_LIMIT
        ):
            raise InvalidHistoryCursor(
                f"history limit must be between 1 and {_HISTORY_CURSOR_MAX_LIMIT}"
            )
        if (
            not isinstance(max_bytes, int)
            or isinstance(max_bytes, bool)
            or not _HISTORY_CURSOR_MIN_MAX_BYTES <= max_bytes <= _HISTORY_CURSOR_MAX_MAX_BYTES
        ):
            raise InvalidHistoryCursor(
                "history max_bytes must be between "
                f"{_HISTORY_CURSOR_MIN_MAX_BYTES} and {_HISTORY_CURSOR_MAX_MAX_BYTES}"
            )

        normalized_session_id = session_id.strip()
        data = read_history_cursor_page(
            normalized_session_id,
            cursor=cursor,
            limit=limit,
            max_bytes=max_bytes,
            is_restorable=_is_restorable_history_record,
        )
        messages = data.get("messages")
        if isinstance(messages, list):
            data["messages"] = [
                _sanitize_history_record_for_wire(item)
                for item in messages
                if isinstance(item, dict)
            ]
        logger.debug(
            "[history.get] cursor batch: session_id=%s limit=%s returned=%s "
            "has_more=%s scanned_bytes=%s",
            normalized_session_id,
            limit,
            len(data.get("messages", [])),
            data.get("has_more"),
            data.get("scanned_bytes"),
        )
        return data

    async def _handle_initialize(
            self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """处理 initialize 方法（非流式）.

        调用 AgentManager.initialize 完成初始化，返回 capabilities。

        Args:
            ws: WebSocket 连接
            request: AgentRequest
            send_lock: 发送锁
        """
        logger.info("[AgentServer] initialize: request_id=%s channel_id=%s", request.request_id, request.channel_id)

        try:
            params = request.params if isinstance(request.params, dict) else {}
            client_capabilities = params.get("clientCapabilities", {})
            logger.info(
                "[AgentServer] initialize clientCapabilities: %s",
                client_capabilities,
            )

            extra_config = {
                "protocol_version": params.get("protocolVersion", "0.1.0"),
                "client_capabilities": client_capabilities,
            }
            if request.channel_id == "acp":
                self._set_ws_acp_client_capabilities(ws, client_capabilities)

            channel_id = request.channel_id or "default"
            capabilities = await self._agent_manager.initialize(
                channel_id=channel_id,
                extra_config=extra_config,
            )
            if capabilities is None:
                capabilities = ACP_DEFAULT_CAPABILITIES.copy()

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=capabilities,
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)

            logger.info("[AgentServer] initialize completed: capabilities=%s", capabilities)

        except Exception as e:
            logger.exception("[AgentServer] initialize failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)

    async def _handle_session_create(
            self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle AgentServer-owned creation and TUI external-ID compatibility.

        Normal creation validates project identity before claiming a server-owned
        warm or fresh Session. TUI callers may supply a compatibility ID through
        this same method; AgentServer validates and serializes it, restores or
        persists its binding, and always bypasses prewarming.

        Args:
            ws: WebSocket 连接
            request: AgentRequest
            send_lock: 发送锁
        """
        operation = "session.create"
        logger.info("[AgentServer] %s: request_id=%s", operation, request.request_id)

        try:
            channel_id = request.channel_id or "default"
            params = request.params if isinstance(request.params, dict) else {}
            mode, _, canonical_mode = resolve_agent_request_mode(params.get("mode", "agent"))
            explicit_session_id = params.get("session_id")
            previous_session_id = str(params.get("previous_session_id") or "").strip()
            requested_session_id = (
                explicit_session_id.strip()
                if isinstance(explicit_session_id, str)
                else ""
            )
            external_tui_session = bool(
                requested_session_id
                and request.req_method == ReqMethod.SESSION_CREATE
                and channel_id.strip().lower() == "tui"
            )
            # xiaoyi external：沿用上层 conversationId 作 session_id（裸值）。
            # 目录已存在则复用，不再自造 xiaoyi_*。
            external_xiaoyi_session = bool(
                requested_session_id
                and request.req_method == ReqMethod.SESSION_CREATE
                and channel_id.strip().lower() == "xiaoyi"
            )
            external_session = external_tui_session or external_xiaoyi_session
            # 仅 TUI external 绑定真实代码项目；xiaoyi external 保持 default/work，
            # 不改 work_mode 语义（D2=A）。
            bind_project = external_tui_session
            existing_metadata: dict[str, Any] | None = None
            if requested_session_id and not external_session:
                raise ValueError(
                    "session.create no longer accepts session_id; use session.switch to restore"
                )
            external_id_lock: asyncio.Lock | None = None
            external_id_lock_acquired = False
            if external_session:
                logger.warning(
                    "[AgentServer] %s supplied session_id via session.create; "
                    "bypassing prewarm compatibility path: session_id=%s",
                    "TUI" if external_tui_session else "xiaoyi external",
                    requested_session_id,
                )
                if not is_valid_session_id(requested_session_id):
                    raise ValueError("invalid session_id")

                lock_key = f"external-create:{requested_session_id}"
                external_id_lock = _session_switch_locks.get(lock_key)
                if external_id_lock is None:
                    external_id_lock = asyncio.Lock()
                    _session_switch_locks[lock_key] = external_id_lock
                await external_id_lock.acquire()
                external_id_lock_acquired = True

                # Existing external metadata is authoritative. TUI 前端每条 RPC 注入
                # 当前 cwd，恢复时不得因从其它目录启动而重绑；xiaoyi external 同样
                # 以既有 metadata 为准，避免重启后改 project/work_mode 语义。
                from jiuwenswarm.server.runtime.session.session_metadata import (
                    get_session_metadata,
                )
                existing_metadata = get_session_metadata(requested_session_id)
                if existing_metadata:
                    existing_channel = str(
                        existing_metadata.get("channel_id") or ""
                    ).strip().lower()
                    if external_tui_session:
                        if existing_channel not in {"", "tui"}:
                            raise ValueError(
                                "session_id is already owned by another channel"
                            )
                    else:
                        # xiaoyi：目录名即 requested_session_id，同一会话复用。
                        # mobileMirror 可能把 channel_id 写成 desktop，不视为易主。
                        # 仅拒绝明显属于其它产品命名空间的 id / 渠道。
                        sid = str(requested_session_id or "").strip()
                        foreign_id = sid.startswith("desktop_") or sid.startswith("tui")
                        foreign_channel = existing_channel not in {
                            "",
                            "xiaoyi",
                            "desktop",
                        }
                        if foreign_id or foreign_channel:
                            raise ValueError(
                                "session_id is already owned by another channel"
                            )
                    # xiaoyi：工作空间不绑在 session.create 上（与 gateway 一致，
                    # 每轮 chat.send 的 project_dir/cwd 生效）。拷盘上
                    # default+project_dir 会撞规则3 BAD_REQUEST，重启续聊全灭。
                    # TUI 仍拷 project_dir，它绑的是真实代码项目。
                    copy_fields = (
                        ("project_id", "project_dir", "work_mode", "mode")
                        if external_tui_session
                        else ("project_id", "work_mode", "mode")
                    )
                    for field in copy_fields:
                        value = existing_metadata.get(field)
                        if isinstance(value, str) and value.strip():
                            params[field] = value.strip()
                    mode, _, canonical_mode = resolve_agent_request_mode(
                        params.get("mode", "agent")
                    )
                elif bind_project:
                    # Resolve a new external TUI id while holding the per-id lock.
                    # This keeps concurrent windows from rebinding the same id to
                    # different projects before metadata becomes visible.
                    from jiuwenswarm.server.runtime.session.project_store import (
                        find_or_create_code_project_for_tui_params,
                    )

                    project = find_or_create_code_project_for_tui_params(params)
                    if project is not None:
                        params["project_id"] = project.project_id
                        params["project_dir"] = project.project_dir
                        params["work_mode"] = project.work_mode
                else:
                    # xiaoyi external 新会话：不绑定真实代码项目，
                    # project_id/work_mode 交由后续 resolve_session_work_mode_params
                    # 按 channel_id="xiaoyi" 推断为 default/work（D2=A）。
                    pass
            # Step 1: 归一化 work_mode / project_id / project_dir 三元组
            # (与 web _session_create 共用同一 helper，保持主路径/fallback 一致)
            from jiuwenswarm.server.runtime.session.work_mode import resolve_session_work_mode_params
            binding = resolve_session_work_mode_params(params, channel_id=channel_id)
            if binding.error:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": binding.error, "code": binding.code},
                )
                wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return

            # 校验并解析 project_id / project_dir 绑定关系:
            # 一致性校验、按 project_id 自动补齐 project_dir、禁止单传 project_dir
            from jiuwenswarm.server.runtime.session import project_store
            from jiuwenswarm.common.work_mode import DEFAULT_WEB_WORK_MODE, is_default_project_id
            project_id, project_dir, p_err, p_code = project_store.resolve_session_project_binding(
                binding.project_id, binding.project_dir
            )
            if p_err:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": p_err, "code": p_code},
                )
                wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return

            # Step 3: 确定最终 work_mode
            # 对真实 project_id: 最终 work_mode 以 Project 记录为准;若请求显式传了
            # work_mode 且与 Project 不一致 → BAD_REQUEST(设计文档 §4.1.6)
            # 对默认项目: 使用 binding 归一化的 work_mode
            #
            # has_explicit_work_mode 判定逻辑:
            # - gateway 路径: params 含 _work_mode_explicit marker(由 gateway 注入),
            #   消费后立即 pop。marker=True 表示用户显式传了 work_mode(需一致性校验);
            #   marker=False 表示 gateway 注入的通道默认值(跳过校验)。
            # - 直连路径(非 gateway): marker 缺失,使用 binding.has_explicit_work_mode
            #   (此时 params 为原始值,binding 计算结果正确)。
            explicit_work_mode_marker = params.pop("_work_mode_explicit", None)
            if isinstance(explicit_work_mode_marker, bool):
                has_explicit_work_mode = explicit_work_mode_marker
            else:
                # marker 缺失:直连 AgentServer 调用方,params 为原始值,
                # binding.has_explicit_work_mode 正确反映用户是否显式传了 work_mode
                has_explicit_work_mode = binding.has_explicit_work_mode
            if not is_default_project_id(project_id):
                proj = project_store.get_project_by_id(project_id, cache_bust=True)
                if proj is not None:
                    project_work_mode = proj.work_mode or DEFAULT_WEB_WORK_MODE
                    if has_explicit_work_mode and project_work_mode != binding.work_mode:
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={
                                "error": f"work_mode mismatch: project is '{project_work_mode}' \
                                    but request specified '{binding.work_mode}'",
                                "code": "BAD_REQUEST",
                            },
                        )
                        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                        async with send_lock:
                            await send_wire_payload(ws, wire)
                        return
                    final_work_mode = project_work_mode
                else:
                    # 竞态: project 已被其他进程删除/隐藏。
                    # 不创建指向不存在项目的会话,返回 NOT_FOUND 由调用方决定回退策略。
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "error": f"project not found: {project_id}",
                            "code": "NOT_FOUND",
                        },
                    )
                    wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                    async with send_lock:
                        await send_wire_payload(ws, wire)
                    return
            else:
                final_work_mode = binding.work_mode

            # 将解析后的字段回写 params,保持与 fallback 路径(app_web_handlers)一致,
            # 后续若读取 params.project_id/project_dir/work_mode 可直接拿到规范化值
            params["project_id"] = project_id
            params["project_dir"] = project_dir
            params["work_mode"] = final_work_mode

            # 专家团判型：session.create 携带团包 expert_id 时即 fetch+校验
            # 判型，mode 收敛为 team，绑定字段随 init metadata 一次写全，避免
            # "create 后未 load 就 chat" 的半绑态。失败即拒绝 create，不写脏状态。
            expert_id_param = str(params.get("expert_id") or "").strip()
            expert_binding: dict[str, str] = {}
            if expert_id_param:
                from jiuwenswarm.server.runtime.expert import expert_service as _expert_svc
                from jiuwenswarm.server.runtime.expert import expert_store as _expert_store

                try:
                    _pkg_type, _pkg_dir, _pkg_warnings = (
                        await _expert_svc.fetch_and_classify_expert(expert_id_param)
                    )
                except (
                    _expert_store.ExpertNotFound,
                    _expert_store.ExpertRepoUnavailable,
                    _expert_store.InvalidExpertPackage,
                ) as exc:
                    _code = {
                        "ExpertNotFound": "NOT_FOUND",
                        "ExpertRepoUnavailable": "REPO_UNAVAILABLE",
                        "InvalidExpertPackage": "INVALID_PACKAGE",
                    }[type(exc).__name__]
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={"error": str(exc), "code": _code},
                    )
                    wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                    async with send_lock:
                        await send_wire_payload(ws, wire)
                    return
                if _pkg_type == "team":
                    expert_binding = {
                        "expert_type": "team",
                        "team_template_id": _expert_svc.resolve_expert_group_template_id(),
                    }
                    # 团判型按 final_work_mode 查 WorkModeProfile 注册表
                    # 收敛 canonical（work→team / code→code.team / design→design.team）
                    from jiuwenswarm.common.mode_profiles import (
                        team_canonical_for_work_mode,
                    )

                    canonical_mode = team_canonical_for_work_mode(final_work_mode)
                    params["mode"] = canonical_mode

            from jiuwenswarm.common.mode_matrix import TEAM_CANONICAL_MODES

            is_swarm = (
                bool(params.get("is_swarm")) or canonical_mode in TEAM_CANONICAL_MODES
            )
            if not is_swarm:
                mode, _, canonical_mode = resolve_agent_request_mode(
                    canonical_mode,
                    work_mode=final_work_mode,
                )
                params["mode"] = canonical_mode
            prewarm_eligible = (
                not is_swarm
                and canonical_mode in {"agent", "code", "code.normal"}
            )
            create_token = str(params.get("create_token") or "").strip()
            if external_session:
                claim = WarmClaim(
                    session_id=requested_session_id,
                    prewarm_hit=False,
                    prewarm_status="bypassed",
                )
            else:
                if not create_token:
                    raise ValueError("create_token is required")
                claim = await self._agent_manager.claim_prewarmed_session(
                    channel_id=channel_id,
                    project_id=project_id,
                    project_dir=project_dir,
                    work_mode=final_work_mode,
                    is_swarm=is_swarm,
                    prewarm_eligible=prewarm_eligible,
                    create_token=create_token,
                )
            session_id = claim.session_id

            # 会话目录已存在则拒绝,避免覆盖既有会话元数据(与 web 本地 handler 一致)
            session_dir = get_agent_sessions_dir() / session_id
            if (session_dir / "metadata.json").is_file():
                if not external_session:
                    self._agent_manager.activate_session_prewarm(session_id)
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload={
                            "sessionId": session_id,
                            "session_id": session_id,
                            "projectId": project_id,
                            "projectDir": project_dir,
                            "workMode": final_work_mode,
                            "prewarm_hit": claim.prewarm_hit,
                            "prewarm_status": claim.prewarm_status,
                        },
                    )
                    wire = encode_agent_response_for_wire(
                        resp, response_id=request.request_id
                    )
                    async with send_lock:
                        await send_wire_payload(ws, wire)
                    return
                session_created = False
            else:
                session_created = True

            # 初始化会话元数据(同步写盘),将 project_dir/project_id 等字段落盘
            if session_created:
                from jiuwenswarm.server.runtime.session.session_metadata import init_session_metadata
                channel_metadata = None
                if channel_id.strip().lower() == "tui":
                    workspace = str(params.get("cwd") or project_dir or "").strip()
                    if workspace:
                        channel_metadata = {
                            "cwd": workspace,
                            "project_dir": project_dir or workspace,
                        }
                init_session_metadata(
                    session_id=session_id,
                    channel_id=channel_id,
                    user_id=params.get("user_id", ""),
                    title=params.get("title", ""),
                    mode=canonical_mode,
                    project_dir=project_dir,
                    project_id=project_id,
                    work_mode=final_work_mode,
                    cron_id=str(params.get("cron_id") or "").strip(),
                    expert_id=expert_id_param,
                    expert_type=expert_binding.get("expert_type", "agent"),
                    team_name=(
                        _expert_svc.build_expert_group_team_name(expert_id_param, session_id)
                        if expert_binding
                        else ""
                    ),
                    team_template_id=expert_binding.get("team_template_id", ""),
                    channel_metadata=channel_metadata,
                )
                if not external_session:
                    self._agent_manager.activate_session_prewarm(session_id)

            # team prepare 必须在 ack 前完成，避免首条 chat.send 与分布式切换竞态；
            # 可选 KVC 信号放到回包后异步，避免拖慢 create RPC。
            lifecycle_params = dict(params)
            lifecycle_params["mode"] = canonical_mode
            lifecycle_reason = "session.create switch: "
            (
                _target_is_team,
                _resolved_mode,
                switch_context,
                team_manager,
                dispatch_signals,
            ) = await self._prepare_session_switch_owner(
                channel_id=channel_id,
                target_session_id=session_id,
                previous_session_id=previous_session_id,
                params=lifecycle_params,
                reason=lifecycle_reason,
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "sessionId": session_id,
                    "session_id": session_id,
                    "projectId": project_id,
                    "projectDir": project_dir,
                    "workMode": final_work_mode,
                    "prewarm_hit": claim.prewarm_hit,
                    "prewarm_status": claim.prewarm_status,
                    **(
                        {"created": session_created, "mode": canonical_mode}
                        if external_session
                        else {}
                    ),
                },
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)

            logger.info("[AgentServer] %s completed: session_id=%s", operation, session_id)

            if switch_context is not None and dispatch_signals is not None:
                kvc_task = asyncio.create_task(
                    self._dispatch_session_switch_kvc(
                        channel_id=channel_id,
                        target_session_id=session_id,
                        previous_session_id=previous_session_id,
                        reason=lifecycle_reason,
                        context=switch_context,
                        team_manager=team_manager,
                        dispatch_signals=dispatch_signals,
                    ),
                    name=f"session-create-kvc-{session_id}",
                )
                _background_session_kvc_tasks.add(kvc_task)
                kvc_task.add_done_callback(_background_session_kvc_tasks.discard)
                kvc_task.add_done_callback(_log_background_session_kvc_failure)

        except Exception as e:
            logger.exception("[AgentServer] %s failed: %s", operation, e)
            if not locals().get("external_session", False):
                await self._agent_manager.release_session_prewarm_claim(
                    locals().get("session_id")
                )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
        finally:
            external_id_lock = locals().get("external_id_lock")
            if (
                external_id_lock is not None
                and locals().get("external_id_lock_acquired", False)
            ):
                external_id_lock.release()

    async def _handle_session_fork(
            self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle session.fork: filesystem copy + in-memory context copy.

        Args:
            ws: WebSocket connection.
            request: AgentRequest with source_session_id, target_session_id, title.
            send_lock: Send lock.
        """
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            copy_session_context,
            copy_session_state,
            fork_session,
        )

        logger.info(
            "[AgentServer] session.fork: request_id=%s", request.request_id
        )

        try:
            params = request.params if isinstance(request.params, dict) else {}
            source = str(params.get("source_session_id") or "").strip()
            target = str(params.get("target_session_id") or "").strip()
            fork_title = str(params.get("title") or "").strip()
            channel_id = request.channel_id or "default"

            if not source:
                raise ValueError("source_session_id is required")
            if not target:
                target = await self._agent_manager.create_session(channel_id=channel_id)

            # 1. Filesystem fork (copies history.json, writes metadata)
            result = fork_session(
                source_session_id=source,
                target_session_id=target,
                title=fork_title,
                channel_id=channel_id,
            )

            # 2. Copy in-memory context (LLM conversation history)
            agent = self._agent_manager.get_agent_nowait(channel_id)
            deep_agent = None
            if agent is not None:
                deep_agent = await agent.ensure_instance()
                await copy_session_context(deep_agent, source, target)
            else:
                logger.warning(
                    "[AgentServer] session.fork: no agent for channel %s, "
                    "in-memory context copy skipped",
                    channel_id,
                )

            # 3. Copy DeepAgentState (task_plan, plan_mode, etc.)
            from openjiuwen.core.single_agent.schema.agent_card import AgentCard

            await copy_session_state(
                source_session_id=source,
                target_session_id=target,
                card=deep_agent.card if deep_agent is not None else AgentCard(id="jiuwenswarm", name="jiuwenswarm"),
                deep_agent=deep_agent,
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=result,
            )
            wire = encode_agent_response_for_wire(
                resp, response_id=request.request_id
            )
            async with send_lock:
                await send_wire_payload(ws, wire)

            logger.info(
                "[AgentServer] session.fork completed: source=%s target=%s title=%s",
                source, target, result.get("title", ""),
            )

        except ValueError as e:
            logger.warning("[AgentServer] session.fork ValueError: %s", e)
            code = (
                "NOT_FOUND" if "not found" in str(e)
                else "ALREADY_EXISTS" if "already exists" in str(e)
                else "BAD_REQUEST"
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e), "code": code},
            )
            wire = encode_agent_response_for_wire(
                resp, response_id=request.request_id
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
        except Exception as e:
            logger.exception("[AgentServer] session.fork failed: %s", e)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(e)},
            )
            wire = encode_agent_response_for_wire(
                resp, response_id=request.request_id
            )
            async with send_lock:
                await send_wire_payload(ws, wire)

    async def _handle_acp_tool_response(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        jsonrpc_id = params.get("jsonrpc_id")
        response_payload = params.get("response")
        if not isinstance(response_payload, dict):
            response_payload = {}

        if get_acp_output_manager().complete_jsonrpc_response(jsonrpc_id, response_payload):
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"accepted": True},
            )
        else:
            logger.info(
                "[AgentServer] ignore unknown/late acp tool response: jsonrpc_id=%s request_id=%s",
                jsonrpc_id,
                request.request_id,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "accepted": False,
                    "ignored": True,
                    "reason": "unknown_or_late_response",
                    "jsonrpc_id": jsonrpc_id,
                },
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_xiaoyi_device_command_response(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        response = DeviceCommandResponse(
            rpc_id=str(params.get("rpc_id") or ""),
            operation_id=str(params.get("operation_id") or ""),
            ok=bool(params.get("ok")),
            result=params.get("result") if isinstance(params.get("result"), dict) else None,
            error_code=params.get("error_code"),
            error_message=params.get("error_message"),
        )
        accepted = get_device_command_manager().complete(response)
        if not accepted:
            logger.info(
                "[AgentServer] ignore unknown/late xiaoyi device response: rpc_id=%s operation_id=%s",
                response.rpc_id,
                response.operation_id,
            )
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "accepted": accepted,
                "rpc_id": response.rpc_id,
                "ignored": not accepted,
            },
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_xiaoyi_gui_rpc_response(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        logger.info(
            "[GUI_RPC_TRACE] phase=AGENT_RESPONSE_RECEIVED rpc_id=%s "
            "source_envelope_request_id=%s",
            str(params.get("rpc_id") or ""),
            request.request_id,
        )
        try:
            response = GuiRpcResponse.from_dict(params)
            accepted = get_gui_rpc_client().complete(response)
        except ValueError as exc:
            response = None
            accepted = False
            logger.warning(
                "[GUI_RPC_TRACE] phase=AGENT_RESPONSE_INVALID rpc_id=%s "
                "error_type=%s",
                str(params.get("rpc_id") or ""),
                type(exc).__name__,
            )
        if response is not None and not accepted:
            logger.info(
                "[GUI_RPC_TRACE] phase=AGENT_RESPONSE_IGNORED rpc_id=%s "
                "reason=unknown_or_completed",
                response.rpc_id,
            )
        elif response is not None:
            logger.info(
                "[GUI_RPC_TRACE] phase=AGENT_RESPONSE_COMPLETED rpc_id=%s "
                "success=%s error_code=%s",
                response.rpc_id,
                response.success,
                response.error_code,
            )
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "accepted": accepted,
                "rpc_id": response.rpc_id if response is not None else "",
                "ignored": not accepted,
            },
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_reverse_rpc_response(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        response: ReverseRpcResponse | None = None
        accepted = False
        try:
            response = ReverseRpcResponse.from_dict(params)
            accepted = get_reverse_rpc_client().complete(response)
        except ValueError:
            logger.warning(
                "[REVERSE_RPC] phase=CLIENT_RESPONSE_INVALID source_request_id=%s",
                request.request_id,
                exc_info=True,
            )
        if response is not None and not accepted:
            logger.info(
                "[REVERSE_RPC] phase=CLIENT_RESPONSE_IGNORED rpc_id=%s "
                "reason=unknown_or_completed",
                response.rpc_id,
            )
        elif response is not None:
            logger.info(
                "[REVERSE_RPC] phase=CLIENT_RESPONSE_COMPLETED rpc_id=%s status=%s",
                response.rpc_id,
                "ok" if response.ok else "error",
            )
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "accepted": accepted,
                "rpc_id": response.rpc_id if response is not None else "",
                "ignored": not accepted,
            },
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def handle_acp_tool_response_for_test(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        """Public test helper that delegates to ACP tool-response handling."""
        await self._handle_acp_tool_response(ws, request, send_lock)

    async def _handle_harness_packages_get(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.get request - retrieve packages info."""
        try:
            service = _new_auto_harness_service(rail=None, agent=None)
            payload = await asyncio.to_thread(service.get_packages_info)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except Exception as exc:
            logger.exception("[AgentServer] harness.packages.get failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_harness_packages_scan(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.scan request - scan runtime extensions."""
        try:
            service = _new_auto_harness_service(rail=None, agent=None)
            payload = await asyncio.to_thread(service.scan_runtime_extensions)
            await asyncio.to_thread(service.save_packages, payload)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except Exception as exc:
            logger.exception("[AgentServer] harness.packages.scan failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_harness_packages_activate(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.activate request - activate a harness package."""
        params = request.params if isinstance(request.params, dict) else {}
        package_id = params.get("package_id")

        if not package_id:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "missing package_id", "code": "BAD_REQUEST"},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            # Get or create the agent instance (auto-create if not exists)
            mode, sub_mode = _apply_resolved_mode_to_request(request)
            agent_mode = "agent" if mode == "auto_harness" else mode
            channel_id = request.channel_id or "web"
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode
            )
            agent_instance = None
            if agent is not None:
                agent_instance = await agent.ensure_instance()
                logger.info(
                    "[AgentServer] harness.packages.activate: agent_instance type=%s, has_load_harness_config=%s",
                    type(agent_instance).__name__ if agent_instance else None,
                    hasattr(agent_instance, "load_harness_config") if agent_instance else False,
                )

            service = _new_auto_harness_service(
                rail=None,
                agent=agent_instance,
                agent_manager=self._agent_manager,
            )
            payload = await service.activate_package(package_id, channel_id=channel_id)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except ValueError as exc:
            logger.warning("[AgentServer] harness.packages.activate validation error: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": _harness_error_code(exc)},
            )
        except Exception as exc:
            logger.exception("[AgentServer] harness.packages.activate failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_harness_packages_deactivate(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.deactivate request - deactivate a harness package."""
        params = request.params if isinstance(request.params, dict) else {}
        package_id = params.get("package_id")

        if not package_id:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "missing package_id", "code": "BAD_REQUEST"},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            # Get or create the agent instance (auto-create if not exists)
            channel_id = request.channel_id or "web"
            mode, sub_mode = _apply_resolved_mode_to_request(request)
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                project_dir=resolve_request_project_dir(request),
                mode=agent_mode,
                sub_mode=sub_mode
            )
            agent_instance = None
            if agent is not None:
                agent_instance = await agent.ensure_instance()

            service = _new_auto_harness_service(
                rail=None,
                agent=agent_instance,
                agent_manager=self._agent_manager,
            )
            payload = await service.deactivate_package(package_id, channel_id=channel_id)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except ValueError as exc:
            logger.warning("[AgentServer] harness.packages.deactivate validation error: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": _harness_error_code(exc)},
            )
        except Exception as exc:
            logger.exception("[AgentServer] harness.packages.deactivate failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_harness_packages_delete(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.delete request - delete a harness package."""
        params = request.params if isinstance(request.params, dict) else {}
        package_id = params.get("package_id")

        if not package_id:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "missing package_id", "code": "BAD_REQUEST"},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        if package_id == "native":
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "Cannot delete native agent version", "code": "BAD_REQUEST"},
            )
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        try:
            mode, sub_mode = _apply_resolved_mode_to_request(request)
            agent_mode = "agent" if mode == "auto_harness" else mode
            agent = await self._agent_manager.get_agent(
                channel_id=request.channel_id,
                project_dir=resolve_request_project_dir(request),
                mode=agent_mode,
                sub_mode=sub_mode
            )
            agent_instance = None
            if agent is not None:
                agent_instance = await agent.ensure_instance()

            service = _new_auto_harness_service(
                rail=None,
                agent=agent_instance,
                agent_manager=self._agent_manager,
            )
            payload = await service.delete_package(package_id, channel_id=request.channel_id)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except ValueError as exc:
            logger.warning("[AgentServer] harness.packages.delete validation error: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": _harness_error_code(exc)},
            )
        except Exception as exc:
            logger.exception("[AgentServer] harness.packages.delete failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    def _resolve_model(self, model_name: Optional[str] = None) -> Optional[Any]:
        """Resolve model from jiuwenswarm config.

        Args:
            model_name: Requested model name, falls back to default if None or not found

        Returns:
            Model instance or None if config cannot be loaded
        """
        # Build model cache if not already done
        if not self._model_cache:
            self._build_model_cache()

        # Resolve by name or use default
        if model_name and model_name in self._model_cache:
            return self._model_cache[model_name]
        return self._default_model

    def _build_model_cache(self) -> None:
        """Build model cache from jiuwenswarm config.yaml (reuse interface_deep logic)."""
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

        config = get_config()

        # Use the same model building method as interface_deep
        build_model_from_entry = getattr(JiuWenSwarmDeepAdapter, '_build_model_from_entry')

        # Build from models.defaults list
        for entry in get_default_models(config):
            mcc = entry.get("model_client_config") or {}
            model_name = mcc.get("model_name")
            if not model_name:
                continue
            mco = entry.get("model_config_obj") or {}
            self._model_cache[model_name] = build_model_from_entry(mcc, mco)

        # Fallback to legacy format if needed (same as interface_deep._build_model_cache_legacy)
        if not self._model_cache:
            default_model_config = config.get("models", {}).get("default", {})
            react_config = config.get("react", {})
            mcc = dict(
                default_model_config.get("model_client_config")
                or react_config.get("model_client_config")
                or {}
            )
            model_name = mcc.get("model_name") or react_config.get("model_name") or "gpt-4"
            if "model_name" not in mcc:
                mcc["model_name"] = model_name
            mco = (
                default_model_config.get("model_config_obj")
                or react_config.get("model_config_obj")
                or {}
            )
            self._model_cache[model_name] = build_model_from_entry(mcc, mco)

        # Set default model (first one)
        if self._model_cache:
            first_name = next(iter(self._model_cache))
            self._default_model = self._model_cache[first_name]
            logger.info(
                "[AgentServer] Built model cache with %d models, default=%s",
                len(self._model_cache), first_name
            )

    async def _handle_schedule_request(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        action: str,
    ) -> None:
        """Handle schedule.* requests - schedule task management."""
        logger.info(
            "[AgentServer] schedule.%s request received: request_id=%s channel_id=%s",
            action, request.request_id, request.channel_id,
        )
        try:
            # Lazy initialization: create scheduler service on first request
            if self._scheduler_service is None:
                logger.info("[AgentServer] Initializing scheduler service on first request")
                self._scheduler_service = _new_auto_harness_service(None, agent=None)
                # Start the scheduler loop
                await self._scheduler_service.start_scheduler()

            params = request.params or {}
            payload: dict[str, Any] = {}

            # For actions that need agent: get agent and set on service (similar to _handle_command_compact)
            needs_agent = action in ("create", "run", "cancel", "delete", "issue_watch_once")
            if needs_agent:
                mode, sub_mode = _apply_resolved_mode_to_request(request)
                agent_mode = "agent" if mode == "auto_harness" else mode
                agent = await self._agent_manager.get_agent(
                    channel_id=request.channel_id or "tui",
                    mode=agent_mode,
                    project_dir=resolve_request_project_dir(request),
                    sub_mode=sub_mode

                )
                if agent is None:
                    raise ValueError("Failed to get agent for schedule request")
                # Set agent on service (service will use it for execution)
                await self._scheduler_service.update_agent_instance(agent)
                self._set_scheduler_agent(agent)
                logger.info("[AgentServer] Set agent for schedule action %s: %s", action, agent is not None)

            if action == "check_config":
                payload = self._scheduler_service.check_schedule_config()

            elif action == "update_config":
                fields = params.get("fields", {})
                payload = self._scheduler_service.update_schedule_config(fields)

            elif action == "create":
                query = params.get("query", "")
                interval_hours = params.get("interval_hours", 4)
                run_immediately = params.get("run_immediately", False)
                model_name = params.get("model_name")
                pipeline = params.get("pipeline")  # Pipeline preference
                # Resolve model from jiuwenswarm config
                model = self._resolve_model(model_name)
                payload = await self._scheduler_service.create_scheduled_task(
                    query, interval_hours, run_immediately, model, pipeline
                )

            elif action == "run":
                query = params.get("query", "")
                model_name = params.get("model_name")
                pipeline = params.get("pipeline")  # Pipeline preference
                # Resolve model from jiuwenswarm config
                model = self._resolve_model(model_name)
                payload = await self._scheduler_service.run_task(query, model, pipeline)

            elif action == "list":
                tasks = await self._scheduler_service.list_scheduled_tasks()
                payload = {"tasks": tasks}

            elif action == "status":
                task_id = params.get("task_id", "")
                task = await self._scheduler_service.get_scheduled_task_status(task_id)
                payload = task if task else {"error": "任务不存在", "task_id": task_id}

            elif action == "logs":
                task_id = params.get("task_id", "")
                log_type = params.get("log_type", "current")
                history_index = params.get("history_index", -1)
                offset = params.get("offset", 0)
                limit = params.get("limit", 500)
                payload = await self._scheduler_service.get_scheduled_task_logs(
                    task_id, log_type, history_index, offset, limit
                )

            elif action == "cancel":
                task_id = params.get("task_id", "")
                payload = await self._scheduler_service.cancel_scheduled_task(task_id)

            elif action == "delete":
                task_id = params.get("task_id", "")
                payload = await self._scheduler_service.delete_scheduled_task(task_id)

            elif action == "issue_watch_once":
                model_name = params.get("model_name")
                model = self._resolve_model(model_name)
                payload = await self._scheduler_service.watch_gitcode_issues_once(params, model)

            elif action == "issue_state_list":
                payload = await self._scheduler_service.list_gitcode_issue_states()

            elif action == "issue_delete":
                payload = await self._scheduler_service.delete_issue_states(params)

            elif action == "issue_matrix":
                payload = await self._scheduler_service.refresh_issue_matrix(params)

            else:
                payload = {"error": f"未知的调度操作: {action}"}

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
            logger.info(
                "[AgentServer] schedule.%s response prepared: request_id=%s channel_id=%s ok=%s payload_keys=%s",
                action, resp.request_id, resp.channel_id, resp.ok, list(payload.keys())[:10],
            )
        except Exception as exc:
            logger.exception("[AgentServer] schedule.%s failed: %s", action, exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        logger.info(
            "[AgentServer] schedule.%s sending response wire: request_id=%s wire_keys=%s",
            action, request.request_id, list(wire.keys())[:10],
        )
        async with send_lock:
            await send_wire_payload(ws, wire)
