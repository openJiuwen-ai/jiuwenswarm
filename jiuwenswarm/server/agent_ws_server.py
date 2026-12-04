# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentWebSocketServer - Gateway 与 AgentServer 之间的 WebSocket 服务端."""

from __future__ import annotations

import asyncio
import datetime as _dt
import importlib
import inspect
import json
import logging
import math
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, ClassVar, Optional
from weakref import WeakValueDictionary

from openjiuwen.core.common.logging import server_logger
from websockets.exceptions import ConnectionClosed as WebSocketConnectionClosed

from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService, reset_harness_packages_state
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.ws_send import send_wire_payload
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_acp_output_manager
from jiuwenswarm.common.utils import (
    get_agent_sessions_dir,
    get_config_file,
    get_user_workspace_dir,
    mask_sensitive,
    resolve_tenant_sessions_dir,
)
from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
    E2A_RESPONSE_KIND_ACP_OUTPUT_REQUEST,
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
)
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.version import __version__
from jiuwenswarm.common.ws_diagnostics import (
    describe_ws_exception,
    describe_ws_peer,
    format_ws_diagnostics,
)
from jiuwenswarm.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    is_interrupt_resume_payload,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import persist_cli_trusted_directory
from jiuwenswarm.extensions.hooks_context import AgentServerChatHookContext, AgentWsServerStartHookContext
from jiuwenswarm.server.runtime.agent_manager import AgentManager, ACP_DEFAULT_CAPABILITIES
from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool
from jiuwenswarm.server.runtime.session.session_metadata import get_all_sessions_metadata
from jiuwenswarm.server.runtime.session.session_history import (
    append_compact_history_records,
    enrich_history_messages_session_id,
    history_exists,
    load_history_records,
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
from jiuwenswarm.server.context import AgentServerServices, RequestContext
from jiuwenswarm.server.dispatch import dispatch_to_handler
from jiuwenswarm.server.transports.push_registry import (
    make_ws_push_subscriber_id,
    get_push_registry,
)
from jiuwenswarm.server.transports.sink import WSSink
from jiuwenswarm.server.pipeline import dispatch_parsed_request
from jiuwenswarm.server.wire_parse import parse_inbound
from jiuwenswarm.server.handlers.ops import (  # noqa: F401  — re-exported for tests
    _reset_active_browser_runtimes_if_available,
)

# 默认路径实现在 handlers/_default.py。本模块留守的连接管理与解析段仍要用其中几个判定函数。
from jiuwenswarm.server.handlers._default import (  # noqa: F401  — re-exported for tests
    _handle_stream,
    _handle_unary,
    _is_explicit_plan_entry_request,
    _is_readonly_goal_get_request,
    _is_stateless_method_request,
    _prepare_tenant_code_mode_chat_turn,
    _session_mode_sync_lock,
    _should_sync_code_mode_state,
    _uses_tenant_pool,
)
# 进程级共享状态与「chat 轮次」方法集合定义在 _shared.py，两边 import 的是同一批对象。
from jiuwenswarm.server.handlers._shared import (  # noqa: F401  — re-exported for tests
    _CODE_MODE_SYNC_METHODS,
    _inject_plan_mode_activation_reminder,
    _session_mode_sync_locks,
    _sync_chat_request_metadata,
)

from jiuwenswarm.server.handlers._shared import (  # noqa: F401  — re-exported for tests
    _apply_resolved_mode_to_request,
    _is_team_metadata_mode,
    _background_session_kvc_tasks,
    _log_background_session_kvc_failure,
    _plan_active_sessions,
    _plan_exited_sessions,
    _SESSION_PREVIOUS_MODE_KEY,
    _sessions_dir_for_request,
    resolve_agent_request_mode,
    resolve_request_project_dir,
)
from jiuwenswarm.common.config import (
    DEFAULT_SANDBOX_POLICY_FILE,
    DEFAULT_SANDBOX_STARTUP_MODE,
    get_config,
    get_default_models,
    get_mcp_server_config,
    get_mcp_servers,
    get_sandbox_endpoint,
    get_sandbox_launcher_type,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
    get_sandbox_startup_mode_explicit,
    remove_mcp_server_in_config,
    resolve_preserve_file_sharing_mode_default,
    resolve_sandbox_policy_path,
    set_mcp_server_enabled_in_config,
    update_sandbox_endpoint,
    update_sandbox_runtime,
    upsert_mcp_server_in_config,
)
from jiuwenswarm.server.sandbox_config_rpc import get_sandbox_config_req_methods
from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner
from jiuwenswarm.runtime.host_services import (
    install_runtime_push_handler,
    restore_runtime_push_handler,
)
from jiuwenswarm.common.security.ws_origin import (
    extract_handshake_request,
    forbidden_origin_response,
    get_header_value,
    is_origin_check_enabled,
    is_allowed_browser_origin,
)
from jiuwenswarm.server.personal_context import PersonalContextHostAPI
from jiuwenswarm.server.personal_context.ws_handler import (
    PERSONAL_CONTEXT_REQUEST_METHODS as _PERSONAL_CONTEXT_REQ_METHODS,
    handle_personal_context_request,
)

logger = logging.getLogger(__name__)


_INTERFACE_DEEP_MODULE = "jiuwenswarm.server.runtime.agent_adapter.interface_deep"
_startup_warmup_task: asyncio.Task[None] | None = None

try:  # legacy API still ships with websockets 15.x; fall back to the default
    # protocol when a future version removes it (see start() ImportError branch).
    from websockets.frames import OP_PONG
    from websockets.legacy.framing import prepare_ctrl
    from websockets.legacy.server import WebSocketServerProtocol
    from websockets.protocol import State
    from websockets.typing import Data

    class _FastPongServerProtocol(WebSocketServerProtocol):
        """Server protocol whose pong() bypasses drain() and writes synchronously.

        OA.05000010 (2026-10-26 outage): the default pong() goes through
        write_frame() = write_frame_sync() + await drain(). While the outbound
        buffer is backed up, the read loop parks on pong's drain line, so later
        pings from the Gateway are never read and the connection gets closed
        after 8 consecutive pong misses. RFC 6455 §5.5.2 only requires answering
        a ping "as soon as is practical", and the library itself already writes
        close frames / broadcasts without waiting for drain — a synchronous
        pong follows the same control-plane / data-plane split.
        """

        async def pong(self, data: Data = b"") -> None:
            if self.state is not State.OPEN:
                return
            self.write_frame_sync(True, OP_PONG, prepare_ctrl(data))

except ImportError:  # pragma: no cover
    _FastPongServerProtocol = None  # type: ignore[assignment,misc]
    # 可用性兜底路径必须可观测:websockets.legacy 一旦被未来版本移除,
    # 本修复会静默退化为默认协议(pong 重新经 drain,OA.05000010 复发),
    # 没有这条告警就只能等故障复现时才发现。
    logger.warning(
        "[AgentWebSocketServer] _FastPongServerProtocol unavailable "
        "(websockets.legacy import failed); falling back to the default "
        "protocol, pong drain suppression disabled (OA.05000010 risk)"
    )


def _import_interface_deep_blocking() -> None:
    if _INTERFACE_DEEP_MODULE not in sys.modules:
        importlib.import_module(_INTERFACE_DEEP_MODULE)


async def _warm_interface_deep_module() -> None:
    """Import interface_deep in a worker thread so listen is not blocked."""
    if _INTERFACE_DEEP_MODULE in sys.modules:
        logger.info("[AgentWebSocketServer] interface_deep_warmup cache=hit elapsed_ms=0.0")
        return
    t0 = time.perf_counter()
    logger.info("[AgentWebSocketServer] interface_deep_warmup cache=miss starting background import")
    await asyncio.to_thread(_import_interface_deep_blocking)
    logger.info(
        "[AgentWebSocketServer] interface_deep_warmup cache=miss ok elapsed_ms=%.1f",
        (time.perf_counter() - t0) * 1000,
    )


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
    if parent.name.lower() == "scripts":
        return False
    has_dll = any(parent.glob("python3*.dll"))
    return has_dll


async def ensure_interface_deep_and_checkpointer() -> None:
    """Make interface_deep importable without a synchronous import on this task.

    Chat/bootstrap used to ``from interface_deep import ...`` on the asyncio
    thread. If listen-after ``to_thread(import)`` was still running, that
    blocked the event loop on the import lock (WS recv + Creating starved).
    Await the background chain first; only then import (cache hit).
    """
    task = _startup_warmup_task
    if task is not None and not task.done():
        # A disconnected request owns its wait, not the server's startup work.
        await asyncio.shield(task)
    if _INTERFACE_DEEP_MODULE not in sys.modules:
        await _warm_interface_deep_module()
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        ensure_persistent_checkpointer,
    )

    await ensure_persistent_checkpointer()



from jiuwenswarm.server.wire_truncate import (  # noqa: F401  — re-exported for tests / handlers
    _HISTORY_PAGE_SIZE,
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
    _WORKFLOW_AGENT_SUMMARY_PREVIEW_LIMIT,
    _WORKFLOW_PHASE_MAX_AGENT_LIMIT,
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
    _find_workflow_phase,
    _workflow_agent_summary,
    _build_workflow_phase_payload,
    _build_workflow_agent_payload,
    _build_workflow_human_prompt_payload,
    _build_workflow_snapshot_payload,
)


class _GatewayWSPushSink:
    """Gateway WS 连接在 :class:`PushRegistry` 里的推送出口。

    为什么不直接用 :class:`WSSink`
    -----------------------------
    ``PushRegistry.push`` 对**抛异常**的订阅者会当场注销（一条坏掉的 SSE 连接
    不该拖垮其他订阅者）。但 WS 侧要求的语义是**发送失败只记 warning，连接照旧
    留着** —— 直接塞裸 ``WSSink`` 会让一次瞬时发送失败就把 Gateway 踢出推送名单，
    直到重连才恢复。

    本类把异常吃在内部、返回 ``False``，注册表因此永远不会注销它。
    """

    __slots__ = ("_inner",)

    def __init__(self, ws: Any, send_lock: asyncio.Lock) -> None:
        self._inner = WSSink(ws, send_lock)

    async def send_wire(self, wire: dict[str, Any]) -> bool:
        try:
            return await self._inner.send_wire(wire)
        # CancelledError 继承 BaseException，不会被下面的 ``except Exception`` 接住，
        # 无需显式放行（同 push_registry.PushRegistry.push）。
        except Exception as e:  # noqa: BLE001 - 失败只 warning，不注销自己（见类 docstring）
            logger.warning("[AgentWebSocketServer] send_push 失败: %s", e)
            return False

    async def send_unary(self, resp: Any, *, response_id: str | None = None) -> bool:
        return await self._inner.send_unary(resp, response_id=response_id)

    async def send_chunk(self, chunk: Any, *, sequence: int, response_id: str | None = None) -> bool:
        return await self._inner.send_chunk(chunk, sequence=sequence, response_id=response_id)

    async def send_error(
        self, request_id: str, message: str, *, code: str = "INTERNAL_ERROR", channel_id: str = ""
    ) -> bool:
        return await self._inner.send_error(request_id, message, code=code, channel_id=channel_id)

    async def send_raw(self, data: Any) -> bool:
        return await self._inner.send_raw(data)


def _snapshot_value(read) -> Any:
    """单项采集失败记 unavailable，不让快照本身打断连接关闭。"""
    try:
        return read()
    except Exception:
        return "unavailable"


def _snapshot_rss_mb(proc: Any) -> Any:
    rss = proc.memory_info().rss
    return round(rss / (1024 * 1024), 1)


def _snapshot_handles(proc: Any) -> Any:
    num_handles = getattr(proc, "num_handles", None)
    if callable(num_handles):
        return num_handles()
    fd_dir = "/proc/self/fd"
    if not os.path.isdir(fd_dir):
        return "unavailable"
    return len(os.listdir(fd_dir))


def _snapshot_sockets(proc: Any) -> Any:
    counted = _count_proc_sockets()
    if counted is not None:
        return counted
    return len(proc.net_connections(kind="inet"))


def _count_proc_sockets() -> int | None:
    """Linux 上数本进程的 socket fd。没有 /proc 时返回 None，改走 psutil。"""
    fd_dir = "/proc/self/fd"
    if not os.path.isdir(fd_dir):
        return None
    count = 0
    for name in os.listdir(fd_dir):
        try:
            target = os.readlink(os.path.join(fd_dir, name))
        except OSError:
            continue
        if target.startswith("socket:"):
            count += 1
    return count


def _process_snapshot() -> dict[str, Any]:
    """断开瞬间的进程资源。四项各自失败互不影响。"""
    try:
        import psutil

        proc = psutil.Process()
    except Exception:
        proc = None
    if proc is None:
        return {
            "rss_mb": "unavailable",
            "threads": "unavailable",
            "handles": "unavailable",
            "sockets": "unavailable",
        }
    return {
        "rss_mb": _snapshot_value(lambda: _snapshot_rss_mb(proc)),
        "threads": _snapshot_value(proc.num_threads),
        "handles": _snapshot_value(lambda: _snapshot_handles(proc)),
        "sockets": _snapshot_value(lambda: _snapshot_sockets(proc)),
    }


async def _join_connection_tasks(tasks: list[asyncio.Task]) -> None:
    if not tasks:
        return
    await asyncio.gather(*tasks, return_exceptions=True)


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

    # 停摆感知 keepalive：LoopMonitor 记账的停摆窗口内放宽 ping_timeout，
    # 防止"事件循环停顿 → ping/pong 处理延迟 → 服务端 keepalive 1011 主动断连"
    # （websockets legacy/asyncio keepalive 每轮动态读取 self.ping_timeout）。
    # 注意：pong 等待的超时在发起时刻捕获，之后复位 ping_timeout 不缩短已进入
    # 等待的那一次；因此放宽值必须有界（base + 窗口 + 宽限，默认 480s），
    # 保证宽限窗口内对端死亡时的死链检测最坏延迟为分钟级而非小时级。
    _KEEPALIVE_GUARD_INTERVAL_S = 5.0
    _KEEPALIVE_STALL_WINDOW_S = 60.0
    _KEEPALIVE_GRACE_S = 120.0

    def __init__(
            self,
            host: str = "127.0.0.1",
            port: int = 18000,
            *,
            ping_interval: float | None = 30.0,
            ping_timeout: float | None = 300.0,
    ) -> None:
        # MCP Apps: patch MCPTool.invoke before any request can create MCP
        # tools (openjiuwen binds invoke per instance at construction).
        from jiuwenswarm.server.runtime.mcp.apps import apply_mcp_apps_patch
        apply_mcp_apps_patch()
        self._host = host
        self._port = port
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._server: Any = None
        # 事件循环饥饿观测（非保活）：测量 sleep(1) 唤醒延迟，便于对齐 pong 超时。
        self._loop_lag_task: asyncio.Task[None] | None = None
        # 停摆感知 keepalive 守卫：跟踪存活协议对象，停摆窗口内放宽 ping_timeout
        self._live_protocols: set[Any] = set()
        self._keepalive_guard_task: asyncio.Task[None] | None = None
        self._keepalive_degraded_until = 0.0
        self._keepalive_relaxed = False
        self._ltm_warmup_task: asyncio.Task[None] | None = None
        # send_push的推送订阅者统一由PushRegistry持有，本类不持有当前连接；
        # WS侧以每连接唯一id：``make_ws_push_subscriber_id(ws)``注册。
        # key是``_ws_capabilities_key``返回的str(id(ws))，与RequestContext.connection_id
        self._acp_client_capabilities_by_ws: dict[str, dict[str, Any]] = {}
        # AgentManager 实例（企业多租户入口见 TenantAgentPool，按企业版使用）
        # 企业版无 manager-server 部署时（agent-runtime 可插拔静态模式），chat/heartbeat
        # 信封不带租户身份、进不了租户池，会落到本裸 manager——须解析默认租户
        # workspace，否则创建 SkillManager 时抛 SkillWorkspaceUnavailable。
        # 目录与租户池的 workspace_default 一致，状态共享。
        if is_enterprise():
            from jiuwenswarm.common.utils import get_multi_tenant_user_workspace_dir

            self._agent_manager = AgentManager(
                user_workspace_dir=str(get_multi_tenant_user_workspace_dir()),
                workspace_key="default",
            )
        else:
            self._agent_manager = AgentManager()
        # skills.* 等无状态 RPC：AgentManager 未缓存 agent 时复用的轻量 JiuWenSwarm，
        # 避免每次 cache miss 都 new 导致 SkillNet 异步安装等实例态断裂。
        self._stateless_fallback_agents: dict[str, Any] = {}
        # session_id → all live stream tasks. This is host lifecycle tracking
        # for interrupt/connection cleanup only; it never decides interaction
        # output ownership.
        self._session_stream_tasks: dict[str, dict[asyncio.Task, asyncio.Event]] = {}
        # Scheduler service instance (for scheduled auto_harness tasks)
        self._scheduler_service: Optional[AutoHarnessService] = None
        self._scheduler_agent: Any = None
        # Model cache for scheduled task execution (same approach as interface_deep)
        self._model_cache: dict[str, Any] = {}
        self._default_model: Optional[Any] = None
        # 本地 jiuwenbox 子进程管理器 (lazy 启动, 在 /sandbox enable 时 ensure_running)
        self._jiuwenbox_runner = JiuwenBoxRunner.instance()
        # AgentServer 内唯一持有的进程内 PersonalContext Host；Context Rail 使用同一固定目录。
        self._personal_context_host = PersonalContextHostAPI(
            home=get_user_workspace_dir() / ".personal_context",
        )
        self._personal_context_start_task: asyncio.Task[None] | None = None
        # Proactive recommendation engine (set by app_agentserver for debug trigger)
        self._proactive_engine: Any = None
        self._runtime_push_handler = None
        self._previous_runtime_push_handler = None
        # RSI 服务域分发句柄（懒加载，见 _get_rsi_handlers）
        self._rsi_handlers = None
        # Optional production Provider injection point.  The concrete class is
        # supplied by the composition root once it is available.
        self._rsi_harness_provider: Any = None
        get_acp_output_manager().set_send_push_callback(
            lambda msg: asyncio.create_task(self.send_push(msg))
        )
        get_push_registry().set_reverse_rpc_owner_lost_callback(
            lambda: get_acp_output_manager().fail_pending_requests(
                RuntimeError("Gateway reverse RPC connection lost")
            )
        )

    def set_proactive_engine(self, engine: Any) -> None:
        """Store the proactive engine instance for debug trigger interface."""
        self._proactive_engine = engine

    def set_rsi_harness_provider(self, provider: Any) -> None:
        """Install the production ``HarnessProvider`` at the RSI seam."""
        self._rsi_harness_provider = provider
        handlers = self._rsi_handlers
        if handlers is not None:
            handlers.context.register_harness_provider(provider)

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
        if model_name:
            # 缓存是启动时的一次性快照，登录后新拿到的模型不在里面；静默回退到默认模型会让
            # 用户"选了 A 却跑了 B"。所以未命中时重建一次再查，仍然没有才回退。
            self._build_model_cache()
            if model_name in self._model_cache:
                return self._model_cache[model_name]
            logger.warning(
                "[_resolve_model] 模型 %r 不在可用列表里，回退到默认模型；可用模型: %s",
                model_name,
                sorted(self._model_cache),
            )
        return self._default_model

    @staticmethod
    def _ws_capabilities_key(ws: Any) -> str:
        """连接标识。
        返回``str(id(ws))``而非``id(ws)``，与``RequestContext.connection_id``
        对齐 —— 业务层用``ctx.connection_id``写入、传输层用``ws``读取.
        """
        return str(id(ws))

    def _set_acp_client_capabilities(
        self, connection_id: str, capabilities: dict[str, Any] | None
    ) -> None:
        if isinstance(capabilities, dict):
            self._acp_client_capabilities_by_ws[connection_id] = dict(capabilities)
        else:
            self._acp_client_capabilities_by_ws.pop(connection_id, None)

    def _get_acp_client_capabilities(self, connection_id: str) -> dict[str, Any]:
        caps = self._acp_client_capabilities_by_ws.get(connection_id)
        return dict(caps) if isinstance(caps, dict) else {}

    def _set_ws_acp_client_capabilities(self, ws: Any, capabilities: dict[str, Any] | None) -> None:
        self._set_acp_client_capabilities(self._ws_capabilities_key(ws), capabilities)

    def _get_ws_acp_client_capabilities(self, ws: Any) -> dict[str, Any]:
        return self._get_acp_client_capabilities(self._ws_capabilities_key(ws))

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

    @classmethod
    def current_instance(cls) -> AgentWebSocketServer | None:
        """Return the live singleton without creating a new AgentServer."""
        return cls._instance

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    # ---------- 生命周期 ----------

    async def start(self, *, listen: bool = True) -> None:
        """启动 WebSocket 服务端，开始监听连接。优先使用 legacy.server.serve 以与 Gateway 的 legacy client 握手兼容.

        注: persistent checkpointer 的初始化历史在 ``legacy_serve`` 之前同步 await,
        首次约耗时 ~14s (sqlite 文件 + openjiuwen 工厂反射), 期间 WS 端口未 listen,
        是 Gateway connect 重试 (头两次必失败, 白等 ~6s) 的元凶。现改为 ``legacy_serve``
        之后后台预热 (fire-and-forget), 让端口尽快开放; 首条 chat 请求若赶在预热完成前
        到达, 走 ``_ensure_persistent_checkpointer_response`` 兜底等待, 不影响握手.
        """
        await self._trigger_before_ws_server_start_hook()
        if self._server is not None:
            logger.warning("[AgentWebSocketServer] 服务端已在运行")
            return

        # Install shared Skill state before prewarm or any request creates rails.
        from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
            configure_shared_skill_authorization,
        )

        configure_shared_skill_authorization(get_config())

        # Reset harness package state to native on service startup
        reset_harness_packages_state()

        if listen:
            try:
                from websockets.legacy.server import serve as legacy_serve
                # pong 走 _FastPongServerProtocol 的同步直写路径：出站缓冲积压时读循环
                # 不再被 pong 的 drain 扣住，Gateway 连续 pong miss 断链 (OA.05000010)
                # 随之消除。legacy 协议类与顶层新版 serve 不兼容，仅注入 legacy 路径。
                serve_kwargs: dict[str, Any] = (
                    {"create_protocol": _FastPongServerProtocol}
                    if _FastPongServerProtocol is not None
                    else {}
                )
                self._server = await legacy_serve(
                    self._connection_handler,
                    self._host,
                    self._port,
                    process_request=self._process_request,
                    ping_interval=self._ping_interval,
                    ping_timeout=self._ping_timeout,
                    max_size=AGENT_WS_MAX_MESSAGE_BYTES,
                    max_queue=None,
                    **serve_kwargs,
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
            logger.info("[AgentServer] handler initialized without an unauthenticated WS listener")
        # 启动端到端预热：interface_deep import → checkpointer → 临时 DeepAgent → query。
        # 拆成两个 task：
        #   - _startup_warmup_task 承载阶段1/2（import+checkpointer），快速有界，
        #     供 ensure_interface_deep_and_checkpointer 兜底 await。
        #   - 阶段3（临时 DeepAgent+query）独立 fire-and-forget，慢速，不兜底 await，
        #     避免首请求被预热 query（mock ~2-3s / 真实 LLM 最长 120s）阻塞。
        global _startup_warmup_task

        config = get_config()
        wm = (config.get("startup") or {}).get("warmup") or {}
        if not wm.get("enabled", True):  # 默认开启；关闭时跳过预热
            _startup_warmup_task = None
        else:
            flash = config.get("flash")
            parallel_checkpoint = isinstance(flash, dict) and flash.get("enabled") is True

            async def _warmup_phase12() -> None:
                from jiuwenswarm.server.runtime.prewarm import warmup_import_and_checkpointer

                await warmup_import_and_checkpointer(parallel_checkpoint=parallel_checkpoint)

            async def _warmup_phase3() -> None:
                from jiuwenswarm.server.runtime.prewarm import warmup_deep_agent_query

                await warmup_deep_agent_query(
                    query=wm.get("query", "hello"),
                    channel_id=wm.get("channel_id", "__prewarm__"),
                    mode=wm.get("mode", "agent"),
                    timeout_s=wm.get("timeout_s", 120),
                    mock_model=wm.get("mock_model", True),  # 默认 mock，不消耗 token
                )

            _startup_warmup_task = asyncio.create_task(
                _warmup_phase12(), name="startup-warmup"
            )

            # 阶段3 在阶段1/2 完成后启动（独立 task，不阻塞 listen，不被兜底 await）。
            async def _phase3_after_phase12() -> None:
                task12 = _startup_warmup_task
                if task12 is not None:
                    await task12  # 等阶段1/2 完成再起阶段3（checkpointer 是 DeepAgent 前置）
                await _warmup_phase3()

            asyncio.create_task(_phase3_after_phase12(), name="startup-warmup-query")

        # LTM 向量库预热：chromadb PersistentClient 首建（rust 扩展加载 + 建库）
        # 曾在会话恢复期造成秒级事件循环停顿并触发网关 keepalive 断连，
        # 提前到启动期后台线程完成（失败仅告警）。
        # 独立于 startup.warmup.enabled（那是 mock LLM 端到端预热开关）：
        # 本预热是 keepalive 停摆防护的前置条件，仅受 startup.ltm_warmup.enabled
        # 控制（默认开启）。
        ltm_wm = (get_config().get("startup") or {}).get("ltm_warmup") or {}
        if not ltm_wm.get("enabled", True):
            logger.info(
                "[AgentServer] startup.ltm_warmup.enabled=false，跳过 LTM 向量库预热"
            )
        else:
            async def _warmup_ltm_store() -> None:
                from jiuwenswarm.server.runtime.prewarm import warmup_ltm_vector_store

                await warmup_ltm_vector_store()

            self._ltm_warmup_task = asyncio.create_task(
                _warmup_ltm_store(), name="startup-ltm-warmup"
            )
        self._personal_context_start_task = asyncio.create_task(
            self._start_personal_context_best_effort(),
            name="personal-context-host-start",
        )
        # WS 监听已经开放, 现在按 config.yaml::sandbox 的 runtime.enabled +
        # startup_mode 决定要不要自动把 jiuwenbox 子进程也拉起来。失败不阻塞
        # 启动 (用户依然可以在 TUI 里跑 /sandbox enable 重试)。
        await self._bootstrap_internal_jiuwenbox()
        await self._start_loop_lag_monitor()
        self._install_runtime_push_host()
        if not is_enterprise():
            try:
                from jiuwenswarm.server.im.im_hosting.service import get_hosting_service

                hosting = get_hosting_service()
                hosting.set_agent_manager(TenantAgentPool.get_instance())
                await hosting.start()
            except Exception:
                logger.exception("[AgentWebSocketServer] im hosting poll 启动失败（已忽略）")

    def _install_runtime_push_host(self) -> None:
        """Register send_push as the optional Runtime host for this lifetime."""
        if self._runtime_push_handler is not None:
            return
        self._runtime_push_handler = self.send_push
        self._previous_runtime_push_handler = install_runtime_push_handler(
            self._runtime_push_handler
        )

    def _restore_runtime_push_host(self) -> None:
        """Drop this server's push ownership without reviving a removed owner."""
        handler = self._runtime_push_handler
        if handler is None:
            return
        restore_runtime_push_handler(handler, self._previous_runtime_push_handler)
        self._runtime_push_handler = None
        self._previous_runtime_push_handler = None

    async def _start_loop_lag_monitor(self) -> None:
        """启动事件循环 lag 观测 task 与停摆探针（验收用，不主动断连/不发应用心跳）。"""
        # 事件循环停摆探针 + 主线程栈采样器：用于定位「同步处理占住事件循环
        # 数秒导致网关 ping/pong 超时、任务被一刀切取消」类问题（见
        # ``jiuwenswarm/server/event_loop_monitor.py`` 模块 docstring）。
        # 幂等挂载；失败仅告警，绝不影响服务启动。
        try:
            from jiuwenswarm.server.event_loop_monitor import (
                ensure_event_loop_monitor,
                set_stall_reporter,
            )

            await ensure_event_loop_monitor()
            # 停摆告警除本地日志外，同步转为 runtime 推送帧
            # 上报网关/诊断面板（无订阅者时 send_push 仅记 warning 并返回 0）。
            set_stall_reporter(self._report_loop_stall)
        except Exception:
            logger.exception(
                "[AgentWebSocketServer] 事件循环监控装载失败（已忽略）"
            )
        if self._loop_lag_task is not None and not self._loop_lag_task.done():
            return
        self._loop_lag_task = asyncio.create_task(
            self._loop_lag_monitor(),
            name="ws-loop-lag-monitor",
        )
        if self._keepalive_guard_task is None or self._keepalive_guard_task.done():
            self._keepalive_guard_task = asyncio.create_task(
                self._keepalive_guard_loop(),
                name="ws-keepalive-guard",
            )

    @classmethod
    def _relaxed_ping_timeout(cls, base_timeout: float | None) -> float | None:
        """放宽后的 ping_timeout 上界：base + 停摆窗口 + 宽限（有界）。

        ``base_timeout=None`` 表示部署显式禁用 ping 判死，放宽不得反向引入。
        """
        if base_timeout is None:
            return None
        return base_timeout + cls._KEEPALIVE_STALL_WINDOW_S + cls._KEEPALIVE_GRACE_S

    @classmethod
    def _resolve_keepalive_target(
        cls,
        stall_seconds: float,
        now: float,
        degraded_until: float,
        base_timeout: float | None,
    ) -> tuple[float | None, float]:
        """计算目标 ping_timeout：停摆窗口内放宽、宽限结束后复位。

        返回 ``(target_timeout, new_degraded_until)``。
        ``base_timeout=None`` 表示部署上显式禁用了 ping 判死，放宽不得反向引入。
        """
        if base_timeout is None:
            return None, degraded_until
        if stall_seconds > 0:
            degraded_until = max(degraded_until, now + cls._KEEPALIVE_GRACE_S)
        target = (
            cls._relaxed_ping_timeout(base_timeout)
            if now < degraded_until
            else base_timeout
        )
        return target, degraded_until

    async def _keepalive_guard_loop(self) -> None:
        """停摆感知 keepalive：窗口内有停摆则放宽 ping_timeout，恢复后复位。

        websockets 的 keepalive 每轮读取 ``ws.ping_timeout``，运行时改值从下一
        轮 ping 生效；已进入等待的那一次 pong 超时在发起时刻已捕获，不会被
        复位缩短。放宽值有界（base + 窗口 + 宽限），宽限窗口内对端死亡的死链
        检测最坏延迟为分钟级，不牺牲死链检测。
        """
        while True:
            await asyncio.sleep(self._KEEPALIVE_GUARD_INTERVAL_S)
            try:
                from jiuwenswarm.server.event_loop_monitor import recent_stall_seconds

                stall_s = recent_stall_seconds(self._KEEPALIVE_STALL_WINDOW_S)
            except Exception:
                logger.debug(
                    "[AgentWebSocketServer] keepalive guard probe failed", exc_info=True
                )
                continue
            now = time.monotonic()
            target, self._keepalive_degraded_until = self._resolve_keepalive_target(
                stall_s, now, self._keepalive_degraded_until, self._ping_timeout
            )
            relaxed = target != self._ping_timeout
            if relaxed and not self._keepalive_relaxed:
                logger.warning(
                    "[AgentWebSocketServer] 停摆窗口内放宽 keepalive ping_timeout"
                    " -> %.0fs（近 %.0fs 停摆 %.1fs）",
                    target,
                    self._KEEPALIVE_STALL_WINDOW_S,
                    stall_s,
                )
                self._keepalive_relaxed = True
            elif not relaxed and self._keepalive_relaxed:
                logger.info(
                    "[AgentWebSocketServer] keepalive ping_timeout 已复位为 %.0fs",
                    self._ping_timeout if self._ping_timeout is not None else 0,
                )
                self._keepalive_relaxed = False
            else:
                continue
            for ws in list(self._live_protocols):
                if getattr(ws, "ping_timeout", None) == target:
                    continue
                try:
                    ws.ping_timeout = target
                except Exception:
                    logger.debug(
                        "[AgentWebSocketServer] ping_timeout 调整失败: %s",
                        type(ws).__name__,
                    )

    def _report_loop_stall(self, gap_seconds: float, end_ts: float) -> None:
        """LoopMonitor 停摆告警 → runtime 推送帧。

        由事件循环心跳协程同步调用，因此这里**只调度发送、绝不阻塞**；
        推送失败由 ``send_push`` 内部记 warning（与本地日志互为兜底）。
        """
        del end_ts  # monotonic 时刻对上报方无意义，丢弃；上报带墙钟时间
        self._keepalive_degraded_until = max(
            self._keepalive_degraded_until,
            time.monotonic() + self._KEEPALIVE_GRACE_S,
        )
        try:
            asyncio.get_running_loop().create_task(
                self.send_push({
                    "channel_id": "",
                    "session_id": "",
                    "payload": {
                        "event_type": "runtime.loop_stall",
                        "stall_seconds": round(gap_seconds, 1),
                        "ended_at": time.strftime("%H:%M:%S"),
                    },
                })
            )
        except RuntimeError:
            # 无运行中的事件循环（极端边界，理论不可达）：退回日志
            logger.warning(
                "[AgentWebSocketServer] loop stall 上报跳过（无运行中事件循环）"
                " stall_s=%.1f",
                gap_seconds,
            )

    async def _loop_lag_monitor(self) -> None:
        """每隔约 1s 测量预期唤醒 vs 实际唤醒延迟。

        lag > 1.0s → WARNING；lag > 5.0s → ERROR。仅观测，不干预连接。
        """
        interval_s = 1.0
        while True:
            started = time.monotonic()
            await asyncio.sleep(interval_s)
            lag_s = time.monotonic() - started - interval_s
            if lag_s <= 1.0:
                continue
            lag_ms = lag_s * 1000.0
            if lag_s > 5.0:
                logger.error(
                    "[AgentWebSocketServer] event loop lag high lag_ms=%.0f",
                    lag_ms,
                )
            else:
                logger.warning(
                    "[AgentWebSocketServer] event loop lag elevated lag_ms=%.0f",
                    lag_ms,
                )

    async def _start_personal_context_best_effort(self) -> None:
        """Start optional PersonalContext without changing AgentServer readiness."""
        start_cancelled: asyncio.CancelledError | None = None
        try:
            await self._personal_context_host.start()
        except asyncio.CancelledError as exc:
            start_cancelled = exc
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] optional PersonalContext startup failed: %s",
                type(exc).__name__,
            )
            return
        if start_cancelled is not None:
            raise start_cancelled

        rail_sync_cancelled: asyncio.CancelledError | None = None
        try:
            state_reader = getattr(
                self._personal_context_host, "is_runtime_enabled", None
            )
            enabled = bool(await state_reader()) if callable(state_reader) else False
            manager_setter = getattr(
                self._agent_manager, "set_personal_context_runtime_enabled", None
            )
            if callable(manager_setter):
                await manager_setter(enabled)
        except asyncio.CancelledError as exc:
            rail_sync_cancelled = exc
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] optional PersonalContext Rail sync failed: %s",
                type(exc).__name__,
            )
        if rail_sync_cancelled is not None:
            raise rail_sync_cancelled

    async def _bootstrap_internal_jiuwenbox(self) -> None:
        """启动时按 ``config.yaml::sandbox`` 自动拉起 jiuwenbox 子进程。

        触发条件: ``config.yaml::sandbox.startup_mode`` **显式**写为 ``internal``。
        这里刻意走 :func:`get_sandbox_startup_mode_explicit` 而不是
        :func:`get_sandbox_startup_mode` —— 后者在字段缺失时默认回落到
        ``internal``, 会让没在用沙箱的用户升级版本后突然多出 jiuwenbox 进程;
        boot 阶段必须严格区分 "用户写过 internal" 和 "走默认值"。

        不再单独依赖 ``sandbox.enabled``:
        - 老逻辑要 ``enabled=True`` AND ``startup_mode=internal`` 才拉, 但
          ``enabled`` 是 ``/sandbox`` 命令的产物, 用户手改 yaml 设了 ``internal``
          的话很容易漏配 ``enabled`` → boot 时一声不吭跳过, 体验差。
        - 现在: 只要 ``startup_mode=internal`` 就拉; 成功后顺手把
          ``sandbox.enabled`` 同步成 ``True``, ``/sandbox status`` 显示与实际
          运行的 jiuwenbox 一致。
        - ``/sandbox disable`` 仍然会停 jiuwenbox 并把 ``enabled`` 置 ``False``,
          但**重启后会被本方法重新拉起** (因为 ``startup_mode`` 没改)。要让
          disable 跨重启生效, 把 ``startup_mode`` 改为 ``external`` 或从 yaml
          里删掉该字段即可。

        与 :meth:`_handle_sandbox_enable` 的其余差别:
        - 不调用 ``agent_manager.recreate_agent``: 启动阶段还没有任何会话/agent
          实例, 没东西需要重建; 后续会话首次进入时按现有 ``sandbox.url`` 直接装载。
        - 严格 best-effort: 任何失败 (policy 缺失 / 端口/spawn 失败) 一律记
          warning, 绝不让 agent-server 自身启动失败 (否则运维误配 yaml 会让整
          产品起不来, 也无从修复)。
        """
        try:
            # 插件载体路径: 沙箱由插件 launch() 创建, 本进程不得再拉本地
            # jiuwenbox, 也不回写 sandbox.url（否则会覆盖插件的地址来源）。
            launcher_type = get_sandbox_launcher_type()
            if launcher_type and launcher_type != "pre_deploy":
                logger.info(
                    "[sandbox_lifecycle] sandbox.launcher_type=%r，跳过本地 "
                    "jiuwenbox 自动拉起（载体由插件提供，不回写 sandbox.url）",
                    launcher_type,
                )
                return
            # 企业级:沙箱由 agentserver Pod 内的 jiuwenbox 容器提供
            # (K8s 启动,external),不走 internal 子进程拉起;config.yaml 为
            # 部署工具下发的只读挂载,也不做回写
            if is_enterprise():
                logger.info(
                    "[sandbox_lifecycle] enterprise: sandbox 由 jiuwenbox "
                    "sidecar 提供, skipping internal jiuwenbox auto-start"
                )
                return
            # 非 Linux/Windows 平台直接跳过 auto-start: jiuwenbox 依赖平台专属
            # 内核能力 (Linux: bwrap/Landlock/命名空间; Windows: win_setup 用户
            # 创建 + WFP + ACL), 其它平台 (macOS 等) 起不来; 即便 spawn 成功后续
            # /sandbox 命令也会被 :func:`_require_sandbox_supported` 拒掉, 留着
            # 只会浪费一次失败的子进程启动。
            if not (sys.platform.startswith("linux") or sys.platform == "win32"):
                logger.info(
                    "[sandbox_lifecycle] skipping jiuwenbox auto-start: "
                    "/sandbox is only supported on Linux/Windows (current: %r)",
                    sys.platform,
                )
                return
            # sandbox.enabled 门控: false 时整个跳过 (不拉起 box-server, 不触发
            # install/创建 jbx-sandbox 用户)。优先级高于 startup_mode — enabled=false
            # 即使用户配了 startup_mode=internal 也不拉起。默认 false: shipped 模板
            # enabled=false, 用户不显式写 sandbox.enabled: true 就不拉起 (opt-in,
            # 避免开箱即 install + 建进程)。
            if sys.platform == "win32":
                sandbox_runtime = get_sandbox_runtime()
                if not sandbox_runtime.get("enabled"):
                    logger.info(
                        "[sandbox_lifecycle] sandbox.enabled=false, "
                        "skipping jiuwenbox auto-start (不拉起 box-server, 不创建沙箱用户). "
                        "如需沙箱, 在 config.yaml 设 sandbox.enabled: true + startup_mode: internal"
                    )
                    return
            explicit_mode = get_sandbox_startup_mode_explicit()
            if explicit_mode == "dll":
                if sys.platform != "win32":
                    # 个人版非 Windows 残留 dll 配置：归一为 internal 继续拉起
                    # jiuwenbox，不能只告警后跳过，否则工具会退到无防护本地执行。
                    logger.warning(
                        "[sandbox_lifecycle] sandbox.startup_mode=dll requires "
                        "Windows x64; falling back to internal on %r", sys.platform,
                    )
                    explicit_mode = "internal"
                else:
                    from jiuwenswarm.server.runtime.runtime_guard import (
                        require_dll_sandbox_runtime,
                    )

                    require_dll_sandbox_runtime()
                    logger.info(
                        "[sandbox_lifecycle] sandbox.startup_mode=dll, skipping "
                        "jiuwenbox auto-start (Windows x64 LOCAL runtime Guard)"
                    )
                    return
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
            effective_policy_file = raw_policy or DEFAULT_SANDBOX_POLICY_FILE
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
                return

            # Windows: policy = 打包基底 (windows-policy.yaml) + workspace 副本
            # (windows-policy.runtime.yaml) 合并, 由 box-server PolicyReader.load_policy
            # 做 (机制对齐 config.yaml template+override). 副本路径经
            # JIUWENBOX_POLICY_PATH 注入 (基底由 box-server 自己解析). 副本不存在则
            # 建空骨架. Linux 不走 windows-policy.
            if sys.platform == "win32":
                try:
                    from jiuwenswarm.server.sandbox_policy_render import (
                        ensure_copy_exists,
                    )
                    runtime_policy = ensure_copy_exists()
                    if runtime_policy is not None and runtime_policy.is_file():
                        policy_path = runtime_policy
                        logger.info(
                            "[sandbox_lifecycle] using runtime policy copy: %s "
                            "(box-server merges base + copy)",
                            policy_path,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[sandbox_lifecycle] ensure runtime copy failed, "
                        "fall back to base policy: %s",
                        exc,
                    )

            from jiuwenswarm.server.handlers.sandbox import (
                allocate_internal_jiuwenbox_port,
                parse_sandbox_host_port,
            )

            host, preferred_port = parse_sandbox_host_port(url)
            port = allocate_internal_jiuwenbox_port(
                AgentServerServices(self), host, preferred_port
            )
            if port != preferred_port:
                url = f"http://{host}:{port}"
                logger.info(
                    "[AgentWebSocketServer] jiuwenbox auto-start: "
                    "preferred port %d busy, using %d",
                    preferred_port,
                    port,
                )

            # 注入动态路径 env 给 box-server 子进程 (Windows 沙箱用):
            # JIUWENBOX_BUNDLED_PYTHON / JIUWENBOX_VENV_DIR / JIUWENBOX_RUNNER_PYTHON
            # (runner 用的标准 CPython, 非 uv venv — jbx-sandbox 跑不了 uv trampoline).
            # P0-5: 不写 os.environ (主进程全局污染), 改构建 sandbox_env dict 给
            # ensure_running(extra_env=...) 传子进程. 仅 Windows 需要.
            sandbox_env: dict[str, str] = {}
            if sys.platform == "win32":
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
                            "[sandbox_lifecycle] inject JIUWENBOX_BUNDLED_PYTHON failed: %s",
                            exc,
                        )
                    try:
                        venv_dir = ensure_runtime_venv()
                        sandbox_env["JIUWENBOX_VENV_DIR"] = str(venv_dir)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[sandbox_lifecycle] inject JIUWENBOX_VENV_DIR failed: %s",
                            exc,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[sandbox_lifecycle] inject sandbox python/venv env failed: %s",
                        exc,
                    )
            for _py_key in ("CLAW_PYTHON_HOME", "JIUWENCLAW_BASE_PYTHON"):
                _py_val = (os.environ.get(_py_key) or "").strip()
                if _py_val and not sandbox_env.get(_py_key):
                    sandbox_env[_py_key] = _py_val
            _desktop_data = (os.environ.get("JIUWENBOX_DESKTOP_DATA_DIR") or "").strip()
            if _desktop_data:
                sandbox_env["JIUWENBOX_DESKTOP_DATA_DIR"] = _desktop_data
            if getattr(sys, "frozen", False):
                sandbox_env["JIUWENBOX_RUNNER_PYTHON"] = str(Path(sys.executable).resolve())
            elif not (sandbox_env.get("JIUWENBOX_RUNNER_PYTHON")
                      or os.environ.get("JIUWENBOX_RUNNER_PYTHON") or "").strip():
                logger.info(
                    "[sandbox_lifecycle] JIUWENBOX_RUNNER_PYTHON "
                    "未注入, 探测候选路径..."
                )
                import shutil as _shutil
                import glob as _glob
                _runner_py: str | None = None
                _candidates: list[str] = []
                _candidates.append(
                    str(Path(__file__).resolve().parents[2] / "tools" / "python" / "python.exe"))
                _candidates += sorted(_glob.glob(r"C:\Python3*\python.exe"))
                _lad = os.environ.get("LOCALAPPDATA", "")
                if _lad:
                    _candidates += sorted(_glob.glob(
                        str(Path(_lad) / "Programs" / "Python" / "Python3*" / "python.exe")))
                # uv 管理的标准 CPython (非 Scripts trampoline)
                _roaming = os.environ.get("APPDATA", "")
                if _roaming:
                    _candidates += sorted(_glob.glob(
                        str(Path(_roaming) / "uv" / "python" / "cpython-*" / "python.exe")))
                if sys.executable and _is_std_cpython(sys.executable):
                    _candidates.insert(0, sys.executable)
                for _cand in _candidates:
                    if _cand and Path(_cand).is_file() and _is_std_cpython(_cand):
                        _runner_py = str(Path(_cand).resolve())
                        break
                if not _runner_py:
                    _which = _shutil.which("python") or _shutil.which("python3")
                    if _which and _is_std_cpython(_which):
                        _runner_py = str(Path(_which).resolve())
                if _runner_py:
                    sandbox_env["JIUWENBOX_RUNNER_PYTHON"] = _runner_py
            logger.info(
                "[sandbox_lifecycle] injected env: "
                "JIUWENBOX_VENV_DIR=%s, JIUWENBOX_BUNDLED_PYTHON=%s, "
                "JIUWENBOX_RUNNER_PYTHON=%s",
                sandbox_env.get("JIUWENBOX_VENV_DIR") or "<未注入>",
                sandbox_env.get("JIUWENBOX_BUNDLED_PYTHON") or "<未注入>",
                sandbox_env.get("JIUWENBOX_RUNNER_PYTHON") or "<未注入>",
                )
            ok = await self._jiuwenbox_runner.ensure_running(
                host=host,
                port=port,
                startup_mode="internal",
                policy_path=policy_path,
                extra_env=sandbox_env or None,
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
            logger.exception(
                "[AgentWebSocketServer] jiuwenbox auto-start raised an "
                "unexpected error; skipping (用户可在 TUI 里 /sandbox enable 重试)"
            )

    async def _sync_sandbox_runtime(self) -> None:
        """按当前 ``sandbox.enabled`` 拉起或停掉本进程管理的 box-server。

        配置页保存后 agent 会 reload。这里只在开关和进程状态不一致时动作：
        已在跑的不重复拉起，没拉起过的关闭也不去停。
        """
        from jiuwenswarm.common.config import clear_config_cache
        from jiuwenswarm.server.sandbox_lifecycle import shutdown_jiuwenbox_sandboxes

        try:
            if is_enterprise():
                return
            clear_config_cache()
            enabled = bool(get_sandbox_runtime().get("enabled"))
            runner = self._jiuwenbox_runner
            owns = bool(getattr(runner, "owns_process", False))
            if not enabled:
                from jiuwenswarm.server.sandbox_lifecycle import (
                    is_plugin_launcher,
                    shutdown_plugin_sandboxes,
                )

                if is_plugin_launcher():
                    # 插件载体：远端沙箱一律经 launcher 释放，不依赖本地 runner。
                    released = await shutdown_plugin_sandboxes()
                    logger.info(
                        "[sandbox_lifecycle] sandbox.enabled=false, "
                        "已释放 %d 个插件载体沙箱",
                        released,
                    )
                    return
                if not owns:
                    return
                await runner.stop()
                await asyncio.to_thread(shutdown_jiuwenbox_sandboxes)
                logger.info("[sandbox_lifecycle] sandbox.enabled=false, 已停掉 box-server")
                return
            if owns:
                return
            await self._bootstrap_internal_jiuwenbox()
        except Exception:  # noqa: BLE001
            logger.exception("[sandbox_lifecycle] sync sandbox runtime failed")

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

    async def _stop_personal_context_best_effort(self) -> None:
        """Cancel PersonalContext startup and stop PersonalContext without masking main shutdown."""
        start_task = self._personal_context_start_task
        self._personal_context_start_task = None
        if start_task is not None:
            if not start_task.done():
                start_task.cancel()
            try:
                await start_task
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] optional PersonalContext startup cleanup failed: %s",
                    type(exc).__name__,
                )
        stop_cancelled: asyncio.CancelledError | None = None
        try:
            await self._personal_context_host.stop()
        except asyncio.CancelledError as exc:
            stop_cancelled = exc
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] optional PersonalContext stop failed: %s",
                type(exc).__name__,
            )
        if stop_cancelled is not None:
            raise stop_cancelled

    async def stop(self) -> None:
        """停止 WebSocket 服务端."""
        try:
            await self._stop_main_services()
        finally:
            try:
                handlers = getattr(self, "_rsi_handlers", None)
                if handlers is not None:
                    await handlers.context.worker.aclose()
                    self._rsi_handlers = None
            finally:
                await self._stop_personal_context_best_effort()

    async def _stop_main_services(self) -> None:
        """Stop shared execution and services before optional PersonalContext cleanup."""
        global _startup_warmup_task

        async def _cancel_warmup_task(task: asyncio.Task[None] | None, label: str) -> None:
            if task is None or task.done():
                return
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] %s cancel failed: %s", label, exc)

        # 先取消后台预热, 避免在 server 关闭后仍在后台跑.
        warmup = _startup_warmup_task
        _startup_warmup_task = None
        await _cancel_warmup_task(warmup, "startup warmup")
        lag_task = self._loop_lag_task
        self._loop_lag_task = None
        await _cancel_warmup_task(lag_task, "loop lag monitor")
        guard_task = self._keepalive_guard_task
        self._keepalive_guard_task = None
        await _cancel_warmup_task(guard_task, "keepalive guard")
        ltm_warmup = self._ltm_warmup_task
        self._ltm_warmup_task = None
        await _cancel_warmup_task(ltm_warmup, "ltm vector store warmup")
        self._live_protocols.clear()
        self._keepalive_relaxed = False
        self._keepalive_degraded_until = 0.0
        had_server = self._server is not None
        if had_server:
            self._server.close()
        # Global cancellation belongs to server shutdown, not to an individual
        # subscriber disconnecting while other WS/HTTP consumers are still live.
        try:
            await self._agent_manager.cancel_all_inflight_work(reason="[agent server stopping] ")
        except Exception:
            logger.exception("[AgentWebSocketServer] shutdown cancel_all_inflight_work failed")
        await self._stop_scheduler()
        try:
            from jiuwenswarm.agents.harness.team import cancel_all_team_stream_tasks_across_managers

            await cancel_all_team_stream_tasks_across_managers(reason="[agent server stopping] ")
        except Exception:
            logger.exception("[AgentWebSocketServer] shutdown team stream cancel failed")
        if had_server:
            await self._server.wait_closed()
            self._server = None
        self._session_stream_tasks.clear()

        from jiuwenswarm.server.runtime.session.kv_cache_product_hooks import (
            cancel_pending_tasks,
        )

        await cancel_pending_tasks()

        self._restore_runtime_push_host()
        if not is_enterprise():
            try:
                from jiuwenswarm.server.im.im_hosting.service import get_hosting_service

                await get_hosting_service().stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] im hosting poll stop failed: %s", exc)
        if not had_server:
            return
        try:
            await self._jiuwenbox_runner.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentWebSocketServer] jiuwenbox_runner.stop failed: %s", exc)
        logger.info("[AgentWebSocketServer] 已停止")

    # ---------- 连接处理 ----------

    def _listener_diag(self, remote: Any) -> dict[str, Any]:
        """进程和监听套接字状态。1006 之后用它区分「对端先断」和「监听已经没了」。"""
        server = self._server
        sockets = () if server is None else tuple(server.sockets or ())
        names: list[Any] = []
        for sock in sockets:
            try:
                names.append(sock.getsockname())
            except OSError:
                names.append("closed")
        return {
            "pid": os.getpid(),
            "remote": remote,
            "listener_present": server is not None,
            "listener_sockets": names,
        }

    def _log_cleanup_step(self, step: str, phase: str, remote: Any) -> None:
        """清理路径打点。只有 start、没有 done/error，说明死在这一步里面。"""
        logger.info(
            "[AgentWebSocketServer] 清理步骤: %s",
            format_ws_diagnostics(
                {"step": step, "phase": phase},
                self._listener_diag(remote),
            ),
        )

    async def _run_cleanup_step(self, step: str, remote: Any, action: Any) -> None:
        self._log_cleanup_step(step, "start", remote)
        try:
            await action()
        except Exception:
            self._log_cleanup_step(step, "error", remote)
            logger.exception("[AgentWebSocketServer] 清理步骤失败: step=%s", step)
            return
        self._log_cleanup_step(step, "done", remote)

    async def _connection_handler(self, ws: Any) -> None:
        """处理单个 Gateway WebSocket 连接，同一连接可并发处理多个请求."""
        # 和客户端连接成功后, 触发agentserver启动成功的回调事件
        await self._trigger_agent_server_started_hook()

        remote = ws.remote_address
        logger.info("[AgentWebSocketServer] 新连接: %s", remote)

        send_lock = asyncio.Lock()
        # 每连接唯一订阅 id：短连接断开只清自己，不得抹掉仍存活的长连接（旧固定
        # gateway-ws 单槽曾导致 send_push 永久失败、chat.file 到不了前台）。
        # drop_on_stall=False：与 _GatewayWSPushSink「发送失败/变慢都不注销」一致。
        push_subscriber_id = make_ws_push_subscriber_id(ws)
        # Match the HTTP push-consumer contract. Relay/Node chat subscribers
        # cannot answer ACP/A2A reverse RPCs merely because they use WebSocket.
        request_headers = getattr(ws, "request_headers", None)
        if request_headers is None:
            request_headers = getattr(getattr(ws, "request", None), "headers", None)
        get_push_registry().register(
            push_subscriber_id,
            _GatewayWSPushSink(ws, send_lock),
            drop_on_stall=False,
            reverse_rpc_capable=(
                get_header_value(request_headers, "X-Jiuwen-Push-Consumer") == "gateway"
            ),
        )
        self._live_protocols.add(ws)
        if self._keepalive_relaxed:
            target = self._relaxed_ping_timeout(self._ping_timeout)
            if target is not None:
                try:
                    ws.ping_timeout = target
                except Exception:
                    logger.debug(
                        "[AgentWebSocketServer] ping_timeout 调整失败: %s",
                        type(ws).__name__,
                    )

        # 触发身份获取（写入当前连接 context；无 provider 时身份为 null，连接继续）。
        # 其后 asyncio.create_task(_handle_message) 自动 copy_context，身份传播到各请求任务。
        identity_token = None
        identity = None
        from jiuwenswarm.common.todo_snapshot import (
            TODO_SNAPSHOT_MODE,
            resolve_todo_snapshot_mode,
        )

        todo_mode_token = TODO_SNAPSHOT_MODE.set("legacy")
        try:
            from jiuwenswarm.extensions.identity_provider import IdentityStore
            identity_token = await IdentityStore.fetch_and_store()
            identity = IdentityStore.get_identity()
            if identity is not None:
                logger.info(
                    "[AgentWebSocketServer] 身份信息已获取: user_id=%s domain_id=%s app_id=%s",
                    identity.user_id, identity.domain_id, identity.app_id,
                    extra={"user_visible": "progress"},
                )
            else:
                logger.debug("[AgentWebSocketServer] 未获取到身份信息（无 provider 或获取失败）",
                             extra={"user_visible": "progress"})
        except Exception as e:
            logger.warning("[AgentWebSocketServer] 身份获取异常: %s", e, extra={"user_visible": "progress"})

        # 发送 connection.ack 事件，通知 Gateway 服务端已就绪
        try:
            ack_frame = {
                "type": "event",
                "event": "connection.ack",
                "payload": {"status": "ready"},
            }
            await send_wire_payload(ws, ack_frame)
            logger.info("[AgentWebSocketServer] 已发送 connection.ack: %s", remote)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] 发送 connection.ack 失败: %s", e)

        tasks: set[asyncio.Task] = set()

        try:
            # Resolve once from the host identity, never from client/model params.
            TODO_SNAPSHOT_MODE.set(resolve_todo_snapshot_mode(get_config(), identity.app_id if identity else None))
            async for raw in ws:
                async def _run(raw=raw):
                    try:
                        await self._handle_message(ws, raw, send_lock)
                    except WebSocketConnectionClosed as e:
                        logger.info("[AgentWebSocketServer] 连接已关闭: %s", e)
                    except Exception:
                        logger.exception("[AgentWebSocketServer] 处理消息失败")
                    finally:
                        current_task = asyncio.current_task()
                        for session_id, entries in list(self._session_stream_tasks.items()):
                            entries.pop(current_task, None)
                            if not entries:
                                self._session_stream_tasks.pop(session_id, None)

                task = asyncio.create_task(_run())
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except WebSocketConnectionClosed as e:
            logger.info(
                "[AgentWebSocketServer] 连接关闭: %s",
                format_ws_diagnostics(
                    {
                        "active_tasks": len(tasks),
                        "session_stream_tasks": len(self._session_stream_tasks),
                        "ping_interval": self._ping_interval,
                        "ping_timeout": self._ping_timeout,
                    },
                    self._listener_diag(remote),
                    describe_ws_peer(ws),
                    describe_ws_exception(e),
                ),
            )
            # 快照必须在清理之前落盘。[MemTrend] 两分钟一拍，断连瞬间的资源否则是空的。
            logger.info(
                "[AgentWebSocketServer] 进程快照: %s",
                format_ws_diagnostics(
                    {"pid": os.getpid()},
                    _process_snapshot(),
                ),
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] 连接处理异常 (%s): %s", remote, e)
        finally:
            TODO_SNAPSHOT_MODE.reset(todo_mode_token)
            if identity_token is not None:
                try:
                    from jiuwenswarm.extensions.identity_provider import IdentityStore
                    IdentityStore.clear(identity_token)
                except Exception:
                    logger.exception("[AgentWebSocketServer] identity clear failed")
            # 只注销本连接的唯一订阅 id，保留其他仍存活 WS 的推送订阅。
            get_push_registry().unregister(push_subscriber_id)
            self._live_protocols.discard(ws)
            self._clear_ws_acp_client_capabilities(ws)
            # Let a reconnecting client take over the system MCP entries it registered.
            try:
                from jiuwenswarm.common.mcp_server_registry import get_mcp_server_registry
                get_mcp_server_registry().release_owner(self._ws_capabilities_key(ws))
            except Exception:
                logger.exception("[AgentWebSocketServer] MCP registry owner release failed")
            connection_tasks = list(tasks)
            for task in connection_tasks:
                if not task.done():
                    task.cancel()
            # Cancelling this connection's consumers closes their adapter streams;
            # the adapter finally blocks cancel and await their own producers.
            await self._run_cleanup_step(
                "join_tasks",
                remote,
                lambda: _join_connection_tasks(connection_tasks),
            )
            logger.info(
                "[AgentWebSocketServer] 连接清理完成: %s",
                format_ws_diagnostics(self._listener_diag(remote)),
            )

    async def _handle_message(self, ws: Any, raw: str | bytes, send_lock: asyncio.Lock) -> None:
        """解析一条 JSON 请求并交给汇合点处理。

        解析规则在 ``server/wire_parse.py``（两个传输共用）
        """
        result = parse_inbound(raw)
        if not result.ok:
            try:
                async with send_lock:
                    await send_wire_payload(ws, result.error_wire)
            except WebSocketConnectionClosed as send_exc:
                logger.info(
                    "[AgentWebSocketServer] WebSocket 已关闭，解析错误未发送: %s",
                    format_ws_diagnostics(
                        result.log_context or {},
                        describe_ws_peer(ws),
                        describe_ws_exception(send_exc),
                    ),
                )
            return

        request = result.request
        # PersonalContext 请求在通用流水线之前拦截：其 wire 语义（host 持有、
        # runtime 开关联动）与表驱动分发无关，直接交给独立 handler。
        if request.req_method in _PERSONAL_CONTEXT_REQ_METHODS:
            manager = getattr(self, "_agent_manager", None)
            runtime_callback = getattr(
                manager, "set_personal_context_runtime_enabled", None
            )
            await handle_personal_context_request(
                self._personal_context_host,
                ws,
                request,
                send_lock,
                runtime_enabled_changed=(
                    runtime_callback if callable(runtime_callback) else None
                ),
            )
            return
        # MCP Apps host bridge（io.modelcontextprotocol/ui）：沙箱宿主桥 RPC，
        # 无表驱动 HANDLERS 条目，与 PersonalContext 同理在通用流水线之前
        # 交给独立 handler。
        if request.req_method in (
            ReqMethod.MCP_APP_LIST_TOOLS,
            ReqMethod.MCP_APP_READ_RESOURCE,
            ReqMethod.MCP_APP_CALL_TOOL,
        ):
            await self._handle_mcp_app(ws, request, send_lock)
            return
        ctx = RequestContext(
            request=request,
            sink=WSSink(ws, send_lock),
            connection_id=str(id(ws)),
            services=AgentServerServices(self),
        )
        await dispatch_parsed_request(ctx, request, peer=ws)

        if request.req_method in get_sandbox_config_req_methods():
            logger.info(
                f"[AgentWebSocketServer] 处理 sandbox.config: request_id={request.request_id}",
                extra={"user_visible": "progress"},
            )
            await self._handle_sandbox_config(ws, request, send_lock)

    async def _handle_sandbox_config(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """处理 sandbox.* 配置 E2A 请求 (officeAce 经 WS 控制沙箱开关/启动方式/文件/网络)."""
        from jiuwenswarm.server.sandbox_config_rpc import dispatch_sandbox_config_request

        resp = dispatch_sandbox_config_request(request)
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

        # 沙箱开关变更后必须 reload_agent_config, 否则同 session 已活着的
        # ReActAgent 仍持有旧 SANDBOX sysop id (已被 teardown 从 resource_mgr
        # 移除), 后续工具调用拿到 None sysop 表现为无权限.
        # 新 session 不受影响: 它懒创建时直接读新 enabled 值造 LOCAL sysop.
        if resp.ok and request.req_method == ReqMethod.SANDBOX_ENABLED_SET:
            try:
                config_base = get_config()
                await self._agent_manager.reload_agents_config(config_base, None)
                logger.info(
                    "[AgentWebSocketServer] sandbox.enabled.set 后触发 reload_agents_config, "
                    "同 session ReActAgent 将切到新 sysop",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] sandbox.enabled.set 后 reload_agents_config 失败: %s",
                    exc,
                )

    async def _handle_mcp_app(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp_app.*`` RPCs: the MCP Apps host bridge to MCP servers."""
        from jiuwenswarm.server.runtime.mcp import apps as mcp_apps

        params = request.params or {}
        server = str(params.get("server") or "").strip()
        try:
            if request.req_method == ReqMethod.MCP_APP_LIST_TOOLS:
                payload = {"tools": await mcp_apps.list_app_tools(server)}
            elif request.req_method == ReqMethod.MCP_APP_READ_RESOURCE:
                payload = await mcp_apps.read_app_resource(server, params.get("uri"))
            else:
                payload = await mcp_apps.call_app_tool(
                    server, params.get("tool"), params.get("arguments")
                )
            ok = True
        except KeyError as exc:
            ok, payload = False, {"error": str(exc), "code": "MCP_NOT_FOUND"}
        except PermissionError as exc:
            ok, payload = False, {"error": str(exc), "code": "MCP_APP_FORBIDDEN"}
        except ValueError as exc:
            ok, payload = False, {"error": str(exc), "code": "MCP_BAD_REQUEST"}
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] %s failed: %s", request.req_method, exc)
            ok, payload = False, {"error": str(exc), "code": "MCP_INTERNAL"}
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    async def _trigger_before_ws_server_start_hook() -> None:
        """在首次启动之前触发扩展；未初始化 ExtensionRegistry 时跳过。"""
        from jiuwenswarm.extensions.registry import ExtensionRegistry
        from jiuwenswarm.common.utils import get_agent_skills_dir

        try:
            ctx = AgentWsServerStartHookContext(skills_dir=str(get_agent_skills_dir()))
            await ExtensionRegistry.get_instance().trigger(
                AgentServerHookEvents.BEFORE_WS_SERVER_START, ctx
            )
        except RuntimeError:
            logger.debug(
                "[AgentWebSocketServer] ExtensionRegistry unavailable, skip BEFORE_WS_SERVER_START"
            )

    @staticmethod
    async def _trigger_agent_server_started_hook() -> None:
        """在agentserver启动成功触发扩展；未初始化 ExtensionRegistry 时跳过。"""
        from jiuwenswarm.extensions.registry import ExtensionRegistry
        from jiuwenswarm.common.utils import get_agent_skills_dir

        try:
            registry = ExtensionRegistry.get_instance()
        except RuntimeError:
            return

        ctx = AgentWsServerStartHookContext(skills_dir=str(get_agent_skills_dir()))
        await registry.trigger(AgentServerHookEvents.AGENT_SERVER_STARTED, ctx)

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

    async def _ensure_persistent_checkpointer_response(
        self,
        request: AgentRequest,
    ) -> AgentResponse | None:
        """Return an error response when persistent checkpoint storage is unavailable."""
        try:
            await ensure_interface_deep_and_checkpointer()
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
            except OSError:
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

    @staticmethod
    def _tenant_pool() -> TenantAgentPool:
        return TenantAgentPool.get_instance()

    async def send_push(self, msg) -> int:
        """AgentServer 主动向 Gateway 推送消息。

        payload 格式与 AgentResponse.payload 一致，
        可含 event_type 等字段供 Gateway 转为 Message 派发到 Channel。

        扇出给 :class:`PushRegistry` 里的全部订阅者：Gateway WS 连接与经
        ``GET /api/v1/events/stream`` 订阅的 HTTP 客户端都在其中，推送只有这一条
        路径。有订阅者即送达，一个都没有则记 warning。

        Returns:
            成功送达的订阅者数量。``0`` 表示未投递（无订阅者 / 编码失败 /
            过滤后无人匹配 / sink 全部失败）。调用方（如 ``send_file_to_user``）
            应用此返回值判定成败，勿再把「仅打了 warning」当成发送成功。
        """
        registry = get_push_registry()
        response_kind = str(msg.get("response_kind") or "").strip()
        is_reverse_rpc = response_kind == E2A_RESPONSE_KIND_ACP_OUTPUT_REQUEST
        if (
            not registry.reverse_rpc_ready()
            if is_reverse_rpc
            else registry.subscriber_count() == 0
        ):
            # 一个去处都没有：保持原有告警与早退（连 wire 都不构造）。
            logger.warning(
                "[AgentWebSocketServer] send_push 失败: 无活跃 Gateway 连接 "
                "session_id=%s request_id=%s event_type=%s",
                msg.get("session_id", ""),
                msg.get("request_id", ""),
                (msg.get("payload") or {}).get("event_type", "")
                if isinstance(msg.get("payload"), dict)
                else "",
            )
            return 0

        try:
            wire = build_server_push_wire(msg)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push 失败: %s", e)
            return 0

        delivered = (
            await registry.push_reverse_rpc(wire)
            if is_reverse_rpc
            else await registry.push(wire)
        )

        if delivered == 0:
            # 两种情况都会落到这里：内容过大被降级成错误帧（sink 返回 False），
            # 以及订阅者按 session/channel 过滤后无人匹配。
            logger.warning(
                "[AgentWebSocketServer] send_push 无订阅者成功接收"
                "（内容过大降级为错误帧，或订阅者过滤后无人匹配）: channel_id=%s",
                msg.get("channel_id", ""),
            )
            return 0

        if response_kind:
            logger.info(
                "[AgentWebSocketServer] send_push response_kind wire sent: "
                "channel_id=%s kind=%s delivered=%d",
                msg.get("channel_id", ""),
                response_kind,
                delivered,
            )
        else:
            logger.info(
                "[AgentWebSocketServer] send_push 已发送(E2A wire): channel_id=%s delivered=%d",
                msg.get("channel_id", ""),
                delivered,
            )
        return delivered

    def get_agent(self):
        """获取 default agent 实例（向后兼容）."""
        return self._agent_manager.get_agent_nowait()

    def get_agent_manager(self) -> AgentManager:
        """获取 AgentManager 实例."""
        return self._agent_manager

    async def handle_acp_tool_response_for_test(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        """Public test helper that delegates to ACP tool-response handling."""
        # 只有 handlers.bootstrap 需要延迟导入（模块级导入会成环）；
        # RequestContext / AgentServerServices / WSSink 模块级已导入，重复导入会遮蔽外层名字。
        from jiuwenswarm.server.handlers.bootstrap import handle_acp_tool_response

        await handle_acp_tool_response(
            RequestContext(
                request=request,
                sink=WSSink(ws, send_lock),
                connection_id=str(id(ws)),
                services=AgentServerServices(self),
            )
        )

    def is_working(self) -> bool:
        """返回 Agent 是否正在工作.

        用于沙箱保活校验。

        Returns:
            bool: 是否正在工作
        """
        return self._agent_manager.is_working()

    def _build_model_cache(self) -> None:
        """Build model cache from jiuwenswarm config.yaml (reuse interface_deep logic)."""
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            _build_model_from_entry as build_model_from_entry,
        )

        config = get_config()

        # Build from models.defaults list
        for entry in get_default_models(config):
            mcc = entry.get("model_client_config") or {}
            model_name = mcc.get("model_name")
            if not model_name:
                continue
            mco = entry.get("model_config_obj") or {}
            self._model_cache[model_name] = build_model_from_entry(
                mcc,
                mco,
                modalities=entry.get("modalities"),
            )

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
            self._model_cache[model_name] = build_model_from_entry(
                mcc,
                mco,
                modalities=default_model_config.get("modalities")
                if default_model_config.get("modalities") is not None
                else react_config.get("modalities"),
            )

        # Set default model (first one)
        if self._model_cache:
            first_name = next(iter(self._model_cache))
            self._default_model = self._model_cache[first_name]
            logger.info(
                "[AgentServer] Built model cache with %d models, default=%s",
                len(self._model_cache), first_name
            )

    def _get_rsi_handlers(self):
        handlers = getattr(self, "_rsi_handlers", None)
        if handlers is not None:
            return handlers
        from jiuwenswarm.agents.harness.common.rsi.context import build_rsi_service_context
        from jiuwenswarm.agents.harness.common.rsi.provider_factory import build_rsi_adapters
        from jiuwenswarm.server.rsi import RsiAgentServerHandlers
        mode = os.environ.get("RSI_PROVIDER_MODE", "real").strip().lower()
        context = build_rsi_service_context(None, enable_harness_materialization=True,
                                            allow_missing_harness=(mode == "mock"), agent_manager=self._agent_manager)
        context.register_adapters(build_rsi_adapters(context.tasks_root, mode=mode,
                                                     harness_provider=getattr(self, "_rsi_harness_provider", None),
                                                     model_resolver=context.model_resolver))
        self._rsi_handlers = RsiAgentServerHandlers(context, send_push=self.send_push,
                                                   harness_refs_provider=self._rsi_harness_refs_provider)
        return self._rsi_handlers

    @staticmethod
    def _rsi_harness_refs_provider(params: dict[str, Any] | None = None) -> str | None:
        from jiuwenswarm.agents.harness.common.rsi.harness_activation import (
            RsiHarnessActivationStore,
            resolve_native_harness_baseline,
        )
        from jiuwenswarm.agents.harness.common.rsi.context import get_rsi_workspace_root
        if params and (params.get("package_id") or params.get("harness_id")):
            raise ValueError("This stable build selects the active RSI Harness")
        store = RsiHarnessActivationStore(get_rsi_workspace_root() / "tasks")
        active_path = store.resolve_active_runtime_path()
        if active_path:
            return active_path
        baseline = resolve_native_harness_baseline()
        return str(baseline) if baseline is not None else None

