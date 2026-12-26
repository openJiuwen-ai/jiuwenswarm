# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from typing import Protocol, TYPE_CHECKING
import logging
import sys
from typing import Any
from typing import Optional
import asyncio
import time
from weakref import WeakValueDictionary

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.team_recovery import TeamRecoveryService

from agent_gateway.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES

from jiuwenswarm.server.worker.execution_support import _AppField
from jiuwenswarm.common.sqlite_config import workspace_sqlite_journal_mode
from jiuwenswarm.common.log_context import log_request_scope
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.client_attachments import close_client_attachments
from jiuwenswarm.server.client_attachments import set_conversation_access
from jiuwenswarm.server.client_attachments import start_client_attachment_sweep
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.worker.execution_support import _SERVER_PLAN_CONTROLLER
from jiuwenswarm.server.worker.execution_support import _conversation_route
from jiuwenswarm.server.worker.execution_support import _renew_server_plan_controller
from jiuwenswarm.server.ws_send import send_wire_payload
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests
from jiuwenswarm.server.management.facade import ManagementFacade
from jiuwenswarm.server.runtime.agent_manager import AgentManager
from jiuwenswarm.runtime import AgentRuntime
from jiuwenswarm.common.config import DEFAULT_SANDBOX_POLICY_FILE
from jiuwenswarm.agents.harness.code.rails.heartbeat.runtime import HeartbeatRailRuntime
from jiuwenswarm.runtime.plan import PlanModeController
from jiuwenswarm.server.runtime.session.session_message_store import (
    SessionMessageRecord,
)
from jiuwenswarm.server.runtime.session.session_message_service import (
    SessionMessageService,
)
from jiuwenswarm.server.runtime.session.session_message_store import SessionMessageStore
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import (
    get_acp_output_manager,
)
from jiuwenswarm.common.paths import get_agent_root_dir
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.config import get_sandbox_endpoint
from jiuwenswarm.common.config import is_internal_jiuwenbox_startup_enabled
from jiuwenswarm.runtime.host_services import install_runtime_push_handler
from jiuwenswarm.agents.harness.common.auto_harness import reset_harness_packages_state
from jiuwenswarm.common.config import resolve_sandbox_api_token
from jiuwenswarm.common.config import resolve_sandbox_policy_path
from jiuwenswarm.runtime.host_services import restore_runtime_push_handler
from jiuwenswarm.common.config import sync_sandbox_api_token_environ
from jiuwenswarm.common.config import update_sandbox_endpoint
from jiuwenswarm.common.config import update_sandbox_runtime
from jiuwenswarm.server.worker.execution_services import (
    HostServices,
    ProductionHostServices,
)

logger = logging.getLogger("jiuwenswarm.server.agent_ws_server")
_PUSH_NO_GATEWAY_WARN_INTERVAL_S = 30.0


async def _reuse_server_runtime_dependencies() -> None:
    """Compatibility Runtime wrappers borrow dependencies owned by this host."""


class EventSink(Protocol):
    """Resident event delivery boundary, independent of a Front connection."""

    async def send(self, message: str | bytes) -> None:
        """Record and deliver an encoded event."""


class WorkerExecutionHost(ExecutionRequests, ManagementFacade):
    """Resident Runtime owner; Front owns all socket listening and reconnects."""

    _runtime = _AppField("runtime")
    _agent_manager = _AppField("agent_manager")
    _session_message_service = _AppField("session_message_service")
    _scheduler_service = _AppField("scheduler_service")
    _scheduler_agent = _AppField("scheduler_agent")
    _session_stream_tasks = _AppField("session_stream_tasks")
    _model_cache = _AppField("model_cache")
    _default_model = _AppField("default_model")
    _tokenizer_warmup_tasks = _AppField("tokenizer_warmup_tasks")
    _image_modality_refresh_task = _AppField("image_modality_refresh_task")

    @property
    def services(self) -> HostServices:
        """Host-owned integrations; lazy default also supports legacy fixtures."""
        value = getattr(self, "_host_services", None)
        if value is None:
            value = ProductionHostServices()
            self._host_services = value
        return value

    @property
    def _tokenizer_service_instance(self) -> Any:
        return self._ensure_app_services().tokenizer_service

    @_tokenizer_service_instance.setter
    def _tokenizer_service_instance(self, value: Any) -> None:
        self._ensure_app_services().tokenizer_service = value

    @property
    def _jiuwenbox_runner_instance(self) -> Any:
        return self._ensure_app_services().jiuwenbox_runner

    @_jiuwenbox_runner_instance.setter
    def _jiuwenbox_runner_instance(self, value: Any) -> None:
        self._ensure_app_services().jiuwenbox_runner = value

    @property
    def _tokenizer_service(self) -> Any:
        if self._ensure_app_services().tokenizer_service is None:
            from jiuwenswarm.server.runtime.tokenizer_service import TokenizerService

            self._ensure_app_services().tokenizer_service = TokenizerService()
        return self._ensure_app_services().tokenizer_service

    @_tokenizer_service.setter
    def _tokenizer_service(self, service: Any) -> None:
        self._ensure_app_services().tokenizer_service = service

    @property
    def _jiuwenbox_runner(self) -> Any:
        if self._ensure_app_services().jiuwenbox_runner is None:
            from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner

            self._ensure_app_services().jiuwenbox_runner = JiuwenBoxRunner.instance()
        return self._ensure_app_services().jiuwenbox_runner

    @_jiuwenbox_runner.setter
    def _jiuwenbox_runner(self, runner: Any) -> None:
        self._ensure_app_services().jiuwenbox_runner = runner

    @property
    def _personal_context_host(self) -> Any:
        if getattr(self, "_personal_context_host_instance", None) is None:
            from jiuwenswarm.common.paths import get_personal_context_dir
            from jiuwenswarm.server.personal_context import PersonalContextHostAPI

            self._personal_context_host_instance = PersonalContextHostAPI(
                home=get_personal_context_dir(),
                foreground_busy=self._pcs_foreground_busy,
            )
        return self._personal_context_host_instance

    def _pcs_foreground_busy(self) -> bool:
        """Do not schedule optional PCS work while a user conversation is streaming."""
        return any(
            not task.done() for tasks in self._session_stream_tasks.values() for task in tasks
        )

    @_personal_context_host.setter
    def _personal_context_host(self, host: Any) -> None:
        self._personal_context_host_instance = host

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18000,
        *,
        services: HostServices | None = None,
        plan_controller: PlanModeController | None = None,
    ) -> None:
        self._host_services = (
            services if services is not None else ProductionHostServices()
        )
        # MCP Apps: patch MCPTool.invoke before any request can create MCP
        # tools (openjiuwen binds invoke per instance at construction).
        from jiuwenswarm.server.runtime.mcp.apps import apply_mcp_apps_patch
        from jiuwenswarm.server.runtime.mcp.stdio_ownership import install_stdio_ownership_tracking

        apply_mcp_apps_patch()
        install_stdio_ownership_tracking()
        self._host = host
        self._port = port
        self._server: Any = None
        # 当前 Gateway 连接，用于 send_push 主动推送
        self._current_ws: Any = None
        self._current_send_lock: asyncio.Lock | None = None
        # A mode.get must wait for earlier mode.set requests, including runtime startup.
        self._mode_request_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # send_push 无连接告警限流：首条立即告警，之后按窗口汇总
        self._push_no_gateway_suppressed = 0
        self._push_no_gateway_warned_at: float | None = None
        self._acp_client_capabilities_by_ws: dict[int, dict[str, Any]] = {}
        # AgentServer and the process CLI share this transport-independent Runtime.
        # Keep the manager alias for legacy transport handlers.
        self._plan_controller = (
            plan_controller if plan_controller is not None else PlanModeController()
        )
        self._runtime = self._build_runtime(plan_controller=self._plan_controller)
        self._agent_manager = self._runtime.agent_manager
        from jiuwenswarm.server.runtime.session.workspace_files import SessionWorkspaceFiles

        self.session_workspace_files = SessionWorkspaceFiles(
            snapshot=lambda channel_id, session_id: self._agent_manager.get_session_workspace_paths(
                channel_id, session_id,
            ),
        )
        self._runtime_push_handler = None
        self._previous_runtime_push_handler = None
        self._runtime_services_started = False
        self._group_service = None
        self._feishu_runtime_lock = asyncio.Lock()
        self._feishu_group_fanout = None
        self._feishu_agent_manager = None
        self._dingtalk_group_poller = None
        self._feishu_group_waiters: dict[str, tuple] = {}
        self._thinking_notice_waiters: dict[str, asyncio.Future] = {}
        self._result_delivery_waiters: dict[str, asyncio.Future] = {}
        # RSI 服务域分发句柄（懒加载，见 _get_rsi_handlers）
        self._rsi_handlers = None
        # Trajectory diagnosis host (lazy, see _get_diagnosis_host)
        self._diagnosis_host: Any = None
        # Trajectory read host (lazy, see _get_trajectory_host)
        self._trajectory_host: Any = None
        # Topic recommendation host (lazy, see _recommendation_host_instance)
        self._recommendation_host: Any = None
        # Optional production Provider injection point.  The concrete class is
        # supplied by the composition root once it is available.
        self._rsi_harness_provider: Any = None
        self._heartbeat_runtime = HeartbeatRailRuntime(self)
        self._runtime.set_admission_controller(self._heartbeat_runtime.admission)
        self._runtime.set_session_delete_lifecycle(self._heartbeat_runtime)
        self._agent_manager.set_heartbeat_service(self._heartbeat_runtime)
        self._install_session_message_service()
        from jiuwenswarm.server.worker.management_adapters import LazyAdapterRegistry
    
        self._adapter_registry = LazyAdapterRegistry(self)
        self._tokenizer_service_instance = None
        self._jiuwenmate_web_instance = None
        app_services = self._ensure_app_services()
        app_services.adapter_registry = self._adapter_registry
        app_services.asset_publish = self._publish_asset
        # Tokenizer downloads are best-effort background work. Context creation
        # is local-only and falls back to string length while these tasks run.
        self._tokenizer_warmup_tasks: set[asyncio.Task] = set()
        self._owned_background_tasks: set[asyncio.Task] = set()
        self._background_stopping = False
        # skills.* 等无状态 RPC：AgentManager 未缓存 agent 时复用的轻量 JiuWenSwarm，
        # 避免每次 cache miss 都 new 导致 SkillNet 异步安装等实例态断裂。
        self._stateless_fallback_agents: dict[str, Any] = {}
        self._asset_publish_api = None
        self._asset_publish_lock = asyncio.Lock()
        self._asset_start_task = None
        # session_id → all live stream tasks. This is host lifecycle tracking
        # for interrupt/connection cleanup only; it never decides interaction
        # output ownership.
        self._session_stream_tasks: dict[str, dict[asyncio.Task, asyncio.Event]] = {}
        self._expert_stream_requests: dict[asyncio.Task, AgentRequest] = {}
        # Scheduler service instance (for scheduled auto_harness tasks)
        self._scheduler_service: Any = None
        self._scheduler_agent: Any = None
        # Model cache for scheduled task execution (same approach as interface_deep)
        self._model_cache: dict[str, Any] = {}
        self._default_model: Optional[Any] = None
        # 本地 jiuwenbox 子进程管理器 (lazy 启动, 在 /sandbox enable 时 ensure_running)
        self._jiuwenbox_runner_instance = None
        # AgentServer 内唯一持有的进程内 PersonalContext Host；Context Rail 使用同一固定目录。
        self._personal_context_host_instance = None
        self._personal_context_start_task: asyncio.Task[None] | None = None
        self._sandbox_start_task: asyncio.Task[None] | None = None
        # checkpointer 后台预热任务 (start() 里 fire-and-forget, stop() 时 cancel)
        self._checkpointer_warmup_task: Optional[asyncio.Task] = None
        # 首次 /v1/search 的索引冷启动一次, 放在启动后台而不是首条用户消息里
        self._memory_warmup_task: Optional[asyncio.Task] = None
        self._team_recovery_service: TeamRecoveryService | None = None
        self._team_session_reconcile_task: Optional[asyncio.Task] = None
        # MCP 连接缓存预热任务 (同上, 建 Runner.resource_mgr 供首轮对话命中)
        self._mcp_prewarm_task: Optional[asyncio.Task] = None
        # 图像模态探针重探任务 (模型配置变更时拉起, stop() 时 cancel)
        self._image_modality_refresh_task: Optional[asyncio.Task] = None
        # Archive service for session/project lifecycle management
        self._archive_service = None
        self._login_credential_refresh_task: Optional[asyncio.Task] = None
        # Proactive recommendation engine (set by app_agentserver for debug trigger)
        self._on_runtime_ready: Any = None
        self._on_runtime_warmup_retry: Any = None
        self._on_runtime_failed: Any = None
        self._on_runtime_capabilities: Any = None
        self._on_execution_min_ready: Any = None
        self._execution_minimum_observed = False
        self._preparation_registry: Any = None
        self._startup_preparation_tokens: set = set()
        get_acp_output_manager().set_send_push_callback(
            self._schedule_acp_push
        )
        set_conversation_access(
            lambda session_id: self._execution_runtime().pending_interactions(session_id),
            lambda: self._execution_runtime().sessions_awaiting_answers(),
            _conversation_route,
            self._answer_calls_no_client_runs,
            self.send_push,
        )

    def heartbeat_start(self, run_id: str) -> dict[str, Any] | None:
        return self._heartbeat_runtime.execution.heartbeat_start(run_id)

    def spawn_background(self, coroutine: Any, *, name: str) -> asyncio.Task:
        """Keep finite management/notification work with this resource owner."""
        if getattr(self, "_background_stopping", False):
            coroutine.close()
            raise RuntimeError("execution host is stopping")
        tasks = getattr(self, "_owned_background_tasks", None)
        if tasks is None:
            tasks = self._owned_background_tasks = set()
        task = asyncio.create_task(coroutine, name=name)
        tasks.add(task)

        def completed(value: asyncio.Task) -> None:
            tasks.discard(value)
            if value.cancelled():
                return
            error = value.exception()
            if error is not None:
                logger.warning("[Worker] background task %s failed: %s", name, type(error).__name__)

        task.add_done_callback(completed)
        return task

    def _schedule_acp_push(self, message: dict[str, Any]) -> Any:
        if getattr(self, "_background_stopping", False):
            return None
        return self.spawn_background(self.send_push(message), name="acp-output-push")

    async def _close_background_tasks(self) -> None:
        self._background_stopping = True
        tasks = [task for task in getattr(self, "_owned_background_tasks", ())
                 if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _install_session_message_service(self) -> None:
        """Create the AgentServer-owned durable mailbox for this Runtime."""

        service = SessionMessageService(
            store=SessionMessageStore(
                get_agent_root_dir() / "session_messages.sqlite3",
                journal_mode=workspace_sqlite_journal_mode(get_config()) or "WAL",
            ),
            admission=self._heartbeat_runtime.admission,
            execute=self.execute_internal_session_message,
            status_callback=self._push_session_message_status,
            on_abandoned_wait=self._release_abandoned_session_message_wait,
            requires_task_queue=self._runtime.session_message_requires_queue,
            available=self._current_ws is not None,
        )
        self._session_message_service = service
        self._runtime.set_session_message_service(service)

    async def _release_abandoned_session_message_wait(
        self, record: SessionMessageRecord
    ) -> None:
        await self._execution_runtime().release_session_message_interactions(
            record.target_session_id,
            request_id=record.execution_request_id,
        )


    def set_runtime_lifecycle_hooks(
        self,
        *,
        on_ready: Any = None,
        on_warmup_retry: Any = None,
        on_failed: Any = None,
        on_capabilities: Any = None,
        on_execution_min_ready: Any = None,
    ) -> None:
        """Front readiness callbacks. ``on_ready`` is Agent Runtime start, not attach.
    
        Retryable warmup errors use ``on_warmup_retry`` (stay ``RUNTIME_WARMING``).
        ``on_failed`` is only for unrecoverable startup that stops retrying.
        """
        self._on_runtime_ready = on_ready
        self._on_runtime_warmup_retry = on_warmup_retry
        self._on_runtime_failed = on_failed
        self._on_runtime_capabilities = on_capabilities
        self._on_execution_min_ready = on_execution_min_ready

    def observe_execution_minimum_ready(self) -> None:
        """The first request's model, safety Rails and context are prepared.

        Runtime.start only releases legacy dispatch admission. This observation
        comes from the prepared execution entry, never from a queue ACK, and
        avoids predicting the first request's mode with a spare Agent.
        """
        if self._execution_minimum_observed:
            return
        self._execution_minimum_observed = True
        preparation = getattr(self, "_preparation_registry", None)
        if preparation is not None:
            for token in getattr(self, "_startup_preparation_tokens", set()):
                preparation.resume_background(token)
            self._startup_preparation_tokens = set()
        callback = self._on_execution_min_ready
        if callable(callback):
            callback()

    def set_rsi_harness_provider(self, provider: Any) -> None:
        """Install the production ``HarnessProvider`` at the RSI seam."""
        self._rsi_harness_provider = provider
        handlers = self._rsi_handlers
        if handlers is not None:
            handlers.context.register_harness_provider(provider)

    @staticmethod
    def _ws_capabilities_key(ws: Any) -> int:
        return id(ws)

    def _set_ws_acp_client_capabilities(
        self, ws: Any, capabilities: dict[str, Any] | None
    ) -> None:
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

    def _release_current_connection(self, ws: Any) -> bool:
        if self._current_ws is not ws:
            return False
        self._current_ws = None
        self._current_send_lock = None
        return True

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    def _schedule_tokenizer_warmup(
        self,
        config: dict[str, Any] | None,
        *,
        reason: str,
    ) -> asyncio.Task[bool]:
        """Schedule a non-blocking tokenizer warm-up task.
    
        The service-level lock deduplicates overlapping resolutions. Keeping
        each task until completion lets a reload submit its newest config
        without cancelling an in-flight worker-thread download.
        """
    
        async def _run() -> bool:
            try:
                result = await self._tokenizer_service.warm(config, reason=reason)
                logger.info(
                    "[AgentWebSocketServer] tokenizer warm-up finished: "
                    "reason=%s warmed=%d degraded=%d failed=%d",
                    reason,
                    result.get("warmed", 0),
                    result.get("degraded", 0),
                    result.get("failed", 0),
                )
                return not result.get("failed", 0)
            except (
                AttributeError,
                ImportError,
                KeyError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as exc:
                logger.warning(
                    "[AgentWebSocketServer] tokenizer warm-up failed: reason=%s error=%s",
                    reason,
                    exc,
                )
                return False
    
        task = asyncio.create_task(_run(), name=f"tokenizer-warmup:{reason}")
        self._tokenizer_warmup_tasks.add(task)
        task.add_done_callback(self._tokenizer_warmup_tasks.discard)
        return task

    @staticmethod
    async def _start_symphony_recovery() -> bool:
        """Recover Flow candidates without affecting AgentServer availability."""

        try:
            # Disabled Flow still supports Skill discovery through the toolkit;
            # it does not need the heavy recovery service at process startup.
            from jiuwenswarm.common.symphony_config import load_symphony_config

            config = await asyncio.to_thread(load_symphony_config)
            if not config.orchestration.experience_enabled:
                return True
            import importlib

            service_module = await asyncio.to_thread(importlib.import_module, "jiuwenswarm.runtime.symphony.service")
            get_swarm_symphony_service = service_module.get_swarm_symphony_service

            await get_swarm_symphony_service().start()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] Symphony Flow recovery failed: %s",
                exc,
            )
            return False

    def bind_gateway_transport(self, ws: Any, send_lock: asyncio.Lock) -> None:
        """Bind the resident event sink without activating mailbox execution."""
        self.bind_event_sink(ws, send_lock)

    def bind_event_sink(self, ws: EventSink, send_lock: asyncio.Lock) -> None:
        """Attach delivery independently of the lifetime of Runtime execution."""
        self._current_ws = ws
        self._current_send_lock = send_lock

    async def attach_gateway_connection(
        self,
        ws: Any,
        send_lock: asyncio.Lock,
    ) -> None:
        """Publish the Front-owned Gateway socket for send_push / ACP caps."""
        self.bind_gateway_transport(ws, send_lock)
        self._reset_push_no_gateway_warning()
        await self._session_message_service.set_available(True)
        try:
            from jiuwenswarm.observability.gateway_hints import trajectory_gateway_hint_bridge
    
            trajectory_gateway_hint_bridge.notify_available()
        except Exception:
            logger.debug("[AgentWebSocketServer] trajectory hint wakeup failed", exc_info=True)

    async def _bind_transport(self) -> None:
        raise ValueError("WorkerExecutionHost does not own a listen socket")

    async def start(self, *, bind_transport: bool = False) -> None:
        """Start execution resources; listening remains exclusively with Front."""
        if (
            bind_transport
            and type(self)._bind_transport is WorkerExecutionHost._bind_transport
        ):
            raise ValueError("WorkerExecutionHost does not own a listen socket")
        if self._runtime.closed:
            raise RuntimeError("WorkerExecutionHost has been closed")
        if self._runtime_services_started:
            logger.warning("[AgentWebSocketServer] Runtime 服务已在运行")
            return

        owner = self._kv_cache_application_owner
        await owner.activate_from_config()

        from jiuwenswarm.server.worker.preparation import PreparationRegistry

        self._preparation_registry = PreparationRegistry(
            on_change=getattr(self, "_on_runtime_capabilities", None),
            background_concurrency=1,
        )
        preparation = self._preparation_registry
        preparation.bind_current_loop()
        self._execution_minimum_observed = False

        from jiuwenswarm.server.runtime.session.session_archive import (
            SessionArchiveService,
        )
        self._archive_service = SessionArchiveService(self._execution_runtime())
        preparation.register("archive", self._archive_service.start_recovery)

        # Reset harness package state to native on service startup
        reset_harness_packages_state()

        if bind_transport:
            await self._bind_transport()
        else:
            self._server = None
        self._runtime_services_started = True
        start_client_attachment_sweep()
        await self._start_recommendation_host()
        self._runtime_push_handler = self.send_push
        self._previous_runtime_push_handler = install_runtime_push_handler(
            self._runtime_push_handler
        )
        logger.info("[AgentWebSocketServer] 已启动: ws://%s:%s", self._host, self._port)

        # Skill inventory and Hub catalog reads have their own lazy paths.
        # Publication recovery is required before a publish query, not before
        # ordinary execution. Keep its capability pending until actual use.
        preparation.register("assets", self._start_asset_services, warm=False)

        # The port is already listening. Remote tokenizer downloads must not
        # delay startup; ContextEngine is local-only and uses string fallback
        # if this task has not completed when the first context is created.
        async def _prepare_tokenizers() -> bool:
            config = await asyncio.to_thread(get_config)
            return await self._schedule_tokenizer_warmup(config, reason="startup")

        preparation.register("tokenizers", _prepare_tokenizers)

        async def _warm_ptc_native() -> None:
            from jiuwenswarm.common.ptc_config import is_ptc_enabled

            config = await asyncio.to_thread(get_config)
            if not is_ptc_enabled(config):
                return
            from jiuwenswarm.agents.harness.ptc.config import validate_ptc_request_gate
            from jiuwenswarm.common.ptc_native import NativePreparationError, prepare_native

            if validate_ptc_request_gate("ptc.work.normal", config) is not None:
                return
            try:
                await prepare_native()
            except NativePreparationError:
                logger.warning("[PTC] optional native component warmup failed", exc_info=True)

        # 端口已 listen, 后台预热 checkpointer, 不阻塞启动与握手.
        # _checkpointer_warmup_task 供 shutdown 时 cancel, 避免任务悬挂.
        async def _start_runtime() -> None:
            from jiuwenswarm.server.runtime.managed_memory_http import start_bundled_memory_http

            memory_start = asyncio.create_task(asyncio.to_thread(start_bundled_memory_http))
            try:
                await asyncio.shield(memory_start)
            except asyncio.CancelledError:
                await asyncio.gather(memory_start, return_exceptions=True)
                raise
            except Exception as exc:  # noqa: BLE001
                from jiuwenswarm.agents.harness.common.memory.local_connection import LocalMemoryConnectionError

                diagnostic = str(exc) if isinstance(exc, LocalMemoryConnectionError) else type(exc).__name__
                logger.warning("[AgentWebSocketServer] built-in memory startup failed: %s", diagnostic)
            retry_delay = 1.0
            while True:
                try:
                    phase_started = time.monotonic()
                    await self._runtime.start()
                    logger.info(
                        "[Worker] preparation stage=runtime_start duration_ms=%.3f",
                        (time.monotonic() - phase_started) * 1000,
                    )
                    phase_started = time.monotonic()
                    await self._heartbeat_runtime.start()
                    logger.info(
                        "[Worker] preparation stage=heartbeat_start duration_ms=%.3f",
                        (time.monotonic() - phase_started) * 1000,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentWebSocketServer] Runtime warmup failed; "
                        "retrying in %.1fs: %s",
                        retry_delay,
                        exc,
                    )
                    retry = self._on_runtime_warmup_retry
                    if callable(retry):
                        retry(str(exc))
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(30.0, retry_delay * 2)
                    continue
                try:
                    await self._jiuwenmate_web.start()
                except Exception:
                    logger.exception("[AgentWebSocketServer] JiuwenMate Web runtime startup failed")
                try:
                    await self._ensure_persistent_group_fanout()
                except Exception:
                    # JM-08 is optional: a local JM binding must not prevent
                    # personal-mode AgentServer readiness.
                    logger.exception("[AgentWebSocketServer] JM-08 startup failed")
                ready = self._on_runtime_ready
                if callable(ready):
                    ready()
                # Optional imports, downloads and recovery may start only after
                # the required Runtime/Heartbeat initialization succeeded.
                preparation.mark_minimum_ready()
                self.spawn_background(_warm_ptc_native(), name="ptc-native-warmup")

                from jiuwenswarm.server.runtime.managed_memory_http import (
                    warm_bundled_memory_http,
                )

                async def _warm_memory_after_start() -> None:
                    # Memory startup is optional; warm the index only once the
                    # HTTP listener task has settled.
                    try:
                        await asyncio.shield(memory_start)
                    except Exception:  # noqa: BLE001 - memory startup is optional
                        # CancelledError derives from BaseException, so outer
                        # cancellation still propagates instead of being caught.
                        return
                    await warm_bundled_memory_http()

                self._memory_warmup_task = asyncio.create_task(
                    _warm_memory_after_start(), name="memory-http-warmup",
                )

                from jiuwenswarm.enterprise.team.session_cleanup import (
                    bind_startup_sweep,
                    run_startup_sweep,
                    wait_for_startup_sweep,
                )

                self._team_session_reconcile_task = asyncio.create_task(
                    run_startup_sweep(), name="team-session-reconcile",
                )
                bind_startup_sweep(self._team_session_reconcile_task)
                from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                    publish_team_recovery,
                    recover_interrupted_team,
                )
                from jiuwenswarm.server.runtime.team_recovery import TeamRecoveryService

                async def restore_team(session_id: str, record: dict[str, Any]) -> None:
                    await wait_for_startup_sweep()
                    await self._runtime.recover_team_execution(
                        session_id,
                        record["recipe"]["channel_id"],
                        f"recovery-{record['token']}",
                        lambda generation: recover_interrupted_team(session_id, record, generation=generation),
                    )

                self._team_recovery_service = TeamRecoveryService(restore_team, publish_team_recovery)
                self._team_recovery_service.start()
                return

        self._checkpointer_warmup_task = asyncio.create_task(
            _start_runtime(), name="runtime-start"
        )

        async def _warmup_mcp_connections() -> bool:
            try:
                from jiuwenswarm.common.mcp_config import prewarm_connected_mcps

                return await prewarm_connected_mcps(
                    report_status=True,
                    # Tests start with bind_transport=True; only production
                    # settles stale connecting records.
                    settle_connecting=not bind_transport,
                ) is not False
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] MCP prewarm failed "
                    "(will lazy-connect on first chat): %s",
                    exc,
                )
                return False

        # 端口已 listen, 后台预热 connected MCP 的进程级连接缓存, 不阻塞启动与握手.
        preparation.register(
            "mcp", _warmup_mcp_connections, imports=("jiuwenswarm.common.mcp_config",)
        )
        self._mcp_prewarm_task = preparation.start("mcp")
        preparation.register(
            "personal_context", self._start_personal_context_best_effort
        )
        self._personal_context_start_task = preparation.start("personal_context")
        preparation.register("symphony", self._start_symphony_recovery,
                             imports=("jiuwenswarm.common.symphony_config",))
        # 登录模型的 id_token 一小时过期：在用且快过期的，请Gateway续期后推回来

        async def _start_login_refresh() -> None:
            from jiuwenswarm.common.auth.remote_config import warm_up_in_background

            warm_up_in_background()
            self._login_credential_refresh_task = asyncio.create_task(
                self._run_login_refresh(),
                name="login-credential-refresh",
            )

        preparation.register(
            "login_refresh",
            _start_login_refresh,
            imports=(
                "jiuwenswarm.common.auth.login_credentials",
                "jiuwenswarm.common.auth.model_catalog",
                "jiuwenswarm.common.auth.remote_config",
            ),
        )
        # Prepare the configured local JiuwenBox without blocking Worker readiness.
        preparation.register("sandbox", self._bootstrap_internal_jiuwenbox)
        self._sandbox_start_task = preparation.start("sandbox")

    async def _run_login_refresh(self) -> None:
        """Keep login credentials fresh and announce login model changes until cancelled.

        ``models.list`` answers from the local catalog and refreshes it in a
        background thread, so clients must be told to list again when it changes.
        """
        from jiuwenswarm.common.auth.login_credentials import run_refresh_requests
        from jiuwenswarm.common.auth.model_catalog import register_updated_listener

        loop = asyncio.get_running_loop()

        def push_models_updated() -> None:
            if getattr(self, "_background_stopping", False):
                return
            self.spawn_background(
                self.send_push(
                    {
                        "request_id": "login-models-updated",
                        "channel_id": "web",
                        "payload": {"event_type": "models.updated"},
                    }
                ),
                name="login-models-updated-push",
            )

        unregister = register_updated_listener(
            lambda: loop.call_soon_threadsafe(push_models_updated)
        )
        try:
            await run_refresh_requests(self.send_push)
        finally:
            unregister()

    def schedule_image_modality_warmup(
        self, *, reason: str, reset_cache: bool = False
    ) -> None:
        """把图像模态探针任务放进统一槽位调度。
    
        启动预热与模型配置变更重探共用 ``_image_modality_refresh_task`` 这一个
        任务槽位：新任务启动前取消上一轮未完成的任务，避免启动预热在配置变化
        后继续跑完并写回过期结论（新配置先 reset 缓存、旧任务随后覆盖）。
        任务由 ``_stop_main_services`` 在 shutdown 时统一 cancel 回收。
    
        Args:
            reason: 传给 warm/refresh 的日志标签（"startup" / "model config change"）。
            reset_cache: True 时先清空旧结论再探（配置变更场景），False 仅补探。
        """
        from jiuwenswarm.server.runtime.image_modality_warmup import (
            refresh_image_modality_cache,
            warm_image_modality_cache,
        )
    
        previous_task = self._image_modality_refresh_task
        if previous_task is not None and not previous_task.done():
            previous_task.cancel()
        if reset_cache:
            coro = refresh_image_modality_cache(get_config(), reason=reason)
        else:
            coro = warm_image_modality_cache(
                get_config(), reason=reason, report_status=True
            )
        self._image_modality_refresh_task = asyncio.create_task(
            coro, name=f"image-modality-warmup-{reason}"
        )

    async def _start_personal_context_best_effort(self) -> bool:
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
            return False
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
            return False
        if rail_sync_cancelled is not None:
            raise rail_sync_cancelled
        return True

    async def _bootstrap_internal_jiuwenbox(self) -> bool | None:
        """Start the configured JiuwenBox service and persist its healthy endpoint."""
        try:
            if not is_internal_jiuwenbox_startup_enabled():
                return
    
            # startup_mode=internal 已经定下来; 其余字段从归一后的 endpoint
            # 取, 缺啥用默认。
            endpoint = get_sandbox_endpoint()
            url = endpoint.get("url") or "http://127.0.0.1:8321"
            sandbox_type = endpoint.get("type") or "jiuwenbox"
            raw_policy = endpoint.get("policy_file") or ""
            effective_policy_file = raw_policy or DEFAULT_SANDBOX_POLICY_FILE
            policy_path = resolve_sandbox_policy_path(effective_policy_file)
            if policy_path is None or not policy_path.is_file():
                logger.warning(
                    "[AgentWebSocketServer] sandbox auto-start skipped: "
                    "policy_file=%r 无法解析到一个存在的文件 "
                    "(resolved=%s). 请检查 config.yaml::sandbox.policy_file。",
                    effective_policy_file,
                    policy_path,
                )
                return False
    
            host, preferred_port = self._parse_sandbox_host_port(url)
            port = self._allocate_internal_jiuwenbox_port(host, preferred_port)
            if port != preferred_port:
                url = f"http://{host}:{port}"
                logger.info(
                    "[AgentWebSocketServer] jiuwenbox auto-start: "
                    "preferred port %d busy, using %d",
                    preferred_port,
                    port,
                )
    
            try:
                api_token = resolve_sandbox_api_token(startup_mode="internal")
            except ValueError as exc:
                logger.warning(
                    "[AgentWebSocketServer] sandbox token 配置无效, "
                    "跳过 jiuwenbox auto-start: %s",
                    exc,
                )
                return False
            # Sync onto the agent-server process so provider HTTP clients /
            # hybrid-shell host orchestration inherit the same Bearer token.
            sync_sandbox_api_token_environ(api_token)
    
            ok = await self._jiuwenbox_runner.ensure_running(
                host=host,
                port=port,
                startup_mode="internal",
                policy_path=policy_path,
                api_token=api_token,
            )
            if not ok:
                stderr_tail = self._jiuwenbox_runner.get_stderr_tail(10)
                logger.warning(
                    "[AgentWebSocketServer] jiuwenbox auto-start failed at "
                    "%s:%d (policy=%s); 请检查沙箱环境和 config.yaml。"
                    " stderr tail:\n%s",
                    host,
                    port,
                    policy_path,
                    stderr_tail or "(empty)",
                )
                return False
    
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
    
            # Record successful enablement for legacy configs without the flag.
            try:
                update_sandbox_runtime({"enabled": True})
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] persist sandbox.enabled=True "
                    "failed after auto-start: %s",
                    exc,
                )
    
            logger.info(
                "[AgentWebSocketServer] jiuwenbox auto-started at %s (policy=%s)",
                url,
                policy_path,
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "[AgentWebSocketServer] jiuwenbox auto-start raised an "
                "unexpected error; check the sandbox environment and config.yaml"
            )
            return False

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
            context = self._personal_context_host_instance
            if context is not None:
                await context.stop()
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
        """Close this one-shot execution owner without acquiring new resources.

        Rejected Runtime close retains its owner so an unfinished provision can
        still be finalized before shutdown is retried.
        """
        try:
            await self._stop_main_services()
        finally:
            await self._stop_personal_context_best_effort()

    async def _stop_main_services(self) -> None:
        """Stop AgentServer-owned services before optional host cleanup."""
        # Restarts used to drop in-flight turns: the websocket server's close()
        # tears down established connections too, so the gateway reported
        # "AgentServer WebSocket connection closed" mid-request. Close the
        # listener first thing here, while the services an open turn still
        # needs are alive, and drain below before those services go down.
        from jiuwenswarm.server.worker.websocket_drain import (
            close_for_drain,
            drain_server,
            wait_closed,
        )

        websocket_deadline = asyncio.get_running_loop().time() + 10.0
        draining = self._server is not None and close_for_drain(self._server)
        # Runtime startup owns the preparation registry and heartbeat services.
        # Join it before releasing those resources, including a completed task
        # whose exception still needs to be retrieved.
        warmup = self._checkpointer_warmup_task
        self._checkpointer_warmup_task = None
        if warmup is not None:
            if not warmup.done():
                warmup.cancel()
            try:
                await warmup
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] checkpointer warmup stop failed: %s", exc)
        memory_warmup = getattr(self, "_memory_warmup_task", None)
        self._memory_warmup_task = None
        if memory_warmup is not None:
            if not memory_warmup.done():
                memory_warmup.cancel()
            try:
                await memory_warmup
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] memory warm-up stop failed: %s", exc)
        if draining:
            # The listener is already closed, so nothing new arrives; wait for
            # the accepted turns before any of the services they still need is
            # torn down below (client attachments, memory portal, background
            # spawn, forks, session messages, scheduler).  Waiting later would
            # only lengthen the stop path while the in-flight turn fails on a
            # half-closed dependency.
            await drain_server(self._server, deadline=websocket_deadline)
        close_client_attachments()
        recovery = getattr(self, "_team_recovery_service", None)
        if recovery is not None:
            await recovery.close()
            self._team_recovery_service = None
        await self._stop_recommendation_host()
        from jiuwenswarm.server.runtime.memory_portal import close_memory_portal_services

        await close_memory_portal_services()
        await self._close_background_tasks()
        preparation = getattr(self, "_preparation_registry", None)
        if preparation is not None:
            await preparation.close()
            self._preparation_registry = None
        sandbox_start = getattr(self, "_sandbox_start_task", None)
        self._sandbox_start_task = None
        if sandbox_start is not None:
            sandbox_start.cancel()
            await asyncio.gather(sandbox_start, return_exceptions=True)
        diagnosis_host = getattr(self, "_diagnosis_host", None)
        if diagnosis_host is not None:
            # A restart builds a fresh host so the shutdown flag does not linger.
            self._diagnosis_host = None
            try:
                await diagnosis_host.shutdown()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] diagnosis shutdown failed: %s", exc)
        try:
            await self._close_persistent_group_fanout()
        except Exception:
            logger.exception("[AgentWebSocketServer] JM-08 shutdown failed")
        task = getattr(self, "_asset_start_task", None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._asset_start_task = None
        api = getattr(self, "_asset_publish_api", None)
        if api is not None:
            await api.close()
            self._asset_publish_api = None
        from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
            close_hub_catalog_cache,
        )
        await close_hub_catalog_cache()
        archive_service = getattr(self, "_archive_service", None)
        if archive_service is not None:
            await archive_service.close()
            self._archive_service = None
        tokenizer_tasks = tuple(self._tokenizer_warmup_tasks)
        self._tokenizer_warmup_tasks.clear()
        for task in tokenizer_tasks:
            if not task.done():
                task.cancel()
        if tokenizer_tasks:
            await asyncio.gather(*tokenizer_tasks, return_exceptions=True)
        from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import (
            forks,
        )

        # Shutdown must keep going: a failing fork teardown may not strand the services below.
        try:
            await forks.shutdown()
        except Exception:  # noqa: BLE001
            logger.warning("[AgentWebSocketServer] forks.shutdown() failed", exc_info=True)
        session_message_service = getattr(self, "_session_message_service", None)
        if session_message_service is not None:
            await session_message_service.stop()
        await self._stop_scheduler()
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
                logger.warning(
                    "[AgentWebSocketServer] checkpointer warmup cancel failed: %s", exc
                )
        jiuwenmate_web = getattr(self, "_jiuwenmate_web_instance", None)
        if jiuwenmate_web is not None:
            await jiuwenmate_web.aclose()
        await self._heartbeat_runtime.stop()
        team_reconcile = getattr(self, "_team_session_reconcile_task", None)
        self._team_session_reconcile_task = None
        if team_reconcile is not None and not team_reconcile.done():
            team_reconcile.cancel()
            try:
                await team_reconcile
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] team reconcile cancel failed: %s", exc)
        # 同理取消 MCP 连接缓存预热任务.
        mcp_prewarm = self._mcp_prewarm_task
        self._mcp_prewarm_task = None
        if mcp_prewarm is not None and not mcp_prewarm.done():
            mcp_prewarm.cancel()
            try:
                await mcp_prewarm
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] MCP prewarm cancel failed: %s", exc
                )
        credential_refresh = self._login_credential_refresh_task
        self._login_credential_refresh_task = None
        if credential_refresh is not None and not credential_refresh.done():
            credential_refresh.cancel()
            await asyncio.gather(credential_refresh, return_exceptions=True)
        # 同理取消图像模态重探任务.
        image_modality_refresh = self._image_modality_refresh_task
        self._image_modality_refresh_task = None
        if image_modality_refresh is not None and not image_modality_refresh.done():
            image_modality_refresh.cancel()
            try:
                await image_modality_refresh
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] image modality refresh cancel failed: %s",
                    exc,
                )
        had_server = self._server is not None
        runtime_only = self._runtime_services_started and not had_server
        if had_server:
            # Idempotent when close_for_drain already created the close task;
            # needed as-is for the legacy bare close(), which only marks the
            # server closed on this call.
            self._server.close()
            await wait_closed(self._server, deadline=websocket_deadline)
            self._server = None
    
        closing_runtime = self._runtime
        runtime_close_completed = False
        runtime_close_error: BaseException | None = None
        # Stop optional remote KVC activity as soon as ingress is closed.  This
        # must also happen when Runtime close is later rejected by an unfinished
        # two-phase Session operation.  suspend() performs local cancellation
        # only; it never closes the shared KVC runtime or sends root eviction.
        try:
            await self._suspend_kv_cache()
        except BaseException as exc:  # preserve cancellation until host cleanup
            runtime_close_error = exc
        try:
            await closing_runtime.close()
            runtime_close_completed = True
            policy_evolution = sys.modules.get("jiuwenswarm.server.runtime.moa_policy_evolution")
            if policy_evolution is not None:
                await policy_evolution.stop_policy_workers()
        except BaseException as exc:  # preserve cancellation until host cleanup
            if runtime_close_error is None:
                runtime_close_error = exc
            if isinstance(exc, Exception):
                logger.warning(
                    "[AgentWebSocketServer] runtime shutdown failed: %s",
                    exc,
                )
        finally:
            # Worker owners are one-shot. A rejected close retains the exact
            # Runtime so outstanding provision leases can still be finalized.
            # Never allocate a replacement Runtime while shutting down.
            if runtime_close_completed or closing_runtime.closed:
                from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

                try:
                    from jiuwenswarm.agents.harness.common.memory.system_plugin import drain_system_memory_writes

                    await drain_system_memory_writes()
                    await asyncio.to_thread(managed_memory_http.stop)
                except Exception:  # noqa: BLE001
                    logger.warning("[AgentWebSocketServer] managed memory HTTP shutdown failed")
                self._runtime_services_started = False

        try:
            from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service
    
            await get_swarm_symphony_service().close()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] Symphony runtime close failed: %s",
                exc,
            )
    
        runtime_push_handler = getattr(self, "_runtime_push_handler", None)
        if runtime_push_handler is not None:
            restore_runtime_push_handler(
                runtime_push_handler,
                getattr(self, "_previous_runtime_push_handler", None),
            )
            self._runtime_push_handler = None
    
        if not had_server and not runtime_only:
            if runtime_close_error is not None and (
                not isinstance(runtime_close_error, Exception)
                or not closing_runtime.closed
            ):
                raise runtime_close_error
            return
        try:
            if self._jiuwenbox_runner_instance is not None:
                await self._jiuwenbox_runner_instance.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] jiuwenbox_runner.stop failed: %s", exc
            )
        if runtime_close_error is not None and (
            not isinstance(runtime_close_error, Exception) or not closing_runtime.closed
        ):
            raise runtime_close_error
        self._runtime_services_started = False
        logger.info("[AgentWebSocketServer] 已停止")

    async def _suspend_kv_cache(self) -> None:
        """Detach KVC locally without sending management requests during stop."""
        owner = getattr(self, "_kv_cache_application_owner", None)
        if owner is None:
            return
        try:
            await owner.suspend()
        except Exception:
            logger.warning(
                "KVC application suspend failed; continue shutdown", exc_info=True
            )

    def session_surfaces(self, session_id: str) -> list[str]:
        """List attached surface types once, with the terminal first when present."""
        views = self._session_association_participant.associations.for_session(session_id)
        return sorted(dict.fromkeys(view.surface for view in views), key=lambda name: name != "terminal")

    def _build_runtime(
        self,
        *,
        plan_controller: Any,
        agent_manager: Any | None = None,
        reuse_dependencies: bool = False,
    ) -> AgentRuntime:
        """Build every AgentServer Runtime through one product composition root."""
        from jiuwenswarm.runtime.session_lifecycle import RuntimeParticipantRegistry
        from jiuwenswarm.runtime.team_controller import process_team_controller
        from jiuwenswarm.server.runtime.session.attach_notifications import (
            ExtensionSessionAttachParticipant,
        )
        from jiuwenswarm.server.runtime.session.end_notifications import (
            ExtensionSessionEndParticipant,
        )
        from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_owner import (
            get_kv_cache_application_owner,
        )
    
        owner = get_kv_cache_application_owner()
        self._kv_cache_application_owner = owner
        self._session_association_participant = ExtensionSessionAttachParticipant()
        registry = RuntimeParticipantRegistry(host_run_end=(ExtensionSessionEndParticipant(
            release_attachments=self._session_association_participant.release_for_end,
        ),))
        registry.register_host_foreground(self._session_association_participant)
        lease = owner.attach_runtime(registry)
        return AgentRuntime(
            agent_manager=agent_manager,
            initializer=(
                _reuse_server_runtime_dependencies if reuse_dependencies else None
            ),
            plan_controller=plan_controller,
            admission_controller=getattr(
                getattr(self, "_heartbeat_runtime", None),
                "admission",
                None,
            ),
            session_delete_lifecycle=getattr(self, "_heartbeat_runtime", None),
            participant_registry=registry,
            resource_lease=lease,
            team_execution_controller=process_team_controller(),
        )

    def _execution_runtime(self) -> AgentRuntime:
        runtime = getattr(self, "_runtime", None)
        manager = getattr(self, "_agent_manager", None)
        if runtime is None or runtime.agent_manager is not manager:
            runtime = self._build_runtime(
                agent_manager=manager,
                plan_controller=self._plan_controller,
                reuse_dependencies=True,
            )
            self._runtime = runtime
            runtime.set_session_message_service(
                getattr(self, "_session_message_service", None)
            )
        runtime.background_notification_dispatcher = self.execute_internal_background_notification
        return runtime

    async def send_push_wire(self, wire: dict[str, Any]) -> bool:
        """Send an encoded push through the currently bound sink and its lock."""
        sink, lock = self._current_ws, self._current_send_lock
        if sink is None or lock is None:
            return False
        async with lock:
            # The binding may have changed while this push waited for the lock.
            if sink is not self._current_ws or lock is not self._current_send_lock:
                return False
            sent_original = await self.services.send(sink, wire)
        if not sent_original:
            logger.warning(
                "[AgentWebSocketServer] send_push 内容过大已降级为错误帧: channel_id=%s",
                wire.get("channel", ""),
            )
        return sent_original

    async def send_push(self, msg) -> bool:
        """Push a message to the Gateway; the logs written while it is sent carry the ids of its request."""
        with log_request_scope(
            msg.get("session_id") if isinstance(msg, dict) else None,
            msg.get("request_id") if isinstance(msg, dict) else None,
        ):
            return await self._send_push(msg)

    async def _send_push(self, msg) -> bool:
        """AgentServer 主动向 Gateway 推送消息。
    
        payload 格式与 AgentResponse.payload 一致，
        可含 event_type 等字段供 Gateway 转为 Message 派发到 Channel。

        企业版 runtime 模式没有 Gateway WebSocket：同一帧还会写入
        ``events/stream`` 的 HttpPushHub，供 Gateway 的 SSE 推送环拉取。
        """
        try:
            payload = msg.get("payload") if isinstance(msg, dict) else None
            if isinstance(payload, dict) and payload.get("event_type") == "chat.error":
                # 集群在没有进行中的请求时（自主轮次）失败，走的是这条推送
                msg = {**msg, "payload": dict(payload)}
                self._annotate_model_error(msg["payload"], msg.get("session_id"))
            wire = self.services.push_payload(msg)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push 编码失败: %s", e)
            return False

        try:
            delivered = await self.send_push_wire(wire)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push WS 失败: %s", e)
            delivered = False

        try:
            from jiuwenswarm.server.gateway_push.http_hub import get_http_push_hub

            if get_http_push_hub().publish(wire) > 0:
                delivered = True
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push HTTP hub 失败: %s", e)

        if not delivered:
            self._warn_push_without_gateway()
            return False

        self._reset_push_no_gateway_warning()
        response_kind = str(msg.get("response_kind") or "").strip()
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
        return True

    def get_agent(self):
        """获取 default agent 实例（向后兼容）."""
        return self._agent_manager.get_agent_nowait()

    def get_agent_manager(self) -> AgentManager:
        """获取 AgentManager 实例."""
        return self._agent_manager

    def get_runtime(self) -> AgentRuntime:
        """Return the transport-independent Runtime owned by AgentServer."""
        return self._runtime

    def reset_model_cache(self) -> None:
        """清空模型缓存,下次 _resolve_model 触发懒重建。

        供 Zen 免费模型就绪回调使用:预热异步化后首个请求可能早于 Zen 拉取
        完成构建不含 Zen 条目的缓存(一次性、不自动重建),就绪后清空即可让
        重建带上 Zen 免费模型及占位符默认模型的 Zen 兜底。
        """
        if self._model_cache:
            self._model_cache.clear()
        self._default_model = None

    def _get_diagnosis_host(self) -> Any:
        """Lazily build the trajectory diagnosis host once."""
        if getattr(self, "_diagnosis_host", None) is None:
            from jiuwenswarm.server.diagnosis.host import DiagnosisHost

            self._diagnosis_host = DiagnosisHost(
                get_agent_manager=lambda: self._agent_manager,
                send_push=self.send_push,
            )
        return self._diagnosis_host

    async def _handle_diagnosis_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Answer one ``diagnosis.*`` request proxied by the Gateway."""
        from jiuwenswarm.common.schema.agent import AgentResponse

        try:
            resp = await self._get_diagnosis_host().handle(request)
        except Exception as exc:
            logger.exception("[AgentServer] diagnosis request failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            )

        wire = self.services.encode_response(resp, response_id=request.request_id)
        async with send_lock:
            await self.services.send(ws, wire)

    def _reset_push_no_gateway_warning(self) -> None:
        suppressed = getattr(self, "_push_no_gateway_suppressed", 0)
        if suppressed:
            logger.info(
                "[AgentWebSocketServer] Gateway 连接已恢复，此前 %d 条 send_push 失败告警已省略",
                suppressed,
            )
        self._push_no_gateway_suppressed = 0
        self._push_no_gateway_warned_at = None

    def _warn_push_without_gateway(self) -> None:
        """无活跃 Gateway 连接时限流告警，避免生产者重试刷屏。"""
        now = time.monotonic()
        warned_at = getattr(self, "_push_no_gateway_warned_at", None)
        suppressed = getattr(self, "_push_no_gateway_suppressed", 0)
        if warned_at is not None and now - warned_at < _PUSH_NO_GATEWAY_WARN_INTERVAL_S:
            self._push_no_gateway_suppressed = suppressed + 1
            return
        self._push_no_gateway_warned_at = now
        self._push_no_gateway_suppressed = 0
        if suppressed:
            logger.warning(
                "[AgentWebSocketServer] send_push 失败: 无活跃 Gateway 连接"
                "（过去 %.0fs 内另有 %d 条同类失败已省略）",
                _PUSH_NO_GATEWAY_WARN_INTERVAL_S,
                suppressed,
            )
        else:
            logger.warning(
                "[AgentWebSocketServer] send_push 失败: 无活跃 Gateway 连接"
            )

    def get_group_service(self):
        """Return the lazily initialized group management service."""
        from jiuwenswarm.server.runtime.group_service import GroupService

        service = getattr(self, "_group_service", None)
        if service is None:
            service = self._group_service = GroupService(self._execution_runtime())
        return service


    def _ensure_app_services(self) -> AppServices:
        """拿出这一份服务器共用的工具箱。还没有就现造一个。"""

        app = self.__dict__.get("_app_services")
        if app is None:
            app = AppServices()
            self.__dict__["_app_services"] = app
        if app.runtime is not None:
            controller = getattr(app.runtime, "_plan_controller", None)
            if controller is not None:
                app.plan_controller = controller
        if app.build_runtime is None:
            app.build_runtime = self._build_runtime
            app.plan_controller = _SERVER_PLAN_CONTROLLER
        return app


    @property
    def app_services(self) -> AppServices:
        """进程级工具箱。以后的 HTTP 应拿这一份，不要再新造一份。"""

        return self._ensure_app_services()


    def set_acp_client_capabilities(
        self, connection_id: str | int, capabilities: Any
    ) -> None:
        """按连接编号记下 ACP 客户端能力（ServerContext 公开入口）."""
        key = int(connection_id)
        if isinstance(capabilities, dict):
            self._acp_client_capabilities_by_ws[key] = dict(capabilities)
        else:
            self._acp_client_capabilities_by_ws.pop(key, None)


    async def _ensure_persistent_group_fanout(self):
        """Start the shared IM manager when Feishu or DingTalk has a valid Agent binding."""
        lock = getattr(self, "_feishu_runtime_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._feishu_runtime_lock = lock
        async with lock:
            fanout = getattr(self, "_feishu_group_fanout", None)
            if fanout is not None:
                return fanout

            from jiuwenswarm.server.jiuwenmate.feishu_group_fanout import (
                configured_feishu_bindings,
                create_default_persistent_group_fanout,
            )

            from jiuwenswarm.server.jiuwenmate.dingtalk_inbound import configured_dingtalk_bindings
            from jiuwenswarm.server.jiuwenmate.welink_inbound import configured_welink_bindings

            feishu_bindings = configured_feishu_bindings()
            dingtalk_bindings = configured_dingtalk_bindings()
            welink_bindings = configured_welink_bindings()
            bindings = (*feishu_bindings, *dingtalk_bindings)
            if not bindings and not welink_bindings:
                return None
            fanout, manager = create_default_persistent_group_fanout(
                send_delivery=self._send_result_delivery,
                thinking_notice_sender=self._send_thinking_notice,
                verify_membership=self._inspect_feishu_group,
            )
            poller = None
            try:
                await manager.start()
                from jiuwenswarm.server.jiuwenmate.web_adapter import WEB_NAMESPACE

                channel_bindings = (
                    ("feishu", feishu_bindings),
                    ("dingtalk", dingtalk_bindings),
                    ("welink", welink_bindings),
                )
                channels = frozenset(name for name, configured in channel_bindings if configured)
                namespaces = {item.namespace_id for item in bindings}
                namespaces.update(item.namespace_id for item in welink_bindings)
                for namespace_id in sorted(namespaces or {WEB_NAMESPACE}):
                    await manager.recover(
                        namespace_id, channels=channels, include_unrouted=False,
                    )
                dingtalk_inbound = getattr(fanout, "dingtalk_inbound", None)
                if dingtalk_inbound is not None:
                    from jiuwenswarm.server.jiuwenmate.dingtalk_group_polling import DingTalkGroupPoller
                    poller = DingTalkGroupPoller(manager, dingtalk_inbound)
                    await poller.start()
            except BaseException:
                if poller is not None:
                    await poller.aclose()
                await manager.aclose()
                raise
            self._feishu_group_fanout = fanout
            self._feishu_agent_manager = manager
            self._dingtalk_group_poller = poller
            logger.info("[AgentWebSocketServer] shared JiuwenMate IM runtime started")
            return fanout


    async def _close_persistent_group_fanout(self) -> None:
        """Close the JM-08 scheduler and JM-09 result delivery service during shutdown."""
        lock = getattr(self, "_feishu_runtime_lock", None)
        if lock is None:
            return
        async with lock:
            manager = getattr(self, "_feishu_agent_manager", None)
            poller = getattr(self, "_dingtalk_group_poller", None)
            self._feishu_agent_manager = None
            self._feishu_group_fanout = None
            self._dingtalk_group_poller = None
            try:
                if poller is not None:
                    await poller.aclose()
            finally:
                if manager is not None:
                    await manager.aclose()


    @property
    def _jiuwenmate_web(self):
        value = getattr(self, "_jiuwenmate_web_instance", None)
        if value is None:
            from jiuwenswarm.server.jiuwenmate.web_adapter import JiuwenMateWebAdapter

            value = self._jiuwenmate_web_instance = JiuwenMateWebAdapter(
                push=self.send_push,
                inspect_feishu_group=self._inspect_feishu_group,
                dingtalk_group_status=lambda ns, agent, app: (
                    self._dingtalk_group_poller.status(ns, agent, app)
                    if self._dingtalk_group_poller is not None
                    else {"status": "unavailable", "group_count": 0}
                ),
            )
        return value
