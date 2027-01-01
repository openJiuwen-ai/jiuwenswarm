# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Lifecycle owner for the shared JiuwenSwarm agent runtime.

This module deliberately has no transport concerns.  AgentServer and the
process-style CLI both own an ``AgentRuntime`` instance and use its public
operations; WebSocket framing remains in AgentServer.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import aclosing, contextmanager
from contextvars import Context
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar

from agent_gateway.common.mode_matrix import (
    base_mode_without_plan,
    deprecate_mode,
    is_code_profile_mode,
    is_single_agent_mode,
    is_team_mode,
    is_team_plan_mode,
)
from agent_gateway.common.interrupt_resume import CLIENT_TOOL_INTERRUPT_SOURCE, is_client_tool_resume
from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY
from jiuwenswarm.common.schema.chat_params import ChatParamsSnapshot, release_chat_params
from jiuwenswarm.common import eval_sessions
from jiuwenswarm.common.eval_mode import NORMAL_MODE, is_normal_mode
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.app_role import is_app_role_team, is_npc_session
from jiuwenswarm.runtime.context import chat_params_scope, current_chat_params
from jiuwenswarm.runtime.hooks import ExtensionRequestHooks, RequestHooks
from jiuwenswarm.runtime.client_tools import ClientToolAnswerMismatch, client_tool_answers
from jiuwenswarm.runtime.interaction import (
    USER_INTERACTION_EVENTS,
    asked_interaction_ids,
    interaction_ids,
    team_control_outcome,
    team_control_result,
    team_permission_delivery,
)
from jiuwenswarm.runtime.session import (
    RuntimeSessionCoordinator,
    RuntimeSessionState,
    SessionCloseTimeoutError,
    SessionPersistencePolicy,
    SessionWorkKind,
)
from jiuwenswarm.runtime.session.model import (
    TEAM_ATTACH_ONLY_PARAM,
    TEAM_EXECUTION_CONTEXT_METADATA_KEY,
    TEAM_PAUSE_FENCE_GENERATION_PARAM,
    TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM,
    CancelExecutionResult,
    ExecutionCancelCause,
    ExecutionLifecycleContext,
    NoControlTargetError,
    PermissionCardExpiredError,
    SessionExecutionSnapshot,
    SessionExecutionState,
    SessionLifecycleContext,
    TeamExecutionContext,
    TeamExecutionDetails,
    TeamWaiterKind,
)
from jiuwenswarm.runtime.session_delete import TeamDeleteResult
from jiuwenswarm.runtime.session_input import (
    ATTACHMENT_PARAM_KEYS,
    SessionInputMode,
    SessionInputTargetError,
    resolve_session_input_mode,
    validate_session_input,
)
from jiuwenswarm.runtime.session_lifecycle import (
    RuntimeParticipantRegistry,
    RuntimeResourceLease,
    SessionExecutionEvent,
    SessionExecutionFinishedEvent,
    SessionInactiveEvent,
    SessionInputIntentDisposition,
    SessionInputIntentEvent,
    SessionKind,
    SessionLifecycleTarget,
    SessionRuntimeLifecyclePort,
    SessionRunEndEvent,
    SessionRunEndReason,
)
from jiuwenswarm.runtime.session_lifecycle import (
    SessionDescriptor as LifecycleSessionDescriptor,
)
from jiuwenswarm.runtime.session_provisioner import (
    PreparedSessionProvision,
    RuntimeSessionProvisioner,
    SessionCreateInput,
    SessionCreateResult,
    SessionDeleteResult,
    SessionDescriptor,
    SessionForkInput,
    SessionForkResult,
    SessionProvisionCommitContext,
    SessionProvisionCommitTiming,
    SessionProvisionResult,
    SessionProvisionState,
    SessionSwitchInput,
    SessionSwitchResult,
)
from jiuwenswarm.server.middleware.chat import trigger_before_chat_request
from jiuwenswarm.server.runtime.agent_manager import AgentManager

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterable, Mapping

    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
    from jiuwenswarm.enterprise.tenant.tenant_strategy import TenantStrategy
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool
    from jiuwenswarm.runtime.agent_definition import (
        RuntimeAgentDefinition,
        RuntimeAgentExecution,
    )
    from jiuwenswarm.runtime.events import RuntimeEvent
    from jiuwenswarm.runtime.interaction import InteractionAnswerInput
    from jiuwenswarm.runtime.mcp_references import McpReferenceValidationResult
    from jiuwenswarm.runtime.mode_catalog import (
        ModeCatalogResult,
        RuntimeModeDescriptor,
    )
    from jiuwenswarm.runtime.model_catalog import (
        ModelCatalogResult,
        RuntimeModelDescriptor,
    )
    from jiuwenswarm.runtime.permission_catalog import (
        PermissionSnapshotInput,
        PermissionSnapshotResult,
    )
    from jiuwenswarm.runtime.plan import PlanModeController
    from jiuwenswarm.runtime.session_catalog import (
        SessionGetInput,
        SessionListInput,
        SessionListResult,
        SessionSummary,
    )
    from jiuwenswarm.runtime.session_provisioner import SessionDeleteLifecycle

logger = logging.getLogger(__name__)

_SessionProvisionResultT = TypeVar(
    "_SessionProvisionResultT",
    bound=SessionProvisionResult,
)

_PROCESS_RUNTIME_DEPENDENCY_LOCK = asyncio.Lock()
_PROCESS_RUNTIME_DEPENDENCY_USERS = 0
_PROCESS_RUNTIME_EXTENSION_LOCK = asyncio.Lock()
_PROCESS_RUNTIME_EXTENSION_USERS = 0
_PROCESS_RUNTIME_EXTENSION_MANAGER: Any = None
_PROCESS_RUNTIME_EXTENSION_REGISTRY: Any = None


class RuntimeStateError(RuntimeError):
    """Raised when an operation violates the runtime lifecycle."""


class NpcSessionReadOnlyError(RuntimeStateError):
    """Raised when the Swarm conversation page sends a message to an NPC."""

    code = "NPC_SESSION_READ_ONLY"


async def _initialize_runtime_dependencies() -> None:
    """Initialize shared runtime dependencies without starting a server."""
    from jiuwenswarm.runtime.checkpointer import (
        ensure_persistent_checkpointer,
    )

    await ensure_persistent_checkpointer()


async def _acquire_process_runtime_dependencies() -> None:
    """Acquire the process-global checkpointer/Runner exactly once."""
    global _PROCESS_RUNTIME_DEPENDENCY_USERS

    async with _PROCESS_RUNTIME_DEPENDENCY_LOCK:
        if _PROCESS_RUNTIME_DEPENDENCY_USERS == 0:
            runner_start_attempted = False
            try:
                phase_started = time.monotonic()
                await _initialize_runtime_dependencies()
                logger.info("[Worker] preparation stage=checkpointer_start duration_ms=%.3f",
                            (time.monotonic() - phase_started) * 1000)
                from openjiuwen.core.runner import Runner

                runner_start_attempted = True
                phase_started = time.monotonic()
                runner_started = await Runner.start()
                logger.info("[Worker] preparation stage=runner_start duration_ms=%.3f",
                            (time.monotonic() - phase_started) * 1000)
                if runner_started is False:
                    raise RuntimeError("Runner failed to start")
            except BaseException as start_error:
                from jiuwenswarm.runtime.checkpointer import (
                    close_persistent_checkpointer,
                )

                cleanup_errors: list[BaseException] = []
                if runner_start_attempted:
                    try:
                        runner_stopped = await Runner.stop()
                        if runner_stopped is False:
                            cleanup_errors.append(
                                RuntimeError("Runner failed to stop during rollback")
                            )
                    except BaseException as cleanup_error:
                        cleanup_errors.append(cleanup_error)
                try:
                    await close_persistent_checkpointer()
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
                for cleanup_error in cleanup_errors:
                    logger.warning(
                        "Runtime dependency rollback failed while preserving %s: %s",
                        type(start_error).__name__,
                        cleanup_error,
                        exc_info=(
                            type(cleanup_error),
                            cleanup_error,
                            cleanup_error.__traceback__,
                        ),
                    )
                raise
        _PROCESS_RUNTIME_DEPENDENCY_USERS += 1


_RUNNER_STOP_TIMEOUT_SECONDS = 5.0
_RUNNER_STOP_REAP_TIMEOUT_SECONDS = 2.0


async def _stop_runner_for_exit(stop: Any) -> Any:
    """Stop the shared Runner without waiting out a stuck MCP process.

    User-initiated connector disconnect does not use this deadline. After the
    first wait, registered stdio processes are reaped so ``wait()`` can return
    and release its thread slot.
    """
    task = asyncio.create_task(stop())
    done, _pending = await asyncio.wait({task}, timeout=_RUNNER_STOP_TIMEOUT_SECONDS)
    if task not in done:
        # The default executor may already be full of wait() calls. Reap on
        # this thread so those calls can return.
        _reap_owned_subprocesses_for_exit()
        done, _pending = await asyncio.wait({task}, timeout=_RUNNER_STOP_REAP_TIMEOUT_SECONDS)
    if task not in done:
        task.cancel()
        return False
    return task.result()


def _reap_owned_subprocesses_for_exit() -> None:
    from jiuwenswarm.common.owned_subprocess import stop_owned_subprocesses

    stop_owned_subprocesses()


async def _release_process_runtime_dependencies() -> None:
    """Release shared dependencies after the final Runtime owner closes."""
    global _PROCESS_RUNTIME_DEPENDENCY_USERS

    async with _PROCESS_RUNTIME_DEPENDENCY_LOCK:
        if _PROCESS_RUNTIME_DEPENDENCY_USERS <= 0:
            return
        _PROCESS_RUNTIME_DEPENDENCY_USERS -= 1
        if _PROCESS_RUNTIME_DEPENDENCY_USERS > 0:
            return

        cleanup_errors: list[BaseException] = []
        from openjiuwen.core.runner import Runner

        try:
            runner_stopped = await _stop_runner_for_exit(Runner.stop)
            if runner_stopped is False:
                cleanup_errors.append(RuntimeError("Runner failed to stop"))
        except BaseException as exc:
            cleanup_errors.append(exc)

        from jiuwenswarm.runtime.checkpointer import (
            close_persistent_checkpointer,
        )

        try:
            await close_persistent_checkpointer()
        except BaseException as exc:
            cleanup_errors.append(exc)
        if cleanup_errors:
            raise cleanup_errors[0]


async def _acquire_process_runtime_extensions() -> bool:
    """Acquire extensions created by Runtime, preserving external ownership."""
    global _PROCESS_RUNTIME_EXTENSION_MANAGER
    global _PROCESS_RUNTIME_EXTENSION_REGISTRY
    global _PROCESS_RUNTIME_EXTENSION_USERS

    from openjiuwen.core.runner import Runner

    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry

    async with _PROCESS_RUNTIME_EXTENSION_LOCK:
        try:
            registry = ExtensionRegistry.get_instance()
        except RuntimeError:
            registry = ExtensionRegistry.create_instance(
                callback_framework=Runner.callback_framework,
                config={},
                logger=logger,
            )
            manager: ExtensionManager | None = None
            try:
                manager = ExtensionManager(registry=registry)
                await manager.load_all_extensions(include_transport_extensions=False)
            except BaseException as load_error:
                cleanup_error: BaseException | None = None
                if manager is not None:
                    try:
                        await manager.shutdown_all_extensions()
                    except BaseException as exc:
                        cleanup_error = exc
                try:
                    current = ExtensionRegistry.get_instance()
                except RuntimeError:
                    current = None
                if current is registry:
                    ExtensionRegistry.reset_instance()
                if cleanup_error is not None:
                    logger.warning(
                        "Runtime extension rollback failed while preserving %s: %s",
                        type(load_error).__name__,
                        cleanup_error,
                        exc_info=(
                            type(cleanup_error),
                            cleanup_error,
                            cleanup_error.__traceback__,
                        ),
                    )
                raise
            _PROCESS_RUNTIME_EXTENSION_MANAGER = manager
            _PROCESS_RUNTIME_EXTENSION_REGISTRY = registry
        else:
            if registry is not _PROCESS_RUNTIME_EXTENSION_REGISTRY:
                # AgentServer/Gateway may preload the registry. Runtime borrows it
                # and must not participate in or alter that owner's lifecycle.
                return False

        _PROCESS_RUNTIME_EXTENSION_USERS += 1
        return True


async def _release_process_runtime_extensions() -> None:
    """Release Runtime-owned extensions after the final Runtime closes."""
    global _PROCESS_RUNTIME_EXTENSION_MANAGER
    global _PROCESS_RUNTIME_EXTENSION_REGISTRY
    global _PROCESS_RUNTIME_EXTENSION_USERS

    from agent_gateway.extensions.registry import ExtensionRegistry

    async with _PROCESS_RUNTIME_EXTENSION_LOCK:
        if _PROCESS_RUNTIME_EXTENSION_USERS <= 0:
            return
        _PROCESS_RUNTIME_EXTENSION_USERS -= 1
        if _PROCESS_RUNTIME_EXTENSION_USERS > 0:
            return

        manager = _PROCESS_RUNTIME_EXTENSION_MANAGER
        registry = _PROCESS_RUNTIME_EXTENSION_REGISTRY
        _PROCESS_RUNTIME_EXTENSION_MANAGER = None
        _PROCESS_RUNTIME_EXTENSION_REGISTRY = None
        try:
            if manager is not None:
                await manager.shutdown_all_extensions()
        finally:
            try:
                current = ExtensionRegistry.get_instance()
            except RuntimeError:
                current = None
            if current is registry:
                ExtensionRegistry.reset_instance()


@contextmanager
def _client_tool_answer_mismatch(request: AgentRequest) -> Iterator[None]:
    try:
        yield
    except NoControlTargetError as exc:
        if not is_client_tool_resume(request.params):
            raise
        raise ClientToolAnswerMismatch("no paused execution waits on these client tool results") from exc


def _awaits_answers(execution: SessionExecutionSnapshot) -> bool:
    return bool(execution.waiting_control_ids) and not execution.state.terminal


class SessionModeSwitchError(ValueError):
    """A requested Session mode change cannot be committed."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def is_stateless_method_request(request: AgentRequest) -> bool:
    """Return whether the RPC skips session adapter setup."""
    if request.req_method in (
        ReqMethod.SESSION_EQUIPMENT_DEFAULTS_GET,
        ReqMethod.SESSION_EQUIPMENT_DEFAULTS_SET,
        ReqMethod.ASSETS_EXPORT,
        ReqMethod.ASSETS_IMPORT,
        ReqMethod.ASSETS_STAGE_LOCAL,
    ):
        return True
    # Connector marketplace and connection RPCs skip chat-turn preparation.
    # Catalog reads are answered by the facade ConnectorSourceManager;
    # live-agent side effects fan out through the request-bound AgentManager,
    # not this fallback adapter.
    if request.req_method is not None:
        from jiuwenswarm.server.runtime.mcp.ops_dispatch import MCP_PLAZA_METHODS

        if request.req_method in MCP_PLAZA_METHODS:
            return True
    return request.req_method is not None and request.req_method.value.startswith(
        ("skills.", "skilldev.", "plugins.", "symphony.", "agent_groups.", "agent_templates.", "plugin_packages.")
    )


class AgentRuntime:
    """Own the existing ``AgentManager`` and its in-memory resources.

    The class is intentionally one-shot: after ``close`` it cannot be started
    again.  A process-style CLI creates one instance per command, while
    AgentServer owns one instance for its service lifetime.  A prepared Session
    provision is an outstanding Runtime operation: callers must commit or abort
    it before closing.  ``close`` rejects unfinished provisions before touching
    owned resources, so finalizers never run against a torn-down Runtime.
    """

    def __init__(
        self,
        *,
        agent_manager: AgentManager | None = None,
        tenant_strategy: TenantStrategy | None = None,
        initializer: Callable[[], Awaitable[None]] | None = None,
        plan_controller: PlanModeController | None = None,
        admission_controller: Any | None = None,
        session_delete_lifecycle: SessionDeleteLifecycle | None = None,
        session_coordinator: RuntimeSessionCoordinator | None = None,
        participant_registry: RuntimeParticipantRegistry | None = None,
        resource_lease: RuntimeResourceLease | None = None,
        team_execution_controller: object | None = None,
        session_runtime_lifecycle: SessionRuntimeLifecyclePort | None = None,
        hooks: RequestHooks | None = None,
    ) -> None:
        from jiuwenswarm.enterprise import resolve_tenant_strategy

        # 个人版：SingleTenantStrategy（无 Pool）；企业版：平面 Multi（Pool）。
        if tenant_strategy is not None:
            self._tenant = tenant_strategy
            if agent_manager is not None:
                self._tenant.adopt_default_manager(agent_manager)
        else:
            self._tenant = resolve_tenant_strategy(agent_manager=agent_manager)
        default_manager = self._tenant.get_default_manager()
        self._hooks = hooks if hooks is not None else ExtensionRequestHooks()
        self._initializer = initializer or _initialize_runtime_dependencies
        self._initialize_extensions = initializer is None
        self._manage_runner = initializer is None
        self._runner_started = False
        self._checkpointer_started = False
        self._shared_dependencies_acquired = False
        self._shared_extensions_acquired = False
        if plan_controller is None:
            from jiuwenswarm.runtime.plan import PlanModeController

            plan_controller = PlanModeController()
        self._plan_controller = plan_controller
        self._admission_controller = admission_controller
        self._session_message_service: Any | None = None
        self._participant_registry = (
            participant_registry or RuntimeParticipantRegistry()
        )
        self._session_provisioner = RuntimeSessionProvisioner(
            agent_manager=default_manager,
            plan_controller=self._plan_controller,
            delete_lifecycle=session_delete_lifecycle,
            participant_registry=self._participant_registry,
            team_execution_controller=team_execution_controller,
        )
        self._resource_lease = resource_lease
        self._team_execution_controller = team_execution_controller
        self._session_coordinator = session_coordinator or RuntimeSessionCoordinator()
        self._session_runtime_lifecycle = session_runtime_lifecycle
        # Covers chat admission and preparation before the Team adapter creates
        # its own in-flight marker (including first-run Team construction).
        self._pending_chat_requests: dict[str, set[str]] = {}
        self._stateless_agents: dict[str, Any] = {}
        # A one-shot command may pause for one or more interactions before it
        # exits. Keep the declared root Agent pinned to that active Session so
        # answers and cancellation cannot fall back to the configured default
        # Agent. The declaration remains request-scoped and is never turned
        # into a second persisted Agent registry.
        self._agent_execution_owners: dict[
            tuple[str, str], RuntimeAgentExecution
        ] = {}
        self._agent_execution_owner_lock = asyncio.Lock()
        self._activity_executions: dict[
            tuple[str, str],
            tuple[SessionLifecycleTarget, tuple[Any, ...]],
        ] = {}
        self._session_run_end_tasks: dict[str, tuple[int, asyncio.Task[None]]] = {}
        self._session_runtime_locks: dict[str, asyncio.Lock] = {}
        # Team pause close-outs parked by this Runtime but not published yet
        # (for example because the execution drain timed out). A later pause
        # retry may publish the close-out for the same session generation once.
        self._pending_team_pause_closeouts: dict[str, int | None] = {}
        self._team_recovery_consumers: set[asyncio.Task] = set()
        self._retiring_team_cards: dict[tuple[str, int, str], tuple[str, AgentRequest | None]] = {}
        self._team_card_notifications: set[asyncio.Task] = set()
        if team_execution_controller is not None:
            set_reporter = getattr(
                team_execution_controller,
                "set_session_inactive_reporter",
                None,
            )
            if callable(set_reporter):
                set_reporter(self.record_session_inactive_by_id)
        self._lifecycle_lock = asyncio.Lock()
        self._session_provision_prepares = 0
        self._pending_session_registrations: set[asyncio.Event] = set()
        self._pending_session_provisions: set[PreparedSessionProvision[Any]] = set()
        self._started = False
        self._closed = False
        self._closing = False
        self._session_adapter_sweeper = None
        self.set_admission_controller(admission_controller)

    @property
    def tenant_strategy(self) -> TenantStrategy:
        return self._tenant

    @property
    def tenant_pool(self) -> TenantAgentPool:
        """企业 Multi 策略上的 Pool；个人版 Single 无池时抛错.

        遗留兼容属性；新代码请用 :attr:`tenant_strategy`。
        """
        pool = getattr(self._tenant, "pool", None)
        if pool is None:
            raise RuntimeStateError(
                "tenant_pool is only available under enterprise MultiTenantStrategy"
            )
        return pool

    @property
    def _tenant_pool(self) -> TenantAgentPool:
        """兼容旧测试 / 内部对 ``_tenant_pool`` 的访问."""
        return self.tenant_pool

    @property
    def agent_manager(self) -> AgentManager:
        """默认租户 Manager（无请求 / Server 别名兼容）.

        有请求的热路径应使用 :meth:`resolve_manager` 得到的局部引用，
        不要依赖本属性做多租户切换。
        """
        try:
            return self._tenant.get_default_manager()
        except RuntimeError as exc:
            raise RuntimeStateError(str(exc)) from exc

    async def resolve_manager(
        self, request: AgentRequest | None = None
    ) -> AgentManager:
        """按请求经 TenantStrategy 取 Manager；无请求则返回默认槽.

        个人版 Single：永远同一 Manager；企业版 Multi：按 tenant_key 分槽。
        """
        return await self._tenant.resolve_manager(request)

    async def _get_request_manager(self, request: AgentRequest) -> AgentManager:
        """取本请求对应的 Manager：优先执行切片上已绑定的，否则按请求从池解析.

        深层方法用此接口，避免把 ``manager`` 层层当入参传递。
        cancel / 跨 Task 清理仍应直接 :meth:`resolve_manager`。
        """
        from jiuwenswarm.runtime.context import get_current_agent_manager

        bound = get_current_agent_manager()
        if bound is not None:
            return bound
        return await self.resolve_manager(request)

    @property
    def plan_controller(self) -> PlanModeController:
        return self._plan_controller

    def set_admission_controller(self, controller: Any | None) -> None:
        """Attach optional host-owned scheduling admission to chat execution."""
        self._admission_controller = controller
        setter = getattr(controller, "set_session_message_blocker", None)
        if callable(setter):
            setter(self._session_message_goal_busy)

    def session_message_requires_queue(self, session_id: str) -> bool:
        """Prevent cross-session steering from interrupting plans or active goals."""
        return (
            session_id in self._plan_controller.active_sessions
            or self._session_message_goal_busy(session_id)
        )

    def _voice_task_card_refusal(self, request: AgentRequest) -> list[RuntimeEvent]:
        """Refuse a new voice task while a chat turn waits on a card (#5487).

        Any new chat execution supersedes one that waits for control input, so
        the card could no longer be clicked; cards are click-only for voice.
        The refusal is a ``chat.error`` so the voice task fails instead of
        becoming unknown, which would hold the conversation's voice queue.
        """
        if request.channel_id != "video_tool" or str((request.params or {}).get("mode") or "").startswith("team."):
            return []
        snapshot = self._session_coordinator.snapshot_session(request.session_id or "default")
        if snapshot is None or not any(
            execution.state is SessionExecutionState.WAITING_FOR_CONTROL
            for execution in snapshot.executions
        ):
            return []
        from jiuwenswarm.runtime.events import RuntimeEvent

        return [RuntimeEvent(
            request_id=request.request_id,
            channel_id=request.channel_id,
            session_id=request.session_id,
            payload={
                "event_type": "chat.error",
                "error": "当前对话有待处理的确认卡片，请先在界面上点击处理，再发起全双工工具任务。",
            },
            is_complete=True,
            ok=False,
        )]

    def _require_cross_session_input_admission(self, request: AgentRequest) -> None:
        from agent_gateway.common.mode_matrix import is_plan_mode
        from jiuwenswarm.runtime.session_input import SessionInputQueueRequiredError

        if isinstance(request.params.get(SESSION_MESSAGE_INTERNAL_KEY), dict) and (
            is_plan_mode(request.params.get("mode"))
            or self.session_message_requires_queue(request.session_id)
        ):
            raise SessionInputQueueRequiredError(
                "cross-session messages must queue while a plan or goal is active"
            )

    def _session_message_goal_busy(self, session_id: str) -> bool:
        """Check Goal ownership, including rounds without an output consumer."""
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is None:
            return False
        if any(
            execution.work_kind in {
                SessionWorkKind.GOAL_STREAM, SessionWorkKind.GOAL_ATTACH,
            }
            and not execution.state.terminal
            for execution in snapshot.executions
        ):
            return True
        for manager in self._tenant.iter_managers_for_host_event():
            checker = getattr(manager, "has_active_goal", None)
            if callable(checker) and checker(snapshot.channel_id, session_id):
                return True
        return False

    async def _mark_pending_interaction(self, event: RuntimeEvent) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.event_type == "chat.ask_user_question_expired":
            source = payload.get("source")
            control_id = payload.get("request_id")
            if not event.session_id or source not in ("subagent_skill_load", "subagent_tool_permission"):
                return
            if isinstance(control_id, str) and control_id.startswith(f"{source}_"):
                self._session_coordinator.answered_interaction(event.session_id, control_id)
                await self._clear_pending_interaction(event.session_id, control_id)
            return
        if event.event_type not in USER_INTERACTION_EVENTS:
            return
        await self._mark_pending_interaction_id(
            event.session_id or "default",
            str(payload.get("request_id") or ""),
        )

    async def _mark_pending_interaction_id(
        self, session_id: str, request_id: str
    ) -> None:
        request_id = str(request_id or "").strip()
        if not request_id:
            return
        marker = getattr(self._admission_controller, "mark_interaction_pending", None)
        if callable(marker):
            await marker(session_id, request_id)

    async def _clear_pending_interaction(
        self, session_id: str, request_id: str | None = None
    ) -> None:
        clearer = getattr(
            self._admission_controller,
            "clear_interaction_pending",
            None,
        )
        if callable(clearer):
            await clearer(session_id, request_id)

    def _pending_interaction_ids(self, session_id: str) -> frozenset[str]:
        reader = getattr(self._admission_controller, "pending_interaction_ids", None)
        return reader(session_id) if callable(reader) else frozenset()

    def _answered_interaction_ids(self, request: AgentRequest) -> set[str]:
        params = request.params if isinstance(request.params, dict) else {}
        answered = {
            str(params.get("request_id") or params.get("interaction_id") or "").strip(),
            *(control_id.strip() for control_id in self._control_ids(request)),
        }
        answered.discard("")
        return answered

    async def _clear_answered_interactions(self, request: AgentRequest) -> list[str]:
        """Clear what this answer resolves, returning those that were pending."""
        session_id = request.session_id or "default"
        answered = self._answered_interaction_ids(request)
        cleared = sorted(answered & self._pending_interaction_ids(session_id))
        for request_id in answered:
            await self._clear_pending_interaction(session_id, request_id)
        return cleared

    async def _restore_answered_interactions(
        self, session_id: str, cleared: list[str]
    ) -> None:
        for request_id in cleared:
            await self._mark_pending_interaction_id(session_id, request_id)

    async def _drop_superseded_interactions(self, request: AgentRequest) -> None:
        """Release the questions of a pause this user turn superseded.

        The coordinator has already cancelled a waiting chat turn, so nobody
        can answer its questions; a pause that still waits keeps its own.
        """
        if self.session_work_kind(request) not in {
            SessionWorkKind.CHAT_STREAM,
            SessionWorkKind.CHAT_UNARY,
        }:
            return
        session_id = request.session_id or "default"
        await self._release_unawaited_interactions(session_id, self._pending_interaction_ids(session_id))

    async def _release_unawaited_interactions(self, session_id: str, request_ids: Iterable[str]) -> None:
        """Release the questions among ``request_ids`` that no live pause waits on."""
        for request_id in request_ids:
            if not self._session_coordinator.has_control_target(session_id, request_id):
                await self._clear_pending_interaction(session_id, request_id)

    async def _settle_swarmflow_reply(
        self, request: AgentRequest, response: AgentResponse
    ) -> None:
        """Retire the human turn that ``chat.swarmflow_reply`` just answered.

        The reply is delivered straight to the Team instead of through control
        delivery, so neither the Session's waiting controls nor the admission
        bookkeeping learn that the question is answered, and both keep offering
        it to a client that binds the conversation again.
        """
        if request.req_method != ReqMethod.CHAT_SWARMFLOW_REPLY or not response.ok:
            return
        payload = response.payload if isinstance(response.payload, dict) else {}
        interaction_id = str(payload.get("interaction_id") or "").strip()
        if not interaction_id:
            return
        session_id = request.session_id or "default"
        self._session_coordinator.answered_interaction(session_id, interaction_id)
        await self._clear_pending_interaction(session_id, interaction_id)

    @property
    def session_message_service(self) -> Any | None:
        """Return the optional AgentServer-owned cross-Session mailbox."""

        return self._session_message_service

    def set_session_message_service(self, service: Any | None) -> None:
        """Attach a transport-neutral Host capability used by Agent tools."""

        self._session_message_service = service

    def set_session_delete_lifecycle(
        self,
        lifecycle: SessionDeleteLifecycle | None,
    ) -> None:
        """Attach an optional non-transport Session deletion participant."""
        self._session_provisioner.set_delete_lifecycle(lifecycle)

    @property
    def started(self) -> bool:
        return self._started

    @property
    def closed(self) -> bool:
        return self._closed

    async def start(self) -> None:
        """Initialize runtime dependencies exactly once."""
        async with self._lifecycle_lock:
            if self._closed:
                raise RuntimeStateError("runtime is already closed")
            if self._closing:
                raise RuntimeStateError("runtime is closing")
            if self._started:
                return
            try:
                if self._manage_runner:
                    await _acquire_process_runtime_dependencies()
                    self._shared_dependencies_acquired = True
                    self._checkpointer_started = True
                    self._runner_started = True
                else:
                    await self._initializer()
                if self._initialize_extensions:
                    await self._ensure_extensions()
                # 默认 Manager 已在 __init__ 同步 put 进池并交给 Provisioner；
                # 有请求时 Provisioner 经 get_current_agent_manager() 覆盖。
                self._started = True
                try:
                    self._start_session_adapter_sweeper()
                except Exception:
                    logger.warning(
                        "session adapter sweeper failed to start",
                        exc_info=True,
                    )
            except BaseException as start_error:
                try:
                    await self._rollback_start()
                except BaseException as cleanup_error:
                    logger.warning(
                        "Runtime start rollback failed while preserving %s: %s",
                        type(start_error).__name__,
                        cleanup_error,
                        exc_info=(
                            type(cleanup_error),
                            cleanup_error,
                            cleanup_error.__traceback__,
                        ),
                    )
                raise

    def validate_agent_definition(
        self,
        definition: RuntimeAgentDefinition | Mapping[str, Any],
        *,
        mode: str,
    ) -> RuntimeAgentExecution:
        """Validate one custom root-Agent definition for this Runtime."""
        self._require_started()
        from jiuwenswarm.runtime.agent_definition import (
            RuntimeAgentDefinitionError,
            RuntimeAgentDefinitionErrorCode,
            prepare_agent_execution,
        )
        from jiuwenswarm.runtime.model_catalog import ModelCatalogError

        execution = prepare_agent_execution(definition, mode=mode)
        if execution.definition.model:
            try:
                self.resolve_model_capability(execution.definition.model)
            except ModelCatalogError as exc:
                raise RuntimeAgentDefinitionError(
                    "configured Agent model was not found",
                    code=RuntimeAgentDefinitionErrorCode.MODEL_NOT_FOUND,
                    field="model",
                ) from exc
        return execution

    def list_model_capabilities(
        self,
        *,
        current_selection: str = "",
    ) -> ModelCatalogResult:
        """Return executable configured models without connection secrets.

        The Adapter skips entries that it cannot construct.  Preserve each
        entry's original position while applying that same construction rule,
        so a catalog selection cannot silently resolve to the Adapter default.
        """
        self._require_started()
        from collections.abc import Mapping

        from jiuwenswarm.common.config import get_config, get_default_models
        from jiuwenswarm.common.model_config_validation import apply_global_model_stream_timeouts
        from jiuwenswarm.runtime.model_catalog import build_model_catalog
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            build_model_from_entry,
        )

        try:
            config = get_config()
            configured_entries = tuple(get_default_models(config))
        except Exception:  # noqa: BLE001 - stable secret-free SDK boundary
            from jiuwenswarm.runtime.model_catalog import ModelCatalogError

            raise ModelCatalogError(
                "model catalog is unavailable",
                code="MODEL_CATALOG_UNAVAILABLE",
                retryable=True,
            ) from None
        catalog_entries: list[Mapping[str, Any] | None] = []
        for entry in configured_entries:
            if not isinstance(entry, Mapping):
                catalog_entries.append(None)
                continue
            client_config = entry.get("model_client_config")
            model_config = entry.get("model_config_obj")
            if not isinstance(client_config, Mapping) or (
                model_config is not None and not isinstance(model_config, Mapping)
            ):
                catalog_entries.append(None)
                continue
            try:
                build_model_from_entry(
                    apply_global_model_stream_timeouts(client_config, config),
                    dict(model_config or {}),
                )
            except Exception:  # noqa: BLE001 - match Adapter skip semantics
                catalog_entries.append(None)
            else:
                catalog_entries.append(entry)
        return build_model_catalog(
            catalog_entries,
            current_selection=current_selection,
        )

    def resolve_model_capability(self, requested: str) -> RuntimeModelDescriptor:
        """Resolve one SDK model selector using Adapter-compatible semantics."""
        self._require_started()
        from jiuwenswarm.runtime.model_catalog import resolve_model_selection

        return resolve_model_selection(
            self.list_model_capabilities(current_selection=requested),
            requested,
        )

    def list_mode_capabilities(self) -> ModeCatalogResult:
        """Return the stable single-Agent Runtime mode catalog."""
        self._require_started()
        from jiuwenswarm.runtime.mode_catalog import list_mode_capabilities

        return list_mode_capabilities()

    def resolve_mode_capability(self, requested: object) -> RuntimeModeDescriptor:
        """Resolve one supported single-Agent mode or legacy alias."""
        self._require_started()
        from jiuwenswarm.runtime.mode_catalog import resolve_mode_capability

        return resolve_mode_capability(requested)

    def get_session(self, request: SessionGetInput) -> SessionSummary | None:
        """Read one Channel-owned single-Agent Session."""
        self._require_started()
        from jiuwenswarm.runtime.session_catalog import get_session

        return get_session(request)

    def list_sessions(self, request: SessionListInput) -> SessionListResult:
        """List Channel-owned single-Agent Sessions after safe filtering."""
        self._require_started()
        from jiuwenswarm.runtime.session_catalog import list_sessions

        return list_sessions(request)

    def get_permission_snapshot(
        self,
        request: PermissionSnapshotInput,
    ) -> PermissionSnapshotResult:
        """Return one consistent, read-only permission snapshot."""
        self._require_started()
        from jiuwenswarm.runtime.permission_catalog import read_permission_snapshot

        return read_permission_snapshot(request)

    def validate_mcp_references(
        self,
        references: Iterable[str],
    ) -> McpReferenceValidationResult:
        """Validate MCP names locally without connecting or changing state."""
        self._require_started()
        from jiuwenswarm.runtime.mcp_references import validate_mcp_references

        return validate_mcp_references(references)

    async def _require_owned_single_agent_session(
        self,
        request: AgentRequest,
    ) -> None:
        """Fail closed before a new SDK call can adopt a foreign Session."""
        session_id = str(request.session_id or "").strip()
        if not session_id:
            return
        from jiuwenswarm.runtime.session_catalog import (
            SessionCatalogError,
            SessionGetInput,
        )

        active = self._session_coordinator.snapshot_session(session_id)
        if active is not None and active.state is not RuntimeSessionState.CLOSED:
            requested_channel = (
                str(request.channel_id or "default").strip().lower() or "default"
            )
            active_channel = str(active.channel_id or "default").strip().lower()
            if active_channel != requested_channel:
                raise SessionCatalogError("session not found", code="NOT_FOUND")

        owned = self.get_session(
            SessionGetInput(
                channel_id=request.channel_id or "default",
                session_id=session_id,
            )
        )
        if owned is not None:
            return
        if active is not None and active.state is not RuntimeSessionState.CLOSED:
            # A just-allocated Session has no metadata until its first turn.
            # Distinguish that legitimate in-lifecycle state from an already
            # persisted Team/Workflow Session, which the single-Agent SDK must
            # never adopt merely because the Coordinator knows its ID.
            descriptor = await self.describe_session(session_id=session_id)
            if descriptor is None:
                return
        # Missing, foreign-Channel and non-single-Agent Sessions deliberately
        # share one response so the SDK boundary does not reveal metadata.
        raise SessionCatalogError("session not found", code="NOT_FOUND")

    async def create_or_resume_session(
        self,
        *,
        channel_id: str,
        session_id: str | None = None,
        request: AgentRequest | None = None,
    ) -> str:
        """Allocate a Runtime session id or retain an explicit persisted id."""
        self._require_started()
        requested = str(session_id or "").strip()
        if requested:
            from jiuwenswarm.server.runtime.session.session_history import (
                is_valid_session_id,
            )

            if not is_valid_session_id(requested):
                raise ValueError("invalid session_id")
            descriptor = await self.describe_session(session_id=requested)
            if descriptor is not None:
                requested_channel = str(channel_id or "default").strip().lower()
                persisted_channel = str(
                    descriptor.channel_id or "default"
                ).strip().lower()
                if persisted_channel != requested_channel:
                    from jiuwenswarm.runtime.session_catalog import (
                        SessionCatalogError,
                    )

                    # Do not reveal whether a syntactically valid ID belongs to
                    # another Channel, and never register it under the caller's
                    # in-memory ownership before this check.
                    raise SessionCatalogError("session not found", code="NOT_FOUND")
        manager = await self.resolve_manager(request)
        resolved_session_id = await manager.create_session(
            channel_id=channel_id,
            session_id=requested or None,
        )
        await self._register_session(
            session_id=resolved_session_id,
            channel_id=channel_id,
        )
        return resolved_session_id

    async def describe_session(
        self,
        *,
        session_id: str,
    ) -> SessionDescriptor | None:
        """Return persisted routing facts without exposing storage internals.

        This transport-neutral lookup lets local Runtime clients validate an
        explicit resume target without importing storage helpers or relying on
        AgentServer's ``session.list`` handler.
        """
        self._require_started()
        target = str(session_id or "").strip()
        if not target:
            return None

        from jiuwenswarm.common.paths import get_agent_sessions_dir
        from jiuwenswarm.server.runtime.session.session_history import (
            resolve_session_dir,
        )

        session_dir, _invalid_reason = resolve_session_dir(
            target,
            sessions_root=get_agent_sessions_dir(),
        )
        if session_dir is None or not session_dir.is_dir():
            return None

        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        metadata = get_session_metadata(
            target,
            cache_bust=True,
            enable_writeback=False,
        )
        return SessionDescriptor(
            session_id=target,
            channel_id=str(metadata.get("channel_id") or "").strip(),
            mode=str(metadata.get("mode") or "").strip(),
            work_mode=str(metadata.get("work_mode") or "").strip().lower(),
            project_id=str(metadata.get("project_id") or "").strip(),
            project_dir=str(metadata.get("project_dir") or "").strip(),
            user_id=str(metadata.get("user_id") or "").strip(),
        )

    async def send_session_message(
        self,
        *,
        source_session_id: str,
        target_session_id: str,
        content: str,
        request_id: str | None = None,
    ) -> SessionExecutionSnapshot:
        """Queue a new turn in a persisted single-Agent Session.

        Delivery is asynchronous so two Sessions cannot deadlock by waiting on
        each other's model execution.  A target paused for control keeps its
        exact interaction owner; the new turn starts after that interaction is
        answered or cancelled.
        """
        await self.start()
        source_id = str(source_session_id or "").strip()
        target_id = str(target_session_id or "").strip()
        message = str(content or "").strip()
        if not source_id or not target_id:
            raise ValueError("source_session_id and target_session_id are required")
        if not message:
            raise ValueError("content is required")

        source = await self.describe_session(session_id=source_id)
        if source is None:
            raise ValueError(f"source session does not exist: {source_id}")
        target = await self.describe_session(session_id=target_id)
        if target is None:
            raise ValueError(f"target session does not exist: {target_id}")
        if not target.channel_id:
            raise ValueError(f"target session has no channel_id: {target_id}")
        if not self._is_single_agent_session_mode(
            target.mode,
            work_mode=target.work_mode,
        ):
            raise ValueError(f"target session is not a Work/Code Session: {target_id}")
        if source.user_id != target.user_id:
            raise PermissionError("source and target sessions have different owners")
        from jiuwenswarm.common.schema.agent import AgentRequest

        message_request_id = str(request_id or "").strip() or uuid.uuid4().hex
        params = {
            "query": message,
            "mode": target.mode,
            "work_mode": target.work_mode,
        }
        if target.project_id:
            params["project_id"] = target.project_id
        if target.project_dir:
            params["project_dir"] = target.project_dir
        request = AgentRequest(
            request_id=message_request_id,
            channel_id=target.channel_id,
            session_id=target.session_id,
            req_method=ReqMethod.CHAT_SEND,
            params=params,
            metadata={"source_session_id": source.session_id},
            user_id=target.user_id,
        )
        if not self._owns_session(target.session_id):
            manager = await self.resolve_manager(request)
            await manager.create_session(
                channel_id=target.channel_id,
                session_id=target.session_id,
            )
            await self._register_session(
                session_id=target.session_id,
                channel_id=target.channel_id,
            )

        async def _run_session_message() -> list[RuntimeEvent]:
            async with self._tenant.scoped_manager(request) as manager:
                from jiuwenswarm.runtime.context import (
                    reset_runtime_context,
                    set_runtime_context,
                )

                token = set_runtime_context(self, manager)
                try:
                    return await self._invoke_started(
                        request,
                        trigger_hook=True,
                        on_control_event=None,
                        agent_execution=None,
                    )
                finally:
                    reset_runtime_context(token)

        return self._session_coordinator.submit_unary(
            target.session_id,
            message_request_id,
            SessionWorkKind.SESSION_MESSAGE,
            _run_session_message,
            interaction_ids=asked_interaction_ids,
        )

    def get_session_execution(
        self,
        execution_id: str,
    ) -> SessionExecutionSnapshot | None:
        """Return the bounded status record for queued Session work."""
        return self._session_coordinator.get_execution(execution_id)

    def get_session_snapshot(self, session_id: str):
        """Read the authoritative execution state without attaching a consumer."""
        return self._session_coordinator.snapshot_session(session_id)

    def can_admit_background_notification(self, session_id: str, generation: int, request_id: str) -> bool:
        """Check whether an idle notification can request the output stream."""
        return self._session_coordinator.can_admit_background_notification(session_id, generation, request_id)

    async def run_background_notification(
        self, session_id: str, generation: int, request_id: str, agent: Any, forward: Callable[[], Awaitable[bool]],
    ) -> bool:
        """Recheck ownership after scheduling before binding the agent to the notification."""
        async def run() -> bool:
            if not self.can_admit_background_notification(session_id, generation, request_id):
                return False
            self._session_coordinator.bind_agent(session_id, request_id, agent)
            return await forward()

        return await self._session_coordinator.run_unary(
            session_id, request_id, SessionWorkKind.BACKGROUND_NOTIFICATION, run,
            channel_id="web",
        )

    async def record_background_interaction(self, event: RuntimeEvent) -> bool:
        """Track controls emitted by the background turn before forwarding them to the client."""
        controls = interaction_ids(event)
        if not controls or not event.session_id:
            return False
        self._session_coordinator.record_interaction(event.session_id, event.request_id, controls)
        await self._mark_pending_interaction(event)
        return True

    def sessions_awaiting_answers(self) -> tuple[str, ...]:
        """The Sessions with an unfinished execution paused on interactions (questions, client tool calls)."""
        return tuple(
            snapshot.session_id
            for snapshot in self._session_coordinator.snapshot_sessions()
            if any(_awaits_answers(execution) for execution in snapshot.executions)
        )

    def recoverable_control(
        self, session_id: str, request_id: str, execution_id: str,
    ) -> SessionExecutionSnapshot | None:
        """Read recovery eligibility without claiming or resuming control input."""
        return self._session_coordinator.recoverable_control(session_id, request_id, execution_id)

    async def retire_member_permission_card(
        self, session_id: str, generation: int, control_id: str,
    ) -> bool:
        """Settle local retirement independently of the notification transport."""
        key = session_id, generation, control_id
        snapshot = None if self._closing else self.get_session_snapshot(session_id)
        if (snapshot is None or snapshot.generation != generation
                or snapshot.state in {RuntimeSessionState.QUIESCING, RuntimeSessionState.CLOSED}):
            self._retiring_team_cards.pop(key, None)
            return True
        receipt = self._retiring_team_cards.get(key)
        if receipt is None:
            for owner in reversed(snapshot.executions):
                if owner.team is None or control_id not in owner.waiting_control_ids:
                    continue
                receipt = self._session_coordinator.retire_team_permission_control(
                    session_id, generation, owner.execution_id, control_id,
                )
                if receipt:
                    self._retiring_team_cards[key] = receipt
                    break
            else:
                return not self._session_coordinator.has_control_target(session_id, control_id)
        # Keep the receipt across failure or cancellation of admission cleanup.
        await self._clear_pending_interaction(session_id, control_id)
        if self._retiring_team_cards.pop(key, None) is receipt and not self._closing:
            _, delivery = receipt
            if delivery is not None:
                # A notification cannot acknowledge the request that triggered retirement.
                task = asyncio.create_task(self._team_lifecycle().publish_member_permission_retired(
                    session_id, generation=generation, delivery=delivery, control_id=control_id,
                ), context=Context())
                self._team_card_notifications.add(task)
                task.add_done_callback(self._team_card_notifications.discard)
        return True

    async def prepare_session_fork(
        self,
        provision_input: SessionForkInput,
    ) -> PreparedSessionProvision[SessionForkResult]:
        """Prepare a transport-neutral Session fork on this Runtime."""
        async with self._lifecycle_lock:
            self._require_started()
            self._session_provision_prepares += 1

        prepared: PreparedSessionProvision[SessionForkResult] | None = None
        try:
            prepared = await self._session_provisioner.prepare_session_fork(
                provision_input
            )
            return prepared
        finally:
            self._session_provision_prepares -= 1
            if prepared is not None:
                self._pending_session_provisions.add(prepared)

    async def prepare_session_create(
        self,
        provision_input: SessionCreateInput,
    ) -> PreparedSessionProvision[SessionCreateResult]:
        """Prepare a transport-neutral Session create on this Runtime."""
        async with self._lifecycle_lock:
            self._require_started()
            self._session_provision_prepares += 1

        prepared: PreparedSessionProvision[SessionCreateResult] | None = None
        try:
            prepared = await self._session_provisioner.prepare_session_create(
                provision_input
            )
            return prepared
        finally:
            self._session_provision_prepares -= 1
            if prepared is not None:
                self._pending_session_provisions.add(prepared)

    async def prepare_session_switch(
        self,
        provision_input: SessionSwitchInput,
    ) -> PreparedSessionProvision[SessionSwitchResult]:
        """Prepare a transport-neutral Session switch on this Runtime."""
        async with self._lifecycle_lock:
            self._require_started()
            self._session_provision_prepares += 1

        prepared: PreparedSessionProvision[SessionSwitchResult] | None = None
        try:
            prepared = await self._session_provisioner.prepare_session_switch(
                provision_input
            )
            return prepared
        finally:
            self._session_provision_prepares -= 1
            if prepared is not None:
                self._pending_session_provisions.add(prepared)

    async def commit_session_provision(
        self,
        prepared: PreparedSessionProvision[_SessionProvisionResultT],
        *,
        timing: SessionProvisionCommitTiming,
        context: SessionProvisionCommitContext | None = None,
    ) -> _SessionProvisionResultT:
        """Commit a prepared Session operation before Runtime shutdown."""
        async with self._lifecycle_lock:
            self._require_started()
        try:
            result = await self._session_provisioner.commit_session_provision(
                prepared,
                timing=timing,
                context=context,
            )
            if isinstance(result, SessionCreateResult):
                mode = result.canonical_mode
                work_mode = result.work_mode
            elif isinstance(result, SessionSwitchResult):
                mode = result.mode
                work_mode = None
            else:
                mode = None
                work_mode = None
            if mode is not None and self._is_single_agent_session_mode(
                mode,
                work_mode=work_mode,
            ):
                await self._register_session(
                    session_id=result.session_id,
                    channel_id=result.channel_id,
                )
            return result
        finally:
            self._discard_finalized_session_provision(prepared)

    async def abort_session_provision(
        self,
        prepared: PreparedSessionProvision[_SessionProvisionResultT],
    ) -> None:
        """Abort a prepared Session operation before Runtime shutdown."""
        async with self._lifecycle_lock:
            self._require_started()
        try:
            await self._session_provisioner.abort_session_provision(prepared)
        finally:
            self._discard_finalized_session_provision(prepared)

    def _discard_finalized_session_provision(
        self,
        prepared: PreparedSessionProvision[Any],
    ) -> None:
        if prepared.state in {
            SessionProvisionState.COMMITTED,
            SessionProvisionState.ABORTED,
        }:
            self._pending_session_provisions.discard(prepared)

    async def _register_session(self, *, session_id: str, channel_id: str) -> None:
        """Adopt an existing product Session into this Runtime.

        Product create/switch and direct process callers converge here after
        durable lifecycle work, without reallocating the ID or touching
        metadata.
        """
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        from jiuwenswarm.server.runtime.session.lifecycle import claim_runtime, guard

        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is not None and snapshot.state is RuntimeSessionState.QUIESCING:
            # Undoing a failed archive releases the durable fence, but a stop
            # timeout can leave the old generation quiescing after its work
            # exits. Drain its retained resources before adopting a new one.
            guard(session_id)
            await self.stop_session_for_archive(
                channel_id=channel_id,
                session_id=session_id,
                generation=snapshot.generation,
                stop_runner=True,
            )
        lock = self._session_runtime_locks.setdefault(session_id, asyncio.Lock())
        from jiuwenswarm.server.runtime.session.history_io import drain_history_io

        async def claim_and_register() -> None:
            # Keep the OS lock, lifecycle checks and durable write on one thread.
            await asyncio.to_thread(claim_runtime, session_id)
            await self._session_coordinator.register_session(
                session_id,
                channel_id,
                SessionPersistencePolicy.PERSISTENT,
            )

        async with lock:
            # Admission and tracking are atomic on the runtime loop. Never hold
            # the global lifecycle lock across independent session claims.
            if self._closing or self._closed:
                raise RuntimeStateError("runtime is closing or closed")
            finished = asyncio.Event()
            self._pending_session_registrations.add(finished)
            try:
                await drain_history_io(claim_and_register())
            finally:
                self._pending_session_registrations.discard(finished)
                finished.set()

    def _owns_session(self, session_id: str | None) -> bool:
        """Return whether the Coordinator owns the current Session generation."""
        snapshot = (
            self._session_coordinator.snapshot_session(session_id)
            if session_id
            else None
        )
        return bool(snapshot and snapshot.state is not RuntimeSessionState.CLOSED)

    @staticmethod
    def _is_single_agent_session_mode(
        mode: object,
        *,
        work_mode: object = None,
    ) -> bool:
        """Return whether a mode uses the single-Agent Session Runtime."""
        from jiuwenswarm.runtime.request import resolve_agent_request_mode

        _mode, _sub_mode, canonical = resolve_agent_request_mode(
            mode,
            work_mode=work_mode,
        )
        return canonical == NORMAL_MODE or is_single_agent_mode(deprecate_mode(canonical))

    async def _prepare_chat_turn(
        self,
        request: AgentRequest,
        channel_id: str,
        *,
        sync_metadata: bool = True,
        recheck_team_plan: Callable[[], None] | None = None,
        agent_execution: RuntimeAgentExecution | None = None,
    ) -> tuple[str, str | None, object]:
        """Resolve session semantics and return this Runtime's selected agent."""
        self._require_started()
        from jiuwenswarm.runtime.request import prepare_chat_turn

        started_at = time.perf_counter()
        prepare_kwargs: dict[str, Any] = {"sync_metadata": sync_metadata}
        if recheck_team_plan is not None:
            prepare_kwargs["recheck_team_plan"] = recheck_team_plan
        if agent_execution is not None:
            prepare_kwargs.update(
                agent_definition=agent_execution.definition.to_dict(),
                agent_definition_fingerprint=agent_execution.fingerprint,
            )
        prepared = await prepare_chat_turn(
            await self._get_request_manager(request),
            request,
            channel_id,
            **prepare_kwargs,
        )
        logger.debug(
            "Runtime chat admission request_id=%s prepare_turn_ms=%.2f",
            request.request_id, (time.perf_counter() - started_at) * 1000,
        )
        from jiuwenswarm.runtime.team_controller import LazyTeamExecutionController

        if (is_team_mode((request.params or {}).get("mode"))
                and isinstance(self._team_execution_controller, LazyTeamExecutionController)):
            # Team execution may report inactivity before a later delete. Its
            # existing owner and reporter must be bound before the first turn.
            self._team_execution_controller.activate()
        return prepared

    @staticmethod
    def _ask_user_stop_timestamp(request: AgentRequest, intent: str, is_team: bool) -> float | None:
        from e2a.constants import (
            E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
            E2A_INTERNAL_CANCEL_SOURCE_KEY,
        )
        from jiuwenswarm.enterprise.edition import is_enterprise

        if request.channel_id != "web" or not is_enterprise():
            return None
        if intent not in {"cancel", "stop"} and not (is_team and intent == "pause"):
            return None
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        if metadata.get(E2A_INTERNAL_CANCEL_SOURCE_KEY) == E2A_CANCEL_SOURCE_CLIENT_DISCONNECT:
            return None
        # Use the time the stop was requested so a later question stays interactive.
        return time.time()

    async def _record_ask_user_stop(
        self, request: AgentRequest, stopped_at: float, question_ids: set[str] | None
    ) -> None:
        from jiuwenswarm.server.runtime.session.history_io import run_history_io
        from jiuwenswarm.server.runtime.session.session_history import enqueue_ask_user_stop, wait_for_history_receipt

        if not request.session_id:
            return
        try:
            async with self._tenant.scoped_manager(request):
                receipt = await run_history_io(
                    enqueue_ask_user_stop,
                    session_id=request.session_id,
                    request_id=request.request_id,
                    timestamp=stopped_at,
                    question_ids=question_ids,
                )
                if receipt is not None:
                    await wait_for_history_receipt(receipt)
        except Exception:  # noqa: BLE001
            logger.exception("[Runtime] Failed to record ask_user stop: session_id=%s", request.session_id)

    async def cancel_request(
        self,
        request: AgentRequest,
        *,
        allow_create: bool = False,
    ) -> AgentResponse:
        """Cancel the target request/session without crossing a transport."""
        # Cancellation must stay responsive while the first Runtime start is
        # still initializing the checkpointer/Runner.  Looking up an existing
        # Agent only needs the manager that is already constructed in __init__;
        # forcing start() here would wait on the lifecycle lock and defeat the
        # no-Agent fast-success path used by ESC during first-agent creation.
        if allow_create:
            # Agent creation can touch Runner/checkpointer-backed resources and
            # therefore retains the normal lifecycle barrier.  Only the
            # existing-Agent lookup path is safe during first initialization.
            await self.start()
        elif self._closed:
            raise RuntimeStateError("runtime is already closed")
        request = self.normalize_request(request)
        params = request.params if isinstance(request.params, dict) else {}
        intent = str(params.get("intent") or "cancel").strip().lower()
        snapshot = (
            self._session_coordinator.snapshot_session(request.session_id)
            if request.session_id
            else None
        )
        is_team_request = self._request_targets_team(request)
        stopped_at = self._ask_user_stop_timestamp(request, intent, is_team_request)
        team_stopped = False
        team_paused = False
        local_pause_transition = False
        lifecycle_pause_result = None
        target_request_id = str(params.get("target_request_id") or "").strip()
        # Web cron and application Runs fence a specific execution. Other transports
        # (for example process-cli request-scoped cancels) must keep the
        # adapter's semantic-interrupt path before the coordinator cancel.
        if target_request_id and request.channel_id in {"web", "ag-ui"}:
            from jiuwenswarm.common.schema.agent import AgentResponse

            expected_id = str(params.get("expected_execution_id") or "").strip()
            executions = snapshot.executions if snapshot is not None else ()
            owners = []
            for item in executions:
                if item.request_id != target_request_id:
                    continue
                if expected_id and item.execution_id != expected_id:
                    continue
                owners.append(item)
            owned_ids = {item.execution_id for item in owners}
            if snapshot is not None:
                # A completed response owner may still have live control or
                # supplement children. Keep the execution fence while tracing
                # those children, rather than treating an absent live root as stopped.
                if not expected_id:
                    owned_ids.update(item.execution_id for item in snapshot.executions
                                     if item.root_request_id == target_request_id)
                while True:
                    descendants = {item.execution_id for item in snapshot.executions
                                   if item.parent_execution_id in owned_ids}
                    if descendants.issubset(owned_ids):
                        break
                    owned_ids.update(descendants)
            targets = [item for item in (snapshot.executions if snapshot is not None else ())
                       if item.execution_id in owned_ids and not item.state.terminal]
            producer_stopped = True
            if targets and is_team_request:
                from jiuwenswarm.server.runtime.agent_manager import get_team_manager

                producer_stopped = await get_team_manager(request.channel_id).stop_session_runtime(
                    request.session_id, reason="cron request cancellation",
                    generation=snapshot.generation, expected_request_id=target_request_id,
                )
            if request.channel_id == "ag-ui":
                from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata
                metadata = get_session_metadata(request.session_id, enable_writeback=False)
                fact = metadata.get("application_execution", {})
                can_cancel = fact.get("state") in {"preparing", "accepted", "waiting_client_tools"}
                execution_matches = not expected_id or bool(owners)
                if fact.get("request_id") == target_request_id and can_cancel and execution_matches:
                    from jiuwenswarm.runtime.request import cancel_request
                    manager = await self.resolve_manager(request)
                    native_response = await cancel_request(manager, request, allow_create=True)
                    producer_stopped = native_response.ok and native_response.payload.get("success") is True
                elif not owners or expected_id:
                    producer_stopped = False
            result = None
            if targets:
                results = []
                for target in targets:
                    results.append(await self._session_coordinator.cancel_execution(
                        request.session_id, execution_id=target.execution_id,
                        generation=snapshot.generation,
                    ))
                result = CancelExecutionResult(
                    matched=sum(item.matched for item in results),
                    cancelled=sum(item.cancelled for item in results),
                    timed_out=tuple(eid for item in results for eid in item.timed_out),
                )
            # Admission tracks control IDs, not the enclosing chat request ID.
            # Capture them from the pre-cancel snapshot: cancellation clears the
            # handles, and a late/mismatched cancel must leave newer prompts alone.
            # A timed-out execution is still live, so its prompt stays valid;
            # skip only those, rather than keeping every cleared prompt around.
            if targets and result is not None:
                timed_out_ids = set(result.timed_out)
                for execution in snapshot.executions:
                    if (
                        execution.waiting_control_ids
                        and execution.execution_id in owned_ids
                        and execution.execution_id not in timed_out_ids
                    ):
                        for control_id in execution.waiting_control_ids:
                            await self._clear_pending_interaction(
                                request.session_id, control_id,
                            )
            stop_confirmed = (
                producer_stopped and not result.timed_out
                if result is not None else (producer_stopped if request.channel_id == "ag-ui" else bool(owners))
            )
            if stop_confirmed and stopped_at is not None and targets:
                question_ids = set()
                for target in targets:
                    question_ids.update(target.waiting_control_ids)
                await self._record_ask_user_stop(request, stopped_at, question_ids)
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id, ok=True,
                payload={
                    "event_type": "chat.interrupt_result", "success": stop_confirmed,
                    "matched": result.matched if result is not None else 0,
                    "stop_confirmed": stop_confirmed,
                    "target_request_id": target_request_id,
                },
            )
        pause_fence_ids: frozenset[str] = frozenset()
        pause_drain_execution_ids: tuple[str, ...] = ()
        team_pause_hold = False
        if is_team_request and snapshot is not None:
            context = SessionLifecycleContext(
                session_id=snapshot.session_id,
                generation=snapshot.generation,
            )
            if intent == "pause":
                from jiuwenswarm.agents.harness.team.team_manager import (
                    PauseSessionResult,
                )

                # Capture the live Team business executions from the pre-pause
                # snapshot. They fence the pause (consecutive rounds share one
                # session generation, so a round admitted while this request
                # is in flight belongs to a newer message and must not be
                # paused) and bound the cleanup drain below. An empty capture
                # means nothing was live: any active round is newer and the
                # fence refuses rather than skipping the check.
                pause_business_executions = tuple(
                    item
                    for item in snapshot.executions
                    if item.team is not None and not item.team.observation_only
                )
                pause_fence_ids = frozenset(
                    item.request_id for item in pause_business_executions
                )
                # Pin the round admitted at snapshot time into the fence. A
                # mailbox-driven round has no live execution: its chat.send
                # finishes as a deferred follow-up, so only the terminal
                # registry TTL (900s) keeps its id matchable in a later
                # snapshot — a memory-management knob, not a round contract.
                # The snapshot-time round is exactly what the user paused;
                # a round admitted after this snapshot stays outside the set
                # and the fence keeps refusing it.
                from jiuwenswarm.agents.harness.team import get_team_manager

                snapshot_round_id = get_team_manager(
                    request.channel_id,
                ).active_round_request_id(snapshot.session_id)
                if snapshot_round_id:
                    pause_fence_ids = pause_fence_ids | {snapshot_round_id}
                pause_drain_execution_ids = tuple(
                    item.execution_id for item in pause_business_executions
                )
                # Hold new team input for the whole pause request: the old
                # leader stops before its streams finish draining, so a
                # follow-up delivered mid-teardown can only hit a dead leader.
                self._team_lifecycle().begin_request_stop(snapshot.session_id)
                team_pause_hold = True
                try:
                    lifecycle_pause_result = await self._team_lifecycle().pause_session(
                        context,
                        reason=ExecutionCancelCause.USER_PAUSE.value,
                        channel_id=request.channel_id,
                        expected_request_ids=pause_fence_ids,
                    )
                    if not isinstance(lifecycle_pause_result, PauseSessionResult):
                        lifecycle_pause_result = (
                            PauseSessionResult(
                                work_stopped=True,
                                resumable=True,
                                outcome="parked",
                            )
                            if lifecycle_pause_result
                            else PauseSessionResult(
                                work_stopped=False,
                                resumable=False,
                                outcome="failed",
                            )
                        )
                except BaseException:
                    self._team_lifecycle().end_request_stop(snapshot.session_id)
                    team_pause_hold = False
                    raise
                team_paused = lifecycle_pause_result.work_stopped
                local_pause_transition = lifecycle_pause_result.outcome == "parked"
                if local_pause_transition and request.session_id:
                    self._pending_team_pause_closeouts[request.session_id] = (
                        snapshot.generation if snapshot is not None else None
                    )
            elif intent in {"cancel", "stop"}:
                team_stopped = await self._team_lifecycle().stop_session(
                    context,
                    reason=ExecutionCancelCause.USER_CANCEL.value,
                )
        if not is_team_request and intent in {"cancel", "stop"} and request.session_id:
            try:
                from jiuwenswarm.agents.harness.ptc.manager import (
                    cleanup_ptc_session_if_active,
                )

                await cleanup_ptc_session_if_active(
                    request.session_id,
                    reason="user_stop",
                )
            except Exception:  # noqa: BLE001 - best-effort PTC teardown must not block cancel
                logger.debug(
                    "[Runtime] PTC session cleanup during cancel failed: session_id=%s",
                    request.session_id,
                    exc_info=True,
                )
        try:
            if intent == "pause" and team_paused:
                # The generation-aware lifecycle already parked the runtime.
                # Forwarding the same request would make the adapter pause a
                # second time by session id alone and could stop a round that
                # started after this request, so answer directly and keep the
                # cleanup ownership here.
                from jiuwenswarm.common.schema.agent import AgentResponse

                pause_message = (
                    "团队已暂停"
                    if lifecycle_pause_result.resumable
                    else "当前没有可暂停的团队任务"
                )
                response = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "event_type": "chat.interrupt_result",
                        "intent": intent,
                        "success": lifecycle_pause_result.success,
                        "message": pause_message,
                        "work_stopped": lifecycle_pause_result.work_stopped,
                        "resumable": lifecycle_pause_result.resumable,
                        "outcome": lifecycle_pause_result.outcome,
                        "has_active_task": lifecycle_pause_result.resumable,
                    },
                    metadata=request.metadata,
                )
            else:
                if is_team_request and intent == "pause" and snapshot is not None:
                    # Compat fallback (the lifecycle found nothing to pause):
                    # keep the adapter pause fenced to the snapshotted
                    # generation and rounds instead of the session id alone.
                    fenced_params = dict(params)
                    fenced_params[TEAM_PAUSE_FENCE_GENERATION_PARAM] = snapshot.generation
                    fenced_params[TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM] = sorted(pause_fence_ids)
                    request = replace(request, params=fenced_params)
                from jiuwenswarm.runtime.request import cancel_request

                manager = await self.resolve_manager(request)
                adapter_started = time.monotonic()
                response = await cancel_request(
                    manager,
                    request,
                    allow_create=allow_create,
                )
                logger.info(
                    "[Runtime] adapter_interrupt_returned request_id=%s session_id=%s intent=%s elapsed_ms=%.1f",
                    request.request_id, request.session_id, intent, (time.monotonic() - adapter_started) * 1000,
                )
                if is_team_request and intent == "pause":
                    from jiuwenswarm.agents.harness.team.team_manager import (
                        PauseSessionResult,
                        merge_pause_session_results,
                    )

                    adapter_pause_result = None
                    if response.ok and isinstance(response.payload, dict):
                        payload = response.payload
                        if "outcome" in payload or "work_stopped" in payload:
                            adapter_pause_result = PauseSessionResult(
                                work_stopped=bool(payload.get("work_stopped")),
                                resumable=bool(payload.get("resumable")),
                                outcome=str(payload.get("outcome") or "failed"),
                            )
                        elif payload.get("success") is True:
                            adapter_pause_result = PauseSessionResult(
                                work_stopped=True,
                                resumable=True,
                                outcome="parked",
                            )
                        elif payload.get("success") is False:
                            adapter_pause_result = PauseSessionResult(
                                work_stopped=False,
                                resumable=False,
                                outcome="failed",
                            )
                    merged_pause = merge_pause_session_results(
                        lifecycle_pause_result,
                        adapter_pause_result,
                    )
                    team_paused = merged_pause.work_stopped
                    if (
                        adapter_pause_result is not None
                        and adapter_pause_result.outcome == "parked"
                    ):
                        local_pause_transition = True
                        if request.session_id:
                            self._pending_team_pause_closeouts[request.session_id] = (
                                snapshot.generation if snapshot is not None else None
                            )
                    if isinstance(response.payload, dict):
                        if merged_pause.resumable:
                            merged_message = "团队已暂停"
                        elif merged_pause.outcome == "already_idle":
                            merged_message = "当前没有可暂停的团队任务"
                        else:
                            merged_message = str(
                                response.payload.get("message")
                                or "当前没有可暂停的团队任务"
                            )
                        response.payload["work_stopped"] = merged_pause.work_stopped
                        response.payload["resumable"] = merged_pause.resumable
                        response.payload["outcome"] = merged_pause.outcome
                        response.payload["success"] = merged_pause.success
                        response.payload["has_active_task"] = merged_pause.resumable
                        response.payload["message"] = merged_message
                    if merged_pause.outcome == "round_fence_refused":
                        # The Gateway gates pause stream cleanup on the unary status.
                        # Keep the structured refusal in the E2A error details.
                        return replace(response, ok=False)
            cancellation_drained = True
            executions_cancelled = False
            # 单 Agent 的 pause 只挂起 ReAct 循环：StreamEventRail 在下一个
            # checkpoint 阻塞，resume 后同一条流继续产出。协调器取消会直接杀掉
            # producer 且不产终止帧，前端/Gateway 永远等不到 chat.processing_status。
            # 团队 pause 仍需取消前台业务流，并由 lifecycle 发布 pause 终态。
            skip_coordinator_cancel = intent == "pause" and not is_team_request
            if (
                request.session_id
                and self._owns_session(request.session_id)
                and not skip_coordinator_cancel
            ):
                target_request_id = str(params.get("target_request_id") or "").strip()
                drain_started = time.monotonic()
                if is_team_request and intent == "pause":
                    # The pause cleanup is bound to the executions this
                    # request captured above: a blanket session+generation
                    # cancel would also kill a round admitted while the
                    # pause was in flight.
                    cancellation = await self._drain_team_pause_executions(
                        request.session_id,
                        execution_ids=pause_drain_execution_ids,
                        generation=snapshot.generation if snapshot is not None else None,
                    )
                else:
                    cancellation = await self._session_coordinator.cancel_execution(
                        request.session_id,
                        request_id=target_request_id or None,
                        generation=snapshot.generation if snapshot is not None else None,
                    )
                cancellation_drained = not cancellation.timed_out
                executions_cancelled = cancellation.cancelled > 0
                logger.warning(
                    "[Runtime] interrupt cancel done intent=%s session_id=%s matched=%s "
                    "cancelled=%s timed_out=%s adapter_ok=%s adapter_success=%s "
                    "request_id=%s target_request_id=%s drain_ms=%.1f",
                    intent, request.session_id, cancellation.matched,
                    cancellation.cancelled, cancellation.timed_out,
                    response.ok,
                    response.payload.get("success")
                    if isinstance(response.payload, dict) else None,
                    request.request_id, target_request_id, (time.monotonic() - drain_started) * 1000,
                )
                if intent == "cancel" and not cancellation_drained:
                    # Cancellation was requested, but the execution is still
                    # active (#12412): the authoritative projection keeps the
                    # session processing until it really exits, so the response
                    # must not claim a confirmed stop.
                    if isinstance(response.payload, dict):
                        response.payload["success"] = False
                        response.payload["cancellation_pending"] = True
                        response.payload["has_active_task"] = True
                        response.payload["message"] = "取消请求已受理，任务仍在停止中"
                if team_paused and not cancellation_drained:
                    logger.warning(
                        "[Runtime] Team pause completion skipped after cancellation timeout: session_id=%s "
                        "generation=%s timed_out_execution_ids=%s",
                        request.session_id,
                        snapshot.generation if snapshot is not None else None,
                        cancellation.timed_out,
                    )
            # Clear once the executions stop, since a cancelled answer restores its questions as it unwinds.
            if (
                response.ok
                and intent in {"cancel", "supplement"}
                and not (
                    isinstance(response.payload, dict)
                    and response.payload.get("success") is False
                )
            ):
                await self._clear_pending_interaction(request.session_id or "default")
            pause_generation = snapshot.generation if snapshot is not None else None
            pending_closeout = (
                request.session_id is not None
                and request.session_id in self._pending_team_pause_closeouts
                and self._pending_team_pause_closeouts[request.session_id] == pause_generation
            )
            if cancellation_drained and pending_closeout and team_paused:
                # Claim the close-out before awaiting so concurrent retries
                # cannot publish duplicate frames.
                self._pending_team_pause_closeouts.pop(request.session_id, None)
                published = await self._publish_team_pause_completed(
                    request,
                    generation=pause_generation,
                )
                if not published and request.session_id not in self._pending_team_pause_closeouts:
                    self._pending_team_pause_closeouts[request.session_id] = pause_generation
            elif team_paused and cancellation_drained:
                logger.info(
                    "[Runtime] Skipped Team pause completion without local pause transition: "
                    "session_id=%s generation=%s",
                    request.session_id,
                    pause_generation,
                )
            stop_confirmed = team_stopped or team_paused or executions_cancelled or (
                response.ok and isinstance(response.payload, dict) and response.payload.get("success") is True
            )
            if stopped_at is not None and cancellation_drained and stop_confirmed:
                question_ids = None
                if target_request_id:
                    question_ids = set()
                    executions = snapshot.executions if snapshot is not None else ()
                    for execution in executions:
                        if target_request_id in (execution.request_id, execution.root_request_id):
                            question_ids.update(execution.waiting_control_ids)
                await self._record_ask_user_stop(request, stopped_at, question_ids)
        finally:
            if team_pause_hold:
                self._team_lifecycle().end_request_stop(snapshot.session_id)
        if intent == "pause" and skip_coordinator_cancel:
            # S2/R-033 收敛修复：单 agent pause 的收敛分支（skip_coordinator_cancel=True）
            # 没有状态生产者提交收敛事实——通过 registry 补投 waiting_for_input，
            # sink 自动发布版本化 idle。团队 pause 由 lifecycle 发布终态，不走此分支。
            from jiuwenswarm.server.execution_state import SessionExecutionStateStore

            projection = SessionExecutionStateStore().get(request.session_id or "")
            logger.warning(
                "[Runtime] pause state probe: session_id=%s skip_coordinator_cancel=%s "
                "projection=%s/%s rev=%s has_unfinished=%s",
                request.session_id, skip_coordinator_cancel,
                projection.state if projection else None,
                projection.is_processing if projection else None,
                projection.revision if projection else None,
                projection.has_unfinished if projection else None,
            )
            if projection is not None and projection.is_processing:
                self._session_coordinator.pause_waiting_for_input(request.session_id)
                projection = SessionExecutionStateStore().get(request.session_id or "")
                logger.warning(
                    "[Runtime] pause convergence committed: session_id=%s "
                    "projection=%s/%s rev=%s",
                    request.session_id,
                    projection.state if projection else None,
                    projection.is_processing if projection else None,
                    projection.revision if projection else None,
                )
        return response

    async def _publish_team_pause_completed(
        self,
        request: AgentRequest,
        *,
        generation: int | None,
    ) -> bool:
        """Publish pause completion after business streams exit, retaining observers.

        Only the runtime that actually parked the Team transition may publish
        the close-out. The caller tracks the pending close-out per session
        generation so an owner retry can publish after a timed-out drain, while
        a repeated pause after publication or a fanned-out pause reaching
        another Pod still returns an idempotent success without duplicate
        paused-member or terminal frames.
        """
        current = self._session_coordinator.snapshot_session(request.session_id)
        current_generation = current.generation if current is not None else None
        if (
            current_generation != generation
            or (current is not None and current.state is RuntimeSessionState.CLOSED)
        ):
            logger.warning(
                "[Runtime] Skipped stale Team pause completion: session_id=%s "
                "generation=%s current_generation=%s",
                request.session_id,
                generation,
                current_generation,
            )
            return False

        # Business waiters have exited, and the Gateway may close observers
        # independently. The lifecycle adapter publishes outside those streams.
        try:
            await self._team_lifecycle().publish_pause_completed(
                request.session_id,
                generation=generation,
                channel_id=request.channel_id,
            )
        except Exception as exc:
            logger.warning(
                "[Runtime] Team pause completion publication failed: session_id=%s error=%s",
                request.session_id,
                exc,
            )
            return False
        return True

    async def _drain_team_pause_executions(
        self,
        session_id: str,
        *,
        execution_ids: tuple[str, ...],
        generation: int | None,
    ) -> CancelExecutionResult:
        """Cancel only the executions a Team pause request captured.

        A blanket session+generation cancel would also hit a round admitted
        while the pause was in flight; the request's own snapshot is the
        boundary, and executions it did not see stay untouched.
        """
        results: list[CancelExecutionResult] = []
        for execution_id in execution_ids:
            results.append(
                await self._session_coordinator.cancel_execution(
                    session_id,
                    execution_id=execution_id,
                    generation=generation,
                ),
            )
        return CancelExecutionResult(
            matched=sum(item.matched for item in results),
            cancelled=sum(item.cancelled for item in results),
            timed_out=tuple(eid for item in results for eid in item.timed_out),
        )

    async def cancel_all_inflight_work(
        self,
        reason: str = "[runtime cancel all] ",
        *,
        exclude_session_ids: Iterable[str] | None = None,
    ) -> None:
        """Cancel all existing Runtime work for a lost service host.

        A Gateway-to-AgentServer WebSocket represents the remote service host,
        not an individual end-user channel.  Preserve the established global
        disconnect semantics while keeping AgentManager ownership behind the
        Runtime public boundary.  This cleanup path intentionally does not
        start Runtime dependencies.
        """
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        excluded = None if exclude_session_ids is None else set(exclude_session_ids)
        # 断连扫策略内全部 Manager，避免只打到默认租户。
        for manager in self._tenant.iter_managers_for_host_event():
            await manager.cancel_all_inflight_work(
                reason=reason,
                exclude_session_ids=excluded,
            )

    def _bind_agent_execution_request(
        self,
        request: AgentRequest,
        execution: RuntimeAgentExecution,
    ) -> AgentRequest:
        """Bind a validated definition to a copy of one chat request."""
        from jiuwenswarm.runtime.agent_definition import (
            RuntimeAgentDefinitionError,
            RuntimeAgentDefinitionErrorCode,
        )

        if request.req_method is not ReqMethod.CHAT_SEND:
            raise RuntimeAgentDefinitionError(
                "custom Agent execution requires a chat.send request",
                code=RuntimeAgentDefinitionErrorCode.INVALID_REQUEST,
                field="request",
            )
        if not isinstance(request.params, dict):
            raise RuntimeAgentDefinitionError(
                "custom Agent execution requires object request params",
                code=RuntimeAgentDefinitionErrorCode.INVALID_REQUEST,
                field="request.params",
            )
        params = dict(request.params)
        params["mode"] = execution.mode.value
        params["work_mode"] = (
            "code" if execution.mode.value.startswith("agent.code.") else "work"
        )
        if execution.definition.model and not params.get("model_name"):
            selected_model = self.resolve_model_capability(
                execution.definition.model
            )
            params["model_name"] = selected_model.selection_key
        return replace(request, params=params)

    @staticmethod
    def _agent_execution_owner_key(
        request: AgentRequest,
    ) -> tuple[str, str] | None:
        session_id = str(request.session_id or "").strip()
        if not session_id:
            return None
        channel_id = str(request.channel_id or "default").strip().lower() or "default"
        return channel_id, session_id

    async def _claim_agent_execution_owner(
        self,
        request: AgentRequest,
        execution: RuntimeAgentExecution,
    ) -> None:
        """Pin one declared root Agent to an active Runtime Session."""
        key = self._agent_execution_owner_key(request)
        if key is None:
            return
        from jiuwenswarm.runtime.agent_definition import (
            RuntimeAgentDefinitionError,
            RuntimeAgentDefinitionErrorCode,
        )

        async with self._agent_execution_owner_lock:
            current = self._agent_execution_owners.get(key)
            if current is not None and current.fingerprint != execution.fingerprint:
                raise RuntimeAgentDefinitionError(
                    "session is already bound to another Agent definition in this "
                    "Runtime lifecycle",
                    code=RuntimeAgentDefinitionErrorCode.SESSION_CONFLICT,
                    field="agent",
                )
            if current is not None:
                return
            self._agent_execution_owners[key] = execution

    def _agent_execution_owner(
        self,
        request: AgentRequest,
    ) -> RuntimeAgentExecution | None:
        key = self._agent_execution_owner_key(request)
        return self._agent_execution_owners.get(key) if key is not None else None

    async def _forget_agent_execution_owner(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> None:
        key = (
            str(channel_id or "default").strip().lower() or "default",
            str(session_id or "").strip(),
        )
        if not key[1]:
            return
        async with self._agent_execution_owner_lock:
            self._agent_execution_owners.pop(key, None)

    async def invoke_agent(
        self,
        request: AgentRequest,
        definition: RuntimeAgentDefinition | Mapping[str, Any],
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> list[RuntimeEvent]:
        """Execute a declared root Agent through the existing Runtime chain."""
        await self.start()
        await self._require_owned_single_agent_session(request)
        params = request.params if isinstance(request.params, dict) else {}
        mode = self.resolve_mode_capability(params.get("mode")).mode
        execution = self.validate_agent_definition(definition, mode=mode)
        bound_request = self._bind_agent_execution_request(request, execution)
        await self._claim_agent_execution_owner(request, execution)
        return await self.invoke(
            bound_request,
            trigger_hook=trigger_hook,
            on_control_event=on_control_event,
            _agent_execution=execution,
        )

    async def stream_agent(
        self,
        request: AgentRequest,
        definition: RuntimeAgentDefinition | Mapping[str, Any],
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
        on_agent_ready: Callable[[Any], Any] | None = None,
    ) -> AsyncIterator[RuntimeEvent]:
        """Stream a declared root Agent through the existing Runtime chain."""
        await self.start()
        await self._require_owned_single_agent_session(request)
        params = request.params if isinstance(request.params, dict) else {}
        mode = self.resolve_mode_capability(params.get("mode")).mode
        execution = self.validate_agent_definition(definition, mode=mode)
        bound_request = self._bind_agent_execution_request(request, execution)
        await self._claim_agent_execution_owner(request, execution)
        async with aclosing(
            self.stream(
                bound_request,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
                on_agent_ready=on_agent_ready,
                _agent_execution=execution,
            )
        ) as events:
            async for event in events:
                yield event

    async def invoke(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
        _agent_execution: RuntimeAgentExecution | None = None,
    ) -> list[RuntimeEvent]:
        """Execute one non-streaming request and return Runtime events."""
        await self.start()
        if self._is_session_input_request(request):
            async with aclosing(self.stream(
                request, trigger_hook=trigger_hook, on_control_event=on_control_event,
                _agent_execution=_agent_execution,
            )) as stream:
                return [event async for event in stream if event.payload is not None]
        from jiuwenswarm.runtime.context import (
            reset_runtime_context,
            set_runtime_context,
        )

        async with self._tenant.scoped_manager(request) as manager:
            request, metadata = await self._normalize_chat_after_claim(request)
            refusal = self._swarm_npc_chat_refusal(request, metadata)
            if refusal is not None:
                return [refusal]
            attachment_completion = self._non_team_attachment_completion(request)
            if attachment_completion is not None:
                return [attachment_completion]
            self._validate_permission_answer(request)
            self._validate_answer_source(request)
            token = set_runtime_context(self, manager)
            try:
                work_kind = self.session_work_kind(request)
                if (
                    work_kind is SessionWorkKind.CONTROL_INPUT
                    and self._defer_stale_ask_user_to_chat(request)
                ):
                    work_kind = (
                        SessionWorkKind.CHAT_STREAM
                        if request.is_stream
                        else SessionWorkKind.CHAT_UNARY
                    )
                if work_kind is not None:
                    await self._ensure_session_registered(request)
                    if work_kind is SessionWorkKind.CONTROL_INPUT:
                        return await self._deliver_control(
                            request, on_control_event=on_control_event,
                        )
                    refusal = self._voice_task_card_refusal(request)
                    if refusal:
                        return refusal
                    # Team work kinds require matching execution details (the
                    # coordinator rejects a Team execution without them); mirror
                    # the streaming path's classification for unary Team calls.
                    team_details = None
                    if work_kind in {
                        SessionWorkKind.TEAM_REQUEST,
                        SessionWorkKind.TEAM_CONTROL,
                        SessionWorkKind.TEAM_BACKGROUND,
                    }:
                        self._team_lifecycle()
                        team_details = TeamExecutionDetails(
                            observation_only=self._is_attach_only_request(request),
                            control_id=(
                                self._team_control_id(request)
                                if work_kind is SessionWorkKind.TEAM_CONTROL
                                else None
                            ),
                            background_trigger=self._team_background_trigger(request),
                            session_message_id=self._team_session_message_id(request),
                            waiter_kind=self._team_waiter_kind(
                                request,
                                work_kind=work_kind,
                                background=False,
                            ),
                        )
                    try:
                        return await self._session_coordinator.run_unary(
                            request.session_id or "default",
                            request.request_id,
                            work_kind,
                            lambda: self._invoke_started(
                                request,
                                trigger_hook=trigger_hook,
                                on_control_event=on_control_event,
                                agent_execution=_agent_execution,
                            ),
                            interaction_ids=asked_interaction_ids,
                            team=team_details,
                            control_outcome=team_control_result,
                            permission_delivery=team_permission_delivery(request) if team_details is not None else None,
                        )
                    finally:
                        if work_kind is SessionWorkKind.TEAM_CONTROL:
                            await self._release_unawaited_interactions(
                                request.session_id or "default", self._answered_interaction_ids(request),
                            )
                return await self._invoke_started(
                    request,
                    trigger_hook=trigger_hook,
                    on_control_event=on_control_event,
                    agent_execution=_agent_execution,
                )
            finally:
                from jiuwenswarm.server.runtime.session.session_receipts import finish_request

                try:
                    finish_request(request)
                finally:
                    reset_runtime_context(token)

    async def _invoke_started(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None,
        agent_execution: RuntimeAgentExecution | None,
    ) -> list[RuntimeEvent]:
        with chat_params_scope(None):
            try:
                return await self._invoke_prepared(
                    request, trigger_hook=trigger_hook, on_control_event=on_control_event,
                    agent_execution=agent_execution,
                )
            finally:
                release_chat_params(request)

    async def _invoke_prepared(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None,
        agent_execution: RuntimeAgentExecution | None,
    ) -> list[RuntimeEvent]:
        from jiuwenswarm.runtime.events import RuntimeEvent

        refusal, recheck_team_plan = await self._prepare_team_plan_chat(request, self.session_work_kind(request))
        if refusal is not None:
            return [refusal]

        manager = await self._get_request_manager(request)
        if trigger_hook:
            await self._trigger_before_chat_request_hook(request)
        params_refusal = await self._prepare_chat_params(request)
        if params_refusal is not None:
            return [params_refusal]
        from jiuwenswarm.server.runtime.session.session_receipts import prepare_request

        prepare_request(request)
        channel_id = request.channel_id or "default"
        foreground = request.req_method in self._chat_turn_methods()
        activity_participants = (
            self._participant_registry.snapshot_activity() if foreground else ()
        )
        activity_execution_started = False
        activity_execution_succeeded = False
        admitted = (
            (foreground or self._starts_goal(request))
            and not self._request_targets_team(request)
        )
        interrupt_resume = self._is_interrupt_resume_request(request)
        interaction_answer = (
            interrupt_resume or request.req_method == ReqMethod.CHAT_ANSWER
        )
        if admitted and interrupt_resume:
            admitted = self._should_admit_interrupt_resume(request)
        foreground_started = False
        admission_started = False
        events: list[RuntimeEvent] = []
        agent: Any = None
        plan_state_ready = False
        execution_error: Exception | None = None
        cancellation: asyncio.CancelledError | None = None
        readonly_session = self._is_readonly_session_request(request)
        stateless = self._is_stateless_method_request(request)
        try:
            if activity_participants:
                activity_execution_started = (
                    await self._record_session_execution_started(
                        request,
                        participants=activity_participants,
                    )
                )
            if foreground:
                await manager.begin_foreground_chat()
                foreground_started = True
            if admitted and self._admission_controller is not None:
                await self._admission_controller.begin_user(
                    request.session_id or "default"
                )
                admission_started = True
            if interaction_answer:
                if self.session_work_kind(request) is not SessionWorkKind.TEAM_CONTROL:
                    await self._clear_answered_interactions(request)
            else:
                await self._drop_superseded_interactions(request)
            if stateless:
                agent = await self._get_stateless_agent(channel_id)
            else:
                prepare_kwargs: dict[str, Any] = {
                    "sync_metadata": not readonly_session
                }
                if agent_execution is not None:
                    prepare_kwargs["agent_execution"] = agent_execution
                if recheck_team_plan is not None:
                    prepare_kwargs["recheck_team_plan"] = recheck_team_plan
                mode, sub_mode, agent = await self._prepare_chat_turn(
                    request,
                    channel_id,
                    **prepare_kwargs,
                )
                self._session_coordinator.bind_agent(
                    request.session_id or "default", request.request_id, agent,
                )
                if not readonly_session and channel_id != "ag-ui":
                    plan_result = await self._plan_controller.ensure_state(
                        request,
                        mode,
                        sub_mode,
                        agent,
                    )
                    plan_state_ready = True
                    await self._emit_control_events(
                        request,
                        plan_result.events,
                        events=events,
                        handler=on_control_event,
                    )
            if self.uses_session_runtime(request):
                response = await agent.execute_message(request)
            else:
                response = await agent.process_message(request)
            await self._settle_swarmflow_reply(request, response)
            event = RuntimeEvent.from_agent_message(
                response,
                request_id=request.request_id,
                channel_id=channel_id,
                session_id=request.session_id,
                default_agent_ref=request.agent_ref,
                default_complete=True,
            )
            await self._mark_pending_interaction(event)
            if admission_started and self._event_confirms_user_turn(event):
                await self._supersede_bypassed_session_messages(request)
            events.append(event)
            activity_execution_succeeded = True
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception as exc:  # noqa: BLE001
            execution_error = exc
            events.append(
                RuntimeEvent.error(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    session_id=request.session_id,
                    error=exc,
                    metadata=request.metadata,
                )
            )
        finally:
            plan_error: BaseException | None = None
            admission_error: BaseException | None = None
            end_error: BaseException | None = None
            try:
                if plan_state_ready:
                    await self._emit_control_events(
                        request,
                        await self._plan_controller.check_post_process_exit(
                            request,
                            agent,
                        ),
                        events=events,
                        handler=on_control_event,
                    )
            except BaseException as exc:  # preserve execution/cancellation below
                plan_error = exc
            finally:
                if admission_started and self._admission_controller is not None:
                    try:
                        await self._admission_controller.end_user(
                            request.session_id or "default"
                        )
                    except BaseException as exc:
                        admission_error = exc
                if foreground_started:
                    try:
                        await manager.end_foreground_chat()
                    except BaseException as exc:
                        end_error = exc
                if activity_execution_started:
                    self._record_session_execution_finished(
                        request,
                        succeeded=activity_execution_succeeded,
                    )
                if request.req_method == ReqMethod.CHAT_SEND and eval_sessions.contains(request.session_id):
                    await self._release_evaluation_turn(agent, request.session_id)

            primary_error: BaseException | None = cancellation or execution_error
            if primary_error is not None:
                self._log_suppressed_cleanup_error(
                    "plan post-processing",
                    plan_error,
                    primary_error,
                )
                self._log_suppressed_cleanup_error(
                    "chat admission cleanup",
                    admission_error,
                    primary_error,
                )
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    primary_error,
                )
            elif plan_error is not None:
                self._log_suppressed_cleanup_error(
                    "chat admission cleanup",
                    admission_error,
                    plan_error,
                )
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    plan_error,
                )
                raise plan_error
            elif admission_error is not None:
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    admission_error,
                )
                raise admission_error
            elif end_error is not None:
                raise end_error
        if cancellation is not None:
            raise cancellation
        from jiuwenswarm.server.runtime.session.session_receipts import publish_result, finish_request

        for event in events:
            await publish_result(request, event)
        finish_request(request)
        return events

    async def answer_interaction(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> list[RuntimeEvent]:
        """Answer a paused Runtime interaction through the existing Agent."""
        if request.req_method != ReqMethod.CHAT_ANSWER:
            raise ValueError("interaction answer must use ReqMethod.CHAT_ANSWER")
        invoke_kwargs: dict[str, Any] = {
            "trigger_hook": trigger_hook,
            "on_control_event": on_control_event,
        }
        owner = self._agent_execution_owner(request)
        if owner:
            invoke_kwargs["_agent_execution"] = owner
        return await self.invoke(request, **invoke_kwargs)

    async def answer_interaction_input(
        self,
        answer: InteractionAnswerInput,
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> list[RuntimeEvent]:
        """Answer either interaction protocol through one typed Runtime API."""
        from jiuwenswarm.runtime.interaction import InteractionAnswerInput

        if not isinstance(answer, InteractionAnswerInput):
            raise TypeError("answer must be an InteractionAnswerInput")
        await self.start()
        request = answer.to_agent_request()
        await self._require_owned_single_agent_session(request)
        if not answer.resumes_interrupted_turn:
            return await self.answer_interaction(
                request,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
            )
        stream_kwargs: dict[str, Any] = {
            "trigger_hook": trigger_hook,
            "on_control_event": on_control_event,
        }
        owner = self._agent_execution_owner(request)
        if owner:
            stream_kwargs["_agent_execution"] = owner
        return [event async for event in self.stream(request, **stream_kwargs)]

    async def stream_interaction_answer(
        self,
        answer: InteractionAnswerInput,
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> AsyncIterator[RuntimeEvent]:
        """Stream a typed answer without buffering a resumed Agent execution.

        A live output owner keeps the continuing answer on its original stream;
        this operation may then emit only an acknowledgement. Its EOF is not a
        declaration that the Session or the caller's overall run has finished.
        The compatibility list APIs and other Channel execution paths are
        intentionally unchanged.
        """
        from jiuwenswarm.runtime.interaction import InteractionAnswerInput

        if not isinstance(answer, InteractionAnswerInput):
            raise TypeError("answer must be an InteractionAnswerInput")
        await self.start()
        request = answer.to_agent_request()
        await self._require_owned_single_agent_session(request)
        if not answer.resumes_interrupted_turn:
            events = await self.answer_interaction(
                request,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
            )
            for event in events:
                yield event
            return
        execution_id = None

        def remember_execution(execution: SessionExecutionSnapshot) -> None:
            nonlocal execution_id
            execution_id = execution.execution_id

        if self.session_work_kind(request) is SessionWorkKind.CONTROL_INPUT and not (
            self._defer_stale_ask_user_to_chat(request)
        ):
            await self._ensure_session_registered(request)
            stream = self._released_after(request, self._session_coordinator.deliver_control_stream(
                request.session_id or "default",
                self._control_ids(request),
                lambda: self._stream_control_started(request),
                interaction_ids=interaction_ids,
                on_execution=remember_execution,
            ))
        else:
            stream = self.stream(
                request,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
                _agent_execution=self._agent_execution_owner(request),
            )
        async with aclosing(
            self._stream_with_runtime_context(stream, request=request)
        ) as events:
            async for event in events:
                if (
                    execution_id is not None and isinstance(event.payload, dict)
                    and event.event_type != "chat.moa_status"
                ):
                    event.payload["execution_id"] = execution_id
                yield event

    async def _stream_with_runtime_context(
        self,
        stream: AsyncIterator[RuntimeEvent],
        *,
        request: AgentRequest,
    ) -> AsyncIterator[RuntimeEvent]:
        """Bind only execution slices, never the caller's yield boundary."""
        from jiuwenswarm.runtime.context import (
            reset_runtime_context,
            set_runtime_context,
        )

        bound = await self._get_request_manager(request)
        try:
            while True:
                token = set_runtime_context(self, bound)
                try:
                    event = await anext(stream)
                except StopAsyncIteration:
                    return
                finally:
                    reset_runtime_context(token)
                yield event
        finally:
            token = set_runtime_context(self, bound)
            try:
                close_stream = getattr(stream, "aclose", None)
                if callable(close_stream):
                    await close_stream()
            finally:
                reset_runtime_context(token)

    async def run_heartbeat(
        self,
        request: AgentRequest,
        operation: Callable[[], Awaitable[None]],
        *,
        timeout_seconds: float,
    ) -> None:
        """Own one admitted Heartbeat, including its execution deadline.

        The Heartbeat scheduler retains trigger/claim persistence and admission.
        The coordinator adopts the caller task, so its exact cancellation and
        Session close also await the caller's durable run-finalization cleanup.
        Do not enter the chat lane or foreground admission: an arriving user
        must be able to preempt this background execution.
        """
        request = self.normalize_request(request)
        if not request.session_id:
            raise ValueError("heartbeat session_id is required")
        # Adopt before initialization. The callback's stream starts Runtime
        # under the Heartbeat deadline, keeping cold startup cancellable too.
        await self._ensure_session_registered(request)
        from jiuwenswarm.runtime.context import (
            reset_runtime_context,
            set_runtime_context,
        )

        manager = await self.resolve_manager(request)
        token = set_runtime_context(self, manager)
        try:
            deadline = asyncio.timeout(timeout_seconds)
            timeout_error = (
                f"heartbeat execution timed out after {timeout_seconds:g} seconds"
            )
            try:
                async with deadline:
                    if self._request_targets_team(request):
                        # The nested Runtime stream owns the single
                        # TEAM_BACKGROUND execution. Wrapping it in a generic
                        # HEARTBEAT execution here would create two owners for
                        # one product request; this scope owns only the deadline.
                        await operation()
                    else:
                        await self._session_coordinator.run_unary(
                            request.session_id,
                            request.request_id,
                            SessionWorkKind.HEARTBEAT,
                            operation,
                            channel_id=request.channel_id,
                            wait_for_terminal=True,
                            timeout_scope=deadline,
                            timeout_error=timeout_error,
                        )
            except TimeoutError as exc:
                if not deadline.expired():
                    raise
                raise TimeoutError(timeout_error) from exc
        finally:
            reset_runtime_context(token)

    async def stream(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
        background: bool = False,
        on_agent_ready: Callable[[Any], Any] | None = None,
        _agent_execution: RuntimeAgentExecution | None = None,
    ) -> AsyncIterator[RuntimeEvent]:
        """Execute one request and yield the shared Runtime event stream."""
        await self.start()

        async with self._tenant.scoped_manager(request) as manager:
            async with aclosing(self._stream_under_tenant(
                request,
                manager=manager,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
                background=background,
                on_agent_ready=on_agent_ready,
                _agent_execution=_agent_execution,
            )) as events:
                async for event in events:
                    if event.event_type == "chat.ask_user_question" and request.channel_id == "web":
                        from jiuwenswarm.server.web_approval import remember_for_stream

                        await remember_for_stream(request, event.payload, self._session_coordinator)
                    yield event

    async def _stream_under_tenant(
        self,
        request: AgentRequest,
        *,
        manager: AgentManager,
        trigger_hook: bool = True,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
        background: bool = False,
        on_agent_ready: Callable[[Any], Any] | None = None,
        _agent_execution: RuntimeAgentExecution | None = None,
    ) -> AsyncIterator[RuntimeEvent]:
        """Inner stream body；``manager`` 仅用于本层 set_runtime_context."""
        from jiuwenswarm.runtime.context import (
            reset_runtime_context,
            set_runtime_context,
        )

        request, metadata = await self._normalize_chat_after_claim(request)

        refusal = self._swarm_npc_chat_refusal(request, metadata)
        if refusal is not None:
            yield refusal
            return
        attachment_completion = self._non_team_attachment_completion(request)
        if attachment_completion is not None:
            yield attachment_completion
            return
        self._validate_permission_answer(request)
        self._validate_answer_source(request)
        is_session_input = self._is_session_input_request(request)
        is_team_session_message = (
            self._request_targets_team(request)
            and self._team_session_message_id(request) is not None
        )
        if is_session_input and not is_team_session_message:
            validate_session_input(request.params)
            if background:
                raise ValueError("session input must use foreground delivery")
            self._require_cross_session_input_admission(request)
            if not request.session_id or not self._is_single_agent_session_mode(
                request.params.get("mode"), work_mode=request.params.get("work_mode"),
            ):
                raise ValueError("session input requires a supported single-agent Session")
            snapshot = self._session_coordinator.snapshot_session(request.session_id)
            if snapshot is None:
                raise RuntimeStateError("session is not owned by this Runtime")
            if snapshot and snapshot.state in {RuntimeSessionState.CLOSED, RuntimeSessionState.QUIESCING}:
                raise RuntimeStateError("session is closing or closed")
        await self._restore_chat_send_equipment(request)
        work_kind = self.session_work_kind(request, background=background)
        cold_approval = False
        if (work_kind is SessionWorkKind.CONTROL_INPUT and request.channel_id == "web"
                and request.params.get("source") == "permission_interrupt"):
            from jiuwenswarm.server.web_approval import claim

            control_ids = self._control_ids(request)
            live = self._has_control_target(request.session_id, control_ids)
            local = None
            if live:
                local = self._session_coordinator.local_web_approval(request.session_id, control_ids[0])
            cold_approval = await asyncio.to_thread(claim, request, live=live, local=local)
        if work_kind is SessionWorkKind.CONTROL_INPUT and (
            cold_approval or self._defer_stale_ask_user_to_chat(request)
        ):
            work_kind = (
                SessionWorkKind.CHAT_STREAM
                if request.is_stream
                else SessionWorkKind.CHAT_UNARY
            )
        if "permission_selection" in (request.params or {}):
            raise ValueError("permission_control_required")
        if work_kind is SessionWorkKind.SESSION_INPUT:
            custom_answer = await self._free_text_as_custom_answer(request)
            if custom_answer is not None:
                request = custom_answer
                work_kind = SessionWorkKind.CONTROL_INPUT
        if work_kind is not None:
            await self._ensure_session_registered(request)
            if work_kind is SessionWorkKind.CONTROL_INPUT:
                # Stream Web answers while the resumed turn runs. Unary invoke
                # still buffers via _deliver_control; Heartbeat keeps that path.
                if (
                    request.params.get("source") in {
                        "ask_user_interrupt",
                        "confirm_interrupt",
                        "permission_interrupt",
                        CLIENT_TOOL_INTERRUPT_SOURCE,
                    }
                    and all(
                        self._session_coordinator.control_target_work_kind(
                            request.session_id or "default", control_id
                        ) is not SessionWorkKind.HEARTBEAT
                        for control_id in self._control_ids(request)
                    )
                ):
                    async with aclosing(self._stream_with_runtime_context(
                        self._stream_question_answer(
                            request, on_control_event=on_control_event,
                        ),
                        request=request,
                    )) as events:
                        async for event in events:
                            yield event
                    return
                # The resumed turn runs inside this await, before the loop
                # below binds the Runtime. Bind it here as ``invoke`` does so
                # the turn can reach host services such as Session messaging.
                # Use the tenant-scoped ``manager`` from the caller — AgentRuntime
                # no longer keeps a parallel ``_agent_manager`` attribute.
                token = set_runtime_context(self, manager)
                try:
                    events = await self._deliver_control(
                        request, on_control_event=on_control_event,
                    )
                finally:
                    reset_runtime_context(token)
                for event in events:
                    yield event
                return
            if work_kind is SessionWorkKind.SESSION_INPUT:
                self._require_cross_session_input_admission(request)

                async def idle_input():
                    from jiuwenswarm.runtime.events import RuntimeEvent

                    # Image supplements are validated against the active
                    # owner's tools and uploads. They must never bypass that
                    # path by becoming a new turn or receiving an early ACK.
                    if (
                        resolve_session_input_mode(request.params) is SessionInputMode.STEER
                        and request.params.get("media_items")
                    ):
                        raise SessionInputTargetError(
                            "image supplemental input requires an active execution; supplemental input was not sent"
                        )
                    self._require_cross_session_input_admission(request)
                    # Web stream clients need the idle disposition before ordinary output.
                    # Unary clients must retain their single final response.
                    if request.is_stream:
                        yield RuntimeEvent(
                            request_id=request.request_id,
                            channel_id=request.channel_id or "default",
                            session_id=request.session_id,
                            payload={
                                "event_type": "runtime.accepted",
                                "request_id": request.request_id,
                                "session_id": request.session_id,
                                "input_delivery": "chat",
                            },
                        )
                    if not request.is_stream:
                        for event in await self._invoke_started(
                            request, trigger_hook=trigger_hook, on_control_event=on_control_event,
                            agent_execution=_agent_execution,
                        ):
                            yield event
                    else:
                        async with aclosing(self._stream_started(
                            request, trigger_hook=trigger_hook, on_control_event=on_control_event,
                            background=background, on_agent_ready=on_agent_ready,
                            agent_execution=_agent_execution,
                        )) as events:
                            async for event in events:
                                yield event

                stream = self._session_coordinator.stream_session_input(
                    request.session_id,
                    request.request_id,
                    lambda owner_channel: self._stream_session_input_started(
                        request, owner_channel,
                    ),
                    idle_input,
                    interaction_ids=interaction_ids,
                    expected_execution_id=request.params.get("expected_execution_id"),
                )
            else:
                refusal = self._voice_task_card_refusal(request)
                if refusal:
                    for event in refusal:
                        yield event
                    return
                team_execution = work_kind in {
                    SessionWorkKind.TEAM_REQUEST,
                    SessionWorkKind.TEAM_CONTROL,
                    SessionWorkKind.TEAM_BACKGROUND,
                }
                if team_execution:
                    self._team_lifecycle()
                    details = TeamExecutionDetails(
                        observation_only=self._is_attach_only_request(request),
                        control_id=(
                            self._team_control_id(request)
                            if work_kind is SessionWorkKind.TEAM_CONTROL
                            else None
                        ),
                        background_trigger=self._team_background_trigger(request),
                        session_message_id=self._team_session_message_id(request),
                        waiter_kind=self._team_waiter_kind(
                            request,
                            work_kind=work_kind,
                            background=background,
                        ),
                    )
                    from jiuwenswarm.agents.harness.team import get_team_manager

                    team_manager = get_team_manager(request.channel_id)

                    def team_round_active(session_id: str, generation: int) -> bool:
                        del generation
                        return bool(team_manager.is_round_active(session_id))

                    def team_work_active(session_id: str, generation: int) -> bool:
                        return (
                            team_round_active(session_id, generation)
                            or team_manager.has_stream_task(
                                session_id, generation=generation,
                            )
                        )

                    async def team_operation(
                        context: TeamExecutionContext,
                    ) -> AsyncIterator[RuntimeEvent]:
                        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _discarded_team_permission_id

                        metadata = dict(request.metadata or {})
                        metadata[TEAM_EXECUTION_CONTEXT_METADATA_KEY] = context
                        contextual_request = replace(request, metadata=metadata)
                        async with aclosing(self._stream_started(
                            contextual_request, trigger_hook=trigger_hook,
                            on_control_event=on_control_event, background=background,
                            on_agent_ready=on_agent_ready, agent_execution=_agent_execution,
                        )) as events:
                            async for event in events:
                                discarded_id = _discarded_team_permission_id(event)
                                if discarded_id is not None:
                                    await self._release_unawaited_interactions(
                                        context.session.session_id, (discarded_id,),
                                    )
                                    continue
                                yield event

                    def terminal_error(event: RuntimeEvent) -> str | None:
                        from jiuwenswarm.runtime.events import TERMINAL_ERROR_EVENT_TYPES

                        # A persistent stream can also carry another request's events.
                        if event.request_id != request.request_id:
                            return None
                        if event.event_type in TERMINAL_ERROR_EVENT_TYPES:
                            return event.event_type
                        return None if event.ok else "unsuccessful_response"

                    stream = self._session_coordinator.run_team_stream(
                        request.session_id or "default",
                        request.request_id,
                        work_kind,
                        team_operation,
                        details=details,
                        interaction_ids=interaction_ids,
                        control_outcome=team_control_outcome,
                        terminal_error=(
                            terminal_error
                            if work_kind is SessionWorkKind.TEAM_REQUEST and not details.observation_only
                            else None
                        ),
                        channel_id=request.channel_id or "default",
                        permission_delivery=team_permission_delivery(request),
                        team_work_active=team_work_active,
                        team_round_active=team_round_active,
                    )
                else:
                    def operation() -> AsyncIterator[RuntimeEvent]:
                        return self._stream_started(
                            request,
                            trigger_hook=trigger_hook,
                            on_control_event=on_control_event,
                            background=background,
                            on_agent_ready=on_agent_ready,
                            agent_execution=_agent_execution,
                        )

                    stream = self._session_coordinator.run_stream(
                        request.session_id or "default",
                        request.request_id,
                        work_kind,
                        operation,
                        interaction_ids=interaction_ids,
                        channel_id=request.channel_id or "default",
                    )
        else:
            stream = self._stream_started(
                request,
                trigger_hook=trigger_hook,
                on_control_event=on_control_event,
                background=background,
                on_agent_ready=on_agent_ready,
                agent_execution=_agent_execution,
            )
        execution_id = None
        try:
            while True:
                # Never keep a ContextVar token across a yield boundary.  An
                # async generator may be finalized by another task/context;
                # resetting such a token there raises ValueError.  Each
                # execution slice still runs with the Runtime context, and
                # child tasks created by the agent inherit it normally.
                token = set_runtime_context(self, manager)
                try:
                    event = await anext(stream)
                except StopAsyncIteration:
                    return
                finally:
                    reset_runtime_context(token)
                if execution_id is None and work_kind is not None:
                    snapshot = self._session_coordinator.snapshot_session(request.session_id or "default")
                    executions = snapshot.executions if snapshot else ()
                    execution = next(
                        (item for item in reversed(executions) if item.request_id == request.request_id), None,
                    )
                    if execution is not None:
                        execution_id = (
                            execution.parent_execution_id
                            if execution.work_kind is SessionWorkKind.SESSION_INPUT
                            else execution.execution_id
                        )
                if (
                    execution_id is not None and isinstance(event.payload, dict)
                    and event.event_type != "chat.moa_status"
                ):
                    event.payload["execution_id"] = execution_id
                from jiuwenswarm.server.runtime.session.session_receipts import publish_result

                await publish_result(request, event)
                yield event
        finally:
            token = set_runtime_context(self, manager)
            try:
                if work_kind in {
                    SessionWorkKind.TEAM_REQUEST,
                    SessionWorkKind.TEAM_CONTROL,
                    SessionWorkKind.TEAM_BACKGROUND,
                }:
                    await self._remove_team_response_waiter(
                        request,
                        cause=ExecutionCancelCause.CONSUMER_CLOSED,
                    )
                await stream.aclose()
                if work_kind is SessionWorkKind.TEAM_CONTROL:
                    await self._release_unawaited_interactions(
                        request.session_id or "default", self._answered_interaction_ids(request),
                    )
                from jiuwenswarm.server.runtime.session.session_receipts import finish_request

                finish_request(request)
            finally:
                reset_runtime_context(token)

    @staticmethod
    async def _stream_with_chat_params(
        request: AgentRequest, stream: AsyncGenerator[RuntimeEvent, None],
    ) -> AsyncIterator[RuntimeEvent]:
        """Keep the request bound only while advancing or closing its producer."""
        snapshot = None
        try:
            while True:
                with chat_params_scope(snapshot):
                    try:
                        event = await anext(stream)
                    except StopAsyncIteration:
                        return
                    snapshot = current_chat_params.get()
                yield event
        finally:
            try:
                with chat_params_scope(snapshot):
                    await stream.aclose()
            finally:
                release_chat_params(request)

    def _stream_started(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None,
        background: bool,
        on_agent_ready: Callable[[Any], Any] | None,
        agent_execution: RuntimeAgentExecution | None,
    ) -> AsyncIterator[RuntimeEvent]:
        stream = self._stream_prepared(
            request, trigger_hook=trigger_hook, on_control_event=on_control_event,
            background=background, on_agent_ready=on_agent_ready,
            agent_execution=agent_execution,
        )
        return self._stream_with_chat_params(request, stream)

    async def _stream_prepared(
        self,
        request: AgentRequest,
        *,
        trigger_hook: bool,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None,
        background: bool,
        on_agent_ready: Callable[[Any], Any] | None,
        agent_execution: RuntimeAgentExecution | None,
    ) -> AsyncGenerator[RuntimeEvent, None]:
        from jiuwenswarm.runtime.events import RuntimeEvent

        refusal, recheck_team_plan = await self._prepare_team_plan_chat(
            request, self.session_work_kind(request, background=background),
        )
        if refusal is not None:
            yield refusal
            return

        manager = await self._get_request_manager(request)
        if trigger_hook:
            await self._trigger_before_chat_request_hook(request)
        if not background:
            params_refusal = await self._prepare_chat_params(request)
            if params_refusal is not None:
                yield params_refusal
                return
        from jiuwenswarm.server.runtime.session.session_receipts import prepare_request

        prepare_request(request)
        channel_id = request.channel_id or "default"
        is_chat_turn = request.req_method in self._chat_turn_methods()
        foreground = is_chat_turn and not background
        activity_participants = (
            self._participant_registry.snapshot_activity() if foreground else ()
        )
        activity_execution_started = False
        activity_execution_succeeded = False
        admitted = (
            (is_chat_turn or self._starts_goal(request))
            and not background
            and not self._request_targets_team(request)
        )
        interrupt_resume = self._is_interrupt_resume_request(request)
        interaction_answer = (
            interrupt_resume or request.req_method == ReqMethod.CHAT_ANSWER
        )
        if admitted and interrupt_resume:
            admitted = self._should_admit_interrupt_resume(request)
        foreground_started = False
        admission_started = False
        agent: Any = None
        readonly_session = self._is_readonly_session_request(request)
        stateless = self._is_stateless_method_request(request)
        error: Exception | None = None
        cancellation: asyncio.CancelledError | None = None
        generator_exit: GeneratorExit | None = None
        plan_state_ready = False
        supersede_attempted = False
        mailbox_turn = background and isinstance(
            (request.params or {}).get(SESSION_MESSAGE_INTERNAL_KEY), dict
        )
        pending_mailbox_interactions: set[str] = set()

        async def mark_interaction(event: RuntimeEvent) -> None:
            await self._mark_pending_interaction(event)
            if mailbox_turn:
                pending_mailbox_interactions.update(interaction_ids(event))

        try:
            if activity_participants:
                activity_execution_started = (
                    await self._record_session_execution_started(
                        request,
                        participants=activity_participants,
                    )
                )
            if foreground:
                await manager.begin_foreground_chat()
                foreground_started = True
            if admitted and self._admission_controller is not None:
                await self._admission_controller.begin_user(
                    request.session_id or "default"
                )
                admission_started = True
            if interaction_answer:
                if self.session_work_kind(request) is not SessionWorkKind.TEAM_CONTROL:
                    await self._clear_answered_interactions(request)
            else:
                await self._drop_superseded_interactions(request)
            if stateless:
                agent = await self._get_stateless_agent(channel_id)
            else:
                prepare_kwargs: dict[str, Any] = {
                    "sync_metadata": not readonly_session
                }
                if agent_execution is not None:
                    prepare_kwargs["agent_execution"] = agent_execution
                if recheck_team_plan is not None:
                    prepare_kwargs["recheck_team_plan"] = recheck_team_plan
                mode, sub_mode, agent = await self._prepare_chat_turn(
                    request,
                    channel_id,
                    **prepare_kwargs,
                )
                self._session_coordinator.bind_agent(
                    request.session_id or "default", request.request_id, agent,
                )
                if not readonly_session and channel_id != "ag-ui":
                    plan_result = await self._plan_controller.ensure_state(
                        request,
                        mode,
                        sub_mode,
                        agent,
                    )
                    plan_state_ready = True
                    control_events = self._control_events(request, plan_result.events)
                    if on_control_event is not None:
                        for event in control_events:
                            await mark_interaction(event)
                            await on_control_event(event)
                    else:
                        for event in control_events:
                            await mark_interaction(event)
                            yield event
            if on_agent_ready is not None:
                ready_result = on_agent_ready(agent)
                if inspect.isawaitable(ready_result):
                    await ready_result
            managed_heartbeat = (
                background
                and not mailbox_turn
                and self._is_single_agent_session_mode(
                    (request.params or {}).get("mode"),
                    work_mode=(request.params or {}).get("work_mode"),
                )
            )
            from jiuwenswarm.runtime.background_notifications import background_output_dispatcher

            response_stream = agent.process_message_stream(request)
            background_token = background_output_dispatcher.set(
                getattr(self, "background_notification_dispatcher", None),
            )
            try:
                async for chunk in response_stream:
                    event = RuntimeEvent.from_agent_message(
                        chunk,
                        request_id=request.request_id,
                        channel_id=channel_id,
                        session_id=request.session_id,
                        default_agent_ref=request.agent_ref,
                    )
                    # A Heartbeat owns the entire callback, rather than this
                    # nested output stream. Single-agent interaction answers
                    # must still find its execution before the stream ends.
                    if managed_heartbeat:
                        def remember_heartbeat(execution: SessionExecutionSnapshot) -> None:
                            if isinstance(event.payload, dict):
                                event.payload["execution_id"] = execution.execution_id

                        control_ids = interaction_ids(event)
                        if (
                            control_ids
                            and not self._session_coordinator.record_interaction(
                                request.session_id or "default",
                                request.request_id,
                                control_ids,
                                on_execution=remember_heartbeat,
                            )
                        ):
                            # No live Heartbeat execution owns this question, so
                            # nobody will ever answer it. Say why it vanished
                            # instead of dropping it silently.
                            logger.warning(
                                "[Runtime] dropping heartbeat interaction with no "
                                "live execution: session_id=%s request_id=%s "
                                "control_ids=%s",
                                request.session_id or "default",
                                request.request_id,
                                sorted(control_ids),
                            )
                            continue
                    else:
                        await mark_interaction(event)
                    if (
                        admission_started
                        and not supersede_attempted
                        and self._event_confirms_user_turn(event)
                    ):
                        supersede_attempted = True
                        await self._supersede_bypassed_session_messages(request)
                    yield event
                activity_execution_succeeded = True
            finally:
                try:
                    close_stream = getattr(response_stream, "aclose", None)
                    if callable(close_stream):
                        await close_stream()
                finally:
                    try:
                        background_output_dispatcher.reset(background_token)
                    except ValueError:
                        # A server-side stream closer can own a different Context.
                        background_output_dispatcher.set(None)
        except GeneratorExit as exc:
            generator_exit = exc
            raise
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception as exc:  # noqa: BLE001
            error = exc
        finally:
            plan_error: BaseException | None = None
            admission_error: BaseException | None = None
            end_error: BaseException | None = None
            try:
                if plan_state_ready:
                    control_events = self._control_events(
                        request,
                        await self._plan_controller.check_post_process_exit(
                            request,
                            agent,
                        ),
                    )
                    if on_control_event is not None:
                        for event in control_events:
                            await mark_interaction(event)
                            await on_control_event(event)
                    elif generator_exit is None:
                        for event in control_events:
                            await mark_interaction(event)
                            yield event
            except BaseException as exc:  # preserve execution/cancellation below
                plan_error = exc
            finally:
                if admission_started and self._admission_controller is not None:
                    try:
                        await self._admission_controller.end_user(
                            request.session_id or "default"
                        )
                    except BaseException as exc:
                        admission_error = exc
                if foreground_started:
                    try:
                        await manager.end_foreground_chat()
                    except BaseException as exc:
                        end_error = exc
                if activity_execution_started:
                    self._record_session_execution_finished(
                        request,
                        succeeded=activity_execution_succeeded,
                    )
                if request.req_method == ReqMethod.CHAT_SEND and eval_sessions.contains(request.session_id):
                    await self._release_evaluation_turn(agent, request.session_id)

            if mailbox_turn and (
                not activity_execution_succeeded or plan_error is not None
            ):
                for control_id in pending_mailbox_interactions:
                    await self._clear_pending_interaction(
                        request.session_id or "default", control_id
                    )

            primary_error: BaseException | None = (
                generator_exit or cancellation or error
            )
            if primary_error is not None:
                self._log_suppressed_cleanup_error(
                    "plan post-processing",
                    plan_error,
                    primary_error,
                )
                self._log_suppressed_cleanup_error(
                    "chat admission cleanup",
                    admission_error,
                    primary_error,
                )
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    primary_error,
                )
            elif plan_error is not None:
                self._log_suppressed_cleanup_error(
                    "chat admission cleanup",
                    admission_error,
                    plan_error,
                )
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    plan_error,
                )
                raise plan_error
            elif admission_error is not None:
                self._log_suppressed_cleanup_error(
                    "foreground cleanup",
                    end_error,
                    admission_error,
                )
                raise admission_error
            elif end_error is not None:
                raise end_error
        if cancellation is not None:
            raise cancellation
        if isinstance(error, PermissionCardExpiredError):
            raise error
        if error is not None:
            yield RuntimeEvent.error(
                request_id=request.request_id,
                channel_id=channel_id,
                session_id=request.session_id,
                error=error,
                metadata=request.metadata,
            )

    def _stream_session_input_started(
        self, request: AgentRequest, owner_channel: str,
    ) -> AsyncIterator[RuntimeEvent]:
        stream = self._stream_session_input_prepared(request, owner_channel)
        return self._stream_with_chat_params(request, stream)

    async def _stream_session_input_prepared(
        self,
        request: AgentRequest,
        owner_channel: str,
    ) -> AsyncGenerator[RuntimeEvent, None]:
        """Borrow the actual owner; an ingress channel is not an Agent identity."""
        from jiuwenswarm.runtime.events import RuntimeEvent
        from jiuwenswarm.runtime.session_input import SessionInputRejectedError

        refusal = await self._prepare_chat_params(request)
        if refusal is not None:
            yield refusal
            return
        if request.params.get("permission_selection") is not None:
            raise SessionInputRejectedError("permission_session_busy:retry_after_settlement")
        manager = await self._get_request_manager(request)
        lookup = getattr(manager, "get_agent_for_session_nowait", None)
        agent = lookup(owner_channel, request.session_id) if callable(lookup) else None
        if agent is None:
            raise SessionInputRejectedError(f"session has no active agent: {request.session_id}")
        deliver = getattr(agent, "deliver_session_input", None)
        if not callable(deliver):
            raise SessionInputRejectedError("active agent does not support supplemental input")
        async with aclosing(deliver(request)) as stream:
            async for chunk in stream:
                event = RuntimeEvent.from_agent_message(
                    chunk, request_id=request.request_id, channel_id=request.channel_id,
                    session_id=request.session_id, default_agent_ref=request.agent_ref,
                )
                await self._mark_pending_interaction(event)
                yield event

    async def _stream_question_answer(
        self,
        request: AgentRequest,
        *,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> AsyncIterator[RuntimeEvent]:
        """Stream ask_user / confirm / permission / client tool answers under control admission.

        The unary control API deliberately collects a complete turn. WebSocket
        chat.send / chat.user_answer resumes must instead expose each event
        while the turn runs (including permission_interrupt). Heartbeat
        controls retain their existing owner and completion policy.
        """
        session_id = request.session_id or "default"
        begin_control = getattr(self._admission_controller, "begin_control", None)
        end_control = getattr(self._admission_controller, "end_control", None)
        admitted = callable(begin_control) and callable(end_control)
        if admitted:
            await begin_control(session_id)
        execution_id = None

        def remember_execution(execution: SessionExecutionSnapshot) -> None:
            nonlocal execution_id
            execution_id = execution.execution_id

        try:
            stream = self._released_after(request, self._session_coordinator.deliver_control_stream(
                session_id,
                self._control_ids(request),
                lambda: self._stream_control_started(request),
                interaction_ids=interaction_ids,
                on_execution=remember_execution,
            ))
            with _client_tool_answer_mismatch(request):
                async with aclosing(stream):
                    async for event in stream:
                        if (
                            execution_id is not None and isinstance(event.payload, dict)
                            and event.event_type != "chat.moa_status"
                        ):
                            event.payload["execution_id"] = execution_id
                        if on_control_event is not None and self._is_permission_control_ack(request, event):
                            await on_control_event(event)
                        else:
                            yield event
        finally:
            if admitted:
                await end_control(session_id)

    async def _deliver_control(
        self,
        request: AgentRequest,
        *,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
    ) -> list[RuntimeEvent]:
        """Resume existing work while keeping later Heartbeats out."""
        session_id = request.session_id or "default"
        control_ids = self._control_ids(request)
        heartbeat_control = any(
            self._session_coordinator.control_target_work_kind(session_id, control_id)
            is SessionWorkKind.HEARTBEAT
            for control_id in control_ids
        )
        begin_control = getattr(self._admission_controller, "begin_control", None)
        end_control = getattr(self._admission_controller, "end_control", None)
        admitted = callable(begin_control) and callable(end_control)
        if admitted:
            await begin_control(session_id)
        cleared: list[str] = []
        paused = self.resumed_interactions(request)
        execution_id = None

        def remember_execution(execution: SessionExecutionSnapshot) -> None:
            nonlocal execution_id
            # Unary Heartbeat continuations hand their controls back to the
            # live root instead of retaining this control child as the owner.
            while heartbeat_control and execution.work_kind is not SessionWorkKind.HEARTBEAT:
                parent = self._session_coordinator.get_execution(execution.parent_execution_id or "")
                if parent is None or parent.generation != execution.generation or parent.session_id != session_id:
                    return
                execution = parent
            execution_id = execution.execution_id

        try:
            with _client_tool_answer_mismatch(request):
                events = await self._session_coordinator.deliver_control(
                    session_id,
                    control_ids,
                    lambda: self._deliver_control_started(
                        request, on_control_event=on_control_event, cleared=cleared,
                    ),
                    interaction_ids=asked_interaction_ids,
                    on_execution=remember_execution,
                )
                for event in events:
                    if (
                        execution_id is not None and isinstance(event.payload, dict)
                        and event.event_type != "chat.moa_status"
                    ):
                        event.payload["execution_id"] = execution_id
            if not heartbeat_control:
                for event in events:
                    if self._has_control_target(session_id, tuple(interaction_ids(event))):
                        await self._mark_pending_interaction(event)
                await self._release_unawaited_interactions(session_id, paused)
            return events
        except BaseException:
            if not heartbeat_control and self._has_control_target(session_id, control_ids):
                await self._restore_answered_interactions(session_id, cleared)
            raise
        finally:
            if admitted:
                await end_control(session_id)

    def _moa_control_execution_id(self, request: AgentRequest) -> str | None:
        """Resolve an admitted control's original execution for MoA notices."""
        session_id = request.session_id or "default"
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is None or snapshot.session_id != session_id:
            return None
        control_ids = self._control_ids(request)
        candidates = []
        for execution in snapshot.executions:
            if execution.session_id != session_id or execution.generation != snapshot.generation:
                continue
            if (
                execution.work_kind is not SessionWorkKind.CONTROL_INPUT
                or execution.state is not SessionExecutionState.RUNNING
            ):
                continue
            if execution.request_id in control_ids:
                candidates.append(execution)
        if len(candidates) != 1 or not candidates[0].parent_execution_id:
            return None
        execution = candidates[0]
        by_id = {item.execution_id: item for item in snapshot.executions}
        visited: set[str] = set()
        while execution.parent_execution_id:
            if execution.execution_id in visited:
                return None
            visited.add(execution.execution_id)
            parent = by_id.get(execution.parent_execution_id)
            if (
                parent is None
                or parent.session_id != session_id
                or parent.generation != snapshot.generation
            ):
                return None
            execution = parent
        return execution.execution_id

    @staticmethod
    def _bind_moa_control_execution(event: RuntimeEvent, execution_id: str | None) -> None:
        """Backfill only unbound MoA notices without changing other events."""
        if event.event_type != "chat.moa_status" or execution_id is None:
            return
        current = event.payload.get("execution_id")
        if not isinstance(current, str) or not current.strip():
            event.payload["execution_id"] = execution_id

    async def _deliver_control_started(
        self,
        request: AgentRequest,
        *,
        on_control_event: Callable[[RuntimeEvent], Awaitable[None]] | None = None,
        cleared: list[str],
    ) -> list[RuntimeEvent]:
        """Inject control input without opening another Session work turn."""
        from jiuwenswarm.runtime.events import RuntimeEvent

        manager = await self._get_request_manager(request)
        channel_id = request.channel_id or "default"
        moa_execution_id = self._moa_control_execution_id(request)
        agent = self._control_agent(request, manager)
        deliver = getattr(agent, "deliver_control_input", None)
        if not callable(deliver):
            raise RuntimeError("active agent does not accept control input")
        cleared.extend(await self._clear_answered_interactions(request))
        events: list[RuntimeEvent] = []
        response_stream = deliver(request)
        try:
            async for chunk in response_stream:
                event = RuntimeEvent.from_agent_message(
                    chunk,
                    request_id=request.request_id,
                    channel_id=channel_id,
                    session_id=request.session_id,
                    default_agent_ref=request.agent_ref,
                )
                self._bind_moa_control_execution(event, moa_execution_id)
                if on_control_event is not None and self._is_permission_control_ack(request, event):
                    await on_control_event(event)
                else:
                    events.append(event)
        finally:
            close_stream = getattr(response_stream, "aclose", None)
            if callable(close_stream):
                await close_stream()
        return events

    @staticmethod
    def _is_permission_control_ack(request: AgentRequest, event: RuntimeEvent) -> bool:
        params = request.params if isinstance(request.params, dict) else {}
        answers = params.get("answers")
        card_id = (
            answers[0].get("card_id")
            if isinstance(answers, list) and len(answers) == 1
            and isinstance(answers[0], dict) else None
        )
        # This selects transport timing, not permission. Only the adapter's
        # actual handoff acknowledgement can settle the submitted answer.
        return (
            params.get("source") == "permission_interrupt"
            and isinstance(card_id, str) and 0 < len(card_id.strip()) <= 512
            and event.event_type == "runtime.accepted"
            and event.request_id == request.request_id
            and event.session_id == request.session_id
            and event.payload.get("request_id") == request.request_id
            and event.payload.get("session_id", event.session_id) == request.session_id
        )

    def _borrow_paused_agent(
        self, session_id: str, control_ids: tuple[str, ...], managers: Iterable[AgentManager]
    ) -> Any:
        agent = self._session_coordinator.control_target_agent(session_id, control_ids)
        if agent is None:
            return None
        for manager in managers:
            borrowed = manager.borrow_agent_nowait(agent)
            if borrowed is not None:
                return borrowed
        return None

    def _control_agent(self, request: AgentRequest, manager: AgentManager) -> Any:
        """Borrow the agent the paused execution ran on, though its Session was evicted from it since."""
        session_id = request.session_id or "default"
        agent = self._borrow_paused_agent(session_id, self._control_ids(request), (manager,))
        if agent is None:
            raise RuntimeError(f"session has no active agent: {session_id}")
        return agent

    async def _released_after(
        self, request: AgentRequest, stream: AsyncIterator[RuntimeEvent]
    ) -> AsyncIterator[RuntimeEvent]:
        """Relay a delivered answer, then release the questions of its pause nobody waits on any more."""
        paused = self.resumed_interactions(request)
        session_id = request.session_id or "default"
        try:
            async with aclosing(stream):
                async for event in stream:
                    yield event
        except BaseException:
            for control_id in self._control_ids(request):
                if self._session_coordinator.has_control_target(session_id, control_id):
                    await self._mark_pending_interaction_id(session_id, control_id)
            raise
        await self._release_unawaited_interactions(session_id, paused)

    async def _stream_control_started(
        self,
        request: AgentRequest,
    ) -> AsyncIterator[RuntimeEvent]:
        """Deliver to the active Agent while forwarding each observation."""
        from jiuwenswarm.runtime.events import RuntimeEvent

        manager = await self._get_request_manager(request)
        channel_id = request.channel_id or "default"
        session_id = request.session_id or "default"
        moa_execution_id = self._moa_control_execution_id(request)
        agent = self._control_agent(request, manager)
        deliver = getattr(agent, "deliver_control_input", None)
        if not callable(deliver):
            raise RuntimeError("active agent does not accept control input")
        cleared = await self._clear_answered_interactions(request)
        response_stream = deliver(request)
        try:
            async for chunk in response_stream:
                event = RuntimeEvent.from_agent_message(
                    chunk,
                    request_id=request.request_id,
                    channel_id=channel_id,
                    session_id=request.session_id,
                    default_agent_ref=request.agent_ref,
                )
                self._bind_moa_control_execution(event, moa_execution_id)
                await self._mark_pending_interaction(event)
                yield event
        except BaseException:
            if self._has_control_target(session_id, self._control_ids(request)):
                await self._restore_answered_interactions(session_id, cleared)
            raise
        finally:
            close_stream = getattr(response_stream, "aclose", None)
            if callable(close_stream):
                await close_stream()

    @staticmethod
    async def _release_evaluation_turn(agent: Any, session_id: str) -> None:
        try:
            if agent is not None:
                await agent.cleanup_session_runtime(session_id)
        except Exception:
            logger.warning("Failed to release evaluation session %s", session_id, exc_info=True)
        finally:
            eval_sessions.release(session_id, remember=True)

    async def cleanup_session(
        self,
        *,
        channel_id: str,
        session_id: str,
        reset_plan_state: bool = True,
        request: AgentRequest | None = None,
        end_reason: SessionRunEndReason = SessionRunEndReason.OTHER,
    ) -> bool:
        """Release in-memory resources owned by one Runtime session.

        Session cleanup only touches the manager that already exists from
        ``__init__``.  Keep it available while the first ``start`` is still in
        progress so an AgentServer disconnect never has to bypass this public
        API or start new Runtime dependencies merely to release stale state.

        ``reset_plan_state=False`` supports the existing transactional
        ``session.delete`` flow: Runtime work is drained first, while plan
        state remains available for rollback until all downstream deletion
        steps have committed.  Ordinary disconnect and process-CLI cleanup use
        the default and release both resources together.
        """
        reason = SessionRunEndReason(end_reason)
        lock = self._session_runtime_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            return await self._cleanup_session_run(
                channel_id=channel_id, session_id=session_id,
                reset_plan_state=reset_plan_state, reason=reason, request=request,
            )

    async def _cleanup_session_run(
        self,
        *,
        channel_id: str,
        session_id: str,
        reset_plan_state: bool,
        reason: SessionRunEndReason,
        request: AgentRequest | None,
    ) -> bool:
        """Keep a resumed generation out until old-run cleanup finishes."""
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        if self._owns_session(session_id):
            result = await self._session_coordinator.close_session(session_id)
            if result.timed_out:
                raise SessionCloseTimeoutError(session_id, result.timed_out)
        await self._notify_session_run_end(session_id, reason=reason)
        if request is not None:
            managers = [await self.resolve_manager(request)]
        else:
            # 无请求时扫池，避免 delete 等路径漏掉非默认租户。
            managers = list(self._tenant.iter_managers_for_host_event()) or [
                self.agent_manager
            ]
        cleaned = False
        for manager in managers:
            cleaned = bool(
                await manager.cleanup_session_runtime(
                    channel_id=channel_id,
                    session_id=session_id,
                )
            ) or cleaned
        await self._forget_agent_execution_owner(
            channel_id=channel_id,
            session_id=session_id,
        )
        if reset_plan_state:
            eval_sessions.release(session_id, remember=True)
            self._plan_controller.reset_session(session_id)
        return cleaned

    async def _notify_session_run_end(
        self,
        session_id: str,
        *,
        reason: SessionRunEndReason,
    ) -> None:
        """Join the single notification attempt for a closed session generation."""
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is None or snapshot.state is not RuntimeSessionState.CLOSED:
            return
        ending = self._session_run_end_tasks.get(session_id)
        if ending is None or ending[0] != snapshot.generation:
            target = self._participant_registry.target(session_id)
            if target is None:
                team = any(execution.team for execution in snapshot.executions)
                target = SessionLifecycleTarget(
                    LifecycleSessionDescriptor(
                        session_id=session_id, channel_id=snapshot.channel_id,
                        mode="team" if team else "agent", work_mode="",
                    ),
                    SessionKind.TEAM if team else SessionKind.AGENT,
                )
            event = SessionRunEndEvent(target, snapshot.generation, reason)
            task = asyncio.create_task(self._dispatch_session_run_end(event), name="runtime-session-run-end")
            ending = (snapshot.generation, task)
            self._session_run_end_tasks[session_id] = ending
        elif ending[1].done():
            # Cancellation ends this attempt too. A later cleanup must still
            # release resources without replaying or re-raising that attempt.
            return
        try:
            await asyncio.shield(ending[1])
        except asyncio.CancelledError:
            ending[1].cancel()
            raise

    async def _dispatch_session_run_end(self, event: SessionRunEndEvent) -> None:
        """Observe a real run end without giving observers ownership of release."""
        for participant in self._participant_registry.snapshot_run_end():
            try:
                await participant.session_run_ended(event)
            except Exception as exc:
                logger.warning("Runtime session run-end participant failed: %s", exc, exc_info=True)

    def begin_chat_request(self, session_id: str, request_id: str) -> None:
        self._pending_chat_requests.setdefault(session_id, set()).add(request_id)

    def end_chat_request(self, session_id: str, request_id: str) -> None:
        requests = self._pending_chat_requests.get(session_id)
        if requests is None:
            return
        requests.discard(request_id)
        if not requests:
            self._pending_chat_requests.pop(session_id, None)

    def _team_plan_generation(self, session_id: str) -> int | None:
        snapshot = self._session_coordinator.snapshot_session(session_id)
        return snapshot.generation if snapshot is not None else None

    async def prepare_team_plan_switch(
        self, *, session_id: str, target_mode: str, channel_id: str, user_id: str,
    ) -> tuple[str, Callable[[], None]] | None:
        """Carry the original creator across the asynchronous Team Plan admission check."""
        from jiuwenswarm.enterprise.edition import is_enterprise
        from jiuwenswarm.runtime.team_plan_admission import TeamPlanAdmissionError, prepare_team_plan_admission
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
            mode_switch_channel_owns,
            normalize_switchable_session_mode,
            session_mode_switch_blocker,
        )

        if (not is_team_plan_mode(target_mode)
                or normalize_switchable_session_mode(target_mode) != target_mode or is_enterprise()):
            return None  # switch_session_mode owns the existing input checks.
        metadata = get_session_metadata(session_id, cache_bust=True, enable_writeback=False)
        if not metadata or not mode_switch_channel_owns(metadata, channel_id):
            return None
        if normalize_switchable_session_mode(metadata.get("mode")) == target_mode:
            return None
        if session_mode_switch_blocker(metadata) is not None or self._session_mode_switch_busy_reason(session_id):
            return None
        initial_creator = str(metadata.get("user_id") or "").strip()
        try:
            recheck = await prepare_team_plan_admission(session_id, lambda: self._team_plan_generation(session_id))
            return initial_creator, recheck
        except TeamPlanAdmissionError as exc:
            raise SessionModeSwitchError(str(exc), code="MODE_CONFLICT") from exc

    async def control_session_permission(self, request: AgentRequest, *, commit: bool) -> dict[str, Any]:
        """Read or CAS the Host session selection without running chat or installing rails."""
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.common.permission_mode import (
            PERMISSION_PROFILES,
            permission_profile,
            read_permission_selection,
        )
        from jiuwenswarm.enterprise import is_enterprise
        from jiuwenswarm.server.runtime.session import lifecycle as lc
        from jiuwenswarm.server.runtime.session.session_metadata import (
            commit_session_permission_selection,
            get_session_metadata,
            mode_switch_channel_owns,
            mode_switch_metadata_matches,
            session_mode_switch_blocker,
        )

        sid, params = request.session_id, request.params or {}
        if is_enterprise() or request.channel_id != "web":
            raise SessionModeSwitchError("permission control unavailable", code="BAD_REQUEST")
        metadata = get_session_metadata(sid, cache_bust=True, enable_writeback=False)
        if not metadata or not mode_switch_channel_owns(metadata, request.channel_id):
            raise SessionModeSwitchError("session not found", code="NOT_FOUND")

        def team_permission_locked(record: dict[str, Any]) -> bool:
            # Switching an empty app editor to Team precedes its first team build.
            if record.get("team_name"):
                return True
            if not is_team_mode(record.get("mode")):
                return False
            selection = read_permission_selection(record)
            return (
                record.get("message_count") != 0
                or bool(selection and selection.get("bound_team_name"))
                or session_mode_switch_blocker(record) is not None
            )

        locked = team_permission_locked(metadata)
        if locked and commit:
            raise SessionModeSwitchError("Team permission selection is read-only", code="BAD_REQUEST")
        if locked:
            from jiuwenswarm.common.team_runtime_registry import (
                get_existing_team_manager,
            )
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                resolve_team_permission_selection,
            )

            try:
                await resolve_team_permission_selection(sid, get_existing_team_manager())
            except (TypeError, ValueError, RuntimeError) as exc:
                return {"permission_selection": read_permission_selection(metadata), "ready": False,
                        "read_only": True, "reason": str(exc)}
            metadata = get_session_metadata(sid, cache_bust=True, enable_writeback=False)
            selected = read_permission_selection(metadata)
            ready = bool(metadata.get("team_name") and selected
                         and selected.get("bound_team_name") == metadata["team_name"])
            return {"permission_selection": selected, "ready": ready, "read_only": True,
                    "reason": None if ready else "team_not_bound"}
        # Personal Web shares permission controls. Only guard against a change of creator while waiting.
        initial_creator = str(metadata.get("user_id") or "").strip()
        manager = await self._get_request_manager(request)
        live = manager.get_session_permission_status(request.channel_id, sid)
        if live and live["isolated"]:
            raise SessionModeSwitchError("permission_session_isolated", code="BAD_REQUEST")
        with lc.resource_lock("project", lc.project_id_for(metadata)), lc.resource_lock("session", sid):
            lc.write_guard(sid, None)
            current = lc.raw_metadata(sid)
            if not current or not mode_switch_metadata_matches(
                current, channel_id=request.channel_id, expected_creator=initial_creator,
            ):
                raise SessionModeSwitchError("session not found", code="NOT_FOUND")
            if team_permission_locked(current) or current.get("mode") != metadata.get("mode"):
                raise SessionModeSwitchError("session route changed", code="PERMISSION_CONFLICT")
            selected = read_permission_selection(current)
            if commit:
                if session_mode_switch_blocker(current) is not None:
                    raise SessionModeSwitchError("permission selection unavailable", code="BAD_REQUEST")
                profile, revision = params.get("profile"), params.get("revision")
                if not isinstance(profile, str) or profile not in PERMISSION_PROFILES:
                    raise SessionModeSwitchError("invalid profile", code="BAD_REQUEST")
                expected = selected["revision"] if selected else None
                if isinstance(revision, bool) or revision != expected:
                    raise SessionModeSwitchError("selection changed", code="PERMISSION_CONFLICT")
                lc.assert_runtime_owner(sid)
                if self._session_mode_switch_busy_reason(sid) or (live and live["busy"]):
                    raise SessionModeSwitchError("session is busy", code="SESSION_BUSY")
                selected = commit_session_permission_selection(sid, profile, selected, current)
            elif selected is None:
                lc.assert_runtime_owner(sid)
                profile = live["profile"] if live else permission_profile(get_config().get("permissions"))
                selected = commit_session_permission_selection(sid, profile, None, current)
        return {"permission_selection": selected, "ready": True, "read_only": False}

    def switch_session_mode(
        self,
        *,
        session_id: str,
        target_mode: str,
        expected_mode: str | None,
        channel_id: str,
        user_id: str,
        recheck_team_plan: tuple[str, Callable[[], None]] | None = None,
    ) -> dict[str, Any]:
        """Synchronously commit a Session route while retaining project ownership."""
        from jiuwenswarm.enterprise.edition import is_enterprise
        from jiuwenswarm.runtime.team_plan_admission import TeamPlanAdmissionError
        from jiuwenswarm.server.runtime.session.session_history import (
            append_session_mode_changed,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import (
            SessionModeBusyError,
            SessionModeConflictError,
            compare_and_set_session_mode,
            get_session_metadata,
            mode_switch_channel_owns,
            normalize_switchable_session_mode,
            session_mode_switch_blocker,
        )

        if normalize_switchable_session_mode(target_mode) != target_mode:
            raise SessionModeSwitchError("unsupported mode", code="BAD_REQUEST")
        if is_enterprise():
            # The enterprise Web UI fixes the mode once a conversation has messages and
            # never sends mode.set; refuse it here so the rule does not rest on the client.
            raise SessionModeSwitchError("enterprise edition sessions cannot switch mode", code="BAD_REQUEST")
        metadata = get_session_metadata(
            session_id, cache_bust=True, enable_writeback=False,
        )
        if not metadata or not mode_switch_channel_owns(metadata, channel_id):
            raise SessionModeSwitchError("session not found", code="NOT_FOUND")
        initial_creator = str(metadata.get("user_id") or "").strip()
        recheck = None
        if recheck_team_plan is not None:
            prepared_creator, recheck = recheck_team_plan
            if initial_creator != prepared_creator:
                raise SessionModeSwitchError("session not found", code="NOT_FOUND")
        blocker = session_mode_switch_blocker(metadata)
        if blocker is not None:
            raise SessionModeSwitchError(blocker, code="BAD_REQUEST")
        already_current = normalize_switchable_session_mode(metadata.get("mode")) == target_mode
        busy_reason = None if already_current else self._session_mode_switch_busy_reason(session_id)
        if busy_reason is not None:
            # SESSION_BUSY alone cannot be diagnosed; name the signal that refused.
            logger.info(
                "Session mode switch refused as busy: session=%s target=%s reason=%s",
                session_id, target_mode, busy_reason,
            )
            raise SessionModeSwitchError("session is busy", code="SESSION_BUSY")
        try:
            previous_mode, written, changed = compare_and_set_session_mode(
                session_id, target_mode, expected_mode,
                channel_id=channel_id, expected_creator=initial_creator, recheck_team_plan=recheck,
            )
        except (SessionModeConflictError, TeamPlanAdmissionError) as exc:
            raise SessionModeSwitchError(str(exc), code="MODE_CONFLICT") from exc
        except SessionModeBusyError as exc:
            raise SessionModeSwitchError(str(exc), code="SESSION_BUSY") from exc
        except FileNotFoundError as exc:
            raise SessionModeSwitchError("session not found", code="NOT_FOUND") from exc
        if changed:
            try:
                append_session_mode_changed(
                    session_id=session_id,
                    channel_id=channel_id,
                    previous_mode=previous_mode,
                    mode=target_mode,
                )
            except Exception:
                logger.warning("failed to record session mode change: %s", session_id, exc_info=True)
        return {
            "previous_mode": previous_mode,
            "mode": written["mode"],
            "work_mode": written.get("work_mode"),
            "project_id": written.get("project_id"),
            "changed": changed,
        }

    @staticmethod
    def get_session_mode(*, session_id: str, channel_id: str, user_id: str) -> dict[str, Any]:
        """Return the persisted Session route for an uncertain client retry."""
        from jiuwenswarm.enterprise.edition import is_enterprise
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
            mode_switch_channel_owns,
            mode_switch_metadata_matches,
            normalize_switchable_session_mode,
        )

        metadata = get_session_metadata(
            session_id, cache_bust=True, enable_writeback=False,
        )
        if not metadata:
            raise SessionModeSwitchError("session not found", code="NOT_FOUND")
        if is_enterprise():
            visible = mode_switch_metadata_matches(metadata, channel_id=channel_id, expected_creator=user_id)
        else:
            visible = mode_switch_channel_owns(metadata, channel_id)
        if not visible:
            raise SessionModeSwitchError("session not found", code="NOT_FOUND")
        mode = normalize_switchable_session_mode(metadata.get("mode"))
        if mode is None:
            raise SessionModeSwitchError(
                "session mode is unknown; choose an explicit mode",
                code="MODE_UNKNOWN",
            )
        return {
            "mode": mode,
            "work_mode": metadata.get("work_mode"),
            "project_id": metadata.get("project_id"),
        }

    def _session_mode_switch_busy_reason(self, session_id: str) -> str | None:
        """Name the signal that keeps a Session busy for mode.set, or None when idle."""
        pending = self._pending_chat_requests.get(session_id)
        if pending and not self.has_parked_team_streams(session_id):
            return f"pending_chat_requests={sorted(pending)}"
        controller = self._admission_controller
        for name in ("is_user_active", "is_heartbeat_active", "has_pending_interaction"):
            probe = getattr(controller, name, None)
            if callable(probe) and probe(session_id):
                return f"admission.{name}"
        snapshot = self._session_coordinator.snapshot_session(session_id)
        for execution in snapshot.executions if snapshot else ():
            if self._execution_blocks_mode_switch(session_id, execution):
                return (
                    f"execution request={execution.request_id} kind={execution.work_kind.value} "
                    f"state={execution.state.value}"
                )
        # Every running execution that owns work was named above. What is left
        # is Team work no execution stands for: the leader, a member or a flow.
        from jiuwenswarm.agents.harness.team.team_manager import is_team_session_running

        if is_team_session_running(session_id):
            return "team_session_running"
        return None

    def _execution_blocks_mode_switch(
        self, session_id: str, execution: SessionExecutionSnapshot,
    ) -> bool:
        """Whether one coordinator execution still owns work that mode.set must not interrupt."""
        if execution.state.terminal:
            return False
        # A Team observer only watches the event stream: it submits no input and
        # owns no turn, so its own state says nothing. One that attaches after a
        # round ended, while the leader stream is still alive (a page reload),
        # stays RUNNING until the next round. Only the Team work it watches
        # holds the Session.
        if execution.team and execution.team.observation_only:
            from jiuwenswarm.agents.harness.team.team_manager import team_session_has_active_work

            return team_session_has_active_work(session_id)
        if execution.state in {
            SessionExecutionState.QUEUED,
            SessionExecutionState.RUNNING,
            SessionExecutionState.WAITING_FOR_CONTROL,
        }:
            return True
        # WAITING_FOR_INPUT: a request parked on a released Team round owns no turn either.
        return not self.has_parked_team_streams(session_id)

    def is_session_running(
        self, session_id: str, *, ignore_heartbeats: bool = False
    ) -> bool:
        """Read current execution state without cancelling work or fencing admission.

        Only RUNNING executions count. Queued requests, waiting controls,
        persistent response streams and cached runtimes do not make a Session busy.

        ``ignore_heartbeats`` drops background Heartbeat executions from the
        read, answering "would this Session still be busy once a lifecycle
        action has stopped its Heartbeats".  Removal prechecks use it so a
        Heartbeat the removal is about to stop does not read as a blocker;
        the action itself still scans with them counted, so a run that
        refused to cancel keeps the Session busy.
        """
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot and any(
            execution.state is SessionExecutionState.RUNNING
            and not (execution.team is not None and execution.team.observation_only)
            and not (
                ignore_heartbeats
                and execution.work_kind is SessionWorkKind.HEARTBEAT
            )
            for execution in snapshot.executions
        ):
            return True
        from jiuwenswarm.agents.harness.team.team_manager import is_team_session_running

        return is_team_session_running(session_id)

    def has_parked_team_streams(self, session_id: str) -> bool:
        """Whether pending chat requests only observe or park on released rounds.

        A Team first-request handler stays alive for the whole persistent
        leader stream; once its round was released it no longer owns team
        work, only the parked response stream.  Lifecycle actions may pass
        such handlers and leave that stream alone.  A request still
        preparing or mid-round has no released-round marker, so mixed states
        keep the Session running. Registered attach-only subscriptions never
        own a round and do not require a released-round marker.
        """
        requests = getattr(self, "_pending_chat_requests", {}).get(session_id)
        if not requests:
            return False
        from jiuwenswarm.agents.harness.team.team_manager import (
            team_session_has_parked_request,
        )

        return team_session_has_parked_request(session_id, requests)

    async def stop_heartbeat_runs(
        self,
        session_id: str,
        *,
        generation: int | None = None,
    ) -> bool:
        """Cancel the Session's active Heartbeat run so lifecycle work can proceed.

        Archive and delete stop a background Heartbeat instead of waiting it
        out; neither may move a Session out from under a live run.  Returns
        False when no Heartbeat owns the Session.  A run that refuses to
        cancel raises, leaving the caller its ordinary busy fallback.
        An explicit generation never cancels a replacement Session's work.
        """
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if generation is not None and (
            snapshot is None or snapshot.generation != generation
        ):
            return False
        controller = getattr(self, "_admission_controller", None)
        stopper = getattr(controller, "stop_active_heartbeat", None)
        stopped = bool(await stopper(session_id)) if callable(stopper) else False
        # The coordinator adopts the admitted run, so releasing the admission
        # marker alone does not settle the Session: cancel the Heartbeat
        # execution too, or the ordinary busy check still sees a live run.
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if not snapshot or (
            generation is not None and snapshot.generation != generation
        ):
            return stopped
        executions = []
        for execution in snapshot.executions:
            if execution.work_kind is not SessionWorkKind.HEARTBEAT:
                continue
            if execution.state.terminal:
                continue
            executions.append(execution)
        if not executions:
            return stopped
        cancel = getattr(self._session_coordinator, "cancel_execution", None)
        if not callable(cancel):
            return stopped
        for execution in executions:
            await cancel(
                session_id,
                execution_id=execution.execution_id,
                generation=snapshot.generation,
            )
        return True

    async def stop_subagent_runtimes(
        self,
        session_id: str,
        *,
        channel_id: str = "",
        reason: str = "session_deleted",
    ) -> bool:
        """Release the Session's resident subagents so lifecycle work can proceed.

        A resident subagent stays alive until something explicitly releases it,
        so it can outlive the user's own stop and keep the Session looking
        busy.  Archive and delete release it instead of waiting it out, same as
        they do for a Heartbeat.  Returns False when no Agent owns the Session;
        a release that raises leaves the caller its ordinary busy fallback.
        """
        released = False
        for manager in self._tenant.iter_managers_for_host_event():
            release = getattr(manager, "release_subagent_runtime_for_session", None)
            if not callable(release):
                continue
            released = bool(
                await release(
                    channel_id=channel_id or None,
                    session_id=session_id,
                    reason=reason,
                )
            ) or released
        return released

    def is_subagent_finishing(
        self, session_id: str, *, channel_id: str = ""
    ) -> bool:
        """Whether a busy Session is only waiting on resident subagents.

        Those subagents were already told to stop — by the user, or by the
        lifecycle action itself — but cancel and teardown take time, so the
        Session still reads busy.  Lifecycle actions use this to ask for a
        retry shortly instead of telling the user to stop a Session that has
        already been stopped.
        """
        for manager in self._tenant.iter_managers_for_host_event():
            probe = getattr(manager, "session_has_live_subagents", None)
            if callable(probe) and probe(
                channel_id=channel_id or None, session_id=session_id
            ):
                return True
        return False

    @staticmethod
    def is_team_round_finishing(session_id: str) -> bool:
        """Whether a busy Team session is only wrapping up after its swarmflow runs ended.

        ``swarmflow.stop`` and natural workflow completion keep the round
        active while the leader reports the outcome.  Lifecycle actions use
        this to tell the user to retry shortly instead of asking them to stop
        a session that is already ending on its own.
        """
        from jiuwenswarm.agents.harness.team.team_manager import (
            team_round_finishing_after_flow,
        )

        return team_round_finishing_after_flow(session_id)

    async def stop_session_for_archive(
        self,
        *,
        channel_id: str,
        session_id: str,
        generation: int | None = None,
        stop_runner: bool = False,
        request: AgentRequest | None = None,
    ) -> None:
        """Drain runtime writers for a lifecycle action.

        ``generation`` binds the stop to the runtime the caller saw.  A Session
        reopened while cleanup was queued has a newer generation, and this
        method must not tear that newer runtime down.
        """
        from jiuwenswarm.server.runtime.session.lifecycle import (
            LifecycleError,
            assert_runtime_owner,
            release_runtime,
            session_delete_pending,
        )

        if generation is not None:
            snapshot = self._session_coordinator.snapshot_session(session_id)
            if snapshot is None or snapshot.generation != generation:
                return
        assert_runtime_owner(session_id)
        # CHAT_CANCEL(wait_for_stop) shares this drain path but owns no delete.
        if session_delete_pending(session_id):
            await self._session_provisioner.prepare_session_delete(session_id)
        await self._stop_team_runtime_for_lifecycle(
            channel_id=channel_id,
            session_id=session_id,
            stop_runner=stop_runner,
            generation=generation,
        )
        closed = await self._session_coordinator.close_session(
            session_id, wait_timeout=10, generation=generation
        )
        if generation is not None and not closed.existed:
            # The generation was already closed or replaced.  Leaving the new
            # runtime alone also means its owner record must stay untouched.
            return
        if closed.timed_out:
            raise LifecycleError("STOP_TIMEOUT", "runtime executions have not stopped")
        manager = await self.resolve_manager(request)
        await manager.release_subagent_runtime_for_session(
            channel_id=channel_id,
            session_id=session_id,
            reason="session_archived",
        )
        # Join the outer response producers directly; idle adapter caches are
        # removed by cleanup below and never require a polling delay.
        await manager.cancel_session_tasks(
            channel_id=channel_id, session_id=session_id
        )
        await self.cleanup_session(
            channel_id=channel_id,
            session_id=session_id,
            reset_plan_state=False,
            request=request,
        )
        release_runtime(session_id)

    async def stop_session_for_lifecycle(
        self,
        *,
        channel_id: str,
        session_id: str,
        generation: int | None = None,
        stop_runner: bool = False,
    ) -> None:
        """Best-effort stop used by archive/delete background cleanup."""
        await self.stop_heartbeat_runs(session_id, generation=generation)
        await self.stop_session_for_archive(
            channel_id=channel_id,
            session_id=session_id,
            generation=generation,
            stop_runner=stop_runner,
        )

    async def _stop_team_runtime_for_lifecycle(
        self,
        *,
        channel_id: str,
        session_id: str,
        stop_runner: bool = True,
        generation: int | None = None,
    ) -> None:
        """Stop response streams, optionally retaining Runner for delete.

        Permanent delete keeps the Runner alive until
        ``Runner.delete_agent_team(force=True)`` snapshots member bindings.
        Archive has no later delete, so it stops the Runner immediately.
        """
        try:
            from jiuwenswarm.agents.harness.team import get_team_manager

            team_manager = get_team_manager(channel_id)
            stopper = getattr(team_manager, "stop_session_runtime", None)
            if callable(stopper):
                await stopper(
                    session_id,
                    "session.lifecycle: ",
                    stop_runner=stop_runner,
                    generation=generation,
                )
        except Exception:
            logger.warning(
                "[AgentRuntime] team runtime stop failed before lifecycle action: "
                "session_id=%s",
                session_id,
                exc_info=True,
            )

    async def delete_session(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> SessionDeleteResult:
        """Delete one persisted Session through the shared Runtime boundary."""
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        result = await self._session_provisioner.delete_session(
            channel_id=channel_id,
            session_id=session_id,
            quiesce_session=self._quiesce_agent_session_for_delete,
            dispose_session=self._dispose_agent_session_after_resource_release,
        )
        return result

    async def delete_team(
        self,
        *,
        team_name: str,
        channel_id: str = "",
    ) -> TeamDeleteResult:
        """Delete a Team exclusively through the Runtime business boundary."""
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        return await self._session_provisioner.delete_team(
            team_name=team_name,
            channel_id=channel_id,
        )

    async def _quiesce_agent_session_for_delete(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> None:
        del channel_id
        if not self._owns_session(session_id):
            return
        quiesce_admission = getattr(
            self._admission_controller,
            "quiesce_session",
            None,
        )
        if callable(quiesce_admission):
            await quiesce_admission(session_id)
        context = await self._session_coordinator.quiesce_session(session_id)
        if context is None:
            return
        closed = await self._session_coordinator.close_session(
            session_id,
            generation=context.generation,
            wait_timeout=10,
        )
        if closed.timed_out:
            from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError

            raise LifecycleError(
                "STOP_TIMEOUT",
                "runtime executions have not stopped",
            )
        await self._notify_session_run_end(session_id, reason=SessionRunEndReason.OTHER)

    async def _dispose_agent_session_after_resource_release(
        self,
        *,
        channel_id: str,
        session_id: str,
    ) -> None:
        from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import (
            forks,
        )

        forks.session_deleted(session_id)
        await self.stop_subagent_runtimes(
            session_id,
            channel_id=channel_id,
            reason="session_deleted",
        )
        await self.cleanup_session(
            channel_id=channel_id,
            session_id=session_id,
            reset_plan_state=False,
        )

    async def close(
        self,
        *,
        end_reason: SessionRunEndReason = SessionRunEndReason.OTHER,
    ) -> None:
        """Release resources unless a Session provision is unfinished.

        The check is fail-fast rather than a wait or implicit abort: only the
        caller knows whether a two-phase operation must commit or compensate.
        A rejected close leaves the Runtime started and can be retried after the
        caller finalizes every issued provision lease.

        Runtime releases only its non-owning application-resource lease. The
        application composition root remains responsible for shared shutdown.
        """
        reason = SessionRunEndReason(end_reason)
        async with self._lifecycle_lock:
            if self._closed:
                return
            for prepared in tuple(self._pending_session_provisions):
                self._discard_finalized_session_provision(prepared)
            if self._session_provision_prepares > 0 or self._pending_session_provisions:
                raise RuntimeStateError(
                    "runtime has unfinished session provisions; "
                    "commit or abort them before close"
                )
            self._closing = True
            await self._stop_session_adapter_sweeper()
            # Include every accepted claim in the coordinator shutdown snapshot.
            for finished in tuple(self._pending_session_registrations):
                await finished.wait()
            notifications = tuple(self._team_card_notifications)
            for task in notifications:
                task.cancel()
            self._retiring_team_cards.clear()
            cleanup_errors: list[BaseException] = []
            for snapshot in self._session_coordinator.snapshot_sessions():
                quiesce_admission = getattr(
                    self._admission_controller,
                    "quiesce_session",
                    None,
                )
                if callable(quiesce_admission):
                    try:
                        await quiesce_admission(snapshot.session_id)
                    except BaseException as exc:
                        cleanup_errors.append(exc)
                team_execution = any(
                    execution.work_kind
                    in {
                        SessionWorkKind.TEAM_REQUEST,
                        SessionWorkKind.TEAM_CONTROL,
                        SessionWorkKind.TEAM_BACKGROUND,
                    }
                    for execution in snapshot.executions
                )
                target = self._participant_registry.target(snapshot.session_id)
                if not team_execution and not (
                    target is not None and target.kind is SessionKind.TEAM
                ):
                    continue
                context = await self._session_coordinator.quiesce_session(
                    snapshot.session_id,
                    generation=snapshot.generation,
                )
                if context is None:
                    continue
                try:
                    await self._team_lifecycle().stop_session(
                        context,
                        reason=ExecutionCancelCause.RUNTIME_CLOSED.value,
                    )
                except BaseException as exc:
                    cleanup_errors.append(exc)
            try:
                await self._session_coordinator.close()
            except SessionCloseTimeoutError:
                raise
            except BaseException as exc:
                cleanup_errors.append(exc)
            consumers = (*getattr(self, "_team_recovery_consumers", ()), *notifications)
            if consumers:
                await asyncio.gather(*consumers, return_exceptions=True)
            try:
                await self._session_provisioner.close_background_tasks()
            except BaseException as exc:
                cleanup_errors.append(exc)
            try:
                for manager in self._tenant.iter_managers_for_host_event():
                    await manager.cancel_all_inflight_work("[runtime close] ")
            except (
                BaseException
            ) as exc:  # preserve cancellation until cleanup completes
                cleanup_errors.append(exc)
            owners_pending = False
            for key, agent in list(self._stateless_agents.items()):
                cleanup = getattr(agent, "cleanup", None)
                if callable(cleanup):
                    try:
                        await cleanup()
                    except BaseException as exc:
                        cleanup_errors.append(exc)
                        owners_pending = True
                        continue
                if self._stateless_agents.get(key) is agent:
                    self._stateless_agents.pop(key, None)
            try:
                await self._tenant.cleanup()
            except BaseException as exc:
                cleanup_errors.append(exc)
                owners_pending = True
            if owners_pending:
                # This same Runtime remains the cleanup owner. Dependencies,
                # extensions and application leases cannot disappear beneath
                # an adapter that still holds SDK work or Kernel references.
                raise cleanup_errors[0]
            # All execution and manager-owned work has stopped, while extension
            # handlers and platform resources are still available. Share the
            # notification budget across sessions before releasing their targets.
            try:
                await asyncio.gather(*(
                    self._notify_session_run_end(snapshot.session_id, reason=reason)
                    for snapshot in self._session_coordinator.snapshot_sessions()
                ))
            except BaseException as exc:
                cleanup_errors.append(exc)
            self._activity_executions.clear()
            self._participant_registry.clear_targets()
            if self._resource_lease is not None:
                try:
                    await self._resource_lease.release()
                except BaseException as exc:
                    cleanup_errors.append(exc)
                finally:
                    self._resource_lease = None
            async with self._agent_execution_owner_lock:
                self._agent_execution_owners.clear()
            if self._shared_extensions_acquired:
                try:
                    await _release_process_runtime_extensions()
                except BaseException as exc:
                    cleanup_errors.append(exc)
                finally:
                    self._shared_extensions_acquired = False
            if self._shared_dependencies_acquired:
                try:
                    await _release_process_runtime_dependencies()
                except BaseException as exc:
                    cleanup_errors.append(exc)
                finally:
                    self._shared_dependencies_acquired = False
                    self._runner_started = False
                    self._checkpointer_started = False
            self._started = False
            self._closed = True
            if cleanup_errors:
                raise cleanup_errors[0]

    def _start_session_adapter_sweeper(self) -> None:
        """Start the Worker-side idle session-adapter sweep after Runtime is up."""
        from jiuwenswarm.server.runtime.session_adapter_sweeper import (
            SessionAdapterSweeper,
        )

        sweeper = SessionAdapterSweeper(self)
        sweeper.start()
        self._session_adapter_sweeper = sweeper

    async def _stop_session_adapter_sweeper(self) -> None:
        sweeper = self._session_adapter_sweeper
        self._session_adapter_sweeper = None
        if sweeper is None:
            return
        stop = getattr(sweeper, "stop", None)
        if callable(stop):
            await stop()

    def _require_started(self) -> None:
        if self._closed:
            raise RuntimeStateError("runtime is already closed")
        if self._closing:
            raise RuntimeStateError("runtime is closing")
        if not self._started:
            raise RuntimeStateError("runtime is not started")

    @staticmethod
    def _chat_turn_methods() -> frozenset[Any]:
        from jiuwenswarm.runtime.request import CHAT_TURN_METHODS

        return CHAT_TURN_METHODS

    @classmethod
    def _validate_permission_answer(cls, request: AgentRequest) -> None:
        """Reject malformed approvals before they can supersede waiting work."""
        params = request.params if isinstance(request.params, dict) else {}
        if (
            request.req_method is not ReqMethod.CHAT_SEND
            or str(params.get("source") or "").strip() != "permission_interrupt"
        ):
            return
        if cls._request_targets_team(request) or not cls._is_single_agent_session_mode(
            params.get("mode"), work_mode=params.get("work_mode"),
        ):
            return
        from jiuwenswarm.runtime.interaction import InteractionAnswerError, validate_answer_items

        answers = params.get("answers")
        if not isinstance(answers, list):
            raise InteractionAnswerError("answers must be a list")
        validate_answer_items(answers)

    @classmethod
    def _validate_answer_source(cls, request: AgentRequest) -> None:
        """Reject answers lane admission would not resume (#6285, #6857).

        Runs before session lane admission; the raised
        ``InteractionAnswerError`` reaches the client as an error response
        frame instead of the request deadlocking behind the interaction
        still waiting for those answers.
        """
        params = request.params if isinstance(request.params, dict) else {}
        if request.req_method is not ReqMethod.CHAT_SEND:
            return
        # pylint: disable-next=import-outside-toplevel
        from jiuwenswarm.runtime.interaction import validate_answer_source

        validate_answer_source(params)

    @staticmethod
    def _is_interrupt_resume_request(request: AgentRequest) -> bool:
        """Do not re-admit answers that inject into an active interaction.

        ``ask_user`` / permission answers are transported as ``chat.send``
        with an interrupt payload.  The original chat turn still owns the
        session admission while it waits for that answer, so making the
        answer wait for a second user admission deadlocks the interaction and
        blocks Heartbeat indefinitely.
        """
        # Keep this dependency lazy with the request-shape inspection path.
        # pylint: disable-next=import-outside-toplevel
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            is_interrupt_resume_payload,
        )

        return is_interrupt_resume_payload(request.params, request.channel_id)

    @staticmethod
    def _is_stale_ask_user_answer(params: object) -> bool:
        """A leftover ask_user answer: source=ask_user_interrupt with answers."""
        if not isinstance(params, dict):
            return False
        if str(params.get("source") or "").strip() != "ask_user_interrupt":
            return False
        answers = params.get("answers")
        return isinstance(answers, list) and bool(answers)

    @staticmethod
    def _question_offers_other_option(question: object) -> bool:
        """Whether an ask_user question documents free text via an ``other`` option."""
        if not isinstance(question, dict):
            return False
        options = question.get("options")
        if not isinstance(options, list):
            return False
        for option in options:
            if not isinstance(option, dict):
                continue
            if str(option.get("label") or option.get("value") or "").strip().lower() == "other":
                return True
        return False

    @staticmethod
    def _question_is_text_answerable(question: object) -> bool:
        """Whether a question accepts plain typed text as its answer.

        Two shapes qualify: questions carrying the ``other`` option (free
        text documented as legal) and questions with no button options at
        all — ``_build_multi_questions`` never appends ``other`` there
        because the front-end answers them in free-input mode, so text is
        the only possible answer (#10451 review P2).
        """
        if not isinstance(question, dict):
            return False
        options = question.get("options")
        if options is None:
            return True
        if isinstance(options, list) and not any(isinstance(option, dict) for option in options):
            return True
        return AgentRuntime._question_offers_other_option(question)

    async def _free_text_as_custom_answer(self, request: AgentRequest) -> AgentRequest | None:
        """Route plain text into a waiting ask_user question as its custom answer.

        Issue #6792: while an interaction was open, plain channel text (a
        Feishu reply, a web-sidebar note) was hard-rejected with
        "session is waiting for an interaction answer; supplemental input
        was not sent".  A question that carries the ``other`` option
        documents free text as a legal answer, but the Feishu card has no
        input box for it — replying with text was the only escape and it
        was refused, stranding the waiting execution and its user.

        Exactly one text-answerable ask_user question (it offers the
        ``other`` option, or carries no button options at all) turns an
        answer-less plain input into the custom ("other") answer — the
        same ``custom_input`` wire payload a web client submits for free
        text (``InlineQuestionCard.buildAnswers``).
        Every other case keeps the previous behaviour: structured answers,
        interrupt resumes, expected-execution steering, internal session
        messages, media supplements, multi-question pauses and fixed-choice
        (permission/confirm) interactions still never consume stray text.
        A request that carries attachments is left untouched as well — the
        answer payload cannot hold them, and ``follow_up`` never passes the
        steer attachment check, so converting it would drop the files
        silently (#10451 review).
        """
        params = request.params if isinstance(request.params, dict) else {}
        if request.req_method not in (ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME):
            return None
        # G.CTL.03 (static check, PR !10451): keep if conditions to three or
        # fewer boolean terms; the keys that mark a non-free-text intake
        # collapse into an any() sweep, same short-circuit order as before.
        _non_text_keys = (
            "answers",
            "expected_execution_id",
            "media_items",
            "source",
            SESSION_MESSAGE_INTERNAL_KEY,
        )
        # Attachments have no slot in the answer payload: converting such a
        # request would consume its text as the answer and drop the files
        # without a word. ``follow_up`` never runs the steer attachment
        # check, so the guard must live here rather than behind that
        # validation. Such a request keeps the queued-input behaviour. The
        # key set is shared with the steer validator so a new attachment key
        # cannot be added to one side only (CR-10451-R3-001).
        if any(params.get(key) for key in ATTACHMENT_PARAM_KEYS):
            return None
        if any(params.get(key) for key in _non_text_keys):
            return None
        text = str(params.get("content") or params.get("query") or "").strip()
        if not text:
            return None
        # pylint: disable-next=import-outside-toplevel
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            is_interrupt_resume_payload,
        )
        if is_interrupt_resume_payload(params):
            return None
        session_id = request.session_id or "default"
        if not self._session_coordinator.unanswered_interactions(session_id):
            return None
        try:
            events = await self.pending_interactions(session_id)
        except Exception:  # noqa: BLE001 - no reliable question picture -> keep rejection
            logger.warning(
                "[runtime] pending interaction lookup failed for session %s; keeping supplemental-input rejection",
                session_id,
            )
            return None
        candidates: list[tuple[str, str, str]] = []
        for event in events or []:
            if not isinstance(event, dict):
                continue
            # P2（atomgit 2026-11-18）：候选按 source 过滤——仅凭提问形态判定
            # 时，权限/确认类提问（permission_interrupt/confirm_interrupt）在
            # options 缺失或非 dict 形态下同样被判「文本可答」，随手输入的
            # 文本会构成对危险操作的代答。自由文本只绑定 ask_user_interrupt
            # 挂起提问（与转换后 payload 赋的 source 同源）；真实事件面的
            # chat.ask_user_question 投影恒携 source，严格 allow-list 不误伤。
            if str(event.get("source") or "").strip() != "ask_user_interrupt":
                continue
            questions = event.get("questions")
            if not isinstance(questions, list) or len(questions) != 1:
                continue
            question = questions[0]
            if not self._question_is_text_answerable(question):
                continue
            control_id = str(event.get("request_id") or "").strip()
            if not control_id:
                continue
            candidates.append(
                (
                    control_id,
                    str(question.get("question") or ""),
                    str(event.get("interrupt_id") or "").strip(),
                )
            )
        if len(candidates) != 1:
            # Ambiguity never guesses: with two or more text-answerable
            # questions the text must not silently bind to whichever
            # event sorts first (#10451 review P2) — leave all waiting.
            if len(candidates) > 1:
                logger.info(
                    "[runtime] %d text-answerable questions pending for session %s; text input left unreplied",
                    len(candidates),
                    session_id,
                )
            return None
        control_id, question_text, interrupt_id = candidates[0]
        new_params = dict(params)
        new_params.update(
            {
                "content": "",
                "query": "",
                "request_id": control_id,
                # Web free-text contract: empty selected_options plus
                # custom_input routes through the backend ``elif
                # custom_input`` branch, so the literal word "Other" can
                # not be normalised away and sensitive-input masking keeps
                # applying (#10451 review P2).
                "answers": [
                    {"question": question_text, "selected_options": [], "custom_input": text}
                ],
                "source": "ask_user_interrupt",
                "supports_user_interaction": True,
            }
        )
        if interrupt_id:
            new_params["interrupt_id"] = interrupt_id
        return replace(request, params=new_params)

    def _defer_stale_ask_user_to_chat(self, request: AgentRequest) -> bool:
        """Route a stale ask_user answer to a normal chat round.

        Defer when no execution is waiting for this control input and the
        session holds no live work — no coordinator record at all, or every
        execution settled (e.g. the service restarted and a heartbeat or
        reconnect traffic re-registered the session). The answer re-enters
        through the regular chat path: the adapter cold-starts, the
        checkpoint restores the pending interrupt, and the InteractiveInput
        resumes it. A session with a waiting interaction or a running turn
        keeps the coordinator's control delivery and its rejection of
        wrong-id answers.
        """
        if not self._is_stale_ask_user_answer(request.params):
            return False
        session_id = request.session_id or "default"
        if self._has_control_target(session_id, self._control_ids(request)):
            return False
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is None:
            return True
        return not any(
            execution.state
            in (SessionExecutionState.RUNNING, SessionExecutionState.WAITING_FOR_CONTROL)
            for execution in snapshot.executions
        )

    @staticmethod
    def _event_confirms_user_turn(event: RuntimeEvent) -> bool:
        """Return whether an Agent response accepted an ordinary user turn."""

        from jiuwenswarm.runtime.events import TERMINAL_ERROR_EVENT_TYPES

        return bool(
            event.ok
            and event.event_type != "chat.moa_status"
            and event.event_type not in TERMINAL_ERROR_EVENT_TYPES
        )

    async def _supersede_bypassed_session_messages(
        self,
        request: AgentRequest,
    ) -> None:
        """Resolve stale mailbox waits while this user still owns admission."""

        if request.req_method not in (ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME):
            return
        params = request.params if isinstance(request.params, dict) else {}
        if params.get(SESSION_MESSAGE_INTERNAL_KEY) is not None:
            return
        if self._is_interrupt_resume_request(request):
            return
        service = self._session_message_service
        if service is None:
            return
        target_session_id = str(request.session_id or "").strip()
        if not target_session_id:
            return
        try:
            superseded = await service.supersede_waiting_for_target(target_session_id)
        except Exception:  # noqa: BLE001
            logger.exception(
                "[SessionMessaging] failed to supersede bypassed messages: "
                "session_id=%s",
                target_session_id,
            )
            return
        if superseded:
            await self.release_session_message_interactions(target_session_id)
            logger.info(
                "[SessionMessaging] user turn superseded %d waiting message(s): "
                "session_id=%s",
                superseded,
                target_session_id,
            )

    async def release_session_message_interactions(
        self, session_id: str, *, request_id: str | None = None
    ) -> None:
        """Release questions whose mailbox turn was superseded or failed."""
        coordinator = getattr(self, "_session_coordinator", None)
        snapshot = coordinator.snapshot_session(session_id) if coordinator else None
        if snapshot is None:
            return
        for execution in snapshot.executions:
            if execution.state is not SessionExecutionState.WAITING_FOR_CONTROL:
                continue
            if (
                (execution.root_work_kind or execution.work_kind)
                is not SessionWorkKind.SESSION_MESSAGE
                or (
                    request_id is not None
                    and (execution.root_request_id or execution.request_id) != request_id
                )
            ):
                continue
            await coordinator.cancel_execution(
                session_id, execution_id=execution.execution_id
            )
            for control_id in execution.waiting_control_ids:
                await self._clear_pending_interaction(session_id, control_id)

    def _should_admit_interrupt_resume(self, request: AgentRequest) -> bool:
        """Admit a stale answer, but let a live turn inject without waiting.

        A valid interrupt answer normally arrives while the original user turn
        still owns the session admission.  Only that case skips a second
        admission.  If no user work is active, retain the normal admission
        barrier so an expired answer cannot race a Heartbeat run.
        """
        controller = self._admission_controller
        if controller is None:
            return False
        if not callable(getattr(controller, "is_user_active", None)):
            return False
        session_id = request.session_id or "default"
        if bool(controller.is_user_active(session_id)):
            return False
        is_session_message_active = getattr(
            controller, "is_session_message_active", None
        )
        if callable(is_session_message_active) and is_session_message_active(session_id):
            return False
        return True

    @staticmethod
    def _request_targets_team(request: AgentRequest) -> bool:
        """Resolve Team admission before agent execution begins."""
        from jiuwenswarm.runtime.request import resolve_agent_request_mode

        params = request.params if isinstance(request.params, dict) else {}
        raw_mode = params.get("mode")
        work_mode = params.get("work_mode")
        if not (isinstance(raw_mode, str) and raw_mode.strip()):
            session_id = str(request.session_id or "").strip()
            if session_id:
                from jiuwenswarm.server.runtime.session.session_metadata import (
                    get_session_metadata,
                )

                try:
                    metadata = get_session_metadata(
                        session_id,
                        cache_bust=True,
                        enable_writeback=False,
                    )
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "Runtime admission could not read session %s: %s",
                        session_id,
                        exc,
                    )
                    metadata = {}
                if isinstance(metadata, dict):
                    raw_mode = metadata.get("mode")
                    work_mode = metadata.get("work_mode") or work_mode
        _mode, _sub_mode, canonical = resolve_agent_request_mode(
            raw_mode,
            work_mode=work_mode,
        )
        return is_team_mode(canonical)

    @classmethod
    def _is_passive_chat_attachment(cls, request: AgentRequest) -> bool:
        params = request.params if isinstance(request.params, dict) else {}
        return (
            request.req_method is ReqMethod.CHAT_SEND
            and cls._is_attach_only_request(request)
            and not any(params.get(field) for field in ("query", "content", "files", "media_items"))
        )

    async def _prepare_team_plan_chat(self, request: AgentRequest, work_kind: SessionWorkKind | None):
        if (
            work_kind not in {SessionWorkKind.TEAM_REQUEST, SessionWorkKind.TEAM_BACKGROUND}
            or self._is_attach_only_request(request)
        ):
            return None, None
        from jiuwenswarm.enterprise.edition import is_enterprise
        from jiuwenswarm.runtime.events import RuntimeEvent
        from jiuwenswarm.runtime.request import resolve_request_runtime_mode
        from jiuwenswarm.runtime.team_plan_admission import TeamPlanAdmissionError, prepare_team_plan_admission

        if is_enterprise() or not is_team_plan_mode(resolve_request_runtime_mode(request).canonical_mode):
            return None, None
        session_id = request.session_id
        try:
            return None, await prepare_team_plan_admission(
                session_id, lambda: self._team_plan_generation(session_id),
            )
        except TeamPlanAdmissionError as exc:
            return RuntimeEvent.error(
                request_id=request.request_id,
                channel_id=request.channel_id,
                session_id=session_id,
                error=SessionModeSwitchError(str(exc), code="MODE_CONFLICT"),
            ), None

    @classmethod
    def _swarm_npc_chat_refusal(cls, request: AgentRequest, metadata: dict[str, Any]) -> RuntimeEvent | None:
        """Keep the Swarm composer from changing app-owned conversation history."""
        params = request.params or {}
        if request.req_method != ReqMethod.CHAT_SEND or params.get("chat_surface") != "swarm":
            return None
        if cls._is_passive_chat_attachment(request):
            return None
        from jiuwenswarm.runtime.events import RuntimeEvent

        if not is_npc_session(metadata):
            return None
        return RuntimeEvent.error(
            request_id=request.request_id,
            channel_id=request.channel_id,
            session_id=request.session_id,
            error=NpcSessionReadOnlyError("Continue the NPC conversation inside its application."),
        )

    @classmethod
    def normalize_request(cls, request: AgentRequest) -> AgentRequest:
        """Resolve the effective mode before Runtime classification and dispatch."""
        return cls._normalize_request_with_metadata(request)[0]

    @classmethod
    def _normalize_request_with_metadata(cls, request: AgentRequest) -> tuple[AgentRequest, dict[str, Any]]:
        params = request.params if isinstance(request.params, dict) else {}
        raw_mode = params.get("mode")
        session_id = str(request.session_id or "").strip()
        if not session_id:
            return request, {}
        from jiuwenswarm.server.runtime.session.session_metadata import (
            MODE_SWITCH_CHANNELS,
            get_session_metadata,
        )

        try:
            metadata = get_session_metadata(
                session_id,
                cache_bust=True,
                enable_writeback=False,
            )
        except (OSError, ValueError) as exc:
            logger.warning(
                "Runtime classification could not read session %s: %s",
                session_id,
                exc,
            )
            return request, {}
        if not isinstance(metadata, dict):
            return request, {}
        from jiuwenswarm.runtime.client_tools import validate_application_request

        validate_application_request(request, metadata)
        resolved_mode = metadata.get("mode")
        if not isinstance(resolved_mode, str) or not resolved_mode.strip():
            return request, metadata
        work_mode = metadata.get("work_mode")
        if not isinstance(work_mode, str) or work_mode.strip().lower() not in {"code", "work"}:
            work_mode = "code" if is_code_profile_mode(resolved_mode) else "work"
        if cls._is_passive_chat_attachment(request) and is_app_role_team(metadata):
            # A passive observer inherits the NPC Team's locked mode. Composing
            # the legacy Web mode "team" can otherwise select "code.team".
            attachment_params = {**params, "mode": resolved_mode, "work_mode": work_mode}
            return replace(request, params=attachment_params), metadata
        if isinstance(raw_mode, str) and raw_mode.strip():
            from jiuwenswarm.runtime.request import resolve_request_runtime_mode

            if not (
                is_normal_mode(resolved_mode)
                or is_single_agent_mode(deprecate_mode(resolved_mode))
                or is_team_mode(resolved_mode)
            ):
                return request, metadata
            requested_mode = resolve_request_runtime_mode(request, work_mode=work_mode)
            if request.channel_id == "tui":
                if request.req_method in cls._chat_turn_methods():
                    requested_environment = "code" if is_code_profile_mode(requested_mode.canonical_mode) else "work"
                    if requested_environment != work_mode:
                        raise SessionModeSwitchError(
                            "Use a new session to change the TUI work/code environment",
                            code="TUI_ENVIRONMENT_MISMATCH",
                        )
                    # TUI commits the selected role on the next turn, without Web mode.set.
                    return request, metadata
                # Control requests must address the persisted route even if the client is stale.
            # A committed mode.set fixes the route; chat may only drift plan state.
            elif request.channel_id in MODE_SWITCH_CHANNELS and "mode_revision" in metadata:
                stored_base_mode = NORMAL_MODE if is_normal_mode(resolved_mode) else base_mode_without_plan(
                    resolved_mode,
                )
                if base_mode_without_plan(requested_mode.canonical_mode) == stored_base_mode:
                    return request, metadata
            elif requested_mode.is_team == is_team_mode(resolved_mode):
                return request, metadata
            logger.warning(
                "Runtime corrected uncommitted mode: session=%s request=%s channel=%s "
                "requested=%r effective=%r",
                session_id, request.request_id, request.channel_id, raw_mode, resolved_mode,
            )
        normalized_params = dict(params)
        normalized_params["mode"] = resolved_mode
        if metadata.get("work_mode") and (request.channel_id == "tui" or not normalized_params.get("work_mode")):
            normalized_params["work_mode"] = metadata["work_mode"]
        return replace(request, params=normalized_params), metadata

    async def _normalize_chat_after_claim(self, request: AgentRequest) -> tuple[AgentRequest, dict[str, Any]]:
        """Claim a persisted mode-switch Session before deciding its chat work kind.

        A mode.set in another AgentServer may commit between an early route
        read and Runtime admission. Claiming first and then reading metadata
        again makes the subsequent Agent/Team classification use the committed
        mode; mode.set cannot commit after the claim while this owner is live.
        """
        from jiuwenswarm.server.runtime.session.session_metadata import (
            MODE_SWITCH_CHANNELS,
            get_session_metadata,
            mode_switch_channel_owns,
        )

        if (
            request.channel_id in MODE_SWITCH_CHANNELS
            and request.session_id
            and request.req_method in self._chat_turn_methods()
        ):
            # An already-adopted Session needs only the authoritative route read
            # in normalize_request. Cold Sessions still check metadata before
            # adoption, then read again after claiming to avoid a mode race.
            snapshot = self._session_coordinator.snapshot_session(request.session_id)
            if snapshot is not None and snapshot.state not in {
                RuntimeSessionState.QUIESCING,
                RuntimeSessionState.CLOSED,
            }:
                await self._ensure_session_registered(request)
                return self._normalize_request_with_metadata(request)

            try:
                metadata = get_session_metadata(
                    request.session_id, cache_bust=True, enable_writeback=False,
                )
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Runtime admission could not read session %s: %s",
                    request.session_id, exc,
                )
                metadata = None
            if isinstance(metadata, dict):
                # A chat the caller refuses as read-only is neither adopted nor read again.
                if self._swarm_npc_chat_refusal(request, metadata) is not None:
                    return request, metadata
                if mode_switch_channel_owns(metadata, request.channel_id):
                    await self._ensure_session_registered(request)
        return self._normalize_request_with_metadata(request)

    async def _restore_chat_send_equipment(self, request: AgentRequest) -> None:
        """Backfill or seed a chat.send request's equipment.

        The web ``chat.send`` dispatch reaches ``_stream_under_tenant`` without
        the adapter-layer restore in ``interface.py`` / ``stream_execution.py``,
        so a fresh Session's omitted ``mcp`` field was never seeded on this
        route and its snapshot was never written. Call this only after the
        read-only and validation guards: a refused NPC turn or an invalid turn
        must not touch the Session's equipment snapshot.

        Only a seeded default set is persisted, so the equipment panel reflects
        the mounted state and the snapshot takes over from the next turn. A
        selection the caller sent explicitly is left to the mount path, which
        saves it once it mounts, and a backfill from an existing snapshot is
        already persisted. Team and auto-harness Sessions follow the restore's
        own contract and are skipped entirely.

        Disk access runs in worker threads. A failed persist only logs a
        warning: the snapshot is an optimisation and must not fail the turn.

        Args:
            request: The admitted chat.send request; ``params`` is updated in place.
        """
        if (
            request.req_method != ReqMethod.CHAT_SEND
            or not isinstance(request.params, dict)
            or not request.session_id
        ):
            return
        params = request.params
        mode = str(params.get("mode") or "").strip().lower()
        if mode == "auto_harness" or is_team_mode(mode):
            return
        from jiuwenswarm.server.runtime.agent_adapter.interface import (
            restore_chat_send_equipment_params,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_equipment,
            save_session_equipment,
        )

        session_id = request.session_id
        # The restore seeds the global defaults only for a Session without a
        # snapshot whose request omitted ``mcp``; in every other case a
        # non-empty ``mcp`` afterwards is a backfill or an explicit selection.
        seeds_defaults = "mcp" not in params and not await asyncio.to_thread(
            get_session_equipment, session_id
        )
        await restore_chat_send_equipment_params(session_id, params)
        mcp = params.get("mcp")
        if not seeds_defaults or not (isinstance(mcp, list) and mcp):
            return
        try:
            await asyncio.to_thread(
                save_session_equipment,
                session_id,
                agent_template_name=params.get("agent_template_name"),
                plugin_names=params.get("plugin_names"),
                mcp=mcp,
            )
        except Exception:  # noqa: BLE001 - a missing snapshot must not fail the turn
            logger.warning(
                "Could not persist the seeded default equipment for session %s",
                session_id,
                exc_info=True,
            )

    @classmethod
    def uses_session_runtime(
        cls,
        request: AgentRequest,
        *,
        background: bool = False,
    ) -> bool:
        """Return whether the Session Runtime owns this execution."""
        return cls.session_work_kind(request, background=background) is not None

    @classmethod
    def _is_session_input_request(cls, request: AgentRequest) -> bool:
        return (
            request.req_method in cls._chat_turn_methods()
            and resolve_session_input_mode(request.params) is not None
            and not cls._is_interrupt_resume_request(request)
        )

    @staticmethod
    def _starts_goal(request: AgentRequest) -> bool:
        params = request.params if isinstance(request.params, dict) else {}
        return (
            request.req_method is ReqMethod.COMMAND_GOAL
            and str(params.get("action") or "get").strip().lower() in {"set", "resume"}
        )

    @classmethod
    def session_work_kind(
        cls,
        request: AgentRequest,
        *,
        background: bool = False,
    ) -> SessionWorkKind | None:
        """Classify product Session work at the Runtime boundary."""
        if not request.session_id:
            return None
        params = request.params if isinstance(request.params, dict) else {}
        if cls._request_targets_team(request):
            if request.req_method not in cls._chat_turn_methods():
                return None
            trigger = cls._team_background_trigger(request)
            if trigger is not None:
                return SessionWorkKind.TEAM_BACKGROUND
            if cls._is_interrupt_resume_request(request):
                return SessionWorkKind.TEAM_CONTROL
            return SessionWorkKind.TEAM_REQUEST
        if background:
            return (
                SessionWorkKind.SESSION_MESSAGE
                if request.req_method in cls._chat_turn_methods()
                and isinstance(params.get(SESSION_MESSAGE_INTERNAL_KEY), dict)
                and cls._is_single_agent_session_mode(
                    params.get("mode"), work_mode=params.get("work_mode")
                )
                else None
            )
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            is_subagent_approval_answer,
        )

        # Delegated answers carry a parent session and question ID, not a new
        # mode selection. They must reach that live execution even without mode.
        if is_subagent_approval_answer(params, request.channel_id):
            return SessionWorkKind.CONTROL_INPUT
        if not cls._is_single_agent_session_mode(
            params.get("mode"),
            work_mode=params.get("work_mode"),
        ):
            return None
        if cls._is_interrupt_resume_request(request):
            return SessionWorkKind.CONTROL_INPUT
        if request.req_method is ReqMethod.COMMAND_GOAL:
            action = str(params.get("action") or "get").strip().lower()
            # Reading a goal must not create a running execution: the UI uses
            # its snapshot to decide whether the first input needs queueing.
            if action == "get":
                return None
            return (
                SessionWorkKind.GOAL_STREAM
                if action in {"set", "resume"}
                else SessionWorkKind.GOAL_CONTROL
            )
        if request.req_method not in cls._chat_turn_methods():
            return None
        if params.get("attach_goal") is True:
            return SessionWorkKind.GOAL_ATTACH
        if resolve_session_input_mode(params) is not None:
            return SessionWorkKind.SESSION_INPUT
        return (
            SessionWorkKind.CHAT_STREAM
            if request.is_stream
            else SessionWorkKind.CHAT_UNARY
        )

    @staticmethod
    def _team_background_trigger(request: AgentRequest) -> str | None:
        """Return the supported Team automation trigger carried by a request."""
        params = request.params if isinstance(request.params, dict) else {}
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        automation = params.get("automation")
        if not isinstance(automation, dict):
            automation = metadata.get("automation")
        if isinstance(automation, dict) and automation.get("kind") == "heartbeat":
            return "heartbeat"
        if isinstance(params.get("cron"), dict) or isinstance(metadata.get("cron"), dict):
            return "cron"
        return None

    @staticmethod
    def _team_session_message_id(request: AgentRequest) -> str | None:
        params = request.params if isinstance(request.params, dict) else {}
        message = params.get(SESSION_MESSAGE_INTERNAL_KEY)
        if not isinstance(message, dict):
            return None
        message_id = str(message.get("message_id") or "").strip()
        return message_id or None

    @staticmethod
    def _team_control_id(request: AgentRequest) -> str | None:
        """Return the unique correlation key used to build InteractiveInput."""
        params = request.params if isinstance(request.params, dict) else {}
        request_id = str(params.get("request_id") or "").strip()
        if str(params.get("source") or "").strip() != "permission_interrupt":
            return request_id or None
        answers = params.get("answers")
        if not isinstance(answers, list):
            return request_id or None
        card_ids: list[str] = []
        for answer in answers:
            if not isinstance(answer, dict):
                continue
            card_id = str(answer.get("card_id") or "").strip()
            if card_id and card_id not in card_ids:
                card_ids.append(card_id)
        return card_ids[0] if len(card_ids) == 1 else request_id or None

    def _team_waiter_kind(
        self,
        request: AgentRequest,
        *,
        work_kind: SessionWorkKind,
        background: bool,
    ) -> TeamWaiterKind:
        if work_kind is SessionWorkKind.TEAM_BACKGROUND:
            trigger = self._team_background_trigger(request)
            if trigger == "heartbeat":
                return TeamWaiterKind.EXCLUSIVE
            if trigger == "cron":
                return TeamWaiterKind.REQUEST
            raise ValueError("Team background execution requires a supported trigger")
        if work_kind is SessionWorkKind.TEAM_CONTROL:
            return TeamWaiterKind.NONE
        # An attach-only request exists to own a response subscription, so it
        # is always the persistent waiter owner (and thereby parkable as
        # WAITING_FOR_INPUT while the Session stays entered).
        if self._is_attach_only_request(request):
            return TeamWaiterKind.PERSISTENT
        params = request.params or {}
        if (request.channel_id == "video_tool" and params.get("mode") == "team.design"
                and params.get("managed_task_binding")):
            # A managed invocation must observe its own terminal receipt even
            # when the Design page already owns a persistent response stream.
            return TeamWaiterKind.REQUEST
        if background or self._team_session_message_id(request) is not None:
            return TeamWaiterKind.NONE
        from jiuwenswarm.agents.harness.team import get_team_manager

        manager = get_team_manager(request.channel_id)
        session_id = request.session_id or "default"
        from jiuwenswarm.enterprise.edition import is_enterprise

        if is_enterprise():
            # Enterprise session-live forwards the round output without owning an
            # execution. Probing interactive waiters would demote every chat to
            # NONE, so the round loses its persistent busy owner and a short
            # interaction handoff pushes is_processing=false early (#9035).
            # Key on the persistent execution instead: the first real user chat
            # becomes the persistent owner, and later chats act as follow-ups.
            return (
                TeamWaiterKind.NONE
                if self._session_coordinator.has_active_persistent_team_owner(session_id)
                else TeamWaiterKind.PERSISTENT
            )
        return (
            TeamWaiterKind.NONE
            if manager.has_interactive_waiter(session_id)
            else TeamWaiterKind.PERSISTENT
        )

    @staticmethod
    def _is_attach_only_request(request: AgentRequest) -> bool:
        params = request.params if isinstance(request.params, dict) else {}
        return params.get(TEAM_ATTACH_ONLY_PARAM) is True

    @classmethod
    def _non_team_attachment_completion(cls, request: AgentRequest) -> RuntimeEvent | None:
        """End a stale Team subscription before it can enter user admission."""
        if (
            request.req_method is not ReqMethod.CHAT_SEND
            or not cls._is_attach_only_request(request)
            or cls._request_targets_team(request)
        ):
            return None
        from jiuwenswarm.runtime.events import RuntimeEvent

        return RuntimeEvent(
            request_id=request.request_id,
            channel_id=request.channel_id or "default",
            session_id=request.session_id,
            payload=None,
            is_complete=True,
        )

    def _team_lifecycle(self) -> SessionRuntimeLifecyclePort:
        if self._session_runtime_lifecycle is None:
            from jiuwenswarm.runtime.team_session_lifecycle import (
                TeamSessionLifecycleAdapter,
            )

            self._session_runtime_lifecycle = TeamSessionLifecycleAdapter(
                coordinator=self._session_coordinator,
            )
        return self._session_runtime_lifecycle

    async def _remove_team_response_waiter(
        self,
        request: AgentRequest,
        *,
        cause: ExecutionCancelCause,
    ) -> None:
        snapshot = self._session_coordinator.snapshot_session(
            request.session_id or "default"
        )
        if snapshot is None:
            return
        execution = None
        for item in reversed(snapshot.executions):
            if item.request_id != request.request_id:
                continue
            team = item.team
            if (
                team is None
                or team.waiter_kind is not TeamWaiterKind.PERSISTENT
                or item.state.terminal
            ):
                continue
            execution = item
            break
        if execution is None:
            return
        context = ExecutionLifecycleContext(
            session=SessionLifecycleContext(
                session_id=snapshot.session_id,
                generation=snapshot.generation,
            ),
            execution_id=execution.execution_id,
            request_id=execution.request_id,
            work_kind=execution.work_kind,
            channel_id=execution.channel_id,
        )
        await self._team_lifecycle().remove_response_waiter(
            context,
            reason=cause.value,
        )

    async def recover_team_execution(
        self,
        session_id: str,
        channel_id: str,
        request_id: str,
        restore: Callable[[int], Awaitable[asyncio.Task | None]],
    ) -> None:
        """Adopt interrupted Team work without manufacturing a chat request.

        Return when restore admission settles. The Coordinator retains the
        recovered stream as owned background execution until it exits or is
        explicitly cancelled through the usual Session lifecycle.
        """
        self._require_started()
        await self._register_session(session_id=session_id, channel_id=channel_id)
        manager = await self.resolve_manager()
        admitted = asyncio.get_running_loop().create_future()

        async def operation(context: TeamExecutionContext) -> AsyncIterator[None]:
            stream_task = await restore(context.session.generation)
            yield None
            if stream_task is not None:
                await stream_task

        async def consume() -> None:
            from jiuwenswarm.runtime.context import reset_runtime_context, set_runtime_context

            context_token = set_runtime_context(self, manager)
            try:
                events = self._session_coordinator.run_team_stream(
                    session_id, request_id, SessionWorkKind.TEAM_BACKGROUND, operation,
                    details=TeamExecutionDetails(background_trigger="worker_recovery", waiter_kind=TeamWaiterKind.NONE),
                    channel_id=channel_id,
                )
                async with aclosing(events):
                    async for _ in events:
                        if not admitted.done():
                            admitted.set_result(None)
            except BaseException as exc:
                if not admitted.done():
                    admitted.set_exception(exc)
                elif not isinstance(exc, asyncio.CancelledError):
                    logger.exception("[Runtime] recovered Team stream failed session=%s", session_id)
            finally:
                if not admitted.done():
                    admitted.set_exception(
                        RuntimeStateError("Team recovery stream ended before admission"),
                    )
                reset_runtime_context(context_token)

        consumer = asyncio.create_task(consume(), name=f"team-recovery-owner:{session_id}")
        self._team_recovery_consumers.add(consumer)
        consumer.add_done_callback(self._team_recovery_consumers.discard)
        try:
            await admitted
        except BaseException:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
            raise

    async def _ensure_session_registered(self, request: AgentRequest) -> None:
        """Idempotently adopt direct callers that already own a product ID."""
        session_id = str(request.session_id or "").strip()
        snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is None:
            # A concurrent create may still be publishing its durable claim.
            lock = self._session_runtime_locks.get(session_id)
            if lock is not None and lock.locked():
                async with lock:
                    snapshot = self._session_coordinator.snapshot_session(session_id)
        if snapshot is not None and snapshot.state not in {
            RuntimeSessionState.QUIESCING,
            RuntimeSessionState.CLOSED,
        }:
            return
        await self._register_session(
            session_id=session_id,
            channel_id=request.channel_id or "default",
        )

    @staticmethod
    def _control_ids(request: AgentRequest) -> tuple[str, ...]:
        params = request.params if isinstance(request.params, dict) else {}
        if is_client_tool_resume(params):
            return tuple(answer.request_id for answer in client_tool_answers(params.get("answers") or ()))
        return (str(params.get("request_id") or request.request_id or ""),)

    def _has_control_target(self, session_id: str, control_ids: tuple[str, ...]) -> bool:
        return any(
            self._session_coordinator.has_control_target(session_id, control_id)
            for control_id in control_ids
        )

    async def pending_interactions(self, session_id: str) -> list[dict[str, Any]]:
        """What a paused execution of the Session still waits on, as the events that asked it.

        Read from the paused agent, so a client that binds the conversation
        again is sent each request and question once more. An interaction
        whose answer is being delivered is left out.
        """
        unanswered = self._session_coordinator.unanswered_interactions(session_id)
        agent = self._borrow_paused_agent(
            session_id, tuple(unanswered), self._tenant.iter_managers_for_host_event()
        ) if unanswered else None
        if agent is None:
            return []
        return [event for event in await agent.pending_interactions(session_id) if event["request_id"] in unanswered]

    def resumed_interactions(self, request: AgentRequest) -> frozenset[str]:
        """The interactions of the pause an answer resumes, the ones it answers included."""
        session_id = request.session_id or "default"
        control_ids = self._control_ids(request)
        return frozenset(control_ids).union(*(
            self._session_coordinator.waiting_interactions(session_id, control_id)
            for control_id in control_ids
        ))

    def _activity_target(self, request: AgentRequest) -> SessionLifecycleTarget | None:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        if not session_id:
            return None
        target = self._participant_registry.target(session_id)
        if target is not None:
            return target

        mode = str(params.get("mode") or "agent.plan")
        target = SessionLifecycleTarget(
            descriptor=LifecycleSessionDescriptor(
                session_id=session_id,
                channel_id=str(request.channel_id or "default"),
                mode=mode,
                work_mode=str(params.get("work_mode") or "work"),
                project_id=str(params.get("project_id") or ""),
                project_dir=str(params.get("project_dir") or params.get("cwd") or ""),
                user_id=str(params.get("user_id") or ""),
            ),
            kind=(
                SessionKind.TEAM
                if bool(params.get("team")) or is_team_mode(mode)
                else SessionKind.AGENT
            ),
            team_name=str(params.get("team_name") or ""),
        )
        self._participant_registry.remember_target(target)
        return target

    async def _record_session_execution_started(
        self,
        request: AgentRequest,
        *,
        participants: tuple[Any, ...] | None = None,
    ) -> bool:
        """Publish a Runtime execution-start fact to injected participants."""
        if participants is None:
            participants = self._participant_registry.snapshot_activity()
        if not participants:
            return False
        target = self._activity_target(request)
        if target is None:
            return False
        key = (target.descriptor.session_id, str(request.request_id or ""))
        self._activity_executions[key] = (target, participants)
        try:
            from jiuwenswarm.server.runtime.session.session_history import (
                history_exists,
            )

            has_history = history_exists(target.descriptor.session_id)
        except Exception:
            has_history = False
        event = SessionExecutionEvent(
            target=target,
            request_id=key[1],
            has_history=has_history,
        )
        for participant in participants:
            try:
                await participant.execution_started(event)
            except Exception as exc:
                logger.warning(
                    "Runtime activity execution_started failed: session_id=%s error=%s",
                    target.descriptor.session_id,
                    exc,
                )
        return True

    def _record_session_execution_finished(
        self,
        request: AgentRequest,
        *,
        succeeded: bool,
    ) -> None:
        """Publish the paired execution-finish fact exactly once."""
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        if not session_id:
            return
        key = (session_id, str(request.request_id or ""))
        execution = self._activity_executions.pop(key, None)
        if execution is None:
            return
        target, participants = execution
        event = SessionExecutionFinishedEvent(
            target=target,
            request_id=key[1],
            succeeded=succeeded,
        )
        for participant in participants:
            try:
                participant.execution_finished(event)
            except Exception as exc:
                logger.warning(
                    "Runtime activity execution_finished failed: session_id=%s error=%s",
                    target.descriptor.session_id,
                    exc,
                )

    async def record_session_input_intent(
        self,
        request: AgentRequest,
        *,
        view_id: str = "default-view",
    ) -> str:
        """Publish a transport-neutral user input intent to participants."""
        participants = self._participant_registry.snapshot_activity()
        if not participants:
            return "disabled"
        target = self._activity_target(request)
        if target is None:
            return "disabled"
        try:
            from jiuwenswarm.server.runtime.session.session_history import (
                history_exists,
            )

            has_history = history_exists(target.descriptor.session_id)
        except Exception:
            has_history = False
        event = SessionInputIntentEvent(
            target=target,
            has_history=has_history,
            view_id=view_id,
            intent_id=str(
                (request.params if isinstance(request.params, dict) else {}).get(
                    "intent_id"
                )
                or request.request_id
                or ""
            ),
        )
        results = []
        failures = 0
        for participant in participants:
            try:
                results.append(await participant.session_input_intent(event))
            except Exception as exc:
                failures += 1
                logger.warning("Runtime activity session_input_intent failed: %s", exc)
        if SessionInputIntentDisposition.SCHEDULED in results:
            return "scheduled"
        if results:
            return "not_needed"
        return "failed" if failures else "disabled"

    async def record_session_inactive(self, request: AgentRequest) -> None:
        participants = self._participant_registry.snapshot_activity()
        if not participants:
            return
        target = self._activity_target(request)
        if target is None:
            return
        event = SessionInactiveEvent(target=target)
        for participant in participants:
            try:
                await participant.session_inactive(event)
            except Exception as exc:
                logger.warning("Runtime activity session_inactive failed: %s", exc)

    async def record_session_inactive_by_id(self, session_id: str) -> None:
        """Receive a KVC-neutral inactivity fact from an execution controller."""
        participants = self._participant_registry.snapshot_activity()
        if not participants:
            return
        target = self._participant_registry.target(str(session_id or "").strip())
        if target is None:
            logger.debug(
                "Runtime activity target missing; skip inactive: session_id=%s",
                session_id,
            )
            return
        event = SessionInactiveEvent(target=target)
        for participant in participants:
            try:
                await participant.session_inactive(event)
            except Exception as exc:
                logger.warning("Runtime activity session_inactive failed: %s", exc)

    @staticmethod
    def _is_stateless_method_request(request: AgentRequest) -> bool:
        return is_stateless_method_request(request)

    @staticmethod
    def _is_readonly_session_request(request: AgentRequest) -> bool:
        if request.req_method == ReqMethod.SESSION_ASSETS_LIST:
            from jiuwenswarm.common.edition import is_enterprise

            # Enterprise HTTP loads assets on session open, before ownership is confirmed.
            return is_enterprise()
        if request.req_method != ReqMethod.COMMAND_GOAL:
            return False
        params = request.params if isinstance(request.params, dict) else {}
        return str(params.get("action") or "get").strip().lower() == "get"

    async def _get_stateless_agent(self, channel_id: str) -> Any:
        """取无状态路径用的 agent：查本请求 Manager 缓存，fallback 按租户分桶.

        调用方须在 ``tenant_scope`` + ``set_runtime_context`` 内，这样
        ``get_current_agent_manager`` 指向正确租户，而不是默认槽。
        """
        from jiuwenswarm.common.utils import build_tenant_key
        from jiuwenswarm.runtime.context import get_current_agent_manager
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        manager = get_current_agent_manager() or self.agent_manager
        cached = manager.get_agent_nowait(
            channel_id=channel_id,
            mode="agent",
        )
        if cached is not None:
            return cached
        tenant_key = TenantContext.current_tenant_key() or build_tenant_key()
        cache_key = f"{tenant_key}::{channel_id}"
        agent = self._stateless_agents.get(cache_key)
        if agent is None:
            from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

            agent = JiuWenSwarm()
            self._stateless_agents[cache_key] = agent
        return agent

    async def _ensure_extensions(self) -> None:
        self._shared_extensions_acquired = await _acquire_process_runtime_extensions()
        if not self._participant_registry.snapshot_run_end():
            from jiuwenswarm.server.runtime.session.end_notifications import ExtensionSessionEndParticipant

            self._participant_registry.register_host_run_end(ExtensionSessionEndParticipant())
        # Reconcile interrupted swaps before any enumeration/install: heal
        # crash-left backups (invalid target -> rollback, valid -> clear)
        # and sweep stale staging dirs.
        try:
            from jiuwenswarm.server.runtime.extension_package_manager import (
                reconcile_interrupted_package_swaps,
            )

            for kind in ("agent_groups", "agent_templates"):
                reconcile_interrupted_package_swaps(kind)
        except Exception as exc:  # noqa: BLE001
            logger.warning("interrupted package swap reconcile skipped: %s", exc)
        # Shipped AgentGroups must be usable on first start; a bad package only warns.
        try:
            from jiuwenswarm.server.runtime.extension_package_manager import (
                ensure_builtin_agent_groups_installed,
            )

            await asyncio.to_thread(ensure_builtin_agent_groups_installed)
        except Exception as exc:  # noqa: BLE001
            logger.warning("builtin agent_group install skipped: %s", exc)

    async def _rollback_start(self) -> None:
        """Undo partially initialized owned dependencies after start failure."""
        cleanup_errors: list[BaseException] = []
        if self._shared_extensions_acquired:
            try:
                await _release_process_runtime_extensions()
            except BaseException as exc:
                cleanup_errors.append(exc)
            finally:
                self._shared_extensions_acquired = False
        if self._shared_dependencies_acquired:
            try:
                await _release_process_runtime_dependencies()
            except BaseException as exc:
                cleanup_errors.append(exc)
            finally:
                self._shared_dependencies_acquired = False
                self._runner_started = False
                self._checkpointer_started = False
        if cleanup_errors:
            raise cleanup_errors[0]

    @staticmethod
    def _control_events(
        request: AgentRequest,
        payloads: list[dict[str, Any]],
    ) -> list[RuntimeEvent]:
        from jiuwenswarm.runtime.events import RuntimeEvent

        return [
            RuntimeEvent.control(
                request_id=request.request_id,
                channel_id=request.channel_id or "default",
                session_id=request.session_id,
                payload=payload,
            )
            for payload in payloads
        ]

    async def _emit_control_events(
        self,
        request: AgentRequest,
        payloads: list[dict[str, Any]],
        *,
        events: list[RuntimeEvent],
        handler: Callable[[RuntimeEvent], Awaitable[None]] | None,
    ) -> None:
        control_events = AgentRuntime._control_events(request, payloads)
        if handler is None:
            for event in control_events:
                await self._mark_pending_interaction(event)
            events.extend(control_events)
            return
        for event in control_events:
            await self._mark_pending_interaction(event)
            await handler(event)

    @staticmethod
    def _log_suppressed_cleanup_error(
        stage: str,
        cleanup_error: BaseException | None,
        primary_error: BaseException,
    ) -> None:
        if cleanup_error is None:
            return
        logger.warning(
            "Runtime %s failed while preserving primary %s: %s",
            stage,
            type(primary_error).__name__,
            cleanup_error,
            exc_info=(
                type(cleanup_error),
                cleanup_error,
                cleanup_error.__traceback__,
            ),
        )

    async def _trigger_before_chat_request_hook(self, request: AgentRequest) -> None:
        if request.req_method not in AgentRuntime._chat_turn_methods():
            return
        await self._hooks.before_chat(request)

    async def _prepare_chat_params(self, request: AgentRequest) -> RuntimeEvent | None:
        from jiuwenswarm.common.schema.chat_params import ChatParamsError
        from jiuwenswarm.runtime.events import RuntimeEvent

        prepare = getattr(self._hooks, "prepare_chat_params", None)
        if prepare is None:
            return None
        try:
            await prepare(request)
            snapshot = getattr(request, "trusted_chat_params", None)
            if isinstance(snapshot, ChatParamsSnapshot) and snapshot.matches(request):
                current_chat_params.set(snapshot)
        except ChatParamsError as exc:
            return RuntimeEvent(
                request_id=request.request_id, channel_id=request.channel_id,
                session_id=request.session_id, is_complete=True, ok=False,
                payload={
                    "event_type": "chat.error", "code": exc.code,
                    "error": exc.reason or exc.code, "detail_key": exc.detail_key,
                    "detail_params": {"reason": exc.reason},
                },
            )
        return None


__all__ = ["AgentRuntime", "RuntimeStateError"]
